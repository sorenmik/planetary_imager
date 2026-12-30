"""Every object comes back the way it was last recorded with this camera and telescope."""
import datetime as dt
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from planetary_imager.capture.object_memory import ObjectMemory, recall, remember, same_optics  # noqa: E402

F10 = (2500.0, 254.0)
F20 = (5000.0, 254.0)


def mem(body="jupiter", camera="zwo:1", optics=F10, exposure=5.0, gain=300, size="640x480", **kw):
    return ObjectMemory(camera, body, *optics, exposure_ms=exposure, gain=gain, roi_size=size, **kw)


# ---------------------------------------------------------------------- the memories
def test_one_memory_per_object_camera_and_telescope():
    m = []
    for new in (mem(), mem("saturn", exposure=15), mem(camera="zwo:2", gain=90), mem(optics=F20, gain=400)):
        assert remember(m, new)
    assert recall(m, "zwo:1", "jupiter", F10).gain == 300
    assert recall(m, "zwo:1", "saturn", F10).exposure_ms == 15
    assert recall(m, "zwo:2", "jupiter", F10).gain == 90
    assert recall(m, "zwo:1", "jupiter", F20).gain == 400
    assert recall(m, "zwo:1", "mars", F10) is None and recall(m, "zwo:3", "jupiter", F10) is None
    assert remember(m, mem(gain=310)) and len(m) == 4  # the new one instead of the old one
    assert recall(m, "zwo:1", "jupiter", F10).gain == 310
    assert not remember(m, mem(gain=310))  # nothing new


def test_a_corrected_barlow_is_the_same_telescope_and_another_one_is_not():
    assert same_optics(F20, (5175.0, 254.0)) and not same_optics(F10, F20) and not same_optics(F10, (2500.0, 100.0))
    assert not same_optics(F10, (2500.0, 0.0))
    m = []
    remember(m, mem(optics=F20))
    remember(m, mem(optics=(5175.0, 254.0), gain=350))
    assert len(m) == 1 and recall(m, "zwo:1", "jupiter", F20).gain == 350


def test_with_a_new_telescope_the_newest_memory_is_the_start():
    m = []
    remember(m, mem(gain=300))
    remember(m, mem(optics=F20, gain=400))
    new = recall(m, "zwo:1", "jupiter", (1250.0, 254.0))
    assert new.gain == 400 and not same_optics(new.optics, (1250.0, 254.0))


def test_a_memory_that_cannot_be_read_is_passed_over():
    m = ["?", None, {"camera": "zwo:1", "body": "jupiter"}, {**vars(mem()), "exposure_ms": "long"}]
    assert recall(m, "zwo:1", "jupiter", F10) is None
    remember(m, mem())
    m[-1]["filter"] = "R"  # (a newer version's)
    assert recall(m, "zwo:1", "jupiter", F10).gain == 300


def test_what_the_message_says():
    today = dt.date(2026, 12, 25)
    m = mem(date="2026-12-12")
    assert m.text() + m.when(today) == "5 ms, gain 300, 640x480 on 12 December"
    m = mem(gain=None, size="Full", binning=2, bit_depth=16, exposure=0.25, date="2025-12-12")
    assert m.text() + m.when(today) == "0.25 ms, full sensor, bin 2, 16 bit on 12 December 2025"
    assert mem(date="yesterday").when(today) == ""


# ---------------------------------------------------------------------- in the window
@pytest.fixture
def app():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def pump(app, until, patience=40.0):
    t = time.time()
    while time.time() - t < patience and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


@pytest.fixture
def make(app, tmp_path):
    """make(settings=None, camera=...): a window with that simulated camera, showing Jupiter."""
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    windows = []

    def new(settings=None, camera="Simulator ASI178MC"):
        s = settings or Settings(out_dir=str(tmp_path / "out"), lookback_s=0.0, max_seconds=60, seconds_auto=False,
                                 target_body="jupiter")
        w = MainWindow(s, mode=None)
        windows.append(w)
        connect(app, w, camera)
        return w

    yield new
    for w in windows:
        w.close()


