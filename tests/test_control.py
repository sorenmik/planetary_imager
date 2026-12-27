import math
import re
import time
from datetime import datetime, timezone

import numpy as np
import pytest

from planetary_imager.capture.engine import CaptureEngine
from planetary_imager.control.guiding import (CalibrationError, DiskSource, LockOn, LockSettings, SurfaceSource,
                                               average_position, calibrate)
from planetary_imager.control.mosaic import Canvas, GotoCalibration, MosaicRunner, MosaicSettings, plan_mosaic
from planetary_imager.hardware.camera import Roi
from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.sky import SimSky


def _covered(p, pts) -> np.ndarray:
    return np.array([any(abs(x - t.x) <= p.tile_w / 2 and abs(y - t.y) <= p.tile_h / 2 for t in p.tiles)
                     for x, y in pts])


def _disk_points(R, n=60):
    g = np.linspace(-R, R, n)
    gx, gy = np.meshgrid(g, g)
    inside = gx * gx + gy * gy <= R * R
    return np.column_stack([gx[inside], gy[inside]])


def test_plan_mosaic_asi178():
    """Row-fitted plan: the whole disk covered, at least the minimum overlap between neighbours, no tile
    that only grazes the limb, and a capture order in which every tile overlaps an earlier one."""
    p = plan_mosaic(1890, 0.198, 3096, 2080, 0.2)
    R = p.radius_px
    assert p.rows == 6 and 15 <= len(p.tiles) <= 24
    assert _covered(p, _disk_points(R)).all()
    assert p.overlap_range[0] >= 0.2 - 1e-9
    for t in p.tiles:  # every tile is well onto the Moon: at least 20 % of it is disk
        gx, gy = np.meshgrid(np.linspace(t.x - 1548, t.x + 1548, 30), np.linspace(t.y - 1040, t.y + 1040, 20))
        assert (gx * gx + gy * gy <= R * R).mean() > 0.2, (t.row, t.col)
    for i, t in enumerate(p.tiles[1:], 1):
        assert any(abs(t.x - u.x) < 3096 and abs(t.y - u.y) < 2080 for u in p.tiles[:i])
    more = plan_mosaic(1890, 0.198, 3096, 2080, 0.35)
    assert more.overlap_range[0] >= 0.35 - 1e-9 and len(more.tiles) > len(p.tiles)


def _rig(scene="jupiter", roi=None):
    sky = SimSky(scene, seed=5)
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))  # the real Moon of a fixed moment: tests do not depend on today's date
    sky.set_moon_lit(0.85, 90.0)  # fixed phase
    sky.optics.focus_pos = sky.optics.best_focus
    sky.optics.seeing_fwhm = 1.0
    mount = SimMount(sky, guide_rate=0.5)
    mount.connect()
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 2500 if scene == "moon" else 4000)
    cam.set_control("gain", 70 if scene == "moon" else 250)
    if roi:
        cam.set_roi(roi)
    eng = CaptureEngine(cam)
    eng.stabilizer.s.roi_keeper = False
    eng.start()
    tap = eng.add_tap()
    assert len(tap.frames(3, timeout=90)) == 3  # (the first picture takes a while: it draws the planet or the Moon)
    eng.remove_tap(tap)
    return sky, mount, cam, eng


def _held(lock, px=10.0, seconds=4.0, timeout=60.0):
    """Whether a running lock comes within px of its target and stays there for this long (its drift alone must be
    more than that). How long it takes depends on the computer: a busy one makes fewer corrections in the same time."""
    errors, t0 = [], time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.2)
        errors = [(t, math.hypot(ex, ey)) for t, ex, ey in list(lock.history)]
        off = max((t for t, e in errors if e >= px), default=t0)
        if errors and errors[-1][0] - off > seconds:
            return True
    print(f"not held within {px:.0f} px:", [round(e) for _, e in errors])
    return False


CALM = 0.2  # arcsec: in 1" seeing the planet moves about while a calibration measures it, which is then off by 2° or so


