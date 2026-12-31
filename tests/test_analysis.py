import math
from datetime import datetime

import numpy as np
import pytest

from planetary_imager.hardware.camera import Roi
from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.imaging.adc import AdcAssistant, dispersion_vector, outline_shift
from planetary_imager.imaging.autoexpose import AutoExposure, AutoExposureSettings, measure_level
from planetary_imager.imaging.collimation import LimbAnalyzer, analyze_donut, analyze_star
from planetary_imager.imaging.debayer import bin2_luma
from planetary_imager.imaging.metrics import GOOD_FOCUS_PCT, FocusAssistant, sharpness


def _mean_sharp(cam, n=6):
    return np.mean([sharpness(bin2_luma(cam.read_frame().data)) for _ in range(n)])


def test_focus_metric_peaks_at_best(cam):
    o = cam.sky.optics
    vals = {}
    for off in (-150, -60, 0, 60, 150):
        o.focus_pos = o.best_focus + off
        vals[off] = _mean_sharp(cam)
    assert max(vals, key=vals.get) == 0
    assert vals[0] > vals[150] * 1.5 and vals[0] > vals[-150] * 1.5


def _curve(fa, points, fps=15, t0=0.0):
    """Feed the focus meter a sharpness curve: (seconds, value) corners."""
    ts, vs = zip(*points)
    for t in np.arange(ts[0], ts[-1], 1 / fps):
        fa.add(t0 + t, float(np.interp(t, ts, vs)))


def test_the_best_focus_is_known_only_after_moving_through_it():
    """The reading is relative to the best so far: at the start that is 100 % wherever the focuser stands."""
    fa = FocusAssistant()
    _curve(fa, [(0, 1.0), (10, 1.05)])
    assert fa.percent_of_best > 95 and not fa.through_focus()
    _curve(fa, [(10, 1.05), (20, 5.0)])  # better and better: not known yet
    assert not fa.through_focus()
    _curve(fa, [(20, 5.0), (21, 3.0), (21.5, 5.0), (23, 5.0)])  # a gust
    assert not fa.through_focus()
    _curve(fa, [(23, 5.0), (30, 2.0)])
    assert fa.through_focus() and fa.percent_of_best < 60
    _curve(fa, [(30, 2.0), (36, 4.6), (40, 4.6)])  # and back
    assert fa.through_focus() and fa.percent_of_best > GOOD_FOCUS_PCT["laplacian"]
    _curve(fa, [(40, 5.0), (45, 9.0)])  # much better than that "best": it was not the focus
    assert not fa.through_focus()
    fa.reset_best()
    _curve(fa, [(45, 9.0), (55, 9.0)])
    assert not fa.through_focus()  # (what was before does not count)


def test_a_quick_turn_through_the_focus_counts():
    """The curve is a percentile over 1.5 s: after a quick turn out and back it had not fallen yet."""
    fa = FocusAssistant()
    _curve(fa, [(0, 0.3), (1, 0.3), (2, 5.0), (3, 0.3), (4, 0.3), (5, 5.0), (7, 5.0)])
    assert fa.through_focus() and fa.percent_of_best > 90


def test_starting_near_the_focus_counts():
    """The best was at the very start, so nothing had been "before" it, however often the focuser went through."""
    fa = FocusAssistant()
    _curve(fa, [(0, 5.0), (3, 5.0), (6, 1.0), (9, 1.0)])  # out on one side
    assert not fa.through_focus()
    _curve(fa, [(9, 1.0), (12, 4.8), (12.5, 4.8), (15, 1.0), (18, 1.0)])  # back through it, and out on the other side
    assert fa.through_focus()


def test_adc_vector(cam):
    o = cam.sky.optics
    o.adc_dispersion, o.adc_angle_deg = 2.0, 90.0
    a = AdcAssistant(alpha=0.3)
    for _ in range(15):
        r = a.update(cam.read_frame().data, cam.read_frame().bayer)
    scale = 206.265 * cam.info.pixel_um / o.focal_mm
    expected = 2.0 / scale
    assert abs(r.angle_deg - 90) < 15
    assert 0.5 * expected < r.magnitude < 1.5 * expected
    o.adc_dispersion = 0.0
    a.reset()
    for _ in range(15):
        r = a.update(cam.read_frame().data, "RGGB")
    assert r.magnitude < 0.25 * expected


@pytest.mark.parametrize("planet, when, was", [("mars", "2026-12-20", 0.31), ("mars", "2027-02-19", 0.22),
                                              ("venus", "2026-12-20", 0.21), ("jupiter", "2026-12-20", 0.04)])
