"""Small things that go wrong while using the window: they must be told, and nothing may change by accident."""
import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def pump(app, seconds, until=lambda: False):
    t = time.time()
    while time.time() - t < seconds and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


@pytest.fixture
def window(app, tmp_path):
    """The main window with the simulated camera connected and showing pictures."""
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    w = MainWindow(Settings(out_dir=str(tmp_path / "out"), lookback_s=0.0))
    w.show()
    w.cam_combo.setCurrentText("Simulator ASI120MC")
    w.cam_btn.setChecked(True)
    assert pump(app, 20, lambda: w.ctx.engine.frames > 0)
    yield w
    w.close()
    pump(app, 0.1)


def test_recording_says_where_it_was_saved(app, window, tmp_path):
    window.sequence.frames.setValue(10)
    window.sequence.start()
    assert pump(app, 15, lambda: "Saved" in window.logbox.toPlainText())
    path = next((tmp_path / "out").rglob("*.ser"))
    assert f"Saved {path} (10 frames" in window.logbox.toPlainText()


def test_recording_to_a_bad_folder_is_reported_and_ends(app, window, tmp_path):
    (tmp_path / "file").write_text("not a folder")
    window.capture.out_dir.setText(str(tmp_path / "file" / "sub"))
    window.sequence.frames.setValue(10)
    window.sequence.repeat.setValue(0)  # until stopped: it must not go on failing for ever
    window.sequence.start()
    assert pump(app, 15, lambda: window._failed_box is not None and not window.ctx.sequencer.active)
    assert window._failed_box.isVisible() and "Nothing was recorded" in window._failed_box.text()
    assert "The recording failed" in window.logbox.toPlainText()
    assert len(window.ctx.sequencer.results) == 1
    window._failed_box.close()


def test_mouse_wheel_scrolls_the_tab_instead_of_changing_a_value(app, window):
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QSlider

    def wheel(box, step):  # (through the window, as a real mouse's: an event sent to the box alone goes no further)
        QTest.wheelEvent(window.windowHandle(), QPointF(box.mapTo(window, box.rect().center())), QPoint(0, step))

    cap = window.capture
    window.resize(1700, 500)
    window.logbox.setFocus()
    pump(app, 0.2)
    area = window._scroll[cap]
    bar = area.verticalScrollBar()
    assert bar.maximum() > 0
    tried = 0
    for box in cap.findChildren(QAbstractSpinBox) + cap.findChildren(QComboBox) + cap.findChildren(QSlider):
        if not box.isVisible() or not box.isEnabled():
            continue
        area.ensureWidgetVisible(box)
        app.processEvents()
        value = next(getattr(box, k) for k in ("currentIndex", "value", "text") if hasattr(box, k))
        before, at = value(), bar.value()
        wheel(box, -120 if at < bar.maximum() else 120)
        assert value() == before, box.accessibleDescription()
        assert bar.value() != at, box.accessibleDescription()
        tried += 1
    assert tried > 10
    area.ensureWidgetVisible(cap.exp)
    window.activateWindow()
    cap.exp.setFocus()
    app.processEvents()
    if cap.exp.hasFocus():  # (after a click into it, the wheel does change it)
        before = cap.exp.value()
        wheel(cap.exp, 120)
        assert cap.exp.value() != before


def test_go_to_takes_the_name_as_typed(app, window):
    moon = window.moon
    moon.find.setText("Plato")  # no Enter
    moon.goto_target()
    assert moon.target is not None and moon.target.name == "Plato"
    assert "needs a connected mount" in window.logbox.toPlainText()
    moon.find.setText("Nowhere at all")
    moon.goto_target()
    assert moon.target is None and "no feature called “Nowhere at all”" in window.logbox.toPlainText()
