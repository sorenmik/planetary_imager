"""Screenshots and animations for the README, made with the simulator.

    python tools/docs/make_media.py                 # all of them, into docs/media/
    python tools/docs/make_media.py focus adc       # only these

Runs the real app off screen (Qt's "offscreen" platform), drives it as a user would (buttons, sliders,
clicks in the live view) and grabs the window. Needs the Moon maps in data/lunar: start the app once and
choose the Moon scene, or run the tests. Settings go to a temporary folder, so config/settings.json is
never read or written.
"""
from __future__ import annotations

import math
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32":  # the offscreen platform finds no fonts on Windows by itself
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import planetary_imager.config as config  # noqa: E402

# (on Windows not in the user's own Temp folder: the pictures show the paths, and with them the user's name)
TMP = Path(tempfile.mkdtemp(prefix="pi-media-", dir=os.environ.get("PUBLIC") if sys.platform == "win32" else None))
config.CONFIG_DIR = TMP / "config"  # never touch the user's settings (the window saves them on close)
config.SETTINGS_FILE = TMP / "config" / "settings.json"
config.LEGACY_SETTINGS_FILES = []

from PySide6.QtCore import QDateTime, QLocale, QPoint, QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from planetary_imager.config import Settings  # noqa: E402
from planetary_imager.gui import theme  # noqa: E402

OUT = Path(__file__).resolve().parents[2] / "docs" / "media"
HERO_FEATURE = "Copernicus"
MOON_WHEN = datetime(2026, 12, 18, 21, 0)  # local time: a waxing gibbous Moon, terminator near Copernicus
ORANGE = QColor(255, 150, 30)
WEBP_QUALITY = 85  # animations are lossy WebP: a tenth of a GIF's size (the simulator's noise defeats GIF)
SIZE = (1360, 800)  # window size for the animations: the whole toolbar and the graphs fit; they are saved at SCALE
SCALE = 0.68

QLocale.setDefault(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))  # "30.000 ms", not "30,000"
app = QApplication.instance() or QApplication([])
app.setApplicationName("Planetary Imager")
if sys.platform == "win32":  # the font Windows gives the app; offscreen would pick a condensed one (Agency FB)
    app.setFont(QFont("Segoe UI", 9))
theme.apply(app)
from planetary_imager.gui.main_window import MainWindow  # noqa: E402  (after the theme: plots read it)
from planetary_imager.hardware.cameras import registry  # noqa: E402

registry.backends = lambda: [registry.BACKENDS["sim"]]  # (no maker's library is loaded, no real camera is in a picture)


# ------------------------------------------------------------------ helpers
def pump(sec: float) -> None:
    t = time.monotonic()
    while time.monotonic() - t < sec:
        app.processEvents()
        time.sleep(0.005)


def wait_for(cond, timeout: float) -> bool:
    """pump until cond() or the timeout; True if cond() came true."""
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        pump(0.05)
        if cond():
            return True
    return False


def pump_until(cond, timeout: float = 30.0, what: str = "") -> None:
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        pump(0.05)
        if cond():
            return
    raise TimeoutError(what or "timed out")


def to_array(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format.Format_RGB888)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    a = np.frombuffer(img.constBits(), np.uint8, count=img.sizeInBytes()).reshape(h, bpl)[:, :w * 3]
    return cv2.cvtColor(a.reshape(h, w, 3), cv2.COLOR_RGB2BGR)


def caption(img: QImage, text: str, at: QPointF | None = None, size: int = 20) -> None:
    """A label on the picture (outside the app: what the animation is doing)."""
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    f = QFont(app.font())
    f.setPixelSize(size)
    f.setBold(True)
    p.setFont(f)
    fm = p.fontMetrics()
    w, h = fm.horizontalAdvance(text) + 24, fm.height() + 12
    at = at or QPointF(14, img.height() - h - 14)
    r = QRectF(at.x(), at.y(), w, h)
    p.setPen(QPen(ORANGE, 2))
    p.setBrush(QColor(0, 0, 0, 200))
    p.drawRoundedRect(r, 8, 8)
    p.setPen(QColor(255, 255, 255))
    p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
    p.end()


