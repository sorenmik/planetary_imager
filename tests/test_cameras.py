"""The camera registry, the library loader, the SDK store, and every driver against its fake SDK (the camera
contract in camera_contract.py). ``--camera=<kind>`` also runs the contract on a real camera."""
from __future__ import annotations

import ctypes
import hashlib
import io
import json
import shutil
import subprocess
import sys
import time
import zipfile
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from camera_contract import check_camera
from planetary_imager.config import Settings
from planetary_imager.hardware import native, sdk_store
from planetary_imager.hardware.camera import GAIN_DB10, GAIN_PERCENT, CameraInfo, ControlRange, FrameQueue, Roi
from planetary_imager.hardware.cameras import registry
from planetary_imager.hardware.cameras.registry import CameraRef
from planetary_imager.hardware.cameras.zwo.driver import ZwoCamera
from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.cameras.playerone.driver import PlayerOneCamera
from planetary_imager.hardware.cameras.qhy.driver import QhyCamera
from planetary_imager.hardware.cameras.svbony.driver import SvbonyCamera
from planetary_imager.hardware.cameras.touptek.driver import ToupCamera
from planetary_imager.hardware.sim.fake_sdks import FakeAsiSdk, FakePoaSdk, FakeQhySdk, FakeSensor, FakeSvbSdk, FakeToupSdk, fake_info
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.imaging.autoexpose import AutoExposure, AutoExposureSettings


# --------------------------------------------------------------------------- the contract, per driver
def test_contract_simulator(sky):
    check_camera(SimCamera(sky, realtime=False))


def test_contract_zwo_fake():
    check_camera(ZwoCamera(0, asi=FakeAsiSdk()))


def test_contract_playerone_fake():
    check_camera(PlayerOneCamera(0, poa=FakePoaSdk()))


def _toup(toup=None) -> ToupCamera:
    toup = toup or FakeToupSdk()
    return ToupCamera(toup.enum()[0], "altaircam", toup=toup)


def test_contract_touptek_fake():
    check_camera(_toup())


def test_contract_touptek_fake_mono_right_aligned():
    check_camera(_toup(FakeToupSdk([FakeSensor(fake_info("ATR3CMOS26000KMA", 1920, 1080, color=False))],
                                   right_aligned=True)))


def test_touptek_controls_serial_and_bayer():
    cam = _toup(FakeToupSdk([FakeSensor(fake_info("ATR585C", 1920, 1080, bayer="GBRG"))]))
    cam.open()
    try:
        c = cam.controls()
        assert c["gain"].unit == GAIN_PERCENT and c["gain"].min == 100
        assert c["offset"].max == 31 * 16  # 12-bit black level
        assert c["bandwidth"].max == 3 and cam.get_control("temperature") == 215
        assert cam.info.bayer == "GBRG" and cam.info.bit_depth == 12 and cam.info.serial.startswith("TP")
        cam.set_control("offset", 40)
        assert cam.get_control("offset") == 40
    finally:
        cam.close()


def test_touptek_16_bit_is_left_aligned_either_way():
    tops = []
    for right in (False, True):
        cam = _toup(FakeToupSdk(right_aligned=right))
        cam.open()
        try:
            cam.set_control("exposure", 20000)
            cam.set_roi(cam.centered_roi(256, 128), 16)
            cam.start()
            f = next(f for f in iter(lambda: cam.read_frame(2000), 0) if f is not None)
            assert not (f.data & 0x0F).any()  # 12-bit data in the top bits
            tops.append(int(f.data.max()))
        finally:
            cam.close()
    assert abs(tops[0] - tops[1]) < 0.2 * tops[0]


def test_touptek_binning_uses_sensor_pixels():
    toup = FakeToupSdk()
    cam = _toup(toup)
    cam.open()
    try:
        r = cam.set_roi(cam.centered_roi(200, 100, bin=2), 8)
        x, y, w, h = toup.get_roi(cam.h)
        assert (x, y, w, h) == (r.x * 2, r.y * 2, r.w * 2, r.h * 2)
        cam.start()
        f = next(f for f in iter(lambda: cam.read_frame(2000), 0) if f is not None)
        assert f.data.shape == (r.h, r.w) and f.roi.bin == 2
    finally:
        cam.close()


def test_touptek_disconnect_is_reported():
    from planetary_imager.hardware.camera import CameraError
    from planetary_imager.hardware.cameras.touptek import sdk as tp

    toup = FakeToupSdk()
    cam = _toup(toup)
    cam.open()
    try:
        cam.start()
        toup.events.append(tp.EVENT_DISCONNECTED)
        with pytest.raises(CameraError, match="disconnected"):
            for _ in range(20):
                cam.read_frame(500)
    finally:
        cam.close()


def test_touptek_picture_is_the_right_way_up():
    """The SDK turns it upside down on Windows by default, and counts the ROI's y from the bottom then."""
    from planetary_imager.hardware.cameras.touptek import sdk as tp

    toup = FakeToupSdk()
    cam = _toup(toup)
    cam.open()
    try:
        assert cam.sdk.handles[cam.h]["opt"][tp.OPTION_UPSIDEDOWN] == 0
    finally:
        cam.close()


