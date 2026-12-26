"""Exposure advice from a burst, and the noise-free detail measure behind it."""
import math

import cv2
import numpy as np
import pytest

from planetary_imager.imaging import detail, exposure_advice as ea


def scene(n: int = 256, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return cv2.GaussianBlur(rng.normal(0, 1, (n, n)).astype(np.float32), (0, 0), 1.6)


def burst(tau_s: float, n_frames: int = 400, dt: float = 0.001, sigma_px: float = 3.0, photons: float = 50.0,
          read: float = 2.0, seed: int = 5, bayer: str | None = None):
    """Frames of a textured scene moved by the seeing (an Ornstein-Uhlenbeck random walk with correlation
    time tau), at 1 ms each, with photon and read noise. Returns (frames, times)."""
    rng = np.random.default_rng(seed)
    base = scene()
    base = (base - base.min()) / (base.max() - base.min()) * photons + 0.2 * photons
    a = math.exp(-dt / tau_s)
    xy = np.zeros(2)
    frames, times = [], []
    for i in range(n_frames):
        xy = a * xy + math.sqrt(1 - a * a) * sigma_px * rng.standard_normal(2)
        m = np.float32([[1, 0, xy[0]], [0, 1, xy[1]]])
        img = cv2.warpAffine(base, m, base.shape[::-1], flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        img = rng.poisson(np.clip(img, 0, None)).astype(np.float32) + rng.normal(0, read, img.shape)
        frames.append(img.astype(np.float32))
        times.append(i * dt)
    return frames, times


def test_detail_is_free_of_noise_bias():
    base = scene(512) * 400 + 1000
    rng = np.random.default_rng(1)
    for bayer in (None, "RGGB", "GBRG"):
        clean = detail.measure(base, bayer, (0.05, 0.3)).signal
        noisy = [detail.measure(base + rng.normal(0, 40, base.shape), bayer, (0.05, 0.3)) for _ in range(20)]
        assert abs(np.mean([d.signal for d in noisy]) / clean - 1) < 0.01
        assert np.mean([d.noise for d in noisy]) > 1000 * detail.measure(base, bayer, (0.05, 0.3)).noise


def test_pairs_and_band():
    assert detail.pairs("RGGB") == (((0, 1), (1, 0)), ((0, 0), (1, 1)))
    assert detail.pairs("GRBG") == (((0, 0), (1, 1)), ((0, 1), (1, 0)))
    assert detail.pairs(None) == (((0, 0), (1, 1)), ((0, 1), (1, 0)))
    lo, hi = detail.band_for(254, 5000, 2.9)  # f/20 with 2.9 um pixels: well sampled
    assert 0 < lo < hi <= detail.MAX_BAND_HI
    assert detail.band_for(0, 5000, 2.9) == detail.DEFAULT_BAND


def test_box_follows_the_planet():
    data = np.zeros((480, 640), np.uint8)
    x, y, w, h = detail.planet_box(data, (300.0, 200.0), 40.0)
    assert x % 2 == 0 and y % 2 == 0 and w % 2 == 0 and h % 2 == 0
    assert x < 300 - 40 and x + w > 300 + 40 and y < 200 - 40 and y + h > 200 + 40
    assert detail.planet_box(data, None, None) == (80, 0, 480, 480)


def test_the_spectrum_is_numpys_and_the_boxes_are_fast():
    """OpenCV's transform is quicker, and gives the same. A box of 113 pixels took 9 times as long as one of 120."""
    import cv2

    rng = np.random.default_rng(2)
    a = rng.normal(40, 8, (60, 81)).astype(np.float32)
    win, m, *_ = detail._grids(60, 81, 0.1, 0.3, 0.5, 0.5)
    want = np.fft.rfft2((a - a.mean()) * win)[m]
    assert np.allclose(detail._band(a, win, m), want, atol=2e-5 * np.abs(want).max())
    data = np.zeros((700, 900), np.uint8)
    for radius in (30.0, 84.0, 131.0, 300.0, None):
        centre = None if radius is None else (450.0, 350.0)
        for box in (detail.planet_box, detail.disk_box):
            _, _, w, h = box(data, centre, radius)
            assert cv2.getOptimalDFTSize(w // 2) == w // 2 and cv2.getOptimalDFTSize(h // 2) == h // 2


def test_sums_measured_by_the_workers():
    frames, _ = burst(tau_s=0.05)
    starts, got = ea._measure_sums(frames[:20], 6, None, (0.05, 0.3))
    assert starts == [0, 3, 6, 9, 12]
    for i, d in zip(starts, got):
        want = detail.measure(np.sum(np.asarray(frames[i:i + 6], np.float32), axis=0), None, (0.05, 0.3))
        assert d.signal == pytest.approx(want.signal, rel=1e-4) and d.rank == pytest.approx(want.rank, rel=1e-4)


def test_fast_seeing_blurs_sums_faster():
    slow = ea.blur_curve(*burst(tau_s=0.05), exposure_s=0.001, bayer=None, band=(0.05, 0.3))
    fast = ea.blur_curve(*burst(tau_s=0.005), exposure_s=0.001, bayer=None, band=(0.05, 0.3))
    assert slow[0].detail == 1.0 and len(slow) >= 7
    for curve in (slow, fast):
        d = [p.detail for p in curve]
        assert all(b <= a * 1.1 for a, b in zip(d, d[1:]))  # never (much) more detail when longer
    at = lambda c, t: ea._interp(c, t)[0]  # noqa: E731
    assert at(fast, 0.008) < 0.8 * at(slow, 0.008)
    assert at(slow, 0.004) > 0.8


def test_advice_shorter_for_bright_fast_longer_for_faint():
    frames, times = burst(tau_s=0.004, photons=200, read=1.0)
    curve = ea.blur_curve(frames, times, 0.001, None, (0.05, 0.3))
    bright = ea.advise(curve, 0.016, fps_cap=1000, noise=(1.0, 200.0 / 0.001))  # photon noise only, nearly
    faint = ea.advise(curve, 0.016, fps_cap=1000, noise=(400.0, 0.4 / 0.001))  # read noise dominates
    assert bright.best_exposure_s <= 0.003 and bright.gain_vs_current > 1.2
    assert faint.best_exposure_s > 2 * bright.best_exposure_s
    assert "Best exposure" in bright.summary()
    for a in (bright, faint):
        lo, hi = a.tie_range_s
        assert lo <= a.best_exposure_s <= hi and not a.current_tied


def test_advice_names_the_exposures_it_cannot_tell_apart():
    def pt(span: float, frames: int, per_frame: float, rel_se: float) -> ea.BlurPoint:
        power = per_frame * frames * frames
        return ea.BlurPoint(span, frames, power, rel_se * power, 50)

    # read noise only, no frame rate limit: signal-to-noise squared = T × detail per frame, here
    # 1 : 1.9 : 2 : 1.96 : 0.8 (the last far lower)
    shape = ((0.001, 1, 1.0), (0.002, 2, 0.95), (0.004, 4, 0.5), (0.008, 8, 0.245), (0.016, 16, 0.05))
    sharp = ea.advise([pt(*p, 0.002) for p in shape], 0.016, 1e6, (1.0, 0.0))
    assert sharp.best_exposure_s == 0.004 and sharp.tie_range_s == (0.004, 0.004)
    assert "as good" not in sharp.summary()
    noisy = ea.advise([pt(*p, 0.05) for p in shape], 0.016, 1e6, (1.0, 0.0))
    assert noisy.best_exposure_s == 0.004 and noisy.tie_range_s == (0.002, 0.008) and not noisy.current_tied
    assert "2 ms to 8 ms are as good" in noisy.summary() and "more signal-to-noise" in noisy.summary()
    assert ea.advise([pt(*p, 0.05) for p in shape], 0.007, 1e6, (1.0, 0.0)).current_tied


def test_camera_too_slow_or_no_detail():
    frames, times = burst(tau_s=0.01, n_frames=60)
    with pytest.raises(ValueError, match="frames/s"):
        ea.blur_curve(frames, [t * 20 for t in times], 0.001, None, (0.05, 0.3))
    flat = [np.full((128, 128), 100.0, np.float32) + np.random.default_rng(i).normal(0, 3, (128, 128))
            for i in range(60)]
    with pytest.raises(ValueError, match="no fine detail"):
        ea.blur_curve(flat, times, 0.001, None, (0.05, 0.3))


def test_noise_model():
    a, b = ea.noise_model((0.001, 10.0 + 1.0), (0.004, 10.0 + 4.0))
    assert a == pytest.approx(10.0) and b == pytest.approx(1000.0)
    assert ea.noise_model((0.001, 5.0), (0.001, 5.0)) == (0.0, 5000.0)
    assert ea.burst_exposure_us(15000, 32) == 2000 and ea.burst_exposure_us(2000, 32) == 500
    assert ea.burst_exposure_us(100, 32) == 32
