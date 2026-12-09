"""Doorway calibration and the rule that turns one crossing into exactly one event.

Geometry is computed in full-frame pixel coordinates of the uncropped,
rotated/mirrored image. The digital head crop never touches it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict

INSIDE, OUTSIDE, BAND = "INSIDE", "OUTSIDE", "BAND"


class CalibrationError(ValueError):
    pass


@dataclass
class DoorwayCalibration:
    calibration_id: str
    a: tuple[float, float]          # endpoint A as (x/width, y/height)
    b: tuple[float, float]          # endpoint B
    inside: tuple[float, float]     # a point inside the room
    width: int
    height: int
    rotation: int
    mirror: bool
    camera_id: str
    band_frac: float = 0.02
    pose_pan: float | None = None   # physical doorway pose (degrees from Hall references)
    pose_tilt: float | None = None
    created_ts: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "DoorwayCalibration":
        d = dict(d)
        d["a"], d["b"], d["inside"] = tuple(d["a"]), tuple(d["b"]), tuple(d["inside"])
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})

    def compatible_with(self, width: int, height: int, rotation: int, mirror: bool,
                        camera_id: str) -> str | None:
        """None if the live stream matches; otherwise why it needs recalibration."""
        if (width, height) != (self.width, self.height):
            return f"resolution changed ({self.width}x{self.height} -> {width}x{height})"
        if rotation != self.rotation:
            return "rotation changed"
        if bool(mirror) != bool(self.mirror):
            return "mirror setting changed"
        if camera_id != self.camera_id:
            return "a different camera is selected"
        return None


def validate_points(a_px, b_px, inside_px, height: int, band_frac: float) -> None:
    ax, ay = a_px
    bx, by = b_px
    length = math.hypot(bx - ax, by - ay)
    if length < 5.0:
        raise CalibrationError("The two doorway endpoints coincide; click two distinct points")
    d = signed_distance_raw(a_px, b_px, inside_px)
    if abs(d) <= max(2.0, band_frac * height):
        raise CalibrationError("The inside point is on (or inside the dead band of) the line; "
                               "click clearly inside the room")


def signed_distance_raw(a, b, p) -> float:
    """2D cross product of (B-A) and (P-A) divided by |B-A| (pixels)."""
    ax, ay = a
    bx, by = b
    px, py = p
    length = math.hypot(bx - ax, by - ay)
    return ((bx - ax) * (py - ay) - (by - ay) * (px - ax)) / length


class DoorwayGeometry:
    def __init__(self, cal: DoorwayCalibration, width: int, height: int):
        self.A = (cal.a[0] * width, cal.a[1] * height)
        self.B = (cal.b[0] * width, cal.b[1] * height)
        inside = (cal.inside[0] * width, cal.inside[1] * height)
        self.sign = 1.0 if signed_distance_raw(self.A, self.B, inside) > 0 else -1.0
        self.band_px = cal.band_frac * height
        self.width, self.height = width, height

    def distance(self, p) -> float:
        """Signed perpendicular distance, positive = inside."""
        return self.sign * signed_distance_raw(self.A, self.B, p)

    def side(self, p) -> str:
        d = self.distance(p)
        if d > self.band_px:
            return INSIDE
        if d < -self.band_px:
            return OUTSIDE
        return BAND

    def segment_crosses_doorway(self, p1, p2) -> bool:
        """Does segment p1->p2 intersect the finite doorway segment A-B?"""
        return segments_intersect(self.A, self.B, p1, p2)


def _orient(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a, b, p) -> bool:
    return (min(a[0], b[0]) - 1e-9 <= p[0] <= max(a[0], b[0]) + 1e-9 and
            min(a[1], b[1]) - 1e-9 <= p[1] <= max(a[1], b[1]) + 1e-9)


def segments_intersect(a, b, c, d) -> bool:
    o1, o2 = _orient(a, b, c), _orient(a, b, d)
    o3, o4 = _orient(c, d, a), _orient(c, d, b)
    if ((o1 > 0) != (o2 > 0)) and ((o3 > 0) != (o4 > 0)) and o1 != 0 and o2 != 0 \
            and o3 != 0 and o4 != 0:
        return True
    if o1 == 0 and _on_segment(a, b, c):
        return True
    if o2 == 0 and _on_segment(a, b, d):
        return True
    if o3 == 0 and _on_segment(c, d, a):
        return True
    if o4 == 0 and _on_segment(c, d, b):
        return True
    return False


@dataclass
class Crossing:
    track_id: int
    transition_number: int
    direction: str            # ENTER | EXIT
    ts: float                 # UTC epoch of the first opposite-side observation
    mono: float


@dataclass
class _TrackState:
    established: str | None = None
    candidate: str | None = None        # side being established (no established side yet)
    candidate_count: int = 0
    last_established_pt: tuple | None = None
    first_opposite_pt: tuple | None = None
    first_opposite_ts: float | None = None
    first_opposite_mono: float | None = None
    opposite_count: int = 0
    transitions: int = 0
    last_obs_mono: float | None = None


class DoorwayCounter:
    """Per-track crossing rule.

    * A new track has no established side. Two consecutive fresh observations
      beyond the band on one side establish it.
    * Band points neither establish a side nor cause an event (and break a run
      of consecutive observations).
    * With a side established, the most recent point on that side is kept and
      the first observation on the opposite side remembered. Two consecutive
      fresh observations beyond the opposite edge commit the change.
    * An event is produced only when the segment from the last established
      point to the first opposite point crosses the finite doorway segment.
      The new side is established either way.
    * A detection gap longer than ``gap_s`` discards the established side.
    """

    def __init__(self, geometry: DoorwayGeometry, confirm_frames: int = 2, gap_s: float = 0.5):
        self.geo = geometry
        self.confirm = max(1, int(confirm_frames))
        self.gap_s = gap_s
        self.tracks: dict[int, _TrackState] = {}

    def reset(self) -> None:
        self.tracks.clear()

    def forget(self, track_id: int) -> None:
        self.tracks.pop(track_id, None)

    def discard_pending(self, track_ids) -> None:
        """Ambiguous association: drop pending crossings and require a fresh baseline."""
        for tid in track_ids:
            st = self.tracks.get(tid)
            if st is not None:
                transitions = st.transitions
                self.tracks[tid] = _TrackState(transitions=transitions)

    def rebaseline_all(self) -> None:
        for tid in list(self.tracks):
            self.discard_pending([tid])

    def state_of(self, track_id: int) -> str | None:
        st = self.tracks.get(track_id)
        return st.established if st else None

    def update(self, track_id: int, point, mono: float, ts: float) -> Crossing | None:
        st = self.tracks.get(track_id)
        if st is None:
            st = self.tracks[track_id] = _TrackState()
        if st.last_obs_mono is not None and mono - st.last_obs_mono > self.gap_s:
            st = self.tracks[track_id] = _TrackState(transitions=st.transitions)
        st.last_obs_mono = mono

        side = self.geo.side(point)

        if st.established is None:
            if side == BAND:
                st.candidate, st.candidate_count = None, 0
                return None
            if side == st.candidate:
                st.candidate_count += 1
            else:
                st.candidate, st.candidate_count = side, 1
            if st.candidate_count >= self.confirm:
                st.established = side
                st.last_established_pt = point
                st.candidate, st.candidate_count = None, 0
            return None

        if side == st.established:
            st.last_established_pt = point
            st.first_opposite_pt = st.first_opposite_ts = st.first_opposite_mono = None
            st.opposite_count = 0
            return None

        if side == BAND:
            st.opposite_count = 0       # breaks consecutiveness; keep the first opposite point
            return None

        # opposite side
        if st.first_opposite_pt is None:
            st.first_opposite_pt, st.first_opposite_ts, st.first_opposite_mono = point, ts, mono
            st.opposite_count = 1
        else:
            st.opposite_count += 1
        if st.opposite_count < self.confirm:
            return None

        crossed = self.geo.segment_crosses_doorway(st.last_established_pt, st.first_opposite_pt)
        old = st.established
        event = None
        if crossed:
            st.transitions += 1
            direction = "ENTER" if (old == OUTSIDE and side == INSIDE) else "EXIT"
            event = Crossing(track_id, st.transitions, direction,
                             st.first_opposite_ts, st.first_opposite_mono)
        st.established = side
        st.last_established_pt = point
        st.first_opposite_pt = st.first_opposite_ts = st.first_opposite_mono = None
        st.opposite_count = 0
        return event

    def prune(self, now_mono: float) -> None:
        for tid in [t for t, s in self.tracks.items()
                    if s.last_obs_mono is not None and now_mono - s.last_obs_mono > 10 * self.gap_s]:
            del self.tracks[tid]
