# Turret — face-follow camera and doorway event logger

One Python application for the Windows development PC and the Raspberry Pi 5.
The camera sits on a pan/tilt bed driven by two NEMA 17 steppers. The app
shows the Arducam image, references the two axes on their A3144 Hall
switches, **keeps one chosen person's face at the centre of the frame**, holds
or sweeps the room when that person is out of view, and logs one timestamped
row for every ENTER or EXIT through the calibrated doorway. A separate bench
tool, `motor_console.py`, gives direct manual control of the motors for
commissioning.

## Face follow

1. Enroll the person on the **Recognition** tab.
2. On the **Monitor & review** tab pick them under **Face follow** and press
   **Follow**, then **Start monitoring**.

While monitoring, as soon as their face is recognised the room observation
switches to **Following target**: on each settled frame the face's offset
from the crosshair is converted to degrees (pinhole model, `follow.hfov_deg`)
and the head makes one bounded correction (`gain` × offset, at most
`max_step_deg`, inside the travel limits), waits for it to finish and settle,
then looks again. Inside `deadband_deg` it stays still. If the face turns
away, the head area of that person's labelled body track is used instead.
After `follow.lost_s` without a sighting the normal lost-person hold (timed
from the last sighting) and sweep take over, and following resumes the moment
the face is recognised again. Acquire/lose times go to the history (subsystem
`follow`); doorway counting pauses while following. **Stop following** turns
it off. Commissioning (field of view, directions, tuning):
`docs/COMMISSIONING.md` section 7.

## What is in this folder

| Path | What it is |
|---|---|
| `run_app.py` | Launches the application (`--demo` runs it against the built-in controller simulator). |
| `motor_console.py` | Bench tool for manual motor control: jog, Hall watch, position, raw G-code. Window or `--cli`. |
| `turret/` | The application package (see the module list in `turret/__init__.py`). |
| `config.example.json` | Every setting with its default. Device-specific values are `null` until commissioned. |
| `models/` | Model manifest (pins the detector, its version, thresholds and license) and model notes. |
| `tools/replay_eval.py` | Replays labeled clips through the same pipeline and reports expected vs actual events. |
| `examples/replay_clips.example.json` | Template for a labeled clip list. |
| `tests/` | Automated tests (`python -m pytest tests`). |
| `docs/MARLIN_SETUP.md` | Firmware settings for the SKR Mini E3 V3 and the tested-build record. |
| `docs/COMMISSIONING.md` | Step-by-step commissioning and the record sheet the spec asks for. |

## Install

Python 3.11 or newer (developed on Python 3.14 on Windows).

- `requirements.txt` sets the minimum versions and installs on Python 3.11 and newer.
- `requirements.lock` pins the exact versions from the development PC. It needs Python 3.12 or newer (NumPy 2.5 dropped 3.11), so on Python 3.11, such as Raspberry Pi OS Bookworm, install from `requirements.txt`.

**Windows**

```
cd src\turret
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run_app.py --demo        # try it with your webcam and the simulated controller
python run_app.py               # the real thing
```

**Raspberry Pi OS (Bookworm, 64-bit)**

```
sudo apt install python3-tk python3-venv
cd ~/pan-tilt-face-tracking-camera/src/turret
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run_app.py
```

The Pi user must be in the `dialout` group to open the SKR's serial port
(`sudo usermod -aG dialout $USER`, then log out and in). Use the stable
names under `/dev/serial/by-id/` and `/dev/v4l/by-id/` in `config.json` so a
replugged device keeps its identity.

Nothing is downloaded automatically. The person detector that ships enabled is
OpenCV's built-in HOG detector, so the app runs with no model files. The
YuNet/SFace face models and a stronger ONNX person detector are optional; see
`models/README.md`.

## First run

The first launch creates `data/config.json` from `config.example.json` and
opens in **Setup** with preview available and counting paused. Motion stays
disabled until the commissioning values are filled in. Work through
`docs/COMMISSIONING.md`; in short:

1. Flash/configure Marlin so one "mm" on X and Y equals one degree of camera
   rotation (`docs/MARLIN_SETUP.md`).
2. Use `motor_console.py` to check directions, watch each Hall input change
   only for its own magnet, and measure the tether-safe travel.