def test_touptek_brands():
    from planetary_imager.hardware.cameras.touptek import sdk as tp

    assert tp.BRANDS["omegonprocam"].prefix == "Omegonprocam_"
    assert tp.lib_spec("altaircam").filename("win32") == "altaircam.dll"
    assert tp.lib_spec("altaircam").filename("linux") == "libaltaircam.so"
    assert tp.fourcc(ord("G") | ord("B") << 8 | ord("R") << 16 | ord("G") << 24) == "GBRG"
    for key, b in registry.BACKENDS.items():
        if b.module == ".touptek":
            assert key in tp.BRANDS and b.sdk == key


def _qhy(qhy=None) -> QhyCamera:
    qhy = qhy or FakeQhySdk()
    cid, model = qhy.scan()[0]
    return QhyCamera(cid, model, qhy=qhy)


def test_contract_qhy_fake():
    check_camera(_qhy())


def test_contract_qhy_fake_mono():
    check_camera(_qhy(FakeQhySdk([FakeSensor(fake_info("QHY5III174M", 1920, 1200, 5.86, color=False))])))


def test_qhy_controls_and_ids():
    qhy = FakeQhySdk([FakeSensor(fake_info("QHY5III462C", 1920, 1080, bayer="GBRG"))])
    cam = _qhy(qhy)
    cam.open()
    try:
        c = cam.controls()
        assert c["gain"].unit == "" and c["exposure"].unit == "µs"
        assert cam.get_control("temperature") == 215 and not c["temperature"].writable
        assert cam.info.bayer == "GBRG" and cam.info.bins == (1, 2) and cam.info.serial == cam.cam_id
        cam.start()
        r = cam.move_roi(100, 60)  # QHY moves only with the stream stopped: restarted
        assert qhy.sensors[0].roi.x == r.x == 100 and cam.running
    finally:
        cam.close()


def test_contract_svbony_fake():
    check_camera(SvbonyCamera(0, svb=FakeSvbSdk()))


def test_contract_svbony_fake_mono_right_aligned():
    check_camera(SvbonyCamera(0, svb=FakeSvbSdk([FakeSensor(fake_info("SV305M PRO", 1920, 1080, color=False))],
                                                right_aligned=True)))


@pytest.mark.parametrize("can_restore", [True, False])
def test_svbony_settings_of_another_program_are_forgotten(can_restore):
    """Gamma and sharpness, left by a program for the Moon by day, change the raw data, and the app has no control for
    them. A cooler that is cooling goes on."""
    from planetary_imager.hardware.cameras.svbony import sdk

    svb = FakeSvbSdk()
    svb.can_restore = can_restore
    svb.open(20)
    for ctype, value in ((sdk.GAMMA, 300), (sdk.SHARPNESS, 80), (sdk.GAIN, 700), (sdk.BLACK_LEVEL, 200),
                         (sdk.COOLER_ENABLE, 1), (sdk.TARGET_TEMPERATURE, -100)):
        svb.set_control(20, ctype, value)
    svb.close(20)
    cam = SvbonyCamera(0, svb=svb)
    cam.open()
    try:
        assert svb.get_control(20, sdk.GAMMA) == 100 and svb.get_control(20, sdk.SHARPNESS) == 0
        assert cam.get_control("gain") == 100 and cam.get_control("offset") == 10
        assert svb.get_control(20, sdk.COOLER_ENABLE) == 1 and svb.get_control(20, sdk.TARGET_TEMPERATURE) == -100
    finally:
        cam.close()


def test_svbony_raw12_comes_out_left_aligned():
    cam = SvbonyCamera(0, svb=FakeSvbSdk(right_aligned=True))
    cam.open()
    try:
        assert cam.info.serial == "SVB00000000" and "temperature" in cam.controls()
        cam.set_roi(cam.centered_roi(256, 128), 16)
        cam.start()
        f = next(f for f in iter(lambda: cam.read_frame(2000), 0) if f is not None)
        assert f.data.dtype == np.uint16 and f.data.any() and not (f.data & 0x0F).any()
    finally:
        cam.close()


def test_playerone_temperature_and_serial():
    cam = PlayerOneCamera(0, poa=FakePoaSdk())
    cam.open()
    assert cam.info.serial == "POA00000" and cam.info.width_align == 4
    assert cam.get_control("temperature") == 215  # 21.5 °C in the shared 0.1 °C
    assert cam.controls()["temperature"].max == 1000
    cam.close()


def test_zwo_live_move_refused_restarts():
    asi = FakeAsiSdk()
    asi.refuse_live_move = True
    cam = ZwoCamera(0, asi=asi)
    cam.open()
    cam.start()
    r = cam.move_roi(112, 60)
    assert asi.sensors[0].roi.x == r.x == 112 and cam.running
    cam.close()


