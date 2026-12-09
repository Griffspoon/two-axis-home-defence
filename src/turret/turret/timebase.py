"""Monotonic time for decisions, a wall-clock anchor for UTC timestamps.

Every captured frame carries ``time.monotonic()``. UTC is derived from one
anchor pair (wall, mono) taken at startup, so a later wall-clock step cannot
reorder events. A periodic check compares the two clocks; a material
difference means the system clock jumped and event logging pauses until the
operator acknowledges it (which re-anchors).
"""
from __future__ import annotations

import datetime as dt
import shutil
import subprocess
import sys
import time

ISO_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


def iso_from_ts(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime(ISO_FMT)


def ts_from_iso(s: str) -> float:
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    d = dt.datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.timestamp()


def local_str(ts: float, with_ms: bool = False) -> str:
    d = dt.datetime.fromtimestamp(ts).astimezone()
    return d.strftime("%Y-%m-%d %H:%M:%S" + (".%f" if with_ms else ""))[: 23 if with_ms else 19]


def parse_local(s: str) -> float:
    """Parse 'YYYY-MM-DD HH:MM[:SS]' in local time to a UTC timestamp."""
    s = s.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s, fmt).astimezone().timestamp()
        except ValueError:
            continue
    raise ValueError(f"Use YYYY-MM-DD HH:MM[:SS] (got '{s}')")


class TimeBase:
    def __init__(self, jump_threshold_s: float = 2.0, min_valid_year: int = 2025,
                 wall=time.time, mono=time.monotonic):
        self.jump_threshold_s = jump_threshold_s
        self.min_valid_year = min_valid_year
        self._wall = wall
        self._mono = mono
        self.attention: str | None = None
        self.reanchor()
        self.check()

    def reanchor(self) -> None:
        self.wall0 = self._wall()
        self.mono0 = self._mono()
        self.attention = None

    def mono(self) -> float:
        return self._mono()

    def ts(self, mono: float | None = None) -> float:
        """UTC epoch seconds for a monotonic instant."""
        if mono is None:
            mono = self._mono()
        return self.wall0 + (mono - self.mono0)

    def iso(self, mono: float | None = None) -> str:
        return iso_from_ts(self.ts(mono))

    def drift(self) -> float:
        return (self._wall() - self.wall0) - (self._mono() - self.mono0)

    def check(self) -> str | None:
        """Update and return the attention reason (None = clock OK).

        Once raised, the reason stays until :meth:`acknowledge`."""
        if self.attention:
            return self.attention
        year = dt.datetime.fromtimestamp(self._wall(), dt.timezone.utc).year
        if year < self.min_valid_year:
            self.attention = f"System clock reads {year}; it has not been set"
        elif abs(self.drift()) > self.jump_threshold_s:
            self.attention = f"System clock jumped by {self.drift():+.1f} s"
        return self.attention

    def acknowledge(self) -> bool:
        """Operator confirms the current system clock is right. Re-anchors."""
        self.reanchor()
        return self.check() is None


def ntp_synchronized() -> bool | None:
    """True/False on Linux with timedatectl; None when unknown (e.g. Windows)."""
    if not sys.platform.startswith("linux") or not shutil.which("timedatectl"):
        return None
    try:
        out = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                             capture_output=True, text=True, timeout=2).stdout.strip()
        return out == "yes"
    except Exception:
        return None
