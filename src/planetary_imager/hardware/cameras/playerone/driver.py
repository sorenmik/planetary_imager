"""Player One Astronomy camera driver (continuous exposure mode: POAStartExposure(..., false) /
POAGetImageData)."""
from __future__ import annotations

import numpy as np

from ...camera import CameraError, CameraInfo, ControlRange, Roi
from ..common import PullVideoCamera, pointer, text
from . import sdk

#: the shared control names -> Player One's configs
_CONFIGS = {"exposure": sdk.EXPOSURE, "gain": sdk.GAIN, "offset": sdk.OFFSET, "wb_r": sdk.WB_R, "wb_b": sdk.WB_B,
            "bandwidth": sdk.USB_BANDWIDTH_LIMIT, "temperature": sdk.TEMPERATURE}
_UNITS = {"exposure": "µs", "bandwidth": "%", "temperature": "0.1 °C"}


def list_cameras(lib_path: str | None = None, poa=None) -> list[tuple[int, str, str]]:
    """(index, model, serial) of the connected cameras."""
    s = poa or sdk.PoaSdk(lib_path)
    out = []
    for i in range(s.num_cameras()):
        p = s.camera_info(i)
        out.append((i, text(p.cameraModelName), text(p.SN)))
    return out


class PlayerOneCamera(PullVideoCamera):
    def __init__(self, index: int = 0, lib_path: str | None = None, poa=None) -> None:
        """poa: the SDK binding (tests pass a stand-in); default: the real library."""
        super().__init__()
        self.sdk = poa or sdk.PoaSdk(lib_path)
        if self.sdk.num_cameras() <= index:
            raise CameraError("no Player One camera found")
        p = self.sdk.camera_info(index)
        self.id = p.cameraID
        bins = tuple(b for b in p.bins if b) or (1,)
        color = bool(p.isColorCamera)
        self.info = CameraInfo(
            name=text(p.cameraModelName), max_width=p.maxWidth, max_height=p.maxHeight, pixel_um=p.pixelSize,
            is_color=color, bayer=sdk.BAYER.get(p.bayerPattern) if color else None, bit_depth=p.bitDepth,
            bins=bins, usb3=bool(p.isUSB3Speed), width_align=4, height_align=2, serial=text(p.SN))
        self._types: dict[str, int] = {}  # control name -> its value type (int, float, bool)

    def _sdk_open(self) -> dict[str, ControlRange]:
        self.sdk.open(self.id)
        caps = {}
        for a in self.sdk.configs(self.id):
            name = next((n for n, c in _CONFIGS.items() if c == a.configID), None)
            if name is None:
                continue
            t = a.valueType
            k = 10 if name == "temperature" else 1  # °C -> 0.1 °C, the shared unit
            lo, hi, d = (sdk.value_of(v, t) * k for v in (a.minValue, a.maxValue, a.defaultValue))
            self._types[name] = t
            caps[name] = ControlRange(name, int(lo), int(hi), int(d), bool(a.isWritable), bool(a.isSupportAuto),
                                      text(a.szDescription), _UNITS.get(name, ""))
        for name in ("exposure", "gain", "wb_r", "wb_b"):  # no auto: setting a value turns its auto off
            if name in caps and caps[name].writable:
                self.sdk.set_config(self.id, _CONFIGS[name], self._sdk_get(name))
        return caps

    def _sdk_close(self) -> None:
        self.sdk.close(self.id)

    def _sdk_get(self, name: str) -> int:
        v = self.sdk.get_config(self.id, _CONFIGS[name], self._types.get(name, sdk.VAL_INT))
        return int(round(v * 10)) if name == "temperature" else int(round(v))

    def _sdk_set(self, name: str, value: int) -> None:
        self.sdk.set_config(self.id, _CONFIGS[name], value)

    def _sdk_format(self, roi: Roi, bit_depth: int) -> None:
        self.sdk.set_roi(self.id, roi.w, roi.h, roi.bin, sdk.RAW16 if bit_depth == 16 else sdk.RAW8)
        if self.sdk.get_size(self.id) != (roi.w, roi.h):
            raise CameraError(f"the camera did not take the ROI size {roi.w}×{roi.h}")

    def _sdk_start_pos(self, x: int, y: int) -> None:
        self.sdk.set_start_pos(self.id, x, y)

    def _sdk_start(self) -> None:
        self.sdk.start_video(self.id)

    def _sdk_stop(self) -> None:
        self.sdk.stop_video(self.id)

    def _sdk_read(self, buf: np.ndarray, wait_ms: int) -> bool:
        code = self.sdk.get_video_data(self.id, pointer(buf), buf.size, wait_ms)
        if code == sdk.ERR_TIMEOUT:
            return False
        if code != 0:
            raise sdk.PoaError("POAGetImageData", code)
        return True

    def _sdk_dropped(self) -> int:
        return self.sdk.dropped(self.id)


def scan(backend, settings) -> list:
    from ..registry import CameraRef, sdk_path

    return [CameraRef(backend.key, str(i), model, serial)
            for i, model, serial in list_cameras(sdk_path(settings, backend.sdk))]


def open_camera(backend, ref, settings, sky=None):
    from ..registry import sdk_path

    return PlayerOneCamera(int(ref.id), sdk_path(settings, backend.sdk))