@pytest.mark.parametrize("sensor_step", [4, 16])
@pytest.mark.parametrize("bin", [1, 2, 3, 4])
def test_zwo_the_roi_is_where_the_sensor_is_read(bin, sensor_step):
    """ZWO's library rounds the start down to 4 sensor pixels (ASI178MC). The ASI533MC's sensor is read from multiples of
    16, and the library still says 4: the frames were labelled up to 12 pixels too far to the right."""
    info = CameraInfo("ZWO ASI533MC Pro", 3008, 3008, 3.76, True, "RGGB", 14, (1, 2, 3, 4))
    asi = FakeAsiSdk([FakeSensor(info)])
    asi.sensor_step = sensor_step
    cam = ZwoCamera(0, asi=asi)
    cam.open()
    for streaming in (False, True):
        cam.set_roi(cam.centered_roi(320, 240, bin=bin))
        if streaming:
            cam.start()
        for x in range(100, 134):
            moved = cam.move_roi(x, x + 1)
            assert moved == cam.roi == asi.sensors[0].roi, x
            assert abs(moved.x - x) <= 8 and abs(moved.y - x - 1) < 2  # (the nearest place there is)
            assert cam.set_roi(moved.moved(x + 2, 50)) == asi.sensors[0].roi
        last = cam.move_roi(9999, 9999)
        assert last == asi.sensors[0].roi and last.x + last.w <= 3008 // bin and last.y + last.h <= 3008 // bin
    cam.close()