def test_calibration_and_lock():
    sky, mount, cam, eng = _rig(roi=Roi(1048, 640, 1000, 800))
    sky.optics.seeing_fwhm = CALM
    tap = eng.add_tap(32)
    try:
        cal = calibrate(mount, tap, DiskSource(), step_ms=1000)
        sky.optics.seeing_fwhm = 1.0
        # expected angle of the +E pulse direction on the sensor
        m = sky.sensor_to_sky_matrix(cam.info)
        v = np.linalg.solve(m, -np.array([1.0, 0.0]))  # object moves opposite to pointing
        exp = math.degrees(math.atan2(v[1], v[0]))
        assert abs(((cal.angle_deg - exp) + 180) % 360 - 180) < 3
        assert cal.orthogonality_error_deg < 4
        # stronger drift so the loop has work to do
        sky.optics.drift_ra, sky.optics.drift_dec = 1.5, -1.0
        target = (cam.info.max_width / 2, cam.info.max_height / 2)
        lock = LockOn(eng, mount, cal, DiskSource(), target, LockSettings(interval_s=0.5))
        lock.start()
        assert _held(lock)  # (the drift alone would carry the object 36 px in 4 s)
        lock.stop()
    finally:
        eng.stop()


@pytest.mark.parametrize("fault, says", [("backlash", r"from N to S takes (1\.[3-9]|2\.[0-7]) s of pulses"),
                                         ("drift", "drifts by .* pixels a second by itself")], ids=["backlash", "drift"])
def test_calibration_allows_for_backlash_and_drift(fault, says):
    """Both went into the speeds without a word: with 15" of backlash (2 s of pulses) the Dec speed was half of the
    real one, and lock-on then corrected twice too much."""
    sky, mount, cam, eng = _rig(roi=Roi(1048, 640, 1000, 800))
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    sky.optics.seeing_fwhm = CALM
    if fault == "backlash":
        mount.dec_backlash_arcsec = 15.0
    else:
        sky.optics.drift_ra, sky.optics.drift_dec = 1.2, -1.2
    said = []
    tap = eng.add_tap(32)
    try:
        t0, (_, dec0) = time.time(), mount.true_radec()
        cal = calibrate(mount, tap, DiskSource(), step_ms=1000, log_cb=said.append)
        m = np.linalg.inv(sky.sensor_to_sky_matrix(cam.info))  # sky arcsec -> px
        cosd = math.cos(math.radians(dec0))
        true = np.hypot(*(m * (cosd, 1.0))) * 7.52  # px/s, of pulses at half the sidereal rate
        assert cal.px_per_s == pytest.approx(true, rel=0.1), said
        assert cal.orthogonality_error_deg < 4
        assert re.search(says, "\n".join(said)), said
        assert abs(mount.true_radec()[1] - dec0) * 3600 < 5  # and the object is back where it was
        assert time.time() - t0 < 180  # (15 to 20 s, when the computer is not busy)
    finally:
        eng.stop()


def test_calibration_says_when_the_object_moves_by_itself():
    """A mount that does not track gave a "calibration" that was mostly the turning of the sky."""
    sky, mount, cam, eng = _rig(roi=Roi(1048, 640, 1000, 800))
    sky.optics.drift_ra, sky.optics.drift_dec = 6.0, 0.0
    tap = eng.add_tap(32)
    try:
        with pytest.raises(CalibrationError, match="moves by itself .*Is the mount tracking"):
            calibrate(mount, tap, DiskSource(), step_ms=1000)
    finally:
        eng.stop()


def test_calibration_refuses_axes_that_are_not_square(monkeypatch):
    """Dec pulses that also turn RA (a gust, a cable that pulls): no correction fits then."""
    sky, mount, cam, eng = _rig(roi=Roi(1048, 640, 1000, 800))
    pulse = mount.pulse_guide

    def both(d, ms):
        pulse(d, ms)
        if d in "NS":
            pulse({"N": "E", "S": "W"}[d], ms)

    monkeypatch.setattr(mount, "pulse_guide", both)
    try:
        with pytest.raises(CalibrationError, match="right angles"):
            calibrate(mount, eng.add_tap(32), DiskSource(), step_ms=1000)
    finally:
        eng.stop()


