"""The keyboard shortcuts: what each key does, and that it does nothing while the user types or while it would do harm."""
import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from planetary_imager.gui import shortcuts  # noqa: E402
from planetary_imager.gui.shortcuts import KEYS, next_exposure, next_gain  # noqa: E402
from planetary_imager.hardware.camera import GAIN_DB10, GAIN_PERCENT, ControlRange  # noqa: E402


def test_exposure_steps():
    def steps(ms, up, n, lo=0.032, hi=60000.0):
        for _ in range(n):
            ms = next_exposure(ms, up, lo, hi)
        return ms

    assert steps(5.0, True, 1) == 6.4 and steps(5.0, False, 1) == 4.0
    for ms in (0.1, 0.8, 1.0, 1.25, 12.5, 640.0):  # three steps: twice, and half
        assert steps(ms, True, 3) == pytest.approx(2 * ms, rel=0.03)
        assert steps(ms, False, 3) == pytest.approx(ms / 2, rel=0.03)
    assert steps(7.3, True, 1) == 8.0 and steps(7.3, False, 1) == 6.4  # a typed one: the nearest of the series
    assert steps(1.999, True, 1) == 2.5 and steps(2.001, False, 1) == 1.6  # what a camera made of 2 ms
    assert steps(0.04, False, 3) == 0.032 and steps(50000.0, True, 3) == 60000.0  # the camera's own ends


def test_gain_steps_are_a_decibel_on_every_camera():
    zwo = ControlRange("gain", 0, 510, 200, unit=GAIN_DB10)
    assert next_gain(250, True, zwo) == 260 and next_gain(250, False, zwo) == 240
    assert next_gain(505, True, zwo) == 510 and next_gain(4, False, zwo) == 0
    touptek = ControlRange("gain", 100, 5000, 100, unit=GAIN_PERCENT)
    assert next_gain(100, True, touptek) == 112 and next_gain(2000, True, touptek) == 2244
    asi120 = ControlRange("gain", 0, 100, 50)  # (no known unit)
    assert next_gain(50, True, asi120) == 53 and next_gain(53, False, asi120) == 50
    index = ControlRange("gain", 0, 3, 0)  # (an ASCOM camera's list of gains)
    assert next_gain(1, True, index) == 2 and next_gain(1, False, index) == 0


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def pump(app, seconds, until=None):
    t = time.time()
    while time.time() - t < seconds and not (until is not None and until()):
        app.processEvents()
        time.sleep(0.01)
    return until is None or until()


@pytest.fixture
def window(app, tmp_path):
    from PySide6.QtTest import QTest

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    w = MainWindow(Settings(out_dir=str(tmp_path / "out"), lookback_s=0.0))
    w.show()
    w.cam_combo.setCurrentText("Simulator ASI178MC")
    w.cam_btn.setChecked(True)
    assert pump(app, 60, lambda: w.ctx.engine.frames > 0 and not w.capture._ae_once)  # (auto exposure, once)
    w.activateWindow()
    assert QTest.qWaitForWindowActive(w)
    w.view.setFocus()
    yield w
    w.close()
    pump(app, 0.1)


def press(where, key, shift=False):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    time.sleep(1.5 * shortcuts.HELD_S)  # (a hand, not a key held down)
    QTest.keyClick(where, getattr(Qt.Key, f"Key_{key}"),
                   Qt.KeyboardModifier.ShiftModifier if shift else Qt.KeyboardModifier.NoModifier)


def test_exposure_gain_and_auto(app, window):
    cap, cam, view = window.capture, window.ctx.camera, window.view
    cap.exp.setValue(5.0)
    cap.gain.setValue(200)
    press(view, "E")
    assert cam.get_control("exposure") == 6400 and cap.exp.value() == 6.4 and view.said == "Exposure 6.4 ms"
    press(view, "E", shift=True)
    assert cam.get_control("exposure") == 5000
    press(view, "G")
    assert cam.get_control("gain") == 210 and view.said == "Gain 210"
    press(view, "G", shift=True)
    assert cam.get_control("gain") == 200
    cap.gain.setValue(cap.gain.maximum() - 3)
    press(view, "G")
    assert cap.gain.value() == cap.gain.maximum() and view.said.endswith(": the highest")
    press(view, "A")
    assert cap._ae_once and view.said == "Auto once"
    assert pump(app, 10, lambda: not view.said)  # (only for a moment)
    window.cam_btn.setChecked(False)
    press(view, "E")
    assert view.said == "Exposure: connect a camera first"


