"""Versioned local storage, coverage accounting and CSV output."""

import csv
import json
import os
import sqlite3
import tempfile
from dataclasses import astuple, dataclass
from datetime import datetime, timezone
from pathlib import Path


SECOND = 1_000_000
VISIBILITY = "visibility"
DOORWAY_LINE = "doorway_line"
SCHEMA = """
CREATE TABLE calibration (
    id TEXT PRIMARY KEY, signature TEXT NOT NULL, points TEXT NOT NULL, reference_jpeg BLOB NOT NULL
);
CREATE TABLE setup (
    id INTEGER PRIMARY KEY CHECK(id=1), settings TEXT NOT NULL,
    calibration_id TEXT REFERENCES calibration(id)
);
INSERT INTO setup VALUES (1, '{}', NULL);
CREATE TABLE events (
    event_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, track_id INTEGER NOT NULL,
    transition_number INTEGER NOT NULL, timestamp_us INTEGER NOT NULL,
    direction TEXT NOT NULL CHECK(direction IN ('ENTER','EXIT')),
    calibration_id TEXT NOT NULL, UNIQUE(session_id, track_id, transition_number)
);
CREATE INDEX events_time ON events(timestamp_us, event_id);
CREATE TABLE diagnostics (
    id INTEGER PRIMARY KEY, timestamp_us INTEGER NOT NULL, run_id TEXT NOT NULL,
    session_id TEXT, subsystem TEXT NOT NULL, event_type TEXT NOT NULL, reason TEXT NOT NULL
);
CREATE INDEX diagnostics_time ON diagnostics(timestamp_us, id);
CREATE TABLE coverage (
    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, start_us INTEGER NOT NULL,
    verified_us INTEGER NOT NULL, end_us INTEGER, state TEXT NOT NULL
    CHECK(state IN ('Covered','Paused')), reason TEXT NOT NULL, end_reason TEXT,
    calibration_id TEXT, CHECK(verified_us >= start_us),
    CHECK(end_us IS NULL OR end_us >= start_us)
);
CREATE UNIQUE INDEX one_open_interval ON coverage((1)) WHERE end_us IS NULL;
CREATE INDEX coverage_time ON coverage(start_us);
PRAGMA user_version = 1;
"""

VISIBILITY_MIGRATION = """
ALTER TABLE events ADD COLUMN event_basis TEXT NOT NULL DEFAULT 'doorway_line'
    CHECK(event_basis IN ('doorway_line','visibility'));
ALTER TABLE coverage ADD COLUMN event_basis TEXT NOT NULL DEFAULT 'doorway_line'
    CHECK(event_basis IN ('doorway_line','visibility'));
PRAGMA user_version = 2;
"""

VISIT_NAME_MIGRATION = """
ALTER TABLE events ADD COLUMN visit_name TEXT NOT NULL DEFAULT '';
PRAGMA user_version = 3;
"""


