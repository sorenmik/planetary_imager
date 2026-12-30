import math
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from planetary_imager.capture.engine import CaptureEngine
from planetary_imager.control.field import (Orientation, SkyAngle, field_rotation_rate, north_angle_of, north_lines,
                                            parallactic_angle, rotate_sky, sensor_turn, wrap180)
from planetary_imager.control.guiding import (Calibration, DiskSource, LockOn, LockSettings, average_position,
                                              calibrate)
from planetary_imager.control.mosaic import MosaicRunner, highpass
from planetary_imager.hardware.camera import Roi
from planetary_imager.hardware.lx200 import MeadeMount
from planetary_imager.hardware.onstep import OnStepMount
from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.onstep_server import FakeLx200Server, FakeOnStepServer
from planetary_imager.hardware.sim.synscan_server import AZ_GTI, FakeSynScanServer
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.hardware.synscan_altaz import SkyWatcherAltAzMount
from planetary_imager.imaging.moon import SkyOrientation


def _at_hour_angle(sky: SimSky, ha_h: float) -> None:
    """Move the simulated clock so the target is at this hour angle, always near the same fixed moment: from the
    real time, two angles an hour apart could land on different days, with a different Moon."""
    sky.set_time(datetime(2026, 12, 21, 20, tzinfo=timezone.utc))
    d = (ha_h - sky.hour_angle() + 12) % 24 - 12
    sky.set_time(sky.now() + timedelta(hours=d / 1.0027379))


def test_parallactic_angle():
    assert parallactic_angle(0.0, 20.0, 56.0) == pytest.approx(0.0, abs=1e-9)
    assert parallactic_angle(2.0, 20.0, 56.0) > 0 > parallactic_angle(-2.0, 20.0, 56.0)
    assert parallactic_angle(2.0, 20.0, 56.0) == pytest.approx(-parallactic_angle(-2.0, 20.0, 56.0))
    # south of the zenith on the meridian the field turns fastest; 15°/h * cos(lat) / cos(alt) there
    alt = 90 - (56.0 - 20.0)
    assert abs(field_rotation_rate(0.0, 20.0, 56.0)) == pytest.approx(15.04 * math.cos(math.radians(56)) /
                                                                 math.cos(math.radians(alt)), rel=0.01)


@pytest.mark.parametrize("cam_angle", [0.0, 23.0, 140.0])
def test_sim_sky_turns_as_the_compensation_assumes(cam_angle):
    sky = SimSky("jupiter", seed=1)
    sky.optics.camera_angle_deg = cam_angle
    cam = SimCamera(sky, realtime=False)
    sky.mount_type = "altaz"
    _at_hour_angle(sky, -2.0)
    a0, m0 = sky.field_angle(), np.linalg.inv(sky.sensor_to_sky_matrix(cam.info))  # sky -> sensor
    _at_hour_angle(sky, 1.5)
    a1, m1 = sky.field_angle(), np.linalg.inv(sky.sensor_to_sky_matrix(cam.info))
    assert abs(wrap180(a1 - a0)) > 30
    assert np.allclose(m1, rotate_sky(m0, a1 - a0), atol=1e-9)
    # equatorial: only a meridian flip turns it, by 180°
    sky.mount_type = "eq"
    m0 = np.linalg.inv(sky.sensor_to_sky_matrix(cam.info))
    _at_hour_angle(sky, 3.0)
    assert np.allclose(np.linalg.inv(sky.sensor_to_sky_matrix(cam.info)), m0)
    sky.flip()
    assert np.allclose(np.linalg.inv(sky.sensor_to_sky_matrix(cam.info)), rotate_sky(m0, 180.0), atol=1e-9)


