"""The Sky-Watcher motor-controller driver against the fake motor controller (UDP)."""
import random
import time
from datetime import timedelta

import numpy as np
import pytest

from planetary_imager.hardware.mount import MountError
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.hardware.sim.synscan_server import AZ_GTI, FakeSynScanServer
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


def _make(latitude=56.0, pier="E", **kw):
    sky = SimSky("jupiter")
    sky.latitude, sky.pier_side = latitude, pier
    sim = SimMount(sky, goto_error_arcsec=0)
    srv = FakeSynScanServer(sim, goto_deg_s=8.0, **kw).start()
    m = SkyWatcherMount.udp(srv.host, srv.port, latitude=sky.latitude, longitude=sky.longitude,
                            lst=sky.sidereal_time)
    m.connect()
    of_sim = sim.true_radec

    def true_radec(t=None):
        """Where the axes are now, and not at the server's last tick: on a busy computer that is a while ago, and the sky
        went on by 15" a second."""
        for _ in range(50):
            srv.advance()
            t0 = srv._t
            at = of_sim(t)
            if sky.clock() - t0 < 0.005:  # (not interrupted in between)
                break
        return at

    sim.true_radec = true_radec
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
        assert srv.init_done == [True, True]
        assert srv.axes[2].pos == pytest.approx(HOME + srv.cpr / 4, abs=2)
        assert m.get_radec()[1] == pytest.approx(90.0, abs=0.01)
    finally:
        m.disconnect()
        srv.close()


@pytest.mark.parametrize("latitude, hour_angle", [(56.0, -2.0), (56.0, 2.0), (-33.0, -2.0), (-33.0, 2.0)])
def test_a_mount_turned_by_hand(latitude, hour_angle):
    """Switched on, clutches open, turned to the planet by hand: the controller still believes that it looks at the pole.
    A move to the north went south then."""
    side = "W" if hour_angle < 0 else "E"  # (which side a telescope is on, as a rule)
    sky = SimSky("jupiter")
    sky.latitude, sky.pier_side = latitude, side
    sky.set_time(sky.now() + timedelta(hours=((hour_angle - sky.hour_angle() + 12) % 24 - 12) / 1.0027379))
    sim = SimMount(sky, goto_error_arcsec=0)
    srv = FakeSynScanServer(sim, goto_deg_s=8.0, initialised=False).start()
    m = SkyWatcherMount.udp(srv.host, srv.port, latitude=latitude, longitude=sky.longitude, lst=sky.sidereal_time)
    m.connect()

    def goto(d_ra, d_dec):
        ra, dec = sim.true_radec()
        m.goto_offset(d_ra, d_dec)
        m.wait_idle(timeout=10)
        ra2, dec2 = sim.true_radec()
        return ((ra2 - ra + 12) % 24 - 12) * 54000, (dec2 - dec) * 3600

    try:
        assert abs(m.get_radec()[1]) == pytest.approx(90, abs=0.1)
        # as far as it was told. North or south is not known yet, but a pulse goes the same way
        by = goto(300.0, 600.0)
        assert by[0] == pytest.approx(300, abs=3) and abs(by[1]) == pytest.approx(600, abs=3)
        dec = sim.true_radec()[1]
        m.pulse_guide("N", 200)
        time.sleep(0.3)
        assert (sim.true_radec()[1] - dec) * by[1] > 0
        ra, dec = sim.true_radec()  # now the planet is seen in the picture
        off, turned = m.points_at(ra, dec)
        assert off > 45 and turned == (by[1] < 0)
        assert m.points_at(ra, dec) is None  # nothing left to correct
        at, true = m.get_radec(), sim.true_radec()
        assert abs((at[0] - true[0] + 12) % 24 - 12) * 54000 < 5 and abs(at[1] - true[1]) * 3600 < 5
        assert goto(-300.0, 600.0) == (pytest.approx(-300, abs=3), pytest.approx(600, abs=3))
        dec = sim.true_radec()[1]
        m.move("S", "center")
        time.sleep(0.2)
        m.stop("S")
        assert sim.true_radec()[1] < dec
        with pytest.raises(MountError, match="refused a relative GoTo"):
            m.goto_offset(0.0, 6 * 3600.0)
    finally:
        m.disconnect()
        srv.close()


def test_a_rough_alignment_is_left_alone(sw):
    m, sim, _ = sw
    ra, dec = sim.true_radec()
    assert m.points_at(ra + 0.5, dec - 8.0) is None and m._by_hand == [0.0, 0.0]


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


SIDES = [(56.0, "E"), (56.0, "W"), (-33.0, "E"), (-33.0, "W")]


@pytest.mark.parametrize("latitude, pier", SIDES)
def test_the_buttons_and_pulses_go_where_they_say(latitude, pier):
    """On both sides of the pier, and of the equator: north is up in Dec, east is up in RA. (N and S were the wrong way
    round on one side.)"""
    m, sim, srv = _make(latitude, pier)

    def moved(start, end=None, wait=0.25):
        ra, dec = sim.true_radec()
        start()
        time.sleep(wait)
        if end is not None:
            end()
        ra2, dec2 = sim.true_radec()
        return ((ra2 - ra + 12) % 24 - 12) * 54000, (dec2 - dec) * 3600

    try:
        for d, axis, sign in (("N", 1, 1), ("S", 1, -1), ("E", 0, 1), ("W", 0, -1)):
            by = moved(lambda: m.move(d, "center"), lambda: m.stop(d))
            assert by[axis] * sign > 15 and abs(by[1 - axis]) < 1, (d, by)  # (8x sidereal: 30" in 0.25 s)
            by = moved(lambda: m.pulse_guide(d, 200), wait=0.4)
            assert by[axis] * sign > 0.7 and abs(by[1 - axis]) < 0.5, (d, by)  # (1.5")
    finally:
        m.disconnect()
        srv.close()


