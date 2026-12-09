"""Anonymous visibility transitions on successive healthy, full-frame observations."""

from dataclasses import dataclass
from math import isfinite
from uuid import uuid4


def unique_id():
    return uuid4().hex


def iou(a, b):
    w = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    h = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    overlap = w * h
    area = (a[2]-a[0]) * (a[3]-a[1]) + (b[2]-b[0]) * (b[3]-b[1])
    return overlap / (area - overlap) if overlap else 0.0


@dataclass
class Track:
    number: int
    box: tuple
    baseline: bool
    confirmed: bool = False
    consecutive: int = 0
    first_utc: int = 0
    missing_since: float | None = None
    missing_utc: int = 0
    transitions: int = 0


@dataclass(frozen=True)
class Event:
    event_id: str
    session_id: str
    track_id: int
    transition_number: int
    timestamp_us: int
    direction: str
    visit_name: str = ""


class Counter:
    def __init__(self, out_of_view_seconds=1.0):
        if not isfinite(out_of_view_seconds) or out_of_view_seconds <= 0:
            raise ValueError("Use a finite, positive out-of-view delay in seconds.")
        self.delay = out_of_view_seconds
        self.session_id = unique_id()
        self.tracks = {}
        self.next_id = 1
        self.last_time = float("-inf")
        self.clear_count = 0
        self.empty_since = None

    @property
    def uncertain(self):
        return self.clear_count > 0

    def _event(self, track, when, direction):
        track.transitions += 1
        return Event(unique_id(), self.session_id, track.number, track.transitions, when, direction)

    def _lose_association(self, count):
        self.clear_count = max(count, sum(t.confirmed for t in self.tracks.values()), self.clear_count)
        self.empty_since = None
        self.tracks.clear()

    def update(self, boxes, mono, utc, *, baseline=False):
        if mono <= self.last_time:
            return [], []
        self.last_time = mono
        if any(iou(box, other) >= 0.35 for j, box in enumerate(boxes) for other in boxes[:j]):
            self._lose_association(len(boxes))
            return [], []
        if self.uncertain:
            if boxes:
                self.empty_since = None
                if len(boxes) < self.clear_count:
                    return [], []
            else:
                if self.empty_since is None:
                    self.empty_since = mono
                if mono - self.empty_since < self.delay:
                    return [], []
            self.clear_count = 0
            baseline = True

        assigned = {}
        used = set()
        for j, box in enumerate(boxes):
            matches = [n for n, t in self.tracks.items() if iou(box, t.box) >= 0.22]
            if len(matches) > 1 or used.intersection(matches):
                self._lose_association(max(len(boxes), len(matches)))
                return [], []
            if matches:
                assigned[j] = matches[0]
                used.add(matches[0])
        new = [j for j in range(len(boxes)) if j not in assigned]
        missing = [n for n in self.tracks if n not in used]
        known_missing = [n for n in missing if self.tracks[n].confirmed or self.tracks[n].baseline]
        if new and known_missing:
            # One remaining person can move between sampled frames or reappear elsewhere.
            # With several possible matches, restart from a clear baseline.
            if len(new) != 1 or len(known_missing) != 1:
                self._lose_association(max(len(boxes), len(known_missing)))
                return [], []
            assigned[new[0]] = known_missing[0]
            missing.remove(known_missing[0])

        visible, events = [], []
        for j, box in enumerate(boxes):
            if j in assigned:
                track = self.tracks[assigned[j]]
            else:
                track = Track(self.next_id, box, baseline)
                self.tracks[track.number] = track
                self.next_id += 1
            track.box = box
            if track.consecutive == 0:
                track.first_utc = utc
            track.consecutive += 1
            track.missing_since = None
            if track.consecutive >= 2 and not track.confirmed:
                track.confirmed = True
                if not track.baseline:
                    events.append(self._event(track, track.first_utc, "ENTER"))
            visible.append(track)
        for n in missing:
            track = self.tracks[n]
            track.consecutive = 0
            if not track.confirmed and not track.baseline:
                del self.tracks[n]
                continue
            if track.missing_since is None:
                track.missing_since, track.missing_utc = mono, utc
            elif mono - track.missing_since >= self.delay:
                if track.confirmed:
                    events.append(self._event(track, track.missing_utc, "EXIT"))
                del self.tracks[n]
        return visible, events
