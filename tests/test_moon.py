import math
from dataclasses import replace
from datetime import datetime, timezone

import numpy as np
import pytest

from planetary_imager.control.mosaic import MosaicSettings, estimate, measured_slew_s, plan_mosaic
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
    # the next estimate knows how long this mount took: the same tiles, timed
    slow = measured_slew_s(s, 30.0, [20.0] * 9)
    again = estimate(p, replace(s, slew_s=slow), fps=30.0, bytes_per_frame=1)
    assert slow > s.slew_s and again.seconds > e.seconds
    assert abs(again.seconds - len(p.tiles) * 20.0) < 8 * (slow + 4)  # (and the calibration)
    assert measured_slew_s(s, 30.0, [20.0] * 4) is None and measured_slew_s(s, 30.0, [0.1] * 9) == 0.1
    e2 = estimate(p, s, fps=30.0, bytes_per_frame=1)
    assert e2.frames == 150 * n and e2.seconds < e.seconds


@pytest.mark.parametrize("lit_frac, limb_pa", [(0.25, 250.0), (0.5, 270.0), (0.75, 60.0), (0.15, 0.0)])
@pytest.mark.parametrize("sensor_deg, mirror", [(0.0, False), (35.0, False), (0.0, True), (-60.0, True)])
def test_plan_covers_the_sunlit_part_with_lit_tiles(lit_frac, limb_pa, sensor_deg, mirror):
    """Any phase, any sensor angle: every sunlit point is in a tile, a tile that is (almost) all night or sky
    is there only because some sunlit Moon is in no other tile (a crescent's two horns in one row are fitted
    apart, redundant tiles left out), and it never needs more tiles than covering the whole disk."""
    a = math.radians(sensor_deg)
    east = (math.cos(a), math.sin(a)) if mirror else (-math.cos(a), -math.sin(a))
    o = SkyOrientation(east, (-math.sin(a), math.cos(a)) if not mirror else (math.sin(a), -math.cos(a)))
    ph = MoonPhase(lit_frac, math.degrees(math.acos(2 * lit_frac - 1)), limb_pa, 1890.0, True)
    tw, th = 3096, 2080
    p = plan_mosaic(1890, 0.198, tw, th, 0.2, phase=ph, orientation=o, limb_margin=0.1)
    R = p.radius_px
    g = np.linspace(-R, R, 120)
    gx, gy = np.meshgrid(g, g)
    lit = lit_mask(gx, gy, R, ph, o)
    for x, y in zip(gx[lit], gy[lit]):
        assert any(abs(x - t.x) <= tw / 2 and abs(y - t.y) <= th / 2 for t in p.tiles), (x, y)
    d = 0.1 * th / 2  # the tiles keep at least half the margin past the light
    pts = np.concatenate([np.column_stack([gx[lit] + dx, gy[lit] + dy])
                          for dx, dy in ((0, 0), (d, 0), (-d, 0), (0, d), (0, -d))])
    for t in p.tiles:  # a poorly lit tile must at least be needed: sunlit Moon (or its margin) only it covers
        tx, ty = np.meshgrid(np.linspace(t.x - tw / 2, t.x + tw / 2, 40), np.linspace(t.y - th / 2, t.y + th / 2, 30))
        if lit_mask(tx, ty, R, ph, o).mean() > 0.10:
            continue
        mine = (np.abs(pts[:, 0] - t.x) <= tw / 2) & (np.abs(pts[:, 1] - t.y) <= th / 2)
        others = [u for u in p.tiles if u is not t]
        assert not all(any(abs(x - u.x) <= tw / 2 and abs(y - u.y) <= th / 2 for u in others)
                       for x, y in pts[mine]), ("redundant", t.row, t.col)
    assert len(p.tiles) <= len(plan_mosaic(1890, 0.198, tw, th, 0.2, limb_margin=0.1).tiles)


def _loose(p, lit, least, n=200):
    """Where neighbouring tiles are not joined: [(row, col, side, what they share)]. A tile ends there on sunlit Moon that
    goes on past its edge, and none of the tiles in which it goes on shares `least` of its width and height with this
    one, nor with a third tile that lies there too and is joined to this one."""
    x, y = np.array([(t.x, t.y) for t in p.tiles]).T
    shared = np.minimum(1 - np.abs(x[:, None] - x) / p.tile_w, 1 - np.abs(y[:, None] - y) / p.tile_h)
    joined, along, out = shared >= least - 1e-6, (np.arange(n) + 0.5) / n - 0.5, []

    def tiles_at(px, py):
        return (np.abs(px[:, None] - x) <= p.tile_w / 2 + 1e-3) & (np.abs(py[:, None] - y) <= p.tile_h / 2 + 1e-3)

    for i, t in enumerate(p.tiles):
        for side, (dx, dy) in {"right": (1, 0), "left": (-1, 0), "down": (0, 1), "up": (0, -1)}.items():
            ex = t.x + p.tile_w * (dx / 2 + along * abs(dy))
            ey = t.y + p.tile_h * (dy / 2 + along * abs(dx))
            px, py = ex + 0.01 * dx * p.tile_w, ey + 0.01 * dy * p.tile_h
            here, past = tiles_at(ex, ey), tiles_at(px, py)
            ok = (past & joined[i]).any(axis=1) | (here & joined[i] & (past @ joined.astype(int) > 0)).any(axis=1)
            bad = lit(ex, ey) & lit(px, py) & past.any(axis=1) & ~ok
            if bad.any():
                out.append((t.row, t.col, side, round(float(shared[i][past[bad][0]].max()), 3)))
    return out


