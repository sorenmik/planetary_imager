"""Headless GUI smoke test (offscreen Qt)."""
import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_gui_connect_preview_and_tabs(tmp_path):
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    s = Settings(out_dir=str(tmp_path))
    w = MainWindow(s)
    w.show()

    def pump(sec):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            time.sleep(0.01)

    try:
        w.cam_combo.setCurrentText("Simulator ASI120MC")
        w.cam_btn.setChecked(True)
        t0 = time.time()
        while w.ctx.engine.frames == 0 and time.time() - t0 < 15:  # the first frame takes a while on a slow computer
            pump(0.1)
        assert w.ctx.engine.running and w.ctx.engine.frames > 0
        for i in range(w.tabs.count()):
            w.tabs.setCurrentIndex(i)
            pump(0.4)
        w.mount_combo.setCurrentText("Simulator")
        w.mount_btn.setChecked(True)
        assert w.ctx.mount is not None
        w.sequence.frames.setValue(10)
        w.sequence.start()
        pump(3.0)
        assert list(tmp_path.rglob("*.ser"))
    finally:
        w.close()
        pump(0.2)


def test_every_control_has_a_tooltip(tmp_path):
    """Every input, button and slider explains itself on hover (and to screen readers)."""
    from PySide6.QtWidgets import (
        QAbstractButton, QAbstractSlider, QAbstractSpinBox, QApplication, QComboBox, QLineEdit, QScrollBar, QTabBar,
    )

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])  # noqa: F841
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    try:
        missing = []
        for cls in (QAbstractButton, QComboBox, QAbstractSpinBox, QAbstractSlider, QLineEdit):
            for c in w.findChildren(cls):
                if isinstance(c, QScrollBar) or isinstance(c.parent(), (QTabBar, QAbstractSpinBox, QComboBox)):
                    continue  # Qt's own internals (scroll bars, tab arrows, spin-box line edits)
                if not c.toolTip() or not c.accessibleDescription():
                    name = getattr(c, "text", lambda: "")() if hasattr(c, "text") else ""
                    missing.append(f"{type(c).__name__} {name!r} in {type(c.window()).__name__}")
        assert not missing, "controls without tooltip:\n" + "\n".join(missing)
        assert all(w.tabs.tabToolTip(i) for i in range(w.tabs.count()))
        # style sheets without a selector also restyle the widget's tooltip (e.g. a huge bold font)
        from PySide6.QtWidgets import QWidget
        unscoped = [f"{type(c).__name__} {c.objectName()!r}: {c.styleSheet()!r}" for c in w.findChildren(QWidget)
                    if c.styleSheet() and "{" not in c.styleSheet()]
        assert not unscoped, "use widgets.style() (scoped by object name):\n" + "\n".join(unscoped)
    finally:
        w.close()


def test_crop_margin_changes_read_area_not_saved_size(tmp_path):
    """Crop margin = extra border read around the ROI; the saved frame (and planet scale) must not change."""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path)))

    def pump(sec):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            time.sleep(0.01)

    def latest_after_change():
        pump(0.5)  # margin changes are applied after a 300 ms pause
        eng = w.ctx.engine
        seq0 = eng.latest().seq
        t = time.time()
        while time.time() - t < 5:  # wait for a few frames from the new ROI
            pump(0.05)
            f = eng.latest()
            if f is not None and f.seq > seq0 + 3:
                return f
        raise AssertionError("no new frames")

    try:
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        pump(0.5)
        cp = w.capture
        cp.roi_combo.setCurrentText("640x480")
        cp.apply_roi()
        cp.crop.setChecked(True)  # turning stabilising on must not shrink the saved frame
        f = latest_after_change()
        assert f.data.shape[:2] == (480, 640)
        cam_roi = w.ctx.camera.roi
        assert (cam_roi.w, cam_roi.h) == (640 + 128, 480 + 128)
        r_before = f.meta.get("disk_r")
        pump(0.2)  # preview shows the whole read area with the saved area outlined
        assert w.view._frame.data.shape[:2] == (480 + 128, 640 + 128)
        assert w.view.overlays.crop_box[2:] == (640, 480)
        cp.show_margin.setChecked(False)
        pump(0.2)
        assert w.view._frame.data.shape[:2] == (480, 640) and w.view.overlays.crop_box is None
        cp.show_margin.setChecked(True)

        cp.margin.setValue(192)
        f = latest_after_change()
        assert f.data.shape[:2] == (480, 640)
        cam_roi = w.ctx.camera.roi
        assert (cam_roi.w, cam_roi.h) == (640 + 384, 480 + 384)
        if r_before and f.meta.get("disk_r"):
            assert abs(f.meta["disk_r"] - r_before) / r_before < 0.1  # same planet size

        # with the margin shown, the planet must still be stable on screen while it drifts on the sensor
        w.ctx.sky.optics.drift_ra, w.ctx.sky.optics.drift_dec = 0.6, -0.4
        sensor, screen = [], []
        for _ in range(25):
            pump(0.1)
            m = w.view.overlays.marker
            if m is not None and w.view.overlays.crop_box is not None:
                q = w.view.sensor_to_widget(*m)
                sensor.append(m)
                screen.append((q.x(), q.y()))
        w.ctx.sky.optics.drift_ra = w.ctx.sky.optics.drift_dec = 0.0

        def spread(pts):
            xs, ys = zip(*pts)
            return max(max(xs) - min(xs), max(ys) - min(ys))

        assert spread(sensor) > 8, "test drift too small to be meaningful"
        assert spread(screen) < 4, f"planet moved {spread(screen):.1f} px on screen"

        cp.crop.setChecked(False)  # back to reading exactly the ROI
        f = latest_after_change()
        assert f.data.shape[:2] == (480, 640)
        assert (w.ctx.camera.roi.w, w.ctx.camera.roi.h) == (640, 480)
    finally:
        w.cam_btn.setChecked(False)
        w.close()


