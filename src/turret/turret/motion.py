"""Bounded motion for the SKR / Marlin controller.

Design rules taken from the specification:

* One command owner. ``acquire(owner)`` returns a token; every request carries
  it. A new owner (mode change) invalidates everything queued or late from
  the previous one.
* Every physical move is cut into short bounded segments, each followed by
  ``M400``. Only one segment is ever in flight, so a Stop (or a lost USB link)
  leaves at most one segment of residual travel. Stopping lets the current
  segment finish, which keeps Marlin's step count trustworthy.
* ``M400`` acknowledgment means the planner finished. It does not detect
  missed steps, so positions are always shown as *estimates*.
* Referencing is done host-side with M119: search toward the Hall edge in
  small steps, back off, approach again slowly from the same direction, then
  ``G92`` the reference value. Each axis has its own direction, maximum search
  travel, release allowance and timeout.
* A fault (lost link, reset, driver error, failed homing, unconfirmed stop)
  marks the pose unknown and disables motion until a deliberate recovery.
"""
from __future__ import annotations

import collections
import math
import threading
import time
from typing import Callable

from .config import AXES, motion_config_problems
from .marlin import LinkError, MarlinLink, connect as marlin_connect, parse_m114, parse_m119


class Aborted(Exception):
    pass


class HomingFailed(Exception):
    pass


