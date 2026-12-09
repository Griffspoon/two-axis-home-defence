"""Face follow: angle maths, corrections, state machine, and a closed loop
against the simulated controller with a synthetic face fixed in the room."""
import json
import math
import time
from pathlib import Path

import numpy as np
import pytest

import turret.app as appmod
from turret.config import DEFAULT_CONFIG
from turret.follow import FaceFollower, TargetFix, find_target, pixel_error_deg
from turret.observation import FOLLOWING, LOST_HOLD, OCCUPIED, ObservationMachine
from turret.pipeline import FaceInfo, TrackInfo

from test_app_integration import FakeCamera, ScriptedDetector, wait_for

APP_DIR = Path(__file__).resolve().parents[1]
CFG = dict(DEFAULT_CONFIG["follow"])
LIMITS = {"pan": (-150.0, 150.0), "tilt": (-40.0, 60.0)}


def fix_at(x, y, w=640, h=480, t=1.0):
    return TargetFix(x, y, w, h, t, "face", (x - 10, y - 10, 20, 20))


def test_pixel_error_centre_and_edges():
    assert pixel_error_deg(320, 240, 640, 480, 60) == pytest.approx((0.0, 0.0))
    ex, ey = pixel_error_deg(640, 0, 640, 480, 60)
    assert ex == pytest.approx(30.0)                     # right edge = half the hfov
    vfov = math.degrees(2 * math.atan(math.tan(math.radians(30)) * 480 / 640))
    assert ey == pytest.approx(vfov / 2)                 # top edge, + = above centre


def test_deadband_gain_cap_and_limits():
    f = FaceFollower(dict(CFG, hfov_deg=60, gain=0.5, deadband_deg=1.5, max_step_deg=5))
    assert f.correction(fix_at(322, 238), (0, 0), LIMITS) is None and f.centered
    ex, _ = pixel_error_deg(400, 240, 640, 480, 60)
    p, t = f.correction(fix_at(400, 240, t=2.0), (10, 5), LIMITS)
    assert p == pytest.approx(10 + 0.5 * ex) and t == 5          # tilt inside dead band: untouched
    p, t = f.correction(fix_at(639, 240, t=3.0), (0, 0), LIMITS)
    assert p == pytest.approx(5.0)                                 # capped at max_step_deg
    # pinned at the travel limit -> no move, and never pushed backwards
    assert f.correction(fix_at(639, 240, t=4.0), (149.5, 0), LIMITS) is None
    # pan_dir flips the direction
    g = FaceFollower(dict(CFG, hfov_deg=60, pan_dir=-1))
    p, _ = g.correction(fix_at(400, 240), (0, 0), LIMITS)
    assert p < 0


def test_fresh_fix_only_after_settle_and_once():
    f = FaceFollower(dict(CFG, settle_s=0.1))
    f.last_fix = fix_at(400, 240, t=10.05)
    assert f.fresh_fix(10.0) is None                 # captured before the head settled
    f.last_fix = fix_at(400, 240, t=10.2)
    assert f.fresh_fix(10.0) is not None
    f.correction(f.last_fix, (0, 0), LIMITS)
    assert f.fresh_fix(10.0) is None                 # already acted on


class _Res:
    def __init__(self, faces, tracks=(), fresh=True, mono=5.0):
        class F:
            pass
        self.frame = F()
        self.frame.image = np.zeros((480, 640, 3), np.uint8)
        self.frame.mono = mono
        self.faces = list(faces)
        self.face_rows = [] if fresh else None
        self.tracks = list(tracks)
        self.ambiguous = set()


def test_find_target_face_then_body_fallback():
    face = FaceInfo((100, 50, 40, 40), 0.9, "Alex", 0.6)
    other = FaceInfo((400, 50, 40, 40), 0.9, None, 0.1)
    fx = find_target(_Res([other, face]), "Alex")
    assert (fx.x, fx.y, fx.source) == (120, 70, "face")
    assert find_target(_Res([face], fresh=False), "Alex", use_body_fallback=False) is None
    body = TrackInfo(3, (300, 100, 380, 400), (340, 400), 0.9, "Alex")
    fx = find_target(_Res([], [body], fresh=False), "Alex")
    assert fx.source == "body" and fx.x == 340 and fx.y == pytest.approx(136)


