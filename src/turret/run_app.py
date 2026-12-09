#!/usr/bin/env python3
"""Launch the Stage 1 turret application.

    python run_app.py                      # uses ./data (created on first run)
    python run_app.py --data-dir D:/turret-data
    python run_app.py --demo               # simulator controller + your webcam, separate data folder
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

DEMO_CONFIG = {
    "_comment": "Demo only: simulated controller with made-up commissioning values.",
    "camera": {"device": 0},
    "controller": {"port": "SIM", "boot_wait_s": 3.0},
    "axes": {
        "pan": {"min_deg": -150.0, "max_deg": 150.0,
                "homing": {"search_dir": -1, "max_search_deg": 200.0, "timeout_s": 90.0,
                           "release_allowance_deg": 10.0, "search_speed_deg_s": 30.0,
                           "fine_speed_deg_s": 8.0}},
        "tilt": {"min_deg": -40.0, "max_deg": 60.0,
                 "homing": {"search_dir": 1, "max_search_deg": 120.0, "timeout_s": 90.0,
                            "release_allowance_deg": 10.0, "search_speed_deg_s": 30.0,
                            "fine_speed_deg_s": 8.0}},
    },
    "homing_commissioned": True,
    "jog": {"measured_stop_deg": {"5.0": 1.0, "15.0": 3.0}},
}


def main() -> None:
    ap = argparse.ArgumentParser(description="Turret Stage 1 camera and doorway logger")
    ap.add_argument("--data-dir", default=None, help="folder for config, settings and database")
    ap.add_argument("--demo", action="store_true",
                    help="run with the built-in controller simulator in a separate data folder")
    args = ap.parse_args()

    data_dir = Path(args.data_dir) if args.data_dir else APP_DIR / ("data_demo" if args.demo else "data")
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = data_dir / "config.json"
    if not cfg_path.exists():
        if args.demo:
            cfg_path.write_text(json.dumps(DEMO_CONFIG, indent=2), encoding="utf-8")
            (data_dir / "settings.json").write_text(json.dumps({"center": {"pan": 0.0, "tilt": 0.0}}),
                                                    encoding="utf-8")
        else:
            shutil.copy(APP_DIR / "config.example.json", cfg_path)
            print(f"Created {cfg_path} from config.example.json - fill in the commissioning values.")

    try:
        import tkinter  # noqa: F401
    except ImportError:
        sys.exit("tkinter is missing. On Raspberry Pi OS: sudo apt install python3-tk")

    from turret.app import AppCore
    from turret.gui import run

    core = AppCore(data_dir, APP_DIR)
    run(core)


if __name__ == "__main__":
    main()
