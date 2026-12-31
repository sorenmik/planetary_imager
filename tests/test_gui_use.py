"""Small things that go wrong while using the window: they must be told, and nothing may change by accident."""
import json
import os
import time

import numpy as np
import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def pump(app, seconds, until=None, patience=40):
    """Let the window work for `seconds`, or until it is so: then for as long as a busy computer may need. patience=0: it
    must not become so within the seconds."""
    if until is None:
        until = lambda: False  # noqa: E731
    else:
        seconds = max(seconds, patience)
    t = time.time()
    while time.time() - t < seconds and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


@pytest.fixture
def window(app, tmp_path):
    """The main window with the simulated camera connected and showing pictures."""
    from conftest import MOON_WHEN
    from PySide6.QtCore import QCoreApplication, QEvent

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    w = MainWindow(Settings(out_dir=str(tmp_path / "out"), lookback_s=0.0))
    w.simulator._sim_when = MOON_WHEN
    w.show()
    w.cam_combo.setCurrentText("Simulator ASI120MC")
    w.cam_btn.setChecked(True)
    assert pump(app, 20, lambda: w.ctx.engine.frames > 0)
    yield w
    w.close()
    pump(app, 0.1)
    # Closed is only hidden: a hundred windows of 70 MB would stay until the last test, each restyled with the others
    w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_recording_says_where_it_was_saved(app, window, tmp_path):
    window.sequence.frames.setValue(10)
    window.sequence.start()
    assert pump(app, 15, lambda: "Saved" in window.logbox.toPlainText())
    path = next((tmp_path / "out").rglob("*.ser"))
    assert f"Saved {path} (10 frames" in window.logbox.toPlainText()


def test_size_and_free_space_before_recording(app, window, monkeypatch, tmp_path):
    import shutil
    import threading
    from types import SimpleNamespace

    seq = window.sequence
    seq.frames.setValue(100)
    seq.seconds.setValue(0)
    assert pump(app, 10, lambda: window.ctx.engine.fps > 1)
    frame = window.ctx.engine.latest().data.nbytes
    monkeypatch.setattr(seq.free, "look", lambda folder: 50_000_000_000)
    seq.on_tick()
    assert f"About {100 * frame / 1e6:.1f} MB, 50.0 GB free on the disk." in seq.plan.text()
    seq.repeat.setValue(3)
    assert f"about {100 * frame / 1e6:.1f} MB a capture, {300 * frame / 1e6:.1f} MB in all" in seq.room_text()[0]
    window.capture.debayer.setChecked(True)  # three colours a pixel
    assert f"about {300 * frame / 1e6:.1f} MB a capture" in seq.room_text()[0]
    window.capture.debayer.setChecked(False)
    seq.repeat.setValue(1)
    # too little: it says so, and records all the same (the sizes are estimates)
    monkeypatch.setattr(seq.free, "look", lambda folder: 5_000_000)
    seq.on_tick()
    assert "⚠" in seq.plan.text() and "5.0 MB free on the disk: too little." in seq.plan.text()
    seq.start()
    assert "⚠ The disk may get full: about" in window.logbox.toPlainText()
    assert pump(app, 20, lambda: "Saved" in window.logbox.toPlainText())
    path = next((tmp_path / "out").rglob("*.ser"))
    assert path.stat().st_size == pytest.approx(100 * frame, rel=0.01)
    assert f"0 dropped, {path.stat().st_size / 1e6:.1f} MB)" in window.logbox.toPlainText()
    # until stopped: how fast it grows
    seq.frames.setValue(0)
    assert " a minute, " in seq.room_text()[0]
    monkeypatch.undo()

    # the disk itself: asked in a thread, for the folder above when the folder is not there yet
    answer = threading.Event()  # (a quick disk would answer before look() is back)
    monkeypatch.setattr(shutil, "disk_usage", lambda p: answer.wait(30) and SimpleNamespace(free=len(str(p))))
    assert seq.free.look(str(tmp_path / "not" / "there")) is None
    answer.set()
    assert pump(app, 5, lambda: seq.free.look(str(tmp_path / "not" / "there")) == len(str(tmp_path)))

    def gone(p):
        raise OSError("the network path was not found")

    monkeypatch.setattr(shutil, "disk_usage", gone)
    seq.free.look(str(tmp_path))
    pump(app, 0.3)
    assert seq.free.look(str(tmp_path)) is None and "free" not in seq.room_text()[0]


def test_the_size_is_worked_out_from_one_frame_rate(app, window, monkeypatch):
    """The camera's thread changes the frame rate at any time, to 0 when the camera falls silent."""
    import threading

    seq = window.sequence
    seq.frames.setValue(100)
    seq.seconds.setValue(0)
    eng = window.ctx.engine
    assert pump(app, 10, lambda: eng.fps > 1)
    frame = eng.latest().data.nbytes
    rates = []

    def fps(self):  # another one each time the window reads it, and then none
        if threading.current_thread() is not threading.main_thread():
            return 30.0
        rates.append(None)
        return (30.0, 20.0, 0.0)[min(len(rates), 3) - 1]

    monkeypatch.setattr(type(eng), "fps", property(fps, lambda self, v: None), raising=False)
    monkeypatch.setattr(seq.free, "look", lambda folder: None)
    rates.clear()
    assert seq.room_text() == (f"about {100 * frame / 1e6:.1f} MB", False)


def test_a_sound_when_a_recording_ends_by_itself(app, window, monkeypatch):
    from planetary_imager.gui import main_window

    beeps = []
    monkeypatch.setattr(main_window.QApplication, "beep", lambda: beeps.append(1))
    seq = window.sequence
    seq.frames.setValue(5)
    seq.repeat.setValue(2)
    seq.start()
    assert pump(app, 20, lambda: beeps) and len(window.ctx.sequencer.results) == 2  # (once, not for each capture)
    pump(app, 1.2)
    assert beeps == [1]
    seq.frames.setValue(0)
    seq.seconds.setValue(0)
    window.rec_btn.click()
    assert pump(app, 10, lambda: window.ctx.engine.recording)
    window.rec_btn.click()  # Stop
    assert pump(app, 10, lambda: not window.ctx.sequencer.active)
    pump(app, 1.2)
    assert beeps == [1]
    seq.sound.setChecked(False)
    seq.frames.setValue(5)
    seq.start()
    assert pump(app, 10, lambda: not window.ctx.sequencer.active)
    pump(app, 1.2)
    assert beeps == [1]


def test_closing_while_it_records_asks(app, window, monkeypatch, tmp_path):
    """The window closed, and the rest of the capture was lost without a word."""
    from planetary_imager.gui import main_window

    asked, answers = [], [False, True]
    monkeypatch.setattr(main_window, "ask_close", lambda parent, what: asked.append(what) or answers.pop(0))
    seq = window.sequence
    seq.frames.setValue(0)
    seq.seconds.setValue(0)
    seq.start()
    assert pump(app, 10, lambda: window.ctx.engine.record_status().get("frames", 0) > 5)
    window.close()
    assert window.isVisible() and window.ctx.engine.recording and asked == ["A recording is still running."]
    n = window.ctx.engine.record_status()["frames"]
    assert pump(app, 10, lambda: window.ctx.engine.record_status()["frames"] > n)  # it goes on
    assert "MB" in seq.progress_text(window.ctx.engine.record_status())
    window.close()
    assert not window.isVisible() and len(asked) == 2
    assert len(list((tmp_path / "out").rglob("*.ser"))) == 1  # what was recorded is there


def test_disconnecting_the_camera_while_it_records_asks(app, window, monkeypatch, tmp_path):
    """It ended the recording without a question or a "Saved", and the button stayed on Stop."""
    from planetary_imager.gui import main_window

    asked, answers = [], [False, True]
    monkeypatch.setattr(main_window, "ask_disconnect", lambda parent, what: asked.append(what) or answers.pop(0))
    seq = window.sequence
    seq.frames.setValue(0)
    seq.seconds.setValue(0)
    window.rec_btn.click()
    assert pump(app, 10, lambda: window.ctx.engine.record_status().get("frames", 0) > 5)
    assert pump(app, 5, lambda: "Stop" in window.rec_btn.text())
    window.cam_btn.click()
    assert asked == ["A recording is still running."] and window.ctx.engine.recording
    assert window.cam_btn.isChecked() and window.cam_btn.text() == "Disconnect camera"
    window.cam_btn.click()
    assert window.ctx.camera is None and window.cam_btn.text() == "Connect camera"
    path, = (tmp_path / "out").rglob("*.ser")
    assert f"Saved {path}" in window.logbox.toPlainText()
    assert window.rec_btn.text() == "● Record" and not window.rec_btn.isChecked() and not window.st_rec.text()
    window.cam_btn.click()  # connected again, and nothing to ask about
    assert pump(app, 20, lambda: window.ctx.engine is not None and window.ctx.engine.frames > 0)
    window.cam_btn.click()
    assert window.ctx.camera is None and len(asked) == 2


def test_stopping_between_two_captures_is_told(app, window):
    seq, said = window.sequence, lambda: window.logbox.toPlainText()
    seq.frames.setValue(3)
    seq.repeat.setValue(0)
    seq.interval.setValue(1)
    seq.start()
    assert pump(app, 20, lambda: window.ctx.sequencer.state == "waiting" and seq._was_waiting)
    window.rec_btn.click()
    assert pump(app, 10, lambda: "Stopped: no more captures after the first" in said())


def test_a_cut_capture_says_where_it_is(app, window, tmp_path):
    seq = window.sequence
    seq.frames.setValue(0)
    seq.seconds.setValue(3)
    seq.segment_seconds = lambda: 1.0
    seq.start()
    assert pump(app, 30, lambda: "the capture was cut into" in window.logbox.toPlainText())
    folder = next((tmp_path / "out").rglob("*.ser")).parent
    assert f"files, in {folder}" in window.logbox.toPlainText()


def test_a_planet_that_leaves_the_picture_is_told(app, window, monkeypatch):
    """The recording went on without it, and nobody knew."""
    from planetary_imager.gui import main_window

    sounds, sky, seq = [], window.ctx.sky, window.sequence
    said = lambda what: what in window.logbox.toPlainText()  # noqa: E731
    monkeypatch.setattr(main_window.QApplication, "beep", lambda: sounds.append(1))
    monkeypatch.setattr(main_window, "WATCH_AGAIN_S", 0.0)
    monkeypatch.setattr(main_window, "WATCH_AGAIN_RECORDING_S", 0.0)
    window.capture.set_body("jupiter")
    window.capture.roi_combo.setCurrentText("640x480")
    window.capture.apply_roi()
    window.capture.keeper.setChecked(False)
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    assert pump(app, 20, lambda: not window.capture._ae_once and window._planet_watch._armed)
    assert window.view.alert == "" and not said("Jupiter is") and not said("Jupiter has")
    # in the preview: on the picture and in the messages
    scale = window.ctx.image_scale()

    def move(px):  # how far from the middle, to one side
        sky.manual_offset = np.array([px * scale, 0.0])

    f, info = window.ctx.engine.latest(), window.ctx.camera.info
    r, edge = f.meta["disk_r"], 0

    def room():  # from its middle to the nearest edge
        x, y = sky.object_sensor_pos(info)
        return min(x - f.roi.x, f.roi.x + f.roi.w - x, y - f.roi.y, f.roi.y + f.roi.h - y)

    while room() > 0.5 * r:
        edge += 2
        move(edge)
    assert pump(app, 20, lambda: said("Jupiter is cut off at the")), window.view.alert
    assert "is cut off at the" in window.view.alert and not sounds
    window.view.grab()  # (it is drawn without an error)
    move(0.0)
    assert pump(app, 10, lambda: window.view.alert == "")
    # and in a recording with a sound
    seq.frames.setValue(0)
    seq.seconds.setValue(0)
    seq.start()
    assert pump(app, 10, lambda: window.ctx.engine.recording and window._planet_watch._armed)
    move(5 * edge)
    assert pump(app, 20, lambda: said("The recording goes on")) and sounds and "Jupiter" in window.view.alert
    assert window.ctx.engine.recording
    move(0.0)
    assert pump(app, 20, lambda: said("Jupiter is in the picture again")) and window.view.alert == ""
    window.ctx.sequencer.stop()
    window.capture.set_object_type("surface")  # the Moon fills it: nothing to miss
    move(5 * edge)
    pump(app, 4)
    assert window.view.alert == ""


def test_a_moon_left_in_the_picture_is_not_the_planet(app, window):
    """Jupiter had left, the cross jumped to one of its moons, and the warning went away."""
    from datetime import datetime, timezone

    sky, cap = window.ctx.sky, window.capture
    sky.set_time(datetime(2026, 12, 27, 7, 22, tzinfo=timezone.utc))
    cap.set_body("jupiter")
    cap.roi_combo.setCurrentText("640x480")
    cap.apply_roi()
    cap.keeper.setChecked(False)
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    assert pump(app, 20, lambda: not cap._ae_once and window._planet_watch._armed and window.view.overlays.marker is not None)
    cap.ae_cont.setChecked(True)
    info, engine = window.ctx.camera.info, window.ctx.engine
    to_sky = sky.sensor_to_sky_matrix(info)
    moon = np.linalg.solve(to_sky, sky.scene.points[0][:2])  # px from the planet
    f = engine.latest()
    middle = np.array([f.roi.x + f.roi.w / 2 - 100, f.roi.y + f.roi.h / 2 + 50])  # (so far out that its glow is gone too)
    exposure, gain = f.exposure_us, f.gain
    sky.manual_offset = sky.manual_offset + to_sky @ (sky.object_sensor_pos(info) + moon - middle)
    assert pump(app, 10, lambda: "Jupiter" in window.view.alert), window.view.alert
    pump(app, 4)
    assert "has left the picture" in window.view.alert or "is not seen any more" in window.view.alert
    assert window.view.overlays.marker is None
    f = engine.latest()
    assert (f.exposure_us, f.gain) == (exposure, gain)
    assert pump(app, 5, lambda: cap._ae.last.found)  # (it sees the moon, not in every picture, and leaves it alone)
    assert "the object is not seen any more" in cap.ae_status.text()


@pytest.mark.parametrize("body, barlow, size", [("mars", 1.0, "Full"), ("jupiter", 2.0, "320x240")],
                         ids=["small on the whole sensor", "larger than the picture"])
