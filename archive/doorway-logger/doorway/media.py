"""USB capture with a restartable driver process and one waiting frame for inference."""

import json
import multiprocessing as mp
import os
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2

from .vision import PersonDetector


@dataclass(frozen=True)
class Camera:
    identity: str
    name: str
    source: int | str
    backend: int


def cameras():
    if os.name == "nt":
        from cv2_enumerate_cameras import enumerate_cameras
        return [Camera(info.path, info.name, info.index, cv2.CAP_DSHOW)
                for info in enumerate_cameras(cv2.CAP_DSHOW) if info.path]
    aliases = {}
    for directory in ("/dev/v4l/by-id", "/dev/v4l/by-path"):
        for link in sorted(Path(directory).glob("*")):
            aliases.setdefault(link.resolve(), link)
    found = []
    for node in sorted(Path("/sys/class/video4linux").glob("video*")):
        try:
            device = (node / "device").resolve()
            usb = next((p for p in (device, *device.parents) if (p / "idVendor").is_file()), None)
            if not usb:
                continue
            dev = Path("/dev") / node.name
            alias = aliases.get(dev)
            index = (node / "index").read_text().strip()
            key = str(alias) if alias else f"{device}/{index}"
            vid, pid = [(usb / field).read_text().strip() for field in ("idVendor", "idProduct")]
            name = (node / "name").read_text().strip()
            found.append(Camera(f"{vid}:{pid}/{key}", f"{name} · {node.name}", str(alias or dev), cv2.CAP_V4L2))
        except (OSError, ValueError):
            continue  # Hot unplug during enumeration.
    return found


def signature(settings, shape):
    h, w = shape[:2]
    return json.dumps([settings["camera_id"], settings["width"], settings["height"],
                       settings["rotation"], settings["mirror"], w, h], separators=(",", ":"))


def capture_device(pipe, stop, settings):
    cap = None
    try:
        cv2.setNumThreads(1)
        matches = [c for c in cameras() if c.identity == settings["camera_id"]]
        if len(matches) != 1:
            pipe.send(("error", "Selected USB camera unavailable or ambiguous"))
            return
        cam = matches[0]
        cap = cv2.VideoCapture(cam.source, cam.backend)
        if not cap.isOpened():
            pipe.send(("error", "Camera could not open. Check permissions and other camera apps."))
            return
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, settings["width"])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, settings["height"])
        rotations = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        previous, changed_at = None, time.monotonic()
        while not stop.is_set():
            ok, frame = cap.read()
            stamp = time.monotonic()
            if not ok or frame is None:
                pipe.send(("error", "Camera stopped delivering frames"))
                break
            if previous is None or previous.shape != frame.shape or cv2.norm(previous, frame, cv2.NORM_INF) > 0:
                changed_at = stamp
            elif stamp - changed_at >= 1:
                pipe.send(("error", "Camera repeated an identical frame for one second"))
                break
            previous = frame
            if settings["rotation"]:
                frame = cv2.rotate(frame, rotations[settings["rotation"]])
            if settings["mirror"]:
                frame = cv2.flip(frame, 1)
            pipe.send(("frame", stamp, frame))
    except (OSError, cv2.error, RuntimeError, ValueError) as exc:
        try:
            pipe.send(("error", str(exc)))
        except OSError:
            pass
    finally:
        if cap is not None:
            cap.release()
        pipe.close()


@dataclass(frozen=True)
class Frame:
    seq: int
    epoch: int
    mono: float
    image: object
    signature: str


class Feed:
    def __init__(self, settings):
        self.settings = dict(settings)
        self.done = threading.Event()
        self.condition = threading.Condition()
        self.raw = self.result = None
        self.messages = queue.SimpleQueue()
        self.capture_fps = self.inference_fps = 0.0
        self.epoch = self.seq = 0
        self.status = {}
        self.threads = [threading.Thread(target=fn, daemon=True)
                        for fn in (self._supervise, self._infer)]
        for thread in self.threads:
            thread.start()

    def _status(self, subsystem, event, reason):
        if self.status.get(subsystem) != (event, reason):
            self.status[subsystem] = event, reason
            self.messages.put((subsystem, event, reason))

    def _supervise(self):
        ctx = mp.get_context("spawn")
        while not self.done.is_set():
            reader, writer = ctx.Pipe(duplex=False)
            cancel = ctx.Event()
            proc = ctx.Process(target=capture_device, args=(writer, cancel, self.settings), daemon=True)
            last = None
            try:
                proc.start()
                writer.close()
                deadline = time.monotonic() + 8
                while not self.done.is_set():
                    if not reader.poll(0.10):
                        if not proc.is_alive() or time.monotonic() >= deadline:
                            raise OSError("No fresh camera frame. Reopening the selected device.")
                        continue
                    msg = reader.recv()
                    if msg[0] == "error":
                        raise OSError(msg[1])
                    _, stamp, image = msg
                    if time.monotonic() - stamp >= 1:
                        raise OSError("Camera delivery is stale")
                    deadline = stamp + 1
                    self.seq += 1
                    frame = Frame(self.seq, self.epoch, stamp, image, signature(self.settings, image.shape))
                    self.capture_fps = smooth_rate(self.capture_fps, stamp, last)
                    last = stamp
                    with self.condition:
                        self.raw = frame
                        self.condition.notify()
                    self._status("Camera", "Connected", "Receiving fresh USB frames")
            except (OSError, EOFError, RuntimeError, ValueError) as exc:
                self._status("Camera", "Unavailable", str(exc) or "Camera driver closed")
            finally:
                with self.condition:
                    self.epoch += 1
                    self.raw = self.result = None
                    self.capture_fps = self.inference_fps = 0.0
                cancel.set()
                reader.close()
                writer.close()
                if proc.pid:
                    proc.join(0.35)
                    if proc.is_alive():
                        proc.terminate()
                        proc.join(0.5)
                    if not proc.is_alive():
                        proc.close()
            self.done.wait(1.5)

    def _infer(self):
        try:
            detector = PersonDetector()
            self._status("Detector", "Ready", "Local NanoDet model loaded")
            sequence, last, epoch = -1, None, None
            while not self.done.is_set():
                with self.condition:
                    self.condition.wait_for(lambda: self.done.is_set() or
                                            (self.raw is not None and self.raw.seq != sequence))
                    if self.done.is_set():
                        return
                    frame = self.raw
                sequence = frame.seq
                boxes = detector.detect(frame.image)
                with self.condition:
                    if frame.epoch != self.epoch:
                        continue
                    self.inference_fps = smooth_rate(self.inference_fps, frame.mono,
                                                     last if epoch == frame.epoch else None)
                    last, epoch = frame.mono, frame.epoch
                    self.result = frame, boxes
        except (OSError, ValueError, cv2.error, RuntimeError) as exc:
            self._status("Detector", "Fault", str(exc))

    def close(self):
        self.done.set()
        with self.condition:
            self.condition.notify_all()
        for thread in self.threads:
            thread.join(1.6)


def smooth_rate(old, now, last):
    if last is None or now <= last:
        return 0.0
    rate = 1 / (now - last)
    return 0.85 * old + 0.15 * rate if old else rate
