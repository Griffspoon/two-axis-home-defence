# Analysis

| File | What it shows | Result |
|---|---|---|
| `design-calcs.xlsx`, sheet *Design Spec* | Gear geometry, motor torque at speed, axis resolution and speed, camera angle per pixel | Pan 6:1, tilt 3:1; 53.333 and 26.667 microsteps per degree |
| `design-calcs.xlsx`, sheet *Torque Estimate* | Output torque needed per axis: inertia, gravity unbalance, bearing drag and slip-ring drag, × 1.5 safety factor | Margin ≈ 5.9× pan, 3.3× tilt (target ≥ 2×) |
| `design-calcs.xlsx`, sheet *Power Budget* | 5 V and 24 V loads, buck converter sizing, supply and slip-ring headroom | ≈ 70% supply headroom at peak (Stage 2) |
| `design-calcs.xlsx`, sheet *Design Spec*, *Architecture* and *Software* rows | How the axes, bearings, homing, slip rings (Stage 2) and software fit together | — |
| `../cad/generators/` | Parametric gear generators | — |

The results are formulas saved with their calculated values, so they show in any spreadsheet viewer and recalculate when you change the blue input cells.

## Inputs and assumptions

The workbook matches the Stage 1 build: 2 × 6806ZZ on pan and 2 × 6804ZZ on tilt, a 24 V supply, one Arducam B0205 camera, the SKR Mini E3 V3 running stock Marlin, and no laser.

- **Bearings:** shielded (ZZ), so the seal-drag terms are zero. Type `2RS` in *Torque Estimate* row 7 to see the sealed case; the seal inputs are set for the 6804 and 6806.
- **Slip-ring drag** (0.05 N·m per axis) is a Stage 2 load. Stage 1 has no slip rings, so it is extra margin today.
- **Camera field of view** is the B0205 datasheet value (100° horizontal). The application uses the value measured during commissioning (`follow.hfov_deg`).

## Open item

- **Rotating masses** (0.2 kg tilt, 1 kg pan) are estimates. Weigh the printed assemblies, update *Torque Estimate* row 8, and check that both margins stay above 2×.
