# Source

| Folder | What it is |
|---|---|
| [`turret/`](turret/) | The main application: camera preview, face detection and recognition (YuNet + SFace), face follow, bounded pan/tilt motion over USB to Marlin, Hall-switch referencing, and the doorway event log (SQLite with CSV export). Includes a controller simulator, the `motor_console.py` bench tool and automated tests. Start with `turret/README.md`. |
| [`tools/jog_steppers.py`](tools/jog_steppers.py) | Minimal keyboard jog tool for the two steppers, used for the first bring-up before the main application existed. |

Runtime data (`turret/data/`: configuration, event database, enrolled face templates) is created on first run and is never committed. The face models are not included; `turret/models/README.md` says where to get them.
