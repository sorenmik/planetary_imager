"""Collimation: donut brightness cross-check, screw model, and learning the screws end to end (simulator)."""
import math
import os
import time
from datetime import datetime, timezone

import numpy as np
import pytest

from planetary_imager.hardware.camera import Roi
from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.hardware.sim.sky import SimSky
from planetary_imager.imaging.collimation import ScrewModel, analyze_donut, analyze_star, tilt_agreement
from planetary_imager.imaging.debayer import bin2_luma, luma


def test_screw_model_recommendation_cancels_error():
    m = ScrewModel([(0.3, 0.0), (-0.15, 0.26), (-0.15, -0.26)])  # 120° apart, 0.3 /turn
    assert m.ok
    for err in [(0.04, 0.01), (-0.03, 0.05), (0.0, -0.06)]:
        rec = m.recommend(err)
        assert 1 <= len(rec) <= 2  # two screws are enough
        e = np.array(err) + sum(np.array(m.responses[i]) * t for i, t in rec)
        assert np.hypot(*e) < 1e-9
    assert not ScrewModel([(0.3, 0.0), (0.29, 0.01), (0.31, -0.01)]).ok  # all the same way: unusable


def test_donut_brightness_slope_agrees_with_offset(sky, cam):
    sky.set_scene("star")
    o = sky.optics
    o.focus_pos = o.best_focus + 500
    o.collimation_error, o.collimation_angle_deg = 0.06, 200.0
    cam.set_control("exposure", 30000)
    cam.set_control("gain", 150)
    rs = [r for r in (analyze_donut(bin2_luma(cam.read_frame().data)) for _ in range(6)) if r]
    ov = np.mean([r.offset_vec for r in rs], axis=0)
    tv = np.mean([r.tilt for r in rs], axis=0)
    assert abs(((math.degrees(math.atan2(tv[1], tv[0])) - 200) + 180) % 360 - 180) < 15
    assert tilt_agreement(tuple(ov), tuple(tv)) == "agrees"


def test_coma_throws_the_flare_away_from_the_shadow(sky, cam):
    """Rays through a telescope with coma: which side the shadow and the flare go to. The simulator had both on one side."""
    rng = np.random.default_rng(1)
    r, phi = np.sqrt(rng.uniform(0.34 ** 2, 1, 200_000)), rng.uniform(0, 2 * np.pi, 200_000)
    coma = np.array([2 + np.cos(2 * phi), np.sin(2 * phi)]) * r ** 2  # (the zone r: a circle of its own, off to +x)
    assert np.median(coma[0]) > 0.5  # in focus: the light is thrown to +x, away from the bright tip at 0
    for focus in (40.0, -40.0):  # outside and inside of focus
        x, y = coma + focus * r * np.array([np.cos(phi), np.sin(phi)])
        edge = [(x[(np.abs(r - at) < 0.01)].max() + x[(np.abs(r - at) < 0.01)].min()) / 2 for at in (0.99, 0.35)]
        assert edge[1] < edge[0] - 1  # the shadow is off to -x
    # the simulator does the same
    sky.set_scene("star")
    o = sky.optics
    o.seeing_fwhm, o.collimation_error, o.collimation_angle_deg = 0.8, 0.12, 70.0
    cam.set_control("exposure", 5000)
    cam.set_control("gain", 100)
    flare = np.mean([analyze_star(bin2_luma(cam.read_frame().data)).vector for _ in range(8)], axis=0)
    o.focus_pos = o.best_focus + 500
    cam.set_control("exposure", 30000)
    cam.set_control("gain", 150)
    shadow = donut_reading(sky, cam)
    turn = math.degrees(math.atan2(flare[1], flare[0]) - math.atan2(shadow[1], shadow[0])) % 360
    assert abs(turn - 180) < 20


def donut_reading(sky, cam, frames: int = 8) -> np.ndarray:
    """The measured shadow offset, a vector in units of the radius, averaged over some frames."""
    rs = [analyze_donut(luma(cam.read_frame().data, 900)[0]) for _ in range(frames)]
    return np.mean([r.offset_vec for r in rs], axis=0)