def connect(app, w, camera):
    w.cam_btn.setChecked(False)
    w.cam_combo.setCurrentText(camera)
    w.cam_btn.setChecked(True)
    assert pump(app, lambda: w.ctx.engine.frames > 0 and not w.capture._ae_once)


def pick(app, w, body):
    """As from the list in the toolbar; the simulator's Auto once has ended."""
    cp = w.capture
    cp.body.setCurrentIndex(cp.body.findData(body))
    cp._body_picked()
    assert pump(app, lambda: not cp._ae_once)


def use(cp, exposure, gain, size):
    cp.exp.setValue(exposure)
    cp.gain.setValue(gain)
    cp.roi_combo.setCurrentText(size)
    cp._size_picked()


def record(app, w, while_recording=lambda: None):
    n = w.ctx.engine.recordings
    w.rec_btn.click()
    assert pump(app, lambda: w.ctx.engine.recordings > n and w.ctx.engine.recording)
    while_recording()
    w.rec_btn.click()
    assert pump(app, lambda: not w.ctx.sequencer.active and not w.ctx.engine.recording and w.capture.exp.isEnabled())


def camera_has(w):
    cam = w.ctx.camera
    return cam.get_control("exposure") / 1000, cam.get_control("gain"), f"{cam.roi.w}x{cam.roi.h}"


def test_an_object_comes_back_as_it_was_recorded(app, make):
    from planetary_imager.config import Settings

    w = make()
    cp = w.capture
    use(cp, 5, 300, "640x480")
    record(app, w)
    pick(app, w, "saturn")  # for the first time: nothing to remember
    assert "Saturn: " not in w.logbox.toPlainText()
    use(cp, 15, 380, "480x480")
    record(app, w)
    use(cp, 500, 500, "Full")  # looking for the planet: not recorded, not remembered
    pick(app, w, "jupiter")
    assert camera_has(w) == (5, 300, "640x480") and cp.applied_roi == ("640x480", 1)
    assert (cp.exp.value(), cp.gain.value()) == (5, 300)
    today = dt.date.today()
    assert f"Jupiter: 5 ms, gain 300, 640x480, as recorded on {today.day} {today:%B}" in w.logbox.toPlainText()
    pick(app, w, "saturn")
    assert camera_has(w) == (15, 380, "480x480")
    pick(app, w, "")  # Generic can be anything
    use(cp, 1, 100, "320x240")
    record(app, w)
    assert len(Settings.load().object_settings) == 2  # saved at once
    w.close()
    w = make(Settings.load())  # (the simulator shows Saturn)
    assert w.capture.body_key() == "saturn" and camera_has(w) == (15, 380, "480x480")


