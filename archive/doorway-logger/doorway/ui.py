"""Desktop controls for a stationary USB camera, local replay and reports."""

import queue
import sqlite3
import threading
import time
import tkinter as tk
from datetime import datetime
from math import isfinite
from tkinter import filedialog, messagebox, simpledialog, ttk

import cv2

from .media import Feed, cameras
from .monitor import Monitor
from .replay import replay
from .storage import DOORWAY_LINE, SECOND, VISIBILITY, Store, parse_utc, utc_text
from .vision import ROOT


def action(fn):
    def invoke(self, *args):
        try:
            return fn(self, *args)
        except (ValueError, OSError, sqlite3.Error, cv2.error) as exc:
            messagebox.showerror("Doorway Logger", str(exc), parent=self.root)
    return invoke


def photo(frame, max_w, max_h, boxes=()):
    h, w = frame.shape[:2]
    scale = min(max(1, max_w) / w, max(1, max_h) / h)
    sw, sh = max(1, round(w * scale)), max(1, round(h * scale))
    view = cv2.resize(frame, (sw, sh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    for box, number in boxes:
        x1, y1, x2, y2 = [round(v * scale) for v in box]
        cv2.rectangle(view, (x1, y1), (x2, y2), (140, 236, 106), 2)
        if number is not None:
            cv2.putText(view, f"#{number}", (x1+2, max(16, y1-4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (140, 236, 106), 2, cv2.LINE_AA)
    pixels = cv2.cvtColor(view, cv2.COLOR_BGR2RGB).tobytes()
    return tk.PhotoImage(data=f"P6\n{sw} {sh}\n255\n".encode("ascii") + pixels, format="PPM")


def button(parent, label, command):
    item = ttk.Button(parent, text=label, command=command)
    item.pack(side="left", padx=(0, 5), pady=2)
    return item


def row(parent):
    item = ttk.Frame(parent)
    item.pack(fill="x", pady=3)
    return item


def table(parent, columns, widths, height=6, expand=True):
    holder = ttk.Frame(parent)
    holder.pack(fill="both" if expand else "x", expand=expand)
    item = ttk.Treeview(holder, columns=columns, show="headings", height=height)
    for c, width in zip(columns, widths):
        item.heading(c, text=c)
        item.column(c, width=width, minwidth=min(55, width), anchor="w")
    scroll = ttk.Scrollbar(holder, command=item.yview)
    item.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    item.pack(fill="both", expand=True)
    return item


def fill_table(tree, rows):
    tree.delete(*tree.get_children())
    for values in rows:
        tree.insert("", "end", values=values)


def field(parent, label, var, choices=None, width=10):
    ttk.Label(parent, text=label).pack(side="left", padx=(0, 4))
    if choices:
        widget = ttk.Combobox(parent, textvariable=var, values=choices, state="readonly", width=width)
    else:
        widget = ttk.Entry(parent, textvariable=var, width=width)
    widget.pack(side="left", padx=(0, 10))
    return widget


COLORS = {"Covered": "#26835b", "Paused": "#d69e3f", "Unknown": "#71808b"}
REPORTS = {"Camera visibility": VISIBILITY, "Previous doorway crossings": DOORWAY_LINE}


class Desktop:
    def __init__(self, root, store, db_path):
        self.root, self.store, self.path = root, store, db_path
        self.m = Monitor(store, time.monotonic(), time.time())
        self.feed = self.demo_win = None
        self.draw_key = self.last_seq = None
        self.tracks, self.devices = [], []
        self.jobs = queue.SimpleQueue()
        self.busy = set()
        self.deferred = {}
        self.closing = False
        self.shown_revision = -1
        self.recent_events = []
        self.total_text = "Came into view —   ·   Went out of view —"
        self.book = ttk.Notebook(root)
        self.book.pack(fill="both", expand=True, padx=8, pady=8)
        self.live, self.setup, self.review, self.diag = [
            ttk.Frame(self.book, padding=8) for _ in range(4)]
        for pane, name in zip((self.live, self.setup, self.review, self.diag),
                              ("Live", "Camera setup", "Coverage & events", "Diagnostics")):
            self.book.add(pane, text=name)
        self._live_controls()
        self._setup_controls()
        self._report_controls()
        self._diag_controls()
        self.range_hour()
        self._show_events()
        if self.m.settings["camera_id"]:
            self.open_feed()
        else:
            self.book.select(self.setup)
        self.refresh_cameras()
        self.refresh_report()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(10, self.tick)

    def _live_controls(self):
        self.live_status, self.live_counts, self.live_camera = (tk.StringVar() for _ in range(3))
        heading = ttk.Label(self.live, textvariable=self.live_status, font=("TkDefaultFont", 12, "bold"))
        heading.pack(anchor="w")
        self.live.bind("<Configure>", lambda e: heading.configure(wraplength=max(260, e.width-20)))
        ttk.Label(self.live, textvariable=self.live_camera).pack(anchor="w", pady=(0, 4))
        self.canvas = tk.Canvas(self.live, bg="#172027", highlightthickness=0, width=480, height=170)
        self.canvas.pack(fill="both", expand=True)
        actions = row(self.live)
        self.start_button = button(actions, "Start monitoring", self.start)
        button(actions, "Pause", lambda: self.m.pause(time.monotonic(), "Operator paused monitoring"))
        button(actions, "View changed", lambda: self.m.pause(time.monotonic(), "Operator reported a view change"))
        names = ttk.Menubutton(actions, text="Name person…")
        self.name_menu = tk.Menu(names, tearoff=False, postcommand=self.refresh_name_menu)
        names.configure(menu=self.name_menu)
        names.pack(side="left", padx=(0, 5))
        self.overlays = tk.BooleanVar(value=True)
        ttk.Checkbutton(actions, text="Overlays", variable=self.overlays).pack(side="left")
        details = row(self.live)
        counts = ttk.Label(details, textvariable=self.live_counts, justify="left")
        counts.pack(anchor="w")
        details.bind("<Configure>", lambda e: counts.configure(wraplength=max(260, e.width-8)))
        self.latest = table(self.live, ("Time", "Visibility change", "Track", "Visit name"),
                            (235, 165, 55, 155), height=3, expand=False)

    def _setup_controls(self):
        s = self.m.settings
        ttk.Label(self.setup, text="USB camera", font=("TkDefaultFont", 13, "bold")).pack(anchor="w")
        line = row(self.setup)
        self.device_name = tk.StringVar()
        self.device_combo = ttk.Combobox(line, textvariable=self.device_name, width=40, state="readonly")
        self.device_combo.pack(side="left", padx=(0, 6))
        button(line, "Refresh cameras", self.refresh_cameras)
        self.device_hint = tk.StringVar(value="Looking for USB cameras…")
        ttk.Label(self.setup, textvariable=self.device_hint, wraplength=720).pack(anchor="w")
        line = row(self.setup)
        self.size = tk.StringVar(value=f"{s['width']} x {s['height']}")
        field(line, "Resolution", self.size, ("640 x 480", "1280 x 720", "1920 x 1080"), 13)
        self.rotation = tk.StringVar(value=str(s["rotation"]))
        field(line, "Clockwise rotation (°)", self.rotation, ("0", "90", "180", "270"), 5)
        self.mirror = tk.BooleanVar(value=s["mirror"])
        ttk.Checkbutton(line, text="Mirror", variable=self.mirror).pack(side="left")
        button(row(self.setup), "Open selected camera", self.connect)
        ttk.Separator(self.setup).pack(fill="x", pady=10)
        ttk.Label(self.setup, text="Visibility settings", font=("TkDefaultFont", 13, "bold")).pack(anchor="w")
        self.delay = tk.StringVar(value=f"{s['out_of_view_seconds']:g}")
        self.hold = tk.StringVar(value=f"{s['lost_hold_seconds']:g}")
        field(row(self.setup), "Time out of view before logging an EXIT (seconds)", self.delay)
        field(row(self.setup), "Lost-person hold (seconds)", self.hold)
        button(row(self.setup), "Save settings", self.save_options)
        ttk.Separator(self.setup).pack(fill="x", pady=10)
        ttk.Label(self.setup, text="Try a labeled clip without a camera. Replay results stay separate from live events.").pack(anchor="w")
        line = row(self.setup)
        button(line, "Play example", lambda: self.play_demo(ROOT / "examples" / "round-trip.json"))
        button(line, "Choose labeled replay…", self.choose_demo)

    def _range_fields(self, panel):
        line = row(panel)
        field(line, "From UTC", self.from_utc, width=21)
        field(line, "Until UTC", self.to_utc, width=21)
        button(line, "Last hour", self.range_hour)

    def _report_controls(self):
        self.from_utc, self.to_utc = tk.StringVar(), tk.StringVar()
        self.local = tk.BooleanVar(value=True)
        self._range_fields(self.review)
        self.report_type = tk.StringVar(value="Camera visibility")
        if self.store.has_doorway_history():
            chooser = field(row(self.review), "Report", self.report_type, tuple(REPORTS), width=26)
            chooser.bind("<<ComboboxSelected>>", lambda _e: self.refresh_report())
        line = row(self.review)
        button(line, "Show coverage", self.refresh_report)
        button(line, "Export coverage CSV…", lambda: self.export("Coverage"))
        button(line, "Export events CSV…", lambda: self.export("Events"))
        ttk.Checkbutton(line, text="Local display time", variable=self.local, command=self.time_display).pack(side="left")
        self.report_summary = tk.StringVar(value="Select a UTC time range.")
        ttk.Label(self.review, textvariable=self.report_summary, wraplength=760).pack(anchor="w", pady=5)
        self.bar = tk.Canvas(self.review, height=20, bg=COLORS["Unknown"], highlightthickness=0)
        self.bar.pack(fill="x", pady=(2, 5))
        self.intervals = []
        self.bar.bind("<Configure>", lambda _e: self.draw_bar())
        ttk.Label(self.review, text="Green = covered    Amber = paused    Gray = unknown").pack(anchor="w", pady=(0, 7))
        self.coverage_tree = table(self.review, ("Start", "End", "State", "Seconds", "Reason"),
                                   (142, 142, 65, 65, 240))
        self.export_note = tk.StringVar()
        ttk.Label(self.review, textvariable=self.export_note, wraplength=720).pack(anchor="w")

    def _diag_controls(self):
        self.telemetry, self.diag_note = tk.StringVar(), tk.StringVar()
        ttk.Label(self.diag, textvariable=self.telemetry, justify="left", wraplength=770).pack(anchor="w")
        line = row(self.diag)
        button(line, "Check clock", self.check_clock)
        button(line, "Retry storage", self.retry_storage)
        self._range_fields(self.diag)
        line = row(self.diag)
        self.subsystem, self.event_type = tk.StringVar(), tk.StringVar()
        field(line, "Subsystem", self.subsystem,
              ("All", "App", "Camera", "Detector", "View", "Observation", "Coverage", "Storage", "Clock"), 12)
        self.subsystem.set("All")
        field(line, "Event type", self.event_type, width=13)
        button(line, "Show history", self.refresh_history)
        button(line, "Export diagnostics CSV…", lambda: self.export("Diagnostics"))
        ttk.Label(self.diag, textvariable=self.diag_note).pack(anchor="w")
        self.history = table(self.diag, ("Time", "Subsystem", "Event type", "Reason"), (165, 95, 110, 300))
        self.book.bind("<<NotebookTabChanged>>", self.tab_changed)

    def tab_changed(self, _event):
        if self.book.select() == str(self.diag):
            self.refresh_history()
        if self.book.select() == str(self.review):
            self.refresh_report()

    def job(self, name, work, finish, failure=None):
        if name in self.busy:
            if name in ("coverage", "history"):
                self.deferred[name] = work, finish, failure
            return
        self.busy.add(name)
        def run():
            try:
                self.jobs.put((name, finish, work(), None))
            except Exception as exc:
                self.jobs.put((name, failure, None, str(exc)))
        threading.Thread(target=run, daemon=True).start()

    def refresh_cameras(self):
        def show(devices):
            self.devices = devices
            names = [f"{i+1}. {c.name}" for i, c in enumerate(devices)]
            self.device_combo.configure(values=names)
            match = next((i for i, c in enumerate(devices) if c.identity == self.m.settings["camera_id"]), 0)
            if names:
                self.device_combo.current(match)
                self.device_hint.set("Choose your webcam, then open it.")
            else:
                self.device_name.set("")
                self.device_hint.set("No USB camera found. Connect one and refresh, or play the example below.")
        self.job("cameras", cameras, show, self.device_hint.set)

    def open_feed(self):
        if self.feed:
            self.feed.close()
        self.feed = Feed(self.m.settings)
        self.tracks, self.last_seq, self.draw_key = [], None, None

    @action
    def connect(self):
        selected = self.device_combo.current()
        if selected < 0 or selected >= len(self.devices):
            raise ValueError("Connect a USB camera and select it first.")
        cam = self.devices[selected]
        w, h = map(int, self.size.get().split(" x "))
        current = self.m.settings
        updated = dict(current, camera_id=cam.identity, width=w, height=h,
                       rotation=int(self.rotation.get()), mirror=self.mirror.get())
        self.m.pause(time.monotonic(), "Webcam selected — press Start monitoring when the preview is ready")
        if self.m.write(self.store.save_settings, updated):
            self.m.settings = updated
            self.open_feed()
            self.book.select(self.live)

    @action
    def save_options(self):
        delay, hold = float(self.delay.get()), float(self.hold.get())
        if not all(isfinite(v) and v > 0 for v in (delay, hold)):
            raise ValueError("Use finite durations greater than zero.")
        updated = dict(self.m.settings, out_of_view_seconds=delay, lost_hold_seconds=hold)
        if self.m.active and delay != self.m.settings["out_of_view_seconds"]:
            self.m.pause(time.monotonic(), "Out-of-view delay changed — start a new session")
        if self.m.write(self.store.save_settings, updated):
            self.m.settings = updated
            self.device_hint.set("Visibility settings saved.")


    @action
    def start(self):
        packet = self.feed.result if self.feed else None
        if not packet:
            raise ValueError("Open a webcam and wait for a freshly processed frame.")
        self.m.start(*packet, time.monotonic())

    def refresh_name_menu(self):
        menu = self.name_menu
        menu.delete(0, "end")
        if self.m.storage_error:
            menu.add_command(label="Restore storage to edit names", state="disabled")
            return
        listed = set()

        def add(session, number, name, when):
            listed.add((session, number))
            label = f"{when}   ·   #{number}" + (f"   ·   {name}" if name else "")
            # Capture this particular visit even if the scene changes while the menu is open.
            menu.add_command(label=label, command=lambda: self.edit_visit_name(session, number, name))

        if self.m.covered and time.monotonic() - self.m.last_processed < 1:
            for track in self.tracks:
                if track.confirmed:
                    add(self.m.counter.session_id, track.number, self.m.visit_names.get(track.number, ""), "In view")
        for r in self.recent_events:
            if (r["session_id"], r["track_id"]) not in listed:
                add(r["session_id"], r["track_id"], r["visit_name"], self.time_text(r["timestamp_us"]))
        if not listed:
            menu.add_command(label="Waiting for a confirmed person", state="disabled")

    @action
    def edit_visit_name(self, session, number, current_name):
        name = simpledialog.askstring("Name this visit", f"Name for person #{number} during this visit\n"
                                      "Leave blank to clear the name.", initialvalue=current_name, parent=self.root)
        if name is not None:
            self.m.name_visit(session, number, name)
            self._show_events()

    def time_text(self, us):
        if self.local.get():
            return datetime.fromtimestamp(us / SECOND).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
        return utc_text(us)[:19].replace("T", " ") + " UTC"

    def time_display(self):
        self.shown_revision = -1
        self._show_events()
        self.refresh_report()
        self.refresh_history()

    def _show_events(self):
        if self.m.storage_error or self.shown_revision == self.m.event_revision:
            return
        totals = self.store.totals()
        self.total_text = f"Came into view {totals.get('ENTER', 0)}   ·   Went out of view {totals.get('EXIT', 0)}"
        self.recent_events = list(self.store.latest())
        fill_table(self.latest, [(self.time_text(r["timestamp_us"]),
                                  "Came into view" if r["direction"] == "ENTER" else "Went out of view",
                                  r["track_id"], r["visit_name"]) for r in self.recent_events])
        self.shown_revision = self.m.event_revision

    def range_hour(self):
        now = round(time.time())
        self.from_utc.set(utc_text((now-3600)*SECOND)[:19])
        self.to_utc.set(utc_text((now+1)*SECOND)[:19])

    def selected_range(self):
        start, end = parse_utc(self.from_utc.get()), parse_utc(self.to_utc.get())
        if start >= end:
            raise ValueError("Until UTC must be later than From UTC.")
        return start, end

    def read_job(self, name, func, show):
        def work():
            reader = Store.reader(self.path)
            try:
                return func(reader)
            finally:
                reader.db.close()
        self.job(name, work, show)

    @action
    def refresh_report(self):
        start, end = self.selected_range()
        basis = REPORTS[self.report_type.get()]
        def show(items):
            self.intervals = items
            totals = {s: sum(r.seconds for r in items if r.state == s) for s in COLORS}
            pct = 100 * totals["Covered"] * SECOND / (end-start)
            label = f"{pct:.1f}% covered" if totals["Covered"] else "No coverage"
            self.report_summary.set(f"{label}     ENTER {sum(r.enter for r in items)}   ·   EXIT {sum(r.exit for r in items)}\n"
                                    + "     ".join(f"{key} {v:.1f} s" for key, v in totals.items()))
            fill_table(self.coverage_tree, [(self.time_text(r.start), self.time_text(r.end), r.state,
                                            f"{r.seconds:.2f}", r.reason) for r in items[:300]])
            self.export_note.set(f"{min(300,len(items))} of {len(items)} intervals shown.")
            self.draw_bar()
        self.read_job("coverage", lambda db: db.coverage(start, end, basis), show)

    def draw_bar(self):
        self.bar.delete("all")
        if self.intervals:
            start, end = self.intervals[0].start, self.intervals[-1].end
            scale = self.bar.winfo_width() / (end-start)
            for r in self.intervals:
                self.bar.create_rectangle((r.start-start)*scale, 0, (r.end-start)*scale, 20,
                                          fill=COLORS[r.state], outline="")

    def filters(self):
        sub = self.subsystem.get()
        return "" if sub == "All" else sub, self.event_type.get().strip()

    @action
    def refresh_history(self):
        from itertools import islice
        start, end = self.selected_range()
        sub, kind = self.filters()
        def show(rows):
            fill_table(self.history, [(self.time_text(r[0]), r[3], r[4], r[5]) for r in rows[:300]])
            self.diag_note.set("First 300 rows shown. The CSV includes all matches." if len(rows) > 300
                               else f"{len(rows)} matching transitions")
        self.read_job("history", lambda db: list(islice(db.diagnostics(start, end, sub, kind), 301)), show)

    @action
    def export(self, kind):
        start, end = self.selected_range()
        sub, event = self.filters()
        basis = REPORTS[self.report_type.get()]
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".csv",
                                            initialfile=f"{kind.lower()}.csv", filetypes=[("CSV", "*.csv")])
        if path:
            self.read_job(f"export {path}", lambda db: db.export(path, kind, start, end, sub, event, basis),
                          lambda _: messagebox.showinfo("Export complete", path, parent=self.root))

    @action
    def check_clock(self):
        self.m.check_clock(time.monotonic(), time.time())

    @action
    def retry_storage(self):
        self.m.retry_storage(time.monotonic())

    def choose_demo(self):
        path = filedialog.askopenfilename(initialdir=ROOT / "examples", filetypes=[("Replay labels", "*.json")])
        if path:
            self.play_demo(path)

    @action
    def play_demo(self, path):
        if "replay" in self.busy:
            if self.demo_win and self.demo_win.winfo_exists():
                self.demo_win.lift()
            return
        if self.m.active:
            raise ValueError("Pause live monitoring before running a replay.")
        win = self.demo_win = tk.Toplevel(self.root)
        win.title("Labeled replay")
        label = ttk.Label(win, text="Loading the local detector…", padding=8)
        label.pack()
        preview = ttk.Label(win)
        preview.pack(padx=6, pady=4)
        cancel, latest = threading.Event(), [None]
        self.demo_cancel = cancel
        def close():
            cancel.set()
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", close)
        def frame_ready(frame, tracks, totals):
            latest[0] = frame, [(t.box, t.number) for t in tracks], totals
        def display():
            if not win.winfo_exists():
                return
            packet = latest[0]
            if packet and getattr(preview, "seq", None) != packet[0].seq:
                frame, boxes, totals = packet
                preview.seq = frame.seq
                preview.img = photo(frame.image, 480, 320, boxes)
                preview.configure(image=preview.img)
                if "replay" in self.busy:
                    label.configure(text=f"Replay     ENTER {totals.get('ENTER',0)}   ·   EXIT {totals.get('EXIT',0)}")
            self.root.after(60, display)
        def show(result):
            if win.winfo_exists():
                counts = "   ·   ".join(f"{d} {result['actual_counts'][d]} (expected {result['expected_counts'][d]})"
                                        for d in ("ENTER", "EXIT"))
                summary = ("Passed" if result["passed"] else "Needs review") + "   ·   " + counts
                summary += (f"\n{result['achieved_fps']:.1f} fps   ·   {result['skipped_frames']} frames skipped"
                            f"   ·   {len(result['stale_periods_seconds'])} stale periods"
                            f"\nMissed {len(result['missed'])}   Duplicates {len(result['duplicates'])}"
                            f"   Unexpected {len(result['unexpected'])}")
                label.configure(text="\n".join([summary, *result["faults"]]))
        self.job("replay", lambda: replay(path, True, frame_ready, cancel), show,
                 lambda error: label.configure(text=error) if win.winfo_exists() else None)
        display()

    def render(self):
        packet = self.feed.result if self.feed else None
        raw = self.feed.raw if self.feed else None
        overlay = self.overlays.get()
        frame, boxes = raw, []
        if overlay and packet and time.monotonic() - packet[0].mono < 1:
            frame, detections = packet
            boxes = ([(t.box, t.number) for t in self.tracks] if self.m.covered and frame.seq == self.last_seq
                     else [(b, None) for b in detections])
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        key = (frame.seq if frame else None, cw, ch, overlay, self.m.covered)
        if key == self.draw_key or cw < 2 or ch < 2:
            return
        self.draw_key = key
        self.canvas.delete("all")
        if frame is None:
            self.canvas.create_text(cw//2, ch//2, text="Waiting for a USB camera", fill="white")
            return
        self.preview_image = photo(frame.image, cw, ch, boxes)
        sw, sh = self.preview_image.width(), self.preview_image.height()
        x, y = (cw-sw)//2, (ch-sh)//2
        self.canvas.create_image(x, y, anchor="nw", image=self.preview_image)

    def update_readouts(self, now):
        m, feed = self.m, self.feed
        packet = feed.result if feed else None
        raw = feed.raw if feed else None
        state = feed.status if feed else {}
        cam = state.get("Camera", ("Waiting" if feed else "Unselected", ""))[0]
        age = f"{now-raw.mono:.2f} s" if raw else "unknown"
        proc_age = f"{now-packet[0].mono:.2f} s" if packet else "unknown"
        rates = f"{feed.capture_fps:.1f} capture / {feed.inference_fps:.1f} processed fps" if feed else "0 fps"
        since = self.time_text(m.started) if m.started else "—"
        self.live_camera.set(f"Camera {cam}   ·   Frame age {age}   ·   {rates}"
                             + (f"   ·   Started {since}" if m.started else ""))
        coverage = "Counting" if m.covered else "Counting paused"
        remaining = ""
        if m.phase == "Lost-person hold":
            remaining = f" ({max(0, m.settings['lost_hold_seconds']-(now-m.last_seen)):.1f} s)"
        text = f"{coverage}   ·   {m.phase}{remaining}   ·   {m.reason}" if m.active else f"{coverage}   ·   {m.reason}"
        self.live_status.set(text)
        ready = packet and now - packet[0].mono < 1 and m.clock_ok and not m.storage_error
        self.start_button.state(["!disabled"] if ready and not m.active and "replay" not in self.busy else ["disabled"])
        count_text = f"{self.total_text}   ·   Visible now {m.visible_count if m.visible_count is not None else '—'}"
        named = [f"#{t.number} {m.visit_names[t.number]}" for t in self.tracks
                 if m.covered and t.confirmed and t.number in m.visit_names]
        self.live_counts.set("\n".join((count_text, "   ·   ".join(named))) if named else count_text)
        clock = "OK" if m.clock_ok else "Clock needs attention"
        storage = (m.storage_error + f" ({len(m.pending)} pending)") if m.storage_error else "Writable"
        detector = state.get("Detector", ("Waiting", ""))[0]
        device = m.settings["camera_id"] or "No device selected"
        frame_size = f"{raw.image.shape[1]} × {raw.image.shape[0]}" if raw else "unknown"
        self.telemetry.set(f"Camera {cam}   ·   Resolution {frame_size}   ·   Frame age {age}   ·   Processed age {proc_age}\n"
                           f"Detector {detector}   ·   {rates}   ·   Clock {clock}   ·   Storage {storage}\n"
                           f"{coverage}   ·   {m.phase}{remaining}   ·   Monitoring since {since}\n"
                           f"Device {device}\nDatabase {self.path}")

    def tick(self):
        if self.closing:
            return
        try:
            while not self.jobs.empty():
                name, callback, result, error = self.jobs.get()
                self.busy.discard(name)
                if name in self.deferred:
                    self.job(name, *self.deferred.pop(name))
                    continue
                if error and not callback:
                    messagebox.showerror("Doorway Logger", error, parent=self.root)
                elif callback:
                    callback(error if error else result)
            now, wall = time.monotonic(), time.time()
            self.m.tick(now, wall)
            if self.feed:
                while not self.feed.messages.empty():
                    subsystem, event, reason = self.feed.messages.get()
                    if event in ("Unavailable", "Fault"):
                        self.m.pause(now, reason, self.m.verified_end)
                    self.m.note(now, subsystem, event, reason)
                packet = self.feed.result
                if packet and self.last_seq != packet[0].seq:
                    self.last_seq = packet[0].seq
                    self.tracks = self.m.process(*packet, now, wall)
            self._show_events()
            self.update_readouts(now)
            if self.book.select() == str(self.live):
                self.render()
        except (sqlite3.Error, OSError) as exc:
            self.m.storage_failed(exc)
            self.live_status.set(f"Storage needs attention · {exc}")
        finally:
            if not self.closing:
                self.root.after(50, self.tick)

    def close(self):
        try:
            self.m.close(time.monotonic())
        except (ValueError, OSError, sqlite3.Error) as exc:
            if not messagebox.askyesno("Storage fault on exit",
                    f"{exc}\n{len(self.m.pending)} event(s) still await commit. Exit anyway?", parent=self.root):
                return
        self.closing = True
        if self.demo_win:
            self.demo_cancel.set()
        if self.feed:
            self.feed.close()
        self.store.db.close()
        self.root.destroy()
