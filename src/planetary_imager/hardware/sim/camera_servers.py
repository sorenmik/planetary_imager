"""Fake network cameras for the tests: an Alpaca camera (HTTP) and an INDI camera driver (XML over TCP), both
exposing a FakeSensor (a 12-bit camera)."""
from __future__ import annotations

import base64
import json
import socket
import struct
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape, quoteattr

import numpy as np

from ..camera import Roi
from ..cameras import fits
from .fake_sdks import FakeSensor, fake_info

MAX_ADU = 4095


def _expose(sensor: FakeSensor, roi: Roi, seconds: float) -> np.ndarray:
    time.sleep(min(seconds, 0.05))
    with sensor.lock:
        sensor.roi, sensor.bit_depth, sensor.exposure_us = roi, 16, int(seconds * 1e6)
    return sensor.render() >> 4  # 0…4095


class FakeAlpacaCamera:
    """GET/PUT /api/v1/camera/0/…, ImageBytes when asked for (imagebytes=False: JSON only)."""

    def __init__(self, sensor: FakeSensor | None = None, imagebytes: bool = True) -> None:
        self.sensor = sensor or FakeSensor(fake_info("Alpaca Sim Camera", 1280, 960, 3.75))
        self.imagebytes = imagebytes
        self.connected = False
        self.v = {"BinX": 1, "BinY": 1, "StartX": 0, "StartY": 0, "NumX": self.sensor.info.max_width,
                  "NumY": self.sensor.info.max_height, "Gain": 100, "Offset": 10}
        self.image: np.ndarray | None = None
        self.ready_at = 0.0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:
                pass

            def _send(self, body: bytes, ctype: str) -> None:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _json(self, value=None, err: int = 0, msg: str = "") -> None:
                self._send(json.dumps({"Value": value, "ErrorNumber": err, "ErrorMessage": msg}).encode(),
                           "application/json")

            def do_GET(self) -> None:  # noqa: N802
                fake._handle(self, "GET", urllib.parse.urlsplit(self.path).path, {})

            def do_PUT(self) -> None:  # noqa: N802
                n = int(self.headers.get("Content-Length", "0") or 0)
                form = urllib.parse.parse_qs(self.rfile.read(n).decode("ascii", "replace"))
                fake._handle(self, "PUT", urllib.parse.urlsplit(self.path).path, {k: v[-1] for k, v in form.items()})

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host, self.port = self._http.server_address[:2]
        threading.Thread(target=self._http.serve_forever, daemon=True, name="fake-alpaca-camera").start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()

    def _handle(self, h, method: str, path: str, args: dict) -> None:
        parts = [p for p in path.split("/") if p]
        if parts[:3] == ["management", "v1", "configureddevices"]:
            return h._json([{"DeviceName": "Alpaca Sim Camera", "DeviceType": "Camera", "DeviceNumber": 0,
                             "UniqueID": "cam-0"}])
        name = parts[-1]
        info = self.sensor.info
        if method == "PUT":
            if name == "connected":
                self.connected = args["Connected"].lower() == "true"
            elif name == "startexposure":
                v = self.v
                roi = Roi(int(v["StartX"]), int(v["StartY"]), int(v["NumX"]), int(v["NumY"]), int(v["BinX"]))
                self.image = _expose(self.sensor, roi, float(args["Duration"]))
                self.ready_at = time.monotonic() + 0.01
            elif name == "abortexposure":
                self.image = None
            else:
                key = next(k for k in self.v if k.lower() == name)
                self.v[key] = int(args[key])
            return h._json()
        values = {"connected": self.connected, "cameraxsize": info.max_width, "cameraysize": info.max_height,
                  "maxadu": MAX_ADU, "sensortype": 2 if info.is_color else 0, "bayeroffsetx": 0, "bayeroffsety": 0,
                  "maxbinx": 2, "sensorname": "IMX000", "pixelsizex": info.pixel_um, "exposuremin": 0.00003,
                  "exposuremax": 2000.0, "gain": self.v["Gain"], "gainmin": 0, "gainmax": 500,
                  "offset": self.v["Offset"], "offsetmin": 0, "offsetmax": 255, "ccdtemperature": 21.5,
                  "imageready": self.image is not None and time.monotonic() >= self.ready_at}
        if name in values:
            return h._json(values[name])
        if name == "imagearray" and self.image is not None:
            img = self.image.astype(np.int64)
            if self.imagebytes and "application/imagebytes" in h.headers.get("Accept", ""):
                ih, iw = img.shape
                head = struct.pack("<11i", 1, 0, 0, 0, 44, 2, 8, 2, iw, ih, 0)
                return h._send(head + np.ascontiguousarray(img.T).astype("<u2").tobytes(),
                               "application/imagebytes")
            return h._json(img.T.tolist())
        h._json(err=0x400, msg=f"{name} is not implemented")


