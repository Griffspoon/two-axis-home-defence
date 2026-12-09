# Stage 1 software specification

## Two-axis camera and doorway event logger

### 1\. What the operator should experience

The operator opens one application on the Windows development PC or Raspberry Pi 5 (8 GB), selects the Arducam, and sees the full live image. On first setup they calibrate the Hall references, choose a center, and mark the doorway in a stationary view. On a normal configured startup the application references both axes and moves to the saved center. **Start monitoring** enables room observation, including stationary holds and a repeating preset sweep. Doorway counting is available only in its separately verified view. When someone enters or exits, the application adds one timestamped row to a local event log. A person can be counted even if their face is turned away.

The full-frame preview shows a center crosshair, the doorway boundary, and a box around each tracked person. Selecting a person opens a second, cropped preview that follows their head on screen. Moving this crop never changes the image coordinates used to count crossings. Physical motion consists of referencing, returning to center, manual positioning, visiting predefined viewpoints and face follow. When the operator chooses an enrolled person as the follow target, the offset of that person's recognised face from the crosshair generates pan and tilt corrections that keep the face at the center of the frame (section 4, *Face follow*). The screen crosshair is the pointing indicator; the head carries no laser.

### 2\. Software and hardware responsibilities

|Component|Responsibilities|
|-|-|
|Python 3 host application|Own the user interface, camera stream, visual tracks, optional recognition, doorway configuration, serial connection and event database. Use the same application on Windows and the Pi.|
|Arducam day/night USB camera|Supply the host with full frames. Use the delivered camera’s actual USB device identity. Store the selected resolution, rotation and mirror settings with the doorway calibration.|
|OpenCV vision worker|Capture frames, run a person detector, maintain temporary track IDs, run face detection when needed and render overlays on a copy of the image.|
|SKR Mini E3 V3.0 running Marlin|Handle bounded referencing, center, manual, preset and face-follow movements, and report the two A3144 endstop states. The firmware owns motor timing. Python communicates over the SKR’s USB serial interface.|
|SQLite and CSV|SQLite is the authoritative local event store. Export CSV for Excel or MATLAB when requested. Calculate totals from committed database rows.|

The Pi’s USB-A ports connect separately to the camera and controller. With the single-supply design, the Pi can stay powered when the motor branch is switched off. The application must therefore report camera, controller, position reference, clock and storage status separately. An open camera feed alone does not establish that the head is at its saved position.

### 3\. Screens and controls

**Live view.** Display the full image, crosshair, device status, frame age, operating mode, monitoring start time and latest events. Show each track’s temporary number and, when available, its optional enrolled label. Let the operator turn overlays on or off without changing event processing.

**Position and calibrate.** Provide Connect, Read Hall sensors, Home and center, bounded manual jog, Set current view as center, Go to center, Stop, Save doorway view and Confirm view. Show pan and tilt in degrees with each axis’s reference status. Show commanded position as an estimate. Hall switches indicate passage through a reference position; they cannot continuously measure either angle. Only enable movement when the configured board, travel limits and position-reference procedure are ready. A software Stop is an operator control; a lost USB connection cannot confirm that a moving mechanism stopped.

**Monitor and review.** Provide Start monitoring, Pause monitoring, select on-screen track, clear selection and Export CSV. Show the room-observation state and doorway-counting status as separate fields. Display the remaining hold or idle time. Pause counting and discard partial crossings before any move. After returning to the verified doorway view, begin a fresh counting session with empty track histories.

#### Manual camera control

Put **Take manual control** beside the live preview so it is available during idle watch, a lost-person hold, and a sweep. Selecting it immediately pauses doorway counting, clears incomplete crossings, cancels both automatic timers and removes pending preset moves. If the head is already moving, show **Stopping…** and request a controlled stop. Enable jog controls only after the controller finishes stopping, both axes have valid references, and all direction inputs have been released. If stop confirmation times out, enter Recovery and mark the pose unknown. During homing, Stop remains available; an interrupted reference must be re-established before jogging.

