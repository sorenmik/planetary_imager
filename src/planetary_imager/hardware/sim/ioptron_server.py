"""A fake iOptron mount (command language v3.10) over TCP, backed by a SimMount."""
from __future__ import annotations

import logging

from .mount import SimMount
from .onstep_server import FakeLx200Server

log = logging.getLogger(__name__)

CAS = 360000.0  # 0.01" per degree
ARROW_X = {1: 1, 2: 2, 3: 8, 4: 16, 5: 64, 6: 128, 7: 256, 8: 512, 9: 1066}


class FakeIoptronServer(FakeLx200Server):
    def __init__(self, mount: SimMount, host: str = "127.0.0.1", port: int = 0, *, model: str = "0041",
                 firmware: str = "230615") -> None:
        super().__init__(mount, host, port, dialect="onstep")  # the same framing: ':' ... '#'
        self.dialect = "ioptron"
        self.model = model
        self.firmware = firmware
        self._target = [0.0, 0.0]
        self._arrow = 5
        self._rate = 0

    def handle(self, cmd: str) -> str | None:
        m = self.mount
        self.log.append(cmd)
        try:
            if cmd == "MountInfo":
                return self.model
            if cmd == "FW1":
                return f"{self.firmware}{self.firmware}#"
            if cmd == "GLS":
                lon, lat = m.get_longitude() or 0.0, m.get_latitude() or 0.0
                if m.is_slewing():
                    status = "2"
                elif m.is_pulse_guiding():
                    status = "3"
                else:
                    status = "1" if m.tracking else "0"
                return (f"{'-' if lon < 0 else '+'}{int(round(abs(lon) * CAS)):08d}"
                        f"{int(round((lat + 90.0) * CAS)):08d}"
                        f"0{status}{self._rate}{self._arrow}1{0 if lat < 0 else 1}#")
            if cmd == "GEP":
                ra, dec = m.get_radec()
                side = {"E": "0", "W": "1"}.get(m.get_pier_side() or "", "2")
                return (f"{'-' if dec < 0 else '+'}{int(round(abs(dec) * CAS)):08d}"
                        f"{int(round(ra * 15.0 * CAS)) % 129600000:09d}{side}1#")
            if cmd == "AG":
                g = int(round(m.guide_rate * 100))
                return f"{g:02d}{g:02d}#"
            if cmd.startswith("SRA"):
                self._target[0] = int(cmd[3:]) / CAS / 15.0
                return "1"
            if cmd.startswith("Sd"):
                self._target[1] = (-1 if cmd[2] == "-" else 1) * int(cmd[3:]) / CAS
                return "1"
            if cmd in ("MS1", "MS2"):
                if self._target[1] < -60:
                    return "0"
                m.goto(*self._target)
                m.set_tracking(True)  # "after slewing, the tracking will be enabled"
                return "1"
            if cmd == "Q":
                m.abort()
                return "1"
            if cmd in ("ST0", "ST1"):
                m.set_tracking(cmd == "ST1")
                return "1"
            if cmd.startswith("RT") and len(cmd) == 3:
                self._rate = int(cmd[2])
                m.set_tracking_rate({0: "sidereal", 1: "lunar", 2: "solar"}.get(self._rate, "sidereal"))
                return "1"
            if cmd.startswith("SR") and len(cmd) == 3:
                self._arrow = int(cmd[2])
                return "1"
            if cmd in ("mn", "ms", "me", "mw"):
                d = {"mn": "S", "ms": "N", "me": "W", "mw": "E"}[cmd]  # mn = Dec-, ms = Dec+, me = RA-, mw = RA+
                m.move_x(d, ARROW_X[self._arrow])
                return None
            if cmd in ("qR", "qD"):
                m.stop("E" if cmd == "qR" else "N")
                return "1"
            if len(cmd) == 7 and cmd[:2] in ("ZS", "ZQ", "ZE", "ZC"):
                if self.firmware < "210101":
                    return None
                m.pulse_guide({"ZS": "E", "ZQ": "W", "ZE": "N", "ZC": "S"}[cmd[:2]], int(cmd[2:]))
                return None
            if len(cmd) == 7 and cmd[:2] in ("Mn", "Ms", "Me", "Mw"):
                m.pulse_guide(cmd[1].upper(), int(cmd[2:]))
                return None
        except Exception:  # noqa: BLE001
            log.exception("fake ioptron %s", cmd)
            return "0"
        return None
