import pytest

from turret.doorway import (CalibrationError, DoorwayCalibration, DoorwayCounter, DoorwayGeometry,
                            validate_points)

W, H = 1000, 1000


def make_counter(band=0.02):
    # vertical doorway line x=500 from y=300..700; inside is to the right (x > 500)
    cal = DoorwayCalibration("c1", (0.5, 0.3), (0.5, 0.7), (0.8, 0.5), W, H, 0, False, "cam", band)
    return DoorwayCounter(DoorwayGeometry(cal, W, H), confirm_frames=2, gap_s=0.5)


def feed(counter, tid, xs, y=500, t0=0.0, dt=0.1):
    events = []
    t = t0
    for x in xs:
        e = counter.update(tid, (x, y), t, 1000.0 + t)
        if e:
            events.append(e)
        t += dt
    return events, t


def test_example_track_12():
    c = make_counter()
    # outside twice, band, inside twice
    ev, t = feed(c, 12, [400, 420, 500, 600, 620])
    assert len(ev) == 1 and ev[0].direction == "ENTER"
    assert ev[0].ts == pytest.approx(1000.0 + 0.3)     # first inside observation
    more, t = feed(c, 12, [650] * 100, t0=t)
    assert more == []
    back, _ = feed(c, 12, [520, 480, 400, 380], t0=t)
    assert [e.direction for e in back] == ["EXIT"]
    assert back[0].transition_number == 2


def test_stand_on_line_then_out():
    c = make_counter()
    ev, t = feed(c, 1, [300, 320, 600, 620, 640])
    ev2, t = feed(c, 1, [500] * 40, t0=t)          # standing in the band adds nothing
    ev3, _ = feed(c, 1, [300, 280], t0=t)
    assert [e.direction for e in ev + ev2 + ev3] == ["ENTER", "EXIT"]


def test_past_extended_endpoint_no_event():
    c = make_counter()
    ev, _ = feed(c, 2, [300, 320, 600, 620], y=900)  # crosses x=500 below the doorway segment
    assert ev == []
    assert c.state_of(2) == "INSIDE"                 # side still updated


def test_appear_and_vanish_in_band():
    c = make_counter()
    ev, _ = feed(c, 3, [600, 610, 505, 499])
    assert ev == []


def test_single_opposite_observation_not_enough():
    c = make_counter()
    ev, _ = feed(c, 4, [300, 320, 600, 300, 320])
    assert ev == []


def test_gap_discards_side():
    c = make_counter()
    feed(c, 5, [300, 320])
    ev, _ = feed(c, 5, [600, 620], t0=5.0)           # long gap -> new baseline inside
    assert ev == []


def test_ambiguity_discards_pending():
    c = make_counter()
    _, t = feed(c, 6, [300, 320, 600])
    c.discard_pending([6])
    ev, _ = feed(c, 6, [620, 640], t0=t)
    assert ev == []


def test_validate_points():
    with pytest.raises(CalibrationError):
        validate_points((100, 100), (101, 101), (300, 300), 720, 0.02)
    with pytest.raises(CalibrationError):
        validate_points((100, 100), (300, 100), (200, 102), 720, 0.02)
    validate_points((100, 100), (300, 100), (200, 300), 720, 0.02)


def test_inside_sign_follows_inside_point():
    cal = DoorwayCalibration("c", (0.5, 0.3), (0.5, 0.7), (0.2, 0.5), W, H, 0, False, "cam", 0.02)
    c = DoorwayCounter(DoorwayGeometry(cal, W, H))
    ev, _ = feed(c, 1, [700, 680, 400, 380])           # moving left = moving inside
    assert [e.direction for e in ev] == ["ENTER"]


def test_compatibility():
    cal = DoorwayCalibration("c", (0.5, 0.3), (0.5, 0.7), (0.2, 0.5), 1280, 720, 0, False, "index:0")
    assert cal.compatible_with(1280, 720, 0, False, "index:0") is None
    assert cal.compatible_with(1920, 1080, 0, False, "index:0")
    assert cal.compatible_with(1280, 720, 180, False, "index:0")
    assert cal.compatible_with(1280, 720, 0, True, "index:0")
