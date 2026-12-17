"""A fake OnStep controller: LX200 subset over TCP, backed by a SimMount."""
from __future__ import annotations

import logging
import socket
import threading

from ..onstep import format_dec, format_ra, parse_dec, parse_ra
from .mount import SimMount

log = logging.getLogger(__name__)


class FakeOnStepServer:
    def __init__(self, mount: SimMount, host: str = "127.0.0.1", port: int = 0) -> None:
        self.mount = mount
        mount.connect()
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind((host, port))
        self._srv.listen(4)
        self.host, self.port = self._srv.getsockname()
        self._target = [0.0, 0.0]
        self._rate = "center"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True, name="fake-onstep")
        self.log: list[str] = []

    def start(self) -> "FakeOnStepServer":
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
                while b"#" in buf:
                    raw, buf = buf.split(b"#", 1)
                    cmd = raw.decode("ascii", "replace").lstrip("\x06").lstrip(":")
                    reply = self.handle(cmd)
                    if reply is not None:
                        conn.sendall(reply.encode("ascii"))

    def handle(self, cmd: str) -> str | None:
        m = self.mount
        self.log.append(cmd)
        try:
            if cmd == "GVP":
                return "On-Step#"
            if cmd == "GVN":
                return "4.24s#"
            if cmd == "GR":
                return format_ra(m.get_radec()[0]) + "#"
            if cmd == "GD":
                return format_dec(m.get_radec()[1]) + "#"
            if cmd == "GS":
                return format_ra(m.get_sidereal_time()) + "#"
            if cmd == "Gt":  # low precision, as OnStep answers: sDD*MM
                lat = m.get_latitude()
                a = int(round(abs(lat) * 60))
                return f"{'-' if lat < 0 else '+'}{a // 60:02d}*{a % 60:02d}#"
            if cmd == "Gg":  # LX200: west positive, sDDD*MM
                lon = -m.get_longitude()
                a = int(round(abs(lon) * 60))
                return f"{'-' if lon < 0 else '+'}{a // 60:03d}*{a % 60:02d}#"
            if cmd == "Gm":
                return (m.get_pier_side() or "N") + "#"
            if cmd.startswith("Sr"):
                self._target[0] = parse_ra(cmd[2:])
                return "1"
            if cmd.startswith("Sd"):
                self._target[1] = parse_dec(cmd[2:])
                return "1"
            if cmd == "MS":
                m.goto(*self._target)
                return "0"
            if cmd == "D":
                return ("\x7f#" if m.is_slewing() else "#")
            if cmd.startswith("Mg") and len(cmd) > 3:
                m.pulse_guide(cmd[2].upper(), int(cmd[3:]))
                return None
            if cmd in ("Mn", "Ms", "Me", "Mw"):
                m.move(cmd[1].upper(), self._rate)
                return None
            if cmd == "Q":
                m.abort()
                return None
            if cmd in ("Qn", "Qs", "Qe", "Qw"):
                m.stop(cmd[1].upper())
                return None
            if cmd in ("RG", "RC", "RM", "RS"):
                self._rate = {"RG": "guide", "RC": "center", "RM": "find", "RS": "slew"}[cmd]
                return None
            if cmd in ("TQ", "TL", "TS"):
                m.set_tracking_rate({"TQ": "sidereal", "TL": "lunar", "TS": "solar"}[cmd])
                return None
            if cmd.startswith("SX93,"):  # GoTo rate preset 1..5 = 200 .. 50 %
                pct = {"1": 200, "2": 150, "3": 100, "4": 75, "5": 50}.get(cmd[5:])
                return "1" if pct is not None and m.set_slew_speed(pct) else "0"
            if cmd == "GU":
                return ("" if m.is_slewing() else "N") + "p#"
        except Exception:  # noqa: BLE001
            log.exception("fake onstep %s", cmd)
            return "0"
        return None
