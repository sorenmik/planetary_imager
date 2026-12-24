"""ctypes bindings for QHYCCD's SDK (qhyccd.h, 2020 and later), the calls the live (video) mode needs.

The SDK has one set of global state: ``InitQHYCCDResource`` once per process (``QhySdk`` does it on first use),
then ``ScanQHYCCD`` before the ids can be read. Its functions return QHYCCD_SUCCESS (0) or an error code.
The app includes QHYCCD's library, with QHYCCD's written permission (December 2026); another copy can be chosen
in the settings. On Linux a camera needs its firmware loaded at plug-in by QHYCCD's udev rules and fxload, which
the Linux download's install-udev.sh installs.
"""
from __future__ import annotations

import threading
from ctypes import POINTER, byref, c_bool, c_char_p, c_double, c_uint8, c_uint32, c_void_p, create_string_buffer

from ....notices import OutsideError
from ...native import LibSpec, load

LIB = LibSpec("qhy", "qhyccd.dll", "libqhyccd.so", env="QHY_LIB")

SUCCESS = 0
ERROR = 0xFFFFFFFF

# CONTROL_ID
(CONTROL_BRIGHTNESS, CONTROL_CONTRAST, CONTROL_WBR, CONTROL_WBB, CONTROL_WBG, CONTROL_GAMMA, CONTROL_GAIN,
 CONTROL_OFFSET, CONTROL_EXPOSURE, CONTROL_SPEED, CONTROL_TRANSFERBIT, CONTROL_CHANNELS, CONTROL_USBTRAFFIC,
 CONTROL_ROWNOISERE, CONTROL_CURTEMP, CONTROL_CURPWM, CONTROL_MANULPWM, CONTROL_CFWPORT, CONTROL_COOLER,
 CONTROL_ST4PORT, CAM_COLOR, CAM_BIN1X1MODE, CAM_BIN2X2MODE, CAM_BIN3X3MODE, CAM_BIN4X4MODE) = range(25)
CAM_8BITS, CAM_16BITS = 34, 35
CAM_LIVEVIDEOMODE = 58

#: IsQHYCCDControlAvailable(h, CAM_COLOR) answers the Bayer pattern of a colour camera (BAYER_ID)
BAYER = {1: "GBRG", 2: "GRBG", 3: "BGGR", 4: "RGGB"}

_init_lock = threading.Lock()
_initialised: set[str] = set()


class QhyError(OutsideError):
    def __init__(self, func: str, code: int) -> None:
        self.code = code
        super().__init__(f"{func} failed: {'QHYCCD_ERROR' if code == ERROR else hex(code)}")


