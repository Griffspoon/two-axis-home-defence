#!/usr/bin/env python3
"""Replay labeled clips through the same vision + doorway pipeline as live input.

    python tools/replay_eval.py examples/replay_clips.example.json
    python tools/replay_eval.py clips.json --live-pacing --csv report.csv

For each clip: expected vs actual ENTER/EXIT counts, missed events,
duplicates/extras, achieved processing frame rate and stale-frame periods.

--live-pacing  behaves like the live camera: frames that arrive while the
               previous one is still being processed are dropped (never
               replayed late). Use it on the Pi to see the effect of a slow
               detector. Without it every frame is processed.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from turret.camera import Frame, apply_orientation          # noqa: E402
from turret.config import DEFAULT_CONFIG, deep_merge         # noqa: E402
from turret.detector import build_detector, load_manifest    # noqa: E402
from turret.doorway import DoorwayCalibration, DoorwayCounter, DoorwayGeometry  # noqa: E402
from turret.pipeline import VisionPipeline                   # noqa: E402

APP_DIR = Path(__file__).resolve().parents[1]


def match_events(expected: list[dict], actual: list[dict], tol: float):
    """Greedy match by direction within tol seconds. Returns (matched, missed, extra)."""
    used = set()
    matched, missed = [], []
    for e in sorted(expected, key=lambda x: x["t"]):
        best, bi = None, None
        for i, a in enumerate(actual):
            if i in used or a["direction"] != e["direction"]:
                continue
            d = abs(a["t"] - e["t"])
            if d <= tol and (best is None or d < best):
                best, bi = d, i
        if bi is None:
            missed.append(e)
        else:
            used.add(bi)
            matched.append((e, actual[bi]))
    extra = [a for i, a in enumerate(actual) if i not in used]
    return matched, missed, extra


def run_clip(clip: dict, cfg: dict, manifest: dict, base: Path, live_pacing: bool) -> dict:
    path = (base / clip["video"]).resolve()
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return {"clip": clip["video"], "error": f"cannot open {path}"}
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    detector = build_detector(manifest, int(cfg["detector"]["detect_width"]))
    pipe = VisionPipeline(cfg, detector, None)
    counter = None
    events = []
    n_read = n_proc = 0
    busy_until = 0.0
    stale_periods = []
    last_proc_t = None
    t_start = time.perf_counter()
    while True:
        ok, img = cap.read()
        if not ok:
            break
        n_read += 1
        t = (cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0) or (n_read - 1) / fps
        if live_pacing and t < busy_until:
            continue
        img = apply_orientation(img, clip.get("rotation", 0), clip.get("mirror", False))
        h, w = img.shape[:2]
        if counter is None:
            c = clip["calibration"]
            cal = DoorwayCalibration("replay", tuple(c["a"]), tuple(c["b"]), tuple(c["inside"]),
                                     w, h, clip.get("rotation", 0), clip.get("mirror", False),
                                     "replay", float(c.get("band_frac", cfg["doorway"]["band_frac"])))
            counter = DoorwayCounter(DoorwayGeometry(cal, w, h), cfg["doorway"]["confirm_frames"],
                                     cfg["doorway"]["gap_s"])
        p0 = time.perf_counter()
        res = pipe.process(Frame(n_read, t, t, img))
        dt = time.perf_counter() - p0
        n_proc += 1
        if live_pacing:
            busy_until = t + dt
        if last_proc_t is not None and t - last_proc_t > float(cfg["camera"]["stale_after_s"]):
            stale_periods.append((round(last_proc_t, 2), round(t, 2)))
        last_proc_t = t
        if res.scene_jump:
            counter.rebaseline_all()
        if res.ambiguous:
            counter.discard_pending(res.ambiguous)
        for tr in res.tracks:
            if tr.track_id in res.ambiguous:
                continue
            ev = counter.update(tr.track_id, tr.foot, t, t)
            if ev:
                events.append({"direction": ev.direction, "t": round(ev.ts, 2),
                               "track": ev.track_id})
    cap.release()
    wall = time.perf_counter() - t_start
    exp = clip.get("expected", [])
    tol = float(clip.get("tolerance_s", 1.0))
    matched, missed, extra = match_events(exp, events, tol)
    return {
        "clip": clip["video"], "lighting": clip.get("lighting", ""),
        "expected_enter": sum(1 for e in exp if e["direction"] == "ENTER"),
        "expected_exit": sum(1 for e in exp if e["direction"] == "EXIT"),
        "actual_enter": sum(1 for e in events if e["direction"] == "ENTER"),
        "actual_exit": sum(1 for e in events if e["direction"] == "EXIT"),
        "missed": len(missed), "extra_or_duplicate": len(extra),
        "frames_read": n_read, "frames_processed": n_proc,
        "achieved_fps": round(n_proc / wall, 2) if wall > 0 else 0.0,
        "stale_periods": stale_periods, "events": events,
        "missed_detail": missed, "extra_detail": extra,
        "pass": not missed and not extra,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clips", help="JSON file listing clips, calibrations and expected events")
    ap.add_argument("--config", help="config.json to take tracking/doorway settings from")
    ap.add_argument("--live-pacing", action="store_true")
    ap.add_argument("--csv", help="write a summary CSV here")
    args = ap.parse_args()
    spec_path = Path(args.clips).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    user = json.loads(Path(args.config).read_text(encoding="utf-8")) if args.config else {}
    cfg = deep_merge(DEFAULT_CONFIG, {k: v for k, v in user.items() if not k.startswith("_")})
    manifest = load_manifest(APP_DIR, cfg["detector"]["manifest"])
    results = [run_clip(c, cfg, manifest, spec_path.parent, args.live_pacing) for c in spec["clips"]]
    keys = ["clip", "lighting", "expected_enter", "actual_enter", "expected_exit", "actual_exit",
            "missed", "extra_or_duplicate", "frames_read", "frames_processed", "achieved_fps", "pass"]
    for r in results:
        if "error" in r:
            print(f"{r['clip']}: ERROR {r['error']}")
            continue
        print(f"\n{r['clip']} [{r['lighting']}]  {'PASS' if r['pass'] else 'FAIL'}")
        print(f"  ENTER expected {r['expected_enter']} actual {r['actual_enter']}   "
              f"EXIT expected {r['expected_exit']} actual {r['actual_exit']}")
        print(f"  missed {r['missed']}  extra/duplicate {r['extra_or_duplicate']}  "
              f"processed {r['frames_processed']}/{r['frames_read']} frames at {r['achieved_fps']} fps")
        if r["stale_periods"]:
            print(f"  stale periods (s): {r['stale_periods']}")
        for m in r["missed_detail"]:
            print(f"    missed   {m['direction']} at {m['t']} s")
        for x in r["extra_detail"]:
            print(f"    extra    {x['direction']} at {x['t']} s (track {x['track']})")
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=keys + ["stale_periods"])
            w.writeheader()
            for r in results:
                if "error" not in r:
                    w.writerow({k: r[k] for k in keys} | {"stale_periods": r["stale_periods"]})
    sys.exit(0 if all(r.get("pass") for r in results) else 1)


if __name__ == "__main__":
    main()
