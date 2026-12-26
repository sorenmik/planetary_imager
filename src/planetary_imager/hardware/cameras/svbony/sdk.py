"""ctypes bindings for SVBONY's SVBCameraSDK (SVBCameraSDK.h, 1.x), for the SV105, SV205, SV305, SV405 … cameras.
(SVBONY's ToupTek-made cameras, e.g. the SC571CC and SC715C, use the ToupTek driver's svbonycam brand instead;
the SV605 and SV705 use this SDK.)

Like ZWO's SDK: cameras by index, then by CameraID; the ROI (start included) is set only with the video stopped.
``long`` in the header is the platform's long: ``ctypes.c_long``.
"""
from __future__ import annotations

from ctypes import POINTER, Structure, byref, c_char, c_char_p, c_float, c_int, c_long, c_ubyte, c_uint

from ....notices import OutsideError
from ...native import LibSpec, load

# (the x64 build for Linux calls libusb, but does not name it as needed as the ARM64 one does)
LIB = LibSpec("svbony", "SVBCameraSDK.dll", "libSVBCameraSDK.so", env="SVBONY_LIB", linux_needs=("libusb-1.0.so.0",))

ERRORS = ["SUCCESS", "INVALID_INDEX", "INVALID_ID", "INVALID_CONTROL_TYPE", "CAMERA_CLOSED", "CAMERA_REMOVED",
          "INVALID_PATH", "INVALID_FILEFORMAT", "INVALID_SIZE", "INVALID_IMGTYPE", "OUTOF_BOUNDARY", "TIMEOUT",
          "INVALID_SEQUENCE", "BUFFER_TOO_SMALL", "VIDEO_MODE_ACTIVE", "EXPOSURE_IN_PROGRESS", "GENERAL_ERROR",
          "INVALID_MODE", "INVALID_DIRECTION", "UNKNOW_SENSOR_TYPE"]
ERR_TIMEOUT = 11

BAYER = {0: "RGGB", 1: "BGGR", 2: "GRBG", 3: "GBRG"}
IMG_RAW8, IMG_RAW10, IMG_RAW12, IMG_RAW14, IMG_RAW16 = 0, 1, 2, 3, 4
IMG_Y8, IMG_Y10, IMG_Y12, IMG_Y14, IMG_Y16 = 5, 6, 7, 8, 9
IMG_END = -1
#: the 16-bit formats, best first, with the bits they carry
WIDE_FORMATS = {IMG_RAW16: 16, IMG_RAW14: 14, IMG_RAW12: 12, IMG_RAW10: 10, IMG_Y16: 16, IMG_Y14: 14, IMG_Y12: 12,
                IMG_Y10: 10}
MODE_NORMAL = 0
# SVB_CONTROL_TYPE
(GAIN, EXPOSURE, GAMMA, GAMMA_CONTRAST, WB_R, WB_G, WB_B, FLIP, FRAME_SPEED_MODE, CONTRAST, SHARPNESS, SATURATION,
 AUTO_TARGET_BRIGHTNESS, BLACK_LEVEL, COOLER_ENABLE, TARGET_TEMPERATURE, CURRENT_TEMPERATURE, COOLER_POWER,
 BAD_PIXEL_CORRECTION_ENABLE, BAD_PIXEL_CORRECTION_THRESHOLD) = range(20)


class CameraInfo(Structure):
    _fields_ = [("FriendlyName", c_char * 32), ("CameraSN", c_char * 32), ("PortType", c_char * 32),
                ("DeviceID", c_uint), ("CameraID", c_int)]


class CameraProperty(Structure):
    _fields_ = [("MaxHeight", c_long), ("MaxWidth", c_long), ("IsColorCam", c_int), ("BayerPattern", c_int),
                ("SupportedBins", c_int * 16), ("SupportedVideoFormat", c_int * 8), ("MaxBitDepth", c_int),
                ("IsTriggerCam", c_int)]


class ControlCaps(Structure):
    _fields_ = [("Name", c_char * 64), ("Description", c_char * 128), ("MaxValue", c_long), ("MinValue", c_long),
                ("DefaultValue", c_long), ("IsAutoSupported", c_int), ("IsWritable", c_int), ("ControlType", c_int),
                ("Unused", c_char * 32)]


class SerialNumber(Structure):
    _fields_ = [("id", c_ubyte * 64)]


class SvbError(OutsideError):
    def __init__(self, func: str, code: int) -> None:
        self.code = code
        name = ERRORS[code] if 0 <= code < len(ERRORS) else str(code)
        super().__init__(f"{func} failed: SVB_ERROR_{name}")