def _turned(deg, mirror=False):
    """A sensor turned by deg against the sky"""
    a = math.radians(deg)
    if mirror:
        return SkyOrientation((math.cos(a), math.sin(a)), (math.sin(a), -math.cos(a)))
    return SkyOrientation((-math.cos(a), -math.sin(a)), (-math.sin(a), math.cos(a)))


@pytest.mark.parametrize("lit_frac, sensor_deg, mirror", [
    (None, 0.0, False), (0.5, 0.0, False), (0.5, 35.0, False), (0.25, -60.0, True), (0.35, 80.0, False), (0.85, 20.0, True)])
def test_tiles_beside_each_other_can_be_joined(lit_frac, sensor_deg, mirror):
    """Wherever the Moon goes on past the edge of a tile, it goes on in one that shares at least the overlap asked for
    with it: whatever the telescope, the camera, the phase and the sensor's angle. (Tiles left out as redundant took
    theirs with them: neighbours were left with 5 px.) And the plan tells the smallest and the largest overlap."""
    o = _turned(sensor_deg, mirror)
    ph = lit_frac and MoonPhase(lit_frac, math.degrees(math.acos(2 * lit_frac - 1)), 270.0, 1890.0, True)
    for scale, w, h in ((0.33, 3096, 2080), (0.198, 3096, 2080), (0.31, 1280, 960), (0.24, 1936, 1096)):
        for ask in (0.1, 0.2, 0.3):
            p = plan_mosaic(1890, scale, w, h, ask, phase=ph or None, orientation=o, limb_margin=0.1)
            R = p.radius_px

            def lit(x, y):
                return lit_mask(x, y, R, ph, o) if ph else x * x + y * y <= R * R

            case = (scale, w, h, ask, len(p.tiles))
            assert not _loose(p, lit, ask), case
            assert ask - 1e-6 <= p.overlap_range[0] <= p.overlap_range[1] < 1, case
            g = np.linspace(-R, R, 150)
            gx, gy = np.meshgrid(g, g)
            on = lit(gx, gy)
            held = [(np.abs(gx - t.x) <= w / 2) & (np.abs(gy - t.y) <= h / 2) for t in p.tiles]
            assert np.any(held, axis=0)[on].mean() > 0.9995, case  # (the last px of a horn may end past a tile)


def test_the_least_overlap_is_a_tenth_and_a_wish_for_more_is_kept():
    def disk(x, y):
        return x * x + y * y <= (1890 / 0.33 / 2) ** 2

    small = plan_mosaic(1890, 0.33, 3096, 2080, 0.02, limb_margin=0.1)  # fewer craters than any join needs
    assert small.min_overlap == 0.10 and not _loose(small, disk, 0.10)
    a, b, c = (plan_mosaic(1890, 0.33, 3096, 2080, ask, limb_margin=0.1) for ask in (0.1, 0.3, 0.5))
    assert [p.min_overlap for p in (a, b, c)] == [0.1, 0.3, 0.5]
    assert not _loose(b, disk, 0.3) and not _loose(c, disk, 0.5)
    assert len(small.tiles) == len(a.tiles) <= len(b.tiles) < len(c.tiles)


def test_enough_overlap_costs_few_tiles():
    """What the usual mosaics take: (telescope and camera, the whole Moon, a half Moon)"""
    half = MoonPhase(0.5, 90.0, 270.0, 1890.0, True)
    for scale, w, h, whole, lit in ((0.33, 3096, 2080, 10, 7), (0.198, 3096, 2080, 22, 15), (0.24, 1936, 1096, 41, 26)):
        full = plan_mosaic(1890, scale, w, h, 0.2, limb_margin=0.1)
        part = plan_mosaic(1890, scale, w, h, 0.2, phase=half, orientation=SkyOrientation(), limb_margin=0.1)
        assert len(full.tiles) <= whole and len(part.tiles) <= lit, (scale, len(full.tiles), len(part.tiles))