def click_mark(img: QImage, pt: QPointF, age: float) -> None:
    """A widening ring where the user clicked (age 0..1)."""
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c = QColor(ORANGE)
    c.setAlpha(int(255 * (1 - age)))
    p.setPen(QPen(c, 3))
    r = 10 + 30 * age
    p.drawEllipse(pt, r, r)
    p.setBrush(c)
    p.drawEllipse(pt, 4, 4)
    p.end()


class Gif:
    """Frames grabbed from a widget, written as an animated GIF (OpenCV's encoder: no extra packages)."""

    def __init__(self, scale: float = 1.0) -> None:
        self.scale = scale
        self.frames: list[np.ndarray] = []
        self.durations: list[int] = []

    def add(self, img: QImage, ms: int) -> None:
        a = to_array(img)
        if self.scale != 1.0:
            a = cv2.resize(a, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA)
        self.frames.append(a)
        self.durations.append(int(ms))

    def hold(self, ms: int) -> None:
        """Show the last frame longer (the end of a loop)."""
        self.durations[-1] += int(ms)

    def save(self, name: str) -> None:
        anim = cv2.Animation()
        anim.frames, anim.durations = self.frames, self.durations
        anim.loop_count = 0
        path = OUT / name
        params = [cv2.IMWRITE_WEBP_QUALITY, WEBP_QUALITY] if path.suffix == ".webp" else []
        if not cv2.imwriteanimation(str(path), anim, params):
            raise RuntimeError(f"could not write {path}")
        print(f"  {path.name}: {len(self.frames)} frames, {sum(self.durations) / 1000:.1f} s, "
              f"{path.stat().st_size / 1e6:.1f} MB")


def record(gif: Gif, grab, seconds: float, fps: float, step=None, decorate=None) -> None:
    """Grab fps frames a second for `seconds` while the app runs; step(t) changes something before each grab,
    decorate(img, t) draws on the grabbed picture."""
    t0 = time.monotonic()
    n = max(1, round(seconds * fps))
    for i in range(n):
        t_next = t0 + i / fps
        if step is not None:
            step(i / max(1, n - 1))
        pump(max(0.0, t_next - time.monotonic()))
        img = grab()
        if decorate is not None:
            decorate(img, i / max(1, n - 1))
        gif.add(img, 1000 / fps)


