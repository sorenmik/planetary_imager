"""Stand-ins for the camera makers' SDK bindings, for testing the camera drivers without the cameras (the way the
fake mount servers test the mount drivers). Each fake answers the same Python calls as the driver's binding
(``cameras/<maker>/sdk.py``) and renders frames of a SimSky through ``FakeSensor``.

They test the drivers' own logic: controls, ROI, start/stop, frame sizes and Bayer phases. Whether the bindings
match the real libraries is checked separately against the libraries themselves (tests/test_native_sdks.py).
"""
from __future__ import annotations

import ctypes
import threading
import time
from types import SimpleNamespace

import numpy as np

from ..camera import CameraInfo, Roi
from .sky import SimSky


class FakeSensor:
    """A camera's sensor and the state a maker's SDK keeps: ROI, bit depth, exposure, gain, streaming."""

    def __init__(self, info: CameraInfo, sky: SimSky | None = None) -> None:
        self.info = info
        self.sky = sky or SimSky("jupiter", seed=1)
        self.roi = Roi(0, 0, info.max_width, info.max_height, 1)
        self.bit_depth = 8
        self.exposure_us = 2000
        self.gain = 100
        self.offset = 10
        self.wb = (52, 95)
        self.running = False
        self.frames = 0
        self.lock = threading.RLock()

    def render(self) -> np.ndarray:
        """One frame of the ROI: (h, w) uint8 or uint16 (16-bit values use the top bits, as the SDKs do)."""
        with self.lock:
            r, bd = self.roi, self.bit_depth
            exp, gain = self.exposure_us, self.gain
        data = self.sky.render(self.info, r, exp, int(gain) % 600, self.offset, self.wb[0], self.wb[1], bd)
        self.frames += 1
        return data

    def raw(self) -> bytes:
        return self.render().tobytes()


def fake_info(name: str = "Fake ASI462MC", w: int = 1936, h: int = 1096, pixel_um: float = 2.9,
              color: bool = True, bayer: str | None = "RGGB", bits: int = 12) -> CameraInfo:
    return CameraInfo(name, w, h, pixel_um, color, bayer if color else None, bits, (1, 2))


