"""Forms line up: in every form of the main window's tabs and of the setup windows (every kind's page), the
labelled fields start at one x and each label sits level with its field. (A field made of a container with its
own margins, say a list with a ⟳ button beside it, otherwise starts a few pixels to the right.)"""
import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _pump(app, sec=0.1):
    t = time.time()
    while time.time() - t < sec:
        app.processEvents()
        time.sleep(0.01)


def _misaligned(root, where: str) -> list[str]:
    from PySide6.QtWidgets import QFormLayout, QLabel

    out = []
    for f in root.findChildren(QFormLayout):
        if f.parentWidget() is None or not f.parentWidget().isVisible():
            continue
        starts = []
        for r in range(f.rowCount()):
            li = f.itemAt(r, QFormLayout.ItemRole.LabelRole)
            fi = f.itemAt(r, QFormLayout.ItemRole.FieldRole)
            lab = li.widget() if li is not None else None
            if fi is None or not isinstance(lab, QLabel) or not lab.isVisible():
                continue  # (a row without a label spans the form)
            fw, fg = fi.widget(), fi.geometry()
            if (fw is not None and not fw.isVisible()) or fg.width() == 0:
                continue
            x = fg.x()
            if fw is not None and fw.layout() is not None and fw.layout().count():
                x += fw.layout().itemAt(0).geometry().x()  # a container: where its first child starts
            starts.append((x, lab.text()))
            if fg.height() < 40 and abs(li.geometry().center().y() - fg.center().y()) > 3:
                out.append(f"{where}: the label {lab.text()!r} is not level with its field")
        if starts:
            x0 = min(x for x, _ in starts)
            out += [f"{where}: the field of {t!r} starts {x - x0}px right of the others" for x, t in starts
                    if x - x0 > 2]
    return out


def test_forms_line_up(app, tmp_path):
    from planetary_imager.config import Settings
    from planetary_imager.gui.camera_dialog import CameraDialog
    from planetary_imager.gui.main_window import MainWindow
    from planetary_imager.gui.mount_dialog import MountDialog

    s = Settings(out_dir=str(tmp_path))
    problems = []
    w = MainWindow(s)
    try:
        w.resize(1500, 950)
        w.show()
        _pump(app, 0.5)
        for i in range(w.tabs.count()):
            w.tabs.setCurrentIndex(i)
            _pump(app)
            problems += _misaligned(w, f"tab {w.tabs.tabText(i)}")
    finally:
        w.close()
    for dlg in (CameraDialog(None, s), MountDialog(None, s, "None")):
        dlg.show()
        for i in range(dlg.kind.count()):
            dlg.kind.setCurrentIndex(i)
            links = range(dlg.link.count()) if isinstance(dlg, MountDialog) and dlg.link.isVisible() else [None]
            for j in links:
                if j is not None:
                    dlg.link.setCurrentIndex(j)
                _pump(app, 0.03)
                problems += _misaligned(dlg, f"{dlg.windowTitle()} / {dlg.kind.currentText()}")
        dlg.reject()
    assert not problems, "\n".join(sorted(set(problems)))
