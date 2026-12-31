"""The Sky-Watcher alt-az driver (an AZ-GTi on a level tripod) against the fake motor controller."""
import random
import time
from datetime import timedelta

import pytest

from planetary_imager.control.field import altitude
from planetary_imager.hardware import connections
from planetary_imager.hardware.mount import MountError
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.hardware.sim.synscan_server import AZ_GTI, FakeSynScanServer
from planetary_imager.hardware.synscan import HOME, SkyWatcherMount
from planetary_imager.hardware.synscan_altaz import SkyWatcherAltAzMount, altaz_of, radec_of, sky_rates, wrap180

STEP = 360 * 3600 / AZ_GTI["cpr"]  # arcsec


# ------------------------------------------------------------------ the sky and the axes
def test_there_and_back():
    rng = random.Random(4)
    for _ in range(300):
        ra, dec, lst, lat = rng.uniform(0, 24), rng.uniform(-89, 89), rng.uniform(0, 24), rng.uniform(-80, 80)
        az, alt = altaz_of(ra, dec, lst, lat)
        assert alt == pytest.approx(altitude((lst - ra + 12) % 24 - 12, dec, lat), abs=1e-6)
        for a, h in ((az, alt), (az + 180, 180 - alt)):  # (also over the top)
            r2, d2 = radec_of(a, h, lst, lat)
            assert abs((r2 - ra + 12) % 24 - 12) < 1e-7 and d2 == pytest.approx(dec, abs=1e-6)


def test_the_compass():
    assert altaz_of(6.0, 0.0, 0.0, 56.0) == (pytest.approx(90), pytest.approx(0, abs=1e-9))  # rising in the east
    assert altaz_of(0.0, 0.0, 0.0, 56.0) == (pytest.approx(180), pytest.approx(34))
    assert altaz_of(0.0, 0.0, 0.0, -33.0) == (pytest.approx(0, abs=1e-6), pytest.approx(57))
    assert altaz_of(18.0, 0.0, 0.0, 56.0)[0] == pytest.approx(270)


def test_how_fast_the_sky_moves():
    rng = random.Random(5)
    for _ in range(200):
        ra, dec, lat = rng.uniform(0, 24), rng.uniform(-70, 70), rng.uniform(-60, 60)
        (a0, h0), (a1, h1), (a, h) = (altaz_of(ra, dec, t, lat) for t in (4.999, 5.001, 5.0))
        if abs(h) > 85:
            continue
        az, alt = sky_rates(a, h, lat)
        assert az == pytest.approx(wrap180(a1 - a0) / 0.03, rel=0.01, abs=0.01)
        assert alt == pytest.approx((h1 - h0) / 0.03, rel=0.01, abs=0.01)


# ------------------------------------------------------------------ the mount
class Rig:
    def __init__(self, hour_angle=-2.0, latitude=56.0, mount=SkyWatcherAltAzMount, connect=True, **kw):
        self.sky = sky = SimSky("jupiter")
        sky.mount_type, sky.latitude = "altaz", latitude
        sky.set_time(sky.now() + timedelta(hours=((hour_angle - sky.hour_angle() + 12) % 24 - 12) / 1.0027379))
        self.sim = SimMount(sky, goto_error_arcsec=0)
        self.srv = FakeSynScanServer(self.sim, goto_deg_s=8.0, altaz=True, **{**AZ_GTI, **kw}).start()
        self.m = mount.udp(self.srv.host, self.srv.port, latitude=latitude, longitude=sky.longitude,
                           lst=sky.sidereal_time)
        if connect:
            self.m.connect()

    def close(self):
        self.m.disconnect()
        self.srv.close()

    def radec(self):
        """Where the telescope really looks, now (not at the server's last tick)."""
        for _ in range(50):
            self.srv.advance()
            t0 = self.srv._t
            at = self.sim.true_radec()
            if self.sky.clock() - t0 < 0.005:
                break
        return at

    def moved(self, since):
        """(RA, Dec) in coordinate arcsec."""
        ra, dec = self.radec()
        return ((ra - since[0] + 12) % 24 - 12) * 54000, (dec - since[1]) * 3600

    def axes(self):
        """Azimuth and altitude of the axes, arcsec."""
        self.srv.advance()
        return [(ax.pos - HOME) * STEP for ax in self.srv.axes.values()]

    def base(self):
        """What the sky does in azimuth and altitude, arcsec/s."""
        return [r * 15.041 for r in sky_rates(*altaz_of(*self.radec(), self.sky.sidereal_time(), self.sky.latitude),
                                              self.sky.latitude)]


@pytest.fixture
def rig():
    r = Rig()
    yield r
    r.close()


def _holds(r, seconds=1.5, within=2.0):
    """The telescope stays on its place in the sky."""
    at = r.radec()
    time.sleep(seconds)
    by = r.moved(at)
    assert abs(by[0]) < within and abs(by[1]) < within, by