def test_a_planet_of_another_size_in_the_picture_has_not_left(app, window, body, barlow, size):
    """The stabiliser's quick look sees neither, and it was said that the planet had left."""
    cap, sky, engine = window.capture, window.ctx.sky, window.ctx.engine
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    window.setup.barlow.setValue(barlow)
    cap.set_body(body)
    cap.roi_combo.setCurrentText("640x480")
    cap.apply_roi()
    assert pump(app, 20, lambda: not cap._ae_once and window._planet_watch._armed)
    cap.roi_combo.setCurrentText(size)
    cap.apply_roi(on_object=True)
    assert pump(app, 20, lambda: engine.latest().roi == window.ctx.camera.roi and "object" not in engine.latest().meta)
    pump(app, 4)
    assert window.view.alert == ""


def test_the_legend_calls_a_star_no_planet(app, window):
    """"Detected planet centre" stood beside a star too."""
    shown = lambda: window.view.overlays.marker_text  # noqa: E731
    window.capture.set_body("jupiter")
    assert pump(app, 20, lambda: window.view.overlays.marker is not None) and shown() == "Detected planet centre"
    window.capture.set_body("")
    assert pump(app, 20, lambda: shown() == "Detected centre of the object")


def test_asked_for_a_new_version_before_there_is_any(app, window):
    """"You have the newest version" stood next to "no release published yet"."""
    from planetary_imager.update import Release, version_text

    window._update_answer(None, None, True)
    assert f"No version has been released yet. You have {version_text()}." in window.logbox.toPlainText()
    window._update_answer(Release("0.0.1", "https://example.org"), None, True)
    assert "You have the newest version" in window.logbox.toPlainText()


def test_without_a_camera_everything_asks_for_one(app, window):
    """They said "Start the preview first", even the Preview button."""
    said = lambda: window.logbox.toPlainText().splitlines()[-1]  # noqa: E731
    labels = {window.capture._advise_clicked: window.capture.adv_label, window.setup._measure_clicked: window.setup.measure_label}

    def ask(first: str) -> None:
        for press in (window.rec_btn.click, window.mosaic.start, window.mount_panel.calibrate):
            window.log("")
            press()
            assert first.lower() in said().lower(), (press, said())
        for press, label in labels.items():
            press()
            assert label.text() == first + "."
        assert window.flats._why_not() == first + "."
        assert not window.rec_btn.isChecked()

    window.preview_btn.click()
    assert not window.preview_btn.isChecked()
    ask("Start the preview first")
    window.cam_btn.click()
    ask("Connect a camera first")
    window.log("")
    window.preview_btn.click()
    assert "Connect a camera first" in said() and window.view.said == "Connect a camera first"
    assert not window.preview_btn.isChecked()
    window.moon.on.setChecked(True)
    window.capture.set_object_type("surface")
    window.moon.on_tick()
    assert window.moon.status.text() == "Connect a camera to see labels."


def test_the_question_when_closing(app, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from planetary_imager.gui import main_window

    monkeypatch.undo()  # (the real one, which conftest.py replaces)
    seen = []

    def press_enter(box):
        seen.append((box.text(), box.defaultButton().text(), box.escapeButton().text()))
        box.defaultButton().click()

    with monkeypatch.context() as m:
        m.setattr(QMessageBox, "exec", press_enter)
        assert main_window.ask_close(None, "A recording is still running.") is False
        assert main_window.ask_disconnect(None, "A recording is still running.") is False
    assert seen == [("A recording is still running.", "Go on recording", "Go on recording")] * 2


def test_nothing_to_ask_when_nothing_runs(app, window, mosaic, monkeypatch):
    from planetary_imager.gui import main_window

    assert window._still_recording() == ""
    window.sequence.frames.setValue(3)
    window.sequence.repeat.setValue(2)
    window.sequence.interval.setValue(1)
    window.sequence.start()
    assert pump(app, 10, lambda: window.ctx.sequencer.state == "waiting")
    assert "the next one is still to come" in window._still_recording()
    window.ctx.sequencer.stop()
    run = mosaic()
    assert window._still_recording() == "The Moon mosaic is still running."
    run.stop()
    monkeypatch.setattr(main_window, "ask_close", lambda *a: pytest.fail("asked without a reason"))


def _pick(combo, text):
    """As with the mouse: from the opened list."""
    combo.setCurrentIndex(combo.findText(text))
    combo.activated.emit(combo.currentIndex())


def test_an_image_size_is_used_at_once(app, window, monkeypatch):
    """A new size did nothing until "Apply" was pressed."""
    cp, cam, eng = window.capture, window.ctx.camera, window.ctx.engine
    cp.set_body("jupiter")
    cp.crop.setChecked(False)
    _pick(cp.roi_combo, "Full")
    full = cam.full_roi(1)
    assert (cam.roi.w, cam.roi.h) == (full.w, full.h)
    assert pump(app, 15, lambda: (f := eng.latest()) is not None and "object" in f.meta and f.data.shape[0] == full.h)
    # the planet is not in the middle: the small image is around it
    window.ctx.sky.manual_offset = np.array([30.0, 20.0])  # arcsec
    pump(app, 1.0)
    x, y = eng.latest().meta["object"]
    assert np.hypot(x - full.w / 2, y - full.h / 2) > 50
    _pick(cp.roi_combo, "320x240")
    assert (cam.roi.w, cam.roi.h) == (320, 240)
    assert abs(cam.roi.cx - x) < 20 and abs(cam.roi.cy - y) < 20
    # on the Moon and the Sun there is no such thing: the middle stays
    cp.set_object_type("surface")
    at = cam.move_roi(400, 300)
    _pick(cp.roi_combo, "480x480")
    assert (cam.roi.w, cam.roi.h) == (480, 480)
    assert abs(cam.roi.cx - at.cx) <= 8 and abs(cam.roi.cy - at.cy) <= 8
    _pick(cp.bin, "2")
    assert cam.roi.bin == 2 and cp.applied_roi == ("480x480", 2)
    cp.middle_b.click()
    assert abs(cam.roi.cx * 2 - full.w / 2) <= 16

    # refused by the camera, or picked while the recording starts: the lists show what is used
    def refuse(*a):
        raise RuntimeError("the camera says no")

    with monkeypatch.context() as m:
        m.setattr(eng, "set_roi", refuse)
        _pick(cp.roi_combo, "800x600")
    assert "ROI: the camera says no" in window.logbox.toPlainText()
    assert (cp.roi_combo.currentText(), cp.bin.currentText()) == ("480x480", "2")
    with monkeypatch.context() as m:
        m.setattr(cp, "locked", lambda: "not while recording")
        _pick(cp.bin, "1")
    assert (cp.roi_combo.currentText(), cp.bin.currentText()) == ("480x480", "2") and cam.roi.bin == 2


def test_the_image_size_shown_first_is_the_cameras(app, window):
    """Nothing chosen yet: the camera's own size is used, so the list has to show that one."""
    cp, cam = window.capture, window.ctx.camera
    assert window.ctx.settings.roi_size is None
    window.ctx.engine.set_roi(cam.full_roi(1))
    cp.on_connected()
    assert cp.roi_combo.currentText() == "Full"


def test_a_new_window_has_no_errors(app, tmp_path, monkeypatch):
    """An error in what a signal calls stops nothing: Qt only prints it (and the user is told of a fault)."""
    import sys

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda t, e, tb: errors.append(repr(e)))
    for body in ("jupiter", "moon", ""):
        w = MainWindow(Settings(out_dir=str(tmp_path / "out"), target_body=body))
        w.show()
        pump(app, 0.3)
        w.close()
    assert errors == []


def test_a_capture_is_as_long_as_the_rotation_allows(app, window):
    """It stopped after 3000 frames, about 30 s, although Jupiter allows two minutes."""
    seq, cp = window.sequence, window.capture
    cp.set_body("jupiter")
    limit = seq.rotation_limit()
    assert seq.seconds_auto.isChecked() and seq.frames.value() == 0
    assert limit - 5 <= seq.seconds.value() <= limit and "until its rotation" in seq.hint.text()
    assert "span" not in seq.hint.text()  # (no warning)
    assert seq.plan_text().startswith("stops by itself after ")
    window.ctx.settings.aperture_mm /= 2  # coarser detail: twice as long
    seq.on_tick()
    assert 1.9 * limit < seq.rotation_limit() < 300 and 0 <= seq.rotation_limit() - seq.seconds.value() < 5
    for body, seconds in (("neptune", 300), ("moon", 60), ("", 60)):
        cp.set_body(body)
        assert seq.seconds.value() == seconds, body
    # cut into files there is nothing to keep to: until Stop
    seq.split.setCurrentIndex(seq.split.findData("rotation"))
    assert seq.plan_text() == "runs until you press Stop"
    seq.split.setCurrentIndex(seq.split.findData("off"))
    assert seq.seconds.value() == 60
    # not while it records
    cp.set_body("jupiter")
    was = seq.seconds.value()
    seq.start()
    assert pump(app, 10, lambda: window.ctx.engine.recording)
    window.ctx.settings.aperture_mm *= 2
    seq.on_tick()
    assert seq.seconds.value() == was
    window.ctx.sequencer.stop()
    seq.on_tick()
    assert seq.seconds.value() < was
    # a length typed by hand stays
    seq.seconds.setValue(42)
    assert not seq.seconds_auto.isChecked()
    cp.set_body("moon")
    seq.on_tick()
    assert seq.seconds.value() == 42


def test_focus_is_green_only_after_moving_through_it(app, window, monkeypatch):
    """It showed a green 100 % before the focuser was touched, and after a change of the exposure (a shorter one alone
    raises the sharpness)."""
    from planetary_imager.gui.tabs import focus

    now = [1.0]
    monkeypatch.setattr(focus, "sharpness", lambda lum, metric: now[0])
    tab = window.focus
    window.tabs.setCurrentWidget(window._scroll[tab])
    assert pump(app, 20, lambda: not window.capture._ae_once)  # (it changes the exposure of the first picture)

    def turn(value, until):
        now[0] = value
        return pump(app, 15, until)

    assert turn(1.0, lambda: "Move through focus first" in tab.big.text()) and "#3c3" not in tab.big.text()
    pump(app, 2.5)
    assert "Move through focus first" in tab.big.text()
    turn(5.0, lambda: tab.fa.best == 5.0)
    pump(app, 0.5)
    assert "Move through focus first" in tab.big.text()  # the best so far, but is it the focus?
    assert turn(1.0, lambda: "#c33" in tab.big.text()) and tab.note.text() == ""
    assert turn(4.4, lambda: "#3c3" in tab.big.text()) and "88 %" in tab.big.text()  # (it was yellow under 95 %)
    exp, best = window.capture.exp, tab.fa.best
    exp.setValue(exp.value() * 1.05)  # a small step of the auto exposure
    pump(app, 1.0)
    assert tab.fa.best == best
    exp.setValue(exp.value() / 2)
    assert pump(app, 10, lambda: "Move through focus first" in tab.big.text())
    assert "The exposure, the gain or the ROI changed" in tab.note.text()


def test_the_focus_graphs_time(app, window, monkeypatch):
    """It was shown in "ks", and a flat line was drawn for the time another tab was open."""
    from planetary_imager.gui.tabs import focus

    monkeypatch.setattr(focus, "GAP_S", 1.0)
    tab = window.focus
    tab._t0 -= 5000.0  # (the program has run for a while)
    window.tabs.setCurrentWidget(window._scroll[tab])
    assert pump(app, 20, lambda: len(tab.fa.samples) > 5)
    assert tab.fa.samples[0].t < 0.1  # the graph starts at the first measurement
    assert "ks" not in tab.plot.getAxis("bottom").labelString()
    window.tabs.setCurrentWidget(window._scroll[window.capture])
    pump(app, 1.5)
    n = len(tab.fa.samples)
    window.tabs.setCurrentWidget(window._scroll[tab])
    assert pump(app, 20, lambda: len(tab.fa.samples) > n + 5)
    pump(app, 0.5)
    joined = tab.smooth.curve.opts["connect"]
    assert not joined[n - 1] and joined[:n - 1].all() and joined[n:-1].all()


def test_the_output_folder_is_looked_at_before_it_is_needed(app, tmp_path):
    """Only Record said that nothing could be saved, with the planet in view."""
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    (tmp_path / "file").write_text("not a folder")
    w = MainWindow(Settings(out_dir=str(tmp_path / "file" / "sub")))
    said = lambda: w.logbox.toPlainText()  # noqa: E731
    try:
        assert pump(app, 10, lambda: "is a file, not a folder. Choose another one on the Capture tab" in said())
        w.capture.out_dir.setText(str(tmp_path / "new" / "folder"))
        w.capture.out_dir.editingFinished.emit()
        pump(app, 0.5)
        assert said().count("Choose another one") == 1 and not (tmp_path / "new").exists()  # fine, and not made yet
    finally:
        w.close()


def test_recording_to_a_bad_folder_is_reported_and_ends(app, window, tmp_path):
    (tmp_path / "file").write_text("not a folder")
    window.capture.out_dir.setText(str(tmp_path / "file" / "sub"))
    window.sequence.frames.setValue(10)
    window.sequence.repeat.setValue(0)  # until stopped: it must not go on failing for ever
    window.sequence.start()
    assert pump(app, 15, lambda: window._failed_box is not None and not window.ctx.sequencer.active)
    assert window._failed_box.isVisible() and "Nothing was recorded" in window._failed_box.text()
    assert "The recording failed" in window.logbox.toPlainText()
    assert len(window.ctx.sequencer.results) == 1
    window._failed_box.close()


