# CAD

THIS DATA SET SHALL BE INTERPRETED IN ACCORDANCE WITH ASME Y14.47-2019.

| Folder | Contents | Who it's for |
|---|---|---|
| `native/` | SolidWorks parts, the top assembly `000_pan-tilt-camera.SLDASM`, and the STEP files some parts are linked to | Anyone editing the design |
| `step/` | STEP AP214 export of the top assembly: a top-level file plus one file per component. Excludes 904 and 906–909 (see *Exports*) | Anyone with any CAD program |
| `stl/` | Binary STL meshes, in millimetres, of the printed parts and the purchased parts that exported (901–903, 905) | 3D printing; GitHub shows these in an interactive viewer |
| `envelopes/` | Simple keep-out bodies for the purchased parts, not used in the assembly. They stand in for 904, 907, 908 and 909, which are missing from the STEP export | Anyone without SolidWorks who needs those parts' size and mounting holes |
| `generators/` | Scripts that generate the gears and the envelopes | Anyone changing gear or envelope parameters |

## Native files

- The assembly uses the manufacturers' models for the stepper (901), bearings (902, 903), Hall sensor (904) and camera (907), and simplified models made for this project for the controller (908) and Raspberry Pi (909). See `../THIRD_PARTY.md` for the manufacturer models' sources.
- Several parts are linked to the STEP files they were imported from: the gear generator outputs (`PanRing_…`, `PanPinion_…`, `TiltGear_…`, `MotorPinion_….step`), `17HE08-1004S.STEP`, `laser_module_10p5x19.step`, `B0205.STEP`, `Hall Effect Sensor Sunkee A3144 v4.step`, `908_controller-skr-mini-e3-v3.step` and `909_raspberry-pi-5.step`. Keep them in `native/` beside the parts, or those parts open without geometry.
- Every part and assembly carries these custom properties, matching `parts_register.csv`: `PART_NUMBER`, `NOMENCLATURE`, `REV`, `MATERIAL`, `CODE_MATURITY_STATE`, `CODE_GEOMETRY_STATE`, `CODE_ANN_ATTR_STATE`, `MODEL_UNITS`, `ORIGINAL_DESIGN_ACTIVITY`.

## Parts register (ASME Y14.47 metadata)

[`parts_register.csv`](parts_register.csv) uses the element names from ASME Y14.47-2019 Table 6-3. Notes on the values:

- **Completeness codes** (Y14.47 section 5): `CODE_MATURITY_STATE` M2 (developmental); `CODE_GEOMETRY_STATE` G3 (all features) for designed parts and manufacturer models, G2 (partial) for the simplified 908 and 909 models and the 906 laser model. Parts 105–111 and 201 are G2 because their fastener holes are cut in the top assembly, so each part file on its own is missing them (see *Fastener holes* below). They return to G3 once the holes are moved into the part files; `CODE_ANN_ATTR_STATE` A1 (no PMI annotations; the model geometry is the definition).
- **`REV_HISTORY`** points to `../CHANGELOG.md`.
- **`MODEL_PRECISION`** is the number of decimal places in millimetres.
- **`CREATE_DATE`** is the earliest dated file found for each part, so it is approximate.
- **`DATA_SET_RELEASE_DATE` / `DATA_SET_RELEASE_NAME`** are added when Rev A is released and tagged.
- **`FORMER_NAME`** (the part's name before the part-numbering scheme) and **`NATIVE_FILE`** are project columns, not Y14.47 elements.

## Part numbering

| Range | Group |
|---|---|
| 000 | Top assembly |
| 100–199 | Printed structural parts (102 is retired) |
| 200–299 | Printed gears |
| 900–919 | Purchased parts and fasteners in (or to be added to) the assembly; see `../bom/bom.csv` |
| 920–939 | Purchased power and wiring parts that aren't modelled (BOM only, no CAD file) |

## Naming

- **Native files:** `[PartNo]_[description].SLDPRT` / `.SLDASM`, e.g. `101_bottom-shaft.SLDPRT`. Native names don't carry the revision letter, because renaming a SolidWorks file breaks the assembly's references; the revision lives in the `REV` property.
- **STEP files:** the names SolidWorks gives them, `[PartNo]_[description].STEP`, without the revision letter. The top-level file finds each component by its file name, so renaming any of them breaks the assembly. The revision is in `parts_register.csv`, `../CHANGELOG.md` and the Git tag (`rev-a`).
- **STL files:** the names SolidWorks gives an assembly export, `000_pan-tilt-camera - [PartNo]_[description]-[instance].STL`. The trailing number is the instance in the assembly (the two 901 motors are `-1` and `-2`).
- Use only letters, digits, `.`, `-` and `_` in new names. The spaces in the STL names come from SolidWorks.

## Exports

Both sets are exported from the top assembly, not from the part files, because the fastener holes are assembly features (see below).

| Part | `step/` | `stl/` |
|---|---|---|
| 000 top assembly | `000_pan-tilt-camera.STEP`: a top-level file that points to the component files beside it | — |
| 101, 103–111 | `1xx_[description].STEP` | `000_pan-tilt-camera - 1xx_[description]-n.STL` |
| 201–204 | `2xx_[description].STEP` | `000_pan-tilt-camera - 2xx_[description]-n.STL` |
| 901 (×2), 902 (×2), 903 (×2), 905 (×2) | One file per part (901 has a second file, `_1`, for its second instance) | One file per instance |
| 904, 906, 907, 908, 909 | **Not exported.** Exporting them didn't work, so they are left out of the export and the top-level STEP doesn't include them. Their geometry is only in `native/`; `envelopes/` has stand-ins for 904 and 907–909 | **Not exported** |

Settings used:
- **STEP:** AP214, with *Export assembly components as separate STEP files* checked (*Tools → Options → System Options → Export*). Keep the whole `step/` folder together and don't rename anything in it: the top-level file is only a list of references to the component files.
- **STL:** exported from the assembly, binary, millimetres, SolidWorks' default resolution. Each part sits in its assembly position and orientation, so lay it flat in the slicer before printing. These are the same meshes the development prints used (print take 7 in `../CHANGELOG.md`).

Re-export STEP and STL whenever the native files change, so the three folders stay in sync.

## Fastener holes

The through-holes for the fasteners in 105–111 and 201 are cut in the top assembly, not in the part files. The assembly exports above include them; a part opened or exported on its own doesn't have them. Moving the holes into the part files would make each part complete on its own (G3) and allow exports from the part files, at their own origin and at a finer resolution for the gear flanks.