def test_adc_vector_is_not_pulled_by_a_polar_cap_or_a_phase(planet, when, was):
    """With a perfect ADC the reading must be 0. The centroids gave `was` arcsec: Mars' polar cap is brighter in blue,
    and the terminator is not at the same place in blue and in red."""
    sky = SimSky(planet, seed=3)
    sky.set_time(datetime.fromisoformat(when + "T21:00+00:00"))
    o = sky.optics
    o.focus_pos, o.seeing_fwhm = o.best_focus, 1.5
    c = SimCamera(sky, realtime=False)
    c.open()
    c.set_control("exposure", {"mars": 6000, "venus": 1800, "jupiter": 3200}[planet])
    c.set_control("gain", 200)
    c.start()
    c.set_roi(Roi(1548 - 320, 1040 - 240, 640, 480))
    scale = c.pixel_scale(o.focal_mm)

    def reading():
        v = [dispersion_vector(f.data, f.bayer)[:2] for f in (c.read_frame() for _ in range(8))]
        return np.mean(v, axis=0) * scale

    try:
        o.adc_dispersion = 0.0
        assert math.hypot(*reading()) < (0.03 if planet == "jupiter" else 0.17)
        o.adc_dispersion, o.adc_angle_deg = 1.0, 30.0
        assert math.dist(reading(), (math.cos(math.radians(30)), 0.5)) < (0.05 if planet == "jupiter" else 0.17)
    finally:
        c.close()


def test_adc_vector_of_a_star_and_of_nothing(cam):
    """Too small for an outline: its centroid, as before."""
    img = np.zeros((200, 200, 3), np.float32)
    yy, xx = np.mgrid[:200, :200]
    for ch, x in ((0, 101.5), (1, 100.75), (2, 100.0)):
        img[..., ch] = 200 * np.exp(-((xx - x) ** 2 + (yy - 90) ** 2) / (2 * 2.0 ** 2))
    dx, dy, _ = dispersion_vector(img.astype(np.uint8), None)
    assert dx == pytest.approx(1.5, abs=0.1) and dy == pytest.approx(0, abs=0.1)
    assert outline_shift(np.zeros((40, 40, 3), np.uint8), (0.0, 0.0)) is None


def test_autoexposure_converges(cam):
    ae = AutoExposure()
    cam.set_control("exposure", 1000)
    cam.set_control("gain", 50)
    for _ in range(25):
        f = cam.read_frame()
        ch = ae.step(f.data, f.bit_depth, cam.get_control("exposure"), cam.get_control("gain"))
        if ch is None and ae.converged:
            break
        if ch:
            cam.set_control("exposure", ch[0])
            cam.set_control("gain", ch[1])
    lv = measure_level(cam.read_frame().data, 8)
    assert ae.converged
    assert 0.6 < lv.level < 0.9
    assert cam.get_control("exposure") <= ae.s.max_exposure_us


@pytest.mark.parametrize("scene", ["uranus", "star"])
def test_autoexposure_of_a_small_object_on_the_whole_sensor(sky, cam, scene):
    """A few hundred of six million pixels: they were missed, and Auto went to the highest gain (burnt out)."""
    from planetary_imager.imaging.autoexpose import count_clipped

    sky.set_scene(scene)
    sky.optics.focus_pos = sky.optics.best_focus
    cam.set_roi(cam.centered_roi(cam.info.max_width, cam.info.max_height))
    cam.set_control("exposure", 1000)
    cam.set_control("gain", 0)
    ae = AutoExposure()
    for _ in range(30):
        f = cam.read_frame()
        ch = ae.step(f.data, f.bit_depth, f.exposure_us, f.gain)
        if ch is None:
            break
        cam.set_control("exposure", ch[0])
        cam.set_control("gain", ch[1])
    assert ae.converged and ae.limited is None and cam.get_control("gain") < 350
    assert count_clipped(f.data, f.bit_depth) < 5


