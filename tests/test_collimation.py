"""Collimation: donut brightness cross-check, screw model, and learning the screws end to end (simulator)."""
import math
import os
import time

import numpy as np
import pytest

from planetary_imager.imaging.collimation import ScrewModel, analyze_donut, tilt_agreement
from planetary_imager.imaging.debayer import bin2_luma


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


@pytest.mark.parametrize("gain, clipped", [(200, True), (107, False)])
def test_limb_hint_works_clipped_and_unclipped(gain, clipped):
    """The limb hint used to work only on overexposed planets (the inner 'shelf' fooled it otherwise)."""
    from planetary_imager.hardware.sim.camera import SimCamera
    from planetary_imager.hardware.sim.sky import SimSky
    from planetary_imager.imaging.collimation import LimbAnalyzer
    from planetary_imager.imaging.debayer import luma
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
                assert abs(((h.angle_deg - ang) + 180) % 360 - 180) < 15
    finally:
        cam.close()


pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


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
        # the measured donut offset reads ~0.75-0.85x the simulator's injected error (blur shrinks the shadow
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
