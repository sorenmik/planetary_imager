"""QHYCCD cameras in live (video) mode: the SDK keeps exposing; frames are polled with GetQHYCCDLiveFrame.

The ROI is changed with the stream stopped (QHY's SDK wants live mode restarted for a new resolution), so moving
it restarts the stream. Frames are read into a buffer of the SDK's maximum frame size (GetQHYCCDMemLength) and
copied out only when their size is the ROI's. QHY's gain has no stated unit: auto exposure assumes its range spans
UNKNOWN_GAIN_SPAN_DB. "bandwidth" is QHY's USB traffic setting, where higher means slower.
"""
from __future__ import annotations

import time

import numpy as np

from ...camera import CameraError, CameraInfo, ControlRange, Roi
from ..common import PullVideoCamera
from . import sdk

_CONTROLS = {"exposure": sdk.CONTROL_EXPOSURE, "gain": sdk.CONTROL_GAIN, "offset": sdk.CONTROL_OFFSET,
             "bandwidth": sdk.CONTROL_USBTRAFFIC, "temperature": sdk.CONTROL_CURTEMP}
_DESCRIPTIONS = {"bandwidth": "USB traffic (higher: slower, steadier)"}


class QhyCamera(PullVideoCamera):
    live_move = False

    def __init__(self, cam_id: str, model: str = "", lib_path: str | None = None, qhy=None) -> None:
        """qhy: the SDK binding (tests pass a stand-in); default: the real library."""
        super().__init__()
        self.sdk = qhy or sdk.QhySdk(lib_path)
        self.cam_id = cam_id
        self.model = model or cam_id.split("-")[0]
        self.h = None
        # what the camera is like is known only once it is open: a placeholder until then
        self.info = CameraInfo(self.model, 1920, 1080, 2.9, False, None, 12, (1,), serial=cam_id)
        self._scratch = np.empty(0, np.uint8)
        self._size = (0, 0, 8)
        self._has16 = False

    def _sdk_open(self) -> dict[str, ControlRange]:
        s = self.sdk
        self.h = s.open(self.cam_id)
        try:
            s.init_live(self.h)
            w, hh, pixel, bits = s.chip(self.h)
            bayer = sdk.BAYER.get(s.available(self.h, sdk.CAM_COLOR))
            if bayer:
                s.debayer(self.h, False)
            bins = (1,) + tuple(b for b, c in ((2, sdk.CAM_BIN2X2MODE), (3, sdk.CAM_BIN3X3MODE),
                                               (4, sdk.CAM_BIN4X4MODE)) if s.available(self.h, c) == sdk.SUCCESS)
            self.info = CameraInfo(self.model, w, hh, pixel, bayer is not None, bayer, bits, bins, width_align=4,
                                   height_align=2, serial=self.cam_id)
            self._has16 = s.available(self.h, sdk.CAM_16BITS) == sdk.SUCCESS
            caps = {}
            for name, cid in _CONTROLS.items():
                if s.available(self.h, cid) != sdk.SUCCESS:
                    continue
                lo, hi, _ = s.range(self.h, cid)
                k = 10 if name == "temperature" else 1
                v = s.get(self.h, cid) * k
                caps[name] = ControlRange(name, int(lo * k), int(hi * k), int(min(max(v, lo * k), hi * k)),
                                          name != "temperature", False, _DESCRIPTIONS.get(name, name.capitalize()),
                                          {"exposure": "µs", "temperature": "0.1 °C"}.get(name, ""))
            if "exposure" not in caps or "gain" not in caps:
                raise CameraError(f"{self.model}: no exposure or gain control")
            need = max(s.mem_length(self.h), w * hh * 2)
            self._scratch = np.empty(need, np.uint8)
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
        v = self.sdk.get(self.h, _CONTROLS[name])
        return int(round(v * 10)) if name == "temperature" else int(round(v))

    def _sdk_set(self, name: str, value: int) -> None:
        self.sdk.set(self.h, _CONTROLS[name], float(value))

    def _sdk_format(self, roi: Roi, bit_depth: int) -> None:
        bits = 16 if bit_depth == 16 and self._has16 else 8
        self.sdk.set_bits(self.h, bits)
        try:  # older cameras take the bits only this way; newer ones may refuse it
            self.sdk.set(self.h, sdk.CONTROL_TRANSFERBIT, float(bits))
        except sdk.QhyError:
            pass
        self.sdk.set_bin(self.h, roi.bin)
        self._size = (roi.w, roi.h, bits)

    def _sdk_start_pos(self, x: int, y: int) -> None:
        w, hh, _ = self._size
        self.sdk.set_resolution(self.h, x, y, w, hh)

    def _sdk_start(self) -> None:
        self.sdk.begin_live(self.h)

    def _sdk_stop(self) -> None:
        self.sdk.stop_live(self.h)

    def _sdk_read(self, buf: np.ndarray, wait_ms: int) -> bool:
        end = time.monotonic() + wait_ms / 1000
        w, hh, bits = self._size
        while True:
            got = self.sdk.live_frame(self.h, self._scratch.ctypes.data)
            if got is not None:
                fw, fh, fbits, ch = got
                n = fw * fh * (2 if fbits > 8 else 1) * max(1, ch)
                if (fw, fh, ch) == (w, hh, 1) and n <= self._scratch.size:
                    if buf.size == n:
                        buf[:] = self._scratch[:n]
                    elif fbits <= 8 and buf.size == 2 * n:  # 16 bits asked of a camera that sends only 8
                        buf.view("<u2")[:] = self._scratch[:n].astype(np.uint16) << 8
                    else:
                        raise CameraError(f"unexpected frame from the camera: {fw}×{fh}, {fbits} bits")
                    return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.002)


def scan(backend, settings) -> list:
    from ..registry import CameraRef, sdk_path

    return [CameraRef(backend.key, cid, model, cid) for cid, model in sdk.QhySdk(sdk_path(settings, backend.sdk)).scan()]


def open_camera(backend, ref, settings, sky=None):
    from ..registry import sdk_path

    return QhyCamera(ref.id, ref.model, sdk_path(settings, backend.sdk))
