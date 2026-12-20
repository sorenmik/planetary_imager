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
        pump(1.0)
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
        assert not unscoped, "use panels.style() (scoped by object name):\n" + "\n".join(unscoped)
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
        assert w.tabs.indexOf(w._scroll[sim]) == w.panels.index(sim) - 1  # focus is still detached
        w._detached[focus].close()
        pump(0.2)
        assert [w._panel_at(i) for i in range(w.tabs.count())] == w.panels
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
        pump(1.5)
        assert adc_arrows(), "arrow shown on the ADC tab"
        lo, hi = w.adc.plot.getViewBox().viewRange()[1]
        assert lo <= 0 < hi and hi >= max(w.adc.adc.history[-300:])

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


def test_setup_tab_sets_the_image_scale(tmp_path):
    """Telescope and Barlow on the Setup tab: the image scale everything uses, and the simulator, follow at
    once; the 'Simulator Custom' camera has the sensor of the Setup tab; a real camera's pixel size can be
    overridden."""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow
    from planetary_imager.gui.panels import telescope_text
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
        w.moon.tracker = fake(frame_for=lambda self, fr: SimpleNamespace(), tracking=False)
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
