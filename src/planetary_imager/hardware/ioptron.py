"""iOptron mounts through iOptron's RS-232 command language v3 (CEM26, GEM28, CEM40, GEM45, CEM70, CEM120 and
their EC versions): USB (115200 8N1) or WiFi/Ethernet (TCP port 8899; the mount's own WiFi is at 10.10.100.254).

Older iOptron mounts (CEM60, iEQ45 Pro, iEQ30 Pro, CEM25, SmartEQ...) use the earlier command set (v2): they are
recognised and refused with a hint to use ASCOM / INDI.

From the document ("iOptron Mount RS-232 Command Language", version 3.10):

* ':MountInfo#' the model (4 digits, no '#'), ':FW1#' firmware dates, ':GLS#' site and status, ':GEP#' RA/Dec,
  pier side and pointing state, ':AG#' guide rates.
* ':SRA<9 digits>#' / ':Sd<sign><8 digits>#' target (0.01"), ':MS1#' GoTo in the normal pointing state,
  ':MS2#' with the counterweight up, ':Q#' stop.
* ':ST1#' / ':ST0#' tracking on/off, ':RT0..2#' tracking rate, ':SRn#' arrow speed, ':mn#' ':ms#' ':me#' ':mw#'
  manual moves, ':qR#' / ':qD#' stop them.
* ':ZS' (RA+), ':ZQ' (RA-), ':ZE' (Dec+), ':ZC' (Dec-) + 5 digits: guide pulses in milliseconds (firmware from
  2021 on; earlier firmware takes ':Mn/Ms/Me/Mw' + 5 digits).
"""
from __future__ import annotations

import logging
import re

from .lx200 import Lx200Mount
from .mount import MountError, check_direction, local_sidereal_time

log = logging.getLogger(__name__)

MODELS = {"0026": "CEM26", "0027": "CEM26-EC", "0028": "GEM28", "0029": "GEM28-EC", "0040": "CEM40(G)",
          "0041": "CEM40(G)-EC", "0043": "GEM45(G)", "0044": "GEM45(G)-EC", "0070": "CEM70(G)",
          "0071": "CEM70(G)-EC", "0120": "CEM120", "0121": "CEM120-EC", "0122": "CEM120-EC2"}
#: the arrow speeds 1..9 (1 = 1x, 3 = 8x, 4 = 16x, 9 = the mount's fastest)
MOVE_SPEED = {"guide": 1, "center": 3, "find": 4, "slew": 9}
TRACK_RATE = {"sidereal": 0, "lunar": 1, "solar": 2}
#: guide pulses with the v3.10 commands (sky directions: RA+ is east, Dec+ is north)
PULSE_CMD = {"E": "ZS", "W": "ZQ", "N": "ZE", "S": "ZC"}
# manual moves: the document says ':mn#' moves Dec- and ':ms#' Dec+ (the hand controller's down/up keys)
MOVE_CMD = {"N": ":ms#", "S": ":mn#", "E": ":mw#", "W": ":me#"}
CAS = 360000.0  # 0.01" per degree


