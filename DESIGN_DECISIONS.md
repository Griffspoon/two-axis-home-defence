# Design Decisions
---

## Printed gear drives on both axes

**Chosen:** Pan: 90T internal herringbone ring fixed in the base, with a 15T herringbone pinion on the pan motor riding around it (6:1). Tilt: 45T/15T straight bevel pair (3:1). Module 1.25 throughout.
**Considered:** A GT2 belt with printed 20T/60T pulleys on tilt ; direct drive.

**Why:** Gears print completely, so there is no belt to buy, cut to length or tension. The internal ring packs the 6:1 pan reduction inside the base (46.875 mm centre distance), and the reductions let small pancake motors meet the torque target, which direct drive could not. The herringbone teeth on pan cancel the axial thrust a single helix would put on the pinion and motor bearings, while keeping the smoother engagement of helical teeth. Module 1.25 is the smallest that prints cleanly with a 0.4 mm nozzle. Because the ring is fixed in the base and the pan motor rides on the turret, the motor turns with the head. At a 20° helix the 15T pan pinion has a virtual tooth count of about 18, which is above the 17-tooth undercut limit, so no profile shift is needed.

**Trade-off accepted:** The 15T bevel pinion has a virtual tooth count of about 15.8, which is just under the undercut limit. Its tooth roots are thin and need checking on every print. Printed gears also have more backlash than machined ones. The large output gears reduce the angular effect of that backlash.

---

## Pancake NEMA 17 motors (StepperOnline 17HE08-1004S)

**Chosen:** 17HE08-1004S (42 × 42 × 23 mm, 17 N·cm, 1.0 A) on both axes.
**Considered:** Standard-length 17HS19 (42 × 42 × 48 mm, 59 N·cm); NEMA 14 (14HS13, 14HS10); NEMA 11 (11HS12).

**Why:** The torque estimate gives about 5.9× margin on pan and 3.3× on tilt against a 2× target, so a full-length NEMA 17 isn't needed. At 23 mm the pancake is less than half the 17HS19's length, which matters because both motors turn with the pan stage. It was also the cheapest motor compared. Its low-inductance winding keeps more of its torque at speed than the NEMA 14s, and the NEMA 11 would have needed larger ratios and therefore larger gears.

**Trade-off accepted:** Less torque headroom if the head grows heavier or the gears bind.

---

## SKR Mini E3 V3 instead of SKR Pico

**Chosen:** BIGTREETECH SKR Mini E3 V3 (TMC2209 drivers, 12–24 V input).
**Considered:** BIGTREETECH SKR Pico.

**Why:** The Pico could not arrive by the build target date.

**Trade-off accepted:** The board is larger (103.75 × 70.25 mm), so its mount takes more space.

---

## 24 V supply instead of 12 V

**Chosen:** A single 24 V, 5 A supply feeding everything.
**Considered:** 12 V Mean Well supply.

**Why:** Steppers keep more torque at speed on 24 V, and the supply current halves for the same power. The power budget shows about 70% headroom at peak for Stage 2.

**Trade-off accepted:** The Pi and any 12 V accessories need buck converters.

---

## Homing done by the host software, with A3144 Hall switches

**Chosen:** One A3144 Hall switch and one 6 × 3 mm magnet per axis. The Python host runs the reference search with `M119` and zeroes with `G92`. Marlin's endstops and software limits are off (`M121`, `M211 S0`).
**Considered:** Marlin `G28` homing; US5881 Hall sensors.

**Why:** The axes pass their magnets during normal moves, so endstops that stop motion would interrupt ordinary tracking moves. Keeping the travel limits on the host keeps one source of truth for the position estimate. The A3144 and the US5881 are both unipolar, open-collector Hall switches that work with Marlin's endstop pull-ups, so either would do. The A3144s came in the same order as the rest of the Stage 1 parts and arrived in time for the build date.

**Trade-off accepted:** The position is an estimate between references, because open-loop steppers can't detect missed steps.

---

## One day/night camera

**Chosen:** Arducam 1080p day/night USB camera with IR LEDs and an automatic IR-cut filter.
**Considered:** A separate 12 MP visible camera plus an IR camera; an optional MLX90640 thermal camera.

**Why:** One camera covers both day and night, which halves the USB links and the cabling through the tilt axis.

**Trade-off accepted:** Lower resolution than the 12 MP camera for recognition at a distance.

---

## Stage 1 tethered, with no slip rings

**Chosen:** Run from a PC over USB first, limiting each axis to about ±1 turn.
**Considered:** Building the standalone Pi 5 version with 22 mm 12-wire slip rings straight away.

**Why:** The main risk in the full design is USB video through the tilt slip ring. Tethering lets the mechanics and software be proven first.

**Trade-off accepted:** No continuous rotation until Stage 2.

---

## PLA for Rev A, PETG for the final build

**Chosen:** All printed parts in PLA for Rev A.
**Considered:** PETG from the start.

**Why:** PLA holds dimensions more accurately and warps less, so the bearing seats, shaft fits and gear mesh can be proven without material shrinkage clouding the results.

**Trade-off accepted:** PLA is more brittle, softens at a lower temperature and creeps under sustained load. The final build moves to PETG, which may need its clearances and bearing-seat sizes adjusted after test prints.

---

## Dual-material supports (PETG interface on PLA parts)

**Chosen:** Organic tree supports in PLA with a PETG support interface: 2 interface layers on top, 2 underneath, zero top Z distance, printed on the dual-nozzle Bambu Lab X2D with a prime tower and purge flushed into the supports.
**Considered:** Single-material PLA supports with the usual 0.2 mm top Z gap.

**Why:** PETG and PLA bond poorly to each other, so a PETG interface can sit directly on the part with no air gap and still release cleanly. Down-facing surfaces, overhangs and bores come off smooth instead of carrying the sagged, rough layer a Z gap leaves, which matters on parts whose surfaces set fits, such as the bearing seats and caps.

**Trade-off accepted:** Longer prints and more waste from the material swaps and prime tower, and two filaments loaded for every print.

---

## Manufacturer models for purchased parts

**Chosen:** The assembly uses the manufacturers' CAD models for the stepper (901), bearings (902, 903), Hall sensor (904) and camera (907), and simplified models for the controller (908) and Raspberry Pi (909).
**Considered:** Simple envelope bodies for every purchased part (kept in `cad/envelopes/`).

**Why:** The manufacturer models carry the real mounting holes, connector positions and component heights, so fits and clearances are checked against the actual parts instead of an approximation. The full Raspberry Pi and controller models are very large (the Pi alone is over 180 MB), so those two are simplified.

**Trade-off accepted:** A larger repository, and the Hall sensor (904), camera (907), controller (908) and Raspberry Pi (909) models, along with the laser model (906), didn't export to STEP or STL, so outside SolidWorks they are only available as the envelopes in `cad/envelopes/`. The manufacturer models stay under their publishers' terms, not this repository's licence (see `THIRD_PARTY.md`).

---

## Rejected approaches

- **Custom controller firmware:** replaced by stock Marlin, with the host handling homing and limits.
- **Separate MOSFET to switch the laser:** dropped in favour of a spare switched fan output, before the laser itself was removed.
- **Belt drive on tilt:** replaced by the printed bevel pair (see the first decision).
- **Velocity (PID) tracking:** the first software plan sent continuous velocity commands. The application instead makes one bounded position move per settled frame (move, wait for `M400`, look again). Marlin executes queued position moves, and bounded segments limit how far the head can travel if the USB link drops.