|Control|Required behavior|
|-|-|
|Left / Right / Up / Down|Provide four on-screen buttons and matching arrow keys while the manual panel has focus. Left/right pan the camera left/right; up/down tilt it up/down. Verify directions against physical camera movement during setup. Ignore arrow shortcuts while editing a field.|
|Step|One click or keypress moves the selected axis by one increment. Offer 1° and 5° initially. Ignore keyboard auto-repeat. Display the commanded change and updated estimated angle.|
|Hold to move|In Jog mode, move at the selected commissioned speed while the operator holds one direction. On release, pointer cancellation, loss of window focus, or loss of the live control connection, cancel the input and request a stop. A new movement requires a fresh press.|
|Stop / Escape|Stop either axis, discard queued input, and stay in Manual. Keep the live preview and show whether the stop was confirmed. At a travel limit, disable movement farther into the limit and allow a jog back toward center.|
|Go to center / Set current view as center|**Go to center** moves to the saved pose. **Set current view as center** saves the current stationary, referenced pose without moving the camera.|
|Resume automatic|End Manual only on an explicit operator request. After settling, discard old detections and inspect fresh frames at the current pose. Enter Occupied if presence is confirmed, otherwise enter Idle watch with a new empty-room timer. Resume doorway counting only after verifying the saved doorway view.|

Give manual and automatic movement one shared command owner. On a mode change, invalidate requests from the previous owner, including late UI or timer callbacks. Keep only one short bounded jog segment in flight, and require renewed held-input updates before sending the next. An unavailable serial link cannot confirm a stop; the bounded segment limits residual travel if communication fails. Record and verify the maximum stopping distance at each selectable jog speed during commissioning.

#### Named camera presets

In Manual, let the operator jog to a view and select **Save view** once both axes are referenced and stationary. Save a unique name, a stable preset ID, and the pan and tilt estimates in degrees relative to the Hall references. Show a list with **Recall**, **Rename**, **Update from current pose** and **Delete**. Recall uses the existing bounded movement controls. Recheck the current travel limits and reference status before every recall. A change to the software center leaves saved physical views in place. A change to the physical reference or axis calibration marks existing presets for revalidation.

The sweep editor lists named views in visit order and lets the operator reorder them and enter a positive dwell time in seconds for each stop. Dwell begins after the move settles. Keep the existing single-tilt sweep rule: a manual preset at a different tilt is available for recall but cannot be added to that route. Store route entries by preset ID so renaming a view preserves the route. Block deletion of an in-use view until the operator removes it from its route. Apply route edits while scanning is paused and preserve the last valid configuration if an edit fails. Installations with an existing route retain their stop coordinates, order and dwell times when named presets are introduced.

Recalling a preset pauses counting before motion. Naming a preset *Doorway* does not qualify it for counting. The saved doorway calibration and stationary-view verification still determine when a new counting session can start.

#### Diagnostics and event history

Provide a **Diagnostics** screen during setup, Manual, automatic observation and recovery. Display camera connection and frame age, measured frame rate, SKR connection, last controller response and its age, pan and tilt Hall states, per-axis reference status, estimated angles, current mode, active timer and time remaining. Show the age of the most recent Hall sample. When the controller disconnects, mark those values stale or unknown so an old reading cannot appear live.

Keep a timestamped local history of mode changes, homing outcomes, manual takeover, sweep start/stop, device loss/recovery, coverage changes and faults. Record one row per transition with UTC time, session or run ID when available, subsystem, event type and a plain-language reason. For example, “Sweep stopped — operator selected Manual.” Refresh live telemetry without adding one history row per frame or polling cycle. **Export diagnostics** writes the selected time range and filters to a chronological CSV. Keep the diagnostics export separate from the ENTER/EXIT export. Surface a failed history write in the UI.

#### Return-to-center repeatability test

Provide a commissioning test for a stationary, high-contrast marker. The operator places the marker in view, homes the camera, goes to the saved center, selects the marker in a settled reference image and sets the number of cycles per side. Record the resolution, orientation and center offsets with the reference. Before the first move, verify both preset test starting positions are within the commissioned travel envelope. Pause the sweep and doorway counting for the whole run.

