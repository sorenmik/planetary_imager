"""The strip under the live view: the histogram and the peak in percent, the exposure, the gain and Auto, from every tab."""
import os
import time

import numpy as np
import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from planetary_imager.gui import theme  # noqa: E402
from planetary_imager.gui.exposure_bar import BINS, Histogram, brightness_counts  # noqa: E402
from planetary_imager.hardware.camera import Frame, Roi  # noqa: E402


def frame(data):
    return Frame(data, Roi(0, 0, data.shape[1], data.shape[0], 1), None, time.time(), 1, bit_depth=8 * data.itemsize)


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("shape", [(480, 640), (1200, 1600)])  # (a large frame is looked at more coarsely)
def test_every_colour_of_a_bayer_sensor_counts(dtype, shape):
    top = np.iinfo(dtype).max
    d = np.zeros(shape, dtype)
    d[0::2, 1::2] = d[1::2, 0::2] = top  # green, clipped
    d[1::2, 1::2] = top // 2  # blue
    n = brightness_counts(d)
    assert len(n) == BINS and set(np.flatnonzero(n)) == {0, BINS // 2 - 1, BINS - 1}
    share = n / n.sum()
    assert share[0] == pytest.approx(0.25, abs=0.01) and share[-1] == pytest.approx(0.5, abs=0.01)


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_the_histogram_goes_from_0_to_100_percent(app):
    from PySide6.QtGui import QColor

    h = Histogram()
    h.resize(401, 44)
    orange = QColor(theme.ORANGE)

    def drawn():
        """Where the curve stands high, in % of the width."""
        img = h.grab().toImage()
        k = img.width() / h.width()
        return [x / 4 for x in range(401) if any(
            abs(img.pixelColor(int(x * k), int(y * k)).red() - orange.red()) < 40
            and abs(img.pixelColor(int(x * k), int(y * k)).green() - orange.green()) < 40 for y in range(1, 8))]

    for level in (0, 64, 127):
        n = np.zeros(BINS, int)
        n[level] = 1000
        h.show_counts(n)
        at = drawn()
        assert at and all(abs(x - 100 * (level + 0.5) / BINS) < 1.5 for x in at), (level, at)
    h.show_counts(None)
    assert not drawn()


def test_dotted_lines_at_25_50_and_75_percent(app):
    from PySide6.QtGui import QColor

    h = Histogram()
    h.resize(401, 44)
    img = h.grab().toImage()
    k, field = img.width() / h.width(), QColor(theme.FIELD)
    marked = {x: sum(img.pixelColor(int(x * k), int(y * k)) != field for y in range(42)) for x in range(401)}
    assert [x for x, n in marked.items() if n] == [100, 200, 300]
    assert all(10 < marked[x] < 32 for x in (100, 200, 300))  # (dotted, over the whole height)


def pump(app, seconds, until=lambda: False):
    end = time.time() + seconds
    while time.time() < end and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


@pytest.fixture
def window(app, tmp_path):
    from PySide6.QtTest import QTest

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    w = MainWindow(Settings(out_dir=str(tmp_path / "out"), lookback_s=0.0))
    w.show()
    assert not w.exposure_bar.isVisible()  # (nothing to show yet)
    w.cam_combo.setCurrentText("Simulator ASI178MC")
    w.cam_btn.setChecked(True)
    assert pump(app, 60, lambda: w.ctx.engine.frames > 0 and not w.capture._ae_once)
    assert pump(app, 5, w.exposure_bar.isVisible)
    w.activateWindow()
    assert QTest.qWaitForWindowActive(w)
    yield w
    w.close()
    pump(app, 0.1)


def test_it_is_there_on_every_tab_and_goes_with_the_camera(app, window):
    w, bar = window, window.exposure_bar
    for i in range(w.tabs.count()):
        w.tabs.setCurrentIndex(i)
        bar._shown = 0.0
        bar.clear()
        assert pump(app, 5, lambda: bar.hist.heights is not None), w.tabs.tabText(i)
        assert bar.isVisible() and bar.peak.text().endswith(" %")
    assert bar.parentWidget().minimumSizeHint().width() == w.view.minimumWidth()  # (it never makes the window wider)
    w.cam_btn.setChecked(False)
    assert pump(app, 5, lambda: not bar.isVisible())
    assert bar.hist.heights is None and bar.peak.text() == "Peak –"


def test_both_boxes_show_and_set_the_same(app, window):
    cap, bar, cam = window.capture, window.exposure_bar, window.ctx.camera
    bar.exp.setValue(12.5)
    bar.gain.setValue(123)
    assert (cap.exp.value(), cap.gain.value()) == (12.5, 123)
    assert (cam.get_control("exposure"), cam.get_control("gain")) == (12500, 123)
    cap.exp.setValue(4.0)
    cap.gain.setValue(90)
    assert (bar.exp.value(), bar.gain.value()) == (4.0, 90) and cam.get_control("exposure") == 4000
    window.preview_btn.setChecked(True)
    bar.auto_b.click()  # what Auto finds is shown too
    assert cap._ae_once and window.view.said == "Auto once"
    assert pump(app, 30, lambda: not cap._ae_once)
    assert bar.exp.value() == cap.exp.value() == cam.get_control("exposure") / 1000
    assert bar.gain.value() == cap.gain.value() == cam.get_control("gain") != 90


def test_another_cameras_range_does_not_change_the_setting(app, window):
    """The ranges change before the values: the old value, cut to fit, must not go to the camera."""
    cap, bar, cam = window.capture, window.exposure_bar, window.ctx.camera
    bar.gain.setValue(200)
    asked = []
    bar.gain.valueChanged.connect(asked.append)
    cap.gain.blockSignals(True)
    cap.gain.setRange(0, 100)
    cap.gain.blockSignals(False)
    bar.refresh()
    assert (bar.gain.minimum(), bar.gain.maximum(), bar.gain.value()) == (0, 100, 100)
    assert not asked and cam.get_control("gain") == 200


def test_a_number_being_typed_stays_and_a_key_uses_it(app, window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    cap, bar = window.capture, window.exposure_bar
    bar.exp.setValue(10.0)
    bar.exp.setFocus()
    bar.exp.selectAll()
    QTest.keyClicks(bar.exp, "5")
    pump(app, 1.2)  # (it is refreshed twice a second)
    assert bar.exp.text() == "5 ms" and cap.exp.value() == 10.0
    QTest.keyClick(bar.exp, Qt.Key.Key_E)  # longer: from 5 ms, not from 10
    assert bar.exp.value() == cap.exp.value() == 6.4


def test_locked_while_recording_but_there_to_be_read(app, window):
    w, bar, cap = window, window.exposure_bar, window.capture
    bar.exp.setValue(8.0)
    w.rec_btn.click()
    assert pump(app, 10, lambda: w.ctx.engine.recording and not bar.exp.isEnabled())
    assert not bar.gain.isEnabled() and not bar.auto_b.isEnabled() and bar.exp.text() == "8.000 ms"
    bar.clear()
    assert pump(app, 5, lambda: bar.hist.heights is not None)  # (the histogram goes on)
    bar.exp.setValue(20.0)  # (a key still in the box when the recording started)
    assert bar.exp.value() == cap.exp.value() == 8.0 and w.ctx.camera.get_control("exposure") == 8000
    w.rec_btn.click()
    assert pump(app, 20, lambda: bar.exp.isEnabled() and bar.auto_b.isEnabled())


def test_the_wheel_changes_nothing_by_accident(app, window):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    box = window.exposure_bar.exp
    box.setValue(10.0)

    def turn():
        app.sendEvent(box, QWheelEvent(QPointF(5, 5), QPointF(box.mapToGlobal(QPoint(5, 5))), QPoint(), QPoint(0, 120),
                                       Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                       Qt.ScrollPhase.NoScrollPhase, False))

    window.view.setFocus()
    turn()
    assert box.value() == 10.0
    box.setFocus()  # after a click into it
    turn()
    assert box.value() > 10.0


def test_the_peak_and_what_is_clipped(app, window):
    bar = window.exposure_bar
    window.preview_btn.setChecked(False)
    pump(app, 0.3)
    window.resize(1500, 900)
    pump(app, 0.3)

    def show(data):
        bar._shown = 0.0
        bar.on_frame(frame(data))
        return bar.peak.text(), bar.clipped.text()

    colour = lambda: bar.clipped.styleSheet()  # noqa: E731
    d = np.zeros((480, 640), np.uint8)
    d[100:300, 100:300] = 128
    assert show(d) == ("Peak 50 %", "none clipped") and theme.MUTED in colour()
    d[100:120, 100:200] = 255  # 2000 of the object's 40000 pixels
    assert show(d) == ("Peak 100 %", "2 000 clipped (5.00 %)") and theme.ORANGE in colour()
    assert show(np.full((1200, 1600), 255, np.uint8)) == ("Peak 100 %", "1.9 M clipped (100.00 %)")
    window._split.setSizes([10, 5000])
    pump(app, 0.2)
    assert show(d)[1] == "2 000 clipped"  # (no room for more)
    d[:] = 40
    assert show(d)[1] == "none clipped" and theme.MUTED in colour()
