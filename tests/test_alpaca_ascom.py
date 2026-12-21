"""ASCOM's telescope interface: over Alpaca (HTTP, with discovery) against the fake Alpaca server, and over COM
with a stand-in for the driver object."""
import threading
import time

import pytest

from planetary_imager.hardware import alpaca
from planetary_imager.hardware.alpaca import AlpacaMount
from planetary_imager.hardware.ascom import AscomMount
from planetary_imager.hardware.ascom_common import SIDEREAL_DEG_S
from planetary_imager.hardware.mount import MountError
from planetary_imager.hardware.sim.alpaca_server import FakeAlpacaServer
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.sky import SimSky


@pytest.fixture
def alp():
    sim = SimMount(SimSky("jupiter"), goto_error_arcsec=0)
    srv = FakeAlpacaServer(sim).start()
    m = AlpacaMount(srv.host, srv.port, 0)
    m.connect()
    yield m, sim, srv
    m.disconnect()
    srv.close()


def test_discovery_and_device_list():
    sim = SimMount(SimSky("jupiter"))
    srv = FakeAlpacaServer(sim).start()
    try:
        found = alpaca.discover(timeout=0.5, targets=("127.0.0.1",), port=srv.discovery_port)
        assert (srv.host, srv.port) in found
        devs = alpaca.telescopes(srv.host, srv.port)
        assert [d.name for d in devs] == ["Simulated Alpaca mount"] and devs[0].number == 0
    finally:
        srv.close()


def test_alpaca_connect_and_read(alp):
    m, sim, srv = alp
    assert srv.connected and m.product == "Simulated Alpaca mount"
    assert m.guide_rate == pytest.approx(0.5)
    ra, dec = m.get_radec()
    tra, tdec = sim.true_radec()
    assert abs(ra - tra) * 54000 < 1 and abs(dec - tdec) * 3600 < 1
    assert m.get_pier_side() == sim.get_pier_side()
    assert m.get_alignment() == sim.sky.mount_type
    # PUT parameters are sent with their ASCOM (PascalCase) names
    assert any(meth == "PUT" and a.get("Connected") == "True" for meth, _, a in srv.log)


def test_alpaca_goto_pulse_track(alp):
    m, sim, srv = alp
    ra, dec = m.get_radec()
    m.goto(ra + 0.02, dec + 0.2)
    assert m.is_slewing()
    m.wait_idle(timeout=10)
    _, d0 = sim.true_radec()
    m.pulse_guide("N", 300)
    assert m.is_pulse_guiding()
    time.sleep(0.45)
    _, d1 = sim.true_radec()
    assert (d1 - d0) * 3600 == pytest.approx(0.5 * 15.041 * 0.3, rel=0.25)
    m.set_tracking(False)
    assert m.get_tracking() is False
    with pytest.raises(MountError, match="not tracking"):
        srv.mount.tracking = False
        m.can["CanSetTracking"] = False  # a driver that cannot turn tracking back on refuses the slew
        m.goto(ra, dec)


def test_alpaca_moves_and_rate(alp):
    m, sim, srv = alp
    m.set_tracking_rate("lunar")
    assert ("PUT", "/api/v1/telescope/0/trackingrate") in {(a, b) for a, b, _ in srv.log}
    _, d0 = sim.true_radec()
    m.move("S", "find")
    time.sleep(0.2)
    m.stop("S")
    _, d1 = sim.true_radec()
    assert d1 < d0
    rates = [float(a["Rate"]) for meth, p, a in srv.log if p.endswith("/moveaxis") and a["Rate"] != "0.0"]
    assert rates == [pytest.approx(-24 * SIDEREAL_DEG_S)]


def test_alpaca_unreachable():
    m = AlpacaMount("127.0.0.1", 9, 0)
    with pytest.raises(MountError, match="cannot reach"):
        m.connect()


# --------------------------------------------------------------------------- COM, with a stand-in driver
class _Rate:
    def __init__(self, lo, hi):
        self.Minimum, self.Maximum = lo, hi


class FakeComTelescope:
    """What win32com hands back for an ASCOM telescope driver: properties and methods by their ASCOM names."""

    def __init__(self, sim: SimMount, sync_pulse: bool = False):
        self.sim = sim
        self.sync_pulse = sync_pulse
        self.Connected = False
        self.Name = "Fake COM mount"
        self.Description = "Fake COM mount (test)"
        self.CanPulseGuide = True
        self.CanSlewAsync = True
        self.CanSlew = True
        self.CanSetTracking = True
        self.CanSetPierSide = False
        self.CanSetGuideRates = False
        self.GuideRateRightAscension = 0.5 * SIDEREAL_DEG_S
        self.threads = set()

    def _t(self):
        self.threads.add(threading.get_ident())

    @property
    def RightAscension(self):
        self._t()
        return self.sim.get_radec()[0]

    @property
    def Declination(self):
        return self.sim.get_radec()[1]

    @property
    def Tracking(self):
        return self.sim.tracking

    @Tracking.setter
    def Tracking(self, v):
        self.sim.set_tracking(bool(v))

    @property
    def Slewing(self):
        return self.sim.is_slewing()

    @property
    def IsPulseGuiding(self):
        return self.sim.is_pulse_guiding()

    @property
    def SideOfPier(self):
        return {"E": 0, "W": 1}.get(self.sim.get_pier_side() or "", -1)

    @property
    def AlignmentMode(self):
        return 2

    def CanMoveAxis(self, axis):
        return True

    def AxisRates(self, axis):
        return [_Rate(0.0, 2.0)]

    def PulseGuide(self, direction, ms):
        self._t()
        self.sim.pulse_guide("NSEW"[direction], ms)
        if self.sync_pulse:
            time.sleep(ms / 1000)

    def SlewToCoordinatesAsync(self, ra, dec):
        self.sim.goto(ra, dec)

    def AbortSlew(self):
        self.sim.abort()

    def MoveAxis(self, axis, rate):
        if rate == 0:
            self.sim.stop("E" if axis == 0 else "N")
        else:
            self.sim.move_x(("E" if rate > 0 else "W") if axis == 0 else ("N" if rate > 0 else "S"),
                            abs(rate) / SIDEREAL_DEG_S)


