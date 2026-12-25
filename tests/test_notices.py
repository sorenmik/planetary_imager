"""What fails in the background is told in the message list, in words that say what to do."""
import time

import pytest

from planetary_imager import config, notices
from planetary_imager.hardware.mount import MountError, PulseTimer


@pytest.fixture
def told():
    lines = []
    notices.show_with(lines.append)
    return lines


def _wait(until, seconds=40.0):
    end = time.monotonic() + seconds
    while not until() and time.monotonic() < end:
        time.sleep(0.01)
    return until()


def test_tell(monkeypatch):
    lines = []
    notices.tell("before the window")
    notices.show_with(lines.append)
    assert lines == ["⚠ before the window"]
    notices.tell("Go to refused")
    notices.tell("Go to refused")  # asked for twice: answered twice
    assert lines[1:] == ["⚠ Go to refused"] * 2
    for i in range(5):
        notices.tell(f"correction {i} refused", key="correction")
    assert lines[3:] == ["⚠ correction 0 refused"]
    monkeypatch.setattr(notices, "AGAIN_AFTER_S", 0.0)
    notices.tell("still refused", key="correction")
    assert lines[4:] == ["⚠ still refused"]
    notices.show_with(None)
    notices.tell("after the window")
    assert len(lines) == 5


def test_settings_that_cannot_be_saved(told, tmp_path, monkeypatch):
    config.check_saving()
    assert told == [] and list(config.SETTINGS_FILE.parent.iterdir()) == []  # it leaves nothing behind
    (tmp_path / "file").write_text("not a folder")
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "file" / "settings.json")
    config.check_saving()
    config.Settings().save()
    assert len(told) == 1 and "settings cannot be saved" in told[0]


def test_read_only_settings_are_noticed_at_the_start(told):
    config.Settings().save()
    text = config.SETTINGS_FILE.read_bytes()
    config.SETTINGS_FILE.chmod(0o444)
    try:
        try:
            open(config.SETTINGS_FILE, "r+").close()
            pytest.skip("this user may write to read-only files")
        except PermissionError:
            pass
        config.check_saving()
        assert len(told) == 1 and config.SETTINGS_FILE.read_bytes() == text
    finally:
        config.SETTINGS_FILE.chmod(0o644)


def test_damaged_settings(told):
    config.SETTINGS_FILE.parent.mkdir(parents=True)
    config.SETTINGS_FILE.write_text('{"focal_mm": 12')
    assert config.Settings.load().focal_mm == config.Settings().focal_mm
    assert len(told) == 1 and "settings could not be read" in told[0]


def test_frame_log_that_cannot_be_saved(told, cam, tmp_path, monkeypatch):
    from planetary_imager.capture import engine
    from planetary_imager.capture.frame_log import FrameLog

    def refuse(self, final=None):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(FrameLog, "close", refuse)
    eng = engine.CaptureEngine(cam)
    eng.start()
    try:
        done = []
        eng.start_recording(engine.RecordSpec(out_dir=str(tmp_path), max_frames=5, frame_log=True), on_done=done.append)
        assert _wait(lambda: done, 10)
    finally:
        eng.stop()
    assert done[0].error is None and done[0].path.exists()
    assert told == [f"⚠ The frame log (.csv) of {done[0].path.name} could not be saved: [Errno 13] Permission denied"]


@pytest.mark.parametrize("what", ["the .txt file", "a frame log that a virus scanner holds"])
def test_a_good_recording_is_not_called_failed(told, cam, tmp_path, monkeypatch, what):
    from pathlib import Path

    from planetary_imager.capture import engine, recording

    if what == "the .txt file":
        def refuse(path, info):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(recording, "write_sidecar", refuse)
    else:
        for name in ("replace", "unlink"):
            real = getattr(Path, name)

            def held(self, *a, _real=real, **k):
                if ".csv" in self.name:
                    raise PermissionError(13, "Permission denied")
                return _real(self, *a, **k)

            monkeypatch.setattr(Path, name, held)
    eng = engine.CaptureEngine(cam)
    eng.start()
    try:
        done = []
        eng.start_recording(engine.RecordSpec(out_dir=str(tmp_path), max_frames=5), on_done=done.append)
        assert _wait(lambda: done, 10)
    finally:
        eng.stop()
    r = done[0]
    assert r.error is None and r.frames == 5 and r.path.exists() and r.path.suffix == ".ser"
    assert len(told) == 1 and r.path.name in told[0]
    assert ("is fine, but its .txt file" if what == "the .txt file" else "The frame log (.csv)") in told[0]