class App:
    """The main window with the simulated camera and mount connected."""

    def __init__(self, size=SIZE, **settings) -> None:
        settings.setdefault("object_view", False)  # (only the Object view's own shot shows it)
        settings.setdefault("clock_check", False)  # (no time server asked; no warning for this computer's clock)
        s = Settings(out_dir=str(TMP / "captures"), **settings)
        self.w = w = MainWindow(s)
        w.resize(*size)
        w.show()
        pump(0.3)
        w.logbox.parentWidget().setSizes([size[1], 60])  # a short message log: more room for the live view
        w.cam_combo.setCurrentText(settings.get("camera_choice", "Simulator ASI178MC"))
        w.cam_btn.setChecked(True)
        pump_until(lambda: w.ctx.engine is not None and w.ctx.engine.frames > 3, what="camera")
        w.mount_combo.setCurrentText("Simulator")
        w.mount_btn.setChecked(True)
        pump(0.5)
        self.sky, self.cam, self.mount = w.ctx.sky, w.ctx.camera, w.ctx.mount
        self.slider("focus_pos", self.sky.optics.best_focus)  # (the simulator starts out of focus)
        self.slider("seeing_fwhm", 1.2)

    def slider(self, key: str, value: float) -> None:
        """Set a Simulator tab slider, as a user would (the slider shows it)."""
        s, scale, _ = self.w.simulator.sliders[key]
        s.setValue(int(round(value * scale)))

    def tab(self, panel) -> None:
        self.w.tabs.setCurrentWidget(self.w._scroll[panel])
        pump(0.3)

    def grab(self) -> QImage:
        return self.w.grab().toImage()

    def view_point(self, x: float, y: float) -> QPointF:
        """Sensor px -> window px (where it is drawn in the live view)."""
        v = self.w.view
        p = v.sensor_to_widget(x, y)
        return QPointF(v.mapTo(self.w, QPoint(round(p.x()), round(p.y()))))

    def click(self, x: float, y: float) -> QPointF:
        """A real mouse click in the live view on sensor px (x, y)."""
        v = self.w.view
        p = v.sensor_to_widget(x, y)
        QTest.mouseClick(v, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(round(p.x()), round(p.y())))
        return self.view_point(x, y)

    def roi(self, size: str, centre_on_object: bool = False) -> None:
        cp = self.w.capture
        cp.roi_combo.setCurrentText(size)
        cp.apply_roi(on_object=centre_on_object)
        pump(0.6)

    def auto_exposure(self) -> None:
        self.w.capture._ae_start_once()
        pump_until(lambda: not getattr(self.w.capture, "_ae_once", False), 15, "auto exposure")
        pump(0.5)

    def moon(self, when: datetime = MOON_WHEN) -> None:
        self.w.simulator.scene.setCurrentText("moon")
        self.w.simulator.sim_time.setDateTime(QDateTime(when))
        pump(1.0)

    def solved(self, timeout: float = 60) -> None:
        """Wait until the Moon labels have a plate solve and follow the image."""
        mp = self.w.moon
        pump_until(lambda: mp.tracker is not None and mp.tracker.frame is not None and mp.tracker.tracking,
                   timeout, "plate solve")

    def goto_feature(self, name: str) -> None:
        """Moon tab: find a feature and Go to it; wait until it is centred and solved again."""
        mp = self.w.moon
        mp.find.setText(name)
        mp._find(name)
        mp.goto_b.click()
        pump_until(lambda: mp._refine_after is not None, 60, "go to")  # arrived (open loop)
        pump_until(lambda: mp._refine_after is None, 70, "solve after go to")  # solved: centring it now
        pump(1.0)
        wait_for(lambda: self.w.mount_panel._centring is None, 25)  # (it may hover just outside its deadband)
        self.auto_exposure()  # (another part of the Moon: another brightness)
        self.solved()

    def calibrate(self) -> None:
        mp = self.w.mount_panel
        mp.calibrate()
        pump_until(lambda: mp.cal_b.isEnabled() and self.w.ctx.calibration is not None, 90, "calibration")
        pump(0.5)

    def close(self) -> None:
        w = self.w
        try:
            if w.ctx.lock:
                w.mount_panel.lock_b.setChecked(False)
            w.cam_btn.setChecked(False)
        finally:
            w.close()
            pump(0.3)


def save_png(img: QImage, name: str) -> None:
    path = OUT / name
    img.save(str(path))
    print(f"  {path.name}: {img.width()}x{img.height()}, {path.stat().st_size / 1e6:.1f} MB")


# ------------------------------------------------------------------ the pictures
def hero() -> None:
    """The Moon with live feature names, on the Moon tab."""
    a = App(size=(1600, 900), moon_labels=True, moon_density=6, object_type="surface", target="Moon",
            sim_scene="moon")
    try:
        a.moon()
        a.roi("Full")
        a.auto_exposure()
        a.tab(a.w.mount_panel)
        a.calibrate()
        a.tab(a.w.moon)
        mp = a.w.moon
        mp.on.setChecked(True)
        a.solved()
        a.goto_feature(HERO_FEATURE)
        mp.clear_b.click()
        pump(3.0)
        save_png(a.grab(), "hero.png")
        # right-click: what is here, with the latitude / longitude grid
        mp.grid.setChecked(True)
        r = a.cam.roi
        x, y = r.x + r.w * 0.30, r.y + r.h * 0.40
        v = a.w.view
        p = v.sensor_to_widget(x, y)
        QTest.mouseClick(v, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, QPoint(round(p.x()), round(p.y())))
        pump(1.5)
        save_png(a.grab(), "moon_labels.png")
    finally:
        a.close()


