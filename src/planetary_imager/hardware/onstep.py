"""OnStep / OnStepX mount driver: the LX200 command dialect (lx200.py) with OnStep's additions, over serial or
TCP (WiFi, port 9999)."""
from __future__ import annotations

from .lx200 import (  # noqa: F401  (re-exported: the formatting helpers have always lived here)
    Lx200Mount, format_dec, format_ra, parse_dec, parse_ra,
)
from .mount import MountError
from .transport import SerialTransport, TcpTransport, Transport  # noqa: F401  (re-exported)


class OnStepMount(Lx200Mount):
    name = "OnStep"
    default_tcp_port = 9999
    max_pulse_ms = 16000  # OnStep takes :MgdNNNN# up to 16399 ms
    dec_follows_sky = True  # (its Guide.ino / Guide.cpp turn the Dec guide rate round on the west side)

    # OnStep's GoTo rate presets (:SX93,n#): 1 = 200 % ... 5 = 50 % of the configured rate
    _SLEW_PRESET = {200: 1, 150: 2, 100: 3, 75: 4, 50: 5}

    def is_slewing(self) -> bool:
        """After a GoTo OnStep first catches up with the sky (4-5 s on an alt-az mount). ':D#' says "arrived" before
        that, but guide pulses, moves and another GoTo are still refused. ':GU#' has 'N' only when all of it is over."""
        return "N" not in self._status()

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
        if self.command(":Te#" if on else ":Td#", "char") != "1":
            raise MountError(f"OnStep refused to turn tracking {'on' if on else 'off'}")

    def get_alignment(self) -> str | None:
        try:
            st = self._status()  # ':GU#': 'E' German equatorial, 'K' / 'k' fork, 'A' alt-az
        except MountError:
            return None
        return "altaz" if "A" in st else "eq" if ("E" in st or "K" in st or "k" in st) else None
