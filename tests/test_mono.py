"""Mono cameras: the simulated mono sensor and filters, every driver with a mono sensor, the sensor override, and
what the app does with mono frames (recording, preview, the analysis that finds and follows the object)."""
from __future__ import annotations

import math
import time

import cv2
import numpy as np
import pytest

from camera_contract import check_camera
from planetary_imager.hardware.camera import CameraError, Frame, Roi, shift_bayer
from planetary_imager.hardware.sim.camera import CUSTOM, MODELS, SimCamera, custom_model
from planetary_imager.hardware.sim.fake_sdks import FakeAsiSdk, FakePoaSdk, FakeSensor, fake_info
from planetary_imager.hardware.sim.sky import FILTERS, SimSky


def _open(sky, model="ASI462MM", **kw) -> SimCamera:
    cam = SimCamera(sky, model, realtime=False, **kw)
    cam.open()
    # (a mono sensor gets about three times the light: a shorter exposure keeps the planet below clipping)
    cam.set_control("exposure", 4000 if cam.info.is_color else 1200)
    cam.set_control("gain", 150)
    cam.start()
    return cam


def _sites(d: np.ndarray, box: tuple[int, int, int, int]) -> list[float]:
    """Mean of each of the four 2x2 sites inside box (x, y, w, h)."""
    x, y, w, h = box
    sub = d[y:y + h, x:x + w].astype(np.float64)
    return [float(sub[dy::2, dx::2].mean()) for dy in (0, 1) for dx in (0, 1)]


def _disk_box(cam, f) -> tuple[int, int, int, int]:
    cx, cy = cam.sky.object_sensor_pos(cam.info)
    x, y = int(cx - f.roi.x) // 2 * 2, int(cy - f.roi.y) // 2 * 2
    return x - 20, y - 20, 40, 40


# --------------------------------------------------------------------------- the simulator
@pytest.mark.parametrize("model", ["ASI462MM", "ASI174MM"])
def test_contract_simulated_mono(sky, model):
    cam = SimCamera(sky, model, realtime=False)
    assert not cam.info.is_color and cam.info.bayer is None
    assert "wb_r" not in cam.controls() and "wb_b" not in cam.controls()
    check_camera(cam)


def test_custom_mono_model():
    info = custom_model(1000, 801, 3.0, mono=True)
    assert (info.max_width, info.max_height, info.is_color, info.bayer) == (1000, 800, False, None)
    assert "mono" in info.name
    assert custom_model(1000, 800, 3.0).bayer == "RGGB"


def test_mono_frames_have_no_bayer_pattern(sky):
    """On the planet's disk a colour sensor's four 2x2 sites differ (the planet is not grey); a mono sensor's do
    not, and it collects more light than the colour sensor's green pixels."""
    mono, colour = _open(sky), _open(sky, "ASI178MC")
    try:
        fm, fc = mono.read_frame(), colour.read_frame()
        assert fm.bayer is None and fm.data.ndim == 2
        sm, sc = _sites(fm.data, _disk_box(mono, fm)), _sites(fc.data, _disk_box(colour, fc))
        assert (max(sm) - min(sm)) / max(sm) < 0.05
        assert (max(sc) - min(sc)) / max(sc) > 0.15
    finally:
        mono.close()
        colour.close()


def test_filters_pass_their_colour_and_change_the_brightness(sky):
    """Through R only the colour sensor's red pixels get light; on a mono sensor every filter is fainter than
    none, and the methane band by far the faintest."""
    colour = _open(sky, "ASI178MC")
    try:
        sky.optics.filter = "R"
        f = colour.read_frame()
        s = dict(zip(f.bayer, _sites(f.data, _disk_box(colour, f))))  # (RGGB: the two Gs give one entry)
        dark = f.data[:20, :20].mean()  # the sky background: the offset
        assert s["R"] - dark > 10 * max(1.0, s["B"] - dark)
    finally:
        colour.close()
    mono = _open(sky)
    try:
        level = {}
        for key in FILTERS:
            sky.optics.filter = key
            f = mono.read_frame()
            x, y, w, h = _disk_box(mono, f)
            level[key] = f.data[y:y + h, x:x + w].mean() - f.data[:20, :20].mean()
        assert level["None"] == max(level.values())
        assert level["CH4"] < 0.1 * level["None"] and level["CH4"] == min(level.values())
        assert level["IR"] < level["R"] < level["None"]
    finally:
        mono.close()
        sky.optics.filter = "None"


