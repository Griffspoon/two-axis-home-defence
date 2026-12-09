"""Launch the desktop or validate a labeled local video."""

import argparse
import json
import multiprocessing
import os
import sqlite3
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, help="directory for settings and live SQLite records")
    commands = parser.add_subparsers(dest="command")
    clip = commands.add_parser("replay", help="check a labeled video in an isolated in-memory database")
    clip.add_argument("labels", type=Path)
    clip.add_argument("--realtime", action="store_true", help="pace the input and skip frames when behind")
    args = parser.parse_args()
    import cv2
    cv2.setNumThreads(min(3, os.cpu_count() or 1))
    if args.command == "replay":
        from doorway.replay import replay
        try:
            result = replay(args.labels, args.realtime)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, cv2.error) as exc:
            print(f"Unable to run replay ({exc})", file=sys.stderr)
            return 2
        print(json.dumps(result, indent=2))
        return 0 if result["passed"] else 1

    import tkinter as tk
    from tkinter import messagebox
    from doorway.ownership import exclusive
    from doorway.storage import Store
    from doorway.ui import Desktop
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    directory = (args.data_dir or base / "DoorwayLogger").resolve()
    root = tk.Tk()
    root.title("Doorway Logger")
    w, h = min(1000, root.winfo_screenwidth()-28), min(720, root.winfo_screenheight()-80)
    root.geometry(f"{max(650,w)}x{max(440,h)}")
    try:
        with exclusive(directory / "writer.lock", "Doorway Logger already has this data directory open."):
            path = directory / "doorway.sqlite3"
            store = Store(path)
            try:
                Desktop(root, store, path)
                root.mainloop()
            finally:
                store.db.close()
    except (OSError, sqlite3.Error, ValueError) as exc:
        messagebox.showerror("Doorway Logger could not open", f"{exc}\n\nData directory\n{directory}", parent=root)
        root.destroy()
        return 2
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
