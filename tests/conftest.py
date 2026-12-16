import pytest

from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.sky import SimSky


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