For each cycle, begin from the selected left or right pan start, run the normal Hall-reference and return-to-center sequence, wait for a settled fresh image, then locate the same marker. Alternate starting sides and keep the homing approach itself consistent. Report horizontal and vertical marker displacement from the reference in pixels, with right and down positive. These values describe camera-view repeatability from each starting side. They do not isolate backlash or directly measure angular error.

Show a per-cycle table and, for each starting side, the mean signed horizontal and vertical offsets and the largest displacement magnitude. Report valid, failed and aborted cycle counts separately. An obscured marker, stale frame or ambiguous match yields an invalid sample with a reason. **Stop** aborts further cycles and preserves completed results. Export the run as CSV. If the operator supplies a pixel tolerance, label a complete run as passing only when every requested sample is valid and within tolerance. Otherwise report measurements or an incomplete result. Finish in Manual with counting paused.

### 4\. Automatic center, hold and room sweep

**Keep three positions separate.** The Hall reference is the repeatable magnet location on each axis. The user center is a pair of signed angular offsets from those references. The doorway view is a saved physical pose with its own image calibration. Changing center changes where **Go to center** lands. It does not change the Hall reference, move the travel limits or relocate the doorway line.

**Home and center.** On a normal cold start with both devices present and a previously commissioned homing path, reference both axes automatically, one at a time. While unreferenced, allow only the bounded reference routine or Stop. If a Hall input starts active, clear it within its commissioned release allowance before accepting a new reference edge. Establish the same edge from the same direction on every run. Each axis has an independently validated search direction, maximum search travel and timeout. If the input never clears, never triggers, or the controller resets midway, stop, mark the position unknown, and display the specific axis and reason. Do not proceed to center after a partial home. The installation must provide a known permissible start region for tethered homing; if the start position or cable winding makes a reference move uncertain, request manual placement at the marked startup position first.

Once both references are valid, move to the saved offsets, wait for motion completion, and display **At center**. In Settings, the operator can enter offsets in degrees or jog to a preferred view and choose **Set current view as center**. Validate both coordinates against the commissioned travel limits and save them together. Saving changes no physical position. **Go to center** applies the setting immediately; automatic startup applies it on subsequent launches. First installation starts in Setup. Reconnection after a fault requires an explicit restart of homing.

**Configurable settings.** Store settings across restarts. Proposed initial values are 10 seconds for the lost-person hold and 3 minutes for empty-room scanning. The user can change both independently. Validate finite positive durations, show units, and apply edits to an active timer from its original start time. Store the fixed observation tilt and the ordered named preset IDs with their individual dwell times as a separate sweep route. Commission these values on the installed camera; they must stay inside the measured tether limits. Keep absolute route coordinates tied to the Hall references so a center edit cannot shift a sweep into an unsafe region.

|Observation state|What happens|Transition|
|-|-|-|
|Idle watch|Hold the current pose. At monitoring start, start the empty-room timer if no person is visible.|Confirmed presence → Occupied. Empty-room timer expires → Sweep.|
|Occupied|Keep the current camera pose while any confirmed body track is visible. Face visibility and identity are irrelevant.|When the last visible person is lost on fresh frames → Lost-person hold.|
|Lost-person hold|Hold the exact last camera pose. Start the hold and empty-room deadlines from the last confirmed body observation. Show the countdown.|Confirmed presence → Occupied and cancel both deadlines. If still empty, start Sweep at the earlier deadline. Do not add the two delays together.|
|Following target|A follow target is set and its face is recognised. Keep that face centred with bounded corrections (see *Face follow* below). Doorway counting stays paused.|Target not seen for the follow-loss time → Lost-person hold, timed from the last sighting, or Occupied if another person is confirmed. Recognising the target from Idle watch, Occupied, Lost-person hold or Sweep → Following target.|
|Sweep|Visit the preset pan viewpoints in order, hold the configured tilt, and pause at each viewpoint for fresh frames after settling. Reverse at the end and repeat. On entry, start at the nearest preset; ties use saved route order.|A person confirmed at a settled viewpoint → Occupied at that preset. With nobody visible, continue sweeping.|
|Paused / fault|Cancel both timers and future preset moves. Keep preview available when possible.|On deliberate restart with valid camera and position, begin Idle watch or Occupied based on fresh observations.|

