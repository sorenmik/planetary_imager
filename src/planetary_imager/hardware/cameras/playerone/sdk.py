"""ctypes bindings for Player One Astronomy's PlayerOneCamera SDK (PlayerOneCamera.h, SDK 3.x).

Not included with the app yet: Player One's licence does not name redistribution in so many words, and Player
One has been asked to confirm it (scripts/update_sdks.py, VendorSpec.hold). Until then the library is the one
Player One's software installs, ``PLAYERONE_LIB``, or a file chosen in Camera setup (``sdk_paths["playerone"]``).
``long`` in the header is the platform's long (32 bit on Windows, 64 on Linux): ``ctypes.c_long``.
"""
from __future__ import annotations

from ctypes import POINTER, Structure, Union, byref, c_char, c_char_p, c_double, c_int, c_long, c_ubyte

from ....notices import OutsideError
from ...native import LibSpec, load

LIB = LibSpec("playerone", "PlayerOneCamera.dll", "libPlayerOneCamera.so", env="PLAYERONE_LIB")

ERRORS = ["OK", "INVALID_INDEX", "INVALID_ID", "INVALID_CONFIG", "INVALID_ARGU", "NOT_OPENED", "DEVICE_NOT_FOUND",
          "OUT_OF_LIMIT", "EXPOSURE_FAILED", "TIMEOUT", "SIZE_LESS", "EXPOSING", "POINTER", "CONF_CANNOT_WRITE",
          "CONF_CANNOT_READ", "ACCESS_DENIED", "OPERATION_FAILED", "MEMORY_FAILED"]
ERR_TIMEOUT = 9

BAYER = {0: "RGGB", 1: "BGGR", 2: "GRBG", 3: "GBRG"}
RAW8, RAW16 = 0, 1
VAL_INT, VAL_FLOAT, VAL_BOOL = 0, 1, 2
# POAConfig
(EXPOSURE, GAIN, HARDWARE_BIN, TEMPERATURE, WB_R, WB_G, WB_B, OFFSET, AUTOEXPO_MAX_GAIN, AUTOEXPO_MAX_EXPOSURE,
 AUTOEXPO_BRIGHTNESS, GUIDE_NORTH, GUIDE_SOUTH, GUIDE_EAST, GUIDE_WEST, EGAIN, COOLER_POWER, TARGET_TEMP, COOLER,
 HEATER, HEATER_POWER, FAN_POWER, FLIP_NONE, FLIP_HORI, FLIP_VERT, FLIP_BOTH, FRAME_LIMIT, HQI,
 USB_BANDWIDTH_LIMIT, PIXEL_BIN_SUM, MONO_BIN, EXP) = range(32)


class POACameraProperties(Structure):
    _fields_ = [
        ("cameraModelName", c_char * 256), ("userCustomID", c_char * 16), ("cameraID", c_int),
        ("maxWidth", c_int), ("maxHeight", c_int), ("bitDepth", c_int), ("isColorCamera", c_int),
        ("isHasST4Port", c_int), ("isHasCooler", c_int), ("isUSB3Speed", c_int), ("bayerPattern", c_int),
        ("pixelSize", c_double), ("SN", c_char * 64), ("sensorModelName", c_char * 32),
        ("localPath", c_char * 256), ("bins", c_int * 8), ("imgFormats", c_int * 8), ("isSupportHardBin", c_int),
        ("pID", c_int), ("reserved", c_char * 248),
    ]


class POAConfigValue(Union):
    _fields_ = [("intValue", c_long), ("floatValue", c_double), ("boolValue", c_int)]


class POAConfigAttributes(Structure):
    _fields_ = [
        ("isSupportAuto", c_int), ("isWritable", c_int), ("isReadable", c_int), ("configID", c_int),
        ("valueType", c_int), ("maxValue", POAConfigValue), ("minValue", POAConfigValue),
        ("defaultValue", POAConfigValue), ("szConfName", c_char * 64), ("szDescription", c_char * 128),
        ("reserved", c_char * 64),
    ]


class PoaError(OutsideError):
    def __init__(self, func: str, code: int) -> None:
        self.code = code
        name = ERRORS[code] if 0 <= code < len(ERRORS) else str(code)
        super().__init__(f"{func} failed: POA_ERROR_{name}")


def value_of(v: POAConfigValue, value_type: int) -> float:
    if value_type == VAL_FLOAT:
        return float(v.floatValue)
    if value_type == VAL_BOOL:
        return float(bool(v.boolValue))
    return float(v.intValue)