def test_a_camera_that_rounds_the_roi_start_in_other_steps():
    """A model with steps the driver does not know: the ROI is still the one that the library tells."""
    class Coarse(FakeAsiSdk):
        def set_start_pos(self, cam_id, x, y):
            super().set_start_pos(cam_id, x // 32 * 32, y // 8 * 8)

    asi = Coarse()
    cam = ZwoCamera(0, asi=asi)
    cam.open()
    assert cam.set_roi(Roi(112, 60, 320, 240)) == Roi(96, 56, 320, 240) == cam.roi
    cam.start()
    assert cam.move_roi(240, 100) == Roi(224, 96, 320, 240) == asi.sensors[0].roi
    f = cam.read_frame(2000)
    assert f.roi == cam.roi and f.bayer == "RGGB"
    asi.refuse_live_move = True  # ... also when the stream has to be started again for the move
    assert cam.move_roi(112, 60) == Roi(96, 56, 320, 240) == cam.roi and cam.running
    cam.close()


@pytest.mark.parametrize("step", [1, 2, 4, 16])
def test_the_roi_start_goes_to_the_nearest_step(step):
    cam = SimCamera(SimSky("jupiter"))
    cam.info = replace(cam.info, max_width=1001, max_height=500, x_align=step)
    last = (1001 - 320) // step * step
    for x in range(-5, 700):
        at = cam.normalize_roi(Roi(x, 10, 320, 240)).x
        assert at % step == 0 and 0 <= at <= last
        assert at == last or abs(at - max(x, 0)) <= step // 2, x


@pytest.mark.parametrize("fast", [True, False])
def test_a_usb3_camera_on_a_usb2_connection_is_noticed(fast):
    asi, toup = FakeAsiSdk(), FakeToupSdk()
    asi.usb3_host = toup.usb3_host = fast
    assert ZwoCamera(0, asi=asi).info.usb_slow is not fast
    assert ToupCamera(toup.enum()[0], "altaircam", toup=toup).info.usb_slow is not fast
    old = FakeAsiSdk([FakeSensor(fake_info("ZWO ASI120MM", 1280, 960, 3.75))])  # a USB 2 camera: nothing is wrong
    old.usb3_host = fast
    assert not ZwoCamera(0, asi=old).info.usb_slow


def test_zwo_serial_and_units():
    cam = ZwoCamera(0, asi=FakeAsiSdk())
    cam.open()
    assert cam.info.serial.startswith("ABCDEF")
    assert cam.controls()["gain"].unit == GAIN_DB10
    cam.close()
    cam = ZwoCamera(0, asi=FakeAsiSdk(serials=False))
    cam.open()
    assert cam.info.serial == ""
    cam.close()
    cam = ZwoCamera(0, asi=FakeAsiSdk([FakeSensor(fake_info("ZWO ASI120MM", 1280, 960, 3.75))]))
    cam.open()
    assert cam.controls()["gain"].unit == ""  # the ASI120's gain (0-100) is not in 0.1 dB steps
    cam.close()


@pytest.mark.all_cameras
def test_contract_real_camera(request):
    kind = request.config.getoption("--camera")
    if not kind:
        pytest.skip("no --camera=<kind> given")
    res = registry.scan(Settings(), [kind])
    if not res.cameras:
        pytest.skip(f"no {kind} camera found: {res.problems.get(kind, '')}")
    check_camera(registry.open_camera(res.cameras[0], Settings()))


# --------------------------------------------------------------------------- ASCOM / Alpaca / INDI cameras
def test_contract_alpaca_camera():
    from planetary_imager.hardware.cameras.alpaca_camera import AlpacaCamera
    from planetary_imager.hardware.sim.camera_servers import FakeAlpacaCamera

    srv = FakeAlpacaCamera()
    try:
        cam = AlpacaCamera(srv.host, srv.port, 0, "Alpaca Sim Camera")
        check_camera(cam)
        assert cam.info.bit_depth == 12 and cam.info.bayer == "RGGB" and cam.info.bins == (1, 2)
    finally:
        srv.close()


def test_alpaca_camera_json_images_and_scan():
    from planetary_imager.hardware.cameras.alpaca_camera import AlpacaCamera
    from planetary_imager.hardware.sim.camera_servers import FakeAlpacaCamera

    srv = FakeAlpacaCamera(imagebytes=False)
    try:
        st = Settings()
        st.camera_params = {"alpaca": {"servers": [f"{srv.host}:{srv.port}"]}}
        b = registry.BACKENDS["alpaca"]
        refs = [r for r in b.driver().scan(b, st) if r.where == f"{srv.host}:{srv.port}"]
        assert refs and refs[0].model == "Alpaca Sim Camera"
        cam = b.driver().open_camera(b, refs[0], st)
        assert isinstance(cam, AlpacaCamera)
        cam.open()
        try:
            cam.set_roi(cam.centered_roi(64, 48), 16)
            cam.start()
            f = next(f for f in iter(lambda: cam.read_frame(3000), 0) if f is not None)
            assert f.data.shape == (48, 64) and f.data.any() and not (f.data & 0x0F).any()
            assert cam.get_control("temperature") == 215
        finally:
            cam.close()
    finally:
        srv.close()


def test_contract_indi_camera():
    from planetary_imager.hardware.cameras.indi_camera import IndiCamera
    from planetary_imager.hardware.sim.camera_servers import FakeIndiCamera

    srv = FakeIndiCamera()
    try:
        st = Settings()
        st.camera_params = {"indi": {"host": srv.host, "port": srv.port}}
        b = registry.BACKENDS["indi"]
        refs = b.driver().scan(b, st)
        assert [r.model for r in refs] == ["CCD Simulator"]
        cam = b.driver().open_camera(b, refs[0], st)
        assert isinstance(cam, IndiCamera)
        check_camera(cam)
        assert cam.info.bayer == "RGGB" and cam.info.bit_depth == 12 and cam.info.bins == (1, 2, 3, 4)
        assert srv.gain == cam.controls()["gain"].clamp(50)
    finally:
        srv.close()


def test_contract_ascom_camera():
    """Through the COM worker thread, with a stand-in for the driver's COM object (GainMin = GainMax: gains by
    name, an index)."""
    from planetary_imager.hardware.cameras.ascom_camera import AscomCamera
    from planetary_imager.hardware.sim.camera_servers import FakeAscomCameraObject

    obj = FakeAscomCameraObject()
    obj.GainMin = obj.GainMax = None
    cam = AscomCamera("ASCOM.Simulator.Camera", "Camera V2 simulator", create=lambda: obj)
    check_camera(cam)
    assert cam.controls()["gain"].max == 1 and "offset" not in cam.controls() and not obj.Connected


def test_library_status_says_where_each_library_comes_from(tmp_path):
    st = Settings()
    zwo, altair = registry.BACKENDS["zwo"], registry.BACKENDS["altaircam"]
    assert registry.library(registry.BACKENDS["sim"]) is None and registry.library(registry.BACKENDS["ascom"]) is None
    assert registry.library(altair).filename("win32") == "altaircam.dll"
    where, how = registry.library_status(altair, st)
    assert how in ("missing", "installed")
    lib = tmp_path / "altaircam.dll"
    lib.write_bytes(b"x")
    st.sdk_paths = {"altaircam": str(lib)}
    assert registry.library_status(altair, st) == (str(lib), "chosen")
    st.sdk_paths = {"altaircam": str(tmp_path / "gone.dll")}
    assert registry.library_status(altair, st)[1] == "missing"
    if registry.library(zwo).bundled() is not None:
        assert registry.library_status(zwo, Settings())[1] == "bundled"


def test_indi_scan_without_server_is_a_problem(monkeypatch):
    monkeypatch.setattr(registry, "backends", lambda: [registry.BACKENDS["indi"]])
    st = Settings()
    st.camera_params = {"indi": {"host": "127.0.0.1", "port": 1}}
    res = registry.scan(st, ["indi"], timeout=5)
    assert not res.cameras and "INDI" in res.problems.get("indi", "")


def test_fits_round_trip():
    from planetary_imager.hardware.cameras import fits

    a = (np.arange(48, dtype=np.uint16).reshape(6, 8) * 1000)
    b, cards = fits.read(fits.write(a, {"BAYERPAT": "RGGB"}))
    assert (a == b).all() and b.dtype == np.uint16 and cards["BAYERPAT"] == "RGGB"
    import zlib

    c, _ = fits.read(zlib.compress(fits.write(a)), ".fits.z")
    assert (a == c).all()
    with pytest.raises(ValueError):
        fits.read(b"SIMPLE  =                    T" + b" " * 3000)


def test_alpaca_imagebytes_parse():
    import struct

    from planetary_imager.hardware.cameras.alpaca_camera import parse_imagebytes

    img = np.arange(12, dtype=np.uint16).reshape(3, 4)  # 3 rows, 4 columns
    data = struct.pack("<11i", 1, 0, 0, 0, 44, 2, 8, 2, 4, 3, 0) + np.ascontiguousarray(img.T).tobytes()
    assert (parse_imagebytes(data) == img).all()


# --------------------------------------------------------------------------- the registry
def test_refs_and_keys():
    a = CameraRef("zwo", "0", "ASI462MC")
    b = CameraRef("zwo", "0", "ASI462MC", serial="12AB")
    assert a.key == "zwo:ASI462MC" and b.key == "zwo:12AB"
    assert b.matches("zwo:12AB") and b.matches("zwo:ASI462MC") and not b.matches("qhy:ASI462MC")
    # saved by the serial number, which this scan does not tell: found by the model; the very one goes first
    assert registry.remembered([a], "zwo:12AB") == [] and registry.remembered([a], "zwo:12AB", "ASI462MC") == [a]
    assert registry.remembered([a, b], "zwo:12AB", "ASI462MC") == [b]
    assert registry.remembered([a], "zwo:99", "ASI678MC") == registry.remembered([a], "qhy:99", "ASI462MC") == []
    assert registry.label(b) == "ZWO ASI462MC"
    assert registry.label(CameraRef("sim", "ASI178MC", "ASI178MC")) == "Simulator ASI178MC"


def test_legacy_settings_are_migrated():
    s = Settings()
    s.camera_choice, s.zwo_lib, s.guide_cal_camera = "ZWO #1 ASI678MC", "C:/x/ASICamera2.dll", "Simulator ASI120MC"
    registry.migrate(s)
    assert s.camera_choice == "zwo:ASI678MC" and s.guide_cal_camera == "sim:ASI120MC"
    assert s.sdk_paths == {"zwo": "C:/x/ASICamera2.dll"} and s.zwo_lib == ""
    s.camera_choice = ""
    registry.migrate(s)
    assert s.camera_choice == "sim:ASI178MC"


def test_older_camera_values_go_to_the_camera_they_are_from():
    """There was one set of gain, offset ... for all cameras: it belongs to the one used last."""
    s = Settings(camera_choice="zwo:ASI120MM", controls_backend="zwo", gain=80, offset=5, high_speed=True)
    registry.migrate(s)
    assert s.camera_settings == {"zwo:ASI120MM": {"gain": 80, "offset": 5, "high_speed": True}}
    assert (s.controls_backend, s.gain, s.high_speed) == ("", None, None)
    registry.migrate(s)  # (at every start)
    assert s.camera_settings["zwo:ASI120MM"]["gain"] == 80
    s = Settings(camera_choice="sim:ASI178MC", controls_backend="zwo", gain=300)  # tried on the simulator
    registry.migrate(s)
    assert s.camera_settings == {"sim:ASI178MC": {"gain": 300}}
    s = Settings(camera_choice="qhy:QHY5III462C", controls_backend="zwo", gain=300)  # chosen, not yet connected
    registry.migrate(s)
    assert s.camera_settings == {}


def test_settings_file_migrates(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"camera_choice": "Simulator ASI533MC", "zwo_lib": "/opt/libASICamera2.so"}))
    s = Settings.load(p)
    assert s.camera_choice == "sim:ASI533MC" and s.sdk_paths["zwo"] == "/opt/libASICamera2.so"


