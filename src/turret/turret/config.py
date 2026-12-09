"""Configuration and operator settings.

Two files live in the data directory:

* ``config.json``   - commissioning / device values. Edited by hand during setup.
                      Anything device-specific ships as ``null`` and blocks the
                      feature that needs it until it is filled in.
* ``settings.json`` - values the operator changes from the UI (center, timers,
                      presets, sweep route, ...). Written atomically by the app.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

AXES = ("pan", "tilt")

DEFAULT_CONFIG: dict[str, Any] = {
    "camera": {
        "device": None,          # int index (Windows), /dev/v4l/by-id/... path (Pi), or a video file
        "backend": "auto",       # auto | dshow | msmf | v4l2 | any
        "expected_name": None,   # optional text that must appear in the by-id path (Pi)
        "width": 1280,
        "height": 720,
        "fourcc": "MJPG",
        "fps": 30,
        "rotation": 0,           # 0, 90, 180, 270 (applied after capture)
        "mirror": False,
        "stale_after_s": 1.0,
        "settle_s": 0.5,         # wait after a move completes before frames count
        "reopen_interval_s": 2.0,
        "replay_mode": "realtime",  # for video files: realtime | every_frame
    },
    "controller": {
        "port": None,            # e.g. "COM5" or "/dev/serial/by-id/usb-..."; "SIM" = simulator
        "baud": 115200,
        "response_timeout_s": 2.0,
        "boot_wait_s": 6.0,
        "startup_gcode": ["M211 S0", "M84 S0", "M121", "G90"],
        "hall_poll_s": 0.5,
    },
    "axes": {
        "pan": {
            "letter": "X",
            "endstop": "x_min",
            "active_text": "TRIGGERED",
            "min_deg": None,
            "max_deg": None,
            "homing": {
                "search_dir": None,             # +1 or -1
                "max_search_deg": None,
                "timeout_s": None,
                "release_allowance_deg": None,
                "coarse_step_deg": 1.0,
                "fine_step_deg": 0.2,
                "backoff_deg": 3.0,
                "search_speed_deg_s": 15.0,
                "fine_speed_deg_s": 4.0,
                "reference_deg": 0.0,
            },
        },
        "tilt": {
            "letter": "Y",
            "endstop": "y_min",
            "active_text": "TRIGGERED",
            "min_deg": None,
            "max_deg": None,
            "homing": {
                "search_dir": None,
                "max_search_deg": None,
                "timeout_s": None,
                "release_allowance_deg": None,
                "coarse_step_deg": 1.0,
                "fine_step_deg": 0.2,
                "backoff_deg": 3.0,
                "search_speed_deg_s": 10.0,
                "fine_speed_deg_s": 3.0,
                "reference_deg": 0.0,
            },
        },
    },
    "homing_commissioned": False,   # true once the start region + homing path were verified
    "motion": {
        "goto_speed_deg_s": 30.0,
        "stop_confirm_timeout_s": 3.0,
        "position_tolerance_deg": 0.3,
        "move_timeout_margin_s": 5.0,
        "max_segment_deg": 10.0,     # longest single G1 segment for center/preset moves
        "homing_order": ["tilt", "pan"],
        "use_quickstop": False,      # True: Stop also sends M410 and then requires re-homing
    },
    "jog": {
        "speeds_deg_s": [5.0, 15.0],
        "step_sizes_deg": [1.0, 5.0],
        "step_speed_deg_s": 10.0,
        "segment_s": 0.2,
        "heartbeat_timeout_s": 0.3,
        "measured_stop_deg": {},   # filled in during commissioning, e.g. {"5.0": 1.1, "15.0": 3.2}
    },
    "detector": {
        "manifest": "models/model_manifest.json",
        "detect_width": 640,
    },
    "tracking": {
        "high_thresh": 0.5,
        "low_thresh": 0.15,
        "match_iou": 0.3,
        "low_match_iou": 0.5,
        "max_age_s": 1.0,
        "min_hits": 2,
        "ambiguity_iou": 0.3,
        "ambiguity_margin": 0.1,
        "overlap_iou": 0.4,
    },
    "doorway": {
        "band_frac": 0.02,
        "confirm_frames": 2,
        "gap_s": 0.5,
    },
    "presence": {
        "confirm_frames": 2,
        "loss_s": 0.5,
    },
    "view_check": {
        "auto_enabled": False,       # enable only after validating it on the installation
        "min_inliers": 40,
        "max_shift_frac": 0.01,
        "max_rotation_deg": 0.5,
        "max_scale_change": 0.01,
    },
    "ir_switch": {
        "brightness_jump": 0.25,     # fractional change in mean brightness between frames
    },
    "recognition": {
        "enabled": False,
        "similarity_threshold": 0.363,   # SFace cosine default; validate locally
        "min_votes": 3,
        "night_validated": False,
        "every_n_frames": 3,
        "face_every_n_frames": 2,    # whole-frame face boxes on the live view
    },
    "clock": {
        "min_valid_year": 2025,
        "jump_threshold_s": 2.0,
    },
    "observation": {
        "resume_after_video_recovery": False,
    },
    "follow": {
        # Face follow keeps one enrolled person's face at the centre of the frame.
        "hfov_deg": 66.0,            # lens horizontal field of view; measure it (COMMISSIONING.md)
        "vfov_deg": None,            # None -> derived from hfov and the frame's aspect ratio
        "pan_dir": 1,                # +1: face right of centre -> increase pan. Flip if it runs away
        "tilt_dir": 1,               # +1: face above centre -> increase tilt. Flip if it runs away
        "gain": 0.7,                 # fraction of the measured offset corrected per move
        "deadband_deg": 1.5,         # no move while the face is this close to centre
        "max_step_deg": 20.0,        # largest single correction
        "speed_deg_s": 60.0,         # speed of correction moves
        "settle_s": 0.12,            # wait after a correction before a frame counts
        "lost_s": 2.0,               # unseen this long -> Lost-person hold, then sweep
        "use_body_fallback": True,   # aim at the labelled body's head area when the face is hidden
        "limit_margin_deg": 0.5,     # stay this far inside the travel limits
    },
    "coverage": {
        "checkpoint_s": 10.0,
    },
    "debug": {
        "fail_event_writes": 0,      # >0 forces that many write failures (retry test)
    },
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "center": {"pan": None, "tilt": None},
    "hold_s": 10.0,
    "idle_s": 180.0,
    "presets": [],                    # {"id","name","pan","tilt","needs_revalidation"}
    "route": {"tilt": None, "stops": []},   # stops: {"preset_id","dwell_s"}
    "doorway_calibration_id": None,
    "reference_signature": None,
    "repeatability": {
        "left_start": {"pan": None, "tilt": None},
        "right_start": {"pan": None, "tilt": None},
        "cycles_per_side": 5,
        "tolerance_px": None,
    },
    "overlays": {"boxes": True, "faces": True, "doorway": True, "crosshair": True,
                 "labels": True},
    "follow": {"label": None},        # enrolled label to keep centred; None = follow off
}


class ConfigError(ValueError):
    pass


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def atomic_write_json(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_config(data_dir: Path) -> dict:
    path = Path(data_dir) / "config.json"
    user = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
    user = {k: v for k, v in user.items() if not k.startswith("_")}
    return deep_merge(DEFAULT_CONFIG, user)


def save_config(data_dir: Path, cfg: dict) -> None:
    atomic_write_json(Path(data_dir) / "config.json", cfg)


def is_finite_positive(x) -> bool:
    try:
        return x is not None and math.isfinite(float(x)) and float(x) > 0
    except (TypeError, ValueError):
        return False


def axis_limits(cfg: dict, axis: str) -> tuple[float | None, float | None]:
    a = cfg["axes"][axis]
    return a.get("min_deg"), a.get("max_deg")


def motion_config_problems(cfg: dict) -> list[str]:
    """Return a list of reasons motion must stay disabled (empty = ready)."""
    problems = []
    if not cfg["controller"].get("port"):
        problems.append("controller port not set")
    for axis in AXES:
        a = cfg["axes"][axis]
        lo, hi = a.get("min_deg"), a.get("max_deg")
        if lo is None or hi is None:
            problems.append(f"{axis}: travel limits not commissioned")
        elif not (float(lo) < float(hi)):
            problems.append(f"{axis}: min_deg must be below max_deg")
        h = a["homing"]
        if h.get("search_dir") not in (1, -1):
            problems.append(f"{axis}: homing search_dir must be +1 or -1")
        for key in ("max_search_deg", "timeout_s", "release_allowance_deg",
                    "coarse_step_deg", "fine_step_deg", "backoff_deg",
                    "search_speed_deg_s", "fine_speed_deg_s"):
            if not is_finite_positive(h.get(key)):
                problems.append(f"{axis}: homing {key} not set")
    for s in cfg["jog"]["speeds_deg_s"]:
        if not is_finite_positive(s):
            problems.append("jog speeds must be positive")
            break
    return problems


def reference_signature(cfg: dict) -> str:
    """Hash of everything that defines the physical reference frame.

    If this changes, saved presets may no longer point at the same views.
    """
    parts = []
    for axis in AXES:
        a = cfg["axes"][axis]
        h = a["homing"]
        parts.append([a.get("letter"), a.get("endstop"), a.get("active_text"),
                      h.get("search_dir"), h.get("reference_deg"),
                      h.get("fine_step_deg"), h.get("backoff_deg")])
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


class Settings:
    """Operator settings with validation and atomic persistence."""

    def __init__(self, data_dir: Path, cfg: dict):
        self.path = Path(data_dir) / "settings.json"
        self.cfg = cfg
        raw = {}
        if self.path.exists():
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        self.data = deep_merge(DEFAULT_SETTINGS, raw)
        self._migrate_legacy_route(raw)
        self.revalidation_flagged = self._check_reference_signature()

    # ----------------------------------------------------------- persistence
    def save(self) -> None:
        atomic_write_json(self.path, self.data)

    def _migrate_legacy_route(self, raw: dict) -> None:
        """Installations with an old {"sweep": {"tilt", "stops": [{"pan","dwell_s"}]}} keep
        their coordinates, order and dwell times as named presets."""
        legacy = raw.get("sweep")
        if not legacy or self.data["route"]["stops"]:
            return
        tilt = legacy.get("tilt")
        stops = []
        for i, s in enumerate(legacy.get("stops", []), start=1):
            pid = new_id()
            self.data["presets"].append({"id": pid, "name": f"Sweep stop {i}",
                                         "pan": float(s["pan"]), "tilt": float(tilt),
                                         "needs_revalidation": False})
            stops.append({"preset_id": pid, "dwell_s": float(s.get("dwell_s", 3.0))})
        self.data["route"] = {"tilt": tilt, "stops": stops}
        self.data.pop("sweep", None)
        self.save()

    def _check_reference_signature(self) -> bool:
        sig = reference_signature(self.cfg)
        old = self.data.get("reference_signature")
        flagged = False
        if old is not None and old != sig and self.data["presets"]:
            for p in self.data["presets"]:
                p["needs_revalidation"] = True
            flagged = True
        if old != sig:
            self.data["reference_signature"] = sig
            try:
                self.save()
            except OSError:
                pass
        return flagged

    # ------------------------------------------------------------ validation
    def _check_pose(self, pan, tilt) -> None:
        for axis, v in (("pan", pan), ("tilt", tilt)):
            try:
                fv = float(v)
            except (TypeError, ValueError):
                raise ConfigError(f"{axis}: enter a number of degrees")
            if not math.isfinite(fv):
                raise ConfigError(f"{axis}: value must be finite")
            lo, hi = axis_limits(self.cfg, axis)
            if lo is None or hi is None:
                raise ConfigError(f"{axis}: travel limits are not commissioned")
            if not (float(lo) <= fv <= float(hi)):
                raise ConfigError(f"{axis}: {fv:.2f}° is outside the travel limits "
                                  f"[{float(lo):.2f}, {float(hi):.2f}]")

    # ---------------------------------------------------------------- center
    def set_center(self, pan, tilt) -> None:
        self._check_pose(pan, tilt)   # raises before anything changes
        self.data["center"] = {"pan": float(pan), "tilt": float(tilt)}
        self.save()

    def center(self) -> tuple[float, float] | None:
        c = self.data["center"]
        if c.get("pan") is None or c.get("tilt") is None:
            return None
        return float(c["pan"]), float(c["tilt"])

    # ---------------------------------------------------------------- timers
    def set_timers(self, hold_s=None, idle_s=None) -> None:
        if hold_s is not None and not is_finite_positive(hold_s):
            raise ConfigError("Lost-person hold must be a finite positive number of seconds")
        if idle_s is not None and not is_finite_positive(idle_s):
            raise ConfigError("Empty-room timeout must be a finite positive number of seconds")
        if hold_s is not None:
            self.data["hold_s"] = float(hold_s)
        if idle_s is not None:
            self.data["idle_s"] = float(idle_s)
        self.save()

    # --------------------------------------------------------------- presets
    def presets(self) -> list[dict]:
        return self.data["presets"]

    def preset(self, pid: str) -> dict | None:
        for p in self.data["presets"]:
            if p["id"] == pid:
                return p
        return None

    def _name_taken(self, name: str, exclude_id: str | None = None) -> bool:
        return any(p["name"].strip().lower() == name.strip().lower() and p["id"] != exclude_id
                   for p in self.data["presets"])

    def add_preset(self, name: str, pan: float, tilt: float) -> dict:
        name = (name or "").strip()
        if not name:
            raise ConfigError("Enter a name for the view")
        if self._name_taken(name):
            raise ConfigError(f"A view named '{name}' already exists")
        self._check_pose(pan, tilt)
        p = {"id": new_id(), "name": name, "pan": float(pan), "tilt": float(tilt),
             "needs_revalidation": False}
        self.data["presets"].append(p)
        self.save()
        return p

    def rename_preset(self, pid: str, name: str) -> None:
        name = (name or "").strip()
        p = self.preset(pid)
        if p is None:
            raise ConfigError("View not found")
        if not name:
            raise ConfigError("Enter a name for the view")
        if self._name_taken(name, exclude_id=pid):
            raise ConfigError(f"A view named '{name}' already exists")
        p["name"] = name
        self.save()

    def update_preset_pose(self, pid: str, pan: float, tilt: float) -> None:
        p = self.preset(pid)
        if p is None:
            raise ConfigError("View not found")
        self._check_pose(pan, tilt)
        rt = self.data["route"]
        if any(s["preset_id"] == pid for s in rt["stops"]) and rt.get("tilt") is not None \
                and abs(float(tilt) - float(rt["tilt"])) > 0.05:
            raise ConfigError("This view is in the sweep route; its tilt must stay at the route tilt")
        p["pan"], p["tilt"] = float(pan), float(tilt)
        p["needs_revalidation"] = False
        self.save()

    def delete_preset(self, pid: str) -> None:
        if any(s["preset_id"] == pid for s in self.data["route"]["stops"]):
            raise ConfigError("Remove this view from the sweep route before deleting it")
        before = len(self.data["presets"])
        self.data["presets"] = [p for p in self.data["presets"] if p["id"] != pid]
        if len(self.data["presets"]) == before:
            raise ConfigError("View not found")
        self.save()

    def mark_presets_for_revalidation(self) -> None:
        for p in self.data["presets"]:
            p["needs_revalidation"] = True
        self.save()

    # ----------------------------------------------------------------- route
    def set_route(self, stops: list[dict]) -> None:
        """Replace the route atomically. stops: [{"preset_id", "dwell_s"}].

        On any validation failure the previous route is kept."""
        new_stops = []
        tilt = None
        for s in stops:
            p = self.preset(s["preset_id"])
            if p is None:
                raise ConfigError("Route refers to a view that no longer exists")
            if not is_finite_positive(s.get("dwell_s")):
                raise ConfigError(f"Dwell for '{p['name']}' must be a positive number of seconds")
            if tilt is None:
                tilt = float(p["tilt"])
            elif abs(float(p["tilt"]) - tilt) > 0.05:
                raise ConfigError(f"'{p['name']}' is at a different tilt "
                                  f"({p['tilt']:.2f}° vs {tilt:.2f}°); a sweep uses one tilt")
            self._check_pose(p["pan"], p["tilt"])
            new_stops.append({"preset_id": p["id"], "dwell_s": float(s["dwell_s"])})
        self.data["route"] = {"tilt": tilt, "stops": new_stops}
        self.save()

    def route_stops(self) -> list[dict]:
        """Resolved stops: [{"preset_id","name","pan","tilt","dwell_s","needs_revalidation"}]."""
        out = []
        for s in self.data["route"]["stops"]:
            p = self.preset(s["preset_id"])
            if p is None:
                continue
            out.append({"preset_id": p["id"], "name": p["name"], "pan": p["pan"],
                        "tilt": p["tilt"], "dwell_s": s["dwell_s"],
                        "needs_revalidation": p.get("needs_revalidation", False)})
        return out


def new_id() -> str:
    return uuid.uuid4().hex[:12]
