"""Vision pipeline shared by live monitoring and recorded-clip replay.

frame -> person detector (full, uncropped frame) -> tracker -> optional face
work for the selected head view and recognition labels.
"""
from __future__ import annotations

import collections
import time
from dataclasses import dataclass, field

import numpy as np

from .faces import FaceEngine, head_crop, looks_infrared
from .tracker import ByteTracker


@dataclass
class TrackInfo:
    track_id: int
    box: tuple
    foot: tuple
    score: float
    label: str | None = None


@dataclass
class FaceInfo:
    """A face found anywhere in the frame (display and enrollment only; never counted)."""
    box: tuple                  # x, y, w, h in full-frame pixels
    score: float
    label: str | None = None
    match: float | None = None  # best similarity to an enrolled label


@dataclass
class VisionResult:
    frame: object                     # camera.Frame
    tracks: list[TrackInfo]
    ambiguous: set
    infrared: bool
    scene_jump: bool
    detect_ms: float
    head: np.ndarray | None = None
    head_status: str = ""
    face_box: tuple | None = None
    raw_detections: int = 0
    faces: list = field(default_factory=list)       # [FaceInfo]
    face_rows: list | None = None                   # YuNet rows, only on frames where faces ran


class VisionPipeline:
    def __init__(self, cfg: dict, detector, faces: FaceEngine | None, templates=None):
        self.cfg = cfg
        self.detector = detector
        self.faces = faces
        self.templates = templates or (lambda: [])
        self.tracker = ByteTracker(**cfg["tracking"])
        self._prev_brightness: float | None = None
        self._prev_ir: bool | None = None
        self._votes: dict[int, collections.deque] = {}
        self._labels: dict[int, str] = {}
        self._frame_count = 0
        self._last_faces: list = []

    def reset_tracks(self) -> None:
        self.tracker.reset()
        self._votes.clear()
        self._labels.clear()

    def clear_unstable(self) -> None:
        self.tracker.tracks = [t for t in self.tracker.tracks if t.confirmed]
        self._votes.clear()

    def process(self, frame, selected_track: int | None = None,
                recognition: bool = False, find_faces: bool = False) -> VisionResult:
        self._frame_count += 1
        img = frame.image
        t0 = time.perf_counter()
        dets = self.detector.detect(img)
        detect_ms = (time.perf_counter() - t0) * 1000.0

        ir = looks_infrared(img)
        small = img[::8, ::8]
        bright = float(small.mean())
        jump = False
        if self._prev_brightness is not None and self._prev_brightness > 1.0:
            rel = abs(bright - self._prev_brightness) / self._prev_brightness
            jump = rel > float(self.cfg["ir_switch"]["brightness_jump"])
        if self._prev_ir is not None and ir != self._prev_ir:
            jump = True
        self._prev_brightness, self._prev_ir = bright, ir
        if jump:
            self.clear_unstable()

        live, ambiguous = self.tracker.update(dets, frame.mono)
        alive_ids = {t.track_id for t in self.tracker.tracks}
        for tid in list(self._labels):
            if tid not in alive_ids:
                self._labels.pop(tid, None)
                self._votes.pop(tid, None)

        rc = self.cfg["recognition"]
        rec_ok = (recognition and self.faces is not None and self.faces.can_recognize
                  and (not ir or rc.get("night_validated", False)))
        if rec_ok and self._frame_count % max(1, int(rc["every_n_frames"])) == 0:
            self._recognize(img, live, ambiguous)

        tracks = [TrackInfo(t.track_id, tuple(float(v) for v in t.box), t.foot, t.score,
                            self._labels.get(t.track_id) if rec_ok and t.track_id not in ambiguous
                            else None)
                  for t in live]

        res = VisionResult(frame, tracks, ambiguous, ir, jump, detect_ms, raw_detections=len(dets))
        if find_faces and self.faces is not None and self.faces.can_detect:
            every = max(1, int(rc.get("face_every_n_frames", 2)))
            if self._frame_count % every == 0:
                rows = self.faces.detect_all(img)
                self._last_faces = self._describe_faces(img, rows, rec_ok)
                res.face_rows = rows
            res.faces = self._last_faces
        else:
            self._last_faces = []
        if selected_track is not None:
            sel = next((t for t in tracks if t.track_id == selected_track), None)
            if sel is None:
                res.head_status = "Track lost"
            elif self.faces is None or not self.faces.can_detect:
                res.head_status = "Face detector not installed"
            else:
                face = self.faces.detect_in_box(img, sel.box)
                if face is None:
                    res.head_status = "Face unavailable"
                else:
                    res.head = head_crop(img, face)
                    res.face_box = tuple(float(v) for v in face[:4])
                    res.head_status = "Face visible"
        return res

    def _describe_faces(self, img, rows, rec_ok: bool) -> list:
        out = []
        templates = self.templates() if rec_ok else []
        thr = float(self.cfg["recognition"]["similarity_threshold"])
        for r in rows:
            fi = FaceInfo(tuple(float(v) for v in r[:4]), float(r[14]))
            if templates:
                feat = self.faces.embed(img, r)
                if feat is not None:
                    label, score = self.faces.match(feat, templates)
                    fi.match = score
                    fi.label = label if score >= thr else None
            out.append(fi)
        return out

    def _recognize(self, img, live, ambiguous) -> None:
        templates = self.templates()
        if not templates:
            return
        rc = self.cfg["recognition"]
        boxes = {t.track_id: t.box for t in live}
        for t in live:
            if t.track_id in ambiguous:
                self._votes.pop(t.track_id, None)
                self._labels.pop(t.track_id, None)
                continue
            face = self.faces.detect_in_box(img, t.box)
            if face is None:
                continue
            fx, fy = face[0] + face[2] / 2, face[1] + face[3] / 2
            owners = [tid for tid, b in boxes.items() if b[0] <= fx <= b[2] and b[1] <= fy <= b[3]]
            if owners != [t.track_id]:
                continue        # face not unambiguously this track's
            feat = self.faces.embed(img, face)
            if feat is None:
                continue
            label, score = self.faces.match(feat, templates)
            v = self._votes.setdefault(t.track_id, collections.deque(maxlen=6))
            v.append(label if score >= float(rc["similarity_threshold"]) else None)
            named = [x for x in v if x is not None]
            if named and len(set(named)) == 1 and len(named) >= int(rc["min_votes"]):
                self._labels[t.track_id] = named[0]
            elif len(set(named)) > 1:
                self._labels.pop(t.track_id, None)
