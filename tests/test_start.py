"""The program starts and works on any computer: no Moon maps yet, any folder name, any language's numbers; and it
does no work nobody sees."""
import json
import os
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

FOLDER = "Søren (é) 月"  # (letters of other languages, a space and brackets: all allowed in a user's name)


@pytest.fixture
def app():
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def pump(app, seconds, until=None):
    if until is None:
        until = lambda: False  # noqa: E731
    else:
        seconds = max(seconds, 40)  # (as long as a busy computer may need)
    t = time.time()
    while time.time() - t < seconds and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


@pytest.fixture
def make_window(app, tmp_path):
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    windows = []

    def make(connect=False, **settings):
        w = MainWindow(Settings(**{"out_dir": str(tmp_path / "out"), "lookback_s": 0.0, **settings}))
        windows.append(w)
        w.show()
        if connect:
            w.cam_combo.setCurrentText("Simulator ASI120MM")
            w.cam_btn.setChecked(True)
            assert pump(app, 20, lambda: w.ctx.engine.frames > 0)
        return w

    yield make
    for w in windows:
        w.close()
    pump(app, 0.1)


def test_a_closed_window_does_nothing_more(make_window, app):
    """No timers, and what a background thread still sends (a camera scan that took long) is dropped, also when
    Qt has already deleted the receiver at the end of the program."""
    import shiboken6

    ran = []
    w = make_window()
    assert w.bridge.post(lambda: ran.append("open")) and pump(app, 5, lambda: ran == ["open"])
    w.close()
    assert not w.timer.isActive() and not w.slow.isActive()
    assert not w.bridge.post(lambda: ran.append("closed"))
    w.bridge.closed = False
    shiboken6.delete(w.bridge)
    assert not w.bridge.post(lambda: ran.append("deleted"))
    pump(app, 0.1)
    assert ran == ["open"]


def test_starts_on_the_moon_without_its_maps(make_window, monkeypatch):
    """The last object was the Moon and the maps are not there (a new copy of the program): the message about the
    download comes while the window is still being built."""
    from planetary_imager.lunar import maps

    monkeypatch.setattr(maps, "available", lambda: False)
    monkeypatch.setattr(maps, "loaded", lambda: False)  # (another test may have loaded them)
    monkeypatch.setattr(maps, "ensure", lambda progress=None: None)
    w = make_window(target="Moon", target_body="moon", object_type="surface")
    assert "The Moon maps (NASA LRO) are needed" in w.logbox.toPlainText()


def test_moon_maps_in_any_folder(tmp_path):
    from planetary_imager.lunar import maps

    d = tmp_path / FOLDER
    d.mkdir()
    for name, img in (("albedo.tif", np.full((90, 180, 3), 128, np.uint8)),
                      ("dem.tif", np.random.default_rng(1).normal(size=(90, 180)).astype(np.float32))):
        (d / name).write_bytes(cv2.imencode(".tif", img)[1].tobytes())
    maps.build_cache(d / "albedo.tif", d / "dem.tif", d / "out" / "moon.npz")
    m = maps._load(d / "out" / "moon.npz")
    assert m.albedo.shape == (90, 100) and np.allclose(m.albedo, 128 / 255, atol=0.01) and np.ptp(m.slope_e) > 0


def test_todays_sun_in_any_folder(tmp_path):
    from planetary_imager.bodies import sun_data

    d = tmp_path / FOLDER
    d.mkdir()
    img = np.zeros((200, 200, 3), np.uint8)
    cv2.circle(img, (100, 100), 80, (60, 160, 220), -1)
    (d / "hmi.jpg").write_bytes(cv2.imencode(".jpg", img)[1].tobytes())
    s = sun_data.load_cached(d)
    assert s is not None and s.image is not None and s.radius == pytest.approx(80, abs=2)


def test_mosaic_files_in_any_folder(tmp_path):
    from planetary_imager.control.mosaic import MosaicRunner, MosaicSettings

    run = MosaicRunner.__new__(MosaicRunner)
    run.out_path, run.files_prefix, run.exposure, run.brightest, run.track = tmp_path / FOLDER, None, None, None, []
    run.s, run.scale, run.log = MosaicSettings(out_dir=str(tmp_path)), 0.5, lambda m: None
    run.plan = SimpleNamespace(tile_w=10, tile_h=10, tiles=[])
    run.canvas_all = SimpleNamespace(to_uint8=lambda: np.full((40, 60), 99, np.uint8))
    run._save(1.8e9)
    png = run.files_prefix.with_name(run.files_prefix.name + "-preview.png")
    assert cv2.imdecode(np.fromfile(png, np.uint8), cv2.IMREAD_GRAYSCALE).shape == (40, 60)
    assert json.loads(next((tmp_path / FOLDER).glob("*.json")).read_text())["tile_w"] == 10