@pytest.mark.all_cameras
def test_scan_reports_missing_libraries_and_finds_simulators(tmp_path):
    s = Settings()
    s.sdk_paths = {"zwo": str(tmp_path / "nothing.dll")}
    res = registry.scan(s, ["sim", "zwo"])
    assert [c.model for c in res.cameras if c.backend == "sim"] == ["ASI178MC", "ASI120MC", "ASI533MC", "ASI462MM", "ASI174MM",
                                                                          "Custom"]
    # (the bundled ZWO library may load: then no problem, and no cameras unless one is plugged in)
    assert "zwo" not in res.problems or "zwo" in res.problems["zwo"]


def test_scan_survives_a_failing_and_a_hanging_backend(monkeypatch):
    import types

    bad = types.ModuleType("bad")
    bad.scan = lambda b, s: (_ for _ in ()).throw(RuntimeError("broken SDK\nmore"))
    slow = types.ModuleType("slow")
    slow.scan = lambda b, s: (time.sleep(5), [])[1]
    mods = {".bad": bad, ".slow": slow}
    fake = {k: registry.Backend(k, k, f".{k}", systems=("win32", "linux", "darwin")) for k in ("bad", "slow")}
    monkeypatch.setattr(registry.Backend, "driver", lambda self: mods[self.module])
    monkeypatch.setattr(registry, "backends", lambda: list(fake.values()))
    t0 = time.monotonic()
    res = registry.scan(Settings(), timeout=0.5)
    assert time.monotonic() - t0 < 2
    assert res.problems == {"bad": "broken SDK", "slow": "no answer in time"} and res.cameras == []


def test_open_unknown_kind():
    with pytest.raises(Exception, match="unknown kind"):
        registry.open_camera(CameraRef("nope", "0", "X"), Settings())


