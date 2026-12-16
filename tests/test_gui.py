"""Headless GUI smoke test (offscreen Qt)."""
import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_gui_connect_preview_and_tabs(tmp_path):
    from PySide6.QtWidgets import QApplication

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    s = Settings(out_dir=str(tmp_path))
    w = MainWindow(s)
    w.show()

    def pump(sec):
        t = time.time()
        while time.time() - t < sec:
            app.processEvents()
            time.sleep(0.01)

    try:
        w.cam_combo.setCurrentText("Simulator ASI120MC")
        w.cam_btn.setChecked(True)
        pump(1.0)
        assert w.ctx.engine.running and w.ctx.engine.frames > 0
        for i in range(w.tabs.count()):
            w.tabs.setCurrentIndex(i)
            pump(0.4)
        w.mount_combo.setCurrentText("Simulator")
        w.mount_btn.setChecked(True)
        assert w.ctx.mount is not None
        w.sequence.frames.setValue(10)
        w.sequence.start()
        pump(3.0)
        assert list(tmp_path.rglob("*.ser"))
    finally:
        w.close()
        pump(0.2)
