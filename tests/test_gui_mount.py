"""The mount connection window and connecting real (here: fake) mounts from the toolbar."""
import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def pump(app, sec, until=None):
    t = time.time()
    while time.time() - t < sec:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.01)
    return until() if until else True


def test_dialog_controls_explain_themselves(app, tmp_path):
    from PySide6.QtWidgets import QAbstractButton, QAbstractSpinBox, QComboBox, QLineEdit, QListWidget

    from planetary_imager.config import Settings
    from planetary_imager.gui.mount_dialog import MountDialog

    dlg = MountDialog(None, Settings(out_dir=str(tmp_path)), "OnStep")
    missing = [f"{type(c).__name__} {getattr(c, 'text', lambda: '')()!r}"
               for cls in (QAbstractButton, QComboBox, QAbstractSpinBox, QLineEdit, QListWidget)
               for c in dlg.findChildren(cls)
               if not isinstance(c.parent(), (QAbstractSpinBox, QComboBox))
               and (not c.toolTip() or not c.accessibleDescription())]
    assert not missing, missing
    dlg.reject()


def test_dialog_keeps_each_kinds_settings(app, tmp_path):
    from planetary_imager.config import Settings
    from planetary_imager.gui.mount_dialog import MountDialog

    s = Settings(out_dir=str(tmp_path))
    dlg = MountDialog(None, s, "OnStep")
    dlg.link.setCurrentIndex(dlg.link.findData("tcp"))
    dlg.host.setText("10.0.0.7")
    dlg.net_port.setValue(9998)
    dlg.kind.setCurrentText("Sky-Watcher")
    assert dlg.baud.currentText() == "Automatic"
    dlg.kind.setCurrentText("Alpaca")
    dlg.alp_host.setText("192.168.1.20")
    dlg.alp_dev.setValue(1)
    dlg.kind.setCurrentText("OnStep")  # back: the values typed before are still there
    assert dlg.host.text() == "10.0.0.7" and dlg.net_port.value() == 9998
    dlg.kind.setCurrentText("Alpaca")
    dlg.accept()
    assert s.mount_choice == "Alpaca"
    assert s.mount_params["Alpaca"] == {"host": "192.168.1.20", "port": 11111, "device": 1}
    assert s.mount_params["OnStep"]["link"] == "tcp" and s.mount_params["OnStep"]["tcp_port"] == 9998


def test_find_my_mount_fills_the_connection(app, tmp_path, monkeypatch):
    from planetary_imager.config import Settings
    from planetary_imager.gui.mount_dialog import MountDialog
    from planetary_imager.hardware import detect

    def fake_find(say):
        say("Looking…")
        return [detect.Found("iOptron", {"link": "serial", "port": "COM11", "baud": 115200},
                             "iOptron CEM40 on COM11")]

    monkeypatch.setattr(detect, "find_mounts", fake_find)
    s = Settings(out_dir=str(tmp_path))
    dlg = MountDialog(None, s, "None")
    dlg._find()
    assert pump(app, 3, lambda: dlg.found.count() == 1)
    dlg._use_found()
    assert dlg.kind.currentText() == "iOptron" and dlg.serial_port.currentText() == "COM11"
    assert dlg.baud.currentText() == "115200"
    dlg.accept()
    assert s.mount_choice == "iOptron" and s.mount_params["iOptron"]["port"] == "COM11"


def test_connect_in_the_background_and_tracking_switch(app, tmp_path):
    """A real kind (Alpaca, served by the fake) connects without blocking the window; the Mount tab shows the
    position and the tracking state, and switches tracking."""
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow
    from planetary_imager.hardware.sim.alpaca_server import FakeAlpacaServer
    from planetary_imager.hardware.sim.mount import SimMount
    from planetary_imager.hardware.sim.sky import SimSky

    sim = SimMount(SimSky("jupiter"))
    srv = FakeAlpacaServer(sim, discovery_port=None).start()
    s = Settings(out_dir=str(tmp_path))
    s.mount_params = {"Alpaca": {"host": srv.host, "port": srv.port, "device": 0}}
    w = MainWindow(s)
    try:
        w.choose_mount("Alpaca")
        w.mount_btn.setChecked(True)
        assert w.mount_btn.text() == "Connecting…"
        assert pump(app, 10, lambda: w.ctx.mount is not None)
        assert w.mount_btn.text() == "Disconnect mount"
        mp = w.mount_panel
        assert mp.track_on.isEnabled() and mp.track_on.isChecked()
        assert pump(app, 3, lambda: "RA" in mp.pos_label.text() and (mp.on_tick() or True) and
                    "Simulated Alpaca mount" in mp.pos_label.text())
        mp.track_on.click()
        assert sim.tracking is False
        w.mount_btn.setChecked(False)
        assert w.ctx.mount is None and not mp.track_on.isEnabled()
        assert pump(app, 20, lambda: w.mount_btn.text() == "Connect mount") and not srv.connected
    finally:
        w.close()
        srv.close()