**Timing and priority.** Use a monotonic clock. As an initial noise filter, confirm presence from a body track observed on two consecutive fresh frames, and loss after 0.5 seconds without any confirmed body track. Count that 0.5 seconds toward the deadlines. If one of two people leaves, remain Occupied while the other is visible. At coincident deadlines, process Stop, fault or stale video first, then a sighting of the follow target, then fresh confirmed presence, then timer expiry. A camera outage is a fault, never evidence that the room is empty. On leaving a preset, discard observations from the previous pose.

#### Face follow

The operator chooses one enrolled person (section 7) as the follow target and can clear the choice at any time with **Stop following**. Following uses only a recognition that meets the section 7 rules; an ambiguous or unvalidated match is not the target.

1. **Look.** Use only a fresh frame captured after the previous move has finished and settled. Locate the target's face. If the face is turned away and the body track carrying the target's label is still visible, the head area of that track may be used instead (configurable).
2. **Convert.** Turn the pixel offset from the crosshair into angles with a pinhole model of the lens: horizontal offset = atan((x − W/2) / f), with f = (W/2) / tan(HFOV/2), and likewise vertically. The horizontal field of view is measured during commissioning, not taken from the datasheet.
3. **Move.** Inside the dead band, do nothing. Otherwise command one correction of gain × offset, limited to a maximum step and to the commissioned travel limits less a small margin. The correction uses the same bounded-segment rules as every other move (section 3), then waits for completion and settling before the next look.

At a travel limit the head stops and the face drifts off center; following never winds the cable past the measured envelope. Record each acquisition and loss of the target in the diagnostics history. **Take manual control** ends following immediately, as it ends every other automatic motion.

**Doorway counting during a sweep.** Before any physical move, close the counting session and clear pending transitions. Counting may resume only at the saved doorway pose after motion settles and the live background matches the stored reference, or an operator confirms the view. Without a validated automatic match, keep counting paused until confirmed. Scan observations elsewhere may report presence but cannot create ENTER or EXIT rows. Display gaps in doorway coverage and invalidate any continuous occupancy estimate across a gap.

Marlin’s **M119** reads the endstop states. During commissioning, verify that each magnet changes only its corresponding input. An asserted Hall input is a state to interpret in the firmware’s reference routine. Treat unexpected or stuck states as faults. For operator-requested positioning, distinguish acceptance of a command from completion of queued movement. **M400** can wait for the motion planner to finish; it cannot detect missed steps. Never label a move as physically verified solely from its serial acknowledgment.

### 5\. Camera acquisition and visual tracking

1. Give each captured frame a sequence number and a monotonic capture time. Keep only the newest waiting frame if inference falls behind. Display a stale-image warning when no fresh frame arrives for one second. Suspend automatic motion, cancel observation timers, pause counting and discard pending crossings on that timeout.
2. Run a full-body person detector on the uncropped frame. One implementable choice is a locally bundled, licensed person-detection ONNX model run through OpenCV DNN. Pin the exact model version, preprocessing, person class, confidence threshold and license with the application. Map detected boxes back to original full-frame coordinates before tracking.
3. Associate each detected person with at most one existing track, and each track with at most one detection per frame. Use a standard multi-object tracker such as ByteTrack with the person detector. Namespace its temporary track IDs by session. If two people overlap and the association is ambiguous, discard their pending crossings and wait for stable tracks again. Prefer an uncounted ambiguous crossing to inventing a direction or identity.
4. For the optional head view, use OpenCV YuNet face detections inside the selected person’s box. When the face is visible, display a crop around it, clamped to the full image boundaries. If it turns away, show “Face unavailable” and retain the full-body track. When the track expires, clear the selection. Never silently switch the crop to another person.
5. Bundle models locally and test a recorded video using the same pipeline as live input. A slow Pi may skip frames; it must not replay an old backlog as live video. Display achieved frame rate. Validate the smallest person size and the fastest expected doorway crossing on the installed camera in both lighting modes.

