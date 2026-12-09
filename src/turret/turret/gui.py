"""Tkinter user interface for the Stage 1 turret application."""
from __future__ import annotations

import os
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import cv2
import numpy as np

from .app import MANUAL, MONITORING, REPEAT, AppCore, UserError
from .camera import list_cameras
from .marlin import list_ports
from .timebase import iso_from_ts, local_str, parse_local

try:
    from PIL import Image, ImageTk   # optional, faster display
except Exception:                    # pragma: no cover
    Image = ImageTk = None

GREEN, AMBER, RED, GREY = "#2e7d32", "#b26a00", "#c62828", "#616161"
ARROWS = {"Left": ("pan", -1), "Right": ("pan", 1), "Up": ("tilt", 1), "Down": ("tilt", -1)}


def to_photo(img_bgr: np.ndarray):
    rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    if ImageTk is not None:
        return ImageTk.PhotoImage(Image.fromarray(rgb))
    ok, buf = cv2.imencode(".ppm", img_bgr)
    return tk.PhotoImage(data=buf.tobytes(), format="PPM")


def fmt_age(a):
    return "—" if a is None else f"{a:.1f} s"


def fmt_deg(v):
    return "unknown" if v is None else f"{v:+.2f}°"


class TurretGUI(tk.Tk):
    def __init__(self, core: AppCore):
        super().__init__()
        self.core = core
        self.title("Turret — face-follow camera and doorway logger")
        self.geometry("1500x930")
        self.minsize(1100, 700)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Big.TButton", font=("TkDefaultFont", 11, "bold"), padding=8)
        style.configure("Stop.TButton", foreground="white", background=RED,
                        font=("TkDefaultFont", 10, "bold"))
        style.map("Stop.TButton", background=[("active", "#8e0000")])

        self.snap: dict = {}
        self._photo = None
        self._head_photo = None
        self._disp = (1.0, 0, 0)          # scale, x offset, y offset of the preview image
        self.click_mode: str | None = None   # None | "doorway" | "marker"
        self.click_points: list = []
        self.frozen = None
        self.marker_roi = None
        self._drag_start = None
        # manual input state
        self._held: dict[str, tuple] = {}       # source -> (axis, dir)
        self._ignore_until_release: set = set()
        self._pending_release: dict[str, str] = {}
        self._beat_job = None

        self._build()
        self.bind_all("<Escape>", lambda e: self.on_stop())
        self.bind("<FocusOut>", self._on_window_focus_out)
        self.after(60, self._refresh_frame)
        self.after(250, self._refresh_status)

    # ============================================================ layout
    def _build(self) -> None:
        self._build_statusbar()
        pw = ttk.PanedWindow(self, orient="horizontal")
        pw.pack(fill="both", expand=True, padx=4, pady=4)
        left = ttk.Frame(pw)
        right = ttk.Frame(pw)
        pw.add(left, weight=3)
        pw.add(right, weight=2)
        self._build_preview(left)
        self._build_manual(right)
        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True, pady=(6, 0))
        self.nb = nb
        self._tab_position(nb)
        self._tab_monitor(nb)
        self._tab_views(nb)
        self._tab_diagnostics(nb)
        self._tab_coverage(nb)
        self._tab_repeat(nb)
        self._tab_settings(nb)
        self._tab_recognition(nb)

    def _build_statusbar(self) -> None:
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=4, pady=(4, 0))
        self.status_labels = {}
        for key, title in (("camera", "Camera"), ("controller", "Controller"),
                           ("reference", "Position ref"), ("clock", "Clock"),
                           ("storage", "Storage"), ("mode", "Mode"),
                           ("obs", "Room observation"), ("counting", "Doorway counting")):
            f = tk.Frame(bar, bd=1, relief="groove")
            f.pack(side="left", fill="y", padx=2)
            tk.Label(f, text=title, font=("TkDefaultFont", 8)).pack(anchor="w", padx=4)
            lab = tk.Label(f, text="…", fg="white", bg=GREY, font=("TkDefaultFont", 9, "bold"),
                           padx=6, pady=2, anchor="w", width=0)
            lab.pack(fill="x", padx=3, pady=(0, 3))
            self.status_labels[key] = lab

    def _set_status(self, key, text, color):
        lab = self.status_labels[key]
        if lab.cget("text") != text:
            lab.config(text=text)
        if lab.cget("bg") != color:
            lab.config(bg=color)

    def _build_preview(self, parent) -> None:
        self.canvas = tk.Canvas(parent, bg="black", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self._img_item = self.canvas.create_image(0, 0, anchor="nw")
        self.canvas.bind("<ButtonPress-1>", self._on_canvas_press)
        self.canvas.bind("<B1-Motion>", self._on_canvas_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_canvas_release)
        self.canvas_hint = ttk.Label(parent, text="", foreground=AMBER)
        self.canvas_hint.pack(fill="x")

        row = ttk.Frame(parent)
        row.pack(fill="x", pady=4)
        ttk.Button(row, text="Take manual control", style="Big.TButton",
                   command=self.on_take_manual).pack(side="left", padx=(0, 8))
        ttk.Button(row, text="View changed", command=lambda: self._call(self.core.view_changed)) \
            .pack(side="left", padx=2)
        ttk.Button(row, text="Clear selection",
                   command=lambda: self._call(self.core.select_track, None)).pack(side="left", padx=2)
        self.overlay_vars = {}
        ov = self.core.settings.data["overlays"]
        for key, text in (("boxes", "Boxes"), ("faces", "Faces"), ("doorway", "Doorway"),
                          ("crosshair", "Crosshair"), ("labels", "Labels")):
            v = tk.BooleanVar(value=ov.get(key, True))
            self.overlay_vars[key] = v
            ttk.Checkbutton(row, text=text, variable=v,
                            command=lambda k=key, v=v: self._call(self.core.set_overlay, k, v.get())) \
                .pack(side="left", padx=4)

        bottom = ttk.Frame(parent)
        bottom.pack(fill="x")
        head = ttk.LabelFrame(bottom, text="Selected person — head view (digital crop)")
        head.pack(side="left", padx=(0, 6))
        self.head_label = tk.Label(head, width=240, height=240, bg="#202020", fg="white",
                                   text="Click a person's box to select")
        self.head_label.pack(padx=4, pady=4)
        ev = ttk.LabelFrame(bottom, text="Latest events")
        ev.pack(side="left", fill="both", expand=True)
        self.latest_events = tk.Listbox(ev, height=10, font=("TkFixedFont", 9))
        self.latest_events.pack(fill="both", expand=True, padx=4, pady=4)

    # ------------------------------------------------------------- manual
    def _build_manual(self, parent) -> None:
        mp = tk.LabelFrame(parent, text="Manual camera control  (click here, then use arrow keys)",
                           takefocus=1, highlightthickness=2, highlightcolor="#1565c0",
                           padx=6, pady=4)
        mp.pack(fill="x")
        self.manual_panel = mp
        mp.bind("<Button-1>", lambda e: mp.focus_set())
        for key in ARROWS:
            mp.bind(f"<KeyPress-{key}>", lambda e, k=key: self._on_key_press(k))
            mp.bind(f"<KeyRelease-{key}>", lambda e, k=key: self._on_key_release(k))
        mp.bind("<FocusOut>", lambda e: self._release_all("manual panel lost focus"))

        self.manual_state = ttk.Label(mp, text="", foreground=AMBER, wraplength=520)
        self.manual_state.grid(row=0, column=0, columnspan=6, sticky="w")

        self.jog_mode = tk.StringVar(value="step")
        ttk.Radiobutton(mp, text="Step", value="step", variable=self.jog_mode,
                        command=lambda: self._release_all("mode change")).grid(row=1, column=0, sticky="w")
        ttk.Radiobutton(mp, text="Hold to move", value="hold", variable=self.jog_mode,
                        command=lambda: self._release_all("mode change")).grid(row=1, column=1, sticky="w")
        jog = self.core.cfg["jog"]
        ttk.Label(mp, text="Step").grid(row=1, column=2, sticky="e")
        self.step_var = tk.StringVar(value=str(jog["step_sizes_deg"][0]))
        ttk.Combobox(mp, textvariable=self.step_var, width=5, state="readonly",
                     values=[str(s) for s in jog["step_sizes_deg"]]).grid(row=1, column=3, sticky="w")
        ttk.Label(mp, text="Speed °/s").grid(row=1, column=4, sticky="e")
        self.speed_var = tk.StringVar(value=str(jog["speeds_deg_s"][0]))
        ttk.Combobox(mp, textvariable=self.speed_var, width=5, state="readonly",
                     values=[str(s) for s in jog["speeds_deg_s"]]).grid(row=1, column=5, sticky="w")

        pad = ttk.Frame(mp)
        pad.grid(row=2, column=0, columnspan=3, rowspan=3, pady=4)
        self.arrow_buttons = {}
        for key, (r, c, label) in {"Up": (0, 1, "▲ Up"), "Left": (1, 0, "◀ Left"),
                                   "Right": (1, 2, "Right ▶"), "Down": (2, 1, "▼ Down")}.items():
            b = tk.Button(pad, text=label, width=8, height=1)
            b.grid(row=r, column=c, padx=2, pady=2)
            b.bind("<ButtonPress-1>", lambda e, k=key: self._on_pointer_press(k))
            b.bind("<ButtonRelease-1>", lambda e, k=key: self._on_pointer_release(k))
            self.arrow_buttons[key] = b
        ttk.Button(pad, text="STOP (Esc)", style="Stop.TButton", command=self.on_stop) \
            .grid(row=1, column=1, padx=2, pady=2)

        side = ttk.Frame(mp)
        side.grid(row=2, column=3, columnspan=3, rowspan=3, sticky="nw", padx=6)
        self.pose_label = ttk.Label(side, text="", font=("TkFixedFont", 10))
        self.pose_label.pack(anchor="w")
        self.stopdist_label = ttk.Label(side, text="", foreground=GREY)
        self.stopdist_label.pack(anchor="w")
        bb = ttk.Frame(side)
        bb.pack(anchor="w", pady=4)
        ttk.Button(bb, text="Go to center", command=lambda: self._call(self.core.go_to_center)) \
            .grid(row=0, column=0, padx=2, pady=1, sticky="ew")
        ttk.Button(bb, text="Set current view as center",
                   command=lambda: self._call(self.core.set_current_as_center, ok="Center saved")) \
            .grid(row=0, column=1, padx=2, pady=1, sticky="ew")
        ttk.Button(bb, text="Home (re-reference)",
                   command=lambda: self._call(self.core.home_and_center)) \
            .grid(row=1, column=0, padx=2, pady=1, sticky="ew")
        ttk.Button(bb, text="Resume automatic", command=self.on_resume) \
            .grid(row=1, column=1, padx=2, pady=1, sticky="ew")

    # ---------------------------------------------------------- tab helpers
    def _tab(self, nb, title):
        outer = ttk.Frame(nb)
        nb.add(outer, text=title)
        canvas = tk.Canvas(outer, highlightthickness=0)
        sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas, padding=6)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return inner

    def _ok(self, fn, *args) -> bool:
        """Run a core command; show the refusal and return False if it fails."""
        try:
            fn(*args)
            return True
        except UserError as e:
            messagebox.showwarning("Not done", str(e), parent=self)
        except Exception as e:
            messagebox.showerror("Error", f"{type(e).__name__}: {e}", parent=self)
        return False

    def _call(self, fn, *args, ok: str | None = None):
        try:
            r = fn(*args)
            if ok:
                messagebox.showinfo("Done", ok, parent=self)
            return r
        except UserError as e:
            messagebox.showwarning("Not done", str(e), parent=self)
        except Exception as e:
            messagebox.showerror("Error", f"{type(e).__name__}: {e}", parent=self)
        return None

    # ----------------------------------------------------- position tab
    def _tab_position(self, nb) -> None:
        t = self._tab(nb, "Position & calibrate")
        cf = ttk.LabelFrame(t, text="Controller (SKR Mini E3 V3 / Marlin)")
        cf.pack(fill="x", pady=3)
        self.port_var = tk.StringVar(value=self.core.cfg["controller"].get("port") or "")
        self.port_box = ttk.Combobox(cf, textvariable=self.port_var, width=40)
        self.port_box.grid(row=0, column=0, padx=4, pady=3)
        ttk.Button(cf, text="Refresh ports", command=self._refresh_ports).grid(row=0, column=1)
        ttk.Button(cf, text="Connect", command=lambda: self._call(
            self.core.connect_controller, self.port_var.get().split(" ")[0] or None)).grid(row=0, column=2)
        ttk.Button(cf, text="Disconnect", command=lambda: self._call(
            self.core.disconnect_controller)).grid(row=0, column=3)
        self._refresh_ports()

        mf = ttk.LabelFrame(t, text="Referencing and center")
        mf.pack(fill="x", pady=3)
        for i, (text, fn) in enumerate((("Read Hall sensors", self.core.read_hall),
                                        ("Home and center", self.core.home_and_center),
                                        ("Go to center", self.core.go_to_center),
                                        ("Stop", None))):
            if fn is None:
                ttk.Button(mf, text=text, style="Stop.TButton", command=self.on_stop) \
                    .grid(row=0, column=i, padx=2, pady=3, sticky="ew")
            else:
                ttk.Button(mf, text=text, command=lambda f=fn: self._call(f)) \
                    .grid(row=0, column=i, padx=2, pady=3, sticky="ew")
        self.axis_info = ttk.Label(mf, text="", font=("TkFixedFont", 9), justify="left")
        self.axis_info.grid(row=1, column=0, columnspan=4, sticky="w", padx=4)
        cen = ttk.Frame(mf)
        cen.grid(row=2, column=0, columnspan=4, sticky="w", pady=3)
        ttk.Label(cen, text="Center offsets from Hall references:  pan °").pack(side="left")
        c = self.core.settings.center() or ("", "")
        self.center_pan = tk.StringVar(value=str(c[0]))
        self.center_tilt = tk.StringVar(value=str(c[1]))
        ttk.Entry(cen, textvariable=self.center_pan, width=8).pack(side="left")
        ttk.Label(cen, text=" tilt °").pack(side="left")
        ttk.Entry(cen, textvariable=self.center_tilt, width=8).pack(side="left")
        ttk.Button(cen, text="Save center", command=lambda: self._call(
            self.core.set_center_values, self.center_pan.get(), self.center_tilt.get(),
            ok="Center saved (nothing moved)")).pack(side="left", padx=4)
        ttk.Button(cen, text="Set current view as center", command=lambda: self._call(
            self.core.set_current_as_center, ok="Center saved")).pack(side="left")
        self.blockers_label = ttk.Label(mf, text="", foreground=RED, wraplength=560, justify="left")
        self.blockers_label.grid(row=3, column=0, columnspan=4, sticky="w", padx=4)

        df = ttk.LabelFrame(t, text="Doorway calibration")
        df.pack(fill="x", pady=3)
        ttk.Button(df, text="Mark doorway on a still frame", command=self.on_mark_doorway) \
            .grid(row=0, column=0, padx=2, pady=3)
        ttk.Button(df, text="Save doorway view", command=self.on_save_doorway) \
            .grid(row=0, column=1, padx=2)
        ttk.Button(df, text="Cancel marking", command=self._cancel_click_mode).grid(row=0, column=2)
        ttk.Button(df, text="Go to doorway view", command=lambda: self._call(self.core.go_to_doorway)) \
            .grid(row=1, column=0, padx=2, pady=3, sticky="ew")
        ttk.Button(df, text="Confirm view", command=lambda: self._call(
            self.core.confirm_view, ok="Doorway view confirmed")).grid(row=1, column=1, sticky="ew")
        self.cal_info = ttk.Label(df, text="", wraplength=560, justify="left")
        self.cal_info.grid(row=2, column=0, columnspan=3, sticky="w", padx=4)

        kf = ttk.LabelFrame(t, text="Clock")
        kf.pack(fill="x", pady=3)
        self.clock_info = ttk.Label(kf, text="")
        self.clock_info.pack(side="left", padx=4)
        ttk.Button(kf, text="Clock is correct now", command=lambda: self._call(
            self.core.acknowledge_clock, ok="Clock acknowledged")).pack(side="right", padx=4, pady=3)

    def _refresh_ports(self):
        self.port_box["values"] = [f"{p}  ({d})" for p, d in list_ports()]

    # ------------------------------------------------------ monitor tab
    def _tab_monitor(self, nb) -> None:
        t = self._tab(nb, "Monitor & review")
        bf = ttk.Frame(t)
        bf.pack(fill="x", pady=3)
        ttk.Button(bf, text="Start monitoring", style="Big.TButton",
                   command=lambda: self._call(self.core.start_monitoring)).pack(side="left", padx=2)
        ttk.Button(bf, text="Pause monitoring",
                   command=lambda: self._call(self.core.pause_monitoring)).pack(side="left", padx=2)
        ttk.Button(bf, text="Export events CSV…", command=self.on_export_events).pack(side="right")
        ff = ttk.LabelFrame(t, text="Face follow — keep one enrolled person's face centred "
                                    "(acts while monitoring)")
        ff.pack(fill="x", pady=3)
        ttk.Label(ff, text="Person:").pack(side="left", padx=4)
        self.follow_var = tk.StringVar(value=self.core.follower.label or "")
        self.follow_combo = ttk.Combobox(ff, textvariable=self.follow_var, width=18,
                                         state="readonly", postcommand=self._fill_follow_choices)
        self.follow_combo.pack(side="left")
        ttk.Button(ff, text="Follow", command=lambda: self._call(
            self.core.set_follow_target, self.follow_var.get())).pack(side="left", padx=2)
        ttk.Button(ff, text="Stop following", command=self._stop_follow).pack(side="left", padx=2)
        self.follow_info = ttk.Label(t, text="", font=("TkFixedFont", 10), justify="left")
        self.follow_info.pack(fill="x")
        self.monitor_info = ttk.Label(t, text="", font=("TkFixedFont", 10), justify="left")
        self.monitor_info.pack(fill="x", pady=4)
        of = ttk.LabelFrame(t, text="Occupancy estimate (only with a starting count and "
                                    "continuous coverage)")
        of.pack(fill="x", pady=3)
        self.occ_var = tk.StringVar()
        ttk.Label(of, text="People inside now:").pack(side="left", padx=4)
        ttk.Entry(of, textvariable=self.occ_var, width=6).pack(side="left")
        ttk.Button(of, text="Set", command=self._set_occ).pack(side="left", padx=2)
        ttk.Button(of, text="Clear", command=lambda: self._call(self.core.set_initial_occupancy, None)) \
            .pack(side="left")
        self.occ_info = ttk.Label(of, text="")
        self.occ_info.pack(side="left", padx=8)
        ef = ttk.LabelFrame(t, text="Recent committed events")
        ef.pack(fill="both", expand=True, pady=3)
        cols = ("time", "dir", "track", "label")
        self.events_tree = ttk.Treeview(ef, columns=cols, show="headings", height=12)
        for c_, w in zip(cols, (180, 70, 70, 140)):
            self.events_tree.heading(c_, text=c_.capitalize())
            self.events_tree.column(c_, width=w, anchor="w")
        self.events_tree.pack(fill="both", expand=True)

    def _fill_follow_choices(self):
        self.follow_combo.config(values=list(self.core.storage.template_counts()))

    def _stop_follow(self):
        if self._ok(self.core.set_follow_target, None):
            self.follow_var.set("")

    def _set_occ(self):
        try:
            n = int(self.occ_var.get())
        except ValueError:
            messagebox.showwarning("Not done", "Enter a whole number", parent=self)
            return
        self._call(self.core.set_initial_occupancy, n)

    # -------------------------------------------------------- views tab
    def _tab_views(self, nb) -> None:
        t = self._tab(nb, "Views & sweep")
        pf = ttk.LabelFrame(t, text="Named views (saved in Manual, relative to Hall references)")
        pf.pack(fill="x", pady=3)
        cols = ("name", "pan", "tilt", "status")
        self.preset_tree = ttk.Treeview(pf, columns=cols, show="headings", height=6,
                                        selectmode="browse")
        for c_, w in zip(cols, (180, 80, 80, 160)):
            self.preset_tree.heading(c_, text=c_.capitalize())
            self.preset_tree.column(c_, width=w)
        self.preset_tree.grid(row=0, column=0, columnspan=6, sticky="ew", padx=4, pady=3)
        self.preset_name = tk.StringVar()
        ttk.Entry(pf, textvariable=self.preset_name, width=18).grid(row=1, column=0, padx=2)
        ttk.Button(pf, text="Save view", command=lambda: self._call(
            self.core.save_preset, self.preset_name.get())).grid(row=1, column=1, padx=2)
        ttk.Button(pf, text="Recall", command=lambda: self._with_preset(self.core.recall_preset)) \
            .grid(row=1, column=2, padx=2)
        ttk.Button(pf, text="Rename", command=self._rename_preset).grid(row=1, column=3, padx=2)
        ttk.Button(pf, text="Update from current pose",
                   command=lambda: self._with_preset(self.core.update_preset_from_pose)) \
            .grid(row=1, column=4, padx=2)
        ttk.Button(pf, text="Delete", command=lambda: self._with_preset(self.core.delete_preset)) \
            .grid(row=1, column=5, padx=2)

        rf = ttk.LabelFrame(t, text="Sweep route (one tilt; stops in visit order)")
        rf.pack(fill="x", pady=3)
        cols = ("order", "name", "pan", "tilt", "dwell")
        self.route_tree = ttk.Treeview(rf, columns=cols, show="headings", height=6,
                                       selectmode="browse")
        for c_, w in zip(cols, (50, 160, 70, 70, 80)):
            self.route_tree.heading(c_, text=c_.capitalize() + (" (s)" if c_ == "dwell" else ""))
            self.route_tree.column(c_, width=w)
        self.route_tree.grid(row=0, column=0, columnspan=7, sticky="ew", padx=4, pady=3)
        self.dwell_var = tk.StringVar(value="3")
        ttk.Button(rf, text="Add selected view", command=self._route_add).grid(row=1, column=0)
        ttk.Button(rf, text="Remove", command=self._route_remove).grid(row=1, column=1)
        ttk.Button(rf, text="Up", command=lambda: self._route_move(-1)).grid(row=1, column=2)
        ttk.Button(rf, text="Down", command=lambda: self._route_move(1)).grid(row=1, column=3)
        ttk.Label(rf, text="Dwell s").grid(row=1, column=4)
        ttk.Entry(rf, textvariable=self.dwell_var, width=6).grid(row=1, column=5)
        ttk.Button(rf, text="Set dwell", command=self._route_dwell).grid(row=1, column=6)
        ttk.Button(rf, text="Save route", style="Big.TButton", command=self._route_save) \
            .grid(row=2, column=0, columnspan=2, pady=4, sticky="w")
        ttk.Button(rf, text="Revert", command=self._load_route).grid(row=2, column=2, sticky="w")
        self.route_note = ttk.Label(rf, text="", foreground=AMBER)
        self.route_note.grid(row=2, column=3, columnspan=4, sticky="w")

        tf = ttk.LabelFrame(t, text="Automatic timers")
        tf.pack(fill="x", pady=3)
        d = self.core.settings.data
        self.hold_var = tk.StringVar(value=f"{d['hold_s']:g}")
        self.idle_var = tk.StringVar(value=f"{d['idle_s']:g}")
        ttk.Label(tf, text="Lost-person hold (s)").grid(row=0, column=0, padx=4)
        ttk.Entry(tf, textvariable=self.hold_var, width=8).grid(row=0, column=1)
        ttk.Label(tf, text="Empty-room scan timeout (s)").grid(row=0, column=2, padx=4)
        ttk.Entry(tf, textvariable=self.idle_var, width=8).grid(row=0, column=3)
        ttk.Button(tf, text="Save timers", command=lambda: self._call(
            self.core.set_timers, self.hold_var.get(), self.idle_var.get(), ok="Timers saved")) \
            .grid(row=0, column=4, padx=4, pady=3)
        self._route_working = []
        self._load_presets()
        self._load_route()

    def _selected_preset(self):
        sel = self.preset_tree.selection()
        if not sel:
            messagebox.showwarning("Not done", "Select a view in the list", parent=self)
            return None
        return sel[0]

    def _with_preset(self, fn):
        pid = self._selected_preset()
        if pid:
            self._call(fn, pid)
            self._load_presets()

    def _rename_preset(self):
        pid = self._selected_preset()
        if not pid:
            return
        name = simpledialog.askstring("Rename view", "New name:", parent=self)
        if name:
            self._call(self.core.rename_preset, pid, name)
            self._load_presets()
            self._load_route()

    def _load_presets(self):
        self.preset_tree.delete(*self.preset_tree.get_children())
        for p in self.core.settings.presets():
            self.preset_tree.insert("", "end", iid=p["id"], values=(
                p["name"], f"{p['pan']:.2f}", f"{p['tilt']:.2f}",
                "needs revalidation" if p.get("needs_revalidation") else "ok"))
        self._presets_sig = repr(self.core.settings.presets())

    def _load_route(self):
        self._route_working = [dict(s) for s in self.core.settings.data["route"]["stops"]]
        self._render_route()

    def _render_route(self):
        self.route_tree.delete(*self.route_tree.get_children())
        for i, s in enumerate(self._route_working):
            p = self.core.settings.preset(s["preset_id"])
            if p is None:
                continue
            self.route_tree.insert("", "end", iid=str(i), values=(
                i + 1, p["name"], f"{p['pan']:.2f}", f"{p['tilt']:.2f}", f"{s['dwell_s']:g}"))

    def _route_add(self):
        pid = self._selected_preset()
        if not pid:
            return
        try:
            dwell = float(self.dwell_var.get())
        except ValueError:
            dwell = 3.0
        self._route_working.append({"preset_id": pid, "dwell_s": dwell})
        self._render_route()
        self.route_note.config(text="Unsaved route changes")

    def _route_sel(self):
        sel = self.route_tree.selection()
        return int(sel[0]) if sel else None

    def _route_remove(self):
        i = self._route_sel()
        if i is not None:
            self._route_working.pop(i)
            self._render_route()
            self.route_note.config(text="Unsaved route changes")

    def _route_move(self, d):
        i = self._route_sel()
        if i is None:
            return
        j = i + d
        if 0 <= j < len(self._route_working):
            w = self._route_working
            w[i], w[j] = w[j], w[i]
            self._render_route()
            self.route_tree.selection_set(str(j))
            self.route_note.config(text="Unsaved route changes")

    def _route_dwell(self):
        i = self._route_sel()
        if i is None:
            return
        try:
            self._route_working[i]["dwell_s"] = float(self.dwell_var.get())
        except ValueError:
            messagebox.showwarning("Not done", "Enter seconds", parent=self)
            return
        self._render_route()
        self.route_note.config(text="Unsaved route changes")

    def _route_save(self):
        if not self._ok(self.core.set_route, self._route_working):
            self.route_note.config(text="Not saved - the last valid route is still in use")
            return
        self.route_note.config(text="Route saved")
        self._load_route()

    # --------------------------------------------------- diagnostics tab
    def _tab_diagnostics(self, nb) -> None:
        t = self._tab(nb, "Diagnostics")
        self.diag_info = ttk.Label(t, text="", font=("TkFixedFont", 9), justify="left")
        self.diag_info.pack(fill="x", pady=3)
        hf = ttk.LabelFrame(t, text="History")
        hf.pack(fill="both", expand=True, pady=3)
        ff = ttk.Frame(hf)
        ff.pack(fill="x")
        now = time.time()
        self.h_start = tk.StringVar(value=local_str(now - 3600))
        self.h_end = tk.StringVar(value="")          # blank = now
        self.h_sub = tk.StringVar(value="")
        self.h_text = tk.StringVar(value="")
        ttk.Label(ff, text="From").pack(side="left")
        ttk.Entry(ff, textvariable=self.h_start, width=19).pack(side="left")
        ttk.Label(ff, text="to").pack(side="left")
        ttk.Entry(ff, textvariable=self.h_end, width=19).pack(side="left")
        ttk.Combobox(ff, textvariable=self.h_sub, width=12, values=(
            "", "app", "mode", "observation", "follow", "motion", "controller", "camera",
            "doorway",
            "storage", "presets", "settings", "repeatability", "recognition", "clock", "vision")) \
            .pack(side="left", padx=2)
        ttk.Entry(ff, textvariable=self.h_text, width=12).pack(side="left")
        ttk.Button(ff, text="Refresh", command=self._load_history).pack(side="left", padx=2)
        ttk.Button(ff, text="Export diagnostics…", command=self.on_export_diag).pack(side="right")
        cols = ("time", "subsystem", "event", "reason")
        self.hist_tree = ttk.Treeview(hf, columns=cols, show="headings", height=14)
        for c_, w in zip(cols, (150, 90, 130, 420)):
            self.hist_tree.heading(c_, text=c_.capitalize())
            self.hist_tree.column(c_, width=w, anchor="w")
        self.hist_tree.pack(fill="both", expand=True)

    def _hist_filter(self):
        start = parse_local(self.h_start.get())
        end = parse_local(self.h_end.get()) if self.h_end.get().strip() else time.time() + 1
        subs = [self.h_sub.get()] if self.h_sub.get() else None
        return start, end, subs, self.h_text.get() or None

    def _load_history(self):
        try:
            start, end, subs, text = self._hist_filter()
        except ValueError as e:
            messagebox.showwarning("Not done", str(e), parent=self)
            return
        rows = self.core.storage.history(start, end, subs, text, limit=500, newest_first=True)
        self.hist_tree.delete(*self.hist_tree.get_children())
        for r in rows:
            self.hist_tree.insert("", "end", values=(local_str(r["ts"]), r["subsystem"],
                                                     r["event_type"], r["reason"]))

    # ------------------------------------------------------ coverage tab
    def _tab_coverage(self, nb) -> None:
        t = self._tab(nb, "Coverage")
        ff = ttk.Frame(t)
        ff.pack(fill="x", pady=3)
        now = time.time()
        self.c_start = tk.StringVar(value=local_str(now - 3600))
        self.c_end = tk.StringVar(value="")          # blank = now
        ttk.Label(ff, text="From").pack(side="left")
        ttk.Entry(ff, textvariable=self.c_start, width=19).pack(side="left")
        ttk.Label(ff, text="to").pack(side="left")
        ttk.Entry(ff, textvariable=self.c_end, width=19).pack(side="left")
        ttk.Label(ff, text="(blank = now)", foreground=GREY).pack(side="left")
        ttk.Button(ff, text="Show", command=self._show_coverage).pack(side="left", padx=2)
        for label, secs in (("Last hour", 3600), ("Last 24 h", 86400)):
            ttk.Button(ff, text=label, command=lambda s=secs: self._quick_cov(s)).pack(side="left")
        ttk.Button(ff, text="Export CSV…", command=self.on_export_coverage).pack(side="right")
        self.cov_canvas = tk.Canvas(t, height=60, bg="white", highlightthickness=1)
        self.cov_canvas.pack(fill="x", pady=4)
        self.cov_info = ttk.Label(t, text="Choose a range and press Show.", font=("TkFixedFont", 10),
                                  justify="left")
        self.cov_info.pack(fill="x")
        leg = ttk.Frame(t)
        leg.pack(fill="x")
        for text, col in (("Covered", GREEN), ("Paused (known reason)", AMBER), ("Unknown", GREY)):
            tk.Label(leg, text="  ", bg=col).pack(side="left", padx=(8, 2))
            ttk.Label(leg, text=text).pack(side="left")
        cols = ("start", "end", "state", "reason")
        self.cov_tree = ttk.Treeview(t, columns=cols, show="headings", height=10)
        for c_, w in zip(cols, (150, 150, 80, 300)):
            self.cov_tree.heading(c_, text=c_.capitalize())
            self.cov_tree.column(c_, width=w)
        self.cov_tree.pack(fill="both", expand=True, pady=3)

    def _quick_cov(self, secs):
        now = time.time()
        self.c_start.set(local_str(now - secs))
        self.c_end.set("")
        self._show_coverage()

    def _cov_range(self):
        end = parse_local(self.c_end.get()) if self.c_end.get().strip() else time.time()
        return parse_local(self.c_start.get()), end

    def _show_coverage(self):
        try:
            s, e = self._cov_range()
            rep = self.core.coverage_report(s, e)
        except ValueError as ex:
            messagebox.showwarning("Not done", str(ex), parent=self)
            return
        cv = self.cov_canvas
        cv.delete("all")
        W = max(cv.winfo_width(), 200)
        cols = {"covered": GREEN, "paused": AMBER, "unknown": GREY}
        for seg in rep["timeline"]:
            x1 = (seg["start_ts"] - s) / (e - s) * W
            x2 = (seg["end_ts"] - s) / (e - s) * W
            cv.create_rectangle(x1, 10, max(x2, x1 + 1), 50, fill=cols[seg["state"]], width=0)
        tot = rep["totals"]
        head = "No coverage\n" if rep["no_coverage"] else ""
        self.cov_info.config(text=(
            f"{head}Covered {rep['covered_s'] / 60:8.1f} min   ({rep['covered_pct']:.1f} %)\n"
            f"Paused  {rep['paused_s'] / 60:8.1f} min\n"
            f"Unknown {rep['unknown_s'] / 60:8.1f} min\n"
            f"Total   {rep['total_s'] / 60:8.1f} min\n"
            f"ENTER {tot['ENTER']}   EXIT {tot['EXIT']}  (committed events in range)"))
        self.cov_tree.delete(*self.cov_tree.get_children())
        for seg in rep["timeline"]:
            self.cov_tree.insert("", "end", values=(local_str(seg["start_ts"]),
                                                    local_str(seg["end_ts"]), seg["state"],
                                                    seg["reason"]))

    # ---------------------------------------------------- repeatability tab
    def _tab_repeat(self, nb) -> None:
        t = self._tab(nb, "Repeatability test")
        ttk.Label(t, wraplength=560, justify="left", text=(
            "Place a stationary high-contrast marker in view. Home, go to center, then drag a "
            "box around the marker on the live image. Each cycle starts from the left or right "
            "start pose, runs the normal Hall reference and return to center, then measures the "
            "marker shift in pixels (right/down positive). This is camera-view repeatability; it "
            "does not isolate backlash or measure angle directly.")).pack(fill="x")
        rs = self.core.settings.data["repeatability"]
        sf = ttk.LabelFrame(t, text="Start poses (degrees from Hall references)")
        sf.pack(fill="x", pady=3)
        self.rep_vars = {}
        for r, side in enumerate(("left", "right")):
            ttk.Label(sf, text=f"{side.capitalize()} start: pan").grid(row=r, column=0, sticky="e")
            pv = tk.StringVar(value="" if rs[f"{side}_start"]["pan"] is None else str(rs[f"{side}_start"]["pan"]))
            tv = tk.StringVar(value="" if rs[f"{side}_start"]["tilt"] is None else str(rs[f"{side}_start"]["tilt"]))
            ttk.Entry(sf, textvariable=pv, width=8).grid(row=r, column=1)
            ttk.Label(sf, text="tilt").grid(row=r, column=2)
            ttk.Entry(sf, textvariable=tv, width=8).grid(row=r, column=3)
            self.rep_vars[side] = (pv, tv)
        ttk.Button(sf, text="Save start poses", command=self._save_rep_starts) \
            .grid(row=0, column=4, rowspan=2, padx=6)
        of = ttk.Frame(t)
        of.pack(fill="x", pady=3)
        self.rep_cycles = tk.StringVar(value=str(rs.get("cycles_per_side", 5)))
        self.rep_tol = tk.StringVar(value="" if rs.get("tolerance_px") is None else str(rs["tolerance_px"]))
        ttk.Label(of, text="Cycles per side").pack(side="left")
        ttk.Entry(of, textvariable=self.rep_cycles, width=5).pack(side="left")
        ttk.Label(of, text="Pixel tolerance (optional)").pack(side="left", padx=(8, 0))
        ttk.Entry(of, textvariable=self.rep_tol, width=6).pack(side="left")
        bf = ttk.Frame(t)
        bf.pack(fill="x", pady=3)
        ttk.Button(bf, text="Select marker on image", command=self.on_select_marker).pack(side="left")
        ttk.Button(bf, text="Start test", command=self.on_start_rep).pack(side="left", padx=2)
        ttk.Button(bf, text="Stop test", style="Stop.TButton",
                   command=lambda: self._call(self.core.stop_repeatability)).pack(side="left", padx=2)
        ttk.Button(bf, text="Export CSV…", command=self.on_export_rep).pack(side="right")
        self.rep_info = ttk.Label(t, text="", font=("TkFixedFont", 9), justify="left")
        self.rep_info.pack(fill="x")
        cols = ("cycle", "side", "status", "dx", "dy", "mag", "reason")
        self.rep_tree = ttk.Treeview(t, columns=cols, show="headings", height=10)
        for c_, w in zip(cols, (50, 60, 70, 70, 70, 70, 240)):
            self.rep_tree.heading(c_, text=c_)
            self.rep_tree.column(c_, width=w)
        self.rep_tree.pack(fill="both", expand=True)
        self._rep_rendered = None

    def _save_rep_starts(self):
        try:
            left = tuple(float(v.get()) for v in self.rep_vars["left"])
            right = tuple(float(v.get()) for v in self.rep_vars["right"])
        except ValueError:
            messagebox.showwarning("Not done", "Enter numbers for both start poses", parent=self)
            return
        self._call(self.core.set_repeatability_starts, left, right, ok="Start poses saved")

    # ---------------------------------------------------- settings tab
    def _tab_settings(self, nb) -> None:
        t = self._tab(nb, "Camera & settings")
        cf = ttk.LabelFrame(t, text="Camera (changing these requires doorway recalibration)")
        cf.pack(fill="x", pady=3)
        c = self.core.cfg["camera"]
        self.cam_dev = tk.StringVar(value="" if c.get("device") is None else str(c["device"]))
        self.cam_box = ttk.Combobox(cf, textvariable=self.cam_dev, width=48)
        self.cam_box.grid(row=0, column=0, columnspan=4, padx=4, pady=3, sticky="w")
        ttk.Button(cf, text="Find cameras", command=self._find_cameras).grid(row=0, column=4)
        ttk.Button(cf, text="Video file…", command=self._pick_video).grid(row=0, column=5)
        self.cam_w = tk.StringVar(value=str(c["width"]))
        self.cam_h = tk.StringVar(value=str(c["height"]))
        self.cam_rot = tk.StringVar(value=str(c["rotation"]))
        self.cam_mirror = tk.BooleanVar(value=bool(c["mirror"]))
        ttk.Label(cf, text="Width").grid(row=1, column=0, sticky="e")
        ttk.Entry(cf, textvariable=self.cam_w, width=6).grid(row=1, column=1, sticky="w")
        ttk.Label(cf, text="Height").grid(row=1, column=2, sticky="e")
        ttk.Entry(cf, textvariable=self.cam_h, width=6).grid(row=1, column=3, sticky="w")
        ttk.Label(cf, text="Rotation").grid(row=2, column=0, sticky="e")
        ttk.Combobox(cf, textvariable=self.cam_rot, values=("0", "90", "180", "270"), width=5,
                     state="readonly").grid(row=2, column=1, sticky="w")
        ttk.Checkbutton(cf, text="Mirror", variable=self.cam_mirror).grid(row=2, column=2, sticky="w")
        ttk.Button(cf, text="Apply camera settings", command=self._apply_camera) \
            .grid(row=3, column=0, columnspan=2, pady=4, sticky="w")
        self.settings_info = ttk.Label(t, text="", justify="left", wraplength=560,
                                       font=("TkFixedFont", 9))
        self.settings_info.pack(fill="x", pady=4)
        ttk.Label(t, foreground=GREY, wraplength=560, justify="left", text=(
            f"Data folder: {self.core.data_dir}\nCommissioning values (travel limits, homing "
            f"directions, search travel, speeds) live in config.json there. See README.")) \
            .pack(fill="x")

    def _find_cameras(self):
        cams = list_cameras()
        self.cam_box["values"] = [str(d) for d, _ in cams]
        if not cams:
            messagebox.showinfo("Cameras", "No cameras found", parent=self)

    def _pick_video(self):
        p = filedialog.askopenfilename(parent=self, title="Recorded clip",
                                       filetypes=[("Video", "*.mp4 *.avi *.mkv *.mov"), ("All", "*")])
        if p:
            self.cam_dev.set(p)

    def _apply_camera(self):
        if not messagebox.askyesno("Apply camera settings",
                                   "Counting pauses and the doorway calibration will need to be "
                                   "redone if size, rotation, mirror or camera change. Continue?",
                                   parent=self):
            return
        try:
            self._call(self.core.set_camera, self.cam_dev.get(), int(self.cam_w.get()),
                       int(self.cam_h.get()), int(self.cam_rot.get()), self.cam_mirror.get())
        except ValueError:
            messagebox.showwarning("Not done", "Width and height must be whole numbers", parent=self)

    # ------------------------------------------------- recognition tab
    def _tab_recognition(self, nb) -> None:
        t = self._tab(nb, "Recognition (optional)")
        ttk.Label(t, wraplength=560, justify="left", text=(
            "Optional labels for willing, enrolled participants. Counting always comes from the "
            "body track; an unknown, turned-away or ambiguous face gives an anonymous event. "
            "The face-follow target (Monitor tab) is chosen from the labels enrolled here. "
            "Night (infrared) recognition stays off until validated in config.json.")).pack(fill="x")
        self.rec_var = tk.BooleanVar(value=self.core.recognition_enabled)
        ttk.Checkbutton(t, text="Enable recognition labels", variable=self.rec_var,
                        command=self._toggle_rec).pack(anchor="w", pady=4)
        ef = ttk.LabelFrame(t, text="Enroll a participant (select their body box, or with nothing "
                                    "selected the largest face in view is used)")
        ef.pack(fill="x", pady=3)
        self.enroll_label = tk.StringVar()
        ttk.Entry(ef, textvariable=self.enroll_label, width=20).pack(side="left", padx=4)
        ttk.Button(ef, text="Capture 5 samples", command=lambda: self._call(
            self.core.start_enrollment, self.enroll_label.get(), 5)).pack(side="left")
        ttk.Button(ef, text="Approve and save", command=lambda: self._call(
            self.core.approve_enrollment, True)).pack(side="left", padx=2)
        ttk.Button(ef, text="Discard", command=lambda: self._call(
            self.core.approve_enrollment, False)).pack(side="left")
        self.enroll_info = ttk.Label(t, text="")
        self.enroll_info.pack(fill="x")
        self.enroll_strip = tk.Label(t, bg="#202020")
        self.enroll_strip.pack(fill="x", pady=3)
        lf = ttk.LabelFrame(t, text="Enrolled labels")
        lf.pack(fill="x", pady=3)
        self.enrolled_list = tk.Listbox(lf, height=6)
        self.enrolled_list.pack(side="left", fill="x", expand=True, padx=4, pady=4)
        ttk.Button(lf, text="Delete selected", command=self._delete_label).pack(side="left", padx=4)
        self._enroll_photo = None

    def _toggle_rec(self):
        if not self._ok(self.core.set_recognition, self.rec_var.get()):
            self.rec_var.set(self.core.recognition_enabled)

    def _delete_label(self):
        sel = self.enrolled_list.curselection()
        if not sel:
            return
        label = self.enrolled_list.get(sel[0]).split("  (")[0]
        if messagebox.askyesno("Delete", f"Delete all templates for '{label}'?", parent=self):
            self._call(self.core.delete_enrolled, label)

    # ======================================================== preview
    def _refresh_frame(self):
        try:
            self._draw_preview()
        except Exception as e:      # keep the UI alive
            self.canvas_hint.config(text=f"Preview error: {e}")
        self.after(66, self._refresh_frame)

    def _draw_preview(self):
        frame = self.frozen if self.frozen is not None else self.core.latest_frame()
        cw, ch = max(self.canvas.winfo_width(), 50), max(self.canvas.winfo_height(), 50)
        if frame is None:
            self.canvas.itemconfig(self._img_item, image="")
            return
        img = frame.image.copy()
        h, w = img.shape[:2]
        s = self.snap
        ov = {k: v.get() for k, v in self.overlay_vars.items()}
        lw = max(1, int(round(w / 640)))
        if ov["doorway"] and s.get("calibration"):
            cal = s["calibration"]
            A = (int(cal["a"][0] * w), int(cal["a"][1] * h))
            B = (int(cal["b"][0] * w), int(cal["b"][1] * h))
            I = (int(cal["inside"][0] * w), int(cal["inside"][1] * h))
            col = (0, 200, 0) if s.get("counting") else (0, 160, 255)
            cv2.line(img, A, B, col, 2 * lw)
            cv2.circle(img, A, 4 * lw, col, -1)
            cv2.circle(img, B, 4 * lw, col, -1)
            cv2.drawMarker(img, I, col, cv2.MARKER_CROSS, 14 * lw, lw)
            cv2.putText(img, "inside", (I[0] + 6, I[1] - 6), cv2.FONT_HERSHEY_SIMPLEX,
                        0.5 * lw, col, lw)
        if ov["boxes"] and self.frozen is None:
            for tid, box, label in s.get("tracks", []):
                x1, y1, x2, y2 = [int(v) for v in box]
                sel = tid == s.get("selected_track")
                amb = tid in s.get("ambiguous", set())
                col = (255, 200, 0) if sel else ((0, 140, 255) if amb else (60, 220, 60))
                cv2.rectangle(img, (x1, y1), (x2, y2), col, (3 if sel else 2) * lw)
                cv2.circle(img, ((x1 + x2) // 2, y2), 4 * lw, col, -1)
                if ov["labels"]:
                    txt = f"#{tid}" + (f" {label}" if label else "") + (" ?" if amb else "")
                    cv2.putText(img, txt, (x1 + 3, max(14, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX,
                                0.6 * lw, col, 2 * lw)
        if ov.get("faces") and self.frozen is None:
            for (fx, fy, fw, fh), label, score in s.get("faces", []):
                col = (255, 255, 0)
                cv2.rectangle(img, (int(fx), int(fy)), (int(fx + fw), int(fy + fh)), col, 2 * lw)
                if ov["labels"]:
                    txt = label if label else ("unknown" if score is not None else "face")
                    if score is not None:
                        txt += f" {score:.2f}"
                    cv2.putText(img, txt, (int(fx), int(fy + fh + 18 * lw)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6 * lw, col, 2 * lw)
        fo = s.get("follow") or {}
        if fo.get("label") and fo.get("point") and fo.get("seen") and self.frozen is None:
            col = (255, 0, 255)
            px, py = int(fo["point"][0]), int(fo["point"][1])
            bx, by, bw, bh = [int(v) for v in fo["box"]]
            cv2.rectangle(img, (bx, by), (bx + bw, by + bh), col, 3 * lw)
            cv2.line(img, (w // 2, h // 2), (px, py), col, lw)
            cv2.circle(img, (px, py), 5 * lw, col, -1)
            if ov["labels"]:
                cv2.putText(img, f"FOLLOW {fo['label']} ({fo['source']})", (bx, max(16, by - 8)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6 * lw, col, 2 * lw)
        if ov["crosshair"]:
            cx, cy = w // 2, h // 2
            cv2.line(img, (cx - 25 * lw, cy), (cx + 25 * lw, cy), (0, 0, 255), lw)
            cv2.line(img, (cx, cy - 25 * lw), (cx, cy + 25 * lw), (0, 0, 255), lw)
        for i, p in enumerate(self.click_points):
            cv2.circle(img, (int(p[0]), int(p[1])), 6 * lw, (255, 0, 255), -1)
            cv2.putText(img, ("A", "B", "inside")[i] if self.click_mode == "doorway" else "",
                        (int(p[0]) + 8, int(p[1]) - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.7 * lw,
                        (255, 0, 255), 2 * lw)
        if self.click_mode == "doorway" and len(self.click_points) >= 2:
            a, b = self.click_points[0], self.click_points[1]
            cv2.line(img, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), (255, 0, 255), 2 * lw)
        if self.marker_roi is not None:
            x1, y1, x2, y2 = [int(v) for v in self.marker_roi]
            cv2.rectangle(img, (x1, y1), (x2, y2), (255, 0, 255), 2 * lw)
        if s.get("camera", {}).get("stale") and self.frozen is None:
            cv2.putText(img, "STALE IMAGE", (20, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.5 * lw,
                        (0, 0, 255), 3 * lw)

        scale = min(cw / w, ch / h)
        dw, dh = max(1, int(w * scale)), max(1, int(h * scale))
        ox, oy = (cw - dw) // 2, (ch - dh) // 2
        disp = cv2.resize(img, (dw, dh), interpolation=cv2.INTER_AREA)
        self._photo = to_photo(disp)
        self._disp = (scale, ox, oy)
        self.canvas.coords(self._img_item, ox, oy)
        self.canvas.itemconfig(self._img_item, image=self._photo)

        head = s.get("head")
        if head is not None:
            self._head_photo = to_photo(head)
            self.head_label.config(image=self._head_photo, text="")
        else:
            self._head_photo = None
            txt = s.get("head_status") if s.get("selected_track") is not None else \
                "Click a person's box to select"
            self.head_label.config(image="", text=txt or "")

    def _to_image(self, ex, ey):
        scale, ox, oy = self._disp
        return (ex - ox) / scale, (ey - oy) / scale

    def _on_canvas_press(self, e):
        x, y = self._to_image(e.x, e.y)
        if self.click_mode == "doorway":
            if len(self.click_points) < 3:
                self.click_points.append((x, y))
            self._update_hint()
            return
        if self.click_mode == "marker":
            self._drag_start = (x, y)
            self.marker_roi = (x, y, x, y)
            return
        hits = [tid for tid, box, _ in self.snap.get("tracks", [])
                if box[0] <= x <= box[2] and box[1] <= y <= box[3]]
        if hits:
            self._call(self.core.select_track, hits[0])

    def _on_canvas_drag(self, e):
        if self.click_mode == "marker" and self._drag_start:
            x, y = self._to_image(e.x, e.y)
            self.marker_roi = (*self._drag_start, x, y)

    def _on_canvas_release(self, e):
        if self.click_mode == "marker" and self._drag_start:
            x, y = self._to_image(e.x, e.y)
            self.marker_roi = (*self._drag_start, x, y)
            self._drag_start = None
            self.click_mode = None
            self._update_hint("Marker selected. Press Start test.")

    def _update_hint(self, text=None):
        if text is not None:
            self.canvas_hint.config(text=text)
            return
        if self.click_mode == "doorway":
            n = len(self.click_points)
            msg = ["Click endpoint A of the walkable doorway line",
                   "Click endpoint B", "Click a point clearly INSIDE the room",
                   "Press 'Save doorway view' (or Cancel marking)"][n]
            self.canvas_hint.config(text=msg)
        else:
            self.canvas_hint.config(text="")

    def _cancel_click_mode(self):
        self.click_mode = None
        self.click_points = []
        self.frozen = None
        self._update_hint()

    def on_mark_doorway(self):
        f = self.core.latest_frame()
        if f is None:
            messagebox.showwarning("Not done", "No camera image yet", parent=self)
            return
        self.frozen = f
        self.click_points = []
        self.click_mode = "doorway"
        self._update_hint()

    def on_save_doorway(self):
        if self.click_mode != "doorway" or len(self.click_points) < 3:
            messagebox.showwarning("Not done", "Mark A, B and the inside point first", parent=self)
            return
        a, b, i = self.click_points
        if self._ok(self.core.save_doorway_view, self.frozen, a, b, i):
            messagebox.showinfo("Saved", "Doorway view saved. Counting can start once monitoring "
                                         "is running at this view.", parent=self)
            self._cancel_click_mode()
        else:
            self.click_points = []
            self._update_hint()

    def on_select_marker(self):
        self.click_mode = "marker"
        self.marker_roi = None
        self._update_hint("Drag a box around the marker on the live image")

    def on_start_rep(self):
        if self.marker_roi is None:
            messagebox.showwarning("Not done", "Select the marker first", parent=self)
            return
        self._call(self.core.start_repeatability, self.marker_roi, self.rep_cycles.get(),
                   self.rep_tol.get().strip() or None)

    # ======================================================== manual input
    def _jog_ready(self) -> bool:
        return not self.snap.get("jog_blockers", ["…"])

    def _press(self, source: str, key: str):
        if source in self._held or source in self._ignore_until_release:
            return
        axis, direction = ARROWS[key]
        self._held[source] = (axis, direction)
        if not self._jog_ready():
            return
        if self.jog_mode.get() == "step":
            try:
                self.core.manual_step(axis, direction, float(self.step_var.get()))
            except UserError as e:
                self.manual_state.config(text=str(e))
        else:
            if len(self._held) > 1:
                return      # one direction at a time
            try:
                self.core.manual_hold_press(axis, direction, float(self.speed_var.get()))
                self._beat()
            except UserError as e:
                self.manual_state.config(text=str(e))

    def _release(self, source: str):
        self._ignore_until_release.discard(source)
        if self._held.pop(source, None) is not None and self.jog_mode.get() == "hold":
            self.core.manual_hold_release()
            self._cancel_beat()

    def _beat(self):
        if self._held and self.jog_mode.get() == "hold":
            self.core.manual_hold_beat()
            self._beat_job = self.after(100, self._beat)
        else:
            self._beat_job = None

    def _cancel_beat(self):
        if self._beat_job is not None:
            self.after_cancel(self._beat_job)
            self._beat_job = None

    def _release_all(self, why: str = ""):
        if self._held:
            self._ignore_until_release.update(k for k in self._held if k.startswith("key:"))
        self._held.clear()
        self._cancel_beat()
        self.core.manual_hold_release()

    def _on_key_press(self, key):
        src = f"key:{key}"
        pend = self._pending_release.pop(src, None)
        if pend is not None:          # X11 auto-repeat: release+press pair -> ignore
            self.after_cancel(pend)
            return "break"
        self._press(src, key)        # Windows auto-repeat: already held -> ignored in _press
        return "break"

    def _on_key_release(self, key):
        src = f"key:{key}"
        self._pending_release[src] = self.after(40, lambda: self._key_really_released(src))
        return "break"

    def _key_really_released(self, src):
        self._pending_release.pop(src, None)
        self._release(src)

    def _on_pointer_press(self, key):
        self._press(f"btn:{key}", key)

    def _on_pointer_release(self, key):
        self._release(f"btn:{key}")

    def _on_window_focus_out(self, e):
        self.after(10, self._check_app_focus)

    def _check_app_focus(self):
        try:
            if self.focus_get() is None:
                self._release_all("window lost focus")
        except KeyError:
            self._release_all("window lost focus")

    def on_stop(self):
        # held keys/buttons must be released before they can move the camera again
        self._release_all("stop")
        self._call(self.core.stop)

    def on_take_manual(self):
        self._release_all("takeover")
        self._call(self.core.take_manual)
        self.manual_panel.focus_set()

    def on_resume(self):
        self._release_all("resume")
        self._call(self.core.resume_automatic)

    # ======================================================== exports
    def _ask_save(self, title, default):
        return filedialog.asksaveasfilename(parent=self, title=title, defaultextension=".csv",
                                            initialfile=default, filetypes=[("CSV", "*.csv")])

    def on_export_events(self):
        p = self._ask_save("Export ENTER/EXIT events", "doorway_events.csv")
        if p:
            n = self._call(self.core.export_events, p)
            if n is not None:
                messagebox.showinfo("Exported", f"{n} committed events written to\n{p}", parent=self)

    def on_export_diag(self):
        try:
            start, end, subs, text = self._hist_filter()
        except ValueError as e:
            messagebox.showwarning("Not done", str(e), parent=self)
            return
        p = self._ask_save("Export diagnostics history", "diagnostics_history.csv")
        if p:
            n = self._call(self.core.export_diagnostics, p, start, end, subs, text)
            if n is not None:
                messagebox.showinfo("Exported", f"{n} history rows written", parent=self)

    def on_export_coverage(self):
        try:
            s, e = self._cov_range()
        except ValueError as ex:
            messagebox.showwarning("Not done", str(ex), parent=self)
            return
        p = self._ask_save("Export coverage", "doorway_coverage.csv")
        if p:
            self._call(self.core.export_coverage, p, s, e, ok="Coverage exported")

    def on_export_rep(self):
        p = self._ask_save("Export repeatability run", "repeatability.csv")
        if p:
            self._call(self.core.export_repeatability, p, ok="Repeatability results exported")

    # ======================================================== status refresh
    def _refresh_status(self):
        try:
            self.snap = self.core.snapshot()
            self._render_status()
        except Exception as e:
            self.canvas_hint.config(text=f"Status error: {type(e).__name__}: {e}")
        self.after(250, self._refresh_status)

    def _render_status(self):
        s = self.snap
        cam, m = s["camera"], s["motion"]
        # --- status bar
        if cam["stale"]:
            self._set_status("camera", f"STALE ({cam['error'] or 'no frames'})", RED)
        else:
            self._set_status("camera", f"OK {cam['fps']:.0f} fps, age {cam['age']:.2f} s", GREEN)
        if m["fault"]:
            self._set_status("controller", "FAULT", RED)
        elif m["connected"]:
            self._set_status("controller", f"Connected {m['port']}", GREEN)
        elif m["connecting"]:
            self._set_status("controller", "Connecting…", AMBER)
        else:
            self._set_status("controller", "Not connected", GREY)
        refs = m["referenced"]
        if all(refs.values()) and m["connected"] and not m["fault"]:
            self._set_status("reference", "Both axes referenced", GREEN)
        else:
            self._set_status("reference", "Position UNKNOWN", RED if m["fault"] else AMBER)
        if s["clock"]:
            self._set_status("clock", "Clock needs attention", RED)
        else:
            self._set_status("clock", "OK" + (" (NTP)" if s["ntp"] else ""), GREEN)
        if s["storage_fault"] or s["history_fault"]:
            self._set_status("storage", "WRITE FAILED", RED)
        else:
            self._set_status("storage", "OK", GREEN)
        mode_col = {MONITORING: GREEN, MANUAL: "#1565c0", REPEAT: "#6a1b9a"}.get(s["mode"], GREY)
        if s["mode"] == "Recovery":
            mode_col = RED
        self._set_status("mode", s["mode"], mode_col)
        if s["mode"] == MONITORING:
            ob = s["obs_state"]
            if s["timer"]:
                ob += f" ({s['timer'][0]} {s['timer'][1]:.0f} s)"
            self._set_status("obs", ob, AMBER if "Fault" in s["obs_state"] else GREEN)
        else:
            self._set_status("obs", "Off", GREY)
        self._set_status("counting", "COUNTING" if s["counting"] else f"Paused: {s['counting_reason']}",
                         GREEN if s["counting"] else AMBER)

        # --- manual panel
        ref = m["referenced"]
        lf = m["limit_flag"]
        self.pose_label.config(text=(
            f"Pan  est. {fmt_deg(m['pos']['pan'])} {'ref' if ref['pan'] else 'UNREF'}"
            f"{'  LIMIT ' + lf['pan'] if lf['pan'] else ''}\n"
            f"Tilt est. {fmt_deg(m['pos']['tilt'])} {'ref' if ref['tilt'] else 'UNREF'}"
            f"{'  LIMIT ' + lf['tilt'] if lf['tilt'] else ''}"))
        sd = self.core.cfg["jog"].get("measured_stop_deg", {})
        v = sd.get(self.speed_var.get()) or sd.get(str(float(self.speed_var.get() or 0)))
        self.stopdist_label.config(text=f"Measured stop distance at this speed: "
                                        f"{v if v is not None else 'not yet measured'}"
                                        f"{'°' if v is not None else ''}")
        if m["stopping"]:
            st = "Stopping…"
        elif s["jog_blockers"]:
            st = "Jog disabled: " + "; ".join(dict.fromkeys(s["jog_blockers"]))
        else:
            st = "Manual: jog ready" + (f" — last stop {m['last_stop']}" if m["last_stop"] else "")
        self.manual_state.config(text=st)
        ready = not s["jog_blockers"]
        for key, b in self.arrow_buttons.items():
            axis, d = ARROWS[key]
            blocked = (lf[axis] == "max" and d > 0) or (lf[axis] == "min" and d < 0)
            want = "normal" if ready and not blocked else "disabled"
            if b.cget("state") != want:
                b.config(state=want)

        # --- position tab
        hall_age = None if m["hall_mono"] is None else s["now"] - m["hall_mono"]

        def hall_txt(a):
            if not m["connected"]:
                return "unknown (stale)"
            v = m["hall"][a]
            return "unknown" if v is None else ("ACTIVE" if v else "clear")
        self.axis_info.config(text=(
            f"Pan : reference {m['ref_status']['pan']:<16} Hall {hall_txt('pan'):<14} "
            f"est. {fmt_deg(m['pos']['pan'])}\n"
            f"Tilt: reference {m['ref_status']['tilt']:<16} Hall {hall_txt('tilt'):<14} "
            f"est. {fmt_deg(m['pos']['tilt'])}\n"
            f"Hall sample age {fmt_age(hall_age)}; activity {m['activity']}. Angles are estimates; "
            f"Hall switches only mark the reference."))
        bl = list(dict.fromkeys(m["blockers"]))
        self.blockers_label.config(text=("Motion disabled: " + "; ".join(bl)) if bl else "")
        cal = s["calibration"]
        if cal:
            vc = s["view_check"]
            self.cal_info.config(text=(
                f"Calibration {cal['calibration_id']} — {cal['width']}x{cal['height']}, rot "
                f"{cal['rotation']}, mirror {cal['mirror']}, pose pan {cal['pose_pan']:.2f}° "
                f"tilt {cal['pose_tilt']:.2f}°\n"
                f"{'Problem: ' + s['calibration_problem'] if s['calibration_problem'] else 'Matches camera settings.'}"
                f"  View verified now: {'yes' if s['view_verified'] else 'no'}"
                + (f"\nAutomatic view check: {vc['reason']}" if vc else "")))
        else:
            self.cal_info.config(text="No doorway calibration yet. Hold the camera stationary at the "
                                      "doorway view, then Mark doorway.")
        self.clock_info.config(text=s["clock"] or "System clock OK")

        # --- monitor tab
        ms = s["monitor_start_ts"]
        self.monitor_info.config(text=(
            f"Mode: {s['mode']}    Room observation: {s['obs_state'] if s['mode'] == MONITORING else 'off'}\n"
            f"Doorway counting: {'ACTIVE (session ' + s['session_id'] + ')' if s['counting'] else 'paused — ' + s['counting_reason']}\n"
            f"Timer: {(s['timer'][0] + ' ' + format(s['timer'][1], '.0f') + ' s remaining') if s['timer'] else '—'}"
            f"    Sweep stop: {s['sweep_stop'] or '—'} {s['sweep_note']}\n"
            f"People visible (confirmed): {s['presence']}\n"
            f"Monitoring started: {local_str(ms) if ms else '—'}\n"
            f"Totals since start: ENTER {s['totals']['ENTER']}   EXIT {s['totals']['EXIT']}"
            + (f"\nPending event writes: {s['pending_events']}" if s['pending_events'] else "")))
        fo = s.get("follow") or {}
        if not fo.get("label"):
            ftxt = "Follow: off — pick an enrolled person and press Follow"
        else:
            if fo["active"]:
                err = fo["error"]
                state = "CENTRED" if fo["centered"] else ("correcting" if fo["moving"] else "tracking")
                ftxt = (f"Follow: {fo['label']} — {state} via {fo['source']}"
                        + (f", offset pan {err[0]:+.1f}° tilt {err[1]:+.1f}°" if err else ""))
            elif s["mode"] != MONITORING:
                ftxt = f"Follow: {fo['label']} — waiting (starts when monitoring runs)"
            elif fo["age"] is not None:
                ftxt = f"Follow: {fo['label']} — not in view (last seen {fo['age']:.0f} s ago)"
            else:
                ftxt = f"Follow: {fo['label']} — not seen yet"
            try:
                editing = self.focus_get() is self.follow_combo
            except (KeyError, tk.TclError):     # focus is inside the combobox drop-down
                editing = True
            if self.follow_var.get() != fo["label"] and not editing:
                self.follow_var.set(fo["label"])
        self.follow_info.config(text=ftxt)
        occ = s["occupancy"]
        if occ:
            self.occ_info.config(text=(f"Estimate: {occ['estimate']}" if occ["valid"]
                                       else f"Not shown: {occ['invalid_reason']}"))
        else:
            self.occ_info.config(text="No starting count set")
        sig = repr([(e["event_id"]) for e in s["recent_events"]])
        if getattr(self, "_events_sig", None) != sig:
            self._events_sig = sig
            self.events_tree.delete(*self.events_tree.get_children())
            self.latest_events.delete(0, "end")
            for e in s["recent_events"]:
                ts = e.get("ts")
                t_local = local_str(ts) if ts else e.get("timestamp_utc", "")
                self.events_tree.insert("", "end", values=(t_local, e["direction"], e["track_id"],
                                                           e.get("optional_label") or "anonymous"))
                self.latest_events.insert("end", f"{t_local}  {e['direction']:<5} #{e['track_id']} "
                                                 f"{e.get('optional_label') or ''}")
        if repr(self.core.settings.presets()) != getattr(self, "_presets_sig", None):
            self._load_presets()

        # --- diagnostics
        lr = m["last_reply_mono"]
        tmr = s["timer"]
        self.diag_info.config(text=(
            f"Camera: {'open' if cam['opened'] else 'closed'}  device {cam['device']!r}  "
            f"size {cam['size']}  frame age {fmt_age(cam['age'])}  capture {cam['fps']:.1f} fps  "
            f"processed {s['vision_fps']:.1f} fps\n"
            f"Detector: {s['detector']}   IR mode: {s['infrared']}\n"
            f"SKR: {'connected ' + str(m['port']) if m['connected'] else 'not connected'}  "
            f"firmware {m['firmware'] or '—'}  last response {fmt_age(None if lr is None else s['now'] - lr) if m['connected'] else 'stale'}\n"
            f"Hall pan {hall_txt('pan')}  tilt {hall_txt('tilt')}  sample age "
            f"{fmt_age(hall_age) if m['connected'] else 'stale'}\n"
            f"Reference pan {m['ref_status']['pan']}  tilt {m['ref_status']['tilt']}   "
            f"est. pan {fmt_deg(m['pos']['pan'])} tilt {fmt_deg(m['pos']['tilt'])}\n"
            f"Mode {s['mode']}  owner {m['owner']}  activity {m['activity']}  fault {m['fault'] or '—'}\n"
            f"Active timer: {(tmr[0] + ' ' + format(tmr[1], '.1f') + ' s') if tmr else '—'}\n"
            + (f"HISTORY WRITE FAILED: {s['history_fault']}\n" if s['history_fault'] else "")
            + (f"Storage: {s['storage_fault']}\n" if s['storage_fault'] else "")
            + "".join(f"Note: {p}\n" for p in s["face_problems"])))

        # --- repeatability
        rep = s["rep"]
        last = s["rep_last"]
        samples = rep["samples"] if rep else (last["samples"] if last else [])
        sig = (len(samples), rep["phase"] if rep else None, id(last))
        if sig != self._rep_rendered:
            self._rep_rendered = sig
            self.rep_tree.delete(*self.rep_tree.get_children())
            for x in samples:
                self.rep_tree.insert("", "end", values=(
                    x.cycle, x.side, x.status, "" if x.dx is None else f"{x.dx:+.2f}",
                    "" if x.dy is None else f"{x.dy:+.2f}",
                    "" if x.magnitude is None else f"{x.magnitude:.2f}", x.reason))
        if rep:
            self.rep_info.config(text=f"Running: cycle {rep['cycle'] + 1} of {rep['total']} "
                                      f"({rep['phase']})")
        elif last:
            sm = last["summary"]
            lines = [f"Verdict: {sm['verdict']}   counts {sm['counts']}"]
            for side, d in sm["sides"].items():
                if d["n"]:
                    lines.append(f"{side:5}: n={d['n']} mean dx {d['mean_dx']:+.2f} px  mean dy "
                                 f"{d['mean_dy']:+.2f} px  max |d| {d['max_magnitude']:.2f} px")
                else:
                    lines.append(f"{side:5}: no valid samples")
            self.rep_info.config(text="\n".join(lines))

        # --- settings / recognition
        probs = s["config_problems"]
        self.settings_info.config(text=(
            ("Commissioning incomplete (motion disabled):\n  - " + "\n  - ".join(probs) + "\n")
            if probs else "Commissioning values present.\n")
            + ("homing_commissioned is false: automatic cold-start homing is off.\n"
               if not self.core.cfg.get("homing_commissioned") else "")
            + "".join(f"{time.strftime('%H:%M:%S', time.localtime(t))}  {txt}\n"
                      for t, txt in s["notices"]))
        en = s["enroll"]
        if en:
            self.enroll_info.config(text=f"Enrolling '{en['label']}': {en['state']} "
                                         f"{en['n']}/{en['target']} {en['reason']}")
            if en["crops"]:
                strip = np.hstack(en["crops"])
                self._enroll_photo = to_photo(strip)
                self.enroll_strip.config(image=self._enroll_photo)
        else:
            self.enroll_info.config(text="")
            self.enroll_strip.config(image="")
        counts = self.core.storage.template_counts() if self.nb.index("current") == 7 else None
        if counts is not None:
            items = [f"{k}  ({v} samples)" for k, v in counts.items()]
            if list(self.enrolled_list.get(0, "end")) != items:
                self.enrolled_list.delete(0, "end")
                for it in items:
                    self.enrolled_list.insert("end", it)

        # notices pop into the hint line briefly
        if s["notices"] and self.click_mode is None:
            t, txt = s["notices"][0]
            if time.time() - t < 8:
                self.canvas_hint.config(text=txt)
            elif self.canvas_hint.cget("text") == txt:
                self.canvas_hint.config(text="")

    # ======================================================== close
    def on_close(self):
        if not messagebox.askokcancel("Quit", "Stop the application? Counting pauses and both "
                                              "USB devices are released.", parent=self):
            return
        self._release_all("closing")
        try:
            self.core.shutdown()
        finally:
            self.destroy()


def run(core: AppCore) -> None:
    TurretGUI(core).mainloop()
