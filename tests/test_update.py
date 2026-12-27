"""New versions: comparing versions, reading GitHub's answer, and the bar in the main window."""
import io
import json
import os
import time
import urllib.error

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from planetary_imager import __version__, update  # noqa: E402

REAL_LATEST_RELEASE = update.latest_release  # (conftest replaces it in every test: the tests never go online)


def test_version_order():
    assert update.parse_version("v0.2.0") == update.parse_version("0.2.0")
    assert update.parse_version("1.10.3") > update.parse_version("1.9.12")  # numbers, not text
    betas = ["0.1.9", "0.2.0-beta", "0.2.0-beta.1", "0.2.0-beta.2", "0.2.0-beta10", "0.2.0-rc1", "0.2.0", "0.2.1"]
    order = [update.parse_version(v) for v in betas]
    assert order == sorted(order) and len(set(order)) == len(order)  # a pre-release comes before its release
    assert update.is_newer("0.2.0-beta.2", "0.2.0-beta.1") and not update.is_newer("0.2.0-beta.1", "0.2.0-beta.1")
    assert update.parse_version("0.2.0+win") == update.parse_version("0.2.0")  # build metadata
    assert update.parse_version("latest") is None and update.parse_version("") is None
    assert update.is_newer("0.2.0", "0.1.9") and not update.is_newer("0.1.0", "0.1.0")
    assert not update.is_newer("nonsense", "0.1.0") and not update.is_newer("", "0.1.0")


def test_the_app_version_is_a_version():
    assert update.parse_version(__version__) is not None


def test_what_counts_as_a_beta():
    """Everything before 1.0.0, and pre-releases; people see it in the window title."""
    assert update.version_text("0.1.0") == "0.1.0 beta" and update.version_text("1.0.0") == "1.0.0"
    assert update.version_text("0.2.0-beta.1") == "0.2.0-beta.1"
    assert update.is_beta("1.1.0-rc1") and not update.is_beta("1.1.0")


def _answer(monkeypatch, payload=None, status=200):
    """GitHub's answer to the next request (the real function, without the network)."""

    def fake_urlopen(req, timeout):
        assert req.full_url == update.RELEASES_URL
        if status != 200:
            raise urllib.error.HTTPError(req.full_url, status, "status", {}, None)
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(update.urllib.request, "urlopen", fake_urlopen)
    return REAL_LATEST_RELEASE


def test_latest_release_from_github(monkeypatch):
    url = "https://github.com/x/y/releases/tag/"
    one = {"tag_name": "v0.3.1", "html_url": url + "v0.3.1", "draft": False, "prerelease": False}
    assert _answer(monkeypatch, [one])() == update.Release("0.3.1", url + "v0.3.1")
    # the next beta is found however it was published: as a plain release or marked as a pre-release
    two = {"tag_name": "v0.3.2", "html_url": url + "v0.3.2", "prerelease": True}
    rc = {"tag_name": "v1.4.0-rc1", "html_url": url + "v1.4.0-rc1", "prerelease": True}
    assert _answer(monkeypatch, [one, two])(running="0.3.1").version == "0.3.2"
    assert _answer(monkeypatch, [rc, one])(running="0.3.1").version == "1.4.0-rc1"
    # a finished version is not offered betas, and the order in the list does not matter
    assert _answer(monkeypatch, [rc, two, one])(running="1.3.0").version == "0.3.1"
    assert _answer(monkeypatch, [{"tag_name": "nightly"}, {**one, "draft": True}])() is None
    assert _answer(monkeypatch, [])() is None  # nothing released yet
    with pytest.raises(ValueError):
        _answer(monkeypatch, {"message": "?"})()
    with pytest.raises(urllib.error.HTTPError):
        _answer(monkeypatch, status=403)()  # rate limited: an error, not "no release"


def test_each_program_asks_by_its_own_name(monkeypatch):
    """Planetary Stacker uses this check too, and called itself planetary-imager."""
    asked = []

    def fake_urlopen(req, timeout):
        asked.append((req.full_url, req.get_header("User-agent")))
        return io.BytesIO(b"[]")

    monkeypatch.setattr(update.urllib.request, "urlopen", fake_urlopen)
    REAL_LATEST_RELEASE()
    REAL_LATEST_RELEASE(5.0, "https://api.github.com/repos/x/y/releases", "0.1.0", user_agent="another-program")
    assert asked == [(update.RELEASES_URL, "planetary-imager"),
                     ("https://api.github.com/repos/x/y/releases", "another-program")]
    assert update.USER_AGENT == "planetary-imager"  # (its being there tells the stacker that this version takes a name)


def test_update_bar(tmp_path, monkeypatch):
    """The bar shows a newer version (remembered or just found), hides while recording, and Skip / ✕ work."""
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])

    def pump(until, sec=20):  # (the bar follows twice a second, later on a busy computer)
        t = time.time()
        while time.time() - t < sec and not until():
            app.processEvents()
            time.sleep(0.01)
        return until()

    def shown():
        return w.update_bar.isVisible()

    newer = "99.0.0"
    s = Settings(out_dir=str(tmp_path), update_latest=newer, update_checked_at=time.time())
    w = MainWindow(s)
    w.show()
    try:
        assert pump(shown) and newer in w.update_bar.text.text()
        w.update_bar.skip_b.click()
        assert pump(lambda: not shown()) and s.update_skip == newer

        # "Check now" finds an even newer one: shown again, and logged
        monkeypatch.setattr(update, "latest_release", lambda: update.Release("99.1.0", "https://example.org/r"))
        w.setup.check_now_b.click()
        assert pump(shown) and s.update_latest == "99.1.0"
        assert "99.1.0 is available" in w.logbox.toPlainText() and "99.1.0 is available" in w.setup.update_state.text()

        # not while recording
        w.cam_combo.setCurrentText("Simulator ASI120MC")
        w.cam_btn.setChecked(True)
        assert pump(lambda: w.ctx.engine.frames > 0)
        w.sequence.frames.setValue(1_000_000)  # (until it is stopped below)
        w.sequence.start()
        assert pump(lambda: w.ctx.engine.recording and not shown())
        w.ctx.sequencer.stop()
        assert pump(shown)

        w.update_bar.close_b.click()  # ✕: gone until the next start
        assert pump(lambda: not shown())
        pump(lambda: False, 1.2)  # (two more turns of the window's timer)
        assert not shown()

        # GitHub not reachable: nothing changes, the Setup tab says so
        def offline():
            raise OSError("offline")

        monkeypatch.setattr(update, "latest_release", offline)
        w.setup.check_now_b.click()
        assert pump(lambda: "could not reach GitHub" in w.setup.update_state.text())
        assert s.update_latest == "99.1.0"

        # off: no bar at all
        w._update_dismissed = False
        w.setup.check_updates.setChecked(False)
        pump(lambda: False, 1.2)
        assert not shown()
    finally:
        w.close()


def test_recording_notes_the_software_version(tmp_path, cam):
    from planetary_imager.capture.engine import CaptureEngine, RecordSpec

    eng = CaptureEngine(cam)
    eng.start()
    try:
        eng.start_recording(RecordSpec(out_dir=str(tmp_path), target="Jupiter", max_frames=5))
        t0 = time.time()
        while eng.recording and time.time() - t0 < 20:
            time.sleep(0.05)
        res = eng.last_result
    finally:
        eng.stop()
    txt = res.path.with_suffix(".txt").read_text(encoding="utf-8")
    assert f"Software=Planetary Imager {__version__}" in txt