def test_detach_tab_into_window_and_back(tmp_path):
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    w.show()

    def pump(sec):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            time.sleep(0.01)

    try:
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        pump(0.5)
        n = w.tabs.count()
        sim, focus = w.simulator, w.focus
        w.detach_panel(sim)
        w.detach_panel(focus)
        pump(0.2)
        assert w.tabs.count() == n - 2
        assert w._detached[sim].isVisible() and sim.isVisible()

        # another tab is current, but the detached simulator still controls the sky ...
        w.tabs.setCurrentWidget(w._scroll[w.capture])
        slider = sim.sliders["seeing_fwhm"][0]
        slider.setValue(slider.maximum())
        assert w.ctx.sky.optics.seeing_fwhm == slider.maximum() / 10
        # ... and the detached focus panel keeps receiving frames
        n0 = len(focus.fa.samples)
        pump(1.0)
        assert len(focus.fa.samples) > n0

        w._detached[sim].close()  # closing the window puts the tab back where it was
        pump(0.2)
        assert sim not in w._detached
        assert w.tabs.indexOf(w._scroll[sim]) == w.tab_order.index(sim) - 1  # focus is still detached
        w._detached[focus].close()
        pump(0.2)
        assert [w._panel_at(i) for i in range(w.tabs.count())] == w.tab_order
    finally:
        w.cam_btn.setChecked(False)
        w.close()


def test_adc_arrow_always_and_zero_based_plot(tmp_path):
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    w.show()

    def pump(sec):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            time.sleep(0.01)

    def adc_arrows():
        return [a for a in w.view.overlays.arrows if a[5] == "B−R ×20"]

    try:
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        w.ctx.sky.optics.adc_dispersion = 2.0
        w.tabs.setCurrentWidget(w._scroll[w.adc])
        t0 = time.time()
        while w.ctx.engine.frames == 0 and time.time() - t0 < 15:  # the first frame takes a while on a slow computer
            pump(0.1)
        pump(1.5)
        assert adc_arrows(), "arrow shown on the ADC tab"
        lo, hi = w.adc.plot.getViewBox().viewRange()[1]
        assert lo <= 0 < hi and hi >= max(v for _, v in w.adc.adc.history)

        w.tabs.setCurrentWidget(w._scroll[w.focus])
        pump(0.5)
        assert not adc_arrows(), "off by default when another tab is open"
        w.adc.always_arrow.setChecked(True)
        pump(0.5)
        assert adc_arrows(), "'always show' keeps the arrow on other tabs"
    finally:
        w.cam_btn.setChecked(False)
        w.close()
    assert Settings.load().adc_always_arrow is True  # remembered (in the test's temporary settings folder)


def test_the_adc_graph_counts_seconds(tmp_path):
    """Its axis said "time (s)" but counted the readings, about ten a second."""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    w.show()
    try:
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        t0 = time.time()
        while (f := w.ctx.engine.latest()) is None and time.time() - t0 < 15:
            app.processEvents()
            time.sleep(0.01)
        tab = w.adc
        assert not tab.adc.history  # (another tab is open: it does not measure)
        for i in range(8):  # two readings a second, from any time on the computer's clock
            assert tab.adc.update(f.data, f.bayer, 5000.0 + i / 2) is not None
        tab._update_plot()
        x, y = tab.curve.getData()
        assert list(x) == [i / 2 for i in range(8)] and len(y) == 8
        for i in range(8, 100):  # only the last half minute is shown
            tab.adc.update(f.data, f.bayer, 5000.0 + i / 2)
        tab._update_plot()
        x, y = tab.curve.getData()
        assert x[-1] == 49.5 and x[0] == 19.5 and len(x) == 61
        tab.plot.getViewBox().updateAutoRange()  # (at once: the tab is not open)
        lo, hi = tab.plot.getViewBox().viewRange()[0]
        assert 17 < lo <= 19.5 and 49.5 <= hi < 52
        tab.adc.reset()  # the Reset button: from 0 again
        tab._update_plot()
        assert tab.curve.getData()[0] is None or len(tab.curve.getData()[0]) == 0
        tab.adc.update(f.data, f.bayer, 6000.0)
        tab.adc.update(f.data, f.bayer)  # (the app's own way: the time now)
        assert tab.adc.history[0][0] == 0.0
    finally:
        w.cam_btn.setChecked(False)
        w.close()


