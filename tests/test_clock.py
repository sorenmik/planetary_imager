"""The computer clock's check against an internet time server (SNTP), with a local fake server."""
import socket
import struct
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from planetary_imager import clock


class FakeNtpServer:
    """Answers SNTP requests on 127.0.0.1 with a clock `skew` seconds ahead of the computer's."""

    def __init__(self, skew: float = 0.0, stratum: int = 2, mode: int = 4, echo: bool = True) -> None:
        self.skew, self.stratum, self.mode, self.echo = skew, stratum, mode, echo
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.requests: list[bytes] = []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self.sock.recvfrom(512)
            except OSError:
                continue
            self.requests.append(data)
            t2 = time.time() + self.skew
            origin = data[40:48] if self.echo else bytes(8)
            reply = bytes([(4 << 3) | self.mode, self.stratum, 6, 0xEC]) + bytes(20) + origin \
                + clock.to_ntp(t2) + clock.to_ntp(time.time() + self.skew)
            self.sock.sendto(reply, addr)

    def close(self) -> None:
        self._stop.set()
        self._t.join(1)
        self.sock.close()


@pytest.fixture
def server():
    made = []

    def make(**kw):
        s = FakeNtpServer(**kw)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


def test_ntp_timestamps_round_trip():
    t = 1797000000.123456
    assert abs(clock.from_ntp(clock.to_ntp(t)) - t) < 1e-6
    assert clock.request(t)[0] == 0x23 and len(clock.request(t)) == 48  # version 4, client


@pytest.mark.parametrize("skew", [0.0, 2.5, -7200.0])
def test_measures_a_clock_that_is_slow_or_fast(server, skew):
    s = server(skew=skew)
    c = clock.check(("127.0.0.1",), port=s.port, samples=3)
    # the server's time is ahead by `skew`: the computer's clock is slow by as much
    assert abs(c.error_s + skew) < 0.02 and c.server == "127.0.0.1"
    assert 0 <= c.uncertainty_s < 0.05
    assert c.is_off == (abs(skew) >= clock.WARN_S)
    assert len(s.requests) == 3


def test_text():
    assert clock.ClockCheck(-2.5, 0.01, "x", 0).text() == "2.50 s slow"
    assert clock.ClockCheck(75.0, 0.01, "x", 0).text() == "75 s fast"
    assert clock.ClockCheck(-7200.0, 0.01, "x", 0).text() == "2.0 h slow"
    assert clock.ClockCheck(0.004, 0.02, "x", 0).text().startswith("right")


@pytest.mark.parametrize("kw, why", [({"stratum": 0}, "not synchronised"), ({"mode": 3}, "mode"),
                                     ({"echo": False}, "another request")])
def test_bad_answers_are_refused(kw, why):
    sent = clock.request(time.time())
    reply = bytes([(4 << 3) | kw.get("mode", 4), kw.get("stratum", 2), 6, 0]) + bytes(20) \
        + (sent[40:48] if kw.get("echo", True) else bytes(8)) + clock.to_ntp(time.time()) * 2
    with pytest.raises(ValueError, match=why):
        clock.parse(reply, sent, time.time())
    with pytest.raises(ValueError, match="short"):
        clock.parse(reply[:40], sent, time.time())


def test_a_server_that_does_not_answer_well_gives_an_error(server):
    s = server(stratum=0)  # "kiss of death": not synchronised
    with pytest.raises(OSError, match="no time server answered"):
        clock.check(("127.0.0.1",), port=s.port, samples=1, timeout=0.5)


def test_no_network_in_tests():
    with pytest.raises(OSError):
        clock.check(("pool.ntp.org",), samples=1)


def test_recording_times_are_corrected(cam, tmp_path):
    """With a correction, the SER timestamps, the file name and the .txt file are shifted by it."""
    from planetary_imager.capture.engine import CaptureEngine, RecordSpec
    from planetary_imager.imaging.ser import SerReader

    eng = CaptureEngine(cam)
    eng.start()
    try:
        t0 = time.time()
        eng.start_recording(RecordSpec(out_dir=str(tmp_path), max_frames=5, time_correction_s=-3600.0,
                                       extra={"ClockError_s": "+3600.000"}))
        while eng.recording and time.time() - t0 < 20:
            time.sleep(0.05)
        res = eng.last_result
    finally:
        eng.stop()
    with SerReader(res.path) as r:
        assert abs(r.timestamps[0] - (t0 - 3600)) < 10
    txt = res.path.with_suffix(".txt").read_text(encoding="utf-8")
    assert "TimeCorrection_s=-3600.000" in txt and "ClockError_s=+3600.000" in txt
    from planetary_imager.capture.naming import winjupos_stem

    # the hour in the name is an hour back (the minute may just have changed)
    assert res.path.stem[:15] in {winjupos_stem("x", t0 - 3600 + s)[:15] for s in (0, 10)}


def test_main_window_warns_and_corrects(tmp_path, monkeypatch, server):
    """The main window checks the clock in a thread; a clock 3 s fast shows in the status bar, goes into the
    recording's .txt file and, when asked, corrects its times."""
    import os

    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    s = server(skew=-3.0)
    monkeypatch.setattr(clock, "SERVERS", ("127.0.0.1",))
    monkeypatch.setattr(clock, "PORT", s.port)
    monkeypatch.setattr(clock, "check", lambda servers=("127.0.0.1",), port=s.port, samples=2,
                        timeout=1.0, _real=clock.check: _real(servers, port, samples, timeout))
    app = QApplication.instance() or QApplication([])
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    try:
        w.check_clock(manual=True)
        t = time.monotonic()
        while w.ctx.clock is None and time.monotonic() - t < 10:
            app.processEvents()
            time.sleep(0.02)
        c = w.ctx.clock
        assert c is not None and abs(c.error_s - 3.0) < 0.05
        assert "fast" in w.st_clock.text() and not w.st_clock.isHidden()
        assert "fast" in w.setup.clock_state.text()
        spec = w.capture.record_spec(10, None)
        err = spec.extra["ClockError_s"]  # (measured on this computer: +2.99x or +3.00x)
        assert err.startswith("+") and abs(float(err) - 3.0) < 0.05 and spec.time_correction_s == 0.0
        w.setup.clock_correct.setChecked(True)
        spec = w.capture.record_spec(10, None)
        assert abs(spec.time_correction_s + 3.0) < 0.05 and "corrected" in w.st_clock.text()
        # the simulator's date is that of its recordings
        from planetary_imager.hardware.sim.sky import SimSky
        w.ctx.sky = SimSky("jupiter")
        w.ctx.sky.set_time(None)
        assert "SimulatedDate" not in w.capture.record_spec(10, None).extra
        w.ctx.sky.set_time(datetime.now(timezone.utc) - timedelta(days=100))
        spec = w.capture.record_spec(10, None)
        assert abs(spec.time_correction_s + 100 * 86400 + 3.0) < 0.1 and spec.extra["SimulatedDate"] == "yes"
        assert "ClockError_s" in spec.extra
        w.ctx.sky = None
        w.setup.clock_check.setChecked(False)  # off: no warning
        assert w.st_clock.isHidden()
    finally:
        w.close()