def test_unknown_filter_is_none(sky):
    sky.optics.filter = "nonsense"
    assert sky.optics.filt is FILTERS["None"]


# --------------------------------------------------------------------------- every driver with a mono sensor
def test_contract_zwo_fake_mono():
    sdk = FakeAsiSdk([FakeSensor(fake_info("ZWO ASI462MM", color=False))])
    from planetary_imager.hardware.cameras.zwo.driver import ZwoCamera

    cam = ZwoCamera(0, asi=sdk)
    check_camera(cam)
    assert cam.info.bayer is None and "wb_r" not in cam.controls()


def test_contract_playerone_fake_mono():
    from planetary_imager.hardware.cameras.playerone.driver import PlayerOneCamera

    cam = PlayerOneCamera(0, poa=FakePoaSdk([FakeSensor(fake_info("Neptune-M", color=False))]))
    check_camera(cam)
    assert cam.info.bayer is None


def test_contract_alpaca_camera_mono():
    from planetary_imager.hardware.cameras.alpaca_camera import AlpacaCamera
    from planetary_imager.hardware.sim.camera_servers import FakeAlpacaCamera

    srv = FakeAlpacaCamera(FakeSensor(fake_info("Alpaca Mono", 1280, 960, 3.75, color=False)))
    try:
        cam = AlpacaCamera(srv.host, srv.port, 0, "Alpaca Mono")
        check_camera(cam)
        assert cam.info.bayer is None and not cam.info.is_color
    finally:
        srv.close()


def test_contract_indi_camera_mono():
    """An INDI camera with an empty CFA_TYPE is mono."""
    from planetary_imager.hardware.cameras.indi_camera import IndiCamera
    from planetary_imager.hardware.sim.camera_servers import FakeIndiCamera

    srv = FakeIndiCamera(FakeSensor(fake_info("CCD Simulator", 1280, 960, 5.2, color=False)))
    try:
        cam = IndiCamera("CCD Simulator", srv.host, srv.port)
        check_camera(cam)
        assert cam.info.bayer is None
    finally:
        srv.close()


# --------------------------------------------------------------------------- the sensor override
def test_override_reads_a_colour_sensor_as_mono_and_back(sky):
    cam = _open(sky, "ASI178MC")
    try:
        cam.override_sensor("mono")
        assert cam.info.bayer is None and not cam.info.is_color and cam.reported_bayer == "RGGB"
        assert cam.read_frame().bayer is None
        # the simulated sensor itself stays a colour one: the frames still carry its mosaic
        f = cam.read_frame()
        s = _sites(f.data, _disk_box(cam, f))
        assert (max(s) - min(s)) / max(s) > 0.15
        cam.override_sensor("")
        assert cam.info.bayer == "RGGB" and cam.read_frame().bayer == "RGGB"
    finally:
        cam.close()


def test_override_gives_a_mono_reported_camera_a_bayer_pattern(sky):
    """E.g. an INDI driver without CCD_CFA: the frames get the chosen pattern, shifted with the ROI's start."""
    cam = _open(sky)
    try:
        cam.override_sensor("GBRG")
        assert cam.info.is_color and cam.info.bayer == "GBRG" and cam.reported_bayer is None
        r = cam.set_roi(Roi(101, 51, 320, 240), 8)
        assert cam.read_frame().bayer == shift_bayer("GBRG", r.x, r.y)
        with pytest.raises(CameraError):
            cam.override_sensor("XYZW")
    finally:
        cam.close()


def test_override_on_a_driver_that_learns_the_sensor_when_opened():
    """QHY (and SVBONY, ToupTek) set their CameraInfo in open(): the override is applied after it."""
    from planetary_imager.hardware.cameras.qhy.driver import QhyCamera
    from planetary_imager.hardware.sim.fake_sdks import FakeQhySdk

    sdk = FakeQhySdk([FakeSensor(fake_info("QHY5III462C", 1920, 1080, 2.9, bayer="GRBG"))])
    cam_id = sdk.scan()[0][0]
    cam = QhyCamera(cam_id, qhy=sdk)
    cam.open()
    try:
        assert cam.info.bayer == "GRBG"
        cam.override_sensor("mono")
        cam.start()
        f = next(f for f in iter(lambda: cam.read_frame(3000), 0) if f is not None)
        assert f.bayer is None and cam.reported_bayer == "GRBG"
    finally:
        cam.close()


