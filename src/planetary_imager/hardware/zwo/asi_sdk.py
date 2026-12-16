"""Minimal ctypes bindings for ZWO's ASICamera2 SDK (Windows .dll / Linux .so).

The SDK's runtime libraries (MIT licence, see sdk/LICENSE-ZWO.txt) are bundled in ``sdk/`` for
Windows x64 and Linux x64/arm64/armv7; refresh them with scripts/update_zwo_sdk.py.
``ZWO_ASI_LIB`` (or the settings) can point at another ASICamera2.dll / libASICamera2.so.
``long`` follows the platform (32-bit on Windows, 64-bit on Linux), which ``ctypes.c_long`` mirrors.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import platform
import sys

SDK_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sdk")


def bundled_library() -> str | None:
    """Path of the bundled SDK library for this OS/CPU, or None if there is none."""
    m = platform.machine().lower()
    arch = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(m)
    if arch is None and m.startswith("armv7"):
        arch = "armv7"
    if sys.platform.startswith("win"):
        sub, name = f"windows-{arch}", "ASICamera2.dll"
    elif sys.platform.startswith("linux"):
        sub, name = f"linux-{arch}", "libASICamera2.so"
    else:
        return None
    p = os.path.join(SDK_DIR, sub, name)
    return p if os.path.isfile(p) else None
from ctypes import POINTER, Structure, byref, c_char, c_char_p, c_double, c_float, c_int, c_long, c_ubyte

ASI_ERRORS = [
    "SUCCESS", "INVALID_INDEX", "INVALID_ID", "INVALID_CONTROL_TYPE", "CAMERA_CLOSED", "CAMERA_REMOVED",
    "INVALID_PATH", "INVALID_FILEFORMAT", "INVALID_SIZE", "INVALID_IMGTYPE", "OUTOF_BOUNDARY", "TIMEOUT",
    "INVALID_SEQUENCE", "BUFFER_TOO_SMALL", "VIDEO_MODE_ACTIVE", "EXPOSURE_IN_PROGRESS", "GENERAL_ERROR",
    "INVALID_MODE",
]
ERR_TIMEOUT = 11

# control types
GAIN, EXPOSURE, GAMMA, WB_R, WB_B, OFFSET, BANDWIDTHOVERLOAD, OVERCLOCK, TEMPERATURE, FLIP = range(10)
AUTO_MAX_GAIN, AUTO_MAX_EXP, AUTO_TARGET_BRIGHTNESS, HARDWARE_BIN, HIGH_SPEED_MODE = range(10, 15)

# image types
IMG_RAW8, IMG_RGB24, IMG_RAW16, IMG_Y8 = 0, 1, 2, 3
BAYER = {0: "RGGB", 1: "BGGR", 2: "GRBG", 3: "GBRG"}


class ASI_CAMERA_INFO(Structure):
    _fields_ = [
        ("Name", c_char * 64),
        ("CameraID", c_int),
        ("MaxHeight", c_long),
        ("MaxWidth", c_long),
        ("IsColorCam", c_int),
        ("BayerPattern", c_int),
        ("SupportedBins", c_int * 16),
        ("SupportedVideoFormat", c_int * 8),
        ("PixelSize", c_double),
        ("MechanicalShutter", c_int),
        ("ST4Port", c_int),
        ("IsCoolerCam", c_int),
        ("IsUSB3Host", c_int),
        ("IsUSB3Camera", c_int),
        ("ElecPerADU", c_float),
        ("BitDepth", c_int),
        ("IsTriggerCam", c_int),
        ("Unused", c_char * 16),
    ]


class ASI_CONTROL_CAPS(Structure):
    _fields_ = [
        ("Name", c_char * 64),
        ("Description", c_char * 128),
        ("MaxValue", c_long),
        ("MinValue", c_long),
        ("DefaultValue", c_long),
        ("IsAutoSupported", c_int),
        ("IsWritable", c_int),
        ("ControlType", c_int),
        ("Unused", c_char * 32),
    ]


class AsiError(RuntimeError):
    def __init__(self, func: str, code: int) -> None:
        self.code = code
        name = ASI_ERRORS[code] if 0 <= code < len(ASI_ERRORS) else str(code)
        super().__init__(f"{func} failed: ASI_ERROR_{name}")


def _candidates(path: str | None) -> list[str]:
    out = []
    for p in (path, os.environ.get("ZWO_ASI_LIB")):
        if p:
            out.append(p)
    bundled = bundled_library()
    if bundled:
        out.append(bundled)
    name = "ASICamera2.dll" if sys.platform.startswith("win") else "libASICamera2.so"
    # next to the frozen executable (PyInstaller build), then the usual system search
    if getattr(sys, "frozen", False):
        out.append(os.path.join(os.path.dirname(sys.executable), name))
    if sys.platform.startswith("win"):
        out += [name]
    else:
        found = ctypes.util.find_library("ASICamera2")
        if found:
            out.append(found)
        out += [name, "/usr/local/lib/libASICamera2.so", "/usr/lib/libASICamera2.so"]
    return out


class AsiSdk:
    def __init__(self, path: str | None = None) -> None:
        errors = []
        self.lib = None
        for cand in _candidates(path):
            try:
                self.lib = ctypes.CDLL(cand)
                self.path = cand
                break
            except OSError as e:
                errors.append(f"{cand}: {e}")
        if self.lib is None:
            raise OSError("ZWO ASI SDK library not found (no bundled copy for this platform). "
                          "Set ZWO_ASI_LIB to ASICamera2.dll / libASICamera2.so.\n"
                          + "\n".join(errors))
        L = self.lib
        L.ASIGetNumOfConnectedCameras.restype = c_int
        L.ASIGetCameraProperty.argtypes = [POINTER(ASI_CAMERA_INFO), c_int]
        L.ASIOpenCamera.argtypes = [c_int]
        L.ASIInitCamera.argtypes = [c_int]
        L.ASICloseCamera.argtypes = [c_int]
        L.ASIGetNumOfControls.argtypes = [c_int, POINTER(c_int)]
        L.ASIGetControlCaps.argtypes = [c_int, c_int, POINTER(ASI_CONTROL_CAPS)]
        L.ASIGetControlValue.argtypes = [c_int, c_int, POINTER(c_long), POINTER(c_int)]
        L.ASISetControlValue.argtypes = [c_int, c_int, c_long, c_int]
        L.ASISetROIFormat.argtypes = [c_int, c_int, c_int, c_int, c_int]
        L.ASIGetROIFormat.argtypes = [c_int, POINTER(c_int), POINTER(c_int), POINTER(c_int), POINTER(c_int)]
        L.ASISetStartPos.argtypes = [c_int, c_int, c_int]
        L.ASIGetStartPos.argtypes = [c_int, POINTER(c_int), POINTER(c_int)]
        L.ASIGetDroppedFrames.argtypes = [c_int, POINTER(c_int)]
        L.ASIStartVideoCapture.argtypes = [c_int]
        L.ASIStopVideoCapture.argtypes = [c_int]
        L.ASIGetVideoData.argtypes = [c_int, POINTER(c_ubyte), c_long, c_int]
        L.ASIGetSDKVersion.restype = c_char_p
        for name in ("ASIGetCameraProperty", "ASIOpenCamera", "ASIInitCamera", "ASICloseCamera", "ASIGetNumOfControls",
                     "ASIGetControlCaps", "ASIGetControlValue", "ASISetControlValue", "ASISetROIFormat",
                     "ASIGetROIFormat", "ASISetStartPos", "ASIGetStartPos", "ASIGetDroppedFrames",
                     "ASIStartVideoCapture", "ASIStopVideoCapture", "ASIGetVideoData"):
            getattr(L, name).restype = c_int

    def _ok(self, func: str, code: int) -> None:
        if code != 0:
            raise AsiError(func, code)

    # -- wrappers ----------------------------------------------------------------
    def version(self) -> str:
        return self.lib.ASIGetSDKVersion().decode()

    def num_cameras(self) -> int:
        return self.lib.ASIGetNumOfConnectedCameras()

    def camera_info(self, index: int) -> ASI_CAMERA_INFO:
        info = ASI_CAMERA_INFO()
        self._ok("ASIGetCameraProperty", self.lib.ASIGetCameraProperty(byref(info), index))
        return info

    def open(self, cam_id: int) -> None:
        self._ok("ASIOpenCamera", self.lib.ASIOpenCamera(cam_id))
        self._ok("ASIInitCamera", self.lib.ASIInitCamera(cam_id))

    def close(self, cam_id: int) -> None:
        self.lib.ASICloseCamera(cam_id)

    def controls(self, cam_id: int) -> list[ASI_CONTROL_CAPS]:
        n = c_int()
        self._ok("ASIGetNumOfControls", self.lib.ASIGetNumOfControls(cam_id, byref(n)))
        out = []
        for i in range(n.value):
            caps = ASI_CONTROL_CAPS()
            self._ok("ASIGetControlCaps", self.lib.ASIGetControlCaps(cam_id, i, byref(caps)))
            out.append(caps)
        return out

    def get_control(self, cam_id: int, ctype: int) -> tuple[int, bool]:
        v, auto = c_long(), c_int()
        self._ok("ASIGetControlValue", self.lib.ASIGetControlValue(cam_id, ctype, byref(v), byref(auto)))
        return v.value, bool(auto.value)

    def set_control(self, cam_id: int, ctype: int, value: int, auto: bool = False) -> None:
        self._ok("ASISetControlValue", self.lib.ASISetControlValue(cam_id, ctype, int(value), int(auto)))

    def set_roi_format(self, cam_id: int, w: int, h: int, bin: int, img_type: int) -> None:
        self._ok("ASISetROIFormat", self.lib.ASISetROIFormat(cam_id, w, h, bin, img_type))

    def set_start_pos(self, cam_id: int, x: int, y: int) -> None:
        self._ok("ASISetStartPos", self.lib.ASISetStartPos(cam_id, x, y))

    def get_start_pos(self, cam_id: int) -> tuple[int, int]:
        x, y = c_int(), c_int()
        self._ok("ASIGetStartPos", self.lib.ASIGetStartPos(cam_id, byref(x), byref(y)))
        return x.value, y.value

    def dropped(self, cam_id: int) -> int:
        n = c_int()
        self._ok("ASIGetDroppedFrames", self.lib.ASIGetDroppedFrames(cam_id, byref(n)))
        return n.value

    def start_video(self, cam_id: int) -> None:
        self._ok("ASIStartVideoCapture", self.lib.ASIStartVideoCapture(cam_id))

    def stop_video(self, cam_id: int) -> None:
        self.lib.ASIStopVideoCapture(cam_id)

    def get_video_data(self, cam_id: int, buf, size: int, wait_ms: int) -> int:
        """Returns the raw error code (0 = frame, 11 = timeout)."""
        return self.lib.ASIGetVideoData(cam_id, buf, size, wait_ms)
