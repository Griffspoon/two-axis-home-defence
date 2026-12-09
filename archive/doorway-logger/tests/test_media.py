import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from doorway.media import Camera, capture_device
from doorway.vision import SceneGuard


class MediaTests(unittest.TestCase):
    def test_frozen_buffers_are_a_fault_even_with_successful_driver_reads(self):
        camera = Camera("usb", "test", 0, 0)
        settings = dict(camera_id="usb", width=40, height=30, rotation=0, mirror=False)
        frame = np.zeros((30, 40, 3), np.uint8)
        cap = Mock()
        cap.read.return_value = True, frame
        pipe = Mock()
        with patch("doorway.media.cameras", return_value=[camera]), \
                patch("doorway.media.cv2.VideoCapture", return_value=cap), \
                patch("doorway.media.time.monotonic", side_effect=[0, 0.1, 0.5, 1.2]):
            capture_device(pipe, threading.Event(), settings)
        self.assertEqual(pipe.send.call_args.args[0][0], "error")
        self.assertIn("identical", pipe.send.call_args.args[0][1])
        cap.release.assert_called_once()

    def test_background_shift_and_local_occlusion(self):
        gray = np.random.default_rng(17).integers(0, 255, (72, 96), dtype=np.uint8)
        frame = np.repeat(gray[:, :, None], 3, axis=2)
        guard = SceneGuard(frame)
        obscured = frame.copy()
        obscured[15:45, 18:44] = 0
        self.assertIsNone(guard.check(obscured, [(18,15,44,45)]))
        self.assertEqual(guard.check(np.roll(frame, 13, axis=1), []), "Background landmarks changed")

    def test_person_leaving_a_busy_starting_image_is_not_a_scene_change(self):
        gray = np.random.default_rng(23).integers(0, 90, (72, 96), dtype=np.uint8)
        empty = np.repeat(gray[:, :, None], 3, axis=2)
        occupied = empty.copy()
        occupied[:, :76] = 255 - occupied[:, :76]
        guard = SceneGuard(occupied, [(0,0,76,71)])
        self.assertIsNone(guard.check(empty, []))
