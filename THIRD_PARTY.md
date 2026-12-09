# Third-Party Software and Models

The project is built with the software below. None of it is included in this repository except where noted; install it from its own source.

## Purchased-part CAD models

These manufacturer models are included in `cad/` for fit and reference only. Their copyright and terms of use stay with their publishers, and the repository's licence does not cover them.

| Part | Model | Publisher / source |
|---|---|---|
| 901 | 17HE08-1004S pancake NEMA 17 | StepperOnline (omc-stepperonline.com) |
| 902 | 6804 ball bearing, 5972K215 | McMaster-Carr |
| 903 | 6806 ball bearing, 5972K217 | McMaster-Carr |
| 904 | A3144 Hall effect sensor ("Hall Effect Sensor Sunkee A3144 v4") | GrabCAD Community Library user upload (2017), under GrabCAD's terms of use |
| 907 | B0205 USB camera | Arducam / UCTRONICS |

The 908 controller and 909 Raspberry Pi models are simplified models made for this project.

## Design tools

| Software | Used for | Licence |
|---|---|---|
| SolidWorks 2025 (Dassault Systèmes) | Part and assembly modelling, STEP/STL export | Commercial |
| CadQuery | Gear generators in `cad/generators/` | Apache-2.0 |
| OpenSCAD | Alternative tilt bevel gear script | GPL-2.0 |
| Python 3 standard library | `cad/generators/make_envelopes.py` | PSF License |

## Application (`src/turret/`)

| Package | Used for | Licence |
|---|---|---|
| Python 3.11+ with Tkinter | Runtime and user interface | PSF License |
| OpenCV (`opencv-contrib-python`) | Camera capture, HOG person detector, YuNet/SFace inference | Apache-2.0 |
| NumPy | Image and numeric arrays | BSD-3-Clause |
| pyserial | USB serial link to the controller | BSD-3-Clause |
| Pillow | Image display in the user interface | MIT-CMU |
| pytest (development only) | Automated tests | MIT |

Exact versions are pinned in `src/turret/requirements.lock`.

## Models (not included; see `src/turret/models/README.md`)

| Model | Used for | Licence |
|---|---|---|
| YuNet `face_detection_yunet_2023mar.onnx` (OpenCV Zoo) | Face detection | MIT |
| SFace `face_recognition_sface_2021dec.onnx` (OpenCV Zoo) | Face recognition | Apache-2.0 |

## Firmware

| Software | Used for | Licence |
|---|---|---|
| Marlin 2.x, BIGTREETECH SKR Mini E3 V3 build | Stepper control on the controller board; configured as described in `src/turret/docs/MARLIN_SETUP.md` | GPL-3.0 |

## Archived software (`archive/doorway-logger/`)

| Package or model | Licence |
|---|---|
| `opencv-python-headless` | Apache-2.0 |
| NumPy | BSD-3-Clause |
| `cv2-enumerate-cameras` (Windows only) | See the package's own licence |
| NanoDet-Plus `object_detection_nanodet_2022nov.onnx` (OpenCV Zoo; not included) | Apache-2.0, see `archive/doorway-logger/models/LICENSE-NanoDet.txt` |
