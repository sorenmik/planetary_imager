"""The tabs beside the live view: two rows, used as Qt's own tabs are, and a side pane that is no wider than it must."""
import os
import time
import weakref

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QToolButton  # noqa: E402

from planetary_imager.config import Settings  # noqa: E402
from planetary_imager.gui.main_window import MainWindow  # noqa: E402
from planetary_imager.gui.tab_rows import TabButton, TabRows  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def pump(sec: float) -> None:
    t = time.time()
    while time.time() - t < sec:
        QApplication.processEvents()
        time.sleep(0.005)


@pytest.fixture
def tabs(app):
    """a b c in the top row, d e in the bottom row"""
    t = TabRows(2, QToolButton())
    for name, row in (("a", 0), ("b", 0), ("d", 1), ("e", 1), ("c", 0)):  # (c comes last, but belongs to the top row)
        t.addTab(QLineEdit(name), name, row)
    t.resize(400, 200)
    t.show()
    t.activateWindow()
    pump(0.05)
    yield t
    t.close()


def names(t: TabRows) -> list[str]:
    return [t.tabText(i) for i in range(t.count())]


def button(t, name: str) -> TabButton:
    return next(b for b in t.findChildren(TabButton) if b.text() == name and b.isVisible())


def shown(t: TabRows) -> str:
    """The page that is seen, which must be the one of the marked tab."""
    page = next(t.widget(i) for i in range(t.count()) if t.widget(i).isVisible())
    assert page is t.widget(t.currentIndex())
    assert [b.text() for b in t.findChildren(TabButton) if b.isChecked() and b.isVisible()] == [page.text()]
    return page.text()


def test_two_rows(tabs):
    assert names(tabs) == ["a", "b", "c", "d", "e"] and [tabs.row(i) for i in range(5)] == [0, 0, 0, 1, 1]
    y = {n: button(tabs, n).mapTo(tabs, QPoint(0, 0)).y() for n in "abcde"}
    x = {n: button(tabs, n).mapTo(tabs, QPoint(0, 0)).x() for n in "abcde"}
    assert y["a"] == y["b"] == y["c"] < y["d"] == y["e"]
    assert x["a"] < x["b"] < x["c"] and x["d"] < x["e"] and x["a"] == x["d"]
    assert shown(tabs) == "a"


def test_a_click_and_the_keys_change_the_tab(tabs):
    QTest.mouseClick(button(tabs, "d"), Qt.MouseButton.LeftButton)
    assert shown(tabs) == "d"
    QTest.mouseClick(button(tabs, "d"), Qt.MouseButton.LeftButton)  # again: it stays
    assert shown(tabs) == "d"
    # Ctrl+Tab from a field on the page, through both rows and round
    for back, want in ((False, "e"), (False, "a"), (True, "e"), (True, "d"), (True, "c")):
        page = tabs.widget(tabs.currentIndex())
        QTest.keyClick(page, Qt.Key.Key_Backtab if back else Qt.Key.Key_Tab,
                       Qt.KeyboardModifier.ControlModifier | (Qt.KeyboardModifier.ShiftModifier if back
                                                              else Qt.KeyboardModifier.NoModifier))
        assert shown(tabs) == want
    b = button(tabs, "c")
    b.setFocus()
    QTest.keyClick(b, Qt.Key.Key_Left)  # the arrow keys, when a tab has the focus
    assert shown(tabs) == "b"


def test_taking_a_tab_out_and_putting_it_back(tabs):
    pages = {n: tabs.widget(i) for i, n in enumerate("abcde")}
    tabs.setCurrentIndex(1)
    tabs.removeTab(3)  # not the current one
    assert names(tabs) == ["a", "b", "c", "e"] and shown(tabs) == "b"
    tabs.removeTab(1)
    assert names(tabs) == ["a", "c", "e"] and shown(tabs) == "c"  # the next in its row
    tabs.removeTab(1)
    assert shown(tabs) == "a"  # c was the last in its row: the one before, not the other row
    assert tabs.indexOf(pages["b"]) == -1 and tabs.row(1) == 1
    for i, n, row in ((1, "b", 0), (2, "c", 0), (3, "d", 1)):
        assert tabs.insertTab(i, pages[n], n, row) == i
    assert names(tabs) == ["a", "b", "c", "d", "e"] and shown(tabs) == "a"
    while tabs.count():
        tabs.removeTab(0)
    assert tabs.currentIndex() == -1 and tabs.tabText(-1) == "" and tabs.widget(-1) is None


def test_a_tab_taken_out_does_not_hold_the_others(app):
    """Its button did until it was deleted, and that then deleted its own parent: the program ended without a word, in
    whatever test came next."""
    t = TabRows(1, QToolButton())
    for name in "ab":
        t.addTab(QLineEdit(name), name, 0)
    while t.count():
        t.removeTab(0)
    left = weakref.ref(t)
    del t
    assert left() is None
    pump(0.05)