def focus() -> None:
    """Turning the (simulated) focuser through focus: the sharpness curve rises, peaks and falls."""
    a = App(sim_scene="jupiter")
    try:
        o = a.sky.optics
        o.seeing_fwhm = 1.2
        a.roi("640x480")
        a.roi("640x480", centre_on_object=True)
        a.auto_exposure()
        o.focus_pos = o.best_focus + 450
        a.tab(a.w.focus)
        pump(1.0)
        a.w.focus.fa.clear()
        knob = a.w.simulator.sliders["focus_pos"][0]
        start, past, end = o.best_focus + 450, o.best_focus - 300, o.best_focus + 10

        def step(t):  # through focus and beyond, then back to the best
            pos = start + (past - start) * (t / 0.65) if t < 0.65 else past + (end - past) * ((t - 0.65) / 0.35)
            knob.setValue(int(round(pos)))

        gif = Gif(scale=SCALE)
        record(gif, a.grab, 14, 6, step,
               lambda img, t: caption(img, "Turning the focuser" if t < 0.97 else "In focus: the reading is green"))
        gif.hold(2500)
        gif.save("focus.webp")
    finally:
        a.close()


def adc() -> None:
    """Setting the ADC: the blue-red arrow shrinks as the prisms are spread."""
    a = App(sim_scene="jupiter")
    try:
        o = a.sky.optics
        o.seeing_fwhm, o.adc_dispersion, o.adc_angle_deg = 1.2, 3.5, 75.0
        o.focus_pos = o.best_focus
        a.roi("640x480")
        a.roi("640x480", centre_on_object=True)
        a.auto_exposure()
        a.tab(a.w.adc)
        pump(1.0)
        a.w.adc.adc.reset()
        disp = a.w.simulator.sliders["adc_dispersion"][0]

        def step(t):
            disp.setValue(int(round(10 * (3.5 - 3.3 * min(1.0, t / 0.85)))))

        gif = Gif(scale=SCALE)
        record(gif, a.grab, 12, 6, step, lambda img, t: caption(img, "Spreading the ADC prisms"))
        gif.hold(2500)
        gif.save("adc.webp")
    finally:
        a.close()


def collimation() -> None:
    """Learn the three secondary screws, then follow the advice until the donut is centred."""
    a = App(sim_scene="star")
    try:
        o = a.sky.optics
        o.focus_pos, o.seeing_fwhm = o.best_focus + 500, 1.5
        o.collimation_error, o.collimation_angle_deg = 0.10, 200.0
        a.w.capture.set_body("", announce=False, follow_sim=False)  # (Generic: a star)
        a.roi("320x240")  # the donut fills the view
        a.roi("320x240", centre_on_object=True)
        pump(1.0)
        a.w.capture.ae_max.setValue(100)  # a star is faint: allow longer exposures than for a planet (Capture tab)
        a.auto_exposure()  # (as the tab's own Auto exposure button does)
        col = a.w.collimation
        a.tab(col)
        pump(1.0)
        turn = col.learn_turn.value()
        col.toggle_learning()  # (not filmed: it waits for the measurements)
        for i in range(3):
            pump_until(lambda: col.learn is not None and col.learn["phase"] == "wait_turn", 30, "learning")
            a.sky.turn_screw(i, turn)
            col.learn_next()
        pump_until(lambda: col.learn is None, 30, "learning")
        col.reset()
        pump(3.0)

        gif = Gif(scale=SCALE)
        state = {"todo": [], "label": "Measuring"}

        def plan():
            rec = col._recommend(col.current) if col.current is not None else []
            # do each turn in small pieces, so the dot can be seen walking toward the centre
            state["todo"] = [(i, t / 6) for i, t in rec for _ in range(6)]
            state["label"] = "Turning: " + ", ".join(f"#{i + 1} {'⟳' if t > 0 else '⟲'} {abs(t):.2f}" for i, t in rec)

        def step(t):
            if state["todo"]:
                i, dt = state["todo"].pop(0)
                a.sky.turn_screw(i, dt)
                a.w.simulator.on_connected()

        record(gif, a.grab, 3, 5, None, lambda img, t: caption(img, "Screws learned; the tab says what to turn"))
        for _ in range(2):
            plan()
            if not state["todo"]:
                break
            record(gif, a.grab, 2.4, 5, step, lambda img, t: caption(img, state["label"]))
            col.reset()
            record(gif, a.grab, 3.0, 5, None, lambda img, t: caption(img, "Measuring again"))
        gif.hold(2500)
        gif.save("collimation.webp")
    finally:
        a.close()