# --------------------------------------------------------------------------- gain units, auto exposure
@pytest.mark.parametrize("c", [ControlRange("gain", 0, 600, 0, unit=GAIN_DB10),
                               ControlRange("gain", 100, 5000, 100, unit=GAIN_PERCENT),
                               ControlRange("gain", 0, 100, 0),
                               ControlRange("gain", 0, 100, 0, curve_db=((0, 0.0), (60, 22.6), (100, 30.4)))])
def test_gain_db_round_trip(c):
    for v in (c.min, (c.min + c.max) / 2, c.max):
        assert c.from_db(c.to_db(v)) == pytest.approx(v)
    assert c.to_db(c.max) > c.to_db(c.min)


def test_the_gain_of_the_asi120mc_follows_what_was_measured():
    """Its last quarter gives 4 dB, not 9: Auto and the G key went much too far there. Other models keep the guess."""
    def gain(name):
        cam = ZwoCamera(0, asi=FakeAsiSdk([FakeSensor(fake_info(name, 1280, 960, 3.75))]))
        cam.open()
        try:
            return cam.controls()["gain"]
        finally:
            cam.close()

    g = gain("ZWO ASI120MC")
    assert g.to_db(25) - g.to_db(0) == pytest.approx(9.8, abs=0.3)
    assert g.to_db(100) - g.to_db(75) == pytest.approx(4.1, abs=0.3)
    assert gain("ZWO ASI120MM Mini").curve_db == () and gain("ZWO ASI462MC").unit == GAIN_DB10


def test_auto_exposure_steps_a_percent_gain_in_db():
    """Too dark at the longest exposure: the gain goes up by about the missing dB, on a linear (percent) scale."""
    g = ControlRange("gain", 100, 5000, 100, unit=GAIN_PERCENT)
    ae = AutoExposure(AutoExposureSettings(target=0.8, max_exposure_us=10_000, min_gain=100, max_gain=5000,
                                           gain_range=g, damping=1.0))
    data = np.full((100, 100), 10, np.uint8)
    data[40:60, 40:60] = 51  # the object at 20 % of full scale: 4x too dark
    exp, gain = ae.step(data, 8, 10_000, 100)
    assert exp == 10_000 and gain == pytest.approx(400, rel=0.1)


def test_auto_exposure_zwo_scale_unchanged():
    """Without a gain range the steps are ZWO's 0.1 dB, as before."""
    ae = AutoExposure(AutoExposureSettings(target=0.8, max_exposure_us=10_000, max_gain=450, damping=1.0))
    data = np.full((100, 100), 10, np.uint8)
    data[40:60, 40:60] = 51
    exp, gain = ae.step(data, 8, 10_000, 100)
    assert exp == 10_000 and gain == pytest.approx(100 + 120, abs=3)  # ×4 = +12 dB = +120 steps


def test_auto_exposure_with_a_fixed_exposure_sets_only_the_gain():
    """The exposure fixed (by the exposure advice): too dark or too bright, only the gain moves, also when the
    exposure is longer than Max exposure; at the end of the gain's range it says so."""
    s = AutoExposureSettings(target=0.8, max_exposure_us=10_000, max_gain=450, damping=1.0, fixed_exposure=True)
    data = np.full((100, 100), 10, np.uint8)
    data[40:60, 40:60] = 51  # 4x too dark
    ae = AutoExposure(s)
    exp, gain = ae.step(data, 8, 20_000, 100)  # (20 ms: longer than Max exposure, and it stays)
    assert exp == 20_000 and gain == pytest.approx(220, abs=3) and ae.limited is None
    assert ae.step(data, 8, 20_000, 450) is None and ae.limited == "top"  # the gain can go no higher
    data[40:60, 40:60] = 255  # clipped: darker by the gain only
    exp, gain = ae.step(data, 8, 20_000, 200)
    assert exp == 20_000 and gain < 200
    assert ae.step(data, 8, 20_000, 0) is None and ae.limited == "bottom"
    # not fixed: the same dark image lengthens the exposure first
    exp, gain = AutoExposure(AutoExposureSettings(target=0.8, max_exposure_us=10_000, max_gain=450,
                                                  damping=1.0)).step(np.where(data == 255, 51, data).astype(np.uint8),
                                                                     8, 2_000, 100)
    assert exp == 8_000 and gain == 100


@pytest.mark.parametrize("told", [64, 50])
def test_auto_exposure_ends_at_the_cameras_shortest_exposure(told):
    """Daylight: the camera's shortest exposure (64 µs here) at the lowest gain is still too bright. Auto ends
    there and says so, also when the camera goes no shorter than it says; it used to ask for 50 µs for ever."""
    ae = AutoExposure(AutoExposureSettings(min_exposure_us=told))
    bright = np.full((480, 640), 255, np.uint8)
    exp, gain = 5000, 100
    for _ in range(30):
        ch = ae.step(bright, 8, exp, gain)
        if ch is None:
            break
        exp, gain = max(64, ch[0]), ch[1]
    assert ae.converged and ae.limited == "bottom" and (exp, gain) == (64, 0)
    dark = np.full((480, 640), 40, np.uint8)  # a filter goes in: it goes on from there
    assert ae.step(dark, 8, exp, gain)[0] > 64


