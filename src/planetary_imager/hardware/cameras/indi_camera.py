"""Cameras on an INDI server (this computer or another one): exposures through the driver's CCD_EXPOSURE, images
as FITS BLOBs. The server's address comes from ``camera_params["indi"]`` ("host", "port"; default this
computer's 7624); the server, with the camera's driver, is the user's to start (as for INDI mounts on another
computer)."""
from __future__ import annotations

import threading
import time

import numpy as np

from ..camera import CameraError, CameraInfo, ControlRange, Roi, shift_bayer
from ..indi import DEFAULT_PORT, Blob, IndiClient
from ..mount import MountError
from . import fits
from .common import ExposureLoopCamera, to_top_bits

CCD_INTERFACE = 2  # DRIVER_INFO / DRIVER_INTERFACE bit
#: (property, element) of gain and offset, as the drivers name them
GAIN = [("CCD_GAIN", "GAIN"), ("CCD_CONTROLS", "Gain")]
OFFSET = [("CCD_OFFSET", "OFFSET"), ("CCD_CONTROLS", "Offset")]


def cameras(c: IndiClient) -> list[str]:
    out = []
    for d in c.devices():
        info = c.prop(d, "DRIVER_INFO")
        try:
            iface = int(str(info.values.get("DRIVER_INTERFACE", "0"))) if info else 0
        except ValueError:
            iface = 0
        if iface & CCD_INTERFACE or c.prop(d, "CCD_EXPOSURE") is not None:
            out.append(d)
    return out