def test_mouse_wheel_scrolls_the_tab_instead_of_changing_a_value(app, window):
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QSlider

    def wheel(box, step):  # (through the window, as a real mouse's: an event sent to the box alone goes no further)
        QTest.wheelEvent(window.windowHandle(), QPointF(box.mapTo(window, box.rect().center())), QPoint(0, step))

    cap = window.capture
    assert pump(app, 15, lambda: not cap._ae_once)  # (auto exposure, once after connecting, changes the gain itself)
    window.resize(1700, 500)
    window.logbox.setFocus()
    pump(app, 0.2)
    area = window._scroll[cap]
    bar = area.verticalScrollBar()
    assert bar.maximum() > 0
    tried = 0
    for box in cap.findChildren(QAbstractSpinBox) + cap.findChildren(QComboBox) + cap.findChildren(QSlider):
        if not box.isVisible() or not box.isEnabled():
            continue
        area.ensureWidgetVisible(box)
        app.processEvents()
        value = next(getattr(box, k) for k in ("currentIndex", "value", "text") if hasattr(box, k))
        before, at = value(), bar.value()
        wheel(box, -120 if at < bar.maximum() else 120)
        assert value() == before, box.accessibleDescription()
        assert bar.value() != at, box.accessibleDescription()
        tried += 1
    assert tried > 10
    area.ensureWidgetVisible(cap.exp)
    window.activateWindow()
    cap.exp.setFocus()
    app.processEvents()
    if cap.exp.hasFocus():  # (after a click into it, the wheel does change it)
        before = cap.exp.value()
        wheel(cap.exp, 120)
        assert cap.exp.value() != before


def test_go_to_takes_the_name_as_typed(app, window):
    moon = window.moon
    moon.find.setText("Plato")  # no Enter
    moon.goto_target()
    assert moon.target is not None and moon.target.name == "Plato"
    assert "needs a connected mount" in window.logbox.toPlainText()
    moon.find.setText("Nowhere at all")
    moon.goto_target()
    assert moon.target is None and "no feature called “Nowhere at all”" in window.logbox.toPlainText()
    moon.find.setText("Kopernikus")  # (as in German and Danish)
    moon.goto_target()
    said = window.logbox.toPlainText().splitlines()[-1]
    assert "no feature called “Kopernikus”. If you mean Copernicus, press Go to again" in said
    assert moon.find.text() == "Copernicus" and "did you mean this one? Copernicus: crater, 96 km" in moon.find_info.text()
    moon.goto_target()
    assert "needs a connected mount" in window.logbox.toPlainText().splitlines()[-1]
    moon._find("Apollo 11")
    assert moon.find_info.text().startswith("Apollo 11: landing site, at 0.7°N 23.5°E")


@pytest.fixture
def with_mount(app, window):
    window.mount_combo.setCurrentText("Simulator")
    window.mount_btn.setChecked(True)
    assert window.ctx.mount is not None
    window.ctx.sky.optics.goto_deg_s = 1.0
    window.ctx.settings.slew_percent = 100
    return window.ctx.mount


@pytest.mark.parametrize("rate, name, aligned, north", [
    (0.25, "Plato", True, True), (0.5, "Tycho", True, True), (1.0, "Grimaldi", True, True), (1.0, "Grimaldi", False, True),
    (0.5, "Tycho", True, False), (0.5, "Plato", True, False)])
def test_go_to_does_not_depend_on_the_pulses(app, window, with_mount, monkeypatch, rate, name, aligned, north):
    """OnStep and Meade do not tell their guide rate. At 1x sidereal Go to went half as far as it should, at 0.25x twice.
    And on a mount whose north pulses go south on this side of the pier, it went the wrong way (north False)."""
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from planetary_imager.control.guiding import Calibration
    from planetary_imager.hardware.mount import SIDEREAL_ARCSEC_PER_S
    from planetary_imager.lunar.frame import MoonFrame

    m, moon, sky, cam = with_mount, window.moon, window.ctx.sky, window.ctx.camera
    window.capture.set_body("moon")
    sky.set_time(datetime(2026, 12, 23, 22, tzinfo=timezone.utc))
    m.reset_to(*sky.target_radec())
    m.goto_error_arcsec = 0.0
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0

    def frame():  # what a perfect plate solve says
        return MoonFrame(sky.moon_view(), sky.sensor_to_sky_matrix(cam.info), tuple(sky.object_sensor_pos(cam.info)))

    dec = sky.target_radec()[1]
    assert dec > 20  # (else the RA axis would not be tested)
    if not aligned:  # it says something else: then the Moon's calculated place counts (the simulated sky's is 6° off)
        monkeypatch.setattr(window.mount_panel, "radec", lambda: (1.0, 89.9))
    else:
        assert pump(app, 5, lambda: abs((window.mount_panel.radec() or (0, 0))[1] - dec) < 0.01)
    # a calibration made with pulses at `rate`: a telescope that moves east shows the object further west
    east_north = np.diag([np.cos(np.radians(dec)), 1.0]) * rate * SIDEREAL_ARCSEC_PER_S / 1000  # sky arcsec per ms
    window.ctx.calibration = Calibration(-np.linalg.inv(sky.sensor_to_sky_matrix(cam.info)) @ east_north)
    assert m.guide_rate == 0.5  # what the program believes
    if not north:
        _north_pulses_go_south(window, m)
    monkeypatch.setattr(moon, "tracker", SimpleNamespace(frame=frame(), t_solved=1.0))
    moon.find.setText(name)

    def off_centre():  # arcsec
        x, y, front = frame().px_of_selen(moon.target.lat, moon.target.lon)
        assert front
        r = cam.roi
        return np.hypot(float(x) - r.x - r.w / 2, float(y) - r.y - r.h / 2) * frame().arcsec_per_px

    moon._find(name)
    before = off_centre()
    moon.goto_target()
    end = time.time() + 20
    while moon.tracker.t_solved and time.time() < end:  # (set to 0 when it has arrived; the window waits meanwhile)
        time.sleep(0.05)
    after = off_centre()
    monkeypatch.undo()  # (the real tracker again, before the window goes on)
    assert before > 400 and after < (0.01 if aligned else 0.06) * before


def test_after_a_goto_the_new_field_is_being_solved(app, window):
    """The live view said "solved 1798311376 s ago" until the next solve."""
    from types import SimpleNamespace

    solved = window.moon._solved
    assert solved(SimpleNamespace(t_solved=0.0)) == "solving the new field"
    assert solved(SimpleNamespace(t_solved=time.time() - 12.0)) == "solved 12 s ago"


def test_a_calibration_says_what_to_do_next(app, window, with_mount):
    """Its messages were technical ("E: 52.5px in 1500ms"), and nothing said that it had worked."""
    p, said = window.mount_panel, lambda: window.logbox.toPlainText()
    assert pump(app, 30, lambda: not window.capture._ae_once and "object" in window.ctx.engine.latest().meta)
    p.cal_b.click()
    assert "Calibrating: the mount moves the planet a little" in said()
    assert pump(app, 60, lambda: "Calibrated. Now press Lock to hold the planet in place" in said()), said()
    assert "East–west is measured: the mount moves the picture by" in said() and "North–south is measured" in said()
    assert "px in" not in said() and "orthogonality" not in said()


def test_a_go_to_centres_its_feature_and_no_clicked_spot(app, window, goto):
    """Nothing had been clicked."""
    window.moon.goto_target()
    assert pump(app, 40, lambda: "Plato centred" in goto.log()), goto.log()[-400:]
    assert "Centring Plato" in goto.log() and "licked spot" not in goto.log()


def _north_pulses_go_south(window, m):
    """What some ASCOM and INDI mounts do on one side of the pier. The calibration shows it as it is."""
    from dataclasses import replace

    pulse, turned = m.pulse_guide, {"N": "S", "S": "N"}
    m.pulse_guide = lambda d, ms: pulse(turned.get(d, d), ms)
    m.dec_follows_sky = window.ctx.sky_angle.dec_follows = None
    cal = window.ctx.calibration
    if cal is not None:
        window.ctx.calibration = replace(cal, J=cal.J * (1, -1))


@pytest.mark.parametrize("restored", [False, True])
def test_the_picture_is_not_mirrored_when_north_pulses_go_south(app, window, with_mount, restored):
    """The Moon labels, the mosaic and the Object view take their first guess from the calibration."""
    from dataclasses import replace

    from planetary_imager.control.guiding import Calibration

    cam, sky = window.ctx.camera, window.ctx.sky
    true = sky.sensor_to_sky_matrix(cam.info)
    window.ctx.calibration = Calibration(-np.linalg.inv(true) * 0.007)
    _north_pulses_go_south(window, with_mount)
    window.ctx.calibration = replace(window.ctx.calibration, north=False)
    window.mount_panel._store_cal(window.ctx.calibration)
    window.save_settings()
    if restored:  # (the same from the settings, the next time the mount is connected)
        window.mount_panel.restore_calibration()
    got = window.moon._orientation()
    assert np.allclose(got / np.hypot(*got), true / np.hypot(*true), atol=0.01)
    orient, _ = window.mosaic._orientation_guess()
    north = np.linalg.inv(true)[:, 1]
    assert np.allclose(orient.north, north / np.hypot(*north), atol=0.01)


def _lines(path):
    return dict(line.split("=", 1) for line in path.with_suffix(".txt").read_text(encoding="utf-8").splitlines())


def test_a_recording_tells_scale_and_north(app, window, with_mount, tmp_path):
    """What a program that derotates needs, from the calibration of an alt-az mount, against the simulator's own truth."""
    from planetary_imager.control.field import is_mirrored, north_angle_of, wrap180
    from planetary_imager.control.guiding import Calibration

    cam, sky, s = window.ctx.camera, window.ctx.sky, window.ctx.settings
    window.capture.set_body("jupiter")
    p = window.mount_panel
    p.mount_type.setCurrentIndex(p.mount_type.findData("altaz"))
    assert pump(app, 5, lambda: sky.mount_type == "altaz" and window.ctx.sky_angle.mount_type == "altaz")
    window.sequence.frames.setValue(20)

    def record():
        before = set((tmp_path / "out").rglob("*.txt"))
        window.sequence.start()
        assert pump(app, 20, lambda: set((tmp_path / "out").rglob("*.txt")) - before and not window.ctx.sequencer.active)
        return _lines((set((tmp_path / "out").rglob("*.txt")) - before).pop())

    txt = record()
    assert txt["Object"] == "jupiter" and txt["MountType"] == "altaz" and txt["NorthFrom"] == "assumed"
    assert float(txt["ImageScale_arcsec_px"]) == pytest.approx(cam.pixel_scale(s.effective_focal_mm), rel=1e-3)
    true = sky.sensor_to_sky_matrix(cam.info)
    window.ctx.calibration = Calibration(-np.linalg.inv(true) * 0.007, window.ctx.sky_angle.read())
    txt = record()
    assert txt["NorthFrom"] == "calibration" and txt["Mirrored"] == str(is_mirrored(true))
    for name in ("NorthAtStart_deg", "NorthAtEnd_deg"):
        assert abs(wrap180(float(txt[name]) - north_angle_of(true))) < 0.5


def test_the_seeing_of_a_file(window):
    """A reading is the mean of the 5 s before it: one from just after the start is about the time before."""
    window.sequence._seeing_hist = [(1000.0 + 2 * i, v) for i, v in enumerate((9.0, 9.0, 1.4, 1.1, 1.2, 8.0, 8.0))]
    assert window.sequence.seeing_during(1001.0, 1006.0) == [1.4, 1.1, 1.2]
    txt = window.setup_lines(1001.0, 1006.0)
    assert txt["Seeing_arcsec"] == "1.20" and txt["SeeingBest_arcsec"] == "1.10"
    assert "Seeing_arcsec" not in window.setup_lines(2000.0, 2010.0)  # (the Moon, or clouds)
    # a flip makes the image jump: the readings with it in them are not used
    window.sequence._seeing_hist = [(1000.0 + 2 * i, 1.0 if i < 10 or i > 12 else 9.0) for i in range(20)]
    assert 9.0 in window.sequence.seeing_during(1000.0, 1040.0) and set(window.sequence.seeing_during(1000.0, 1040.0, 1020.5)) == {1.0}


def _status(**kw):
    from planetary_imager.capture.recording import RecordSpec

    spec = RecordSpec(**{"max_frames": None, "max_seconds": None, **kw.pop("spec", {})})
    return {"frames": 0, "elapsed": 0.0, "before": 0.0, "bytes": 0, "segments": [], "in_file": 0.0, "ending": False,
            "spec": spec, **kw}


def test_what_the_bar_says_of_a_recording():
    from planetary_imager.gui.record_bar import clock, recording_state

    assert [clock(s) for s in (0, 7.4, 110, 3723)] == ["0:00", "0:07", "1:50", "1:02:03"]
    b = recording_state(_status(frames=4400, elapsed=44.0, before=10.0, bytes=250e6, spec={"max_seconds": 120}), 100.0)
    assert b.text == "● Recording  37 %   0:44 of 2:00   1:16 left" and b.done == pytest.approx(44 / 120)
    assert b.before == pytest.approx(10 / 120) and b.right == "the first 10 s from the buffer · 4400 frames · 250.0 MB"
    # a limit in frames, and the one that comes first of two
    b = recording_state(_status(frames=500, elapsed=5.0, spec={"max_frames": 2000}), 100.0, "capture 2 of 10")
    assert b.text == "● Recording capture 2 of 10  25 %   0:05 of 0:20   0:15 left" and b.before == 0
    b = recording_state(_status(frames=500, elapsed=5.0, spec={"max_frames": 2000, "max_seconds": 10}), 100.0)
    assert b.done == 0.5 and "0:05 left" in b.text
    # no end: no percent, except of the file when the capture is cut
    b = recording_state(_status(frames=500, elapsed=65.0), 100.0)
    assert b.done is None and b.text == "● Recording  1:05   until you press ■ Stop"
    b = recording_state(_status(elapsed=150.0, in_file=30.0, segments=[1], spec={"segment_s": 120.0}), 100.0)
    assert b.done == 0.25 and "file 2: 25 %, 1:30 left" in b.text
    assert "writing the last frames" in recording_state(_status(elapsed=9.0, ending=True), 100.0).text
    assert recording_state(_status(frames=500, elapsed=5.0), 100.0, snr=145.8).right.startswith("stack S/N 146 · 500 frames")
    assert recording_state(_status(frames=500, elapsed=5.0), 100.0, snr=4.26).right.startswith("stack S/N 4.3 · ")
    assert recording_state(_status(frames=500, elapsed=5.0), 100.0, snr=0.0).right.startswith("stack S/N 0 · ")