class FakeIndiCamera:
    """An INDI server with one CCD driver."""

    def __init__(self, sensor: FakeSensor | None = None, device: str = "CCD Simulator") -> None:
        self.sensor = sensor or FakeSensor(fake_info("CCD Simulator", 1280, 960, 5.2))
        self.device = device
        self.connected = False
        self.blobs = False
        self.frame = [0, 0, self.sensor.info.max_width, self.sensor.info.max_height]
        self.bin = 1
        self.gain = 30.0
        self._clients: list[socket.socket] = []
        self._lock = threading.Lock()
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(4)
        self.host, self.port = self._srv.getsockname()
        self._stop = threading.Event()
        threading.Thread(target=self._serve, daemon=True, name="fake-indi-camera").start()

    def close(self) -> None:
        self._stop.set()
        self._srv.close()
        with self._lock:
            for c in self._clients:
                try:
                    c.close()
                except OSError:
                    pass

    def _send(self, xml: str) -> None:
        with self._lock:
            for c in list(self._clients):
                try:
                    c.sendall(xml.encode())
                except OSError:
                    self._clients.remove(c)

    def _vec(self, kind: str, verb: str, name: str, elems: list, extra: str = "", rule: str = "") -> str:
        dev = quoteattr(self.device)
        one = "def" if verb == "def" else "one"
        body = ""
        for e in elems:
            n, v = e[0], e[1]
            attrs = ""
            if verb == "def" and kind == "Number" and len(e) > 2:
                attrs = f" min='{e[2]}' max='{e[3]}' step='1' format='%g'"
            text = ("On" if v else "Off") if isinstance(v, bool) else str(v)
            body += f"<{one}{kind} name={quoteattr(n)}{attrs}>{escape(text)}</{one}{kind}>"
        r = f" rule='{rule}'" if rule else ""
        return f"<{verb}{kind}Vector device={dev} name={quoteattr(name)} state='Ok' perm='rw'{r}{extra}>{body}" \
               f"</{verb}{kind}Vector>"

    def _base(self) -> str:
        return (self._vec("Text", "def", "DRIVER_INFO", [("DRIVER_NAME", "CCD Simulator"),
                                                         ("DRIVER_INTERFACE", "6")]) +
                self._vec("Switch", "def", "CONNECTION", [("CONNECT", self.connected),
                                                          ("DISCONNECT", not self.connected)], rule="OneOfMany"))

    def _ccd(self) -> str:
        i = self.sensor.info
        return "".join([
            self._vec("Number", "def", "CCD_INFO", [("CCD_MAX_X", i.max_width), ("CCD_MAX_Y", i.max_height),
                                                    ("CCD_PIXEL_SIZE", i.pixel_um), ("CCD_BITSPERPIXEL", 12)]),
            self._vec("Number", "def", "CCD_EXPOSURE", [("CCD_EXPOSURE_VALUE", 0, 0.0001, 3600)]),
            self._vec("Number", "def", "CCD_FRAME", [("X", 0, 0, i.max_width), ("Y", 0, 0, i.max_height),
                                                     ("WIDTH", i.max_width, 8, i.max_width),
                                                     ("HEIGHT", i.max_height, 8, i.max_height)]),
            self._vec("Number", "def", "CCD_BINNING", [("HOR_BIN", 1, 1, 4), ("VER_BIN", 1, 1, 4)]),
            self._vec("Number", "def", "CCD_GAIN", [("GAIN", self.gain, 0, 100)]),
            self._vec("Number", "def", "CCD_TEMPERATURE", [("CCD_TEMPERATURE_VALUE", -10.0, -50, 50)]),
            self._vec("Text", "def", "CCD_CFA", [("CFA_OFFSET_X", "0"), ("CFA_OFFSET_Y", "0"),
                                                 ("CFA_TYPE", i.bayer or "")]),
            self._vec("Switch", "def", "UPLOAD_MODE", [("UPLOAD_CLIENT", True), ("UPLOAD_LOCAL", False)],
                      rule="OneOfMany"),
            f"<defBLOBVector device={quoteattr(self.device)} name='CCD1' state='Idle' perm='ro'>"
            f"<defBLOB name='CCD1'/></defBLOBVector>"])

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            with self._lock:
                self._clients.append(conn)
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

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
                depth += 1 if event == "start" else -1
                if event == "end" and depth == 1:
                    self._handle(el)

    def _handle(self, el: ET.Element) -> None:
        tag, name = el.tag, el.get("name", "")
        vals = {c.get("name"): (c.text or "").strip() for c in el}
        if tag == "getProperties":
            self._send(self._base() + (self._ccd() if self.connected else ""))
        elif tag == "enableBLOB":
            self.blobs = (el.text or "").strip() in ("Also", "Only")
        elif tag == "newSwitchVector" and name == "CONNECTION":
            self.connected = vals.get("CONNECT") == "On"
            self._send(self._vec("Switch", "set", "CONNECTION", [("CONNECT", self.connected),
                                                                 ("DISCONNECT", not self.connected)])
                       + (self._ccd() if self.connected else ""))
        elif tag == "newNumberVector" and name == "CCD_FRAME":
            self.frame = [int(float(vals[k])) for k in ("X", "Y", "WIDTH", "HEIGHT")]
            self._send(self._vec("Number", "set", name, list(vals.items())))
        elif tag == "newNumberVector" and name == "CCD_BINNING":
            self.bin = int(float(vals["HOR_BIN"]))
            self._send(self._vec("Number", "set", name, list(vals.items())))
        elif tag == "newNumberVector" and name == "CCD_GAIN":
            self.gain = float(vals["GAIN"])
            self._send(self._vec("Number", "set", name, [("GAIN", self.gain)]))
        elif tag == "newNumberVector" and name == "CCD_EXPOSURE":
            threading.Thread(target=self._exposure, args=(float(vals["CCD_EXPOSURE_VALUE"]),), daemon=True).start()

    def _exposure(self, seconds: float) -> None:
        x, y, w, h = self.frame
        b = self.bin
        img = _expose(self.sensor, Roi(x // b, y // b, w // b, h // b, b), seconds).astype(np.uint16)
        if not self.blobs:
            return
        data = base64.b64encode(fits.write(img)).decode()
        self._send(f"<setBLOBVector device={quoteattr(self.device)} name='CCD1' state='Ok'>"
                   f"<oneBLOB name='CCD1' size='{len(data)}' format='.fits'>{data}</oneBLOB></setBLOBVector>")


class FakeAscomCameraObject:
    """Stands in for an ASCOM camera driver's COM object (what win32com's Dispatch would give)."""

    def __init__(self, sensor: FakeSensor | None = None) -> None:
        self.sensor = sensor or FakeSensor(fake_info("ASCOM Sim Camera", 1280, 960, 3.75, color=False))
        i = self.sensor.info
        self.Connected = False
        self.CameraXSize, self.CameraYSize, self.PixelSizeX = i.max_width, i.max_height, i.pixel_um
        self.MaxADU, self.SensorType, self.MaxBinX, self.SensorName = MAX_ADU, 0, 2, "IMX000"
        self.ExposureMin, self.ExposureMax = 0.0001, 1000.0
        self.Gain, self.GainMin, self.GainMax = 0, 0, 0
        self.BinX = self.BinY = 1
        self.StartX = self.StartY = 0
        self.NumX, self.NumY = i.max_width, i.max_height
        self._image: np.ndarray | None = None

    @property
    def Gains(self):  # noqa: N802 - ASCOM's names
        return ("Low", "High")

    @property
    def Offset(self):  # noqa: N802
        raise AttributeError("Offset is not implemented")

    @property
    def CCDTemperature(self):  # noqa: N802
        raise AttributeError("not implemented")

    @property
    def ImageReady(self) -> bool:  # noqa: N802
        return self._image is not None

    @property
    def ImageArray(self):  # noqa: N802
        return tuple(tuple(int(v) for v in col) for col in self._image.T)

    def StartExposure(self, seconds: float, light: bool) -> None:  # noqa: N802
        roi = Roi(self.StartX, self.StartY, self.NumX, self.NumY, self.BinX)
        self._image = _expose(self.sensor, roi, seconds)

    def AbortExposure(self) -> None:  # noqa: N802
        self._image = None
