"""Optional face detection (YuNet) for the head crop and recognition (SFace).

Both models are OpenCV Zoo ONNX files listed in the model manifest. When a
file is missing the feature is simply unavailable; counting never depends on
it.
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from .detector import sha256_file


class FaceEngine:
    def __init__(self, manifest: dict):
        self.detector = None
        self.recognizer = None
        self.problems: list[str] = []
        base = Path(manifest.get("_base", "."))
        yspec = manifest.get("face_detector")
        sspec = manifest.get("face_recognizer")
        if yspec and yspec.get("path"):
            p = (base / yspec["path"]).resolve()
            if p.exists() and self._checksum_ok(p, yspec):
                self.detector = cv2.FaceDetectorYN.create(str(p), "", (320, 320),
                                                          float(yspec.get("score_threshold", 0.8)),
                                                          float(yspec.get("nms", 0.3)), 50)
            elif not p.exists():
                self.problems.append(f"YuNet model not found ({p.name}); head crop unavailable")
        else:
            self.problems.append("No face detector in the model manifest; head crop unavailable")
        if sspec and sspec.get("path"):
            p = (base / sspec["path"]).resolve()
            if p.exists() and self._checksum_ok(p, sspec):
                self.recognizer = cv2.FaceRecognizerSF.create(str(p), "")
            elif not p.exists():
                self.problems.append(f"SFace model not found ({p.name}); recognition unavailable")

    def _checksum_ok(self, path: Path, spec: dict) -> bool:
        want = (spec.get("sha256") or "").lower()
        if want and sha256_file(path) != want:
            self.problems.append(f"checksum mismatch for {path.name}; not loaded")
            return False
        return True

    @property
    def can_detect(self) -> bool:
        return self.detector is not None

    @property
    def can_recognize(self) -> bool:
        return self.detector is not None and self.recognizer is not None

    def detect_in_box(self, image: np.ndarray, box) -> np.ndarray | None:
        """Best face inside a person box, as a YuNet row in full-frame coordinates."""
        if self.detector is None:
            return None
        h, w = image.shape[:2]
        x1, y1, x2, y2 = [int(round(v)) for v in box[:4]]
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(w, x2), min(h, y2)
        if x2 - x1 < 20 or y2 - y1 < 20:
            return None
        # faces are in the upper part of a standing person's box
        y2h = min(y2, y1 + max(40, int((y2 - y1) * 0.5)))
        roi = image[y1:y2h, x1:x2]
        self.detector.setInputSize((roi.shape[1], roi.shape[0]))
        _, faces = self.detector.detect(roi)
        if faces is None or len(faces) == 0:
            return None
        best = max(faces, key=lambda f: f[14]).copy()
        best[0:14:2] += x1
        best[1:14:2] += y1
        return best

    def detect_all(self, image: np.ndarray, max_width: int = 960) -> list:
        """All faces in the full frame (rows in full-frame coordinates), largest first."""
        if self.detector is None:
            return []
        h, w = image.shape[:2]
        scale = min(1.0, max_width / float(w))
        img = cv2.resize(image, (int(w * scale), int(h * scale))) if scale < 1.0 else image
        self.detector.setInputSize((img.shape[1], img.shape[0]))
        _, faces = self.detector.detect(img)
        if faces is None or len(faces) == 0:
            return []
        rows = []
        for f in faces:
            f = f.copy()
            f[:14] /= scale
            rows.append(f)
        rows.sort(key=lambda f: f[2] * f[3], reverse=True)
        return rows

    def embed(self, image: np.ndarray, face_row: np.ndarray) -> np.ndarray | None:
        if not self.can_recognize:
            return None
        aligned = self.recognizer.alignCrop(image, face_row)
        return self.recognizer.feature(aligned).astype(np.float32).reshape(-1)

    def match(self, feature: np.ndarray, templates: list[tuple[str, np.ndarray]]) -> tuple[str | None, float]:
        best_label, best = None, -1.0
        for label, tpl in templates:
            s = float(self.recognizer.match(feature.reshape(1, -1), tpl.reshape(1, -1),
                                            cv2.FaceRecognizerSF_FR_COSINE))
            if s > best:
                best_label, best = label, s
        return best_label, best


def head_crop(image: np.ndarray, face_row, out_size=(240, 240)) -> np.ndarray:
    """Crop around a face (with margin), clamped to the full image boundaries."""
    h, w = image.shape[:2]
    x, y, fw, fh = [float(v) for v in face_row[:4]]
    cx, cy = x + fw / 2, y + fh / 2
    half = max(fw, fh) * 1.0
    x1, x2 = int(max(0, cx - half)), int(min(w, cx + half))
    y1, y2 = int(max(0, cy - half)), int(min(h, cy + half))
    crop = image[y1:y2, x1:x2]
    if crop.size == 0:
        return np.zeros((out_size[1], out_size[0], 3), np.uint8)
    return cv2.resize(crop, out_size)


def looks_infrared(image: np.ndarray) -> bool:
    """IR night mode delivers (nearly) grey frames."""
    small = cv2.resize(image, (64, 36))
    b, g, r = [c.astype(np.int16) for c in cv2.split(small)]
    return float(np.mean(np.abs(b - g)) + np.mean(np.abs(g - r))) < 4.0
