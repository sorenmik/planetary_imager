"""The camera and the mount are chosen the same way: the toolbar's list holds the devices that can be connected
now (⟳ looks for more, the last entry and ⚙ open the setup window), and both setup windows have one layout."""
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


def _dialogs(tmp_path):
    from planetary_imager.config import Settings
    from planetary_imager.gui.camera_dialog import CameraDialog
    from planetary_imager.gui.mount_dialog import MountDialog

    s = Settings(out_dir=str(tmp_path))
    return s, CameraDialog(None, s), MountDialog(None, s, "None")


def test_both_setup_windows_have_one_layout(app, tmp_path):
    from PySide6.QtWidgets import QAbstractButton, QAbstractSpinBox, QComboBox, QLineEdit, QListWidget, QTableWidget

    _, cam, mount = _dialogs(tmp_path)
    for dlg, noun in ((cam, "camera"), (mount, "mount")):
        kinds = [dlg.kind.itemText(i) for i in range(dlg.kind.count())]
        assert "Simulator" in kinds and {"Alpaca", "INDI"} <= set(kinds)
        assert dlg.find_b.text() == f"Find my {noun}" and dlg.use_b.text() == f"Use this {noun}"
        assert dlg.windowTitle() == f"{noun.capitalize()} setup"
        for kind in kinds:  # every kind has its page and a line on what it is
            dlg.kind.setCurrentText(kind)
            assert dlg.chosen_kind() == kind
        missing = [f"{noun}: {type(c).__name__} {getattr(c, 'text', lambda: '')()!r}"
                   for cls in (QAbstractButton, QComboBox, QAbstractSpinBox, QLineEdit, QListWidget, QTableWidget)
                   for c in dlg.findChildren(cls)
                   if not isinstance(c.parent(), (QAbstractSpinBox, QComboBox))
                   and c.parent() is not None and type(c.parent()).__name__ != "QTableWidget"
                   and (not c.toolTip() or not c.accessibleDescription())]
        assert not missing, missing
        dlg.reject()
    camera_kinds = [cam.kind.itemText(i) for i in range(cam.kind.count())]
    assert camera_kinds[0] == "Simulator" and camera_kinds[1] == "ZWO" and camera_kinds[-2:] == ["Alpaca", "INDI"]
    assert "ToupTek family" in camera_kinds and "Altair" not in camera_kinds  # the brands share one page


def test_camera_setup_keeps_libraries_and_servers(app, tmp_path):
    s, dlg, _ = _dialogs(tmp_path)
    dlg.kind.setCurrentText("ToupTek family")
    assert "Altair" in dlg.blurb.text()
    dlg.set_library("altaircam", str(tmp_path / "altaircam.dll"))
    assert dlg.library_text("altaircam").startswith("not found")  # chosen, but no such file
    (tmp_path / "altaircam.dll").write_bytes(b"MZ")
    dlg.set_library("altaircam", str(tmp_path / "altaircam.dll"))
    assert dlg.library_text("altaircam").startswith("chosen here")
    dlg.kind.setCurrentText("INDI")
    dlg.indi_host.setText("raspberrypi.local")
    dlg.kind.setCurrentText("Alpaca")
    dlg.alpaca.setText("10.0.0.5:11111, 10.0.0.6:32323")
    dlg.apply()
    assert s.sdk_paths == {"altaircam": str(tmp_path / "altaircam.dll")}
    assert s.camera_params["indi"] == {"host": "raspberrypi.local", "port": 7624}
    assert s.camera_params["alpaca"] == {"servers": ["10.0.0.5:11111", "10.0.0.6:32323"]}


def test_find_my_camera_and_use_it(app, tmp_path, monkeypatch):
    from planetary_imager.hardware.cameras import registry
    from planetary_imager.hardware.cameras.registry import CameraRef, ScanResult

    asked = []

    def fake_scan(settings, which=None, timeout=10.0):
        if which == ["sim"]:
            return ScanResult([CameraRef("sim", "ASI178MC", "ASI178MC")], {})
        asked.append((settings.sdk_paths, list(which)))
        return ScanResult([CameraRef("altaircam", "0", "GPCAM3 224C", "AB12")], {})

    monkeypatch.setattr(registry, "scan", fake_scan)
    _, dlg, _ = _dialogs(tmp_path)
    dlg.set_library("altaircam", "C:/AltairCapture/altaircam.dll")
    dlg._find()
    assert pump(app, 3, lambda: dlg.found.count() == 1)
    paths, which = asked[0]
    assert paths == {"altaircam": "C:/AltairCapture/altaircam.dll"}  # the window's values, before OK
    assert "sim" not in which
    dlg._use_found()
    assert dlg.chosen() == "altaircam:AB12" and dlg.chosen_kind() == "ToupTek family"
    assert "Using Altair GPCAM3 224C" in dlg.find_status.text()


