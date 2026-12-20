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
