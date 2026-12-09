# Pan-Tilt Face-Tracking Camera

![Pan-tilt face-tracking camera, CAD assembly](docs/images/hero.png)

**A 3D-printed two-axis camera head, driven by geared pancake NEMA 17 steppers, that keeps a chosen person's face centred in frame and logs timestamped doorway entries and exits.**

| | |
|---|---|
| **Status** | Stage 1 (PC-tethered) built: parts printed, face tracking tested on the bench |
| **Dates** | Nov 2026 – present |
| **Role** | Solo project |
| **Tools** | SolidWorks, CadQuery, OpenSCAD, Bambu Studio (dual-material printing on a Bambu Lab X2D), Python, OpenCV, Marlin firmware (full list in [THIRD_PARTY.md](THIRD_PARTY.md)) |

---

## Overview

I built this project mainly to learn NEMA stepper motors and the way they are controlled. I have a few future projects in mind that will need high-precision motion, so I wanted a simple build I could finish in a few weeks as a starting point. The idea came from several pan-tilt designs I'd seen online. After looking them over I had ideas for how they could be improved, and I started in CAD. Everything was designed in SolidWorks, with the gears generated in CadQuery and OpenSCAD.

I designed it while taking Kinematics and Machine Design, and both classes fed straight into the design parameters: the gear ratios and tooth counts, the torque margins and the axis resolution. The final design is a good deal simpler than my first concept, which was cut back to suit what I could print and what it would cost (the reasoning is in [DESIGN_DECISIONS.md](DESIGN_DECISIONS.md)).

The CAD went about as I expected. The real challenge was integration. My earlier projects were either mechanical or electronic, and this is the first where I set out to combine the two: the motors, controller, Hall switches and camera all had to fit and be wired inside printed parts. Stacked tolerances across the printed parts, bearings and gear mesh made final assembly difficult. What got me through it was the documentation I kept at every step, because I also challenged myself to follow engineering documentation practice throughout (a numbered parts register, revision control and ASME Y14.47 model data), something I had only touched on before. Computer vision was new to me as well, and the face tracking took a significant step up in my programming.

The result is a complete mechatronic system in a desk-sized package: printed herringbone and bevel gear drives, host-side homing on Hall switches, a bounded-motion safety layer that limits how far the head can travel if the USB link drops, vision-guided face follow and a timestamped event log. It is documented the way a released part would be, with a parts register, BOM, design calculations, a design-decision record and a revision history. The parts were printed on a dual-nozzle Bambu Lab X2D, with a PETG support interface under the PLA parts, so overhangs and bores come off the supports clean.

**How it works.** The head pans and tilts on printed gear drives: a fixed 90-tooth internal herringbone ring with a 15-tooth pinion on pan (6:1), and a 45/15 straight bevel pair on tilt (3:1). A BIGTREETECH SKR Mini E3 V3 running Marlin drives both motors. A Python/OpenCV application on the PC (later a Raspberry Pi 5) reads an Arducam B0205 day/night USB camera, detects and recognises faces (YuNet + SFace), and commands small, bounded moves to keep the selected person's face on the crosshair. A3144 Hall switches give each axis a reference position.

Design constraints: all structural parts printable on a X2D printer, NEMA steppers, continuous 360° rotation on both axes as the end goal, and off-the-shelf electronics, heat set inserts. 

The build runs in two stages:
1. **Stage 1 (current):** tethered to a Windows PC over USB. There are no slip rings yet, so travel is limited to about ±1 turn per axis to protect the cables.
2. **Stage 2 (planned):** standalone on a Raspberry Pi 5 with slip rings for continuous rotation.

## Key Results

- **Torque margin (calculated):** about 5.9× on pan and 3.3× on tilt, against a ≥2× target. See [`analysis/`](analysis/).
- **Resolution:** 53.333 microsteps per degree on pan and 26.667 on tilt (1.8° motors, 16 microsteps, 6:1 and 3:1).
- **Face follow:** working with the real camera on the bench (videos below).
- **Manufacturing:** every structural part and all four gears printed in PLA on a Bambu Lab X2D, with dual-material PETG support interfaces for clean down-facing surfaces. Seven print iterations in six days to reach Rev A ([CHANGELOG.md](CHANGELOG.md)).
- **Power draw:** 0.18 A at 24 V (4.4 W) from the bench supply while following a face, against a calculated Stage 1 average of about 0.4 A. Hardware acceptance tests in the [software specification](docs/stage-1_software-specification.md) (section 9) are still to be run.