@pytest.mark.parametrize("out, closer", [(0.5, False), (0.5, True), (-0.25, False)],
                         ids=["at the start", "lock-on's own look", "on the way"])
def test_calibration_refuses_a_planet_that_is_cut_off(out, closer, monkeypatch):
    """Half a radius over the edge it was taken, with 22 px/s instead of 35 and 18 degrees off."""
    sky, mount, cam, eng = _rig(roi=Roi(1048, 640, 1000, 800))
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    r = eng.latest().meta["disk_r"]
    if closer:  # (when the stabiliser's quick look does not see it)
        monkeypatch.setattr("planetary_imager.capture.stabilizer.locate_disk", lambda *a, **k: None)
    # it stands `out` radii over the left edge, or so far inside of it, and E pulses move it to the left
    to_sky, at = sky.sensor_to_sky_matrix(cam.info), sky.object_sensor_pos(cam.info)
    sky.manual_offset = sky.manual_offset - to_sky @ (np.array([1048 + r * (1 - out), 1040.0]) - at)
    pulses, pulse = [], mount.pulse_guide
    monkeypatch.setattr(mount, "pulse_guide", lambda d, ms: (pulses.append(d), pulse(d, ms)))
    try:
        with pytest.raises(CalibrationError, match="the planet is cut off at the left edge"):
            calibrate(mount, eng.add_tap(32), DiskSource(), step_ms=1000)
        assert set(pulses) == (set() if out > 0 else {"E"})  # (told before the mount is moved, if it can be)
    finally:
        eng.stop()


def test_surface_source_tracks_moon():
    sky, mount, cam, eng = _rig("moon", roi=Roi(1048, 640, 1000, 800))
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    tap = eng.add_tap(8)
    try:
        f = tap.get(10)
        src = SurfaceSource()
        src.set_reference(f)
        p0 = average_position(tap, src)
        mount.pulse_guide("N", 1000)
        time.sleep(1.2)
        p1 = average_position(tap, src)
        assert 25 < math.dist(p0, p1) < 50  # 7.5" / 0.198"/px = 38 px
    finally:
        eng.stop()


def test_after_a_goto_only_the_same_field_is_taken_for_it():
    """In a wrong field a shift is always found too, and over many frames its score is now and then good enough: once a
    click ended "centred" on a spot 700" away."""
    from planetary_imager.hardware.camera import Roi
    from planetary_imager.lunar import maps

    sky = SimSky("moon")
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    sky.MOON_RATE = 0.0  # (it goes on between a picture and the look at where it was: a lot on a busy computer)
    cam = SimCamera(sky)
    cam.open()
    try:
        cam.set_roi(Roi(0, 0, cam.info.max_width, cam.info.max_height, 1))
        cam.set_control("gain", 0)
        cam.set_control("exposure", 20000)
        cam.start()

        def frame(east, north):
            sky.manual_offset = np.array([east, north], float)
            cam.read_frame(5000)
            return cam.read_frame(5000), np.array(sky.object_sensor_pos(cam.info))

        ref, p0 = frame(300, 200)
        spot = (900.0, 700.0)
        rng = np.random.default_rng(1)
        for to in ((190, 130), (420, 290), (300, 200)):  # as it should; the last: it did not move at all
            f, p = frame(*to)
            src = SurfaceSource()
            src.set_reference(ref, spot)
            assert src.jumped(f, tuple(p - p0)), to
            assert np.hypot(*(np.array(src.point) - spot - (p - p0))) < 12, to  # px (2.4": the seeing moves both pictures)
        if not maps.available():
            pytest.skip("the Moon maps are not downloaded, and the made-up Moon has places that look alike")
        for to in ((-250, -330), (-300, 200)):  # another field, whatever was expected
            f, _ = frame(*to)
            for _ in range(60):
                src = SurfaceSource()
                src.set_reference(ref, spot)
                r = cam.roi
                assert not src.jumped(f, (rng.uniform(-0.7, 0.7) * r.w, rng.uniform(-0.6, 0.6) * r.h)), to
                assert src.point == spot  # (nothing changed)
    finally:
        cam.close()