# --------------------------------------------------------------------------- recording
def test_record_mono_ignores_debayer(sky, tmp_path):
    from planetary_imager.capture.engine import CaptureEngine, RecordSpec
    from planetary_imager.imaging.ser import SerReader

    cam = _open(sky)
    eng = CaptureEngine(cam)
    eng.start()
    try:
        eng.start_recording(RecordSpec(out_dir=str(tmp_path), target="Jupiter", max_frames=10, debayer=True))
        t0 = time.time()
        while eng.recording and time.time() - t0 < 20:
            time.sleep(0.05)
        res = eng.last_result
    finally:
        eng.stop()
        cam.close()
    assert res.frames == 10
    with SerReader(res.path) as r:
        assert r.color == "MONO" and r.frame(0).shape == (480, 640)
    txt = res.path.with_suffix(".txt").read_text(encoding="utf-8")
    assert "Sensor=mono" in txt and "Bayer=-" in txt and "Debayered=False" in txt


# --------------------------------------------------------------------------- the preview
@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
def test_mono_preview_matches_the_grey_image(dtype):
    """The preview shrinks a mono frame before making it BGR: the same picture as converting first."""
    from planetary_imager.gui.live_view import preview_bgr

    rng = np.random.default_rng(2)
    hi = 255 if dtype == np.uint8 else 65535
    for shape in ((480, 640), (241, 321)):
        d = rng.integers(0, hi + 1, shape, dtype=dtype)
        fr = Frame(d, Roi(0, 0, shape[1], shape[0], 1), None, 0.0, 0)
        g = (d >> 8).astype(np.uint8) if dtype == np.uint16 else d
        for max_side, stretch, gamma in ((800, False, 1.0), (300, False, 1.0), (200, True, 0.6)):
            img, scale = preview_bgr(fr, max_side, stretch, gamma)
            assert img.shape[2] == 3 and img.flags.c_contiguous
            assert np.array_equal(img[..., 0], img[..., 2]) and np.array_equal(img[..., 0], img[..., 1])
            ref = g
            if max(shape) > max_side:
                f = max_side / max(shape)
                ref = cv2.resize(g, (int(shape[1] * f), int(shape[0] * f)), interpolation=cv2.INTER_AREA)
            assert scale == pytest.approx(ref.shape[1] / shape[1], rel=0.01)
            if not stretch and gamma == 1.0:
                assert np.array_equal(img[..., 0], ref)


def test_mono_preview_stripes_clipped_pixels():
    from planetary_imager.gui.live_view import ZEBRA_BGR, preview_bgr

    d = np.full((400, 600), 100, np.uint8)
    d[100:200, 100:300] = 255
    info = {}
    img, _ = preview_bgr(Frame(d, Roi(0, 0, 600, 400, 1), None, 0.0, 0), 600, mark_clipped=True, info=info)
    assert info["clipped"]
    striped = np.all(img[100:200, 100:300] == np.array(ZEBRA_BGR, np.uint8), axis=2)
    assert 0.3 < striped.mean() < 0.7 and not np.all(img[:50, :50] == np.array(ZEBRA_BGR, np.uint8), axis=2).any()


# --------------------------------------------------------------------------- finding, following, exposing
def test_find_disk_autoexposure_and_focus_on_mono(sky):
    from planetary_imager.imaging.autoexpose import AutoExposure, measure_level
    from planetary_imager.imaging.debayer import bin2_luma
    from planetary_imager.imaging.metrics import sharpness
    from planetary_imager.imaging.tracking import find_disk

    cam = _open(sky)
    try:
        f = cam.read_frame()
        d = find_disk(bin2_luma(f.data))
        exp = sky.object_sensor_pos(cam.info)
        assert d is not None
        assert abs(cam.roi.x + 2 * d.cx + 0.5 - exp[0]) < 10 and abs(cam.roi.y + 2 * d.cy + 0.5 - exp[1]) < 10

        ae = AutoExposure()
        cam.set_control("exposure", 500)
        cam.set_control("gain", 50)
        for _ in range(25):
            f = cam.read_frame()
            ch = ae.step(f.data, f.bit_depth, cam.get_control("exposure"), cam.get_control("gain"))
            if ch is None and ae.converged:
                break
            if ch:
                cam.set_control("exposure", ch[0])
                cam.set_control("gain", ch[1])
        assert ae.converged and 0.6 < measure_level(cam.read_frame().data, 8).level < 0.9

        o = sky.optics
        vals = {}
        for off in (-150, 0, 150):
            o.focus_pos = o.best_focus + off
            vals[off] = np.mean([sharpness(bin2_luma(cam.read_frame().data)) for _ in range(5)])
        assert max(vals, key=vals.get) == 0
    finally:
        cam.close()


