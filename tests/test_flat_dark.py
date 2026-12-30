"""Flats and darks: recorded with the settings of the pictures they are for, in the right light, and the camera is as it was
afterwards."""
import os
import time
from dataclasses import replace

import numpy as np
import pytest

from planetary_imager.capture.engine import CaptureEngine
from planetary_imager.capture.flat_dark import FlatDarkRun, Light, is_dark, taken_now
from planetary_imager.capture.recording import RecordSpec
from planetary_imager.hardware.camera import Frame, Roi
from planetary_imager.hardware.sim import sky as sim_sky
from planetary_imager.hardware.sim.camera import SimCamera
from planetary_imager.imaging.ser import SerReader

RNG = np.random.default_rng(5)


def wait(cond, seconds=30.0) -> bool:
    t = time.monotonic()
    while time.monotonic() - t < seconds and not cond():
        time.sleep(0.01)
    return cond()


# ------------------------------------------------------------------ looking at the light
def frame(level, bayer=None, dtype=np.uint8, noise=0.01):
    """level: a share of full scale, one number or a picture of them."""
    top = np.iinfo(dtype).max
    a = np.broadcast_to(np.asarray(level, float), (240, 320)) + noise * RNG.standard_normal((240, 320))
    return Frame((np.clip(a, 0, 1) * top).astype(dtype), Roi(0, 0, 320, 240), bayer, 0.0, 1, bit_depth=8 * dtype().itemsize)


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
def test_the_light_of_a_flat(dtype):
    light = Light.of([frame(0.55, dtype=dtype)] * 2)
    assert light.level == pytest.approx(0.55, abs=0.01) and light.factor() == pytest.approx(1, abs=0.03)
    assert light.structure < 0.005 and light.darkest > 0.95 and light.clipped == 0
    assert Light.of([frame(0.1)]).factor() == pytest.approx(5.5, rel=0.05)
    assert Light.of([frame(1.0)]).factor() < 0.5


def test_the_brightest_colour_counts():
    a = np.full((240, 320), 0.2)
    a[1::2, 1::2] = 0.55  # (blue)
    assert Light.of([frame(a, "RGGB")]).factor() == pytest.approx(1, abs=0.03)


def test_dark_corners_are_not_structure_but_craters_are():
    y, x = np.mgrid[-1:1:240j, -1:1:320j]
    corners = Light.of([frame(0.7 * (1 - 0.3 * (x * x + y * y)))])
    assert corners.structure < 0.01 and corners.darkest == pytest.approx(0.45, abs=0.08)
    assert corners.factor() == pytest.approx(0.55 / 0.56, abs=0.06)
    craters = 0.5 + 0.15 * np.sin(x * 9) * np.sin(y * 9)
    assert Light.of([frame(craters)]).structure > 0.1


def test_what_is_dark():
    assert is_dark(frame(0.0)) and is_dark(frame(0.03)) and is_dark(frame(0.05, "RGGB", np.uint16, noise=0.02))
    assert not is_dark(frame(0.4))  # the Moon fills the picture
    hot = frame(0.03, "RGGB")
    hot.data[RNG.integers(0, 240, 40), RNG.integers(0, 320, 40)] = 255
    assert is_dark(hot)
    planet = np.zeros((240, 320))
    planet[110:130, 150:170] = 0.1  # a small, dim one
    assert not is_dark(frame(planet)) and not is_dark(frame(planet, "GBRG"))
    assert not is_dark(frame(planet, "RGGB", np.uint16, noise=0.02))


# ------------------------------------------------------------------ the run
@pytest.fixture
def cloth(monkeypatch):
    """How bright the simulated cloth is: electrons a second."""
    return lambda v: monkeypatch.setattr(sim_sky, "CLOTH_FLUX", v)


@pytest.fixture
def setup(sky, tmp_path):
    """A running mono camera on Jupiter, with dust on its sensor: (engine, start a run)."""
    sky.optics.dust = True
    cam = SimCamera(sky, "ASI462MM", realtime=False)
    cam.open()
    eng = CaptureEngine(cam)
    cam.set_control("exposure", 1500)
    cam.set_control("gain", 120)
    eng.set_roi(Roi(600, 300, 640, 480), 16)
    eng.start()
    runs = []

    def start(kind, like=None, frames=30) -> FlatDarkRun:
        run = FlatDarkRun(eng, RecordSpec(out_dir=str(tmp_path), target="Moon", tag=kind, kind=kind, max_frames=frames,
                                          frame_log=False), like or taken_now(eng))
        runs.append(run)
        run.start()
        return run

    yield eng, start
    for r in runs:
        r.stop(wait=True)
    eng.stop()
    cam.close()


