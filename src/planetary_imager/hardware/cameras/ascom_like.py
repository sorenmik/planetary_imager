"""What the ASCOM (COM, Windows) and Alpaca (HTTP) cameras share: the same ICameraV3 interface, so the same
driver, over two transports. A transport supplies ``_get``, ``_put``, ``_start_exposure``, ``_abort`` and
``_image``.

These cameras take single exposures (no video stream), so frame rates are low: they are for cameras without a
maker's SDK here. ASCOM's ROI (StartX, NumX …) is in binned pixels, as the app's; ImageArray is [x][y].
"""
from __future__ import annotations

import math
import threading
import time

import numpy as np

from ..camera import CameraError, CameraInfo, ControlRange, Roi, shift_bayer
from .common import ExposureLoopCamera, to_top_bits

SENSOR_MONO, SENSOR_COLOR, SENSOR_RGGB = 0, 1, 2


class AscomLikeCamera(ExposureLoopCamera):
    kind = "ASCOM"

    def __init__(self, name: str) -> None:
        super().__init__()
        self.info = CameraInfo(name, 1920, 1080, 3.0, False, None, 16, (1,))
        self._applied: dict[str, int] = {}
        self._max_adu = 65535
        self._gain_list = False  # gain is an index into Gains, not a value

    # -- the transport ------------------------------------------------------------------------
    def _get(self, prop: str):
        raise NotImplementedError

    def _put(self, prop: str, value) -> None:
        raise NotImplementedError

    def _start_exposure(self, seconds: float) -> None:
        raise NotImplementedError

    def _abort(self) -> None:
        raise NotImplementedError

    def _image(self, w: int, h: int) -> np.ndarray:
        """The last image as (h, w)."""
        raise NotImplementedError

    def _connect(self, on: bool) -> None:
        self._put("Connected", on)

    def _try(self, prop: str, default=None):
        try:
            return self._get(prop)
        except Exception:  # noqa: BLE001 - not implemented by this driver
            return default

    # -- ExposureLoopCamera -----------------------------------------------------------------------
    def _dev_open(self) -> dict[str, ControlRange]:
        self._connect(True)
        try:
            w, h = int(self._get("CameraXSize")), int(self._get("CameraYSize"))
            self._max_adu = int(self._try("MaxADU", 65535) or 65535)
            sensor = int(self._try("SensorType", SENSOR_MONO) or 0)
            bayer = None
            if sensor == SENSOR_RGGB:
                bayer = shift_bayer("RGGB", int(self._try("BayerOffsetX", 0) or 0),
                                    int(self._try("BayerOffsetY", 0) or 0))
            elif sensor != SENSOR_MONO:
                raise CameraError(f"{self.info.name}: sensor type {sensor} is not supported (only mono and RGGB)")
            max_bin = int(self._try("MaxBinX", 1) or 1)
            name = str(self._try("SensorName", "") or "").strip()
            self.info = CameraInfo(self.info.name + (f" ({name})" if name and name not in self.info.name else ""),
                                   w, h, float(self._try("PixelSizeX", 3.0) or 3.0), bayer is not None, bayer,
                                   max(8, int(math.log2(self._max_adu + 1) + 0.5)),
                                   tuple(b for b in (1, 2, 3, 4) if b <= max_bin), width_align=2, height_align=2)
            lo = float(self._try("ExposureMin", 0.0001) or 0.0001)
            hi = float(self._try("ExposureMax", 3600.0) or 3600.0)
            caps = {"exposure": ControlRange("exposure", max(1, int(lo * 1e6)), int(min(hi, 3600) * 1e6), 10_000,
                                             description="Exposure", unit="µs")}
            g = self._gain_range()
            if g is not None:
                caps["gain"] = g
            olo, ohi = self._try("OffsetMin"), self._try("OffsetMax")
            if olo is not None and ohi is not None and self._try("Offset") is not None:
                caps["offset"] = ControlRange("offset", int(olo), int(ohi), int(self._get("Offset")),
                                              description="Offset")
            if self._try("CCDTemperature") is not None:
                caps["temperature"] = ControlRange("temperature", -500, 1000, 0, False, description="Sensor",
                                                   unit="0.1 °C")
            self._applied = {}
            return caps
        except Exception:
            self._dev_close()
            raise

    def _gain_range(self) -> ControlRange | None:
        if self._try("Gain") is None:
            return None
        lo, hi = self._try("GainMin"), self._try("GainMax")
        if lo is not None and hi is not None:
            return ControlRange("gain", int(lo), int(hi), int(self._get("Gain")), description="Gain")
        gains = self._try("Gains")
        if gains:
            self._gain_list = True
            return ControlRange("gain", 0, len(gains) - 1, int(self._get("Gain")), description="Gain (index)")
        return None

    def _dev_close(self) -> None:
        try:
            self._connect(False)
        except Exception:  # noqa: BLE001 - closing anyway
            pass

    def _dev_get(self, name: str) -> int:
        if name == "temperature":
            return int(round(float(self._get("CCDTemperature")) * 10))
        return int(self._get({"gain": "Gain", "offset": "Offset"}[name]))

    def _dev_set(self, name: str, value: int) -> None:
        self._put({"gain": "Gain", "offset": "Offset"}[name], int(value))

    def _apply_roi(self, roi: Roi) -> None:
        for prop, v in (("BinX", roi.bin), ("BinY", roi.bin), ("StartX", roi.x), ("StartY", roi.y),
                        ("NumX", roi.w), ("NumY", roi.h)):
            if self._applied.get(prop) != v:
                self._put(prop, v)
                self._applied[prop] = v

    def _expose(self, roi: Roi, exposure_us: int, stop: threading.Event) -> np.ndarray | None:
        self._apply_roi(roi)
        self._start_exposure(exposure_us / 1e6)
        end = time.monotonic() + exposure_us / 1e6 + 30.0
        time.sleep(min(exposure_us / 1e6, 0.5) * 0.9)
        while not bool(self._get("ImageReady")):
            if stop.wait(0.005 if exposure_us < 100_000 else 0.05):
                try:
                    self._abort()
                except Exception:  # noqa: BLE001
                    pass
                return None
            if time.monotonic() > end:
                raise CameraError(f"{self.info.name}: no image {exposure_us / 1e6 + 30:.0f} s after the exposure")
        img = self._image(roi.w, roi.h)
        if img.shape != (roi.h, roi.w):
            raise CameraError(f"{self.info.name}: image of {img.shape[1]}×{img.shape[0]}, not {roi.w}×{roi.h}")
        return to_top_bits(img, self._max_adu)