class PoaSdk:
    def __init__(self, path: str | None = None) -> None:
        self.lib, self.path = load(LIB, path)
        L = self.lib
        L.POAGetCameraCount.restype = c_int
        L.POAGetCameraCount.argtypes = []
        sigs = {
            "POAGetCameraProperties": [c_int, POINTER(POACameraProperties)],
            "POAOpenCamera": [c_int], "POAInitCamera": [c_int], "POACloseCamera": [c_int],
            "POAGetConfigsCount": [c_int, POINTER(c_int)],
            "POAGetConfigAttributes": [c_int, c_int, POINTER(POAConfigAttributes)],
            "POAGetConfig": [c_int, c_int, POINTER(POAConfigValue), POINTER(c_int)],
            "POASetConfig_M": [c_int, c_int, c_double, c_int],
            "POASetImageStartPos": [c_int, c_int, c_int], "POAGetImageStartPos": [c_int, POINTER(c_int), POINTER(c_int)],
            "POASetImageSize": [c_int, c_int, c_int], "POAGetImageSize": [c_int, POINTER(c_int), POINTER(c_int)],
            "POASetImageBin": [c_int, c_int], "POASetImageFormat": [c_int, c_int],
            "POAStartExposure": [c_int, c_int], "POAStopExposure": [c_int],
            "POAGetImageData": [c_int, POINTER(c_ubyte), c_long, c_int],
            "POAGetDroppedImagesCount": [c_int, POINTER(c_int)],
        }
        for name, args in sigs.items():
            f = getattr(L, name)
            f.argtypes = args
            f.restype = c_int
        L.POAGetSDKVersion.restype = c_char_p
        L.POAGetSDKVersion.argtypes = []

    def _ok(self, func: str, code: int) -> None:
        if code != 0:
            raise PoaError(func, code)

    def version(self) -> str:
        return self.lib.POAGetSDKVersion().decode()

    def num_cameras(self) -> int:
        return self.lib.POAGetCameraCount()

    def camera_info(self, index: int) -> POACameraProperties:
        p = POACameraProperties()
        self._ok("POAGetCameraProperties", self.lib.POAGetCameraProperties(index, byref(p)))
        return p

    def open(self, cam_id: int) -> None:
        self._ok("POAOpenCamera", self.lib.POAOpenCamera(cam_id))
        self._ok("POAInitCamera", self.lib.POAInitCamera(cam_id))

    def close(self, cam_id: int) -> None:
        self.lib.POACloseCamera(cam_id)

    def configs(self, cam_id: int) -> list[POAConfigAttributes]:
        n = c_int()
        self._ok("POAGetConfigsCount", self.lib.POAGetConfigsCount(cam_id, byref(n)))
        out = []
        for i in range(n.value):
            a = POAConfigAttributes()
            self._ok("POAGetConfigAttributes", self.lib.POAGetConfigAttributes(cam_id, i, byref(a)))
            out.append(a)
        return out

    def get_config(self, cam_id: int, conf: int, value_type: int) -> float:
        v, auto = POAConfigValue(), c_int()
        self._ok("POAGetConfig", self.lib.POAGetConfig(cam_id, conf, byref(v), byref(auto)))
        return value_of(v, value_type)

    def set_config(self, cam_id: int, conf: int, value: float) -> None:
        self._ok("POASetConfig", self.lib.POASetConfig_M(cam_id, conf, float(value), 0))

    def set_roi(self, cam_id: int, w: int, h: int, bin: int, fmt: int) -> None:
        self._ok("POASetImageBin", self.lib.POASetImageBin(cam_id, bin))
        self._ok("POASetImageSize", self.lib.POASetImageSize(cam_id, w, h))
        self._ok("POASetImageFormat", self.lib.POASetImageFormat(cam_id, fmt))

    def get_size(self, cam_id: int) -> tuple[int, int]:
        w, h = c_int(), c_int()
        self._ok("POAGetImageSize", self.lib.POAGetImageSize(cam_id, byref(w), byref(h)))
        return w.value, h.value

    def set_start_pos(self, cam_id: int, x: int, y: int) -> None:
        self._ok("POASetImageStartPos", self.lib.POASetImageStartPos(cam_id, x, y))

    def start_video(self, cam_id: int) -> None:
        self._ok("POAStartExposure", self.lib.POAStartExposure(cam_id, 0))  # 0: continuous (video) mode

    def stop_video(self, cam_id: int) -> None:
        self.lib.POAStopExposure(cam_id)

    def get_video_data(self, cam_id: int, buf, size: int, wait_ms: int) -> int:
        """The raw error code (0 = frame, ERR_TIMEOUT = none yet)."""
        return self.lib.POAGetImageData(cam_id, buf, size, wait_ms)

    def dropped(self, cam_id: int) -> int:
        n = c_int()
        self._ok("POAGetDroppedImagesCount", self.lib.POAGetDroppedImagesCount(cam_id, byref(n)))
        return n.value
