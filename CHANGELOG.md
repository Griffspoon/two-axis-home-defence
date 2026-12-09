# Changelog

Revisions follow ASME Y14.35 drawing practice: Rev A is the first released design, then B, C, and so on. Each part's current revision is also stored in its `REV` property (see `cad/parts_register.csv`). Tag each release in Git (`git tag rev-a`) so any revision can be checked out later.

## [Unreleased]

- **Fixed:** Re-exported `cad/step/` and `cad/stl/` from the top assembly. The earlier exports came from the part files and were missing the fastener through-holes in 105–111 and 201, which are cut in the assembly. The new exports have every hole the printed parts had.
- **Not exported:** 904, 906, 907, 908 and 909. Exporting them didn't work, so they are missing from `cad/step/` and `cad/stl/` and exist only in `cad/native/` (envelopes for 904 and 907–909 are in `cad/envelopes/`).
- **Planned:** Move the fastener holes from the assembly into the part files, so each part is complete on its own.
- **Planned:** Add the M2 screws, M2 nuts and M3 screws to the BOM and the assembly (quantities and lengths to be confirmed).
- **Changed:** Replaced the vendor models of the controller (908) and Raspberry Pi (909) with simplified models.
- **Kept:** The manufacturers' models for 901–904 and 907.
- **Removed:** 102 bottom-shaft-lower is no longer in the assembly.
- **Planned:** Reprint in PETG after the PLA fits are confirmed.

## Rev A: [2026-12-9, when tagged]

- First released design: the Stage 1 PC-tethered build.

## Print iterations before Rev A

These are the development prints that led to Rev A. Part numbers are the new ones. All were printed in PLA on a Bambu Lab X2D (0.4 mm nozzle, Bambu Studio *0.20mm Standard* profile).

The *Measured change* column compares each take's exported meshes with the previous take: outside dimensions and enclosed volume. Volume differences under about 2% come from coarser or finer tessellation, not design changes, so they are reported as "no measurable change".

| Take | Date | Parts | Measured change | Why / what was learned |
|---|---|---|---|---|
| 1 | 2026-12-02 | Full set exported as STEP: 101–109, 201–204, top assembly | First export of the full set | [Holes for the heat set inserts too small, size of the shaft cutout for the motors too tight, general clearance issues] |
| 2 | 2026-12-02 | STL set: 101–109, 201–204 | Baseline meshes for comparison: 101 is 36 × 36 × 30 mm; 102 is a separate 6 mm disc; 106 encloses 46.0 cm³ | [ Tightened up whole assem, added clearance] |
| 3 | 2026-12-03 | STL set: 101–109, 201–204, full print plate | 101 taller, 30 → 31 mm. 106 lost 9.2 cm³ (46.0 → 36.8 cm³) inside an unchanged 75 × 45 × 30 mm envelope. 109 narrower, 16 → 15.5 mm. Pinions 202 and 204 about 5% lighter at unchanged outside size | [Fixed various clearance issues, tightened up mounting for camera and nemas ] |
| 4 | 2026-12-03 | Full set exported as STEP: 101–109, 201–204, top assembly | 108 remeshed with more detail; no measurable change in size or volume | [ Dud ] |
| 5 | 2026-12-03 | 101–103, 106–109, 201, 202, 204, full print plate | Reprint of take 3/4 geometry; no measurable change | [ Whole reprint, SW export issue ] |
| 6 | 2026-12-04 | 104 shaft b, 203 tilt gear | Reprint; no measurable change | [ Reprint due to heat set insert problem] |
| 7 | 2026-12-07 | 101, 103, 105, 108, 110, 111, 202, 204 | 101 taller again, 31 → 33.5 mm. New tilt motor clamps 110 and 111 (55 × 15 × 8 mm). Pinions 202 and 204 back to their take 2 volume. The current `cad/stl/` meshes are this geometry | [ Implemented all previous updates into one assembly, ready for next step] |
