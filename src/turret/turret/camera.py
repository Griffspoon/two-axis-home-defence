"""Camera capture thread.

Each frame gets a sequence number, a monotonic capture time and a UTC time
from the shared time base. Only the newest frame is kept; if inference falls
behind, older frames are dropped, never replayed as live video.
"""
from __future__ import annotations

import glob
import os
import sys
import threading
import time
from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class Frame:
    seq: int
    mono: float
    ts: float
    image: np.ndarray      # BGR, rotated/mirrored per settings, full field of view

    @property
    def shape(self):
        return self.image.shape


def _backend_flag(name: str) -> int:
    name = (name or "auto").lower()
    if name == "dshow":
        return cv2.CAP_DSHOW
    if name == "msmf":
        return cv2.CAP_MSMF
    if name == "v4l2":
        return cv2.CAP_V4L2
    if name == "auto":
        if sys.platform.startswith("win"):
            return cv2.CAP_DSHOW
        if sys.platform.startswith("linux"):
            return cv2.CAP_V4L2
    return cv2.CAP_ANY


def is_video_file(device) -> bool:
    return isinstance(device, str) and os.path.isfile(device) and not device.startswith("/dev/")


def camera_identity(device) -> str:
    """Stable text identity stored with the doorway calibration."""
    if isinstance(device, str) and device.startswith("/dev/"):
        return os.path.basename(device)
    if is_video_file(device):
        return "file:" + os.path.basename(device)
    return f"index:{device}"


def list_cameras(max_index: int = 6) -> list[tuple[object, str]]:
    """Candidate devices. On Linux the /dev/v4l/by-id names carry the USB identity."""
    out: list[tuple[object, str]] = []
    if sys.platform.startswith("linux"):
        for p in sorted(glob.glob("/dev/v4l/by-id/*-video-index0")):
            out.append((p, os.path.basename(p)))
        if out:
            return out
        for p in sorted(glob.glob("/dev/video*")):
            out.append((p, p))
        return out
    for i in range(max_index):
        cap = cv2.VideoCapture(i, _backend_flag("auto"))
        ok = cap.isOpened()
        if ok:
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            out.append((i, f"Camera index {i} ({w}x{h} default)"))
        cap.release()
    return out


def apply_orientation(img: np.ndarray, rotation: int, mirror: bool) -> np.ndarray:
    r = int(rotation) % 360
    if r == 90:
        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    elif r == 180:
        img = cv2.rotate(img, cv2.ROTATE_180)
    elif r == 270:
        img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    if mirror:
        img = cv2.flip(img, 1)
    return img


class CameraWorker:
    def __init__(self, cfg: dict, timebase, history=None):
        self.cfg = cfg
        self.tb = timebase
        self.history = history or (lambda *a: None)
        self._cv = threading.Condition()
        self._latest: Frame | None = None
        self._seq = 0
        self._running = False
        self._thread: threading.Thread | None = None
        self.opened = False
        self.error: str | None = None
        self.last_frame_mono: float | None = None
        self.fps = 0.0
        self.size: tuple[int, int] | None = None     # (width, height) after orientation
        self.ended = False      # video file finished
        self._fps_times: list[float] = []

    # ------------------------------------------------------------ control
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="camera", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=3)
        self._thread = None

    def restart(self) -> None:
        self.stop()
        with self._cv:
            self._latest = None
        self.start()

    # ------------------------------------------------------------- access
    def latest(self) -> Frame | None:
        with self._cv:
            return self._latest

    def wait_newer(self, seq: int, timeout: float) -> Frame | None:
        with self._cv:
            if self._latest is None or self._latest.seq <= seq:
                self._cv.wait(timeout)
            f = self._latest
            return f if f is not None and f.seq > seq else None

    def frame_age(self, now: float) -> float | None:
        return None if self.last_frame_mono is None else now - self.last_frame_mono

    def stale(self, now: float) -> bool:
        age = self.frame_age(now)
        return age is None or age > float(self.cfg["camera"]["stale_after_s"])

    # --------------------------------------------------------------- loop
    def _open(self):
        c = self.cfg["camera"]
        dev = c.get("device")
        if dev is None:
            self.error = "no camera selected"
            return None
        if isinstance(dev, str) and dev.isdigit():
            dev = int(dev)
        if isinstance(dev, str) and c.get("expected_name") and c["expected_name"] not in dev:
            self.error = f"device path does not contain '{c['expected_name']}'"
            return None
        if is_video_file(dev):
            cap = cv2.VideoCapture(dev)
        else:
            cap = cv2.VideoCapture(dev, _backend_flag(c.get("backend")))
            if cap.isOpened():
                if c.get("fourcc"):
                    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*c["fourcc"]))
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(c["width"]))
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(c["height"]))
                cap.set(cv2.CAP_PROP_FPS, float(c["fps"]))
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        if not cap.isOpened():
            self.error = f"could not open camera {dev!r}"
            cap.release()
            return None
        return cap

    def _loop(self) -> None:
        c = self.cfg["camera"]
        cap = None
        file_mode = False
        file_fps = 30.0
        next_due = 0.0
        while self._running:
            if cap is None:
                cap = self._open()
                if cap is None:
                    self.opened = False
                    time.sleep(float(c["reopen_interval_s"]))
                    continue
                file_mode = is_video_file(c.get("device"))
                file_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
                next_due = time.monotonic()
                self.opened = True
                self.ended = False
                self.error = None
                self.history("camera", "opened", f"Camera {c.get('device')!r} opened")
            if file_mode and c.get("replay_mode", "realtime") == "realtime":
                delay = next_due - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                next_due += 1.0 / file_fps
            if file_mode and c.get("replay_mode") == "every_frame":
                # do not overwrite a frame the consumer has not taken yet
                with self._cv:
                    while self._running and self._latest is not None and not getattr(self, "_taken", True):
                        self._cv.wait(0.05)
            ok, img = cap.read()
            now = time.monotonic()
            if not ok or img is None:
                if file_mode:
                    self.ended = True
                    self.opened = False
                    self.history("camera", "replay ended", "Video file finished")
                    cap.release()
                    cap = None
                    while self._running and self.ended:
                        time.sleep(0.2)
                    continue
                self.opened = False
                self.error = "camera stopped delivering frames"
                self.history("camera", "lost", "Camera stopped delivering frames (unplugged?)")
                cap.release()
                cap = None
                time.sleep(float(c["reopen_interval_s"]))
                continue
            img = apply_orientation(img, c.get("rotation", 0), c.get("mirror", False))
            self._seq += 1
            f = Frame(self._seq, now, self.tb.ts(now), img)
            self.size = (img.shape[1], img.shape[0])
            self._fps_times.append(now)
            self._fps_times = [t for t in self._fps_times if now - t <= 2.0]
            if len(self._fps_times) >= 2:
                self.fps = (len(self._fps_times) - 1) / max(1e-6, self._fps_times[-1] - self._fps_times[0])
            with self._cv:
                self._latest = f
                self._taken = False
                self.last_frame_mono = now
                self._cv.notify_all()
        if cap is not None:
            cap.release()
        self.opened = False

    def mark_taken(self) -> None:
        with self._cv:
            self._taken = True
            self._cv.notify_all()