@pytest.mark.parametrize("defocus, seeing", [(500, 1.5), (300, 1.5), (500, 3.0)])
def test_a_large_error_reads_large(sky, cam, defocus, seeing):
    """The dim side of the ring was cut away: 20 % read 11 %, and 30 % read 8 %."""
    sky.set_scene("star")
    o = sky.optics
    o.focus_pos, o.seeing_fwhm = o.best_focus + defocus, seeing
    cam.set_control("exposure", 30000)
    cam.set_control("gain", 150)
    o.collimation_error = 0.0
    assert np.hypot(*donut_reading(sky, cam)) < 0.01
    for err, ang in ((0.06, 200.0), (0.12, 20.0), (0.20, 290.0), (0.30, 110.0)):
        o.collimation_error, o.collimation_angle_deg = err, ang
        x, y = donut_reading(sky, cam)
        assert 0.65 * err < math.hypot(x, y) < 1.05 * err, (err, math.hypot(x, y))  # (it read 0.55 × and less)
        assert abs((math.degrees(math.atan2(y, x)) - ang + 180) % 360 - 180) < 5


def test_the_screws_are_learned_at_a_large_error(sky, cam):
    """At 20 % they were "learned" the wrong way round, and following the advice made the error worse."""
    sky.set_scene("star")
    o = sky.optics
    o.focus_pos, o.seeing_fwhm = o.best_focus + 500, 1.5
    o.collimation_error, o.collimation_angle_deg = 0.20, 200.0
    cam.set_control("exposure", 30000)
    cam.set_control("gain", 150)
    before, learned = donut_reading(sky, cam), []
    for i in range(3):
        sky.turn_screw(i, 0.125)
        after = donut_reading(sky, cam)
        learned.append(tuple((after - before) / 0.125))
        before = after
    for (x, y), a in zip(learned, o.screw_angles_deg):
        assert abs((math.degrees(math.atan2(y, x)) - a + 180) % 360 - 180) < 20, learned
    for _ in range(2):
        for i, t in ScrewModel(learned).recommend(tuple(donut_reading(sky, cam))):
            sky.turn_screw(i, t)
    assert o.collimation_error < 0.02


@pytest.mark.parametrize("gain, clipped", [(200, True), (107, False)])
def test_limb_hint_works_clipped_and_unclipped(gain, clipped):
    """The limb hint used to work only on overexposed planets (the inner 'shelf' fooled it otherwise)."""
    from planetary_imager.imaging.collimation import LimbAnalyzer
    from planetary_imager.imaging.metrics import sharpness

    sky = SimSky("jupiter", seed=3)
    o = sky.optics
    o.focus_pos, o.seeing_fwhm = o.best_focus, 1.0
    cam = SimCamera(sky, "ASI178MC", realtime=False)
    cam.open()
    cam.set_roi(cam.centered_roi(640, 480))
    cam.start()
    cam.set_control("exposure", 10000)
    cam.set_control("gain", gain)
    try:
        for err, ang in ((0.0, 0.0), (0.06, 150.0)):
            o.collimation_error, o.collimation_angle_deg = err, ang
            la = LimbAnalyzer()
            for _ in range(30):
                f = cam.read_frame(1000)
                lum, _ = luma(f.data, 900)
                la.add(lum, sharpness(lum))
            assert (f.data.max() == 255) == clipped
            h = la.result()
            if err == 0:
                assert h.strength < 0.10  # green: "no significant asymmetry"
            else:
                assert h.strength > 0.18  # red
                assert abs(((h.angle_deg - ang) + 360) % 360 - 180) < 15  # the flare points away from the error
    finally:
        cam.close()