def utc_text(us):
    return datetime.fromtimestamp(us / SECOND, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse_utc(text):
    dt = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return round(dt.timestamp() * SECOND)


@dataclass
class Interval:
    start: int
    end: int
    state: str
    reason: str
    end_reason: str = ""
    calibration: str = ""
    enter: int = 0
    exit: int = 0

    @property
    def seconds(self):
        return (self.end - self.start) / SECOND


class Store:
    @classmethod
    def reader(cls, path):
        instance = cls.__new__(cls)
        instance.db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        instance.db.row_factory = sqlite3.Row
        instance.db.execute("BEGIN")  # All parts of a report see the same committed snapshot.
        return instance

    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=0.2)
        self.db.row_factory = sqlite3.Row
        try:
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            migrations = (SCHEMA, VISIBILITY_MIGRATION, VISIT_NAME_MIGRATION)
            if not 0 <= version <= len(migrations):
                raise ValueError(f"Unsupported database schema {version}.")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            if version < len(migrations):
                self.db.executescript("BEGIN IMMEDIATE;\n" + "".join(migrations[version:]) + "\nCOMMIT;")
        except Exception:
            self.db.close()
            raise

    def recover(self):
        with self.db:
            n = self.db.execute("""UPDATE coverage SET end_us=verified_us,
                end_reason='Previous run ended at its last checkpoint' WHERE end_us IS NULL""").rowcount
        return n

    def last_verified(self):
        return self.db.execute("SELECT COALESCE(MAX(COALESCE(end_us,verified_us)),0) FROM coverage").fetchone()[0]

    def settings(self):
        path = Path(__file__).resolve().parent.parent / "settings.example.json"
        base = json.loads(path.read_text(encoding="utf-8"))
        saved = json.loads(self.db.execute("SELECT settings FROM setup").fetchone()[0])
        return {key: saved.get(key, value) for key, value in base.items()}

    def save_settings(self, values):
        with self.db:
            saved = json.loads(self.db.execute("SELECT settings FROM setup").fetchone()[0])
            saved.update(values)
            self.db.execute("UPDATE setup SET settings=?", (json.dumps(saved, allow_nan=False),))

    def diagnostic(self, utc, run, session, subsystem, event, reason):
        with self.db:
            self.db.execute("""INSERT INTO diagnostics
                (timestamp_us,run_id,session_id,subsystem,event_type,reason) VALUES (?,?,?,?,?,?)""",
                            (utc, run, session, subsystem, event, reason))

    def transition(self, utc, run, session, state, reason, close_at=None):
        cutoff = utc if close_at is None else min(close_at, utc)
        with self.db:
            self.db.execute("UPDATE coverage SET end_us=MAX(start_us,?), end_reason=? WHERE end_us IS NULL",
                            (cutoff, reason))
            if state:
                self.db.execute("""INSERT INTO coverage
                    (run_id,start_us,verified_us,state,reason,event_basis) VALUES (?,?,?,?,?,?)""",
                                (run, utc, utc, state, reason, VISIBILITY))
            self.db.execute("""INSERT INTO diagnostics
                (timestamp_us,run_id,session_id,subsystem,event_type,reason) VALUES (?,?,?,?,?,?)""",
                            (utc, run, session, "Coverage", state or "Closed", reason))

    def record(self, events, verified_us=None):
        with self.db:
            self.db.executemany("""INSERT INTO events
                (event_id,session_id,track_id,transition_number,timestamp_us,direction,calibration_id,event_basis,visit_name)
                VALUES (?,?,?,?,?,?,'','visibility',?)
                ON CONFLICT(session_id,track_id,transition_number) DO NOTHING""", map(astuple, events))
            if verified_us is not None:
                self.db.execute("UPDATE coverage SET verified_us=MAX(verified_us,?) WHERE end_us IS NULL",
                                (verified_us,))

    def rename_visit(self, session_id, track_id, name, live):
        with self.db:
            changed = self.db.execute("""UPDATE events SET visit_name=?
                WHERE session_id=? AND track_id=? AND event_basis=?""", (name, session_id, track_id, VISIBILITY))
            if changed.rowcount == 0 and not live:
                raise ValueError("This visit ended before it recorded an event.")

    def totals(self, basis=VISIBILITY):
        return dict(self.db.execute("SELECT direction,COUNT(*) FROM events WHERE event_basis=? GROUP BY direction",
                                    (basis,)))

    def has_doorway_history(self):
        return self.db.execute("""SELECT EXISTS(SELECT 1 FROM coverage WHERE event_basis=?)
            OR EXISTS(SELECT 1 FROM events WHERE event_basis=?)""", (DOORWAY_LINE, DOORWAY_LINE)).fetchone()[0]

    def latest(self, limit=12, basis=VISIBILITY):
        return self.db.execute("""SELECT * FROM events WHERE event_basis=?
            ORDER BY timestamp_us DESC,event_id DESC LIMIT ?""", (basis, limit))

    def diagnostics(self, start, end, subsystem="", event_type=""):
        sql = """SELECT timestamp_us,run_id,session_id,subsystem,event_type,reason FROM diagnostics
                 WHERE timestamp_us>=? AND timestamp_us<?"""
        args = [start, end]
        for column, value in (("subsystem", subsystem), ("event_type", event_type)):
            if value:
                sql += f" AND {column}=?"
                args.append(value)
        return self.db.execute(sql + " ORDER BY timestamp_us,id", args)

    def coverage(self, start, end, basis=VISIBILITY):
        if start >= end:
            raise ValueError("The end of the range must follow its start.")
        rows = self.db.execute("""SELECT *, COALESCE(end_us,verified_us) AS stop FROM coverage
            WHERE event_basis=? AND start_us<? AND COALESCE(end_us,verified_us)>?
            ORDER BY start_us,id""", (basis, end, start))
        result, cursor = [], start
        for row in rows:
            lo, hi = max(start, row["start_us"], cursor), min(end, row["stop"])
            if hi <= lo:
                continue
            if cursor < lo:
                result.append(Interval(cursor, lo, "Unknown", "No verified record"))
            result.append(Interval(lo, hi, row["state"], row["reason"],
                                   row["end_reason"] or "", row["calibration_id"] or ""))
            cursor = hi
        if cursor < end:
            result.append(Interval(cursor, end, "Unknown", "No verified record"))
        events = self.db.execute("""SELECT timestamp_us,direction FROM events
            WHERE event_basis=? AND timestamp_us>=? AND timestamp_us<?
            ORDER BY timestamp_us,event_id""", (basis, start, end))
        i = 0
        for when, direction in events:
            while when >= result[i].end:
                i += 1
            if direction == "ENTER":
                result[i].enter += 1
            else:
                result[i].exit += 1
        return result

    def export(self, path, kind, start, end, subsystem="", event_type="", basis=VISIBILITY):
        if start >= end:
            raise ValueError("The end of the range must follow its start.")
        if kind == "Events":
            columns = ("event_id", "session_id", "track_id", "transition_number", "timestamp_utc",
                       "direction", "calibration_id", "event_basis", "visit_name")
            query = self.db.execute("""SELECT * FROM events WHERE event_basis=? AND timestamp_us>=? AND timestamp_us<?
                ORDER BY timestamp_us,event_id""", (basis, start, end))
            rows = ((r["event_id"], r["session_id"], r["track_id"], r["transition_number"],
                     utc_text(r["timestamp_us"]), r["direction"], r["calibration_id"], r["event_basis"],
                     csv_name(r["visit_name"])) for r in query)
        elif kind == "Diagnostics":
            columns = ("timestamp_utc", "run_id", "session_id", "subsystem", "event_type", "reason")
            rows = ((utc_text(r[0]), *tuple(r)[1:]) for r in self.diagnostics(start, end, subsystem, event_type))
        elif kind == "Coverage":
            columns = ("start_utc", "end_utc", "duration_seconds", "state", "reason", "end_reason",
                       "calibration_id", "enter", "exit", "event_basis")
            rows = ((utc_text(r.start), utc_text(r.end), r.seconds, r.state, r.reason, r.end_reason,
                     r.calibration, r.enter, r.exit, basis) for r in self.coverage(start, end, basis))
        else:
            raise ValueError("Choose Events, Diagnostics or Coverage.")
        write_csv(path, columns, rows)


def csv_name(name):
    # Spreadsheet programs can interpret even a quoted name as a formula.
    return "'" + name if name.startswith(("=", "+", "-", "@")) else name


def write_csv(path, columns, rows):
    path = Path(path)
    if path.suffix.lower() != ".csv":
        raise ValueError("Choose a filename ending in .csv.")
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", newline="", encoding="utf-8-sig",
                                         dir=path.parent, delete=False) as out:
            temp_name = out.name
            writer = csv.writer(out)
            writer.writerow(columns)
            writer.writerows(rows)
        os.replace(temp_name, path)
    finally:
        if temp_name:
            Path(temp_name).unlink(missing_ok=True)