def lock() -> None:
    """Lock-on: the planet is off centre and drifting; Lock brings it to the sensor centre and holds it."""
    a = App(sim_scene="jupiter", roi_keeper=False)
    try:
        a.w.capture.keeper.setChecked(False)  # the planet may wander on the sensor: the mount brings it back
        a.roi("1024x768")
        a.auto_exposure()
        a.tab(a.w.mount_panel)
        a.calibrate()
        a.slider("drift_ra", 0.8)
        a.slider("drift_dec", -0.5)
        sc = a.w._scroll[a.w.mount_panel]
        sc.verticalScrollBar().setValue(sc.verticalScrollBar().maximum())  # the lock-on error plot
        a.mount.goto_offset(30.0, 22.0)
        a.mount.wait_idle(30)
        pump(1.0)
        gif = Gif(scale=SCALE)
        record(gif, a.grab, 3, 6, None, lambda img, t: caption(img, "Off centre, drifting"))
        mp = a.w.mount_panel
        mp.where.setCurrentIndex(0)
        mp.lock_b.setChecked(True)
        record(gif, a.grab, 13, 6, None, lambda img, t: caption(img, "Lock on: the mount brings it to the centre"))
        gif.hold(1500)
        gif.save("lock.webp")
    finally:
        a.close()


def moon_goto() -> None:
    """Click a crater on the Moon: the mount brings it to the centre; the names stay on the surface."""
    a = App(moon_labels=True, moon_density=6, object_type="surface", target="Moon",
            sim_scene="moon")
    try:
        a.moon()
        a.roi("Full")
        a.auto_exposure()
        a.tab(a.w.mount_panel)
        a.calibrate()
        mp = a.w.moon
        mp.on.setChecked(True)
        a.tab(a.w.moon)
        a.solved()
        a.goto_feature(HERO_FEATURE)
        mp.clear_b.click()
        pump(2.0)
        from planetary_imager.lunar import features as F

        r = a.cam.roi
        local = mp.tracker.frame.offset(r.x, r.y)
        # a named crater a little away from the centre: centring moves by guide pulses (~30 px/s here)
        labs = [lb for lb in F.labels(local, r.w, r.h, min_px=40, kinds=F.kinds_of(["craters"]))
                if 0.12 < math.hypot(lb.x / r.w - 0.5, lb.y / r.h - 0.5) < 0.25]
        lb = max(labs, key=lambda lb: lb.radius_px)
        gif = Gif(scale=SCALE)
        record(gif, a.grab, 2.0, 5, None, lambda img, t: caption(img, f"Click a crater: {lb.feature.name}"))
        pt = a.click(r.x + lb.x, r.y + lb.y)
        speed, t0 = 3, time.monotonic()
        while time.monotonic() - t0 < 45:  # filmed until it is centred, played at 3x
            pump(0.6)
            img = a.grab()
            age = (time.monotonic() - t0) / 2
            if age < 1:
                click_mark(img, pt, age)
            caption(img, f"The mount brings it to the centre ({speed}× speed)")
            gif.add(img, 600 / speed)
            if a.w.mount_panel._centring is None and time.monotonic() - t0 > 3:
                break
        gif.hold(1500)
        gif.save("moon_goto.webp")
    finally:
        a.close()


