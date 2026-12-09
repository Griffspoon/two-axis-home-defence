"""ByteTrack-style multi-object tracker (no extra dependencies).

Two-stage association as in ByteTrack: high-confidence detections are matched
to all tracks first, then low-confidence detections are used to keep
unmatched tracks alive. Each detection goes to at most one track and each
track takes at most one detection per frame. Association uses IoU against a
constant-velocity prediction and an optimal assignment (Hungarian algorithm).

Ambiguity: when one detection overlaps two tracks almost equally, or two
confirmed tracks overlap heavily, those track IDs are reported as ambiguous
so the doorway counter can drop their pending crossings.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


def iou_matrix(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)), dtype=np.float32)
    a = a[:, None, :]
    b = b[None, :, :]
    ix1 = np.maximum(a[..., 0], b[..., 0])
    iy1 = np.maximum(a[..., 1], b[..., 1])
    ix2 = np.minimum(a[..., 2], b[..., 2])
    iy2 = np.minimum(a[..., 3], b[..., 3])
    inter = np.clip(ix2 - ix1, 0, None) * np.clip(iy2 - iy1, 0, None)
    area_a = (a[..., 2] - a[..., 0]) * (a[..., 3] - a[..., 1])
    area_b = (b[..., 2] - b[..., 0]) * (b[..., 3] - b[..., 1])
    return inter / np.maximum(area_a + area_b - inter, 1e-9)


def hungarian(cost: np.ndarray) -> list[tuple[int, int]]:
    """Minimum-cost assignment for a rectangular matrix (Kuhn-Munkres, O(n^3))."""
    n_rows, n_cols = cost.shape
    if n_rows == 0 or n_cols == 0:
        return []
    transposed = n_rows > n_cols
    c = cost.T if transposed else cost
    n, m = c.shape          # n <= m
    INF = float("inf")
    u = [0.0] * (n + 1)
    v = [0.0] * (m + 1)
    p = [0] * (m + 1)
    way = [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [INF] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = INF
            j1 = 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = c[i0 - 1, j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    pairs = [(p[j] - 1, j - 1) for j in range(1, m + 1) if p[j] != 0]
    if transposed:
        pairs = [(j, i) for i, j in pairs]
    return pairs


def match(tracks_boxes: np.ndarray, det_boxes: np.ndarray, min_iou: float):
    ious = iou_matrix(tracks_boxes, det_boxes)
    pairs = [(t, d) for t, d in hungarian(1.0 - ious) if ious[t, d] >= min_iou]
    mt = {t for t, _ in pairs}
    md = {d for _, d in pairs}
    return pairs, [t for t in range(len(tracks_boxes)) if t not in mt], \
        [d for d in range(len(det_boxes)) if d not in md], ious


@dataclass
class Track:
    track_id: int
    box: np.ndarray                 # x1,y1,x2,y2
    score: float
    first_mono: float
    last_mono: float
    vel: np.ndarray = field(default_factory=lambda: np.zeros(4, dtype=np.float32))
    hits: int = 1
    consecutive: int = 1
    confirmed: bool = False
    updated_this_frame: bool = True
    label: str | None = None

    def predict(self, mono: float) -> np.ndarray:
        dt = max(0.0, min(mono - self.last_mono, 0.5))
        return self.box + self.vel * dt

    @property
    def foot(self) -> tuple[float, float]:
        x1, y1, x2, y2 = self.box
        return float((x1 + x2) / 2.0), float(y2)


class ByteTracker:
    def __init__(self, high_thresh=0.5, low_thresh=0.15, match_iou=0.3, low_match_iou=0.5,
                 max_age_s=1.0, min_hits=2, ambiguity_iou=0.3, ambiguity_margin=0.1,
                 overlap_iou=0.4, **_ignored):
        self.high = high_thresh
        self.low = low_thresh
        self.match_iou = match_iou
        self.low_match_iou = low_match_iou
        self.max_age_s = max_age_s
        self.min_hits = min_hits
        self.amb_iou = ambiguity_iou
        self.amb_margin = ambiguity_margin
        self.overlap_iou = overlap_iou
        self.tracks: list[Track] = []
        self._next_id = 1

    def reset(self) -> None:
        self.tracks = []

    def update(self, detections: list[tuple], mono: float) -> tuple[list[Track], set[int]]:
        """detections: [(x1,y1,x2,y2,score), ...] in full-frame pixels.

        Returns (confirmed tracks updated on this frame, ambiguous track IDs)."""
        dets = np.array([d[:4] for d in detections], dtype=np.float32).reshape(-1, 4)
        scores = np.array([d[4] for d in detections], dtype=np.float32)
        hi_idx = np.where(scores >= self.high)[0]
        lo_idx = np.where((scores >= self.low) & (scores < self.high))[0]

        for t in self.tracks:
            t.updated_this_frame = False
        preds = np.array([t.predict(mono) for t in self.tracks], dtype=np.float32).reshape(-1, 4)

        ambiguous: set[int] = set()
        # ambiguity: a detection overlapping two tracks almost equally
        if len(self.tracks) >= 2 and len(dets):
            ious_all = iou_matrix(preds, dets)
            for d in range(len(dets)):
                col = np.sort(ious_all[:, d])[::-1]
                if col[0] >= self.amb_iou and col[1] >= self.amb_iou and col[0] - col[1] < self.amb_margin:
                    top = np.argsort(ious_all[:, d])[::-1][:2]
                    ambiguous.update(self.tracks[i].track_id for i in top)

        pairs, un_t, un_d, _ = match(preds, dets[hi_idx], self.match_iou)
        for ti, di in pairs:
            self._apply(self.tracks[ti], dets[hi_idx[di]], float(scores[hi_idx[di]]), mono)

        if len(lo_idx) and un_t:
            sub = preds[un_t]
            pairs2, _, _, _ = match(sub, dets[lo_idx], self.low_match_iou)
            for ti, di in pairs2:
                self._apply(self.tracks[un_t[ti]], dets[lo_idx[di]], float(scores[lo_idx[di]]), mono)

        for di in un_d:
            box = dets[hi_idx[di]]
            self.tracks.append(Track(self._next_id, box.copy(), float(scores[hi_idx[di]]),
                                     mono, mono, confirmed=self.min_hits <= 1))
            self._next_id += 1

        for t in self.tracks:
            if not t.updated_this_frame:
                t.consecutive = 0
        self.tracks = [t for t in self.tracks if mono - t.last_mono <= self.max_age_s]

        live = [t for t in self.tracks if t.confirmed and t.updated_this_frame]
        if len(live) >= 2:
            boxes = np.array([t.box for t in live], dtype=np.float32)
            ious = iou_matrix(boxes, boxes)
            for i in range(len(live)):
                for j in range(i + 1, len(live)):
                    if ious[i, j] >= self.overlap_iou:
                        ambiguous.update((live[i].track_id, live[j].track_id))
        return live, ambiguous

    def _apply(self, t: Track, box: np.ndarray, score: float, mono: float) -> None:
        dt = mono - t.last_mono
        if dt > 1e-3:
            inst = (box - t.box) / dt
            t.vel = 0.6 * t.vel + 0.4 * inst
        t.box = box.copy()
        t.score = score
        t.last_mono = mono
        t.hits += 1
        t.consecutive += 1          # reset to 0 at the end of any frame the track missed
        t.updated_this_frame = True
        if not t.confirmed and t.consecutive >= self.min_hits:
            t.confirmed = True

    def get(self, track_id: int) -> Track | None:
        for t in self.tracks:
            if t.track_id == track_id:
                return t
        return None