@pytest.fixture
def com():
    sim = SimMount(SimSky("jupiter"), goto_error_arcsec=0)
    sim.connect()
    fake = FakeComTelescope(sim, sync_pulse=True)
    m = AscomMount("Fake.Telescope", create=lambda: fake)
    m.connect()
    yield m, sim, fake
    m.disconnect()


def test_com_calls_run_on_one_thread(com):
    m, sim, fake = com
    assert fake.Connected and m.product == "Fake COM mount (test)"
    for _ in range(3):
        m.get_radec()
    m.pulse_guide("E", 50)
    time.sleep(0.2)
    assert len(fake.threads) == 1 and threading.get_ident() not in fake.threads


def test_com_synchronous_pulse_does_not_block(com):
    m, sim, fake = com
    r0, _ = sim.true_radec()
    t = time.monotonic()
    m.pulse_guide("E", 400)
    assert time.monotonic() - t < 0.2  # the driver blocks for the pulse, the caller does not
    assert m.is_pulse_guiding()
    time.sleep(0.6)
    assert not m.is_pulse_guiding()
    r1, _ = sim.true_radec()
    assert (r1 - r0) * 54000 == pytest.approx(0.5 * 15.041 * 0.4, rel=0.25)


def test_com_goto_and_axis_rates(com):
    m, sim, fake = com
    assert m._max_rate == [2.0, 2.0]
    ra, dec = m.get_radec()
    m.goto(ra - 0.01, dec)
    m.wait_idle(timeout=10)
    assert abs(m.get_radec()[0] - (ra - 0.01)) * 54000 < 2
    m.disconnect()
    assert not fake.Connected
    with pytest.raises(MountError):
        m.get_radec()


def test_com_driver_that_does_not_load():
    def broken():
        raise OSError("Class not registered")

    with pytest.raises(MountError, match="32-bit"):
        AscomMount("Broken.Telescope", create=broken).connect()


class _Answer:
    """A stand-in for urlopen's answer."""

    def __init__(self, body: bytes, length: bool = True):
        import io
        self._b = io.BytesIO(body)
        self.headers = {"Content-Length": str(len(body))} if length else {}

    def read(self, n=-1):
        return self._b.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_platform_installer_found_checked_and_cleaned_up(monkeypatch, tmp_path):
    import hashlib
    import json

    from planetary_imager.hardware import ascom

    body = b"MZ" + bytes(200_000)
    good = hashlib.sha256(body).hexdigest()
    release = {"tag_name": "v7.1.3", "html_url": "https://github.com/ASCOMInitiative/ASCOMPlatform/releases/v7.1.3",
               "assets": [
                   {"name": "ASCOMPlatform713DeveloperComponents.exe", "browser_download_url": "https://github.com/x/dev.exe"},
                   {"name": "ReleaseNotes.html", "browser_download_url": "https://github.com/x/notes.html"},
                   {"name": "ASCOMPlatform7.1.3.4887.exe", "size": len(body), "digest": "sha256:" + good.upper(),
                    "browser_download_url": "https://github.com/x/ASCOMPlatform7.1.3.4887.exe"}]}
    asked = []

    def fake_urlopen(req, timeout=None):
        asked.append(req.full_url)
        return _Answer(json.dumps(release).encode() if req.full_url == ascom.PLATFORM_RELEASES_API else body)

    monkeypatch.setattr(ascom.urllib.request, "urlopen", fake_urlopen)
    rel = ascom.latest_platform()
    assert rel.asset == "ASCOMPlatform7.1.3.4887.exe" and rel.sha256 == good and rel.version == "v7.1.3"
    seen = []
    path = ascom.download_platform(rel, progress=lambda d, t: seen.append((d, t)), folder=tmp_path)
    assert path.read_bytes() == body and seen[-1] == (len(body), len(body))
    # a damaged download is refused and removed
    bad = ascom.PlatformRelease(rel.version, rel.asset, rel.url, rel.size, "0" * 64, rel.page)
    with pytest.raises(MountError, match="checksum"):
        ascom.download_platform(bad, folder=tmp_path / "b")
    assert not (tmp_path / "b" / rel.asset).exists()
    # cancelled: nothing left behind
    stop = threading.Event()
    stop.set()
    with pytest.raises(MountError, match="cancelled"):
        ascom.download_platform(rel, cancel=stop, folder=tmp_path / "c")
    assert not (tmp_path / "c" / rel.asset).exists()
    # only GitHub addresses are downloaded from
    odd = ascom.PlatformRelease(rel.version, rel.asset, "https://example.com/a.exe", 1, None, rel.page)
    with pytest.raises(MountError, match="unexpected"):
        ascom.download_platform(odd, folder=tmp_path / "d")
    # a release without a Platform installer says where to get it
    release["assets"] = release["assets"][:2]
    with pytest.raises(MountError, match="no Platform installer"):
        ascom.latest_platform()
