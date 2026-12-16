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


def test_every_control_has_a_tooltip(tmp_path):
    """Every input, button and slider explains itself on hover (and to screen readers)."""
    from PySide6.QtWidgets import (
        QAbstractButton, QAbstractSlider, QAbstractSpinBox, QApplication, QComboBox, QLineEdit, QScrollBar, QTabBar,
    )

    from planetary_imager.config import Settings
    from planetary_imager.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])  # noqa: F841
    w = MainWindow(Settings(out_dir=str(tmp_path)))
    try:
        missing = []
        for cls in (QAbstractButton, QComboBox, QAbstractSpinBox, QAbstractSlider, QLineEdit):
            for c in w.findChildren(cls):
                if isinstance(c, QScrollBar) or isinstance(c.parent(), (QTabBar, QAbstractSpinBox, QComboBox)):
                    continue  # Qt's own internals (scroll bars, tab arrows, spin-box line edits)
                if not c.toolTip() or not c.accessibleDescription():
                    name = getattr(c, "text", lambda: "")() if hasattr(c, "text") else ""
                    missing.append(f"{type(c).__name__} {name!r} in {type(c.window()).__name__}")
        assert not missing, "controls without tooltip:\n" + "\n".join(missing)
        assert all(w.tabs.tabToolTip(i) for i in range(w.tabs.count()))
    finally:
        w.close()