def test_surface_lock_holds_the_field_and_centres_a_clicked_spot():
    sky, mount, cam, eng = _rig("moon", roi=Roi(1048, 640, 1000, 800))
    sky.optics.drift_ra, sky.optics.drift_dec = 0.8, -0.6  # the field would slide ~5 px/s
    tap = eng.add_tap(32)
    try:
        f = tap.get(10)
        src = SurfaceSource()
        src.set_reference(f)
        cal = calibrate(mount, tap, src, step_ms=1000)
        # hold the field: the reference frame's centre stays where it is now
        src = SurfaceSource()
        src.set_reference(eng.latest())
        target = average_position(tap, src)
        lock = LockOn(eng, mount, cal, src, target, LockSettings(interval_s=0.5))
        lock.start()
        assert _held(lock)
        lock.stop()
        # click a spot 120 px off: it is brought to the target, then the mount lets go
        p = average_position(tap, src)
        src.aim(p[0] + 120, p[1] - 80)
        once = LockOn(eng, mount, cal, src, target, LockSettings(interval_s=0.5, deadband_px=3, once=True))
        once.start()
        once._thread.join(timeout=60)
        assert once.state == "centred"
        # one frame from now: averaging several takes a slow computer seconds, and the field slides on meanwhile
        assert math.dist(src.position(eng.latest()), target) < 10
    finally:
        eng.stop()


def test_mosaic_runs_and_registers(tmp_path):
    sky, mount, cam, eng = _rig("moon", roi=Roi(0, 0, 1548, 1040, 2))
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.optics.pe_amplitude = 0.0
    try:
        logs = []
        s = MosaicSettings(frames_per_tile=3, settle_s=0.1, preview_frames=2, out_dir=str(tmp_path), min_overlap=0.25)
        run = MosaicRunner(eng, mount, cam.pixel_scale(sky.optics.focal_mm), s, log_cb=logs.append)
        run.start()
        run._thread.join(timeout=300)
        assert run.state == "done" and "mosaic complete" in logs, logs[-5:]
        tiles = run.plan.tiles
        assert all(t.clear is None or 0.8 < t.clear < 1.25 for t in tiles), [t.clear for t in tiles]  # no clouds
        done = [t for t in tiles if t.status == "done"]
        assert len(done) >= 0.75 * len(tiles), logs
        # verify measured positions against the simulator truth is implicit: residual after registration
        assert len(list(tmp_path.rglob("*.ser"))) == len([t for t in tiles if t.file])
        assert list(tmp_path.rglob("*tiles.json"))
    finally:
        eng.stop()


def test_mosaic_skips_the_night_side(tmp_path):
    """First-quarter Moon: night-side tiles are planned out, and after the goto calibration the plan is
    redone with the measured sensor orientation (the guess here is wrong on purpose)."""
    from planetary_imager.imaging.moon import SkyOrientation

    sky, mount, cam, eng = _rig("moon", roi=Roi(0, 0, 1548, 1040, 2))
    sky.set_moon_lit(0.5, 250.0)
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.optics.pe_amplitude = 0.0
    try:
        logs = []
        s = MosaicSettings(frames_per_tile=2, settle_s=0.1, preview_frames=2, out_dir=str(tmp_path),
                           phase=sky.moon_phase(), orientation=SkyOrientation((0.0, 1.0), (1.0, 0.0)))
        run = MosaicRunner(eng, mount, cam.pixel_scale(sky.optics.focal_mm), s, log_cb=logs.append)
        run.start()
        run._thread.join(timeout=300)
        assert run.state == "done", logs[-5:]
        m = sky.sensor_to_sky_matrix(cam.info)
        true_north = np.linalg.solve(m, [0.0, 1.0])
        true_north /= np.hypot(*true_north)
        assert np.dot(run.orientation.north, true_north) > 0.99
        tiles = run.plan.tiles
        assert len(tiles) < len(plan_mosaic(s.moon_diam_arcsec, run.scale, 1548, 1040, s.min_overlap,
                                            limb_margin=s.limb_margin).tiles)  # only the sunlit part
        assert len([t for t in tiles if t.status == "skipped"]) <= 1, logs  # (almost) no dark tile visited
        assert len([t for t in tiles if t.file]) >= len(tiles) - 1, logs  # dim terminator tiles are recorded too
        # terminator tiles have little lit texture to match on: some are placed by dead reckoning
        assert len([t for t in tiles if t.status in ("done", "chained")]) >= 0.5 * len(tiles), logs
    finally:
        eng.stop()


