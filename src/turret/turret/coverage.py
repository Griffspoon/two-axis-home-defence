"""Doorway coverage report: how much of a period could the program count?"""
from __future__ import annotations

import csv

from .timebase import iso_from_ts


def compute_coverage(intervals: list[dict], start_ts: float, end_ts: float,
                     now_ts: float, current_run_id: str | None = None) -> dict:
    """Clip recorded intervals to [start_ts, end_ts) and fill the rest as Unknown.

    Each interval: {state: covered|paused, reason, start_ts, end_ts|None, run_id,
    last_checkpoint_ts, calibration_id}. An interval still open in the current
    run ends at ``now_ts``; one left open by another run ends at that run's
    last checkpoint (never counting the outage as watched time).
    """
    if end_ts <= start_ts:
        raise ValueError("End of range must be after the start")
    segs = []
    for iv in intervals:
        s = float(iv["start_ts"])
        e = iv.get("end_ts")
        if e is None:
            if current_run_id is not None and iv.get("run_id") == current_run_id:
                e = now_ts
            else:
                e = iv.get("last_checkpoint_ts") or s
        e = float(e)
        s, e = max(s, start_ts), min(e, end_ts, now_ts)
        if e > s:
            segs.append({"start_ts": s, "end_ts": e, "state": iv["state"],
                         "reason": iv["reason"], "calibration_id": iv.get("calibration_id")})
    segs.sort(key=lambda x: x["start_ts"])

    timeline = []
    cursor = start_ts
    for sg in segs:
        if sg["start_ts"] < cursor:            # defensive: never double count overlaps
            sg = dict(sg, start_ts=cursor)
            if sg["end_ts"] <= sg["start_ts"]:
                continue
        if sg["start_ts"] > cursor:
            timeline.append({"start_ts": cursor, "end_ts": sg["start_ts"], "state": "unknown",
                             "reason": "no reliable record", "calibration_id": None})
        timeline.append(sg)
        cursor = sg["end_ts"]
    if cursor < end_ts:
        timeline.append({"start_ts": cursor, "end_ts": end_ts, "state": "unknown",
                         "reason": "no reliable record" if cursor < now_ts else "in the future",
                         "calibration_id": None})

    totals = {"covered": 0.0, "paused": 0.0, "unknown": 0.0}
    for t in timeline:
        totals[t["state"]] += t["end_ts"] - t["start_ts"]
    total = end_ts - start_ts
    return {
        "start_ts": start_ts, "end_ts": end_ts, "total_s": total,
        "covered_s": totals["covered"], "paused_s": totals["paused"],
        "unknown_s": totals["unknown"],
        "covered_pct": 100.0 * totals["covered"] / total,
        "timeline": timeline,
        "no_coverage": totals["covered"] <= 0.0,
    }


def export_coverage_csv(path: str, report: dict, totals: dict | None = None) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["start_utc", "end_utc", "duration_s", "state", "reason", "calibration_id"])
        for t in report["timeline"]:
            w.writerow([iso_from_ts(t["start_ts"]), iso_from_ts(t["end_ts"]),
                        f"{t['end_ts'] - t['start_ts']:.3f}", t["state"], t["reason"],
                        t.get("calibration_id") or ""])
        w.writerow([])
        w.writerow(["range_start_utc", iso_from_ts(report["start_ts"])])
        w.writerow(["range_end_utc", iso_from_ts(report["end_ts"])])
        w.writerow(["covered_s", f"{report['covered_s']:.3f}"])
        w.writerow(["paused_s", f"{report['paused_s']:.3f}"])
        w.writerow(["unknown_s", f"{report['unknown_s']:.3f}"])
        w.writerow(["covered_pct", f"{report['covered_pct']:.2f}"])
        if totals is not None:
            w.writerow(["ENTER_total", totals.get("ENTER", 0)])
            w.writerow(["EXIT_total", totals.get("EXIT", 0)])