def mosaic_plan() -> None:
    """The Moon mosaic plan follows the focal length: tiles are fitted to the sunlit Moon. Filmed from the
    tab's map, drawn large and square (in the tab it shares the width with the settings)."""
    a = App(sim_scene="moon", object_type="surface", target="Moon")
    try:
        a.moon()
        a.tab(a.w.mosaic)
        pump(1.0)
        setup, mp = a.w.setup, a.w.mosaic
        gif = Gif(scale=1.0)
        focals = list(range(800, 3001, 100)) + list(range(2900, 799, -100))

        def grab():
            img = mp.map.to_image(720, 720, 1.0).convertToFormat(QImage.Format.Format_RGB32)
            tiles = mp.plan.text().split("·")[0].split(" of ")[0].strip()  # "22 tiles (sunlit part)"
            caption(img, f"Focal length {setup.focal.value():.0f} mm: {tiles}")
            return img

        for f in focals:
            setup.focal.setValue(f)
            pump(0.15)
            gif.add(grab(), 350)
        gif.hold(1500)
        gif.save("mosaic_plan.webp")
    finally:
        a.close()


def mosaic_run() -> None:
    """A whole Moon mosaic in the simulator, the whole window filmed, with the feature names on: the GoTo
    calibration, the exposure set on the brightest tile, then every tile (10 frames each, to keep it short),
    the names following the field from tile to tile and the map showing the field of view."""
    a = App(size=(1600, 900), moon_labels=True, moon_density=6, object_type="surface", target="Moon",
            sim_scene="moon", mosaic_frames=10, mosaic_seconds=0.0)
    try:
        a.moon()
        a.roi("Full")
        a.auto_exposure()
        a.w.moon.on.setChecked(True)
        a.solved()
        a.tab(a.w.mosaic)
        pump(2.0)
        gif = Gif(scale=0.6)
        record(gif, a.grab, 2.5, 4, None,
               lambda img, t: caption(img, "Moon mosaic: the tiles fitted to tonight's sunlit Moon"))
        a.w.mosaic.start_b.click()
        pump_until(lambda: a.w.ctx.mosaic is not None and a.w.ctx.mosaic.active, 10, "mosaic start")
        run = a.w.ctx.mosaic
        speed, every = 6, 0.75  # a frame every 0.75 s, played 6x faster
        t0 = time.monotonic()
        while run.active and time.monotonic() - t0 < 900:
            pump(every)
            img = a.grab()
            tile = run.current_tile
            what = (f"tile {tile.index + 1} of {len(run.plan.tiles)}" if tile is not None
                    else "calibrating the GoTo, finding where it starts" if run.exposure is None and run.cal is None
                    else "setting the exposure on the brightest tile")
            caption(img, f"Moon mosaic with live feature names: {what} ({speed}× speed)")
            gif.add(img, every * 1000 / speed)
        if run.state != "done":
            raise RuntimeError(f"mosaic {run.state}")
        pump(2.0)
        img = a.grab()
        caption(img, f"Done: {len(run.plan.tiles)} tiles, back at the Moon's centre")
        gif.add(img, 3000)
        gif.save("mosaic_run.webp")
    finally:
        a.close()


def simulator() -> None:
    """The simulator: every scene, with seeing, focus and dispersion to play with."""
    a = App(sim_scene="jupiter")
    try:
        a.tab(a.w.simulator)
        sim = a.w.simulator
        o = a.sky.optics
        gif = Gif(scale=SCALE)
        setup = a.w.setup
        for scene, label, roi in (("jupiter", "Jupiter as it is now, with its moons", "800x600"),
                                  ("saturn", "Saturn", "1024x768"), ("mars", "Mars", "320x240"),
                                  ("sun", "The Sun: today's sunspots (NASA SDO), 500 mm", "Full"),
                                  ("moon", "The Moon (NASA maps, real phase)", "Full"),
                                  ("star", "A star: collimation practice", "640x480")):
            setup.focal.setValue(500 if scene == "sun" else 2500)  # (the whole Sun on the sensor)
            sim.scene.setCurrentText(scene)
            if scene == "moon":
                sim.sim_time.setDateTime(QDateTime(MOON_WHEN))
                pump(1.5)
            a.roi(roi)
            if roi != "Full":
                a.roi(roi, centre_on_object=True)
            if scene == "star":
                a.slider("focus_pos", o.best_focus + 450)
                a.slider("collimation_error", 0.08)
            a.auto_exposure()
            record(gif, a.grab, 2.0, 4, None, lambda img, t, s=label: caption(img, s))
            if scene == "jupiter":  # the seeing slider
                seeing = sim.sliders["seeing_fwhm"][0]
                record(gif, a.grab, 3.0, 4, lambda t: seeing.setValue(int(round(10 * (1.0 + 2.5 * t)))),
                       lambda img, t: caption(img, f"Seeing {seeing.value() / 10:.1f}\""))
                seeing.setValue(12)
        gif.save("simulator.webp")
    finally:
        a.close()