def test_stabilizer_on_mono(sky):
    from planetary_imager.capture.engine import CaptureEngine
    from planetary_imager.capture.stabilizer import Stabilizer, StabilizerSettings

    cam = _open(sky)
    sky.manual_offset = np.array([6.0, 4.0])
    st = Stabilizer(StabilizerSettings(crop_enabled=True, margin=64, roi_keeper=True, min_move_interval_s=0))
    eng = CaptureEngine(cam, st)
    eng.start()
    try:
        eng.add_tap().frames(3)  # (the simulator's first frames are slow on a slow computer)
        time.sleep(1.0)
        f = eng.latest()
    finally:
        eng.stop()
        cam.close()
    assert f.data.shape == (480 - 128, 640 - 128) and f.bayer is None
    ox, oy = f.meta["object"]
    assert abs(ox - (f.roi.x + f.roi.w / 2)) < 12 and abs(oy - (f.roi.y + f.roi.h / 2)) < 12


def test_image_scale_measured_on_mono():
    """The limb fit on a mono frame (full resolution, no demosaicing) finds the real Barlow factor."""
    from planetary_imager.imaging import scale as S

    sky = SimSky("jupiter", seed=4)
    o = sky.optics
    o.focal_mm, o.barlow_error_pct = 2500.0, 12.0
    o.focus_pos, o.drift_ra, o.drift_dec = o.best_focus, 0.0, 0.0
    cam = SimCamera(sky, "ASI462MM", realtime=False)
    cam.open()
    cam.set_control("gain", 100)
    cam.set_control("exposure", 1200)
    cam.set_roi(cam.full_roi(1))
    cam.start()
    try:
        r = S.measure(lambda: cam.read_frame(5000), sky.body_view(), cam.pixel_scale(2500.0), seconds=60)
    finally:
        cam.close()
    assert r.factor == pytest.approx(1.12, rel=0.006)


def test_moon_solver_on_mono_through_ir():
    """The simulator's Moon through an IR filter on a mono camera: the solver finds the true place."""
    from datetime import datetime, timezone

    from planetary_imager.lunar import maps
    from planetary_imager.lunar.solver import solve

    if not maps.available():
        pytest.skip("the Moon maps are not downloaded")
    sky = SimSky("moon", seed=4)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    sky.MOON_RATE = 0.0  # it stands still while it is solved
    sky.optics.focal_mm = 1200.0
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.optics.focus_pos = sky.optics.best_focus
    sky.optics.filter = "IR"
    sky.manual_offset = np.array([350.0, -250.0])
    cam = SimCamera(sky, CUSTOM, realtime=False, info=custom_model(1936, 1096, 2.9, mono=True))
    cam.open()
    cam.set_control("exposure", 2500)
    cam.set_control("gain", 70)
    cam.set_roi(cam.full_roi(2))
    cam.start()
    try:
        f = cam.read_frame(10000)
    finally:
        cam.close()
    m = sky.sensor_to_sky_matrix(cam.info) * 2
    sol = solve(f.data.astype(np.float32), sky.moon_view(), maps.get(), m)
    assert sol.ok, sol.message
    truth = sky.object_sensor_pos(cam.info) / 2
    assert math.hypot(sol.frame.centre[0] - truth[0], sol.frame.centre[1] - truth[1]) < 8


def test_mono_models_are_listed():
    assert {"ASI462MM", "ASI174MM"} <= set(MODELS) and all(not MODELS[k].is_color for k in ("ASI462MM", "ASI174MM"))
