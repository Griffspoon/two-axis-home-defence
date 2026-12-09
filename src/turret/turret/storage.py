"""SQLite storage: the authoritative local record.

Tables
    schema_version      versioned schema
    runs                one row per application launch, with a checkpoint time
    sessions            counting sessions (a new one after every move/outage)
    events              ENTER/EXIT rows, unique per (session_id, track_id, transition_number)
    calibrations        doorway calibrations with their reference image
    history             diagnostics history (mode changes, faults, ...)
    coverage            covered / paused intervals for the coverage report
    face_templates      explicitly enrolled recognition templates
"""
from __future__ import annotations

import csv
import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Iterable

from .timebase import iso_from_ts

SCHEMA_VERSION = 1

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS runs (
        run_id TEXT PRIMARY KEY,
        started_ts REAL NOT NULL,
        last_checkpoint_ts REAL NOT NULL,
        ended_ts REAL,
        clean_shutdown INTEGER NOT NULL DEFAULT 0,
        app_version TEXT)""",
    """CREATE TABLE IF NOT EXISTS sessions (
        session_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        calibration_id TEXT,
        started_ts REAL NOT NULL,
        ended_ts REAL,
        end_reason TEXT)""",
    """CREATE TABLE IF NOT EXISTS events (
        event_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        track_id INTEGER NOT NULL,
        transition_number INTEGER NOT NULL,
        timestamp_utc TEXT NOT NULL,
        ts REAL NOT NULL,
        direction TEXT NOT NULL CHECK (direction IN ('ENTER','EXIT')),
        optional_label TEXT,
        calibration_id TEXT,
        committed_utc TEXT NOT NULL,
        UNIQUE (session_id, track_id, transition_number))""",
    """CREATE INDEX IF NOT EXISTS events_ts ON events (ts, event_id)""",
    """CREATE TABLE IF NOT EXISTS calibrations (
        calibration_id TEXT PRIMARY KEY,
        created_ts REAL NOT NULL,
        data_json TEXT NOT NULL,
        reference_png BLOB)""",
    """CREATE TABLE IF NOT EXISTS history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        utc TEXT NOT NULL,
        run_id TEXT,
        session_id TEXT,
        subsystem TEXT NOT NULL,
        event_type TEXT NOT NULL,
        reason TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS history_ts ON history (ts)""",
    """CREATE TABLE IF NOT EXISTS coverage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('covered','paused')),
        reason TEXT NOT NULL,
        start_ts REAL NOT NULL,
        end_ts REAL,
        calibration_id TEXT,
        session_id TEXT)""",
    """CREATE INDEX IF NOT EXISTS coverage_start ON coverage (start_ts)""",
    """CREATE TABLE IF NOT EXISTS face_templates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        label TEXT NOT NULL,
        created_ts REAL NOT NULL,
        embedding BLOB NOT NULL)""",
]


class StorageError(Exception):
    pass


class Storage:
    def __init__(self, path: Path | str, fail_event_writes: int = 0):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True) if self.path != ":memory:" else None
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.fail_event_writes = int(fail_event_writes)
        self._migrate()

    # --------------------------------------------------------------- schema
    def _migrate(self) -> None:
        with self._lock:
            for stmt in SCHEMA:
                self.conn.execute(stmt)
            row = self.conn.execute("SELECT version FROM schema_version").fetchone()
            if row is None:
                self.conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
            elif row["version"] > SCHEMA_VERSION:
                raise StorageError(f"Database schema {row['version']} is newer than this app "
                                   f"({SCHEMA_VERSION})")

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def _tx(self, fn):
        with self._lock:
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                out = fn(self.conn)
                self.conn.execute("COMMIT")
                return out
            except Exception:
                try:
                    self.conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    # ----------------------------------------------------------------- runs
    def start_run(self, now_ts: float, app_version: str) -> tuple[str, list[dict]]:
        """Create a run row and close intervals left open by an unclean exit.

        Returns (run_id, recovered) where recovered lists the runs that ended
        without a clean shutdown."""
        run_id = uuid.uuid4().hex[:12]

        def work(c):
            recovered = []
            for r in c.execute("SELECT * FROM runs WHERE ended_ts IS NULL").fetchall():
                cp = r["last_checkpoint_ts"]
                c.execute("UPDATE coverage SET end_ts = MAX(start_ts, ?) "
                          "WHERE run_id = ? AND end_ts IS NULL", (cp, r["run_id"]))
                c.execute("UPDATE sessions SET ended_ts = MAX(started_ts, ?), end_reason = ? "
                          "WHERE run_id = ? AND ended_ts IS NULL",
                          (cp, "unclean shutdown", r["run_id"]))
                c.execute("UPDATE runs SET ended_ts = ?, clean_shutdown = 0 WHERE run_id = ?",
                          (cp, r["run_id"]))
                recovered.append(dict(r))
            c.execute("INSERT INTO runs (run_id, started_ts, last_checkpoint_ts, app_version) "
                      "VALUES (?,?,?,?)", (run_id, now_ts, now_ts, app_version))
            return recovered

        return run_id, self._tx(work)

    def checkpoint(self, run_id: str, now_ts: float) -> None:
        with self._lock:
            self.conn.execute("UPDATE runs SET last_checkpoint_ts = ? WHERE run_id = ?",
                              (now_ts, run_id))

    def end_run(self, run_id: str, now_ts: float) -> None:
        def work(c):
            c.execute("UPDATE coverage SET end_ts = ? WHERE run_id = ? AND end_ts IS NULL",
                      (now_ts, run_id))
            c.execute("UPDATE sessions SET ended_ts = ?, end_reason = 'shutdown' "
                      "WHERE run_id = ? AND ended_ts IS NULL", (now_ts, run_id))
            c.execute("UPDATE runs SET ended_ts = ?, last_checkpoint_ts = ?, clean_shutdown = 1 "
                      "WHERE run_id = ?", (now_ts, now_ts, run_id))
        self._tx(work)

    # ------------------------------------------------------------- sessions
    def start_session(self, session_id: str, run_id: str, calibration_id: str | None,
                      now_ts: float) -> None:
        with self._lock:
            self.conn.execute("INSERT INTO sessions (session_id, run_id, calibration_id, started_ts) "
                              "VALUES (?,?,?,?)", (session_id, run_id, calibration_id, now_ts))

    def end_session(self, session_id: str, now_ts: float, reason: str) -> None:
        with self._lock:
            self.conn.execute("UPDATE sessions SET ended_ts = ?, end_reason = ? "
                              "WHERE session_id = ? AND ended_ts IS NULL",
                              (now_ts, reason, session_id))

    # --------------------------------------------------------------- events
    def commit_event(self, ev: dict, committed_ts: float) -> str:
        """Write one crossing in one transaction.

        ``ev`` must already carry its ``event_id`` (allocated before the first
        attempt and reused on retries). Returns 'committed' or 'duplicate'.
        Raises StorageError on failure."""
        if self.fail_event_writes > 0:
            self.fail_event_writes -= 1
            raise StorageError("forced write failure (debug.fail_event_writes)")

        def work(c):
            existing = c.execute("SELECT event_id FROM events WHERE event_id = ? OR "
                                 "(session_id = ? AND track_id = ? AND transition_number = ?)",
                                 (ev["event_id"], ev["session_id"], ev["track_id"],
                                  ev["transition_number"])).fetchone()
            if existing:
                return "duplicate"
            c.execute("INSERT INTO events (event_id, session_id, track_id, transition_number, "
                      "timestamp_utc, ts, direction, optional_label, calibration_id, committed_utc) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (ev["event_id"], ev["session_id"], int(ev["track_id"]),
                       int(ev["transition_number"]), iso_from_ts(ev["ts"]), ev["ts"],
                       ev["direction"], ev.get("optional_label"), ev.get("calibration_id"),
                       iso_from_ts(committed_ts)))
            return "committed"

        try:
            return self._tx(work)
        except sqlite3.Error as e:
            raise StorageError(str(e)) from e

    def events(self, start_ts: float | None = None, end_ts: float | None = None,
               limit: int | None = None, newest_first: bool = False) -> list[dict]:
        q = "SELECT * FROM events WHERE 1=1"
        args: list = []
        if start_ts is not None:
            q += " AND ts >= ?"
            args.append(start_ts)
        if end_ts is not None:
            q += " AND ts < ?"
            args.append(end_ts)
        q += " ORDER BY ts DESC, event_id DESC" if newest_first else " ORDER BY ts, event_id"
        if limit:
            q += f" LIMIT {int(limit)}"
        with self._lock:
            return [dict(r) for r in self.conn.execute(q, args).fetchall()]

    def totals(self, start_ts: float | None = None, end_ts: float | None = None) -> dict:
        out = {"ENTER": 0, "EXIT": 0}
        q = "SELECT direction, COUNT(*) n FROM events WHERE 1=1"
        args: list = []
        if start_ts is not None:
            q += " AND ts >= ?"
            args.append(start_ts)
        if end_ts is not None:
            q += " AND ts < ?"
            args.append(end_ts)
        q += " GROUP BY direction"
        with self._lock:
            for r in self.conn.execute(q, args):
                out[r["direction"]] = r["n"]
        return out

    def export_events_csv(self, path: str, start_ts=None, end_ts=None) -> int:
        rows = self.events(start_ts, end_ts)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["event_id", "session_id", "track_id", "transition_number",
                        "timestamp_utc", "direction", "optional_label", "calibration_id"])
            for r in rows:
                w.writerow([r["event_id"], r["session_id"], r["track_id"], r["transition_number"],
                            r["timestamp_utc"], r["direction"], r["optional_label"] or "",
                            r["calibration_id"] or ""])
        return len(rows)

    # -------------------------------------------------------------- history
    def add_history(self, ts: float, subsystem: str, event_type: str, reason: str,
                    run_id: str | None = None, session_id: str | None = None) -> None:
        try:
            with self._lock:
                self.conn.execute("INSERT INTO history (ts, utc, run_id, session_id, subsystem, "
                                  "event_type, reason) VALUES (?,?,?,?,?,?,?)",
                                  (ts, iso_from_ts(ts), run_id, session_id, subsystem,
                                   event_type, reason))
        except sqlite3.Error as e:
            raise StorageError(str(e)) from e

    def history(self, start_ts=None, end_ts=None, subsystems: Iterable[str] | None = None,
                text: str | None = None, limit: int | None = None,
                newest_first: bool = False) -> list[dict]:
        q = "SELECT * FROM history WHERE 1=1"
        args: list = []
        if start_ts is not None:
            q += " AND ts >= ?"
            args.append(start_ts)
        if end_ts is not None:
            q += " AND ts < ?"
            args.append(end_ts)
        subs = [s for s in (subsystems or []) if s]
        if subs:
            q += " AND subsystem IN (%s)" % ",".join("?" * len(subs))
            args.extend(subs)
        if text:
            q += " AND (event_type LIKE ? OR reason LIKE ?)"
            args.extend([f"%{text}%", f"%{text}%"])
        q += " ORDER BY ts DESC, id DESC" if newest_first else " ORDER BY ts, id"
        if limit:
            q += f" LIMIT {int(limit)}"
        with self._lock:
            return [dict(r) for r in self.conn.execute(q, args).fetchall()]

    def export_history_csv(self, path: str, start_ts=None, end_ts=None,
                           subsystems=None, text=None) -> int:
        rows = self.history(start_ts, end_ts, subsystems, text)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["utc", "run_id", "session_id", "subsystem", "event_type", "reason"])
            for r in rows:
                w.writerow([r["utc"], r["run_id"] or "", r["session_id"] or "", r["subsystem"],
                            r["event_type"], r["reason"]])
        return len(rows)

    # ------------------------------------------------------------- coverage
    def coverage_transition(self, run_id: str, state: str, reason: str, now_ts: float,
                            calibration_id: str | None, session_id: str | None) -> None:
        def work(c):
            c.execute("UPDATE coverage SET end_ts = MAX(start_ts, ?) "
                      "WHERE run_id = ? AND end_ts IS NULL", (now_ts, run_id))
            c.execute("INSERT INTO coverage (run_id, state, reason, start_ts, calibration_id, "
                      "session_id) VALUES (?,?,?,?,?,?)",
                      (run_id, state, reason, now_ts, calibration_id, session_id))
        self._tx(work)

    def coverage_intervals(self, start_ts: float, end_ts: float) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT c.*, r.last_checkpoint_ts FROM coverage c JOIN runs r USING (run_id) "
                "WHERE c.start_ts < ? AND (c.end_ts IS NULL OR c.end_ts > ?) ORDER BY c.start_ts",
                (end_ts, start_ts)).fetchall()
        return [dict(r) for r in rows]

    # --------------------------------------------------------- calibrations
    def save_calibration(self, calibration_id: str, data: dict, reference_png: bytes | None,
                         now_ts: float) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO calibrations (calibration_id, created_ts, "
                              "data_json, reference_png) VALUES (?,?,?,?)",
                              (calibration_id, now_ts, json.dumps(data), reference_png))

    def load_calibration(self, calibration_id: str) -> tuple[dict, bytes | None] | None:
        with self._lock:
            r = self.conn.execute("SELECT * FROM calibrations WHERE calibration_id = ?",
                                  (calibration_id,)).fetchone()
        if r is None:
            return None
        return json.loads(r["data_json"]), r["reference_png"]

    # ------------------------------------------------------- face templates
    def add_template(self, label: str, embedding: bytes, now_ts: float) -> None:
        with self._lock:
            self.conn.execute("INSERT INTO face_templates (label, created_ts, embedding) "
                              "VALUES (?,?,?)", (label, now_ts, embedding))

    def templates(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT label, embedding FROM face_templates ORDER BY id").fetchall()]

    def template_counts(self) -> dict[str, int]:
        with self._lock:
            return {r["label"]: r["n"] for r in self.conn.execute(
                "SELECT label, COUNT(*) n FROM face_templates GROUP BY label")}

    def delete_label(self, label: str) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM face_templates WHERE label = ?", (label,))
