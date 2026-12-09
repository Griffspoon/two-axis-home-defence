"""Session, freshness and storage rules shared by live visibility logging and replay."""

import sqlite3
from dataclasses import replace
from math import isfinite
from unicodedata import category

from .counting import Counter, unique_id
from .storage import SECOND
from .vision import SceneGuard


READY = "Select a camera and start monitoring"


class Monitor:
    def __init__(self, store, mono, wall):
        self.store = store
        self.settings = store.settings()
        self.run_id = unique_id()
        self.base_mono, self.base_wall = mono, wall
        self.clock_ok = self._valid_wall(wall) and round(wall * SECOND) >= store.last_verified()
        self.storage_error = ""
        self.pending = []
        self._clear_session()
        self.last_processed = self.last_good_us = None
        self.span = None
        self.reason = READY
        self.last_checkpoint = mono
        self.event_revision = 0
        recovered = store.recover()
        if self.clock_ok:
            self._span(mono, "Paused", self.reason)
            self.note(mono, "App", "Started", "Application opened")
            if recovered:
                self.note(mono, "Storage", "Recovered", "Closed the previous run at its last checkpoint")
        else:
            self.reason = "Clock needs attention"

    @staticmethod
    def _valid_wall(wall):
        return isfinite(wall) and 1577836800 <= wall < 4102444800

    def utc(self, mono):
        return round((self.base_wall + (mono - self.base_mono)) * SECOND)

    @property
    def active(self):
        return self.armed_at is not None

    @property
    def covered(self):
        return self.active and self.span is not None and self.span[0] == "Covered"

    @property
    def verified_end(self):
        return self.last_good_us + 1 if self.covered and self.last_good_us is not None else None

    def _clear_session(self):
        self.counter = self.guard = self.armed_at = self.started = None
        self.visit_names = {}
        self.source = self.last_seen = self.visible_count = None
        self.phase = "Paused"

    def storage_failed(self, error):
        if not self.storage_error:
            self.storage_error = str(error)
        self._clear_session()
        self.reason = "Storage needs attention"

    def write(self, func, *args):
        if self.storage_error:
            return False
        try:
            func(*args)
            return True
        except (sqlite3.Error, OSError) as exc:
            self.storage_failed(exc)
            return False

    def note(self, mono, subsystem, event, reason):
        if self.clock_ok:
            session = self.counter.session_id if self.counter else None
            self.write(self.store.diagnostic, self.utc(mono), self.run_id, session, subsystem, event, reason)

    def _span(self, mono, state, reason, close_at=None):
        key = state, reason
        if self.clock_ok and self.span != key:
            session = self.counter.session_id if self.counter else None
            if self.write(self.store.transition, self.utc(mono), self.run_id, session, state, reason, close_at):
                self.span = key
                self.last_checkpoint = mono

    def pause(self, mono, reason, cut_at=None):
        self._span(mono, "Paused", reason, cut_at)
        self._clear_session()
        if not self.storage_error:
            self.reason = reason

    def tick(self, mono, wall):
        if self.clock_ok and (not self._valid_wall(wall) or abs(wall - self.utc(mono) / SECOND) > 2):
            self._span(mono, None, "Clock needs attention", self.verified_end)
            self.clock_ok = False
            self._clear_session()
            self.reason = "Clock needs attention"
        if self.active and mono - self.last_processed >= 1:
            self.pause(mono, "Processed video is stale", self.verified_end)
        if self.clock_ok and not self.storage_error and not self.covered and mono - self.last_checkpoint >= 1:
            if self.write(self.store.record, [], self.utc(mono)):
                self.last_checkpoint = mono

    def check_clock(self, mono, wall):
        if not self._valid_wall(wall) or round(wall * SECOND) < self.store.last_verified():
            raise ValueError("Synchronize the system clock. It must reach the last recorded UTC time.")
        if self.clock_ok:
            return
        self.base_mono, self.base_wall, self.clock_ok = mono, wall, True
        self.pause(mono, "Clock restored — start a new session")
        self.note(mono, "Clock", "Restored", "Operator checked the system time")

    def retry_storage(self, mono):
        if not self.storage_error:
            return
        if not self.clock_ok:
            raise ValueError("Check the system clock first.")
        old_error = self.storage_error
        self.store.record(self.pending)
        self.event_revision += bool(self.pending)
        self.pending.clear()
        cutoff = self.store.last_verified()
        if self.span and self.span[0] == "Covered" and self.last_good_us is not None:
            cutoff = max(cutoff, self.last_good_us + 1)
        self.store.transition(self.utc(mono), self.run_id, None, "Paused", "Storage restored", cutoff)
        self.store.diagnostic(self.utc(mono), self.run_id, None, "Storage", "Recovered", old_error)
        self.storage_error = ""
        self.span = "Paused", "Storage restored"
        self.last_checkpoint = mono
        self.reason = "Storage restored — start a new session"

    def start(self, frame, boxes, mono):
        if self.active:
            return
        if not self.clock_ok or self.storage_error:
            raise ValueError("Restore the system clock and storage before starting.")
        if mono - frame.mono >= 1:
            raise ValueError("Wait for a freshly processed camera frame.")
        self.counter = Counter(self.settings["out_of_view_seconds"])
        self.counter.update(boxes, frame.mono, self.utc(frame.mono), baseline=True)
        self.guard = SceneGuard(frame.image, boxes)
        self.source = frame.epoch, frame.signature
        self.last_processed, self.armed_at = frame.mono, mono
        self.last_good_us = None
        self.phase = "Waiting for fresh frame"
        self.reason = "Waiting for a frame captured after Start"

    def name_visit(self, session_id, track_id, name):
        name = name.strip()
        if any(category(ch) in ("Cc", "Zl", "Zp") for ch in name):
            raise ValueError("Enter the name on a single line.")
        track = None
        if self.counter and self.counter.session_id == session_id:
            track = self.counter.tracks.get(track_id)
        live = track is not None and track.confirmed
        if not self.write(self.store.rename_visit, session_id, track_id, name, live):
            raise ValueError(f"Could not save the visit name ({self.storage_error}).")
        if live:
            if name:
                self.visit_names[track_id] = name
            else:
                self.visit_names.pop(track_id, None)
        self.event_revision += 1

    def _presence(self, visible, mono):
        old = self.phase
        self.visible_count = sum(t.confirmed for t in visible)
        if self.visible_count:
            self.last_seen = mono
            self.phase = "Presence detected"
        elif self.last_seen is None:
            self.phase = "Idle watch"
        else:
            elapsed = mono - self.last_seen
            if elapsed >= max(0.5, self.settings["lost_hold_seconds"]):
                self.phase = "Idle watch"
            elif elapsed >= 0.5:
                self.phase = "Lost-person hold"
        if self.phase != old:
            self.note(mono, "Observation", self.phase, {
                "Presence detected": "A confirmed person is visible",
                "Idle watch": "No confirmed presence",
                "Lost-person hold": "Last confirmed body is no longer visible",
            }[self.phase])

    def process(self, frame, boxes, now, wall):
        self.tick(now, wall)
        if now - frame.mono >= 1 or (self.last_processed is not None and frame.mono <= self.last_processed):
            return []
        self.last_processed = frame.mono
        if not self.active or frame.mono <= self.armed_at:
            return []
        if (frame.epoch, frame.signature) != self.source:
            self.pause(now, "Camera connection or image format changed", self.verified_end)
            return []
        changed = self.guard.check(frame.image, boxes)
        if changed:
            self.pause(now, changed, self.verified_end)
            return []
        utc = self.utc(frame.mono)
        visible, events = self.counter.update(boxes, frame.mono, utc)
        if self.counter.uncertain:
            self.visit_names.clear()
            self.phase = "Waiting for distinct people or an empty view"
            self.reason = "Ambiguous body tracks"
            self.last_seen = self.visible_count = None
            self._span(frame.mono, "Paused", self.reason)
            return []
        self._span(frame.mono, "Covered", "Monitoring the camera's full field of view")
        if self.storage_error:
            return []
        if self.started is None:
            self.started = utc
        self.reason = "Watching for people appearing or going out of view"
        for event in events:
            name = self.visit_names.get(event.track_id)
            if name:
                event = replace(event, visit_name=name)
                if event.direction == "EXIT":
                    del self.visit_names[event.track_id]
            self.pending.append(event)
        if self.pending or frame.mono - self.last_checkpoint >= 1:
            if not self.write(self.store.record, self.pending, utc):
                return []
            self.event_revision += bool(self.pending)
            self.pending.clear()
            self.last_checkpoint = frame.mono
        self.last_good_us = utc
        self._presence(visible, frame.mono)
        return visible

    def close(self, mono):
        if self.storage_error:
            self.retry_storage(mono)
        self._span(mono, None, "Application closed")
        self._clear_session()
        if self.storage_error:
            raise OSError(self.storage_error)
