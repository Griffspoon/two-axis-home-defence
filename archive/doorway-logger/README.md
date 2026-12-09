# Doorway Logger

Doorway Logger records when a person **comes into view** or **goes out of sight** anywhere in a stationary webcam's image. Walking across the image keeps the same visit open. Walking out of frame or disappearing behind furniture can end the visit. Each event records what the camera observed. A person can still be in the room after an EXIT.

This release implements the fixed-camera portion of Stage 1. The project's laser-equipped turret controls, including SKR/Marlin homing, manual positioning, presets, sweeps and mechanical repeatability testing, are outside this build. The app also omits head tracking and face recognition.

## Start on Windows

1. Use 64-bit Windows and 64-bit Python 3.11, 3.12, 3.13 or 3.14 with Tcl/Tk. The standard Python installer includes Tcl/Tk. [Python for Windows](https://www.python.org/downloads/windows/)
2. Open the **DoorwayLogger** folder and double-click **Start Doorway Logger.cmd**. The first launch downloads three pinned Python packages into a private environment under your local app data. Keep the folder contents together when moving the application.
3. On **Camera setup**, choose **Play example** to try it immediately. The example opens in a separate window and uses an in-memory database. Expect one ENTER and one EXIT.

You can also launch from PowerShell in this folder.

~~~powershell
py -3 start.py
~~~

## Start on a Raspberry Pi 5 (8 GB)

Use **64-bit Raspberry Pi OS with a desktop**, either Bookworm or Trixie. Copy the entire **DoorwayLogger** folder to your home directory. In a desktop terminal run the following commands. [Raspberry Pi OS editions and architecture](https://www.raspberrypi.com/documentation/computers/os.html)

~~~sh
sudo apt update
sudo apt install python3-venv python3-tk
cd ~/DoorwayLogger
python3 start.py
~~~

The first launch needs internet access to install two pinned packages. Later launches use the cached environment and bundled detector. Run the app as your normal user. Plug the camera into USB and start with **640 x 480**. Diagnostics shows capture and processing frame rates separately.

## Start monitoring your webcam

1. Point the webcam at the area you want to watch and keep it stationary. Frame enough of people's bodies for the detector to see them. Fixed background features help the app recognize when the camera moves.
2. In **Camera setup**, choose **Refresh cameras**, select your webcam by name, and click **Open selected camera**. Choose the HD Pro Webcam C920 if you are using that webcam. You can also choose the Arducam, resolution, rotation, and mirror setting here.
3. In **Live**, wait for the preview and click **Start monitoring**. The whole image is the counting area. People already visible at Start establish the starting view. Their later disappearance can produce an EXIT.

The app reopens the selected camera on later launches. Press **Start monitoring** for each new session. Select **Pause** before repositioning the camera, or **View changed** if you notice a bump. A disconnect, stale video, or detected scene-wide change ends the session and discards pending disappearances. Once the preview is fresh and stable, press **Start monitoring** again.

## Name a person during a visit

1. On **Live**, turn on **Overlays** and find the number on the person's box, for example **#2**.
2. Choose **Name person… → In view · #2**, enter a name, and click **OK**. The name appears beside **#2** below the preview and in the **Visit name** column of the event list.
3. To correct or clear a name, choose the same visit again. The menu also lists visits from the recent events by time and track number. Enter the corrected name, or erase it and click **OK** to return that visit to an anonymous label.

Names are manual and apply to one numbered body track. A short disappearance can keep the same track and name. A new visit starts with a blank name, including when the same person returns after a confirmed EXIT. If an overlap makes the tracks ambiguous, the next clear view gets fresh track numbers.

Naming a visit updates its saved ENTER and EXIT rows together. For someone already visible when monitoring starts, the app holds the name in memory until their first EXIT is recorded. The events CSV includes the optional name in **visit_name**.

## Read the live view

Boxes show anonymous body detections. During counting, their numbers identify temporary tracks within the current session. The **Overlays** checkbox changes only the display.

| Live indication | Meaning |
| --- | --- |
| Came into view (ENTER) | A newly visible person was detected in two successive processed frames. The timestamp comes from the first sighting. |
| Went out of view (EXIT) | A confirmed person was missing for the full out-of-view delay on fresh frames. The timestamp comes from the first missing observation. |
| Visible now | Number of confirmed people detected in the latest processed frame. This can drop before the delay confirms an EXIT. A dash means counting is paused or uncertain. |
| Idle watch | No confirmed body presence. The camera stays fixed. |
| Presence detected | A confirmed body has been seen recently. People can face away from the webcam. |
| Lost-person hold | No confirmed body has been seen for half a second. The displayed hold counts from the last confirmed sighting. |
| Counting paused | Read the reason above the preview. After a device or scene fault, restore the view and start a new session. |

The **out-of-view delay** defaults to **1 second**. Returning before it expires cancels the pending EXIT. Returning after a confirmed EXIT starts a new visit with a new temporary track number. If two people are visible and one disappears, the other person's continued presence keeps their own visit open.

When bodies overlap and the app cannot assign detections reliably, it pauses event counting. Counting resumes from a fresh baseline when the people separate or the view stays empty for the configured delay. The coverage report records that gap.

To adjust the delay, use **Camera setup → Visibility settings → Time out of view before logging an EXIT**. A longer delay tolerates longer obstructions or missed detections. Changing it during a session pauses monitoring. The separate **Lost-person hold** setting controls the observation status after the last sighting.

## Review coverage, events and diagnostics

1. Open **Coverage & events**. Enter **From UTC** and **Until UTC** in ISO format, such as `2026-11-27T14:00:00`. The range includes the start and excludes the end. **Last hour** fills both fields. Select **Show coverage** to refresh.
2. The timeline, interval list and totals use the selected range and report type. **Covered** means the camera supplied fresh, usable observations with event storage available. **Paused** has a recorded reason. **Unknown** covers gaps without a reliable record for that report. Coverage percentage uses the full selected duration as its denominator.
3. **Camera visibility** shows appearances and disappearances. On upgraded installations, choose **Previous doorway crossings** to review or export older line-crossing records. Use **Export coverage CSV…** for intervals and totals or **Export events CSV…** for individual events in UTC capture order. Both exports identify the counting method in the event_basis column. **Local display time** changes the on-screen timestamps.
4. Open **Diagnostics** for connection state, frame ages, measured frame rates, monitoring start time, clock and storage status. Select a time range, subsystem and optional exact event type, then **Show history**. **Export diagnostics CSV…** uses those filters and includes every matching row. Routine frame updates do not fill the history.

The database checkpoints coverage about once per second and on an event commit. After an unexpected exit, the next launch ends the old interval at its last persisted checkpoint. A range with no covered seconds reads **No coverage**, even if it contains zero events.

## Test a recording

The two supplied 12 fps clips run through the same detector, tracker, visibility rules and SQLite commit path as live input. From the app, select **Camera setup → Choose labeled replay…** and pick a JSON file from **examples**. From PowerShell you can also run the following checks. On the Pi, replace `py -3` with `python3`.

~~~powershell
py -3 start.py replay examples/round-trip.json
py -3 start.py replay examples/past-endpoint.json
py -3 start.py replay examples/round-trip.json --realtime
~~~

| Bundled clip | Expected result | Windows result |
| --- | --- | --- |
| Round trip | One person appears, moves across the image and disappears | ENTER at 0.50 s and EXIT at 6.58 s |
| Brief occlusion (past-endpoint.json) | A person visible at Start disappears for five frames, then returns | Zero ENTER and zero EXIT |

The default command processes every frame and reports processing throughput. `--realtime` paces playback at the recorded rate and skips late frames, making it a better check of available processing capacity. The JSON output includes expected and actual counts, event times, missed labels, duplicates, unexpected events, skipped frames, and stale periods. Exit status **0** means the labeled check passed, **1** means the results differed, and **2** means the check could not run.

For your own test, put a local video beside a copy of **round-trip.json**. Set **video** to the filename and **event_basis** to **visibility**. The first frame establishes who is already visible. Add an **expected** entry for each later appearance or disappearance, with ENTER or EXIT and a time window in seconds for the first visible or missing frame. Leave enough footage after a disappearance to confirm the full delay. You can set **out_of_view_seconds** in the replay JSON to match your installation. Update **frames** and **min_person_frames** for the clip. Old replay files with doorway points need new visibility labels.

The supplied clips animate a cutout from a photograph over a fixed background. Use site footage to measure performance with your camera. Include a person stepping behind an obstruction, a short missed detection, a person returning after the delay, and two people passing one another. Test each lighting mode that you use.

## Data and recovery

| Item | Location or action |
| --- | --- |
| Windows live database | `%LOCALAPPDATA%\DoorwayLogger\doorway.sqlite3` |
| Pi live database | `~/.local/share/DoorwayLogger/doorway.sqlite3`, under `XDG_DATA_HOME` when set |
| Alternate data directory | Launch with `start.py --data-dir "path"`. Use a local writable directory. |
| Saved information | SQLite schema version 3 holds settings, event metadata, optional manual visit names, coverage and diagnostics. The starting image is processed in memory. Existing events start with an empty visit name when you upgrade. |
| Backup | Close the app normally, then copy its data directory. Each directory supports one live writer. |
| Camera unavailable | Check the USB connection, OS camera permissions and whether another app has the camera open. The app retries its selected identity automatically. On the Pi, a port-based identity may change if you move the camera to a different port. |
| Stale preview or low processed fps | Check Diagnostics for capture age and processed age. Try 640 x 480 and close other CPU-intensive software. A driver that stops returning images is restarted in a separate process. |
| Clock needs attention | Synchronize the system clock, select **Diagnostics → Check clock**, then start monitoring again. A corrected time must reach the last recorded UTC time before a new interval can start. |
| Storage fault | Restore free space or write access, then select **Diagnostics → Retry storage**. Pending events keep their original IDs through retries. Keep the app open until the write succeeds. An unexpected power loss can lose an uncommitted event. |

## Verification and components

Both labeled visibility clips passed on Windows 11 Pro x64 with Python 3.14.5. Automated tests exercise webcam selection, one-click monitoring, short and sustained absences, per-person events, overlap, camera loss, clock jumps, write retries, older database upgrades, coverage and CSV exports. The desktop integration test uses a paced clip as camera input.

Linux ARM64 wheels were resolved for Python 3.11 and 3.13. A physical Pi 5, the installed Arducam, and real daytime and infrared doorway footage were unavailable for this test. Throughput and detection accuracy at that installation are unmeasured.

Python handles the desktop interface and storage. OpenCV and NumPy run the detector and image operations in native code. Capture and inference run independently of the interface. The inference worker takes the newest waiting frame each time it finishes. The detector accepts a letterboxed 416 × 416 frame and maps person detections back into the original image. Its pinned version, preprocessing, class, thresholds and SHA-256 are recorded in the bundled manifest. [Model manifest](models/manifest.json) · [OpenCV Zoo model and license](https://github.com/opencv/opencv_zoo/tree/25f423d0e04c31a17254620e58febd7386da523b/models/object_detection_nanodet)

The example footage uses a translated cutout from the CC0 **camera** photograph by Lav Varshney, distributed with scikit-image. [Image credit and license](https://scikit-image.org/docs/stable/api/skimage.data.html#skimage.data.camera)

To run the regression suite in a development environment, install **requirements.txt**, then run `python -m unittest discover -s tests -v` from this folder. The desktop integration test needs a graphical session.