### Build and videos

| | |
|---|---|
| ![Head on the bench, IR LEDs on](docs/images/photo-front.jpg) | ![Following a face, with the app on the laptop and the bench supply reading 24 V, 0.18 A](docs/images/photo-staring.jpg) |
| ![Front view](docs/images/photo-front-2.jpg) | ![Rear view: SKR Mini E3 V3 and motor wiring](docs/images/photo-rear.jpg) |
| ![Left view](docs/images/photo-left.jpg) | ![Right view](docs/images/photo-right.jpg) |
| ![Top view](docs/images/photo-top.jpg) | ![Pan gears](docs/images/pan-gears_preview.png) |

- [Tracking a face](docs/video/tracking.mp4) (39 s)
- [Scanning, then tracking](docs/video/scanning-then-tracking.mp4) (29 s)
- [Screen recording of the app while face tracking](docs/video/face-tracking-demo.mp4) (56 s)

## Requirements & Specifications

| Parameter | Target | Achieved |
|---|---|---|
| Pan range | 360° continuous | About ±1 turn (Stage 1, no slip rings) |
| Tilt range | 360° continuous | About ±1 turn (Stage 1, no slip rings) |
| Torque margin | ≥ 2× | 5.9× pan, 3.3× tilt (calculated) |
| Face follow | Keep one chosen face centred | Working on the bench |
| Entry/exit log | One timestamped row per crossing | Implemented; acceptance tests pending |
| Stage 1 parts cost | — | $164 in purchased parts, before fasteners, magnets and filament (see [`bom/`](bom/)) |

## Design

| Subsystem | Design |
|---|---|
| Pan drive | 90T internal herringbone ring fixed in the base; a 15T herringbone pinion on the pan motor walks around it. Module 1.25, 20° pressure angle, 20° helix, 10 mm face, 46.875 mm centre distance. |
| Tilt drive | 45T / 15T straight bevel pair, module 1.25, 20° pressure angle, 8 mm face, 90° shafts. |
| Motors | StepperOnline 17HE08-1004S pancake NEMA 17 on each axis (17 N·cm, 1.0 A). |
| Bearings | Metal-shielded for low drag: 2 × 6806ZZ carry the pan shaft (101) in the bearing seat (103), and 2 × 6804ZZ carry the tilt shaft under the bearing caps (107, 108). |
| Homing | A3144 Hall switch and 6 × 3 mm magnet per axis. Homing is done by the host software, not Marlin's `G28`. |
| Controller | BIGTREETECH SKR Mini E3 V3 (TMC2209 drivers), Marlin, 24 V supply. |
| Camera | Arducam B0205: 2 MP (OV2710) USB day/night camera on a 38 × 38 mm board, with IR LEDs and a motorised IR-cut filter. |
| Structure | All printed parts are PLA for Rev A, chosen for dimensional accuracy while the fits are proven. PETG is planned for the final build. |
| Laser | Removed from the design (Dec 2026): a head built to keep a face centred would point any boresighted beam at that face. The software never drove it. The Rev A model still contains the module (906) and its mount (109) until the next model update. |

| Top view | Left view |
|---|---|
| ![Top view of the assembly](docs/images/top-view.png) | ![Left view of the assembly](docs/images/left-view.png) |
| **Section through the pan drive** | **Isometric section** |
| ![Section through the pan drive](docs/images/section-pan.png) | ![Isometric section of the assembly](docs/images/section-isometric.png) |

The gears are generated parametrically: see [`cad/generators/`](cad/generators/). The reasons behind the major choices, and the alternatives that were rejected, are in **[DESIGN_DECISIONS.md](DESIGN_DECISIONS.md)**.

### Software

The application in [`src/turret/`](src/turret/) owns the camera, vision, motion and event database:

