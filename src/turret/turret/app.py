"""Application core: owns state, enforces the rules, and drives the workers.

Threads
    camera  - CameraWorker: newest-frame-only capture
    vision  - runs the detector / tracker / face work on the newest frame
    motion  - MotionController worker: one bounded segment in flight
    core    - this module's loop: presence, observation state machine, sweep,
              face follow (keeps the chosen enrolled face centred), doorway
              counting, event commits, coverage, checkpoints

The GUI calls the public methods below; each one takes the core lock briefly.
Motion callbacks are queued and handled on the core thread.
"""
from __future__ import annotations

import collections
import functools
import math
import queue
import threading
import time
import traceback
import uuid
from pathlib import Path

import cv2
import numpy as np

from . import __version__
from .camera import CameraWorker, camera_identity
from .config import (AXES, ConfigError, Settings, load_config, motion_config_problems,
                     save_config)
from .coverage import compute_coverage, export_coverage_csv
from .detector import DetectorError, HogDetector, NullDetector, build_detector, load_manifest
from .doorway import (CalibrationError, DoorwayCalibration, DoorwayCounter, DoorwayGeometry,
                      validate_points)
from .faces import FaceEngine, head_crop
from .follow import FaceFollower
from .motion import MotionController
from .observation import (FAULT, FOLLOWING, IDLE, LOST_HOLD, OCCUPIED, PAUSED, SWEEP,
                          ObservationMachine, PresenceFilter, SweepPlanner)
from .pipeline import VisionPipeline
from .repeatability import Sample, export_csv as export_rep_csv, locate_marker, make_reference, \
    summarize
from .storage import Storage, StorageError
from .timebase import TimeBase, iso_from_ts, ntp_synchronized

SETUP, HOMING, STANDBY, MONITORING, MANUAL, RECOVERY, REPEAT = (
    "Setup", "Homing", "Standby", "Monitoring", "Manual", "Recovery", "Repeatability test")


class UserError(Exception):
    """A refused operator request, with a plain-language reason."""


def locked(fn):
    @functools.wraps(fn)
    def wrapper(self, *a, **k):
        with self.lock:
            return fn(self, *a, **k)
    return wrapper