def test_where_north_was_in_a_file():
    """The lines of the .txt against the simulated camera's real orientation at the file's first and last frame."""
    sky = SimSky("jupiter", seed=1)
    sky.optics.camera_angle_deg = 140.0
    cam, m = SimCamera(sky, realtime=False), SimMount(sky)
    m.connect()
    sky.mount_type = "altaz"
    _at_hour_angle(sky, 0.5)  # (near the meridian the sky turns fast)
    m.reset_to(*sky.target_radec())

    def real(ago_s=0.0):
        sky.set_time(sky.now() - timedelta(seconds=ago_s))
        try:
            return sky.sensor_to_sky_matrix(cam.info)
        finally:
            sky.set_time(sky.now() + timedelta(seconds=ago_s))

    now = time.time()
    first, last = north_angle_of(real(600)), north_angle_of(real(120))
    assert abs(wrap180(last - first)) > 1.5
    for known_since in (0, 300):  # (the Moon's last plate solve can be older than the recording's end)
        o = Orientation(real(known_since), "plate solve", now - known_since)
        lines = north_lines(o, SkyAngle(m, "altaz"), now - 600, now - 120)
        assert lines["MountType"] == "altaz" and lines["NorthFrom"] == "plate solve"
        assert lines["Mirrored"] == "True"  # (east is to the right of north in the simulated camera)
        assert abs(wrap180(float(lines["NorthAtStart_deg"]) - first)) < 0.05
        assert abs(wrap180(float(lines["NorthAtEnd_deg"]) - last)) < 0.05
    # an equatorial mount's camera turns with the sky, also when the mount does not tell its pier side
    for silent in (False, True):
        if silent:
            m.get_pier_side = lambda: None
        lines = north_lines(o, SkyAngle(m, "eq"), now - 600, now - 120)
        assert lines["MountType"] == "eq" and lines["NorthAtStart_deg"] == lines["NorthAtEnd_deg"]
    # nobody knows whether the sky turned: an alt-az mount that does not tell the time, or no mount
    m.get_sidereal_time = lambda: None
    lines = north_lines(o, SkyAngle(m, "altaz"), now - 600, now - 120)
    assert "NorthAtStart_deg" in lines and "NorthAtEnd_deg" not in lines
    lines = north_lines(o, None, now - 600, now - 120)
    assert "NorthAtStart_deg" in lines and not {"NorthAtEnd_deg", "MountType"} & set(lines)