def test_disconnecting_does_not_hold_up_the_window(app, tmp_path):
    """A Sky-Watcher in the middle of a GoTo slows down, stands still and tracks again before the link is closed: the
    window stood still for up to 5 s."""
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    s = Settings(out_dir=str(tmp_path))
    s.mount_params = {"Simulator": {"protocol": "Sky-Watcher"}}
    w = MainWindow(s)
    try:
        w.cam_combo.setCurrentText("Simulator ASI120MC")
        w.cam_btn.setChecked(True)
        w.choose_mount("Simulator")
        w.mount_btn.setChecked(True)
        m, srv = w.ctx.mount, w.ctx.fake_server
        m.goto_offset(3 * 3600, 0)
        assert pump(app, 10, lambda: srv.axes[1].fast)
        disconnect, ended = m.disconnect, []
        m.disconnect = lambda: (time.sleep(1.0), disconnect(), ended.append(1))
        t = time.monotonic()
        w.mount_btn.setChecked(False)
        assert time.monotonic() - t < 0.8 and not ended and w.ctx.mount is None
        assert w.mount_btn.text() == "Disconnecting…"
        w.close()  # the program does not end before the mount is let go
        assert ended and srv.axes[1].tracking_mode and not srv.axes[1].fast
    finally:
        w.close()


