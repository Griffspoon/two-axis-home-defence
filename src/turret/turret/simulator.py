"""A small fake Marlin board for running the app and tests without hardware.

Select port ``SIM`` to use it. It understands the subset of G-code the app
sends (G0/G1, G90/G91, G92, M17/M18/M84, M114, M115, M119, M400, M410, ...),
moves in real time at the commanded feed rate (degrees per minute), and
reports Hall-sensor endstops when the simulated physical angle is near a
magnet. Unknown commands are acknowledged like Marlin does.
"""
from __future__ import annotations

import math
import queue
import threading
import time


class SimMarlin:
    last_instance: "SimMarlin | None" = None

    def __init__(self, start_pan: float = 40.0, start_tilt: float = -15.0,
                 magnet_pan: float = 0.0, magnet_tilt: float = 0.0, zone_deg: float = 2.5,
                 emergency_parser: bool = True, speed_scale: float = 1.0):
        self.phys = {"X": start_pan, "Y": start_tilt}     # true physical angle
        self.logical = {"X": 0.0, "Y": 0.0}               # Marlin's position
        self.magnet = {"X": magnet_pan, "Y": magnet_tilt}
        self.zone = zone_deg
        self.absolute = True
        self.emergency_parser = emergency_parser
        self.speed_scale = speed_scale
        self.motors_enabled = False
        self._out: queue.Queue[bytes] = queue.Queue()
        self._cmds: queue.Queue[str] = queue.Queue()
        self._moves: list[dict] = []
        self._cur: dict | None = None
        self._lock = threading.RLock()
        self._closed = False
        self._unplugged = False
        self._planned = dict(self.logical)
        self.log: list[str] = []
        threading.Thread(target=self._cmd_loop, daemon=True, name="sim-cmd").start()
        threading.Thread(target=self._motion_loop, daemon=True, name="sim-motion").start()
        SimMarlin.last_instance = self

    # ------------------------------------------------------- serial facade
    def write(self, data: bytes) -> int:
        if self._unplugged:
            raise OSError("device disconnected")
        for raw in data.decode("ascii", "replace").splitlines():
            line = raw.split(";")[0].strip()
            if not line:
                continue
            self.log.append(line)
            if self.emergency_parser and line.upper().startswith("M410"):
                self._quickstop()
            self._cmds.put(line)
        return len(data)

    def readline(self) -> bytes:
        if self._unplugged:
            raise OSError("device disconnected")
        try:
            return self._out.get(timeout=0.1)
        except queue.Empty:
            return b""

    def close(self) -> None:
        self._closed = True

    # ------------------------------------------------------ fault injection
    def unplug(self) -> None:
        self._unplugged = True

    def reset(self) -> None:
        with self._lock:
            self._moves.clear()
            self._cur = None
            self.logical = {"X": 0.0, "Y": 0.0}
            self._planned = dict(self.logical)
            self.motors_enabled = False
        self._emit("start")

    # ------------------------------------------------------------- helpers
    def _emit(self, line: str) -> None:
        self._out.put((line + "\n").encode())

    def hall(self, axis: str) -> bool:
        with self._lock:
            d = (self.phys[axis] - self.magnet[axis] + 180.0) % 360.0 - 180.0
            return abs(d) <= self.zone

    def _quickstop(self) -> None:
        with self._lock:
            self._moves.clear()
            self._cur = None
            self._planned = dict(self.logical)

    def _motion_idle(self) -> bool:
        with self._lock:
            return self._cur is None and not self._moves

    # --------------------------------------------------------------- loops
    def _motion_loop(self) -> None:
        last = time.monotonic()
        while not self._closed:
            time.sleep(0.003)
            now = time.monotonic()
            dt = now - last
            last = now
            with self._lock:
                if self._cur is None and self._moves:
                    self._cur = self._moves.pop(0)
                if self._cur is None:
                    continue
                m = self._cur
                speed = m["feed"] / 60.0 * self.speed_scale     # deg/s
                remaining = {a: m["target"][a] - self.logical[a] for a in "XY"}
                dist = math.hypot(remaining["X"], remaining["Y"])
                step = speed * dt
                if dist <= step or dist < 1e-9:
                    for a in "XY":
                        self.phys[a] += remaining[a]
                        self.logical[a] = m["target"][a]
                    self._cur = None
                else:
                    for a in "XY":
                        delta = remaining[a] / dist * step
                        self.phys[a] += delta
                        self.logical[a] += delta

    def _cmd_loop(self) -> None:
        while not self._closed:
            try:
                line = self._cmds.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self._process(line)
            except Exception as e:  # pragma: no cover - defensive
                self._emit(f"Error:{e}")
                self._emit("ok")

    def _process(self, line: str) -> None:
        parts = line.upper().split()
        cmd = parts[0]
        args = {}
        for p in parts[1:]:
            try:
                args[p[0]] = float(p[1:]) if len(p) > 1 else None
            except ValueError:
                args[p[0]] = None
        if cmd in ("G0", "G1"):
            feed = args.get("F") or getattr(self, "_feed", 600.0)
            self._feed = feed
            with self._lock:
                tgt = dict(self._planned)
                for a in "XY":
                    if args.get(a) is not None:
                        tgt[a] = args[a] if self.absolute else tgt[a] + args[a]
                self._planned = tgt
                self._moves.append({"target": tgt, "feed": feed})
                self.motors_enabled = True
        elif cmd == "G90":
            self.absolute = True
        elif cmd == "G91":
            self.absolute = False
        elif cmd == "G92":
            while not self._motion_idle():
                time.sleep(0.002)
            with self._lock:
                for a in "XY":
                    if args.get(a) is not None:
                        self.logical[a] = args[a]
                self._planned = dict(self.logical)
        elif cmd == "M400":
            t0 = time.monotonic()
            while not self._motion_idle():
                time.sleep(0.005)
                if time.monotonic() - t0 > 2.0:
                    self._emit("echo:busy: processing")
                    t0 = time.monotonic()
        elif cmd == "M114":
            with self._lock:
                pos = self._planned if not self._motion_idle() else self.logical
                self._emit(f"X:{pos['X']:.2f} Y:{pos['Y']:.2f} Z:0.00 E:0.00 "
                           f"Count X:{int(pos['X'] * 53.333)} Y:{int(pos['Y'] * 26.667)} Z:0")
        elif cmd == "M119":
            self._emit("Reporting endstop status")
            self._emit(f"x_min: {'TRIGGERED' if self.hall('X') else 'open'}")
            self._emit(f"y_min: {'TRIGGERED' if self.hall('Y') else 'open'}")
            self._emit("z_min: open")
        elif cmd == "M115":
            self._emit("FIRMWARE_NAME:Marlin SIMULATOR (Turret stage 1) SOURCE_CODE_URL:none "
                       "PROTOCOL_VERSION:1.0 MACHINE_TYPE:SIM EXTRUDER_COUNT:0")
        elif cmd == "M410":
            self._quickstop()
        elif cmd in ("M17",):
            self.motors_enabled = True
        elif cmd in ("M18", "M84"):
            if "S" not in args:
                self.motors_enabled = False
        elif cmd in ("M211", "M121", "M120", "M203", "M201", "M204", "M92", "M500", "M503",
                     "M110", "M105", "M122", "M906", "M913", "M569"):
            pass
        else:
            self._emit(f"echo:Unknown command: \"{line}\"")
        self._emit("ok")