def test_setup_tab_sets_the_image_scale(tmp_path):
    """Telescope and Barlow on the Setup tab: the image scale everything uses, and the simulator, follow at
    once; the 'Simulator Custom' camera has the sensor of the Setup tab; a real camera's pixel size can be
    overridden."""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow
    from planetary_imager.gui.tabs.capture import telescope_text
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky

    app = QApplication.instance() or QApplication([])
    s = Settings(out_dir=str(tmp_path), focal_mm=2000.0, aperture_mm=200.0, sim_sensor_w=1924, sim_sensor_h=1081,
                 sim_pixel_um=3.0)
    w = MainWindow(s)
    w.show()
    st = w.setup
    try:
        w.cam_combo.setCurrentText("Simulator Custom")
        w.cam_btn.setChecked(True)
        app.processEvents()
        cam, sky = w.ctx.camera, w.ctx.sky
        assert (cam.info.max_width, cam.info.max_height, cam.info.pixel_um) == (1920, 1080, 3.0)  # width: 8s
        assert sky.optics.focal_mm == 2000.0 and sky.optics.aperture_mm == 200.0
        b = cam.roi.bin
        assert w.ctx.image_scale() == pytest.approx(206.265 * 3.0 * b / 2000.0)
        assert not st.px_override.isEnabled()  # the simulator's pixel size is the Custom sensor's

        stopped = []
        w.moon.tracker = type("T", (), {"stop": lambda self: stopped.append(1)})()  # a Moon tracker running
        st.barlow.setValue(2.0)
        assert s.barlow == 2.0 and s.effective_focal_mm == 4000.0
        assert stopped and w.moon.tracker is None  # its solve had the old scale: it solves afresh
        assert "Image scale now" in w.logbox.toPlainText()
        assert sky.optics.focal_mm == 4000.0  # the simulator renders the new scale ...
        assert w.ctx.image_scale() == pytest.approx(206.265 * 3.0 * b / 4000.0)  # ... and the app measures it
        assert "f/20.0" in st.optics_label.text()
        st.aperture.setValue(250.0)
        assert sky.optics.aperture_mm == 250.0
        st.tel_name.setText("My 10in")
        st.tel_name.editingFinished.emit()
        assert telescope_text(s) == "My 10in f=4000mm (2000mm x2)"

        # a real camera (no simulated sky behind it): its driver's pixel size, unless overridden
        w.cam_btn.setChecked(False)
        real = SimCamera(SimSky("jupiter"), "ASI120MC")
        del real.sky
        w.ctx.camera, w.ctx.driver_pixel_um = real, real.info.pixel_um
        st.on_connected()
        assert st.px_override.isEnabled() and st.px_size.value() == pytest.approx(3.75)
        st.px_override.setChecked(True)
        st.px_size.setValue(4.0)
        assert real.info.pixel_um == 4.0 and s.pixel_um_override == 4.0
        st.px_override.setChecked(False)
        assert real.info.pixel_um == 3.75 and s.pixel_um_override == 0.0
        w.ctx.camera = None
    finally:
        w.cam_btn.setChecked(False)
        w.close()
    s2 = Settings.load()
    assert (s2.focal_mm, s2.barlow, s2.aperture_mm, s2.telescope) == (2000.0, 2.0, 250.0, "My 10in")


def test_mosaic_map_overlap_area():
    """The overlaps of neighbouring tiles are one area: inside where two or four tiles meet, not where only
    one tile is."""
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtWidgets import QApplication

    from planetary_imager.gui.moon_map import overlap_path

    QApplication.instance() or QApplication([])
    # a 2 x 2 grid of 100 x 80 tiles with 25 % overlap
    rects = [QRectF(c * 75, r * 60, 100, 80) for r in range(2) for c in range(2)]
    path = overlap_path(rects)
    assert path.contains(QPointF(87, 20))  # left and right tile of the top row
    assert path.contains(QPointF(87, 70))  # where all four meet
    assert not path.contains(QPointF(30, 30))  # only the first tile
    assert path.boundingRect() == QRectF(0, 0, 175, 140)
    assert overlap_path(rects[:1]).isEmpty()


def test_mosaic_map_is_saved_as_png(tmp_path):
    """At the end of a run the planner map is saved next to the run's files, as it looks on screen."""
    from types import SimpleNamespace

    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), sim_scene="moon"))
    try:
        w.cam_btn.setChecked(True)
        app.processEvents()
        w.mosaic.update_plan()
        assert w.mosaic.map.plan is not None
        img = w.mosaic.map.to_image(400, 300, 2.0)
        assert (img.width(), img.height()) == (800, 600)
        run = SimpleNamespace(files_prefix=tmp_path / "mosaic-20261217-120000")
        w.mosaic._save_map(run)
        saved = QImage(str(tmp_path / "mosaic-20261217-120000-map.png"))
        assert not saved.isNull() and saved.height() == 1800
        assert len({saved.pixel(x, saved.height() // 2) for x in range(0, saved.width(), 7)}) > 20  # not blank
    finally:
        w.cam_btn.setChecked(False)
        w.close()


def test_moon_labels_only_on_a_followed_moon(tmp_path):
    """The Moon labels go away in Planet mode (another target: nothing to solve, and the old solve's
    labels must not stay on the planet), and while the frames no longer match the solved field."""
    from types import SimpleNamespace

    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.live_view import Overlays
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), moon_labels=True))
    try:
        w.cam_btn.setChecked(True)
        t0 = time.time()
        while w.ctx.engine.latest_pair()[0] is None and time.time() - t0 < 5:
            app.processEvents()
            time.sleep(0.01)
        f = w.ctx.engine.latest_pair()[0]
        stopped = []

        def fake(**kw):  # a Moon tracker with its last solve
            return type("T", (), {"stop": lambda self: stopped.append(1), "status": "solving", **kw})()

        # lost the field: no labels at the last solve's place, and it says so
        w.moon.tracker = fake(frame_for=lambda self, fr, fallback=True: SimpleNamespace(), frame=SimpleNamespace(),
                              tracking=False)
        ov = Overlays()
        w.moon.overlay(ov, f)
        assert not ov.labels and any("lost the field" in t for t in ov.texts)
        # still "tracking" (a moment after a slew) but this very frame does not match the solved field: the
        # last field's labels must not be drawn on it (they used to be, a whole frame off)
        w.moon.tracker = fake(frame_for=lambda self, fr, fallback=True: SimpleNamespace() if fallback else None,
                              frame=SimpleNamespace(), tracking=True)
        ov = Overlays()
        w.moon.overlay(ov, f)
        assert not ov.labels and any("lost the field" in t for t in ov.texts)

        # Planet mode: the tracker stops, so no labels are drawn
        w.capture.set_object_type("planet")
        w.moon._tracker_engine = w.ctx.engine
        w.moon.on_tick()
        assert stopped and w.moon.tracker is None
        assert "Planet mode" in w.moon.status.text()
        ov = Overlays()
        w.moon.overlay(ov, f)
        assert not ov.labels and not ov.texts
    finally:
        w.moon.tracker = None
        w.cam_btn.setChecked(False)
        w.close()


