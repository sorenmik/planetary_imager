import math

import numpy as np

from planetary_imager.imaging.adc import AdcAssistant
from planetary_imager.imaging.autoexpose import AutoExposure, measure_level
from planetary_imager.imaging.collimation import LimbAnalyzer, analyze_donut, analyze_star
from planetary_imager.imaging.debayer import bin2_luma
from planetary_imager.imaging.metrics import sharpness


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
    assert abs(((m + 60) + 180) % 360 - 180) < 25


def test_limb_hint_direction(sky, cam):
    o = sky.optics
    o.collimation_error, o.collimation_angle_deg = 0.12, 150.0
    la = LimbAnalyzer()
    for _ in range(30):
        lum = bin2_luma(cam.read_frame().data)
        la.add(lum, sharpness(lum))
    h = la.result()
    assert h is not None
    assert abs(((h.angle_deg - 150) + 180) % 360 - 180) < 30
    assert h.confidence > 0.7