@pytest.mark.parametrize("dim", [[0], [0, 1], [3]], ids=["the first", "two beside each other", "a later one"])
def test_a_tile_taken_again_leaves_nothing_of_the_dim_one(dim):
    """Along its edges, where the new tile fades out, the old one stayed mixed in: a rim of 0.8 times the light."""
    plan = plan_mosaic(1890, 0.291, 3096, 2080, 0.15)
    canvas, clean = Canvas(plan, 0.125), Canvas(plan, 0.125)
    clear, dark = np.full((260, 387), 100, np.float32), np.full((260, 387), 20, np.float32)
    for t in plan.tiles:
        canvas.paste(t.index, dark if t.index in dim else clear, t.x, t.y)
        clean.paste(t.index, clear, t.x, t.y)
    assert canvas.image()[canvas.wt > 0].min() < 30
    for i in dim:
        canvas.paste(i, clear, plan.tiles[i].x, plan.tiles[i].y)
    assert np.allclose(canvas.wt, clean.wt, atol=1e-4) and np.allclose(canvas.image()[canvas.wt > 0], 100, atol=0.1)


@pytest.mark.parametrize("clouds, holes", [
    ({2: "while it is recorded", 4: 100, "rest": 30}, [2, 4]), ({0: 80}, [0]), ({0: 0, 1: 0, 2: 0, "rest": 90}, None)],
    ids=["some", "at the start", "from the fourth on"])
def test_mosaic_takes_the_tiles_behind_clouds_again(tmp_path, clouds, holes):
    """It said "mosaic complete" with holes in it. (Haze over all of them makes no holes.)"""
    sky, mount, cam, eng = _rig("moon")
    sky.optics.focal_mm = 1700.0  # not many tiles
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    sky.optics.goto_deg_s, sky.optics.goto_accel_deg_s2 = 10.0, 20.0
    cam.set_roi(cam.full_roi(2))
    try:
        logs, taken = [], []
        s = MosaicSettings(frames_per_tile=2, settle_s=0.1, preview_frames=2, out_dir=str(tmp_path))
        run = MosaicRunner(eng, mount, cam.pixel_scale(1700.0), s, log_cb=logs.append)
        do, record = run._do_tile, run._record

        def tile(tap, t):
            c = clouds.get(t.index, clouds.get("rest", 0))
            sky.optics.clouds_pct = 0 if isinstance(c, str) else c
            taken.append(t.index)
            do(tap, t)

        def recorded(t, *level):
            if clouds.get(t.index) == "while it is recorded":
                sky.optics.clouds_pct = 85
                time.sleep(0.3)
            return record(t, *level)

        run._do_tile, run._record = tile, recorded
        assert not run.can_retake
        run.start()
        run._thread.join(timeout=300)
        assert run.state == "done", logs[-5:]
        n = len(run.plan.tiles)
        if holes is None:
            holes = list(range(3, n))
        assert n > 5 and [t.index for t in run.missing()] == holes, [(t.index, t.status, t.clear) for t in run.plan.tiles]
        assert next(m for m in logs if m.startswith("mosaic ")) == (
                        f"mosaic finished, but {len(holes)} {'tiles are' if len(holes) > 1 else 'tile is'} missing (clouds?): "
                        + ", ".join(str(i + 1) for i in holes))
        # the clouds are gone (the haze is not)
        clouds = {"rest": 30} if clouds.get("rest") == 30 else {}
        taken.clear()
        logs.clear()
        cam.set_control("exposure", 9000)
        prefix = run.files_prefix
        assert run.can_retake
        run.retake()
        run._thread.join(timeout=300)
        assert run.state == "done" and "mosaic complete" in logs, logs[-5:]
        assert taken == holes and not run.missing() and not run.can_retake
        assert (run.n_done, len(run.todo)) == (len(holes), len(holes))
        assert cam.get_control("exposure") == run.exposure[0]  # as for the other tiles
        assert run.files_prefix == prefix  # one mosaic, one list of tiles
        assert all(t.file for t in run.plan.tiles if t.status != "skipped")
        # and in the picture nothing is left of the dim ones: each place is as bright as under the clearest sky
        on = (run.canvas_all.wt > 0.2) & (run.canvas_clear.image() > 0.3 * run._canvas_level() / run._clear_sky())
        ratio = run.canvas_all.image()[on] / run.canvas_clear.image()[on] / run._clear_sky()
        assert 0.95 < ratio.min() and ratio.max() < 1.05
    finally:
        eng.stop()


