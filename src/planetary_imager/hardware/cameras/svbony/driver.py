"""SVBONY cameras (SVBCameraSDK): video capture, frames pulled with a timeout, like ZWO's.

The SDK takes the ROI's start together with its size, and only with the video stopped: moving the ROI restarts
the stream. 16-bit frames use the camera's widest raw format; ``Align16`` puts their bits at the top.
"""
from __future__ import annotations

import logging
from dataclasses import replace

import numpy as np

from ...camera import CameraError, CameraInfo, ControlRange, Roi
from ..common import Align16, PullVideoCamera, pointer, text
from . import sdk

log = logging.getLogger(__name__)

_CONTROLS = {"exposure": sdk.EXPOSURE, "gain": sdk.GAIN, "offset": sdk.BLACK_LEVEL, "wb_r": sdk.WB_R,
             "wb_b": sdk.WB_B, "temperature": sdk.CURRENT_TEMPERATURE}
_UNITS = {"exposure": "µs", "temperature": "0.1 °C"}


def list_cameras(lib_path: str | None = None, svb=None) -> list[tuple[int, str, str]]:
    """(index, model, serial) of the connected cameras."""
    s = svb or sdk.SvbSdk(lib_path)
    out = []
    for i in range(s.num_cameras()):
        p = s.camera_info(i)
        out.append((i, text(p.FriendlyName), text(p.CameraSN)))
    return out


class SvbonyCamera(PullVideoCamera):
    live_move = False

    def __init__(self, index: int = 0, lib_path: str | None = None, svb=None) -> None:
        """svb: the SDK binding (tests pass a stand-in); default: the real library."""
        super().__init__()
        self.sdk = svb or sdk.SvbSdk(lib_path)
        if self.sdk.num_cameras() <= index:
            raise CameraError("no SVBONY camera found")
        p = self.sdk.camera_info(index)
        self.id = p.CameraID
        # the rest is known once the camera is open
        self.info = CameraInfo(text(p.FriendlyName), 1920, 1080, 2.9, False, None, 12, (1,),
                               serial=text(p.CameraSN))
        self._wide: int | None = None  # the 16-bit format
        self._align = Align16(16)
        self._size = (0, 0, 1)
        self._bytes = 1
        self._narrow = sdk.IMG_RAW8

    def _sdk_open(self) -> dict[str, ControlRange]:
        s = self.sdk
        s.open(self.id)
        try:
            p = s.properties(self.id)
            color = bool(p.IsColorCam)
            formats = [f for f in p.SupportedVideoFormat if f != sdk.IMG_END]
            self._wide = next((f for f in sdk.WIDE_FORMATS if f in formats), None)
            self._narrow = sdk.IMG_RAW8 if sdk.IMG_RAW8 in formats or not formats else sdk.IMG_Y8
            bits = int(p.MaxBitDepth) or 8
            self.info = replace(self.info, max_width=int(p.MaxWidth), max_height=int(p.MaxHeight),
                                pixel_um=s.pixel_size(self.id) or self.info.pixel_um, is_color=color,
                                bayer=sdk.BAYER.get(p.BayerPattern) if color else None, bit_depth=bits,
                                bins=tuple(b for b in p.SupportedBins if b) or (1,), width_align=8, height_align=2,
                                serial=s.serial(self.id) or self.info.serial)
            self._align = Align16(sdk.WIDE_FORMATS.get(self._wide, 16), self.info.name)
            self._forget_other_programs()
            s.set_normal_mode(self.id)
            caps = {}
            for c in s.controls(self.id):
                name = next((n for n, t in _CONTROLS.items() if t == c.ControlType), None)
                if name is None:
                    continue
                caps[name] = ControlRange(name, int(c.MinValue), int(c.MaxValue), int(c.DefaultValue),
                                          bool(c.IsWritable) and name != "temperature", bool(c.IsAutoSupported),
                                          text(c.Description), _UNITS.get(name, ""))
            for name in ("exposure", "gain"):  # no auto: setting a value turns its auto off
                if name in caps:
                    s.set_control(self.id, _CONTROLS[name], s.get_control(self.id, _CONTROLS[name]))
            return caps
        except Exception:
            s.close(self.id)
            raise

    def _forget_other_programs(self) -> None:
        """The camera comes with the settings the last program left it with. Gamma, contrast, sharpness, saturation
        and flip change the raw data too, and the app neither shows nor sets them: back to the defaults. The
        cooler, which may be cooling already, keeps its settings."""
        s = self.sdk
        writable = {c.ControlType: c for c in s.controls(self.id) if c.IsWritable}
        cooler = {t: s.get_control(self.id, t) for t in (sdk.TARGET_TEMPERATURE, sdk.COOLER_ENABLE) if t in writable}
        wanted = dict(cooler)
        if not s.restore_defaults(self.id):
            log.info("%s: its library does not restore the defaults: setting them one by one", self.info.name)
            wanted = {t: int(c.DefaultValue) for t, c in writable.items()} | cooler
        for t, value in wanted.items():
            try:
                if s.get_control(self.id, t) != value:
                    s.set_control(self.id, t, value)
            except sdk.SvbError as e:  # (one that cannot be set is no reason not to connect)
                log.warning("%s: %s stays as it is: %s", self.info.name, text(writable[t].Name), e)

    def _sdk_close(self) -> None:
        self.sdk.close(self.id)

    def _sdk_get(self, name: str) -> int:
        return self.sdk.get_control(self.id, _CONTROLS[name])

    def _sdk_set(self, name: str, value: int) -> None:
        self.sdk.set_control(self.id, _CONTROLS[name], value)

    def _sdk_format(self, roi: Roi, bit_depth: int) -> None:
        wide = bit_depth == 16 and self._wide is not None
        self.sdk.set_image_type(self.id, self._wide if wide else self._narrow)
        self._size = (roi.w, roi.h, roi.bin)
        self._bytes = 2 if wide else 1

    def _sdk_start_pos(self, x: int, y: int) -> None:
        w, h, b = self._size
        self.sdk.set_roi(self.id, x, y, w, h, b)
        got = self.sdk.get_roi(self.id)
        if tuple(got[2:4]) != (w, h):
            raise CameraError(f"the camera did not take the ROI size {w}×{h}")

    def _sdk_start(self) -> None:
        self.sdk.start_video(self.id)

    def _sdk_stop(self) -> None:
        self.sdk.stop_video(self.id)

    def _sdk_read(self, buf: np.ndarray, wait_ms: int) -> bool:
        w, h, _ = self._size
        n = w * h * self._bytes
        raw = buf if buf.size == n else np.empty(n, np.uint8)
        code = self.sdk.get_video_data(self.id, pointer(raw), n, wait_ms)
        if code == sdk.ERR_TIMEOUT:
            return False
        if code != 0:
            raise sdk.SvbError("SVBGetVideoData", code)
        if self._bytes == 2:
            self._align.apply(raw.view("<u2"), buf.view("<u2"))
        elif raw is not buf:  # 16 bits asked of a camera that sends only 8
            buf.view("<u2")[:] = raw.astype(np.uint16) << 8
        return True

    def _sdk_dropped(self) -> int:
        return self.sdk.dropped(self.id)


def scan(backend, settings) -> list:
    from ..registry import CameraRef, sdk_path

    return [CameraRef(backend.key, str(i), model, serial)
            for i, model, serial in list_cameras(sdk_path(settings, backend.sdk))]


def open_camera(backend, ref, settings, sky=None):
    from ..registry import sdk_path

    return SvbonyCamera(int(ref.id), sdk_path(settings, backend.sdk))
