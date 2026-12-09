"""Person detectors.

The detector is chosen by ``models/model_manifest.json`` so the exact model,
version, preprocessing, person class, thresholds and license are pinned with
the application:

* ``opencv-hog``    - OpenCV's built-in HOG + linear SVM people detector.
                      Ships inside OpenCV, so it works with no model file.
                      Weak on partial views and small people; use it to bring
                      the system up, then switch to an ONNX model.
* ``yolov8-onnx``   - a YOLOv8-format ONNX export (output 1x(4+C)xN) run
                      through OpenCV DNN.
* ``yolov5-onnx``   - a YOLOv5-format ONNX export (output 1xNx(5+C)).

All boxes are returned in full-frame pixel coordinates.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np


class DetectorError(Exception):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class HogDetector:
    name = "opencv-hog"

    def __init__(self, spec: dict, detect_width: int):
        if not hasattr(cv2, "HOGDescriptor"):
            raise DetectorError(
                f"this OpenCV build ({cv2.__version__}) has no HOG detector. OpenCV 5 moved it to "
                f"the contrib package: pip uninstall opencv-python, then pip install "
                f"opencv-contrib-python")
        self.hog = cv2.HOGDescriptor()
        self.hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        self.detect_width = detect_width
        self.hit_threshold = float(spec.get("hit_threshold", 0.0))
        self.score_scale = float(spec.get("score_scale", 1.0))
        self.nms = float(spec.get("nms", 0.45))
        self.description = f"OpenCV {cv2.__version__} HOG people detector"

    def detect(self, image: np.ndarray) -> list[tuple]:
        h, w = image.shape[:2]
        scale = min(1.0, self.detect_width / float(w))
        small = cv2.resize(image, (int(w * scale), int(h * scale))) if scale < 1.0 else image
        rects, weights = self.hog.detectMultiScale(small, hitThreshold=self.hit_threshold,
                                                   winStride=(8, 8), padding=(8, 8), scale=1.05)
        if len(rects) == 0:
            return []
        boxes, scores = [], []
        for (x, y, bw, bh), wt in zip(rects, np.ravel(weights)):
            # HOG boxes include margin around the body; shrink slightly so the
            # bottom edge sits closer to the feet.
            boxes.append([x / scale, y / scale, bw / scale, bh / scale * 0.95])
            scores.append(float(1.0 / (1.0 + np.exp(-self.score_scale * wt))))
        keep = cv2.dnn.NMSBoxes(boxes, scores, 0.0, self.nms)
        out = []
        for i in np.array(keep).reshape(-1):
            x, y, bw, bh = boxes[i]
            out.append((x, y, x + bw, y + bh, scores[i]))
        return out


class OnnxYoloDetector:
    def __init__(self, spec: dict, base_dir: Path):
        path = (base_dir / spec["path"]).resolve()
        if not path.exists():
            raise DetectorError(f"model file not found: {path}")
        want = (spec.get("sha256") or "").lower()
        if want:
            got = sha256_file(path)
            if got != want:
                raise DetectorError(f"model checksum mismatch for {path.name}: {got}")
        self.net = cv2.dnn.readNetFromONNX(str(path))
        self.kind = spec["type"]
        self.size = int(spec.get("input_size", 640))
        self.person_class = int(spec.get("person_class", 0))
        self.conf = float(spec.get("confidence", 0.35))
        self.nms = float(spec.get("nms", 0.45))
        self.description = f"{spec.get('name', path.name)} {spec.get('version', '')}".strip()

    def detect(self, image: np.ndarray) -> list[tuple]:
        h, w = image.shape[:2]
        s = self.size
        r = min(s / w, s / h)
        nw, nh = int(round(w * r)), int(round(h * r))
        px, py = (s - nw) // 2, (s - nh) // 2
        canvas = np.full((s, s, 3), 114, dtype=np.uint8)
        canvas[py:py + nh, px:px + nw] = cv2.resize(image, (nw, nh))
        blob = cv2.dnn.blobFromImage(canvas, 1.0 / 255.0, (s, s), swapRB=True, crop=False)
        self.net.setInput(blob)
        out = self.net.forward()
        out = np.squeeze(out)
        if self.kind == "yolov8-onnx":
            if out.shape[0] < out.shape[1]:
                out = out.T                       # -> N x (4+C)
            cxcywh = out[:, :4]
            scores = out[:, 4 + self.person_class]
        else:                                     # yolov5: N x (5+C)
            cxcywh = out[:, :4]
            scores = out[:, 4] * out[:, 5 + self.person_class]
        mask = scores >= min(self.conf, 0.1)
        cxcywh, scores = cxcywh[mask], scores[mask]
        boxes = []
        for (cx, cy, bw, bh) in cxcywh:
            x1 = (cx - bw / 2 - px) / r
            y1 = (cy - bh / 2 - py) / r
            boxes.append([float(x1), float(y1), float(bw / r), float(bh / r)])
        if not boxes:
            return []
        keep = cv2.dnn.NMSBoxes(boxes, scores.astype(float).tolist(), min(self.conf, 0.1), self.nms)
        res = []
        for i in np.array(keep).reshape(-1):
            x, y, bw, bh = boxes[i]
            x1, y1 = max(0.0, x), max(0.0, y)
            x2, y2 = min(float(w), x + bw), min(float(h), y + bh)
            if x2 > x1 and y2 > y1:
                res.append((x1, y1, x2, y2, float(scores[i])))
        return res


class NullDetector:
    """Used when no person detector can be loaded: preview works, nobody is ever detected."""
    description = "NO PERSON DETECTOR - see notices"

    def detect(self, image):
        return []


def load_manifest(app_dir: Path, manifest_rel: str) -> dict:
    p = (app_dir / manifest_rel).resolve()
    if not p.exists():
        return {"detector": {"type": "opencv-hog"}, "_base": str(app_dir)}
    with open(p, encoding="utf-8") as f:
        m = json.load(f)
    m["_base"] = str(p.parent)
    return m


def build_detector(manifest: dict, detect_width: int):
    spec = manifest.get("detector", {"type": "opencv-hog"})
    t = spec.get("type", "opencv-hog")
    if t == "opencv-hog":
        return HogDetector(spec, detect_width)
    if t in ("yolov8-onnx", "yolov5-onnx"):
        return OnnxYoloDetector(spec, Path(manifest["_base"]))
    raise DetectorError(f"unknown detector type '{t}'")
