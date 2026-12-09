import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from doorway.counting import Event
from doorway.media import Frame
from doorway.monitor import Monitor
from doorway.ownership import exclusive
from doorway.storage import DOORWAY_LINE, SCHEMA, SECOND, Store, parse_utc, utc_text


BASE = 1_700_000_000
BOX = (30, 10, 60, 85)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.m = Monitor(self.store, 0, BASE)
        self.image = np.full((100, 100, 3), 32, np.uint8)
        self.m.start(self.frame(0), [], 0)

    def frame(self, t, epoch=0, signature="test"):
        return Frame(round(100*t), epoch, t, self.image, signature)

    def feed(self, t, boxes=(), **kwargs):
        return self.m.process(self.frame(t, **kwargs), boxes, t, BASE+t)

    def arrive(self):
        self.feed(.1, [BOX])
        self.feed(.2, [BOX])

    def test_visible_count_and_capture_timestamps(self):
        self.arrive()
        self.assertEqual(self.m.visible_count, 1)
        self.assertEqual(next(self.store.latest())["timestamp_us"], BASE*SECOND+100_000)
        for t in [.3, .8, 1.31]:
            self.feed(t)
        self.assertEqual(self.m.visible_count, 0)
        self.assertEqual(self.store.totals(), {"ENTER": 1, "EXIT": 1})
        self.assertEqual(next(self.store.latest())["timestamp_us"], BASE*SECOND+300_000)
        self.m.pause(1.4, "Operator paused monitoring")
        self.assertIsNone(self.m.visible_count)

    def test_stale_and_restart_never_finish_an_old_disappearance(self):
        self.arrive()
        old_id = self.m.counter.session_id
        self.feed(.3)
        self.m.tick(1.4, BASE+1.4)
        self.assertFalse(self.m.active)
        self.feed(1.45)
        with self.assertRaises(ValueError):
            self.m.start(self.frame(.3), [], 1.45)
        self.m.start(self.frame(1.45), [], 1.45)
        self.feed(1.55)
        self.assertNotEqual(self.m.counter.session_id, old_id)
        self.assertEqual(self.store.totals(), {"ENTER": 1})
        intervals = self.store.coverage(BASE*SECOND, self.m.utc(1.6))
        self.assertIn("Unknown", [r.state for r in intervals])

    def test_pause_and_shutdown_never_flush_missing_tracks(self):
        self.arrive()
        self.feed(.3)
        self.m.pause(.4, "Operator paused monitoring")
        self.feed(.95)
        self.m.start(self.frame(1), [BOX], 1)
        self.feed(1.1, [BOX])
        self.feed(1.2)
        self.m.close(1.4)
        self.assertEqual(self.store.totals(), {"ENTER": 1})

    def test_scene_change_and_camera_identity_or_epoch_change(self):
        self.arrive()
        self.image = np.full_like(self.image, 200)
        self.feed(.3)
        self.assertFalse(self.m.active)
        self.assertIn("Lighting", self.m.reason)
        self.m.start(self.frame(.4), [BOX], .4)
        self.feed(.5, [BOX], epoch=1)
        self.assertFalse(self.m.active)
        self.m.start(self.frame(.6, epoch=1), [BOX], .6)
        self.feed(.7, epoch=1, signature="another camera")
        self.assertFalse(self.m.active)
        self.assertEqual(self.store.totals(), {"ENTER": 1})

    def test_ambiguous_period_is_a_coverage_gap(self):
        self.arrive()
        self.feed(.3, [BOX, (35,12,65,85)])
        self.assertFalse(self.m.covered)
        self.assertIsNone(self.m.visible_count)
        self.feed(.4, [BOX])
        self.feed(.5, [BOX, (75,12,95,85)])
        self.feed(.6, [BOX, (75,12,95,85)])
        self.assertTrue(self.m.covered)
        self.assertEqual(self.m.visible_count, 2)
        self.assertEqual(self.store.totals(), {"ENTER": 1})
        rows = self.store.coverage(self.m.utc(.2), self.m.utc(.5))
        self.assertEqual([r.state for r in rows], ["Covered", "Paused"])

    def test_clock_jump_is_a_gap_and_requires_deliberate_restart(self):
        self.arrive()
        self.m.tick(.5, BASE+20)
        self.assertFalse(self.m.clock_ok)
        self.assertFalse(self.m.active)
        self.m.check_clock(.6, BASE+20)
        self.assertTrue(self.m.clock_ok)
        self.assertFalse(self.m.active)
        items = self.store.coverage(self.m.utc(.6)-5*SECOND, self.m.utc(.6))
        self.assertEqual([i.state for i in items], ["Unknown"])

    def test_lost_hold_and_exit_delay_are_independent(self):
        self.arrive()
        for t in [.3, .5, .71]:
            self.feed(t)
        self.assertEqual(self.m.phase, "Lost-person hold")
        self.m.settings["lost_hold_seconds"] = .75
        self.feed(1)
        self.assertEqual(self.m.phase, "Idle watch")
        self.assertEqual(self.store.totals(), {"ENTER": 1})
        self.feed(1.31)
        self.assertEqual(self.store.totals(), {"ENTER": 1, "EXIT": 1})

    def test_retries_after_failed_or_uncertain_exit_commit(self):
        self.arrive()
        self.feed(.3)
        self.feed(.75)
        record = self.store.record
        def uncertain(events, when=None):
            record(events, when)
            raise sqlite3.OperationalError("simulated lost commit response")
        with patch.object(self.store, "record", uncertain):
            self.feed(1.31)
        key = self.m.pending[0].event_id
        self.assertFalse(self.m.active)
        self.assertTrue(self.m.storage_error)
        self.m.retry_storage(1.6)
        self.assertEqual(self.store.totals(), {"ENTER": 1, "EXIT": 1})
        self.assertEqual(next(self.store.latest())["event_id"], key)
        self.assertEqual(self.m.pending, [])
        self.assertFalse(self.m.active)

    def test_failed_event_and_history_write(self):
        self.feed(.1, [BOX])
        with patch.object(self.store, "record", side_effect=sqlite3.OperationalError("disk full")):
            self.feed(.2, [BOX])
        self.assertEqual(self.store.totals(), {})
        self.assertEqual(len(self.m.pending), 1)
        self.m.retry_storage(.7)
        self.assertEqual(self.store.totals(), {"ENTER": 1})
        intervals = self.store.coverage(BASE*SECOND, self.m.utc(.8))
        self.assertEqual(sum(r.enter for r in intervals if r.state == "Covered"), 1)
        with patch.object(self.store, "diagnostic", side_effect=sqlite3.OperationalError("history failed")):
            self.m.note(.8, "Camera", "Unavailable", "test")
        self.assertIn("history failed", self.m.storage_error)


