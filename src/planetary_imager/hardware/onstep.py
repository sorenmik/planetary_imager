"""OnStep / OnStepX mount driver: the LX200 command dialect (lx200.py) with OnStep's additions, over serial or
TCP (WiFi, port 9999)."""
from __future__ import annotations

from .lx200 import (  # noqa: F401  (re-exported: the formatting helpers have always lived here)
    Lx200Mount, format_dec, format_ra, parse_dec, parse_ra,
)
from .mount import MountError
from .transport import SerialTransport, TcpTransport, Transport  # noqa: F401  (re-exported)


PARKED = "it is parked. Unpark it first, on the hand controller or in OnStep's own app"
#: why OnStep does not move (its CommandErrors): the number ':GE#' gives; ':MS#' answers with the same, less 14
REFUSED = {9: PARKED, 15: "the target is below the horizon limit", 16: "the target is above the overhead limit",
           17: "it is in standby since it was switched on. Switch Tracking on once (Mount tab)", 18: PARKED,
           19: "a GoTo is running", 20: "a limit of the mount is reached", 21: "a motor driver reports a fault",
           22: "it is still moving", 23: "it gives no reason"}


class OnStepMount(Lx200Mount):
    name = "OnStep"
    default_tcp_port = 9999
    max_pulse_ms = 16000  # OnStep takes :MgdNNNN# up to 16399 ms
    dec_follows_sky = True  # (its Guide.ino / Guide.cpp turn the Dec guide rate round on the west side)
    pulses_turn_axes = True  # (its Mount.cpp adds the guide rates to those of the axes; measured with firmware 5.1)

    # OnStep's GoTo rate presets (:SX93,n#): 1 = 200 % ... 5 = 50 % of the configured rate
    _SLEW_PRESET = {200: 1, 150: 2, 100: 3, 75: 4, 50: 5}

    _tells_errors = True

    def is_slewing(self) -> bool:
        """After a GoTo OnStep first catches up with the sky (4-5 s on an alt-az mount). ':D#' says "arrived" before
        that, but guide pulses, moves and another GoTo are still refused. ':GU#' has 'N' only when all of it is over."""
        return "N" not in self._status()

    def _why(self, first: str) -> str:
        why = REFUSED.get(14 + int(first)) if first.isdigit() else None
        return f": {why}" if why else ""

    def _refused(self) -> str | None:
        """Why it did not do the last command. (Ask right after it, with the lock held: nothing may come in between.)"""
        if not self._tells_errors:
            return None
        try:
            error = int(self.command(":GE#", "hash", timeout=0.5))
        except (MountError, ValueError):
            self._tells_errors = False  # an older version: do not wait again, the Stop comes after this
            return None
        if error == 17 and "P" in self._status():
            error = 18  # it says "in standby" first, but a parked one does not wake up on Tracking on
        return REFUSED.get(error)

    def move(self, direction: str, rate: str = "center") -> None:
        """OnStep gives no answer to a move, also when it refuses it. After power-on it refuses all of them, until it has
        tracked once."""
        with self._lock:
            super().move(direction, rate)
            why = self._refused()
        if why:
            raise MountError(f"the mount refused: {why}")

    def set_slew_speed(self, percent: int) -> bool:
        n = self._SLEW_PRESET.get(int(percent))
        if n is None:
            raise ValueError(f"slew speed {percent} %: one of {sorted(self._SLEW_PRESET)}")
        try:
            return self.command(f":SX93,{n}#", "char") == "1"
        except MountError:
            return False

    def get_tracking(self) -> bool | None:
        try:
            return "n" not in self._status()  # ':GU#' has 'n' while not tracking
        except MountError:
            return None

    def set_tracking(self, on: bool) -> None:
        with self._lock:
            if self.command(":Te#" if on else ":Td#", "char") == "1":
                return
            why = self._refused()
        raise MountError(f"OnStep refused to turn tracking {'on' if on else 'off'}" + (f": {why}" if why else ""))

    def get_alignment(self) -> str | None:
        try:
            st = self._status()  # ':GU#': 'E' German equatorial, 'K' / 'k' fork, 'A' alt-az
        except MountError:
            return None
        return "altaz" if "A" in st else "eq" if ("E" in st or "K" in st or "k" in st) else None
