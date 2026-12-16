"""ZWO ASI camera driver."""
from __future__ import annotations

import ctypes
import logging
import time

import numpy as np

from ..camera import Camera, CameraError, CameraInfo, ControlRange, Frame, Roi, shift_bayer
from . import asi_sdk as sdk

log = logging.getLogger(__name__)

_NAME_TO_TYPE = {
    "gain": sdk.GAIN, "exposure": sdk.EXPOSURE, "gamma": sdk.GAMMA, "wb_r": sdk.WB_R, "wb_b": sdk.WB_B,
    "offset": sdk.OFFSET, "bandwidth": sdk.BANDWIDTHOVERLOAD, "temperature": sdk.TEMPERATURE, "flip": sdk.FLIP,
    "high_speed": sdk.HIGH_SPEED_MODE,
}


def list_cameras(lib_path: str | None = None) -> list[tuple[int, str]]:
    s = sdk.AsiSdk(lib_path)
    return [(i, s.camera_info(i).Name.decode()) for i in range(s.num_cameras())]


class ZwoCamera(Camera):
    def __init__(self, index: int = 0, lib_path: str | None = None) -> None:
        super().__init__()
        self.sdk = sdk.AsiSdk(lib_path)
        if self.sdk.num_cameras() <= index:
            raise CameraError("no ZWO camera found")
        raw = self.sdk.camera_info(index)
        self.id = raw.CameraID
        bins = tuple(b for b in raw.SupportedBins if b) or (1,)
        name = raw.Name.decode()
        self.info = CameraInfo(
            name=name, max_width=raw.MaxWidth, max_height=raw.MaxHeight, pixel_um=raw.PixelSize,
            is_color=bool(raw.IsColorCam), bayer=sdk.BAYER.get(raw.BayerPattern) if raw.IsColorCam else None,
            bit_depth=raw.BitDepth, bins=bins, usb3=bool(raw.IsUSB3Camera),
            area_align=1024 if "120" in name and not raw.IsUSB3Camera else 1,
        )
        self._caps: dict[str, ControlRange] = {}
        self._buf: np.ndarray | None = None
        self._seq = 0
        self._open = False
        self._cache: dict[str, int] = {}

    def open(self) -> None:
        with self._lock:
            self.sdk.open(self.id)
            self._open = True
            for c in self.sdk.controls(self.id):
                for name, t in _NAME_TO_TYPE.items():
                    if t == c.ControlType:
                        self._caps[name] = ControlRange(name, c.MinValue, c.MaxValue, c.DefaultValue,
                                                        bool(c.IsWritable), bool(c.IsAutoSupported),
                                                        c.Description.decode(errors="replace"))
            # planetary defaults: no auto, sane bandwidth
            for name in ("gain", "exposure", "wb_r", "wb_b", "bandwidth"):
                if name in self._caps and self._caps[name].writable:
                    self.sdk.set_control(self.id, _NAME_TO_TYPE[name], self.sdk.get_control(self.id, _NAME_TO_TYPE[name])[0],
                                         False)
            for name in ("exposure", "gain"):
                self._cache[name] = self.sdk.get_control(self.id, _NAME_TO_TYPE[name])[0]
            self.set_roi(self.centered_roi(640, 480), 8)

    def close(self) -> None:
        with self._lock:
            if self._running:
                self.stop()
            if self._open:
                self.sdk.close(self.id)
            self._open = False

    def controls(self) -> dict[str, ControlRange]:
        return dict(self._caps)

    def get_control(self, name: str) -> int:
        with self._lock:
            return self.sdk.get_control(self.id, _NAME_TO_TYPE[name])[0]

    def set_control(self, name: str, value: int) -> None:
        c = self._caps.get(name)
        if c is None or not c.writable:
            raise CameraError(f"control {name} not available")
        v = int(min(c.max, max(c.min, value)))
        with self._lock:
            self.sdk.set_control(self.id, _NAME_TO_TYPE[name], v, False)
            self._cache[name] = v

    def set_roi(self, roi: Roi, bit_depth: int = 8) -> Roi:
        roi = self.normalize_roi(roi)
        with self._lock:
            was = self._running
            if was:
                self.stop()
            img_type = sdk.IMG_RAW16 if bit_depth > 8 else sdk.IMG_RAW8
            self.sdk.set_roi_format(self.id, roi.w, roi.h, roi.bin, img_type)
            self.sdk.set_start_pos(self.id, roi.x, roi.y)
            self._roi = roi
            self._bit_depth = 16 if bit_depth > 8 else 8
            if was:
                self.start()
            return roi

    def move_roi(self, x: int, y: int) -> Roi:
        new = self.normalize_roi(self._roi.moved(x, y))
        with self._lock:
            try:
                self.sdk.set_start_pos(self.id, new.x, new.y)
            except sdk.AsiError:
                log.info("live ROI move refused, restarting stream")
                was = self._running
                if was:
                    self.stop()
                self.sdk.set_start_pos(self.id, new.x, new.y)
                if was:
                    self.start()
            self._roi = new
            return new

    def start(self) -> None:
        with self._lock:
            r = self._roi
            n = r.w * r.h * (2 if self._bit_depth == 16 else 1)
            self._buf_size = n
            self.sdk.start_video(self.id)
            self._running = True

    def stop(self) -> None:
        with self._lock:
            if self._running:
                self.sdk.stop_video(self.id)
            self._running = False

    def dropped_frames(self) -> int:
        try:
            return self.sdk.dropped(self.id)
        except sdk.AsiError:
            return 0

    def read_frame(self, timeout_ms: int = 1000) -> Frame | None:
        if not self._running:
            time.sleep(0.01)
            return None
        with self._lock:
            r, bd = self._roi, self._bit_depth
            exp, gain = self._cache.get("exposure", 0), self._cache.get("gain", 0)
        size = r.w * r.h * (2 if bd == 16 else 1)
        buf = np.empty(size, np.uint8)
        wait = int(max(timeout_ms, exp / 1000 * 2 + 500))
        code = self.sdk.get_video_data(self.id, buf.ctypes.data_as(ctypes.POINTER(ctypes.c_ubyte)), size, wait)
        if code == sdk.ERR_TIMEOUT:
            return None
        if code != 0:
            raise sdk.AsiError("ASIGetVideoData", code)
        data = buf.view("<u2" if bd == 16 else np.uint8).reshape(r.h, r.w)
        self._seq += 1
        return Frame(data, r, shift_bayer(self.info.bayer, r.x * r.bin, r.y * r.bin), time.time(), self._seq, exp,
                     gain, bd)
