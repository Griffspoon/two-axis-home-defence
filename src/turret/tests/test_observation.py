from turret.observation import (FAULT, IDLE, LOST_HOLD, OCCUPIED, SWEEP, ObservationMachine,
                                PresenceFilter, SweepPlanner)


def run(m, pf, t_end, dt=0.1, seen=lambda t: False, ids=lambda t: [1], t0=0.0, stale=lambda t: False):
    """Drive presence + machine; return (time of first start_sweep, actions)."""
    t = t0
    first = None
    while t <= t_end + 1e-9:
        if seen(t):
            pf.update(t, ids(t))
        else:
            pf.update(t, [])
        acts = m.tick(t, stale=stale(t), present=pf.present(t), last_confirmed=pf.last_confirmed_mono)
        if any(a.kind == "start_sweep" for a in acts) and first is None:
            first = t
        t = round(t + dt, 6)
    return first


def test_hold_10s_from_last_observation():
    m, pf = ObservationMachine(10, 180), PresenceFilter(2, 0.5)
    m.start(-5, True)
    # person visible until t=0 (last confirmed observation at 0.0)
    first = run(m, pf, 15, seen=lambda t: t <= 0.0, t0=-5)
    assert first is not None and abs(first - 10.0) < 0.11


def test_presence_at_8s_cancels_sweep():
    m, pf = ObservationMachine(10, 180), PresenceFilter(2, 0.5)
    m.start(-5, True)
    first = run(m, pf, 20, seen=lambda t: t <= 0.0 or 8.0 <= t <= 20, t0=-5)
    assert first is None
    assert m.state == OCCUPIED


def test_timers_are_or_not_sum():
    m, pf = ObservationMachine(90, 60), PresenceFilter(2, 0.5)
    m.start(-2, True)
    first = run(m, pf, 100, seen=lambda t: t <= 0.0, t0=-2)
    assert abs(first - 60.0) < 0.11


def test_empty_room_idle_timeout():
    m, pf = ObservationMachine(10, 180), PresenceFilter(2, 0.5)
    m.start(0, False)
    assert m.state == IDLE
    first = run(m, pf, 200, dt=0.5)
    assert abs(first - 180.0) < 0.51


def test_one_of_two_leaves_then_stale():
    m, pf = ObservationMachine(10, 180), PresenceFilter(2, 0.5)
    m.start(0, True)
    first = run(m, pf, 5, seen=lambda t: True, ids=lambda t: [1, 2] if t < 2 else [2])
    assert first is None and m.state == OCCUPIED
    acts = m.tick(5.1, stale=True, present=False, last_confirmed=pf.last_confirmed_mono)
    assert m.state == FAULT and acts[0].kind == "cancel_motion"
    assert m.tick(500, present=False) == []          # fault never sweeps


def test_presence_beats_coincident_timer():
    m = ObservationMachine(10, 180)
    m.start(0, True)
    m.tick(1.0, present=False, last_confirmed=0.0)
    assert m.state == LOST_HOLD
    acts = m.tick(10.0, present=True, last_confirmed=10.0)
    assert m.state == OCCUPIED and acts == []


def test_edit_applies_from_original_start():
    m = ObservationMachine(10, 180)
    m.start(0, True)
    m.tick(1.0, present=False, last_confirmed=0.0)
    m.hold_s = 5
    acts = m.tick(5.0, present=False, last_confirmed=0.0)
    assert m.state == SWEEP and acts[0].kind == "start_sweep"


def test_sweep_presence_only_at_settled_viewpoint():
    m = ObservationMachine(10, 1)
    m.start(0, False)
    m.tick(1.0, present=False)
    assert m.state == SWEEP
    assert m.tick(1.5, present=True, at_settled_viewpoint=False) == []
    assert m.state == SWEEP
    acts = m.tick(2.0, present=True, at_settled_viewpoint=True)
    assert m.state == OCCUPIED and acts[0].kind == "hold_here"


def test_presence_filter_two_consecutive_frames():
    pf = PresenceFilter(2, 0.5)
    pf.update(0.0, [1])
    assert not pf.present(0.0)
    pf.update(0.1, [1])
    assert pf.present(0.1)
    pf.update(0.2, [])
    assert pf.present(0.6) and not pf.present(0.61)


def test_sweep_planner_nearest_and_pingpong():
    stops = [{"pan": p, "name": str(p), "tilt": 0, "dwell_s": 1} for p in (-60, -20, 20, 60)]
    sp = SweepPlanner(stops)
    assert sp.begin(15)["pan"] == 20
    seq = [sp.advance()["pan"] for _ in range(6)]
    assert seq == [60, 20, -20, -60, -20, 20]
    sp2 = SweepPlanner(stops)
    assert sp2.begin(0)["pan"] == -20          # tie -> route order