@pytest.mark.parametrize("latitude, hour_angle", [(56.0, -2.0), (56.0, 3.0), (56.0, 0.0), (-33.0, -2.0), (-33.0, 3.0)])
def test_it_follows_the_sky(latitude, hour_angle):
    r = Rig(hour_angle, latitude)
    try:
        assert r.m.product == "Sky-Watcher AZ-GTi (motor controller 3.16)" and r.m.get_alignment() == "altaz"
        ra, dec = r.m.get_radec()
        assert abs((ra - r.radec()[0] + 12) % 24 - 12) * 54000 < 3 and abs(dec - r.radec()[1]) * 3600 < 3
        time.sleep(0.3)
        _holds(r, 2.5)
        assert r.srv.axes[1].running  # (with tracking off the sky would have gone 37")
    finally:
        r.close()


def test_just_switched_on_it_is_level_and_points_north(monkeypatch):
    said = []
    monkeypatch.setattr("planetary_imager.hardware.synscan_altaz.tell", lambda text, **kw: said.append(text))
    r = Rig(initialised=False)
    try:
        assert r.srv.init_done == [True, True] and len(said) == 1 and "level, and pointing north" in said[0]
        _, az, alt = r.m._where()
        assert abs(wrap180(az)) < 0.01 and abs(alt) < 0.01
        # the telescope was turned to the planet by hand, and now the planet is in the picture
        off, turned = r.m.points_at(*r.radec())
        assert off > 20 and turned is False
        assert r.m.points_at(*r.radec()) is None  # nothing left to correct
        time.sleep(0.6)
        _holds(r)
        by = r.moved(r.m.get_radec())
        assert abs(by[0]) < 3 and abs(by[1]) < 3
    finally:
        r.close()


def test_the_buttons_turn_the_axes(rig):
    for d, axis, sign in (("N", 1, 1), ("S", 1, -1), ("W", 0, 1), ("E", 0, -1)):
        for rate, least in (("center", 0.25 * 7 * 15), ("slew", 0.25 * 200 * 15)):
            a, t = rig.axes(), time.monotonic()
            rig.m.move(d, rate)
            time.sleep(0.25)
            rig.m.stop(d)
            b, t = rig.axes(), time.monotonic() - t
            by = [b[i] - a[i] - rig.base()[i] * t for i in (0, 1)]
            assert by[axis] * sign > least and abs(by[1 - axis]) < 5, (d, rate, by)  # (the other one goes on)
            time.sleep(0.7)
            _holds(rig, 0.5)


@pytest.mark.parametrize("direction", ["N", "S", "E", "W"])
def test_pulses_turn_the_axes_too(rig, direction):
    axis, sign = {"N": (1, 1), "S": (1, -1), "W": (0, 1), "E": (0, -1)}[direction]
    time.sleep(0.6)
    a, t = rig.axes(), time.monotonic()
    rig.m.pulse_guide(direction, 1000)
    while rig.m.is_pulse_guiding():
        time.sleep(0.005)
    b, t = rig.axes(), time.monotonic() - t
    by = [b[i] - a[i] - rig.base()[i] * t for i in (0, 1)]
    assert by[axis] * sign == pytest.approx(7.52 * t, abs=1.5) and abs(by[1 - axis]) < 1.3, by
    _holds(rig, 1.2)  # and it stays there


def test_goto(rig):
    for d_ra, d_dec in ((600.0, -1200.0), (-7200.0, 3600.0)):
        at = rig.radec()
        rig.m.goto_offset(d_ra, d_dec)
        assert rig.m.is_slewing()
        rig.m.wait_idle(timeout=20)
        by = rig.moved(at)
        assert by == (pytest.approx(d_ra, abs=8), pytest.approx(d_dec, abs=8))
        time.sleep(3.0)  # (it makes up for the rest while it follows the sky)
        by = rig.moved(at)
        assert by == (pytest.approx(d_ra, abs=2.5), pytest.approx(d_dec, abs=2.5))
    with pytest.raises(MountError, match="refused a relative GoTo"):
        rig.m.goto_offset(0.0, 6 * 3600.0)


def test_the_short_way_round():
    """North is where the azimuth starts again."""
    r = Rig()
    try:
        r.m.set_tracking(False)
        lst = r.sky.sidereal_time()
        for az in (358.0, 3.0, 357.0):
            a = r.axes()[0]
            r.m.goto(*radec_of(az, 50.0, r.sky.sidereal_time(), 56.0))
            r.m.wait_idle(timeout=60)
            r.m.set_tracking(False)
            assert abs(r.axes()[0] - a) / 3600 < 181
        assert abs(r.axes()[0] - a) / 3600 == pytest.approx(6.0, abs=0.1) and lst is not None
    finally:
        r.close()


def test_stopping_a_goto_and_a_fast_move(rig):
    rig.m.goto_offset(0.0, 4 * 3600.0)
    time.sleep(0.2)
    assert rig.m.halt() is None
    time.sleep(1.2)
    assert not rig.m.is_slewing()
    _holds(rig, 0.5)
    for d in "EWSN":
        rig.m.move(d, "slew")
        time.sleep(0.2)
        assert rig.m.halt() is None
        time.sleep(1.2)
        _holds(rig, 0.5)


