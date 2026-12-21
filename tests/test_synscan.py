"""The Sky-Watcher motor-controller driver against the fake motor controller (UDP)."""
import random
import time

import pytest

from planetary_imager.hardware.mount import MountError
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.hardware.sim.synscan_server import FakeSynScanServer
from planetary_imager.hardware.synscan import (HOME, SkyWatcherMount, dec_le, enc24, model_radec,
                                               model_steps)


def test_hex_little_endian():
    assert enc24(0x123456) == "563412"
    assert dec_le("563412") == 0x123456
    assert dec_le("3412") == 0x1234
    with pytest.raises(MountError):
        dec_le("12G4")


@pytest.mark.parametrize("south", [False, True])
def test_model_round_trip(south):
    rng = random.Random(3)
    cpr = 9024000
    for _ in range(200):
        ra, dec, lst = rng.uniform(0, 24), rng.uniform(-89, 89), rng.uniform(0, 24)
        pier = rng.choice("EW")
        s_ra, s_dec = model_steps(ra, dec, pier, cpr, cpr, lst, south)
        r2, d2, p2 = model_radec(s_ra, s_dec, cpr, cpr, lst, south)
        assert abs((r2 - ra + 12) % 24 - 12) < 1e-9 and abs(d2 - dec) < 1e-9 and p2 == pier


def test_model_home_is_the_pole():
    ra, dec, pier = model_radec(HOME, HOME + 9024000 / 4, 9024000, 9024000, 5.0)
    assert dec == pytest.approx(90.0) and pier == "W"


def _make(**kw):
    sky = SimSky("jupiter")
    sim = SimMount(sky, goto_error_arcsec=0)
    srv = FakeSynScanServer(sim, goto_deg_s=8.0, **kw).start()
    m = SkyWatcherMount.udp(srv.host, srv.port, latitude=sky.latitude, longitude=sky.longitude,
                            lst=sky.sidereal_time)
    m.connect()
    return m, sim, srv


@pytest.fixture
def sw():
    m, sim, srv = _make()
    yield m, sim, srv
    m.disconnect()
    srv.close()


def test_connect_tracks_and_matches_the_sky(sw):
    m, sim, srv = sw
    assert m.product == "Sky-Watcher EQ6-R (motor controller 3.16)"
    assert m.get_pier_side() is None and m.get_alignment() == "eq"
    assert srv.axes[1].running and srv.axes[1].tracking_mode  # sidereal tracking started
    ra, dec = m.get_radec()
    tra, tdec = sim.true_radec()
    assert abs((ra - tra + 12) % 24 - 12) * 54000 < 2 and abs(dec - tdec) * 3600 < 2
    time.sleep(0.5)  # tracking holds the target
    tra2, tdec2 = sim.true_radec()
    assert abs((tra2 - tra + 12) % 24 - 12) * 54000 < 1.0 and abs(tdec2 - tdec) * 3600 < 0.5


def test_fresh_controller_is_set_up_at_home():
    m, sim, srv = _make(initialised=False)
    try:
        assert srv.init_done
        assert srv.axes[2].pos == pytest.approx(HOME + srv.cpr / 4, abs=2)
        assert m.get_radec()[1] == pytest.approx(90.0, abs=0.01)
    finally:
        m.disconnect()
        srv.close()


def test_goto_offset(sw):
    m, sim, _ = sw
    ra, dec = m.get_radec()
    tra, tdec = sim.true_radec()
    m.goto_offset(600.0, -1200.0)  # 600 coordinate arcsec east, 20' south
    assert m.is_slewing()
    m.wait_idle(timeout=20)
    ra2, dec2 = m.get_radec()
    assert ((ra2 - ra + 12) % 24 - 12) * 54000 == pytest.approx(600.0, abs=3)
    assert (dec2 - dec) * 3600 == pytest.approx(-1200.0, abs=3)
    tra2, tdec2 = sim.true_radec()  # the simulated sky moved the same way
    assert ((tra2 - tra + 12) % 24 - 12) * 54000 == pytest.approx(600.0, abs=3)
    assert (tdec2 - tdec) * 3600 == pytest.approx(-1200.0, abs=3)
    time.sleep(0.3)
    tra3, _ = sim.true_radec()
    assert abs((tra3 - tra2 + 12) % 24 - 12) * 54000 < 1.0  # tracking again


@pytest.mark.parametrize("direction", ["N", "S", "E", "W"])
def test_pulses_follow_the_model(sw, direction):
    """A pulse moves the model coordinates the way the EQMOD convention says (N: Dec counts up; W: faster RA)."""
    m, sim, srv = sw
    s0 = (srv.axes[1].pos, srv.axes[2].pos)
    m.pulse_guide(direction, 400)
    assert m.is_pulse_guiding()
    time.sleep(0.6)
    assert not m.is_pulse_guiding()
    rate = srv.cpr / 86164.1  # steps per second at 1x sidereal
    d_ra = srv.axes[1].pos - s0[0] - rate * 0.6  # minus the tracking
    d_dec = srv.axes[2].pos - s0[1]
    want = 0.5 * rate * 0.4
    if direction in "NS":
        assert d_dec == pytest.approx(want if direction == "N" else -want, rel=0.25)
    else:
        assert d_ra == pytest.approx(want if direction == "W" else -want, rel=0.25)
    assert srv.axes[1].running and srv.axes[1].tracking_mode and not srv.axes[2].running


def test_tracking_off_and_moves(sw):
    m, sim, srv = sw
    m.set_tracking(False)
    assert not srv.axes[1].running
    m.set_tracking(True)
    assert srv.axes[1].running
    m.set_tracking_rate("lunar")
    m.move("E", "slew")  # against the tracking at 240x: a fast move backwards
    time.sleep(0.1)
    assert srv.axes[1].fast and srv.axes[1].ccw
    m.stop("E")
    time.sleep(0.3)
    assert srv.axes[1].running and srv.axes[1].tracking_mode and not srv.axes[1].fast


def test_alt_az_refused():
    sky = SimSky("jupiter")
    sim = SimMount(sky)
    srv = FakeSynScanServer(sim, mount_code=0xA5).start()
    m = SkyWatcherMount.udp(srv.host, srv.port)
    try:
        with pytest.raises(MountError, match="alt-az"):
            m.connect()
    finally:
        srv.close()