def test_object_picker_view_and_rotation_warning(tmp_path):
    """Picking a body fills in the target, switches the simulator's sky and shows the Object view; Generic
    hides it. The Sequence tab says how long a capture may be, and warns quietly when it is longer."""
    import time

    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), sim_scene="jupiter"))
    try:
        w.resize(1400, 900)
        w.show()
        w.cam_btn.setChecked(True)
        app.processEvents()
        assert w.capture.body_key() == "jupiter"  # the simulated sky's object
        w.capture.set_body("saturn")
        assert w.capture.target.text() == "Saturn" and w.capture.object_type() == "planet"
        assert w.ctx.sky.scene_name == "saturn" and w.simulator.scene.currentText() == "saturn"
        t = time.monotonic()
        while w.object_view.canvas.state is None and time.monotonic() - t < 20:
            app.processEvents()
            time.sleep(0.02)
        assert w.object_view.isVisible() and w.object_view.canvas.state is not None
        assert "Longest capture" in w.object_view.facts.text()
        assert "Not calibrated" in w.object_view.source.text()  # no lock-on calibration: set by hand
        # clicking the title folds the view to its title line, and opens it again
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        ov = w.object_view
        assert not ov.collapsed and ov.title.text().startswith("▾")
        QTest.mouseClick(ov.title, Qt.MouseButton.LeftButton, pos=QPoint(10, 5))
        assert ov.collapsed and not ov.canvas.isVisible() and ov.title.text().startswith("▸")
        assert ov.height() < 60
        QTest.mouseClick(ov.title, Qt.MouseButton.LeftButton, pos=QPoint(10, 5))
        assert not ov.collapsed and ov.canvas.isVisible()
        # the Moon: Surface, and the simulator follows
        w.capture.set_body("moon")
        assert w.capture.object_type() == "surface" and w.ctx.sky.scene_name == "moon"
        # a target name picks the body
        w.capture.target.setText("Mars 2026-12")
        w.capture._target_edited()
        assert w.capture.body_key() == "mars" and w.capture.object_type() == "planet"
        # the rotation limit on the Sequence tab, and the warning for a capture longer than it
        w.sequence.seconds.setValue(30)
        assert "Longest capture for Mars" in w.sequence.hint.text() and "derotate" not in w.sequence.hint.text()
        w.sequence.seconds.setValue(3000)
        assert "derotate" in w.sequence.hint.text()
        # Generic: no Object view, no limit
        w.capture.set_body("")
        w.object_view.refresh()
        assert not w.object_view.isVisible() and w.sequence.hint.text() == ""
        assert w.ctx.sky.scene_name == "mars"  # (the simulator keeps its sky)
        # dragging the picture turns the hand-set orientation (and the Setup tab shows it)
        w.capture.set_body("jupiter")
        w.object_view.turn_by(30.0)
        assert w.ctx.settings.view_north_angle == pytest.approx(30.0)
        assert w.setup.view_angle.value() == pytest.approx(30.0)
    finally:
        w.cam_btn.setChecked(False)
        w.close()


def test_great_red_spot_updates_from_the_internet(tmp_path, monkeypatch):
    """The Setup tab takes the Great Red Spot's longitude from IMCCE; typing a value turns the updates off."""
    import time

    from PySide6.QtWidgets import QApplication

    from planetary_imager.bodies import grs_online
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    from test_bodies import JGRS_ANSWER

    monkeypatch.setattr(grs_online, "_get", lambda url: JGRS_ANSWER.encode())
    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    try:
        s, setup = w.ctx.settings, w.setup
        assert s.grs_auto and "built-in values" in setup.grs_note.text()
        w.update_grs(manual=True)
        t = time.monotonic()
        while s.grs_source == "" and time.monotonic() - t < 10:
            app.processEvents()
            time.sleep(0.02)
        assert (s.grs_l2, s.grs_date, s.grs_source) == (105.1, "2026-12-20", "IMCCE (JUPOS)")
        assert setup.grs_l2.value() == 105.1 and setup.grs_date.text() == "2026-12-20"
        assert "from IMCCE (JUPOS)" in setup.grs_note.text() and s.grs_auto  # not counted as typing
        assert 0 <= time.time() - s.grs_checked_at < 60
        setup.grs_l2.setValue(110.0)  # the user's own value
        assert not s.grs_auto and not setup.grs_auto.isChecked() and s.grs_l2 == 110.0
        assert "your values" in setup.grs_note.text()
        w._maybe_update_grs()  # off: does not ask
        assert w._grs_thread is None or not w._grs_thread.is_alive()
    finally:
        w.close()


