"""Exercise the desktop controls and live worker pipeline with a paced video as USB input."""

import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2

from doorway.media import Camera
from doorway.storage import Store
from doorway.ui import Desktop
from doorway.vision import ROOT


def recorded_usb(pipe, stop, settings):
    cap = cv2.VideoCapture(str(ROOT / "examples" / "round-trip.avi"))
    try:
        ok, first = cap.read()
        if not ok:
            raise ValueError("Missing replay fixture")
        # Allow the desktop to open the selected camera and press Start.
        for _ in range(18):
            if stop.is_set():
                return
            pipe.send(("frame", time.monotonic(), first))
            stop.wait(1/12)
        while not stop.is_set():
            ok, image = cap.read()
            if not ok:
                pipe.send(("error", "Test camera disconnected"))
                return
            pipe.send(("frame", time.monotonic(), image))
            stop.wait(1/12)
    finally:
        cap.release()
        pipe.close()


class DesktopTest(unittest.TestCase):
    def test_setup_live_count_and_disconnect(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Graphical desktop unavailable: {exc}")
        root.attributes("-alpha", 0)
        root.geometry("900x650")
        self.addCleanup(lambda: root.destroy() if root.tk.call("info", "commands", ".") else None)
        messages = []
        root.report_callback_exception = lambda typ, exc, tb: messages.append(str(exc))
        def until(predicate, timeout=6):
            deadline = time.monotonic() + timeout
            while not predicate() and not messages and time.monotonic() < deadline:
                root.update()
                time.sleep(.01)
            self.assertEqual(messages, [])
            self.assertTrue(predicate(), "Desktop did not reach the expected state")
        camera = Camera("fixture-usb", "Example camera", 0, 0)
        with tempfile.TemporaryDirectory() as d, patch("doorway.ui.cameras", return_value=[camera]), \
                patch("doorway.media.capture_device", recorded_usb), \
                patch("doorway.ui.messagebox.showerror", side_effect=lambda _, msg, **kw: messages.append(msg)):
            path = Path(d) / "test.sqlite3"
            store = Store(path)
            app = Desktop(root, store, path)
            try:
                until(lambda: bool(app.devices))
                self.assertEqual(app.book.select(), str(app.setup))
                app.connect()
                until(lambda: app.start_button.instate(["!disabled"]) and app.feed.result is not None)
                app.overlays.set(False)
                app.start_button.invoke()
                until(lambda: store.totals() == {"ENTER": 1}, timeout=10)
                app.refresh_name_menu()
                self.assertIn("In view", app.name_menu.entrycget(0, "label"))
                with patch("doorway.ui.simpledialog.askstring", return_value="Maya"):
                    app.name_menu.invoke(0)
                until(lambda: "#1 Maya" in app.live_counts.get())
                until(lambda: store.totals() == {"ENTER": 1, "EXIT": 1}, timeout=15)
                self.assertEqual(app.m.visible_count, 0)
                self.assertEqual([r["visit_name"] for r in store.latest()], ["Maya", "Maya"])
                until(lambda: not app.m.active)
                self.assertIsNone(app.m.visible_count)
                app.refresh_name_menu()
                self.assertEqual(app.name_menu.index("end"), 0)
                self.assertIn("Maya", app.name_menu.entrycget(0, "label"))
                with patch("doorway.ui.simpledialog.askstring", return_value=None):
                    app.name_menu.invoke(0)
                with patch("doorway.ui.simpledialog.askstring", return_value="Maya R."):
                    app.name_menu.invoke(0)
                self.assertEqual([app.latest.set(i, "Visit name") for i in app.latest.get_children()],
                                 ["Maya R.", "Maya R."])
                app.range_hour()
                app.refresh_report()
                until(lambda: sum(i.enter + i.exit for i in app.intervals) == 2)
                self.assertIn("ENTER 1", app.report_summary.get())
                self.assertIn("EXIT 1", app.report_summary.get())
                out = Path(d) / "coverage.csv"
                with patch("doorway.ui.filedialog.asksaveasfilename", return_value=str(out)), \
                        patch("doorway.ui.messagebox.showinfo") as saved:
                    app.export("Coverage")
                    until(lambda: saved.called)
                self.assertIn("Covered", out.read_text(encoding="utf-8-sig"))
                until(lambda: app.feed.raw is not None and app.feed.raw.epoch > 0)
                self.assertFalse(app.m.active)
            finally:
                app.close()
