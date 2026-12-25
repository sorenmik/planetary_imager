"""Several monitors: the windows that open beside the main window open on its monitor. Qt has to start with the monitors,
so these tests run in a program of their own, on three that Qt pretends to have."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

SCREENS = [dict(name="main", x=0, y=0, width=2560, height=1440, logicalDpi=96, logicalBaseDpi=96, dpr=1),
           dict(name="left", x=-1920, y=235, width=1920, height=1200, logicalDpi=96, logicalBaseDpi=96, dpr=1),
           dict(name="right", x=2560, y=-300, width=1920, height=1080, logicalDpi=96, logicalBaseDpi=96, dpr=1)]


if "PLANETARY_IMAGER_TEST_MONITORS" not in os.environ:
    def test_on_three_monitors(tmp_path):
        (tmp_path / "screens.json").write_text(json.dumps({"screens": SCREENS}))
        env = {**os.environ, "PLANETARY_IMAGER_TEST_MONITORS": "1",
               "QT_SCREEN_SCALE_FACTORS": "right=1.25",
               "QT_QPA_PLATFORM": "offscreen:configfile=screens.json"}  # (a path with a drive's colon would not do)
        root = Path(__file__).resolve().parents[1]
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(root), __file__],
                           cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=120)
        assert r.returncode == 0 and "5 passed" in r.stdout, r.stdout[-3000:] + r.stderr[-1000:]
else:
    @pytest.fixture
    def main(tmp_path):
        from PySide6.QtWidgets import QApplication

        from planetary_imager.config import Settings
        from planetary_imager.gui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        screens = {s.name(): s for s in app.screens()}
        assert set(screens) == {"main", "left", "right"}
        w = MainWindow(Settings(out_dir=str(tmp_path)))

        def put(name, fill=False):
            """The main window on a monitor: in the middle of it, or as large as it."""
            room = screens[name].availableGeometry()
            w.setScreen(screens[name])
            w.setGeometry(room if fill else room.adjusted(200, 150, -200, -150))
            w.show()
            app.processEvents()
            assert w.screen() is screens[name]
            return room

        w.put = put
        yield w
        w.close()

    @pytest.mark.parametrize("fill", [False, True])
    def test_help_and_a_detached_tab_open_beside_the_program(main, fill):
        for name in ("left", "main", "right"):
            room = main.put(name, fill)
            main.help_btn.click()
            assert room.contains(main._help.frameGeometry()), (name, main._help.frameGeometry())
            assert main._help.x() + main._help.width() > main.geometry().center().x()  # (not on the live view)
            main.help_btn.click()  # closed; the program goes to the next monitor, and Help with it
            for p in (main.focus, main.setup):
                main.detach_panel(p)
                win = main._detached[p]
                assert room.contains(win.frameGeometry()), (name, win.frameGeometry())
                win.close()

    def test_help_stays_where_it_was_put_on_that_monitor(main):
        room = main.put("left")
        main.help_btn.click()
        main._help.move(room.left() + 30, room.top() + 40)
        main.help_btn.click()
        main.help_btn.click()
        assert (main._help.x(), main._help.y()) == (room.left() + 30, room.top() + 40)

    def test_on_a_small_or_half_visible_window(main):
        room = main.put("right")
        main.move(room.right() - 300, room.bottom() - 100)  # mostly beyond the edge
        main.help_btn.click()
        assert room.contains(main._help.frameGeometry())

    def test_night_mode_on_a_scaled_screen(main):
        """The edges of what is redrawn fall between the screen's pixels there."""
        import numpy as np
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QApplication

        main.put("right")
        main.night_b.click()
        for k in range(12):
            main.log(f"message {k}")
            main.tabs.setCurrentWidget(main._scroll[main.tab_order[k % len(main.tab_order)]])
            QApplication.processEvents()
        img = main.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
        assert img.devicePixelRatio() == 1.25
        px = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.width(), 4)
        shown = main.backingStore().paintDevice()  # what is on the screen now, made of many small parts
        there = np.frombuffer(shown.constBits(), np.uint8).reshape(shown.height(), shown.bytesPerLine() // 4, 4)
        for x in (px, there):
            assert not x[..., :2].any() and x[..., 2].max() > 100
