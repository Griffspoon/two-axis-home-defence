"""Two-axis face-follow camera and doorway event logger.

The camera rides on a pan/tilt bed driven by two NEMA 17 steppers. While
monitoring, the face of one chosen enrolled person is kept at the centre of
the frame; when they are out of view the head holds, sweeps, and logs
timestamped ENTER/EXIT events at the calibrated doorway.

Packages:
    config        - commissioning config (config.json) and operator settings (settings.json)
    timebase      - monotonic clock with a wall-clock anchor and clock-jump detection
    storage       - SQLite schema, events, history, coverage, calibrations, face templates
    doorway       - doorway calibration geometry and the per-track crossing rule
    tracker       - ByteTrack-style multi-object tracker
    presence      - presence confirmation filter
    observation   - Idle watch / Occupied / Lost-person hold / Sweep state machine
    coverage      - coverage report maths
    marlin        - Marlin serial link (line protocol, ok matching, emergency writes)
    simulator     - a fake Marlin board for running without hardware
    motion        - bounded homing, moves, jogging, stop, single command owner
    camera        - capture thread (newest-frame-only)
    detector      - person detectors (ONNX via OpenCV DNN, or OpenCV's built-in HOG)
    faces         - optional YuNet head crop and SFace recognition
    follow        - face follow: pixel offset -> bounded pan/tilt corrections
    viewcheck     - doorway view verification against the saved reference image
    repeatability - marker location and statistics for the return-to-center test
    pipeline      - shared vision pipeline used by live view and replay
    app           - the application core that ties everything together
    gui           - Tkinter user interface
"""

__version__ = "1.1.0"
