"""A fake Alpaca telescope (HTTP, plus the discovery responder), backed by a SimMount."""
from __future__ import annotations

import json
import logging
import socket
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..alpaca import DISCOVERY_MESSAGE
from ..ascom_common import SIDEREAL_DEG_S
from .mount import SimMount

log = logging.getLogger(__name__)

NOT_IMPLEMENTED, INVALID_VALUE, NOT_CONNECTED, INVALID_OPERATION = 0x400, 0x401, 0x407, 0x40B


class FakeAlpacaServer:
    def __init__(self, mount: SimMount, host: str = "127.0.0.1", port: int = 0, *, discovery_port: int | None = 0,
                 name: str = "Simulated Alpaca mount", can_pulse: bool = True) -> None:
        self.mount = mount
        mount.connect()
        self.name = name
        self.can_pulse = can_pulse
        self.connected = False
        self.log: list[tuple[str, str, dict]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:  # quiet
                pass

            def _reply(self, value=None, err: int = 0, msg: str = "", status: int = 200) -> None:
                body = json.dumps({"Value": value, "ErrorNumber": err, "ErrorMessage": msg,
                                   "ClientTransactionID": 0, "ServerTransactionID": 0}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                u = urllib.parse.urlsplit(self.path)
                q = {k.lower(): v[-1] for k, v in urllib.parse.parse_qs(u.query).items()}
                fake._dispatch(self, "GET", u.path, q)

            def do_PUT(self) -> None:  # noqa: N802
                u = urllib.parse.urlsplit(self.path)
                n = int(self.headers.get("Content-Length", "0") or 0)
                form = urllib.parse.parse_qs(self.rfile.read(n).decode("ascii", "replace"))
                fake._dispatch(self, "PUT", u.path, {k: v[-1] for k, v in form.items()})

        self._http = ThreadingHTTPServer((host, port), Handler)
        self.host, self.port = self._http.server_address[:2]
        self._threads = [threading.Thread(target=self._http.serve_forever, daemon=True, name="fake-alpaca")]
        self._udp = None
        if discovery_port is not None:
            self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._udp.bind((host, discovery_port))
            self.discovery_port = self._udp.getsockname()[1]
            self._threads.append(threading.Thread(target=self._discovery, daemon=True, name="fake-alpaca-disc"))

    def start(self) -> "FakeAlpacaServer":
        for t in self._threads:
            t.start()
        return self

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()
        if self._udp:
            self._udp.close()

    def _discovery(self) -> None:
        while True:
            try:
                data, addr = self._udp.recvfrom(256)
            except OSError:
                return
            if data.startswith(DISCOVERY_MESSAGE):
                try:
                    self._udp.sendto(json.dumps({"AlpacaPort": self.port}).encode(), addr)
                except OSError:
                    return

    # -- the API ---------------------------------------------------------------------------
    def _dispatch(self, h, method: str, path: str, args: dict) -> None:
        parts = [p for p in path.split("/") if p]
        self.log.append((method, path, args))
        if parts[:3] == ["management", "v1", "configureddevices"]:
            return h._reply([{"DeviceName": self.name, "DeviceType": "Telescope", "DeviceNumber": 0,
                              "UniqueID": "sim-0"}])
        if len(parts) != 5 or parts[:4] != ["api", "v1", "telescope", "0"]:
            return h._reply(status=400, err=INVALID_VALUE, msg="unknown device")
        name = parts[4]
        try:
            value = self._get(name, args) if method == "GET" else self._put(name, args)
        except KeyError:
            return h._reply(err=NOT_IMPLEMENTED, msg=f"{name} is not implemented")
        except _Err as e:
            return h._reply(err=e.code, msg=str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("fake alpaca %s", name)
            return h._reply(err=0x500, msg=str(e))
        h._reply(value)

    def _need(self) -> None:
        if not self.connected:
            raise _Err(NOT_CONNECTED, "not connected")

    def _get(self, name: str, a: dict):
        m = self.mount
        if name == "connected":
            return self.connected
        if name in ("name", "description"):
            return self.name
        static = {"canpulseguide": self.can_pulse, "canslewasync": True, "canslew": True, "cansettracking": True,
                  "cansetpierside": False, "cansetguiderates": False, "canmoveaxis": True}
        if name in static:
            return static[name]
        if name == "axisrates":
            return [{"Minimum": 0.0, "Maximum": 4.0}]
        self._need()
        if name == "rightascension":
            return m.get_radec()[0]
        if name == "declination":
            return m.get_radec()[1]
        if name == "siderealtime":
            return m.get_sidereal_time()
        if name == "sitelatitude":
            return m.get_latitude()
        if name == "sitelongitude":
            return m.get_longitude()
        if name == "sideofpier":
            return {"E": 0, "W": 1}.get(m.get_pier_side() or "", -1)
        if name == "alignmentmode":
            return 0 if m.sky.mount_type == "altaz" else 2
        if name == "tracking":
            return m.tracking
        if name == "slewing":
            return m.is_slewing()
        if name == "ispulseguiding":
            return m.is_pulse_guiding()
        if name == "guideraterightascension":
            return m.guide_rate * SIDEREAL_DEG_S
        raise KeyError(name)

    def _put(self, name: str, a: dict):
        m = self.mount
        if name == "connected":
            self.connected = a["Connected"] == "True"
            return None
        self._need()
        if name == "tracking":
            m.set_tracking(a["Tracking"] == "True")
        elif name == "trackingrate":
            m.set_tracking_rate({"0": "sidereal", "1": "lunar", "2": "solar"}[a["TrackingRate"]])
        elif name == "pulseguide":
            if not self.can_pulse:
                raise KeyError(name)
            m.pulse_guide("NSEW"[int(a["Direction"])], int(a["Duration"]))
        elif name in ("slewtocoordinatesasync", "slewtocoordinates"):
            if not m.tracking:
                raise _Err(INVALID_OPERATION, "not tracking")
            m.goto(float(a["RightAscension"]), float(a["Declination"]))
        elif name == "abortslew":
            m.abort()
        elif name == "moveaxis":
            axis, rate = int(a["Axis"]), float(a["Rate"])
            if axis not in (0, 1) or abs(rate) > 4.0:
                raise _Err(INVALID_VALUE, "bad axis or rate")
            if rate == 0:
                m.stop("E" if axis == 0 else "N")
            else:
                d = ("E" if rate > 0 else "W") if axis == 0 else ("N" if rate > 0 else "S")
                m.move_x(d, abs(rate) / SIDEREAL_DEG_S)
        else:
            raise KeyError(name)
        return None


class _Err(Exception):
    def __init__(self, code: int, msg: str) -> None:
        super().__init__(msg)
        self.code = code
