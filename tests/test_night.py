"""Night mode: every window in red alone, but for the live picture, which keeps its colours and is only dimmed."""
import os
import time

import numpy as np
import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QImage, QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QToolTip, QWidget  # noqa: E402

from planetary_imager.config import Settings  # noqa: E402
from planetary_imager.gui import night, theme  # noqa: E402
from planetary_imager.gui.main_window import MainWindow  # noqa: E402
from planetary_imager.hardware.camera import Frame, Roi  # noqa: E402


@pytest.fixture
def app():
    app = QApplication.instance() or QApplication([])
    if app.styleSheet() != theme.stylesheet():  # (Qt restyles every window that earlier tests left: a minute each time)
        theme.apply(app)
    return app


@pytest.fixture
def make(app, tmp_path):
    made = []

    def window(**kw):
        w = MainWindow(Settings(out_dir=str(tmp_path / "out"), lookback_s=0.0, **kw))
        made.append(w)
        w.resize(1500, 860)
        w.show()
        pump(app, 0.2)
        return w

    yield window
    for w in made:
        w.close()


def pump(app, sec, until=lambda: False):
    end = time.time() + sec
    while time.time() < end and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


def pixels(w) -> np.ndarray:
    """A window as it is shown: rows × columns × blue, green, red."""
    img = w.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
    return np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.width(), 4)[..., :3].copy()


def is_red(px) -> bool:
    return not px[..., :2].any() and px[..., 2].max() > 100


def layers():
    return [w for w in QApplication.allWidgets() if w.objectName() == night.NAME]


def test_how_bright_it_looks_in_red():
    px = np.array([[(255, 255, 255, 255), (0, 0, 0, 255), (0, 138, 255, 200), (90, 190, 60, 255), (0, 0, 77, 255)]], np.uint8)
    night.redden(px)
    white, black, orange, green, red = px[0]
    assert tuple(white) == (0, 0, 255, 255) and tuple(black) == (0, 0, 0, 255)
    assert not px[..., :2].any() and orange[3] == 200
    assert 150 < orange[2] < 220 and 120 < green[2] < orange[2]  # what is less bright stays so
    assert red[2] == 77  # (what is red alone is done already)
    many = np.random.default_rng(1).integers(0, 256, (700, 333, 4), np.uint8)
    part = many[5:-7, 11:-3]  # more than one strip, out of the middle of a picture
    frame = many.copy()
    night.redden(part)
    once = many.copy()
    assert not part[..., :2].any() and np.array_equal(many[:5], frame[:5]) and np.array_equal(many[:, :11], frame[:, :11])
    night.redden(part)
    assert np.array_equal(many, once)
    assert np.all(np.diff(night.LIFT.astype(int)) >= 0)


def test_the_whole_window_but_the_live_picture(app, make):
    w = make()
    w.cam_combo.setCurrentText("Simulator ASI178MC")
    w.cam_btn.setChecked(True)
    assert pump(app, 60, lambda: w.ctx.engine.frames > 0 and not w.capture._ae_once)
    pump(app, 0.5)
    w.preview_btn.setChecked(False)  # (the same picture from here on)
    pump(app, 0.2)
    w.view.overlays.marker = None  # (the + follows the planet, which moves about: it may be in the part compared below)
    day = pixels(w)
    assert not is_red(day) and not layers()
    w.activateWindow()
    assert QTest.qWaitForWindowActive(w)
    w.view.setFocus()
    QTest.keyClick(w.view, Qt.Key.Key_N)
    assert w.night_b.isChecked() and w.ctx.settings.night_mode
    pump(app, 0.2)
    px = pixels(w)
    at = w.view.mapTo(w, QPoint(0, 0))
    live = np.zeros(px.shape[:2], bool)
    live[at.y():at.y() + w.view.height(), at.x():at.x() + w.view.width()] = True
    inset = w.object_view.geometry().translated(at)
    live[inset.top():inset.bottom() + 1, inset.left():inset.right() + 1] = False  # the Object view lies on it
    assert w.object_view.isVisible() and is_red(px[~live])
    # the picture: the middle of the live view, where the planet is; dimmed, by as much as the slider says
    cy, cx = at.y() + w.view.height() // 2, at.x() + w.view.width() // 2
    middle = np.s_[cy + 10:cy + 60, cx + 10:cx + 60]  # (beside the marks, which are not dimmed)
    taken = w.view._frame.data.copy()
    assert day[middle][..., 1].max() > 60 and w.dimmer.isVisible() and w.dimmer.slider.value() == 50
    for percent in (50, 20, 100):
        w.dimmer.slider.setValue(percent)
        pump(app, 0.05)
        shown = pixels(w)
        assert np.abs(shown[middle] - day[middle] * (percent / 100)).max() <= 2, percent
        assert is_red(shown[~live]) and w.dimmer.percent.text() == f"{percent} %"
    assert np.array_equal(pixels(w)[middle], day[middle])  # (at 100 % as by day)
    # red too, if wanted: with the marks, and as bright as the slider says
    w.dimmer.red.click()
    pump(app, 0.05)
    full = pixels(w)
    assert is_red(full) and w.ctx.settings.night_red and full[middle][..., 2].max() > 60
    w.dimmer.slider.setValue(40)
    pump(app, 0.05)
    dim = pixels(w)
    assert is_red(dim) and 0 < dim[middle][..., 2].mean() < 0.6 * full[middle][..., 2].mean()
    w.dimmer.red.click()
    w.dimmer.slider.setValue(100)
    pump(app, 0.05)
    assert np.array_equal(pixels(w)[middle], day[middle]) and not w.ctx.settings.night_red
    assert np.array_equal(w.view._frame.data, taken) and w.ctx.settings.night_preview == 100
    w.dimmer.slider.setValue(30)
    # and back
    QTest.keyClick(w.view, Qt.Key.Key_N)
    pump(app, 0.2)
    assert not w.ctx.settings.night_mode and np.array_equal(pixels(w)[middle], day[middle])  # (by day never dimmed)
    assert not w.dimmer.isVisible() and w.ctx.settings.night_preview == 30
    assert pixels(w)[~live][..., :2].any() and not layers()


