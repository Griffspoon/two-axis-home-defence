#!/usr/bin/env python3
"""Bench motor console for the SKR Mini E3 V3 (Marlin): manual motor control.

Use this during commissioning, before the main application has travel limits
and homing values: check jog directions, watch the Hall inputs while you move
each axis past its magnet, measure the tether-safe travel and the stopping
distance at each jog speed.

    python motor_console.py                 # window
    python motor_console.py --cli           # text console (works over SSH on the Pi)
    python motor_console.py --port SIM      # try it with the built-in simulator

SAFETY: this tool does not know where the head is. It does not enforce the
application's travel limits; it only caps the size of each move
(--max-move, default 45). Watch the cable winding and keep a hand near the
motor power switch. Move with low speeds first.
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from turret.marlin import LinkError, connect, list_ports, parse_m114, parse_m119  # noqa: E402


class Bench:
    """Thread-safe wrapper around the Marlin link for bench moves."""

    def __init__(self, pan_letter="X", tilt_letter="Y", max_move=45.0, log=print):
        self.letters = {"pan": pan_letter.upper(), "tilt": tilt_letter.upper()}
        self.max_move = max_move
        self.log = log
        self.link = None
        self.busy = threading.Lock()
        self.move_lock = threading.Lock()
        self._hold = None
        self._hold_thread = None

    @property
    def connected(self):
        return self.link is not None and self.link.alive

    def connect(self, port, baud=115200):
        self.disconnect()
        self.link = connect(port, baud, 6.0, on_unsolicited=lambda l: self.log(f"<< {l}"),
                            on_reset=lambda l: self.log("!! controller reset - position unknown"),
                            on_lost=lambda r: self.log(f"!! connection lost: {r}"))
        self.log(f"Connected: {self.link.firmware}")
        self.send("M84 S0")       # keep steppers energised while idle (no drift)
        self.send("M211 S0")      # host decides limits; Marlin soft endstops off
        self.send("G90")

    def disconnect(self):
        self.release()
        if self.link is not None:
            self.link.close()
            self.link = None

    def send(self, line, timeout=3.0):
        if not self.connected:
            raise LinkError("not connected")
        with self.busy:
            self.log(f">> {line}")
            lines = self.link.send(line, timeout)
        for l in lines:
            self.log(f"<< {l}")
        return lines

    def move(self, axis, delta, speed):
        if abs(delta) > self.max_move:
            raise ValueError(f"move of {delta}° exceeds the {self.max_move}° per-move cap")
        if speed <= 0:
            raise ValueError("speed must be positive")
        L = self.letters[axis]
        with self.move_lock:          # one bounded move at a time
            self.send("G91")
            try:
                self.send(f"G1 {L}{delta:.4f} F{speed * 60:.1f}")
            finally:
                self.send("G90")
            self.send("M400", timeout=abs(delta) / speed * 2 + 5)

    def hall(self):
        st = parse_m119(self.send("M119"))
        return st

    def position(self):
        return parse_m114(self.send("M114"))

    def stop(self):
        self.release()
        if self.connected:
            self.log(">> M410 (quick stop)")
            try:
                self.link.write_now("M410")
            except LinkError as e:
                self.log(f"!! {e}")

    # -------- hold to move: short bounded segments while the input is held
    def hold(self, axis, direction, speed, segment_s=0.2):
        self._hold = {"axis": axis, "dir": direction, "speed": speed, "beat": time.monotonic(),
                      "seg": segment_s}
        if self._hold_thread is None or not self._hold_thread.is_alive():
            self._hold_thread = threading.Thread(target=self._hold_loop, daemon=True)
            self._hold_thread.start()

    def beat(self):
        if self._hold:
            self._hold["beat"] = time.monotonic()

    def release(self):
        self._hold = None

    def _hold_loop(self):
        while self._hold is not None:
            h = self._hold
            if time.monotonic() - h["beat"] > 0.3:
                self._hold = None
                break
            try:
                self.move(h["axis"], h["dir"] * h["speed"] * h["seg"], h["speed"])
            except Exception as e:
                self.log(f"!! {e}")
                self._hold = None


# --------------------------------------------------------------------- GUI
def run_gui(args):
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title("Turret bench motor console")
    root.geometry("860x640")
    logbox = tk.Text(root, height=14, font=("TkFixedFont", 9))

    def log(msg):
        def put():
            logbox.insert("end", msg + "\n")
            logbox.see("end")
            if int(logbox.index("end").split(".")[0]) > 2000:
                logbox.delete("1.0", "500.0")
        root.after(0, put)

    b = Bench(args.pan_letter, args.tilt_letter, args.max_move, log)

    top = ttk.Frame(root, padding=6)
    top.pack(fill="x")
    port = tk.StringVar(value=args.port or "")
    box = ttk.Combobox(top, textvariable=port, width=50,
                       values=[f"{p}  ({d})" for p, d in list_ports()])
    box.pack(side="left")
    status = ttk.Label(top, text="not connected", foreground="#c62828")
    status.pack(side="right")

    def bg(fn, *a):
        def run():
            try:
                fn(*a)
            except Exception as e:
                log(f"!! {e}")
        threading.Thread(target=run, daemon=True).start()

    def do_connect():
        p = port.get().split(" ")[0]
        if not p:
            messagebox.showwarning("Port", "Choose a port (SIM = simulator)")
            return
        bg(b.connect, p)

    ttk.Button(top, text="Connect", command=do_connect).pack(side="left", padx=4)
    ttk.Button(top, text="Disconnect", command=lambda: bg(b.disconnect)).pack(side="left")

    ctl = ttk.LabelFrame(root, text="Jog  (click the pad, then arrow keys work; Esc = stop)",
                         padding=6)
    ctl.pack(fill="x", padx=6)
    step = tk.StringVar(value="1")
    speed = tk.StringVar(value="5")
    mode = tk.StringVar(value="step")
    ttk.Label(ctl, text="Step °").grid(row=0, column=0)
    ttk.Combobox(ctl, textvariable=step, values=("0.2", "1", "5", "10", "45"), width=6) \
        .grid(row=0, column=1)
    ttk.Label(ctl, text="Speed °/s").grid(row=0, column=2)
    ttk.Combobox(ctl, textvariable=speed, values=("2", "5", "10", "15", "30"), width=6) \
        .grid(row=0, column=3)
    ttk.Radiobutton(ctl, text="Step", value="step", variable=mode).grid(row=0, column=4)
    ttk.Radiobutton(ctl, text="Hold to move", value="hold", variable=mode).grid(row=0, column=5)

    pad = tk.Frame(ctl, takefocus=1, highlightthickness=2, highlightcolor="#1565c0", padx=6, pady=6)
    pad.grid(row=1, column=0, columnspan=6, pady=6)
    pad.bind("<Button-1>", lambda e: pad.focus_set())
    arrows = {"Left": ("pan", -1, 1, 0, "◀ Pan −"), "Right": ("pan", 1, 1, 2, "Pan + ▶"),
              "Up": ("tilt", 1, 0, 1, "▲ Tilt +"), "Down": ("tilt", -1, 2, 1, "▼ Tilt −")}
    held = set()
    beat_job = [None]

    def press(key):
        if key in held or not b.connected:
            return
        held.add(key)
        axis, d = arrows[key][0], arrows[key][1]
        try:
            v = float(speed.get())
            if mode.get() == "step":
                bg(b.move, axis, d * float(step.get()), v)
            else:
                b.hold(axis, d, v)
                beat()
        except ValueError as e:
            log(f"!! {e}")

    def beat():
        if held and mode.get() == "hold":
            b.beat()
            beat_job[0] = root.after(100, beat)

    def release(key):
        held.discard(key)
        if not held:
            b.release()

    pending = {}

    def kpress(key):
        if key in pending:
            root.after_cancel(pending.pop(key))
            return "break"
        press(key)
        return "break"

    def krelease(key):
        pending[key] = root.after(40, lambda: (pending.pop(key, None), release(key)))
        return "break"

    for key, (axis, d, r, c, label) in arrows.items():
        btn = tk.Button(pad, text=label, width=9)
        btn.grid(row=r, column=c, padx=3, pady=3)
        btn.bind("<ButtonPress-1>", lambda e, k=key: press(k))
        btn.bind("<ButtonRelease-1>", lambda e, k=key: release(k))
        pad.bind(f"<KeyPress-{key}>", lambda e, k=key: kpress(k))
        pad.bind(f"<KeyRelease-{key}>", lambda e, k=key: krelease(k))
    pad.bind("<FocusOut>", lambda e: (held.clear(), b.release()))

    def stop():
        held.clear()
        bg(b.stop)
    tk.Button(pad, text="STOP", bg="#c62828", fg="white", width=9, command=stop) \
        .grid(row=1, column=1, padx=3, pady=3)
    root.bind_all("<Escape>", lambda e: stop())

    tools = ttk.LabelFrame(root, text="Controller", padding=6)
    tools.pack(fill="x", padx=6)
    hall_lbl = ttk.Label(tools, text="Hall: —", font=("TkFixedFont", 10))
    pos_lbl = ttk.Label(tools, text="Position: —", font=("TkFixedFont", 10))
    watch = tk.BooleanVar(value=False)
    last_hall = {}

    def read_hall():
        st = b.hall()
        txt = "  ".join(f"{k}: {v}" for k, v in st.items())
        root.after(0, lambda: hall_lbl.config(text=f"Hall: {txt}"))
        changed = {k: v for k, v in st.items() if last_hall.get(k) not in (None, v)}
        if changed:
            log(f"** Hall change: {changed}")
        last_hall.update(st)

    def read_pos():
        p = b.position()
        root.after(0, lambda: pos_lbl.config(text=f"Position (Marlin units): {p}"))

    def watcher():
        while True:
            time.sleep(0.3)
            if watch.get() and b.connected and not b.busy.locked():
                try:
                    read_hall()
                except Exception as e:
                    log(f"!! {e}")

    threading.Thread(target=watcher, daemon=True).start()
    for i, (text, fn) in enumerate((("Motors ON (M17)", lambda: b.send("M17")),
                                    ("Motors OFF (M84)", lambda: b.send("M84")),
                                    ("Read Hall (M119)", read_hall),
                                    ("Read position (M114)", read_pos),
                                    ("Set zero here (G92 X0 Y0)", lambda: b.send(
                                        f"G92 {b.letters['pan']}0 {b.letters['tilt']}0")))):
        ttk.Button(tools, text=text, command=lambda f=fn: bg(f)).grid(row=0, column=i, padx=2)
    ttk.Checkbutton(tools, text="Watch Hall inputs", variable=watch).grid(row=1, column=0, sticky="w")
    hall_lbl.grid(row=1, column=1, columnspan=4, sticky="w")
    pos_lbl.grid(row=2, column=0, columnspan=5, sticky="w")

    raw = ttk.Frame(root, padding=6)
    raw.pack(fill="x")
    gcode = tk.StringVar()
    ttk.Label(raw, text="G-code:").pack(side="left")
    ent = ttk.Entry(raw, textvariable=gcode, width=40)
    ent.pack(side="left", padx=4)
    ent.bind("<Return>", lambda e: (bg(b.send, gcode.get(), 30.0), gcode.set("")))
    ttk.Button(raw, text="Send", command=lambda: (bg(b.send, gcode.get(), 30.0), gcode.set(""))) \
        .pack(side="left")
    ttk.Label(root, foreground="#b26a00", padding=(6, 0), text=(
        f"No travel limits are enforced here (per-move cap {args.max_move}°). Watch the cable. "
        f"Pan = {b.letters['pan']}, tilt = {b.letters['tilt']}.")).pack(fill="x")
    logbox.pack(fill="both", expand=True, padx=6, pady=6)

    def refresh():
        status.config(text="connected" if b.connected else "not connected",
                      foreground="#2e7d32" if b.connected else "#c62828")
        root.after(500, refresh)
    refresh()

    def close():
        b.disconnect()
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", close)
    if args.port:
        do_connect()
    root.mainloop()


# --------------------------------------------------------------------- CLI
HELP = """Commands (angles in Marlin units - degrees if steps/mm is set to steps/degree):
  p <deg> [speed]     move pan by <deg> (e.g. p 5, p -1 3)
  t <deg> [speed]     move tilt by <deg>
  speed <deg/s>       default speed for moves
  hall                read Hall inputs (M119)
  watch <seconds>     print Hall inputs every 0.3 s for a while
  pos                 read position (M114)
  zero                set the current position as 0,0 (G92)
  on / off            motors on (M17) / off (M84)
  stop                quick stop (M410)
  g <gcode>           send raw G-code, e.g.  g M503
  ports               list serial ports
  help | quit
