import time

import pytest

from turret.config import DEFAULT_CONFIG, deep_merge
from turret.motion import MotionController
from turret import simulator


def make_cfg(**pan_homing):
    h = {"search_dir": -1, "max_search_deg": 200, "timeout_s": 60, "release_allowance_deg": 10,
         "search_speed_deg_s": 120, "fine_speed_deg_s": 40}
    h.update(pan_homing)
    return deep_merge(DEFAULT_CONFIG, {
        "controller": {"port": "SIM", "boot_wait_s": 3},
        "motion": {"goto_speed_deg_s": 120},
        "axes": {"pan": {"min_deg": -170, "max_deg": 170, "homing": h},
                 "tilt": {"min_deg": -45, "max_deg": 60,
                          "homing": {"search_dir": 1, "max_search_deg": 120, "timeout_s": 60,
                                     "release_allowance_deg": 10, "search_speed_deg_s": 120,
                                     "fine_speed_deg_s": 40}}}})


def connected(cfg):
    m = MotionController(cfg)
    done = []
    m.on_job_done = lambda k, ok, msg: done.append((k, ok, msg))
    r = []
    m.connect_async("SIM", lambda ok, msg: r.append(ok))
    t0 = time.time()
    while not r and time.time() - t0 < 5:
        time.sleep(0.02)
    assert r == [True]
    return m, done


def wait(done, n=1, timeout=30):
    t0 = time.time()
    while len(done) < n and time.time() - t0 < timeout:
        time.sleep(0.02)
    return done[-1]


def test_home_center_step_and_limits():
    m, done = connected(make_cfg())
    tok = m.acquire("test")
    assert m.request_home(tok, then_center=(10, 5))[0]
    k, ok, msg = wait(done)
    assert ok and m.pos == {"pan": 10, "tilt": 5} and m.referenced_all()
    sim = simulator.SimMarlin.last_instance
    # the Hall edge is approached from the same side every time
    assert sim.phys["X"] == pytest.approx(10 + 2.5 - 0.2, abs=0.25)
    ok, _ = m.request_goto(tok, 170, 5)
    wait(done, 2)
    assert m.limit_flag["pan"] == "max"
    assert not m.request_goto(tok, 171, 5)[0]                # outside limits refused
    m.request_step(tok, "pan", 1, 5)
    assert wait(done, 3)[2] == "blocked at travel limit"
    m.shutdown()


def test_stale_owner_rejected():
    m, done = connected(make_cfg())
    old = m.acquire("auto")
    new = m.acquire("manual")
    assert not m.request_home(old)[0]
    assert m.request_home(new)[0]
    wait(done)
    m.shutdown()


def test_stuck_hall_input_fails_without_center():
    m, done = connected(make_cfg())
    simulator.SimMarlin.last_instance.zone = 400       # input always active = stuck
    tok = m.acquire("t")
    m.request_home(tok, then_center=(0, 0))
    k, ok, msg = wait(done)
    assert not ok and "still active" in msg
    assert not m.referenced_all() and m.stationary_pose() is None
    m.shutdown()


def test_never_triggers():
    m, done = connected(make_cfg(max_search_deg=20))
    tok = m.acquire("t")
    m.request_home(tok, then_center=(0, 0))
    k, ok, msg = wait(done)
    assert not ok and "never triggered" in msg
    m.shutdown()


def test_hold_jog_stops_without_heartbeat():
    m, done = connected(make_cfg())
    tok = m.acquire("t")
    m.request_home(tok)
    wait(done)
    start = m.pos["pan"]
    m.hold_press(tok, "pan", 1, 15)
    time.sleep(1.0)                    # no heartbeats -> at most one segment
    assert m.pos["pan"] - start <= 15 * 0.2 + 1e-6
    m.shutdown()


def test_reset_is_fault():
    m, done = connected(make_cfg())
    tok = m.acquire("t")
    m.request_home(tok)
    wait(done)
    simulator.SimMarlin.last_instance.reset()
    time.sleep(0.5)
    assert m.fault and not m.referenced_all() and not m.can_move()
    m.shutdown()
