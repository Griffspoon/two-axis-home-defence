"""Prepare a private environment once, then run Doorway Logger."""

import hashlib
import os
import subprocess
import sys
import venv
from pathlib import Path

from doorway.ownership import exclusive


def main():
    if sys.version_info[:2] not in ((3, 11), (3, 12), (3, 13), (3, 14)):
        raise ValueError("Use 64-bit Python 3.11 through 3.14.")
    if sys.maxsize <= 2**32:
        raise ValueError("This release needs 64-bit Python.")
    project = Path(__file__).resolve().parent
    requirements = project / "requirements.txt"
    revision = hashlib.sha256(requirements.read_bytes()).hexdigest()[:12]
    if os.name == "nt":
        cache = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    runtime = cache / "DoorwayLogger" / f"py{sys.version_info.major}{sys.version_info.minor}-{revision}"
    python = runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    ready = runtime / ".installed"
    if not (python.is_file() and ready.is_file()):
        with exclusive(runtime.parent / "install.lock", "Another Doorway Logger installation is running."):
            if not (python.is_file() and ready.is_file()):
                print("Preparing Doorway Logger. The first launch downloads its Python packages.", flush=True)
                venv.EnvBuilder(with_pip=True).create(runtime)
                subprocess.run([str(python), "-m", "pip", "--disable-pip-version-check", "install",
                                "--only-binary=:all:", "-r", str(requirements)], check=True)
                ready.touch()
    return subprocess.call([str(python), str(project / "app.py"), *sys.argv[1:]])


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(2)
