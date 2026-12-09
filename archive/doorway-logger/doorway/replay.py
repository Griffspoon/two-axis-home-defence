"""Labeled video through the production detector, counter and SQLite commit path."""

import json
import math
import time
from pathlib import Path

import cv2

from .media import Frame, signature
from .monitor import READY, Monitor
from .storage import SECOND, VISIBILITY, Store
from .vision import PersonDetector


def compare(expected, actual):
    remaining = set(range(len(expected)))
    duplicates, unexpected = [], []
    for event in actual:
        candidates = [i for i, label in enumerate(expected)
                      if label["direction"] == event["direction"]
                      and label["from_s"] <= event["seconds"] <= label["to_s"]]
        available = remaining.intersection(candidates)
        if available:
            remaining.remove(min(available, key=lambda i: expected[i]["to_s"]))
        elif candidates:
            duplicates.append(event)
        else:
            unexpected.append(event)
    return [expected[i] for i in sorted(remaining)], duplicates, unexpected


def replay(label_path, realtime=False, on_frame=None, cancel=None):
    label_path = Path(label_path)
    label = json.loads(label_path.read_text(encoding="utf-8-sig"))
    basis = label.get("event_basis")
    if (basis is None and "points" in label) or basis not in (None, VISIBILITY):
        raise ValueError("Use visibility labels. Mark when a person appears or goes out of view in the video.")
    path = label_path.parent / label["video"]
    if not path.is_file():
        raise ValueError(f"Could not find replay video {path}")
    expected = label["expected"]
    for item in expected:
        if item["direction"] not in ("ENTER", "EXIT") or not 0 <= item["from_s"] <= item["to_s"] < math.inf:
            raise ValueError("Expected events need a direction and a finite time window in seconds.")
    detector = PersonDetector()
    store = Store(":memory:")
    cap = cv2.VideoCapture(str(path))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS)
        ok, image = cap.read()
        if not ok or not math.isfinite(fps) or fps <= 0:
            raise ValueError("The video must have a readable first frame and a positive frame rate.")
        base = 1_700_000_000.0
        monitor = Monitor(store, 0, base)
        h, w = image.shape[:2]
        monitor.settings.update(camera_id="replay", width=w, height=h)
        if "out_of_view_seconds" in label:
            monitor.settings["out_of_view_seconds"] = float(label["out_of_view_seconds"])
        first = Frame(0, 0, 0.0, image, signature(monitor.settings, image.shape))
        monitor.start(first, detector.detect(image), 0)
        decoded, processed, with_people, skipped = 1, 0, 0, 0
        stale, last_fresh, stamp, now = [], 0.0, 0.0, 0.0
        first_pts = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
        if not math.isfinite(first_pts):
            first_pts = 0
        begun = time.perf_counter()
        while True:
            if cancel is not None and cancel.is_set():
                raise ValueError("Replay stopped")
            ok, image = cap.read()
            if not ok:
                break
            decoded += 1
            pts = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000 - first_pts
            stamp = pts if math.isfinite(pts) and pts > stamp else stamp + 1 / fps
            if realtime:
                elapsed = time.perf_counter() - begun
                if stamp + 1 / fps < elapsed:
                    skipped += 1
                    continue
                if stamp > elapsed:
                    time.sleep(stamp - elapsed)
            boxes = detector.detect(image)
            processed += 1
            with_people += bool(boxes)
            now = time.perf_counter() - begun if realtime else stamp
            frame = Frame(decoded - 1, 0, stamp, image, signature(monitor.settings, image.shape))
            visible = monitor.process(frame, boxes, now, base + now)
            if on_frame:
                on_frame(frame, visible, store.totals())
            if now - stamp < 1:
                if now - last_fresh >= 1:
                    stale.append([round(last_fresh + 1, 4), round(now, 4)])
                last_fresh = stamp
        elapsed = time.perf_counter() - begun
        end = max(now, stamp, elapsed if realtime else 0)
        if end - last_fresh >= 1:
            stale.append([round(last_fresh + 1, 4), round(end, 4)])
        faults = [r["reason"] for r in store.diagnostics(0, monitor.utc(end) + 1, "Coverage", "Paused")
                  if r["reason"] != READY]
        monitor.close(end)
        actual = [{"direction": r["direction"], "seconds": round(r["timestamp_us"] / SECOND - base, 5)}
                  for r in reversed(list(store.latest(2**31-1)))]
        missed, duplicates, unexpected = compare(expected, actual)
        declared = label.get("frames", round(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
        if declared > 0 and decoded != declared:
            faults.append(f"Decoded {decoded} of {declared} declared frames")
        if with_people < label.get("min_person_frames", 0):
            faults.append("Too few frames with a detected person")
        return {
            "video": path.name, "event_basis": VISIBILITY, "mode": "real time" if realtime else "every frame",
            "passed": not (missed or duplicates or unexpected or stale or faults),
            "expected_counts": {d: sum(e["direction"] == d for e in expected) for d in ("ENTER", "EXIT")},
            "actual_counts": {d: sum(e["direction"] == d for e in actual) for d in ("ENTER", "EXIT")},
            "events": actual, "missed": missed, "duplicates": duplicates, "unexpected": unexpected,
            "decoded_frames": decoded, "processed_frames_after_setup": processed, "skipped_frames": skipped,
            "frames_with_people": with_people, "source_fps": round(fps, 2),
            "achieved_fps": round(processed / max(elapsed, 1e-9), 2),
            "stale_periods_seconds": stale, "faults": faults,
        }
    finally:
        cap.release()
        store.db.close()