def test_tracking_off_and_the_moon(rig):
    rig.m.set_tracking(False)
    time.sleep(0.1)
    assert rig.m.get_tracking() is False and not any(a.running for a in rig.srv.axes.values())
    at, t = rig.radec(), time.monotonic()
    time.sleep(1.0)
    assert not any(a.running for a in rig.srv.axes.values())
    assert rig.moved(at)[0] == pytest.approx(15.04 * (time.monotonic() - t), abs=1.0)
    rig.m.set_tracking(True)
    rig.m.set_tracking_rate("lunar")
    time.sleep(0.6)
    at, t = rig.radec(), time.monotonic()
    time.sleep(6.0)
    assert rig.moved(at)[0] == pytest.approx((1 - 14.511415 / 15.041067) * 15.04 * (time.monotonic() - t), abs=2.0)


def test_turned_by_hand_with_encoders(rig):
    """An AZ-GTi notices that the telescope is turned with the clutches open. It stays there."""
    with rig.srv._lock:
        rig.srv.axes[1].pos += 5.0 / 360 * rig.srv.cpr
    time.sleep(0.7)
    _holds(rig)


def test_nothing_turns_after_a_disconnect(rig):
    rig.m.goto_offset(0.0, 4 * 3600.0)
    time.sleep(0.2)
    rig.m.disconnect()
    time.sleep(0.7)
    assert not any(a.running for a in rig.srv.axes.values())
    a = rig.axes()
    time.sleep(0.7)
    assert rig.axes() == a
    rig.m.connect()  # and it can be connected again
    time.sleep(0.5)
    _holds(rig)


def _until(what, seconds=20.0):
    t0 = time.monotonic()
    while not what():
        assert time.monotonic() - t0 < seconds
        time.sleep(0.05)


def _breaks(rig, monkeypatch, cuts):
    """No answer to anything any more, from the first command on for which cuts(command) is true, until the warning came."""
    said, gone = [], []
    monkeypatch.setattr("planetary_imager.hardware.synscan_altaz.tell", lambda text, **kw: said.append(text))
    real, command = rig.srv.handle, rig.m.command

    def handle(raw):
        if gone or cuts(raw):
            gone.append(raw)
            return None
        return real(raw)

    monkeypatch.setattr(rig.m, "command", lambda cmd, axis, data="", timeout=1.5: command(
        cmd, axis, data, 0.1 if gone or cuts(f":{cmd}{axis}") else timeout))
    rig.srv.handle = handle
    if rig.m._t is None:
        rig.m.connect()
        said.clear()  # (what it says about the type of the mount)
    at = rig.radec()
    _until(lambda: said)
    assert len(said) == 1 and "does not follow the sky exactly any more" in said[0]
    return at, lambda: setattr(rig.srv, "handle", real)


def test_the_connection_is_lost(rig, monkeypatch):
    """The axes go on as they were told last, and nothing is lost."""
    _until(lambda: all(a.running for a in rig.srv.axes.values()))  # (it follows the sky)
    at, answers_again = _breaks(rig, monkeypatch, lambda raw: True)
    answers_again()
    time.sleep(1.5)
    _holds(rig)
    assert max(map(abs, rig.moved(at))) < 3


def test_the_connection_is_lost_while_an_axis_stands(monkeypatch):
    """It breaks before the axes were started: the sky goes on without them. Then the telescope goes back to its place."""
    r = Rig(connect=False)
    try:
        at, answers_again = _breaks(r, monkeypatch, lambda raw: raw.startswith(":J1"))
        assert not any(a.running for a in r.srv.axes.values()) and max(map(abs, r.moved(at))) > 10
        answers_again()
        _until(lambda: max(map(abs, r.moved(at))) < 3)  # (some 7 s: CATCH_UP_S)
        _holds(r)
    finally:
        r.close()


def test_the_site_is_corrected(rig):
    rig.m.set_site(20.0, 10.0)
    assert (rig.m.get_latitude(), rig.m.get_longitude()) == (20.0, 10.0)


# ------------------------------------------------------------------ which driver
@pytest.mark.parametrize("cls, code, says", [(SkyWatcherAltAzMount, 0x23, "EQ6-R is an equatorial mount"),
                                             (SkyWatcherMount, 0x90, "Dobson is an alt-az mount")])
def test_the_type_does_not_fit(cls, code, says):
    r = Rig(mount=cls, connect=False, mount_code=code, features=0)
    try:
        with pytest.raises(MountError, match=says):
            r.m.connect()
    finally:
        r.srv.close()


def test_the_type_on_the_mount_tab_decides():
    p = connections.KINDS["Sky-Watcher"].defaults
    for params in ({**p, "link": "udp"}, {**p, "port": "COM4"}):
        assert type(connections.make_mount("Sky-Watcher", params, mount_type="eq")[0]) is SkyWatcherMount
        m = connections.make_mount("Sky-Watcher", params, mount_type="altaz", latitude=-33.0, longitude=151.0)[0]
        assert type(m) is SkyWatcherAltAzMount and (m.get_latitude(), m.get_longitude()) == (-33.0, 151.0)