def test_what_the_bar_says_of_the_buffer(monkeypatch):
    from types import SimpleNamespace

    from planetary_imager.capture import engine
    from planetary_imager.gui.record_bar import buffer_state

    monkeypatch.setattr(engine, "LOOKBACK_MAX_BYTES", 500)

    def state(have, size=100, want=10.0, running=True):
        return buffer_state(SimpleNamespace(running=running, frame_interval_s=0.01, lookback_status=lambda: (have, size)), want)

    assert "Buffer off" in state(0.0, want=0.0).text and "preview" in state(0.0, running=False).text
    s = state(4.2)
    assert s.text == "Buffer filling: 4.2 of 10 s" and s.done == pytest.approx(0.42)
    s = state(9.99)
    assert s.text.startswith("Buffer ready: the last 10 s are kept, and saved") and s.done == 1.0
    s = state(6.3, size=490)
    assert "the last 6.3 s are kept (of 10 s: its memory is full)" in s.text and s.done == pytest.approx(0.63)


def test_the_bar_under_the_image_from_buffer_to_saved(app, window):
    seq, eng, bar = window.sequence, window.ctx.engine, window.record_bar
    assert pump(app, 5, lambda: bar.isVisible()) and "Buffer off" in bar.state.text
    assert pump(app, 20, lambda: not window.capture._ae_once)  # (Auto, once after connecting, empties the buffer)
    seq.lookback.setValue(2)
    assert pump(app, 10, lambda: bar.state.kind == "buffer" and bar.state.done == 1.0)
    seq.frames.setValue(0)
    seq.seconds.setValue(6)
    seq.on_tick()
    assert "Buffer ready" in seq.buffer.text()
    assert "The first 2 s are in the buffer already: it ends 4 s after you press it." in seq.plan.text()
    window.rec_btn.click()
    assert "The first 2 s come from the buffer" in window.logbox.toPlainText()
    assert pump(app, 10, lambda: bar.state.kind == "recording" and 0.5 < bar.state.done < 0.95)
    assert bar.state.before == pytest.approx(2 / 6, abs=0.06) and " left" in bar.state.text
    bar.grab()  # (it is drawn without an error)
    seq.on_tick()
    began = seq.buffer.text().split("This recording began ")[1].split(" s before you pressed Record")
    assert len(began) == 2 and 1.5 < float(began[0]) <= 2.1, seq.buffer.text()  # (a busy computer: a few frames fewer)
    assert pump(app, 20, lambda: bar.state.kind == "saved")
    assert "✓ Saved  0:06" in bar.state.text and bar.state.right.endswith(".ser")
    assert pump(app, 5, lambda: "s from the buffer" in window.logbox.toPlainText())
    bar._saved = None
    assert pump(app, 10, lambda: "Buffer ready" in bar.state.text)
    window.cam_btn.setChecked(False)
    assert pump(app, 5, lambda: not bar.isVisible())


def test_the_bar_counts_down_to_the_next_capture(app, window):
    seq, bar = window.sequence, window.record_bar
    seq.frames.setValue(5)
    seq.seconds.setValue(0)
    seq.repeat.setValue(3)
    seq.interval.setValue(0.1)  # 6 s
    window.rec_btn.click()
    assert pump(app, 10, lambda: bar.state is not None and bar.state.kind == "waiting")
    assert "The next capture starts in 0:0" in bar.state.text and bar.state.right == "1 of 3 done" and bar.state.done < 0.9
    assert not window.ctx.sequencer.told_to_stop
    window.rec_btn.click()
    assert pump(app, 10, lambda: bar.state.kind != "waiting")


def test_the_bar_shows_the_tiles_of_a_mosaic(app, window):
    from types import SimpleNamespace

    window.mosaic._t_start = time.monotonic() - 60
    run = SimpleNamespace(active=True, n_done=5, todo=[None] * 20)
    window.ctx.mosaic = run
    try:
        s = window.record_bar.now()
        assert s.text == "● Moon mosaic  25 %   5 of 20 tiles done" and s.done == 0.25 and s.right == "≈ 3 min left"
        run.todo = []
        assert "getting ready" in window.record_bar.now().text
    finally:
        window.ctx.mosaic = None


@pytest.fixture
def seeing(app, window, monkeypatch):
    """The window with the trigger on (1.5″ for 1 s, so 6 s from the buffer), no look back of its own, and the seeing in the
    test's hands."""
    from planetary_imager.imaging.seeing import SeeingReading

    now = {"seeing": 2.0}
    monkeypatch.setattr(window.ctx.engine, "seeing_now", lambda scale, aperture: None if now["seeing"] is None else
                        SeeingReading(now["seeing"], 0.05, 0.3, 10.0, 500))
    seq = window.sequence
    window.capture.set_body("jupiter")
    seq.lookback.setValue(0)
    seq.frames.setValue(0)
    seq.seconds.setValue(4)
    seq.limit.setValue(1.5)
    seq.hold.setValue(1)
    seq.trigger.setChecked(True)
    assert pump(app, 10, lambda: window.ctx.engine.lookback_status()[0] > 1.8)
    return now


def test_record_waits_for_good_seeing(app, window, seeing, tmp_path):
    seq, bar, box = window.sequence, window.record_bar, window.logbox
    seq.on_tick()
    assert ("● Record waits for good seeing (1.5″ or better for 1 s), then stops by itself after 4 s. The file begins with "
            "the 2 s before that, from the buffer.") in seq.plan.text()
    window.rec_btn.click()
    assert window.rec_btn.text() == "■ Stop"
    assert pump(app, 5, lambda: bar.state.text == "Waiting for good seeing: 2.0″ now, needs 1.5″"), bar.state
    assert bar.state.kind == "seeing" and bar.state.right.endswith(" s are in the buffer")
    assert "Waiting for good seeing (1.5″ or better for 1 s). The recording then stops by itself" in box.toPlainText()
    seeing["seeing"] = None
    assert pump(app, 5, lambda: "needs 1.5″): no reading now" in bar.state.text)
    assert not pump(app, 1, lambda: window.ctx.engine.recording, patience=0)
    assert "waiting for good seeing" in seq.status.text()
    assert pump(app, 8, lambda: "Buffer ready: the last 6 s are kept, and saved too when the seeing gets good" in seq.buffer.text())
    assert pump(app, 2, lambda: bar.state.right == "the last 6 s are in the buffer")
    seeing["seeing"] = 1.2
    assert pump(app, 5, lambda: bar.state.kind == "good" and bar.state.text.startswith("Good seeing: 1.2″ for "))
    assert pump(app, 5, lambda: bar.state.kind == "recording" and "Good seeing (1.2″): recording" in box.toPlainText())
    assert pump(app, 5, lambda: "s before the seeing trigger started it" in seq.buffer.text()), seq.buffer.text()
    assert pump(app, 15, lambda: "s from the buffer" in box.toPlainText())
    txt = next((tmp_path / "out").rglob("*.txt")).read_text(encoding="utf-8")
    assert "SeeingAtStart_arcsec=1.20" in txt and "LookBack_s=" in txt


def test_what_is_changed_while_it_waits_counts(app, window, seeing, tmp_path):
    seq = window.sequence
    window.rec_btn.click()
    assert pump(app, 5, lambda: window.ctx.sequencer.state == "seeing")
    window.capture.set_body("moon")  # no reading there: it goes on waiting, and does not record the Moon by itself
    assert not pump(app, 1.5, lambda: window.ctx.engine.recording, patience=0)
    window.capture.set_body("saturn")
    seq.seconds.setValue(1)
    seq.limit.setValue(2.1)  # the seeing of tonight is good enough after all
    assert pump(app, 10, lambda: "Saved" in window.logbox.toPlainText())
    path = next((tmp_path / "out").rglob("*.ser"))
    assert "saturn" in path.name.lower(), path.name
    assert "SeeingTrigger_arcsec=2.1" in path.with_suffix(".txt").read_text(encoding="utf-8")


def test_the_trigger_turned_off_while_it_waits_starts_at_once(app, window, seeing):
    window.sequence.seconds.setValue(1)
    window.rec_btn.click()
    assert pump(app, 5, lambda: window.ctx.sequencer.state == "seeing")
    window.sequence.trigger.setChecked(False)
    assert pump(app, 10, lambda: "Saved" in window.logbox.toPlainText())


def test_stop_while_it_waits(app, window, seeing, monkeypatch, tmp_path):
    beeps = []
    monkeypatch.setattr(window, "end_sound", lambda: beeps.append(1))
    window.rec_btn.click()
    assert pump(app, 5, lambda: window.ctx.sequencer.state == "seeing")
    assert window._still_recording() == "A capture is waiting for good seeing: it has not started yet."
    window.rec_btn.click()
    assert pump(app, 5, lambda: "No longer waiting for good seeing" in window.logbox.toPlainText())
    assert pump(app, 5, lambda: window.rec_btn.text() == "● Record")
    assert not beeps and not list((tmp_path / "out").rglob("*.ser*")) and window._still_recording() == ""


def test_no_waiting_where_there_is_no_seeing_reading(app, window, seeing):
    seq = window.sequence
    seq.seconds.setValue(1)
    window.capture.set_body("moon")
    seq.on_tick()
    assert "The Moon and the Sun (Surface) give no seeing reading: ● Record starts at once." in seq.trigger_note.text()
    assert "waits for good seeing" not in seq.plan.text()
    window.rec_btn.click()
    assert "The Moon and the Sun (Surface) give no seeing reading, so it does not wait." in window.logbox.toPlainText()
    assert pump(app, 10, lambda: "Saved" in window.logbox.toPlainText())


def test_the_trigger_helps_to_choose_its_limit(app, window, seeing):
    seq = window.sequence
    seeing["seeing"] = None
    now = time.time()
    seq._seeing_hist = [(now - 2 * (100 - i), 1.4 if i < 25 else 2.0) for i in range(100)]
    seq.show_trigger()
    assert "In the last 3 min it was this good 25 % of the time." in seq.trigger_note.text()
    seq.limit.setValue(1.0)
    seq.show_trigger()
    assert "In the last 3 min it was never this good: the best was 1.4″." in seq.trigger_note.text()
    assert seq.limit_line.isVisible() and seq.limit_line.value() == 1.0 and "limit" in seq.key.text()
    seq.trigger.setChecked(False)
    seq.show_trigger()
    assert not seq.limit_line.isVisible() and not seq.limit.isEnabled() and "limit" not in seq.key.text()


def test_the_trigger_takes_what_it_needs_from_the_buffer(app, window):
    """The good seconds it waited for and the 5 s a reading is late, whatever the look back for one's own Record is."""
    seq, eng = window.sequence, window.ctx.engine
    window.capture.set_body("jupiter")
    seq.frames.setValue(0)
    seq.seconds.setValue(120)
    seq.lookback.setValue(10)
    assert eng.lookback_s == 10
    seq.hold.setValue(3)
    seq.trigger.setChecked(True)
    seq.on_tick()
    assert eng.lookback_s == 8 and seq.lookback.value() == 10
    assert not seq.lookback.isEnabled() and "The seeing trigger is on and sets this itself" in seq.lookback_why.text()
    assert "The file begins 8 s before the start: 3 s of good seeing + 5 s because the reading is late." in seq.trigger_note.text()
    assert "The file begins with the 8 s before that, from the buffer." in seq.plan.text()
    assert pump(app, 12, lambda: window.record_bar.state.text == "Buffer ready: the last 8 s are kept, and saved too when the "
                                                                 "seeing trigger starts a recording"), window.record_bar.state
    seq.seconds.setValue(10)
    seq.on_tick()
    assert ("The file begins 5 s before the start: at most half of a capture comes from the buffer. With 16 s or longer it "
            "would be 8 s.") in seq.trigger_note.text()
    seq.lookback.setValue(0)  # off: for one's own Record only
    seq.hold.setValue(4)
    assert eng.lookback_s == 9
    window.capture.set_body("moon")  # no trigger there
    seq.on_tick()
    assert eng.lookback_s == 0 and seq.lookback.isEnabled() and "always kept in memory" in seq.lookback_why.text()
    window.capture.set_body("jupiter")
    seq.trigger.setChecked(False)
    seq.lookback.setValue(7)
    assert eng.lookback_s == 7
    window.save_settings()
    assert window.ctx.settings.lookback_s == 7


def test_the_trigger_is_remembered(app, window):
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    assert not window.sequence.trigger.isChecked()  # (never on by itself)
    window.sequence.trigger.setChecked(True)
    window.sequence.limit.setValue(1.2)
    window.sequence.hold.setValue(5)
    window.save_settings()
    w = MainWindow(Settings.load())
    try:
        s = w.sequence
        assert s.trigger.isChecked() and s.limit.value() == 1.2 and s.hold.value() == 5
    finally:
        w.close()


def test_the_simulated_air_calms_down_and_it_records(app, window):
    """The whole way: the planet's motion in the pictures, the reading, the trigger, the file."""
    seq, optics = window.sequence, window.ctx.sky.optics
    window.capture.set_body("jupiter")
    optics.seeing_fwhm = 4.0
    seq.frames.setValue(0)
    seq.seconds.setValue(30)
    seq.trigger.setChecked(True)
    seq.limit.setValue(1.8)
    seq.hold.setValue(1)
    window.rec_btn.click()
    assert pump(app, 20, lambda: window.record_bar.state.text.startswith("Waiting for good seeing: ")), window.record_bar.state
    eng = window.ctx.engine
    assert pump(app, 10, lambda: eng.lookback_status()[0] > 5.7) and not eng.recording
    calm = time.time()
    optics.seeing_fwhm = 0.6
    assert pump(app, 20, lambda: eng.recording and eng.record_status().get("start")), window.record_bar.state
    st = eng.record_status()
    assert 5.5 < st["before"] < 6.2
    assert -3.5 < st["start"] - calm < 1.0  # the file begins about when the air calmed down
    window.rec_btn.click()
    assert pump(app, 15, lambda: "Saved" in window.logbox.toPlainText())


