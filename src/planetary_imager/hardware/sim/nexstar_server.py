"""A fake Celestron hand controller (NexStar serial protocol) over TCP, backed by a SimMount."""
from __future__ import annotations

import logging
import socket
import threading

from .mount import SimMount

log = logging.getLogger(__name__)

#: fixed rates 1..9 as multiples of the sidereal rate (roughly a NexStar+ hand controller's)
FIXED_RATE_X = {1: 2, 2: 4, 3: 8, 4: 16, 5: 32, 6: 120, 7: 240, 8: 480, 9: 960}
#: command lengths by first byte (the 'P' passthrough is always 8 bytes, 'r' 18)
LENGTHS = {b"K": 2, b"V": 1, b"m": 1, b"t": 1, b"T": 2, b"J": 1, b"L": 1, b"M": 1, b"e": 1, b"r": 18, b"w": 1,
           b"p": 1, b"P": 8}


class FakeNexStarServer:
    def __init__(self, mount: SimMount, host: str = "127.0.0.1", port: int = 0, *,
                 motor_version: tuple[int, int] = (7, 11), hc_version: tuple[int, int] = (5, 33),
                 aligned: bool = True, synscan: bool = False) -> None:
        """synscan: a Sky-Watcher SynScan hand controller, which speaks nearly the same."""
        self.mount = mount
        mount.connect()
        self.motor_version = motor_version
        self.hc_version = hc_version
        self.aligned = aligned
        self.synscan = synscan
        self.model = 20 if mount.sky.mount_type == "eq" else 12  # Advanced VX / NexStar 6/8 SE
        self.track_mode = 2 if mount.sky.mount_type == "eq" else 1
        if self.track_mode == 2 and (mount.sky.latitude or 0) < 0:
            self.track_mode = 3
        self.log: list[bytes] = []
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind((host, port))
        self._srv.listen(4)
        self.host, self.port = self._srv.getsockname()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True, name="fake-nexstar")

    def start(self) -> "FakeNexStarServer":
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
                while buf:
                    n = LENGTHS.get(buf[:1])
                    if n is None:  # unknown command: skip a byte (the real handset would answer nothing)
                        buf = buf[1:]
                        continue
                    if len(buf) < n:
                        break
                    cmd, buf = buf[:n], buf[n:]
                    reply = self.handle(cmd)
                    if reply is not None:
                        try:
                            conn.sendall(reply)
                        except OSError:
                            return

    def _dec_positive_is_north(self) -> bool:
        return self.mount.get_pier_side() != "E"

    def handle(self, cmd: bytes) -> bytes | None:
        m = self.mount
        self.log.append(cmd)
        c = cmd[:1]
        try:
            if c == b"K":
                return cmd[1:2] + b"#"
            if c == b"V":
                return b"042705#" if self.synscan else bytes(self.hc_version) + b"#"  # (4.39.05)
            if c == b"m":
                return bytes([self.model]) + b"#"
            if c == b"t":
                return bytes([self.track_mode]) + b"#"
            if c == b"T":
                self.track_mode = cmd[1]
                m.set_tracking(cmd[1] != 0)
                return b"#"
            if c == b"J":
                return bytes([1 if self.aligned else 0]) + b"#"
            if c == b"L":
                return (b"1" if m.is_slewing() else b"0") + b"#"
            if c == b"M":
                m.abort()
                return b"#"
            if c == b"e":
                ra, dec = m.get_radec()
                a = int(round(ra / 24.0 * 2**32)) % 2**32
                b = int(round((dec % 360.0) / 360.0 * 2**32)) % 2**32
                return f"{a:08X},{b:08X}#".encode("ascii")
            if c == b"r":
                a, b = cmd[1:].decode("ascii").split(",")
                dec = int(b, 16) / 2**32 * 360.0
                m.goto(int(a, 16) / 2**32 * 24.0, dec - 360.0 if dec > 180.0 else dec)
                return b"#"
            if c == b"w":
                def dms(v: float) -> list[int]:
                    s = int(round(abs(v) * 3600))
                    return [s // 3600, s // 60 % 60, s % 60]

                lat, lon = m.get_latitude() or 0.0, m.get_longitude() or 0.0
                return bytes(dms(lat) + [1 if lat < 0 else 0] + dms(lon) + [1 if lon < 0 else 0]) + b"#"
            if c == b"p":
                side = m.get_pier_side()
                return (b"W" if side == "E" else b"E") + b"#"  # Celestron's letter is the other side
            if c == b"P":
                return self._passthrough(cmd)
        except Exception:  # noqa: BLE001
            log.exception("fake nexstar %r", cmd)
        return b"#"

    def _passthrough(self, cmd: bytes) -> bytes:
        m = self.mount
        _, ln, axis, msg, d1, d2, _, n = cmd
        if msg == 254:
            return bytes(self.motor_version) + b"#"
        if msg in (36, 37):
            if d1 == 0:
                m.stop("E" if axis == 16 else "N")
            else:
                positive = msg == 36
                if axis == 16:
                    m.move_x("W" if positive else "E", FIXED_RATE_X[d1])
                else:
                    north = positive == self._dec_positive_is_north()
                    m.move_x("N" if north else "S", FIXED_RATE_X[d1])
            return b"#"
        if msg in (6, 7) and axis == 16 and ln == 3:
            rate = {0xFFFF: "sidereal", 0xFFFE: "solar", 0xFFFD: "lunar"}.get(d1 << 8 | d2)
            if rate:
                m.set_tracking_rate(rate)
            return b"#"
        if msg == 0x26:
            if self.motor_version < (6, 12):
                return b"\x01#"  # an error: one byte more than asked for
            rate = d1 - 256 if d1 > 127 else d1
            if rate and d2:
                if axis == 16:
                    direction = "W" if rate > 0 else "E"
                else:
                    direction = "N" if (rate > 0) == self._dec_positive_is_north() else "S"
                m.pulse_guide(direction, d2 * 10)
            return b"#"
        return bytes(n) + b"#"