class QhySdk:
    def __init__(self, path: str | None = None) -> None:
        self.lib, self.path = load(LIB, path)
        L = self.lib
        H = c_void_p
        u32 = c_uint32
        P = POINTER
        sigs = {
            "InitQHYCCDResource": (u32, []), "ScanQHYCCD": (u32, []),
            "GetQHYCCDId": (u32, [u32, c_char_p]), "GetQHYCCDModel": (u32, [c_char_p, c_char_p]),
            "OpenQHYCCD": (H, [c_char_p]), "CloseQHYCCD": (u32, [H]),
            "SetQHYCCDStreamMode": (u32, [H, c_uint8]), "InitQHYCCD": (u32, [H]),
            "IsQHYCCDControlAvailable": (u32, [H, u32]),
            "SetQHYCCDParam": (u32, [H, u32, c_double]), "GetQHYCCDParam": (c_double, [H, u32]),
            "GetQHYCCDParamMinMaxStep": (u32, [H, u32, P(c_double), P(c_double), P(c_double)]),
            "SetQHYCCDResolution": (u32, [H, u32, u32, u32, u32]), "GetQHYCCDMemLength": (u32, [H]),
            "BeginQHYCCDLive": (u32, [H]), "StopQHYCCDLive": (u32, [H]),
            "GetQHYCCDLiveFrame": (u32, [H, P(u32), P(u32), P(u32), P(u32), c_void_p]),
            "SetQHYCCDBinMode": (u32, [H, u32, u32]), "SetQHYCCDBitsMode": (u32, [H, u32]),
            "GetQHYCCDChipInfo": (u32, [H, P(c_double), P(c_double), P(u32), P(u32), P(c_double), P(c_double),
                                        P(u32)]),
            "SetQHYCCDDebayerOnOff": (u32, [H, c_bool]),
            "GetQHYCCDSDKVersion": (u32, [P(u32), P(u32), P(u32), P(u32)]),
        }
        for name, (res, args) in sigs.items():
            f = getattr(L, name)
            f.restype = res
            f.argtypes = args
        with _init_lock:
            if self.path not in _initialised:
                self._ok("InitQHYCCDResource", L.InitQHYCCDResource())
                _initialised.add(self.path)

    def _ok(self, func: str, code: int) -> None:
        if code != SUCCESS:
            raise QhyError(func, code)

    def version(self) -> str:
        v = [c_uint32() for _ in range(4)]
        self.lib.GetQHYCCDSDKVersion(*(byref(x) for x in v))
        return ".".join(str(x.value) for x in v[:3])

    def scan(self) -> list[tuple[str, str]]:
        """(id, model) of the connected cameras. The id (model and serial, e.g. "QHY5III462C-1d2c…") lasts."""
        n = self.lib.ScanQHYCCD()
        if n == ERROR:
            return []
        out = []
        for i in range(n):
            buf = create_string_buffer(64)
            if self.lib.GetQHYCCDId(i, buf) != SUCCESS:
                continue
            cid = buf.value.decode(errors="replace")
            model = create_string_buffer(64)
            ok = self.lib.GetQHYCCDModel(buf, model) == SUCCESS and model.value
            out.append((cid, model.value.decode(errors="replace") if ok else cid.split("-")[0]))
        return out

    def open(self, cam_id: str):
        h = self.lib.OpenQHYCCD(cam_id.encode())
        if not h:
            raise QhyError("OpenQHYCCD", ERROR)
        return h

    def init_live(self, h) -> None:
        self._ok("SetQHYCCDStreamMode", self.lib.SetQHYCCDStreamMode(h, 1))
        self._ok("InitQHYCCD", self.lib.InitQHYCCD(h))

    def close(self, h) -> None:
        self.lib.CloseQHYCCD(h)

    def available(self, h, control: int) -> int:
        """SUCCESS (0) when the camera has it; for CAM_COLOR the Bayer id; ERROR otherwise."""
        return self.lib.IsQHYCCDControlAvailable(h, control)

    def range(self, h, control: int) -> tuple[float, float, float]:
        lo, hi, step = c_double(), c_double(), c_double()
        self._ok("GetQHYCCDParamMinMaxStep", self.lib.GetQHYCCDParamMinMaxStep(h, control, byref(lo), byref(hi),
                                                                               byref(step)))
        return lo.value, hi.value, step.value

    def get(self, h, control: int) -> float:
        return self.lib.GetQHYCCDParam(h, control)

    def set(self, h, control: int, value: float) -> None:
        self._ok("SetQHYCCDParam", self.lib.SetQHYCCDParam(h, control, value))

    def chip(self, h) -> tuple[int, int, float, int]:
        """(width, height, pixel size µm, ADC bits)."""
        cw, ch, pw, ph = c_double(), c_double(), c_double(), c_double()
        w, hh, bpp = c_uint32(), c_uint32(), c_uint32()
        self._ok("GetQHYCCDChipInfo", self.lib.GetQHYCCDChipInfo(h, byref(cw), byref(ch), byref(w), byref(hh),
                                                                 byref(pw), byref(ph), byref(bpp)))
        return w.value, hh.value, pw.value, bpp.value

    def mem_length(self, h) -> int:
        return self.lib.GetQHYCCDMemLength(h)

    def debayer(self, h, on: bool) -> None:
        self.lib.SetQHYCCDDebayerOnOff(h, on)

    def set_bin(self, h, b: int) -> None:
        self._ok("SetQHYCCDBinMode", self.lib.SetQHYCCDBinMode(h, b, b))

    def set_resolution(self, h, x: int, y: int, w: int, hh: int) -> None:
        """In binned pixels (after set_bin)."""
        self._ok("SetQHYCCDResolution", self.lib.SetQHYCCDResolution(h, x, y, w, hh))

    def set_bits(self, h, bits: int) -> None:
        self._ok("SetQHYCCDBitsMode", self.lib.SetQHYCCDBitsMode(h, bits))

    def begin_live(self, h) -> None:
        self._ok("BeginQHYCCDLive", self.lib.BeginQHYCCDLive(h))

    def stop_live(self, h) -> None:
        self.lib.StopQHYCCDLive(h)

    def live_frame(self, h, buf) -> tuple[int, int, int, int] | None:
        """The next frame into buf: (width, height, bits, channels); None when none is ready yet."""
        w, hh, bpp, ch = c_uint32(), c_uint32(), c_uint32(), c_uint32()
        if self.lib.GetQHYCCDLiveFrame(h, byref(w), byref(hh), byref(bpp), byref(ch), buf) != SUCCESS:
            return None
        return w.value, hh.value, bpp.value, ch.value