### 6\. How a doorway crossing becomes exactly one event

**Calibration.** On a stationary full frame, the operator clicks two endpoints of a line across the walkable doorway. They then click a point on the inside of the room. Reject coincident endpoints or an inside point on the line. Save the endpoints and inside point as fractions of frame width and height, along with a reference image. Use an installation where the person’s feet remain visible on both sides. A different camera, crop, rotation, mirror setting or aspect ratio requires recalibration.

**Measurement.** Use the bottom center of each person’s bounding box as the floor position. For endpoints A and B, compute signed perpendicular distance in pixels as the 2D cross product of (B−A) and (P−A), divided by the length of B−A. Orient the sign using the inside point, so positive always means inside. Use a dead band on both sides of the line. An initial half-width of 2% of frame height is a configurable starting value.

**Per-track rule.** Start each new track with no established side. Establish INSIDE or OUTSIDE after two consecutive fresh observations beyond the band on that side. Points in the band neither establish a new side nor cause an event. Once a track has an established side, retain the most recent point on that side; remember the first observation on the candidate opposite side. Only commit a change after two consecutive fresh observations beyond the opposite edge. Require the segment between the last established-side point and first opposite-side point to intersect the finite doorway segment. Crossing an imaginary extension beyond an endpoint does not count. Set the new established side even when the crossing is outside the segment.

|Track history|Event|
|-|-|
|Established OUTSIDE, passes through doorway, confirmed INSIDE|ENTER|
|Established INSIDE, passes through doorway, confirmed OUTSIDE|EXIT|
|Appears on one side, stands on the line or disappears in the band|None|
|Crosses beyond either endpoint, or the camera is moving|None|
|Enters, establishes a stable inside position, then exits|One ENTER followed by one EXIT|

**Time and gaps.** For a confirmed event, store the UTC capture time of the first opposite-side observation. Use monotonic time for elapsed-time decisions and a wall-clock anchor to obtain UTC. As a starting setting, discard the track’s established side after a detection gap over 0.5 seconds. On return, require a fresh baseline. These values are commissioning defaults and should be tested against replay clips.

**Example.** Track 12 is seen outside twice, then in the band, then inside twice. On the second inside observation, commit one ENTER with the timestamp of the first inside observation. Another 100 inside frames add zero events. If Track 12 later crosses back through the doorway and is confirmed outside, commit one EXIT.

### 7\. Optional recognition and event storage

Doorway direction comes from the body track. For optional labels, enroll a willing participant through a separate screen, capture approved samples and store local reference templates. Use YuNet landmarks to align faces and SFace to compare embeddings. Attach a label only when the face belongs unambiguously to that track and repeated observations meet a locally validated similarity threshold. Ambiguous matches, unavailable faces, disabled recognition and unvalidated night recognition all produce an anonymous event. Recognition failure must never block the passage count.

Write each crossing in one database transaction. Suggested fields are event\_id, session\_id, track\_id, transition\_number, timestamp\_utc, direction, optional\_label and calibration\_id. Enforce uniqueness on (session\_id, track\_id, transition\_number). Allocate the event key before writing and reuse it on retries. Render the event in the UI after the commit succeeds. If the write fails, pause counting, show the failure and retain the pending record for retry while the application is running. A sudden power loss can lose an uncommitted event. A restart creates a new session and never reconstructs a crossing across the outage.

Export committed rows in timestamp order, using event\_id as a tie-breaker. Keep UTC in the export and offer local time in the interface. Store only the event metadata by default; the calibration reference image and explicitly enrolled templates are separate saved records. Show ENTER and EXIT totals separately. Only display an occupancy estimate if the operator supplied an initial count and monitoring has been continuous.

#### Doorway coverage report