@pytest.mark.parametrize("dtype,full,bits", [(np.uint8, 255, 8), (np.uint16, 65535, 16)])
def test_level_is_the_objects(dtype, full, bits):
    """The level of what is on the dark sky: whatever its size, and not of the sky or of lone hot pixels."""
    rng = np.random.default_rng(1)
    sky = np.clip(rng.normal(0.02, 0.008, (1500, 2000)) * full, 0, full)
    sky.ravel()[rng.integers(0, sky.size, 200)] = full  # hot pixels
    yy, xx = np.mgrid[:1500, :2000]
    dist = np.hypot(yy - 700, xx - 900)
    assert measure_level(sky.astype(dtype), bits).level < 0.1  # nothing there: too dark
    for radius in (2, 5, 40, 300):
        lv = measure_level(np.where(dist < radius, 0.6 * full, sky).astype(dtype), bits)
        assert abs(lv.level - 0.6) < 0.02 and lv.clipped < 0.002, radius
    burnt = np.where(dist < 5, full, sky).astype(dtype)
    assert measure_level(burnt, bits).clipped > 0.9
    colour = np.repeat(np.where(dist < 5, 0.6 * full, sky).astype(dtype)[:, :, None], 3, axis=2)
    assert abs(measure_level(colour, bits).level - 0.6) < 0.02
    # the Moon fills the frame: its own level, not that of a few bright grains
    moon = np.clip(rng.normal(0.5, 0.02, (1500, 2000)) * full, 0, full)
    moon[100:104, 100:104] = full
    lv = measure_level(moon.astype(dtype), bits)
    assert 0.5 < lv.level < 0.6 and lv.clipped < 0.002


def test_an_empty_picture_does_not_raise_the_gain(sky, cam):
    """Continuous went to the highest gain when the planet was gone."""
    cam.set_control("exposure", 5000)
    cam.set_control("gain", 100)
    ae = AutoExposure(AutoExposureSettings())

    def run(steps, hold=True):
        for _ in range(steps):
            f = cam.read_frame(1000)
            ch = ae.step(f.data, f.bit_depth, f.exposure_us, f.gain, hold=hold)
            if ch:
                cam.set_control("exposure", ch[0])
                cam.set_control("gain", ch[1])
        return cam.get_control("exposure"), cam.get_control("gain")

    clear = run(12)
    assert ae.converged and not ae.gone and ae.last.found
    sky.optics.clouds_pct = 100.0
    assert run(6) == clear and ae.gone and not ae.converged
    sky.optics.clouds_pct = 60.0  # back, behind thin clouds: it follows again
    assert run(12) != clear and ae.converged and not ae.gone
    # asked for once, it does search: the object may only be too dark
    sky.optics.clouds_pct = 100.0
    assert run(20, hold=False)[1] == 450 and ae.limited == "top" and not ae.last.found


@pytest.mark.parametrize("gain", [0, 300, 510])
@pytest.mark.parametrize("scene, clouds", [("jupiter", 0), ("neptune", 0), ("star", 0), ("jupiter", 100), ("moon", 100)])
def test_whether_there_is_anything_in_the_picture(sky, cam, scene, clouds, gain):
    sky.set_scene(scene)
    sky.optics.clouds_pct = clouds
    cam.set_control("exposure", 30000)
    cam.set_control("gain", gain)
    f = cam.read_frame(3000)
    assert measure_level(f.data, f.bit_depth).found == (clouds == 0)


def test_donut_recovers_collimation(sky, cam):
    sky.set_scene("star")
    o = sky.optics
    o.focus_pos = o.best_focus + 500
    o.collimation_error, o.collimation_angle_deg = 0.12, 40.0
    cam.set_control("exposure", 30000)
    cam.set_control("gain", 150)
    res = [analyze_donut(bin2_luma(cam.read_frame().data)) for _ in range(5)]
    res = [r for r in res if r]
    assert res
    frac = np.median([r.offset_frac for r in res])
    ang = np.median([r.angle_deg for r in res])
    assert abs(frac - 0.12) < 0.04
    assert abs(((ang - 40) + 180) % 360 - 180) < 15
    o.collimation_error = 0.0
    r = analyze_donut(bin2_luma(cam.read_frame().data))
    assert r.offset_frac < 0.03


def test_star_symmetry_direction(sky, cam):
    sky.set_scene("star")
    o = sky.optics
    o.seeing_fwhm = 0.8
    o.collimation_error, o.collimation_angle_deg = 0.15, -60.0
    cam.set_control("exposure", 5000)
    cam.set_control("gain", 100)
    angs = [analyze_star(bin2_luma(cam.read_frame().data)).angle_deg for _ in range(8)]
    m = math.degrees(np.angle(np.mean(np.exp(1j * np.radians(angs)))))
    assert abs(((m - 120) + 180) % 360 - 180) < 25  # the flare points away from the error


def test_limb_hint_direction(sky, cam):
    o = sky.optics
    o.collimation_error, o.collimation_angle_deg = 0.12, 150.0
    la = LimbAnalyzer()
    for _ in range(30):
        lum = bin2_luma(cam.read_frame().data)
        la.add(lum, sharpness(lum))
    h = la.result()
    assert h is not None
    assert abs(((h.angle_deg + 30) + 180) % 360 - 180) < 30  # the flare points away from the error
    assert h.confidence > 0.7