class PersistenceTests(unittest.TestCase):
    def test_crash_restart_clipping_csv_filters_and_exact_totals(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "database.sqlite3"
            db = Store(path)
            start = BASE*SECOND
            minute = 60*SECOND
            db.transition(start, "run", "sess", "Covered", "verified")
            e = Event("one", "sess", 1, 1, start+minute, "ENTER")
            db.record([e, e], start+10*minute)
            db.transition(start+15*minute, "run", None, "Paused", "manual pause")
            db.record([], start+50*minute)
            db.db.close()  # abrupt termination between checkpoints
            db = Store(path)
            self.addCleanup(db.db.close)
            try:
                self.assertEqual(db.recover(), 1)
                rows = db.coverage(start, start+60*minute)
                self.assertEqual([(r.state, r.seconds) for r in rows],
                                 [("Covered",900), ("Paused",2100), ("Unknown",600)])
                self.assertEqual(sum(r.enter for r in rows), 1)
                clipped = db.coverage(start+14*minute, start+16*minute)
                self.assertEqual([r.seconds for r in clipped], [60,60])
                for kind, count in [("Events",1), ("Coverage",3), ("Diagnostics",1)]:
                    out = Path(folder) / f"{kind}.csv"
                    db.export(out, kind, start, start+60*minute, "Coverage", "Paused")
                    with out.open(encoding="utf-8-sig", newline="") as f:
                        records = list(csv.DictReader(f))
                    self.assertEqual(len(records), count)
                    if kind == "Coverage":
                        self.assertEqual(sum(int(r["enter"]) for r in records), 1)
                        self.assertEqual(sum(float(r["duration_seconds"]) for r in records), 3600)
                self.assertEqual(parse_utc(utc_text(e.timestamp_us)), e.timestamp_us)
            finally:
                db.db.close()

    def test_second_writer_is_rejected_and_lock_is_reusable(self):
        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder) / "writer.lock"
            with exclusive(lock, "busy"):
                with self.assertRaises(OSError):
                    with exclusive(lock, "busy"):
                        self.fail("second writer opened")
            with exclusive(lock, "busy"):
                self.assertTrue(lock.exists())

    def test_version_one_history_and_settings_survive_upgrade_without_mixing_counts(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "records.sqlite3"
            old = sqlite3.connect(path)
            old.executescript(SCHEMA)
            start = BASE * SECOND
            with old:
                old.execute("INSERT INTO calibration VALUES ('original','usb','[]',X'0102')")
                old.execute("""UPDATE setup SET settings='{"camera_id":"usb","dead_band_fraction":0.03}',
                    calibration_id='original'""")
                old.execute("INSERT INTO events VALUES ('a','old-session',1,1,?,'ENTER','original')", (start+1,))
                old.execute("""INSERT INTO coverage(run_id,start_us,verified_us,state,reason,calibration_id)
                    VALUES ('old-run',?,?,'Covered','Verified doorway','original')""", (start, start+5*SECOND))
            old.close()
            db = Store(path)
            try:
                self.assertEqual(db.db.execute("PRAGMA user_version").fetchone()[0], 3)
                self.assertEqual(db.settings()["camera_id"], "usb")
                self.assertEqual(db.settings()["out_of_view_seconds"], 1)
                self.assertNotIn("dead_band_fraction", db.settings())
                db.save_settings(dict(db.settings(), lost_hold_seconds=8))
                self.assertEqual(json.loads(db.db.execute("SELECT settings FROM setup").fetchone()[0])
                                 ["dead_band_fraction"], .03)
                self.assertEqual(db.recover(), 1)
                db.transition(start+10*SECOND, "run", "new-session", "Covered", "Fresh view")
                db.record([Event("b", "new-session", 1, 1, start+11*SECOND, "EXIT")], start+12*SECOND)
                self.assertEqual(db.totals(), {"EXIT": 1})
                self.assertEqual(db.totals(DOORWAY_LINE), {"ENTER": 1})
                for basis, direction, covered in [("doorway_line","ENTER",5), ("visibility","EXIT",2)]:
                    intervals = db.coverage(start, start+13*SECOND, basis)
                    self.assertEqual(sum(r.seconds for r in intervals if r.state == "Covered"), covered)
                    out = Path(folder) / "events.csv"
                    db.export(out, "Events", start, start+13*SECOND, basis=basis)
                    with out.open(encoding="utf-8-sig", newline="") as f:
                        rows = list(csv.DictReader(f))
                    self.assertEqual([(r["direction"], r["event_basis"]) for r in rows], [(direction,basis)])
                    self.assertEqual(rows[0]["calibration_id"], "original" if basis == DOORWAY_LINE else "")
            finally:
                db.db.close()