def test_a_meridian_flip_during_a_recording(monkeypatch):
    """Both ends had the angle after the flip: a stacking program could not know that half the frames are upside down."""
    from planetary_imager.control import field

    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(field, "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now))
    m = SimpleNamespace(side="E", get_pier_side=lambda: m.side)
    sky = SkyAngle(m, "eq")
    for clock.now, m.side in ((1000.0, "E"), (1100.0, "E"), (1160.0, "W"), (1300.0, "W")):
        sky.read()
    assert [sky.at(t) for t in (0.0, 1100.0, 1159.0, 1160.0, 1300.0)] == [0.0, 0.0, 0.0, 180.0, 180.0]
    up, down = np.diag([-1.0, -1.0]), np.diag([1.0, 1.0])  # north is up on the picture before it, and down after it
    for t, how in ((1300.0, down), (0.0, up)):
        lines = north_lines(Orientation(how, "calibration", t), sky, 1100.0, 1250.0)
        assert (lines["NorthAtStart_deg"], lines["NorthAtEnd_deg"], lines["TurnedOver_s"]) == ("0.00", "180.00", "60.0")
    for first, last in ((1000.0, 1159.0), (1161.0, 1300.0)):  # before it, and after it
        lines = north_lines(Orientation(down, "calibration", 1300.0), sky, first, last)
        assert lines["NorthAtStart_deg"] == lines["NorthAtEnd_deg"] and "TurnedOver_s" not in lines
    m.side = None  # (a mount that does not tell)
    assert SkyAngle(m, "eq").turned_over(0.0, 2000.0) is None


def test_onstep_reports_time_site_and_pier_side():
    sky = SimSky("jupiter", seed=1)
    srv = FakeOnStepServer(SimMount(sky)).start()
    m = OnStepMount.tcp(srv.host, srv.port)
    m.connect()
    try:
        assert abs(wrap180((m.get_sidereal_time() - sky.sidereal_time()) * 15)) < 0.02
        assert m.get_latitude() == pytest.approx(56.0)
        assert m.get_pier_side() == "E"
        sky.flip()
        assert m.get_pier_side() == "W"
        assert SkyAngle(m, "eq").read() == 180.0
        sky.mount_type = "altaz"
        assert m.get_pier_side() is None
        a = SkyAngle(m, "altaz").read()
        assert a == pytest.approx(sky.field_angle(), abs=0.2)
    finally:
        m.disconnect()
        srv.close()


def test_a_mount_that_does_not_tell_its_pier_side():
    """A Meade: the calibration is not turned, but one from the other side of the meridian is known as such."""
    sky = SimSky("jupiter", seed=1)
    sim = SimMount(sky)
    sim.connect()
    srv = FakeLx200Server(sim, dialect="meade").start()
    m = MeadeMount.tcp(srv.host, srv.port)
    m.connect()
    try:
        sa = SkyAngle(m, "eq", max_age_s=0.0)
        cals = {}
        for ha, where in ((-2.0, "east"), (1.5, "west")):
            _at_hour_angle(sky, ha)
            assert sa.read() is None and sa.pier_side is None and sa.meridian == where
            cals[where] = Calibration(np.eye(2), sa.read(), sa.meridian)
        assert cals["east"].other_side(sa) and not cals["west"].other_side(sa)
        assert cals["east"].at(sa.read()).other_side(sa)
        assert not Calibration(np.eye(2)).other_side(sa)  # (saved by an older version: not known)
        sa.mount_type = "altaz"
        sa.read()
        assert sa.meridian is None and not cals["east"].other_side(sa)
    finally:
        m.disconnect()
        srv.close()
    # one that tells: the calibration is turned, no new one is needed
    sa = SkyAngle(sim, "eq", max_age_s=0.0)
    assert sa.read() == 0.0 and sa.pier_side == "E" and sa.meridian is None
    assert not cals["east"].other_side(sa)


class RawDecMount(SimMount):
    """A Celestron through INDI, for one: "north" is always the same way round for the Dec motor, so after a meridian
    flip it is south. And it does not say so."""
    dec_follows_sky = None

    def pulse_guide(self, direction, ms):
        if self.sky.pier_side == "W":
            direction = {"N": "S", "S": "N"}.get(direction, direction)
        super().pulse_guide(direction, ms)


class SilentMount(SimMount):
    """North stays north, but that is not known either."""
    dec_follows_sky = None


@pytest.mark.parametrize("kind, follows", [(RawDecMount, False), (SilentMount, True)])
def test_lock_on_after_a_flip_with_a_mount_not_known(kind, follows):
    """The first flip needs a new calibration, which tells what the mount does; after that the old one is turned right."""
    sky, _, cam, eng = _rig()
    mount = kind(sky, guide_rate=0.5)
    mount.connect()
    tap = eng.add_tap(32)
    target = (cam.info.max_width / 2 + 120, cam.info.max_height / 2 - 80)
    try:
        sa = SkyAngle(mount, "eq", max_age_s=0.0)
        assert sa.dec_follows is None
        cal = calibrate(mount, tap, DiskSource(), step_ms=1000, sky=sa)
        assert not cal.other_side(sa)
        sky.flip()
        assert cal.other_side(sa) and cal.flip_unknown(sa)
        n = len(mount.commands)
        lock = LockOn(eng, mount, cal, DiskSource(), target, LockSettings(interval_s=0.3), sky=sa)
        lock.start()  # (as a lock that was running when the mount flipped)
        lock._thread.join(20)
        assert lock.state == "let go" and "Calibrate again" in lock.why and len(mount.commands) == n
        fresh = calibrate(mount, tap, DiskSource(), step_ms=1000, sky=sa)
        assert fresh.dec_follows(cal) is follows and cal.dec_follows(fresh) is follows
        sa.dec_follows = follows
        assert not cal.other_side(sa)
        now = cal.for_pulses(sa).J / np.hypot(*cal.J)
        assert (np.sum(now * fresh.J / np.hypot(*fresh.J), axis=0) > 0.99).all()
        lock = LockOn(eng, mount, cal, DiskSource(), target, LockSettings(interval_s=0.3), sky=sa)
        lock.start()
        t0 = time.time()
        while lock.state != "locked" and lock.active and time.time() - t0 < 40:
            time.sleep(0.1)
        assert lock.state == "locked", (lock.state, lock.why)
        lock.stop()
    finally:
        eng.stop()


@pytest.mark.parametrize("side", ["E", "W"])
def test_gotos_go_north_when_the_pulses_do_not(side):
    """A GoTo up in Dec goes north on both sides of the pier; the north pulses of this mount go south on one of them. The
    mount's own Dec tells it during the calibration, and so does a plate solve."""
    sky, _, cam, eng = _rig()
    mount = RawDecMount(sky, guide_rate=0.5, goto_error_arcsec=0.0)
    mount.connect()
    tap = eng.add_tap(32)
    try:
        if side == "W":
            sky.flip()
        sa = SkyAngle(mount, "eq", max_age_s=0.0)
        said = []
        cal = calibrate(mount, tap, DiskSource(), step_ms=1000, sky=sa, log_cb=said.append)
        assert cal.north is (side == "E")
        assert any("north pulses go south" in s for s in said) is (side == "W")
        _, dec = mount.get_radec()
        scale = np.eye(2) * sky.pixel_scale(cam.info)
        want = np.array([90.0, -70.0])  # px

        def goes(ways: np.ndarray) -> np.ndarray:
            p0 = np.array(sky.object_sensor_pos(cam.info))
            cmd = np.linalg.solve(ways, want)
            mount.goto_offset(*cmd)
            mount.wait_idle(timeout=20)
            went = np.array(sky.object_sensor_pos(cam.info)) - p0
            mount.goto_offset(*-cmd)
            mount.wait_idle(timeout=20)
            return went

        for flip in (False, True):  # also with the calibration from the other side
            if flip:
                sky.flip()
            now, solved = cal.at(sa.read()), sky.sensor_to_sky_matrix(cam.info)
            for ways in (now.px_per_arcsec(scale, dec), now.px_per_arcsec(solved, dec, solved=True),
                         replace(now, north=None).px_per_arcsec(solved, dec, solved=True),
                         replace(now, north=not now.north).px_per_arcsec(solved, dec, solved=True)):
                assert math.dist(goes(ways), want) < 0.15 * np.hypot(*want), (flip, goes(ways))
        # a plate solve from before the flip says nothing: then the calibration's own answer counts
        assert now.north_is_up(-solved) is cal.north and replace(now, north=None).north_is_up(-solved) is None
    finally:
        eng.stop()


def test_the_calibration_in_sky_directions():
    """As the Moon labels, the mosaic and the Object view need it: else they would look for a mirrored Moon."""
    j = np.array([[0.03, 0.002], [0.001, -0.03]])
    assert np.allclose(Calibration(j, north=False).on_sky(), j * [1, -1])
    assert np.allclose(Calibration(j, north=True).on_sky(), j) and np.allclose(Calibration(j).on_sky(), j)
    assert Calibration(j, 0.0, north=False).at(180.0).north is False


@pytest.mark.parametrize("decs, north", [((10.0, 10.01, 10.0), True), ((10.0, 9.99, 10.0), False), ((10.0, 10.0, 10.0), None),
                                         ((10.0, 10.01, 10.02), None), ((10.0, None, 10.0), None),
                                         ((10.0, 10.0002, 10.0), None)])
def test_what_the_mounts_own_dec_tells(decs, north):
    from planetary_imager.control.guiding import _went_north

    assert _went_north(list(decs)) is north


def test_what_two_calibrations_tell_about_the_mount():
    east = Calibration(np.array([[0.03, 0.002], [0.001, 0.03]]), 0.0)
    assert Calibration(-east.J, 180.0).dec_follows(east) is True
    assert Calibration(east.J * [-1, 1], 180.0).dec_follows(east) is False
    assert Calibration(rotate_sky(-east.J, 20.0), 180.0).dec_follows(east) is True  # (the camera slipped a little)
    for angle, other in ((0.0, -east.J), (None, -east.J), (180.0, east.J), (180.0, rotate_sky(east.J, 90.0))):
        assert Calibration(other, angle).dec_follows(east) is None  # the same side, not told, or the camera was turned
    sky = SimSky("jupiter", seed=1)
    m = RawDecMount(sky)
    m.connect()
    sa = SkyAngle(m, "altaz", max_age_s=0.0)
    assert not Calibration(np.eye(2), 0.0).flipped(sa)  # field rotation is no flip


def _rig():
    sky = SimSky("jupiter", seed=5)
    sky.optics.focus_pos = sky.optics.best_focus
    # calm air: in 1" seeing the planet moves about while a calibration measures it, which is then off by about 2° (at times 5°)
    sky.optics.seeing_fwhm = 0.2
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    mount = SimMount(sky, guide_rate=0.5)
    mount.connect()
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 4000)
    cam.set_control("gain", 250)
    cam.set_roi(Roi(1048, 640, 1000, 800))
    eng = CaptureEngine(cam)
    eng.stabilizer.s.roi_keeper = False
    eng.start()
    tap = eng.add_tap()
    assert len(tap.frames(3, timeout=90)) == 3  # (the first picture takes a while: it draws the planet or the Moon)
    eng.remove_tap(tap)
    return sky, mount, cam, eng


