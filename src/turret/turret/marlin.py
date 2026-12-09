"""Marlin serial link over the SKR's USB port.

Line protocol: every command line gets exactly one ``ok`` from Marlin, in
order. A reader thread matches each ``ok`` to the oldest outstanding command
(FIFO). ``echo:busy: processing`` keep-alives extend the wait for long
commands such as M400. ``start`` (or a firmware banner) means the board reset.

``write_now`` sends a line immediately without waiting for earlier commands
(used for M410 quick-stop, which Marlin's EMERGENCY_PARSER acts on as soon as
the bytes arrive). The line still gets its own ``ok`` later and is tracked.
"""
from __future__ import annotations

import collections
import re
import threading
import time
from dataclasses import dataclass, field

M114_RE = re.compile(r"\b([XYZE]):\s*(-?\d+(?:\.\d+)?)")


class LinkError(Exception):
    """The link failed (timeout, disconnect, reset). Position must be treated as unknown."""


@dataclass
class _Pending:
    line: str
    lines: list = field(default_factory=list)
    done: threading.Event = field(default_factory=threading.Event)
    error: str | None = None
    last_activity: float = field(default_factory=time.monotonic)


def open_transport(port: str, baud: int = 115200):
    """Open a real serial port, or the simulator when port == 'SIM'."""
    if str(port).upper().startswith("SIM"):
        from .simulator import SimMarlin
        return SimMarlin()
    import serial  # pyserial
    return serial.Serial(port, baud, timeout=0.1, write_timeout=1.0)


def list_ports() -> list[tuple[str, str]]:
    out = [("SIM", "Built-in simulator (no hardware)")]
    try:
        from serial.tools import list_ports as lp
        for p in lp.comports():
            out.append((p.device, f"{p.description} [{p.hwid}]"))
    except Exception:
        pass
    return out


def parse_m114(lines: list[str]) -> dict[str, float] | None:
    """{'X': .., 'Y': .., ...} from the part of an M114 reply before 'Count'."""
    for ln in lines:
        head = ln.split("Count")[0]
        found = {k: float(v) for k, v in M114_RE.findall(head)}
        if "X" in found and "Y" in found:
            return found
    return None


def parse_m119(lines: list[str]) -> dict[str, str]:
    out = {}
    for ln in lines:
        if ":" in ln and not ln.lower().startswith(("reporting", "echo", "ok")):
            k, v = ln.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


class MarlinLink:
    def __init__(self, transport, on_unsolicited=None, on_reset=None, on_lost=None):
        self.t = transport
        self.on_unsolicited = on_unsolicited or (lambda line: None)
        self.on_reset = on_reset or (lambda line: None)
        self.on_lost = on_lost or (lambda reason: None)
        self._pending: collections.deque[_Pending] = collections.deque()
        self._plock = threading.Lock()
        self._wlock = threading.Lock()
        self._closed = False
        self.alive = True
        self.last_rx_mono: float | None = None
        self.firmware: str | None = None
        self._reader = threading.Thread(target=self._read_loop, name="marlin-reader", daemon=True)
        self._reader.start()

    # --------------------------------------------------------------- reader
    def _read_loop(self) -> None:
        buf = b""
        while not self._closed:
            try:
                chunk = self.t.readline()
            except Exception as e:     # unplugged
                self._lost(f"serial read failed: {e}")
                return
            if not chunk:
                continue
            buf += chunk
            if not buf.endswith(b"\n"):
                continue
            line = buf.decode("ascii", "replace").strip()
            buf = b""
            if not line:
                continue
            self.last_rx_mono = time.monotonic()
            self._handle(line)

    def _handle(self, line: str) -> None:
        low = line.lower()
        if low == "start" or low.startswith("echo:marlin") or low.startswith("marlin "):
            self._fail_all("controller reset")
            self.on_reset(line)
            return
        if low.startswith("ok"):
            with self._plock:
                p = self._pending.popleft() if self._pending else None
            if p is not None:
                rest = line[2:].strip()
                if rest:
                    p.lines.append(rest)
                p.done.set()
            return
        if "busy:" in low:
            with self._plock:
                if self._pending:
                    self._pending[0].last_activity = time.monotonic()
            return
        if low.startswith("error:") or low.startswith("!!"):
            with self._plock:
                if self._pending:
                    self._pending[0].lines.append(line)
            self.on_unsolicited(line)
            return
        with self._plock:
            target = self._pending[0] if self._pending else None
        if target is not None:
            target.lines.append(line)
            target.last_activity = time.monotonic()
        else:
            self.on_unsolicited(line)

    def _fail_all(self, reason: str) -> None:
        with self._plock:
            items = list(self._pending)
            self._pending.clear()
        for p in items:
            p.error = reason
            p.done.set()

    def _lost(self, reason: str) -> None:
        if not self.alive:
            return
        self.alive = False
        self._fail_all(reason)
        self.on_lost(reason)

    # --------------------------------------------------------------- writer
    def _write(self, line: str) -> _Pending:
        if not self.alive:
            raise LinkError("controller link is down")
        p = _Pending(line)
        with self._wlock:
            with self._plock:
                self._pending.append(p)
            try:
                self.t.write((line.strip() + "\n").encode("ascii"))
            except Exception as e:
                self._lost(f"serial write failed: {e}")
                raise LinkError(f"serial write failed: {e}")
        return p

    def send(self, line: str, timeout: float = 2.0) -> list[str]:
        """Send one command and wait for its ok. Raises LinkError on timeout.

        ``timeout`` is measured from the last sign of life for this command
        (busy keep-alives extend it)."""
        p = self._write(line)
        while True:
            if p.done.wait(0.05):
                break
            if time.monotonic() - p.last_activity > timeout:
                self._lost(f"no reply to '{line}' within {timeout:.1f} s")
                raise LinkError(f"no reply to '{line}' within {timeout:.1f} s")
        if p.error:
            raise LinkError(p.error)
        for ln in p.lines:
            if ln.lower().startswith("error:"):
                raise LinkError(f"'{line}': {ln}")
        return p.lines

    def write_now(self, line: str) -> None:
        """Write immediately (emergency parser commands such as M410)."""
        self._write(line)

    def outstanding(self) -> int:
        with self._plock:
            return len(self._pending)

    def close(self) -> None:
        self._closed = True
        self.alive = False
        self._fail_all("link closed")
        try:
            self.t.close()
        except Exception:
            pass


def connect(port: str, baud: int, boot_wait_s: float, on_unsolicited=None, on_reset=None,
            on_lost=None) -> MarlinLink:
    """Open the port and wait until Marlin answers M115."""
    t = open_transport(port, baud)
    link = MarlinLink(t, on_unsolicited=on_unsolicited)
    deadline = time.monotonic() + boot_wait_s
    last_err = None
    while time.monotonic() < deadline:
        try:
            lines = link.send("M115", timeout=1.5)
            fw = next((l for l in lines if "FIRMWARE_NAME" in l), None)
            link.firmware = fw.split("SOURCE_CODE_URL")[0].strip() if fw else "unknown"
            link.on_reset = on_reset or (lambda l: None)
            link.on_lost = on_lost or (lambda r: None)
            return link
        except LinkError as e:
            last_err = e
            if not link.alive:
                link.close()
                t = open_transport(port, baud)
                link = MarlinLink(t, on_unsolicited=on_unsolicited)
            time.sleep(0.3)
    link.close()
    raise LinkError(f"controller did not answer on {port}: {last_err}")
