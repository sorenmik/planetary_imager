"""The live view's zoom: percent of the camera's pixels, Fit, steps around the pointer, panning, and clicks
that are not drags or double-clicks (offscreen Qt)."""
import os
import time

import numpy as np
import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from planetary_imager.gui.live_view import ZOOM_STEPS, fmt_zoom, zoom_steps  # noqa: E402
from planetary_imager.hardware.camera import Frame, Roi  # noqa: E402


def test_zoom_steps_put_fit_in_its_place():
    assert zoom_steps(250.0) == [12.5, 25.0, 100 / 3, 50.0, 200 / 3, 100.0, 150.0, 200.0, "fit", 300.0, 400.0,
                                 600.0, 800.0, 1200.0, 1600.0]
    assert zoom_steps(100.5)[5] == "fit" and 100.0 not in zoom_steps(100.5)  # (Fit stands for 100 %)
    assert zoom_steps(5.0)[0] == "fit" and zoom_steps(5.0)[1] == ZOOM_STEPS[0]  # a big sensor: Fit is smallest
    assert zoom_steps(3000.0)[-1] == "fit"  # a tiny region: Fit is largest
    assert fmt_zoom(100.0) == "100 %" and fmt_zoom(12.5) == "12.5 %" and fmt_zoom(37.4) == "37 %"


@pytest.fixture
def view():
    from PySide6.QtWidgets import QApplication

    from planetary_imager.gui.live_view import LiveView

    app = QApplication.instance() or QApplication([])
    v = LiveView()
    v.resize(800, 600)
    v.show()
    app.processEvents()
    data = np.zeros((240, 320), np.uint8)
    data[100:140, 140:180] = 200
    v.set_frame(Frame(data, Roi(1000, 500, 320, 240, 1), None, time.time(), 1))
    yield v, app
    v.close()


def _wheel(v, pos, notches):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    e = QWheelEvent(QPointF(pos), QPointF(v.mapToGlobal(QPoint(int(pos.x()), int(pos.y())))), QPoint(0, 0),
                    QPoint(0, 120 * notches), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.NoScrollPhase, False)
    v.wheelEvent(e)


def test_fit_then_steps_down_to_true_pixels_and_below(view):
    from PySide6.QtCore import QPointF

    v, _ = view
    dpr = v.devicePixelRatioF()
    fit = min(800 / 320, 600 / 240) * dpr * 100
    assert v.zoom == "fit" and v.zoom_percent() == pytest.approx(fit)
    assert v.zoom_text().startswith("Fit · ")
    seen = []
    for _ in range(12):  # zoom out: through 100 % (one camera pixel per screen pixel) to 12.5 %
        _wheel(v, QPointF(400, 300), -1)
        seen.append(v.zoom)
    assert 100.0 in seen and v.zoom == 12.5 and v.zoom_text().startswith("12.5 %")
    assert v._geometry()[0] == pytest.approx(0.125 / dpr)
    v.arcsec_per_px = 0.2
    v.set_zoom(100.0)
    assert "100 %" in v.zoom_text() and "0.20″ per screen px" in v.zoom_text()
    v.set_zoom(200.0)
    assert "0.10″ per screen px" in v.zoom_text()


def test_zoom_keeps_the_point_under_the_pointer(view):
    from PySide6.QtCore import QPointF

    v, _ = view
    at = QPointF(500, 350)
    before = v._sensor_at(at)
    _wheel(v, at, 2)
    assert v.zoom != "fit" and v.zoom_percent() > min(800 / 320, 600 / 240) * v.devicePixelRatioF() * 100
    after = v._sensor_at(at)
    assert after == pytest.approx(before, abs=0.6)
    # back to Fit: centred again, nothing panned
    v.set_zoom("fit")
    assert v._pan == QPointF(0, 0)


def test_drag_pans_but_does_not_click_and_a_click_waits_for_a_double_click(view):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    v, app = view
    clicks = []
    v.clicked.connect(lambda x, y: clicks.append((x, y)))
    v.set_zoom(800.0)
    assert v.pannable()
    s, ox, oy = v._geometry()
    QTest.mousePress(v, Qt.MouseButton.LeftButton, pos=QPoint(400, 300))
    QTest.mouseMove(v, QPoint(460, 330))
    QTest.mouseRelease(v, Qt.MouseButton.LeftButton, pos=QPoint(460, 330))
    s2, ox2, oy2 = v._geometry()
    assert (ox2 - ox, oy2 - oy) == pytest.approx((60, 30)) and s2 == s
    # panned as far as it goes: the image's edge stays at the view's edge
    for _ in range(5):
        QTest.mousePress(v, Qt.MouseButton.LeftButton, pos=QPoint(100, 100))
        QTest.mouseMove(v, QPoint(700, 500))
        QTest.mouseRelease(v, Qt.MouseButton.LeftButton, pos=QPoint(700, 500))
    _, ox3, oy3 = v._geometry()
    assert ox3 == pytest.approx(0) and oy3 == pytest.approx(0)
    t = time.time()
    while time.time() - t < 1.0:
        app.processEvents()
    assert clicks == []  # drags are not clicks
    QTest.mouseClick(v, Qt.MouseButton.LeftButton, pos=QPoint(50, 50))
    assert clicks == []  # (waits: it may be the first half of a double-click)
    t = time.time()
    while not clicks and time.time() - t < 2.0:
        app.processEvents()
    x, y = clicks[0]
    s, ox, oy = v._geometry()
    assert x == pytest.approx(1000 + (50 - ox) / s - 0.5) and y == pytest.approx(500 + (50 - oy) / s - 0.5)