def test_setup_tab_measures_the_image_scale(tmp_path):
    """The Setup tab measures the real image scale on the live image (the simulated telescope's Barlow is
    10 % stronger than the one set) and sets the Barlow factor to it when asked; a measurement can be
    stopped. The Moon tab points there when its solves keep failing."""
    from PySide6.QtCore import QDateTime
    from PySide6.QtWidgets import QApplication

    from conftest import PLANET_WHEN
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    s = Settings(out_dir=str(tmp_path), focal_mm=2500.0, barlow=1.0, sim_scene="jupiter", target_body="jupiter")
    w = MainWindow(s)
    st = w.setup

    def pump(sec, until=lambda: False):
        t = time.time()
        while time.time() - t < sec and not until():
            app.processEvents()
            time.sleep(0.01)

    try:
        st.measure_b.click()
        assert "Start the preview" in st.measure_label.text()
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        pump(5, lambda: w.ctx.engine.frames > 0)
        sim = w.simulator
        sim.sim_time.setDateTime(QDateTime.fromSecsSinceEpoch(int(PLANET_WHEN.timestamp())))  # Jupiter, no phase
        sim.sliders["barlow_error_pct"][0].setValue(10)
        sim.sliders["focus_pos"][0].setValue(int(w.ctx.sky.optics.best_focus))
        w.capture.exp.setValue(2.0)  # (not over-exposed)
        pump(1.0)

        st.measure_b.click()  # ... and stopped at once
        assert st.measure_b.text() == "Stop" and "Measuring" in st.measure_label.text()
        st.measure_b.click()
        pump(10, lambda: st._measuring is None)
        assert st.measure_b.text() == "Measure" and st.measure_label.text() == "Stopped."

        st.measure_b.click()
        pump(60, lambda: st._measuring is None)
        txt = st.measure_label.text()
        assert "on Jupiter's disk" in txt and "Barlow factor 1.1" in txt, txt
        assert not st.use_b.isHidden()
        st.use_b.click()
        assert s.barlow == pytest.approx(1.10, abs=0.008) and s.effective_focal_mm == pytest.approx(2750, rel=0.008)
        # the simulated telescope stays as it was (2500 mm with a Barlow 10 % stronger): only the Setup tab
        # changed, so its "Real Barlow off by" shrinks to what is left. (It used to stay at 10 % on top of the
        # new Barlow factor: the scale was then 10 % off again and the Moon solves failed)
        o = w.ctx.sky.optics
        assert o.focal_mm * (1 + o.barlow_error_pct / 100) == pytest.approx(2750.0, rel=1e-3)
        assert abs(o.barlow_error_pct) < 1 and sim.sliders["barlow_error_pct"][0].value() == round(o.barlow_error_pct)
        assert "agrees with the Barlow factor set" in st.measure_label.text() and st.use_b.isHidden()
        assert "from the measured image scale" in w.logbox.toPlainText()

        # the Moon tab: plate solves keep failing (a fake tracker), so it points to the measurement
        w.capture.set_object_type("surface")
        w.moon.on.setChecked(True)
        w.moon.tracker = type("T", (), {"stop": lambda self: None, "status": "not solved: no clear match",
                                        "frame": None, "fails_in_row": 3, "t_solved": 0.0, "tracking": False,
                                        "last_message": "no clear match (score 0.10, next 0.08)"})()
        w.moon._tracker_engine = w.ctx.engine
        w.moon.on_tick()
        assert "Image scale → Measure" in w.moon.status.text()
    finally:
        w.moon.tracker = None
        w.cam_btn.setChecked(False)
        w.close()