def test_a_lost_lock_is_told_with_a_sound(app, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow
    from planetary_imager.gui.tabs import mount

    w = MainWindow(Settings(out_dir=str(tmp_path)))
    sounds = []
    monkeypatch.setattr(w, "end_sound", lambda: sounds.append(1))
    lock = SimpleNamespace(active=True, lost=False, state="locked", why="", error_px=(1.0, 1.0), rms_px=1.0, history=[],
                           fast=[], stop=lambda: None, request_stop=lambda: None)
    text = lambda: w.logbox.toPlainText()  # noqa: E731
    try:
        w.ctx.lock = lock
        w.mount_panel.on_tick()
        assert "does not see" not in text() and not sounds
        lock.lost, lock.state = True, "lost"
        for _ in range(3):
            w.mount_panel.on_tick()
        assert text().count("Lock-on does not see the planet any more") == 1 and len(sounds) == 1
        assert w.mount_panel.err.text().startswith("lost")
        lock.lost, lock.state = False, "locked"
        w.mount_panel.on_tick()
        assert "Lock-on sees the planet again" in text()
        lock.lost = True  # the next cloud comes at once: not another message and sound
        w.mount_panel.on_tick()
        assert len(sounds) == 1
        monkeypatch.setattr(mount, "LOST_AGAIN_S", 0.0)
        w.mount_panel.on_tick()
        assert len(sounds) == 2
    finally:
        w.ctx.lock = None
        w.close()


def test_failed_connect_says_why(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: shown.append(a[2]))
    s = Settings(out_dir=str(tmp_path))
    s.mount_params = {"Alpaca": {"host": "127.0.0.1", "port": 9, "device": 0}}
    w = MainWindow(s)
    try:
        w.choose_mount("OnStep")  # no port chosen yet
        w.mount_btn.setChecked(True)
        assert shown and "choose the OnStep mount's port" in shown[-1] and not w.mount_btn.isChecked()
        w.choose_mount("Alpaca")
        w.mount_btn.setChecked(True)
        assert pump(app, 10, lambda: not w.mount_btn.isChecked())
        assert "cannot reach" in shown[-1] and w.ctx.mount is None
    finally:
        w.close()


def test_mount_connected_after_the_window_closed_is_let_go(app, tmp_path, monkeypatch):
    """A slow mount answers when the window has already closed: nobody else would disconnect it."""
    import threading

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow
    from planetary_imager.hardware import connections

    class SlowMount:
        let_go = threading.Event()

        def disconnect(self):
            self.let_go.set()

    answers = threading.Event()
    monkeypatch.setattr(connections, "make_mount", lambda *a, **k: (SlowMount(), None))
    monkeypatch.setattr(connections, "connect", lambda m, srv: answers.wait(10))
    monkeypatch.setattr(MainWindow, "read_mount_site", lambda self, m: None)
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    try:
        w.choose_mount("Alpaca")
        w.mount_btn.setChecked(True)
        assert w.mount_btn.text() == "Connecting…"
    finally:
        w.close()
    assert not SlowMount.let_go.is_set()
    answers.set()
    assert SlowMount.let_go.wait(10)


@pytest.mark.parametrize("protocol", ["Sky-Watcher", "INDI"])
def test_simulator_protocols_from_the_toolbar(app, tmp_path, protocol):
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    s = Settings(out_dir=str(tmp_path))
    s.mount_params = {"Simulator": {"protocol": protocol}}
    w = MainWindow(s)
    try:
        w.cam_combo.setCurrentText("Simulator ASI120MC")
        w.cam_btn.setChecked(True)
        w.choose_mount("Simulator")
        w.mount_btn.setChecked(True)
        assert w.ctx.mount is not None and w.ctx.fake_server is not None
        w.mount_btn.setChecked(False)
        assert w.ctx.fake_server is None
    finally:
        w.close()


def test_a_sky_watcher_is_driven_as_the_type_says(app, tmp_path):
    """An AZ-GTi stands level or on a wedge, and cannot tell. A type chosen afterwards counts from the next connect."""
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow
    from planetary_imager.hardware.synscan import SkyWatcherMount
    from planetary_imager.hardware.synscan_altaz import SkyWatcherAltAzMount

    s = Settings(out_dir=str(tmp_path), mount_type="altaz")
    s.mount_params = {"Simulator": {"protocol": "Sky-Watcher"}}
    w = MainWindow(s)
    try:
        w.cam_combo.setCurrentText("Simulator ASI120MC")  # (they share one sky)
        w.cam_btn.setChecked(True)
        assert w.ctx.sky is not None
        w.choose_mount("Simulator")
        w.mount_btn.setChecked(True)
        assert type(w.ctx.mount) is SkyWatcherAltAzMount and "AZ-GTi" in w.ctx.mount.describe()
        ra, dec = w.ctx.sky.mount.true_radec()
        assert w.ctx.mount.get_radec() == (pytest.approx(ra, abs=0.001), pytest.approx(dec, abs=0.01))
        tab = w.mount_panel
        tab.mount_type.setCurrentIndex(tab.mount_type.findData("eq"))
        assert "is still driven as before: disconnect the mount and connect it again" in w.logbox.toPlainText()
        w.mount_btn.setChecked(False)
        w.mount_btn.setChecked(True)  # (at once: it is connected as soon as the old link is closed)
        assert w.mount_btn.text() == "Connecting…" and w.ctx.mount is None
        assert pump(app, 30, lambda: w.ctx.mount is not None)
        assert type(w.ctx.mount) is SkyWatcherMount
        tab.latitude.setValue(40.0)
        assert w.ctx.mount.get_latitude() == 40.0
    finally:
        w.close()


def test_an_arrow_button_says_why_the_mount_does_not_move(app, tmp_path):
    """OnStep does nothing after power-on until it has tracked once, and nobody told the user."""
    from PySide6.QtWidgets import QPushButton

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow
    from planetary_imager.hardware.onstep import OnStepMount
    from planetary_imager.hardware.sim.mount import SimMount
    from planetary_imager.hardware.sim.onstep_server import FakeOnStepServer
    from planetary_imager.hardware.sim.sky import SimSky

    sim = SimMount(SimSky("jupiter"))
    sim.set_tracking(False)
    srv = FakeOnStepServer(sim).start()
    m = OnStepMount.tcp(srv.host, srv.port)
    m.connect()
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    try:
        w._mount_ready("LX200 (OnStep, Meade)", {}, m, None)
        assert pump(app, 5, lambda: w.mount_panel.track_on.isEnabled() and not w.mount_panel.track_on.isChecked())
        north = next(b for b in w.mount_panel.findChildren(QPushButton) if b.text() == "N")
        srv.parked = True
        north.pressed.emit()
        assert "move: the mount refused: it is parked. Unpark it first" in w.logbox.toPlainText()
        w.mount_panel.track_on.click()
        assert "tracking: OnStep refused to turn tracking on: it is parked. Unpark it first" in w.logbox.toPlainText()
        assert not w.mount_panel.track_on.isChecked() and "Switch Tracking on" not in w.logbox.toPlainText()
        srv.parked = False
        north.pressed.emit()
        assert not any(sim._vel)
        assert "Switch Tracking on once (Mount tab)" in w.logbox.toPlainText()
        w.mount_panel.track_on.click()
        assert sim.tracking
        north.pressed.emit()
        assert any(sim._vel)
        north.released.emit()
        assert pump(app, 2, lambda: not any(sim._vel))  # (a stop has no answer to wait for)
    finally:
        w.close()
        srv.close()
