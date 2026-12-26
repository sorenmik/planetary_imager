"""ctypes bindings for ToupTek's camera SDK (toupcam.h, 2019 and later) and the same SDK as ToupTek builds it for
other brands: Altair (altaircam), Omegon (omegonprocam), MallinCam, RisingCam (nncam), OGMA, Bresser, Orion
(starshootg), TS (tscam), Meade (meadecam) and SVBONY's ToupTek-made cameras (svbonycam).

Each brand's library is the same API with its own file name and function prefix (``Altaircam_EnumV2`` …), so one
binding serves them all: ``ToupSdk(brand)``. A library whose functions use another prefix (some brands' builds
keep ``Toupcam_``) is detected by which ``…_EnumV2`` it exports.

On Windows the names and ids are ``wchar_t`` (UTF-16), on Linux ``char``. ``__stdcall`` is the default on x64.
None of these libraries comes with a licence that allows passing them on, so the app does not include them: the
library is the one the maker's own capture software installed, or a file chosen in the settings.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import (POINTER, Structure, byref, c_char, c_char_p, c_float, c_int, c_short, c_uint, c_ulonglong,
                    c_ushort, c_void_p, c_wchar, c_wchar_p)
from dataclasses import dataclass

from ....notices import OutsideError
from ...native import LibSpec, load

WINDOWS = sys.platform.startswith("win")
_TCHAR = c_wchar if WINDOWS else c_char
_TCHAR_P = c_wchar_p if WINDOWS else c_char_p


@dataclass(frozen=True)
class Brand:
    key: str  # the backend key and the library's base name: "altaircam"
    prefix: str  # the functions' prefix: "Altaircam_"
    env: str  # environment variable that can name the library


def _brand(key: str, prefix: str | None = None) -> Brand:
    return Brand(key, prefix or key.capitalize() + "_", f"{key.upper()}_LIB")


BRANDS: dict[str, Brand] = {b.key: b for b in [
    _brand("toupcam"), _brand("altaircam"), _brand("bressercam"), _brand("mallincam"), _brand("nncam"),
    _brand("ogmacam"), _brand("omegonprocam"), _brand("starshootg"), _brand("tscam"), _brand("meadecam"),
    _brand("svbonycam"),
]}


def lib_spec(brand: str) -> LibSpec:
    b = BRANDS[brand]
    return LibSpec(b.key, f"{b.key}.dll", f"lib{b.key}.so", env=b.env)


MAX = 128  # TOUPCAM_MAX

# flags (ToupcamModelV2.flag)
FLAG_MONO = 0x10
FLAG_USB30 = 0x40
FLAG_USB30_OVER_USB20 = 0x100  # a USB 3 camera on a USB 2 port
FLAG_GETTEMPERATURE = 0x400
FLAG_RAW10, FLAG_RAW12, FLAG_RAW14, FLAG_RAW16 = 0x1000, 0x2000, 0x4000, 0x8000
FLAG_BLACKLEVEL = 0x400000
FLAG_RAW8 = 0x80000000

# events
EVENT_IMAGE = 0x0004
EVENT_ERROR = 0x0080
EVENT_DISCONNECTED = 0x0081
EVENT_NOFRAMETIMEOUT = 0x0082
EVENT_NOPACKETTIMEOUT = 0x0085
FAILURE_EVENTS = {EVENT_ERROR: "camera error", EVENT_DISCONNECTED: "camera disconnected",
                  EVENT_NOFRAMETIMEOUT: "no frame from the camera", EVENT_NOPACKETTIMEOUT: "no data from the camera"}

# options (put_Option / get_Option)
OPTION_NOFRAME_TIMEOUT = 0x01
OPTION_RAW = 0x04
OPTION_BITDEPTH = 0x06
OPTION_TRIGGER = 0x0B
OPTION_BLACKLEVEL = 0x15
OPTION_BINNING = 0x17
OPTION_UPSIDEDOWN = 0x23  # default 1 on Windows, 0 on Linux: then the ROI's y is counted from the bottom
OPTION_NOPACKET_TIMEOUT = 0x2B
OPTION_FLUSH = 0x3D
OPTION_ZERO_PADDING = 0x78  # 0: the zeros in the high bits (data right-aligned), 1: in the low bits
BIN_AVERAGE = 0x80

S_OK, S_FALSE = 0, 1
E_NOTIMPL = 0x80004001
E_PENDING = 0x8000000A
ERRORS = {0x8000FFFF: "E_UNEXPECTED", E_NOTIMPL: "E_NOTIMPL", 0x8007000E: "E_OUTOFMEMORY",
          0x80070057: "E_INVALIDARG", 0x80004003: "E_POINTER", 0x80004005: "E_FAIL",
          0x80070005: "E_ACCESSDENIED (Linux: are the udev rules installed?)", 0x8001010E: "E_WRONG_THREAD",
          0x8007001F: "E_GEN_FAILURE (cable, port or power?)", 0x800700AA: "E_BUSY (in use by another program?)",
          E_PENDING: "E_PENDING", 0x8001011F: "E_TIMEOUT"}


def fourcc(code: int) -> str:
    return bytes((code >> s) & 0xFF for s in (0, 8, 16, 24)).decode("ascii", "replace")


BAYER_FOURCC = {"RGGB", "BGGR", "GRBG", "GBRG"}


class Resolution(Structure):
    _fields_ = [("width", c_uint), ("height", c_uint)]


class ModelV2(Structure):
    _fields_ = [("name", _TCHAR_P), ("flag", c_ulonglong), ("maxspeed", c_uint), ("preview", c_uint),
                ("still", c_uint), ("maxfanspeed", c_uint), ("ioctrol", c_uint), ("xpixsz", c_float),
                ("ypixsz", c_float), ("res", Resolution * 16)]


class DeviceV2(Structure):
    _fields_ = [("displayname", _TCHAR * 64), ("id", _TCHAR * 64), ("model", POINTER(ModelV2))]


class FrameInfoV2(Structure):
    _fields_ = [("width", c_uint), ("height", c_uint), ("flag", c_uint), ("seq", c_uint), ("timestamp", c_ulonglong)]


FRAMEINFO_FLAG_SEQ = 0x1

EVENT_CALLBACK = (ctypes.WINFUNCTYPE if WINDOWS else ctypes.CFUNCTYPE)(None, c_uint, c_void_p)


class ToupError(OutsideError):
    def __init__(self, func: str, code: int) -> None:
        self.code = code & 0xFFFFFFFF
        super().__init__(f"{func} failed: {ERRORS.get(self.code, hex(self.code))}")


def text(v) -> str:
    if isinstance(v, bytes):
        return v.split(b"\0", 1)[0].decode("utf-8", "replace").strip()
    return (v or "").split("\0", 1)[0].strip()


@dataclass(frozen=True)
class Device:
    """One connected camera, as the enumeration describes it (copied out of the SDK's structs)."""
    id: str  # what Open takes
    name: str  # the display name: the model, or a name the user gave it
    model: str
    flag: int
    maxspeed: int
    pixel_um: float
    max_width: int
    max_height: int


class ToupSdk:
    """One brand's library. Every method raises ToupError when the camera answers with a failure."""

    def __init__(self, brand: str = "toupcam", path: str | None = None) -> None:
        self.brand = BRANDS[brand]
        self.lib, self.path = load(lib_spec(brand), path)
        prefixes = [self.brand.prefix, "Toupcam_"]
        self.prefix = next((p for p in prefixes if hasattr(self.lib, p + "EnumV2")), None)
        if self.prefix is None:
            raise OSError(f"{self.path} is not a ToupTek-type camera library (no {self.brand.prefix}EnumV2)")
        H = c_void_p
        sigs = {
            "EnumV2": (c_uint, [POINTER(DeviceV2)]),
            "Open": (H, [_TCHAR_P]),
            "Close": (None, [H]),
            "StartPullModeWithCallback": (c_int, [H, EVENT_CALLBACK, c_void_p]),
            "PullImageV2": (c_int, [H, c_void_p, c_int, POINTER(FrameInfoV2)]),
            "Stop": (c_int, [H]),
            "put_eSize": (c_int, [H, c_uint]),
            "get_RawFormat": (c_int, [H, POINTER(c_uint), POINTER(c_uint)]),
            "put_AutoExpoEnable": (c_int, [H, c_int]),
            "get_ExpoTime": (c_int, [H, POINTER(c_uint)]),
            "put_ExpoTime": (c_int, [H, c_uint]),
            "get_ExpTimeRange": (c_int, [H, POINTER(c_uint), POINTER(c_uint), POINTER(c_uint)]),
            "get_ExpoAGain": (c_int, [H, POINTER(c_ushort)]),
            "put_ExpoAGain": (c_int, [H, c_ushort]),
            "get_ExpoAGainRange": (c_int, [H, POINTER(c_ushort), POINTER(c_ushort), POINTER(c_ushort)]),
            "put_Speed": (c_int, [H, c_ushort]),
            "get_Speed": (c_int, [H, POINTER(c_ushort)]),
            "get_MaxBitDepth": (c_int, [H]),
            "get_Temperature": (c_int, [H, POINTER(c_short)]),
            "get_SerialNumber": (c_int, [H, POINTER(c_char)]),
            "put_Option": (c_int, [H, c_uint, c_int]),
            "get_Option": (c_int, [H, c_uint, POINTER(c_int)]),
            "put_Roi": (c_int, [H, c_uint, c_uint, c_uint, c_uint]),
            "get_Roi": (c_int, [H, POINTER(c_uint), POINTER(c_uint), POINTER(c_uint), POINTER(c_uint)]),
        }
        self.f = {}
        for name, (res, args) in sigs.items():
            fn = getattr(self.lib, self.prefix + name)
            fn.restype = res
            fn.argtypes = args
            self.f[name] = fn
        ver = getattr(self.lib, self.prefix + "Version", None)
        if ver is not None:
            ver.restype = _TCHAR_P
            ver.argtypes = []
        self._version = ver

    def _ok(self, name: str, hr: int) -> int:
        if hr < 0:
            raise ToupError(self.prefix + name, hr)
        return hr

    def call(self, name: str, *args) -> int:
        return self._ok(name, self.f[name](*args))

    # -- what the driver uses ---------------------------------------------------------------------
    def version(self) -> str:
        return text(self._version()) if self._version else "?"

    def enum(self) -> list[Device]:
        arr = (DeviceV2 * MAX)()
        n = self.f["EnumV2"](arr)
        out = []
        for d in arr[:n]:
            m = d.model.contents if d.model else None
            res = m.res[0] if m else Resolution(0, 0)
            out.append(Device(text(d.id), text(d.displayname), text(m.name) if m else text(d.displayname),
                              int(m.flag) if m else 0, int(m.maxspeed) if m else 0,
                              float(m.xpixsz) if m else 0.0, int(res.width), int(res.height)))
        return out

    def open(self, cam_id: str):
        h = self.f["Open"](cam_id if WINDOWS else cam_id.encode())
        if not h:
            raise ToupError("Open", 0x80004005)
        return h

    def close(self, h) -> None:
        self.f["Close"](h)

    def start(self, h, callback) -> None:
        self.call("StartPullModeWithCallback", h, callback, None)

    def stop(self, h) -> None:
        self.call("Stop", h)

    def pull(self, h, buf) -> FrameInfoV2 | None:
        """The waiting frame into buf (raw: 8 or 16 bits as set); None when there is none (E_PENDING)."""
        info = FrameInfoV2()
        hr = self.f["PullImageV2"](h, buf, 0, byref(info))
        if hr & 0xFFFFFFFF == E_PENDING:
            return None
        self._ok("PullImageV2", hr)
        return info

    def set_option(self, h, option: int, value: int) -> None:
        self.call("put_Option", h, option, value)

    def get_option(self, h, option: int) -> int:
        v = c_int()
        self.call("get_Option", h, option, byref(v))
        return v.value

    def set_resolution(self, h, index: int) -> None:
        self.call("put_eSize", h, index)

    def raw_format(self, h) -> tuple[str, int]:
        fcc, bits = c_uint(), c_uint()
        self.call("get_RawFormat", h, byref(fcc), byref(bits))
        return fourcc(fcc.value), bits.value

    def max_bit_depth(self, h) -> int:
        return self.call("get_MaxBitDepth", h)

    def set_auto_exposure(self, h, on: bool) -> None:
        self.call("put_AutoExpoEnable", h, int(on))

    def exposure_range(self, h) -> tuple[int, int, int]:
        lo, hi, d = c_uint(), c_uint(), c_uint()
        self.call("get_ExpTimeRange", h, byref(lo), byref(hi), byref(d))
        return lo.value, hi.value, d.value

    def get_exposure(self, h) -> int:
        v = c_uint()
        self.call("get_ExpoTime", h, byref(v))
        return v.value

    def set_exposure(self, h, us: int) -> None:
        self.call("put_ExpoTime", h, us)

    def gain_range(self, h) -> tuple[int, int, int]:
        lo, hi, d = c_ushort(), c_ushort(), c_ushort()
        self.call("get_ExpoAGainRange", h, byref(lo), byref(hi), byref(d))
        return lo.value, hi.value, d.value

    def get_gain(self, h) -> int:
        v = c_ushort()
        self.call("get_ExpoAGain", h, byref(v))
        return v.value

    def set_gain(self, h, percent: int) -> None:
        self.call("put_ExpoAGain", h, percent)

    def get_speed(self, h) -> int:
        v = c_ushort()
        self.call("get_Speed", h, byref(v))
        return v.value

    def set_speed(self, h, speed: int) -> None:
        self.call("put_Speed", h, speed)

    def temperature(self, h) -> int:
        v = c_short()
        self.call("get_Temperature", h, byref(v))
        return v.value

    def serial(self, h) -> str:
        sn = (c_char * 32)()
        try:
            self.call("get_SerialNumber", h, sn)
        except ToupError:
            return ""
        return text(sn.raw)

    def set_roi(self, h, x: int, y: int, w: int, hgt: int) -> None:
        """In unbinned sensor pixels, even numbers; all 0 for the whole sensor."""
        self.call("put_Roi", h, x, y, w, hgt)

    def get_roi(self, h) -> tuple[int, int, int, int]:
        v = [c_uint() for _ in range(4)]
        self.call("get_Roi", h, *(byref(x) for x in v))
        return tuple(x.value for x in v)  # type: ignore[return-value]