def test_the_seeing_graph_keeps_its_axis_still(app, window):
    """The numbers on the axis slid along while the curve stood still, and both jumped back at each new reading."""
    seq = window.sequence
    window.slow.stop()  # (the graph is drawn by the test)
    box = seq.seeing_plot.getPlotItem().getViewBox()
    seq._seeing_hist = [(1000.0 + 2 * i, 0.5 + 0.01 * i) for i in range(40)]  # 80 s
    axes, ends = [], []
    for k in range(8):  # every half second; a new reading in the middle
        now = 1079.0 + 0.5 * k
        if k == 4:
            seq._seeing_hist.append((now, 0.9))
        seq._draw_seeing(now, 0.9)
        axes.append(box.viewRange())
        xs, ys = seq.seeing_curve.getData()
        ends.append((xs[0] * 60, xs[-1]))
        assert ys[0] == 0.5
    assert all(np.allclose(a, axes[0]) for a in axes) and axes[0][0][1] == pytest.approx(2.0)
    assert np.allclose(np.diff([a for a, _ in ends]), 0.5) and all(b == 0 for _, b in ends)  # steadily, and up to now
    # poor seeing, a longer history and a stretch without readings
    seq._seeing_hist = [(1000.0, 2.5), (1002.0, 2.6), (1200.0, 1.0)]
    seq._draw_seeing(1202.0, None)
    xs, ys = seq.seeing_curve.getData()
    assert np.isnan(ys).tolist() == [False, False, True, False]
    (_, right), (low, high) = box.viewRange()
    assert (right, low, high) == (pytest.approx(5.0), pytest.approx(0.0), pytest.approx(3.0))


def test_the_seeing_graph_shows_the_buffer_and_the_recordings(app, window):
    seq, eng = window.sequence, window.ctx.engine
    seq.lookback.setValue(3)
    assert pump(app, 10, lambda: eng.lookback_status()[0] > 2.8)
    seq.on_tick()

    def band(what):
        o = seq._bands[what].opts
        return [(a * 60, b * 60) for a, b in zip(o["x0"], o["x1"])]

    assert band("recorded") == [] and len(band("buffer")) == 1
    assert band("buffer")[0] == (0.0, pytest.approx(3.0, abs=0.3))
    seq.frames.setValue(0)
    seq.seconds.setValue(5)
    window.rec_btn.click()
    assert pump(app, 10, lambda: eng.record_status().get("elapsed", 0) > 3.5)
    seq.on_tick()
    a, b = band("recorded")[0]
    assert a == 0 and b > 3.4 and band("buffer") == []  # from before Record; the buffer has gone into the file
    assert pump(app, 20, lambda: not window.ctx.sequencer.active)
    assert pump(app, 10, lambda: len(band("buffer")) == 1 and band("recorded")[0][0] > 0.4)


def _stop_button(window):
    from PySide6.QtWidgets import QPushButton

    return next(b for b in window.mount_panel.findChildren(QPushButton) if b.accessibleName() == "Stop mount")


def test_stop_button_stops_a_goto(app, window, with_mount):
    m = with_mount
    dec = m.true_radec()[1]
    m.goto_offset(0, 4 * 3600)
    pump(app, 0.5)
    assert m.is_slewing()
    _stop_button(window).click()
    assert not m.is_slewing()
    at = m.true_radec()[1]
    pump(app, 0.5)
    assert m.true_radec()[1] == pytest.approx(at, abs=1e-4) and at < dec + 2


@pytest.mark.parametrize("button", ["Mosaic tab", "toolbar"])
def test_mosaic_stop_leaves_the_mount_where_it_is(app, window, with_mount, button):
    """Also in the middle of a GoTo, as the Mount tab's button does."""
    from planetary_imager.control.mosaic import MosaicRunner, MosaicSettings

    m, ctx = with_mount, window.ctx
    run = ctx.mosaic = MosaicRunner(ctx.engine, m, 1.0, MosaicSettings(), log_cb=lambda x: None)

    def one_long_goto(tap):
        run._goto(0, 4 * 3600)

    run._usable_start_exposure = one_long_goto
    run._save = lambda t: None
    dec = m.true_radec()[1]
    run.start()
    assert pump(app, 10, m.is_slewing)
    pump(app, 0.3)
    b = window.mosaic.stop_b if button == "Mosaic tab" else window.rec_btn
    window.mosaic._show_buttons(run)  # (as its Start does)
    b.click()
    assert not m.is_slewing()
    at = m.true_radec()[1]
    assert pump(app, 10, lambda: not run.active) and run.state == "stopped"
    pump(app, 0.3)
    assert m.true_radec()[1] == pytest.approx(at, abs=1e-4) and at < dec + 2


def test_stop_button_stops_a_calibration(app, window, with_mount):
    m = with_mount
    pulses = []
    pulse = m.pulse_guide
    m.pulse_guide = lambda d, ms: (pulses.append(d), pulse(d, ms))
    window.mount_panel.calibrate()
    assert pump(app, 20, lambda: pulses)
    _stop_button(window).click()
    assert pump(app, 10, lambda: window.mount_panel.cal_b.isEnabled())
    assert len(pulses) == 1 and window.ctx.calibration is None
    assert "Calibration failed: stopped" in window.logbox.toPlainText()


def test_a_flip_during_a_recording_is_told_and_written_down(app, window, with_mount, monkeypatch, tmp_path):
    sounds = []
    monkeypatch.setattr(window, "end_sound", lambda: sounds.append(1))
    window.ctx.sky_angle.max_age_s = 0.0
    window.sequence.frames.setValue(0)
    window.sequence.seconds.setValue(5.0)
    window.sequence.start()
    assert pump(app, 10, lambda: window.ctx.engine.recording)
    pump(app, 1.5)
    assert "turned over" not in window.logbox.toPlainText()
    window.ctx.sky.flip()
    assert pump(app, 10, lambda: "The telescope has turned over" in window.logbox.toPlainText()) and sounds
    # (not .recording-….ser.txt, which is there from the first frame on)
    assert pump(app, 20, lambda: list((tmp_path / "out").rglob("*-Jupiter.txt")) and not window.busy())
    assert window.logbox.toPlainText().count("The telescope has turned over") == 1  # (once is enough)
    txt = next((tmp_path / "out").rglob("*-Jupiter.txt"))
    lines = dict(x.split("=", 1) for x in txt.read_text("utf-8").splitlines() if "=" in x)
    assert 0.5 < float(lines["TurnedOver_s"]) < 5.0
    assert abs(float(lines["NorthAtEnd_deg"]) - float(lines["NorthAtStart_deg"])) == 180.0
    assert "Seeing_arcsec" not in lines  # (5 s: the flip is in all readings)


def test_a_flip_teaches_what_the_mount_does_with_dec(app, window, with_mount):
    """A mount of which it is not known whether its north stays north: asked for a new calibration once, never again."""
    from planetary_imager.control.guiding import Calibration

    m, s, p, sky, ctx = with_mount, window.ctx.settings, window.mount_panel, window.ctx.sky, window.ctx
    m.dec_follows_sky = ctx.sky_angle.dec_follows = None
    ctx.sky_angle.max_age_s = 0.0
    east = ctx.calibration = Calibration(np.eye(2) * 0.04, 0.0)
    assert p.calibration_fits()
    sky.flip()
    p._update_field()
    assert "calibrate again" in p.field_label.text()
    p.lock_b.setChecked(True)
    assert ctx.lock is None and not p.lock_b.isChecked()
    assert "the telescope has changed sides of the pier" in window.logbox.toPlainText()
    west = Calibration(np.diag([-0.04, 0.04]), 180.0)
    p._learn_dec(east, west)
    assert "north and south change places after a meridian flip" in window.logbox.toPlainText()
    assert p.calibration_fits() and ctx.sky_angle.dec_follows is False
    p._update_field()
    assert "its RA axis is turned round" in p.field_label.text()
    window.save_settings()
    window.mount_btn.setChecked(False)
    window.mount_btn.setChecked(True)  # (this one knows it by itself; what was learned belongs to the kind of mount)
    assert s.guide_dec_follows == {p.mount_key(): False}


def test_the_picked_object_tells_the_mount_where_it_points(app, window, with_mount, monkeypatch):
    """A Sky-Watcher turned by hand. When its north turns round with that, a calibration of tonight does too; one from
    another night was made with north known."""
    from planetary_imager.control.guiding import Calibration

    p, ctx, told, answer = window.mount_panel, window.ctx, [], (62.0, True)
    monkeypatch.setattr(with_mount, "points_at", lambda ra, dec: told.append((ra, dec)) or answer)
    assert pump(app, 10, lambda: ctx.engine.latest() is not None)
    p._calibrated(None, Calibration(np.array([[0.04, 0.0], [0.0, 0.05]]), 0.0))
    view = window.body_view()
    assert told == [(pytest.approx(view.ra / 15, abs=0.01), pytest.approx(view.dec, abs=0.1))]
    assert np.allclose(ctx.calibration.J, [[0.04, 0.0], [0.0, -0.05]])
    assert np.allclose(ctx.settings.guide_cal_j, ctx.calibration.J)
    assert "62° away from Jupiter" in window.logbox.toPlainText()
    p.restore_calibration()
    p.tell_position()
    assert np.allclose(ctx.calibration.J, [[0.04, 0.0], [0.0, -0.05]]) and len(told) == 2
    answer = None  # (an aligned mount)
    p.tell_position()
    window.capture.set_body("")  # no object picked: nothing to tell
    p.tell_position()
    assert len(told) == 3


def test_the_position_from_the_object_when_pulses_turn_the_axes(app, window, with_mount, monkeypatch):
    """An AZ-GTi that did not stand level or to the north. The calibration measured what its pulses do, and they go on
    doing that. How the sky lies in the picture is worked out from its position, so that changes."""
    from datetime import datetime, timezone

    from planetary_imager.control.guiding import Calibration

    p, ctx, m = window.mount_panel, window.ctx, with_mount
    # two hours past the meridian the sky is turned by 45 degrees between the two places (at some hours by hardly any)
    ctx.sky.set_time(datetime(2026, 12, 22, 1, tzinfo=timezone.utc))
    p.mount_type.setCurrentIndex(p.mount_type.findData("altaz"))
    right = m.get_radec()
    place = [((right[0] + 4.0) % 24, right[1] - 15.0)]
    monkeypatch.setattr(m, "pulses_turn_axes", True, raising=False)
    monkeypatch.setattr(m, "get_radec", lambda: place[0])
    monkeypatch.setattr(m, "points_at", lambda ra, dec: place.__setitem__(0, right) or (3.4, False))
    sky, axes = ctx.sky_angle, np.array([[0.04, 0.01], [-0.01, 0.05]])
    sky.max_age_s = 0.0
    assert pump(app, 10, lambda: ctx.engine.latest() is not None)
    wrong = sky.read()
    p._calibrated(None, Calibration(axes, wrong).in_sky_directions(sky))
    assert abs(sky.read() - wrong) > 5 and ctx.calibration.sky_angle == pytest.approx(sky.read(), abs=0.1)
    assert np.allclose(ctx.calibration.for_pulses(sky).J, axes, rtol=0.02)
    fresh = Calibration(axes, sky.read()).in_sky_directions(sky)
    turn = np.degrees(np.arctan2(*ctx.calibration.J[::-1, 1]) - np.arctan2(*fresh.J[::-1, 1]))
    assert abs((turn + 180) % 360 - 180) < 1
    assert "3.4° away from Jupiter" in window.logbox.toPlainText()


def test_calibration_from_the_other_side_of_the_pier_is_not_used(app, window, with_mount):
    """Yesterday's, with a mount that does not say on which side it is."""
    from datetime import timedelta

    from planetary_imager.control.guiding import Calibration

    m, s, p, sky = with_mount, window.ctx.settings, window.mount_panel, window.ctx.sky
    m.get_pier_side = lambda: None
    p._store_cal(Calibration(np.eye(2) * 0.04, None, "east"))
    assert s.guide_cal_meridian == "east"

    def at_hour_angle(h):
        sky.set_time(sky.now() + timedelta(hours=((h - sky.hour_angle() + 12) % 24 - 12) / 1.0027379))
        window.ctx.sky_angle.invalidate()
        window.ctx.sky_angle.read()

    p.restore_calibration()
    assert "other side of the pier" in p.cal_info.text()
    at_hour_angle(2.0)
    p.lock_b.setChecked(True)
    assert window.ctx.lock is None and not p.lock_b.isChecked()
    assert "Calibrate again (Mount tab): the object is west of the meridian now" in window.logbox.toPlainText()
    p._update_field()
    assert "made east of the meridian: calibrate again" in p.field_label.text()
    at_hour_angle(-2.0)  # the side it was made on
    p.lock_b.setChecked(True)
    assert window.ctx.lock is not None
    at_hour_angle(2.0)  # a mount that tracks past the meridian has not changed sides: a running lock goes on
    pump(app, 1.0)
    assert window.ctx.lock is not None and window.ctx.lock.active
    p.lock_b.setChecked(False)


def test_lock_on_that_lets_go_is_told(app, window, with_mount):
    from planetary_imager.control.guiding import Calibration

    window.ctx.calibration = Calibration(np.eye(2) * 0.04)
    p = window.mount_panel
    p.lock_b.setChecked(True)
    lock = window.ctx.lock
    lock._not_helping = lambda e: True
    lock.target = lock.target + 50
    assert pump(app, 20, lambda: window.ctx.lock is None)
    assert not p.lock_b.isChecked() and p.lock_b.text() == "Lock" and "let go" in p.err.text()
    assert window.logbox.toPlainText().count("Lock-on let go: 5 corrections in a row did not help") == 1


def test_a_mount_that_stops_answering_is_told_once(app, window, with_mount, monkeypatch):
    from planetary_imager.gui.tabs import mount as mount_tab
    from planetary_imager.hardware.mount import MountError

    def silent():
        raise MountError("no reply")

    monkeypatch.setattr(mount_tab, "NO_ANSWER_S", 0.8)
    m, box = with_mount, window.logbox
    read = m.get_radec
    m.get_radec = silent
    window.mount_panel._answered(m, MountError("only once"))
    assert "does not answer" not in box.toPlainText()  # one lost answer is nothing
    assert pump(app, 15, lambda: "⚠ The mount does not answer. Check its cable and its power" in box.toPlainText())
    pump(app, 2.0)
    assert box.toPlainText().count("The mount does not answer") == 1
    m.get_radec = read
    assert pump(app, 15, lambda: "The mount answers again" in box.toPlainText())
    m.get_radec = silent
    window.mount_btn.setChecked(False)  # disconnected: no news
    pump(app, 2.0)
    assert box.toPlainText().count("The mount does not answer") == 1