Answer “How much of this period could the program actually count crossings?” Record coverage separately from the crossings themselves. Start a covered interval only when the counting session is active, the calibrated doorway view is verified and stationary, fresh frames are being processed and event storage is writable. End it as soon as any of those conditions fails. Record the reason, such as manual takeover, sweep, stale video, view change or storage fault. Resume coverage only when the counting conditions are valid again.

For a selected time range, show a timeline and durations for **Covered**, **Paused** (a known reason) and **Unknown** (no reliable record). Clip intervals to the requested range and compute coverage percentage as covered seconds divided by total requested seconds. Display ENTER and EXIT totals from committed events in that range alongside coverage. If nothing was covered, display “No coverage” even when zero event rows exist.

Persist coverage transitions and periodically checkpoint the last verified processing time. After an unclean restart, end the previous interval at its last verified checkpoint and mark the intervening gap unknown. Do not count the outage as watched time. Export interval start and end UTC, duration, state, reason and calibration ID to CSV. Include enough information to reproduce the on-screen totals.

### 8\. Failure behavior

|Condition|Required response|
|-|-|
|No camera at startup or USB camera unplugged|Show unavailable or stale status, pause counting, clear tracks and retry opening the selected device. Require view confirmation after recovery.|
|Motor supply switched off, USB controller reset, or serial timeout|Cancel queued host requests, mark position unknown, disable motion commands and pause counting. Keep live video available when possible. Require deliberate recovery.|
|Camera physically bumped while monitoring|Provide a “View changed” control that immediately pauses counting. Compare fixed background landmarks with the saved view where practical. Require operator confirmation whenever the view cannot be trusted.|
|Infrared mode changes|Do not infer a crossing from the scene-wide brightness change. Clear unstable tracks, establish fresh baselines and keep identity anonymous until qualified.|
|Clock invalid or jumps materially|Pause event logging, preserve existing timestamps and show “Clock needs attention.” Use the Pi’s synchronized system clock or a commissioned RTC.|
|Stop or shutdown requested|Pause counting, cancel pending host movement requests, request a stop if connected, finish or report any in-progress database write, release both USB devices and close the database.|

### 9\. Acceptance tests

|Test|Passing result|
|-|-|
|Start the host with the camera connected and SKR off|Live preview works. Position shows unknown, movement is disabled, and nothing moves when the board later powers up.|
|Present each magnet independently|Only the corresponding pan or tilt input changes. Reference offsets are established for both axes. An input already active clears before its reference edge is accepted. A stuck input or travel timeout prevents the center move.|
|Walk in, stand still on the line, walk out|One ENTER and one EXIT. Standing still adds no rows.|
|Walk past the line’s extended endpoint|No event.|
|Walk through with back to the camera|Crossing is counted with an anonymous label when the body track stays visible.|
|Two people pass in opposite directions with distinct body tracks|Exactly one ENTER and one EXIT with different track IDs. Overlap that breaks association must not create fabricated rows.|
|Select a head and move the digital crop while someone crosses|Full-frame line stays fixed, event direction stays correct, and the controller receives no movement request from the selection.|
|Reposition the camera, unplug it, or cut motor power mid-crossing|Pending crossing is discarded. After recovery, a new session starts with no phantom event.|
|Force a write retry, then restart and export|A committed crossing appears once in the database and once in the CSV. Previously committed rows survive restart.|
|Replay labeled clips on Windows and the Pi, including daytime and infrared footage|Report expected versus actual event counts, missed events, duplicates, achieved frame rate and stale-frame periods. Resolve failures on the commissioning clips before enabling unattended logging.|

**Additional acceptance tests for centering and scanning**

