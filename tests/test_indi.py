"""The INDI client and mount against the fake INDI server; the install hints."""
import time

import pytest

from conftest import check_pulse
from planetary_imager.hardware import indi
from planetary_imager.hardware.indi import IndiMount, install_hint, parse_number
from planetary_imager.hardware.mount import MountError
from planetary_imager.hardware.sim.indi_server import FakeIndiServer
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.sky import SimSky


def test_parse_number():
    assert parse_number("12.5") == 12.5
    assert parse_number("12:30:00") == pytest.approx(12.5)
    assert parse_number("-0:30:00") == pytest.approx(-0.5)
    assert parse_number("+45 15") == pytest.approx(45.25)
    assert parse_number("10;06;00") == pytest.approx(10.1)
    with pytest.raises(MountError):
        parse_number("abc")


@pytest.fixture
def ind():
    sim = SimMount(SimSky("jupiter"), goto_error_arcsec=0)
    srv = FakeIndiServer(sim).start()
    m = IndiMount(srv.host, srv.port, device_port="/dev/ttyACM0")
    m.connect()
    yield m, sim, srv
    m.disconnect()
    srv.close()


def test_connect_finds_the_telescope(ind):
    m, sim, srv = ind
    assert m.device == "Telescope Simulator"
    assert m.product == "Telescope Simulator (INDI)"
    assert any("DEVICE_PORT" in x and "/dev/ttyACM0" in x for x in srv.log)
    assert m.get_latitude() == pytest.approx(sim.sky.latitude)
    assert m.get_longitude() == pytest.approx(sim.sky.longitude)
    assert m.get_pier_side() == sim.get_pier_side()
    time.sleep(0.25)
    ra, dec = m.get_radec()
    tra, tdec = sim.true_radec()
    assert abs(ra - tra) * 54000 < 20 and abs(dec - tdec) * 3600 < 2


def test_goto(ind):
    m, sim, _ = ind
    time.sleep(0.2)
    ra, dec = m.get_radec()
    m.goto(ra + 0.02, dec + 0.3)
    assert m.is_slewing()
    m.wait_idle(timeout=10)
    tra, tdec = sim.true_radec()
    assert abs(tra - (ra + 0.02)) * 54000 < 20 and abs(tdec - (dec + 0.3)) * 3600 < 2


def test_a_position_report_on_its_way_does_not_end_a_goto(ind):
    """The driver reports "here I am, Ok" several times a second. One sent just before the GoTo came in was taken for its
    end: the mosaic then recorded while the telescope still moved."""
    m, sim, srv = ind
    time.sleep(0.2)
    srv.goto_delay_s = 0.4
    ra, dec = m.get_radec()
    m.goto(ra, dec + 0.3)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 0.4:  # reports with "Ok" come in all this time
        assert m.is_slewing()
        time.sleep(0.02)
    m.wait_idle(timeout=10)
    assert abs(sim.true_radec()[1] - (dec + 0.3)) * 3600 < 2


def test_a_calibration_tells_which_way_north_pulses_go(ind):
    """From the Dec the driver reports, which comes a little late."""
    from planetary_imager.capture.engine import CaptureEngine
    from planetary_imager.control.guiding import DiskSource, calibrate
    from planetary_imager.hardware.sim.camera import SimCamera

    m, sim, srv = ind
    sky = sim.sky
    sky.optics.drift_ra = sky.optics.drift_dec = 0.0
    sky.optics.seeing_fwhm = 0.2  # (calm air: what counts is which way it goes)
    cam = SimCamera(sky, realtime=False)
    cam.open()
    eng = CaptureEngine(cam)
    eng.stabilizer.s.roi_keeper = False
    eng.start()
    assert len(eng.add_tap().frames(3, timeout=90)) == 3  # (the first picture takes a while: it draws the planet)
    pulse = sim.pulse_guide
    try:
        for turned in ({}, {"N": "S", "S": "N"}):  # as INDI's Celestron driver, on the other side of the pier
            sim.pulse_guide = lambda d, ms: pulse(turned.get(d, d), ms)
            cal = calibrate(m, eng.add_tap(32), DiskSource())
            assert cal.north is (not turned)
    finally:
        eng.stop()


@pytest.mark.parametrize("refuse", ["once", "stays"])
def test_a_refused_goto_says_why(ind, refuse, monkeypatch):
    m, sim, srv = ind
    monkeypatch.setattr(indi, "GOTO_ANSWER_S", 0.5)
    srv.refuse_goto = refuse
    ra, dec = m.get_radec()
    for _ in range(2):  # (the second time, the "Alert" of the first may still be there)
        m.goto(ra, dec + 0.3)
        with pytest.raises(MountError, match="GoTo failed: below the horizon"):
            m.wait_idle(timeout=10)


def test_a_goto_ends_with_a_driver_that_never_says_busy(ind, monkeypatch):
    m, sim, srv = ind
    monkeypatch.setattr(indi, "GOTO_ANSWER_S", 0.5)
    monkeypatch.setattr(sim, "is_slewing", lambda: False)
    ra, dec = m.get_radec()
    m.goto(ra, dec + 0.01)
    assert m.is_slewing()
    assert indi_wait(lambda: not m.is_slewing())


def test_pulse_tracking_moves(ind):
    m, sim, srv = ind
    check_pulse(m, sim, "S", 300)
    m.set_tracking(False)
    assert indi_wait(lambda: m.get_tracking() is False)
    m.set_tracking(True)
    m.set_tracking_rate("lunar")
    m.move("W", "slew")
    time.sleep(0.05)
    m.stop()
    log = "".join(srv.log)
    assert "TRACK_LUNAR" in log and "MOTION_WEST" in log
    assert "<oneSwitch name=\"MAX\">On" in log  # the fastest rate, whatever the driver calls it


def indi_wait(pred, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_connect_failure_says_why():
    sim = SimMount(SimSky("jupiter"))
    srv = FakeIndiServer(sim, fail_connect=True).start()
    try:
        with pytest.raises(MountError, match="Failed to connect to port"):
            IndiMount(srv.host, srv.port).connect()
    finally:
        srv.close()


def test_no_server():
    with pytest.raises(MountError, match="no INDI server"):
        IndiMount("127.0.0.1", 9).connect()


def test_install_hints():
    ubuntu = install_hint({"ID": "ubuntu", "ID_LIKE": "debian"}, "linux")
    assert "indi-full" in ubuntu.command and "mutlaqja" in ubuntu.command
    assert install_hint({"ID": "raspbian", "ID_LIKE": "debian"}, "linux").command == "sudo apt install indi-bin"
    assert install_hint({"ID": "fedora"}, "linux").command == "sudo dnf install libindi"
    assert install_hint({"ID": "arch"}, "linux").command == "sudo pacman -S libindi"
    assert install_hint({"ID": "gentoo"}, "linux").command == ""
    assert "ASCOM" in install_hint({}, "win32").note


def test_indiserver_refuses_strange_driver_names(monkeypatch):
    monkeypatch.setattr(indi, "indiserver_path", lambda: "/usr/bin/indiserver")
    with pytest.raises(MountError, match="bad INDI driver"):
        indi.IndiServer("indi_x; rm -rf /")