class IndiCamera(ExposureLoopCamera):
    def __init__(self, device: str, host: str = "localhost", port: int = DEFAULT_PORT) -> None:
        super().__init__()
        self.device = device
        self.host, self.port = host or "localhost", int(port or DEFAULT_PORT)
        self.info = CameraInfo(device, 1920, 1080, 3.0, False, None, 16, (1,))
        self._c: IndiClient | None = None
        self._applied: dict[str, tuple] = {}
        self._max_adu = 65535
        self._controls: dict[str, tuple[str, str]] = {}

    # -- plumbing -----------------------------------------------------------------------
    def _client(self) -> IndiClient:
        if self._c is None or not self._c.alive:
            raise CameraError("the INDI server connection is lost")
        return self._c

    def _num(self, name: str, element: str) -> float | None:
        p = self._client().prop(self.device, name)
        v = p.values.get(element) if p else None
        return float(v) if isinstance(v, (int, float)) else None

    def _set(self, name: str, values: dict[str, float]) -> None:
        try:
            self._client().set_number(self.device, name, values)
        except MountError as e:
            raise CameraError(str(e)) from e

    def _switch(self, name: str, element: str) -> None:
        c = self._client()
        if c.prop(self.device, name) is not None:
            c.set_switch(self.device, name, [element])

    # -- ExposureLoopCamera -----------------------------------------------------------------
    def _dev_open(self) -> dict[str, ControlRange]:
        try:
            self._c = IndiClient(self.host, self.port)
        except MountError as e:
            raise CameraError(str(e)) from e
        try:
            return self._connect()
        except Exception:
            self._dev_close()
            raise

    def _connect(self) -> dict[str, ControlRange]:
        c = self._client()
        if not c.wait(lambda: c.prop(self.device, "CONNECTION") is not None, 10.0):
            raise CameraError(f"no {self.device} on the INDI server {self.host}:{self.port}")
        conn = c.prop(self.device, "CONNECTION")
        if conn.values.get("CONNECT") is not True:
            c.set_switch(self.device, "CONNECTION", ["CONNECT"])
        c.wait(lambda: c.prop(self.device, "CCD_EXPOSURE") is not None and c.prop(self.device, "CCD_INFO")
               is not None, 30.0)
        if c.prop(self.device, "CCD_EXPOSURE") is None:
            why = c.last_message(self.device)
            raise CameraError(f"{self.device} did not connect" + (f": {why}" if why else ""))
        c.wait(lambda: (self._num("CCD_INFO", "CCD_MAX_X") or 0) > 0, 10.0)
        c.enable_blobs(self.device)
        self._switch("UPLOAD_MODE", "UPLOAD_CLIENT")
        self._switch("CCD_TRANSFER_FORMAT", "FORMAT_FITS")
        self._switch("CCD_COMPRESSION", "CCD_RAW")
        self._switch("CCD_FRAME_TYPE", "FRAME_LIGHT")
        w, h = int(self._num("CCD_INFO", "CCD_MAX_X") or 0), int(self._num("CCD_INFO", "CCD_MAX_Y") or 0)
        if w <= 0 or h <= 0:
            raise CameraError(f"{self.device} does not tell its sensor size")
        bits = int(self._num("CCD_INFO", "CCD_BITSPERPIXEL") or 16)
        self._max_adu = (1 << bits) - 1
        bayer = None
        cfa = c.prop(self.device, "CCD_CFA")
        if cfa is not None and str(cfa.values.get("CFA_TYPE", "")).strip().upper() in ("RGGB", "BGGR", "GRBG",
                                                                                         "GBRG"):
            bayer = shift_bayer(str(cfa.values["CFA_TYPE"]).strip().upper(),
                                int(float(cfa.values.get("CFA_OFFSET_X", 0) or 0)),
                                int(float(cfa.values.get("CFA_OFFSET_Y", 0) or 0)))
        binp = c.prop(self.device, "CCD_BINNING")
        max_bin = int(binp.ranges.get("HOR_BIN", (1, 1, 1))[1]) if binp else 1
        self.info = CameraInfo(self.device, w, h, float(self._num("CCD_INFO", "CCD_PIXEL_SIZE") or 3.0),
                               bayer is not None, bayer, bits, tuple(b for b in (1, 2, 3, 4) if b <= max_bin),
                               width_align=2, height_align=2)
        e = c.prop(self.device, "CCD_EXPOSURE")
        lo, hi, _ = e.ranges.get("CCD_EXPOSURE_VALUE", (0.0001, 3600.0, 0))
        caps = {"exposure": ControlRange("exposure", max(1, int(lo * 1e6)), int(min(hi or 3600, 3600) * 1e6), 10_000,
                                         description="Exposure", unit="µs")}
        for name, where in (("gain", GAIN), ("offset", OFFSET)):
            for prop, el in where:
                p = c.prop(self.device, prop)
                if p is not None and el in p.values:
                    rlo, rhi, _ = p.ranges.get(el, (0, 0, 0))
                    self._controls[name] = (prop, el)
                    caps[name] = ControlRange(name, int(rlo), int(rhi), int(float(p.values[el])),
                                              description=name.capitalize())
                    break
        if self._num("CCD_TEMPERATURE", "CCD_TEMPERATURE_VALUE") is not None:
            caps["temperature"] = ControlRange("temperature", -500, 1000, 0, False, description="Sensor",
                                               unit="0.1 °C")
        self._applied = {}
        return caps

    def _dev_close(self) -> None:
        c, self._c = self._c, None
        if c is not None:
            c.close()

    def _dev_get(self, name: str) -> int:
        if name == "temperature":
            return int(round((self._num("CCD_TEMPERATURE", "CCD_TEMPERATURE_VALUE") or 0) * 10))
        prop, el = self._controls[name]
        return int(round(self._num(prop, el) or 0))

    def _dev_set(self, name: str, value: int) -> None:
        prop, el = self._controls[name]
        self._set(prop, {el: value})

    def _apply_roi(self, roi: Roi) -> None:
        b = roi.bin
        for prop, values in (("CCD_BINNING", {"HOR_BIN": b, "VER_BIN": b}),
                             ("CCD_FRAME", {"X": roi.x * b, "Y": roi.y * b, "WIDTH": roi.w * b,
                                            "HEIGHT": roi.h * b})):
            v = tuple(values.values())
            if self._applied.get(prop) != v and self._client().prop(self.device, prop) is not None:
                self._set(prop, values)
                self._applied[prop] = v

    def _expose(self, roi: Roi, exposure_us: int, stop: threading.Event) -> np.ndarray | None:
        c = self._client()
        self._apply_roi(roi)
        blob = c.prop(self.device, "CCD1")
        seen = blob.seq if blob else 0
        self._set("CCD_EXPOSURE", {"CCD_EXPOSURE_VALUE": exposure_us / 1e6})
        end = time.monotonic() + exposure_us / 1e6 + 30.0

        def arrived() -> bool:
            p = c.prop(self.device, "CCD1")
            return stop.is_set() or not c.alive or (p is not None and p.seq > seen)

        while not c.wait(arrived, 0.5):
            if time.monotonic() > end:
                raise CameraError(f"{self.device}: no image {exposure_us / 1e6 + 30:.0f} s after the exposure")
        if stop.is_set():
            self._switch("CCD_ABORT_EXPOSURE", "ABORT")
            return None
        p = c.prop(self.device, "CCD1")
        if p is None:
            raise CameraError("the INDI server connection is lost")
        b = next((v for v in p.values.values() if isinstance(v, Blob)), None)
        if b is None or not b.data:
            raise CameraError(f"{self.device}: an empty image")
        if not b.format.startswith(".fits"):
            raise CameraError(f"{self.device}: images come as {b.format}; set the driver to send FITS")
        try:
            img, _ = fits.read(b.data, b.format)
        except ValueError as e:
            raise CameraError(f"{self.device}: {e}") from e
        if img.dtype.kind == "f":
            img = np.round(img)
        return to_top_bits(img, self._max_adu)


def scan(backend, settings) -> list:
    from .registry import CameraRef, params

    p = params(settings, "indi")
    host, port = p.get("host") or "localhost", int(p.get("port") or DEFAULT_PORT)
    try:
        c = IndiClient(host, port, timeout=1.5)
    except MountError as e:
        raise CameraError(f"no INDI server at {host}:{port}") from e
    try:
        c.wait(lambda: bool(cameras(c)), 2.0)
        return [CameraRef(backend.key, d, d, "", f"{host}:{port}") for d in cameras(c)]
    finally:
        c.close()


def open_camera(backend, ref, settings, sky=None):
    host, _, port = (ref.where or "localhost:7624").rpartition(":")
    return IndiCamera(ref.id, host or "localhost", int(port or DEFAULT_PORT))
