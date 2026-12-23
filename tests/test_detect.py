"""Find my mount: the questions recognise every native protocol (asked of the fake controllers), the network
and Alpaca probes, and the connection kinds / settings migration."""
import pytest

from planetary_imager.config import Settings
from planetary_imager.hardware import connections, detect
from planetary_imager.hardware.mount import MountError
from planetary_imager.hardware.sim.alpaca_server import FakeAlpacaServer
from planetary_imager.hardware.sim.indi_server import FakeIndiServer
from planetary_imager.hardware.sim.ioptron_server import FakeIoptronServer
from planetary_imager.hardware.sim.mount import SimMount
from planetary_imager.hardware.sim.nexstar_server import FakeNexStarServer
from planetary_imager.hardware.sim.onstep_server import FakeLx200Server
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.hardware.sim.synscan_server import FakeSynScanServer
from planetary_imager.hardware.transport import TcpTransport


def _sim():
    return SimMount(SimSky("jupiter"))


class _Dead:
    """A serial port with nothing on it at this speed."""

    def __init__(self, *a):
        pass

    def write(self, data):
        pass

    def read(self, n, timeout):
        return b""

    def flush_input(self):
        pass

    def close(self):
        pass

    read_until = TcpTransport.read_until
    read_exact = TcpTransport.read_exact


@pytest.mark.parametrize("dialect,kind,label", [("onstep", "OnStep", "On-Step"), ("zwo", "ZWO AM", "ZWO AM5"),
                                                ("meade", "Meade / LX200", "Autostar")])
def test_serial_lx200_family(dialect, kind, label):
    srv = FakeLx200Server(_sim(), dialect=dialect).start()
    try:
        f = detect.probe_serial("COM7", "USB Serial", opener=lambda p, b: TcpTransport(srv.host, srv.port))
        assert f.kind == kind and f.params == {"link": "serial", "port": "COM7", "baud": 9600}
        assert label in f.label and "COM7" in f.label
    finally:
        srv.close()


def test_serial_celestron():
    srv = FakeNexStarServer(_sim()).start()
    try:
        f = detect.probe_serial("COM4", opener=lambda p, b: TcpTransport(srv.host, srv.port))
        assert f.kind == "Celestron" and f.params["port"] == "COM4"
    finally:
        srv.close()


def test_a_synscan_handset_is_no_celestron(monkeypatch):
    """It echoes like one, so it was taken for one, and could not be used. The message says what to do."""
    from planetary_imager.hardware import synscan
    from planetary_imager.hardware.nexstar import CelestronMount
    from planetary_imager.hardware.synscan import SkyWatcherMount

    srv = FakeNexStarServer(_sim(), synscan=True).start()

    def opener(port, baud):
        return TcpTransport(srv.host, srv.port) if baud == 9600 else _Dead()

    try:
        f = detect.probe_serial("COM4", opener=opener)
        assert f.kind == "Sky-Watcher" and f.params == {"link": "serial", "port": "COM4", "baud": 9600}
        assert "SynScan hand controller" in f.label and "PC Direct Mode" in f.label
        with pytest.raises(MountError, match=r"SynScan hand controller \(version 4.39.05\).*Choose Sky-Watcher"):
            CelestronMount.tcp(srv.host, srv.port).connect()
        monkeypatch.setattr(synscan, "SerialTransport", opener)
        with pytest.raises(MountError, match="a hand controller answers on COM4.*PC Direct Mode"):
            SkyWatcherMount.serial("COM4").connect()
        monkeypatch.setattr(synscan, "SerialTransport", _Dead)
        with pytest.raises(MountError, match="no Sky-Watcher motor controller on COM4"):
            SkyWatcherMount.serial("COM4").connect()
    finally:
        srv.close()


def test_serial_ioptron_at_115200():
    srv = FakeIoptronServer(_sim()).start()

    def opener(port, baud):
        return TcpTransport(srv.host, srv.port) if baud == 115200 else _Dead()

    try:
        f = detect.probe_serial("/dev/ttyUSB0", opener=opener)
        assert f.kind == "iOptron" and f.params["baud"] == 115200 and "CEM40" in f.label
    finally:
        srv.close()


def test_nothing_on_the_port():
    assert detect.probe_serial("COM9", opener=lambda p, b: _Dead()) is None

    def broken(p, b):
        raise MountError("access denied")

    assert detect.probe_serial("COM9", opener=broken) is None