def test_observation_follow_transitions():
    m = ObservationMachine(hold_s=10, idle_s=180)
    m.start(0.0, False)
    acts = m.tick(1.0, target_seen=True, last_target=1.0)
    assert m.state == FOLLOWING and acts[0].kind == "start_follow"
    assert m.tick(2.0, target_seen=True, last_target=2.0) == []
    acts = m.tick(5.0, target_seen=False, last_target=3.0)
    assert m.state == LOST_HOLD and acts[0].kind == "end_follow"
    acts = m.tick(12.9, last_confirmed=None)
    assert not acts                                       # hold timed from last sighting (3.0)
    acts = m.tick(13.1)
    assert acts and acts[0].kind == "start_sweep"
    m.tick(14.0, target_seen=True, last_target=14.0)
    assert m.state == FOLLOWING                           # sweep interrupted by the target
    m.tick(20.0, present=True, target_seen=False, last_target=14.0)
    assert m.state == OCCUPIED                            # someone else still in view


# ---------------------------------------------------------------- closed loop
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
        "follow": {"hfov_deg": 60.0, "lost_s": 0.6, "speed_deg_s": 90.0},
    }
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    (tmp_path / "settings.json").write_text(json.dumps({"center": {"pan": 0, "tilt": 0},
                                                        "hold_s": 1, "idle_s": 2}))
    c = appmod.AppCore(tmp_path, APP_DIR)
    c.pipeline.detector = ScriptedDetector()
    yield c
    c.shutdown()


def install_virtual_face(core, world):
    """Replace the vision step: a face labelled 'Alex' sits at room angles
    world['pan'], world['tilt'] (None = nobody); its pixel position follows the
    simulator's true physical head angle through the same pinhole model."""
    from turret.simulator import SimMarlin
    orig = core.pipeline.process
    hfov = 60.0

    def process(frame, selected_track=None, recognition=False, find_faces=False):
        res = orig(frame, selected_track, False, False)
        res.face_rows = []
        res.faces = []
        sim = SimMarlin.last_instance
        if world["pan"] is None or sim is None:
            return res
        h, w = frame.image.shape[:2]
        fx = (w / 2) / math.tan(math.radians(hfov / 2))
        vfov = math.degrees(2 * math.atan(math.tan(math.radians(hfov / 2)) * h / w))
        fy = (h / 2) / math.tan(math.radians(vfov / 2))
        pan, tilt = sim.phys["X"], sim.phys["Y"]
        dp, dt = world["pan"] - pan, world["tilt"] - tilt
        if abs(dp) >= hfov / 2 or abs(dt) >= vfov / 2:
            return res
        px = w / 2 + fx * math.tan(math.radians(dp))
        py = h / 2 - fy * math.tan(math.radians(dt))
        res.faces = [FaceInfo((px - 20, py - 20, 40, 40), 0.95, "Alex", 0.7)]
        return res

    core.pipeline.process = process


def test_closed_loop_keeps_face_centred(core, monkeypatch):
    assert wait_for(lambda: core.mode == appmod.STANDBY and core.motion.stationary_pose()
                    is not None, timeout=30), core.snapshot()["notices"]
    monkeypatch.setattr(type(core.faces), "can_recognize", property(lambda self: True))
    monkeypatch.setattr(core.storage, "template_counts", lambda: {"Alex": 5})
    world = {"pan": 18.0, "tilt": 9.0}
    install_virtual_face(core, world)
    core.set_follow_target("Alex")
    core.start_monitoring()

    from turret.simulator import SimMarlin

    def near(p, t, tol=2.0):
        # the face is placed by the head's true physical angle, which differs from the
        # logical (Hall-edge referenced) angle by the trigger-zone offset
        phys = SimMarlin.last_instance.phys
        return (core.motion.stationary_pose() is not None
                and abs(phys["X"] - p) <= tol and abs(phys["Y"] - t) <= tol)

    assert wait_for(lambda: core.obs.state == FOLLOWING, timeout=10), core.obs.state
    assert wait_for(lambda: near(18, 9), timeout=15), SimMarlin.last_instance.phys
    assert core.counting_reason.startswith("following")

    # the person walks to the left: the head follows
    world["pan"], world["tilt"] = -10.0, 2.0
    assert wait_for(lambda: near(-10, 2), timeout=20), SimMarlin.last_instance.phys
    snap = core.snapshot()["follow"]
    assert snap["label"] == "Alex" and snap["active"]

    # they leave the view: lost-person hold, then (no route) back to Idle watch
    world["pan"] = None
    assert wait_for(lambda: core.obs.state in (LOST_HOLD, "Idle watch"), timeout=5), core.obs.state
    hist = [h["event_type"] for h in core.storage.history()]
    assert "target acquired" in hist and "target lost" in hist

    core.set_follow_target(None)
    assert core.settings.data["follow"]["label"] is None