def test_a_cable_that_falls_out_is_not_called_a_fault_of_the_program(app, window, with_mount, monkeypatch):
    import logging

    from planetary_imager import report
    from planetary_imager.control.guiding import Calibration
    from planetary_imager.hardware.mount import MountError

    def pulled(*a, **k):
        raise MountError("the mount does not answer")

    monkeypatch.setattr(report, "_errors", {})
    handler = logging.NullHandler()
    handler.addFilter(report._Filter())  # (as report.start() does)
    handler.handle = handler.filter
    logging.getLogger().addHandler(handler)
    try:
        window.ctx.calibration = Calibration(np.eye(2) * 0.04)
        window.mount_panel.lock_b.setChecked(True)
        monkeypatch.setattr(with_mount, "pulse_guide", pulled)
        monkeypatch.setattr(with_mount, "wait_idle", pulled)
        assert pump(app, 20, lambda: "⚠ Lock-on stopped: the mount does not answer" in window.logbox.toPlainText())
        pump(app, 0.3)
        assert report._errors and "inside the program" not in window.logbox.toPlainText()
    finally:
        logging.getLogger().removeHandler(handler)


def test_a_mount_that_is_not_aligned_is_told(app, window, with_mount):
    with_mount.aligned = lambda: False
    window._mount_ready("Simulator", {"protocol": "Direct"}, with_mount, None)
    assert window.logbox.toPlainText().count("The mount is not aligned yet") == 1


def test_settings_that_cannot_be_saved_are_told_at_the_start(app, tmp_path, monkeypatch):
    """They are saved when the window closes: then nobody reads the message list any more."""
    from planetary_imager import config, notices
    from planetary_imager.gui.main_window import MainWindow

    (tmp_path / "file").write_text("not a folder")
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "file" / "settings.json")
    w = MainWindow(config.Settings(out_dir=str(tmp_path)))
    try:
        assert pump(app, 5, lambda: "⚠ Your settings cannot be saved" in w.logbox.toPlainText())
    finally:
        w.close()
    assert notices._show is None


@pytest.mark.parametrize("how", ["close", "disconnect"])
def test_mount_is_stopped_before_the_link_closes(app, window, with_mount, how):
    """A direction button held down (or a GoTo): without a stop the mount would move on by itself."""
    m = with_mount
    calls = []
    for name in ("abort", "stop", "disconnect"):
        real = getattr(m, name)
        setattr(m, name, lambda *a, _n=name, _r=real: (calls.append(_n), _r(*a))[1])
    window.mount_panel._move("E")
    if how == "close":
        window.close()
    else:
        window.mount_btn.setChecked(False)
    assert calls[-1] == "disconnect" and {"abort", "stop"} <= set(calls[:-1])
    if how == "disconnect":
        assert "Mount disconnected" in window.logbox.toPlainText() and "Mount stopped" not in window.logbox.toPlainText()
    a = m.true_radec()[0]
    time.sleep(0.2)
    assert abs(m.true_radec()[0] - a) * 54000 < 1


def test_closing_goes_on_after_a_failure(app, window, with_mount):
    m, cam = with_mount, window.ctx.camera
    m.abort = m.stop = lambda *a: (_ for _ in ()).throw(RuntimeError("no answer"))
    window.moon._stop_tracker = m.abort
    done = []
    window.save_settings = lambda: done.append("settings")
    close = cam.close
    cam.close = lambda: (done.append("camera"), close())
    window.close()
    assert {"settings", "camera"} <= set(done) and not window.ctx.engine.running


def test_unplugged_camera_is_told(app, window, monkeypatch):
    from planetary_imager.capture import engine

    monkeypatch.setattr(engine, "SILENT_AFTER_S", 0.5)
    cam = window.ctx.camera
    read = cam.read_frame
    cam.read_frame = lambda timeout_ms=1000: time.sleep(0.05)
    assert pump(app, 15, lambda: "No pictures from the camera" in window.logbox.toPlainText())
    assert "unplug the camera" in window.logbox.toPlainText()  # (one that has locked up needs it)
    assert "no pictures" in window.st_fps.text()
    cam.read_frame = read
    assert pump(app, 15, lambda: "sends pictures again" in window.logbox.toPlainText())
    assert "fps" in window.st_fps.text()


def test_an_exposure_the_driver_chose_is_shown(app, window):
    """After a hang the driver goes on with another exposure (PullVideoCamera): the exposure box shows it."""
    cam, box = window.ctx.camera, window.capture.exp
    assert pump(app, 20, lambda: not window.capture._ae_once)  # (it changes the exposure of the first pictures)
    cam.set_control("exposure", 16_160)
    pump(app, 0.5)
    assert box.value() != pytest.approx(16.16)  # (it is not read all the time)
    cam.settings_changed = True
    assert pump(app, 10, lambda: box.value() == pytest.approx(16.16))
    assert cam.get_control("exposure") == 16_160 and not cam.settings_changed


def _settled(app, window):
    """Auto exposure ended; the level and the clipped share of a picture taken after it."""
    from planetary_imager.imaging.autoexpose import measure_level

    assert pump(app, 15, lambda: not window.capture._ae_once)
    eng = window.ctx.engine
    tap = eng.add_tap()
    f = tap.frames(4)[-1]
    eng.remove_tap(tap)
    return measure_level(f.data, f.bit_depth)


def test_first_picture_of_every_object_is_well_exposed(app, window):
    """They differ by a factor of thousands: with the exposure of the last one, most were burnt out or black."""
    levels = {"jupiter": _settled(app, window)}  # (right after connecting)
    for key in ("venus", "uranus", "moon", "sun", "neptune", "mars"):
        window.capture.set_body(key)
        levels[key] = _settled(app, window)
    assert all(0.5 < v.level < 0.97 and v.clipped < 0.01 for v in levels.values()), levels


def test_first_picture_is_in_the_middle_of_the_sensor(app, window):
    from dataclasses import replace

    eng, cam = window.ctx.engine, window.ctx.camera
    middle = cam.roi
    eng.set_roi(replace(middle, x=0, y=0))  # (it followed the last object there)
    window.capture.set_body("saturn")
    assert cam.roi == middle


def test_auto_once_ends_in_daylight(app, window):
    """An ASI120MM goes no shorter than 64 µs: Auto once ends there, says so, and the box shows the real value."""
    from dataclasses import replace

    import numpy as np

    _settled(app, window)
    cam, cap = window.ctx.camera, window.capture
    cam._controls = dict(cam._controls, exposure=replace(cam._controls["exposure"], min=64))
    read = cam.read_frame

    def daylight(timeout_ms=1000):
        f = read(timeout_ms)
        return None if f is None else replace(f, data=np.full_like(f.data, 255))

    cam.read_frame = daylight
    pump(app, 0.5)  # (the pictures from before are gone)
    cap._ae_start_once()
    assert pump(app, 30, lambda: not cap._ae_once)
    assert (cam.get_control("exposure"), cam.get_control("gain")) == (64, 0)
    assert cap.exp.value() == pytest.approx(0.064) and "too bright" in cap.ae_status.text()


def test_first_picture_leaves_what_was_set_by_hand(app, window):
    cap = window.capture
    _settled(app, window)
    cap.set_body("mars")
    assert cap._ae_once
    cap.gain.setValue(33)  # by hand, while auto exposure is at work
    pump(app, 1.0)
    assert not cap._ae_once and cap.gain.value() == 33 == window.ctx.camera.get_control("gain")
    cap.set_body("mars")  # the same object again
    pump(app, 0.5)
    assert cap.gain.value() == 33


def test_a_real_camera_keeps_its_exposure_for_another_object(app, window, monkeypatch):
    """The telescope may not point at it yet: on empty sky auto exposure would end at the highest gain."""
    _settled(app, window)
    before = window.ctx.camera.get_control("exposure"), window.ctx.camera.get_control("gain")
    monkeypatch.setattr(window.ctx, "sky", None)  # (what tells a simulated camera from a real one)
    window.capture.set_body("neptune")
    pump(app, 0.5)
    assert not window.capture._ae_once
    assert before == (window.ctx.camera.get_control("exposure"), window.ctx.camera.get_control("gain"))


def test_moon_events_follow_the_time_shown(app, window):
    """After a change of the simulated time those of the old time stayed for ten minutes."""
    from datetime import datetime, timedelta, timezone

    ov, sky = window.object_view, window.ctx.sky
    window.capture.set_body("jupiter")
    t0 = datetime(2027, 2, 16, 4, 0, tzinfo=timezone.utc)

    def show(t):
        sky.set_time(t)
        assert pump(app, 20, lambda: not ov._busy)
        ov.refresh(force=True)
        return ov._events_from

    show(t0)
    assert pump(app, 20, lambda: ov._events_from is not None and abs(ov._events_from - t0) < timedelta(minutes=1))
    first = ov._next_events(window.body_view())
    assert any(e.moon == "Callisto" and e.what == "transit starts" for e in first)
    # three hours on: what has happened meanwhile is gone at once, and the search starts again from there
    show(t0 + timedelta(hours=3))
    assert not any(e.what == "transit starts" and e.moon == "Callisto" for e in ov._next_events(window.body_view()) or [])
    assert pump(app, 20, lambda: abs(ov._events_from - t0) > timedelta(hours=2.9))
    # back: none of the later time's
    ov._events_busy = True  # (as while the search runs)
    show(t0 - timedelta(hours=5))
    assert ov._next_events(window.body_view()) is None
    ov._events_busy = False


def test_graphs_are_drawn_less_often_than_measured(app, window):
    """Focus: every frame counts, but the graph is not drawn anew for each (that cost more than the measuring)."""
    p = window.focus
    assert pump(app, 20, lambda: window.ctx.engine.latest() is not None)
    f = window.ctx.engine.latest()
    drawn = []
    p.raw.setData = lambda *a: drawn.append(1)
    p._plotted = 0.0
    p.fa.clear()
    t = time.monotonic()
    while time.monotonic() - t < 0.5:
        p.on_frame(f)
        time.sleep(0.01)
    assert len(p.fa.samples) > 2 * len(drawn)
    assert 2 <= len(drawn) <= 5


def test_window_never_waits_for_a_slow_mount(app, tmp_path, monkeypatch):
    """The window needs the site and the sky's angle several times a second. It asked the mount each time, and a
    mount on a slow link held it up for a third of a second."""
    import threading

    from planetary_imager.config import Settings
    from planetary_imager.gui import main_window
    from planetary_imager.hardware.sim.mount import SimMount
    from planetary_imager.hardware.sim.sky import SimSky

    asked, answer = [], {"lat": -33.9}

    class SlowMount(SimMount):
        def _slow(self, what, value):
            asked.append((what, threading.current_thread() is threading.main_thread()))
            time.sleep(0.05)
            return value

        def get_latitude(self):
            return self._slow("latitude", answer["lat"])

        def get_longitude(self):
            return self._slow("longitude", 18.4)

        def get_pier_side(self):
            return self._slow("pier side", "W")

        def get_sidereal_time(self):
            return self._slow("sidereal time", 5.0)

    w = main_window.MainWindow(Settings(out_dir=str(tmp_path), mount_type="altaz"))
    try:
        w.show()
        m = SlowMount(SimSky("moon"))
        m.connect()
        w._mount_ready("LX200 (OnStep, Meade)", {}, m, None)
        assert pump(app, 5, lambda: w.site_and_source()[1] == "mount")  # a second or so after connecting
        w.capture.set_body("moon")
        asked.clear()
        pump(app, 4)
        assert not [what for what, by_window in asked if by_window]
        assert ("latitude", False) in asked and "Hour angle" in w.mount_panel.field_label.text()
        assert w.lunar_site().latitude == -33.9 and w.lunar_site().longitude == 18.4
        # changed on the hand controller: noticed later on; and one lost answer does not send us elsewhere
        monkeypatch.setattr(main_window, "MOUNT_SITE_EVERY_S", 0.0)
        answer["lat"] = -34.5
        assert pump(app, 5, lambda: w.lunar_site().latitude == -34.5)
        monkeypatch.setattr(m, "get_latitude", lambda: 1 / 0)
        pump(app, 1.5)
        assert w.site_and_source()[0].latitude == -34.5
        w.ctx.mount = None
        assert w.site_and_source()[1] == "tab"
    finally:
        w.ctx.mount = None
        w.close()
        pump(app, 0.3)


# ------------------------------------------------------------------ a click on the Moon
@pytest.fixture
def moon(app, window, with_mount):
    """The whole sensor on the Moon's surface, the mount calibrated. .at(dx, dy): the spot that far from the middle
    (arcsec along the sensor), in px; .off(x, y): how far that spot of the Moon is from the middle now (arcsec)."""
    from types import SimpleNamespace

    from planetary_imager.control.guiding import Calibration
    from planetary_imager.hardware.camera import Roi
    from planetary_imager.hardware.mount import SIDEREAL_ARCSEC_PER_S

    m, sky, cam, eng = with_mount, window.ctx.sky, window.ctx.camera, window.ctx.engine
    window.capture.set_body("moon")
    window.moon.on.setChecked(False)  # (the scale then comes from the Setup tab; and nothing is solved meanwhile)
    sky.optics.drift_ra = sky.optics.drift_dec = sky.optics.pe_amplitude = 0.0
    m.reset_to(*sky.target_radec())
    sky.manual_offset = np.array([300.0, 200.0])
    n = eng.frames
    assert pump(app, 60, lambda: eng.frames > n + 2)  # (the simulator draws the Moon first: the ROI would wait for that)
    eng.set_roi(Roi(0, 0, cam.info.max_width, cam.info.max_height, 1))
    _settled(app, window)
    window.mount_panel.kp.setValue(0.7)
    east_north = np.diag([np.cos(np.radians(sky.target_radec()[1])), 1.0]) * 0.5 * SIDEREAL_ARCSEC_PER_S / 1000
    window.ctx.calibration = Calibration(-np.linalg.inv(sky.sensor_to_sky_matrix(cam.info)) @ east_north)
    scale, r = sky.pixel_scale(cam.info), cam.roi
    middle = np.array([r.x + r.w / 2, r.y + r.h / 2])
    zero = np.array(sky.object_sensor_pos(cam.info))
    gotos = []
    goto = m.goto_offset
    m.goto_offset = lambda *a: (gotos.append(a), goto(*a))
    return SimpleNamespace(
        gotos=gotos, panel=window.mount_panel, log=lambda: window.logbox.toPlainText(),
        at=lambda dx, dy: tuple(middle + np.array([dx, dy]) / scale),
        off=lambda x, y: float(np.hypot(*(np.array([x, y]) + sky.object_sensor_pos(cam.info) - zero - middle))) * scale)


