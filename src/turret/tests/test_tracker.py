import numpy as np

from turret.doorway import DoorwayCalibration, DoorwayCounter, DoorwayGeometry
from turret.tracker import ByteTracker, hungarian, iou_matrix


def box(cx, foot_y=500, w=60, h=200, score=0.9):
    return (cx - w / 2, foot_y - h, cx + w / 2, foot_y, score)


def test_hungarian_simple():
    cost = np.array([[1, 0.1], [0.2, 1]])
    assert sorted(hungarian(cost)) == [(0, 1), (1, 0)]


def test_two_people_opposite_directions():
    W = H = 1000
    cal = DoorwayCalibration("c", (0.5, 0.2), (0.5, 0.8), (0.9, 0.5), W, H, 0, False, "cam", 0.02)
    counter = DoorwayCounter(DoorwayGeometry(cal, W, H))
    tr = ByteTracker()
    events = []
    # person A walks right (enters) along y=450, B walks left (exits) along y=700
    for i in range(40):
        t = i * 0.1
        dets = [box(200 + i * 15, 450), box(800 - i * 15, 700)]
        live, amb = tr.update(dets, t)
        for tk in live:
            if tk.track_id in amb:
                continue
            e = counter.update(tk.track_id, tk.foot, t, t)
            if e:
                events.append(e)
    assert sorted(e.direction for e in events) == ["ENTER", "EXIT"]
    assert len({e.track_id for e in events}) == 2


def test_overlap_marks_ambiguous():
    tr = ByteTracker()
    flagged = set()
    for i in range(15):          # two people walk toward each other and overlap
        live, amb = tr.update([box(300 + 10 * i, 500), box(600 - 10 * i, 500)], i * 0.1)
        flagged |= amb
    assert len(flagged) >= 2     # both tracks reported ambiguous while overlapping


def test_iou():
    a = np.array([[0, 0, 10, 10]], dtype=np.float32)
    b = np.array([[5, 0, 15, 10]], dtype=np.float32)
    assert abs(iou_matrix(a, b)[0, 0] - 1 / 3) < 1e-6