@pytest.mark.parametrize("direction, ra, dec", [("N", 90, 94), ("S", -90, -94), ("E", 90, -62), ("W", -90, 63)])
def test_the_simulated_onstep_turns_its_axes_as_the_real_one(direction, ra, dec):
    """What 8 s of guide pulses did (arcsec) on an alt-az OnStep with firmware 5.1, at azimuth 270.6° and altitude 34.4°."""
    sky = SimSky("jupiter", seed=1)
    sky.mount_type, now = "altaz", [100.0]
    sky.clock = lambda: now[0]
    sim = SimMount(sky, guide_rate=1.0)
    sim.connect()
    FakeOnStepServer(sim)  # (what makes it an OnStep; not needed any further)
    sim.reset_to((sky.sidereal_time() - 4.64) % 24, 28.3)
    ra0, dec0 = sim.get_radec()
    sim.pulse_guide(direction, 8000)
    now[0] += 9.0
    ra1, dec1 = sim.get_radec()
    assert (ra1 - ra0) * 54000 == pytest.approx(ra, abs=4) and (dec1 - dec0) * 3600 == pytest.approx(dec, abs=4)


@pytest.mark.parametrize("kind", ["altaz", "eq", "onstep", "azgti"])
def test_calibration_follows_the_sky(kind):
    """After field rotation (alt-az) or a meridian flip (eq) the turned calibration matches a new one, and
    lock-on still brings the planet to the target. onstep, azgti: alt-az, and their guide pulses turn the axes (the driver
    of an AZ-GTi also makes it follow the sky)."""
    sky, mount, cam, eng = _rig()
    sky.mount_type = "eq" if kind == "eq" else "altaz"
    srv = None
    if kind == "onstep":
        srv = FakeOnStepServer(mount).start()
        mount = OnStepMount.tcp(srv.host, srv.port)
        mount.connect()
    _at_hour_angle(sky, -2.5)
    if kind == "azgti":
        srv = FakeSynScanServer(mount, altaz=True, **AZ_GTI).start()
        mount = SkyWatcherAltAzMount.udp(srv.host, srv.port, latitude=sky.latitude, longitude=sky.longitude,
                                         lst=sky.sidereal_time)
        mount.connect()
    tap = eng.add_tap(32)

    def off_the_sky(c: Calibration) -> np.ndarray:  # degrees, for east and north
        truth = -np.linalg.inv(sky.sensor_to_sky_matrix(cam.info))  # (the object goes the other way than the telescope)
        j = c.on_sky()
        return np.degrees(np.arccos(np.sum(j / np.hypot(*j) * truth / np.hypot(*truth), axis=0)))

    try:
        sa = SkyAngle(mount, sky.mount_type, max_age_s=0.0)
        cal = calibrate(mount, tap, DiskSource(), step_ms=1000, sky=sa)
        assert (off_the_sky(cal) < 3).all()
        if kind != "eq":
            _at_hour_angle(sky, 1.0)  # the field turns by tens of degrees
            if kind == "azgti":  # (the clock was put on: its axes stand somewhere else now)
                srv.turned_by_hand()
                assert mount.points_at(*srv.mount.true_radec())[0] > 20
                time.sleep(0.6)
        else:
            sky.flip()
        assert abs(cal.turned_by(sa.read())) > 30
        fresh = calibrate(mount, tap, DiskSource(), step_ms=1000, sky=sa)
        turned = cal.at(sa.read())
        assert abs(wrap180(turned.angle_deg - fresh.angle_deg)) < 3
        assert (off_the_sky(turned) < 3).all() and (off_the_sky(fresh) < 3).all()
        old, new = cal.for_pulses(sa).J, fresh.for_pulses(sa).J
        assert np.abs(old - new).max() < 0.07 * np.abs(new).max()
        # the old calibration, turned, holds the planet 120 px off the centre
        target = (cam.info.max_width / 2 + 120, cam.info.max_height / 2 - 80)
        lock = LockOn(eng, mount, cal, DiskSource(), target, LockSettings(interval_s=0.5), sky=sa)
        lock.start()
        t0 = time.time()
        while time.time() - t0 < 60 and math.dist(average_position(tap, DiskSource()), target) >= 10:
            time.sleep(0.5)
        lock.stop()
        assert math.dist(average_position(tap, DiskSource()), target) < 10
    finally:
        eng.stop()
        if srv is not None:
            mount.disconnect()
            srv.close()


