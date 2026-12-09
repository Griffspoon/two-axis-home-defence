"""End-to-end run of the application core (no GUI) with the simulated controller,
a synthetic camera and a scripted person detector."""
import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest

import turret.app as appmod
from turret.camera import Frame

APP_DIR = Path(__file__).resolve().parents[1]


class FakeCamera:
    def __init__(self, cfg, tb, history=None):
        self.tb = tb
        self.cfg = cfg
        self._cv = threading.Condition()
        self._latest = None
        self._seq = 0
        self.opened = False
        self.error = None
        self.fps = 20.0
        self.size = None
        self.last_frame_mono = None
        self.unplugged = False
        self._running = False
        rng = np.random.default_rng(0)
        self.img = rng.integers(0, 255, (480, 640, 3)).astype(np.uint8)

    def start(self):
        self._running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while self._running:
            time.sleep(0.05)
            if self.unplugged:
                self.opened = False
                continue
            now = time.monotonic()
            self._seq += 1
            with self._cv:
                self._latest = Frame(self._seq, now, self.tb.ts(now), self.img)
                self.size = (640, 480)
                self.opened = True
                self.last_frame_mono = now
                self._cv.notify_all()

    def stop(self):
        self._running = False

    def restart(self):
        pass

    def latest(self):
        return self._latest

    def wait_newer(self, seq, timeout):
        with self._cv:
            if self._latest is None or self._latest.seq <= seq:
                self._cv.wait(timeout)
            f = self._latest
            return f if f is not None and f.seq > seq else None

    def mark_taken(self):
        pass

    def frame_age(self, now):
        return None if self.last_frame_mono is None else now - self.last_frame_mono

    def stale(self, now):
        a = self.frame_age(now)
        return a is None or a > 1.0


class ScriptedDetector:
    description = "scripted"

    def __init__(self):
        self.x = None          # foot x of one person; None = nobody

    def detect(self, image):
        if self.x is None:
            return []
        return [(self.x - 30, 150, self.x + 30, 350, 0.9)]


def wait_for(cond, timeout=20, step=0.05):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(step)
    return False


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setattr(appmod, "CameraWorker", FakeCamera)
    cfg = {
        "camera": {"device": 0, "settle_s": 0.2},
        "controller": {"port": "SIM", "boot_wait_s": 3.0},
        "axes": {
            "pan": {"min_deg": -150, "max_deg": 150,
                    "homing": {"search_dir": -1, "max_search_deg": 200, "timeout_s": 60,
                               "release_allowance_deg": 10, "search_speed_deg_s": 120,
                               "fine_speed_deg_s": 40}},
            "tilt": {"min_deg": -40, "max_deg": 60,
                     "homing": {"search_dir": 1, "max_search_deg": 120, "timeout_s": 60,
                                "release_allowance_deg": 10, "search_speed_deg_s": 120,
                                "fine_speed_deg_s": 40}}},
        "motion": {"goto_speed_deg_s": 120},
        "homing_commissioned": True,
        "coverage": {"checkpoint_s": 1.0},
    }
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    (tmp_path / "settings.json").write_text(json.dumps({"center": {"pan": 0, "tilt": 0},
                                                        "hold_s": 1, "idle_s": 2}))
    c = appmod.AppCore(tmp_path, APP_DIR)
    det = ScriptedDetector()
    c.pipeline.detector = det
    c._det = det
    yield c
    c.shutdown()


def test_full_flow(core):
    # commissioned cold start with both devices present -> automatic home and center
    assert wait_for(lambda: core.mode == appmod.STANDBY and core.motion.stationary_pose() is not None,
                    timeout=30), core.snapshot()["notices"]
    assert core.motion.stationary_pose() == (0, 0)

    # calibrate a vertical doorway at x=320, inside to the right
    f = core.latest_frame()
    core.save_doorway_view(f, (320, 100), (320, 400), (500, 250))
    core.start_monitoring()
    assert wait_for(lambda: core.counter is not None, timeout=10), core.counting_reason

    # one person walks in: outside, band, inside
    det = core._det
    for x in range(200, 450, 8):
        det.x = x
        time.sleep(0.08)
    assert wait_for(lambda: core.storage.totals()["ENTER"] == 1, timeout=5)
    # standing inside adds nothing
    time.sleep(0.6)
    assert core.storage.totals() == {"ENTER": 1, "EXIT": 0}

    # manual takeover pauses counting and is recorded
    core.take_manual()
    assert core.counter is None and core.counting_reason == "manual takeover"
    assert wait_for(lambda: not core.jog_blockers(), timeout=5), core.jog_blockers()
    core.manual_step("pan", 1, 5)
    assert wait_for(lambda: core.motion.stationary_pose() == (5, 0), timeout=5)
    det.x = None
    core.resume_automatic()
    time.sleep(1.5)
    assert core.counter is None and "doorway" in core.counting_reason   # away from doorway view
    hist = core.storage.history()
    assert any(h["event_type"] == "manual takeover" for h in hist)

    # empty room -> sweep is refused (no route) and the camera keeps holding
    time.sleep(2.5)
    assert core.obs.state in ("Idle watch",)

    # coverage shows the covered period
    now = core.tb.ts()
    rep = core.coverage_report(now - 120, now)
    assert rep["covered_s"] > 0.5 and rep["totals"]["ENTER"] == 1


def test_camera_loss_pauses_counting(core):
    assert wait_for(lambda: core.mode == appmod.STANDBY and core.motion.stationary_pose() is not None,
                    timeout=30)
    core.save_doorway_view(core.latest_frame(), (320, 100), (320, 400), (500, 250))
    core.start_monitoring()
    assert wait_for(lambda: core.counter is not None, timeout=10)
    core.camera.unplugged = True
    assert wait_for(lambda: core.counter is None, timeout=3)
    assert core.counting_reason == "stale video"
    core.camera.unplugged = False
    time.sleep(1.5)
    # after recovery the view must be confirmed again before counting resumes
    assert core.counter is None and "verified" in core.counting_reason
    core.confirm_view()
    assert wait_for(lambda: core.counter is not None, timeout=5)