def test_what_kind_of_star_a_picture_shows():
    from planetary_imager.imaging.collimation import star_kind

    def look(scene, focus=0.0, when=None, seeing=2.0):
        sky = SimSky(scene, seed=6)
        if when:
            sky.set_time(datetime(*when, tzinfo=timezone.utc))
        o = sky.optics
        o.focus_pos, o.seeing_fwhm = o.best_focus + focus, seeing
        cam = SimCamera(sky, realtime=False)
        cam.open()
        cam.set_control("exposure", 30000 if focus else 4000)
        cam.set_control("gain", 200)
        cam.start()
        cam.set_roi(Roi(1548 - 400, 1040 - 300, 800, 600))
        try:
            small = [luma(cam.read_frame(5000).data, 900) for _ in range(6)]
            return [star_kind(img, 4.0 / 0.198 * sc[0]) for img, sc in small]
        finally:
            cam.close()

    assert look("star", 500) == ["donut"] * 6
    assert look("star") == ["star"] * 6
    assert look("star", seeing=3.0) == ["star"] * 6
    for planet in ("jupiter", "saturn", "mars", "venus"):
        assert look(planet, when=(2026, 12, 20)) == [None] * 6, planet
    noise = np.random.default_rng(1).normal(20, 4, (400, 600)).clip(0, 255).astype(np.uint8)
    assert star_kind(noise, 20) is None and star_kind(np.zeros((400, 600), np.uint8), 20) is None

def _flare(scene, day, err, angle=30.0, defocus=0.0, seeing=1.5):
    """The limb's flare in radii of the Airy disk, as the Collimation tab gives it, and the direction of the error (the flare
    points away from it)."""
    from planetary_imager.imaging.collimation import LimbAnalyzer
    from planetary_imager.imaging.metrics import sharpness

    sky = SimSky(scene, seed=3)
    sky.set_time(day.replace(tzinfo=timezone.utc))
    o = sky.optics
    o.focus_pos, o.seeing_fwhm = o.best_focus + defocus, seeing
    o.collimation_error, o.collimation_angle_deg = err, angle
    cam = SimCamera(sky, "ASI178MC", realtime=False)
    cam.open()
    cam.set_roi(cam.centered_roi(640, 480))
    cam.start()
    cam.set_control("exposure", 10000)
    cam.set_control("gain", 110)
    la = LimbAnalyzer()
    try:
        for _ in range(24):
            lum, (sx, _sy) = luma(cam.read_frame(3000).data, 900)
            la.add(lum, sharpness(lum))
        h = la.result()
        return h.flare * cam.pixel_scale(o.focal_mm) / sx / (1.22 * 550e-9 / (o.aperture_mm / 1000) * 206265), h.angle_deg + 180
    finally:
        cam.close()


OPPOSITION, SIDE_ON = datetime(2027, 2, 10, 22), datetime(2026, 12, 26, 21)  # Jupiter's: phase angle 0.2 and 8.3 degrees


@pytest.mark.parametrize("scene, day", [("jupiter", OPPOSITION), ("jupiter", SIDE_ON), ("mars", datetime(2027, 2, 19, 22)),
                                        ("saturn", datetime(2026, 12, 26, 18))])
@pytest.mark.parametrize("defocus, seeing", [(0, 1.5), (137, 1.5), (0, 3.0)])
def test_the_limb_tells_an_error_from_none(scene, day, defocus, seeing):
    """Both read "slight asymmetry, adjust the secondary": the planet's own shadow side gives some flare, Saturn's rings
    disturbed the fit, and out of focus an error of 15 % read hardly more."""
    from planetary_imager.gui.tabs.collimation import COLLIMATION_MODES

    c = COLLIMATION_MODES[2]
    flare, _ = _flare(scene, day, 0.0, defocus=defocus, seeing=seeing)
    assert flare < c["good"]
    flare, angle = _flare(scene, day, 0.15, defocus=defocus, seeing=seeing)
    assert flare > c["warn"] and abs((angle - 30 + 180) % 360 - 180) < 20  # (Saturn, out of focus: up to 16)


pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_what_the_limb_says(tmp_path):
    """Only a hint: it must not tell anybody to turn a screw, and Venus cannot be used."""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), sim_scene="jupiter"))
    w.show()

    def pump(sec, until=lambda: False):
        t = time.time()
        while time.time() - t < sec and not until():
            app.processEvents()
            time.sleep(0.01)
        return until()

    try:
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        assert pump(30, lambda: w.ctx.engine.frames > 0 and not w.capture._ae_once)
        col, sky = w.collimation, w.ctx.sky
        w.simulator._sim_when = SIDE_ON.replace(tzinfo=timezone.utc)
        w.simulator._apply_time()
        w.tabs.setCurrentWidget(w._scroll[col])
        assert col.cfg["key"] == "limb"
        for err, big, action in ((0.0, "no flare", "nothing to see here"), (0.15, "likely miscollimated", "Check it on a star")):
            sky.optics.collimation_error, sky.optics.collimation_angle_deg = err, 30.0
            pump(0.5)
            col.reset()
            assert pump(30, lambda: big in col.big.text() and action in col.action.text()), (col.big.text(), col.action.text())
        w.capture.set_body("venus")
        assert pump(30, lambda: "use a star" in col.big.text()) and "% lit" in col.info.text() and not col.action.text()
    finally:
        w.cam_btn.setChecked(False)
        w.close()


def test_every_method_shows_the_error_on_the_same_side(tmp_path):
    """The in-focus star and the limb pointed to the flare, the donut to the shadow: opposite sides for the same telescope."""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), sim_scene="star", collimation_auto=False))
    w.show()

    def pump(sec, until=lambda: False):
        t = time.time()
        while time.time() - t < sec and not until():
            app.processEvents()
            time.sleep(0.01)
        return until()

    try:
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        assert pump(30, lambda: w.ctx.engine.frames > 0 and not w.capture._ae_once)
        col, sky, cam = w.collimation, w.ctx.sky, w.ctx.camera
        w.tabs.setCurrentWidget(w._scroll[col])
        o = sky.optics
        o.seeing_fwhm, o.collimation_error, o.collimation_angle_deg = 1.0, 0.12, 70.0
        for key, scene, focus, exposure, gain in (("donut", "star", 500, 30000, 150), ("star", "star", 0, 5000, 100),
                                                  ("limb", "jupiter", 0, 10000, 110)):
            if sky.scene_name != scene:
                sky.set_scene(scene)
            o.focus_pos = o.best_focus + focus
            cam.set_control("exposure", exposure)
            cam.set_control("gain", gain)
            col._choose(key)
            pump(0.5)
            col.reset()
            need = 10 if key != "limb" else 1
            assert pump(30, lambda: col.current is not None and len(col._vecs) >= need), key
            x, y = col.current
            assert abs((math.degrees(math.atan2(y, x)) - 70 + 180) % 360 - 180) < 25, (key, x, y)
            if key == "star":  # the arrow in the live image shows the flare as it is seen there
                assert col.result[3] * x < 0 and col.result[4] * y < 0
            assert ("flare toward" in col.info.text()) == (key != "donut")
    finally:
        w.cam_btn.setChecked(False)
        w.close()