def test_zoom_keys(app, window):
    view = window.view
    view.set_zoom("fit")
    press(view, "Z")
    assert view.zoom == 100.0 and window.ctx.settings.view_zoom == 100.0
    press(view, "Plus")
    assert view.zoom_percent() > 100.0 and window.ctx.settings.view_zoom == view.zoom
    press(view, "Minus")
    assert view.zoom == 100.0
    press(view, "Z")
    assert view.zoom == "fit"


def test_a_key_held_down_does_not_run_away(app, window, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(shortcuts.time, "monotonic", lambda: now[0])
    key = next(k for k in KEYS if k.does == "longer")
    window.capture.exp.setValue(1.0)
    for _ in range(31):  # a second of Windows' key repeat
        window.shortcuts.press(key)
        now[0] += 1 / 31
    assert 3.0 <= window.capture.exp.value() <= 6.4
    before = window.capture.exp.value()
    now[0] += 1.0
    for _ in range(3):  # quick presses all count
        window.shortcuts.press(key)
        now[0] += 0.1
    assert window.capture.exp.value() == pytest.approx(2 * before)


def test_record_key_and_what_waits_for_it(app, window, monkeypatch):
    view, cap = window.view, window.capture
    window.sequence.frames.setValue(0)
    window.sequence.seconds.setValue(0)
    press(view, "R")
    assert pump(app, 20, lambda: window.ctx.engine.record_status().get("frames", 0) > 3)
    monkeypatch.setattr(window.shortcuts, "_recorded", time.monotonic())  # (a slow computer took its time)
    press(view, "R")  # a bumped key
    assert window.busy() and window.rec_btn.text() == "■ Stop"
    before = cap.exp.value(), cap.gain.value()
    for key in ("E", "G", "A"):
        press(view, key)
        assert "not while recording" in view.said
    assert (cap.exp.value(), cap.gain.value()) == before and not cap._ae_once
    press(view, "P")
    assert window.preview_btn.isChecked() and window.busy() and "until the recording is stopped" in view.said
    monkeypatch.setattr(window.shortcuts, "_recorded", time.monotonic() - shortcuts.RECORD_AGAIN_S)
    press(view, "R")
    assert pump(app, 20, lambda: not window.busy())
    assert pump(app, 20, lambda: "Saved" in window.logbox.toPlainText()), window.logbox.toPlainText()
    press(view, "P")
    assert not window.preview_btn.isChecked()
    press(view, "P")
    assert window.preview_btn.isChecked()


def test_no_recording_while_the_best_exposure_is_measured(app, window, monkeypatch):
    monkeypatch.setattr(window.capture, "_advising", object())
    window.show_recording()
    press(window.view, "R")
    assert not window.busy() and "being measured" in window.view.said


def test_typing_stays_typing(app, window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    cap = window.capture
    cap.target.setFocus()
    cap.target.clear()
    QTest.keyClicks(cap.target, "Regaz-+")
    assert cap.target.text() == "Regaz-+" and not window.busy()
    press(cap.target, "Return")  # Enter: the typing is done
    assert pump(app, 5, lambda: not cap.target.hasFocus())
    # a number box takes no letters: they work in it, and what is typed counts
    cap.exp.setFocus()
    cap.exp.selectAll()
    QTest.keyClicks(cap.exp, "4")
    press(cap.exp, "E")
    assert cap.exp.value() == 5.0 and window.ctx.camera.get_control("exposure") == 5000
    cap.exp.selectAll()
    QTest.keyClicks(cap.exp, "8")
    press(cap.exp, "Return")
    assert pump(app, 5, lambda: not cap.exp.hasFocus()) and cap.exp.value() == 8.0
    # a click on the picture leaves a field too
    cap.target.setFocus()
    QTest.mouseClick(window.view, Qt.MouseButton.LeftButton)
    assert window.view.hasFocus()


def test_a_text_field_does_not_get_the_keyboard_back_with_its_tab(app, window):
    window.capture.target.setFocus()
    window.tabs.setCurrentWidget(window._scroll[window.moon])
    window.tabs.setCurrentWidget(window._scroll[window.capture])
    app.processEvents()
    assert not window.capture.target.hasFocus()


def test_the_moon_search_takes_its_letters(app, window):
    """The list of names opens while one types: the shortcuts must not take the letters then."""
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    window.tabs.setCurrentWidget(window._scroll[window.moon])
    find = window.moon.find
    find.setFocus()
    for c in "Plage":
        QTest.keyClicks(QApplication.activePopupWidget() or find, c)
        app.processEvents()
    assert find.text() == "Plage" and window.preview_btn.isChecked()
    popup = QApplication.activePopupWidget()
    if popup is not None:
        popup.close()


def test_an_open_list_finds_by_letter(app, window):
    body, cap = window.capture.body, window.capture
    cap.gain.setValue(200)
    body.showPopup()
    app.processEvents()
    body.view().setCurrentIndex(body.model().index(body.findText("Jupiter"), 0))
    press(body.view(), "G")
    assert body.view().currentIndex().data() == "Generic" and cap.gain.value() == 200
    press(body.view(), "P")
    assert window.preview_btn.isChecked()
    body.hidePopup()
    app.processEvents()
    press(window.view, "G")
    assert cap.gain.value() == 210


def test_a_detached_tab_has_the_keys_too(app, window):
    from PySide6.QtTest import QTest

    window.detach_panel(window.focus)
    own = window._detached[window.focus]
    own.activateWindow()
    assert QTest.qWaitForWindowActive(own)
    window.capture.exp.setValue(5.0)
    press(own, "E")
    assert window.capture.exp.value() == 6.4
    own.close()


def test_help_stays_open_beside_the_work(app, window):
    """The list of keys is there to be read while one tries them."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    press(window.view, "F1")
    helping = window._help
    assert helping.isVisible() and helping.tabs.tabText(helping.tabs.currentIndex()) == "Shortcuts"
    text = helping.keys.toPlainText()
    assert all(k.shown in text and k.text in text for k in KEYS)
    # above the main window, which goes on: neither blocked nor without the keyboard
    assert helping.windowType() == Qt.WindowType.Tool and helping.parentWidget() is window
    assert not helping.isModal() and helping.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    window.capture.exp.setValue(5.0)
    press(window.view, "E")
    assert window.capture.exp.value() == 6.4
    # after a click into it the keys work there too, on every tab of it
    helping.activateWindow()
    assert QTest.qWaitForWindowActive(helping)
    for page, inside in ((helping.keys, helping.keys), (helping.guide, helping.guide.view),
                         (helping.design, helping.design.view), (helping.about, helping.about),
                         (helping.licences, helping.licences)):
        helping.tabs.setCurrentWidget(page)
        inside.setFocus()
        window.capture.exp.setValue(5.0)
        press(inside, "E")
        assert window.capture.exp.value() == 6.4, helping.tabs.tabText(helping.tabs.currentIndex())
    # but what is typed in Find is text
    helping.open("user-guide.md")
    helping.guide.find.setFocus()
    press(helping.guide.find, "E")
    press(helping.guide.find, "Plus")
    assert helping.guide.find.text() == "e+" and window.capture.exp.value() == 6.4
    # F1 brings its list to the front, then closes the window, which comes back where it was
    helping.move(QPoint(40, 50))
    press(helping.guide.view, "F1")
    assert helping.isVisible() and helping.shows("shortcuts")
    press(helping.keys, "F1")
    assert not helping.isVisible()
    window.activateWindow()
    assert QTest.qWaitForWindowActive(window)
    press(window.view, "F1")
    assert window._help is helping and helping.isVisible() and helping.pos() == QPoint(40, 50)
    window.help_btn.click()
    assert not helping.isVisible()
    window.help_btn.click()
    window.close()
    assert not helping.isVisible()
