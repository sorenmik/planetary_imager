import time

import pytest

from conftest import check_pulse
from planetary_imager.hardware.mount import MountError
from planetary_imager.hardware.onstep import OnStepMount, format_dec, format_ra, parse_dec, parse_ra
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.onstep_server import FakeOnStepServer
from planetary_imager.hardware.sim.sky import SimSky


def test_format_parse():
    assert format_ra(5.5) == "05:30:00"
    assert format_dec(-12.5) == "-12*30:00"
    assert parse_ra("05:30:00#") == pytest.approx(5.5)
    assert parse_ra("05:30.5") == pytest.approx(5.5 + 0.5 / 60)
    assert parse_ra("05:30:00.5000") == pytest.approx(5.5 + 0.5 / 3600)
    assert parse_dec("-12*30:00") == pytest.approx(-12.5)
    assert parse_dec("+12*30") == pytest.approx(12.5)
    assert parse_dec("+12\xdf30:36") == pytest.approx(12.51)


@pytest.fixture
def onstep():
    sky = SimSky("jupiter")
    sim = SimMount(sky, goto_error_arcsec=0)
    srv = FakeOnStepServer(sim).start()
    m = OnStepMount.tcp(srv.host, srv.port)
    m.connect()
    yield m, sim, srv
    m.disconnect()
    srv.close()


def test_connect_and_coords(onstep):
    m, sim, _ = onstep
    assert m.product == "On-Step"
    ra, dec = m.get_radec()
    tra, tdec = sim.true_radec()
    assert abs(ra - tra) * 54000 < 16 and abs(dec - tdec) * 3600 < 2


def test_goto_and_slewing(onstep):
    m, sim, _ = onstep
    ra, dec = m.get_radec()
    m.goto(ra + 0.1, dec + 1.0)
    assert m.is_slewing()
    m.wait_idle(timeout=10)
    ra2, dec2 = m.get_radec()
    assert abs(ra2 - (ra + 0.1)) * 54000 < 20 and abs(dec2 - (dec + 1)) * 3600 < 2


def test_a_goto_has_ended_when_the_mount_takes_commands_again(onstep):
    """A real OnStep says "arrived" (:D#) while it still catches up with the sky, and refuses pulses and GoTos until then."""
    m, sim, srv = onstep
    srv.sync_s = 1.0
    ra, dec = m.get_radec()
    m.goto(ra, dec + 0.1)
    t0 = time.monotonic()
    while m.command(":D#", "hash"):
        assert time.monotonic() - t0 < 10
        time.sleep(0.02)
    assert m.is_slewing()
    with pytest.raises(MountError, match="refused"):
        m.goto(ra, dec)
    m.wait_idle(timeout=10)
    check_pulse(m, sim, "N", 400)
    m.goto(ra, dec)
    m.halt()  # (stopped halfway: the same)
    assert m.is_slewing()
    m.wait_idle(timeout=10)
    m.set_tracking(False)
    assert not sim.tracking


def test_pulse(onstep):
    m, sim, srv = onstep
    check_pulse(m, sim, "N", 400)
    assert "Mgn0400" in srv.log


def test_tracking_and_move(onstep):
    m, sim, srv = onstep
    m.set_tracking_rate("lunar")
    m.move("E", "center")
    time.sleep(0.05)
    m.stop()
    time.sleep(0.2)
    assert {"TL", "RC", "Me", "Q"} <= set(srv.log)


def test_a_refused_move_says_why(onstep):
    """After power-on a real OnStep does not move, and does not say so either, until it has tracked once."""
    m, sim, srv = onstep
    sim.set_tracking(False)
    srv.standby = True
    with pytest.raises(MountError, match="standby since it was switched on. Switch Tracking on"):
        m.move("N", "center")
    assert not any(sim._vel)
    m.set_tracking(True)
    m.move("N", "center")
    assert any(sim._vel)
    m.halt()
    srv.sync_s = 5.0
    m.goto(*m.get_radec())
    m.halt()
    with pytest.raises(MountError, match="the mount refused: it is still moving"):
        m.move("N", "center")
    with pytest.raises(MountError, match="goto refused: it is still moving"):
        m.goto(*m.get_radec())


def test_a_parked_mount_says_that_it_is_parked(onstep):
    """Tracking on, what helps in standby, is refused too. A real one was parked when it was switched on."""
    m, sim, srv = onstep
    sim.set_tracking(False)
    srv.parked = True
    for srv.standby in (True, False):
        for what in (lambda: m.move("N", "center"), lambda: m.set_tracking(True), lambda: m.goto(*m.get_radec())):
            with pytest.raises(MountError, match="refused.*: it is parked. Unpark it first"):
                what()
        assert not sim.tracking and not any(sim._vel) and not sim.is_slewing()
    m.set_tracking(False)
    srv.parked = False
    m.set_tracking(True)
    m.move("N", "center")
    assert sim.tracking and any(sim._vel)
    m.halt()


def test_a_version_that_does_not_tell_errors_is_asked_once(onstep, monkeypatch):
    """The wait for its answer would hold back the Stop of a short press on an arrow button."""
    m, sim, srv = onstep
    handle, asked = srv.handle, []
    monkeypatch.setattr(srv, "handle", lambda cmd: asked.append(cmd) if cmd == "GE" else handle(cmd))
    for _ in range(3):
        m.move("N", "center")
        assert m.get_radec() and any(sim._vel)
        m.stop("N")
    assert asked == ["GE"]


def test_goto_speed(onstep):
    """The GoTo speed preset (:SX93,n#) reaches the mount; a small move speeds up and slows down, so it takes
    about a second, and longer at a slower preset."""
    m, sim, srv = onstep
    srv.sync_s = 0.0

    def tile_move() -> float:
        t = time.monotonic()
        m.goto_offset(300.0, 0.0)  # a Moon mosaic tile step
        time.sleep(0.05)
        m.wait_idle(timeout=20)
        return time.monotonic() - t

    assert m.set_slew_speed(100) and sim.slew_percent == 100
    normal = tile_move()
    assert m.set_slew_speed(50) and sim.slew_percent == 50
    slow = tile_move()
    assert any(c.startswith("SX93,5") for c in srv.log)
    assert 0.5 < normal < 2.0
    assert slow > 1.5 * normal
    with pytest.raises(ValueError):
        m.set_slew_speed(60)
