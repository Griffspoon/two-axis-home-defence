"""Return-to-center repeatability test: marker location and statistics.

Offsets are reported in image pixels, right and down positive. They describe
camera-view repeatability from each starting side; they do not isolate
backlash or measure angular error directly.
"""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field

import cv2
import numpy as np


@dataclass
class MarkerReference:
    template: np.ndarray          # grey patch around the marker in the reference image
    center: tuple[float, float]   # marker center in the reference image (px)
    width: int
    height: int
    rotation: int
    mirror: bool
    center_pose: tuple[float, float]


def make_reference(image_bgr: np.ndarray, roi: tuple[int, int, int, int], rotation: int,
                   mirror: bool, center_pose) -> MarkerReference:
    x1, y1, x2, y2 = roi
    x1, x2 = sorted((int(x1), int(x2)))
    y1, y2 = sorted((int(y1), int(y2)))
    if x2 - x1 < 12 or y2 - y1 < 12:
        raise ValueError("Drag a box at least 12 px wide around the marker")
    grey = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    tpl = grey[y1:y2, x1:x2].copy()
    if float(tpl.std()) < 12.0:
        raise ValueError("The selected patch has too little contrast; use a high-contrast marker")
    h, w = grey.shape
    return MarkerReference(tpl, ((x1 + x2) / 2.0, (y1 + y2) / 2.0), w, h, rotation, mirror,
                           tuple(center_pose))


def locate_marker(ref: MarkerReference, image_bgr: np.ndarray, min_score: float = 0.6,
                  ambiguity_margin: float = 0.08) -> tuple[bool, tuple[float, float] | None, str, float]:
    """Return (valid, (dx, dy) offset px, reason, score)."""
    h, w = image_bgr.shape[:2]
    if (w, h) != (ref.width, ref.height):
        return False, None, "image size differs from the reference", 0.0
    grey = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    res = cv2.matchTemplate(grey, ref.template, cv2.TM_CCOEFF_NORMED)
    _, best, _, loc = cv2.minMaxLoc(res)
    if best < min_score:
        return False, None, f"marker not found (score {best:.2f}) - obscured?", float(best)
    th, tw = ref.template.shape
    masked = res.copy()
    x0, y0 = loc
    masked[max(0, y0 - th // 2): y0 + th // 2 + 1, max(0, x0 - tw // 2): x0 + tw // 2 + 1] = -1
    second = float(masked.max())
    if best - second < ambiguity_margin:
        return False, None, f"ambiguous match (best {best:.2f}, next {second:.2f})", float(best)
    cx, cy = x0 + tw / 2.0, y0 + th / 2.0
    return True, (cx - ref.center[0], cy - ref.center[1]), "ok", float(best)


@dataclass
class Sample:
    cycle: int
    side: str              # "left" | "right"
    status: str            # "valid" | "invalid" | "failed" | "aborted"
    dx: float | None = None
    dy: float | None = None
    reason: str = ""
    utc: str = ""

    @property
    def magnitude(self) -> float | None:
        return None if self.dx is None else math.hypot(self.dx, self.dy)


def summarize(samples: list[Sample], requested_per_side: int, tolerance_px: float | None) -> dict:
    out = {"sides": {}, "counts": {}}
    for st in ("valid", "invalid", "failed", "aborted"):
        out["counts"][st] = sum(1 for s in samples if s.status == st)
    for side in ("left", "right"):
        valid = [s for s in samples if s.side == side and s.status == "valid"]
        if valid:
            out["sides"][side] = {
                "n": len(valid),
                "mean_dx": float(np.mean([s.dx for s in valid])),
                "mean_dy": float(np.mean([s.dy for s in valid])),
                "max_magnitude": float(max(s.magnitude for s in valid)),
            }
        else:
            out["sides"][side] = {"n": 0, "mean_dx": None, "mean_dy": None, "max_magnitude": None}
    requested = 2 * requested_per_side
    complete = out["counts"]["valid"] == requested and len(samples) == requested
    if tolerance_px is None:
        out["verdict"] = "measurements only" if complete else "incomplete"
    elif not complete:
        out["verdict"] = "incomplete - cannot pass"
    else:
        worst = max(s.magnitude for s in samples)
        out["verdict"] = "PASS" if worst <= float(tolerance_px) else "FAIL"
    out["complete"] = complete
    return out


def export_csv(path: str, samples: list[Sample], meta: dict, summary: dict) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        for k, v in meta.items():
            w.writerow([k, v])
        w.writerow([])
        w.writerow(["cycle", "start_side", "status", "dx_px_right", "dy_px_down", "magnitude_px",
                    "reason", "utc"])
        for s in samples:
            w.writerow([s.cycle, s.side, s.status,
                        "" if s.dx is None else f"{s.dx:.2f}",
                        "" if s.dy is None else f"{s.dy:.2f}",
                        "" if s.magnitude is None else f"{s.magnitude:.2f}", s.reason, s.utc])
        w.writerow([])
        for side, d in summary["sides"].items():
            w.writerow([f"{side}_valid_n", d["n"]])
            w.writerow([f"{side}_mean_dx_px", "" if d["mean_dx"] is None else f"{d['mean_dx']:.2f}"])
            w.writerow([f"{side}_mean_dy_px", "" if d["mean_dy"] is None else f"{d['mean_dy']:.2f}"])
            w.writerow([f"{side}_max_magnitude_px",
                        "" if d["max_magnitude"] is None else f"{d['max_magnitude']:.2f}"])
        for k, v in summary["counts"].items():
            w.writerow([f"{k}_cycles", v])
        w.writerow(["verdict", summary["verdict"]])