def test_the_lists_end_with_other_which_opens_setup(app, tmp_path, monkeypatch):
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import OTHER, MainWindow

    opened = []
    monkeypatch.setattr(MainWindow, "camera_setup", lambda self: opened.append("camera"))
    monkeypatch.setattr(MainWindow, "mount_setup", lambda self: opened.append("mount"))
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    try:
        for combo in (w.cam_combo, w.mount_combo):
            last = combo.count() - 1
            assert combo.itemData(last) == OTHER and combo.itemText(last).startswith("Other ")
            before = combo.currentIndex()
            combo.setCurrentIndex(last)
            assert combo.currentIndex() == before  # the list keeps its device
        assert pump(app, 1, lambda: opened == ["camera", "mount"])
        mounts = [w.mount_combo.itemText(i) for i in range(w.mount_combo.count())]
        assert mounts[:2] == ["None", "Simulator"]
    finally:
        w.close()


def test_camera_setup_picks_the_camera_used(app, tmp_path, monkeypatch):
    from planetary_imager.config import Settings
    from planetary_imager.gui.camera_dialog import CameraDialog
    from planetary_imager.gui.main_window import MainWindow

    def accept(self):
        self._chosen = "sim:ASI462MM"
        return 1

    monkeypatch.setattr(CameraDialog, "exec", accept)
    s = Settings(out_dir=str(tmp_path))
    w = MainWindow(s)
    try:
        assert pump(app, 5, lambda: not w._scanning)
        w.camera_setup()
        assert pump(app, 5, lambda: w.cam_combo.currentData() == "sim:ASI462MM")
        assert s.camera_choice == "sim:ASI462MM"
    finally:
        w.close()


def test_mount_refresh_finds_and_connects(app, tmp_path, monkeypatch):
    """⟳ next to the mount list: the mounts found join the list (the first is picked when none was), and
    connecting one keeps its connection: it is then a mount set up, as if made in Mount setup."""
    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow
    from planetary_imager.hardware import detect
    from planetary_imager.hardware.sim.alpaca_server import FakeAlpacaServer
    from planetary_imager.hardware.sim.mount import SimMount
    from planetary_imager.hardware.sim.sky import SimSky

    srv = FakeAlpacaServer(SimMount(SimSky("jupiter")), discovery_port=None).start()
    found = [detect.Found("Alpaca", {"host": srv.host, "port": srv.port, "device": 0},
                          f"Alpaca: Simulated mount at {srv.host}:{srv.port}")]
    monkeypatch.setattr(detect, "find_mounts", lambda progress=None: found)
    s = Settings(out_dir=str(tmp_path))
    s.mount_choice = "None"
    w = MainWindow(s)
    try:
        w.find_mounts()
        assert pump(app, 3, lambda: w.mount_combo.currentText() == found[0].label)
        assert "Mounts found: Alpaca" in w.logbox.toPlainText()
        w.mount_btn.setChecked(True)
        assert pump(app, 10, lambda: w.ctx.mount is not None)
        assert s.mount_choice == "Alpaca" and s.mount_params["Alpaca"]["port"] == srv.port
        assert s.mount_recent[0] == "Alpaca"
        assert w.mount_combo.currentText() == f"Alpaca · {srv.host}:{srv.port}"
        texts = [w.mount_combo.itemText(i) for i in range(w.mount_combo.count())]
        assert found[0].label not in texts  # the found entry is now the mount set up
        w.find_mounts()  # not while connected: the search would talk to the mount's port too
        assert not w._finding_mounts
        w.mount_btn.setChecked(False)
    finally:
        w.close()
        srv.close()


def test_mount_labels():
    from planetary_imager.hardware.connections import KINDS, is_set_up, short_label

    def p(kind, **kw):
        return KINDS[kind].params(kw)

    assert short_label("OnStep", p("OnStep", port="COM5")) == "OnStep · COM5"
    assert short_label("OnStep", p("OnStep")) == "OnStep · not set up" and not is_set_up("OnStep", p("OnStep"))
    assert short_label("ZWO AM", p("ZWO AM", link="tcp")) == "ZWO AM · 192.168.4.1:4030"
    assert short_label("Sky-Watcher", p("Sky-Watcher", link="udp")) == "Sky-Watcher · 192.168.4.1"
    assert short_label("Simulator", p("Simulator")) == "Simulator"
    assert short_label("Simulator", p("Simulator", protocol="INDI")) == "Simulator (INDI protocol)"
    assert short_label("ASCOM", p("ASCOM", prog_id="EQMOD.Telescope")) == "ASCOM · EQMOD.Telescope"
    assert short_label("Alpaca", p("Alpaca", device=1)) == "Alpaca · 127.0.0.1:11111 #1"
    assert short_label("INDI", p("INDI", driver="indi_eqmod_telescope")) == "INDI · indi_eqmod_telescope on localhost"