class IoptronMount(Lx200Mount):
    name = "iOptron"
    default_baud = 115200
    default_tcp_port = 8899
    has_pier_side = True

    def __init__(self, transport_factory, guide_rate: float = 0.5) -> None:
        super().__init__(transport_factory, guide_rate)
        self.model = ""
        self.new_pulses = True
        self._lat: float | None = None
        self._lon: float | None = None
        self._pointing_normal = True

    def _identify(self) -> None:
        with self._lock:
            self.command(":MountInfo#")
            code = self._t.read_exact(4, 2.0).decode("ascii", "replace")
        if not code.isdigit():
            raise MountError(f"no reply from an iOptron mount (got {code!r})")
        self.model = code
        status = self._gls()  # v3 only: older mounts do not know ':GLS#'
        if status is None:
            raise MountError(f"this iOptron mount (model {code}) uses iOptron's older command set: "
                             "connect it through ASCOM (Windows) or INDI (Linux)")
        fw = ""
        try:
            fw = self.command(":FW1#", "hash")
        except MountError:
            pass
        # the v3.10 guide commands came with the 2021 firmware (YYMMDD of the main board)
        self.new_pulses = not (len(fw) >= 6 and fw[:6].isdigit() and fw[:6] < "210101")
        self.product = f"iOptron {MODELS.get(code, 'model ' + code)}" + (f" (firmware {fw[:6]})" if fw else "")
        try:
            ag = self.command(":AG#", "hash")
            if len(ag) >= 2 and ag[:2].isdigit() and int(ag[:2]):
                self.guide_rate = int(ag[:2]) / 100.0
        except MountError:
            pass

    def _gls(self) -> str | None:
        try:
            r = self.command(":GLS#", "hash", timeout=1.5)
        except MountError:
            return None
        if not re.fullmatch(r"[+-]\d{22}", r):
            return None
        self._lon = (-1 if r[0] == "-" else 1) * int(r[1:9]) / CAS
        self._lat = int(r[9:17]) / CAS - 90.0
        return r

    def _gep(self) -> str:
        r = self.command(":GEP#", "hash")
        if not re.fullmatch(r"[+-]\d{19}", r):
            raise MountError(f"bad position {r!r}")
        self._pointing_normal = r[19] != "0"
        return r

    def get_radec(self) -> tuple[float, float]:
        r = self._gep()
        dec = (-1 if r[0] == "-" else 1) * int(r[1:9]) / CAS
        return (int(r[9:18]) / CAS / 15.0) % 24.0, dec

    def get_latitude(self) -> float | None:
        return self._lat

    def get_longitude(self) -> float | None:
        return self._lon

    def get_sidereal_time(self) -> float | None:
        return None if self._lon is None else local_sidereal_time(self._lon)

    def get_pier_side(self) -> str | None:
        try:
            r = self._gep()
        except MountError:
            return None
        return {"0": "E", "1": "W"}.get(r[18])

    def _status(self) -> str:
        r = self._gls()
        if r is None:
            raise MountError("no status from the mount")
        return r[18]

    def pulse_guide(self, direction: str, ms: int) -> None:
        d = check_direction(direction)
        ms = int(max(1, min(99999, ms)))
        cmd = PULSE_CMD[d] if self.new_pulses else "M" + d.lower()
        self.command(f":{cmd}{ms:05d}#")
        self._pulses.start("ra" if d in "EW" else "dec", ms, lambda: None)

    def goto(self, ra_h: float, dec_deg: float) -> None:
        dec_deg = max(-90.0, min(90.0, dec_deg))
        if self.command(f":SRA{int(round((ra_h % 24.0) * 15.0 * CAS)) % 129600000:09d}#", "char") != "1":
            raise MountError("RA rejected")
        sign = "-" if dec_deg < 0 else "+"
        if self.command(f":Sd{sign}{int(round(abs(dec_deg) * CAS)):08d}#", "char") != "1":
            raise MountError("Dec rejected")
        try:
            self._gep()  # stay in the current pointing state (no meridian flip for a small move)
        except MountError:
            pass
        r = self.command(":MS1#" if self._pointing_normal else ":MS2#", "char")
        if r != "1":
            raise MountError("goto refused: below the altitude limit or past the mechanical limits")

    def is_slewing(self) -> bool:
        return self._status() in ("2", "4")  # slewing, meridian flip

    def abort(self) -> None:
        self._pulses.cancel()
        self.command(":Q#", "char")

    def set_tracking_rate(self, rate: str) -> None:
        self.command(f":RT{TRACK_RATE[rate]}#", "char")

    def get_tracking(self) -> bool | None:
        try:
            s = self._status()
        except MountError:
            return None
        return s in ("1", "3", "5")  # tracking, guiding, tracking with PEC

    def set_tracking(self, on: bool) -> None:
        if self.command(":ST1#" if on else ":ST0#", "char") != "1":
            raise MountError(f"tracking {'on' if on else 'off'} refused")

    def get_alignment(self) -> str | None:
        return "eq"

    def move(self, direction: str, rate: str = "center") -> None:
        d = check_direction(direction)
        self.command(f":SR{MOVE_SPEED[rate]}#", "char")
        self.command(MOVE_CMD[d])

    def stop(self, direction: str | None = None) -> None:
        if direction is None:
            self.command(":qR#", "char")
            self.command(":qD#", "char")
        else:
            self.command(":qR#" if check_direction(direction) in "EW" else ":qD#", "char")