def test_a_stopped_mosaic_goes_on_where_it_was(tmp_path):
    sky, mount, cam, eng = _rig("moon")
    sky.optics.focal_mm = 1700.0
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    sky.optics.goto_deg_s, sky.optics.goto_accel_deg_s2 = 10.0, 20.0
    cam.set_roi(cam.full_roi(2))
    try:
        logs = []
        s = MosaicSettings(frames_per_tile=2, settle_s=0.1, preview_frames=2, out_dir=str(tmp_path))
        run = MosaicRunner(eng, mount, cam.pixel_scale(1700.0), s, log_cb=logs.append)
        run.on_update = lambda: run.n_done == 3 and run.request_stop()
        run.start()
        run._thread.join(timeout=300)
        n = len(run.plan.tiles)
        assert run.state == "stopped" and len(run.missing()) == n - 3 and run.can_retake
        run.on_update = None
        cam.set_roi(Roi(0, 0, 640, 480, 2))  # not the picture the other tiles have
        run.retake()
        run._thread.join(timeout=300)
        assert run.state == "error" and "the picture is 640x480 px now" in logs[-1] and run.can_retake
        cam.set_roi(cam.full_roi(2))
        run.retake()
        run._thread.join(timeout=300)
        assert run.state == "done" and not run.missing(), logs[-5:]
        assert len(list(tmp_path.rglob("*.ser"))) == len([t for t in run.plan.tiles if t.file])
        assert len(list(tmp_path.rglob("*tiles.json"))) == 1
    finally:
        eng.stop()


def test_predict_tile_peaks_finds_the_brightest_tile():
    """A Moon that gets brighter to the right (+x): the right-most tiles are predicted brightest, and a tile
    with only a sliver of Moon is judged by its lit part."""
    from planetary_imager.control.mosaic import predict_tile_peaks

    plan = plan_mosaic(1800.0, 1.0, 600, 400, 0.25)

    def render_moon(px_to_sky, centre, shape):  # brightness = 1 + east (arcsec) / 1000 on the disk
        h, w = shape
        yy, xx = np.mgrid[0:h, 0:w].astype(float)
        e = px_to_sky[0, 0] * (xx - centre[0]) + px_to_sky[0, 1] * (yy - centre[1])
        n = px_to_sky[1, 0] * (xx - centre[0]) + px_to_sky[1, 1] * (yy - centre[1])
        return np.where(e * e + n * n <= 900.0 ** 2, 1.0 + e / 1000.0, 0.0)

    peaks = predict_tile_peaks(plan, render_moon, np.eye(2))  # map px = arcsec, x = east
    best = plan.tiles[int(np.argmax(peaks))]
    assert best.x == pytest.approx(max(t.x for t in plan.tiles), abs=5)  # (the two middle rows end 2 px apart)
    assert (peaks > 0).all()
    mirrored = predict_tile_peaks(plan, render_moon, np.diag([-1.0, 1.0]))  # east is -x on this sensor
    assert plan.tiles[int(np.argmax(mirrored))].x == pytest.approx(min(t.x for t in plan.tiles), abs=5)