def object_view() -> None:
    """The Object view: Jupiter turned like the camera's image, three hours pass (the Great Red Spot comes
    round, the moons move), then Saturn and the Sun, and the quiet warning for a capture that is too long."""
    from datetime import timedelta, timezone

    from planetary_imager.bodies.ephemeris import view as body_view
    from planetary_imager.bodies.info import GRS_DEFAULT, grs_longitude, grs_transits

    a = App(size=(1600, 900), sim_scene="jupiter", object_view=True, seconds_auto=False)
    try:
        sim, w = a.w.simulator, a.w
        # an evening when the Great Red Spot crosses the middle: start an hour and a half before
        t = datetime(2027, 1, 15, 19, 0, tzinfo=timezone.utc)
        _, nxt = grs_transits(body_view("jupiter", t), grs_longitude(t, *GRS_DEFAULT))
        start = (nxt - timedelta(minutes=95)).astimezone().replace(tzinfo=None)
        sim.sim_time.setDateTime(QDateTime(start))
        pump(1.5)
        a.roi("1024x768")
        a.roi("1024x768", centre_on_object=True)
        a.auto_exposure()
        a.tab(w.mount_panel)
        a.calibrate()  # (the Object view turns with the calibration)
        a.tab(w.capture)
        w.sequence.frames.setValue(0)
        w.sequence.seconds.setValue(90)  # (a capture short enough: no warning until the end)
        ov = w.object_view

        def drawn() -> None:
            pump(0.3)
            wait_for(lambda: not ov._busy, 10)
            pump(0.2)

        ov.refresh(force=True)
        drawn()
        grab = lambda: w.view.grab().toImage()  # noqa: E731
        gif = Gif(scale=0.8)
        record(gif, grab, 3.0, 4, None, lambda img, t: caption(img, "Jupiter now, turned like the camera's image"))
        steps = 30
        for i in range(1, steps + 1):  # three hours, a step at a time (each scene drawn before the grab)
            sim.sim_time.setDateTime(QDateTime(start + timedelta(minutes=180 * i / steps)))
            pump_until(lambda: w.ctx.sky._scene is not None, 20, "scene")
            pump(0.15)
            drawn()
            img = grab()
            caption(img, f"+{180 * i / steps / 60:.1f} h: the Great Red Spot comes round, the moons move")
            gif.add(img, 220)
        gif.hold(1500)
        for body, label, roi in (("saturn", "Saturn: the rings' tilt, the moons", "1024x768"),
                                 ("sun", "The Sun (500 mm): today's sunspots, NOAA's numbers", "Full")):
            w.setup.focal.setValue(500 if body == "sun" else 2500)  # (the whole Sun on the sensor)
            w.capture.set_body(body)
            pump(1.0)
            a.roi(roi)
            if roi != "Full":
                a.roi(roi, centre_on_object=True)
            a.auto_exposure()
            ov.refresh(force=True)
            drawn()
            record(gif, grab, 3.0, 4, None, lambda img, t, s=label: caption(img, s))
        w.setup.focal.setValue(2500)
        w.capture.set_body("jupiter")
        pump(1.0)
        a.roi("1024x768", centre_on_object=True)
        a.auto_exposure()
        w.sequence.frames.setValue(0)
        w.sequence.seconds.setValue(300)
        ov.refresh(force=True)
        drawn()
        record(gif, grab, 3.5, 4, None,
               lambda img, t: caption(img, "5 minutes is too long for Jupiter: a quiet warning"))
        gif.hold(1500)
        gif.save("object_view.webp")
    finally:
        a.close()


