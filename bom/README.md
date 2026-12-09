# Bill of Materials

`bom.csv` is the single source of truth, and GitHub shows it as a searchable table. It lists everything in the CAD assembly (`000_pan-tilt-camera`), the fasteners that still need to be added to the model (910–912), and the Stage 1 power and wiring parts (920–926). Parts 920–926 aren't modelled, so they have no CAD file and no entry in `../cad/parts_register.csv`.

| Column | Meaning |
|---|---|
| `part_no` | Matches the CAD file names and `../cad/parts_register.csv` |
| `assembly` | Assembly the part belongs to (000 = top assembly) |
| `make_or_buy` | `make` (3D printed) or `buy` (purchased) |
| `material_or_vendor` | Material for made parts, brand or supplier for bought parts |
| `unit_cost_usd` | Per-unit cost. For multi-packs this is the pack price divided by the pack size. |

**Total cost:** $361.46 for every line with a known price. That includes two lines a new Stage 1 build doesn't need: the laser module (906, removed from the design) and the Raspberry Pi 5 (909, Stage 2 only).

**Stage 1 build:** $164.47 (all priced lines except 906 and 909). This excludes the magnets (905), the fasteners (910–912, from kits), the fuse holder and capacitors (925, 926, not yet bought), filament and gear grease.