"""


def run_cli(args):
    def log(msg):
        if args.verbose or not msg.startswith((">>", "<<")):
            print(msg)
    b = Bench(args.pan_letter, args.tilt_letter, args.max_move, log)
    port = args.port
    if not port:
        for p, d in list_ports():
            print(f"  {p:30} {d}")
        port = input("Port: ").strip()
    b.connect(port)
    speed = 5.0
    print(HELP)
    while True:
        try:
            line = input("motor> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        cmd, *rest = line.split()
        try:
            if cmd in ("quit", "exit", "q"):
                break
            elif cmd == "help":
                print(HELP)
            elif cmd in ("p", "t"):
                v = float(rest[1]) if len(rest) > 1 else speed
                b.move("pan" if cmd == "p" else "tilt", float(rest[0]), v)
                print("position:", b.position())
            elif cmd == "speed":
                speed = float(rest[0])
            elif cmd == "hall":
                print(b.hall())
            elif cmd == "watch":
                end = time.time() + float(rest[0] if rest else 10)
                last = None
                while time.time() < end:
                    st = b.hall()
                    if st != last:
                        print(time.strftime("%H:%M:%S"), st)
                        last = st
                    time.sleep(0.3)
            elif cmd == "pos":
                print(b.position())
            elif cmd == "zero":
                b.send(f"G92 {b.letters['pan']}0 {b.letters['tilt']}0")
            elif cmd == "on":
                b.send("M17")
            elif cmd == "off":
                b.send("M84")
            elif cmd == "stop":
                b.stop()
            elif cmd == "g":
                b.send(" ".join(rest), 30.0)
            elif cmd == "ports":
                for p, d in list_ports():
                    print(f"  {p:30} {d}")
            else:
                print("unknown command; type help")
        except (ValueError, IndexError, LinkError) as e:
            print("!!", e)
    b.disconnect()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="serial port, e.g. COM5 or /dev/ttyACM0; SIM = simulator")
    ap.add_argument("--cli", action="store_true", help="text console instead of a window")
    ap.add_argument("--pan-letter", default="X")
    ap.add_argument("--tilt-letter", default="Y")
    ap.add_argument("--max-move", type=float, default=45.0, help="largest single move allowed")
    ap.add_argument("--verbose", action="store_true", help="CLI: show every G-code line sent/received")
    args = ap.parse_args()
    if args.cli:
        run_cli(args)
        return
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("tkinter is not available; starting the text console (--cli).")
        run_cli(args)
        return
    run_gui(args)


if __name__ == "__main__":
    main()