@pytest.mark.parametrize("way, gotos", [((12, 8), 0), ((-150, 100), 1), ((185, 138), 1)])
def test_a_click_far_from_the_middle_uses_a_goto(app, window, moon, way, gotos):
    """With pulses alone 200" took half a minute. The last one is in a corner: a quarter of the picture stays."""
    spot = moon.at(*way)
    t = time.time()
    moon.panel.picked(*spot)
    assert pump(app, 40, lambda: "Clicked spot centred" in moon.log()), moon.log()[-300:]
    assert len(moon.gotos) == gotos and moon.off(*spot) < 3
    assert time.time() - t < 25  # (about 5 s when the computer is not busy)
    pump(app, 0.7)
    assert not moon.panel._reaiming


@pytest.mark.parametrize("told_by", ["the mount", "a plate solve", "nobody"])
def test_a_click_goes_the_right_way_when_north_pulses_go_south(app, window, moon, with_mount, monkeypatch, told_by):
    """The GoTo went as far to the north as it should have gone to the south. When nothing tells which way it would go,
    small corrections do it, which the calibration is for."""
    from dataclasses import replace
    from types import SimpleNamespace

    from planetary_imager.lunar.frame import MoonFrame

    ctx, sky, cam = window.ctx, window.ctx.sky, window.ctx.camera
    _north_pulses_go_south(window, with_mount)
    if told_by == "the mount":
        ctx.calibration = replace(ctx.calibration, north=False)
    spot = moon.at(-60, 80)
    r, sky_px, dec = cam.roi, sky.sensor_to_sky_matrix(cam.info), with_mount.get_radec()[1]
    way = sky_px @ (np.array(spot) - (r.x + r.w / 2, r.y + r.h / 2)) / (np.cos(np.radians(dec)), 1.0)  # RA, Dec arcsec
    with monkeypatch.context() as mp:
        if told_by == "a plate solve":
            fr = MoonFrame(sky.moon_view(), sky.sensor_to_sky_matrix(cam.info), tuple(sky.object_sensor_pos(cam.info)))
            mp.setattr(window.moon, "tracker", SimpleNamespace(frame=fr, frame_for=lambda f, fallback: fr))
        moon.panel.picked(*spot)
    assert pump(app, 60, lambda: "Clicked spot centred" in moon.log()), moon.log()[-300:]
    assert moon.off(*spot) < 3 and len(moon.gotos) == (0 if told_by == "nobody" else 1)
    assert all(np.allclose(g, way, atol=8) for g in moon.gotos), (moon.gotos, way)
    assert ("not known which way a GoTo would go" in moon.log()) is (told_by == "nobody")


def test_a_click_while_locked_uses_a_goto_and_holds_the_new_spot(app, window, moon):
    moon.panel.lock_b.setChecked(True)
    lock = window.ctx.lock
    assert pump(app, 20, lambda: lock.state == "locked")
    spot = moon.at(130, -90)
    moon.panel.picked(*spot)
    assert pump(app, 20, lambda: lock.state == "moving")
    moon.panel.picked(*moon.at(0, 50))  # not now
    assert "still on its way" in moon.log()
    assert pump(app, 40, lambda: lock.state == "locked" and not moon.panel._reaiming)
    assert len(moon.gotos) == 1 and moon.off(*spot) < 4
    pump(app, 2.0)
    assert lock.active and moon.off(*spot) < 4
    moon.panel.lock_b.setChecked(False)


@pytest.mark.parametrize("locked", [False, True])
def test_the_messages_of_a_click_say_where(app, window, moon, with_mount, monkeypatch, locked):
    """The place on the Moon when it is solved, how far, and where the mount says it is on arrival."""
    from types import SimpleNamespace

    from planetary_imager.gui.tabs.mount import fmt_radec
    from planetary_imager.lunar.frame import MoonFrame

    assert fmt_radec(5.2008333, -4.0694444) == "RA 05h 12m 03s, Dec -04° 04′ 10″"
    sky, cam = window.ctx.sky, window.ctx.camera
    fr = MoonFrame(sky.moon_view(), sky.sensor_to_sky_matrix(cam.info), tuple(sky.object_sensor_pos(cam.info)))
    if locked:
        moon.panel.lock_b.setChecked(True)
        assert pump(app, 20, lambda: window.ctx.lock.state == "locked")
    spot = moon.at(30, 40)
    lat, lon, on = fr.selen_of(*spot)
    assert bool(on)
    place = f"{abs(lat):.1f}°{'N' if lat >= 0 else 'S'} {abs(lon):.1f}°{'E' if lon >= 0 else 'W'} ("
    assert window.moon.place_of(*spot) == ""  # the labels are off
    with monkeypatch.context() as mp:  # what a perfect plate solve says
        mp.setattr(window.moon, "tracker", SimpleNamespace(frame=fr, frame_for=lambda f, fallback: fr))
        assert window.moon.place_of(*spot).startswith(place) and window.moon.place_of(-1e5, 0) == ""
        moon.panel.picked(*spot)
    start, end = (("Lock-on: centring the clicked spot: ", "Lock-on: clicked spot centred: ") if locked else
                  ("Centring the clicked spot: ", "Clicked spot centred: "))
    assert start + place in moon.log() and "), 50.0″ away" in moon.log(), moon.log()[-300:]
    assert pump(app, 40, lambda: end in moon.log()), moon.log()[-300:]
    said = moon.log().split(end)[1].splitlines()[0]
    assert said.startswith(place) and "), after " in said
    ra, dec = with_mount.get_radec()
    assert f"The mount is at {fmt_radec(ra, dec)[:7]}" in said and f"Dec {fmt_radec(ra, dec).split('Dec ')[1][:4]}" in said
    if locked:
        pump(app, 1.0)
        assert moon.log().count(end) == 1  # (said once)
        moon.panel.lock_b.setChecked(False)
    else:
        moon.panel.picked(*moon.at(0, -8))  # not solved: only how far
        assert "Centring the clicked spot: 8.0″ away" in moon.log()


def test_a_click_with_a_mount_that_refuses_the_goto(app, window, moon, with_mount):
    """A Celestron that is not aligned: with pulses then, and said."""
    from planetary_imager.hardware.mount import MountError

    def refuse(*a):
        raise MountError("the mount is not aligned")

    with_mount.goto_offset = refuse
    spot = moon.at(40, 0)
    moon.panel.picked(*spot)
    assert pump(app, 40, lambda: "Clicked spot centred" in moon.log()), moon.log()[-300:]
    assert moon.off(*spot) < 3
    assert "did not carry out a GoTo to the clicked spot (the mount is not aligned)" in moon.log()


def test_a_click_whose_spot_is_not_found_again_ends(app, window, moon, monkeypatch):
    from planetary_imager.control import guiding

    monkeypatch.setattr(guiding, "FIND_AGAIN_S", 2.0)
    real = window.ctx.mount.goto_offset
    window.ctx.mount.goto_offset = lambda ra, dec: real(6 * ra, 6 * dec)  # a wrong image scale
    moon.panel.picked(*moon.at(120, 90))
    assert pump(app, 30, lambda: "⚠ Centring stopped: the spot was not found again" in moon.log()), moon.log()[-300:]
    pump(app, 0.7)
    assert not moon.panel._reaiming and moon.panel._centring is None  # (the stabiliser holds the field again)


def test_stop_during_the_goto_of_a_click(app, window, moon, with_mount):
    window.ctx.sky.optics.goto_deg_s = 0.004
    moon.panel.picked(*moon.at(-170, 0))
    assert pump(app, 15, with_mount.is_slewing)
    pump(app, 0.3)
    _stop_button(window).click()
    assert not with_mount.is_slewing()
    assert pump(app, 10, lambda: moon.panel._centring is None)
    at = window.ctx.sky.pointing()  # from the Moon: the mount follows it
    pump(app, 1.0)
    assert np.hypot(*(window.ctx.sky.pointing() - at)) < 1.0


def test_near_the_meridian_a_click_uses_pulses(app, window, moon, monkeypatch):
    """There even a small GoTo can take the telescope to the other side of the pier."""
    from types import SimpleNamespace

    from planetary_imager.hardware import mount

    p, view = moon.panel, window.body_view()
    monkeypatch.setattr(window, "body_view", lambda: SimpleNamespace(ra=view.ra, dec=view.dec))
    sky = window.ctx.sky

    def flips(ha, pier_side, mount_type="eq", **kw):
        monkeypatch.setattr(mount, "local_sidereal_time", lambda lon, when=None: (view.ra / 15 + ha) % 24)
        window.ctx.sky = None  # (as with a real mount)
        window.ctx.sky_angle = SimpleNamespace(mount_type=mount_type, pier_side=pier_side, read=lambda: None)
        try:
            return p.goto_may_flip(**kw)
        finally:
            window.ctx.sky = sky

    real = window.ctx.sky_angle
    assert [flips(ha, None) for ha in (-3, -0.05, 0.05, 0.6, 1.5)] == [False, True, True, True, False]
    assert [flips(ha, "W") for ha in (-3, 0.05, 0.6, 1.5)] == [False, True, True, True]  # not turned over yet
    assert [flips(ha, "E") for ha in (0.05, 0.6, 1.5)] == [True, False, False]  # turned over
    assert not flips(0.05, None, "altaz")
    assert not flips(-0.4, "W") and flips(-0.4, "W", within_h=0.5)  # a mosaic asks about the next half hour
    window.ctx.sky_angle = real
    monkeypatch.setattr(p, "goto_may_flip", lambda: True)
    spot = moon.at(35, 0)
    p.picked(*spot)
    assert "Slowly, with small corrections: a GoTo this close to the meridian" in moon.log()
    assert pump(app, 40, lambda: "Clicked spot centred" in moon.log())
    assert moon.gotos == [] and moon.off(*spot) < 3


def test_the_tracking_rate_follows_the_object(app, window, with_mount):
    """The Sun was tracked at the rate of the stars: it drifted away by 2.5" a minute."""
    panel, sent = window.mount_panel, []
    rate = with_mount.set_tracking_rate
    with_mount.set_tracking_rate = lambda r: (sent.append(r), rate(r))
    log = window.logbox.toPlainText
    window.capture.set_body("jupiter")
    sent.clear()
    window._solar_filter = True
    window.capture.set_body("sun")
    assert sent == ["solar"] and panel.track.currentText() == "solar"
    assert "The mount tracks at the solar rate now, for Sun" in log()
    window.capture.set_body("moon")
    assert sent == ["solar", "lunar"]
    panel.track.setCurrentText("sidereal")  # by hand: it stays, also when the same object is picked again
    window.capture.set_body("moon")
    assert sent == ["solar", "lunar", "sidereal"] and panel.track.currentText() == "sidereal"
    window.capture.set_body("sun")
    window.capture.set_body("mars")
    assert sent[-2:] == ["solar", "sidereal"]
    sent.clear()
    window.capture.set_body("saturn")
    assert sent == []

    # picked before the mount is connected; and a mount that has only one rate says so
    window.capture.set_body("sun")
    sent.clear()
    panel.mount_connected(with_mount)
    assert sent == ["solar"]

    def cannot(r):
        raise RuntimeError("only one rate")

    with_mount.set_tracking_rate = cannot
    window.capture.set_body("moon")
    assert "tracking: only one rate" in log() and "lunar rate now" in log().split("solar rate now")[1]
    assert log().count("lunar rate now") == 1


@pytest.mark.parametrize("what", ["Go to", "The Moon mosaic"])
def test_near_the_meridian_go_to_and_the_mosaic_ask_first(app, window, goto, monkeypatch, what):
    """A click avoids the GoTo there; these two made it without a word."""
    from planetary_imager.gui import main_window

    asked, answer, within = [], [False], []
    monkeypatch.setattr(main_window, "ask_meridian", lambda parent, w, instead: asked.append(w) or answer[0])
    monkeypatch.setattr(goto.panel, "goto_may_flip", lambda h=0.1: within.append(h) or True)
    monkeypatch.setattr(window.mosaic, "_settings", lambda *a: pytest.fail("the mosaic goes on"))
    start = {"Go to": window.moon.goto_target, "The Moon mosaic": window.mosaic.start}[what]
    start()
    pump(app, 0.5)
    assert asked == [what] and goto.sent == [] and f"{what} cancelled: close to the meridian" in goto.log()
    assert within == [0.5 if what == "The Moon mosaic" else 0.1]  # (a mosaic takes a while: the Moon may get there)
    answer[0] = True
    assert window.may_move_at_meridian(what, "") and window.may_move_at_meridian(what, "")
    assert asked == [what, what]  # and not again after "Go on"
    window._meridian_ok = window._meridian_ok[0], window._meridian_ok[1] - 4 * 3600
    assert window.may_move_at_meridian(what, "") and len(asked) == 3  # but another night
    if what == "Go to":
        start()
        assert pump(app, 5, lambda: goto.sent) and len(asked) == 3


def test_the_meridian_question(app, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from planetary_imager.gui import main_window

    seen = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: seen.append(box.text() + box.informativeText()))
    assert main_window.ask_meridian(None, "Go to", "Or click.") is False  # (closed without an answer)
    assert "other side of the pier" in seen[0] and "Or click." in seen[0]


# ------------------------------------------------------------------ one move at a time
class _Solver:
    """In place of the Moon tab's plate solver: a perfect one that needs half a second, and knows the old field until
    then, as the real one does."""
    tracking, status, last_message, fails_in_row = True, "solved", "", 0

    def __init__(self, sky, cam):
        self.sky, self.cam = sky, cam
        self._solve()

    def _solve(self):
        from planetary_imager.lunar.frame import MoonFrame

        info = self.cam.info
        self._frame = MoonFrame(self.sky.moon_view(), self.sky.sensor_to_sky_matrix(info),
                                tuple(self.sky.object_sensor_pos(info)))
        self._t, self._due = time.time(), None

    @property
    def t_solved(self):
        if self._due is not None and time.time() > self._due:
            self._solve()
        return self._t

    @t_solved.setter
    def t_solved(self, t):
        self._t, self._due = t, time.time() + 0.5

    @property
    def frame(self):
        return self.t_solved is not None and self._frame

    def frame_for(self, f, fallback=True):
        return self.frame

    def stop(self):
        pass


