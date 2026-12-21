"""The iOptron (command language v3) driver against the fake mount."""
import time

import pytest

from planetary_imager.hardware.ioptron import IoptronMount
from planetary_imager.hardware.mount import MountError
from planetary_imager.hardware.sim.ioptron_server import FakeIoptronServer
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.sky import SimSky


def _make(**kw):
    sky = SimSky("jupiter")
    sim = SimMount(sky, goto_error_arcsec=0)
    srv = FakeIoptronServer(sim, **kw).start()
    m = IoptronMount.tcp(srv.host, srv.port)
    return m, sim, srv


@pytest.fixture
def iop():
    m, sim, srv = _make()
    m.connect()
    yield m, sim, srv
    m.disconnect()
    srv.close()


def test_identify_and_coords(iop):
    m, sim, _ = iop
    assert m.product == "iOptron CEM40(G)-EC (firmware 230615)"
    assert m.new_pulses
    assert m.get_latitude() == pytest.approx(sim.sky.latitude, abs=1e-5)
    assert m.get_longitude() == pytest.approx(sim.sky.longitude, abs=1e-5)
    ra, dec = m.get_radec()
    tra, tdec = sim.true_radec()
    assert abs(ra - tra) * 54000 < 0.5 and abs(dec - tdec) * 3600 < 0.5
    assert m.get_pier_side() == sim.get_pier_side()


def test_goto(iop):
    m, _, srv = iop
    ra, dec = m.get_radec()
    m.goto(ra + 0.05, dec - 0.5)
    assert "MS1" in srv.log
    assert m.is_slewing()
    m.wait_idle(timeout=10)
    ra2, dec2 = m.get_radec()
    assert abs(ra2 - (ra + 0.05)) * 54000 < 1 and abs(dec2 - (dec - 0.5)) * 3600 < 1
    with pytest.raises(MountError, match="refused"):
        m.goto(ra, -80.0)


@pytest.mark.parametrize("direction", ["N", "S", "E", "W"])
def test_pulses(iop, direction):
    m, sim, srv = iop
    r0, d0 = sim.true_radec()
    m.pulse_guide(direction, 400)
    assert m.is_pulse_guiding()
    time.sleep(0.5)
    r1, d1 = sim.true_radec()
    moved = {"N": (d1 - d0) * 3600, "S": (d0 - d1) * 3600, "E": (r1 - r0) * 54000, "W": (r0 - r1) * 54000}
    assert moved[direction] == pytest.approx(0.5 * 15.041 * 0.4, rel=0.15)
    assert {"N": "ZE00400", "S": "ZC00400", "E": "ZS00400", "W": "ZQ00400"}[direction] in srv.log


def test_old_firmware_pulses():
    m, sim, srv = _make(firmware="190101")
    m.connect()
    try:
        assert not m.new_pulses
        m.pulse_guide("N", 300)
        assert "Mn00300" in srv.log
    finally:
        m.disconnect()
        srv.close()


def test_tracking_and_moves(iop):
    m, sim, srv = iop
    assert m.get_tracking() is True
    m.set_tracking(False)
    assert m.get_tracking() is False
    m.set_tracking(True)
    m.set_tracking_rate("lunar")
    assert "RT1" in srv.log
    _, d0 = sim.true_radec()
    m.move("N", "find")
    time.sleep(0.2)
    m.stop("N")
    _, d1 = sim.true_radec()
    assert d1 > d0 and "SR4" in srv.log and "ms" in srv.log and "qD" in srv.log


def test_older_command_set_refused():
    m, _, srv = _make(model="0060")
    srv.handle_orig = srv.handle
    srv.handle = lambda c: None if c == "GLS" else srv.handle_orig(c)
    try:
        with pytest.raises(MountError, match="older command set"):
            m.connect()
    finally:
        srv.close()