def test_network_skywatcher_and_zwo():
    sw = FakeSynScanServer(_sim()).start()
    zwo = FakeLx200Server(_sim(), dialect="zwo").start()
    try:
        f = detect.probe_network("Sky-Watcher", "udp", sw.host, sw.port)
        assert f.kind == "Sky-Watcher" and f.params == {"link": "udp", "host": sw.host, "udp_port": sw.port}
        assert "EQ6-R" in f.label
        g = detect.probe_network("ZWO AM", "tcp", zwo.host, zwo.port)
        assert g.kind == "ZWO AM" and g.params["tcp_port"] == zwo.port
        assert detect.probe_network("iOptron", "tcp", "127.0.0.1", 9) is None
    finally:
        sw.close()
        zwo.close()


def test_find_mounts_all_together():
    alp = FakeAlpacaServer(_sim()).start()
    ind = FakeIndiServer(_sim()).start()
    sw = FakeSynScanServer(_sim()).start()
    try:
        import planetary_imager.hardware.alpaca as alpaca

        real = alpaca.discover
        alpaca.discover = lambda timeout, targets, **k: real(0.5, ("127.0.0.1",), port=alp.discovery_port)
        try:
            said = []
            found = detect.find_mounts(said.append, ports=[], network=[("Sky-Watcher", "udp", sw.host, sw.port)],
                                       indi_hosts=[(ind.host, ind.port)])
        finally:
            alpaca.discover = real
        assert [f.kind for f in found] == ["Sky-Watcher", "Alpaca", "INDI"]
        assert found[2].params["device"] == "Telescope Simulator"
        assert said[-1] == "3 mounts found"
        assert found[1].full_params()["device"] == 0
    finally:
        alp.close()
        ind.close()
        sw.close()


# --------------------------------------------------------------------------- the kinds
def test_legacy_settings_migrate():
    s = Settings()
    s.mount_choice = "OnStep (USB serial)"
    s.onstep_port, s.onstep_baud = "COM5", 19200
    s.guide_cal_mount = "OnStep (USB serial)"
    connections.migrate(s)
    assert s.mount_choice == "OnStep" and s.guide_cal_mount == "OnStep"
    p = connections.params_for(s, "OnStep")
    assert p["link"] == "serial" and p["port"] == "COM5" and p["baud"] == 19200

    s2 = Settings()
    s2.mount_choice = "Simulator via OnStep protocol (TCP)"
    connections.migrate(s2)
    assert s2.mount_choice == "Simulator" and connections.params_for(s2, "Simulator")["protocol"] == "OnStep"

    s3 = Settings()
    s3.mount_choice = "Something gone"
    connections.migrate(s3)
    assert s3.mount_choice == "None"


def test_settings_file_round_trip(tmp_path):
    s = Settings()
    s.mount_choice = "OnStep (WiFi/TCP)"
    s.save(tmp_path / "s.json")
    t = Settings.load(tmp_path / "s.json")
    assert t.mount_choice == "OnStep" and t.mount_params["OnStep"]["link"] == "tcp"


def test_params_keep_types_and_ignore_junk():
    p = connections.KINDS["Alpaca"].params({"port": "11112", "device": "1", "junk": 3})
    assert p == {"host": "127.0.0.1", "port": 11112, "device": 1}


def test_incomplete_settings_are_explained():
    with pytest.raises(MountError, match="choose the OnStep mount's port"):
        connections.make_mount("OnStep", connections.KINDS["OnStep"].params({}))
    with pytest.raises(MountError, match="simulated camera"):
        connections.make_mount("Simulator", {"protocol": "Direct"})


@pytest.mark.parametrize("protocol", connections.SIM_PROTOCOLS)
def test_every_simulator_protocol_connects(protocol):
    sky = SimSky("jupiter")
    m, srv = connections.make_mount("Simulator", {"protocol": protocol}, sky=sky)
    try:
        connections.connect(m, srv)
        ra, dec = m.get_radec()
        tra, tdec = sky.mount.true_radec()
        assert abs((ra - tra + 12) % 24 - 12) * 54000 < 30 and abs(dec - tdec) * 3600 < 5
        m.pulse_guide("N", 100)
        m.wait_idle(timeout=5)
    finally:
        m.disconnect()
        if srv:
            srv.close()


def test_describe():
    assert connections.describe("OnStep", {"link": "tcp", "host": "1.2.3.4", "tcp_port": 9999}) == \
        "OnStep, network 1.2.3.4:9999"
    assert "auto" in connections.describe("Sky-Watcher", {"link": "serial", "port": "COM3", "baud": 0})