|Test|Passing result|
|-|-|
|Save a new center, power cycle from the commissioned start region, and start with both devices ready|The axes automatically find their Hall references and return to the new center within the installation’s measured repeatability. The doorway pose, sweep endpoints and travel limits retain their values.|
|Enter a center outside an axis limit|The app identifies the invalid axis and retains the previous saved center.|
|Use a 10 s hold and 3 min idle timeout; the last person disappears at time zero|The pose holds for 10 s from last observation, then the sweep starts on the next state update. If presence is confirmed at 8 s, the pending sweep is canceled.|
|Start monitoring an empty room|The camera holds for 3 min, then sweeps and reverses at the configured limits until presence is confirmed or the operator pauses.|
|Set a 90 s hold and 1 min empty-room timeout|With no new observations, scanning starts at 60 s. The two timers implement an OR condition.|
|Two people are visible; one leaves, then the camera feed freezes|The remaining person keeps the camera in Occupied. Stale video suspends observation; it cannot trigger a sweep.|
|A person appears at a settled scan viewpoint outside the doorway view|The camera holds that preset. Presence is shown, the doorway log receives no crossing, and departure restarts the hold timer.|

**Face follow acceptance tests**

|Test|Passing result|
|-|-|
|With an enrolled target set and monitoring running, the target stands to the right of center, then above it|The head turns toward the target each time. The face settles inside the dead band within a few corrections, and no single correction exceeds the maximum step.|
|The target turns their back while their labelled body track stays visible|Following continues on the head area of the body track when body fallback is enabled; otherwise the follow-loss timer starts.|
|The target leaves the view|After the follow-loss time the head holds, timed from the last sighting, then sweeps on the normal timers. Recognising the target again resumes following.|
|The target walks past the edge of the travel envelope|The head stops at the limit and sends no move beyond it.|
|Only an unenrolled person is in view while a target is set|No following. Normal Occupied behaviour applies.|
|Someone crosses the doorway line while the head is following|No ENTER or EXIT row is written, and the coverage report shows the period as paused.|

**Manual control acceptance tests**

|Test|Passing result|
|-|-|
|Take control midway through a sweep; wait longer than both automatic timeouts|The current move stops, queued presets are discarded, and the camera stays in Manual until Resume automatic is pressed.|
|Select a 1° step, hold an arrow key in Step mode, then release it|Exactly one step is requested. Typing in a settings field requests zero steps.|
|Hold a jog button, then release outside it or switch windows|The head stops within the commissioned bound. Returning focus alone causes no motion.|
|Jog to a travel limit, then reverse direction|Movement into the limit is blocked, a limit indication appears, and movement away remains available.|
|Select Resume automatic from a view away from the doorway|Fresh observations determine Idle watch or Occupied. No old timer fires, and doorway counting stays paused.|

**Acceptance tests for diagnostics, coverage, repeatability and presets**

|Test|Passing result|
|-|-|
|Take over a sweep, then disconnect the SKR and export diagnostics|The history shows the takeover and disconnect in order with reasons. Hall data becomes stale, earlier events survive reconnect, and the CSV matches the selected time range.|
|Review a 60-minute range with 15 minutes of verified coverage, 35 minutes of manual pause and 10 minutes offline|The report shows 25% covered. The three durations sum to 60 minutes. A crossing committed in the covered interval appears once. The offline gap is unknown.|
|Replay repeatability-test frames with known marker offsets from the left and right starts, including one obscured marker|The report gives the expected signed pixel offsets, groups results by starting side, flags the obscured frame and excludes it from the displacement statistics. The incomplete run cannot pass a tolerance check.|
|Save two views, put them in a route with different dwell times, rename one, restart, then recall each|Both poses and route order persist, each stop uses its own dwell time, and recalling a view starts counting only if the doorway verification rules are met.|

### 10\. Programmer deliverables

Deliver a launchable Python application, pinned dependencies and model manifest, example configuration with device-specific values unset, a versioned SQLite schema, and an export command or button. Include installation instructions for Windows and Raspberry Pi OS, a record of the tested Marlin build and controller settings, and labeled replay clips with expected results. Document the measured travel envelope, validated lighting conditions and tested tracking settings for the actual installation. A fresh installation opens in Setup with preview available and counting paused. A commissioned cold start automatically references and centers; monitoring begins when requested.

Reference documentation: [OpenCV YuNet and SFace](https://docs.opencv.org/4.x/d0/dd4/tutorial_dnn_face.html), [Marlin endstop report](https://marlinfw.org/docs/gcode/M119.html), [Marlin wait for queued motion](https://marlinfw.org/docs/gcode/M400.html).