def test_pulses_that_turn_the_axes():
    """Such pulses move the object the same way at any time, only in azimuth less the higher it stands."""
    sky = SimpleNamespace(mount_type="altaz", axis_pulses=True, dec_follows=True, cos_alt=0.8, angle=40.0,
                          read=lambda: sky.angle)
    axes = np.array([[0.02, 0.01], [-0.01, 0.025]]) * (0.8, 1.0)
    cal = Calibration(axes, 40.0, north=False).in_sky_directions(sky)
    assert cal.north is True and np.allclose(cal.for_pulses(sky).J, axes)
    for angle in (-70.0, None):  # None: the mount did not answer just now
        sky.angle, sky.cos_alt = angle, 0.4
        assert np.allclose(cal.for_pulses(sky).J, axes * (0.5, 1.0))
    # the sky's angle was not told at the calibration: it is good for the pulses all the same
    assert np.allclose(Calibration(axes).in_sky_directions(sky).for_pulses(sky).J, axes)
    sky.axis_pulses = False
    assert Calibration(axes, 40.0).in_sky_directions(sky).J is axes


def test_mosaic_turns_tiles_back():
    """A tile taken after the field turned is turned back to the calibration's orientation."""
    sky = SimSky("moon", seed=2)
    sky.MOON_RATE = 0.0  # it stands still between the pictures (3 px a second, a lot on a busy computer)
    sky.set_moon_lit(0.9, 90.0)
    sky.optics.seeing_fwhm = 0.5
    sky.optics.focus_pos = sky.optics.best_focus
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.mount_type = "altaz"
    cam = SimCamera(sky, realtime=False)
    cam.open()
    cam.set_control("exposure", 2500)
    cam.set_control("gain", 70)
    cam.set_roi(Roi(1048, 640, 1000, 800))
    cam.start()

    def grab():
        img = cam.read_frame(5000).data.astype(np.float32)
        return cv2.resize(img, (250, 200), interpolation=cv2.INTER_AREA)

    _at_hour_angle(sky, -1.0)
    a0 = sky.field_angle()
    ref = grab()
    m = np.linalg.inv(sky.sensor_to_sky_matrix(cam.info))  # sky -> sensor before
    orient = SkyOrientation.from_object_motion(-m[:, 0], -m[:, 1])
    _at_hour_angle(sky, 0.0)
    turned = grab()
    d = wrap180(sky.field_angle() - a0)
    assert abs(d) > 8
    def turned_back(angle):
        fake = SimpleNamespace(sky=SimpleNamespace(read=lambda: angle), _angle0=a0, rotation_deg=0.0,
                               orientation=orient, _say=lambda s: None)
        return MosaicRunner._derotate(fake, turned)

    def ncc(a, b, inner):  # high-pass: features, not the overall brightness
        a, b = highpass(a)[inner], highpass(b)[inner]
        a, b = a - a.mean(), b - b.mean()
        return float((a * b).sum() / math.sqrt((a * a).sum() * (b * b).sum()))

    back, valid = turned_back(a0 + d)
    wrong, _ = turned_back(a0 - d)
    inner = valid > 0.99
    good = ncc(back, ref, inner)
    # (the simulated Moon drifts a little between the grabs: the mosaic's shift matching takes care of that)
    assert good > 0.3
    assert good > ncc(wrong, ref, inner) + 0.2 and good > ncc(turned, ref, inner) + 0.2
    for dd in (-1.5, 1.5):  # the match is best at the calculated angle
        assert ncc(turned_back(a0 + d + dd)[0], ref, inner) < good
    # and the sensor matrix turns a point the way the simulator does
    k = sensor_turn(orient.east, orient.north, d)
    assert abs(math.degrees(math.atan2(k[1, 0], k[0, 0]))) == pytest.approx(abs(d), abs=0.5)