def test_double_click_and_right_click_tell_which_tab(tabs):
    got = []
    tabs.double_clicked.connect(lambda i: got.append(tabs.tabText(i)))
    tabs.menu_wanted.connect(lambda i, where: got.append((tabs.tabText(i), where)))
    b = button(tabs, "e")
    QTest.mouseDClick(b, Qt.MouseButton.LeftButton)
    QTest.mouseDClick(b, Qt.MouseButton.RightButton)
    b.customContextMenuRequested.emit(QPoint(3, 4))
    assert got == ["e", ("e", b.mapToGlobal(QPoint(3, 4)))]


@pytest.fixture
def window(app, tmp_path):
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    w.resize(1366, 700)  # a small laptop's screen
    w.show()
    pump(0.3)
    yield w
    w.cam_btn.setChecked(False)
    w.close()


def test_the_window_has_adjusting_above_and_recording_below(window):
    t = window.tabs
    assert [[t.tabText(i) for i in range(t.count()) if t.row(i) == r] for r in (0, 1)] == [
        ["Setup", "Mount", "Collimation", "Focus", "ADC", "Simulator"],
        ["Capture", "Sequence", "Moon", "Moon mosaic", "Flats and darks"]]
    QTest.mouseDClick(button(t, "Focus"), Qt.MouseButton.LeftButton)  # in its own window
    assert list(window._detached) == [window.focus] and "Focus" not in names(t)
    window._detached[window.focus].close()
    assert [window._panel_at(i) for i in range(t.count())] == window.tab_order
    assert t.tabText(t.currentIndex()) == "Focus" and t.row(t.currentIndex()) == 0


def test_a_button_in_its_own_window_puts_a_tab_back(window):
    """On Linux that window may have no X."""
    for p in window.tab_order:
        window.detach_panel(p)
        own = window._detached[p]
        pump(0.05)
        assert own.back.isVisible() and own.rect().contains(own.back.geometry()), p.title
        assert own.back.geometry().bottom() < window._scroll[p].geometry().top(), p.title  # (not over the panel)
        assert not own.back.hasFocus(), p.title  # (the space bar would put the tab back)
        QTest.mouseClick(own.back, Qt.MouseButton.LeftButton)
        assert not window._detached and window._panel_at(window.tabs.currentIndex()) is p
        assert [window._panel_at(i) for i in range(window.tabs.count())] == window.tab_order


def sideways(w: MainWindow) -> dict:
    """The tabs that must be scrolled sideways: tab -> pixels."""
    out = {}
    for i in range(w.tabs.count()):
        w.tabs.setCurrentIndex(i)
        pump(0.05)
        if n := w.tabs.widget(i).horizontalScrollBar().maximum():
            out[w.tabs.tabText(i)] = n
    return out


def test_the_side_pane_is_narrow_and_shows_every_tab_whole(window):
    w = window
    # Compared with ten tabs in one row, as it was: the fonts of a test computer say nothing about pixels
    one_row = sum(b.width() for b in w.tabs.findChildren(TabButton))
    assert w.tabs.width() < 0.85 * one_row
    assert w.tabs.width() >= w.tabs.head_width() and not sideways(w)
    w.cam_combo.setCurrentText("Simulator ASI178MC")  # a colour camera: more controls, and exposures of up to 2000 s
    w.cam_btn.setChecked(True)
    pump(0.6)
    assert w.tabs.width() < 0.85 * one_row and not sideways(w)


def test_the_side_pane_grows_when_a_camera_needs_it_but_not_after_a_drag(window):
    w = window
    w.resize(1900, 900)
    pump(0.1)
    before = w.tabs.width()
    note = QLabel("x")
    note.setFixedWidth(before + 60)  # a control that comes with the camera
    w.capture.layout().addWidget(note)
    w.cam_combo.setCurrentText("Simulator ASI178MC")
    w.cam_btn.setChecked(True)
    pump(0.5)
    wide = w.tabs.width()
    assert wide >= before + 60 and not sideways(w)
    note.setFixedWidth(10)
    w.cam_btn.setChecked(False)
    w.cam_btn.setChecked(True)
    pump(0.5)
    assert w.tabs.width() == wide  # never narrower by itself: the picture would jump
    note.setFixedWidth(wide + 50)
    w._split.splitterMoved.emit(500, 1)  # the user chose a width
    w.cam_btn.setChecked(False)
    w.cam_btn.setChecked(True)
    pump(0.5)
    assert w.tabs.width() == wide


def test_tabs_look_like_tabs(app):
    """The app's style for buttons (a filled box when pressed in) must not reach the tabs."""
    from planetary_imager.gui import theme

    old = app.styleSheet()
    theme.apply(app)
    try:
        t = TabRows(2, QPushButton())
        for n, row in (("one", 0), ("two", 0), ("three", 1)):
            t.addTab(QLabel(n), n, row)
        t.show()
        pump(0.05)
        img = {n: button(t, n).grab().toImage() for n in ("one", "two")}
        for im in img.values():  # the marked tab has the same background as the others ...
            assert im.pixelColor(6, 6) == img["two"].pixelColor(6, 6)
        h = img["one"].height()  # ... and an orange line below it
        line = [[im.pixelColor(im.width() // 2, y).name() for y in range(h)] for im in (img["one"], img["two"])]
        assert theme.ORANGE.lower() in line[0] and theme.ORANGE.lower() not in line[1]
        t.close()
    finally:
        app.setStyleSheet(old)