@pytest.fixture
def goto(app, window, moon):
    """moon, with the labels on and a feature to go to: Plato, some minutes of arc away. .sent: every GoTo and pulse."""
    m, tab = window.ctx.mount, window.moon
    tab._start_tracker = lambda: (setattr(tab, "tracker", _Solver(window.ctx.sky, window.ctx.camera)),
                                  setattr(tab, "_tracker_engine", window.ctx.engine))
    m.goto_error_arcsec = 0.0
    tab.on.setChecked(True)
    assert pump(app, 5, lambda: tab.tracker is not None)
    tab.find.setText("Plato")
    moon.sent = moon.gotos
    pulse = m.pulse_guide
    m.pulse_guide = lambda d, ms: (moon.sent.append((d, ms)), pulse(d, ms))
    return moon


@pytest.fixture
def mosaic(app, window, with_mount):
    """A Moon mosaic that runs, between two tiles."""
    from planetary_imager.control.mosaic import MosaicRunner, MosaicSettings

    ctx = window.ctx
    run = MosaicRunner(ctx.engine, with_mount, 1.0, MosaicSettings(), log_cb=lambda x: None)
    run._usable_start_exposure = lambda tap: run._stop.wait(30)
    run._save = lambda t: None

    def start():
        ctx.mosaic = run
        run.start()
        pump(app, 0.2)
        assert run.active
        return run

    yield start
    run.stop()


def test_the_messages_tell_when_a_mosaic_has_ended(app, window, mosaic, tmp_path):
    """Only its own tab did. And Stop could be pressed when nothing ran, Start while it ran."""
    tab, said = window.mosaic, lambda: window.logbox.toPlainText()
    tab.on_tick()
    assert tab.start_b.isEnabled() and not tab.stop_b.isEnabled()
    run = mosaic()
    before = (window.ctx.camera.roi, 8, False, False, None)
    tab._restore, tab._t_start, tab._made_with = before, time.monotonic() - 90, (window.ctx.engine, window.ctx.mount)
    assert pump(app, 5, lambda: tab.stop_b.isEnabled()) and not tab.start_b.isEnabled()
    run.stop()
    assert pump(app, 5, lambda: "Moon mosaic stopped before the first tile" in said())
    assert tab.start_b.isEnabled() and not tab.stop_b.isEnabled()
    run.state, run.missing, run.n_done, run.todo = "done", lambda: [], 2, run.plan.tiles[:2]
    run.files_prefix, tab._restore, tab._t_start = tmp_path / "Moon" / "mosaic-1", before, time.monotonic() - 90
    run.tiles_s, slews = [60.0] * 6, window.ctx.settings.mosaic_slew_s
    window.ctx.settings.mount_choice, before_s = "Simulator", slews["Simulator"]
    assert pump(app, 5, lambda: "Moon mosaic complete: 2 tiles in 1 min" in said()), said()
    assert f"It is in {tmp_path / 'Moon'}" in said()
    assert slews["Simulator"] > before_s + 20  # what this mount needed for a move: the next estimate uses it
    assert tab._settings(tab._phase(), tab._orientation_guess()[0]).slew_s == slews["Simulator"]
    run.files_prefix = None


def test_an_advice_is_forgotten_with_its_object(app, window):
    """The best exposure for Jupiter stood there when Saturn was picked."""
    from types import SimpleNamespace

    from planetary_imager.gui.tabs.capture import ADVICE_INTRO

    cp = window.capture

    def advised():
        cp._advice = SimpleNamespace(best_exposure_s=0.5)
        cp.adv_label.setText("Best exposure: 500 ms")
        cp.adv_plot.setVisible(True)
        cp._show_fix()
        return cp.adv_fix_b.isVisibleTo(cp)

    def gone():
        return (cp._advice is None and cp.adv_label.text() == ADVICE_INTRO and cp.adv_plot.isHidden()
                and not cp.adv_fix_b.isVisibleTo(cp))

    assert advised() and not gone()
    cp.set_body(cp.body_key())  # the same object
    assert not gone()
    cp.set_body("saturn")
    assert gone() and advised()
    window.setup.barlow.setValue(window.setup.barlow.value() * 2)
    assert pump(app, 5, gone) and advised()
    window.cam_btn.click()
    assert gone()


def test_a_typed_focal_length_is_one_message(app, window):
    """There were two for every digit."""
    from planetary_imager.control.guiding import Calibration

    window.ctx.calibration = Calibration(np.eye(2) * 0.03)
    said = lambda: window.logbox.toPlainText()  # noqa: E731
    focal = window.setup.focal.value()
    for v in (200, 201, 2010, 2000):
        window.setup.focal.setValue(v)
        pump(app, 0.2)
    assert "Image scale now" not in said()
    assert pump(app, 5, lambda: "Image scale now" in said())
    pump(app, 1.5)
    window.ctx.calibration = None
    line, = [x for x in said().splitlines() if "mage scale" in x]
    assert "(2000 mm, 3.75 µm). If it really changed on the telescope (another Barlow), calibrate lock-on again" in line
    window.setup.focal.setValue(1500)  # and back: nothing has changed
    window.setup.focal.setValue(2000)
    pump(app, 1.5)
    assert said().count("Image scale now") == 1
    window.setup.focal.setValue(focal)


def test_a_measured_barlow_is_done_with_when_it_is_used(app, window):
    from types import SimpleNamespace

    st = window.setup
    focal = window.ctx.settings.effective_focal_mm
    st._measured = focal * 0.9999, SimpleNamespace(how="on Jupiter", factor=1.0, uncertainty=0.002)
    st._show_measured()
    assert "+0.0% from" in st.measure_label.text()  # (it was "-0.0%")
    st._measured = focal * 1.1, SimpleNamespace(how="on Jupiter", factor=1.1, uncertainty=0.002)
    st._show_measured()
    assert "instead of" in st.measure_label.text() and st.use_b.isVisibleTo(st)
    st.focal.setValue(st.focal.value() + 1)  # (a correction by hand: compared again)
    assert "instead of" in st.measure_label.text()
    st.use_b.click()
    assert "agrees with the Barlow factor set" in st.measure_label.text() and not st.use_b.isVisibleTo(st)
    st.barlow.setValue(2.0)  # another Barlow was put in: the measurement was of the old one
    assert st.measure_label.text() == "" and not st.use_b.isVisibleTo(st)


def test_what_was_right_clicked_goes_when_it_is_out_of_the_picture(app, window, goto, monkeypatch):
    from planetary_imager.gui.tabs import moon as moon_tab

    tab, r = window.moon, window.ctx.camera.roi
    lat, lon, on = tab.tracker.frame.selen_of(r.x + r.w / 2, r.y + r.h / 2)
    assert bool(on)

    def clicked(lat, lon):
        tab.info = (lat, lon, 0.0, 0.0, ["here"], time.monotonic())
        tab.click_info.setText("Right-clicked: here")

    clicked(float(lat), float(lon))
    pump(app, 1.2)
    assert tab.click_info.text()
    p = tab._find("Plato") or tab.target
    clicked(p.lat, p.lon)  # (some minutes of arc away)
    assert pump(app, 5, lambda: tab.click_info.text() == "" and tab.info is None)
    clicked(None, None)  # beside the Moon: for a while
    pump(app, 1.2)
    assert tab.click_info.text()
    monkeypatch.setattr(moon_tab, "CALLOUT_S", 0.5)
    assert pump(app, 5, lambda: tab.click_info.text() == "")


@pytest.mark.parametrize("what", ["Go to", "a click", "lock-on", "a calibration"])
def test_nothing_else_moves_the_mount_during_a_mosaic(app, window, goto, mosaic, what):
    run, panel = mosaic(), goto.panel
    {"Go to": window.moon.goto_target, "a click": lambda: panel.picked(*goto.at(60, 40)),
     "lock-on": lambda: panel.lock_b.setChecked(True), "a calibration": panel.calibrate}[what]()
    pump(app, 2.5)
    assert goto.sent == [] and "not while the Moon mosaic runs" in goto.log()
    assert run.active and not panel.lock_b.isChecked() and panel.cal_b.isEnabled()


def test_the_missing_tiles_of_a_mosaic(app, window, goto, with_mount, tmp_path, monkeypatch):
    """Clouds left holes: the tab says how many, and a button takes only those."""
    from planetary_imager.control.mosaic import GotoCalibration

    ctx, tab = window.ctx, window.mosaic
    window.tabs.setCurrentWidget(window._scroll[tab])
    window.capture.out_dir.setText(str(tmp_path))
    before = ctx.camera.roi
    assert not tab.retake_b.isVisible()
    beeps = []
    monkeypatch.setattr(window, "end_sound", lambda: beeps.append(1))
    tab.start()
    run = ctx.mosaic
    assert run is not None
    clouds, taken, rois = [1, 3], [], []
    run._usable_start_exposure = run._calibrate = run._set_exposure = run._start_live = lambda *a: None
    run._find_start = lambda tap, replan=True: np.zeros(2)
    run._goto = lambda *a: None

    def do(tap, tile):
        run.cal, run.exposure = GotoCalibration(np.eye(2)), (3000, 100)
        taken.append(tile.index)
        rois.append((ctx.camera.roi.w, ctx.camera.roi.h))
        tile.status = "missing" if tile.index in clouds else "done"

    run._do_tile = do
    n = len(run.plan.tiles)
    assert pump(app, 20, lambda: tab.retake_b.isVisible() and "mosaic finished" in goto.log())
    assert tab.retake_b.text() == "Take the 2 missing tiles" and n > 4
    assert f"done: {n}/{n} tiles · 2 missing (clouds?)" in tab.plan.text()
    assert "mosaic finished, but 2 tiles are missing (clouds?): 2, 4" in goto.log() and beeps == [1]
    [listed] = tmp_path.rglob("mosaic-*-tiles.json")  # (with the Capture tab's own recording settings in it)
    assert run.s.record_template.setup is not None  # (the tiles tell where north is)
    saved = json.loads(listed.read_text())
    assert [t["status"] for t in saved["tiles"]].count("missing") == 2 and len(saved["tiles"]) == n
    assert saved["settings"]["record_template"]["target"]
    assert (ctx.camera.roi.w, ctx.camera.roi.h) == (before.w, before.h)

    # another image scale: no
    taken.clear()
    f = ctx.settings.barlow
    ctx.settings.barlow = 2 * f
    tab.retake_b.click()
    assert not run.active and "the missing tiles need the same camera" in goto.log()
    ctx.settings.barlow = f
    clouds.clear()
    rois.clear()
    tab.retake_b.click()
    assert pump(app, 20, lambda: not run.active and "done: 2/2 tiles" in tab.plan.text()) and not tab.retake_b.isVisible()
    assert taken == [1, 3] and rois == [(run.plan.tile_w, run.plan.tile_h)] * 2
    assert "missing" not in tab.plan.text() and "Moon mosaic complete: 2 tiles in" in goto.log()
    assert (ctx.camera.roi.w, ctx.camera.roi.h) == (before.w, before.h)


def test_go_to_waits_for_the_last_go_to(app, window, goto, with_mount):
    """Pressed twice: the second one took the way from where the first had started."""
    window.ctx.sky.optics.goto_deg_s = 0.05
    window.moon.goto_target()
    assert pump(app, 5, with_mount.is_slewing)
    window.moon.goto_target()
    window.mosaic.start()
    goto.panel.picked(*goto.at(60, 40))
    pump(app, 0.3)
    assert len(goto.sent) == 1 and goto.log().count("not while Go to moves the mount") == 3
    assert window.ctx.mosaic is None
    assert pump(app, 20, lambda: "Moon: at Plato" in goto.log())
    window.moon.goto_target()  # not solved again yet: from here it would be the old way once more
    assert len(goto.sent) == 1 and "not plate solved yet" in goto.log()


@pytest.mark.parametrize("what", ["Go to", "a calibration", "a mosaic"])
@pytest.mark.parametrize("held_by", ["lock-on", "a click"])
def test_lock_on_lets_go_before_something_else_moves_the_mount(app, window, goto, held_by, what):
    if held_by == "lock-on":
        goto.panel.lock_b.setChecked(True)
        lock = window.ctx.lock
        assert pump(app, 20, lambda: lock.state == "locked")
    else:
        goto.panel.picked(*goto.at(15, 5))
        lock = goto.panel._centring
        assert lock.active
    {"Go to": window.moon.goto_target, "a calibration": goto.panel.calibrate, "a mosaic": window.mosaic.start}[what]()
    assert not lock.active and window.ctx.lock is None and not goto.panel.lock_b.isChecked()
    assert goto.panel._centring is None and not goto.panel._reaiming
    goto.panel.stop_everything(wait=True)


@pytest.mark.parametrize("when", ["starting", "moving", "arrived"])
def test_stop_ends_a_go_to(app, window, goto, with_mount, when):
    """It said "at Plato", and went on to centre it as soon as the picture was solved."""
    window.ctx.sky.optics.goto_deg_s = 1.0 if when == "arrived" else 0.05
    if when == "starting":  # a slow link: the move begins after the stop
        go = with_mount.goto_offset
        with_mount.goto_offset = lambda *a: (time.sleep(0.6), go(*a))
    window.moon.goto_target()
    if when == "arrived":
        assert pump(app, 10, lambda: "Moon: at Plato" in goto.log())
    elif when == "moving":
        assert pump(app, 5, with_mount.is_slewing)
        pump(app, 0.5)
    _stop_button(window).click()
    if when == "starting":
        assert goto.sent == [] and pump(app, 5, lambda: goto.sent)
        pump(app, 0.2)
    assert not with_mount.is_slewing()
    n, at = len(goto.sent), window.ctx.sky.pointing()  # from the Moon: the mount follows it
    pump(app, 4)
    assert len(goto.sent) == n and np.hypot(*(window.ctx.sky.pointing() - at)) < 1.0
    assert ("Moon: stopped on the way to Plato" in goto.log()) == (when != "arrived")
    assert ("Moon: at Plato" in goto.log()) == (when == "arrived")