def test_a_mosaic_that_cannot_record_ends(told, cam, tmp_path):
    """On a full disk it went through all its tiles without a picture, and said "mosaic complete"."""
    from types import SimpleNamespace

    from planetary_imager.capture.engine import CaptureEngine
    from planetary_imager.control.mosaic import MosaicRunner, MosaicSettings

    (tmp_path / "file").write_text("not a folder")
    eng = CaptureEngine(cam)
    eng.start()
    try:
        run = MosaicRunner(eng, None, 1.0, MosaicSettings(out_dir=str(tmp_path / "file" / "sub"), frames_per_tile=5))
        run.plan = SimpleNamespace(tiles=[None] * 4)
        tile = SimpleNamespace(index=2, row=1, col=0, file=None)
        with pytest.raises(RuntimeError, match="tile 3 could not be recorded: "):
            run._record(tile)
        # one that broke off has pictures: the mosaic goes on, but says so
        run.s.out_dir = str(tmp_path)
        start = eng.start_recording

        def breaks_off(spec, on_done):
            def end(r):
                r.error = "the camera sent nothing"
                on_done(r)
            start(spec, on_done=end)

        eng.start_recording = breaks_off
        run._record(tile)
    finally:
        eng.stop()
    assert told == ["⚠ The recording of mosaic tile 3 broke off after 5 frames: the camera sent nothing"]
    assert tile.file.endswith(".ser")


def test_moves_that_an_ascom_driver_refuses(told):
    from planetary_imager.hardware.ascom_common import AscomLikeMount

    class Driver(AscomLikeMount):
        product = "Test driver"

        def _call(self, name, *args):
            if name == "AbortSlew":
                self.aborted = True
            elif name == "SlewToCoordinates" and args[0] == 5.0:  # a long one, until it is stopped
                _wait(lambda: self.aborted)
                raise MountError("slew aborted")
            else:
                raise MountError("below the horizon" if name == "SlewToCoordinates" else "tracking is off")

    m = Driver()
    m.product, m.aborted = "Test driver", False
    m.can = {"CanSlew": True, "CanPulseGuide": True}
    for n in (1, 2):  # Go to, twice: an answer each time
        m.goto(1.0, 10.0)
        assert _wait(lambda: len(told) == n)
    assert told == ["⚠ Test driver did not carry out the GoTo: below the horizon"] * 2
    for _ in range(4):  # lock-on, every second: one line
        m._pulse(0, 100)
    assert _wait(lambda: len(told) == 3)
    m.goto(5.0, 10.0)
    m.abort()  # the user stops it: no news
    m._slew_thread.join(5)
    time.sleep(0.1)
    assert told[2:] == ["⚠ Test driver did not carry out a guiding correction: tracking is off"]


def test_a_move_that_may_not_have_ended(told):
    def no_answer():
        raise MountError("no answer")

    t = PulseTimer()
    for _ in range(3):
        t.start("ra", 1, no_answer)
        assert _wait(lambda: not t.active())
        time.sleep(0.05)
    assert len(told) == 1 and "switch off its power" in told[0]


def test_a_pulled_cable_is_an_error_of_the_mounts():
    """pyserial's own error went past every "except MountError": a GoTo's thread died of it."""
    import socket

    serial = pytest.importorskip("serial")
    from planetary_imager.hardware.transport import SerialTransport, TcpTransport

    class Pulled:
        timeout = 0.0

        def _gone(self, *a):
            raise serial.SerialException("ClearCommError failed (the device does not recognize the command)")

        write = read = reset_input_buffer = _gone

    t = SerialTransport.__new__(SerialTransport)
    t._s, t._port = Pulled(), "COM5"
    for call in (lambda: t.write(b"x"), lambda: t.read(1, 0.1), t.flush_input):
        with pytest.raises(MountError, match=r"the connection to the mount \(COM5\) is lost: ClearCommError"):
            call()
    with socket.create_server(("127.0.0.1", 0)) as srv:
        t = TcpTransport("127.0.0.1", srv.getsockname()[1])
        t.close()
        with pytest.raises(MountError, match="is lost"):
            t.write(b"x")
        with pytest.raises(MountError, match="is lost"):
            t.read(1, 0.1)


def test_sky_watcher_goto_and_tracking(told, monkeypatch):
    from planetary_imager.hardware.synscan import SkyWatcherMount

    def no_answer(*a):
        raise MountError("no answer")

    m = SkyWatcherMount(lambda: None)
    for name in ("_status", "_track", "_stop_wait"):
        monkeypatch.setattr(m, name, no_answer)
    m._goto_run(1.0, 10.0)
    assert len(told) == 1 and told[0].endswith("did not carry out the GoTo: no answer")
    m._abort.set()  # stopped by the user
    m._goto_run(1.0, 10.0)
    assert len(told) == 1
    m._resume_tracking()
    assert _wait(lambda: len(told) == 2) and "does not track again after the stop" in told[1]