@pytest.mark.parametrize("latitude", [56.0, -33.0])
def test_north_is_the_same_all_around_the_pole(latitude):
    """The side is read from the Dec axis; a mount just switched on stands on the border between the two."""
    m, sim, srv = _make(latitude, initialised=False)
    ax, up = srv.axes[2], srv.cpr / 360.0 * (1 if latitude > 0 else -1)  # (seen from the south it is mirrored)
    home = HOME + srv.cpr / 4
    try:
        for off, north in ((0, 1), (2, 1), (-2, 1), (9, 1), (-60, 1), (9, 1), (60, -1), (9, -1), (-9, -1), (-30, 1)):
            ax.pos = home + off * up
            assert m._north() == north, off
    finally:
        m.disconnect()
        srv.close()


@pytest.mark.parametrize("direction", ["N", "S", "E", "W"])
def test_how_long_a_pulse_is(sw, direction):
    m, sim, srv = sw  # (on the east side of the pier: north counts down)

    def now():
        with srv._lock:
            srv.advance()
            return np.array([srv._t, srv.axes[1].pos, srv.axes[2].pos])

    start = now()
    m.pulse_guide(direction, 400)
    assert m.is_pulse_guiding() or now()[0] - start[0] > 0.4
    while m.is_pulse_guiding() and now()[0] - start[0] < 5:
        time.sleep(0.002)
    s, d_ra, d_dec = now() - start
    assert s < 1.5  # (0.4 s, and what a busy computer takes to send the commands)
    rate = srv.cpr / 86164.1  # steps per second at 1x sidereal
    d = {"N": -d_dec, "S": d_dec, "W": d_ra - rate * s, "E": rate * s - d_ra}[direction]  # (in RA minus the tracking)
    assert 0.5 * rate * 0.4 * 0.97 < d < 0.5 * rate * s * 1.03
    time.sleep(0.05)
    assert srv.axes[1].running and srv.axes[1].tracking_mode and not srv.axes[2].running


def test_tracking_off_and_moves(sw):
    m, sim, srv = sw
    m.set_tracking(False)
    time.sleep(0.05)
    assert not srv.axes[1].running
    m.set_tracking(True)
    assert srv.axes[1].running
    m.set_tracking_rate("lunar")
    m.move("E", "slew")  # against the tracking at 240x: a fast move backwards
    time.sleep(0.1)
    assert srv.axes[1].fast and srv.axes[1].ccw
    m.stop("E")
    time.sleep(0.8)
    assert srv.axes[1].running and srv.axes[1].tracking_mode and not srv.axes[1].fast


@pytest.mark.parametrize("tells_fast", [True, False])
@pytest.mark.parametrize("direction", ["E", "W"])
def test_it_tracks_the_right_way_after_a_fast_move(direction, tells_fast):
    """While an axis slows down, the mount says that it tracks, and no longer in which direction. Taken for the truth, it
    was only told a new speed: it did not stop, and went on the wrong way (seen on an AZ-GTi after a fast move east)."""
    m, sim, srv = _make(tells_fast=tells_fast)
    try:
        for end in (lambda: m.stop(direction), m.halt, lambda: m.pulse_guide(direction, 50)):
            m.move(direction, "slew")
            time.sleep(0.2)
            end()
            time.sleep(1.0)  # (half a second to stand still)
            ax = srv.axes[1]
            assert ax.running and ax.tracking_mode and not ax.ccw and not ax.fast
            ra, _ = sim.true_radec()
            time.sleep(0.3)
            assert abs((sim.true_radec()[0] - ra + 12) % 24 - 12) * 54000 < 0.5
    finally:
        m.disconnect()
        srv.close()


def test_a_move_right_after_a_stop_is_not_stopped(sw):
    """The stop before it still waits for the axis to stand still, to track again then."""
    m, sim, srv = sw
    m.move("E", "slew")
    time.sleep(0.2)
    m.halt()
    m.move("E", "slew")
    time.sleep(0.8)
    assert srv.axes[1].running and srv.axes[1].fast and srv.axes[1].ccw


def test_an_az_gti_on_a_wedge(monkeypatch):
    """It is made as an alt-az mount and says that it can be an equatorial one too; not how it is set up."""
    said = []
    monkeypatch.setattr("planetary_imager.hardware.synscan.tell", lambda text, **kw: said.append(text))
    m, sim, srv = _make(initialised=False, **AZ_GTI)
    try:
        assert m.product == "Sky-Watcher AZ-GTi (motor controller 3.16)" and m.get_alignment() == "eq"
        assert len(said) == 1 and "driven as an equatorial mount" in said[0]
        assert m.get_radec()[1] == pytest.approx(90.0, abs=0.01)
        rate = srv.cpr / 86164.1
        for d, axis, sign in (("W", 1, 1), ("E", 1, -1), ("N", 2, None), ("S", 2, None)):
            at = srv.axes[axis].pos
            m.move(d, "slew")
            time.sleep(0.3)
            m.stop(d)
            by = (srv.axes[axis].pos - at) / rate
            assert abs(by) > 50 and (sign is None or by * sign > 0), (d, by)
            time.sleep(0.7)
            assert srv.axes[1].running and not srv.axes[1].ccw and not srv.axes[2].running
    finally:
        m.disconnect()
        srv.close()


def test_a_mount_that_is_only_alt_az_is_refused():
    sky = SimSky("jupiter")
    sim = SimMount(sky)
    srv = FakeSynScanServer(sim, mount_code=0x90).start()
    m = SkyWatcherMount.udp(srv.host, srv.port)
    try:
        with pytest.raises(MountError, match="Dobson is an alt-az"):
            m.connect()
    finally:
        srv.close()
