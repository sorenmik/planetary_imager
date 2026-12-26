"""The simulated sky's drawing: the quick way (one Bayer site at a time) shows the same picture as the full one."""
import math
from datetime import datetime, timezone

import numpy as np
import pytest

from planetary_imager.hardware.camera import Roi
from planetary_imager.hardware.sim import sky as sim_sky
from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.sky import SimSky


def _mean_frame(scene, roi_size, monkeypatch, by_site, bit_depth=8, n=8, collimation=0.0):
    monkeypatch.setattr(sim_sky, "SITE_MIN_SIGMA", 0.0 if by_site else math.inf)
    monkeypatch.setattr(sim_sky, "LOG_BLUR_SD", 0.0)
    monkeypatch.setattr(SimSky, "tilt_sigma", lambda self: 0.0)  # (no image motion: both draw the same moment)
    sky = SimSky(scene, seed=4, clock=lambda: 100.0)
    sky.set_time(datetime(2027, 2, 11, 12, 0, tzinfo=timezone.utc))
    sky.optics.seeing_fwhm = 2.0
    sky.optics.adc_dispersion = 1.5
    sky.optics.collimation_error = collimation
    info = SimCamera(sky, realtime=False).info
    assert info.bayer
    w, h = roi_size
    roi = Roi((info.max_width - w) // 2 & ~1, (info.max_height - h) // 2 & ~1, w, h, 1)
    frames = [sky.render(info, roi, 4000, 60, 10, 52, 95, bit_depth) for _ in range(n)]
    assert frames[0].dtype == (np.uint8 if bit_depth == 8 else np.uint16)
    return np.mean([f.astype(np.float32) for f in frames], 0), frames[-1].astype(np.float32)


def _blocks(frame):
    """Means of 16 px blocks of each Bayer site on its own."""
    sites = [frame[dy::2, dx::2] for dy in (0, 1) for dx in (0, 1)]
    h, w = (n // 8 * 8 for n in sites[0].shape)
    return np.stack([s[:h, :w].reshape(h // 8, 8, w // 8, 8).mean((1, 3)) for s in sites])


@pytest.mark.parametrize("scene, size, collimation", [
    ("jupiter", (640, 480), 0.0), ("jupiter", (1600, 400), 0.0), ("mars", (640, 480), 0.0), ("uranus", (640, 480), 0.0),
    ("jupiter", (640, 480), 0.05), ("mars", (640, 480), 0.3), ("jupiter", (1600, 400), 0.2)])
def test_drawing_by_bayer_site_shows_the_same_picture(scene, size, collimation, monkeypatch):
    whole, whole1 = _mean_frame(scene, size, monkeypatch, by_site=False, collimation=collimation)
    sites, sites1 = _mean_frame(scene, size, monkeypatch, by_site=True, collimation=collimation)
    assert _blocks(whole).max() > _blocks(whole).min() + 3  # the planet is there
    assert abs(_blocks(whole) - _blocks(sites)).max() < 0.8  # brightness levels of 255
    # one frame's noise in the empty corner
    assert sites1[:60, :60].std() == pytest.approx(whole1[:60, :60].std(), rel=0.1)
    assert sites1[:60, :60].mean() == pytest.approx(whole1[:60, :60].mean(), abs=0.1)


def test_drawing_by_bayer_site_in_16_bits(monkeypatch):
    whole, _ = _mean_frame("mars", (640, 480), monkeypatch, by_site=False, bit_depth=16)
    sites, _ = _mean_frame("mars", (640, 480), monkeypatch, by_site=True, bit_depth=16)
    assert abs(_blocks(whole) - _blocks(sites)).max() < 0.8 * 257


@pytest.mark.parametrize("sigma, collimation", [(1.0, 0.0), (3.0, 0.1), (9.0, 0.3)])
def test_mono_picture_is_blurred_once_and_the_same(sigma, collimation):
    """A mono sensor adds the three colours up. Blurring their sum gives the sum of the blurred ones."""
    sky = SimSky("mars", seed=4)
    sky.optics.collimation_error = collimation
    colours = [np.random.default_rng(i).random((120, 160), np.float32) for i in range(3)]
    once = sky._blurred(sky._mono(colours), sigma, 0.2)
    thrice = sky._mono([sky._blurred(c, sigma, 0.2) for c in colours])
    assert once.std() > 0.001 and abs(once - thrice).max() < 1e-5
    sky.optics.filter = "R"  # (the red filter lets 95 % of the red through, 4 % of the green and no blue)
    blue, green, red = sim_sky.QE_MONO
    assert np.allclose(sky._mono(colours), 0.04 * green * colours[1] + 0.95 * red * colours[2], atol=1e-5)


def test_the_drift_sliders_do_not_make_the_object_jump():
    """Moved after ten minutes, the object went to where that drift would have brought it since the start."""
    now = [1000.0]
    sky = SimSky("jupiter", clock=lambda: now[0])
    o = sky.optics
    o.pe_amplitude = 0.0
    o.drift_ra, o.drift_dec = 0.0, 0.0
    sky.set_scene("jupiter")
    now[0] += 600
    assert np.allclose(sky.pointing(), 0, atol=1e-6)
    o.drift_ra, o.drift_dec = 1.0, -0.5
    assert np.allclose(sky.pointing(), 0, atol=1e-6)
    now[0] += 10  # (the object goes east and south, so the telescope points west and north of it)
    assert np.allclose(sky.pointing(), (-10, 5), atol=0.01)
    o.drift_ra = 0.0
    assert np.allclose(sky.pointing(), (-10, 5), atol=0.01)
    now[0] += 10
    assert np.allclose(sky.pointing(), (-10, 10), atol=0.01)
    assert [type(v) for v in sky.target_radec()] == [float, float]  # (as every mount gives it)
    sky.set_scene("mars")  # another object: centred again
    assert np.allclose(sky.pointing(), 0, atol=1e-6)


def test_object_outside_the_frame_leaves_only_sky(monkeypatch):
    monkeypatch.setattr(sim_sky, "SITE_MIN_SIGMA", 0.0)
    sky = SimSky("mars", seed=4)
    info = SimCamera(sky, realtime=False).info
    f = sky.render(info, Roi(0, 0, 320, 240, 1), 4000, 250, 10, 52, 95, 8)
    assert f.shape == (240, 320) and f.max() < 60