# --------------------------------------------------------------------------- ZWO
class FakeAsiSdk:
    """Answers like cameras/zwo/sdk.AsiSdk."""

    def __init__(self, sensors: list[FakeSensor] | None = None, serials: bool = True) -> None:
        self.sensors = sensors if sensors is not None else [FakeSensor(fake_info("ZWO ASI462MC"))]
        self.has_serial = serials
        self.path = "fake"
        self.opened: set[int] = set()
        self.refuse_live_move = False
        self.usb3_host = True  # False: the USB 3 camera hangs on a USB 2 connection
        self.sensor_step = 4  # the sensor is read from multiples of this many pixels across
        self.hangs_at = range(0)  # exposures (us) at which a read ends only when the stream is stopped under it
        self._told: dict[int, tuple[int, int]] = {}  # where the library says that the ROI starts
        from ..cameras.zwo import sdk as asi

        self.asi = asi
        self._values: dict[int, dict[int, int]] = {i: {asi.GAIN: 100, asi.EXPOSURE: 2000, asi.OFFSET: 10,
                                                       asi.WB_R: 52, asi.WB_B: 95, asi.BANDWIDTHOVERLOAD: 50,
                                                       asi.TEMPERATURE: 215, asi.HIGH_SPEED_MODE: 0}
                                                   for i in range(len(self.sensors))}

    def version(self) -> str:
        return "1, 42, 0, 0"

    def num_cameras(self) -> int:
        return len(self.sensors)

    def camera_info(self, index: int):
        s = self.sensors[index].info
        bayer = {"RGGB": 0, "BGGR": 1, "GRBG": 2, "GBRG": 3}.get(s.bayer or "", 0)
        return SimpleNamespace(Name=s.name.encode(), CameraID=index, MaxWidth=s.max_width, MaxHeight=s.max_height,
                               IsColorCam=int(s.is_color), BayerPattern=bayer, SupportedBins=[*s.bins, 0],
                               PixelSize=s.pixel_um, BitDepth=s.bit_depth, IsUSB3Camera=int("ASI120" not in s.name),
                               IsUSB3Host=int(self.usb3_host))

    def open(self, cam_id: int) -> None:
        self.opened.add(cam_id)

    def close(self, cam_id: int) -> None:
        self.opened.discard(cam_id)

    def serial(self, cam_id: int) -> str:
        return f"ABCDEF{cam_id:010X}" if self.has_serial else ""

    def controls(self, cam_id: int) -> list:
        a = self.asi
        caps = [("Gain", a.GAIN, 0, 570, 100), ("Exposure", a.EXPOSURE, 32, 2_000_000_000, 10000),
                ("Offset", a.OFFSET, 0, 80, 10), ("WB_R", a.WB_R, 1, 99, 52), ("WB_B", a.WB_B, 1, 99, 95),
                ("BandWidth", a.BANDWIDTHOVERLOAD, 40, 100, 50), ("Temperature", a.TEMPERATURE, -500, 1000, 20),
                ("HighSpeedMode", a.HIGH_SPEED_MODE, 0, 1, 0)]
        if not self.sensors[cam_id].info.is_color:  # ZWO's mono cameras have no white balance
            caps = [c for c in caps if c[1] not in (a.WB_R, a.WB_B)]
        return [SimpleNamespace(Name=n.encode(), Description=n.encode(), MaxValue=hi, MinValue=lo, DefaultValue=d,
                                IsAutoSupported=0, IsWritable=int(t != a.TEMPERATURE), ControlType=t)
                for n, t, lo, hi, d in caps]

    def _check(self, cam_id: int) -> FakeSensor:
        if cam_id not in self.opened:
            raise self.asi.AsiError("call", 4)  # CAMERA_CLOSED
        return self.sensors[cam_id]

    def get_control(self, cam_id: int, ctype: int) -> tuple[int, bool]:
        self._check(cam_id)
        return self._values[cam_id].get(ctype, 0), False

    def set_control(self, cam_id: int, ctype: int, value: int, auto: bool = False) -> None:
        s = self._check(cam_id)
        self._values[cam_id][ctype] = int(value)
        if ctype == self.asi.EXPOSURE:
            s.exposure_us = int(value)
        elif ctype == self.asi.GAIN:
            s.gain = int(value)

    def set_roi_format(self, cam_id: int, w: int, h: int, bin: int, img_type: int) -> None:
        s = self._check(cam_id)
        if s.running:
            raise self.asi.AsiError("ASISetROIFormat", 14)  # VIDEO_MODE_ACTIVE
        if w % 8 or h % 2:
            raise self.asi.AsiError("ASISetROIFormat", 8)  # INVALID_SIZE
        s.roi = Roi(s.roi.x, s.roi.y, w, h, bin)
        s.bit_depth = 16 if img_type == self.asi.IMG_RAW16 else 8

    def set_start_pos(self, cam_id: int, x: int, y: int) -> None:
        s = self._check(cam_id)
        if s.running and self.refuse_live_move:
            raise self.asi.AsiError("ASISetStartPos", 14)
        # rounded down to 4 sensor pixels across and 2 down, without a word (measured on an ASI178MC, 2026-12-26).
        # The sensor itself may be read in coarser steps, and nothing tells (the ASI533MC: 16)
        b = s.roi.bin
        self._told[cam_id] = x * b // 4 * 4 // b, y * b // 2 * 2 // b
        s.roi = Roi(x * b // self.sensor_step * self.sensor_step // b, self._told[cam_id][1], s.roi.w, s.roi.h, b)

    def get_start_pos(self, cam_id: int) -> tuple[int, int]:
        s = self._check(cam_id)
        return self._told.get(cam_id, (s.roi.x, s.roi.y))

    def dropped(self, cam_id: int) -> int:
        return 0

    def start_video(self, cam_id: int) -> None:
        self._check(cam_id).running = True

    def stop_video(self, cam_id: int) -> None:
        self.sensors[cam_id].running = False

    def hang(self, cam_id: int) -> bool:
        """An ASI120MC does this at 320x240 and 16 ms (measured 2026-12-26). Returns after stop_video; False: all well."""
        s = self.sensors[cam_id]
        if not s.running or s.exposure_us not in self.hangs_at:
            return False
        while s.running:
            time.sleep(0.005)
        return True

    def get_video_data(self, cam_id: int, buf, size: int, wait_ms: int) -> int:
        s = self._check(cam_id)
        if self.hang(cam_id):
            return self.asi.ERR_TIMEOUT
        if not s.running:
            time.sleep(min(wait_ms, 50) / 1000)
            return self.asi.ERR_TIMEOUT
        raw = s.raw()
        if len(raw) != size:
            return 13  # BUFFER_TOO_SMALL
        ctypes.memmove(buf, raw, size)
        return 0


# --------------------------------------------------------------------------- Player One
class FakePoaSdk:
    """Answers like cameras/playerone/sdk.PoaSdk."""

    def __init__(self, sensors: list[FakeSensor] | None = None) -> None:
        from ..cameras.playerone import sdk as poa

        self.poa = poa
        self.sensors = sensors if sensors is not None else [FakeSensor(fake_info("Mars-C II", 1944, 1096, 2.9))]
        self.opened: set[int] = set()
        self.path = "fake"
        self._v: dict[int, dict[int, float]] = {i: {poa.EXPOSURE: 2000, poa.GAIN: 100, poa.OFFSET: 12,
                                                    poa.WB_R: 0, poa.WB_B: 0, poa.USB_BANDWIDTH_LIMIT: 90,
                                                    poa.TEMPERATURE: 21.5} for i in range(len(self.sensors))}

    def version(self) -> str:
        return "3.11.0"

    def num_cameras(self) -> int:
        return len(self.sensors)

    def camera_info(self, index: int):
        s = self.sensors[index].info
        bayer = {"RGGB": 0, "BGGR": 1, "GRBG": 2, "GBRG": 3}.get(s.bayer or "", -1)
        return SimpleNamespace(cameraModelName=s.name.encode(), SN=f"POA{index:05d}".encode(), cameraID=100 + index,
                               maxWidth=s.max_width, maxHeight=s.max_height, bitDepth=s.bit_depth,
                               isColorCamera=int(s.is_color), isUSB3Speed=1, bayerPattern=bayer,
                               pixelSize=s.pixel_um, bins=[*s.bins, 0, 0])

    def _s(self, cam_id: int) -> FakeSensor:
        if cam_id not in self.opened:
            raise self.poa.PoaError("call", 5)  # NOT_OPENED
        return self.sensors[cam_id - 100]

    def open(self, cam_id: int) -> None:
        self.opened.add(cam_id)

    def close(self, cam_id: int) -> None:
        self.opened.discard(cam_id)

    def configs(self, cam_id: int) -> list:
        p = self.poa

        def val(v, t):
            return SimpleNamespace(intValue=int(v), floatValue=float(v), boolValue=int(bool(v)))

        rows = [(p.EXPOSURE, p.VAL_INT, 10, 2_000_000_000, 10000), (p.GAIN, p.VAL_INT, 0, 500, 100),
                (p.OFFSET, p.VAL_INT, 0, 100, 12), (p.WB_R, p.VAL_INT, -1200, 1200, 0),
                (p.WB_B, p.VAL_INT, -1200, 1200, 0), (p.USB_BANDWIDTH_LIMIT, p.VAL_INT, 35, 100, 90),
                (p.TEMPERATURE, p.VAL_FLOAT, -50.0, 100.0, 20.0), (p.COOLER, p.VAL_BOOL, 0, 1, 0)]
        return [SimpleNamespace(configID=c, valueType=t, minValue=val(lo, t), maxValue=val(hi, t),
                                defaultValue=val(d, t), isWritable=int(c != p.TEMPERATURE), isSupportAuto=1,
                                szDescription=b"fake") for c, t, lo, hi, d in rows]

    def get_config(self, cam_id: int, conf: int, value_type: int) -> float:
        self._s(cam_id)
        return float(self._v[cam_id - 100].get(conf, 0))

    def set_config(self, cam_id: int, conf: int, value: float) -> None:
        s = self._s(cam_id)
        self._v[cam_id - 100][conf] = value
        if conf == self.poa.EXPOSURE:
            s.exposure_us = int(value)
        elif conf == self.poa.GAIN:
            s.gain = int(value)

    def set_roi(self, cam_id: int, w: int, h: int, bin: int, fmt: int) -> None:
        s = self._s(cam_id)
        if s.running:
            raise self.poa.PoaError("POASetImageSize", 11)  # EXPOSING
        s.roi = Roi(s.roi.x, s.roi.y, w // 4 * 4, h // 2 * 2, bin)
        s.bit_depth = 16 if fmt == self.poa.RAW16 else 8

    def get_size(self, cam_id: int) -> tuple[int, int]:
        s = self._s(cam_id)
        return s.roi.w, s.roi.h

    def set_start_pos(self, cam_id: int, x: int, y: int) -> None:
        s = self._s(cam_id)
        s.roi = Roi(x, y, s.roi.w, s.roi.h, s.roi.bin)

    def start_video(self, cam_id: int) -> None:
        self._s(cam_id).running = True

    def stop_video(self, cam_id: int) -> None:
        self.sensors[cam_id - 100].running = False

    def get_video_data(self, cam_id: int, buf, size: int, wait_ms: int) -> int:
        s = self._s(cam_id)
        if not s.running:
            return self.poa.ERR_TIMEOUT
        raw = s.raw()
        if len(raw) > size:
            return 10  # SIZE_LESS
        ctypes.memmove(buf, raw, len(raw))
        return 0

    def dropped(self, cam_id: int) -> int:
        return 0


# --------------------------------------------------------------------------- ToupTek family
class FakeToupSdk:
    """Answers like cameras/touptek/sdk.ToupSdk: frames are announced through the event callback, from a thread,
    like the real SDK does. right_aligned: 16-bit data as 12-bit values (0…4095), as some SDK versions send."""

    def __init__(self, sensors: list[FakeSensor] | None = None, right_aligned: bool = False) -> None:
        from ..cameras.touptek import sdk as tp

        self.tp = tp
        self.sensors = sensors if sensors is not None else [FakeSensor(fake_info("ATR585C", 3840, 2160, 2.9))]
        self.right_aligned = right_aligned
        self.path = "fake"
        self.prefix = "Altaircam_"
        self.handles: dict[int, dict] = {}
        self.events: list[int] = []  # extra events to send (EVENT_DISCONNECTED ...)
        self.usb3_host = True  # False: the USB 3 camera hangs on a USB 2 port

    def version(self) -> str:
        return "60.32549.20260908"

    def enum(self) -> list:
        tp = self.tp
        out = []
        for i, s in enumerate(self.sensors):
            flag = tp.FLAG_RAW12 | tp.FLAG_RAW8 | tp.FLAG_USB30 | tp.FLAG_BLACKLEVEL | tp.FLAG_GETTEMPERATURE
            if not s.info.is_color:
                flag |= tp.FLAG_MONO
            if not self.usb3_host:
                flag |= tp.FLAG_USB30_OVER_USB20
            out.append(tp.Device(f"tp-{i}", s.info.name, s.info.name, flag, 3, s.info.pixel_um, s.info.max_width,
                                 s.info.max_height))
        return out

    def _h(self, h) -> dict:
        if h not in self.handles:
            raise self.tp.ToupError("call", 0x8000FFFF)
        return self.handles[h]

    def open(self, cam_id: str):
        i = int(cam_id.split("-")[1])
        h = 1000 + i
        s = self.sensors[i]
        self.handles[h] = {"s": s, "opt": {self.tp.OPTION_RAW: 0, self.tp.OPTION_BITDEPTH: 0,
                                           self.tp.OPTION_BINNING: 1, self.tp.OPTION_BLACKLEVEL: 0},
                           "roi": (0, 0, s.info.max_width, s.info.max_height), "speed": 3, "cb": None,
                           "thread": None, "seq": 0}
        return h

    def close(self, h) -> None:
        if h in self.handles:
            self.stop(h)
            del self.handles[h]

    def _apply(self, c: dict) -> None:
        s: FakeSensor = c["s"]
        b = c["opt"][self.tp.OPTION_BINNING] & 0x0F or 1
        x, y, w, hh = c["roi"]
        with s.lock:
            s.roi = Roi(x // b, y // b, w // b // 2 * 2, hh // b // 2 * 2, b)
            s.bit_depth = 16 if c["opt"][self.tp.OPTION_BITDEPTH] else 8

    def start(self, h, callback) -> None:
        c = self._h(h)
        if not c["opt"][self.tp.OPTION_RAW]:
            raise self.tp.ToupError("StartPullModeWithCallback", 0x8000FFFF)  # this fake only does RAW
        self._apply(c)
        c["cb"] = callback
        s: FakeSensor = c["s"]
        s.running = True
        c["frame"] = None

        def run() -> None:
            while s.running:
                for e in self.events:
                    callback(e, None)
                self.events.clear()
                time.sleep(max(0.002, s.exposure_us / 1e6))
                if not s.running:
                    break
                data = s.render()
                if data.dtype == np.uint16 and self.right_aligned:
                    data = data >> 4
                c["seq"] += 1
                c["frame"] = (data, c["seq"])
                callback(self.tp.EVENT_IMAGE, None)

        c["thread"] = threading.Thread(target=run, daemon=True)
        c["thread"].start()

    def stop(self, h) -> None:
        c = self._h(h)
        c["s"].running = False
        if c["thread"] is not None:
            c["thread"].join(2)
        c["thread"] = None

    def pull(self, h, buf):
        c = self._h(h)
        f, c["frame"] = c.get("frame"), None
        if f is None:
            return None
        data, seq = f
        raw = data.tobytes()
        ctypes.memmove(buf, raw, len(raw))
        return SimpleNamespace(width=data.shape[1], height=data.shape[0], flag=self.tp.FRAMEINFO_FLAG_SEQ, seq=seq,
                               timestamp=0)

    def set_option(self, h, option: int, value: int) -> None:
        c = self._h(h)
        if option in (self.tp.OPTION_BITDEPTH, self.tp.OPTION_BINNING, self.tp.OPTION_RAW) and c["s"].running:
            raise self.tp.ToupError("put_Option", 0x8000FFFF)
        c["opt"][option] = value
        if option == self.tp.OPTION_BLACKLEVEL:
            c["s"].offset = value

    def get_option(self, h, option: int) -> int:
        return self._h(h)["opt"].get(option, 0)

    def set_resolution(self, h, index: int) -> None:
        self._h(h)

    def raw_format(self, h) -> tuple[str, int]:
        s = self._h(h)["s"]
        return (s.info.bayer or "YYYY"), 12

    def max_bit_depth(self, h) -> int:
        return 12

    def set_auto_exposure(self, h, on: bool) -> None:
        self._h(h)

    def exposure_range(self, h) -> tuple[int, int, int]:
        return 10, 5_000_000, 10000

    def get_exposure(self, h) -> int:
        return self._h(h)["s"].exposure_us

    def set_exposure(self, h, us: int) -> None:
        self._h(h)["s"].exposure_us = int(us)

    def gain_range(self, h) -> tuple[int, int, int]:
        return 100, 5000, 100

    def get_gain(self, h) -> int:
        return self._h(h)["s"].gain

    def set_gain(self, h, percent: int) -> None:
        self._h(h)["s"].gain = int(percent)

    def get_speed(self, h) -> int:
        return self._h(h)["speed"]

    def set_speed(self, h, speed: int) -> None:
        self._h(h)["speed"] = speed

    def temperature(self, h) -> int:
        return 215

    def serial(self, h) -> str:
        return f"TP{h:030d}"

    def set_roi(self, h, x: int, y: int, w: int, hh: int) -> None:
        c = self._h(h)
        if (x | y | w | hh) & 1:
            raise self.tp.ToupError("put_Roi", 0x80070057)
        c["roi"] = (x, y, w, hh)
        if c["s"].running:
            self._apply(c)

    def get_roi(self, h) -> tuple[int, int, int, int]:
        return self._h(h)["roi"]


# --------------------------------------------------------------------------- QHY
class FakeQhySdk:
    """Answers like cameras/qhy/sdk.QhySdk: live mode, frames polled (None until the next one is exposed)."""

    def __init__(self, sensors: list[FakeSensor] | None = None) -> None:
        from ..cameras.qhy import sdk as q

        self.q = q
        self.sensors = sensors if sensors is not None else [FakeSensor(fake_info("QHY5III462C", 1920, 1080, 2.9))]
        self.path = "fake"
        self.handles: dict[int, dict] = {}

    def version(self) -> str:
        return "25.9.29"

    def scan(self) -> list[tuple[str, str]]:
        return [(f"{s.info.name}-{i:016x}", s.info.name) for i, s in enumerate(self.sensors)]

    def open(self, cam_id: str):
        i = int(cam_id.rsplit("-", 1)[1], 16)
        self.handles[500 + i] = {"s": self.sensors[i], "live": False, "init": False, "bin": 1, "bits": 8,
                                 "v": {self.q.CONTROL_OFFSET: 30, self.q.CONTROL_USBTRAFFIC: 10,
                                       self.q.CONTROL_CURTEMP: 21.5, self.q.CONTROL_TRANSFERBIT: 8},
                                 "next": 0.0}
        return 500 + i

    def _h(self, h) -> dict:
        if h not in self.handles:
            raise self.q.QhyError("call", self.q.ERROR)
        return self.handles[h]

    def init_live(self, h) -> None:
        self._h(h)["init"] = True

    def close(self, h) -> None:
        self.handles.pop(h, None)

    def available(self, h, control: int) -> int:
        q = self.q
        s = self._h(h)["s"]
        if control == q.CAM_COLOR:
            return {"GBRG": 1, "GRBG": 2, "BGGR": 3, "RGGB": 4}.get(s.info.bayer or "", q.ERROR)
        ok = {q.CONTROL_EXPOSURE, q.CONTROL_GAIN, q.CONTROL_OFFSET, q.CONTROL_USBTRAFFIC, q.CONTROL_CURTEMP,
              q.CAM_BIN2X2MODE, q.CAM_16BITS, q.CONTROL_TRANSFERBIT}
        return q.SUCCESS if control in ok else q.ERROR

    def range(self, h, control: int) -> tuple[float, float, float]:
        q = self.q
        return {q.CONTROL_EXPOSURE: (1.0, 3.6e9, 1.0), q.CONTROL_GAIN: (0.0, 100.0, 1.0),
                q.CONTROL_OFFSET: (0.0, 255.0, 1.0), q.CONTROL_USBTRAFFIC: (0.0, 60.0, 1.0),
                q.CONTROL_CURTEMP: (-50.0, 50.0, 0.5)}[control]

    def get(self, h, control: int) -> float:
        c = self._h(h)
        if control == self.q.CONTROL_EXPOSURE:
            return float(c["s"].exposure_us)
        if control == self.q.CONTROL_GAIN:
            return float(c["s"].gain)
        return float(c["v"].get(control, 0))

    def set(self, h, control: int, value: float) -> None:
        c = self._h(h)
        if control == self.q.CONTROL_EXPOSURE:
            c["s"].exposure_us = int(value)
        elif control == self.q.CONTROL_GAIN:
            c["s"].gain = int(value)
        else:
            c["v"][control] = value

    def chip(self, h) -> tuple[int, int, float, int]:
        i = self._h(h)["s"].info
        return i.max_width, i.max_height, i.pixel_um, i.bit_depth

    def mem_length(self, h) -> int:
        i = self._h(h)["s"].info
        return i.max_width * i.max_height * 2

    def debayer(self, h, on: bool) -> None:
        self._h(h)

    def set_bin(self, h, b: int) -> None:
        c = self._h(h)
        if c["live"]:
            raise self.q.QhyError("SetQHYCCDBinMode", self.q.ERROR)
        c["bin"] = b

    def set_resolution(self, h, x: int, y: int, w: int, hh: int) -> None:
        c = self._h(h)
        if c["live"]:
            raise self.q.QhyError("SetQHYCCDResolution", self.q.ERROR)
        s = c["s"]
        s.roi = Roi(x, y, w, hh, c["bin"])

    def set_bits(self, h, bits: int) -> None:
        c = self._h(h)
        c["bits"] = bits
        c["s"].bit_depth = bits

    def begin_live(self, h) -> None:
        c = self._h(h)
        if not c["init"]:
            raise self.q.QhyError("BeginQHYCCDLive", self.q.ERROR)
        c["live"] = True
        c["s"].running = True
        c["next"] = time.monotonic() + c["s"].exposure_us / 1e6

    def stop_live(self, h) -> None:
        c = self._h(h)
        c["live"] = False
        c["s"].running = False

    def live_frame(self, h, buf):
        c = self._h(h)
        if not c["live"] or time.monotonic() < c["next"]:
            return None
        c["next"] = time.monotonic() + max(0.002, c["s"].exposure_us / 1e6)
        data = c["s"].render()
        raw = data.tobytes()
        ctypes.memmove(buf, raw, len(raw))
        return data.shape[1], data.shape[0], 16 if data.dtype == np.uint16 else 8, 1


# --------------------------------------------------------------------------- SVBONY
class FakeSvbSdk:
    """Answers like cameras/svbony/sdk.SvbSdk. right_aligned: RAW12 data as 0…4095 (wide format RAW12). The camera
    keeps its settings when it is closed; can_restore: the library has SVBRestoreDefaultParam."""

    can_restore = True

    def __init__(self, sensors: list[FakeSensor] | None = None, right_aligned: bool = False) -> None:
        from ..cameras.svbony import sdk as svb

        self.svb = svb
        self.sensors = sensors if sensors is not None else [FakeSensor(fake_info("SVBONY SV305", 1920, 1080, 2.9))]
        self.right_aligned = right_aligned
        self.path = "fake"
        self.opened: set[int] = set()
        self._v = {i: {svb.BLACK_LEVEL: 10, svb.WB_R: 120, svb.WB_B: 140, svb.CURRENT_TEMPERATURE: 215,
                       svb.GAMMA: 100, svb.SHARPNESS: 0} for i in range(len(self.sensors))}

    def version(self) -> str:
        return "1.13.4"

    def num_cameras(self) -> int:
        return len(self.sensors)

    def camera_info(self, index: int):
        s = self.sensors[index].info
        return SimpleNamespace(FriendlyName=s.name.encode(), CameraSN=f"SVB{index:08d}".encode(), CameraID=20 + index)

    def _s(self, cam_id: int) -> FakeSensor:
        if cam_id not in self.opened:
            raise self.svb.SvbError("call", 4)  # CAMERA_CLOSED
        return self.sensors[cam_id - 20]

    def open(self, cam_id: int) -> None:
        self.opened.add(cam_id)

    def close(self, cam_id: int) -> None:
        self.opened.discard(cam_id)

    def properties(self, cam_id: int):
        i = self._s(cam_id).info
        v = self.svb
        bayer = {"RGGB": 0, "BGGR": 1, "GRBG": 2, "GBRG": 3}.get(i.bayer or "", 0)
        fmts = [v.IMG_RAW8, v.IMG_RAW12 if self.right_aligned else v.IMG_RAW16, v.IMG_END] if i.is_color \
            else [v.IMG_Y8, v.IMG_Y16, v.IMG_END]
        return SimpleNamespace(MaxWidth=i.max_width, MaxHeight=i.max_height, IsColorCam=int(i.is_color),
                               BayerPattern=bayer, SupportedBins=[*i.bins, 0], SupportedVideoFormat=fmts + [-1] * 5,
                               MaxBitDepth=12, IsTriggerCam=0)

    def pixel_size(self, cam_id: int) -> float:
        return self._s(cam_id).info.pixel_um

    def serial(self, cam_id: int) -> str:
        self._s(cam_id)
        return f"SVB{cam_id - 20:08d}"

    def set_normal_mode(self, cam_id: int) -> None:
        self._s(cam_id)

    def controls(self, cam_id: int) -> list:
        v = self.svb
        rows = [("Gain", v.GAIN, 0, 720, 100), ("Exposure", v.EXPOSURE, 30, 2_000_000_000, 10000),
                ("Offset", v.BLACK_LEVEL, 0, 255, 10), ("WB_R", v.WB_R, 0, 255, 128), ("WB_B", v.WB_B, 0, 255, 128),
                ("Temp", v.CURRENT_TEMPERATURE, -500, 1000, 0), ("Gamma", v.GAMMA, 0, 1000, 100),
                ("Sharpness", v.SHARPNESS, 0, 100, 0), ("Cooler", v.COOLER_ENABLE, 0, 1, 0),
                ("Target", v.TARGET_TEMPERATURE, -500, 500, 0)]
        return [SimpleNamespace(Name=n.encode(), Description=n.encode(), MinValue=lo, MaxValue=hi, DefaultValue=d,
                                IsAutoSupported=1, IsWritable=int(t != v.CURRENT_TEMPERATURE), ControlType=t)
                for n, t, lo, hi, d in rows]

    def get_control(self, cam_id: int, ctype: int) -> int:
        s = self._s(cam_id)
        if ctype == self.svb.EXPOSURE:
            return s.exposure_us
        if ctype == self.svb.GAIN:
            return s.gain
        return self._v[cam_id - 20].get(ctype, 0)

    def set_control(self, cam_id: int, ctype: int, value: int) -> None:
        s = self._s(cam_id)
        if ctype == self.svb.EXPOSURE:
            s.exposure_us = int(value)
        elif ctype == self.svb.GAIN:
            s.gain = int(value)
        else:
            self._v[cam_id - 20][ctype] = int(value)

    def restore_defaults(self, cam_id: int) -> bool:
        if self.can_restore:
            for c in self.controls(cam_id):
                if c.IsWritable:
                    self.set_control(cam_id, c.ControlType, c.DefaultValue)
        return self.can_restore

    def set_image_type(self, cam_id: int, img_type: int) -> None:
        s = self._s(cam_id)
        if s.running:
            raise self.svb.SvbError("SVBSetOutputImageType", 14)
        s.bit_depth = 8 if img_type in (self.svb.IMG_RAW8, self.svb.IMG_Y8) else 16

    def set_roi(self, cam_id: int, x: int, y: int, w: int, h: int, b: int) -> None:
        s = self._s(cam_id)
        if s.running:
            raise self.svb.SvbError("SVBSetROIFormat", 14)  # VIDEO_MODE_ACTIVE
        if w % 8 or h % 2:
            raise self.svb.SvbError("SVBSetROIFormat", 8)
        s.roi = Roi(x, y, w, h, b)

    def get_roi(self, cam_id: int):
        r = self._s(cam_id).roi
        return r.x, r.y, r.w, r.h, r.bin

    def start_video(self, cam_id: int) -> None:
        self._s(cam_id).running = True

    def stop_video(self, cam_id: int) -> None:
        self.sensors[cam_id - 20].running = False

    def get_video_data(self, cam_id: int, buf, size: int, wait_ms: int) -> int:
        s = self._s(cam_id)
        if not s.running:
            return self.svb.ERR_TIMEOUT
        data = s.render()
        if data.dtype == np.uint16 and self.right_aligned:
            data = data >> 4
        raw = data.tobytes()
        if len(raw) != size:
            return 13  # BUFFER_TOO_SMALL
        ctypes.memmove(buf, raw, size)
        return 0

    def dropped(self, cam_id: int) -> int:
        return 0
