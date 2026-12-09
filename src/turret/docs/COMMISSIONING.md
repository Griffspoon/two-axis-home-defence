# Commissioning

Work through these steps once on the installed turret, then fill in the record
sheet at the end. Values go in `data/config.json` (commissioning) and are
changed from the app for everything else.

## 1. Controller and directions (bench tool)

1. Plug the pan motor into the SKR's `XM` port and the tilt motor into `YM`
   (harness colours in `../../../drawings/README.md`). Power the SKR (24 V;
   on a bench supply, current limit 1.5 A), connect USB, run
   `python motor_console.py`, choose the port and Connect.
2. Motors ON. Jog pan +5° at 5°/s. Confirm the camera turns the way you want
   "right" to mean; same for tilt "up". Fix reversed axes in Marlin
   (`docs/MARLIN_SETUP.md`), not in the app.
3. Command a 90° pan (two 45° steps). Confirm 90° on the turret.

## 2. Hall references

1. Tick **Watch Hall inputs**. Move pan slowly past its magnet: only `x_min`
   may change. Move tilt past its magnet: only `y_min` may change.
2. Note how wide each trigger zone is (degrees between TRIGGERED and open).
   `homing.coarse_step_deg` must be smaller than the zone;
   `homing.backoff_deg` must be larger than the coarse step and larger than
   the zone.
3. Choose each axis's search direction (`search_dir` +1 or −1) so the search
   from the marked startup position reaches the magnet without winding the
   cable past its limit. Set `max_search_deg` to the largest safe search
   travel and `timeout_s` with margin for the search speed.
4. `release_allowance_deg`: how far the axis may move to clear an input that
   is already active at start (keep it small).

## 3. Travel envelope

With the bench tool, move from the reference to each side until the cable
or a hard stop is reached, back off a margin, and record the angles relative
to the Hall reference edge. Put them in `axes.pan.min_deg/max_deg` and
`axes.tilt.min_deg/max_deg`. Define and mark the **startup region**: where
the head must be at power-on for the homing search to be safe.

## 4. First homing in the app

1. `python run_app.py`, **Position & calibrate** → Connect → **Home and center**.
2. If it fails, the message names the axis and reason. Fix and retry.
3. Jog to the preferred view, **Set current view as center**.
4. Repeat Home and center several times from the startup region; run the
   **Repeatability test** tab with a high-contrast marker to measure the
   return-to-center spread from each side. Both test start poses must lie
   on the side of the magnet the search starts from (inside the homing-safe
   start region); otherwise the search runs away from the magnet and the
   cycle is reported as failed.
5. Set `"homing_commissioned": true`. A cold start with both devices present
   will then home and center automatically.

## 5. Doorway

1. Take manual control, move to a view where people's feet are visible on both
   sides of the doorway, and hold still.
2. **Mark doorway on a still frame**: click endpoint A, endpoint B across the
   walkable doorway, then a point inside the room. **Save doorway view**.
3. Optional: watch the "Automatic view check" line over a few days and
   lighting changes. Only set `view_check.auto_enabled` to `true` once it has
   matched reliably and rejected a bumped camera. Until then, confirm the view
   with **Confirm view** after each return.

## 6. Sweep

In Manual, save named views (**Views & sweep**), add them to the route at one
tilt, set dwell times and **Save route**. Keep every stop inside the measured
envelope.

## 7. Face follow

Face follow keeps one enrolled person's face at the centre of the frame
while monitoring runs. It needs the YuNet and SFace models (`models/`).

1. **Enroll** the person on the **Recognition** tab (5 samples, approve).
2. **Field of view.** In Manual, put a small mark at the centre crosshair,
   step pan by 10° and note how many pixels the mark moved (`dx`). Then
   `hfov_deg = 2 * atan((width / 2) / (dx / tan(10°)))` in degrees, where
   `width` is the frame width. Put it in `follow.hfov_deg`. The B0205
   datasheet gives 100° horizontal and the config default is 66°; neither
   replaces the measurement at the resolution you actually capture. Leave
   `vfov_deg` as `null` unless the sensor's pixels are not square.
3. **Direction.** Pick the person on the **Monitor** tab, press **Follow**,
   then **Start monitoring**. Stand a little right of centre. The head must
   turn toward you; if it turns away, set `follow.pan_dir` to `-1`. Repeat
   above centre for `follow.tilt_dir`. Re-check both after changing the
   camera's rotation or mirror setting.
4. **Tuning.** If the head overshoots and hunts, lower `follow.gain`
   (e.g. 0.5) or raise `follow.deadband_deg`. If it lags, raise
   `follow.speed_deg_s` (stay within what the steppers do without missing
   steps) or lower `follow.settle_s` once frames taken right after a move are
   sharp. `follow.lost_s` is how long the face may be out of view before the
   normal lost-person hold and sweep take over.
5. While following, doorway counting is paused (the camera is not at the
   doorway view). Every acquire/lose is written to the history with a
   timestamp (subsystem `follow`).

Travel limits still apply: at the edge of the measured envelope the head
stops and the face drifts off centre rather than winding the cable.

## 8. Replay clips

Record short clips with the installed camera (day and infrared): walk in,
walk out, stand on the line, walk past the line's end, two people crossing,
back to the camera. List them in a copy of
`examples/replay_clips.example.json` with the doorway points and the expected
events, then run `python tools/replay_eval.py <file>.json` on Windows and on
the Pi (add `--live-pacing` on the Pi). Resolve every failure before relying
on unattended logging.

## Record sheet

| Item | Value |
|---|---|
| Camera USB identity (by-id path / index) | |
| Resolution, rotation, mirror | |
| Pan travel envelope (° from Hall edge) | |
| Tilt travel envelope (° from Hall edge) | |
| Startup region (description / mark) | |
| Pan homing: direction, max search, timeout, release allowance, zone width | |
| Tilt homing: direction, max search, timeout, release allowance, zone width | |
| Return-to-center repeatability, left start (mean dx, dy; max, px) | |
| Return-to-center repeatability, right start (mean dx, dy; max, px) | |
| Measured stop distance at each jog speed | |
| Smallest person size detected (px height) — day / IR | |
| Fastest doorway crossing counted — day / IR | |
| Processed frame rate — Windows / Pi | |
| Tracking settings used (thresholds, max age) | |
| Doorway dead band (fraction of height) | |
| Automatic view check validated? (date, evidence) | |
| Night recognition validated? | |
| Follow: hfov_deg, pan_dir, tilt_dir, gain, deadband, speed | |
| Replay results (clips, expected vs actual) | |