class SvbSdk:
    def __init__(self, path: str | None = None) -> None:
        self.lib, self.path = load(LIB, path)
        L = self.lib
        P = POINTER
        sigs = {
            "SVBGetCameraInfo": [P(CameraInfo), c_int], "SVBGetCameraProperty": [c_int, P(CameraProperty)],
            "SVBOpenCamera": [c_int], "SVBCloseCamera": [c_int],
            "SVBGetNumOfControls": [c_int, P(c_int)], "SVBGetControlCaps": [c_int, c_int, P(ControlCaps)],
            "SVBGetControlValue": [c_int, c_int, P(c_long), P(c_int)],
            "SVBSetControlValue": [c_int, c_int, c_long, c_int],
            "SVBSetOutputImageType": [c_int, c_int],
            "SVBSetROIFormat": [c_int, c_int, c_int, c_int, c_int, c_int],
            "SVBGetROIFormat": [c_int, P(c_int), P(c_int), P(c_int), P(c_int), P(c_int)],
            "SVBGetDroppedFrames": [c_int, P(c_int)],
            "SVBStartVideoCapture": [c_int], "SVBStopVideoCapture": [c_int],
            "SVBGetVideoData": [c_int, P(c_ubyte), c_long, c_int],
            "SVBSetCameraMode": [c_int, c_int], "SVBGetSerialNumber": [c_int, P(SerialNumber)],
            "SVBGetSensorPixelSize": [c_int, P(c_float)], "SVBSetAutoSaveParam": [c_int, c_int],
        }
        for name, args in sigs.items():
            f = getattr(L, name)
            f.argtypes = args
            f.restype = c_int
        self._restore = getattr(L, "SVBRestoreDefaultParam", None)  # (not in the oldest versions)
        if self._restore is not None:
            self._restore.argtypes, self._restore.restype = [c_int], c_int
        L.SVBGetNumOfConnectedCameras.restype = c_int
        L.SVBGetNumOfConnectedCameras.argtypes = []
        L.SVBGetSDKVersion.restype = c_char_p
        L.SVBGetSDKVersion.argtypes = []

    def _ok(self, func: str, code: int) -> None:
        if code != 0:
            raise SvbError(func, code)

    def version(self) -> str:
        return (self.lib.SVBGetSDKVersion() or b"").decode(errors="replace")

    def num_cameras(self) -> int:
        return self.lib.SVBGetNumOfConnectedCameras()

    def camera_info(self, index: int) -> CameraInfo:
        p = CameraInfo()
        self._ok("SVBGetCameraInfo", self.lib.SVBGetCameraInfo(byref(p), index))
        return p

    def open(self, cam_id: int) -> None:
        self._ok("SVBOpenCamera", self.lib.SVBOpenCamera(cam_id))
        self.lib.SVBSetAutoSaveParam(cam_id, 0)  # leave the camera's stored settings alone

    def restore_defaults(self, cam_id: int) -> bool:
        """Every setting back to the camera's default (False: this library cannot, or it failed)."""
        return self._restore is not None and self._restore(cam_id) == 0

    def close(self, cam_id: int) -> None:
        self.lib.SVBCloseCamera(cam_id)

    def properties(self, cam_id: int) -> CameraProperty:
        p = CameraProperty()
        self._ok("SVBGetCameraProperty", self.lib.SVBGetCameraProperty(cam_id, byref(p)))
        return p

    def pixel_size(self, cam_id: int) -> float:
        v = c_float()
        return v.value if self.lib.SVBGetSensorPixelSize(cam_id, byref(v)) == 0 else 0.0

    def serial(self, cam_id: int) -> str:
        sn = SerialNumber()
        if self.lib.SVBGetSerialNumber(cam_id, byref(sn)) != 0:
            return ""
        return bytes(sn.id).split(b"\0", 1)[0].decode(errors="replace").strip()

    def set_normal_mode(self, cam_id: int) -> None:
        self.lib.SVBSetCameraMode(cam_id, MODE_NORMAL)  # only trigger cameras have modes: errors are fine

    def controls(self, cam_id: int) -> list[ControlCaps]:
        n = c_int()
        self._ok("SVBGetNumOfControls", self.lib.SVBGetNumOfControls(cam_id, byref(n)))
        out = []
        for i in range(n.value):
            c = ControlCaps()
            self._ok("SVBGetControlCaps", self.lib.SVBGetControlCaps(cam_id, i, byref(c)))
            out.append(c)
        return out

    def get_control(self, cam_id: int, ctype: int) -> int:
        v, auto = c_long(), c_int()
        self._ok("SVBGetControlValue", self.lib.SVBGetControlValue(cam_id, ctype, byref(v), byref(auto)))
        return v.value

    def set_control(self, cam_id: int, ctype: int, value: int) -> None:
        self._ok("SVBSetControlValue", self.lib.SVBSetControlValue(cam_id, ctype, value, 0))

    def set_image_type(self, cam_id: int, img_type: int) -> None:
        self._ok("SVBSetOutputImageType", self.lib.SVBSetOutputImageType(cam_id, img_type))

    def set_roi(self, cam_id: int, x: int, y: int, w: int, h: int, b: int) -> None:
        """Binned pixels; only with the video stopped."""
        self._ok("SVBSetROIFormat", self.lib.SVBSetROIFormat(cam_id, x, y, w, h, b))

    def get_roi(self, cam_id: int) -> tuple[int, int, int, int, int]:
        v = [c_int() for _ in range(5)]
        self._ok("SVBGetROIFormat", self.lib.SVBGetROIFormat(cam_id, *(byref(x) for x in v)))
        return tuple(x.value for x in v)  # type: ignore[return-value]

    def start_video(self, cam_id: int) -> None:
        self._ok("SVBStartVideoCapture", self.lib.SVBStartVideoCapture(cam_id))

    def stop_video(self, cam_id: int) -> None:
        self.lib.SVBStopVideoCapture(cam_id)

    def get_video_data(self, cam_id: int, buf, size: int, wait_ms: int) -> int:
        return self.lib.SVBGetVideoData(cam_id, buf, size, wait_ms)

    def dropped(self, cam_id: int) -> int:
        n = c_int()
        return n.value if self.lib.SVBGetDroppedFrames(cam_id, byref(n)) == 0 else 0
