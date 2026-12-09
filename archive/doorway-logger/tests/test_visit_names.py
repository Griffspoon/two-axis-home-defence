import csv
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from doorway.media import Frame
from doorway.monitor import Monitor
from doorway.storage import SCHEMA, VISIBILITY_MIGRATION, Store


WALL = 1_700_000_000
LEFT, RIGHT = (10, 10, 30, 80), (64, 10, 85, 80)


class VisitNameTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.m = Monitor(self.store, 0, WALL)
        self.image = np.full((100, 100, 3), 30, np.uint8)

    def frame(self, t):
        return Frame(round(t*100), 0, t, self.image, "camera")

    def feed(self, t, *boxes):
        return self.m.process(self.frame(t), boxes, t, WALL+t)

    def test_two_visible_people_have_separate_names_and_returning_visit_starts_blank(self):
        self.m.start(self.frame(0), [], 0)
        session = self.m.counter.session_id
        self.feed(.1, LEFT, RIGHT)
        self.feed(.2, LEFT, RIGHT)
        self.m.name_visit(session, 1, "  Zoë 李  ")
        self.m.name_visit(session, 2, "Chris")
        self.assertEqual(self.m.visit_names, {1: "Zoë 李", 2: "Chris"})
        for t in (.3, .8, 1.31):
            self.feed(t, RIGHT)
        self.assertEqual(self.m.visit_names, {2: "Chris"})
        self.feed(1.4, LEFT, RIGHT)
        self.feed(1.5, LEFT, RIGHT)
        self.m.name_visit(session, 2, " ")
        rows = sorted((r["track_id"], r["direction"], r["visit_name"]) for r in self.store.latest())
        self.assertEqual(rows, [(1, "ENTER", "Zoë 李"), (1, "EXIT", "Zoë 李"),
                                (2, "ENTER", ""), (3, "ENTER", "")])

    def test_baseline_name_and_editor_open_across_session_change(self):
        self.m.start(self.frame(0), [LEFT], 0)
        first = self.m.counter.session_id
        self.feed(.1, LEFT)
        self.m.name_visit(first, 1, "Alex")
        self.assertEqual(self.store.totals(), {})
        for t in (.2, .7, 1.21):
            self.feed(t)
        self.assertEqual(next(self.store.latest())["visit_name"], "Alex")
        self.m.pause(1.3, "Operator paused monitoring")
        self.m.start(self.frame(1.4), [RIGHT], 1.4)
        second = self.m.counter.session_id
        self.feed(1.5, RIGHT)
        self.m.name_visit(second, 1, "Taylor")
        self.m.name_visit(first, 1, "Al")
        self.assertEqual(self.m.visit_names, {1: "Taylor"})
        self.assertEqual(next(self.store.latest())["visit_name"], "Al")
        self.m.pause(1.6, "Operator paused monitoring")
        with self.assertRaisesRegex(ValueError, "ended before"):
            self.m.name_visit(second, 1, "old editor")

    def test_ambiguous_tracks_retire_live_labels(self):
        self.m.start(self.frame(0), [], 0)
        self.feed(.1, LEFT, RIGHT)
        self.feed(.2, LEFT, RIGHT)
        self.m.name_visit(self.m.counter.session_id, 1, "Casey")
        self.feed(.3, LEFT, (13, 10, 33, 80))
        self.assertFalse(self.m.covered)
        self.assertEqual(self.m.visit_names, {})
        self.feed(.4, LEFT, RIGHT)
        self.feed(.5, LEFT, RIGHT)
        self.assertTrue(self.m.covered)
        self.assertEqual(self.m.visit_names, {})
        self.assertEqual(self.store.totals(), {"ENTER": 2})

    def test_pending_exit_keeps_its_name_across_write_failure(self):
        self.m.start(self.frame(0), [], 0)
        session = self.m.counter.session_id
        self.feed(.1, LEFT)
        self.feed(.2, LEFT)
        self.m.name_visit(session, 1, "Avery")
        with self.assertRaisesRegex(ValueError, "single line"):
            self.m.name_visit(session, 1, "A\nB")
        self.feed(.3)
        self.feed(.8)
        with patch.object(self.store, "record", side_effect=sqlite3.OperationalError("disk full")):
            self.feed(1.31)
        self.assertFalse(self.m.active)
        self.assertEqual(self.m.pending[0].visit_name, "Avery")
        self.m.retry_storage(1.5)
        self.assertEqual([(r["direction"], r["visit_name"]) for r in self.store.latest()],
                         [("EXIT", "Avery"), ("ENTER", "Avery")])


class VisitNameMigrationTest(unittest.TestCase):
    def test_v2_events_rename_clear_restart_and_csv(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "events.sqlite3"
            old = sqlite3.connect(path)
            old.executescript(SCHEMA + VISIBILITY_MIGRATION)
            with old:
                old.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?)", [
                    ("a", "earlier", 1, 1, 10, "ENTER", "", "visibility"),
                    ("b", "earlier", 1, 2, 11, "EXIT", "", "visibility"),
                    ("c", "later", 1, 1, 12, "ENTER", "", "visibility"),
                    ("d", "legacy", 1, 1, 13, "EXIT", "cal", "doorway_line"),
                ])
            old.close()
            db = Store(path)
            try:
                self.assertEqual([r["visit_name"] for r in db.latest()], ["", "", ""])
                db.rename_visit("earlier", 1, 'Renée, "R"', False)
                db.rename_visit("later", 1, "+Guest", False)
                with self.assertRaises(ValueError):
                    db.rename_visit("legacy", 1, "wrong basis", False)
            finally:
                db.db.close()
            db = Store(path)
            try:
                out = Path(d) / "events.csv"
                db.export(out, "Events", 0, 50)
                with out.open(encoding="utf-8-sig", newline="") as f:
                    names = [r["visit_name"] for r in csv.DictReader(f)]
                self.assertEqual(names, ['Renée, "R"', 'Renée, "R"', "'+Guest"])
                self.assertEqual(next(db.latest())["visit_name"], "+Guest")
                db.rename_visit("earlier", 1, "", False)
                self.assertEqual([r["visit_name"] for r in db.latest()], ["+Guest", "", ""])
                self.assertEqual(db.totals(), {"ENTER": 2, "EXIT": 1})
            finally:
                db.db.close()
