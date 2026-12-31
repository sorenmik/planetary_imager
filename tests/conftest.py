import gc
import time
from datetime import datetime, timezone

import pytest

from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.sky import SimSky


@pytest.fixture
def _guard():
    """The patches that keep tests away from the user's files and the internet. A test that undoes its own
    (monkeypatch.undo) leaves these alone: else its window, closing later, saves into the real settings."""
    with pytest.MonkeyPatch.context() as m:
        yield m


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path, _guard):
    """Never read or write the real config/settings.json (the main window saves settings on close)."""
    import planetary_imager.config as config

    _guard.setattr(config, "_temp_dir", lambda: tmp_path / "none")  # (tests do record into the folder for temporary files)
    _guard.setattr(config, "CONFIG_DIR", tmp_path / "config")
    _guard.setattr(config, "SETTINGS_FILE", tmp_path / "config" / "settings.json")
    _guard.setattr(config, "LEGACY_SETTINGS_FILES", [tmp_path / "old" / "settings.json",
                                                     tmp_path / "legacy" / "settings.json"])


@pytest.fixture(autouse=True)
def _close_without_a_question(monkeypatch):
    """A window that is closed while it records asks first, as disconnecting the camera does, and nobody is there to
    answer. (Tests of the questions set ask_close and ask_disconnect themselves.)"""
    try:
        from planetary_imager.gui import main_window
    except ImportError:  # (no Qt here: no window either)
        return
    monkeypatch.setattr(main_window, "ask_close", lambda parent, what: True)
    monkeypatch.setattr(main_window, "ask_disconnect", lambda parent, what: True)


@pytest.fixture(autouse=True)
def _slow_pictures_are_no_hang(_guard):
    """The simulated sky needs about a second to draw its first picture, more on a busy computer. (Tests of a hang set
    the limit themselves.)"""
    from planetary_imager.hardware.cameras.zwo.driver import ZwoCamera

    _guard.setattr(ZwoCamera, "hangs_after_s", 20.0)


@pytest.fixture(autouse=True)
def _no_old_notices():
    """What one test told is no news to the next one's window."""
    from planetary_imager import notices

    notices.forget()
    yield
    notices.forget()


@pytest.fixture(autouse=True)
def _garbage_of_a_window():
    """Once there was a window, its timer collects the garbage (gui/collector.py), and that runs only while the test
    handles Qt's events: so here too, on this thread, as the windows of one test are garbage in the next."""
    yield
    if not gc.isenabled():
        gc.collect()


@pytest.fixture(autouse=True)
def _no_update_check(_guard):
    """Tests never ask GitHub for new versions (the main window does so a few seconds after it starts)."""
    import planetary_imager.update as update

    def offline(*a, **k):
        raise OSError("no network in tests")

    _guard.setattr(update, "latest_release", offline)


@pytest.fixture(autouse=True)
def _no_stacker(_guard):
    """Tests never start Planetary Stacker, which may well be on this computer."""
    import planetary_imager.stacker as stacker

    def not_here(*a, **k):
        raise OSError("no other programs in tests")

    _guard.setattr(stacker, "start", not_here)


@pytest.fixture(autouse=True)
def _no_sun_download(tmp_path, _guard):
    """Tests never download today's Sun (NASA SDO, NOAA): an empty cache in a temporary folder, offline."""
    import planetary_imager.bodies.sun_data as sun_data

    def offline(*a, **k):
        raise OSError("no network in tests")

    _guard.setattr(sun_data, "download", offline)
    _guard.setattr(sun_data, "_source", sun_data.SunSource(tmp_path / "sun"))


@pytest.fixture(autouse=True)
def _no_weather(_guard):
    """Tests never ask Open-Meteo for the jet stream; they use saved answers."""
    import planetary_imager.weather as weather

    def offline(*a, **k):
        raise OSError("no network in tests")

    _guard.setattr(weather, "fetch", offline)


@pytest.fixture(autouse=True)
def _no_clock_check(_guard):
    """Tests never ask an internet time server (the main window checks the clock a few seconds after it
    starts); tests of the check itself use a local server."""
    import planetary_imager.clock as clock

    real = clock.query

    def local_only(server, port=clock.PORT, timeout=clock.TIMEOUT_S):
        if server not in ("127.0.0.1", "localhost"):
            raise OSError("no network in tests")
        return real(server, port, timeout)

    _guard.setattr(clock, "query", local_only)


