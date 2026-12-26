"""ZWO ASI camera driver (video mode: ASIStartVideoCapture / ASIGetVideoData)."""
from __future__ import annotations

import logging
from dataclasses import replace

import numpy as np

from ...camera import GAIN_DB10, CameraError, CameraInfo, ControlRange, Roi
from ..common import PullVideoCamera, pointer
from . import sdk

log = logging.getLogger(__name__)

_NAME_TO_TYPE = {
    "gain": sdk.GAIN, "exposure": sdk.EXPOSURE, "gamma": sdk.GAMMA, "wb_r": sdk.WB_R, "wb_b": sdk.WB_B,
    "offset": sdk.OFFSET, "bandwidth": sdk.BANDWIDTHOVERLOAD, "temperature": sdk.TEMPERATURE, "flip": sdk.FLIP,
    "high_speed": sdk.HIGH_SPEED_MODE,
}
_UNITS = {"gain": GAIN_DB10, "exposure": "µs", "bandwidth": "%", "temperature": "0.1 °C"}
#: the old ASI120's gain (0-100) has no unit. Measured on 2026-12-26; an ASI120MM Mini spans 35.7 dB, as the app
#: assumes of an unknown gain
_GAIN_DB = {"ZWO ASI120MC": ((0, 0.0), (20, 7.9), (40, 15.4), (60, 22.6), (80, 27.4), (100, 30.4))}


def model_name(name: str) -> str:
    """"ZWO ASI462MC" -> "ASI462MC" (the backend's label says ZWO)."""
    return name[4:] if name.startswith("ZWO ") else name


def list_cameras(lib_path: str | None = None, asi=None) -> list[tuple[int, str]]:
    s = asi or sdk.AsiSdk(lib_path)
    return [(i, s.camera_info(i).Name.decode()) for i in range(s.num_cameras())]


class ZwoCamera(PullVideoCamera):
    def __init__(self, index: int = 0, lib_path: str | None = None, asi=None) -> None:
        """asi: the SDK binding (tests pass a stand-in); default: the real library."""
        super().__init__()
        self.sdk = asi or sdk.AsiSdk(lib_path)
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
            x_align=16,  # see _sdk_start_pos
            usb_slow=bool(raw.IsUSB3Camera) and not raw.IsUSB3Host,
        )

    #: measured on an ASI120MC (2026-12-26): at 320x240 and 16 ms (in 16 bit also 18 ms) ASIGetVideoData never returns,
    #: whatever wait it was given. A stop from another thread ends it. The same exposure hangs again, 16.1 ms does not
    hangs_after_s = 1.5

    def _sdk_open(self) -> dict[str, ControlRange]:
        self.sdk.open(self.id)
        serial = self.sdk.serial(self.id)
        if serial:
            self.info = CameraInfo(**{**self.info.__dict__, "serial": serial})
        caps = {}
        for c in self.sdk.controls(self.id):
            for name, t in _NAME_TO_TYPE.items():
                if t == c.ControlType:
                    caps[name] = ControlRange(name, c.MinValue, c.MaxValue, c.DefaultValue, bool(c.IsWritable),
                                              c.Description.decode(errors="replace"), _UNITS.get(name, ""))
        if "ASI120" in self.info.name and "gain" in caps:  # the ASI120's gain (0-100) is not in 0.1 dB steps
            caps["gain"] = replace(caps["gain"], unit="", curve_db=_GAIN_DB.get(self.info.name, ()))
        # planetary defaults: no auto (setting a control's value also turns its auto off)
        for name in ("gain", "exposure", "wb_r", "wb_b", "bandwidth"):
            if name in caps and caps[name].writable:
                t = _NAME_TO_TYPE[name]
                self.sdk.set_control(self.id, t, self.sdk.get_control(self.id, t)[0], False)
        return caps

    def _sdk_close(self) -> None:
        self.sdk.close(self.id)

    def _sdk_get(self, name: str) -> int:
        return self.sdk.get_control(self.id, _NAME_TO_TYPE[name])[0]

    def _sdk_set(self, name: str, value: int) -> None:
        self.sdk.set_control(self.id, _NAME_TO_TYPE[name], value, False)

    def _sdk_format(self, roi: Roi, bit_depth: int) -> None:
        self.sdk.set_roi_format(self.id, roi.w, roi.h, roi.bin, sdk.IMG_RAW16 if bit_depth == 16 else sdk.IMG_RAW8)

    def _sdk_start_pos(self, x: int, y: int) -> tuple[int, int]:
        """The library rounds the start down to 4 sensor pixels across, and says so when asked. But some sensors are
        read from multiples of 16 only (the ASI533MC), and that it does not say: x_align is 16 for every model."""
        self.sdk.set_start_pos(self.id, x, y)
        return self.sdk.get_start_pos(self.id)

    def _sdk_start(self) -> None:
        self.sdk.start_video(self.id)

    def _sdk_stop(self) -> None:
        self.sdk.stop_video(self.id)

    def _sdk_read(self, buf: np.ndarray, wait_ms: int) -> bool:
        code = self.sdk.get_video_data(self.id, pointer(buf), buf.size, wait_ms)
        if code == sdk.ERR_TIMEOUT:
            return False
        if code != 0:
            raise sdk.AsiError("ASIGetVideoData", code)
        return True

    def _sdk_dropped(self) -> int:
        return self.sdk.dropped(self.id)


# --------------------------------------------------------------------------- the registry's functions
def scan(backend, settings) -> list:
    from ..registry import CameraRef, sdk_path

    return [CameraRef(backend.key, str(i), model_name(name))
            for i, name in list_cameras(sdk_path(settings, backend.sdk))]


def open_camera(backend, ref, settings, sky=None):
    from ..registry import sdk_path

    return ZwoCamera(int(ref.id), sdk_path(settings, backend.sdk))