def exposure_advice() -> None:
    """The Capture tab's exposure advice: Jupiter under a fast jet stream, recorded at a long exposure (low
    gain, the same brightness); a short burst shows how much detail a shorter exposure keeps. Cropped to the
    advice."""
    a = App(size=(1600, 900), sim_scene="jupiter")
    try:
        w, cp = a.w, a.w.capture
        o = a.sky.optics
        o.seeing_tau_s = 0.005  # a fast jet stream: the air changes every few milliseconds
        a.roi("640x480")
        a.roi("640x480", centre_on_object=True)
        a.auto_exposure()
        a.tab(cp)
        # the same brightness at 30 ms: what many set to keep the gain (and the noise) low
        cam = a.cam
        g = cam.controls()["gain"]
        e0, g0 = cam.get_control("exposure"), cam.get_control("gain")
        cp.gain.setValue(g.clamp(g.from_db(g.to_db(g0) - 20 * math.log10(30000 / e0))))
        cp.exp.setValue(30.0)
        pump(1.5)
        cp._advise_clicked()
        pump_until(lambda: cp._advising is None and "Measuring" not in cp.adv_label.text(), 90, "advice")
        if cp._advice is None:
            raise RuntimeError(cp.adv_label.text())
        pump(1.0)
        sa = w._scroll[cp]  # scroll the Capture tab so that the advice and its graph are in view
        bottom = cp.adv_plot.mapTo(sa.widget(), QPoint(0, cp.adv_plot.height())).y()
        sa.verticalScrollBar().setValue(bottom + 16 - sa.viewport().height())
        pump(0.5)
        box = cp.adv_plot.parentWidget()  # the "Auto exposure and advice" group
        r = box.rect().translated(box.mapTo(w, QPoint(0, 0))).adjusted(-10, -10, 10, 2)
        save_png(a.grab().copy(r), "exposure_advice.png")
    finally:
        a.close()


def flats() -> None:
    """The Flats and darks tab while it records a flat for a recording of the Moon: the dust on the sensor shows."""
    a = App(sim_scene="moon", object_type="surface", target="Moon", flat_dark_frames=500)
    try:
        w, sim = a.w, a.w.simulator
        a.moon()
        sim.dust.setChecked(True)
        w.flats.still.setChecked(True)
        a.roi("1024x768")
        a.auto_exposure()
        w.sequence.frames.setValue(100)
        w.rec_btn.click()
        pump_until(lambda: a.w.ctx.engine.last_light is not None and not w.busy(), 60, "recording")
        a.tab(w.flats)
        sim.front.setCurrentIndex(sim.front.findData("cloth"))
        pump(0.5)
        w.flats.flat_b.click()
        pump_until(lambda: w.ctx.engine.record_status().get("frames", 0) > 200, 60, "flat")
        pump(0.6)
        save_png(a.grab(), "flats.png")
        pump_until(lambda: w.ctx.flat_dark is None, 60, "end of the flat")
    finally:
        a.close()


def night() -> None:
    """Night mode, with the slider for the picture's brightness on the live view."""
    a = App(sim_scene="jupiter")
    try:
        a.roi("640x480")
        a.roi("640x480", centre_on_object=True)
        a.auto_exposure()
        a.tab(a.w.focus)
        pump(4.0)
        a.w.night_b.setChecked(True)
        pump(1.0)
        save_png(a.grab(), "night.png")
    finally:
        a.close()


SHOTS = {"hero": hero, "focus": focus, "adc": adc, "collimation": collimation, "lock": lock,
         "moon_goto": moon_goto, "mosaic_plan": mosaic_plan, "mosaic_run": mosaic_run, "simulator": simulator,
         "object_view": object_view, "exposure_advice": exposure_advice, "flats": flats, "night": night}


def main(names: list[str]) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    todo = names or list(SHOTS)
    bad = [n for n in todo if n not in SHOTS]
    if bad:
        print(f"unknown: {', '.join(bad)}; choose from {', '.join(SHOTS)}")
        return 2
    try:
        for n in todo:
            print(n)
            SHOTS[n]()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