- **Face follow:** a recognised face's offset from the crosshair becomes one bounded pan/tilt correction. The app waits for the move to finish and settle, then looks again.
- **Bounded motion:** every move is split into segments of 10° or less, with only one segment in flight at a time, so a dropped USB link can't send the head far.
- **Doorway logging:** one SQLite row per ENTER or EXIT, written in a single transaction and exportable to CSV.
- **Tests:** a simulator and automated tests (`python -m pytest tests`) cover motion, homing, doorway counting, storage and face follow.

Firmware settings and commissioning are in [`src/turret/docs/`](src/turret/docs/).

## Analysis & Testing

- Torque, power budget and gear numbers: [`analysis/design-calcs.xlsx`](analysis/) (summary in [`analysis/README.md`](analysis/README.md))
- Stage 1 wiring connections: [`drawings/README.md`](drawings/README.md)
- Print iterations and the measured change in each: [CHANGELOG.md](CHANGELOG.md)
- Software requirements and hardware acceptance tests: [`docs/stage-1_software-specification.md`](docs/stage-1_software-specification.md)
- Test data: [`data/`](data/) (none recorded yet)

## What I'd Do Differently

- **Use brushless DC motors for tracking.** I started this project to learn steppers, but the tracking reacts slowly. Each correction is a full cycle: the vision code finds the face, sends G-code to the controller, waits for the steppers to finish the move and settle, then looks again. I now think brushless DC motors would give faster, more reliable tracking.
- **Keep every feature in the part files.** The fastener holes were cut in the assembly, so exports from the part files came out without them and the exports had to be redone from the assembly.


**Rev B:** Fasteners in the model, a PETG reprint, printed parts weighed and the torque margins rerun

<!-- Add what failed or surprised you in each print take; CHANGELOG.md lists what changed in each one. -->

## Repository Structure

```
├── cad/
│   ├── native/      SolidWorks parts, the top assembly (000_pan-tilt-camera) and linked STEP files
│   ├── step/        Neutral STEP exports (top-level file plus one file per component)
│   ├── stl/         Printable meshes (GitHub shows these in 3D)
│   ├── envelopes/   Optional simple keep-out bodies for purchased parts
│   └── generators/  Gear and envelope generator scripts
├── drawings/        Stage 1 wiring connection list (drawings to come)
├── bom/             Bill of materials (bom.csv)
├── analysis/        Torque, power and gear calculations
├── data/            Test data
├── src/
│   ├── turret/      Face-follow camera and doorway logger application
│   └── tools/       Bench jog tool for the steppers
├── docs/            Software specification, photos, renders and videos
└── archive/         Superseded software (doorway-logger)
```

## Build / Reproduce

1. Print the parts in `cad/stl/` in PLA with a 0.4 mm nozzle: 0.20 mm layers, 2 walls, 5 top and 3 bottom layers, 10% grid infill, automatic organic tree supports (Bambu Studio *0.20mm Standard* on a Bambu Lab X2D, textured PEI plate, 220 °C nozzle, 55 °C bed). The supports are dual-material: PLA support bodies with a 2-layer PETG interface at zero top Z distance, so the supports peel cleanly off the PLA. This needs a second filament (or the X2D's second nozzle) and a prime tower. Check the tooth roots of the 15T bevel pinion (204) on every print. The STLs are exported from the assembly, so each part sits in its assembly orientation: lay it flat in the slicer. Only the printed parts (101, 103–111, 201–204) need printing; the purchased-part meshes are for reference.
2. Buy the purchased parts in `bom/bom.csv`.
3. Wire the controller, Hall switches and camera using the connection list in `drawings/README.md`.
4. Flash and configure Marlin as described in `src/turret/docs/MARLIN_SETUP.md`.
5. Commission the axes as described in `src/turret/docs/COMMISSIONING.md`, then run `python run_app.py` from `src/turret/`.

## License

- Hardware (CAD, drawings, BOM, analysis, documentation): [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)
- Software (`src/`, `cad/generators/`, `archive/`): [MIT](LICENSE)

Third-party software and models used by the project, and their licences, are listed in [THIRD_PARTY.md](THIRD_PARTY.md).

## Contact

Griffin Wotherspoon · [LinkedIn](https://www.linkedin.com/in/griffinwotherspoon/) · griffspoon@gmail.com