def test_mono_camera_sensor_override_and_sim_filter(tmp_path):
    """A mono camera: no white balance row, no debayer choice, the ADC tab says why it cannot measure. The
    Setup tab's sensor choice reads a camera differently and is kept for it; the Simulator tab's filter goes
    in front of the simulated camera."""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), debayer_on_save=True))
    w.show()

    def pump(sec, until=None):
        t = time.time()
        while time.time() - t < sec and not (until and until()):
            app.processEvents()
            time.sleep(0.01)

    try:
        w.cam_combo.setCurrentText("Simulator ASI462MM")
        w.cam_btn.setChecked(True)
        pump(5, lambda: w.ctx.engine.frames > 0)
        cp, st = w.capture, w.setup
        assert w.ctx.camera.info.bayer is None
        assert not cp.debayer.isEnabled() and cp.debayer.isChecked() and not cp.debayer_on()
        assert cp.wb_r.isHidden() and cp._wb_row[0].isHidden()
        assert cp.record_spec(10, None).debayer is False
        assert "mono" in st.cam_label.text() and "(mono)" in st.sensor.itemText(0)
        w.tabs.setCurrentWidget(w._scroll[w.adc])
        pump(1.5, lambda: "colour camera" in w.adc.big.text())
        assert "colour camera" in w.adc.big.text()
        assert not [a for a in w.view.overlays.arrows if a[5] == "B−R ×20"]

        # read it as a colour camera (as for an INDI driver that leaves out CCD_CFA)
        st.sensor.setCurrentIndex(st.sensor.findData("RGGB"))
        assert w.ctx.camera.info.bayer == "RGGB" and cp.debayer.isEnabled() and cp.debayer_on()
        assert w.ctx.settings.sensor_override == {w.ctx.settings.camera_choice: "RGGB"}
        pump(1.0)
        assert w.ctx.engine.latest().bayer is not None
        st.sensor.setCurrentIndex(0)
        assert w.ctx.camera.info.bayer is None and w.ctx.settings.sensor_override == {}

        # the filter in front of the simulated camera, kept for the next connection
        sim = w.simulator
        sim.filter.setCurrentIndex(sim.filter.findData("CH4"))
        assert w.ctx.sky.optics.filter == "CH4" and w.ctx.settings.sim_filter == "CH4"

        # a colour camera: everything back
        w.cam_btn.setChecked(False)
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        pump(5, lambda: w.ctx.engine.frames > 0)
        assert w.ctx.sky.optics.filter == "CH4"
        assert cp.debayer.isEnabled() and not cp.wb_r.isHidden() and "(colour (RGGB))" in st.sensor.itemText(0)
    finally:
        w.cam_btn.setChecked(False)
        w.close()
        pump(0.2)


def test_sequence_cuts_captures_at_the_rotation_limit(tmp_path):
    """Files: cut at the rotation limit gives each file the object's limit (whole seconds); with no frame or
    time limit the capture runs until stopped. The Moon has no limit: one file."""
    import math

    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path)))

    def pump(sec):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            time.sleep(0.01)

    try:
        w.cam_combo.setCurrentText("Simulator ASI120MC")
        w.cam_btn.setChecked(True)
        pump(1.0)
        w.capture.set_body("jupiter")
        seq = w.sequence
        seq.split.setCurrentIndex(seq.split.findData("rotation"))
        lim = seq.rotation_limit()
        assert lim and seq.segment_seconds() == max(10.0, math.floor(lim))
        assert seq.capture_seconds() <= seq.segment_seconds()
        seq._hint()
        assert "Each file" in seq.hint.text()
        assert not seq.split_s.isEnabled()
        seq.split.setCurrentIndex(seq.split.findData("fixed"))
        assert seq.split_s.isEnabled() and seq.segment_seconds() == seq.split_s.value()
        seq.frames.setValue(0)
        seq.seconds.setValue(0)
        seq.start()
        pump(1.5)
        assert w.ctx.engine.recording  # until stopped
        seq.stop()
        pump(1.0)
        assert not w.ctx.engine.recording and list(tmp_path.rglob("*.ser"))
        assert "SegmentLength_s" in next(tmp_path.rglob("*.txt")).read_text(encoding="utf-8")
        w.capture.set_body("moon")
        seq.split.setCurrentIndex(seq.split.findData("rotation"))
        assert seq.segment_seconds() is None
        w.close()
        assert w.ctx.settings.split_mode == "rotation"
    finally:
        w.close()


def test_exposure_advice_on_the_simulator(tmp_path):
    """The Capture tab's exposure advice: a burst on the simulated Jupiter in fast seeing advises a shorter
    exposure than the 30 ms set, and Fix sets it with the gain raised to keep the brightness; Auto then
    changes only the gain, until another object is picked. An over-exposed
    image is refused. (How much shorter depends on the frame rate the simulator reaches on this computer:
    the advice counts it.)"""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path)))

    def pump(sec, until=None):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            if until is not None and until():
                return
            time.sleep(0.01)

    try:
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        pump(1.0)
        cp = w.capture
        cp.set_body("jupiter")
        cp.roi_combo.setCurrentText("320x240")
        cp.apply_roi()
        sky = w.ctx.sky
        sky.optics.focus_pos = sky.optics.best_focus
        sky.optics.seeing_tau_s = 0.005  # a fast jet stream
        cp.gain.setValue(250)
        cp.exp.setValue(10.0)  # over-exposed at this gain
        pump(0.5)
        cp._advise_clicked()
        pump(30, until=lambda: cp._advising is None and "Measuring" not in cp.adv_label.text())
        assert "over-exposed" in cp.adv_label.text()
        cp.gain.setValue(5)
        cp.exp.setValue(30.0)  # about as bright as 10 ms at gain 100, but far too long for this air
        pump(0.5)
        cp._advise_clicked()
        assert cp.adv_b.text() == "Stop"
        # the exposure jumps about now: nothing can be recorded and no setting changed until it is done
        assert not w.rec_btn.isEnabled() and not cp.exp.isEnabled() and not cp.middle_b.isEnabled()
        w.sequence.start()
        assert not w.ctx.sequencer.active and not w.ctx.engine.recording
        pump(60, until=lambda: cp._advising is None and "Measuring" not in cp.adv_label.text())
        if "the camera delivered only" in cp.adv_label.text():  # refused, as it should be: no advice to check
            pytest.skip("this computer is too slow for the burst: " + cp.adv_label.text())
        assert w.rec_btn.isEnabled() and cp.exp.isEnabled() and cp.middle_b.isEnabled()
        a = cp._advice
        assert a is not None and "Best exposure" in cp.adv_label.text(), cp.adv_label.text()
        assert f"this computer drew {a.fps_cap:.0f} frames/s" in cp.adv_label.text()  # (not a camera's limit)
        assert a.best_exposure_s < 0.02 and a.gain_vs_current > 1.1
        assert w.ctx.camera.get_control("exposure") == 30000  # set back after the burst
        assert cp.adv_fix_b.isVisibleTo(cp) and not cp.adv_plot.isHidden()
        assert cp.adv_fix_b.text().startswith("Fix at")
        cp.adv_fix_b.click()
        pump(0.3)
        cam = w.ctx.camera
        fixed_us = cam.get_control("exposure")
        assert abs(fixed_us - a.best_exposure_s * 1e6) < 100
        assert cam.get_control("gain") > 5  # raised to keep the brightness
        # fixed: Auto now changes only the gain, and the Fix button is gone (the advice is in use)
        assert cp.exposure_fixed() and not cp.ae_max.isEnabled() and cp.ae_once.text() == "Auto gain once"
        assert not cp.adv_fix_b.isVisibleTo(cp)
        cp.ae_target.setValue(50)  # (a new level: only the gain may reach it)
        cp._ae_start_once()
        pump(15, until=lambda: not cp._ae_once)
        assert cam.get_control("exposure") == fixed_us and "converged" in cp.ae_status.text()
        # another object: back to Auto (the best exposure depends on the object's brightness)
        cp.set_body("saturn")
        assert not cp.exposure_fixed() and cp.ae_max.isEnabled()
    finally:
        w.close()