class MotionController:
    def __init__(self, cfg: dict, history: Callable[[str, str, str], None] | None = None):
        self.cfg = cfg
        self.history = history or (lambda subsystem, etype, reason: None)
        self.on_fault: Callable[[str], None] = lambda reason: None
        self.on_job_done: Callable[[str, bool, str], None] = lambda kind, ok, msg: None
        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self.link: MarlinLink | None = None
        self.port: str | None = None
        self.connecting = False
        self.firmware: str | None = None
        self.referenced = {a: False for a in AXES}
        self.ref_status = {a: "not referenced" for a in AXES}
        self.pos: dict[str, float | None] = {a: None for a in AXES}
        self.hall: dict[str, bool | None] = {a: None for a in AXES}
        self.hall_mono: float | None = None
        self.last_reply_mono: float | None = None
        self.activity = "idle"           # idle | homing | moving | jogging | stepping
        self.stopping = False
        self.stop_requested_mono: float | None = None
        self.last_stop: str | None = None    # "confirmed" | "not confirmed"
        self.fault: str | None = None
        self.settled_mono: float | None = None
        self.limit_flag = {a: None for a in AXES}   # "min" | "max" | None
        self.last_error: str | None = None
        self.epoch = 0
        self.owner: str | None = None
        self._jobs: collections.deque = collections.deque()
        self._abort = False
        self._hold: dict | None = None
        self._last_poll = 0.0
        self._running = True
        self._thread = threading.Thread(target=self._worker, name="motion", daemon=True)
        self._thread.start()

    # ================================================================ status
    @property
    def connected(self) -> bool:
        return self.link is not None and self.link.alive

    def config_problems(self) -> list[str]:
        probs = motion_config_problems(self.cfg)
        for axis in AXES:
            h = self.cfg["axes"][axis]["homing"]
            try:
                if float(h["backoff_deg"]) <= float(h["coarse_step_deg"]):
                    probs.append(f"{axis}: homing backoff_deg must exceed coarse_step_deg")
            except (TypeError, ValueError):
                pass
        return probs

    def blockers(self) -> list[str]:
        out = []
        if not self.connected:
            out.append("controller not connected")
        if self.fault:
            out.append(f"fault: {self.fault}")
        out.extend(self.config_problems())
        return out

    def can_home(self) -> bool:
        return not self.blockers() and not self.stopping and self.activity == "idle"

    def referenced_all(self) -> bool:
        return all(self.referenced.values())

    def can_move(self) -> bool:
        return self.can_home() and self.referenced_all()

    def stationary_pose(self) -> tuple[float, float] | None:
        """Referenced, connected, not moving: the estimated (pan, tilt)."""
        with self._lock:
            if (self.connected and not self.fault and self.referenced_all()
                    and self.activity == "idle" and not self.stopping
                    and self.settled_mono is not None and None not in self.pos.values()):
                return self.pos["pan"], self.pos["tilt"]
        return None

    def status(self) -> dict:
        with self._lock:
            return {
                "connected": self.connected, "connecting": self.connecting, "port": self.port,
                "firmware": self.firmware, "referenced": dict(self.referenced),
                "ref_status": dict(self.ref_status), "pos": dict(self.pos),
                "hall": dict(self.hall), "hall_mono": self.hall_mono,
                "last_reply_mono": self.link.last_rx_mono if self.link else self.last_reply_mono,
                "activity": self.activity, "stopping": self.stopping,
                "last_stop": self.last_stop, "fault": self.fault,
                "settled_mono": self.settled_mono, "limit_flag": dict(self.limit_flag),
                "owner": self.owner, "epoch": self.epoch, "blockers": self.blockers(),
                "holding_input": self._hold is not None,
            }

    # ============================================================ connection
    def connect_async(self, port: str | None = None, done: Callable[[bool, str], None] | None = None):
        port = port or self.cfg["controller"].get("port")
        done = done or (lambda ok, msg: None)
        if not port:
            done(False, "No controller port configured")
            return
        if self.connecting:
            done(False, "Already connecting")
            return

        def run():
            self.connecting = True
            try:
                self.disconnect(log=False)
                c = self.cfg["controller"]
                link = marlin_connect(port, c["baud"], c["boot_wait_s"],
                                      on_unsolicited=self._unsolicited,
                                      on_reset=lambda l: self._set_fault("controller reset"),
                                      on_lost=lambda r: self._set_fault(f"controller connection lost: {r}"))
                for g in c.get("startup_gcode", []):
                    link.send(g, timeout=c["response_timeout_s"])
                with self._lock:
                    self.link, self.port, self.firmware = link, port, link.firmware
                    self.fault = None
                    self.referenced = {a: False for a in AXES}
                    self.ref_status = {a: "not referenced" for a in AXES}
                    self.pos = {a: None for a in AXES}
                    self.settled_mono = None
                    self.activity, self.stopping = "idle", False
                self.history("controller", "connected", f"Connected on {port} ({link.firmware})")
                done(True, f"Connected ({link.firmware})")
            except Exception as e:
                self.last_error = str(e)
                self.history("controller", "connect failed", str(e))
                done(False, str(e))
            finally:
                self.connecting = False

        threading.Thread(target=run, name="motion-connect", daemon=True).start()

    def disconnect(self, log: bool = True) -> None:
        with self._lock:
            link, self.link = self.link, None
            self._jobs.clear()
            self._hold = None
            self.referenced = {a: False for a in AXES}
            self.ref_status = {a: "not referenced" for a in AXES}
            self.pos = {a: None for a in AXES}
            self.hall = {a: None for a in AXES}
            self.settled_mono = None
            self.stopping = False
            self.epoch += 1
        if link is not None:
            link.close()
            if log:
                self.history("controller", "disconnected", "Operator disconnected the controller")

    def recover(self) -> None:
        """Clear a fault. Position stays unknown until homing is run again."""
        with self._lock:
            self.fault = None
            self.stopping = False
            self.last_error = None

    def _unsolicited(self, line: str) -> None:
        low = line.lower()
        if "driver error" in low or "tmc connection error" in low or "undervoltage" in low:
            self._set_fault(f"motor driver reported: {line}")
        elif low.startswith("error"):
            self.last_error = line

    def _set_fault(self, reason: str) -> None:
        with self._lock:
            if self.fault == reason:
                return
            self.fault = reason
            self._abort = True
            self._jobs.clear()
            self._hold = None
            self.referenced = {a: False for a in AXES}
            for a in AXES:
                self.ref_status[a] = "unknown (fault)"
            self.pos = {a: None for a in AXES}
            self.settled_mono = None
            self.stopping = False
            self.epoch += 1
            self._cv.notify_all()
        self.history("controller", "fault", reason)
        try:
            self.on_fault(reason)
        except Exception:
            pass

    # ============================================================ ownership
    def acquire(self, owner: str) -> int:
        """New command owner. Invalidates all queued and late requests."""
        with self._lock:
            self.epoch += 1
            self.owner = owner
            self._jobs.clear()
            self._hold = None
            if self.activity != "idle":
                self._abort = True
            self._cv.notify_all()
            return self.epoch

    def valid(self, token: int) -> bool:
        return token == self.epoch

    def _enqueue(self, token: int, kind: str, fn) -> tuple[bool, str]:
        with self._lock:
            if token != self.epoch:
                return False, "request from a previous mode was ignored"
            self._jobs.append((token, kind, fn))
            self._cv.notify_all()
        return True, "queued"

    # ================================================================ stop
    def stop(self, reason: str = "operator Stop") -> None:
        """Discard queued input and let the in-flight segment finish (bounded)."""
        with self._lock:
            self._jobs.clear()
            self._hold = None
            busy = self.activity != "idle"
            if busy:
                self._abort = True
                self.stopping = True
                self.stop_requested_mono = time.monotonic()
                self.last_stop = None
            self._cv.notify_all()
        if busy:
            self.history("motion", "stop requested", reason)
            use_qs = self.cfg["motion"].get("use_quickstop", False)
            if use_qs and self.connected:
                try:
                    self.link.write_now("M410")
                except LinkError:
                    pass
        else:
            self.last_stop = "confirmed"

    def check_watchdog(self, now: float) -> None:
        if self.stopping and self.stop_requested_mono is not None:
            if now - self.stop_requested_mono > float(self.cfg["motion"]["stop_confirm_timeout_s"]):
                self.last_stop = "not confirmed"
                self._set_fault("stop not confirmed in time; pose unknown")

    # ============================================================ requests
    def request_home(self, token: int, then_center: tuple[float, float] | None = None):
        if not self.can_home():
            return False, "; ".join(self.blockers()) or "controller busy"

        def job():
            order = self.cfg["motion"].get("homing_order", ["tilt", "pan"])
            with self._lock:
                self.referenced = {a: False for a in AXES}
                for a in AXES:
                    self.ref_status[a] = "waiting"
                self.pos = {a: None for a in AXES}
            for axis in order:
                self._home_axis(axis, token)
            self.history("motion", "homing complete", "Both axes referenced to their Hall edges")
            if then_center is not None:
                self._goto(token, then_center[0], then_center[1], "center")
            return "referenced" + (" and at center" if then_center else "")

        return self._enqueue(token, "homing", job)

    def request_goto(self, token: int, pan: float, tilt: float, label: str = "move",
                     speed: float | None = None):
        ok, why = self.check_target(pan, tilt)
        if not ok:
            return False, why
        if not self.can_move():
            return False, "; ".join(self.blockers()) or "axes not referenced"
        return self._enqueue(token, label,
                             lambda: (self._goto(token, pan, tilt, label, speed), "arrived")[1])

    def busy(self) -> bool:
        """Something queued, in flight, or a stop not yet confirmed."""
        with self._lock:
            return bool(self._jobs) or self.activity != "idle" or self.stopping \
                or self._hold is not None

    def request_step(self, token: int, axis: str, direction: int, step_deg: float):
        if not self.can_move():
            return False, "; ".join(self.blockers()) or "axes not referenced"
        speed = float(self.cfg["jog"]["step_speed_deg_s"])

        def job():
            target = self._clamped_target(axis, direction * step_deg)
            if target is None:
                return "blocked at travel limit"
            self._move_axis(token, axis, target, speed, "stepping")
            return f"{axis} {direction * step_deg:+.2f}°"

        return self._enqueue(token, "step", job)

    def hold_press(self, token: int, axis: str, direction: int, speed: float):
        if not self.can_move():
            return False, "; ".join(self.blockers()) or "axes not referenced"
        if token != self.epoch:
            return False, "stale request"
        now = time.monotonic()
        with self._lock:
            self._hold_seq = getattr(self, "_hold_seq", 0) + 1
            self._hold = {"id": self._hold_seq, "token": token, "axis": axis,
                          "dir": int(direction), "speed": float(speed), "beat": now, "sent": 0.0}
            self._cv.notify_all()
        return True, "jogging"

    def hold_beat(self, token: int) -> None:
        with self._lock:
            if self._hold is not None and self._hold["token"] == token:
                self._hold["beat"] = time.monotonic()

    def hold_release(self) -> None:
        with self._lock:
            self._hold = None

    def poll_hall_now(self) -> None:
        self._last_poll = 0.0
        with self._lock:
            self._cv.notify_all()

    # ============================================================== limits
    def check_target(self, pan: float, tilt: float) -> tuple[bool, str]:
        for axis, v in (("pan", pan), ("tilt", tilt)):
            lo, hi = self.cfg["axes"][axis]["min_deg"], self.cfg["axes"][axis]["max_deg"]
            if lo is None or hi is None:
                return False, f"{axis} travel limits not commissioned"
            if v is None or not math.isfinite(v) or not (lo <= v <= hi):
                return False, f"{axis} target {v} is outside [{lo}, {hi}]"
        return True, ""

    def _clamped_target(self, axis: str, delta: float) -> float | None:
        lo, hi = self.cfg["axes"][axis]["min_deg"], self.cfg["axes"][axis]["max_deg"]
        cur = self.pos[axis]
        if cur is None:
            return None
        tgt = min(max(cur + delta, lo), hi)
        if abs(tgt - cur) < 1e-6:
            self.limit_flag[axis] = "max" if delta > 0 else "min"
            return None
        return tgt

    def update_limit_flags(self) -> None:
        for axis in AXES:
            lo, hi = self.cfg["axes"][axis]["min_deg"], self.cfg["axes"][axis]["max_deg"]
            p = self.pos[axis]
            if p is None or lo is None or hi is None:
                self.limit_flag[axis] = None
            elif p >= hi - 1e-3:
                self.limit_flag[axis] = "max"
            elif p <= lo + 1e-3:
                self.limit_flag[axis] = "min"
            else:
                self.limit_flag[axis] = None

    # ============================================================== worker
    def _check(self, token: int) -> None:
        if self._abort or token != self.epoch or self.fault:
            raise Aborted()

    def _send(self, line: str, timeout: float | None = None) -> list[str]:
        link = self.link
        if link is None:
            raise LinkError("controller not connected")
        return link.send(line, timeout or float(self.cfg["controller"]["response_timeout_s"]))

    def _wait_motion(self, seconds: float) -> None:
        margin = float(self.cfg["motion"]["move_timeout_margin_s"])
        self._send("M400", timeout=seconds * 2.0 + margin)

    def _read_pos(self) -> None:
        """Refresh the estimate of referenced axes from M114 (planner position)."""
        p = parse_m114(self._send("M114"))
        if p is not None:
            with self._lock:
                for axis in AXES:
                    v = p.get(self.cfg["axes"][axis]["letter"].upper())
                    if v is not None and self.referenced[axis]:
                        self.pos[axis] = v

    def _poll_hall(self) -> None:
        st = parse_m119(self._send("M119"))
        with self._lock:
            for axis in AXES:
                a = self.cfg["axes"][axis]
                v = st.get(a["endstop"].lower())
                self.hall[axis] = None if v is None else v.upper() == a["active_text"].upper()
            self.hall_mono = time.monotonic()

    def _move_axis(self, token: int, axis: str, target: float, speed: float, activity: str) -> None:
        letter = self.cfg["axes"][axis]["letter"]
        cur = self.pos[axis]
        with self._lock:
            self.activity = activity
            self.settled_mono = None
        self._send(f"G1 {letter}{target:.4f} F{speed * 60.0:.1f}")
        self._wait_motion(abs(target - cur) / speed if cur is not None else 5.0)
        with self._lock:
            self.pos[axis] = target
        self._read_pos()
        self.update_limit_flags()

    def _goto(self, token: int, pan: float, tilt: float, label: str,
              speed: float | None = None) -> None:
        ok, why = self.check_target(pan, tilt)
        if not ok:
            raise HomingFailed(why)
        speed = float(speed or self.cfg["motion"]["goto_speed_deg_s"])
        seg = float(self.cfg["motion"].get("max_segment_deg", 10.0))
        px, ty = self.cfg["axes"]["pan"]["letter"], self.cfg["axes"]["tilt"]["letter"]
        with self._lock:
            self.activity = "moving"
            self.settled_mono = None
        start_p, start_t = self.pos["pan"], self.pos["tilt"]
        dist = max(abs(pan - start_p), abs(tilt - start_t))
        n = max(1, int(math.ceil(dist / seg)))
        for i in range(1, n + 1):
            self._check(token)
            tp = start_p + (pan - start_p) * i / n
            tt = start_t + (tilt - start_t) * i / n
            d = math.hypot(tp - self.pos["pan"], tt - self.pos["tilt"])
            self._send(f"G1 {px}{tp:.4f} {ty}{tt:.4f} F{speed * 60.0:.1f}")
            self._wait_motion(d / speed)
            with self._lock:
                self.pos["pan"], self.pos["tilt"] = tp, tt
        self._read_pos()
        self.update_limit_flags()

    def _home_axis(self, axis: str, token: int) -> None:
        a = self.cfg["axes"][axis]
        h = a["homing"]
        L = a["letter"]
        d = int(h["search_dir"])
        coarse, fine = float(h["coarse_step_deg"]), float(h["fine_step_deg"])
        backoff = float(h["backoff_deg"])
        v_search, v_fine = float(h["search_speed_deg_s"]), float(h["fine_speed_deg_s"])
        t0 = time.monotonic()
        timeout = float(h["timeout_s"])
        local = [0.0]
        with self._lock:
            self.activity = "homing"
            self.settled_mono = None
            self.referenced[axis] = False
            self.ref_status[axis] = "searching"

        def check():
            self._check(token)
            if time.monotonic() - t0 > timeout:
                raise HomingFailed(f"{axis}: reference not found within {timeout:.0f} s")

        def move(delta, speed):
            local[0] += delta
            self._send(f"G1 {L}{local[0]:.4f} F{speed * 60.0:.1f}")
            self._wait_motion(abs(delta) / speed)

        def hall_active() -> bool:
            st = parse_m119(self._send("M119"))
            v = st.get(a["endstop"].lower())
            if v is None:
                raise HomingFailed(f"{axis}: M119 did not report '{a['endstop']}'")
            act = v.upper() == a["active_text"].upper()
            with self._lock:
                self.hall[axis] = act
                self.hall_mono = time.monotonic()
            return act

        try:
            self._send("G90")
            self._send(f"G92 {L}0")
            if hall_active():
                moved = 0.0
                while hall_active():
                    check()
                    if moved >= float(h["release_allowance_deg"]):
                        raise HomingFailed(f"{axis}: Hall input still active after "
                                           f"{moved:.1f}° (release allowance) - stuck input?")
                    move(-d * coarse, v_search)
                    moved += coarse
                move(-d * backoff, v_search)
            travelled = 0.0
            while not hall_active():
                check()
                if travelled >= float(h["max_search_deg"]):
                    raise HomingFailed(f"{axis}: Hall input never triggered within "
                                       f"{travelled:.1f}° of search travel")
                move(d * coarse, v_search)
                travelled += coarse
            move(-d * backoff, v_search)
            if hall_active():
                raise HomingFailed(f"{axis}: Hall input did not clear after backing off "
                                   f"{backoff:.1f}° - stuck input or zone wider than back-off")
            fine_travel = 0.0
            fine_limit = backoff + 2.0 * coarse
            while not hall_active():
                check()
                if fine_travel > fine_limit:
                    raise HomingFailed(f"{axis}: edge not found on the slow approach")
                move(d * fine, v_fine)
                fine_travel += fine
            ref = float(h.get("reference_deg", 0.0))
            self._send(f"G92 {L}{ref:.4f}")
            with self._lock:
                self.referenced[axis] = True
                self.ref_status[axis] = "referenced"
                self.pos[axis] = ref
            self.history("motion", "axis referenced",
                         f"{axis}: Hall edge found from the {'+' if d > 0 else '-'} side "
                         f"after {travelled:.1f}° search")
        except Aborted:
            with self._lock:
                self.ref_status[axis] = "interrupted"
            raise
        except HomingFailed as e:
            with self._lock:
                self.ref_status[axis] = "failed"
            raise

    def _worker(self) -> None:
        while self._running:
            job = None
            hold = None
            confirm = False
            with self._cv:
                if not self._jobs and self._hold is None and not self.stopping:
                    self._cv.wait(0.05)
                if self.stopping and self.activity == "idle":
                    confirm = True
                elif self._jobs and not self.stopping:
                    job = self._jobs.popleft()
                    if job[0] == self.epoch:
                        self.activity = job[1] if job[1] in ("homing", "step") else "moving"
                        self._abort = False
                    else:
                        job = None
                elif self._hold is not None and not self.stopping:
                    hold = self._take_jog_segment()
            try:
                if confirm:
                    self._confirm_stop()
                elif job is not None:
                    self._run_job(*job)
                elif hold is not None:
                    self._jog_segment(hold)
                elif self.connected and not self.fault and self.activity == "idle" \
                        and self._hold is None:
                    now = time.monotonic()
                    if now - self._last_poll >= float(self.cfg["controller"]["hall_poll_s"]):
                        self._last_poll = now
                        self._poll_hall()
                    else:
                        time.sleep(0.01)
                else:
                    time.sleep(0.005)
            except LinkError as e:
                with self._lock:
                    self.activity = "idle"
                self._set_fault(f"controller link: {e}")
            except Exception as e:      # never let the worker die
                with self._lock:
                    self.activity = "idle"
                self._set_fault(f"motion worker error: {e}")

    def _run_job(self, token: int, kind: str, fn) -> None:
        ok, msg = True, ""
        try:
            msg = fn() or "done"
        except Aborted:
            ok, msg = False, "stopped"
            if kind == "homing":
                with self._lock:
                    for a in AXES:
                        if not self.referenced[a]:
                            self.ref_status[a] = "interrupted"
                self.history("motion", "homing interrupted",
                             "Reference must be re-established before moving")
        except HomingFailed as e:
            ok, msg = False, str(e)
            with self._lock:
                self.pos = {a: (self.pos[a] if self.referenced[a] else None) for a in AXES}
            self.history("motion", f"{kind} failed", str(e))
        finally:
            with self._lock:
                self.activity = "idle"
                if self.referenced_all() and not self.fault:
                    self.settled_mono = time.monotonic()
        try:
            self.on_job_done(kind, ok, msg)
        except Exception:
            pass

    def _take_jog_segment(self) -> dict | None:
        """Called with the lock held. Decide whether a renewed held input allows
        one more bounded segment. Returns the hold snapshot to execute, or None."""
        h = self._hold
        now = time.monotonic()
        tmo = float(self.cfg["jog"]["heartbeat_timeout_s"])
        if h["token"] != self.epoch or now - h["beat"] > tmo:
            self._hold = None            # input released / focus lost / stale -> stop
            return None
        if h["sent"] > 0 and h["beat"] <= h["sent"]:
            return None                  # wait for a renewed held-input update
        h["sent"] = now
        self.activity = "jogging"
        self._abort = False
        return dict(h)

    def _jog_segment(self, hold: dict) -> None:
        try:
            seg = hold["speed"] * float(self.cfg["jog"]["segment_s"])
            target = self._clamped_target(hold["axis"], hold["dir"] * seg)
            if target is None:
                with self._lock:
                    if self._hold is not None and self._hold["id"] == hold["id"]:
                        self._hold = None
                return
            self._move_axis(hold["token"], hold["axis"], target, hold["speed"], "jogging")
        finally:
            with self._lock:
                self.activity = "idle"
                if self.referenced_all() and not self.fault:
                    self.settled_mono = time.monotonic()

    def _confirm_stop(self) -> None:
        self._send("M400", timeout=float(self.cfg["motion"]["stop_confirm_timeout_s"]))
        self._read_pos()
        if self.cfg["motion"].get("use_quickstop", False):
            # M410 stops without deceleration; Marlin warns steps may be lost.
            with self._lock:
                self.referenced = {a: False for a in AXES}
                for a in AXES:
                    self.ref_status[a] = "re-home after quick-stop"
        with self._lock:
            self.stopping = False
            self.last_stop = "confirmed"
            self._abort = False
            if self.referenced_all():
                self.settled_mono = time.monotonic()
        self.update_limit_flags()
        self.history("motion", "stop confirmed", "Controller finished its last segment")

    def shutdown(self) -> None:
        self.stop("application shutdown")
        deadline = time.monotonic() + 2.0
        while self.stopping and time.monotonic() < deadline:
            time.sleep(0.05)
        self._running = False
        self.disconnect(log=False)
