"""The ZWO AM and Meade LX200 dialects against the fake LX200 server."""
import time

import pytest

from planetary_imager.hardware.lx200 import MeadeMount, ZwoAmMount, format_dec_low, format_ra_low, parse_dec, parse_ra
from planetary_imager.hardware.mount import MountError
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.onstep_server import FakeLx200Server
from planetary_imager.hardware.sim.sky import SimSky


def _make(dialect, cls):
    sky = SimSky("jupiter")
    sim = SimMount(sky, goto_error_arcsec=0)
    srv = FakeLx200Server(sim, dialect=dialect).start()
    m = cls.tcp(srv.host, srv.port)
    m.connect()
    return m, sim, srv


@pytest.fixture
def zwo():
    m, sim, srv = _make("zwo", ZwoAmMount)
    yield m, sim, srv
    m.disconnect()
    srv.close()


@pytest.fixture
def meade():
    m, sim, srv = _make("meade", MeadeMount)
    yield m, sim, srv
    m.disconnect()
    srv.close()


def test_low_precision_format():
    assert format_ra_low(5.5 + 0.55 / 60) == "05:30.6"
    assert format_dec_low(-12.5) == "-12*30"
    assert parse_ra("05:30.6") == pytest.approx(5.5 + 0.6 / 60)


def test_zwo_identify_and_coords(zwo):
    m, sim, _ = zwo
    assert m.product.startswith("ZWO AM5")
    assert m.guide_rate == pytest.approx(0.5)
    ra, dec = m.get_radec()
    tra, tdec = sim.true_radec()
    assert abs(ra - tra) * 54000 < 16 and abs(dec - tdec) * 3600 < 2
    assert m.get_alignment() == sim.sky.mount_type


def test_zwo_tracking_and_pulse(zwo):
    m, sim, srv = zwo
    assert m.get_tracking() is True
    m.set_tracking(False)
    assert m.get_tracking() is False and sim.tracking is False
    m.set_tracking(True)
    _, d0 = sim.true_radec()
    m.pulse_guide("S", 400)
    assert m.is_pulse_guiding()
    time.sleep(0.5)
    _, d1 = sim.true_radec()
    assert (d0 - d1) * 3600 == pytest.approx(0.5 * 15.041 * 0.4, rel=0.15)
    assert "Mgs0400" in srv.log


def test_zwo_long_pulse_in_pieces(zwo):
    m, _, srv = zwo
    m.max_pulse_ms = 300  # pretend the mount takes short pulses only
    m.pulse_guide("E", 700)
    time.sleep(0.9)
    assert [c for c in srv.log if c.startswith("Mge")] == ["Mge0300", "Mge0300", "Mge0100"]
    assert not m.is_pulse_guiding()


def test_zwo_goto_and_move(zwo):
    m, sim, srv = zwo
    ra, dec = m.get_radec()
    m.goto(ra + 0.05, dec + 0.5)
    assert m.is_slewing()
    m.wait_idle(timeout=10)
    ra2, dec2 = m.get_radec()
    assert abs(ra2 - (ra + 0.05)) * 54000 < 20 and abs(dec2 - (dec + 0.5)) * 3600 < 2
    m.move("N", "find")
    time.sleep(0.05)
    m.stop("N")
    time.sleep(0.1)
    assert {"R7", "Mn", "Qn"} <= set(srv.log)


def test_meade_low_precision_switched(meade):
    m, sim, srv = meade
    assert srv.log[0] == "\x06" and "U" in srv.log
    assert m.high_precision
    assert m.get_alignment() == ("altaz" if sim.sky.mount_type == "altaz" else "eq")
    assert m.get_pier_side() is None


def test_meade_handsets_send_a_degree_sign_of_their_own(meade):
    """The byte 0xDF, which is no ASCII: it was thrown away, and no position could be read."""
    m, sim, _ = meade
    assert "\xdf" in m.command(":GD#", "hash") and "*" not in m.command(":Gt#", "hash")
    ra, dec = m.get_radec()
    tra, tdec = sim.true_radec()
    assert abs(ra - tra) * 54000 < 16 and abs(dec - tdec) * 3600 < 2
    assert m.get_latitude() == pytest.approx(sim.sky.latitude, abs=0.01)
    assert m.get_longitude() == pytest.approx(sim.sky.longitude, abs=0.01)
    assert not m.is_slewing()
    m.goto_offset(0.0, 1800.0)
    assert m.is_slewing()  # (bars, no ASCII either)
    m.wait_idle(timeout=10)
    assert (sim.true_radec()[1] - tdec) * 3600 == pytest.approx(1800, abs=3)


@pytest.mark.parametrize("text, deg", [("+21\xdf04", 21 + 4 / 60), ("-05\xdf30'36", -5.51), ("+21*04:30", 21.075),
                                       ("-100\xdf15", -100.25), ("+08\xdf00:00", 8.0)])
def test_the_ways_a_dec_is_written(text, deg):
    assert parse_dec(text + "#") == pytest.approx(deg)


def test_meade_pulse_is_a_timed_move(meade):
    m, sim, srv = meade
    r0, _ = sim.true_radec()
    m.pulse_guide("W", 400)
    assert m.is_pulse_guiding()
    time.sleep(0.6)
    assert not m.is_pulse_guiding()
    r1, _ = sim.true_radec()
    assert (r0 - r1) * 54000 == pytest.approx(0.5 * 15.041 * 0.4, rel=0.25)
    i = srv.log.index("Mw")
    assert srv.log[i - 1] == "RG" and "Qw" in srv.log[i:]


def test_meade_goto_refused(meade):
    m, _, _ = meade
    with pytest.raises(MountError, match="Below Horizon"):
        m.goto(1.0, -80.0)