def test_opencv_opens_no_files():
    """cv2.imread and imwrite cannot open such a path on Windows: imdecode(np.fromfile(...)) and imencode can."""
    from pathlib import Path

    import planetary_imager

    for p in Path(planetary_imager.__file__).parent.rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        assert "cv2.imread(" not in text and "cv2.imwrite(" not in text, p


def test_theme_in_any_folder(app, tmp_path, monkeypatch):
    """The arrows of the lists and number boxes are pictures the style sheet names by their path."""
    import shutil

    from PySide6.QtWidgets import QComboBox

    from planetary_imager.gui import theme

    def arrow():
        box = QComboBox()
        box.setStyleSheet(theme.stylesheet())
        box.resize(120, 30)
        img = box.grab().toImage().copy(98, 4, 18, 22)  # (the arrow alone)
        return {img.pixelColor(x, y).name() for x in range(img.width()) for y in range(img.height())}

    usual = arrow()
    assert len(usual) > 2
    shutil.copytree(theme._ICONS, tmp_path / FOLDER)
    monkeypatch.setattr(theme, "_ICONS", (tmp_path / FOLDER).as_posix())
    assert arrow() == usual


@pytest.mark.parametrize("language", ["da_DK", "de_CH", "en_US"])
def test_decimals_typed_with_a_point_or_a_comma(app, language):
    from PySide6.QtCore import QLocale
    from PySide6.QtTest import QTest

    from planetary_imager.gui.widgets import _spin

    before = QLocale()
    QLocale.setDefault(QLocale(language))
    try:
        box = _spin(0.1, 20000, 7, 0.1, 2, " mm")
        assert box.text() == "7.00 mm"
        for text, value in (("2.5", 2.5), ("2,5", 2.5), ("1234.5", 1234.5), ("0,75", 0.75)):
            box.lineEdit().selectAll()
            QTest.keyClicks(box.lineEdit(), text)
            box.interpretText()
            assert box.value() == value and box.text() == f"{value:.2f} mm"
    finally:
        QLocale.setDefault(before)


def test_cut_at_the_rotation_limit(make_window, monkeypatch):
    """It asked for the length of a capture, which asks for the limit again: until Python gave up."""
    w = make_window(connect=True, target="Jupiter", target_body="jupiter")
    seq = w.sequence
    seq.split.setCurrentIndex(seq.split.findData("rotation"))
    asked, body_view = [], w.body_view
    monkeypatch.setattr(w, "body_view", lambda: asked.append(1) or body_view())
    limit = seq.rotation_limit()
    assert limit is not None and 30 < limit < 1000 and len(asked) == 1
    assert seq.segment_seconds() == max(10, int(limit))
    assert w.info_context(w.body_view()).capture_s <= int(limit)


def test_plan_of_the_mosaic_only_while_it_shows(app, make_window, monkeypatch):
    w = make_window()
    plans = []
    monkeypatch.setattr(w.mosaic, "update_plan", lambda: plans.append(1))
    w.mosaic._last_estimate = -100.0
    w.mosaic.on_tick()
    w.mosaic.plan_changed()  # (another focal length: it held up the window for every digit)
    assert not plans
    w.tabs.setCurrentWidget(w._scroll[w.mosaic])
    assert len(plans) == 1
    w.mosaic._last_estimate = -100.0
    w.mosaic.on_tick()
    w.mosaic.plan_changed()
    assert len(plans) == 3


def test_minimised_window_draws_nothing_but_keeps_the_exposure(app, make_window, monkeypatch):
    w = make_window(connect=True)
    drawn, exposed = [], []
    monkeypatch.setattr(w.view, "set_frame", lambda f: drawn.append(f.seq))
    monkeypatch.setattr(w.capture, "run_auto_exposure", lambda f: exposed.append(f.seq))
    assert pump(app, 5, lambda: len(drawn) > 2)
    w.showMinimized()
    pump(app, 0.2)
    drawn.clear()
    exposed.clear()
    assert pump(app, 5, lambda: len(exposed) > 3) and not drawn
    w.showNormal()
    assert pump(app, 5, lambda: len(drawn) > 2)


def test_auto_exposure_after_a_camera_error(app, make_window, monkeypatch):
    """A camera that refuses a setting once must not leave the exposure and gain boxes dead."""
    w = make_window(connect=True)
    cap, cam = w.capture, w.ctx.camera
    assert pump(app, 5, lambda: w.ctx.engine.latest() is not None)
    f = w.ctx.engine.latest()
    monkeypatch.setattr(cam, "get_control", lambda n: {"exposure": f.exposure_us, "gain": f.gain}[n])

    def refuse(name, value):
        raise RuntimeError("busy")

    monkeypatch.setattr(cam, "set_control", refuse)
    cap._ae_start_once()
    cap._ae_skip = 0
    cap._ae.step = lambda *a, **k: (f.exposure_us * 2, f.gain)
    with pytest.raises(RuntimeError):
        cap.run_auto_exposure(f)
    assert not cap._loading
