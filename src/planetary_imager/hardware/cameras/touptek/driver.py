"""Cameras made by ToupTek, under any brand (see ``sdk.BRANDS``): video in RAW mode through the SDK's pull mode.

The SDK calls back (on its own thread) when a frame is ready; ``read_frame`` waits for that and pulls it. Frames
are pulled into a buffer the size of the whole sensor and copied out only when their size is the ROI's, so a frame
still on its way from before an ROI change can never overrun the app's buffer.

Gain is in percent (100 = unity), the offset is the SDK's black level, "bandwidth" is its speed level.
16-bit frames: some versions hand over the data right-aligned (a 12-bit camera gives 0…4095), others left-aligned;
``Align16`` puts them at the top, as the other drivers deliver them.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace

import numpy as np

from ...camera import GAIN_PERCENT, CameraError, CameraInfo, ControlRange, Roi
from ..common import Align16, PullVideoCamera
from . import sdk

log = logging.getLogger(__name__)


def adc_bits(flag: int) -> int:
    for f, bits in ((sdk.FLAG_RAW16, 16), (sdk.FLAG_RAW14, 14), (sdk.FLAG_RAW12, 12), (sdk.FLAG_RAW10, 10)):
        if flag & f:
            return bits
    return 8


class ToupCamera(PullVideoCamera):
    def __init__(self, device: sdk.Device, brand: str = "toupcam", lib_path: str | None = None, toup=None) -> None:
        """toup: the SDK binding (tests pass a stand-in); default: the brand's real library."""
        super().__init__()
        self.sdk = toup or sdk.ToupSdk(brand, lib_path)
        self.device = device
        color = not device.flag & sdk.FLAG_MONO
        self.info = CameraInfo(
            name=device.model, max_width=device.max_width, max_height=device.max_height, pixel_um=device.pixel_um,
            is_color=color, bayer="RGGB" if color else None, bit_depth=adc_bits(device.flag), bins=(1, 2, 3, 4),
            usb3=bool(device.flag & sdk.FLAG_USB30), width_align=2, height_align=2,
            usb_slow=bool(device.flag & sdk.FLAG_USB30_OVER_USB20))
        self.h = None
        self._cond = threading.Condition()
        self._ready = 0  # frames announced by the SDK and not yet pulled
        self._failure = ""
        self._callback = sdk.EVENT_CALLBACK(self._on_event)  # kept: the SDK holds a pointer to it
        self._scratch = np.empty(0, np.uint8)
        self._size = (0, 0, 1)  # ROI width, height (binned) and binning
        self._bytes = 1  # per pixel, as the camera sends them
        self._align = Align16(16)
        self._last_seq: int | None = None
        self._dropped = 0

    # -- the SDK's callback (its own thread: no Stop or Close from here) ---------------------------
    def _on_event(self, event: int, ctx) -> None:
        with self._cond:
            if event == sdk.EVENT_IMAGE:
                self._ready += 1
            elif event in sdk.FAILURE_EVENTS:
                self._failure = sdk.FAILURE_EVENTS[event]
            else:
                return
            self._cond.notify_all()

    # -- PullVideoCamera ---------------------------------------------------------------------
    def _sdk_open(self) -> dict[str, ControlRange]:
        s = self.sdk
        self.h = s.open(self.device.id)
        try:
            s.set_resolution(self.h, 0)  # the largest
            s.set_option(self.h, sdk.OPTION_RAW, 1)
            try:
                s.set_option(self.h, sdk.OPTION_UPSIDEDOWN, 0)
            except sdk.ToupError:
                pass
            try:
                s.set_option(self.h, sdk.OPTION_TRIGGER, 0)  # video
            except sdk.ToupError:
                pass
            s.set_auto_exposure(self.h, False)
            bits = self.info.bit_depth
            try:
                bits = max(8, s.max_bit_depth(self.h))
            except sdk.ToupError:
                pass
            bayer = None
            if self.info.is_color:
                code, _ = s.raw_format(self.h)
                bayer = code if code in sdk.BAYER_FOURCC else "RGGB"
            self.info = replace(self.info, bayer=bayer, bit_depth=bits, serial=s.serial(self.h))
            self._align = Align16(bits, self.info.name)
            caps = {}
            lo, hi, d = s.exposure_range(self.h)
            caps["exposure"] = ControlRange("exposure", lo, hi, d, description="Exposure", unit="µs")
            lo, hi, d = s.gain_range(self.h)
            caps["gain"] = ControlRange("gain", lo, hi, d, description="Gain (%)", unit=GAIN_PERCENT)
            if self.device.flag & sdk.FLAG_BLACKLEVEL:
                caps["offset"] = ControlRange("offset", 0, 31 << max(0, bits - 8), 0, description="Black level")
            if self.device.maxspeed > 0:
                caps["bandwidth"] = ControlRange("bandwidth", 0, self.device.maxspeed, self.device.maxspeed,
                                                 description="Speed level")
            if self.device.flag & sdk.FLAG_GETTEMPERATURE:
                caps["temperature"] = ControlRange("temperature", -500, 1000, 0, False, description="Sensor",
                                                   unit="0.1 °C")
            return caps
        except Exception:
            s.close(self.h)
            self.h = None
            raise

    def _sdk_close(self) -> None:
        if self.h is not None:
            self.sdk.close(self.h)
        self.h = None

    def _sdk_get(self, name: str) -> int:
        s, h = self.sdk, self.h
        if name == "exposure":
            return s.get_exposure(h)
        if name == "gain":
            return s.get_gain(h)
        if name == "offset":
            return s.get_option(h, sdk.OPTION_BLACKLEVEL)
        if name == "bandwidth":
            return s.get_speed(h)
        if name == "temperature":
            return s.temperature(h)
        raise CameraError(f"control {name} not available")

    def _sdk_set(self, name: str, value: int) -> None:
        s, h = self.sdk, self.h
        if name == "exposure":
            s.set_exposure(h, value)
        elif name == "gain":
            s.set_gain(h, value)
        elif name == "offset":
            s.set_option(h, sdk.OPTION_BLACKLEVEL, value)
        elif name == "bandwidth":
            s.set_speed(h, value)
        else:
            raise CameraError(f"control {name} not writable")

    def _sdk_format(self, roi: Roi, bit_depth: int) -> None:
        s, h = self.sdk, self.h
        s.set_option(h, sdk.OPTION_BINNING, sdk.BIN_AVERAGE | roi.bin if roi.bin > 1 else 1)
        sixteen = bit_depth == 16 and self.info.bit_depth > 8
        s.set_option(h, sdk.OPTION_BITDEPTH, int(sixteen))
        self._bytes = 2 if sixteen else 1
        self._size = (roi.w, roi.h, roi.bin)
        self._align.reset()

    def _sdk_start_pos(self, x: int, y: int) -> None:
        w, hgt, b = self._size
        want = (x * b, y * b, w * b, hgt * b)
        self.sdk.set_roi(self.h, *want)
        got = self.sdk.get_roi(self.h)
        if tuple(got) != want:
            raise CameraError(f"the camera took the ROI {got}, not {want}")

    def _sdk_start(self) -> None:
        with self._cond:
            self._ready = 0
            self._failure = ""
        self._last_seq = None
        need = self.info.max_width * self.info.max_height * 2
        if self._scratch.size < need:
            self._scratch = np.empty(need, np.uint8)
        self.sdk.start(self.h, self._callback)

    def _sdk_stop(self) -> None:
        self.sdk.stop(self.h)

    def _sdk_read(self, buf: np.ndarray, wait_ms: int) -> bool:
        end = time.monotonic() + wait_ms / 1000
        w, hgt, _ = self._size
        n = w * hgt * self._bytes
        while True:
            with self._cond:
                while not self._ready and not self._failure:
                    left = end - time.monotonic()
                    if left <= 0:
                        return False
                    self._cond.wait(left)
                if self._failure:
                    raise CameraError(self._failure)
                self._ready -= 1
            info = self.sdk.pull(self.h, self._scratch.ctypes.data)
            if info is None:
                with self._cond:
                    self._ready = 0
                continue
            if info.flag & sdk.FRAMEINFO_FLAG_SEQ:
                if self._last_seq is not None and info.seq > self._last_seq + 1:
                    self._dropped += info.seq - self._last_seq - 1
                self._last_seq = info.seq
            if (info.width, info.height) != (w, hgt):
                continue  # from before an ROI change
            self._deliver(self._scratch[:n], buf)
            return True

    def _deliver(self, raw: np.ndarray, buf: np.ndarray) -> None:
        if buf.size == raw.size:
            if self._bytes == 2:
                self._align.apply(raw.view("<u2"), buf.view("<u2"))
            else:
                buf[:] = raw
        else:  # 16 bits asked of a camera that sends only 8
            buf.view("<u2")[:] = raw.astype(np.uint16) << 8

    def _sdk_dropped(self) -> int:
        return self._dropped


def find_device(toup, ref) -> sdk.Device:
    devices = toup.enum()
    for d in devices:
        if d.id == ref.id:
            return d
    for d in devices:
        if d.model == ref.model:
            return d
    raise CameraError(f"{ref.model} is not connected")


def scan(backend, settings) -> list:
    from ..registry import CameraRef, sdk_path

    toup = sdk.ToupSdk(backend.key, sdk_path(settings, backend.sdk))
    return [CameraRef(backend.key, d.id, d.model, where="" if d.name == d.model else d.name) for d in toup.enum()]


def open_camera(backend, ref, settings, sky=None):
    from ..registry import sdk_path

    toup = sdk.ToupSdk(backend.key, sdk_path(settings, backend.sdk))
    return ToupCamera(find_device(toup, ref), backend.key, toup=toup)
