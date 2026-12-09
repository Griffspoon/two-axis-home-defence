# Archive

Superseded parts, old revisions and retired software live here, so the main folders only hold the current design. Name files with their old revision (`101_bottom-shaft_A.step`) and note the replacement in `../CHANGELOG.md`. Git history keeps the old versions anyway, but this folder makes them easy to find without Git.

| Folder | What it was | Replaced by |
|---|---|---|
| `doorway-logger/` | Fixed-camera version of the Stage 1 software: counts people coming into and going out of view of a stationary webcam. No motor control, head tracking or face recognition. | `../src/turret/`, which adds motion control, face follow and doorway counting on the pan-tilt head |

Not included here:
- The NanoDet detector model (`object_detection_nanodet_2022nov.onnx`, Apache-2.0). `models/manifest.json` records its source, commit and SHA-256, so it can be downloaded from the OpenCV Zoo.
- The example clips and their label files (`examples/`). The README's *Test a recording* section refers to them; use your own footage instead.