@pytest.mark.parametrize("half", [False, True])
def test_plan_reaches_past_the_limb(half):
    """With a limb margin the tiles cover a ring past the limb (sunlit part, with a phase), so GoTo errors do
    not cut the limb off: at least half the margin all round (it gives way before it costs another tile)."""
    from planetary_imager.imaging.moon import MoonPhase, SkyOrientation, lit_mask

    R, tw, th, m = 1890 / 0.198 / 2, 3096, 2080, 0.15
    phase = MoonPhase(0.5, 90.0, 90.0, 1890.0, True) if half else None
    p = plan_mosaic(1890, 0.198, tw, th, 0.25, phase=phase, orientation=SkyOrientation(), limb_margin=m)
    a = np.linspace(0, 2 * np.pi, 720, endpoint=False)
    ring = (R + 0.45 * m * th) * np.column_stack([np.cos(a), np.sin(a)])  # (the margin may shrink to half)
    if half:  # only the sunlit side of the ring needs covering
        ring = ring[lit_mask(ring[:, 0] * R / np.hypot(*ring[0]), ring[:, 1] * R / np.hypot(*ring[0]), R, phase,
                             SkyOrientation())]
        assert len(ring) > 200
    covered = [any(abs(x - t.x) <= tw / 2 and abs(y - t.y) <= th / 2 for t in p.tiles) for x, y in ring]
    assert all(covered)
    assert len(p.tiles) >= len(plan_mosaic(1890, 0.198, tw, th, 0.25, phase=phase, orientation=SkyOrientation()).tiles)


def test_goto_calibration_survives_a_row_of_tiles():
    """Every measured GoTo improves the calibration. The tiles of a row all lie in one direction: fitted alone, they
    left the other direction 100 % wrong, and the first move to the next row could go anywhere."""
    rng = np.random.default_rng(2)
    a, r, err = math.radians(157), 100.0, 8.0  # the camera's angle; the calibration's moves and the GoTo error (arcsec)
    true = 2.5 * np.array([[math.cos(a), math.sin(a)], [-math.sin(a), math.cos(a)]])  # px per arcsec
    legs = [r * n * np.eye(2)[axis] for axis in (0, 1) for n in (1, -2, 2, -1)]
    worst = []
    for _ in range(50):
        cal = GotoCalibration.fit([(d, true @ (d + rng.normal(0, err, 2))) for d in legs])
        for _ in range(5):
            cmd = np.array(cal.command_for(np.array([-1000.0, 0.0]) + rng.normal(0, err * 2.5, 2)))
            cal.add_sample(cmd, true @ (cmd + rng.normal(0, err, 2)))
        worst.append(np.linalg.norm(np.linalg.solve(true, cal.G) - np.eye(2), 2))
    assert np.median(worst) < 0.05 and max(worst) < 0.12
    assert 5 < cal.goto_error < 12


def test_mosaic_calibration_measures_every_goto(tmp_path):
    sky, mount, cam, eng = _rig("moon", roi=Roi(0, 0, 1548, 1040, 2))
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.optics.pe_amplitude = 0.0
    tap = eng.add_tap(32)

    def field():  # the sensor's middle from the Moon's centre, binned px
        return (np.array([cam.info.max_width, cam.info.max_height]) / 2 - sky.object_sensor_pos(cam.info)) / 2

    try:
        s = MosaicSettings(settle_s=0.1, preview_frames=3, out_dir=str(tmp_path))
        run = MosaicRunner(eng, mount, cam.pixel_scale(sky.optics.focal_mm), s)
        assert np.hypot(*field()) < 10
        run._calibrate(tap)
        assert len(run.cal.samples) == 8
        assert 2 < run.cal.goto_error < 20  # (the simulated mount's: 8")
        assert np.hypot(*run.cal.G[:, 1]) * run.scale == pytest.approx(1.0, abs=0.08)
        # eight GoTos do not end where they began: without a plate solver the mosaic starts from where they did end
        assert math.dist(run._find_start(tap), field()) < 12  # binned px (5")
    finally:
        eng.stop()
