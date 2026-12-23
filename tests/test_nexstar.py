"""The Celestron (NexStar hand controller) driver against the fake hand controller."""
import time

import pytest

from planetary_imager.hardware.mount import MountError
from planetary_imager.hardware.nexstar import CelestronMount
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.nexstar_server import FakeNexStarServer
from planetary_imager.hardware.sim.sky import SimSky


def _make(**kw):
    sky = SimSky("jupiter")
    sim = SimMount(sky, goto_error_arcsec=0)
    srv = FakeNexStarServer(sim, **kw).start()
    m = CelestronMount.tcp(srv.host, srv.port)
    m.connect()
    return m, sim, srv


@pytest.fixture
def cel():
    m, sim, srv = _make()
    yield m, sim, srv
    m.disconnect()
    srv.close()


def test_identify_site_and_coords(cel):
    m, sim, _ = cel
    assert m.product.startswith("Celestron ")
    assert m.aux_guide
    assert m.get_latitude() == pytest.approx(sim.sky.latitude, abs=1 / 3600)
    assert m.get_longitude() == pytest.approx(sim.sky.longitude, abs=1 / 3600)
    ra, dec = m.get_radec()
    tra, tdec = sim.true_radec()
    assert abs(ra - tra) * 54000 < 1 and abs(dec - tdec) * 3600 < 1
    if sim.sky.mount_type == "eq":
        assert m.get_pier_side() == sim.get_pier_side()
    assert m.get_alignment() == sim.sky.mount_type


def test_goto(cel):
    m, _, _ = cel
    ra, dec = m.get_radec()
    m.goto(ra + 0.05, dec - 0.5)
    assert m.is_slewing()
    m.wait_idle(timeout=10)
    ra2, dec2 = m.get_radec()
    assert abs(ra2 - (ra + 0.05)) * 54000 < 5 and abs(dec2 - (dec - 0.5)) * 3600 < 2


@pytest.mark.parametrize("direction", ["N", "S", "E", "W"])
def test_aux_pulse_in_sky_directions(cel, direction):
    m, sim, _ = cel
    r0, d0 = sim.true_radec()
    m.pulse_guide(direction, 400)
    time.sleep(0.5)
    r1, d1 = sim.true_radec()
    moved = {"N": (d1 - d0) * 3600, "S": (d0 - d1) * 3600, "E": (r1 - r0) * 54000, "W": (r0 - r1) * 54000}
    assert moved[direction] == pytest.approx(0.5 * 15.041 * 0.4, rel=0.2)


def test_pulse_on_old_motor_firmware_is_a_timed_move():
    m, sim, srv = _make(motor_version=(5, 7))
    try:
        assert not m.aux_guide
        _, d0 = sim.true_radec()
        m.pulse_guide("N", 300)
        assert m.is_pulse_guiding()
        time.sleep(0.45)
        assert not m.is_pulse_guiding()
        _, d1 = sim.true_radec()
        assert (d1 - d0) * 3600 == pytest.approx(2 * 15.041 * 0.3, rel=0.25)
        assert srv.log[-1][3] == 36 and srv.log[-1][4] == 0  # the stop
    finally:
        m.disconnect()
        srv.close()


def test_tracking_and_move(cel):
    m, sim, srv = cel
    assert m.get_tracking() is True
    m.set_tracking(False)
    assert sim.tracking is False and m.get_tracking() is False
    m.set_tracking(True)
    assert sim.tracking is True
    m.set_tracking_rate("lunar")
    was, m._track_mode = m._track_mode, 1  # alt-az: a rate on one axis would be wrong
    with pytest.raises(MountError, match="on the hand controller"):
        m.set_tracking_rate("solar")
    m._track_mode = was
    assert any(c[:1] == b"P" and c[3] in (6, 7) and c[4:6] == b"\xff\xfd" for c in srv.log)
    _, d0 = sim.true_radec()
    m.move("S", "find")
    time.sleep(0.2)
    m.stop("S")
    _, d1 = sim.true_radec()
    assert d1 < d0


def test_goto_needs_alignment():
    m, _, srv = _make(aligned=False)
    try:
        assert m.aligned() is False
        real, m.command = m.command, lambda *a, **k: (_ for _ in ()).throw(MountError("the mount does not answer"))
        assert m.aligned() is None  # a cable that fell out is no missing alignment
        with pytest.raises(MountError, match="does not answer"):
            m.goto(1.0, 10.0)
        m.command = real
        with pytest.raises(MountError, match="not aligned"):
            m.goto(1.0, 10.0)
    finally:
        m.disconnect()
        srv.close()
