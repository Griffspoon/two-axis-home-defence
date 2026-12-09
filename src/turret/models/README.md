# Models

`model_manifest.json` pins what the application runs. The app checks each
file's SHA-256 when a `sha256` value is present and refuses a mismatched file.

## Person detector (required)

Enabled by default: **OpenCV HOG** (`"type": "opencv-hog"`). It is part of
OpenCV, needs no file, and lets the whole system run. It finds upright people
reasonably well in good light but misses partial and small figures, so expect
to replace it after the first replay tests.

To use an ONNX detector instead, put the file here and replace the
`detector` block with the `_detector_onnx_example` block filled in:
`yolov8-onnx` (output 1×(4+C)×N) and `yolov5-onnx` (output 1×N×(5+C))
exports are supported. Record the exact model version, preprocessing, person
class index, confidence threshold and **license** in the manifest. Check the
license of the weights before you distribute the application; some popular
detectors are AGPL-licensed.

## Face detection and recognition (optional)

The head-view crop uses **YuNet**; optional labels use **SFace**. Both come
from the OpenCV Zoo (github.com/opencv/opencv_zoo):

- `face_detection_yunet_2023mar.onnx`
- `face_recognition_sface_2021dec.onnx`

Download them yourself if you want these features, place them in this
folder, and add their SHA-256 values to the manifest
(`certutil -hashfile <file> SHA256` on Windows, `sha256sum <file>` on the Pi).
Confirm the license shown on the OpenCV Zoo page when you download. Without
them the app still counts people; the head view shows "Face detector not
installed" and every event is anonymous.
