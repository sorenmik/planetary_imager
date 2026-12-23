"""A fake INDI server with one telescope driver, backed by a SimMount (the INDI XML protocol over TCP)."""
from __future__ import annotations

import logging
import socket
import threading
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

from ..lx200 import format_dec, format_ra
from .mount import SimMount

log = logging.getLogger(__name__)

SLEW_RATES = ["1x", "2x", "8x", "16x", "64x", "128x", "256x", "512x", "MAX"]
SLEW_X = [1, 2, 8, 16, 64, 128, 256, 512, 960]


class FakeIndiServer:
    def __init__(self, mount: SimMount, host: str = "127.0.0.1", port: int = 0,
                 device: str = "Telescope Simulator", fail_connect: bool = False) -> None:
        self.mount = mount
        self.device = device
        self.fail_connect = fail_connect
        self.goto_delay_s = 0.0  # a GoTo reaches the driver this late (position reports are on their way meanwhile)
        self.refuse_goto = ""  # "once": the refusal is followed by the usual reports, "stays": they say "Alert" too
        self._refused = False
        self.connected = False
        self.log: list[str] = []
        self._slew = 4
        self._track_mode = "TRACK_SIDEREAL"
        self._clients: list[socket.socket] = []
        self._lock = threading.Lock()
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind((host, port))
        self._srv.listen(4)
        self.host, self.port = self._srv.getsockname()
        self._stop = threading.Event()
        self._threads = [threading.Thread(target=self._serve, daemon=True, name="fake-indi"),
                         threading.Thread(target=self._tick, daemon=True, name="fake-indi-tick")]

    def start(self) -> "FakeIndiServer":
        for t in self._threads:
            t.start()
        return self

    def close(self) -> None:
        self._stop.set()
        self._srv.close()
        with self._lock:
            for c in self._clients:
                try:
                    c.close()
                except OSError:
                    pass

    # -- sending --------------------------------------------------------------------------
    def _send(self, xml: str) -> None:
        data = xml.encode("utf-8")
        with self._lock:
            for c in list(self._clients):
                try:
                    c.sendall(data)
                except OSError:
                    self._clients.remove(c)

    def _vec(self, kind: str, verb: str, name: str, elems: list[tuple[str, object]], state: str = "Ok",
             rule: str = "", perm: str = "rw", message: str = "") -> str:
        attrs = f" device={quoteattr(self.device)} name={quoteattr(name)} state={quoteattr(state)}"
        if verb == "def":
            attrs += f" perm={quoteattr(perm)} label={quoteattr(name)} group='Main'"
            if rule:
                attrs += f" rule={quoteattr(rule)}"
        if message:
            attrs += f" message={quoteattr(message)}"
        one = "def" if verb == "def" else "one"
        body = "".join(f"<{one}{kind} name={quoteattr(n)}>{escape(self._fmt(v))}</{one}{kind}>" for n, v in elems)
        return f"<{verb}{kind}Vector{attrs}>{body}</{verb}{kind}Vector>"

    @staticmethod
    def _fmt(v) -> str:
        if isinstance(v, bool):
            return "On" if v else "Off"
        return str(v)

    def _base_props(self) -> str:
        return (self._vec("Switch", "def", "CONNECTION", [("CONNECT", self.connected),
                                                           ("DISCONNECT", not self.connected)], rule="OneOfMany")
                + self._vec("Text", "def", "DRIVER_INFO", [("DRIVER_NAME", "Telescope Simulator"),
                                                           ("DRIVER_EXEC", "indi_simulator_telescope"),
                                                           ("DRIVER_INTERFACE", "5")], perm="ro")
                + self._vec("Text", "def", "DEVICE_PORT", [("PORT", "/dev/ttyUSB0")]))

    def _coords(self, verb: str = "set") -> str:
        ra, dec = self.mount.get_radec()
        state = "Alert" if self._refused else "Busy" if self.mount.is_slewing() else "Ok"
        # sexagesimal, as some drivers send them
        return self._vec("Number", verb, "EQUATORIAL_EOD_COORD", [("RA", format_ra(ra)),
                                                                   ("DEC", format_dec(dec).replace("*", ":"))],
                         state=state)

    def _mount_props(self) -> str:
        m = self.mount
        side = m.get_pier_side()
        return (self._coords("def")
                + self._vec("Switch", "def", "ON_COORD_SET", [("TRACK", True), ("SLEW", False), ("SYNC", False)],
                            rule="OneOfMany")
                + self._vec("Switch", "def", "TELESCOPE_ABORT_MOTION", [("ABORT", False)], rule="AtMostOne")
                + self._vec("Switch", "def", "TELESCOPE_MOTION_NS", [("MOTION_NORTH", False),
                                                                     ("MOTION_SOUTH", False)], rule="AtMostOne")
                + self._vec("Switch", "def", "TELESCOPE_MOTION_WE", [("MOTION_WEST", False),
                                                                     ("MOTION_EAST", False)], rule="AtMostOne")
                + self._vec("Switch", "def", "TELESCOPE_SLEW_RATE",
                            [(r, i == self._slew) for i, r in enumerate(SLEW_RATES)], rule="OneOfMany")
                + self._vec("Switch", "def", "TELESCOPE_TRACK_MODE",
                            [(n, n == self._track_mode) for n in ("TRACK_SIDEREAL", "TRACK_SOLAR", "TRACK_LUNAR",
                                                                  "TRACK_CUSTOM")], rule="OneOfMany")
                + self._vec("Switch", "def", "TELESCOPE_TRACK_STATE", [("TRACK_ON", m.tracking),
                                                                       ("TRACK_OFF", not m.tracking)],
                            rule="OneOfMany")
                + self._vec("Switch", "def", "TELESCOPE_PIER_SIDE", [("PIER_WEST", side == "W"),
                                                                     ("PIER_EAST", side == "E")],
                            rule="AtMostOne", perm="ro")
                + self._vec("Number", "def", "GEOGRAPHIC_COORD", [("LAT", m.get_latitude()),
                                                                  ("LONG", (m.get_longitude() or 0.0) % 360.0),
                                                                  ("ELEV", 0)])
                + self._vec("Number", "def", "TELESCOPE_TIMED_GUIDE_NS", [("TIMED_GUIDE_N", 0),
                                                                          ("TIMED_GUIDE_S", 0)])
                + self._vec("Number", "def", "TELESCOPE_TIMED_GUIDE_WE", [("TIMED_GUIDE_W", 0),
                                                                          ("TIMED_GUIDE_E", 0)])
                + self._vec("Number", "def", "GUIDE_RATE", [("GUIDE_RATE_WE", m.guide_rate),
                                                            ("GUIDE_RATE_NS", m.guide_rate)]))

    # -- the connections ------------------------------------------------------------------
    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            with self._lock:
                self._clients.append(conn)
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _tick(self) -> None:
        while not self._stop.wait(0.1):
            if self.connected:
                try:
                    self._send(self._coords())
                except Exception:  # noqa: BLE001
                    log.exception("fake indi tick")

    def _client(self, conn: socket.socket) -> None:
        parser = ET.XMLPullParser(events=("start", "end"))
        parser.feed(b"<indi>")
        depth = 0
        while not self._stop.is_set():
            try:
                data = conn.recv(65536)
            except OSError:
                return
            if not data:
                return
            parser.feed(data)
            for event, el in parser.read_events():
                if event == "start":
                    depth += 1
                    continue
                depth -= 1
                if depth == 1:
                    self._handle(el)

    def _handle(self, el: ET.Element) -> None:
        m = self.mount
        tag = el.tag
        self.log.append(ET.tostring(el, encoding="unicode"))
        if tag == "getProperties":
            self._send(self._base_props() + (self._mount_props() if self.connected else ""))
            return
        if el.get("device") not in (None, self.device):
            return
        name = el.get("name", "")
        vals = {c.get("name"): (c.text or "").strip() for c in el}
        if tag == "newSwitchVector":
            on = [k for k, v in vals.items() if v == "On"]
            if name == "CONNECTION":
                if "CONNECT" in on:
                    if self.fail_connect:
                        self._send(self._vec("Switch", "set", "CONNECTION", [("CONNECT", False),
                                                                             ("DISCONNECT", True)],
                                             state="Alert", message="Failed to connect to port /dev/ttyUSB0"))
                        return
                    m.connect()
                    self.connected = True
                    self._send(self._vec("Switch", "set", "CONNECTION", [("CONNECT", True), ("DISCONNECT", False)])
                               + self._mount_props())
                else:
                    self.connected = False
                    self._send(self._vec("Switch", "set", "CONNECTION", [("CONNECT", False), ("DISCONNECT", True)])
                               + f"<delProperty device={quoteattr(self.device)} name='EQUATORIAL_EOD_COORD'/>")
                return
            if name == "TELESCOPE_ABORT_MOTION":
                m.abort()
            elif name == "TELESCOPE_SLEW_RATE" and on:
                self._slew = SLEW_RATES.index(on[0])
            elif name == "TELESCOPE_TRACK_MODE" and on:
                self._track_mode = on[0]
                m.set_tracking_rate({"TRACK_SIDEREAL": "sidereal", "TRACK_SOLAR": "solar",
                                     "TRACK_LUNAR": "lunar"}.get(on[0], "sidereal"))
            elif name == "TELESCOPE_TRACK_STATE" and on:
                m.set_tracking(on[0] == "TRACK_ON")
            elif name in ("TELESCOPE_MOTION_NS", "TELESCOPE_MOTION_WE"):
                axis = "N" if name.endswith("NS") else "E"
                if on:
                    d = {"MOTION_NORTH": "N", "MOTION_SOUTH": "S", "MOTION_WEST": "W", "MOTION_EAST": "E"}[on[0]]
                    m.move_x(d, SLEW_X[self._slew])
                else:
                    m.stop(axis)
            self._send(self._vec("Switch", "set", name, [(k, v == "On") for k, v in vals.items()]))
            return
        if tag == "newNumberVector":
            if name == "EQUATORIAL_EOD_COORD":
                if self.goto_delay_s:
                    self._stop.wait(self.goto_delay_s)  # (_tick goes on reporting the position, with "Ok")
                if self.refuse_goto:
                    self._refused = self.refuse_goto == "stays"
                    ra, dec = m.get_radec()
                    self._send(self._vec("Number", "set", name, [("RA", ra), ("DEC", dec)], state="Alert",
                                         message="below the horizon"))
                    return
                m.goto(float(vals["RA"]), float(vals["DEC"]))
                self._send(self._coords())
                return
            if name in ("TELESCOPE_TIMED_GUIDE_NS", "TELESCOPE_TIMED_GUIDE_WE"):
                for k, v in vals.items():
                    ms = int(float(v))
                    if ms > 0:
                        m.pulse_guide(k[-1], ms)
                self._send(self._vec("Number", "set", name, [(k, 0) for k in vals], state="Busy"))

                def done() -> None:
                    self._send(self._vec("Number", "set", name, [(k, 0) for k in vals], state="Ok"))

                t = threading.Timer(max(float(v) for v in vals.values()) / 1000.0, done)
                t.daemon = True
                t.start()
            return
        if tag == "newTextVector":
            self._send(self._vec("Text", "set", name, list(vals.items())))
