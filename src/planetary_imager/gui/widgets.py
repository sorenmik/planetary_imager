"""What the tabs and the other windows share: tooltips and styles, number boxes, rows of controls, graphs, and
``Panel``, the base of every tab."""
from __future__ import annotations

import html
import time
from typing import TYPE_CHECKING

import pyqtgraph as pg
from PySide6.QtCore import QEvent, QLocale, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractSpinBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox, QLabel, QSlider, QSpinBox,
    QWidget,
)

from ..hardware.camera import Frame
from . import theme

if TYPE_CHECKING:
    from .main_window import MainWindow


def tip(w, text: str):
    """Tooltip (hover help) + accessible description (screen readers) for a widget. Returns the widget."""
    w.setToolTip("<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>")  # <qt> = rich text, wraps
    w.setAccessibleDescription(text)
    return w


def style(w, name: str, css: str):
    """Style only this widget. A plain setStyleSheet("font-size: …") also applies to the widget's tooltip
    (it would show in the same huge font); an object-name selector does not match the tooltip."""
    w.setObjectName(name)
    w.setStyleSheet(f"#{name} {{ {css} }}")
    return w


class _WheelScrolls(QObject):
    def eventFilter(self, w, e) -> bool:  # noqa: N802
        if e.type() == QEvent.Type.Wheel and not w.hasFocus():
            e.ignore()  # (Qt then gives it to the scroll area around the tab)
            return True
        return False


_wheel_scrolls = _WheelScrolls()


def wheel_scrolls_only(root: QWidget) -> None:
    """Scrolling a tab must not change the number, list or slider that happens to pass under the pointer (the exposure,
    in the middle of a recording): the wheel changes one only after a click into it."""
    for w in root.findChildren(QAbstractSpinBox) + root.findChildren(QComboBox) + root.findChildren(QSlider):
        w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # (Qt's default gives it the focus by the wheel itself)
        w.installEventFilter(_wheel_scrolls)


def copy_tips_to_labels(root: QWidget) -> None:
    """Give form/grid labels the tooltip of the control next to them, so hovering the label also explains it."""
    for form in root.findChildren(QFormLayout):
        for i in range(form.rowCount()):
            lab = form.itemAt(i, QFormLayout.ItemRole.LabelRole)
            fld = form.itemAt(i, QFormLayout.ItemRole.FieldRole)
            if lab is None or fld is None or lab.widget() is None or lab.widget().toolTip():
                continue
            src = fld.widget()
            if src is None and fld.layout() is not None:
                lay = fld.layout()
                src = next((lay.itemAt(k).widget() for k in range(lay.count())
                            if lay.itemAt(k).widget() is not None and lay.itemAt(k).widget().toolTip()), None)
            if src is not None and src.toolTip():
                lab.widget().setToolTip(src.toolTip())
    for lab in root.findChildren(QLabel):  # grid labels made by _pair_grid point at their control
        if not lab.toolTip() and lab.buddy() is not None and lab.buddy().toolTip():
            lab.setToolTip(lab.buddy().toolTip())


def _pair_grid(box: QGroupBox, rows: list) -> QGridLayout:
    """Two "label  control" pairs per row. Each row is a list of (label, widget) pairs; a label of None
    lets the widget span the label column too, and a lone widget with span 2 fills the whole row."""
    grid = QGridLayout(box)
    grid.setHorizontalSpacing(8)
    grid.setColumnStretch(1, 1)
    grid.setColumnStretch(3, 1)
    for r, row in enumerate(rows):
        c = 0
        for item in row:
            lbl, w = item[0], item[1]
            span = item[2] if len(item) > 2 else 1
            if lbl is None:
                if isinstance(w, QWidget):
                    grid.addWidget(w, r, c, 1, 2 * span)
                else:
                    grid.addLayout(w, r, c, 1, 2 * span)
            else:
                lab = QLabel(lbl)
                lab.setBuddy(w)
                if c:
                    lab.setContentsMargins(10, 0, 0, 0)  # a gap between the two pairs
                grid.addWidget(lab, r, c)
                grid.addWidget(w, r, c + 1, 1, 2 * span - 1)
            c += 2 * span
    return grid


def wide_list(combo: QComboBox) -> None:
    """Make the open list as wide as its longest entry (after filling it): the box itself may be narrower."""
    v = combo.view()
    v.setMinimumWidth(v.sizeHintForColumn(0) + 2 * v.frameWidth() + v.verticalScrollBar().sizeHint().width() + 8)


def box_plot(plot: "pg.PlotWidget") -> None:
    """Framed plot area ("box on": a line on all four sides) and a faint grid, for the analysis graphs."""
    plot.showGrid(x=True, y=True, alpha=0.25)
    plot.getPlotItem().getViewBox().setBorder(pg.mkPen(theme.MUTED, width=1))  # BORDER is too dark on black
    plot.getAxis("bottom").enableAutoSIPrefix(False)  # (after a quarter of an hour the time was in "ks")


class PointSpinBox(QDoubleSpinBox):
    """A number box with a decimal point, like every other number in the program, that takes a comma as well. (Qt's
    own follows the Windows language: in Danish or German, 2.5 typed became 25.)"""

    def __init__(self) -> None:
        super().__init__()
        loc = QLocale.c()
        loc.setNumberOptions(QLocale.NumberOption.OmitGroupSeparator | QLocale.NumberOption.RejectGroupSeparator)
        self.setLocale(loc)

    def validate(self, text: str, pos: int):  # noqa: N802
        return super().validate(text.replace(",", "."), pos)

    def valueFromText(self, text: str) -> float:  # noqa: N802
        return super().valueFromText(text.replace(",", "."))


def _spin(lo, hi, val, step=1, decimals=None, suffix=""):
    if decimals is None:
        w = QSpinBox()
    else:
        w = PointSpinBox()
        w.setDecimals(decimals)
    w.setRange(lo, hi)
    w.setSingleStep(step)
    w.setValue(val)
    if suffix:
        w.setSuffix(suffix)
    w.setKeyboardTracking(False)
    return w


def fmt_selen(where: tuple[float, float]) -> str:
    """Selenographic (lat, lon) as e.g. 26.0°N 14.9°E."""
    lat, lon = where
    return f"{abs(lat):.1f}°{'N' if lat >= 0 else 'S'} {abs(lon):.1f}°{'E' if lon >= 0 else 'W'}"


PLOT_EVERY_S = 0.15


class Panel(QWidget):
    title = ""
    tab_tip = ""
    always_active = False  # True: gets frames and draws overlays even when its tab is not visible
    # True: no analysis and no overlay while recording (keeps the frame rate up; not needed then)
    pause_while_recording = False

    def __init__(self, win: "MainWindow") -> None:
        super().__init__()
        self.win = win

    @property
    def ctx(self):
        return self.win.ctx

    _plotted = 0.0  # time.monotonic() of the last plot_due()

    def on_frame(self, f: Frame) -> None:
        """Called for new frames while this tab is visible (≤ ~15 Hz)."""

    def plot_due(self) -> bool:
        """Whether to draw the tab's graph now: every frame looked at is measured, but drawing is the dearest part,
        and nobody reads a graph more than about 6 times a second."""
        now = time.monotonic()
        if now - self._plotted < PLOT_EVERY_S:
            return False
        self._plotted = now
        return True

    def on_tick(self) -> None:
        """Called ~2 Hz always."""

    def on_connected(self) -> None:
        """Camera connected/disconnected."""
