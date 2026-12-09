"""Face follow: keep one enrolled person's face at the centre of the frame.

The camera rides on the pan/tilt bed, so centring a face means turning the
axes by the face's angular offset from the optical axis. This is a
move-look-move visual servo that fits the bounded-motion rules in
``motion.py``:

1. Look: on a frame captured after the head has settled, find the target
   (the face recognised as the chosen label; if the face is turned away,
   optionally the head area of the body track carrying that label).
2. Convert its pixel offset from the image centre to degrees with a pinhole
   model of the lens (``follow.hfov_deg``).
3. Move: one bounded move of ``gain`` x that offset (clamped to
   ``max_step_deg`` and the travel limits), then wait for it to finish and
   settle before looking again. Inside ``deadband_deg`` nothing moves.

Everything here is pure logic so it can be tested without hardware.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class TargetFix:
    """Where the target was seen on one frame."""
    x: float                 # pixel point to centre (full-frame coordinates)
    y: float
    width: int               # frame size
    height: int
    frame_mono: float        # capture time of that frame
    source: str              # "face" or "body"
    box: tuple               # x, y, w, h of what was found (for the preview overlay)
    score: float | None = None


def vfov_from_hfov(hfov_deg: float, width: int, height: int) -> float:
    half = math.radians(hfov_deg) / 2.0
    return math.degrees(2.0 * math.atan(math.tan(half) * height / float(width)))


def pixel_error_deg(px: float, py: float, width: int, height: int, hfov_deg: float,
                    vfov_deg: float | None = None) -> tuple[float, float]:
    """Angular offset of pixel (px, py) from the image centre.

    Returns (horizontal, vertical) in degrees: +horizontal = right of centre,
    +vertical = above centre (image y grows downward).
    """
    if vfov_deg is None:
        vfov_deg = vfov_from_hfov(hfov_deg, width, height)
    fx = (width / 2.0) / math.tan(math.radians(hfov_deg) / 2.0)
    fy = (height / 2.0) / math.tan(math.radians(vfov_deg) / 2.0)
    ex = math.degrees(math.atan((px - width / 2.0) / fx))
    ey = math.degrees(math.atan((height / 2.0 - py) / fy))
    return ex, ey


def find_target(res, label: str, use_body_fallback: bool = True) -> TargetFix | None:
    """Locate ``label`` in one vision result, or None.

    Only face boxes from a fresh face pass are used (``res.face_rows`` is set
    on frames where faces were actually searched; other frames carry the
    previous pass's boxes, which are out of date once the camera moves).
    """
    if not label:
        return None
    img = res.frame.image
    h, w = img.shape[:2]
    if res.face_rows is not None:
        faces = [f for f in res.faces if f.label == label]
        if faces:
            f = max(faces, key=lambda f: (f.match if f.match is not None else 0.0))
            x, y, fw, fh = f.box
            return TargetFix(x + fw / 2.0, y + fh / 2.0, w, h, res.frame.mono, "face",
                             (x, y, fw, fh), f.match)
    if use_body_fallback:
        tracks = [t for t in res.tracks if t.label == label and t.track_id not in res.ambiguous]
        if tracks:
            t = max(tracks, key=lambda t: (t.box[2] - t.box[0]) * (t.box[3] - t.box[1]))
            x1, y1, x2, y2 = t.box
            hx = (x1 + x2) / 2.0
            hy = y1 + 0.12 * (y2 - y1)          # head sits near the top of a body box
            return TargetFix(hx, hy, w, h, res.frame.mono, "body",
                             (x1, y1, x2 - x1, y2 - y1), None)
    return None


class FaceFollower:
    """Holds the chosen target and turns sightings into bounded corrections."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.label: str | None = None
        self.reset()

    def reset(self) -> None:
        self.last_fix: TargetFix | None = None
        self.last_seen_mono: float | None = None
        self.used_mono: float | None = None       # frame time of the last fix acted on
        self.last_error: tuple[float, float] | None = None
        self.centered = False

    def set_label(self, label: str | None) -> None:
        if label != self.label:
            self.label = label
            self.reset()

    # ------------------------------------------------------------ looking
    def observe(self, res, valid_after: float | None) -> TargetFix | None:
        """Record a sighting from ``res`` if its frame was captured at or after
        ``valid_after`` (the head had settled). ``None`` means the camera is
        moving and no frame counts."""
        if self.label is None or valid_after is None or res.frame.mono < valid_after:
            return None
        fix = find_target(res, self.label, bool(self.cfg.get("use_body_fallback", True)))
        if fix is not None:
            self.last_fix = fix
            self.last_seen_mono = fix.frame_mono
            self.last_error = self.error_deg(fix)
        return fix

    def seen(self, now: float) -> bool:
        return (self.label is not None and self.last_seen_mono is not None
                and now - self.last_seen_mono <= float(self.cfg["lost_s"]))

    def error_deg(self, fix: TargetFix) -> tuple[float, float]:
        return pixel_error_deg(fix.x, fix.y, fix.width, fix.height, float(self.cfg["hfov_deg"]),
                               self.cfg.get("vfov_deg"))

    def fresh_fix(self, settled_mono: float | None) -> TargetFix | None:
        """The newest sighting taken after the last move settled and not yet acted on."""
        f = self.last_fix
        if f is None or settled_mono is None:
            return None
        if f.frame_mono < settled_mono + float(self.cfg["settle_s"]):
            return None
        if self.used_mono is not None and f.frame_mono <= self.used_mono:
            return None
        return f

    # ------------------------------------------------------------- moving
    def correction(self, fix: TargetFix, pose: tuple[float, float],
                   limits: dict[str, tuple[float, float]]) -> tuple[float, float] | None:
        """Absolute (pan, tilt) target that re-centres ``fix``, or None when the
        face is already inside the dead band or the travel limit blocks it."""
        self.used_mono = fix.frame_mono
        ex, ey = self.error_deg(fix)
        dead = float(self.cfg["deadband_deg"])
        if abs(ex) <= dead and abs(ey) <= dead:
            self.centered = True
            return None
        self.centered = False
        gain = float(self.cfg["gain"])
        cap = float(self.cfg["max_step_deg"])
        dp = 0.0 if abs(ex) <= dead else int(self.cfg["pan_dir"]) * gain * ex
        dt = 0.0 if abs(ey) <= dead else int(self.cfg["tilt_dir"]) * gain * ey
        dp = max(-cap, min(cap, dp))
        dt = max(-cap, min(cap, dt))
        margin = float(self.cfg.get("limit_margin_deg", 0.5))
        out = []
        for axis, cur, d in (("pan", pose[0], dp), ("tilt", pose[1], dt)):
            lo, hi = limits[axis]
            tgt = min(max(cur + d, lo + margin), hi - margin)
            if d == 0.0 or (tgt - cur) * d < 0:
                tgt = cur                   # never move an axis that is not asked to, or backwards
            out.append(tgt)
        if abs(out[0] - pose[0]) < 0.05 and abs(out[1] - pose[1]) < 0.05:
            return None                     # pinned at a travel limit
        return out[0], out[1]