def test_learn_screws_then_follow_the_advice(tmp_path):
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), sim_scene="star"))
    w.show()

    def pump(sec):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            time.sleep(0.01)

    def pump_until(cond, timeout=20):
        t = time.time()
        while time.time() - t < timeout:
            pump(0.05)
            if cond():
                return
        raise AssertionError("timed out")

    try:
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        pump(0.5)
        sky, cam = w.ctx.sky, w.ctx.camera
        o = sky.optics
        o.focus_pos, o.seeing_fwhm = o.best_focus + 500, 1.5
        o.collimation_error, o.collimation_angle_deg = 0.06, 200.0
        cam.set_control("exposure", 30000)
        cam.set_control("gain", 150)
        col = w.collimation
        w.tabs.setCurrentWidget(w._scroll[col])
        pump(1.0)

        # --- learn: turn each simulated screw clockwise by the learning turn when asked
        turn = col.learn_turn.value()
        col.toggle_learning()
        for i in range(3):
            pump_until(lambda: col.learn is not None and col.learn["phase"] == "wait_turn")
            assert f"screw #{i + 1}" in col.learn_status.text()
            sky.turn_screw(i, turn)
            col.learn_next()
        pump_until(lambda: col.learn is None)
        learned = w.ctx.settings.collimation_screw_response
        assert len(learned) == 3, col.learn_status.text()
        # the measured donut offset reads ~0.85-0.95x the simulator's injected error (blur shrinks the shadow
        # offset). That scale is common to every reading, so it doesn't affect the advice: check directions
        # and that all screws see the same scale, not the absolute size.
        scales = []
        for (lx, ly), a in zip(learned, o.screw_angles_deg):
            d_ang = (math.degrees(math.atan2(ly, lx)) - a + 180) % 360 - 180
            assert abs(d_ang) < 12, (d_ang, learned)
            scales.append(math.hypot(lx, ly) / o.screw_gain_per_turn)
        assert 0.6 < min(scales) and max(scales) < 1.1, scales
        assert max(scales) / min(scales) < 1.25, scales

        # --- follow the advice (twice, as at the telescope: turn, re-measure, turn)
        for _ in range(2):
            col.reset()
            pump(2.0)
            rec = col._recommend(col.current)
            if not rec:
                break
            assert "Turn #" in col.action.text()
            for i, t in rec:
                sky.turn_screw(i, t)
        assert o.collimation_error < 0.02  # in the green zone
        col.reset()
        pump(2.0)
        assert "within tolerance" in col.action.text()
    finally:
        w.cam_btn.setChecked(False)
        w.close()


def test_the_method_follows_the_object_and_the_picture(tmp_path):
    """The tab opened with the donut method and said "no donut" to a planet."""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path), sim_scene="star", target_body=""))
    w.show()

    def pump(sec, until=lambda: False):
        t = time.time()
        while time.time() - t < sec and not until():
            app.processEvents()
            time.sleep(0.01)
        return until()

    col = w.collimation
    key = lambda: col.cfg["key"]  # noqa: E731
    try:
        assert col.auto.isChecked() and key() == "donut"
        w.cam_combo.setCurrentText("Simulator ASI178MC")
        w.cam_btn.setChecked(True)
        o, cam = w.ctx.sky.optics, w.ctx.camera
        o.seeing_fwhm, o.focus_pos = 1.5, o.best_focus
        cam.set_control("exposure", 5000)
        cam.set_control("gain", 200)
        w.tabs.setCurrentWidget(w._scroll[col])
        assert pump(20, lambda: key() == "star")  # it is in focus
        o.focus_pos = o.best_focus + 500
        cam.set_control("exposure", 30000)
        assert pump(20, lambda: key() == "donut")
        w.capture.set_body("jupiter", follow_sim=False)  # picked while the star is still in view
        assert key() == "limb"
        assert pump(20, lambda: key() == "donut")
        col.toggle_learning()
        w.capture.set_body("mars", follow_sim=False)
        assert key() == "donut" and col.learn is not None  # not while the screws are learned
        col.toggle_learning()
        w.ctx.sky.set_scene("jupiter")
        o.focus_pos = o.best_focus
        cam.set_control("exposure", 4000)
        assert pump(20, lambda: key() == "limb")
        col.mode.setCurrentIndex(0)
        col.mode.activated.emit(0)  # by hand: it stays
        assert not col.auto.isChecked()
        assert pump(10, lambda: "no donut" in col.big.text())
        assert "use the method for a planet" in col.info.text()
        pump(2)
        w.capture.set_body("jupiter")
        assert key() == "donut"
        w.save_settings()
        assert not Settings.load().collimation_auto
        again = MainWindow(Settings(out_dir=str(tmp_path), target_body="saturn"))
        assert again.collimation.cfg["key"] == "limb"  # the object of the last session
        again.close()
    finally:
        w.cam_btn.setChecked(False)
        w.close()