@pytest.fixture(autouse=True)
def _no_grs_download(_guard):
    """Tests never ask IMCCE or Sky & Telescope for the Great Red Spot's longitude."""
    import planetary_imager.bodies.grs_online as grs_online

    def offline(*a, **k):
        raise OSError("no network in tests")

    _guard.setattr(grs_online, "_get", offline)


# the simulated planets look as they do at the simulated moment: tests use one fixed moment, Jupiter at
# opposition (no phase), its moons more than 5 radii out and no shadow on the disk
PLANET_WHEN = datetime(2027, 2, 11, 12, 0, tzinfo=timezone.utc)
# The Moon two days before it is full. The pictures show the middle of its disk, and that is dark from the last
# quarter to the first: with today's date such tests fail for two weeks of every month. (A window goes back to the real
# time when it connects: give it this date with window.simulator._sim_when.)
MOON_WHEN = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _fixed_planet_time(_guard):
    from planetary_imager.hardware.sim import sky as sim_sky
    from planetary_imager.hardware.sim.scenes import BODIES

    init = sim_sky.SimSky.__init__

    def fixed(self, scene="jupiter", *a, **k):
        init(self, scene, *a, **k)
        if scene in BODIES:
            self.set_time(PLANET_WHEN)
        elif scene == "moon":
            self.set_time(MOON_WHEN)

    _guard.setattr(sim_sky.SimSky, "__init__", fixed)


@pytest.fixture
def sky():
    s = SimSky("jupiter", seed=3)
    s.optics.focus_pos = s.optics.best_focus
    s.optics.seeing_fwhm = 1.0
    return s


@pytest.fixture
def cam(sky):
    c = SimCamera(sky, realtime=False)
    c.open()
    c.set_control("exposure", 4000)
    c.set_control("gain", 250)
    c.start()
    yield c
    c.close()


def pytest_addoption(parser):
    parser.addoption("--camera", default=None, metavar="KIND",
                     help="also run the camera contract on the first real camera of this kind (zwo, qhy, altaircam …)")


def pytest_configure(config):
    config.addinivalue_line("markers", "all_cameras: the camera scan asks every kind of camera, not only the "
                                       "simulator (tests that need the makers' libraries)")


@pytest.fixture(autouse=True)
def _scan_only_simulators(request, _guard):
    """The main window's camera scan sees only the simulated cameras (no makers' libraries are loaded, and a
    camera that happens to be plugged in does not change the tests), unless the test is marked all_cameras."""
    if request.node.get_closest_marker("all_cameras") or request.config.getoption("--camera"):
        return
    from planetary_imager.hardware.cameras import registry

    only = [registry.BACKENDS["sim"]]
    _guard.setattr(registry, "backends", lambda: list(only))


def check_pulse(m, sim, direction: str, ms: int, speed: float = 0.5 * 15.041, timed_by_us: bool = False) -> None:
    """A guide pulse moves the simulated telescope that way, for that long, at `speed` (arcsec/s). timed_by_us: the program
    ends the pulse itself, and a busy computer does that late: then it may have gone on for as long as that took."""
    def moved() -> float:
        ra, dec = sim.true_radec()
        return {"N": (dec - dec0) * 3600, "S": (dec0 - dec) * 3600, "E": (ra - ra0) * 54000, "W": (ra0 - ra) * 54000}[direction]

    want, t0 = speed * ms / 1000, time.monotonic()
    ra0, dec0 = sim.true_radec()
    m.pulse_guide(direction, ms)
    assert m.is_pulse_guiding() or time.monotonic() - t0 > ms / 1000
    while (m.is_pulse_guiding() or sim.is_pulse_guiding() or moved() < 0.95 * want) and time.monotonic() - t0 < 10:
        time.sleep(0.002)
    took, far = time.monotonic() - t0, moved()
    assert took < ms / 1000 + 5
    assert 0.95 * want < far < 1.05 * (speed * took if timed_by_us else want), (far, want, took)
    time.sleep(0.1)
    assert abs(moved() - far) < 0.05  # it has ended
