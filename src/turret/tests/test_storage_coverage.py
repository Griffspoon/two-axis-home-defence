import csv

import pytest

from turret.coverage import compute_coverage
from turret.storage import Storage, StorageError


def ev(eid, track=1, n=1, ts=1000.0, d="ENTER"):
    return {"event_id": eid, "session_id": "s1", "track_id": track, "transition_number": n,
            "ts": ts, "direction": d, "optional_label": None, "calibration_id": "c1"}


def test_retry_restart_export(tmp_path):
    db = tmp_path / "t.db"
    s = Storage(db, fail_event_writes=1)
    run, _ = s.start_run(0.0, "test")
    e = ev("e1")
    with pytest.raises(StorageError):
        s.commit_event(e, 1.0)
    assert s.commit_event(e, 2.0) == "committed"           # same key reused
    assert s.commit_event(e, 3.0) == "duplicate"
    assert s.commit_event(dict(e, event_id="other"), 3.0) == "duplicate"   # unique triple
    s.close()
    s2 = Storage(db)
    s2.start_run(10.0, "test")
    out = tmp_path / "ev.csv"
    assert s2.export_events_csv(str(out)) == 1
    rows = list(csv.reader(open(out)))
    assert len(rows) == 2 and rows[1][0] == "e1"


def test_export_order(tmp_path):
    s = Storage(tmp_path / "t.db")
    s.commit_event(ev("b", track=2, ts=5.0), 0)
    s.commit_event(ev("a", track=1, ts=5.0), 0)
    s.commit_event(ev("c", track=3, ts=1.0, d="EXIT"), 0)
    assert [r["event_id"] for r in s.events()] == ["c", "a", "b"]
    assert s.totals() == {"ENTER": 2, "EXIT": 1}


def test_coverage_60_minutes():
    t0 = 0.0
    ivs = [
        {"state": "covered", "reason": "counting", "start_ts": t0, "end_ts": t0 + 15 * 60, "run_id": "r1"},
        {"state": "paused", "reason": "manual takeover", "start_ts": t0 + 15 * 60,
         "end_ts": t0 + 50 * 60, "run_id": "r1"},
    ]
    rep = compute_coverage(ivs, t0, t0 + 3600, now_ts=t0 + 7200)
    assert rep["covered_pct"] == pytest.approx(25.0)
    assert rep["covered_s"] + rep["paused_s"] + rep["unknown_s"] == pytest.approx(3600)
    assert rep["unknown_s"] == pytest.approx(600)


def test_no_coverage_flag():
    rep = compute_coverage([], 0, 100, now_ts=200)
    assert rep["no_coverage"] and rep["unknown_s"] == 100


def test_unclean_restart_closes_at_checkpoint(tmp_path):
    db = tmp_path / "t.db"
    s = Storage(db)
    run1, _ = s.start_run(0.0, "t")
    s.coverage_transition(run1, "covered", "counting", 0.0, "c1", "s1")
    s.checkpoint(run1, 100.0)
    s.close()                                   # crash: no end_run
    s = Storage(db)
    run2, recovered = s.start_run(500.0, "t")
    assert recovered and recovered[0]["run_id"] == run1
    s.coverage_transition(run2, "paused", "monitoring not started", 500.0, None, None)
    rep = compute_coverage(s.coverage_intervals(0, 600), 0, 600, now_ts=600, current_run_id=run2)
    assert rep["covered_s"] == pytest.approx(100)
    assert rep["unknown_s"] == pytest.approx(400)      # outage is not watched time
    assert rep["paused_s"] == pytest.approx(100)


def test_history_export_range(tmp_path):
    s = Storage(tmp_path / "t.db")
    s.add_history(10, "mode", "manual takeover", "Sweep stopped - operator selected Manual")
    s.add_history(20, "controller", "fault", "controller connection lost")
    s.add_history(99, "app", "x", "outside")
    out = tmp_path / "d.csv"
    assert s.export_history_csv(str(out), 0, 50) == 2
    rows = list(csv.reader(open(out)))
    assert rows[1][4] == "manual takeover" and rows[2][3] == "controller"
