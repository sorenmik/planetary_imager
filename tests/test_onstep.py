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
