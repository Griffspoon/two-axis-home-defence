"""Local full-frame person detection and stationary-scene checks."""

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parent.parent


class PersonDetector:
    def __init__(self):
        directory = ROOT / "models"
        self.spec = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        model = (directory / self.spec["file"]).read_bytes()
        if hashlib.sha256(model).hexdigest() != self.spec["sha256"]:
            raise ValueError("Detector checksum mismatch. Restore the bundled model file.")
        self.net = cv2.dnn.readNetFromONNX(np.frombuffer(model, dtype=np.uint8))
        self.size = self.spec["input_size"]
        self.mean = np.array(self.spec["mean"], np.float32)
        self.std = np.array(self.spec["std"], np.float32)
        self.bins = np.arange(8, dtype=np.float32)
        self.levels = {}
        for stride in (8, 16, 32, 64):
            side = self.size // stride
            y, x = np.mgrid[:side, :side]
            centers = np.column_stack((x.ravel(), y.ravel())) * stride + (stride - 1) / 2
            self.levels[side * side] = stride, centers

    def detect(self, frame):
        h, w = frame.shape[:2]
        scale = self.size / max(h, w)
        sw, sh = max(1, int(w * scale)), max(1, int(h * scale))
        left, top = (self.size - sw) // 2, (self.size - sh) // 2
        rgb = np.zeros((self.size, self.size, 3), np.uint8)
        small = cv2.resize(frame, (sw, sh), interpolation=cv2.INTER_AREA)
        rgb[top:top + sh, left:left + sw] = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        blob = cv2.dnn.blobFromImage((rgb.astype(np.float32) - self.mean) / self.std)
        self.net.setInput(blob)
        outputs = self.net.forward(self.net.getUnconnectedOutLayersNames())
        boxes, scores = [], []
        for cls, reg in zip(outputs[::2], outputs[1::2]):
            cls = cls[0]
            confidence = cls[:, self.spec["person_class"]]
            ids = np.flatnonzero(confidence >= self.spec["confidence"])
            ids = ids[cls[ids].argmax(axis=1) == self.spec["person_class"]]
            if not len(ids):
                continue
            stride, centers = self.levels[len(cls)]
            logits = reg[0, ids].reshape(-1, 4, 8)
            weights = np.exp(logits - logits.max(axis=2, keepdims=True))
            distances = ((weights @ self.bins) / weights.sum(axis=2)) * stride
            low = centers[ids] - distances[:, :2]
            high = centers[ids] + distances[:, 2:]
            boxes.extend(np.column_stack((low, high - low)).tolist())
            scores.extend(confidence[ids].tolist())
        if not boxes:
            return []
        keep = cv2.dnn.NMSBoxes(boxes, scores, self.spec["confidence"], self.spec["nms_iou"])
        result = []
        for index in np.asarray(keep).ravel():
            x, y, bw, bh = boxes[index]
            x1, x2 = np.clip((np.array([x, x + bw]) - left) * w / sw, 0, w - 1)
            y1, y2 = np.clip((np.array([y, y + bh]) - top) * h / sh, 0, h - 1)
            if x2 > x1 and y2 > y1:
                result.append((float(x1), float(y1), float(x2), float(y2)))
        return result


def thumbnail(frame):
    return cv2.cvtColor(cv2.resize(frame, (96, 72), interpolation=cv2.INTER_AREA),
                        cv2.COLOR_BGR2GRAY).astype(np.float32)


def _tiles(gray):
    return gray.reshape(6, 12, 8, 12).transpose(0, 2, 1, 3).reshape(48, 144)


class SceneGuard:
    """Compare background tiles visible around people in both observations."""

    def __init__(self, reference, boxes=()):
        self.reference = _tiles(thumbnail(reference))
        self.previous_light = self.reference.mean(axis=1)
        self.previous_clear = self._clear_tiles(reference, boxes)
        self.landmarks = self.previous_clear & (self.reference.std(axis=1) >= 10)

    @staticmethod
    def _clear_tiles(frame, boxes):
        h, w = frame.shape[:2]
        clear = np.ones((6, 8), dtype=bool)
        for x1, y1, x2, y2 in boxes:
            clear[int(6*y1/h):int(6*y2/h)+1, int(8*x1/w):int(8*x2/w)+1] = False
        return clear.ravel()

    def check(self, frame, boxes):
        current = _tiles(thumbnail(frame))
        light = current.mean(axis=1)
        clear = self._clear_tiles(frame, boxes)
        common = clear & self.previous_clear
        delta = (light - self.previous_light)[common]
        self.previous_light, self.previous_clear = light, clear
        if len(delta) >= 6 and max(np.mean(delta > 32), np.mean(delta < -32)) >= 0.75:
            return "Lighting changed across the image"
        ref = self.reference
        useful = clear & self.landmarks
        if useful.sum() >= 6:
            a, b = ref[useful], current[useful]
            a = a - a.mean(axis=1, keepdims=True)
            b = b - b.mean(axis=1, keepdims=True)
            norm = np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1)
            correlations = (a * b).sum(axis=1) / np.maximum(norm, 1)
            if np.mean(correlations < 0.30) >= 0.65:
                return "Background landmarks changed"
        return None