def test_what_changes_and_what_opens_is_red_too(app, make):
    w = make()
    w.night_b.click()
    pump(app, 0.1)
    assert is_red(pixels(w))  # (without a camera all of it: the live view's text and the start screen too)
    for p in w.tab_order:
        w.tabs.setCurrentWidget(w._scroll[p])
        app.processEvents()
        assert is_red(pixels(w)), p.title
    w.resize(1700, 940)
    w.log("a new message")
    pump(app, 0.1)
    assert is_red(pixels(w))
    w.help_btn.click()
    w.detach_panel(w.collimation)
    menu = QMenu(w)
    menu.addAction("Detach")
    menu.popup(QPoint(50, 50))
    app.processEvents()
    assert is_red(pixels(menu))
    menu.close()
    w.cam_combo.showPopup()
    app.processEvents()
    assert is_red(pixels(w.cam_combo.view().window()))
    w.cam_combo.hidePopup()
    QToolTip.showText(QPoint(60, 60), "What it does", w)
    tips = [t for t in app.topLevelWidgets() if t.metaObject().className() == "QTipLabel" and t.isVisible()]
    assert tips and is_red(pixels(tips[0]))
    QToolTip.hideText()
    box = QMessageBox(QMessageBox.Icon.Warning, "The Sun", "Is the solar filter on?", parent=w)
    box.open()
    app.processEvents()
    assert is_red(pixels(box))
    box.close()
    beside = [w._help, w._detached[w.collimation]]
    assert all(is_red(pixels(x)) for x in beside)
    assert QCoreApplication.testAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)  # (Windows' own are white)
    w.night_b.click()
    app.processEvents()
    assert not any(is_red(pixels(x)) for x in [w, *beside])
    assert not QCoreApplication.testAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)


def test_the_layer_is_in_nobodys_way(app, make):
    w = make()
    w.night_b.click()
    app.processEvents()
    assert w.childAt(w.night_b.mapTo(w, w.night_b.rect().center())) is w.night_b  # (the mouse goes through)
    late = QWidget(w)  # something put on the window later
    late.setStyleSheet("background: #20ff40;")
    late.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    late.setGeometry(1200, 200, 200, 100)
    late.show()
    app.processEvents()
    assert is_red(pixels(w)[200:300, 1200:1400])
    assert len([x for x in layers() if x.parentWidget() is w]) == 1


def test_the_slider_comes_and_goes(app, make, monkeypatch):
    monkeypatch.setattr(night.Dimmer, "STAYS_MS", 150)
    w = make()
    view, bar = w.view, w.dimmer
    w.night_b.click()
    assert not bar.isVisible()  # (no picture yet: nothing to dim)
    view.set_frame(Frame(np.full((480, 640), 200, np.uint8), Roi(0, 0, 640, 480, 1), None, time.time(), 1))
    here, there = QPoint(60, 300), QPoint(90, 320)

    def mouse(at):  # (QTest.mouseMove gives none without a real screen)
        app.sendEvent(view, QMouseEvent(QEvent.Type.MouseMove, QPointF(at), QPointF(view.mapToGlobal(at)),
                                        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))

    mouse(here)
    assert pump(app, 2, bar.isVisible)
    r = bar.geometry().translated(view.mapTo(w, QPoint(0, 0)))
    assert is_red(pixels(w)[r.top():r.bottom() + 1, r.left():r.right() + 1])
    assert view.rect().contains(bar.geometry()) and abs(bar.geometry().center().x() - view.rect().center().x()) <= 1
    assert pump(app, 2, lambda: not bar.isVisible())  # left alone
    mouse(here)
    assert not bar.isVisible()  # (the mouse has not moved)
    mouse(there)
    assert pump(app, 2, bar.isVisible)
    monkeypatch.setattr(bar, "underMouse", lambda: True)
    pump(app, 0.5)
    assert bar.isVisible()  # the mouse is on it
    # a click on it, beside the slider, is none on the picture (it could move the telescope)
    clicks = []
    view.clicked.connect(lambda *a: clicks.append(a))
    for spot in (QPoint(4, 4), bar.percent.geometry().center()):
        QTest.mouseClick(bar.childAt(spot) or bar, Qt.MouseButton.LeftButton)
    pump(app, QApplication.doubleClickInterval() / 1000 + 0.2)
    assert not clicks and app.focusWidget() is view  # (the keyboard goes where a click on the picture takes it)
    monkeypatch.setattr(bar, "underMouse", lambda: False)
    assert pump(app, 2, lambda: not bar.isVisible()) and app.focusWidget() is view
    w.night_b.click()
    mouse(here)
    assert not bar.isVisible()  # by day


def test_it_is_remembered(app, make):
    w = make(night_mode=True, night_preview=35, night_red=True)
    assert w.night_b.isChecked() and is_red(pixels(w)) and w.dimmer.slider.value() == 35 and w.view.night_light == 0.35
    assert w.dimmer.red.isChecked() and w.view.night_red
    w.close()
    assert w.ctx.settings.night_mode and not w.night.on
    pump(app, 0.05)
    assert not is_red(pixels(make()))