def test_an_empty_picture_changes_and_leaves_nothing(app, make):
    """With the planet behind clouds Continuous went to the highest gain, and a recording made that Jupiter's own."""
    w = make()
    cp, sky = w.capture, w.ctx.sky
    use(cp, 5, 120, "640x480")
    cp.ae_cont.setChecked(True)
    assert pump(app, lambda: cp._ae is not None and cp._ae.converged)
    clear = camera_has(w)
    sky.optics.clouds_pct = 100.0
    assert pump(app, lambda: "the object is not seen in the picture any more" in w.logbox.toPlainText())
    assert camera_has(w) == clear and "the object is not seen any more" in cp.ae_status.text()
    n = w.ctx.engine.frames
    record(app, w, lambda: pump(app, lambda: w.ctx.engine.frames > n + 20))
    pump(app, lambda: False, 0.5)
    assert w.ctx.settings.object_settings == []
    sky.optics.clouds_pct = 0.0
    assert pump(app, lambda: cp._ae is not None and cp._ae.converged)
    cp.ae_cont.setChecked(False)
    record(app, w)
    assert [m["gain"] for m in w.ctx.settings.object_settings] == [cp.gain.value()]
    # asked for once it searches, up to the highest gain, and says that there is nothing
    sky.optics.clouds_pct = 100.0
    assert pump(app, lambda: "object" not in w.ctx.engine.latest().meta)
    cp._ae_start_once()
    assert pump(app, lambda: not cp._ae_once)
    assert cp.gain.value() == cp.gain.maximum() and "nothing is seen in the picture" in cp.ae_status.text()
    assert cp.nothing_seen() and pump(app, lambda: False, 1.0) is not True and not cp._ae_once  # (nothing: it waits)
    n = w.logbox.toPlainText().count("what comes into it now is white")
    record(app, w)
    assert n == 0 and w.logbox.toPlainText().count("what comes into it now is white") == 1
    # ... and goes on by itself when the planet is back
    sky.optics.clouds_pct = 0.0
    assert pump(app, lambda: "there is something in the picture now" in w.logbox.toPlainText())
    assert pump(app, lambda: not cp._ae_once) and cp.gain.value() < cp.gain.maximum() and not cp.nothing_seen()
    assert "converged" in cp.ae_status.text()
    # not when the user has set something else meanwhile
    sky.optics.clouds_pct = 100.0
    assert pump(app, lambda: "object" not in w.ctx.engine.latest().meta)
    cp._ae_start_once()
    assert pump(app, lambda: not cp._ae_once) and cp.nothing_seen()
    cp.gain.setValue(100)
    sky.optics.clouds_pct = 0.0
    assert not cp.nothing_seen()
    pump(app, lambda: False, 1.0)
    assert cp.gain.value() == 100 and not cp._ae_once


def test_with_a_barlow_it_is_another_memory(app, make):
    w = make()
    cp, barlow = w.capture, w.setup.barlow
    cp._optics_timer.setInterval(50)
    use(cp, 5, 300, "640x480")
    record(app, w)
    use(cp, 6, 310, "640x480")
    barlow.setValue(2.0)
    assert pump(app, lambda: "Jupiter: not recorded at 5000 mm f/19.7 yet" in w.logbox.toPlainText())
    assert camera_has(w) == (6, 310, "640x480")  # what is set now is the best start
    use(cp, 10, 400, "1024x768")
    record(app, w)
    barlow.setValue(1.0)
    assert pump(app, lambda: camera_has(w) == (5, 300, "640x480"))
    barlow.setValue(2.07)  # (measured)
    assert pump(app, lambda: camera_has(w) == (10, 400, "1024x768"))
    pick(app, w, "mars")
    barlow.setValue(0.5)
    pick(app, w, "jupiter")  # only recorded with other telescopes: a start (the simulator goes on with Auto once)
    log = w.logbox.toPlainText()
    assert "at 5000 mm f/19.7 (now 1250 mm f/4.9). Press Auto once and check the image size" in log
    assert not cp._as_recorded and cp.applied_roi == ("1024x768", 1)


def test_a_measured_barlow_factor_changes_no_settings(app, make):
    from types import SimpleNamespace

    w = make()
    cp, st = w.capture, w.setup
    cp._optics_timer.setInterval(50)
    use(cp, 5, 300, "640x480")
    record(app, w)
    st._measured = (3000.0, SimpleNamespace(how="on Jupiter", factor=1.2, uncertainty=0.01))
    st._use_measured()
    assert w.ctx.settings.barlow == 1.2 and not cp._optics_timer.isActive()
    cp._optics_settled()
    assert "not recorded at" not in w.logbox.toPlainText() and camera_has(w) == (5, 300, "640x480")