def test_camera_settings_are_locked_while_recording(tmp_path):
    """Every frame of a SER file has the same settings: while recording, the camera's settings and the ROI are
    greyed out, and a value that still gets through (typed just before Record) does not reach the camera."""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), lookback_s=0, max_seconds=60))

    def pump(sec, until=None):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            if until is not None and until():
                return
            time.sleep(0.01)

    try:
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        cp, cam = w.capture, w.ctx.camera
        pump(10, until=lambda: not cp._ae_once)
        controls = (cp.exp, cp.gain, cp.offset, cp.bw, cp.wb_r, cp.wb_b, cp.hs, cp.bits, cp.roi_combo, cp.bin,
                    cp.middle_b, cp.centre_b, cp.crop, cp.margin, cp.keeper, cp.planet_b)
        usable = [c for c in controls if c.isEnabled()]
        assert cp.exp in usable and cp.gain in usable and cp.middle_b in usable
        w.rec_btn.click()
        pump(5, until=lambda: w.ctx.engine.recording)
        assert w.ctx.engine.recording and not any(c.isEnabled() for c in controls)
        exposure, roi = cam.get_control("exposure"), cam.roi
        cp.exp.setValue(cp.exp.value() * 2)
        cp.apply_roi()
        assert cam.get_control("exposure") == exposure and cam.roi == roi
        assert cp.exp.value() == pytest.approx(exposure / 1000, abs=0.001)  # the box shows the real one
        w.rec_btn.click()
        pump(10, until=lambda: not w.ctx.sequencer.active and cp.exp.isEnabled())
        assert [c for c in controls if c.isEnabled()] == usable
        cp.exp.setValue(3.0)
        assert cam.get_control("exposure") == 3000
    finally:
        w.close()


def test_one_button_records_and_stops(tmp_path):
    """● Record says what it will do, becomes ■ Stop while something records, and records until then when no limit
    is set. The object is chosen in the toolbar, before anything else."""
    from PySide6.QtWidgets import QApplication, QToolBar

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), lookback_s=0))

    def pump(sec, until=None):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            if until is not None and until():
                return
            time.sleep(0.01)

    try:
        w.show()
        bar = w.findChild(QToolBar)
        assert bar.widgetForAction(bar.actions()[1]) is w.capture.body
        w.rec_btn.click()
        assert "Start the preview first" in w.logbox.toPlainText() and w.rec_btn.text() == "● Record"
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        seq = w.sequence
        seq.frames.setValue(30)
        seq.seconds.setValue(0)
        pump(10, until=lambda: "about" in seq.plan.text())
        assert "stops by itself after 30 frames (about" in seq.plan.text()
        assert "30 frames" in w.rec_btn.toolTip()
        w.rec_btn.click()
        assert w.rec_btn.text() == "■ Stop"
        pump(20, until=lambda: w.rec_btn.text() == "● Record")  # it stops by itself
        assert not w.ctx.sequencer.active and len(list(tmp_path.rglob("*.ser"))) == 1
        assert w.ctx.sequencer.results[-1].frames == 30
        seq.repeat.setValue(3)
        assert "3 in all" in seq.plan_text()
        # no limit: until Stop is pressed
        seq.repeat.setValue(1)
        seq.frames.setValue(0)
        assert seq.plan_text() == "runs until you press Stop"
        w.rec_btn.click()
        pump(10, until=lambda: w.ctx.engine.record_status().get("frames", 0) > 40)
        pump(0.6)
        assert w.ctx.engine.recording and w.rec_btn.text() == "■ Stop" and "● REC" in w.st_rec.text()
        w.rec_btn.click()
        pump(10, until=lambda: w.rec_btn.text() == "● Record")
        assert not w.ctx.engine.recording and w.ctx.sequencer.results[-1].frames > 40
    finally:
        w.close()


