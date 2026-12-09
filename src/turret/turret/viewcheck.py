"""Doorway view verification: compare fixed background landmarks with the
reference image saved at calibration time.

ORB features are matched between the reference and the live frame and a
similarity transform is fitted with RANSAC. People moving in the scene become
outliers. The view matches when enough inliers agree and the fitted shift,
rotation and scale are all small. Edges are used rather than raw brightness,
so the day/infrared switch alone does not fail the check.

This check is advisory until it has been validated on the installation
(``view_check.auto_enabled``); without it the operator confirms the view.
"""
from __future__ import annotations

import math

import cv2
import numpy as np


def _prep(img: np.ndarray, width: int = 640) -> np.ndarray:
    g = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    scale = width / g.shape[1]
    g = cv2.resize(g, (width, int(round(g.shape[0] * scale))))
    return cv2.equalizeHist(g)


class ViewChecker:
    def __init__(self, reference_bgr: np.ndarray, cfg: dict):
        self.cfg = cfg
        self.orb = cv2.ORB_create(1500)
        self.ref = _prep(reference_bgr)
        self.ref_kp, self.ref_des = self.orb.detectAndCompute(self.ref, None)
        self.matcher = cv2.BFMatcher(cv2.NORM_HAMMING)

    def compare(self, live_bgr: np.ndarray) -> dict:
        live = _prep(live_bgr)
        if live.shape != self.ref.shape:
            return {"match": False, "reason": "different image size", "inliers": 0}
        kp, des = self.orb.detectAndCompute(live, None)
        if des is None or self.ref_des is None or len(kp) < 10:
            return {"match": False, "reason": "too few features", "inliers": 0}
        pairs = self.matcher.knnMatch(self.ref_des, des, k=2)
        good = [m for m, *rest in pairs if rest and m.distance < 0.75 * rest[0].distance]
        if len(good) < 10:
            return {"match": False, "reason": "too few matching landmarks", "inliers": len(good)}
        src = np.float32([self.ref_kp[m.queryIdx].pt for m in good])
        dst = np.float32([kp[m.trainIdx].pt for m in good])
        M, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=3.0)
        if M is None:
            return {"match": False, "reason": "no consistent transform", "inliers": 0}
        inliers = int(inl.sum())
        scale = math.hypot(M[0, 0], M[1, 0])
        rot = math.degrees(math.atan2(M[1, 0], M[0, 0]))
        shift_frac = math.hypot(M[0, 2], M[1, 2]) / self.ref.shape[1]
        c = self.cfg
        ok = (inliers >= int(c["min_inliers"]) and shift_frac <= float(c["max_shift_frac"])
              and abs(rot) <= float(c["max_rotation_deg"])
              and abs(scale - 1.0) <= float(c["max_scale_change"]))
        reason = "matches the saved doorway view" if ok else (
            f"view differs (inliers {inliers}, shift {shift_frac * 100:.2f}% of width, "
            f"rotation {rot:+.2f}°, scale {scale:.3f})")
        return {"match": ok, "reason": reason, "inliers": inliers, "shift_frac": shift_frac,
                "rotation_deg": rot, "scale": scale}
