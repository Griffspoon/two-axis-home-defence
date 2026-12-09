# Drawings

- **Part and assembly drawings:** none. The product is defined by the 3D model, interpreted per ASME Y14.47-2019 (see `../cad/README.md`). The models carry no PMI annotations (completeness code A1), so the model geometry is the definition.
- **Wiring:** no wiring drawings are published yet. The Stage 1 connections are listed below.
- When drawings are added, name them `[PartNo]_[description]_[Rev].pdf`, the same scheme as `../cad/`. Native drawing files (`.SLDDRW`) go in `../cad/native/`; this folder holds exports only.

## Stage 1 wiring (PC-tethered)

Part numbers refer to `../bom/bom.csv`.

### 24 V input

24 V adapter (920) → panel jack J1 (921) → 3 A blade fuse F1 (925) → main switch S1 (922) → SKR `POWER +`. The jack's negative goes directly to SKR `POWER −`. Check the jack's polarity with a meter before connecting the board.

**Bench power supply instead of the adapter (bring-up and testing):** set **24 V** with the current limit at **1.5 A**, and raise it to about **2 A** only if the supply hits its limit while both motors move. The supply's output switch takes the place of the jack, fuse and main switch; connect its leads straight to SKR `POWER +` and `POWER −`. Stage 1's average 24 V draw is about 0.4 A, so 1.5 A leaves room for acceleration peaks while still limiting the current into a wiring fault.

### Control and video

| From | To | Notes |
|---|---|---|
| PC USB port | Arducam B0205 (907) | Supplied USB cable; carries 5 V and video |
| PC USB port | SKR micro-USB | Data only; the board is powered from 24 V |
| SKR `XM` | Pan motor (901) | Four-wire harness, below |
| SKR `YM` | Tilt motor (901) | Four-wire harness, below |
| SKR `X-STOP` | Pan Hall switch (904) | Signal PC0 |
| SKR `Y-STOP` | Tilt Hall switch (904) | Signal PC1 |

### Motor harnesses

Same on both axes. Looking down at the installed board, positions 1–4 from the left: **red B−, green B+, black A+, blue A−**. With power off and the harness unplugged, check about 3.6 Ω between red and green and between black and blue, and an open circuit across the pairs.

### A3144 Hall switches

Marked face toward you, legs pointing down.

| Pin | Connection |
|---|---|
| 1 (left), supply | SKR `SPI1` +5 V, Y-spliced to both sensors |
| 2 (centre), ground | Pan: `X-STOP` GND. Tilt: `Y-STOP` GND |
| 3 (right), output | Pan: `X-STOP` signal PC0. Tilt: `Y-STOP` signal PC1. The board has a 10 kΩ pull-up to 3.3 V on each input |

Fit a 100 nF ceramic capacitor (926) across pins 1 and 2 at each sensor. The magnet's south pole must face the marked face.

### Jumpers and first checks

- Leave `X-DIAG` and `Y-DIAG` open (physical endstops).
- Leave `USB_5V` open whenever the 24 V supply is connected. To check the Hall inputs on USB power alone, fit it only with everything unplugged and the motors and 24 V disconnected, and remove it again afterwards.
- Before coupling the gears, set the motor current (`../src/turret/docs/MARLIN_SETUP.md`), check each Hall switch with `M119`, and run each loose motor slowly.