def test_the_record_button_stops_a_mosaic(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])  # noqa: F841
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    try:
        stopped = []
        w.ctx.mosaic = SimpleNamespace(active=True)
        monkeypatch.setattr(w.mosaic, "stop", lambda: stopped.append(1))
        w.show_recording()
        assert w.rec_btn.text() == "■ Stop"
        w.rec_btn.click()
        assert stopped == [1]
    finally:
        w.ctx.mosaic = None
        w.close()


def test_stack_snr_and_frame_log(tmp_path):
    """The bar under the live view shows the stack's S/N while recording, growing with the frames, and not for an
    over-exposed planet. Each SER file gets its frame log, unless it is turned off."""
    import csv

    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), lookback_s=0.0))  # (look back would fill the 4 s at once)

    def pump(sec, until=None):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            if until is not None and until():
                return
            time.sleep(0.01)

    try:
        w.cam_combo.setCurrentText("Simulator ASI120MC")
        w.cam_btn.setChecked(True)
        pump(1.0)
        w.capture.set_body("jupiter")
        w.ctx.sky.optics.focus_pos = w.ctx.sky.optics.best_focus
        seq = w.sequence
        bar = w.record_bar

        def snr():
            part = bar.state.right.split(" · ")[0]
            return float(part.split()[-1]) if part.startswith("stack S/N ") else None

        w.capture.gain.setValue(0)
        w.capture.exp.setValue(5.0)
        w.ctx.sky.optics.seeing_fwhm = 1.0
        pump(2)
        assert "S/N" not in bar.state.right and w.stack_meter.estimate() is None  # (only while recording)
        seq.frames.setValue(0)
        seq.seconds.setValue(6)
        seq.start()
        pump(5, until=snr)
        first = snr()
        assert first and bar.state.kind == "recording", bar.state
        pump(5, until=lambda: (snr() or 0) > 1.2 * first)
        assert (snr() or 0) > 1.2 * first, (first, bar.state)
        pump(15, until=lambda: not w.ctx.engine.recording and w.ctx.sequencer.state == "idle")
        ser = sorted(tmp_path.rglob("*.ser"))
        assert len(ser) == 1
        txt = dict(line.split("=", 1) for line in ser[0].with_suffix(".txt").read_text(encoding="utf-8").splitlines())
        assert float(txt["StackSNR"]) > 1.2 * first  # the whole file's
        rows = list(csv.DictReader(ser[0].with_suffix(".csv").open(encoding="utf-8")))
        assert len(rows) > 10 and rows[-1]["frame"] == str(len(rows))
        seq.frame_log.setChecked(False)
        seq.seconds.setValue(1)
        seq.start()
        pump(10, until=lambda: len(list(tmp_path.rglob("*.ser"))) == 2 and not w.ctx.engine.recording)
        assert len(list(tmp_path.rglob("*.csv"))) == 1
        w.capture.gain.setValue(450)
        w.capture.exp.setValue(20.0)
        seq.seconds.setValue(4)
        pump(1)
        seq.start()
        pump(3, until=snr)
        assert bar.state.kind == "recording" and snr() is None, bar.state
        pump(10, until=lambda: not w.ctx.sequencer.active)
        pump(1)
        assert w.stack_meter.estimate() is None
        assert sum("StackSNR" in p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.txt")) == 1  # (nor in one of 1 s)
    finally:
        w.close()


def test_seeing_reading_and_lookback(tmp_path):
    """The Sequence tab's seeing reading (and the status bar's) on the simulated Jupiter, its graph, and a
    recording that starts with the look-back seconds before Record."""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow
    from planetary_imager.imaging.ser import SerReader

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), lookback_s=2.0))

    def pump(sec, until=None):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            if until is not None and until():
                return
            time.sleep(0.01)

    try:
        w.cam_combo.setCurrentText("Simulator ASI120MC")
        w.cam_btn.setChecked(True)
        pump(1.0)
        w.capture.set_body("jupiter")
        w.ctx.sky.optics.seeing_fwhm = 2.5
        w.ctx.engine.seeing.clear()  # (the centres so far were in the default 1.5″ seeing)
        seq = w.sequence
        assert w.ctx.engine.lookback_s == 2.0
        pump(5.5)  # a whole window of the new seeing
        pump(12, until=lambda: "Seeing" in seq.seeing.text())
        assert "Seeing" in seq.seeing.text() and "seeing" in w.st_seeing.text(), seq.seeing.text()
        val = float(seq.seeing.text().split("″")[0].split()[-1])
        assert 1.5 < val < 3.5
        assert seq._seeing_hist
        w.capture.set_body("moon")  # (the stabiliser looks for a surface, not a disk: no reading)
        seq.frames.setValue(0)
        seq.seconds.setValue(3)
        t_press = time.time()
        seq.start()
        pump(15, until=lambda: not w.ctx.engine.recording and w.ctx.sequencer.state == "idle")
        ser = sorted(tmp_path.rglob("*.ser"))
        with SerReader(ser[0]) as r:
            first = r.timestamps[0]
        assert 1.0 < t_press - first < 2.3
        seq.lookback.setValue(0)
        assert w.ctx.engine.lookback_s == 0
    finally:
        w.close()