def test_double_click_toggles_fit_and_100_percent_without_a_click(view):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    v, app = view
    clicks, saved = [], []
    v.clicked.connect(lambda x, y: clicks.append((x, y)))
    v.zoom_changed = saved.append
    QTest.mouseClick(v, Qt.MouseButton.LeftButton, pos=QPoint(400, 300))
    QTest.mouseDClick(v, Qt.MouseButton.LeftButton, pos=QPoint(400, 300))
    assert v.zoom == 100.0 and saved == [100.0]
    QTest.mouseDClick(v, Qt.MouseButton.LeftButton, pos=QPoint(400, 300))
    assert v.zoom == "fit" and saved == [100.0, "fit"]
    t = time.time()
    while time.time() - t < 1.0:
        app.processEvents()
    assert clicks == []


def _magenta(widget) -> np.ndarray:
    """Where the widget shows something in that colour (a mask)."""
    from PySide6.QtGui import QImage

    img = widget.grab().toImage().convertToFormat(QImage.Format.Format_RGB888)
    a = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3]
    a = a.reshape(img.height(), img.width(), 3).astype(int)
    return (a[..., 0] > 120) & (a[..., 1] < 90) & (a[..., 2] > 120)


def test_names_stay_inside_the_picture(view):
    """At its edge they ran over the black beside it."""
    from PySide6.QtGui import QColor

    v, app = view
    v.resize(1000, 500)  # wider than the picture
    app.processEvents()
    corners = [v.sensor_to_widget(x, y) for x, y in ((1000, 500), (1320, 740))]
    x0, y0, x1, y1 = corners[0].x(), corners[0].y(), corners[1].x(), corners[1].y()
    assert x0 > 100 and x1 < 900
    for at in ((1001, 501), (1318, 620), (1003, 738), (1160, 501)):
        v.overlays.labels = [(*at, "Montes Apenninus and more", QColor(255, 0, 255), True)]
        v.update()
        app.processEvents()
        ys, xs = np.nonzero(_magenta(v))
        assert len(xs) > 30, at
        assert xs.min() >= x0 - 2 and xs.max() <= x1 + 2 and ys.min() >= y0 - 2 and ys.max() <= y1 + 2, at
    v.overlays.labels = [(990, 620, "Beside it", QColor(255, 0, 255), True)]  # its place is not in the picture
    v.update()
    app.processEvents()
    assert not _magenta(v).any()


def test_the_object_views_compass_covers_no_name(view):
    from PySide6.QtGui import QPixmap

    from planetary_imager.gui.object_view import CANVAS, COMPASS_PX, _Canvas

    c = _Canvas(view[0])
    c.pixmap = QPixmap(CANVAS, CANVAS)
    c.pixmap.fill(0)
    c.show()
    for x, y in ((12, CANVAS - 12), (20, CANVAS - 40), (6, CANVAS - 30), (30, CANVAS - 8)):
        c.state = {"sky_to_px": np.eye(2), "sky_unit_to_px": np.array([[0.0, 1.0], [-1.0, 0.0]]), "pole": None, "arc": None,
                   "labels": [{"en": (x - CANVAS / 2, y - CANVAS / 2), "text": "Ganymede", "colour": "#ff00ff"}]}
        c.repaint()
        seen = _magenta(c)
        assert seen.sum() > 15, (x, y)
        assert not seen[CANVAS - 2 * COMPASS_PX:, :2 * COMPASS_PX].any(), (x, y)
    c.close()


def test_an_open_list_shows_whole_names():
    from PySide6.QtWidgets import QApplication, QComboBox

    from planetary_imager.gui.widgets import wide_list

    app = QApplication.instance() or QApplication([])
    box, name = QComboBox(), "Sky-Watcher / SynScan (motor controller) · 192.168.4.1:11880"
    box.addItems(["None", name])
    box.resize(150, 24)
    box.show()
    wide_list(box)
    box.showPopup()
    app.processEvents()
    assert box.view().viewport().width() >= box.view().fontMetrics().horizontalAdvance(name)
    box.hidePopup()
    box.close()
