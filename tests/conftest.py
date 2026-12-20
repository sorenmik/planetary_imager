from datetime import datetime, timezone

import pytest

from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.sky import SimSky


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path, monkeypatch):
    """Never read or write the real config/settings.json (the main window saves settings on close)."""
    import planetary_imager.config as config

    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "config" / "settings.json")
    monkeypatch.setattr(config, "LEGACY_SETTINGS_FILE", tmp_path / "legacy" / "settings.json")


@pytest.fixture(autouse=True)
def _no_update_check(monkeypatch):
    """Tests never ask GitHub for new versions (the main window does so a few seconds after it starts)."""
    import planetary_imager.update as update

    def offline(*a, **k):
        raise OSError("no network in tests")

    monkeypatch.setattr(update, "latest_release", offline)


@pytest.fixture(autouse=True)
def _no_sun_download(tmp_path, monkeypatch):
    """Tests never download today's Sun (NASA SDO, NOAA): an empty cache in a temporary folder, offline."""
    import planetary_imager.bodies.sun_data as sun_data

    def offline(*a, **k):
        raise OSError("no network in tests")

    monkeypatch.setattr(sun_data, "download", offline)
    monkeypatch.setattr(sun_data, "_source", sun_data.SunSource(tmp_path / "sun"))


@pytest.fixture(autouse=True)
def _no_grs_download(monkeypatch):
    """Tests never ask IMCCE or Sky & Telescope for the Great Red Spot's longitude."""
    import planetary_imager.bodies.grs_online as grs_online

    def offline(*a, **k):
        raise OSError("no network in tests")

    monkeypatch.setattr(grs_online, "_get", offline)


# the simulated planets look as they do at the simulated moment: tests use one fixed moment, Jupiter at
# opposition (no phase), its moons more than 5 radii out and no shadow on the disk (the Moon keeps the real time)
PLANET_WHEN = datetime(2027, 2, 11, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _fixed_planet_time(monkeypatch):
    from planetary_imager.hardware.sim import sky as sim_sky
    from planetary_imager.hardware.sim.scenes import BODIES

    init = sim_sky.SimSky.__init__

    def fixed(self, scene="jupiter", *a, **k):
        init(self, scene, *a, **k)
        if scene in BODIES:
            self.set_time(PLANET_WHEN)

    monkeypatch.setattr(sim_sky.SimSky, "__init__", fixed)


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