def test_auto_exposure_with_a_shortest_exposure_above_the_users_maximum():
    """A slow camera (10 ms at least, Max exposure 5 ms): the exposure stays at what the camera can do."""
    ae = AutoExposure(AutoExposureSettings(target=0.8, min_exposure_us=10_000, max_exposure_us=5_000,
                                           damping=1.0))
    data = np.full((100, 100), 10, np.uint8)
    data[40:60, 40:60] = 51
    exp, gain = ae.step(data, 8, 10_000, 100)
    assert exp == 10_000 and gain == pytest.approx(220, abs=3)


# --------------------------------------------------------------------------- frame queue
def test_frame_queue_keeps_newest_and_counts_drops():
    q = FrameQueue(depth=2)
    for i in range(5):
        q.put(SimpleNamespace(seq=i))
    assert q.dropped == 3 and q.get(0.1).seq == 3 and q.get(0.1).seq == 4 and q.get(0.05) is None
    q.fail(RuntimeError("unplugged"))
    with pytest.raises(RuntimeError, match="unplugged"):
        q.get(0.1)


# --------------------------------------------------------------------------- library loader
def test_platform_tags():
    assert native.platform_tag("win32", "AMD64") == "windows-x64"
    assert native.platform_tag("linux", "aarch64") == "linux-arm64"
    assert native.platform_tag("linux", "armv7l") == "linux-armv7"
    assert native.platform_tag("darwin", "arm64") == "macos-arm64"
    assert native.platform_tag("linux", "riscv64") is None


def test_library_search_order(tmp_path, monkeypatch):
    spec = native.LibSpec("testvendor", "Test.dll", "libTest.so", env="TEST_VENDOR_LIB")
    monkeypatch.setattr(native, "SDK_DIR", tmp_path)
    tag = native.platform_tag()
    (tmp_path / "testvendor" / tag).mkdir(parents=True)
    bundled = tmp_path / "testvendor" / tag / spec.filename()
    bundled.write_bytes(b"x")
    monkeypatch.setenv("TEST_VENDOR_LIB", "/env/lib")
    c = spec.candidates("/chosen/lib")
    assert c[:3] == ["/chosen/lib", "/env/lib", str(bundled)] and c[-1] == spec.filename()


def test_library_not_found_lists_the_places():
    spec = native.LibSpec("nobody", "NoSuchLib123.dll", "libNoSuchLib123.so")
    with pytest.raises(native.LibraryNotFound, match="nobody camera library"):
        native.load(spec)


def test_svbony_library_gets_libusb_first_on_linux(monkeypatch):
    """Its x64 build for Linux calls libusb without naming it as needed."""
    loaded = []
    monkeypatch.setattr(ctypes, "CDLL", lambda name, mode=None: loaded.append((name, mode)))
    svbony, zwo = (registry.library(registry.BACKENDS[k]) for k in ("svbony", "zwo"))
    monkeypatch.setattr(sys, "platform", "linux")
    native.load(svbony, "/here/libSVBCameraSDK.so")
    assert loaded == [("libusb-1.0.so.0", ctypes.RTLD_GLOBAL), ("/here/libSVBCameraSDK.so", None)]
    loaded.clear()
    native.load(zwo, "/here/libASICamera2.so")  # names what it needs
    assert loaded == [("/here/libASICamera2.so", None)]
    loaded.clear()
    monkeypatch.setattr(sys, "platform", "win32")
    native.load(svbony, "SVBCameraSDK.dll")
    assert loaded == [("SVBCameraSDK.dll", None)]


@pytest.mark.skipif(not sys.platform.startswith("linux") or shutil.which("cc") is None,
                    reason="only Linux loads libraries this way, and it takes a C compiler")
def test_library_that_does_not_name_what_it_needs(tmp_path):
    """The same with two small real libraries: one calls the other without naming it."""
    def make(name: str, code: str) -> str:
        (tmp_path / f"{name}.c").write_text(code)
        out = tmp_path / f"lib{name}.so"
        subprocess.run(["cc", "-shared", "-fPIC", "-o", str(out), str(tmp_path / f"{name}.c")], check=True)
        return str(out)

    usb = make("pi_usb", "int pi_usb_answer(void) { return 42; }\n")
    camera = make("pi_camera", "int pi_usb_answer(void);\nint pi_camera_answer(void) { return pi_usb_answer(); }\n")
    spec = native.LibSpec("nobody", "x.dll", "libpi_camera.so")
    with pytest.raises(native.LibraryNotFound, match="undefined symbol: pi_usb_answer"):
        native.load(spec, camera)
    lib, path = native.load(replace(spec, linux_needs=(usb,)), camera)
    assert path == camera and lib.pi_camera_answer() == 42


