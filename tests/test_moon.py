import math
from datetime import datetime, timezone

import numpy as np
import pytest

from planetary_imager.control.mosaic import MosaicSettings, estimate, plan_mosaic
from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.imaging.moon import MoonPhase, SkyOrientation, lit_mask, moon_phase


def _utc(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


@pytest.mark.parametrize("when, lit, waxing", [
    ("2024-04-23 23:49", 1.0, None),  # full moon
    ("2024-04-08 18:21", 0.0, None),  # new moon (solar eclipse)
    ("2024-04-15 19:13", 0.5, True),  # first quarter
    ("2024-05-01 11:27", 0.5, False),  # last quarter
])
def test_phase_at_known_dates(when, lit, waxing):
    p = moon_phase(_utc(when))
    assert p.illuminated == pytest.approx(lit, abs=0.02)
    if waxing is not None:
        assert p.waxing is waxing
        # the lit side faces the Sun: west (PA ~270) in the evening sky when waxing, east when waning
        assert abs((p.bright_limb_pa_deg - (270 if waxing else 90) + 180) % 360 - 180) < 40
    assert 29.3 * 60 < p.diameter_arcsec < 34.1 * 60



def test_simulator_clock_sets_the_phase():
    sky = SimSky("moon", seed=1)
    sky.set_time(_utc("2024-04-23 23:49"))
    assert sky.moon_phase().illuminated == pytest.approx(1.0, abs=0.02)
    assert abs((sky.now() - _utc("2024-04-23 23:49")).total_seconds()) < 5  # the clock runs on from there
    sky.set_time(datetime(2024, 4, 15, 19, 13, tzinfo=timezone.utc))
    p = sky.moon_phase()
    assert p.illuminated == pytest.approx(0.5, abs=0.02) and p.waxing
    sky.set_time(_utc("2024-04-08 18:21").astimezone().replace(tzinfo=None))  # naive = local time
    assert sky.moon_phase().illuminated == pytest.approx(0.0, abs=0.02)
    sky.set_time(None)
    assert abs((sky.now() - datetime.now(timezone.utc)).total_seconds()) < 5

@pytest.mark.parametrize("cam_angle", [0.0, 23.0, 140.0])
def test_lit_side_matches_the_simulated_camera(cam_angle):
    sky = SimSky("moon", seed=1)
    sky.optics.camera_angle_deg = cam_angle
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    sky.set_moon_lit(0.4)
    phase = sky.moon_phase()
    cam = SimCamera(sky, realtime=False)
    m = sky.sensor_to_sky_matrix(cam.info)  # unbinned sensor offset -> sky (east, north) arcsec
    # what a calibration measures: object motion on the sensor when pointing 1" further east / north
    orient = SkyOrientation.from_object_motion(np.linalg.solve(m, [-1.0, 0.0]), np.linalg.solve(m, [0.0, -1.0]))
    sc = sky.scene
    ps = sky.pixel_scale(cam.info)
    R = sc.diameter_arcsec / 2 / ps
    rng = np.random.default_rng(0)
    pts = rng.uniform(-R, R, (4000, 2))
    pred = lit_mask(pts[:, 0], pts[:, 1], R, phase, orient)
    sky_xy = pts @ m.T  # arcsec east, north
    h, w = sc.image.shape
    col = np.clip(((w - 1) / 2 + sky_xy[:, 0] / sc.arcsec_per_px).astype(int), 0, w - 1)
    row = np.clip(((h - 1) / 2 - sky_xy[:, 1] / sc.arcsec_per_px).astype(int), 0, h - 1)
    bright = sc.image[row, col] > 0.02
    # ignore a band around the terminator and the limb (soft edges, shading)
    r = np.hypot(pts[:, 0], pts[:, 1]) / R
    chi = math.radians(phase.bright_limb_pa_deg)
    b = math.cos(chi) * np.array(orient.north) + math.sin(chi) * np.array(orient.east)
    u = pts @ b / R
    term = -math.cos(math.radians(phase.phase_angle_deg)) * np.sqrt(np.clip(1 - (r**2 - u**2), 0, 1))
    clear = (r < 0.95) & (np.abs(u - term) > 0.08)
    assert clear.sum() > 1000
    agree = (pred[clear] == bright[clear]).mean()
    assert agree > 0.97, agree


def test_night_side_tiles_are_left_out():
    half = MoonPhase(0.5, 90.0, 270.0, 1890.0, True)  # first quarter: west half lit
    full = plan_mosaic(1890, 0.198, 3096, 2080, 0.25)
    p = plan_mosaic(1890, 0.198, 3096, 2080, 0.25, phase=half, orientation=SkyOrientation())
    assert len(p.tiles) <= 0.6 * len(full.tiles)  # each row fitted to its sunlit half only
    # default orientation: north up, east left -> the lit west half is on the right (x > 0)
    assert all(t.x + 3096 / 2 > 0 for t in p.tiles)  # every tile reaches into the lit half
    R = p.radius_px
    g = np.linspace(-R, R, 50)
    gx, gy = np.meshgrid(g, g)
    lit = lit_mask(gx, gy, R, half, SkyOrientation())
    pts = np.column_stack([gx[lit], gy[lit]])
    assert all(any(abs(x - t.x) <= 1548 and abs(y - t.y) <= 1040 for t in p.tiles) for x, y in pts)
    new = plan_mosaic(1890, 0.198, 3096, 2080, 0.25, phase=MoonPhase(0.0, 180.0, 270.0, 1890.0, True))
    assert not new.tiles


def test_estimate_counts_frames_files_and_time():
    p = plan_mosaic(1890, 0.198, 3096, 2080, 0.25)
    s = MosaicSettings(frames_per_tile=300, seconds_per_tile=None, settle_s=1.5)
    e = estimate(p, s, fps=30.0, bytes_per_frame=3096 * 2080)
    n = len(p.tiles)
    assert (e.tiles, e.files, e.frames) == (n, n, 300 * n)
    assert e.bytes == 300 * n * 3096 * 2080
    assert n * 10 < e.seconds < n * 20  # 10 s recording per tile plus a few seconds of moving
    s.seconds_per_tile = 5.0  # the time limit wins
    e2 = estimate(p, s, fps=30.0, bytes_per_frame=1)
    assert e2.frames == 150 * n and e2.seconds < e.seconds
