# Generators

| File | What it makes | Run |
|---|---|---|
| `pan_gears_cadquery.py` | 90T internal herringbone ring and 15T herringbone pinion (module 1.25, 20° PA, 20° helix, 10 mm face, 6:1) | `pip install cadquery`, then `python pan_gears_cadquery.py` |
| `tilt_bevel_gears_cadquery.py` | 45T / 15T straight bevel pair (module 1.25, 20° PA, 8 mm face, 3:1) | `pip install cadquery`, then `python tilt_bevel_gears_cadquery.py` |
| `tilt_bevel_gears.scad` | OpenSCAD version of the tilt bevel pair | Open in OpenSCAD |
| `make_envelopes.py` | Envelope STEP files for the purchased parts (see `../envelopes/README.md`) | `python make_envelopes.py` (standard library only) |

The gear scripts write files with their original working names (e.g. `PanRing_90T_internal_m1.25_herringbone.step`). The SolidWorks parts in `../native/` (201–204) are the master and may differ from a fresh script output. The scripts record the gear parameters and let the geometry be regenerated.