def test_libraries_that_do_not_load_are_told_with_the_reason(tmp_path, monkeypatch):
    """What stops a build: a library of the manifest that is missing, or there but refused by the system."""
    def cdll(name, mode=None):
        if "zwo" in str(name):  # as in a finished build: PyInstaller's error, with the system's as its cause
            raise OSError("Failed to load dynlib/dll. Most likely it was not found") from OSError("undefined symbol: usb")

    monkeypatch.setattr(ctypes, "CDLL", cdll)
    monkeypatch.setattr(native, "SDK_DIR", tmp_path)
    tag = native.platform_tag()
    here, elsewhere = {"platforms": {tag: {}}}, {"platforms": {"other-x64": {}}}
    monkeypatch.setattr(sdk_store, "load_manifest", lambda: {"sdks": {"zwo": here, "playerone": here, "qhy": here,
                                                                      "svbony": elsewhere}})
    for key in ("zwo", "playerone"):
        (tmp_path / key / tag).mkdir(parents=True)
        (tmp_path / key / tag / registry.library(registry.BACKENDS[key]).filename()).write_bytes(b"x")
    qhy = registry.library(registry.BACKENDS["qhy"]).filename()
    assert registry.try_libraries() == {"zwo": "undefined symbol: usb", "playerone": "",
                                        "qhy": f"{qhy} is not in the program"}


def test_every_library_of_the_manifest_has_a_driver():
    """(try_libraries looks its driver up by the maker's key.)"""
    for key in sdk_store.load_manifest()["sdks"]:
        assert registry.library(registry.BACKENDS[key]).vendor == key


# --------------------------------------------------------------------------- the SDK store
def _zip(files: dict[str, bytes]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    return b.getvalue()


def _manifest(data: bytes) -> dict:
    return {"repo": "someone/sdks", "sdks": {"acme": {"version": "1.0", "tag": "acme-1.0", "licence": "MIT",
            "platforms": {"linux-x64": {"asset": "acme-1.0-linux-x64.zip",
                                        "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}}}}}


def test_store_fetches_checks_and_unpacks(tmp_path, monkeypatch):
    data = _zip({"libAcme.so": b"elf", "LICENSE-ACME.txt": b"MIT"})
    monkeypatch.setattr(sdk_store, "SDK_DIR", tmp_path)
    monkeypatch.setattr(sdk_store, "load_manifest", lambda path=None: _manifest(data))
    [a] = sdk_store.assets(platform="linux-x64")
    assert a.url == "https://github.com/someone/sdks/releases/download/acme-1.0/acme-1.0-linux-x64.zip"
    monkeypatch.setattr(sdk_store.Asset, "folder", property(lambda self: tmp_path / self.vendor / self.platform))
    monkeypatch.setattr(sdk_store, "download", lambda a, timeout=0: data)
    assert sdk_store.missing("linux-x64") == [a]
    assert sdk_store.fetch("linux-x64", say=lambda *_: None) == [a]
    assert (tmp_path / "acme" / "linux-x64" / "libAcme.so").read_bytes() == b"elf"
    assert sdk_store.missing("linux-x64") == [] and sdk_store.fetch("linux-x64", say=lambda *_: None) == []


def test_store_refuses_a_wrong_hash(monkeypatch):
    data = _zip({"x": b"1"})
    a = sdk_store.Asset("acme", "1", "linux-x64", "a.zip", "0" * 64, len(data), "https://example.invalid/a.zip")

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *e):
            return False

    monkeypatch.setattr(sdk_store.urllib.request, "urlopen", lambda req, timeout=0: R(data))
    with pytest.raises(ValueError, match="SHA-256"):
        sdk_store.download(a)


def test_store_refuses_paths_outside_the_folder(tmp_path, monkeypatch):
    data = _zip({"../evil.txt": b"x"})
    a = sdk_store.Asset("acme", "1", "linux-x64", "a.zip", "", 0, "")
    monkeypatch.setattr(sdk_store.Asset, "folder", property(lambda self: tmp_path / "acme" / "linux-x64"))
    with pytest.raises(ValueError, match="bad path"):
        sdk_store.unpack(a, data)
    assert not (tmp_path / "acme" / "evil.txt").exists()


def test_manifest_is_valid():
    """The committed manifest names a release and a SHA-256 for every zip."""
    m = sdk_store.load_manifest()
    assert m["repo"] == "sorenmik/planetary_imager_sdks"
    for a in sdk_store.assets(m):
        assert len(a.sha256) == 64 and a.size > 0 and a.name.startswith(f"{a.vendor}-{a.version}-")
        assert native.platform_tag(*{"windows": ("win32",), "linux": ("linux",), "macos": ("darwin",)}
                                   [a.platform.split("-")[0]], {"x64": "x86_64", "arm64": "arm64",
                                                                "armv7": "armv7l"}[a.platform.split("-")[1]]) \
            == a.platform


# --------------------------------------------------------------------------- simulated sensor helper
def test_fake_sensor_renders_roi():
    s = FakeSensor(fake_info())
    from planetary_imager.hardware.camera import Roi

    s.roi = Roi(100, 50, 64, 32)
    assert s.render().shape == (32, 64)