def test_the_object_cannot_change_while_recording(app, make):
    """A file named Saturn also had Mars in it."""
    w = make()
    cp, scene = w.capture, w.simulator.scene
    pick(app, w, "saturn")
    use(cp, 15, 380, "480x480")
    lists = (cp.body, cp.target, scene)

    def pick_another():
        cp.body.setCurrentIndex(cp.body.findData("mars"))  # (at once, before the list is greyed out)
        cp._body_picked()
        scene.setCurrentText("jupiter")
        assert (cp.body_key(), cp.target.text(), scene.currentText()) == ("saturn", "Saturn", "saturn")
        assert w.ctx.sky.scene_name == "saturn" and camera_has(w) == (15, 380, "480x480")
        text = w.logbox.toPlainText()
        assert "Object not changed: not while recording" in text and "Scene not changed: not while recording" in text
        assert pump(app, lambda: not any(x.isEnabled() for x in lists))

    record(app, w, pick_another)
    assert pump(app, lambda: all(x.isEnabled() for x in lists))
    # nor between two captures of a sequence: the next one is named after the same object
    seq = w.sequence
    seq.frames.setValue(3)
    seq.repeat.setValue(2)
    seq.interval.setValue(1)
    seq.start()
    assert pump(app, lambda: w.ctx.sequencer.state == "waiting")
    assert cp.exp.isEnabled() or pump(app, cp.exp.isEnabled)
    cp.set_body("mars")
    assert cp.body_key() == "saturn" and "not between the captures" in w.logbox.toPlainText()
    w.ctx.sequencer.stop()
    pick(app, w, "mars")
    assert cp.body_key() == "mars" and w.ctx.sky.scene_name == "mars"


def test_each_camera_has_its_own_values(app, make):
    w = make()
    cp, s = w.capture, w.ctx.settings
    cp.offset.setValue(33)
    use(cp, 5, 300, "640x480")
    record(app, w)
    s.camera_choice = "zwo:ASI120MM"  # (chosen in Camera setup, not connected)
    connect(app, w, "Simulator ASI120MC")
    assert "zwo:ASI120MM" not in s.camera_settings
    assert w.ctx.camera.get_control("offset") == 10  # this camera's own
    assert "Jupiter: " not in w.logbox.toPlainText()
    cp.offset.setValue(44)
    connect(app, w, "Simulator ASI178MC")
    assert w.ctx.camera.get_control("offset") == 33 and camera_has(w) == (5, 300, "640x480")
    assert s.camera_settings["sim:ASI120MC"]["offset"] == 44


def test_a_fixed_exposure_ends_when_another_one_is_loaded(app, make):
    w = make()
    cp = w.capture
    use(cp, 5, 300, "640x480")
    record(app, w)
    cp.exp.setValue(8)
    cp.set_exposure_fixed(True)
    connect(app, w, "Simulator ASI178MC")
    assert camera_has(w)[0] == 5 and not cp.exposure_fixed()


def test_a_moon_mosaic_is_the_moons(app, make):
    from types import SimpleNamespace

    w = make()
    cp = w.capture
    use(cp, 3, 120, "Full")
    w.ctx.mosaic, was = SimpleNamespace(active=True), w.ctx.mosaic
    w.ctx.engine.recordings += 1  # (a tile)
    cp._note_recording()
    w.ctx.mosaic = was
    assert [(m["body"], m["gain"], m["roi_size"]) for m in w.ctx.settings.object_settings] == [("moon", 120, "Full")]


def test_the_full_sensor_of_a_mosaic_is_not_remembered(app, make):
    """It is the mosaic's own choice: with no size picked yet it became the Moon's."""
    from types import SimpleNamespace

    w = make()
    cp, cam = w.capture, w.ctx.camera
    before, full = cam.roi, cam.full_roi(1)
    assert cp.applied_roi is None and (before.w, before.h) != (full.w, full.h)
    w.mosaic._restore = (before, 8, False, False, None)
    w.ctx.engine.set_roi(full)
    n = w.ctx.engine.frames
    assert pump(app, lambda: w.ctx.engine.frames > n + 2)
    w.ctx.mosaic, was = SimpleNamespace(active=True), w.ctx.mosaic
    w.ctx.engine.recordings += 1  # (a tile)
    cp._note_recording()
    w.ctx.mosaic, w.mosaic._restore = was, None
    assert [(m["body"], m["roi_size"]) for m in w.ctx.settings.object_settings] == [("moon", f"{before.w}x{before.h}")]