3. Fill in travel limits and homing values in `data/config.json`.
4. In the app: Connect → Home and center → Set current view as center.
5. Hold the camera at the doorway view, **Mark doorway on a still frame**
   (click A, B, then a point inside the room) → **Save doorway view**.
6. Set `homing_commissioned` to `true`. From then on a cold start with both
   devices present references both axes one at a time and goes to center.
   **Start monitoring** begins observation.

## Manual motor control

Two ways, for two stages of the build:

**In the application (normal use).** Press **Take manual control** beside
the preview. Counting pauses, incomplete crossings are discarded, both
automatic timers are cancelled and queued sweep moves are dropped. If the
head was moving you see **Stopping…** until the controller confirms. The jog
pad enables only when the stop is confirmed, both axes are referenced and
every direction input is released.

- Click the manual panel, then use the arrow keys or the on-screen buttons.
  Left/right pan, up/down tilt.
- **Step**: one press = one 1° or 5° step. Keyboard auto-repeat is ignored.
- **Hold to move**: moves at the selected speed while held. Each move is a
  short bounded segment (speed × 0.2 s); the next is sent only after a
  renewed held-input update, so release, pointer cancel, focus loss or a
  frozen UI stops the head within one segment.
- **Stop / Esc** stops and stays in Manual. At a travel limit the button
  toward the limit is disabled; the way back stays enabled.
- **Go to center**, **Set current view as center**, **Home**, and
  **Resume automatic** (which inspects fresh frames before choosing Idle
  watch or Occupied, and never resumes counting without doorway-view
  verification).
- Named views are saved, recalled, renamed, updated and deleted in the
  **Views & sweep** tab while in Manual.

**Bench tool (commissioning, before limits exist).**

```
python motor_console.py                # window; pick the port, Connect
python motor_console.py --cli --port COM5
python motor_console.py --port SIM     # practice on the simulator
```

It jogs pan/tilt by a chosen step or while held, turns the motors on/off,
reads Hall inputs (one-shot or continuous watch that logs every change),
reads and zeroes the position, sends raw G-code, and quick-stops with Esc.
It does not know where the head is and only caps each move (`--max-move`,
default 45°), so watch the cable.

## How the rules in the specification are implemented

- **One command owner.** Every motion request carries a token from
  `MotionController.acquire()`. A mode change takes a new token, so late UI or
  timer callbacks from the old owner are ignored.
- **Bounded motion.** Center, preset, sweep and follow moves are cut into ≤10°
  segments, each followed by `M400`; jog segments are speed × 0.2 s. Only one
  segment is ever in flight, which bounds residual travel if USB drops.
  Positions are always shown as estimates: `M400` cannot detect missed steps.
- **Referencing.** Host-side with `M119`: clear an already-active input
  within the release allowance, back off, search in the configured direction
  within the maximum travel and timeout, back off, approach slowly from the
  same side, then `G92` the reference. One axis at a time (tilt then pan by
  default). A failure names the axis and reason and never proceeds to center.
- **Doorway counting** follows section 6 exactly (`turret/doorway.py`): two
  consecutive fresh observations to establish a side, a dead band, the finite
  segment test, first-opposite-side timestamp, 0.5 s gap reset, ambiguous
  overlaps discarded. Counting runs only at the saved doorway pose, after
  settling, with the view verified, fresh frames, writable storage and a
  valid clock. Any move closes the session first.
- **Events** are written one per transaction with a pre-allocated
  `event_id` reused on retries and a unique (session, track, transition)
  key. The UI shows an event only after its commit.
- **Coverage** is recorded as covered/paused intervals with reasons and a
  checkpoint every 10 s; an unclean restart closes the old interval at its
  last checkpoint and the gap is reported as Unknown.

## Tests

```
pip install -r requirements-dev.txt
python -m pytest tests
```

The tests cover the doorway rule, observation timers (including the 10 s /
3 min, 90 s / 1 min and coincident-deadline cases), the tracker, storage
retry/duplicate/restart/export, the coverage report (the 60-minute example),
presets and route rules, repeatability statistics, homing/stop/limits/faults
against the simulator, and an end-to-end run of the application core with a
synthetic camera. They do not replace the hardware acceptance tests in
section 9 of the specification, which need the real camera, board and room.