def settings(eng) -> tuple:
    c, st = eng.camera, eng.stabilizer.s
    return (c.roi, c.bit_depth, *(c.get_control(k) for k in ("exposure", "gain", "offset")), st.crop_enabled, st.roi_keeper,
            st.output)


def pixels(path) -> np.ndarray:
    with SerReader(path) as r:
        return np.mean([r.frame(i) for i in range(len(r))], axis=0)


def test_a_flat_shows_the_dust_where_it_was_in_the_recording(setup, sky):
    eng, start = setup
    like = replace(taken_now(eng), roi=Roi(200, 100, 640, 480), gain=60, exposure_us=1500, controls={"offset": 20})
    eng.stabilizer.s.crop_enabled = True
    before = settings(eng)
    sky.optics.front = "cloth"
    run = start("flat", like)
    assert wait(lambda: run.phase == "done") and run.error is None and not run.notes
    assert settings(eng) == before and eng.last_light is None and eng.recordings == 0
    r = run.result
    assert r.frames == 30 and r.path.name.endswith("-Moon-flat.ser")
    t = r.taken
    assert (t.roi, t.gain, t.bit_depth, t.moves, t.controls["offset"]) == (like.roi, 60, 16, 0, 20)
    flat = pixels(r.path) / 65535
    assert 0.45 < flat.mean() < 0.65
    dust = sim_sky._dust(1936, 1096)[100:580, 200:840]
    assert dust.min() < 0.85  # (there is some in this part)
    off = 20 * 4 * 16 / 65535  # (the offset, in 16 bits)
    seen = (flat - off) / (flat - off).mean()
    assert np.std(seen - dust / dust.mean()) < 0.006
    assert "Kind=flat" in r.path.with_suffix(".txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("flux, says", [(100.0, "too dark"), (5e9, "too bright")])
def test_too_little_and_too_much_light(setup, sky, cloth, flux, says):
    eng, start = setup
    cloth(flux)
    sky.optics.front = "cloth"
    before = settings(eng)
    run = start("flat")
    assert wait(lambda: run.phase == "done", 60) and says in run.error and run.result is None
    assert settings(eng) == before


def test_no_flat_of_the_object_itself(setup):
    eng, start = setup
    run = start("flat")
    assert wait(lambda: run.phase == "done", 60) and "no evenly lit surface" in run.error


def test_the_bare_moon_is_no_flat(setup, sky, tmp_path):
    """It recorded 3.2 GB of it, and warned afterwards."""
    from planetary_imager.lunar import maps

    if not maps.available():
        pytest.skip("Moon maps not downloaded: the made-up Moon is too smooth")
    eng, _ = setup
    sky.set_moon_lit(1.0, 90.0)
    sky.set_scene("moon")
    spec = RecordSpec(out_dir=str(tmp_path), target="Moon", tag="flat", kind="flat", max_frames=20, frame_log=False)
    n = eng.frames
    assert wait(lambda: eng.frames > n + 5, 60)
    for sure in (False, True):  # (the second time the user has said that it is one)
        run = FlatDarkRun(eng, spec, taken_now(eng), uneven_ok=sure)
        run.start()
        assert wait(lambda: run.phase == "done", 60)
        if not sure:
            assert "uneven in detail" in run.error and run.uneven and run.result is None and not list(tmp_path.rglob("*.ser"))
        else:
            assert run.error is None and run.result.frames == 20 and any("uneven" in x for x in run.notes)


def test_a_flickering_lamp_is_told(setup, sky, monkeypatch):
    eng, start = setup
    sky.optics.front = "cloth"
    render, n = sky.render, iter(range(10**9))

    def flicker(*a):
        monkeypatch.setattr(sim_sky, "CLOTH_FLUX", 6e5 * (1.1 if next(n) % 2 else 0.9))
        return render(*a)

    monkeypatch.setattr(sky, "render", flicker)
    run = start("flat")
    assert wait(lambda: run.phase == "done", 60) and run.error is None and run.result.frames == 30
    assert any("flickers" in x for x in run.notes)


def test_a_dark_waits_for_the_lid(setup, sky):
    eng, start = setup
    like = replace(taken_now(eng), exposure_us=4000)
    before = settings(eng)
    run = start("dark", like)
    assert wait(lambda: run.phase == "covering")
    time.sleep(1.5)
    assert run.phase == "covering" and not eng.recording
    sky.optics.front = "lid"
    assert wait(lambda: run.phase == "done") and run.error is None
    assert run.result.frames == 30 and run.result.taken.exposure_us == 4000 and settings(eng) == before
    assert pixels(run.result.path).max() < 0.05 * 65535


def test_a_dark_can_be_started_by_hand_and_stopped(setup):
    eng, start = setup
    before = settings(eng)
    run = start("dark", frames=10**6)
    assert wait(lambda: run.phase == "covering")
    run.go()
    assert wait(lambda: eng.record_status().get("frames", 0) > 5)
    run.stop(wait=True)
    assert run.stopped and run.error is None and run.result.frames > 5 and run.result.path.exists()  # (kept)
    assert settings(eng) == before


def test_stopped_before_it_records_there_is_no_file(setup, tmp_path):
    eng, start = setup
    before = settings(eng)
    run = start("dark")
    assert wait(lambda: run.phase == "covering")
    run.stop(wait=True)
    assert run.phase == "done" and run.stopped and run.result is None and run.error is None
    assert settings(eng) == before and not list(tmp_path.rglob("*.ser*"))


def test_the_preview_is_stopped_meanwhile(setup):
    eng, start = setup
    run = start("dark")
    assert wait(lambda: run.phase == "covering")
    eng.stop()
    assert wait(lambda: run.phase == "done") and "preview" in run.error


def test_a_recording_says_whether_its_image_area_moved(setup, tmp_path):
    eng, _ = setup
    eng.stabilizer.s.roi_keeper = False
    for moves in (0, 3):
        eng.start_recording(RecordSpec(out_dir=str(tmp_path), max_frames=None))
        for i in range(moves):
            n = eng.record_status()["frames"]
            assert wait(lambda: eng.record_status()["frames"] > n + 3)  # noqa: B023
            eng.call(eng.camera.move_roi, 600 + 8 * (i + 1), 300)
        n = eng.record_status()["frames"]
        assert wait(lambda: eng.record_status()["frames"] > n + 5)  # noqa: B023
        r = eng.stop_recording()
        assert r.taken.moves == moves and r.taken.roi.x == 600
        assert f"ROIMoves={moves}\n" in r.path.with_suffix(".txt").read_text(encoding="utf-8")
        assert eng.last_light[1] is r


# ------------------------------------------------------------------ in the window
pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def pump(app, seconds, until=lambda: False):
    end = time.time() + seconds
    while time.time() < end and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


@pytest.fixture
def window(app, tmp_path):
    """The program with the simulated camera on Jupiter, the Flats and darks tab in front."""
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    w = MainWindow(Settings(out_dir=str(tmp_path / "out"), lookback_s=0.0, flat_dark_frames=20))
    w.show()
    w.cam_combo.setCurrentText("Simulator ASI120MC")
    w.cam_btn.setChecked(True)
    assert pump(app, 60, lambda: w.ctx.engine.frames > 0 and not w.capture._ae_once)
    w.capture.target.setText("Jupiter")
    w.tabs.setCurrentWidget(w._scroll[w.flats])
    w.sequence.frames.setValue(20)
    yield w
    w.close()
    pump(app, 0.1)


def record(app, w) -> None:
    n = len(w.ctx.sequencer.results) if w.ctx.sequencer.active else 0
    w.rec_btn.click()
    assert pump(app, 30, lambda: w.ctx.engine.recording or len(w.ctx.sequencer.results) > n)
    assert pump(app, 30, lambda: not w.busy())
    pump(app, 0.6)


def shown(w) -> tuple:
    c = w.ctx.camera
    return w.capture.exp.value(), w.capture.gain.value(), c.get_control("exposure"), c.get_control("gain"), c.roi


def test_a_flat_for_the_last_recording(app, window, tmp_path):
    w, p = window, window.flats
    assert "Nothing recorded yet" in p.match.text()
    p.flat_b.click()
    assert "Record the object first" in p.status.text() and w.ctx.flat_dark is None
    p.still.setChecked(True)
    assert not w.capture.keeper.isChecked() and not w.capture.crop.isChecked()
    record(app, w)
    light = w.ctx.engine.last_light[1]
    assert light.path.name in p.match.text() and "⚠" not in p.match.text()
    remembered = [dict(m) for m in w.ctx.settings.object_settings]
    # another exposure and another object since: the flat is for that recording all the same
    w.capture.gain.setValue(w.capture.gain.value() + 40)
    w.capture.target.setText("Something else")
    before = shown(w)
    w.simulator.front.setCurrentIndex(w.simulator.front.findData("cloth"))
    pump(app, 0.3)
    p.flat_b.click()
    assert w.busy() and w.rec_btn.text() == "■ Stop" and "flat" in w._still_recording()
    assert not w.capture.exp.isEnabled() and not w.exposure_bar.auto_b.isEnabled() and p.stop_b.isEnabled()
    w.sequence.start()
    assert not w.ctx.sequencer.active  # (one at a time)
    assert pump(app, 40, lambda: w.ctx.flat_dark is None)
    path, = (tmp_path / "out").rglob("*-flat.ser")
    assert path.parent == light.path.parent and path.name.endswith("-Jupiter-flat.ser")
    txt = path.with_suffix(".txt").read_text(encoding="utf-8")
    assert f"MadeFor={light.path.name}" in txt and f"Gain={light.taken.gain}\n" in txt
    assert path.name in p.status.text() and "Take the cloth off" in p.status.text()
    pump(app, 0.7)
    assert shown(w) == before and w.rec_btn.text() == "● Record" and w.capture.exp.isEnabled()
    assert [dict(m) for m in w.ctx.settings.object_settings] == remembered  # (its exposure is not Jupiter's)
    assert w.ctx.engine.last_light[1] is light  # a dark can follow


def test_the_filter_in_the_files_and_for_the_flat(app, window, tmp_path):
    w, p, box = window, window.flats, window.capture.filter
    assert box.currentText() == "" and w.capture.filter_name() == ""
    sim = w.simulator.filter
    sim.setCurrentIndex(sim.findData("R"))  # (the simulated camera knows its filter)
    assert box.currentText() == "R"
    record(app, w)
    light = w.ctx.engine.last_light[1].path
    assert light.name.endswith("-Jupiter-R.ser") and light.parent.parent.name == "Jupiter"
    assert "\nFilter=R\n" in light.with_suffix(".txt").read_text(encoding="utf-8")
    assert "Recording through the filter R: " in w.logbox.toPlainText()
    w.simulator.front.setCurrentIndex(w.simulator.front.findData("cloth"))
    box.setCurrentText(" G ")
    p.flat_b.click()
    assert w.ctx.flat_dark is None and "through the filter R, and now the Capture tab says through the filter G" in p.status.text()
    box.setCurrentText("R")
    p.flat_b.click()
    assert not box.isEnabled() and pump(app, 40, lambda: w.ctx.flat_dark is None) and box.isEnabled()
    path, = (tmp_path / "out").rglob("*-R-flat.ser")
    assert "\nFilter=R\n" in path.with_suffix(".txt").read_text(encoding="utf-8")
    w.capture.store_settings(w.ctx.settings)
    assert "R" not in (w.ctx.settings.target, getattr(w.ctx.settings, "filter", ""))  # (empty after the next start)
    w.capture.simulated_filter(None)  # a real camera is connected
    assert w.capture.filter_name() == ""
    box.setCurrentText("Baader 685")
    w.capture.simulated_filter(None)  # ... again: what the user chose stays
    assert w.capture.record_spec(10, None, "flat").ending == "Baader 685-flat"


def test_an_uneven_flat_wants_a_second_press(app, window, monkeypatch):
    from planetary_imager.capture import flat_dark

    w, p = window, window.flats
    record(app, w)
    w.simulator.front.setCurrentIndex(w.simulator.front.findData("cloth"))
    pump(app, 0.3)
    monkeypatch.setattr(flat_dark, "FLAT_STRUCTURE", -1.0)
    p.flat_b.click()
    assert pump(app, 40, lambda: w.ctx.flat_dark is None)
    assert "press Record flat once more" in p.status.text() and "Saved" not in p.status.text()
    p.flat_b.click()
    assert pump(app, 40, lambda: w.ctx.flat_dark is None) and "-flat.ser" in p.status.text()


def test_a_dark_in_the_window(app, window, tmp_path):
    w, p = window, window.flats
    p.made_for.setCurrentIndex(p.made_for.findData("now"))
    assert "gain" in p.match.text()
    p.dark_b.click()
    assert pump(app, 20, lambda: p.dark_b.text() == "It is covered: record now")
    assert "Put the lid on" in p.status.text() and w.record_bar.now().text.startswith("Dark: put the lid on")
    w.simulator.front.setCurrentIndex(w.simulator.front.findData("lid"))
    assert pump(app, 40, lambda: w.ctx.flat_dark is None)
    path, = (tmp_path / "out").rglob("*-Jupiter-dark.ser")
    assert "Take the lid off" in p.status.text() and p.dark_b.text() == "Record dark"
    assert w.record_bar.now().text.startswith("✓ Saved a dark: 20 frames")


def test_the_record_button_and_its_key_stop_it(app, window, tmp_path):
    w, p = window, window.flats
    p.made_for.setCurrentIndex(1)
    p.dark_b.click()
    assert pump(app, 20, lambda: p.dark_b.text() == "It is covered: record now")
    w.rec_btn.click()
    assert pump(app, 20, lambda: w.ctx.flat_dark is None)
    assert "Stopped: nothing was recorded." in p.status.text() and w.rec_btn.text() == "● Record"
    assert not w.busy() and not list((tmp_path / "out").rglob("*.ser*"))


@pytest.mark.parametrize("how", ["preview", "camera", "close"])
def test_the_flats_exposure_does_not_stay(app, window, how):
    """The preview or the camera is stopped, or the program closed, while a flat is made."""
    w, p = window, window.flats
    ms = w.capture.exp.value()
    p.made_for.setCurrentIndex(1)
    p.frames.setValue(10000)
    w.simulator.front.setCurrentIndex(w.simulator.front.findData("cloth"))
    p.flat_b.click()
    assert pump(app, 30, lambda: w.ctx.engine.recording and w.capture.exp.value() != ms)
    {"preview": lambda: w.preview_btn.click(), "camera": lambda: w.cam_btn.click(), "close": w.close}[how]()
    assert w.ctx.flat_dark is None
    pump(app, 0.3)
    w.save_settings()
    assert w.capture.exp.value() == ms and w.ctx.settings.exposure_ms == ms


def test_a_moved_image_area_is_told(app, window):
    w, p = window, window.flats
    assert "Move ROI to follow planet" in p.still_why.text() and not p.still.isChecked()
    w.ctx.engine.start_recording(w.capture.record_spec(None, None))
    assert wait(lambda: w.ctx.engine.record_status().get("frames", 0) > 3)
    r = w.ctx.camera.roi
    w.ctx.engine.call(w.ctx.camera.move_roi, r.x + 40, r.y)
    n = w.ctx.engine.record_status()["frames"]
    assert wait(lambda: w.ctx.engine.record_status()["frames"] > n + 5)
    w.ctx.engine.stop_recording()
    pump(app, 0.7)
    assert "⚠ Its image area moved on the sensor" in p.match.text()
    # the box takes both away, and brings back what was on
    w.capture.crop.setChecked(True)
    p.on_tick()
    assert not p.still.isChecked() and "Software stabilise" in p.still_why.text()
    p.still.setChecked(True)
    assert not w.capture.crop.isChecked() and not w.ctx.engine.stabilizer.s.roi_keeper and "✓" in p.still_why.text()
    p.still.setChecked(False)
    assert w.capture.crop.isChecked() and w.capture.keeper.isChecked()


def test_the_howto_is_about_the_object(app, window):
    w, p = window, window.flats
    assert "Flat:" in p.howto.text() and "solar filter" not in p.howto.text()
    w.capture.set_body("sun")
    p.on_tick()
    assert "leave the solar filter on" in p.howto.text()
    w.capture.set_body("moon")
    p.on_tick()
    assert "Flat for the Moon" in p.howto.text()


def test_the_number_of_frames_is_kept(app, window):
    window.flats.frames.setValue(300)
    window.save_settings()
    assert window.ctx.settings.flat_dark_frames == 300


def test_the_simulated_dust_stays_on_the_sensor(sky):
    """... whatever part of it is read, and at any binning; without it nothing changes."""
    cam = SimCamera(sky, "ASI462MM", realtime=False)
    cam.open()
    cam.set_control("exposure", 5000)
    cam.set_control("gain", 0)
    cam.start()
    o = sky.optics
    o.front = "cloth"

    def look(roi):
        cam.set_roi(roi, 16)
        return np.mean([cam.read_frame().data for _ in range(20)], axis=0)

    assert np.std(look(Roi(200, 100, 640, 480))) / 65535 < 0.004
    o.dust = True
    a, b = look(Roi(200, 100, 640, 480)), look(Roi(240, 130, 640, 480))
    assert np.std(a[30:, 40:] - b[:-30, :-40]) < 0.25 * np.std(a)
    cam.set_control("exposure", 1250)  # (four pixels in one)
    half = look(Roi(100, 50, 320, 240, 2))
    assert np.corrcoef(half.ravel(), a[::2, ::2].ravel())[0, 1] > 0.9
    cam.close()
