# Marlin setup for the SKR Mini E3 V3.0

The host talks to Marlin over the SKR's USB serial port and works in
**degrees**: Marlin's X axis is pan (motor in the `XM` port) and Y is tilt (motor in `YM`), and steps-per-unit are set
so that 1 "mm" equals 1° of camera rotation. Everything below is a starting
point. Confirm each item against the Marlin version you build and record what
you actually flashed in the table at the end.

## Steps per degree

steps/degree = full steps per motor rev × microsteps × gear ratio / 360

| Axis | Motor | Microsteps | Gear ratio | Steps per degree |
|---|---|---|---|---|
| Pan (X) | 1.8° (200 steps/rev) | 16 | 90T ring / 15T pinion = 6:1 | 200 × 16 × 6 / 360 = **53.333** |
| Tilt (Y) | 1.8° (200 steps/rev) | 16 | 45T / 15T bevel = 3:1 | 200 × 16 × 3 / 360 = **26.667** |

Set them in `Configuration.h` (`DEFAULT_AXIS_STEPS_PER_UNIT { 53.333, 26.667, <Z>, <E> }`)
or at runtime with `M92 X53.333 Y26.667` then `M500` (needs `EEPROM_SETTINGS`).
Check with the bench tool: command a 90° pan and confirm the head turns 90°.
If a direction is reversed, flip `INVERT_X_DIR` / `INVERT_Y_DIR` (or swap one
coil pair) so that a positive move is the direction you want.

## Settings that matter for this application

| Setting | Value | Why |
|---|---|---|
| `EMERGENCY_PARSER` | enabled | Lets M410 act immediately (only used if `motion.use_quickstop` is true, and by the bench tool's Stop). |
| `HOST_KEEPALIVE_FEATURE` | enabled (default) | `busy: processing` keeps long `M400` waits from timing out. |
| `ENDSTOPS_ALWAYS_ON_DEFAULT` | **disabled** | The axes pass their magnets during normal moves; endstops must not stop G1 moves. The app also sends `M121` at connect. |
| `USE_XMIN_PLUG`, `USE_YMIN_PLUG` | enabled | Hall inputs are read with `M119` as `x_min` / `y_min`. If you wire them elsewhere, change `axes.*.endstop` in `config.json`. |
| Endstop hit state | `X_MIN_ENDSTOP_HIT_STATE LOW` / `Y_MIN_ENDSTOP_HIT_STATE LOW` (older Marlin: `X_MIN_ENDSTOP_INVERTING true`) | The A3144's open-collector output pulls low when the magnet is present. Enable the pull-up (`ENDSTOPPULLUP_XMIN`, `ENDSTOPPULLUP_YMIN`) unless you fitted external 10 kΩ pull-ups. Confirm with the bench tool's Hall watch: `TRIGGERED` only when the magnet is at the sensor. |
| Software endstops | the app sends `M211 S0` | The host enforces the commissioned travel limits; Marlin's soft limits would silently clamp moves and corrupt the position estimate. |
| Stepper idle timeout | the app sends `M84 S0` | Keeps the motors energised while stationary so the head does not drift (tilt under gravity). |
| `NO_MOTION_BEFORE_HOMING` | disabled | The host references with its own search, not `G28`. |
| `DEFAULT_MAX_FEEDRATE` (X, Y) | e.g. 90, 90 | Units are degrees per second. Keep at or above `motion.goto_speed_deg_s`. |
| `DEFAULT_MAX_ACCELERATION` (X, Y) | e.g. 300, 300 | Degrees per second². Lower if the printed gears skip. |
| TMC2209 currents (`X_CURRENT`, `Y_CURRENT`) | start around 700 mA | The pancake 17HE08-1004S is a ~1.0 A motor. Raise only if it misses steps. |
| `MONITOR_DRIVER_STATUS` | enabled | Lets Marlin report driver faults. The app treats lines containing "driver error", "TMC CONNECTION ERROR" or "undervoltage" as a controller fault. |
| Temperature sensors | `EXTRUDERS 0`, `TEMP_SENSOR_0 0`, `TEMP_SENSOR_BED 0` | With no thermistors connected a printer build raises MINTEMP and halts. Disable the heaters/sensors (or the board will stop responding). |

## Things to verify on the real board

- **Motor power off with USB still connected.** The spec's acceptance test
  cuts motor power. Whether Marlin reports that depends on the build and
  driver wiring. Switch the motor supply off during commissioning and watch
  the app's Diagnostics tab. If nothing is reported, the app cannot know the
  head may have moved: treat any motor-power interruption as requiring
  **Home and center**, and consider adding a supply-voltage sense later.
- **USB reset.** Unplugging and replugging the SKR must show a controller
  fault in the app and require a deliberate Connect + Home.
- **Stop distance.** For each jog speed, hold-jog and release, and measure
  how far the head travels after release. Record it in
  `jog.measured_stop_deg` (shown next to the speed selector).

## Record of the tested build

| Item | Value |
|---|---|
| Marlin version / commit | |
| Configuration source (BTT example config, date) | |
| Steps per unit X / Y | |
| Microsteps X / Y | |
| Run current X / Y (mA) | |
| Max feedrate X / Y (°/s) | |
| Max acceleration X / Y (°/s²) | |
| Endstop hit states / pull-ups | |
| EMERGENCY_PARSER | |
| Driver-fault message seen when motor power is cut | |
| Date flashed / by | |
