"""Fake LX200-family controllers over TCP, backed by a SimMount: OnStep (the default), a ZWO AM mount and a
classic Meade LX200 handset. Each answers the way its real counterpart does (see lx200.py), so the real
drivers can be tested and tried end to end without hardware."""
from __future__ import annotations

import logging
import socket
import threading

from ..lx200 import ENCODING, format_dec, format_dec_low, format_ra, format_ra_low, parse_dec, parse_ra
from .mount import SimMount

log = logging.getLogger(__name__)

DIALECTS = ("onstep", "zwo", "meade")


class FakeLx200Server:
    #: OnStep: how long it catches up with the sky after a GoTo (a real alt-az one: 4-5 s). It says "arrived" (':D#')
    #: before that, but refuses to move
    sync_s = 0.5

    def __init__(self, mount: SimMount, host: str = "127.0.0.1", port: int = 0, dialect: str = "onstep") -> None:
        if dialect not in DIALECTS:
            raise ValueError(dialect)
        self.dialect = dialect
        self.mount = mount
        mount.connect()
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind((host, port))
        self._srv.listen(4)
        self.host, self.port = self._srv.getsockname()
        self._target = [0.0, 0.0]
        self._rate = "center"
        self._high_precision = dialect != "meade"  # a classic LX200 starts in low precision (:U# toggles)
        #: OnStep's standby after power-on: it moves only after it has tracked once, or on a GoTo
        self.standby = dialect == "onstep" and not mount.tracking
        self.parked = False  # OnStep: then it refuses to move and to track
        self._error = 0  # of the last command, for OnStep's ':GE#'
        mount.pulses_turn_axes = dialect == "onstep"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True, name=f"fake-{dialect}")
        self.log: list[str] = []

    def start(self) -> "FakeLx200Server":
        self._thread.start()
        return self

    def close(self) -> None:
        self._stop.set()
        self._srv.close()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _client(self, conn: socket.socket) -> None:
        buf = b""
        with conn:
            while not self._stop.is_set():
                try:
                    data = conn.recv(256)
                except OSError:
                    return
                if not data:
                    return
                buf += data
                while True:
                    if buf.startswith(b"\x06"):  # ACK: the alignment mode, no '#'
                        buf = buf[1:]
                        reply = self.handle("\x06")
                    elif b"#" in buf:
                        raw, buf = buf.split(b"#", 1)
                        reply = self.handle(raw.decode("ascii", "replace").lstrip(":"))
                    else:
                        break
                    if reply is not None:
                        try:
                            conn.sendall(reply.encode(ENCODING))
                        except OSError:
                            return

    # -- the commands ---------------------------------------------------------------------------
    def _ra(self, h: float) -> str:
        return (format_ra(h) if self._high_precision else format_ra_low(h)) + "#"

    def _dec(self, d: float) -> str:
        return self._degrees(format_dec(d) if self._high_precision else format_dec_low(d)) + "#"

    def _degrees(self, text: str) -> str:
        """A real Meade handset sends its display's degree sign, the byte 0xDF, and ' before the seconds."""
        return text.replace("*", "\xdf").replace(":", "'") if self.dialect == "meade" else text

    def _syncing(self) -> bool:
        return self.dialect == "onstep" and self.mount.sky.clock() - self.mount.slew_ended < self.sync_s

    def _refuses(self) -> bool:
        """OnStep refuses a move without an answer: only ':GE#', sent next, tells why."""
        self._error = 17 if self.standby else 18 if self.parked else 22 if self._syncing() else 0
        return self._error != 0

    def handle(self, cmd: str) -> str | None:
        m = self.mount
        z, meade = self.dialect == "zwo", self.dialect == "meade"
        self.log.append(cmd)
        last, self._error = self._error, 0
        try:
            if cmd == "GE" and self.dialect == "onstep":
                return f"{last:02d}#"
            if cmd == "\x06":
                return ("A" if m.sky.mount_type == "altaz" else "P") if meade else None
            if cmd == "GVP":
                return {"onstep": "On-Step#", "zwo": "AM5#", "meade": "Autostar#"}[self.dialect]
            if cmd == "GVN":
                return "4.24s#" if self.dialect == "onstep" else "43Eg#"
            if cmd == "GV" and z:
                return "1.3.0#"
            if cmd == "Ggr" and z:
                return f"{m.guide_rate:.2f}#"
            if cmd == "U" and meade:
                self._high_precision = not self._high_precision
                return None
            if cmd == "GR":
                return self._ra(m.get_radec()[0])
            if cmd == "GD":
                return self._dec(m.get_radec()[1])
            if cmd == "GS":
                return format_ra(m.get_sidereal_time()) + "#"
            if cmd == "Gt":  # low precision, as OnStep answers: sDD*MM
                lat = m.get_latitude()
                a = int(round(abs(lat) * 60))
                return self._degrees(f"{'-' if lat < 0 else '+'}{a // 60:02d}*{a % 60:02d}#")
            if cmd == "Gg":  # LX200: west positive, sDDD*MM
                lon = -m.get_longitude()
                a = int(round(abs(lon) * 60))
                return self._degrees(f"{'-' if lon < 0 else '+'}{a // 60:03d}*{a % 60:02d}#")
            if cmd == "Gm" and not meade:
                return (m.get_pier_side() or "N") + "#"
            if cmd.startswith("Sr"):
                self._target[0] = parse_ra(cmd[2:])
                return "1"
            if cmd.startswith("Sd"):
                self._target[1] = parse_dec(cmd[2:])
                return "1"
            if cmd == "MS":
                if meade and self._target[1] < -60:
                    return "1Object Below Horizon#"
                self.standby = self.standby and self.parked
                if self.parked:
                    return "4"
                if self._refuses():
                    return str(self._error - 14)
                m.goto(*self._target)
                return "0"
            if cmd == "D":  # (a classic LX200: a bar of 0xFF characters, and spaces when it has arrived)
                bar, none = ("\xff" * 8, " " * 8) if meade else ("\x7f", "")
                return (bar if m.is_slewing() else none) + "#"
            if cmd.startswith("Mg") and len(cmd) > 3 and not meade:
                if z and not m.tracking or self._refuses():  # ZWO: guide commands only while tracking
                    return None
                m.pulse_guide(cmd[2].upper(), int(cmd[3:]))
                return None
            if cmd in ("Mn", "Ms", "Me", "Mw"):
                if self._refuses():
                    return None
                if z:
                    m.move_x(cmd[1].upper(), self._rate)
                else:
                    m.move(cmd[1].upper(), self._rate)
                return None
            if cmd == "Q":
                m.abort()
                return None
            if cmd in ("Qn", "Qs", "Qe", "Qw"):
                m.stop(cmd[1].upper())
                return None
            if cmd in ("RG", "RC", "RM", "RS") and not z:
                self._rate = {"RG": "guide", "RC": "center", "RM": "find", "RS": "slew"}[cmd]
                return None
            if z and len(cmd) == 2 and cmd[0] == "R" and cmd[1].isdigit():  # :R0# .. :R9#
                self._rate = (0.25, 0.5, 1, 2, 4, 8, 20, 60, 720, 1440)[int(cmd[1])]
                return None
            if cmd in ("TQ", "TL", "TS"):
                m.set_tracking_rate({"TQ": "sidereal", "TL": "lunar", "TS": "solar"}[cmd])
                return None
            if cmd in ("Te", "Td") and not meade:
                self._error = 9 if self.parked and cmd == "Te" else 22 if self._syncing() else 0
                if self._error:
                    return "0"
                self.standby = self.standby and cmd == "Td"
                m.set_tracking(cmd == "Te")
                return "1"
            if cmd.startswith("SX93,") and self.dialect == "onstep":  # GoTo rate preset 1..5 = 200 .. 50 %
                pct = {"1": 200, "2": 150, "3": 100, "4": 75, "5": 50}.get(cmd[5:])
                return "1" if pct is not None and m.set_slew_speed(pct) else "0"
            if cmd == "GU" and not meade:
                st = ("" if m.tracking else "n") + ("" if m.is_slewing() or self._syncing() else "N") + "pP"[self.parked]
                if z:
                    st += "Z" if m.sky.mount_type == "altaz" else "G"
                else:
                    st += "A" if m.sky.mount_type == "altaz" else "E"
                return st + "#"
            if cmd == "Gps" and z:
                return "0#"
        except Exception:  # noqa: BLE001
            log.exception("fake %s %s", self.dialect, cmd)
            return "0"
        return None


class FakeOnStepServer(FakeLx200Server):
    """A fake OnStep controller (LX200 subset over TCP)."""

    def __init__(self, mount: SimMount, host: str = "127.0.0.1", port: int = 0) -> None:
        super().__init__(mount, host, port, dialect="onstep")