class AppCore:
    def __init__(self, data_dir: Path, app_dir: Path):
        self.data_dir = Path(data_dir)
        self.app_dir = Path(app_dir)
        self.lock = threading.RLock()
        self.cfg = load_config(self.data_dir)
        self.settings = Settings(self.data_dir, self.cfg)
        c = self.cfg
        self.tb = TimeBase(c["clock"]["jump_threshold_s"], c["clock"]["min_valid_year"])
        self.storage = Storage(self.data_dir / "turret.db", c["debug"]["fail_event_writes"])
        self.run_id, recovered = self.storage.start_run(self.tb.ts(), __version__)
        self.history_fault: str | None = None
        self.notices: collections.deque = collections.deque(maxlen=30)
        for r in recovered:
            self._hist("app", "unclean shutdown",
                       f"Previous run {r['run_id']} ended without a clean shutdown; its coverage "
                       f"was closed at its last checkpoint {iso_from_ts(r['last_checkpoint_ts'])}")
        self._hist("app", "start", f"Application {__version__} started (run {self.run_id})")
        if self.settings.revalidation_flagged:
            self._notice("The axis reference settings changed: saved views are marked for "
                         "revalidation.")
            self._hist("presets", "revalidation", "Reference settings changed; presets flagged")

        # vision
        self.manifest = load_manifest(self.app_dir, c["detector"]["manifest"])
        try:
            self.detector = build_detector(self.manifest, int(c["detector"]["detect_width"]))
        except DetectorError as e:
            self._hist("vision", "detector problem", str(e))
            try:
                self.detector = HogDetector({}, int(c["detector"]["detect_width"]))
                self._notice(f"Person detector problem: {e}. Falling back to OpenCV HOG.")
            except DetectorError as e2:
                self.detector = NullDetector()
                self._notice(f"No person detector: {e2}. Preview and motion work; nobody "
                             f"will be detected or counted.")
        self.faces = FaceEngine(self.manifest)
        self._templates_cache = None
        self.pipeline = VisionPipeline(c, self.detector, self.faces, templates=self._templates)
        self.camera = CameraWorker(c, self.tb, history=self._hist)
        self._results: queue.Queue = queue.Queue(maxsize=8)
        self.vision_fps = 0.0
        self._vision_times: collections.deque = collections.deque(maxlen=30)
        self.latest_result = None
        self.selected_track: int | None = None
        self.recognition_enabled = bool(c["recognition"]["enabled"])

        # face follow
        self.follower = FaceFollower(c["follow"])
        self.follow_moving = False
        self.follow_issue_mono: float | None = None
        self._follow_last_refusal = ""
        fl = (self.settings.data.get("follow") or {}).get("label")
        if fl:
            if self.faces.can_recognize:
                self.follower.set_label(fl)
                self.recognition_enabled = True
            else:
                self._notice(f"Face follow is set to '{fl}' but the recognition models are not "
                             f"installed (see models/README.md); follow is off.")

        # motion
        self.motion = MotionController(c, history=self._hist)
        self._mq: queue.Queue = queue.Queue()
        self.motion.on_fault = lambda r: self._mq.put(("fault", r))
        self.motion.on_job_done = lambda k, ok, m: self._mq.put(("done", (k, ok, m)))
        self.token = self.motion.acquire("setup")

        # modes and observation
        self.mode = SETUP if not self._commissioned() else STANDBY
        self.monitoring = False
        self.monitor_start_ts: float | None = None
        self.obs = ObservationMachine(self.settings.data["hold_s"], self.settings.data["idle_s"])
        self.presence = PresenceFilter(c["presence"]["confirm_frames"], c["presence"]["loss_s"])
        self.obs_start_after: float | None = None
        self.sweep: SweepPlanner | None = None
        self.sweep_phase: str | None = None
        self.sweep_dwell_until: float | None = None
        self.sweep_note = ""
        self.pending_move: str | None = None
        self.was_stale = True
        self.manual_inputs_held = False

        # doorway counting
        self.calibration: DoorwayCalibration | None = None
        self.reference_image: np.ndarray | None = None
        self.view_checker = None
        self._load_calibration()
        self.counter: DoorwayCounter | None = None
        self.session_id: str | None = None
        self.session_start_mono: float | None = None
        self.counting_reason = "monitoring not started"
        self.view_verified_settle: float | None = None   # settled_mono at verification
        self.view_verified_by = ""
        self.last_view_check: dict | None = None
        self._last_view_check_mono = 0.0
        self.pending_events: collections.deque = collections.deque()
        self.storage_fault: str | None = None
        self._last_retry = 0.0
        self.recent_events = collections.deque(self.storage.events(limit=25, newest_first=True),
                                                maxlen=25)
        self.occupancy: dict | None = None
        self.coverage_state: tuple | None = None
        self._last_checkpoint = 0.0
        self._last_scene_note = 0.0

        # enrollment / repeatability
        self.enroll: dict | None = None
        self.rep: dict | None = None

        # startup
        self.startup_mono = time.monotonic()
        self.auto_home_pending = self._commissioned() and bool(c["controller"].get("port"))
        self.ntp = ntp_synchronized()
        self._running = True
        self.camera.start()
        if c["controller"].get("port"):
            self.motion.connect_async(c["controller"]["port"], self._connect_done)
        self._vision_thread = threading.Thread(target=self._vision_loop, name="vision", daemon=True)
        self._vision_thread.start()
        self._core_thread = threading.Thread(target=self._core_loop, name="core", daemon=True)
        self._core_thread.start()

    # =============================================================== helpers
    def _hist(self, subsystem: str, etype: str, reason: str) -> None:
        try:
            self.storage.add_history(self.tb.ts(), subsystem, etype, reason, self.run_id,
                                     getattr(self, "session_id", None))
            self.history_fault = None
        except StorageError as e:
            self.history_fault = f"History write failed: {e}"

    def _notice(self, text: str) -> None:
        self.notices.appendleft((time.time(), text))

    def _commissioned(self) -> bool:
        return bool(self.cfg.get("homing_commissioned")) and not motion_config_problems(self.cfg) \
            and self.settings.center() is not None

    def _templates(self):
        if self._templates_cache is None:
            self._templates_cache = [(t["label"], np.frombuffer(t["embedding"], dtype=np.float32))
                                     for t in self.storage.templates()]
        return self._templates_cache

    def _connect_done(self, ok: bool, msg: str) -> None:
        self._mq.put(("connected", (ok, msg)))

    def _settle_s(self) -> float:
        return float(self.cfg["camera"]["settle_s"])

    def _pose_matches(self, pose, target, tol=None) -> bool:
        tol = float(self.cfg["motion"]["position_tolerance_deg"]) if tol is None else tol
        return (pose is not None and target is not None and None not in target
                and abs(pose[0] - target[0]) <= tol and abs(pose[1] - target[1]) <= tol)

    def _doorway_pose(self):
        if self.calibration is None or self.calibration.pose_pan is None:
            return None
        return self.calibration.pose_pan, self.calibration.pose_tilt

    # =========================================================== calibration
    def _load_calibration(self) -> None:
        cid = self.settings.data.get("doorway_calibration_id")
        self.calibration, self.reference_image, self.view_checker = None, None, None
        if not cid:
            return
        loaded = self.storage.load_calibration(cid)
        if loaded is None:
            self._notice("Saved doorway calibration was not found in the database.")
            return
        data, png = loaded
        self.calibration = DoorwayCalibration.from_dict(data)
        if png:
            img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
            self.reference_image = img
            try:
                from .viewcheck import ViewChecker
                self.view_checker = ViewChecker(img, self.cfg["view_check"])
            except Exception as e:
                self._notice(f"View check unavailable: {e}")

    def calibration_problem(self) -> str | None:
        if self.calibration is None:
            return "no doorway calibration saved"
        size = self.camera.size
        if size is None:
            return "camera not delivering frames"
        c = self.cfg["camera"]
        return self.calibration.compatible_with(size[0], size[1], int(c.get("rotation", 0)),
                                                bool(c.get("mirror", False)),
                                                camera_identity(c.get("device")))

    # ============================================================ core loop
    def _vision_loop(self) -> None:
        seq = 0
        while self._running:
            f = self.camera.wait_newer(seq, 0.25)
            if f is None:
                continue
            seq = f.seq
            self.camera.mark_taken()
            try:
                following = self.follower.label is not None
                find_faces = (self.settings.data["overlays"].get("faces", True)
                              or self.enroll is not None or following)
                res = self.pipeline.process(f, self.selected_track,
                                            self.recognition_enabled or following, find_faces)
            except Exception as e:
                self._hist("vision", "error", f"{e}")
                time.sleep(0.5)
                continue
            now = time.monotonic()
            self._vision_times.append(now)
            if len(self._vision_times) >= 2:
                span = self._vision_times[-1] - self._vision_times[0]
                self.vision_fps = (len(self._vision_times) - 1) / span if span > 0 else 0.0
            while True:
                try:
                    self._results.put(res, timeout=0.5)
                    break
                except queue.Full:
                    if not self._running:
                        return

    def _core_loop(self) -> None:
        while self._running:
            try:
                res = self._results.get(timeout=0.05)
            except queue.Empty:
                res = None
            try:
                with self.lock:
                    while True:
                        try:
                            kind, payload = self._mq.get_nowait()
                        except queue.Empty:
                            break
                        self._handle_motion_msg(kind, payload)
                    if res is not None:
                        self._on_result(res)
                    self._tick(time.monotonic())
            except Exception as e:
                self._hist("app", "core error", f"{e}: {traceback.format_exc(limit=3)}")
                time.sleep(0.2)

    # --------------------------------------------------------- motion msgs
    def _handle_motion_msg(self, kind: str, payload) -> None:
        if kind == "connected":
            ok, msg = payload
            self._notice(("Controller: " if ok else "Controller not connected: ") + msg)
            return
        if kind == "fault":
            self._on_motion_fault(payload)
            return
        if kind == "done":
            jk, ok, msg = payload
            self._on_job_done(jk, ok, msg)

    def _on_motion_fault(self, reason: str) -> None:
        self._close_counting("controller fault")
        self._follow_halt()
        self.sweep = None
        self.sweep_phase = None
        if self.obs.active:
            self.obs.fault(f"controller fault: {reason}")
            self._hist("observation", "fault", f"Observation stopped - {reason}")
        if self.rep is not None:
            self._rep_finish_cycle("failed", f"controller fault: {reason}", stop_run=True)
        if self.mode not in (SETUP,):
            self.mode = RECOVERY
            self.monitoring = False
        self._notice(f"Controller fault: {reason}. Position unknown; motion disabled until "
                     f"you reconnect and home.")

    def _on_job_done(self, kind: str, ok: bool, msg: str) -> None:
        if kind == "homing":
            if self.rep is not None and self.rep.get("phase") == "homing":
                self._rep_after_home(ok, msg)
                return
            if ok:
                self._hist("motion", "home and center", f"Homing finished: {msg}")
                if self.mode in (HOMING, RECOVERY, SETUP):
                    self.mode = STANDBY if self._commissioned() else SETUP
                self._notice(f"Homing finished: {msg}.")
            else:
                self._notice(f"Homing did not finish: {msg}. Position unknown.")
                if self.mode == HOMING:
                    self.mode = RECOVERY if self._commissioned() else SETUP
            return
        if kind == "sweep":
            if self.sweep is not None and self.obs.state == SWEEP:
                if ok:
                    stop = self.sweep.current()
                    self.sweep_phase = "dwelling"
                    self.presence.reset()
                    self.sweep_dwell_until = (time.monotonic() + self._settle_s()
                                              + float(stop["dwell_s"]))
                else:
                    self.sweep = None
                    self.obs.fault(f"sweep move failed: {msg}")
                    self.mode = RECOVERY
            return
        if kind == "follow":
            self.follow_moving = False
            if not ok and msg != "stopped":
                self._hist("follow", "move failed", f"Follow move did not finish: {msg}")
            return
        if kind == "rep_start":
            if self.rep is not None:
                self._rep_after_start_move(ok, msg)
            return
        if not ok and msg not in ("stopped",):
            self._notice(f"{kind}: {msg}")

    # ------------------------------------------------------------- results
    def _on_result(self, res) -> None:
        self.latest_result = res
        f = res.frame
        now = time.monotonic()
        st = self.motion.settled_mono
        valid_obs = (st is not None and f.mono >= st + self._settle_s()
                     and self.sweep_phase != "moving" and self.pending_move is None)
        if valid_obs:
            self.presence.update(f.mono, [t.track_id for t in res.tracks])
        if self.follower.label is not None and self.mode == MONITORING:
            # only frames captured after the head settled from the last move count
            valid_after = None
            if st is not None and not self.follow_moving and self.sweep_phase != "moving" \
                    and self.pending_move is None:
                valid_after = st + float(self.cfg["follow"]["settle_s"])
            self.follower.observe(res, valid_after)
        if res.scene_jump:
            if self.counter is not None:
                self.counter.rebaseline_all()
            if now - self._last_scene_note > 10:
                self._last_scene_note = now
                self._hist("vision", "scene change",
                           "Scene-wide brightness change (IR switch?) - fresh track baselines")
        if self.counter is not None and self.session_start_mono is not None \
                and f.mono >= self.session_start_mono:
            if res.ambiguous:
                self.counter.discard_pending(res.ambiguous)
            for t in res.tracks:
                if t.track_id in res.ambiguous:
                    continue
                c = self.counter.update(t.track_id, t.foot, f.mono, f.ts)
                if c is not None:
                    self._commit_crossing(c, t.label)
            self.counter.prune(f.mono)
        if self.selected_track is not None and self.pipeline.tracker.get(self.selected_track) is None:
            self.selected_track = None
        if self.enroll is not None and self.enroll["state"] == "capturing":
            self._enroll_step(res)
        if self.rep is not None and self.rep.get("phase") == "settle":
            self._rep_try_measure(res)

    # ---------------------------------------------------------------- tick
    def _tick(self, now: float) -> None:
        self.motion.check_watchdog(now)
        self.tb.check()
        stale = self.camera.stale(now)
        if stale and not self.was_stale:
            self._on_video_stale()
        elif not stale and self.was_stale:
            self._on_video_recovered()
        self.was_stale = stale

        # startup auto-home with both devices present at cold start
        if self.auto_home_pending:
            if now - self.startup_mono > 15.0:
                self.auto_home_pending = False
                if not (self.motion.connected and self.camera.opened):
                    self._notice("Automatic homing skipped: camera and controller were not both "
                                 "present at startup. Use Home and center when ready.")
                    self._hist("motion", "auto home skipped", "devices not both present at startup")
            elif self.motion.connected and self.camera.opened and self.motion.can_home():
                self.auto_home_pending = False
                try:
                    self._start_home(auto=True)
                except UserError as e:
                    self._notice(str(e))

        self.obs.hold_s = float(self.settings.data["hold_s"])
        self.obs.idle_s = float(self.settings.data["idle_s"])
        if self.mode == MONITORING:
            self._observation_tick(now, stale)

        self._update_counting(now)
        self._update_coverage()

        if self.pending_events and now - self._last_retry > 2.0:
            self._last_retry = now
            self._flush_pending()

        if now - self._last_checkpoint >= float(self.cfg["coverage"]["checkpoint_s"]):
            self._last_checkpoint = now
            try:
                self.storage.checkpoint(self.run_id, self.tb.ts())
            except Exception as e:
                self.storage_fault = f"checkpoint failed: {e}"

        if self.rep is not None:
            self._rep_tick(now)

    def _on_video_stale(self) -> None:
        self._close_counting("stale video")
        self._follow_halt()
        self.follower.reset()
        self.view_verified_settle = None
        self.pipeline.reset_tracks()
        self.presence.reset()
        self.selected_track = None
        if self.mode == MONITORING and self.obs.active:
            if self.sweep_phase == "moving":
                self.motion.stop("stale video")
            self.sweep, self.sweep_phase = None, None
            self.obs.fault("stale video")
        self._hist("camera", "stale", "No fresh frame for "
                   f"{self.cfg['camera']['stale_after_s']} s; counting paused, timers cancelled")

    def _on_video_recovered(self) -> None:
        if not getattr(self, "_frames_seen", False):
            self._frames_seen = True
            self._hist("camera", "frames", "First frames received")
            return
        self._hist("camera", "recovered", "Fresh frames again; doorway view must be re-verified")
        if self.mode == MONITORING and self.obs.state == FAULT and self.obs.reason == "stale video" \
                and self.cfg["observation"].get("resume_after_video_recovery"):
            self.obs_start_after = time.monotonic() + self._settle_s() + 0.6
            self.obs.pause("restarting after video recovery")

    # --------------------------------------------------------- observation
    def _observation_tick(self, now: float, stale: bool) -> None:
        if self.obs_start_after is not None:
            if stale:
                return
            if now >= self.obs_start_after and self.motion.stationary_pose() is not None:
                self.obs_start_after = None
                self.obs.start(now, self.presence.present(now))
                self._hist("observation", "start", f"Observation started in {self.obs.state}")
            return
        if not self.obs.active:
            return
        before = self.obs.state
        at_settled = (self.sweep_phase != "moving" and self.motion.settled_mono is not None
                      and now >= self.motion.settled_mono + self._settle_s())
        actions = self.obs.tick(now, stale=stale, present=self.presence.present(now),
                                last_confirmed=self.presence.last_confirmed_mono,
                                at_settled_viewpoint=at_settled,
                                target_seen=self.follower.seen(now),
                                last_target=self.follower.last_seen_mono)
        for a in actions:
            if a.kind == "start_sweep":
                self._start_sweep(now, a.reason)
            elif a.kind == "hold_here":
                stop = self.sweep.current() if self.sweep else None
                self.sweep, self.sweep_phase = None, None
                self._hist("observation", "occupied",
                           f"Person confirmed at {stop['name'] if stop else 'viewpoint'}; holding")
            elif a.kind == "cancel_motion":
                if self.sweep_phase == "moving":
                    self.motion.stop(a.reason)
                self.sweep, self.sweep_phase = None, None
                self._follow_halt()
            elif a.kind == "start_follow":
                if self.sweep_phase == "moving":
                    self.motion.stop("follow target seen")
                self.sweep, self.sweep_phase = None, None
                self._close_counting(f"following {self.follower.label}")
                self._hist("follow", "target acquired",
                           f"'{self.follower.label}' in view ({a.reason}); following")
            elif a.kind == "end_follow":
                self._follow_halt()
                if self.follower.label is None:
                    self._hist("follow", "follow off", f"Follow turned off; now {self.obs.state}")
                else:
                    self._hist("follow", "target lost",
                               f"'{self.follower.label}' not seen for "
                               f"{float(self.cfg['follow']['lost_s']):g} s; now {self.obs.state}")
        if self.obs.state != before and self.obs.state != SWEEP:
            self._hist("observation", "state", f"{before} -> {self.obs.state}")
        if self.obs.state == SWEEP and self.sweep is not None and self.sweep_phase == "dwelling" \
                and self.sweep_dwell_until is not None and now >= self.sweep_dwell_until:
            self._sweep_go(self.sweep.advance())
        if self.obs.state == FOLLOWING:
            self._follow_step(now)

    # --------------------------------------------------------------- follow
    def _follow_halt(self) -> None:
        """Forget any follow move in flight (its owner token was replaced or it was stopped)."""
        self.follow_moving = False
        self.follow_issue_mono = None

    def _follow_step(self, now: float) -> None:
        """One look-then-move cycle: correct toward the newest settled sighting."""
        if self.follow_moving:
            # a queued move dropped by an owner change never reports back
            if self.follow_issue_mono is not None and now - self.follow_issue_mono > 2.0 \
                    and not self.motion.busy():
                self._follow_halt()
            else:
                return
        pose = self.motion.stationary_pose()
        if pose is None:
            return
        fix = self.follower.fresh_fix(self.motion.settled_mono)
        if fix is None:
            return
        limits = {a: (float(self.cfg["axes"][a]["min_deg"]), float(self.cfg["axes"][a]["max_deg"]))
                  for a in AXES}
        tgt = self.follower.correction(fix, pose, limits)
        if tgt is None:
            return
        self._close_counting(f"following {self.follower.label}")
        ok, msg = self.motion.request_goto(self.token, tgt[0], tgt[1], label="follow",
                                           speed=float(self.cfg["follow"]["speed_deg_s"]))
        if ok:
            self.follow_moving = True
            self.follow_issue_mono = now
            self._follow_last_refusal = ""
        elif msg != self._follow_last_refusal:
            self._follow_last_refusal = msg
            self._hist("follow", "move refused", f"Follow move refused: {msg}")

    def _start_sweep(self, now: float, reason: str) -> None:
        stops = [s for s in self.settings.route_stops() if not s["needs_revalidation"]]
        skipped = len(self.settings.route_stops()) - len(stops)
        if not stops:
            self.sweep_note = "No usable sweep route; holding the current view"
            self.obs.start(now, False)
            self._hist("observation", "sweep unavailable", self.sweep_note)
            return
        self.sweep_note = f"{skipped} stop(s) skipped: need revalidation" if skipped else ""
        self.sweep = SweepPlanner(stops)
        pose = self.motion.stationary_pose()
        first = self.sweep.begin(pose[0] if pose else None)
        self._hist("observation", "sweep start", f"Sweep started ({reason})")
        self._sweep_go(first)

    def _sweep_go(self, stop: dict | None) -> None:
        if stop is None:
            return
        self._close_counting("sweep")
        self.presence.reset()
        ok, msg = self.motion.request_goto(self.token, stop["pan"], stop["tilt"], label="sweep")
        if ok:
            self.sweep_phase = "moving"
        else:
            self.sweep, self.sweep_phase = None, None
            self.obs.fault(f"sweep move refused: {msg}")
            self._hist("observation", "fault", f"Sweep move refused: {msg}")

    # ------------------------------------------------------------ counting
    def _counting_blocker(self, now: float) -> str | None:
        if self.mode == REPEAT:
            return "repeatability test"
        if self.mode == MANUAL:
            return "manual control"
        if self.mode != MONITORING or not self.monitoring:
            return "monitoring paused" if self.monitor_start_ts else "monitoring not started"
        if self.obs.state == FOLLOWING:
            return f"following {self.follower.label}"
        if self.camera.stale(now):
            return "stale video"
        p = self.calibration_problem()
        if p:
            return p
        if self.storage_fault or self.pending_events:
            return f"storage fault: {self.storage_fault or 'retrying a pending write'}"
        if self.tb.attention:
            return "clock needs attention"
        pose = self.motion.stationary_pose()
        if pose is None:
            if self.motion.fault:
                return "controller fault"
            if not self.motion.connected:
                return "controller not connected (position unknown)"
            if self.sweep_phase == "moving" or self.motion.activity != "idle":
                return "camera moving"
            return "position not referenced"
        if not self._pose_matches(pose, self._doorway_pose()):
            return "not at the doorway view" + (" (sweep)" if self.obs.state == SWEEP else "")
        if now < self.motion.settled_mono + self._settle_s():
            return "settling"
        if self.view_verified_settle != self.motion.settled_mono:
            self._maybe_auto_verify(now)
            if self.view_verified_settle != self.motion.settled_mono:
                return "doorway view not verified - confirm view"
        return None

    def _maybe_auto_verify(self, now: float) -> None:
        if self.view_checker is None or self.latest_result is None:
            return
        if now - self._last_view_check_mono < 1.0:
            return
        f = self.latest_result.frame
        if f.mono < self.motion.settled_mono + self._settle_s():
            return
        self._last_view_check_mono = now
        self.last_view_check = self.view_checker.compare(f.image)
        if self.last_view_check["match"] and self.cfg["view_check"]["auto_enabled"]:
            self.view_verified_settle = self.motion.settled_mono
            self.view_verified_by = "automatic background match"
            self._hist("doorway", "view verified", "Automatic background match")

    def _update_counting(self, now: float) -> None:
        reason = self._counting_blocker(now)
        if reason is None and self.counter is None:
            self._open_counting(now)
        elif reason is not None:
            if self.counter is not None:
                self._close_counting(reason)
            self.counting_reason = reason

    def _open_counting(self, now: float) -> None:
        size = self.camera.size
        geo = DoorwayGeometry(self.calibration, size[0], size[1])
        d = self.cfg["doorway"]
        self.counter = DoorwayCounter(geo, d["confirm_frames"], d["gap_s"])
        self.session_id = uuid.uuid4().hex[:12]
        self.session_start_mono = now
        try:
            self.storage.start_session(self.session_id, self.run_id,
                                       self.calibration.calibration_id, self.tb.ts(now))
        except Exception as e:
            self.storage_fault = f"session write failed: {e}"
            self.counter, self.session_id = None, None
            return
        self.counting_reason = "counting"
        self._hist("doorway", "counting started",
                   f"New counting session {self.session_id} (view verified by {self.view_verified_by})")

    def _close_counting(self, reason: str) -> None:
        """Close the session and discard every partial crossing."""
        if self.counter is None:
            self.counting_reason = reason
            return
        self.counter.reset()
        self.counter = None
        sid, self.session_id = self.session_id, None
        self.session_start_mono = None
        self.counting_reason = reason
        try:
            self.storage.end_session(sid, self.tb.ts(), reason)
        except Exception:
            pass
        self._hist("doorway", "counting paused", f"Counting paused - {reason}")

    def _commit_crossing(self, c, label) -> None:
        ev = {"event_id": uuid.uuid4().hex, "session_id": self.session_id,
              "track_id": c.track_id, "transition_number": c.transition_number,
              "ts": c.ts, "direction": c.direction, "optional_label": label,
              "calibration_id": self.calibration.calibration_id}
        self.pending_events.append(ev)
        self._flush_pending()

    def _flush_pending(self) -> None:
        while self.pending_events:
            ev = self.pending_events[0]
            try:
                r = self.storage.commit_event(ev, self.tb.ts())
            except StorageError as e:
                if self.storage_fault is None:
                    self._hist("storage", "write failed", f"Event write failed: {e}; retrying")
                self.storage_fault = str(e)
                if self.counter is not None:
                    self._close_counting(f"storage fault: {e}")
                return
            self.pending_events.popleft()
            if r == "committed":
                self.recent_events.appendleft(dict(ev, timestamp_utc=iso_from_ts(ev["ts"])))
            if self.storage_fault:
                self._hist("storage", "write recovered", "Pending event committed after retry")
            self.storage_fault = None

    def _update_coverage(self) -> None:
        if self.counter is not None:
            desired = ("covered", "counting")
        else:
            desired = ("paused", self.counting_reason)
        if desired != self.coverage_state:
            try:
                self.storage.coverage_transition(
                    self.run_id, desired[0], desired[1], self.tb.ts(),
                    self.calibration.calibration_id if self.calibration else None, self.session_id)
                self.coverage_state = desired
            except Exception as e:
                self.storage_fault = f"coverage write failed: {e}"
            if desired[0] != "covered" and self.occupancy and self.occupancy["valid"]:
                self.occupancy["valid"] = False
                self.occupancy["invalid_reason"] = f"coverage gap ({desired[1]})"

    # =========================================================== commands
    # -- controller ---------------------------------------------------------
    @locked
    def connect_controller(self, port: str | None = None) -> None:
        port = port or self.cfg["controller"].get("port")
        if not port:
            raise UserError("Choose a controller port first")
        if port != self.cfg["controller"].get("port"):
            self.cfg["controller"]["port"] = port
            save_config(self.data_dir, self.cfg)
        self._close_counting("controller reconnecting")
        self.motion.connect_async(port, self._connect_done)

    @locked
    def disconnect_controller(self) -> None:
        self._close_counting("controller disconnected")
        self.motion.disconnect()
        self._follow_halt()
        if self.obs.active:
            self.obs.fault("controller disconnected")
        self.sweep, self.sweep_phase = None, None
        if self.mode in (MONITORING, HOMING):
            self.mode = RECOVERY
            self.monitoring = False

    @locked
    def read_hall(self) -> None:
        if not self.motion.connected:
            raise UserError("Controller not connected")
        self.motion.poll_hall_now()

    def _start_home(self, auto: bool = False) -> None:
        center = self.settings.center()
        self._close_counting("homing")
        owner = "manual" if self.mode == MANUAL else "homing"
        self.token = self.motion.acquire(owner)
        ok, msg = self.motion.request_home(self.token, then_center=center)
        if not ok:
            raise UserError(f"Cannot home: {msg}")
        if self.mode != MANUAL:
            self.mode = HOMING
        self._hist("motion", "homing start",
                   ("Automatic cold-start homing" if auto else "Operator requested homing")
                   + (" and return to center" if center else " (no center saved)"))

    @locked
    def home_and_center(self) -> None:
        if self.mode in (MONITORING, REPEAT):
            raise UserError("Pause monitoring (or take manual control) before homing")
        if self.motion.fault:
            self.motion.recover()
        self._start_home()

    @locked
    def stop(self) -> None:
        """Software Stop: stop motion, discard queued input. Stays in the current mode,
        except that automatic observation pauses."""
        self.motion.stop("operator Stop")
        if self.mode == MONITORING:
            self._pause_monitoring("operator Stop")
        if self.rep is not None:
            self._rep_abort("operator Stop")

    @locked
    def go_to_center(self) -> None:
        if self.mode in (MONITORING, REPEAT):
            raise UserError("Take manual control first")
        c = self.settings.center()
        if c is None:
            raise UserError("No center saved yet")
        self._move_to(c[0], c[1], "center")

    def _move_to(self, pan, tilt, label) -> None:
        self._close_counting("camera moving")
        ok, msg = self.motion.request_goto(self.token, pan, tilt, label=label)
        if not ok:
            raise UserError(msg)

    @locked
    def set_current_as_center(self) -> None:
        pose = self.motion.stationary_pose()
        if pose is None:
            raise UserError("The camera must be referenced and stationary")
        try:
            self.settings.set_center(*pose)
        except ConfigError as e:
            raise UserError(str(e))
        self._hist("settings", "center saved", f"Center set to pan {pose[0]:.2f}°, tilt {pose[1]:.2f}°")

    @locked
    def set_center_values(self, pan, tilt) -> None:
        try:
            self.settings.set_center(float(pan), float(tilt))
        except (ConfigError, ValueError) as e:
            raise UserError(str(e))
        self._hist("settings", "center saved", f"Center set to pan {float(pan):.2f}°, "
                                               f"tilt {float(tilt):.2f}°")

    # -- manual ---------------------------------------------------------------
    @locked
    def take_manual(self) -> None:
        was = self.mode
        was_sweep = self.obs.state == SWEEP
        self._close_counting("manual takeover")
        if self.rep is not None:
            self._rep_abort("operator took manual control")
        self.obs.pause("manual control")
        self.obs_start_after = None
        self.sweep, self.sweep_phase = None, None
        self._follow_halt()
        self.token = self.motion.acquire("manual")
        self.motion.stop("operator took manual control")
        self.monitoring = False
        self.mode = MANUAL
        if was_sweep:
            self._hist("observation", "sweep stop", "Sweep stopped - operator selected Manual")
        self._hist("mode", "manual takeover", f"Manual control taken from {was}")

    def jog_blockers(self) -> list[str]:
        out = []
        if self.mode != MANUAL:
            out.append("take manual control first")
        if self.motion.stopping:
            out.append("stopping")
        if self.motion.last_stop == "not confirmed":
            out.append("stop not confirmed")
        if not self.motion.referenced_all():
            out.append("both axes must be referenced (Home)")
        out.extend(self.motion.blockers())
        return out

    @locked
    def manual_step(self, axis: str, direction: int, step_deg: float) -> None:
        b = self.jog_blockers()
        if b:
            raise UserError("; ".join(b))
        self._close_counting("manual move")
        ok, msg = self.motion.request_step(self.token, axis, direction, float(step_deg))
        if not ok:
            raise UserError(msg)

    @locked
    def manual_hold_press(self, axis: str, direction: int, speed: float) -> None:
        b = self.jog_blockers()
        if b:
            raise UserError("; ".join(b))
        self._close_counting("manual move")
        ok, msg = self.motion.hold_press(self.token, axis, direction, float(speed))
        if not ok:
            raise UserError(msg)

    def manual_hold_beat(self) -> None:
        self.motion.hold_beat(self.token)

    def manual_hold_release(self) -> None:
        self.motion.hold_release()

    @locked
    def resume_automatic(self) -> None:
        if self.mode != MANUAL:
            raise UserError("Resume automatic is only used to leave Manual")
        self._begin_monitoring("resume automatic")

    def _begin_monitoring(self, why: str) -> None:
        if self.motion.stationary_pose() is None:
            raise UserError("Camera position must be referenced and stationary")
        if self.camera.stale(time.monotonic()):
            raise UserError("Camera has no fresh frames")
        self.token = self.motion.acquire("auto")
        self.presence.reset()
        self._follow_halt()
        self.follower.reset()
        self.sweep, self.sweep_phase = None, None
        self.obs.pause("starting")
        self.obs_start_after = time.monotonic() + self._settle_s() + 0.6
        self.monitoring = True
        if self.monitor_start_ts is None or why == "start monitoring":
            self.monitor_start_ts = self.tb.ts()
        self.mode = MONITORING
        self._hist("mode", "monitoring", f"Monitoring started ({why})")

    # -- monitoring -----------------------------------------------------------
    @locked
    def start_monitoring(self) -> None:
        if self.mode == MONITORING:
            return
        if self.mode in (MANUAL, REPEAT):
            raise UserError("Use Resume automatic to leave Manual")
        if self.mode == HOMING:
            raise UserError("Wait for homing to finish")
        self._begin_monitoring("start monitoring")

    @locked
    def pause_monitoring(self) -> None:
        self._pause_monitoring("operator paused monitoring")

    def _pause_monitoring(self, reason: str) -> None:
        if self.mode != MONITORING:
            return
        if self.sweep_phase == "moving":
            self.motion.stop(reason)
        self.sweep, self.sweep_phase = None, None
        self._follow_halt()
        self.obs.pause(reason)
        self.obs_start_after = None
        self.monitoring = False
        self._close_counting("monitoring paused")
        self.token = self.motion.acquire("standby")
        self.mode = STANDBY
        self._hist("mode", "monitoring paused", reason)

    # -- doorway ----------------------------------------------------------------
    @locked
    def save_doorway_view(self, frame, a_px, b_px, inside_px) -> None:
        pose = self.motion.stationary_pose()
        if pose is None:
            raise UserError("Home the camera and hold it stationary at the doorway view first")
        if self.mode == MONITORING:
            raise UserError("Pause monitoring or take manual control first")
        if frame is None:
            raise UserError("No frame captured")
        h, w = frame.image.shape[:2]
        band = float(self.cfg["doorway"]["band_frac"])
        try:
            validate_points(a_px, b_px, inside_px, h, band)
        except CalibrationError as e:
            raise UserError(str(e))
        c = self.cfg["camera"]
        cid = uuid.uuid4().hex[:12]
        cal = DoorwayCalibration(cid, (a_px[0] / w, a_px[1] / h), (b_px[0] / w, b_px[1] / h),
                                 (inside_px[0] / w, inside_px[1] / h), w, h,
                                 int(c.get("rotation", 0)), bool(c.get("mirror", False)),
                                 camera_identity(c.get("device")), band, pose[0], pose[1],
                                 self.tb.ts())
        ok, png = cv2.imencode(".png", frame.image)
        self.storage.save_calibration(cid, cal.to_dict(), png.tobytes() if ok else None, self.tb.ts())
        self.settings.data["doorway_calibration_id"] = cid
        self.settings.save()
        self._close_counting("doorway recalibrated")
        self._load_calibration()
        self.view_verified_settle = self.motion.settled_mono
        self.view_verified_by = "calibration"
        self._hist("doorway", "calibrated", f"Doorway calibration {cid} saved at pan {pose[0]:.2f}°, "
                                            f"tilt {pose[1]:.2f}°, {w}x{h}")

    @locked
    def confirm_view(self) -> None:
        if self.calibration is None:
            raise UserError("Save a doorway view first")
        p = self.calibration_problem()
        if p:
            raise UserError(f"Recalibrate: {p}")
        pose = self.motion.stationary_pose()
        if pose is None:
            raise UserError("Camera must be referenced and stationary")
        if not self._pose_matches(pose, self._doorway_pose()):
            raise UserError("The camera is not at the saved doorway pose "
                            f"(pan {self.calibration.pose_pan:.2f}°, tilt {self.calibration.pose_tilt:.2f}°)")
        self.view_verified_settle = self.motion.settled_mono
        self.view_verified_by = "operator confirmation"
        self._hist("doorway", "view verified", "Operator confirmed the doorway view")

    @locked
    def view_changed(self) -> None:
        self.view_verified_settle = None
        self._close_counting("view changed")
        self._hist("doorway", "view changed", "Operator reported the camera view changed")

    @locked
    def go_to_doorway(self) -> None:
        if self.mode in (MONITORING, REPEAT):
            raise UserError("Take manual control first")
        p = self._doorway_pose()
        if p is None:
            raise UserError("No doorway view saved")
        self._move_to(p[0], p[1], "doorway")

    # -- presets ----------------------------------------------------------------
    @locked
    def save_preset(self, name: str) -> None:
        if self.mode != MANUAL:
            raise UserError("Save views from Manual")
        pose = self.motion.stationary_pose()
        if pose is None:
            raise UserError("Both axes must be referenced and stationary")
        try:
            p = self.settings.add_preset(name, *pose)
        except ConfigError as e:
            raise UserError(str(e))
        self._hist("presets", "saved", f"View '{p['name']}' saved at {pose[0]:.2f}°, {pose[1]:.2f}°")

    @locked
    def update_preset_from_pose(self, pid: str) -> None:
        if self.mode != MANUAL:
            raise UserError("Update views from Manual")
        pose = self.motion.stationary_pose()
        if pose is None:
            raise UserError("Both axes must be referenced and stationary")
        try:
            self.settings.update_preset_pose(pid, *pose)
        except ConfigError as e:
            raise UserError(str(e))
        self._hist("presets", "updated", f"View {pid} updated to {pose[0]:.2f}°, {pose[1]:.2f}°")

    @locked
    def rename_preset(self, pid: str, name: str) -> None:
        try:
            self.settings.rename_preset(pid, name)
        except ConfigError as e:
            raise UserError(str(e))

    @locked
    def delete_preset(self, pid: str) -> None:
        try:
            self.settings.delete_preset(pid)
        except ConfigError as e:
            raise UserError(str(e))
        self._hist("presets", "deleted", f"View {pid} deleted")

    @locked
    def recall_preset(self, pid: str) -> None:
        if self.mode != MANUAL:
            raise UserError("Recall views from Manual")
        p = self.settings.preset(pid)
        if p is None:
            raise UserError("View not found")
        ok, why = self.motion.check_target(p["pan"], p["tilt"])
        if not ok:
            raise UserError(why)
        if not self.motion.referenced_all():
            raise UserError("Both axes must be referenced")
        self._move_to(p["pan"], p["tilt"], f"recall {p['name']}")
        if p.get("needs_revalidation"):
            self._notice(f"'{p['name']}' is marked for revalidation: check the view, then "
                         f"use Update from current pose.")

    @locked
    def set_route(self, stops: list[dict]) -> None:
        if self.mode == MONITORING and self.obs.state == SWEEP:
            raise UserError("Pause scanning (or take manual control) before editing the route")
        try:
            self.settings.set_route(stops)
        except ConfigError as e:
            raise UserError(str(e))
        self._hist("presets", "route", f"Sweep route saved with {len(stops)} stop(s)")

    @locked
    def set_timers(self, hold_s, idle_s) -> None:
        try:
            self.settings.set_timers(float(hold_s), float(idle_s))
        except (ConfigError, ValueError) as e:
            raise UserError(str(e) if isinstance(e, ConfigError) else "Enter numbers of seconds")
        self._hist("settings", "timers", f"Hold {float(hold_s):g} s, empty-room {float(idle_s):g} s")

    # -- camera ---------------------------------------------------------------
    @locked
    def set_camera(self, device, width: int, height: int, rotation: int, mirror: bool) -> None:
        if isinstance(device, str) and device.strip().isdigit():
            device = int(device.strip())
        c = self.cfg["camera"]
        c.update({"device": device, "width": int(width), "height": int(height),
                  "rotation": int(rotation), "mirror": bool(mirror)})
        save_config(self.data_dir, self.cfg)
        self._close_counting("camera settings changed")
        self.view_verified_settle = None
        self.pipeline.reset_tracks()
        self.camera.restart()
        self._hist("camera", "settings", f"Camera {device!r} {width}x{height} rot {rotation} "
                                         f"mirror {mirror}")

    # -- misc -------------------------------------------------------------------
    @locked
    def select_track(self, track_id: int | None) -> None:
        self.selected_track = track_id

    @locked
    def acknowledge_clock(self) -> None:
        ok = self.tb.acknowledge()
        self._hist("clock", "acknowledged", "Operator confirmed the system clock"
                   if ok else "Clock still invalid after acknowledgment")
        if not ok:
            raise UserError(self.tb.attention or "Clock still needs attention")

    @locked
    def set_initial_occupancy(self, n: int | None) -> None:
        if n is None:
            self.occupancy = None
            return
        if self.counter is None:
            raise UserError("Counting must be active (covered) when you set the starting count")
        self.occupancy = {"initial": int(n), "since_ts": self.tb.ts(), "valid": True,
                          "invalid_reason": ""}

    @locked
    def set_overlay(self, key: str, value: bool) -> None:
        self.settings.data["overlays"][key] = bool(value)
        self.settings.save()

    @locked
    def set_recognition(self, enabled: bool) -> None:
        if enabled and not self.faces.can_recognize:
            raise UserError("Recognition models are not installed (see models/README)")
        self.recognition_enabled = bool(enabled)

    # -- face follow ------------------------------------------------------------
    @locked
    def set_follow_target(self, label: str | None) -> None:
        """Choose the enrolled person whose face the camera keeps centred (None = off).

        Follow acts while monitoring: when the face is recognised the head turns to
        keep it centred; when it has been out of view for follow.lost_s the normal
        lost-person hold and sweep take over.
        """
        label = (label or "").strip() or None
        if label is not None:
            if not self.faces.can_recognize:
                raise UserError("Face recognition models are not installed (see models/README.md)")
            if label not in self.storage.template_counts():
                raise UserError(f"'{label}' is not enrolled. Enroll them on the Recognition tab "
                                f"first.")
            self.recognition_enabled = True
        self._set_follow(label, "operator choice")

    def _set_follow(self, label: str | None, why: str) -> None:
        if label == self.follower.label:
            return
        self.follower.set_label(label)
        self._follow_halt()
        self.settings.data["follow"] = {"label": label}
        self.settings.save()
        self._hist("follow", "target set" if label else "follow off",
                   (f"Follow target set to '{label}'" if label else "Face follow turned off")
                   + f" ({why})")

    # -- exports and reports --------------------------------------------------
    def export_events(self, path: str, start_ts=None, end_ts=None) -> int:
        return self.storage.export_events_csv(path, start_ts, end_ts)

    def export_diagnostics(self, path: str, start_ts, end_ts, subsystems=None, text=None) -> int:
        return self.storage.export_history_csv(path, start_ts, end_ts, subsystems, text)

    def coverage_report(self, start_ts: float, end_ts: float) -> dict:
        ivs = self.storage.coverage_intervals(start_ts, end_ts)
        rep = compute_coverage(ivs, start_ts, end_ts, self.tb.ts(), self.run_id)
        rep["totals"] = self.storage.totals(start_ts, end_ts)
        return rep

    def export_coverage(self, path: str, start_ts: float, end_ts: float) -> None:
        rep = self.coverage_report(start_ts, end_ts)
        export_coverage_csv(path, rep, rep["totals"])

    # -- enrollment -------------------------------------------------------------
    @locked
    def start_enrollment(self, label: str, n: int = 5) -> None:
        label = (label or "").strip()
        if not label:
            raise UserError("Enter the participant's name or label")
        if not self.faces.can_recognize:
            raise UserError("Recognition models are not installed (see models/README)")
        # With a body track selected, samples come from that track's face. Otherwise the
        # largest face in view is used (handy at a desk where no full body is visible).
        self.enroll = {"label": label, "n": int(n), "state": "capturing", "samples": [],
                       "track": self.selected_track, "last": 0.0}

    def _enroll_step(self, res) -> None:
        e = self.enroll
        if res.frame.mono - e["last"] < 0.4:
            return
        if e["track"] is not None:
            t = next((t for t in res.tracks if t.track_id == e["track"]), None)
            if t is None:
                e["state"] = "failed"
                e["reason"] = "track lost"
                return
            face = self.faces.detect_in_box(res.frame.image, t.box)
        else:
            if res.face_rows is None:
                return                      # faces were not searched on this frame
            if len(res.face_rows) > 1:
                a0 = res.face_rows[0][2] * res.face_rows[0][3]
                a1 = res.face_rows[1][2] * res.face_rows[1][3]
                if a1 > 0.5 * a0:
                    e["reason"] = "more than one face in view - only the participant please"
                    return
            face = res.face_rows[0] if res.face_rows else None
        if face is None:
            return
        e["reason"] = ""
        feat = self.faces.embed(res.frame.image, face)
        if feat is None:
            return
        e["samples"].append((head_crop(res.frame.image, face, (112, 112)), feat))
        e["last"] = res.frame.mono
        if len(e["samples"]) >= e["n"]:
            e["state"] = "review"

    @locked
    def approve_enrollment(self, approve: bool) -> None:
        e = self.enroll
        if e is None or e["state"] != "review":
            raise UserError("Nothing to approve")
        if approve:
            for _, feat in e["samples"]:
                self.storage.add_template(e["label"], feat.astype(np.float32).tobytes(), self.tb.ts())
            self._templates_cache = None
            self._hist("recognition", "enrolled", f"{len(e['samples'])} samples saved for "
                                                  f"'{e['label']}'")
        self.enroll = None

    @locked
    def delete_enrolled(self, label: str) -> None:
        if label == self.follower.label:
            self._set_follow(None, "its templates were deleted")
        self.storage.delete_label(label)
        self._templates_cache = None
        self._hist("recognition", "deleted", f"Templates for '{label}' deleted")

    # -- repeatability ---------------------------------------------------------
    @locked
    def start_repeatability(self, roi, cycles_per_side: int, tolerance_px) -> None:
        if self.mode not in (MANUAL, STANDBY):
            raise UserError("Take manual control (or pause monitoring) first")
        center = self.settings.center()
        if center is None:
            raise UserError("Save a center first")
        pose = self.motion.stationary_pose()
        if pose is None or not self._pose_matches(pose, center):
            raise UserError("Home the camera and go to the saved center first")
        rs = self.settings.data["repeatability"]
        starts = {}
        for side in ("left", "right"):
            p = rs[f"{side}_start"]
            ok, why = self.motion.check_target(p.get("pan"), p.get("tilt"))
            if not ok:
                raise UserError(f"{side} start position: {why}")
            starts[side] = (float(p["pan"]), float(p["tilt"]))
        res = self.latest_result
        now = time.monotonic()
        if res is None or self.camera.stale(now) or \
                res.frame.mono < self.motion.settled_mono + self._settle_s():
            raise UserError("Wait for a settled, fresh image")
        try:
            ref = make_reference(res.frame.image, roi, int(self.cfg["camera"]["rotation"]),
                                 bool(self.cfg["camera"]["mirror"]), center)
        except ValueError as e:
            raise UserError(str(e))
        cycles = int(cycles_per_side)
        if cycles < 1:
            raise UserError("Cycles per side must be at least 1")
        tol = None if tolerance_px in (None, "") else float(tolerance_px)
        rs["cycles_per_side"], rs["tolerance_px"] = cycles, tol
        self.settings.save()
        self._close_counting("repeatability test")
        self.obs.pause("repeatability test")
        self.sweep, self.sweep_phase = None, None
        self.monitoring = False
        self.token = self.motion.acquire("repeatability")
        self.mode = REPEAT
        self.rep = {"ref": ref, "starts": starts, "center": center, "cycles": cycles, "tol": tol,
                    "samples": [], "cycle": 0, "phase": None, "deadline": None,
                    "meta": {"started_utc": self.tb.iso(), "width": ref.width, "height": ref.height,
                             "rotation": ref.rotation, "mirror": ref.mirror,
                             "center_pan_deg": center[0], "center_tilt_deg": center[1],
                             "marker_ref_x_px": f"{ref.center[0]:.1f}",
                             "marker_ref_y_px": f"{ref.center[1]:.1f}",
                             "left_start": starts["left"], "right_start": starts["right"],
                             "cycles_per_side": cycles, "tolerance_px": tol}}
        self.rep_last = None
        self._hist("repeatability", "start", f"Repeatability test: {cycles} cycles per side")
        self._rep_next_cycle()

    def _rep_side(self, i: int) -> str:
        return "left" if i % 2 == 0 else "right"

    def _rep_next_cycle(self) -> None:
        r = self.rep
        if r["cycle"] >= 2 * r["cycles"]:
            self._rep_finish()
            return
        side = self._rep_side(r["cycle"])
        pan, tilt = r["starts"][side]
        ok, msg = self.motion.request_goto(self.token, pan, tilt, label="rep_start")
        if not ok:
            self._rep_finish_cycle("failed", f"could not move to the {side} start: {msg}", stop_run=True)
            return
        r["phase"] = "to_start"

    def _rep_after_start_move(self, ok: bool, msg: str) -> None:
        if not ok:
            self._rep_finish_cycle("aborted" if msg == "stopped" else "failed", msg, stop_run=True)
            return
        r = self.rep
        ok2, msg2 = self.motion.request_home(self.token, then_center=r["center"])
        if not ok2:
            self._rep_finish_cycle("failed", f"homing refused: {msg2}", stop_run=True)
            return
        r["phase"] = "homing"

    def _rep_after_home(self, ok: bool, msg: str) -> None:
        if not ok:
            self._rep_finish_cycle("aborted" if msg == "stopped" else "failed",
                                   f"homing: {msg}", stop_run=True)
            return
        self.rep["phase"] = "settle"
        self.rep["deadline"] = time.monotonic() + self._settle_s() + 3.0

    def _rep_try_measure(self, res) -> None:
        st = self.motion.settled_mono
        if st is None or res.frame.mono < st + self._settle_s():
            return
        ok, off, reason, score = locate_marker(self.rep["ref"], res.frame.image)
        if ok:
            self._rep_finish_cycle("valid", f"match score {score:.2f}", offset=off)
        else:
            self._rep_finish_cycle("invalid", reason)

    def _rep_tick(self, now: float) -> None:
        r = self.rep
        if r and r.get("phase") == "settle" and r["deadline"] and now > r["deadline"]:
            self._rep_finish_cycle("invalid", "no fresh settled frame (stale video)")

    def _rep_finish_cycle(self, status: str, reason: str, offset=None, stop_run=False) -> None:
        r = self.rep
        if r is None:
            return
        side = self._rep_side(r["cycle"])
        s = Sample(r["cycle"] + 1, side, status, reason=reason, utc=self.tb.iso())
        if offset is not None:
            s.dx, s.dy = float(offset[0]), float(offset[1])
        r["samples"].append(s)
        r["cycle"] += 1
        r["phase"] = None
        if stop_run:
            self._rep_finish()
        else:
            self._rep_next_cycle()

    def _rep_abort(self, reason: str) -> None:
        r = self.rep
        if r is None:
            return
        self.motion.stop(reason)
        if r.get("phase") is not None:
            self._rep_finish_cycle("aborted", reason, stop_run=True)
        else:
            self._rep_finish()

    def _rep_finish(self) -> None:
        r = self.rep
        summary = summarize(r["samples"], r["cycles"], r["tol"])
        self.rep_last = {"samples": r["samples"], "summary": summary, "meta": r["meta"]}
        self.rep = None
        self.token = self.motion.acquire("manual")
        self.mode = MANUAL
        self._hist("repeatability", "finished", f"Repeatability test finished: {summary['verdict']} "
                                                f"({summary['counts']})")

    @locked
    def stop_repeatability(self) -> None:
        self._rep_abort("operator stopped the repeatability test")

    def export_repeatability(self, path: str) -> None:
        last = getattr(self, "rep_last", None)
        if not last:
            raise UserError("No repeatability results yet")
        export_rep_csv(path, last["samples"], last["meta"], last["summary"])

    @locked
    def set_repeatability_starts(self, left, right) -> None:
        for side, p in (("left", left), ("right", right)):
            ok, why = self.motion.check_target(*p)
            if not ok:
                raise UserError(f"{side} start: {why}")
        rs = self.settings.data["repeatability"]
        rs["left_start"] = {"pan": float(left[0]), "tilt": float(left[1])}
        rs["right_start"] = {"pan": float(right[0]), "tilt": float(right[1])}
        self.settings.save()

    # ============================================================ snapshot
    def snapshot(self) -> dict:
        with self.lock:
            now = time.monotonic()
            m = self.motion.status()
            rem = self.obs.remaining(now) if self.mode == MONITORING else None
            obs_state = self.obs.state
            if self.mode == MONITORING and self.obs_start_after is not None:
                obs_state = "Starting (inspecting fresh frames)"
            if self.mode == MONITORING and obs_state == SWEEP and self.sweep_phase == "dwelling" \
                    and self.sweep_dwell_until:
                rem = ("dwell", max(0.0, self.sweep_dwell_until - now))
            occ = None
            if self.occupancy:
                t = self.storage.totals(self.occupancy["since_ts"], None)
                occ = dict(self.occupancy, estimate=self.occupancy["initial"] + t["ENTER"] - t["EXIT"])
            stop = self.sweep.current() if self.sweep else None
            res = self.latest_result
            return {
                "now": now, "mode": self.mode, "monitoring": self.monitoring,
                "monitor_start_ts": self.monitor_start_ts,
                "obs_state": obs_state, "obs_reason": self.obs.reason, "timer": rem,
                "sweep_stop": stop["name"] if stop else None, "sweep_phase": self.sweep_phase,
                "sweep_note": self.sweep_note,
                "presence": self.presence.count(now),
                "counting": self.counter is not None, "counting_reason": self.counting_reason,
                "session_id": self.session_id,
                "camera": {"opened": self.camera.opened, "error": self.camera.error,
                           "age": self.camera.frame_age(now), "fps": self.camera.fps,
                           "stale": self.camera.stale(now), "size": self.camera.size,
                           "device": self.cfg["camera"].get("device")},
                "vision_fps": self.vision_fps,
                "detector": getattr(self.detector, "description", "?"),
                "face_problems": list(self.faces.problems),
                "motion": m, "jog_blockers": self.jog_blockers(),
                "clock": self.tb.attention, "ntp": self.ntp,
                "storage_fault": self.storage_fault, "history_fault": self.history_fault,
                "pending_events": len(self.pending_events),
                "recent_events": list(self.recent_events)[:12],
                "totals": self.storage.totals(self.monitor_start_ts, None)
                if self.monitor_start_ts else self.storage.totals(),
                "calibration": self.calibration.to_dict() if self.calibration else None,
                "calibration_problem": self.calibration_problem(),
                "view_check": self.last_view_check,
                "view_verified": self.view_verified_settle is not None
                and self.view_verified_settle == self.motion.settled_mono,
                "center": self.settings.center(),
                "selected_track": self.selected_track,
                "tracks": [(t.track_id, t.box, t.label) for t in res.tracks] if res else [],
                "faces": [(f.box, f.label, f.match) for f in res.faces] if res else [],
                "ambiguous": set(res.ambiguous) if res else set(),
                "head": res.head if res is not None and self.selected_track is not None else None,
                "head_status": res.head_status if res else "",
                "infrared": res.infrared if res else None,
                "occupancy": occ,
                "notices": list(self.notices)[:6],
                "enroll": None if self.enroll is None else {
                    "label": self.enroll["label"], "state": self.enroll["state"],
                    "n": len(self.enroll["samples"]), "target": self.enroll["n"],
                    "crops": [c for c, _ in self.enroll["samples"]],
                    "reason": self.enroll.get("reason", "")},
                "rep": None if self.rep is None else {
                    "cycle": self.rep["cycle"], "total": 2 * self.rep["cycles"],
                    "phase": self.rep["phase"], "samples": list(self.rep["samples"])},
                "rep_last": getattr(self, "rep_last", None),
                "recognition": self.recognition_enabled,
                "can_recognize": self.faces.can_recognize,
                "follow": self._follow_snapshot(now),
                "config_problems": motion_config_problems(self.cfg),
                "commissioned": self._commissioned(),
            }

    def _follow_snapshot(self, now: float) -> dict:
        fo = self.follower
        fix = fo.last_fix
        return {
            "label": fo.label,
            "active": self.mode == MONITORING and self.obs.state == FOLLOWING,
            "seen": fo.seen(now),
            "age": None if fo.last_seen_mono is None else now - fo.last_seen_mono,
            "source": fix.source if fix else None,
            "box": fix.box if fix else None,
            "point": (fix.x, fix.y) if fix else None,
            "error": fo.last_error,
            "centered": fo.centered,
            "moving": self.follow_moving,
        }

    def latest_frame(self):
        r = self.latest_result
        return r.frame if r is not None else self.camera.latest()

    # ============================================================ shutdown
    def shutdown(self) -> None:
        with self.lock:
            self._close_counting("shutdown")
            if self.pending_events:
                self._flush_pending()
                if self.pending_events:
                    self._hist("storage", "unsaved", f"{len(self.pending_events)} pending event(s) "
                                                     f"could not be written before shutdown")
            self._hist("app", "shutdown", "Application closing")
            self._running = False
        self.motion.shutdown()
        self.camera.stop()
        try:
            self.storage.end_run(self.run_id, self.tb.ts())
        except Exception:
            pass
        self.storage.close()
