"""Room observation: presence filter, observation state machine and sweep planner.

When a follow target is set, seeing that person's face switches the machine
to Following (the app keeps their face centred); losing them for
``follow.lost_s`` drops into the normal Lost-person hold, timed from the last
sighting, which then sweeps as usual.

These classes are pure logic driven by monotonic timestamps so they can be
tested without hardware. The application core feeds them and carries out the
actions they return.
"""
from __future__ import annotations

from dataclasses import dataclass

IDLE = "Idle watch"
OCCUPIED = "Occupied"
LOST_HOLD = "Lost-person hold"
SWEEP = "Sweep"
FOLLOWING = "Following target"
PAUSED = "Paused"
FAULT = "Fault"


class PresenceFilter:
    """Presence = a body track seen on ``confirm_frames`` consecutive fresh frames.

    Loss = ``loss_s`` without any confirmed body track. The loss delay counts
    toward the hold / empty-room deadlines because both start from
    ``last_confirmed_mono``.
    """

    def __init__(self, confirm_frames: int = 2, loss_s: float = 0.5):
        self.confirm_frames = max(1, int(confirm_frames))
        self.loss_s = loss_s
        self.reset()

    def reset(self) -> None:
        self._streak: dict[int, int] = {}
        self.last_confirmed_mono: float | None = None
        self.confirmed_ids: set[int] = set()

    def update(self, frame_mono: float, track_ids) -> None:
        ids = set(track_ids)
        self._streak = {tid: self._streak.get(tid, 0) + 1 for tid in ids}
        self.confirmed_ids = {tid for tid, n in self._streak.items() if n >= self.confirm_frames}
        if self.confirmed_ids:
            self.last_confirmed_mono = frame_mono

    def present(self, now: float) -> bool:
        return self.last_confirmed_mono is not None and now - self.last_confirmed_mono <= self.loss_s

    def count(self, now: float) -> int:
        return len(self.confirmed_ids) if self.present(now) else 0


@dataclass
class Action:
    kind: str            # "start_sweep" | "hold_here" | "cancel_motion" | "start_follow" | "end_follow"
    reason: str = ""


class ObservationMachine:
    """Idle watch / Occupied / Lost-person hold / Sweep / Following target / Paused / Fault.

    Deadlines are computed on every tick from the stored start instants and
    the *current* timer settings, so editing a timer applies from the
    original start time.
    """

    def __init__(self, hold_s: float, idle_s: float):
        self.hold_s = hold_s
        self.idle_s = idle_s
        self.state = PAUSED
        self.reason = "monitoring not started"
        self.idle_start: float | None = None      # Idle watch empty-room timer start
        self.lost_base: float | None = None       # last confirmed body observation

    # ------------------------------------------------------------ controls
    def start(self, now: float, present: bool) -> list[Action]:
        """Begin observation from fresh frames at the current pose."""
        self.lost_base = None
        if present:
            self.state, self.idle_start = OCCUPIED, None
        else:
            self.state, self.idle_start = IDLE, now
        self.reason = ""
        return []

    def pause(self, reason: str) -> None:
        self.state, self.reason = PAUSED, reason
        self.idle_start = self.lost_base = None

    def fault(self, reason: str) -> None:
        self.state, self.reason = FAULT, reason
        self.idle_start = self.lost_base = None

    @property
    def active(self) -> bool:
        return self.state in (IDLE, OCCUPIED, LOST_HOLD, SWEEP, FOLLOWING)

    # -------------------------------------------------------------- timers
    def deadlines(self) -> dict:
        out = {}
        if self.state == IDLE and self.idle_start is not None:
            out["empty_room"] = self.idle_start + self.idle_s
        elif self.state == LOST_HOLD and self.lost_base is not None:
            out["hold"] = self.lost_base + self.hold_s
            out["empty_room"] = self.lost_base + self.idle_s
        return out

    def next_deadline(self) -> tuple[str, float] | None:
        d = self.deadlines()
        if not d:
            return None
        name = min(d, key=d.get)
        return name, d[name]

    def remaining(self, now: float) -> tuple[str, float] | None:
        nd = self.next_deadline()
        if nd is None:
            return None
        return nd[0], max(0.0, nd[1] - now)

    # ---------------------------------------------------------------- tick
    def tick(self, now: float, *, stale: bool = False, fault: str | None = None,
             present: bool = False, last_confirmed: float | None = None,
             at_settled_viewpoint: bool = True, target_seen: bool = False,
             last_target: float | None = None) -> list[Action]:
        """Advance the machine. Priority: Stop/fault/stale, then the follow target,
        then presence, then timers."""
        if not self.active:
            return []
        if fault:
            self.fault(fault)
            return [Action("cancel_motion", fault)]
        if stale:
            self.fault("stale video")
            return [Action("cancel_motion", "stale video")]

        if target_seen:
            if self.state != FOLLOWING:
                was = self.state
                self.state, self.idle_start, self.lost_base = FOLLOWING, None, None
                return [Action("start_follow", f"target seen during {was}")]
            return []
        if self.state == FOLLOWING:
            # target lost: hold where we last saw them, timed from that sighting
            if present:
                self.state, self.idle_start, self.lost_base = OCCUPIED, None, None
            else:
                self.state = LOST_HOLD
                self.lost_base = last_target if last_target is not None else now
            return [Action("end_follow", "target lost")]

        if present:
            if self.state == SWEEP:
                if at_settled_viewpoint:
                    self.state, self.idle_start, self.lost_base = OCCUPIED, None, None
                    return [Action("hold_here", "person confirmed at a settled viewpoint")]
                return []
            self.state, self.idle_start, self.lost_base = OCCUPIED, None, None
            return []

        if self.state == OCCUPIED:
            self.state = LOST_HOLD
            self.lost_base = last_confirmed if last_confirmed is not None else now
        if self.state in (IDLE, LOST_HOLD):
            nd = self.next_deadline()
            if nd is not None and now >= nd[1]:
                which = "lost-person hold" if nd[0] == "hold" else "empty-room timeout"
                self.state, self.idle_start, self.lost_base = SWEEP, None, None
                return [Action("start_sweep", f"{which} expired")]
        return []


class SweepPlanner:
    """Visits route stops in order, reversing at each end (ping-pong)."""

    def __init__(self, stops: list[dict]):
        self.stops = stops              # [{"preset_id","name","pan","tilt","dwell_s"}]
        self.index: int | None = None
        self.direction = 1

    def begin(self, current_pan: float | None) -> dict | None:
        if not self.stops:
            return None
        if current_pan is None:
            self.index = 0
        else:
            best = min(range(len(self.stops)),
                       key=lambda i: (abs(self.stops[i]["pan"] - current_pan), i))
            self.index = best
        self.direction = 1
        if self.index == len(self.stops) - 1 and len(self.stops) > 1:
            self.direction = -1
        return self.stops[self.index]

    def current(self) -> dict | None:
        return None if self.index is None else self.stops[self.index]

    def advance(self) -> dict | None:
        if not self.stops or self.index is None:
            return None
        if len(self.stops) == 1:
            return self.stops[0]
        nxt = self.index + self.direction
        if nxt < 0 or nxt >= len(self.stops):
            self.direction = -self.direction
            nxt = self.index + self.direction
        self.index = nxt
        return self.stops[self.index]
