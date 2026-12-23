"""Side-panel tabs of the main window."""
from __future__ import annotations

import html
import logging
import math
import threading
import time
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QDateTime, QEvent, QLocale, QObject, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QAbstractSpinBox, QButtonGroup, QCheckBox, QComboBox, QDateTimeEdit, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QSlider, QSpinBox, QStyle, QVBoxLayout, QWidget,
)

from ..capture.engine import RecordSpec
from ..capture.sequencer import SequenceSpec
from ..bodies.catalog import BODIES, ORDER, by_name
from ..config import resolve_out_dir
from ..hardware.camera import BAYER_PATTERNS, Frame, sensor_text
from ..hardware.mount import TRACK_RATES
from ..hardware.sim.scenes import SCENE_NAMES
from ..imaging.adc import AdcAssistant
from ..imaging.autoexpose import AutoExposure, AutoExposureSettings, count_clipped, measure_level
from ..imaging.collimation import LimbAnalyzer, ScrewModel, analyze_donut, analyze_star, tilt_agreement
from ..imaging.debayer import luma
from ..imaging.metrics import FocusAssistant, sharpness
from . import theme

if TYPE_CHECKING:
    from .main_window import MainWindow

log = logging.getLogger(__name__)

SURFACE_WORDS = ("moon", "lunar", "luna", "måne", "sun", "solar", "solen")  # target names -> Surface
ROI_PRESETS = ["320x240", "480x480", "640x480", "800x600", "1024x768", "1280x960", "Full"]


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
    labels = []  # the pairs' labels only: a full-row text (a note) must not widen the label columns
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
                labels.append(lab)
            c += 2 * span
    lw = max((lab.sizeHint().width() for lab in labels), default=0)
    grid.setColumnMinimumWidth(0, lw)  # equal label columns -> both halves equally wide
    grid.setColumnMinimumWidth(2, lw)
    return grid


def _clear_row(name: str) -> QWidget:
    """A plain holder for a row of buttons inside a group box, without the theme's window background."""
    w = QWidget()
    w.setObjectName(name)
    w.setStyleSheet(f"#{name} {{ background: transparent; }}")
    return w


def box_plot(plot: "pg.PlotWidget") -> None:
    """Framed plot area ("box on": a line on all four sides) and a faint grid, for the analysis graphs."""
    plot.showGrid(x=True, y=True, alpha=0.25)
    plot.getPlotItem().getViewBox().setBorder(pg.mkPen(theme.MUTED, width=1))  # BORDER is too dark on black


# the exposure advice graph's ticks (ms, on its log axis)
EXPOSURE_TICKS_MS = tuple(m * 10.0 ** e for e in range(-2, 4) for m in (1, 2, 5))


class _CompactPlot(pg.PlotWidget):
    """A plot that asks for less height than pyqtgraph's 483 px. The tab's scroll area sizes the page from the
    preferred heights (its wrapped labels make it height-for-width), so a tall plot forces a scrollbar; this
    one still grows into any spare room."""

    def sizeHint(self) -> QSize:
        return QSize(400, 220)


def telescope_text(s) -> str:
    """The telescope for the recording's metadata: name and effective focal length (and the Barlow). Short and
    plain ASCII after the name: the SER header keeps 40 bytes."""
    txt = f"{s.telescope.strip()} f={s.effective_focal_mm:.0f}mm".strip()
    if abs((s.barlow or 1.0) - 1.0) > 1e-6:
        txt += f" ({s.focal_mm:.0f}mm x{s.barlow:g})"
    return txt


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


def fmt_duration_s(s: float) -> str:
    from ..bodies.info import fmt_duration

    return fmt_duration(s)


def controls_family(camera_key: str) -> str:
    """Cameras whose gain, offset, white balance and bandwidth mean the same: the ToupTek-made brands share one
    SDK. (The simulator's scales are ZWO's, but values tried on it are not for a real camera.)"""
    backend = camera_key.split(":", 1)[0]
    if backend == "":
        return "zwo"
    from ..hardware.cameras.registry import BACKENDS

    b = BACKENDS.get(backend)
    return "touptek" if b is not None and b.module == ".touptek" else backend


def _open_log_folder() -> None:
    from .report_dialog import open_log_folder

    open_log_folder()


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


PLOT_EVERY_S = 0.15
NO_ANSWER_S = 5.0  # a mount silent for so long, and asked three times or more, has lost its cable or its power


# =========================================================================== capture
class CapturePanel(Panel):
    title = "Capture"
    tab_tip = ("Camera settings, region of interest, auto exposure, the object being imaged (and its Object "
               "view), output folder and histogram.")

    def __init__(self, win) -> None:
        super().__init__(win)
        s = win.ctx.settings
        lay = QVBoxLayout(self)

        g = QGroupBox("Camera")
        self.exp = _spin(0.032, 60000, 10, 0.5, 3, " ms")
        self.gain = _spin(0, 600, 250, 10)
        self.offset = _spin(0, 600, 10)
        self.wb_r = _spin(1, 99, 52)
        self.wb_b = _spin(1, 99, 95)
        self.bw = _spin(40, 100, 80, suffix=" %")
        self.hs = QCheckBox("High speed mode")
        self.bits = QComboBox()
        self.bits.addItems(["8 bit", "16 bit"])
        self.bits.setCurrentIndex(1 if s.bit_depth == 16 else 0)
        self.temp = QLabel("–")
        hs_temp = QHBoxLayout()
        hs_temp.setContentsMargins(10, 0, 0, 0)
        hs_temp.addWidget(self.hs)
        hs_temp.addStretch(1)
        temp_lab = QLabel("Sensor")
        temp_lab.setBuddy(self.temp)
        hs_temp.addWidget(temp_lab)
        hs_temp.addSpacing(6)
        hs_temp.addWidget(self.temp)
        grid = _pair_grid(g, [[("Exposure", self.exp), ("Gain", self.gain)],
                              [("Offset", self.offset), ("USB bandwidth", self.bw)],
                              [("WB red", self.wb_r), ("WB blue", self.wb_b)],
                              [("Bit depth", self.bits), (None, hs_temp)]])
        # the white balance row, hidden for a camera without white balance (mono)
        self._wb_row = [grid.itemAtPosition(2, c).widget() for c in range(4)]
        lay.addWidget(g)
        self.exp.valueChanged.connect(lambda v: self._set("exposure", int(v * 1000)))
        self.gain.valueChanged.connect(lambda v: self._set("gain", v))
        self.offset.valueChanged.connect(lambda v: self._set("offset", v))
        self.wb_r.valueChanged.connect(lambda v: self._set("wb_r", v))
        self.wb_b.valueChanged.connect(lambda v: self._set("wb_b", v))
        self.bw.valueChanged.connect(lambda v: self._set("bandwidth", v))
        self.hs.toggled.connect(lambda v: self._set("high_speed", int(v)))
        self.bits.currentIndexChanged.connect(lambda _: self.apply_roi(keep_position=True))

        g = QGroupBox("Region of interest")
        self.roi_combo = QComboBox()
        self.roi_combo.addItems(ROI_PRESETS)
        self.roi_combo.setCurrentText(s.roi_size if s.roi_size in ROI_PRESETS else "640x480")
        self.applied_roi: tuple[str, int] | None = None  # (size, bin) last applied, saved in the settings
        self.bin = QComboBox()
        self.bin.addItems(["1"])
        b1 = QPushButton("Apply (centre of sensor)")
        b2 = QPushButton("Centre on object")
        self.apply_b, self.centre_b = b1, b2
        tip(b1, "Apply the chosen ROI size and binning, centred on the sensor.")
        tip(b2, "Apply the chosen ROI size, centred on the planet currently detected in the image "
                "(the green + on the live view).")
        b1.clicked.connect(lambda: self.apply_roi())
        b2.clicked.connect(lambda: self.apply_roi(on_object=True))
        self.crop = QCheckBox("Software stabilise (crop around planet)")
        self.crop.setChecked(s.crop_enabled)
        self.margin = _spin(16, 512, s.crop_margin, 16, suffix=" px")
        self.keeper = QCheckBox("Move ROI to follow planet")
        self.keeper.setChecked(s.roi_keeper)
        self.show_margin = QCheckBox("Show crop margin in preview")
        self.show_margin.setChecked(s.show_margin)
        _pair_grid(g, [[("Size", self.roi_combo), ("Binning", self.bin)],
                       [(None, b1), (None, b2)],
                       [(None, self.crop), ("Crop margin", self.margin)],
                       [(None, self.show_margin), (None, self.keeper)]])
        # crop on/off and margin change what is read from the sensor -> re-apply the ROI (same position).
        # Margin clicks are collected for 300 ms so the camera is restarted once, not on every step.
        self._margin_timer = QTimer(self)
        self._margin_timer.setSingleShot(True)
        self._margin_timer.setInterval(300)
        self._margin_timer.timeout.connect(lambda: self._stab(reapply=self.crop.isChecked()))
        self.crop.toggled.connect(lambda _: self._stab(reapply=True))
        self.margin.valueChanged.connect(lambda _: self._margin_timer.start())
        self.keeper.toggled.connect(lambda _: self._stab(reapply=False))
        lay.addWidget(g)

        # Auto exposure and the exposure advice together. In the field: Auto once (a short exposure, enough
        # gain), Measure the best exposure for tonight's air, Fix it: from then on Auto (once or continuous)
        # changes only the gain, keeping the brightness through haze and the planet's sinking.
        g = QGroupBox("Auto exposure and advice")
        self.ae_auto_b = QPushButton("Auto")
        self.ae_fixed_b = QPushButton("Fixed")
        self._ae_mode = QButtonGroup(self)
        for btn in (self.ae_auto_b, self.ae_fixed_b):
            btn.setCheckable(True)
            self._ae_mode.addButton(btn)
        self.ae_auto_b.setChecked(True)  # (not saved: a fixed exposure is for one object on one night)
        self._fixed_for = ""  # the object the exposure was fixed for (bodies key, "" Generic)
        mode = _clear_row("aeMode")
        mrow = QHBoxLayout(mode)
        mrow.setContentsMargins(0, 0, 0, 0)
        mrow.addWidget(self.ae_auto_b)
        mrow.addWidget(self.ae_fixed_b)
        mrow.addStretch(1)
        self.ae_mode_note = QLabel("")
        self.ae_mode_note.setWordWrap(True)
        self.ae_max = _spin(0.1, 1000, s.ae_max_exposure_ms, 1, 2, " ms")
        self.ae_target = _spin(30, 95, int(s.ae_target * 100), 5, suffix=" %")
        self.ae_once = QPushButton("Auto once")
        self.ae_cont = QCheckBox("Continuous (preview only)")
        self.ae_status = QLabel("")
        self.ae_status.setWordWrap(True)
        self.adv_b = QPushButton("Measure best exposure")
        self.adv_fix_b = QPushButton("Fix")
        self.adv_fix_b.setVisible(False)
        adv = _clear_row("advRow")
        arow = QHBoxLayout(adv)
        arow.setContentsMargins(0, 6, 0, 0)
        arow.addWidget(self.adv_b)
        arow.addWidget(self.adv_fix_b)
        arow.addStretch(1)
        self.adv_label = QLabel("Measures which exposure keeps the most detail in tonight's air. Takes a few "
                                "seconds.")
        self.adv_label.setWordWrap(True)
        self.adv_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.adv_plot = pg.PlotWidget()
        self.adv_plot.setFixedHeight(120)
        self.adv_plot.setMouseEnabled(False, False)
        self.adv_plot.setLogMode(x=True, y=False)
        self.adv_plot.setLabel("bottom", "exposure", "ms")
        # plain 1-2-5 ticks: the log axis's own labels ("4·10¹5·10¹…") run together on a narrow graph
        self.adv_plot.getAxis("bottom").setTicks([[(math.log10(v), f"{v:g}") for v in EXPOSURE_TICKS_MS], []])
        self.adv_plot.setLabel("left", "S/N")
        box_plot(self.adv_plot)
        self.adv_curve = self.adv_plot.plot(pen=pg.mkPen(theme.ORANGE, width=2), symbol="o", symbolSize=5,
                                            symbolBrush=theme.ORANGE)
        self.adv_now = pg.InfiniteLine(angle=90, pen=pg.mkPen(theme.MUTED, style=Qt.PenStyle.DashLine))
        self.adv_plot.addItem(self.adv_now)
        self.adv_plot.setVisible(False)
        _pair_grid(g, [[("Exposure", mode, 2)],
                       [(None, self.ae_mode_note, 2)],
                       [("Max exposure", self.ae_max), ("Target level", self.ae_target)],
                       [(None, self.ae_once), (None, self.ae_cont)],
                       [(None, self.ae_status, 2)],
                       [(None, adv, 2)],
                       [(None, self.adv_label, 2)],
                       [(None, self.adv_plot, 2)]])
        lay.addWidget(g)
        self.ae_once.clicked.connect(self._ae_start_once)
        self._ae_mode.buttonToggled.connect(lambda btn, on: on and self._ae_mode_changed())
        self.exp.valueChanged.connect(lambda _: self._show_ae_mode())
        self._ae: AutoExposure | None = None
        self._ae_once = False
        self._ae_skip = 0
        self.adv_b.clicked.connect(self._advise_clicked)
        self.adv_fix_b.clicked.connect(self._advice_fix)
        self._advising: threading.Thread | None = None
        self._adv_state: dict = {}
        self._adv_stop = threading.Event()
        self._advice = None
        self._show_ae_mode()

        g = QGroupBox("Output")
        f = QFormLayout(g)
        self.target = QLineEdit(s.target)
        self.out_dir = QLineEdit(s.out_dir)
        b = QPushButton("…")
        b.setFixedWidth(28)
        tip(b, "Choose the output folder.")
        b.setAccessibleName("Browse for output folder")
        b.clicked.connect(self._browse)
        ob = QPushButton()
        ob.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DirOpenIcon))
        ob.setFixedWidth(28)
        tip(ob, "Open the output folder in the file explorer.")
        ob.setAccessibleName("Open output folder")
        ob.clicked.connect(self._open_out_dir)
        row = QHBoxLayout()
        row.addWidget(self.out_dir)
        row.addWidget(b)
        row.addWidget(ob)
        self.debayer = QCheckBox("Save debayered RGB (default: raw Bayer, best for stacking)")
        self.debayer.setChecked(s.debayer_on_save)
        # what kind of object: decides how stabilising, ROI following and lock-on find it
        self.planet_b = QPushButton("Planet")
        self.surface_b = QPushButton("Surface (Moon, Sun)")
        self._object_group = QButtonGroup(self)
        for btn in (self.planet_b, self.surface_b):
            btn.setCheckable(True)
            self._object_group.addButton(btn)
        # which object: the Object view (its simulation turned like the camera sees it) and its facts
        self.body = QComboBox()
        self.body.addItem("Generic", "")
        for key in ORDER:
            self.body.addItem(BODIES[key].name, key)
        self.body.setMinimumContentsLength(8)
        # (the main window puts the list at the start of its toolbar: the first choice of the night)
        orow = QHBoxLayout()
        orow.addWidget(self.planet_b)
        orow.addWidget(self.surface_b)
        orow.addStretch(1)
        f.addRow("Follow", orow)
        f.addRow("Target", self.target)
        f.addRow("Folder", row)
        f.addRow(self.debayer)
        lay.addWidget(g)

        g = QGroupBox("Display / histogram")
        v = QVBoxLayout(g)
        row = QHBoxLayout()
        self.stretch = QCheckBox("Stretch")
        self.gamma = QSlider(Qt.Orientation.Horizontal)
        self.gamma.setRange(30, 300)
        self.gamma.setValue(int(round(s.gamma * 100)))
        self.stretch.setChecked(s.stretch)
        self.legend = QCheckBox("Legend")
        self.legend.setChecked(s.show_legend)
        self.object_view = QCheckBox("Object view")
        self.object_view.setChecked(s.object_view)
        self.clipping = QCheckBox("Clipping")
        self.clipping.setChecked(s.mark_clipped)
        win.view.stretch, win.view.gamma, win.view.show_legend = s.stretch, self.gamma.value() / 100, s.show_legend
        win.view.mark_clipped = s.mark_clipped
        row.addWidget(self.stretch)
        row.addWidget(self.clipping)
        row.addWidget(self.legend)
        row.addWidget(self.object_view)
        self.gamma_label = QLabel("Gamma")
        row.addWidget(self.gamma_label)
        row.addWidget(self.gamma)
        v.addLayout(row)
        self.hist = pg.PlotWidget()
        self.hist.setFixedHeight(80)
        self.hist.setMouseEnabled(False, False)
        self.hist.hideAxis("left")
        self.hist_curve = self.hist.plot(pen=pg.mkPen(theme.ORANGE, width=1.5), fillLevel=0,
                                         brush=(255, 138, 0, 80))
        v.addWidget(self.hist)
        self.level = QLabel("")
        self.level.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(self.level)
        lay.insertWidget(0, g)  # built last (it uses the view), shown first
        lay.addStretch(1)
        self.stretch.toggled.connect(lambda v: setattr(win.view, "stretch", v))
        self.legend.toggled.connect(lambda v: (setattr(win.view, "show_legend", v), win.view.update()))
        self.clipping.toggled.connect(lambda v: setattr(win.view, "mark_clipped", v))
        self.object_view.toggled.connect(lambda v: win.object_view_changed())
        self.gamma.valueChanged.connect(lambda v: setattr(win.view, "gamma", v / 100))
        self._n = 0
        self._tips()

    def _tips(self) -> None:
        tip(self.exp, "Exposure time of each frame.\nPlanets: short (about 2–15 ms) to freeze the seeing. "
                      "Moon: about 1–5 ms.\nLonger = brighter, but blurrier and a lower frame rate.")
        tip(self.gain, "Sensor amplification. Higher gain = brighter image at the same exposure, but more noise.\n"
                       "For planets prefer a short exposure with high gain: stacking removes the noise.")
        tip(self.offset, "Black level added to every pixel so the darkest parts are not cut off at zero.\n"
                         "Leave at the default unless the histogram is squashed against the left edge.")
        tip(self.wb_r, "White balance: gain of the red channel in the camera. Only changes the colour balance; "
                       "raw Bayer captures can be rebalanced later when stacking.")
        tip(self.wb_b, "White balance: gain of the blue channel in the camera. Only changes the colour balance; "
                       "raw Bayer captures can be rebalanced later when stacking.")
        tip(self.bw, "How much of the USB bandwidth the camera may use (ZWO, SVBONY: %; QHY: USB traffic; "
                     "ToupTek family: speed level).\nLower it if frames are dropped or the camera freezes on a slow "
                     "port or hub; raise it for the highest frame rate.")
        tip(self.hs, "High-speed mode: faster sensor readout (e.g. ZWO's 10-bit conversion). Gives a higher "
                     "frame rate with slightly more noise; usually worth it for planets. Only for cameras that "
                     "have it.")
        tip(self.bits, "8 bit: smallest files and highest frame rate, normally best for planets.\n"
                       "16 bit: the sensor's full dynamic range; half the frame rate and twice the file size.")
        tip(self.temp, "Sensor temperature reported by the camera.")
        tip(self.roi_combo, "Size of the region of interest (ROI) read from the sensor.\nSmaller = higher frame rate "
                            "and smaller files. Pick a size a bit larger than the planet. Press Apply to use it.")
        tip(self.bin, "Pixel binning: N×N pixels are combined into one. Brighter and faster, but lower "
                      "resolution. Normally 1 for planetary imaging.")
        tip(self.crop, "Software stabilising: read a slightly larger ROI and save a crop re-centred on the planet "
                       "in every frame. Removes small drift and jitter; the saved frames have the size chosen "
                       "above.")
        tip(self.margin, "Extra border read from the sensor on each side of the ROI when software stabilising: "
                         "the planet can drift this far before it is cut off.\nThe saved frame size and the "
                         "planet's size do not change. Larger = more room for drift, but more pixels to read "
                         "(lower frame rate).\nLocked while recording.")
        tip(self.show_margin, "While software stabilising: also show the margin read around the saved area.\n"
                              "The saved area (white box) and the planet stay still in the middle; the edges of "
                              "the read area move instead, showing how much of the margin the drift uses.\n"
                              "Off: show only the saved (cropped) frame, as it will be recorded.")
        tip(self.keeper, "When the planet drifts close to the edge of the ROI, move the ROI on the sensor to "
                         "follow it. The mount is not moved (that is lock-on, on the Mount tab).")
        tip(self.ae_auto_b, "Auto exposure: the shortest exposure that reaches the target level (up to Max "
                            "exposure), then just enough gain.")
        tip(self.ae_fixed_b, "Fixed exposure: the exposure stays as set (on the Camera group above, or by Fix "
                             "after Measure best exposure); Auto once and Continuous change only the gain.\n"
                             "Picking another object goes back to Auto: the best exposure depends on its "
                             "brightness.")
        tip(self.ae_mode_note, "Which exposure Auto keeps, and why.")
        tip(self.ae_max, "Longest exposure Auto may choose. Beyond this it raises the gain instead.\n"
                         "Keep it short for planets to freeze the seeing. Not used while the exposure is fixed.")
        tip(self.ae_target, "Brightness Auto aims for: the brightest part of the object as a percentage of full "
                            "scale. 70–80 % leaves room so bright areas are not clipped.")
        tip(self.ae_once, "Adjust exposure and gain (only the gain while the exposure is fixed) until the target "
                          "level is reached, then stop.\n"
                          "Waits while recording, so all frames in a SER file have the same settings.")
        tip(self.ae_cont, "Keep adjusting while previewing (for example through thin cloud, or as the planet "
                          "sinks): exposure and gain, or only the gain while the exposure is fixed.\n"
                          "Paused while recording, so all frames in a SER file have the same settings.")
        tip(self.ae_status, "Measured brightness of the object and the share of clipped (over-exposed) pixels; "
                            "a warning when the gain can go no further.")
        tip(self.adv_b, "Find the exposure that gives the stack the most fine detail tonight. The camera records "
                        "a second at the set exposure, then a burst of about two seconds at a short one (a "
                        "quarter of it, at most 2 ms; a longer one if the object is faint). Adding neighbouring "
                        "burst frames together shows how much detail longer exposures would keep, smear by the "
                        "moving air included; the noise is measured at both exposures. Not while recording. The "
                        "exposure is set back afterwards. Set the exposure and gain so nothing is clipped first.")
        tip(self.adv_fix_b, "Fix the exposure at the advised one: the gain is raised (or lowered) to keep the image "
                            "as bright as before, and from then on Auto changes only the gain. Measure again if "
                            "the air changes (the wind high up, the planet's height).")
        tip(self.adv_label, "The advice: the best exposure and how much more signal-to-noise the stack's fine "
                            "detail gets with it than with the exposure set now.")
        tip(self.adv_plot, "Signal-to-noise of the fine detail in a stack of everything recorded in the same "
                           "time, for each exposure the burst could imitate, relative to the exposure set now "
                           "(dashed line). Longer exposures collect more light per frame but smear the moving "
                           "air; shorter ones freeze it but add read noise and, at high frame rates, may be "
                           "limited by the camera.")
        tip(self.target, "Name of the object, used in the file names (e.g. Jupiter).\n"
                         "A planet's, the Moon's or the Sun's name also picks it as the object (top left).")
        tip(self.body, "What you are imaging. A planet, the Moon or the Sun gets the Object view in the corner "
                       "of the preview: a simulation of it as it looks now (phase, axis, moons, the Great Red "
                       "Spot, today's sunspots), turned and mirrored like your camera shows it, with facts such "
                       "as its size, altitude and how long you can capture before its rotation blurs the "
                       "detail.\nPicking one also fills in the target name and Planet or Surface.\n"
                       "Generic: any other object (no Object view).")
        tip(self.object_view, "Show the Object view in the top right corner of the preview (when a planet, the "
                              "Moon or the Sun is picked as the object, at the top left).")
        tip(self.out_dir, "Folder where the SER files and their capture logs are saved.")
        tip(self.planet_b, "Planet: software stabilising, ROI following and lock-on follow the centre of the "
                           "planet's disk (the green +).")
        tip(self.surface_b, "Surface (Moon, Sun): the frame is full of surface, there is no disk to find. "
                            "Software stabilising, ROI following and lock-on hold the whole field instead "
                            "(click a spot to centre it).\nChosen automatically when the target is the Moon "
                            "or the Sun; you can override it.")
        self.set_object_type(self.ctx.settings.object_type, announce=False)
        self.planet_b.clicked.connect(lambda: self.set_object_type("planet"))
        self.surface_b.clicked.connect(lambda: self.set_object_type("surface"))
        self.target.editingFinished.connect(self._target_edited)
        st = self.ctx.settings
        key = st.target_body
        if key is None:  # older settings: from the target name
            b = by_name(st.target)
            key = b.key if b is not None else ""
        self.set_body(key, announce=False)
        self.body.activated.connect(lambda _: self._body_picked())
        self._debayer_tip = ("Off (recommended): save the raw Bayer data. Stacking programs (AutoStakkert!, PIPP) "
                             "convert it to colour better.\nOn: save colour RGB frames (3× larger files).")
        tip(self.debayer, self._debayer_tip)
        tip(self.stretch, "Brighten the preview to show faint detail. Display only: the saved data is not changed.")
        tip(self.legend, "Show a key in the corner of the live view explaining the markers drawn on the image.")
        tip(self.gamma, "Contrast curve of the preview: left = darker mid-tones, right = brighter.\n"
                        "Display only: the saved data is not changed.")
        self.gamma_label.setToolTip(self.gamma.toolTip())
        tip(self.hist, "Histogram of the pixel values (log scale). Left = black, right = full scale.\n"
                       "A spike at the right edge means clipped (over-exposed) pixels.")
        tip(self.level, "Peak brightness of the image, and how many pixels are clipped (at full scale: "
                        "over-exposed, their detail is lost) with their share of the object's pixels.")
        tip(self.clipping, "Mark clipped (over-exposed) areas in the live view with moving red stripes. "
                           "Display only: the saved data is not changed.")

    # -- helpers ---------------------------------------------------------------
    def locked(self) -> str:
        """Why the camera's settings may not change now, "" when they may. A SER file, a mosaic and the exposure
        measurement each need the same settings from the first frame to the last."""
        ctx = self.ctx
        eng, seq = ctx.engine, ctx.sequencer
        if (eng is not None and eng.recording) or (seq is not None and seq.active and seq.state == "recording"):
            return "not while recording (every frame of a file has the same settings)"
        if ctx.mosaic is not None and ctx.mosaic.active:
            return "not while the Moon mosaic runs (every tile has the same settings)"
        if self._advising is not None:
            return "not while the best exposure is being measured"
        return ""

    def show_locked(self) -> None:
        """Grey out what may not change now (see locked())."""
        free = not self.locked()
        for w in (self.exp, self.gain, self.offset, self.wb_r, self.wb_b, self.bw, self.hs):
            w.setEnabled(free and w not in self._missing)
        for w in (self.bits, self.roi_combo, self.bin, self.apply_b, self.crop, self.margin, self.keeper,
                  self.planet_b, self.surface_b):
            w.setEnabled(free)
        self.centre_b.setEnabled(free and self.object_type() != "surface")

    def _show_camera_values(self) -> None:
        cam = self.ctx.camera
        ctr = cam.controls()
        self._loading = True
        try:
            for name, w, scale in (("exposure", self.exp, 1000), ("gain", self.gain, 1), ("offset", self.offset, 1),
                                   ("wb_r", self.wb_r, 1), ("wb_b", self.wb_b, 1), ("bandwidth", self.bw, 1)):
                if name in ctr:
                    w.setValue(cam.get_control(name) / scale)
            if "high_speed" in ctr:
                self.hs.setChecked(bool(cam.get_control("high_speed")))
        finally:
            self._loading = False

    _missing: tuple = ()  # the settings this camera does not have (always greyed out)

    def _set(self, name: str, v: int) -> None:
        cam = self.ctx.camera
        if cam is None or self._loading:
            return
        why = self.locked()
        if why:  # (a key still in the box when the recording started: back to the camera's value)
            self.win.log(f"{name.replace('_', ' ').capitalize()} not changed: {why}")
            self._show_camera_values()
            return
        if name in ("exposure", "gain"):
            self._ae_once = False  # (set by hand: Auto once must not change it again)
        try:
            cam.set_control(name, int(v))
        except Exception as e:  # noqa: BLE001
            self.win.log(f"{name}: {e}")

    _loading = False
    _camera_values = False  # the camera widgets hold a camera's values (connected this session)

    def on_connected(self) -> None:
        cam = self.ctx.camera
        self.show_sensor()
        if cam is None:
            return
        s = self.ctx.settings
        self._loading = True
        try:
            ctr = cam.controls()
            self._missing = tuple(w for name, w in (
                ("exposure", self.exp), ("gain", self.gain), ("offset", self.offset), ("wb_r", self.wb_r),
                ("wb_b", self.wb_b), ("bandwidth", self.bw), ("high_speed", self.hs)) if name not in ctr)
            # the values saved last session are pushed to the camera; without one, show the camera's own.
            # Gain, offset, white balance and bandwidth only to a camera of the same kind (each maker has its
            # own scale); the exposure is the same everywhere
            same = controls_family(s.controls_backend or "zwo") == controls_family(s.camera_choice)
            saved = {"exposure": None if s.exposure_ms is None else s.exposure_ms * 1000,
                     "gain": s.gain if same else None, "offset": s.offset if same else None,
                     "wb_r": s.wb_r if same else None, "wb_b": s.wb_b if same else None,
                     "bandwidth": s.bandwidth if same else None}
            for name, w, scale in (("exposure", self.exp, 1000), ("gain", self.gain, 1), ("offset", self.offset, 1),
                                   ("wb_r", self.wb_r, 1), ("wb_b", self.wb_b, 1), ("bandwidth", self.bw, 1)):
                c = ctr.get(name)
                if c is None:
                    continue
                w.setRange(c.min / scale, c.max / scale)
                v = saved[name]
                if v is not None and c.writable:
                    v = int(min(max(v, c.min), c.max))
                    try:
                        cam.set_control(name, v)
                    except Exception as e:  # noqa: BLE001
                        self.win.log(f"{name}: {e}")
                w.setValue(cam.get_control(name) / scale)
            self.bw.setSuffix(" %" if ctr.get("bandwidth") and ctr["bandwidth"].unit == "%" else "")
            if "high_speed" in ctr:
                if s.high_speed is not None and same:
                    try:
                        cam.set_control("high_speed", int(s.high_speed))
                    except Exception as e:  # noqa: BLE001
                        self.win.log(f"high_speed: {e}")
                self.hs.setChecked(bool(cam.get_control("high_speed")))
            self.bin.clear()
            self.bin.addItems([str(b) for b in cam.info.bins])
            if str(s.binning) in [str(b) for b in cam.info.bins]:
                self.bin.setCurrentText(str(s.binning))
            if s.roi_size is None:  # nothing saved: keep the camera's own ROI and bit depth
                self.bits.setCurrentIndex(1 if cam.bit_depth == 16 else 0)
        finally:
            self._loading = False
        self.show_locked()
        self._camera_values = True
        if s.roi_size is not None:
            self.apply_roi(keep_position=False)  # last session's ROI size, binning and bit depth, centred

    def store_settings(self, s) -> None:
        """Copy this tab's values into the settings (saved by the main window)."""
        s.target = self.target.text()
        s.object_type = self.object_type()
        s.target_body = self.body_key()
        s.object_view = self.object_view.isChecked()
        s.out_dir = self.out_dir.text()
        s.debayer_on_save = self.debayer.isChecked()
        s.ae_max_exposure_ms = self.ae_max.value()
        s.ae_target = self.ae_target.value() / 100
        if self._camera_values:  # only values that came from (or went to) a camera
            s.controls_backend = controls_family(s.camera_choice)
            s.exposure_ms = self.exp.value()
            s.gain, s.offset = int(self.gain.value()), int(self.offset.value())
            s.wb_r, s.wb_b, s.bandwidth = int(self.wb_r.value()), int(self.wb_b.value()), int(self.bw.value())
            if self.hs not in self._missing:
                s.high_speed = self.hs.isChecked()
        s.bit_depth = 16 if self.bits.currentIndex() == 1 else 8
        if self.applied_roi is not None:
            s.roi_size, s.binning = self.applied_roi
        s.crop_enabled, s.crop_margin = self.crop.isChecked(), int(self.margin.value())
        s.roi_keeper, s.show_margin = self.keeper.isChecked(), self.show_margin.isChecked()
        s.stretch, s.gamma, s.show_legend = self.stretch.isChecked(), self.gamma.value() / 100, self.legend.isChecked()
        s.mark_clipped = self.clipping.isChecked()

    def _stab(self, reapply: bool = False) -> None:
        """Push the stabiliser settings to the engine; ``reapply`` re-reads the ROI so the sensor area
        read is (saved size + 2 × margin) while the saved size stays what was chosen under Size."""
        eng = self.ctx.engine
        if eng is None:
            return
        if self.locked():
            return  # (the controls are greyed out then); never change frame size mid-file
        st = eng.stabilizer.s
        st.mode = self.object_type()
        st.crop_enabled = self.crop.isChecked()
        st.margin = self.margin.value()
        st.roi_keeper = self.keeper.isChecked()
        eng.stabilizer.reset()
        if reapply:
            self.apply_roi(keep_position=True)

    # ------------------------------------------------------------------ planet / surface
    def object_type(self) -> str:
        return "surface" if self.surface_b.isChecked() else "planet"

    def set_object_type(self, kind: str, announce: bool = True) -> None:
        """Planet: follow the disk. Surface (Moon, Sun): follow surface features. Drives the stabiliser,
        ROI following, the 'Centre on object' button and the default lock-on source."""
        surface = kind == "surface"
        changed = surface != self.surface_b.isChecked() or not (self.planet_b.isChecked() or surface)
        (self.surface_b if surface else self.planet_b).setChecked(True)
        self.centre_b.setEnabled(not surface and not self.locked())
        eng = self.ctx.engine
        if eng is not None and eng.recording:
            return  # never change how frames are cropped inside a SER file (the buttons are locked then)
        if eng is not None:
            eng.stabilizer.s.mode = kind
            eng.stabilizer.reset()
        if surface and self.body_key() != "sun":
            self.win.ensure_lunar_maps()  # (the Moon's plate solving and names; downloaded once)
        mp = getattr(self.win, "mount_panel", None)
        if mp is not None and not mp.lock_b.isChecked():
            mp.update_track_mode()
        if changed and announce:
            self.win.log("Follow: surface — stabilising and ROI following use surface features" if surface
                         else "Follow: planet — stabilising and ROI following use the planet's disk")

    def _target_edited(self) -> None:
        """Preset the object type from the target name (Moon, Sun -> surface). Can be overridden. A body's
        name also picks the body (another name keeps the one picked: "Jupiter IR" is still Jupiter)."""
        name = self.target.text().strip().lower()
        b = by_name(name)
        if b is not None and b.key != self.body_key():
            if b.key == "sun":
                self.target.blockSignals(True)  # (the question takes the focus: that ends the editing once more)
                fitted = self.win.solar_filter_fitted()
                self.target.blockSignals(False)
                if not fitted:
                    was = self.ctx.settings.target_body
                    self.target.setText(BODIES[was].name if was else "Target")
                    return
            self.set_body(b.key, fill_name=False)
            return
        kind = "surface" if any(w in name for w in SURFACE_WORDS) else "planet"
        if kind != self.object_type():
            self.set_object_type(kind)

    # ------------------------------------------------------------------ which object
    def body_key(self) -> str:
        """The picked body (bodies.catalog key), "" for Generic."""
        return self.body.currentData() or ""

    def _body_picked(self) -> None:
        if self.body_key() == "sun" and not self.win.solar_filter_fitted():
            self.body.setCurrentIndex(max(0, self.body.findData(self.ctx.settings.target_body or "")))
            return
        self.set_body(self.body_key())

    def set_body(self, key: str, announce: bool = True, fill_name: bool = True, follow_sim: bool = True) -> None:
        """Pick the object: the target name, Planet or Surface, the simulator's sky (when simulating) and the
        Object view follow."""
        i = self.body.findData(key or "")
        self.body.setCurrentIndex(max(i, 0))
        key = self.body_key()
        self.ctx.settings.target_body = key
        if self.exposure_fixed() and key != self._fixed_for:
            was = BODIES[self._fixed_for].name if self._fixed_for else "the previous object"
            self.set_exposure_fixed(False, announce=False)
            self.win.log(f"Exposure no longer fixed: it was chosen for {was}. Auto sets the exposure again; "
                         "Measure best exposure for the new object.")
        if key:
            body = BODIES[key]
            if fill_name and by_name(self.target.text()) is not body:
                self.target.setText(body.name)
            kind = "surface" if body.surface else "planet"
            if kind != self.object_type():
                self.set_object_type(kind, announce=announce)
            if announce:
                self.win.log(f"Object: {body.name}" + (" — the Object view shows it in the corner of the "
                                                        "preview" if self.object_view.isChecked() else ""))
            if key == "moon":
                self.win.ensure_lunar_maps()  # (again, if the download failed before)
            if key == "sun" and announce:
                self.win.log("⚠ The Sun: only with a certified solar filter over the front of the telescope "
                             "(and the finder covered). Never look through the eyepiece without one.")
        self.win.body_changed(key, sync_sim=follow_sim)
        self.first_picture()
        if self.ctx.engine is not None and not self.ctx.engine.recording:
            self.ctx.engine.new_object()

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Output folder", str(resolve_out_dir(self.out_dir.text())))
        if d:
            self.out_dir.setText(d)

    def _open_out_dir(self) -> None:
        d = resolve_out_dir(self.out_dir.text())
        d.mkdir(parents=True, exist_ok=True)  # nothing recorded yet: open the (empty) folder anyway
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d.resolve())))

    def apply_roi(self, on_object: bool = False, keep_position: bool = False) -> None:
        cam, eng = self.ctx.camera, self.ctx.engine
        if cam is None or eng is None:
            return
        if self.locked():
            self.win.log(f"Region of interest not changed: {self.locked()}")
            return
        b = int(self.bin.currentText() or 1)
        txt = self.roi_combo.currentText()
        bd = 16 if self.bits.currentIndex() == 1 else 8
        cur = cam.roi
        st = eng.stabilizer.s
        if txt == "Full":
            roi = cam.full_roi(b)
            st.output = None  # nothing extra to read: the saved crop is the full frame minus the margin
        else:
            w, h = (int(v) for v in txt.split("x"))
            st.output = (w, h)  # the saved size is always what was chosen here
            if self.crop.isChecked():
                w, h = w + 2 * self.margin.value(), h + 2 * self.margin.value()  # read a border around it
            cx = cy = None
            if keep_position:
                cx, cy = cur.cx * cur.bin / b, cur.cy * cur.bin / b
            elif on_object:
                f = eng.latest()
                if f is not None and "object" in f.meta:
                    cx, cy = f.meta["object"][0] * f.roi.bin / b, f.meta["object"][1] * f.roi.bin / b
                else:
                    self.win.log("No object found in the current frame")
            roi = cam.centered_roi(w, h, cx, cy, b)
        try:
            r = eng.set_roi(roi, bd)
            self.applied_roi = (txt, b)
            self.win.log(f"ROI {r.w}x{r.h} at ({r.x},{r.y}) bin{r.bin}, {bd} bit")
        except Exception as e:  # noqa: BLE001
            self.win.log(f"ROI: {e}")

    def _ae_settings(self) -> AutoExposureSettings:
        cam = self.ctx.camera
        controls = cam.controls() if cam else {}
        g, e = controls.get("gain"), controls.get("exposure")
        return AutoExposureSettings(target=self.ae_target.value() / 100, max_exposure_us=int(self.ae_max.value() * 1000),
                                    min_exposure_us=e.min if e else AutoExposureSettings.min_exposure_us,
                                    min_gain=g.min if g else 0, max_gain=g.max if g else 450, gain_range=g,
                                    fixed_exposure=self.ae_fixed_b.isChecked())

    def exposure_fixed(self) -> bool:
        return self.ae_fixed_b.isChecked()

    def set_exposure_fixed(self, on: bool, announce: bool = True) -> None:
        (self.ae_fixed_b if on else self.ae_auto_b).setChecked(True)
        self._ae_mode_changed(announce=announce)

    def _ae_mode_changed(self, announce: bool = True) -> None:
        fixed = self.ae_fixed_b.isChecked()
        if fixed:
            self._fixed_for = self.body_key()
        self._ae = None  # (a new one with the new mode)
        self._show_ae_mode()
        if announce:
            self.win.log(f"Exposure fixed at {self.exp.value():g} ms: Auto changes only the gain" if fixed
                         else "Auto exposure: Auto sets the exposure and the gain again")

    def _show_ae_mode(self) -> None:
        fixed = self.ae_fixed_b.isChecked()
        self.ae_max.setEnabled(not fixed)
        self.ae_once.setText("Auto gain once" if fixed else "Auto once")
        if fixed:
            self.ae_mode_note.setText(f"The exposure stays at {self.exp.value():g} ms; Auto changes only the gain.")
        else:
            self.ae_mode_note.setText("The shortest exposure that reaches the target level, then just enough gain.")
        self._show_fix()

    def _show_fix(self) -> None:
        """"Fix at …" after an advice: always while Auto may still change the exposure; once the exposure is
        fixed, only when the advice differs from it by 15 % or more."""
        a = self._advice
        if a is None or self._advising is not None:
            self.adv_fix_b.setVisible(False)
            return
        now_s = self.exp.value() / 1000
        differs = now_s <= 0 or abs(a.best_exposure_s - now_s) / now_s >= 0.15
        self.adv_fix_b.setVisible(not self.ae_fixed_b.isChecked() or differs)

    def show_exposure(self, exposure_us: int, gain: int) -> None:
        """Show exposure and gain set elsewhere (the Moon mosaic) without sending them to the camera again."""
        self._loading = True
        self.exp.setValue(exposure_us / 1000)
        self.gain.setValue(gain)
        self._loading = False

    # ------------------------------------------------------------------ exposure advice
    def measuring(self) -> bool:
        return self._advising is not None

    def _advise_clicked(self) -> None:
        if self._advising is not None:
            self._adv_stop.set()
            return
        from ..imaging import detail, exposure_advice

        ctx = self.ctx
        eng, cam = ctx.engine, ctx.camera
        why = ("Start the preview first." if eng is None or not eng.running or cam is None
               else "Not while recording." if eng.recording or (ctx.sequencer is not None and ctx.sequencer.active)
               else "Not while the Moon mosaic runs." if ctx.mosaic is not None and ctx.mosaic.active else "")
        if why:
            self.adv_label.setText(why)
            return
        s = ctx.settings
        band = detail.band_for(s.aperture_mm, s.effective_focal_mm, cam.info.pixel_um, cam.roi.bin if cam.roi else 1)
        state = self._adv_state = {"progress": "starting"}
        stop = self._adv_stop
        stop.clear()

        def run() -> None:
            try:
                state["result"] = exposure_advice.run_burst(eng, cam, band,
                                                            progress=lambda t: state.__setitem__("progress", t),
                                                            stop=stop.is_set)
            except exposure_advice.BurstError as e:
                state["error"] = str(e)
            except Exception:  # noqa: BLE001
                log.exception("exposure advice")
                state["error"] = "failed (see the log file)"

        self._advising = threading.Thread(target=run, name="exposure-advice", daemon=True)
        self._advising.start()
        self.show_locked()
        self.win.show_recording()  # (Record waits until it is done)
        self.adv_b.setText("Stop")
        self.adv_fix_b.setVisible(False)
        self.adv_label.setText("Measuring …")

    def _advice_tick(self) -> None:
        t, st = self._advising, self._adv_state
        if t is None:
            return
        if t.is_alive():
            self.adv_label.setText(f"Measuring: {st.get('progress', '')} …")
            return
        self._advising = None
        self.show_locked()
        self.win.show_recording()
        self.adv_b.setText("Measure best exposure")
        cam = self.ctx.camera
        if cam is not None and self._camera_values:
            self._loading = True  # (the burst set the exposure back on the camera: show it)
            self.exp.setValue(cam.get_control("exposure") / 1000)
            self._loading = False
        sim = self.ctx.sky is not None
        if "error" in st:
            msg = "stopped" if st["error"] == "stopped" else f"could not measure: {st['error']}"
            if sim and "frames/s" in msg:
                msg += ". In the simulator that is this computer's speed, not a camera's"
            self.adv_label.setText(msg[0].upper() + msg[1:] + ".")
            self.win.log(f"Exposure advice: {msg}")
            return
        a = self._advice = st["result"]
        txt = a.summary()
        if sim:
            txt += (f" Simulator: this computer drew {a.fps_cap:.0f} frames/s, which sets the limit here. A real "
                    "camera is often faster, and may then be advised a shorter exposure.")
        self.adv_label.setText(txt)
        self.win.log(f"Exposure advice: {txt}")
        pts = sorted(a.snr.items())
        self.adv_curve.setData([t * 1e3 for t, _ in pts], [v for _, v in pts])
        self.adv_now.setValue(math.log10(a.current_exposure_s * 1e3))
        self.adv_plot.setVisible(True)
        from ..imaging.exposure_advice import fmt_ms

        self.adv_fix_b.setText(f"Fix at {fmt_ms(a.best_exposure_s * 1e3)}")
        self._show_fix()

    def _advice_fix(self) -> None:
        """Fix the exposure at the advised one (the gain keeps the brightness), then Auto sets only the gain."""
        a, cam = self._advice, self.ctx.camera
        if a is None or cam is None:
            return
        if self.locked():
            self.win.log(f"Exposure not changed: {self.locked()}")
            return
        ctr = cam.controls()
        e = ctr.get("exposure")
        new_us = int(a.best_exposure_s * 1e6) if e is None else e.clamp(a.best_exposure_s * 1e6)
        old_us = cam.get_control("exposure")
        g = ctr.get("gain")
        msg = f"Exposure fixed at {new_us / 1000:g} ms (was {old_us / 1000:g} ms)"
        if g is not None and g.writable and new_us > 0:
            old_g = cam.get_control("gain")
            want = g.to_db(old_g) + 20 * math.log10(old_us / new_us)  # the same brightness
            new_g = g.clamp(g.from_db(want))
            self.gain.setValue(new_g)
            msg += f", gain {old_g} → {new_g}"
            left = want - g.to_db(new_g)
            if abs(left) > 0.5:
                msg += f" (the image is {10 ** (left / 20):.1f}× {'darker' if left > 0 else 'brighter'}: the gain " \
                       f"is at its {'top' if left > 0 else 'bottom'})"
        self.exp.setValue(new_us / 1000)
        self.adv_fix_b.setVisible(False)
        self.set_exposure_fixed(True, announce=False)
        self.win.log(msg + ". Auto now changes only the gain.")
        self._ae_start_once()  # (bring the gain to the target level)

    _picture_of = ""  # the simulated object first_picture() was last done for

    def first_picture(self, connected: bool = False) -> None:
        """The simulator shows another object (or is just connected): take the area in the middle of the sensor,
        where the object is, and press Auto once for the user, so that the first picture is neither burnt out nor
        black (Venus and Uranus differ by a factor of thousands). Not with a real camera: the telescope may not
        point at the object yet, and on empty sky Auto ends at the highest gain."""
        eng, cam, scene = self.ctx.engine, self.ctx.camera, self.ctx.settings.sim_scene
        if self.ctx.sky is None or eng is None or self.locked() or (scene == self._picture_of and not connected):
            return
        self._picture_of = scene
        middle = cam.centered_roi(cam.roi.w, cam.roi.h, None, None, cam.roi.bin)
        if (middle.x, middle.y) != (cam.roi.x, cam.roi.y):  # (it follows a drifting object)
            eng.set_roi(middle)
        if not self.exposure_fixed():
            self._ae_start_once()
            self._ae_skip = 8  # (the next previews may still show the previous object)

    def _ae_start_once(self) -> None:
        self._ae = AutoExposure(self._ae_settings())
        self._ae_once = True
        self._ae_skip = 0

    def run_auto_exposure(self, f: Frame) -> None:
        """Called on every preview frame (from the main window)."""
        if self.ctx.camera is None or self._advising is not None:
            return  # (nor during the exposure advice's burst: it sets the exposure itself)
        if self.ctx.engine.recording:
            return  # never change exposure or gain inside a SER file ("Auto once" waits until it ends)
        if self.ctx.mosaic is not None and self.ctx.mosaic.active:
            self._ae_once = False  # one exposure for every tile of a mosaic (the mosaic sets it itself)
            self.ae_status.setText("exposure fixed during the Moon mosaic")
            return
        active = self._ae_once or self.ae_cont.isChecked()
        if not active:
            return
        if self._ae is None or (self.ae_cont.isChecked() and not self._ae_once):
            if self._ae is None:
                self._ae = AutoExposure(self._ae_settings())
            self._ae.s = self._ae_settings()
        if self._ae_skip > 0:
            self._ae_skip -= 1
            return
        cam = self.ctx.camera
        if (not f.exposure_sure or f.exposure_us != cam.get_control("exposure")
                or f.gain != cam.get_control("gain")):
            return  # frame from before the last change
        ch = self._ae.step(f.data, f.bit_depth, f.exposure_us, f.gain)
        if ch:
            self._loading = True
            try:
                cam.set_control("exposure", ch[0])
                cam.set_control("gain", ch[1])
                self.exp.setValue(cam.get_control("exposure") / 1000)  # (what the camera made of it)
                self.gain.setValue(cam.get_control("gain"))
            finally:
                self._loading = False  # (else the exposure and gain boxes would stay dead)
            self._ae_skip = 2
        lv, lim = self._ae.last, self._ae.limited
        txt = f"level {lv.level * 100:.0f}%  clipped {lv.clipped * 100:.2f}%"
        if lim is not None:
            fixed = self._ae.s.fixed_exposure
            why = ("the gain is at its top: " + ("a longer exposure (or Auto) would make it brighter" if fixed
                                                 else "allow a longer Max exposure")
                   if lim == "top" else
                   "the gain is at its bottom: " + ("a shorter exposure (or Auto) would make it darker" if fixed
                                                    else "the image stays too bright"))
            txt += f"  ·  <span style='color:{theme.ORANGE}'>{why}</span>"
        elif self._ae.converged:
            txt += "  ✓ converged"
        self.ae_status.setText(txt)
        if self._ae_once and self._ae.converged:
            self._ae_once = False

    def on_frame(self, f: Frame) -> None:
        self._n += 1
        if self._n % 3:
            return
        d = f.data
        # every 2nd row/column (4th for big frames) is plenty for a display; bincount is ~10x faster
        # than np.histogram on integer data
        step = 4 if d.size > 1_000_000 else 2
        sub = np.ascontiguousarray(d[::step, ::step]).ravel()
        if d.dtype == np.uint8:
            hist = np.bincount(sub, minlength=256).reshape(128, 2).sum(axis=1)
        else:
            hist = np.bincount(sub >> 9, minlength=128)[:128]
        self.hist_curve.setData(np.log10(hist + 1))
        lv = measure_level(d, f.bit_depth)
        n = count_clipped(d, f.bit_depth)
        if n:
            share = f" ({lv.clipped * 100:.2f}% of the object)" if lv.clipped >= 0.0001 else ""
            count = f"{n:,}".replace(",", " ")  # (a thin space between thousands)
            self.level.setText(f"peak {lv.level * 100:.0f}% of full scale  ·  <span style='color:{theme.ORANGE}'>"
                               f"{count} pixel{'s' if n > 1 else ''} clipped{share}</span>")
        else:
            self.level.setText(f"peak {lv.level * 100:.0f}% of full scale  ·  no pixels clipped")

    def on_tick(self) -> None:
        eng = self.ctx.engine
        self._advice_tick()
        self.show_locked()
        recording = eng is not None and eng.recording
        self.adv_b.setEnabled(not recording or self._advising is not None)
        cam = self.ctx.camera
        if cam is not None and "temperature" in cam.controls():
            try:
                self.temp.setText(f"{cam.get_control('temperature') / 10:.1f} °C")
            except Exception:  # noqa: BLE001
                pass

    def record_spec(self, max_frames: int | None, max_seconds: float | None, tag: str = "") -> RecordSpec:
        s = self.ctx.settings
        return RecordSpec(out_dir=str(resolve_out_dir(self.out_dir.text())), target=self.target.text() or "Target", tag=tag,
                          max_frames=max_frames or None, max_seconds=max_seconds or None,
                          debayer=self.debayer_on(), observer=s.observer,
                          telescope=telescope_text(s), extra=self.win.clock_record_info(),
                          time_correction_s=self.win.time_correction(),
                          frame_log=self.win.sequence.frame_log.isChecked() if hasattr(self.win, "sequence")
                          else s.frame_log,
                          lookback_s=self.win.sequence.lookback.value() if hasattr(self.win, "sequence")
                          else s.lookback_s)

    def debayer_on(self) -> bool:
        """Record debayered RGB: chosen, and the camera is a colour one (a mono camera has nothing to debayer)."""
        cam = self.ctx.camera
        return self.debayer.isChecked() and (cam is None or cam.info.bayer is not None)

    def show_sensor(self) -> None:
        """What depends on the camera being colour or mono: the debayer choice and the white balance row."""
        cam = self.ctx.camera
        mono = cam is not None and cam.info.bayer is None
        self.debayer.setEnabled(not mono)
        tip(self.debayer, "This camera is mono: its frames are saved as they are (no colours to debayer)." if mono
            else self._debayer_tip)
        has_wb = cam is None or "wb_r" in cam.controls() or "wb_b" in cam.controls()
        for w in self._wb_row:
            w.setVisible(has_wb)


# =========================================================================== sequence
class SequencePanel(Panel):
    title = "Sequence"
    tab_tip = ("How long each capture is, and repeated captures for timelapses. Shows the longest capture "
               "before the planet's rotation smears detail.")

    def __init__(self, win) -> None:
        super().__init__(win)
        s = win.ctx.settings
        lay = QVBoxLayout(self)
        g = QGroupBox("Each capture stops at whichever limit comes first")
        f = QFormLayout(g)
        self.frames = _spin(0, 1_000_000, s.max_frames, 100)
        self.frames.setSpecialValueText("off")
        self.seconds = _spin(0, 3600, s.max_seconds, 10, 1, " s")
        self.seconds.setSpecialValueText("off")
        self.lookback = _spin(0, 30, s.lookback_s, 1, 0, " s")
        self.lookback.setSpecialValueText("off")
        f.addRow("Frames", self.frames)
        f.addRow("Duration", self.seconds)
        f.addRow("Look back", self.lookback)
        lay.addWidget(g)
        self.lookback.valueChanged.connect(self._lookback_changed)
        tip(self.lookback, "Start each recording this many seconds before you press Record: the moment of steady "
                           "air that made you press it is in the file. The frames are kept in memory while "
                           "not recording (at most 512 MB: fewer seconds with large frames at a high frame "
                           "rate). Frames and Duration count these seconds too. 'off' keeps nothing.")
        g = QGroupBox("Files")
        f = QFormLayout(g)
        self.split = QComboBox()
        self.split.addItem("One file per capture", "off")
        self.split.addItem("Cut at the rotation limit", "rotation")
        self.split.addItem("Cut every …", "fixed")
        self.split.setCurrentIndex(max(0, self.split.findData(s.split_mode)))
        self.split_s = _spin(10, 3600, s.split_seconds, 10, 0, " s")
        f.addRow("Files", self.split)
        f.addRow("Each file", self.split_s)
        self.frame_log = QCheckBox("Frame log (.csv) beside each file")
        self.frame_log.setChecked(s.frame_log)
        f.addRow(self.frame_log)
        lay.addWidget(g)
        tip(self.frame_log, "A .csv file beside each SER file, one row per frame: its time, sharpness, the "
                            "planet's position and the brightness. Shows how the seeing went through the "
                            "capture, and lets you pick its best part, without opening the video.")
        g = QGroupBox("Seeing")
        v = QVBoxLayout(g)
        self.seeing = QLabel("Start the preview.")
        self.seeing.setWordWrap(True)
        v.addWidget(self.seeing)
        self.seeing_plot = pg.PlotWidget()
        self.seeing_plot.setFixedHeight(110)
        self.seeing_plot.setMouseEnabled(False, False)
        self.seeing_plot.setLabel("bottom", "minutes ago")
        self.seeing_plot.setLabel("left", "seeing", "″")
        box_plot(self.seeing_plot)
        self.seeing_plot.invertX(True)
        self.seeing_curve = self.seeing_plot.plot(pen=pg.mkPen(theme.ORANGE, width=2))
        v.addWidget(self.seeing_plot)
        lay.addWidget(g)
        tip(self.seeing, "Seeing from how the planet's image moves (the air tilts the light as a whole): the "
                         "same physics as a seeing monitor, here with your telescope. Given as the blur a long "
                         "exposure would have at 500 nm, with Fried's r0 (the size of the steady cells of "
                         "air) and how fast the motion changes (the exposure should be well below that). "
                         "Needs a planet's disk and the image scale (Setup). Wind shaking the telescope reads "
                         "as poor seeing; very large telescopes read a little too good.")
        tip(self.seeing_plot, "The seeing over the last 15 minutes: lower is better. Record when it dips.")
        self._seeing_hist: list[tuple[float, float]] = []
        g = QGroupBox("Stack meter")
        v = QVBoxLayout(g)
        self.meter = QLabel("Start the preview.")
        self.meter.setWordWrap(True)
        v.addWidget(self.meter)
        row = QHBoxLayout()
        row.addWidget(QLabel("Aim (S/N)"))
        self.meter_aim = _spin(2, 200, s.stack_target, 1, 0)
        row.addWidget(self.meter_aim)
        row.addStretch(1)
        v.addLayout(row)
        lay.addWidget(g)
        tip(self.meter_aim, "The stack meter's aim: signal-to-noise of the fine detail in the stack. 10 is a rule "
                            "of thumb; raise it if your stacks still look noisy after sharpening, lower it if "
                            "they are smooth with fewer frames."),
        tip(self.meter, "How much of the finest detail a stack will show above its noise (signal-to-noise), "
                        "measured on the preview without the noise bias, assuming the stacking program keeps "
                        "the best quarter of the frames. Before recording: how many frames, and how long, "
                        "it takes to reach the aim (10, a rule of thumb). While recording: where this capture "
                        "is now. Compare captures and nights by the number rather than trusting the aim."),
        self.split.currentIndexChanged.connect(lambda _: self._split_changed())
        self.split_s.valueChanged.connect(lambda _: self._hint())
        tip(self.split, "One file per capture: each capture is one SER file.\n"
                        "Cut at the rotation limit: a capture is recorded without a break, as long as you like, "
                        "and saved as several files, each no longer than the object's rotation limit (shown "
                        "below). Each file can be stacked as it is; WinJUPOS derotates the stacks and adds them "
                        "up. No frame is lost between two files, and each is named by its own mid time.\n"
                        "Cut every …: the same with a length of your own.\n"
                        "With both limits above off, a capture runs until you press Stop.")
        tip(self.split_s, "Length of each file when cutting every so many seconds.")
        g = QGroupBox("Repeat (timelapse)")
        f = QFormLayout(g)
        self.repeat = _spin(0, 10000, s.repeat_count)
        self.repeat.setSpecialValueText("until stopped")
        self.interval = _spin(0, 24 * 60, s.interval_s / 60, 1, 1, " min")
        self.interval.setSpecialValueText("back to back")
        f.addRow("Captures", self.repeat)
        f.addRow("Every (start to start)", self.interval)
        lay.addWidget(g)
        self.plan = QLabel("")
        self.plan.setWordWrap(True)
        lay.addWidget(self.plan)
        self.status = QLabel("idle")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        style(self.hint, "rotationHint", f"color: {theme.MUTED};")
        self.hint.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.hint)
        lay.addStretch(1)
        self.frames.valueChanged.connect(self._hint)
        self.seconds.valueChanged.connect(self._hint)
        tip(self.frames, "Stop each capture after this many frames. 'off' = no frame limit. With both limits off, "
                         "Record runs until you press Stop.")
        tip(self.seconds, "Stop each capture after this many seconds. 'off' = no time limit.\n"
                          "Stay within the planet's rotation limit (shown in orange below).")
        tip(self.repeat, "Number of captures. 1 = a single capture.\n"
                         "More, or 'until stopped', repeats the capture for a timelapse.")
        tip(self.interval, "Time from the start of one capture to the start of the next.\n"
                           "'back to back' starts the next capture straight away.")
        tip(self.plan, "What ● Record at the top of the window does with these settings.")
        tip(self.status, "Progress of the sequence and a summary of the last saved file.")
        tip(self.hint, "Planets (and the Sun) rotate: a capture longer than this smears detail when stacked. "
                       "The limit is how long a feature at the centre of the disk takes to move by the finest "
                       "detail the telescope resolves (Dawes' limit, or one pixel if that is coarser); the user "
                       "guide shows how it is worked out. Pick the object at the top left.")
        self._segments_logged = 0
        self._results_seen = 0
        self._meter_state = ""
        self.split_s.setEnabled(self.split.currentData() == "fixed")

    def _split_changed(self) -> None:
        self.split_s.setEnabled(self.split.currentData() == "fixed")
        self._hint()

    def rotation_limit(self) -> float | None:
        """The longest capture before the picked object's rotation smears detail (s), or None."""
        from ..bodies.info import blur_allowed, rotation_limit_s

        key = self.win.capture.body_key()
        if not key or key == "moon":
            return None
        try:
            bv = self.win.body_view()
        except Exception:  # noqa: BLE001
            return None
        # (not info_context(): it asks for the length of a capture, which asks for this limit again, endlessly)
        return rotation_limit_s(bv, blur_allowed(self.ctx.settings.aperture_mm, self.ctx.image_scale()))

    def segment_seconds(self) -> float | None:
        """How long each file of a cut capture is (s), or None (one file per capture)."""
        mode = self.split.currentData()
        if mode == "fixed":
            return float(self.split_s.value())
        if mode == "rotation":
            lim = self.rotation_limit()
            return max(10.0, math.floor(lim)) if lim else None
        return None

    def capture_seconds(self) -> float | None:
        """How long one capture (one file, when cut) of the planned sequence lasts (s), or None (no frame
        rate yet, or until stopped)."""
        whole = None
        if self.seconds.value():
            whole = float(self.seconds.value())
        else:
            eng = self.ctx.engine
            fps = eng.fps if eng is not None and eng.running else 0.0
            if self.frames.value() and fps > 0.5:
                whole = self.frames.value() / fps
        seg = self.segment_seconds()
        if seg is not None:
            return min(seg, whole) if whole is not None else seg
        return whole

    def _hint(self) -> None:
        """The longest capture before the object's rotation smears detail, and a quiet warning if the planned
        one is longer (bodies.info)."""
        from ..bodies.info import blur_allowed, capture_warning, fmt_duration, rotation_limit_s

        key = self.win.capture.body_key()
        if not key or key == "moon":
            self.hint.setText("")
            return
        try:
            bv = self.win.body_view()
        except Exception:  # noqa: BLE001
            self.hint.setText("")
            return
        ctx = self.win.info_context(bv)
        blur = blur_allowed(ctx.aperture_mm, ctx.scale_arcsec_px)
        lim = rotation_limit_s(bv, blur)
        if lim is None:
            self.hint.setText("")
            return
        msg = html.escape(f"Longest capture for {bv.body.name} now: about {fmt_duration(lim)} (until its "
                          f"rotation moves detail by {blur:.2f}″).")
        seg = self.segment_seconds()
        if seg is not None:
            msg += html.escape(f" Each file: {fmt_duration(seg)}.")
        warn = capture_warning(bv, ctx)
        if warn:
            msg += f" <span style='color:{theme.ORANGE}'>{html.escape(warn)}</span>"
        if self.hint.text() != msg:
            self.hint.setText(msg)

    def start(self) -> None:
        eng = self.ctx.engine
        if eng is None or not eng.running:
            self.win.log("Start the preview first")
            return
        if self.win.capture.measuring():
            self.win.log("Not recording yet: the best exposure is still being measured (Capture tab)")
            return
        if self.ctx.mosaic is not None and self.ctx.mosaic.active:
            self.win.log("The Moon mosaic is running: it records its tiles by itself")
            return
        seg = self.segment_seconds()
        if self.split.currentData() == "rotation" and seg is None:
            name = self.win.capture.body.currentText()
            self.win.log(f"No rotation limit for {name}: each capture is one file")
        rec = self.win.capture.record_spec(self.frames.value(), self.seconds.value())
        rec.segment_s = seg
        spec = SequenceSpec(rec, repeat_count=self.repeat.value(), interval_s=self.interval.value() * 60 or None)
        self._segments_logged = self._results_seen = 0
        try:
            self.ctx.sequencer.start(spec)
            self.win.log(f"Recording: {self.plan_text()}")
        except Exception as e:  # noqa: BLE001
            self.win.log(f"Sequence: {e}")
        self.win.capture.show_locked()

    def stop(self) -> None:
        if self.ctx.sequencer:
            threading.Thread(target=self.ctx.sequencer.stop, daemon=True).start()

    def plan_text(self) -> str:
        """When a recording started now ends: "stops by itself after 3000 frames (about 30 s)"."""
        frames, seconds = int(self.frames.value()), self.seconds.value()
        eng = self.ctx.engine
        fps = eng.fps if eng is not None and eng.running else 0.0
        ends = []
        if frames:
            ends.append(f"{frames} frames" + (f" (about {fmt_duration_s(frames / fps)})" if fps > 0.5 else ""))
        if seconds:
            ends.append(fmt_duration_s(seconds))
        txt = "stops by itself after " + " or ".join(ends) if ends else "runs until you press Stop"
        if len(ends) > 1:
            txt += ", whichever comes first"
        n, every = int(self.repeat.value()), self.interval.value()
        if n != 1 and ends:
            start = f", a new one every {every:g} min" if every else ""
            txt += f"; then the next capture{start}, " + (f"{n} in all" if n else "until you press Stop")
        return txt

    def show_plan(self) -> None:
        txt = f"● Record {self.plan_text()}."
        if self.plan.text() != txt:
            self.plan.setText(txt)
            tip(self.win.rec_btn, f"Record a SER file with the settings on the Sequence tab. Now set: it "
                                  f"{self.plan_text()}.\nWhile recording this button is ■ Stop: it ends the capture and "
                                  "any repeats, or the Moon mosaic. What is recorded so far is kept.")

    def progress_text(self, rs: dict) -> str:
        """For the status bar: "● REC 512 of 3000 f / 5.1 s" (rs: the engine's record_status)."""
        mosaic = self.ctx.mosaic is not None and self.ctx.mosaic.active  # (it has limits of its own)
        frames, seconds = (0, 0.0) if mosaic else (int(self.frames.value()), self.seconds.value())
        return (f"  ● REC {rs['frames']}" + (f" of {frames}" if frames else "") + f" f / {rs['elapsed']:.1f}"
                + (f" of {seconds:g}" if seconds else "") + " s")

    def on_tick(self) -> None:
        self.show_plan()
        seq = self.ctx.sequencer
        if seq is None:
            return
        txt = f"state: {seq.state}"
        if seq.active:
            txt += f", capture {seq.index}" + (f"/{self.repeat.value()}" if self.repeat.value() else "")
        if seq.state == "waiting" and seq.next_start:
            txt += f", next in {max(0, seq.next_start - time.monotonic()):.0f} s"
        eng = self.ctx.engine
        st = eng.record_status() if eng is not None else {}
        saved = st.get("segments", [])
        if saved:
            txt += f", file {len(saved) + 1}"
        for r in saved[self._segments_logged:]:  # a cut capture: each file as it is saved
            self.win.log(f"Saved {r.path.name} ({r.frames} frames, {fmt_duration_s(r.duration_s)})")
        self._segments_logged = len(saved) if st else 0
        new = seq.results[self._results_seen:]
        self._results_seen += len(new)
        for r in new:
            if r.error:
                self.win.log(f"⚠ The recording failed after {r.frames} frames: {r.error}")
                self.win.recording_failed(r.error, r.frames)
            elif len(r.segments) > 1 and r.path is not None:
                self.win.log(f"Saved {r.path.name}: the capture was cut into {len(r.segments)} files")
            elif r.path is not None:
                self.win.log(f"Saved {r.path} ({r.frames} frames, {fmt_duration_s(r.duration_s)}, "
                             f"{r.dropped} dropped)")
        if seq.results:
            r = seq.results[-1]
            name = r.path.name if r.path else "–"
            if len(r.segments) > 1:
                name = f"{len(r.segments)} files, the last {name}"
            txt += f"\nlast: {name} — {r.frames} frames, {r.fps:.1f} fps, dropped {r.dropped}"
        self.status.setText(txt)
        self._hint()
        self._show_meter(st, saved)
        self._show_seeing()

    def _lookback_changed(self) -> None:
        eng = self.ctx.engine
        if eng is not None:
            eng.lookback_s = self.lookback.value()

    def _show_seeing(self) -> None:
        eng = self.ctx.engine
        now = time.time()
        r = None
        if eng is None or not eng.running:
            txt = "Start the preview."
        else:
            f = eng.latest()
            exp = f.exposure_us * 1e-6 if f is not None else 0.0
            scale = self.ctx.image_scale()
            r = eng.seeing.reading(scale, self.ctx.settings.aperture_mm, exp)
            if r is None:
                txt = ("Set the telescope's focal length and the camera on the Setup tab." if not scale else
                       "Needs a planet's disk in the image (not the Moon or the Sun), held still for a few seconds.")
            else:
                txt = f"Seeing {r.fwhm_arcsec:.1f}″ (r0 {r.r0_m * 100:.0f} cm)"
                if r.tau_ms is not None:
                    txt += f", the air changes in about {r.tau_ms:.0f} ms"
                txt += "."
                if r.averaged:
                    txt += " The exposure is long for this air: the reading is too good."
                if not self._seeing_hist or now - self._seeing_hist[-1][0] >= 2.0:
                    self._seeing_hist.append((now, r.fwhm_arcsec))
        self._seeing_hist = [p for p in self._seeing_hist if p[0] > now - 900]
        if self.seeing.text() != txt:
            self.seeing.setText(txt)
        bar = f"  seeing {r.fwhm_arcsec:.1f}″" if r is not None else ""
        if self.win.st_seeing.text() != bar:
            self.win.st_seeing.setText(bar)
        if self._seeing_hist:
            self.seeing_curve.setData([(now - t) / 60 for t, _ in self._seeing_hist],
                                      [v for _, v in self._seeing_hist])
    def _show_meter(self, st: dict, saved: list) -> None:
        from ..imaging.stack_meter import meter_text

        eng = self.ctx.engine
        if eng is None or not eng.running:
            txt, state = "Start the preview.", "none"
        else:
            recorded = st["frames"] - sum(r.frames for r in saved) if st else None  # (this file, when cut)
            limit = None
            if recorded is None:
                limit = self.segment_seconds() or self.rotation_limit()
            txt, state = meter_text(self.win.stack_meter.estimate(), eng.fps, recorded, limit,
                                    target=self.meter_aim.value(), clipped=self.win.meter_clipped)
        if self.meter.text() != txt:
            self.meter.setText(txt)
        if state != self._meter_state:
            self._meter_state = state
            col = {"enough": "#5ad278", "nodetail": theme.ORANGE, "clipped": theme.ORANGE}.get(state, theme.TEXT)
            style(self.meter, "stackMeter", f"color: {col};")
        bar = ""
        if st and state in ("short", "enough"):
            est = self.win.stack_meter.estimate()
            bar = (f"  stack S/N {est.snr(st['frames'] - sum(r.frames for r in saved)):.1f}"
                   f"/{self.meter_aim.value():g}")
        if self.win.st_stack.text() != bar:
            self.win.st_stack.setText(bar)


# =========================================================================== focus
class FocusPanel(Panel):
    title = "Focus"
    tab_tip = "Sharpness graph to help you focus by hand."
    pause_while_recording = True

    def __init__(self, win) -> None:
        super().__init__(win)
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.metric_combo = QComboBox()
        self.metric_combo.addItems(["laplacian", "brenner", "fft"])
        self.metric_combo.setCurrentText(win.ctx.settings.focus_metric)
        b = QPushButton("Reset best")
        b2 = QPushButton("Clear")
        row.addWidget(QLabel("Metric"))
        row.addWidget(self.metric_combo)
        row.addWidget(b)
        row.addWidget(b2)
        lay.addLayout(row)
        self.big = QLabel("–")
        self.big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        style(self.big, "focusReadout", "font-size: 34px; font-weight: bold;")
        lay.addWidget(self.big)
        self.plot = pg.PlotWidget()
        self.plot.setLabel("bottom", "time", "s")
        self.plot.setLabel("left", "sharpness")
        box_plot(self.plot)
        self.raw = self.plot.plot(pen=None, symbol="o", symbolSize=3, symbolBrush=(120, 120, 255, 120))
        self.smooth = self.plot.plot(pen=pg.mkPen((80, 220, 120), width=2))
        self.best_line = pg.InfiniteLine(angle=0, pen=pg.mkPen((255, 200, 0), style=Qt.PenStyle.DashLine))
        self.plot.addItem(self.best_line)
        lay.addWidget(self.plot, 1)
        howto = QLabel("Turn the focuser slowly one way: the green curve rises, peaks and falls. "
                     "Come back until the reading is close to 100 % of the best. Seeing makes single frames "
                     "jump — trust the green (90th percentile over 1.5 s) curve.")
        howto.setWordWrap(True)
        lay.addWidget(howto)
        self.fa = FocusAssistant()
        self.metric_combo.currentIndexChanged.connect(lambda _: self.fa.clear())
        b.clicked.connect(self.fa.reset_best)
        b2.clicked.connect(self.fa.clear)
        tip(self.metric_combo, "How sharpness is measured (on the planet, not the background):\n"
                               "laplacian: fine edges, a good default.\n"
                               "brenner: brightness steps between nearby pixels, a little less noise-sensitive.\n"
                               "fft: share of fine detail in the image spectrum, good on the Moon.\n"
                               "Changing it clears the graph.")
        tip(b, "Forget the best value so far (e.g. after the seeing changed). "
               "The big % reading is relative to the best.")
        tip(b2, "Clear the graph and the best value.")
        tip(self.big, "Current sharpness as a percentage of the best seen so far. Green: within 5 % of best.")
        tip(self.plot, "Sharpness over time.\nBlue dots: single frames (jump with the seeing).\n"
                       "Green: smoothed (90th percentile over 1.5 s), follow this one.\nYellow dashed: best so far.")
        self._t0 = time.monotonic()

    def on_frame(self, f: Frame) -> None:
        lum, _ = luma(f.data, 700)
        v = sharpness(lum, self.metric_combo.currentText())
        t = time.monotonic() - self._t0
        self.fa.add(t, v)
        if not self.plot_due():
            return
        smp = list(self.fa.samples)
        ts = np.array([s.t for s in smp])
        vals = [s.value for s in smp]
        self.raw.setData(ts, vals)
        self.smooth.setData(ts, [s.smooth for s in smp])
        self.best_line.setValue(self.fa.best)
        # y range with room around the data (autorange hugs it and makes every wiggle look big)
        ref = vals + ([self.fa.best] if self.fa.best > 0 else [])  # best is 0 until known (and after Reset)
        lo, hi = min(ref), max(ref)
        pad = max(0.3 * (hi - lo), 0.1 * abs(hi), 1e-9)
        self.plot.setYRange(max(0.0, lo - pad), hi + pad, padding=0)
        pct = self.fa.percent_of_best
        col = "#3c3" if pct > 95 else "#cc3" if pct > 80 else "#c33"
        self.big.setText(f"<span style='color:{col}'>{pct:.0f} %</span> of best")


# =========================================================================== ADC
class AdcPanel(Panel):
    title = "ADC"
    tab_tip = "Measures colour dispersion to help you set the ADC."
    pause_while_recording = True

    def __init__(self, win) -> None:
        super().__init__(win)
        lay = QVBoxLayout(self)
        self.big = QLabel("–")
        style(self.big, "adcReadout", "font-size: 26px; font-weight: bold;")
        self.big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.big)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.plot = pg.PlotWidget()
        self.plot.setLabel("left", "dispersion", "px")
        self.plot.setLabel("bottom", "time", "s")
        box_plot(self.plot)
        self.plot.setMouseEnabled(x=False, y=False)  # y range is managed (always includes 0)
        # 0 = no dispersion: the goal, drawn as a distinct line
        self.zero_line = pg.InfiniteLine(pos=0, angle=0, movable=False,
                                         pen=pg.mkPen((90, 220, 120), width=2, style=Qt.PenStyle.DashLine),
                                         label="0 = fully corrected",
                                         labelOpts={"position": 0.97, "color": (90, 220, 120), "anchors": [(1, 1), (1, 1)]})
        self.plot.addItem(self.zero_line)
        self.curve = self.plot.plot(pen=pg.mkPen((255, 120, 80), width=2))
        lay.addWidget(self.plot, 1)
        row = QHBoxLayout()
        b = QPushButton("Reset")
        self.always_arrow = QCheckBox("Always show arrow in preview")
        self.always_arrow.setChecked(win.ctx.settings.adc_always_arrow)
        row.addWidget(b)
        row.addWidget(self.always_arrow)
        lay.addLayout(row)
        howto = QLabel("1) Prisms at zero: rotate the whole ADC until the arrow is parallel to the horizon's vertical "
                     "(level lever horizontal).\n2) Spread the prisms until the arrow is as short as possible. "
                     "Blue is pulled toward the zenith, so the arrow points 'up' in the sky when under-corrected.")
        howto.setWordWrap(True)
        lay.addWidget(howto)
        self.adc = AdcAssistant()
        b.clicked.connect(lambda: (self.adc.reset(), self._update_plot()))
        self.result = None
        self._update_plot()
        tip(self.big, "Measured atmospheric dispersion: how far the blue image is shifted from the red one, "
                      "in pixels and arcseconds. Adjust the ADC to make it as small as possible.")
        tip(self.info, "Direction of the blue→red shift in the image, whether it is getting better, "
                       "and the best value so far.")
        tip(self.plot, "Dispersion over time: watch it drop while you adjust the ADC.\n"
                       "The green dashed line at 0 is the goal (no dispersion); the scale always includes it.")
        tip(b, "Clear the history and the best value.")
        tip(self.always_arrow, "Keep measuring and drawing the dispersion arrow on the live view while other tabs "
                               "are open (e.g. while focusing or recording).\nOff: the arrow is shown only while "
                               "the ADC tab is open.")

    @property
    def always_active(self) -> bool:
        return self.always_arrow.isChecked()

    def _update_plot(self) -> None:
        h = self.adc.history[-300:]
        self.curve.setData(h)
        top = max(0.5, max(h) * 1.15) if h else 1.0  # at least 0.5 px so seeing jitter is not magnified
        self.plot.setYRange(-0.04 * top, top, padding=0)  # a little below 0 so the zero line is not on the axis

    def on_frame(self, f: Frame) -> None:
        if not f.bayer and f.data.ndim == 2:  # mono: no colours to compare
            self.result = None
            self.big.setText("needs a colour camera")
            self.info.setText("The ADC helper compares the blue and the red image of the planet, so it needs a "
                              "colour camera. With a mono camera, set the ADC with a colour camera first, or "
                              "leave it out: through one filter (R, G, B, IR) there is little dispersion.")
            return
        r = self.adc.update(f.data, f.bayer)
        self.result = (r, f)
        if r is None:
            self.big.setText("no planet")
            return
        if not self.plot_due():
            return
        scale = self.ctx.camera.pixel_scale(self.ctx.settings.effective_focal_mm)
        self.big.setText(f"{r.magnitude:.2f} px  ({r.magnitude * scale:.2f}\")")
        tr = self.adc.trend
        trend = "improving ▼" if tr < -0.005 else "worse ▲" if tr > 0.005 else "steady"
        best = f"{self.adc.best:.2f} px" if self.adc.best is not None else "–"
        self.info.setText(f"direction {r.angle_deg:.0f}° (image frame, 0° = right, 90° = down)\n"
                          f"trend: {trend}    best: {best}")
        self._update_plot()

    def overlay(self, ov) -> None:
        if self.result is None or self.result[0] is None:
            return
        r, f = self.result
        # start the arrow at the planet centre detected in the frame being shown (the green cross): the
        # ADC result can be a few frames old (analysis is throttled) and uses its own (B+R)/2 centre.
        # Surface (Moon, Sun): there is no planet centre, so start it at the middle of the preview.
        if self.win.capture.object_type() == "surface":
            sx, sy = f.roi.x + f.roi.w / 2, f.roi.y + f.roi.h / 2
        elif ov.marker is not None:
            sx, sy = ov.marker
        else:
            sx, sy = f.roi.x + r.center[0], f.roi.y + r.center[1]
        col = QColor(80, 160, 255)
        ov.arrows.append((sx, sy, r.dx * 20, r.dy * 20, col, "B−R ×20"))
        ov.add_legend("arrow", col, "Atmospheric dispersion: blue→red shift ×20 (shrink with ADC)")


# =========================================================================== mount / lock-on
class MountPanel(Panel):
    title = "Mount"
    tab_tip = "Manual mount control and lock-on (keep the object centred with the mount)."

    def __init__(self, win) -> None:
        super().__init__(win)
        lay = QVBoxLayout(self)
        self.pos_label = QLabel("not connected")
        lay.addWidget(self.pos_label)
        from ..control.field import MOUNT_TYPES

        s = win.ctx.settings
        g = QGroupBox("Mount")
        grid = QGridLayout(g)
        self.mount_type = QComboBox()
        for key, name in MOUNT_TYPES.items():
            self.mount_type.addItem(name, key)
        self.mount_type.setCurrentIndex(max(0, self.mount_type.findData(s.mount_type)))
        self.latitude = _spin(-90.0, 90.0, s.latitude_deg, 0.5, 1, "°")
        self.longitude = _spin(-180.0, 180.0, s.longitude_deg, 0.5, 1, "°")
        self.field_label = QLabel("")
        self.field_label.setWordWrap(True)
        grid.addWidget(tip(QLabel("Type"), "How the mount moves the telescope."), 0, 0)
        grid.addWidget(self.mount_type, 0, 1)
        grid.addWidget(tip(QLabel("Latitude"), "Latitude of your site."), 0, 2)
        grid.addWidget(self.latitude, 0, 3)
        grid.addWidget(tip(QLabel("Longitude"), "Longitude of your site, east positive."), 0, 4)
        grid.addWidget(self.longitude, 0, 5)
        from ..hardware.mount import SLEW_SPEEDS

        self.slew = QComboBox()
        for pct in SLEW_SPEEDS:
            self.slew.addItem(f"{pct} %" + (" (mount default)" if pct == 100 else ""), pct)
        self.slew.setCurrentIndex(max(0, self.slew.findData(s.slew_percent)))
        grid.addWidget(tip(QLabel("GoTo speed"), "How fast GoTo moves (Moon mosaic tiles, centring)."), 1, 0)
        grid.addWidget(self.slew, 1, 1)
        grid.addWidget(self.field_label, 2, 0, 1, 6)
        tip(self.slew, "GoTo speed as a share of the mount's own GoTo rate (OnStep's slew-rate presets). "
                       "Slower GoTos shake the telescope less, so the image settles sooner after a move "
                       "between Moon mosaic tiles; the simulated mount follows it too. Other mounts keep "
                       "the GoTo speed set on the mount (hand controller or its app).")
        self.slew.currentIndexChanged.connect(self._slew_changed)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        grid.setColumnStretch(5, 1)
        tip(self.mount_type, "Equatorial: the camera turns with the RA axis, so the sky keeps its angle on the "
                             "sensor, except after a meridian flip (180°). The flip is read from the mount and "
                             "the calibration is turned with it.\n"
                             "Alt-az: the camera stays level with the horizon and the sky slowly turns on the "
                             "sensor (field rotation). It is calculated from the mount's position and time, and "
                             "the calibration and the Moon mosaic are turned with it.\n"
                             "Changing the type needs a new calibration.")
        tip(self.latitude, "Latitude of your site (north positive). Used for the field rotation on an alt-az "
                           "mount and for the Moon's libration, when the mount does not report its site.")
        tip(self.longitude, "Longitude of your site (east positive). With the latitude it gives the Moon's "
                            "libration as seen from here (lunar plate solving and feature names), when the "
                            "mount does not report its site.")
        self.longitude.valueChanged.connect(self._longitude_changed)
        tip(self.field_label, "How the sky is turned against the camera now, and how far it has turned since "
                              "the calibration (this is compensated).")
        self.mount_type.currentIndexChanged.connect(self._mount_type_changed)
        self.latitude.valueChanged.connect(self._latitude_changed)
        lay.addWidget(g)
        g = QGroupBox("Manual")
        grid = QGridLayout(g)
        self.rate = QComboBox()
        self.rate.addItems(["guide", "center", "find", "slew"])
        self.rate.setCurrentText(s.mount_rate)
        names = {"N": "north", "S": "south", "E": "east", "W": "west"}
        for txt, d, r, c in (("N", "N", 0, 1), ("W", "W", 1, 0), ("E", "E", 1, 2), ("S", "S", 2, 1)):
            b = QPushButton(txt)
            b.setFixedSize(44, 32)
            b.setAccessibleName(f"Move {names[d]}")
            tip(b, f"Move the mount {names[d]} while the button is held down, at the selected rate.")
            b.pressed.connect(lambda d=d: self._move(d))
            b.released.connect(lambda d=d: self._stop(d))
            grid.addWidget(b, r, c)
        stop = QPushButton("■")
        stop.setFixedSize(44, 32)
        stop.setAccessibleName("Stop mount")
        tip(stop, "Stop the mount: a GoTo, button moves, lock-on, a calibration and a mosaic. The mount stays where "
                  "it is and goes on tracking.")
        stop.clicked.connect(lambda: self.stop_everything())
        grid.addWidget(stop, 1, 1)
        tip(self.rate, "Speed of the N/S/E/W buttons: guide (slowest, for fine centring), center, find, "
                       "slew (fastest).")
        grid.addWidget(tip(QLabel("Rate"), "Speed of the N/S/E/W buttons."), 0, 3)
        grid.addWidget(self.rate, 0, 4)
        self.track = QComboBox()
        self.track.addItems(["sidereal", "lunar", "solar"])
        self.track.currentTextChanged.connect(self._track)
        tip(self.track, "Tracking rate of the mount: sidereal for stars and planets, lunar for the Moon, "
                        "solar for the Sun.")
        grid.addWidget(tip(QLabel("Tracking"), "Tracking rate of the mount."), 1, 3)
        grid.addWidget(self.track, 1, 4)
        self.track_on = QCheckBox("Tracking on")
        self.track_on.setEnabled(False)
        tip(self.track_on, "Is the mount tracking? Untick to stop it (the sky then drifts through the view), "
                           "tick to start it again. Shows the mount's own state; greyed out when the mount "
                           "cannot tell or switch it.")
        self.track_on.clicked.connect(self._tracking_clicked)
        grid.addWidget(self.track_on, 2, 3, 1, 2)
        lay.addWidget(g)
        self._sun_told = False  # the message that the telescope is near the Sun
        self._poll = None  # the position read in the background: (mount, text, tracking, (RA, Dec)) of the last answer
        self._polling = False
        self._no_answer: list[float] = []  # when the mount was asked in vain, since its last answer
        self._no_answer_told = False

        g = QGroupBox("Lock-on (keep object centred with the mount)")
        self.track_label = QLabel("")
        self.track_label.setWordWrap(True)
        self.cal_b = QPushButton("Calibrate")
        self.cal_b.setMinimumWidth(110)
        self.cal_info = QLabel("not calibrated")
        self.cal_info.setWordWrap(True)
        self.cal_info.setTextFormat(Qt.TextFormat.RichText)
        self.where = QComboBox()
        self.where.addItems(["Sensor centre", "Where it is now"])
        self.lock_b = QPushButton("Lock")
        self.lock_b.setCheckable(True)
        self.lock_b.setMinimumSize(140, 30)
        self.lock_b.setStyleSheet(theme.action_button_stylesheet())
        self.kp = _spin(0.1, 1.0, s.lock_kp, 0.05, 2)
        self.deadband = _spin(0.5, 50, s.lock_deadband_px, 0.5, 1, " px")
        self.where.setCurrentIndex(s.lock_where if 0 <= s.lock_where < self.where.count() else 0)
        self.err = QLabel("off")
        style(self.err, "lockState", f"color: {theme.MUTED};")
        cal_row = style(QWidget(), "lockCalRow", "background: transparent;")  # the result and its button
        h = QHBoxLayout(cal_row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.cal_info, 1)
        h.addWidget(self.cal_b, 0, Qt.AlignmentFlag.AlignTop)
        lock_row = QHBoxLayout()  # the main action, with its state beside it
        lock_row.setContentsMargins(0, 6, 0, 0)
        lock_row.addWidget(self.lock_b)
        lock_row.addSpacing(10)
        lock_row.addWidget(self.err, 1)
        grid = _pair_grid(g, [[("Follows", self.track_label, 2)],
                              [("Calibration", cal_row, 2)],
                              [("Hold at", self.where), ("Gain (Kp)", self.kp)],
                              [(None, QHBoxLayout()), ("Deadband", self.deadband)],  # (empty: paints nothing)
                              [(None, lock_row, 2)]])
        grid.setVerticalSpacing(6)
        grid.itemAtPosition(1, 0).widget().setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        lay.addWidget(g)
        self.plot = _CompactPlot()
        self.plot.setMinimumHeight(160)
        self.plot.setLabel("left", "error", "px")
        self.plot.setLabel("bottom", "time", "s")
        box_plot(self.plot)
        self.plot.addLegend()
        self.plot.setMouseEnabled(x=False, y=False)  # y range is managed (always symmetric about 0)
        # 0 = on target: the goal, drawn as a distinct line (as on the ADC plot)
        self.zero_line = pg.InfiniteLine(pos=0, angle=0, movable=False,
                                         pen=pg.mkPen((90, 220, 120), width=2, style=Qt.PenStyle.DashLine),
                                         label="0 = on target",
                                         labelOpts={"position": 0.97, "color": (90, 220, 120), "anchors": [(1, 1), (1, 1)]})
        self.plot.addItem(self.zero_line)
        self.plot.setYRange(-5, 5, padding=0)
        # every frame's error (faint), and the averaged errors the lock-on acts on (dots)
        self.ex_fast = self.plot.plot(pen=pg.mkPen((255, 100, 100, 110), width=1))
        self.ey_fast = self.plot.plot(pen=pg.mkPen((100, 160, 255, 110), width=1))
        self.ex = self.plot.plot(pen=None, symbol="o", symbolSize=6, symbolPen=None,
                                 symbolBrush=(255, 100, 100), name="x")
        self.ey = self.plot.plot(pen=None, symbol="o", symbolSize=6, symbolPen=None,
                                 symbolBrush=(100, 160, 255), name="y")

        lay.addWidget(self.plot, 1)
        self.cal_b.clicked.connect(self.calibrate)
        self.lock_b.toggled.connect(self.toggle_lock)
        self._centring = None  # one-off LockOn that brings a clicked spot to the centre
        self._cal_stop = threading.Event()  # ends a running calibration
        self._reaiming = False  # a clicked spot is on its way to the centre (stabiliser paused)
        self._spot = ("", 0.0)  # that spot, for the messages, and when it was clicked
        tip(self.pos_label, "Mount position (RA / Dec) as reported by the mount.")
        tip(self.track_label, "What lock-on follows, set by Follow on the Capture tab:\n"
                              "Planet: the planet's disk, found automatically.\n"
                              "Surface (Moon, Sun): the whole field, matched frame by frame. Click a spot in "
                              "the live view to bring it to the centre.")
        tip(self.cal_b, "Learn how mount moves show up on the sensor: each axis is nudged a little while the object "
                        "is watched.\nKept for later sessions; needed again after rotating the camera in the "
                        "focuser. Field rotation (alt-az) and meridian flips (equatorial) are compensated, if "
                        "the mount tells its pier side.")
        tip(self.cal_info, "Calibration result: camera angle of the RA axis, speed of each axis in pixels per "
                           "second, and how far from 90° the two axes are.")
        tip(self.where, "Sensor centre: bring the object to the middle of the sensor and hold it there.\n"
                        "Where it is now: hold the object at its current position.")
        tip(self.kp, "How strongly each correction reacts: the fraction of the error corrected per step.\n"
                     "Lower it if the object swings back and forth; raise it if it lags behind.")
        tip(self.deadband, "Errors smaller than this are ignored, so the mount is not nudged by seeing jitter.")
        tip(self.lock_b, "Start or stop lock-on: the mount is nudged to keep the object (green +) on the target "
                         "(blue ○). Calibrate first.")
        tip(self.err, "Lock-on state, current error and RMS error in pixels.")
        tip(self.plot, "Lock-on error over time: x (red) and y (blue), in pixels. The thin lines are every "
                       "frame's own error (seeing jitter, and the correction pulses acting); the dots are the "
                       "averaged errors the lock-on corrects (about one a second).")

    def _mount(self):
        m = self.ctx.mount
        if m is None:
            self.win.log("Connect a mount first")
        return m

    def _move(self, d: str) -> None:
        m = self._mount()
        if m:
            try:
                m.move(d, self.rate.currentText())
            except Exception as e:  # noqa: BLE001
                self.win.log(f"move: {e}")

    def _stop(self, d) -> None:
        m = self.ctx.mount
        if m:
            try:
                m.stop(d)
            except Exception as e:  # noqa: BLE001
                self.win.log(f"stop: {e}")

    def stop_everything(self, wait: bool = False) -> None:
        """Stop the mount and everything in the program that moves it. `wait`: until all of it has ended."""
        m = self.ctx.mount
        if m is None:
            return
        lock, mosaic, movers = self.ctx.lock, self.ctx.mosaic, []
        # first nothing new may be sent, then the mount stops
        self._cal_stop.set()
        for lk in (lock, self._centring):
            if lk is not None:
                lk.request_stop()
                movers.append(lk.stop)
        if mosaic is not None and mosaic.active:
            mosaic.request_stop()
            movers.append(mosaic.stop)
        errors = [m.halt()]

        def finish() -> None:
            for stop in movers:
                stop()
            if movers:
                errors.append(m.halt())  # (a move that one of them had just begun)
            if lock is not None:
                self.win.bridge.post(lambda: self.ctx.lock is lock and self.lock_b.setChecked(False))
            err = next((e for e in errors if e is not None), None)
            if err is not None:
                self.win.log_threadsafe(f"⚠ The mount did not confirm the stop: {err}. If it still moves, switch off "
                                        "its power.")

        if wait:
            finish()
        else:  # (a mosaic in the middle of a plate solve needs seconds: not in the window's thread)
            threading.Thread(target=finish, name="mount-stop", daemon=True).start()
        self.win.log("Mount stopped")

    def _track(self, rate: str) -> None:
        m = self.ctx.mount
        if m:
            try:
                m.set_tracking_rate(rate)
            except Exception as e:  # noqa: BLE001
                self.win.log(f"tracking: {e}")

    def _tracking_clicked(self, on: bool) -> None:
        m = self._mount()
        if m is None:
            self.track_on.setChecked(False)
            return
        try:
            m.set_tracking(on)
            self.win.log("Tracking on" if on else "Tracking off")
        except Exception as e:  # noqa: BLE001
            self.win.log(f"tracking: {e}")
            self.track_on.setChecked(not on)

    def mount_connected(self, m) -> None:
        """A mount was connected (m) or disconnected (None)."""
        self._poll = None
        self._no_answer, self._no_answer_told = [], False
        if m is None:
            self.track_on.setEnabled(False)
            self.track_on.setChecked(False)
            self.pos_label.setText("not connected")
            return
        try:
            t = m.get_tracking()
        except Exception:  # noqa: BLE001
            t = None
        self.track_on.setChecked(bool(t))
        self.track_on.setEnabled(t is not None)

    def _read_position(self, m) -> None:
        """In the background: a slow mount (network, ASCOM) must not hold up the window."""
        from ..hardware.lx200 import format_dec, format_ra

        at = None
        try:
            at = ra, dec = m.get_radec()
            text = f"{m.describe()}  RA {format_ra(ra)}  Dec {format_dec(dec)}"
            self._answered(m)
        except Exception as e:  # noqa: BLE001
            text = f"mount error: {e}"
            self._answered(m, e)
        try:
            tracking = m.get_tracking()
        except Exception:  # noqa: BLE001
            tracking = None
        sky = self.ctx.sky_angle
        if sky is not None and sky.mount is m:
            sky.refresh()
        self.win.read_mount_site(m)
        self._poll = (m, text, tracking, at)
        self._polling = False

    def _answered(self, m, e: Exception | None = None) -> None:
        """The mount told its position, or did not (e): say so once when it stays silent, and when it is back."""
        if m is not self.ctx.mount:
            return  # (disconnected meanwhile)
        if e is None:
            if self._no_answer_told:
                self.win.log_threadsafe("The mount answers again")
            self._no_answer, self._no_answer_told = [], False
            return
        now = time.monotonic()
        self._no_answer = [*self._no_answer[:9], now]
        if not self._no_answer_told and len(self._no_answer) >= 3 and now - self._no_answer[0] >= NO_ANSWER_S:
            self._no_answer_told = True
            why = "" if "does not answer" in str(e) else f" ({e})"
            self.win.log_threadsafe("⚠ The mount does not answer. Check its cable and its power, then disconnect and "
                                    f"connect it again{why}")

    def radec(self) -> tuple[float, float] | None:
        """Where the mount said it points when it was last asked (RA hours, Dec degrees), half a second or so ago."""
        poll = self._poll
        return poll[3] if poll is not None and poll[0] is self.ctx.mount else None

    def _watch_sun(self) -> str:
        """Near the Sun: a message once, and a note beside the position for as long as it is so."""
        from ..control.sun import NEAR_SUN_DEG

        d = self.win.sun_distance()
        if d is None or d >= NEAR_SUN_DEG:
            if d is None or d > NEAR_SUN_DEG + 2:
                self._sun_told = False
            return ""
        if not self._sun_told:
            self._sun_told = True
            self.win.log(f"⚠ The mount says it points only {d:.0f}° from the Sun. Sunlight in the telescope destroys "
                         "the camera, and blinds anybody who looks through it")
        return f"  ⚠ {d:.0f}° from the Sun"

    def _surface(self) -> bool:
        return self.win.capture.object_type() == "surface"

    def _mount_type_changed(self) -> None:
        s = self.ctx.settings
        kind = self.mount_type.currentData()
        if kind == s.mount_type:
            return
        s.mount_type = kind
        self.win.apply_mount_type()
        if self.ctx.calibration is not None:
            if self.ctx.lock:
                self.lock_b.setChecked(False)
            self.ctx.calibration = None
            self.cal_info.setText("not calibrated (the mount type changed)")
            self.win.log("Mount type changed: calibrate lock-on again")

    def _slew_changed(self) -> None:
        self.ctx.settings.slew_percent = int(self.slew.currentData())
        self.win.apply_slew_speed()

    def _longitude_changed(self, v: float) -> None:
        self.ctx.settings.longitude_deg = v
        self.ctx.settings.site_set = True
        self.win.apply_mount_type()

    def _latitude_changed(self, v: float) -> None:
        self.ctx.settings.latitude_deg = v
        self.ctx.settings.site_set = True
        self.win.apply_mount_type()

    def _update_field(self) -> None:
        from ..control.field import field_rotation_rate

        sky = self.win.ctx.sky_angle
        if sky is None:
            self.field_label.setText("")
            return
        a = sky.read()
        cal = self.ctx.calibration
        turned = cal.turned_by(a) if cal is not None else 0.0
        if a is None and sky.mount_type == "altaz":
            self.field_label.setText("The mount does not report its sidereal time: field rotation is not "
                                     "compensated.")
            return
        if sky.mount_type == "eq":
            side = {"E": "east", "W": "west"}.get(sky.pier_side or "")
            txt = f"Telescope on the {side} side of the pier." if side else "Pier side not reported."
            if cal is not None and cal.other_side(sky):
                txt += f" The calibration was made {cal.meridian} of the meridian: calibrate again."
            elif abs(turned) > 90:
                txt += " Meridian flip since the calibration: its axes are turned 180°."
        else:
            rate = field_rotation_rate(sky.hour_angle_h, sky.dec_deg, sky.latitude_used)
            txt = f"Hour angle {sky.hour_angle_h:+.1f} h: the field turns {rate:+.1f}°/h."
            if cal is not None and cal.sky_angle is not None:
                txt += f" Turned {turned:+.1f}° since the calibration (compensated)."
        self.field_label.setText(txt)

    def update_track_mode(self) -> None:
        """As Follow on the Capture tab says."""
        if self._surface():
            self.track_label.setText("Whole field (Object: Surface). Click a spot in the live view to "
                                     "centre it.")
            self.where.setCurrentIndex(1)  # the field is held where it is
            self.where.setEnabled(False)
        else:
            self.track_label.setText("Planet disk (Object: Planet)")
            self.where.setEnabled(True)
            self.where.setCurrentIndex(self.ctx.settings.lock_where)

    def _source(self):
        from ..control.guiding import DiskSource, SurfaceSource

        if not self._surface():
            return DiskSource()
        f = self.ctx.engine.latest() if self.ctx.engine else None
        if f is None:
            self.win.log("No image yet")
            return None
        if not f.roi_sure:  # (it would be held off by as much as the area read has just moved)
            self.win.log("The area read from the sensor has just moved: try again in a moment")
            return None
        src = SurfaceSource()
        src.set_reference(f)
        return src

    def calibration_fits(self) -> bool:
        """Before the calibration is used to move the mount: False (and a message) when it was made on the other side
        of the pier. A mount that says on which side it is needs no new one: the calibration is turned."""
        cal, sky = self.ctx.calibration, self.ctx.sky_angle
        if cal is None or not cal.other_side(sky):
            return True
        self.win.log(f"⚠ Calibrate again (Mount tab): the object is {sky.meridian} of the meridian now, and the "
                     f"calibration was made {cal.meridian} of it. This mount does not say on which side of the pier "
                     "the telescope is; if it has changed sides, lock-on would push the wrong way")
        return False

    def picked(self, x: float, y: float) -> None:
        """Click in the live view (Surface): bring that spot to the centre of the field. With lock-on
        running it is held there afterwards; otherwise the mount stops once it is centred."""
        from ..bodies.info import fmt_angle_size
        from ..control.guiding import LockOn, LockSettings, SurfaceSource

        if not self._surface():
            return
        m, eng, cal, cam = self.ctx.mount, self.ctx.engine, self.ctx.calibration, self.ctx.camera
        if m is None or eng is None or cam is None:
            self.win.log("Connect a mount to centre a clicked spot")
            return
        if cal is None:
            self.win.log("Calibrate (Mount tab) to centre a clicked spot")
            return
        if self.ctx.lock is None and not self.calibration_fits():
            return
        if eng.recording:
            self.win.log("Stop recording before centring a spot (the frames would jump)")
            return
        lk = self.ctx.lock or self._centring
        if lk is not None and lk.active and lk.state == "moving":
            self.win.log("The mount is still on its way: click again when it has arrived")
            return
        centre = (cam.roi.x + cam.roi.w / 2, cam.roi.y + cam.roi.h / 2)
        d_px = np.array([centre[0] - x, centre[1] - y])
        way, note = self._way_to(d_px)
        if way is not None and not self.win.may_move_near_sun("Centring the spot"):
            return
        place, sky = self.win.moon.place_of(x, y), self._px_to_sky()
        away = f"{fmt_angle_size(float(np.hypot(*(sky @ d_px))))} away" if sky is not None else ""
        where = ", ".join(t for t in (place, away) if t)
        note = (f": {where}" if where else "") + note
        # the stabiliser holds the current field; while the mount moves it on purpose it must let go,
        # and afterwards hold the new field (see on_tick)
        eng.stabilizer.pause(True)
        self._reaiming = True
        self._spot = (place, time.monotonic())
        lk = self.ctx.lock
        if lk is not None and isinstance(lk.src, SurfaceSource):
            lk.target = np.array(centre)
            lk.aim(x, y, way)
            self.win.log("Lock-on: centring the clicked spot" + note)
            return
        if self._centring is not None:
            self._centring.stop()
        src = self._source()
        if src is None:
            return
        self._centring = LockOn(eng, m, cal, src, centre, LockSettings(kp=self.kp.value(), interval_s=0.5,
                                                                       deadband_px=max(3.0, self.deadband.value()),
                                                                       once=True), sky=self.ctx.sky_angle)
        self._centring.aim(x, y, way)
        self._centring.start()
        self.win.log("Centring the clicked spot" + note)

    def _arrived(self) -> str:
        """For the messages: the clicked spot, how long it took, and where the mount says it points now."""
        place, t0 = self._spot
        at = self.radec()
        return (f": {place + ', ' if place else ''}after {time.monotonic() - t0:.0f} s"
                + (f". The mount is at {fmt_radec(*at)}" if at is not None else ""))

    def _px_to_sky(self) -> np.ndarray | None:
        """2x2, px -> arcsec on the sky: the Moon tab's plate solve, or else the scale by the telescope on the Setup
        tab (then only lengths count, not directions)."""
        tr, scale = self.win.moon.tracker, self.ctx.image_scale()
        if tr is not None and tr.frame is not None:
            return tr.frame.px_to_sky
        return np.eye(2) * scale if scale else None

    def _way_to(self, d_px: np.ndarray) -> tuple[np.ndarray | None, str]:
        """How a GoTo moves the object (Calibration.px_per_arcsec), or None when pulses must do for the way d_px; and
        what to say about it."""
        from ..control.guiding import LockSettings

        cal, sa = self.ctx.calibration, self.ctx.sky_angle
        cal = cal.at(sa.read()) if sa is not None else cal
        sky = self._px_to_sky()
        if sky is None or max(np.abs(cal.pulses_for(d_px))) <= LockSettings().max_pulse_ms:
            return None, ""
        if self.goto_may_flip():
            return None, (". Slowly, with small corrections: a GoTo this close to the meridian could turn the telescope "
                          "over to the other side of the pier")
        return cal.px_per_arcsec(sky, self.declination()), ""

    def declination(self) -> float:
        """The mount's, for how much sky a move in RA is; the object's own when the mount's cannot be right (it is not
        aligned). The Moon is never beyond 29°, the planets hardly further."""
        at = self.radec()
        if at is not None and abs(at[1]) < 35:
            return at[1]
        return self.win.body_view().dec if self.win.capture.body_key() else 0.0

    def goto_may_flip(self) -> bool:
        """Whether even a small GoTo could take the telescope to the other side of the pier: an equatorial mount that
        has tracked the object to the meridian, or past it, does that at its next GoTo."""
        from ..hardware.mount import local_sidereal_time

        sa = self.ctx.sky_angle
        if sa is None or sa.mount_type != "eq" or self.ctx.sky is not None:  # (the simulated one stays where it is)
            return False
        at = self.radec()
        ra_h = self.win.body_view().ra / 15 if self.win.capture.body_key() else at[0] if at is not None else None
        if ra_h is None:
            return True
        ha = (local_sidereal_time(self.win.lunar_site().longitude) - ra_h + 12.0) % 24.0 - 12.0
        if ha < -0.1:
            return False
        if ha < 0.1 or sa.pier_side is None:
            return ha < 1.0  # (a mount that does not tell its side has changed it by then: few track on for longer)
        return sa.pier_side == "W"  # still looking from the west side, as at the eastern sky

    def calibrate(self) -> None:
        from ..control.guiding import calibrate

        m, eng = self._mount(), self.ctx.engine
        if m is None or eng is None or not eng.running:
            self.win.log("Need a mount and a running preview")
            return
        surface = self._surface()
        if surface:
            eng.stabilizer.pause(True)  # the stabiliser would hold the field the pulses are meant to move
        src = self._source()
        if src is None:
            eng.stabilizer.pause(False)
            return
        self.cal_b.setEnabled(False)
        self.cal_info.setText("calibrating…")
        stop = self._cal_stop = threading.Event()

        def run():
            tap = eng.add_tap(32)
            try:
                cal = calibrate(m, tap, src, log_cb=self.win.log_threadsafe, sky=self.ctx.sky_angle, stop=stop)
                self.ctx.calibration = cal
                self.win.bridge.post(lambda: (self._show_cal(cal), self._store_cal(cal)))
            except Exception as e:  # noqa: BLE001
                self.win.log_threadsafe(f"Calibration failed: {e}")
                self.win.bridge.post(lambda: self.cal_info.setText("failed"))
            finally:
                eng.remove_tap(tap)
                if surface:
                    eng.stabilizer.pause(False)
                self.win.bridge.post(lambda: self.cal_b.setEnabled(True))

        threading.Thread(target=run, daemon=True).start()

    def _show_cal(self, cal, note: str = "") -> None:
        import html

        ra, dec = cal.px_per_s
        text = (f"RA axis at {cal.angle_deg:.0f}°, {ra:.1f} / {dec:.1f} px/s, axes "
                f"{cal.orthogonality_error_deg:.1f}° from square")
        if note:
            text = (html.escape(text) + f"<br><span style='color:{theme.MUTED}; font-size:8pt'>"
                    + html.escape(note) + "</span>")
        self.cal_info.setText(text)

    def _bin(self) -> int:
        cam = self.ctx.camera
        return cam.roi.bin if cam is not None else 1

    def _store_cal(self, cal) -> None:
        """Save the axis calibration at once (in bin-1 pixels), for the next session."""
        s = self.ctx.settings
        s.guide_cal_j = (cal.J * self._bin()).tolist()
        s.guide_cal_camera, s.guide_cal_mount = s.camera_choice, s.mount_choice
        s.guide_cal_time = time.strftime("%Y-%m-%d %H:%M")
        s.guide_cal_sky_angle, s.guide_cal_mount_type = cal.sky_angle, s.mount_type
        s.guide_cal_meridian = cal.meridian or ""
        self.win.save_settings()

    def restore_calibration(self) -> None:
        """On mount connect: reuse the saved axis calibration if it was made with this camera and mount."""
        from ..control.guiding import Calibration

        s = self.ctx.settings
        if not s.guide_cal_j or s.guide_cal_camera != s.camera_choice or s.guide_cal_mount != s.mount_choice \
                or (s.guide_cal_mount_type or "eq") != s.mount_type:
            self.cal_info.setText("not calibrated")
            return
        angle = s.guide_cal_sky_angle if s.guide_cal_mount_type else None  # (older saves: no angle)
        cal = Calibration(np.array(s.guide_cal_j, dtype=float) / self._bin(), angle, s.guide_cal_meridian or None)
        self.ctx.calibration = cal
        self._show_cal(cal, f"Saved {s.guide_cal_time}. Calibrate again if the camera was turned in the "
                            "focuser" + (", or if the telescope is on the other side of the pier now."
                                         if s.mount_type == "eq" and cal.sky_angle is None else "."))
        self.win.log(f"Lock-on calibration from {s.guide_cal_time} restored")

    def forget_calibration_display(self) -> None:
        self.cal_info.setText("not calibrated")

    def store_settings(self, s) -> None:
        s.mount_rate = self.rate.currentText()
        if self.where.isEnabled():  # (Surface forces "where it is now" without changing the choice)
            s.lock_where = self.where.currentIndex()
        s.lock_kp, s.lock_deadband_px = self.kp.value(), self.deadband.value()

    def _resume_stabiliser(self) -> None:
        self._reaiming = False
        eng = self.ctx.engine
        if eng is not None:
            eng.stabilizer.pause(False)  # hold the field as it is now

    def toggle_lock(self, on: bool) -> None:
        from ..control.guiding import LockOn, LockSettings

        if not on:
            if self._reaiming:
                self._resume_stabiliser()
            if self.ctx.lock:
                self.ctx.lock.stop()
            self.ctx.lock = None
            self.lock_b.setText("Lock")
            if self._centring is None:
                self.err.setText("off")
            self.update_track_mode()  # the Object switch may have changed while locked
            return
        if self._centring is not None:  # a lock replaces a running "centre the clicked spot"
            self._centring.stop()
            self._centring = None
        m, eng, cal = self._mount(), self.ctx.engine, self.ctx.calibration
        if m is None or eng is None or cal is None:
            self.win.log("Calibrate first")
            self.lock_b.setChecked(False)
            return
        if not self.calibration_fits():
            self.lock_b.setChecked(False)
            return
        src = self._source()
        if src is None:
            self.lock_b.setChecked(False)
            return
        cam = self.ctx.camera
        if self.where.currentIndex() == 0:
            b = cam.roi.bin
            target = (cam.info.max_width / b / 2, cam.info.max_height / b / 2)
        else:
            f = eng.latest()
            p = src.position(f) if f else None
            if p is None:
                self.win.log("Object not found")
                self.lock_b.setChecked(False)
                return
            target = p
        self.ctx.lock = LockOn(eng, m, cal, src, target, LockSettings(kp=self.kp.value(),
                                                                       deadband_px=self.deadband.value()),
                               sky=self.ctx.sky_angle)
        self.ctx.lock.start()
        self.lock_b.setText("Unlock")

    def on_tick(self) -> None:
        m = self.ctx.mount
        if m is not None:
            poll = self._poll
            if poll is not None and poll[0] is m:
                self.pos_label.setText(poll[1] + self._watch_sun())
                if poll[2] is not None and not self.track_on.isDown():
                    self.track_on.setEnabled(True)
                    self.track_on.setChecked(poll[2])
            if not self._polling:
                self._polling = True
                threading.Thread(target=self._read_position, args=(m,), daemon=True, name="mount-position").start()
        self._update_field()
        c = self._centring
        if c is not None and not c.active:
            self.win.log("Clicked spot centred" + self._arrived() if c.state == "centred" else
                         f"⚠ Centring stopped: {c.why}" if c.why else f"Centring stopped ({c.state})")
            self._centring = None
        lk = self.ctx.lock
        if lk is not None and not lk.active and lk.why:  # it ended by itself
            what = "let go" if lk.state == "let go" else "stopped"
            self.win.log(f"⚠ Lock-on {what}: {lk.why}")
            self.lock_b.setChecked(False)
            self.err.setText(f"{what} (see the messages)")
        if self._reaiming:
            lock = self.ctx.lock
            if self._centring is None and (lock is None or lock.state == "locked"):  # the spot has arrived
                if lock is not None:
                    self.win.log("Lock-on: clicked spot centred" + self._arrived())
                self._resume_stabiliser()
        lk = self.ctx.lock or self._centring
        if lk is not None:
            e = lk.error_px
            self.err.setText(f"{lk.state}" + (f"  ·  error {math.hypot(*e):.1f} px  ·  rms {lk.rms_px:.1f} px"
                                               if e is not None else ""))
        self._update_plot()

    def on_frame(self, f) -> None:
        if self.plot_due():
            self._update_plot()

    def _update_plot(self) -> None:
        lk = self.ctx.lock or self._centring
        if lk is None:
            return
        h = lk.history[-200:]
        fast = list(lk.fast)
        if not h and not fast:
            return
        t0 = h[0][0] if h else fast[0][0]
        fast = [a for a in fast if a[0] >= t0 - 2]
        self.ex.setData([a[0] - t0 for a in h], [a[1] for a in h])
        self.ey.setData([a[0] - t0 for a in h], [a[2] for a in h])
        self.ex_fast.setData([a[0] - t0 for a in fast], [a[1] for a in fast])
        self.ey_fast.setData([a[0] - t0 for a in fast], [a[2] for a in fast])
        # symmetric about 0, at least +-5 px; single wild frames (a slew) do not squash the rest
        vals = [abs(v) for a in h for v in a[1:]]
        if fast:
            vals.append(float(np.percentile(np.abs([v for a in fast for v in a[1:]]), 99)))
        top = max(5.0, max(vals) * 1.15)
        self.plot.setYRange(-top, top, padding=0)

    def overlay(self, ov, f=None) -> None:
        from ..control.guiding import SurfaceSource

        lk = self.ctx.lock or self._centring
        if lk is None:
            return
        ov.target = tuple(lk.target)
        if isinstance(lk.src, SurfaceSource):
            # located in the frame being shown (lock-on itself measures only about once a second)
            pos = lk.src.locate(f) if f is not None else None
            pos = pos or lk.position
            if pos is None:
                return
            col = QColor(255, 180, 0)
            ov.circles.append((*pos, 14, col))
            ov.add_legend("circle", col, "Lock-on: the spot being held (moves to the blue ○)"
                          if lk is self.ctx.lock else "Clicked spot, on its way to the centre (blue ○)")


# =========================================================================== mosaic
def fmt_selen(where: tuple[float, float]) -> str:
    """Selenographic (lat, lon) as e.g. 26.0°N 14.9°E."""
    lat, lon = where
    return f"{abs(lat):.1f}°{'N' if lat >= 0 else 'S'} {abs(lon):.1f}°{'E' if lon >= 0 else 'W'}"


def fmt_radec(ra_h: float, dec_deg: float) -> str:
    """As e.g. RA 05h 12m 03s, Dec +21° 04′ 10″."""
    from ..hardware.lx200 import format_dec, format_ra

    h, m, s = format_ra(ra_h).split(":")
    d, rest = format_dec(dec_deg).split("*")
    return f"RA {h}h {m}m {s}s, Dec {d}° {rest.replace(':', '′ ')}″"


# =========================================================================== Moon (live feature labels)
MOON_GROUPS = {  # features.GROUPS key -> (check box text, label colour, tooltip)
    "maria": ("Maria, lakes, bays, marshes", QColor(130, 200, 255),
              "The dark plains: Mare, Oceanus, Lacus, Sinus, Palus (and the few named albedo features)."),
    "craters": ("Craters", QColor(255, 236, 160), "Named craters (about 1,600). Outlines show their rims."),
    "mountains": ("Mountains and capes", QColor(255, 170, 90), "Mons / Montes and Promontorium."),
    "valleys": ("Valleys, rilles, ridges, scarps", QColor(140, 230, 150),
                "Vallis, Rima (rilles), Dorsum (wrinkle ridges), Rupes (scarps) and Catena (crater chains)."),
    "landing sites": ("Landing sites (Apollo, Luna, Surveyor)", QColor(255, 100, 210),
                      "Named landing sites, and the small craters named by the astronauts around them."),
    "satellite craters": ("Lettered craters (Copernicus A, …: thousands)", QColor(205, 195, 160),
                          "The ~7,000 lettered satellite craters. Only useful at high magnification and "
                          "density; otherwise they crowd out the named features."),
}
# density 1..10 -> (most labels, smallest feature labelled in screen px)
MOON_DENSITY = [(4, 80), (6, 60), (9, 46), (13, 36), (18, 28), (25, 22), (35, 17), (50, 13), (70, 10), (100, 7),
                (140, 5), (200, 4)]
GRID_COLOUR = QColor(150, 210, 230, 120)
GRID_MAIN = QColor(170, 235, 255, 210)  # the equator and the 0° meridian


class MoonPanel(Panel):
    title = "Moon"
    tab_tip = "Names of lunar features on the live preview: the video is plate solved against a map of the Moon."

    def __init__(self, win) -> None:
        super().__init__(win)
        from PySide6.QtWidgets import QCompleter

        from ..lunar import features

        s = win.ctx.settings
        self.tracker = None
        self._tracker_engine = None
        self._margin_shown = True  # copy of the Capture tab's "show margin" (read by the tracker thread)
        self.target = None  # features.Feature searched for
        self._refine_after: float | None = None  # Go to done at this time.time(): centre precisely once solved
        self.info: tuple | None = None  # (lat, lon or None, sx, sy, lines, monotonic time) of the last click
        lay = QVBoxLayout(self)

        g = QGroupBox("Feature labels")
        self.on = QCheckBox("Show labels on the preview")
        self.on.setChecked(s.moon_labels)
        self.density = QSlider(Qt.Orientation.Horizontal)
        self.density.setRange(1, len(MOON_DENSITY))
        self.density.setValue(int(np.clip(s.moon_density, 1, len(MOON_DENSITY))))
        self.density_val = QLabel("")
        self.density_val.setMinimumWidth(90)
        drow = QHBoxLayout()
        drow.addWidget(self.density, 1)
        drow.addWidget(self.density_val)
        dw = QWidget()
        dw.setLayout(drow)
        drow.setContentsMargins(0, 0, 0, 0)
        self.outlines = QCheckBox("Crater outlines")
        self.outlines.setChecked(s.moon_outlines)
        self.lit_only = QCheckBox("Lit side only")
        self.lit_only.setChecked(s.moon_lit_only)
        self.grid = QCheckBox("Latitude / longitude lines")
        self.grid.setChecked(s.moon_grid)
        self.grid_step = QComboBox()
        self.grid_step.addItem("automatic", 0.0)
        from ..lunar.grid import STEPS

        for st in STEPS:
            self.grid_step.addItem(f"every {st:g}°", st)
        self.grid_step.setCurrentIndex(max(0, self.grid_step.findData(float(s.moon_grid_step))))
        _pair_grid(g, [[(None, self.on), (None, self.lit_only)],
                       [("Density", dw), (None, self.outlines)],
                       [(None, self.grid), ("Spacing", self.grid_step)]])
        lay.addWidget(g)

        g = QGroupBox("What to label")
        grid = QGridLayout(g)
        self.groups = {}
        for i, (key, (text, col, hint)) in enumerate(MOON_GROUPS.items()):
            cb = QCheckBox(text)
            tip(cb, hint)
            cb.setChecked(key in s.moon_groups)
            style(cb, f"moonGroup{i}", f"color: {col.name()};")
            cb.toggled.connect(self._save)
            grid.addWidget(cb, i // 2, i % 2)
            self.groups[key] = cb
        lay.addWidget(g)

        g = QGroupBox("Find a feature")
        grid = QGridLayout(g)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Name, e.g. Plato")
        comp = QCompleter(sorted(set(features.names())), self.find)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        self.find.setCompleter(comp)
        comp.activated.connect(self._find)
        self.find.returnPressed.connect(lambda: self._find(self.find.text()))
        self.goto_b = QPushButton("Go to")
        self.clear_b = QPushButton("Clear")
        self.find_info = QLabel("")
        self.find_info.setWordWrap(True)
        grid.addWidget(self.find, 0, 0)
        grid.addWidget(self.goto_b, 0, 1)
        grid.addWidget(self.clear_b, 0, 2)
        grid.addWidget(self.find_info, 1, 0, 1, 3)
        grid.setColumnStretch(0, 1)
        lay.addWidget(g)
        self.goto_b.clicked.connect(self.goto_target)
        self.clear_b.clicked.connect(self._clear_target)

        hint = QLabel("Right-click the preview to read more about a spot: its lunar latitude and longitude, the "
                      "Sun's height there and the named features at it. (Left-click centres the spot, as "
                      "always in Surface mode.)")
        hint.setWordWrap(True)
        style(hint, "moonHint", f"color: {theme.MUTED};")
        lay.addWidget(hint)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.click_info = QLabel("")
        self.click_info.setWordWrap(True)
        self.click_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.click_info)
        lay.addStretch(1)

        for w in (self.on, self.outlines, self.lit_only, self.grid):
            w.toggled.connect(self._save)
        self.grid_step.currentIndexChanged.connect(self._save)
        self.density.valueChanged.connect(self._save)
        tip(self.grid, "Draw lines of selenographic latitude and longitude, labelled; the equator and the 0° "
                       "meridian brighter.")
        tip(self.grid_step, "Degrees between the lines. Automatic: as fine as possible with the lines at least "
                            "~90 screen px apart (1° when zoomed in, up to 30° for the whole Moon).")
        self.on.toggled.connect(lambda _=False: self.on_tick())
        tip(self.on, "Plate solve the live video against a map of the Moon (every ~10 s, in the background) and "
                     "write the names of the features in view on the preview. Between solves the labels follow "
                     "the image. Needs the right focal length (Setup tab).")
        tip(self.density, "How many labels: few (only the biggest features) to many (smaller ones too). The "
                          "biggest features always come first; labels that would overlap are left out.")
        tip(self.outlines, "Draw the rim of each labelled crater (its real size; seen at an angle near the limb).")
        tip(self.lit_only, "Leave out features on the night side (keeps the earthshine side clean).")
        tip(self.find, "Type a feature's name (any of the 9,000 IAU names). In view it is marked in white; "
                       "elsewhere an arrow at the edge points to it.")
        tip(self.goto_b, "Move the mount so the feature comes to the centre of the field (needs the Mount tab "
                         "calibration). The labels are solved again on arrival.")
        tip(self.clear_b, "Stop marking the feature.")
        tip(self.status, "The plate solve behind the labels: where the field is on the Moon and how sure it is.")
        self._show_density()

    # ------------------------------------------------------------------ settings
    def _save(self, *_) -> None:
        s = self.ctx.settings
        s.moon_labels = self.on.isChecked()
        s.moon_density = self.density.value()
        s.moon_outlines = self.outlines.isChecked()
        s.moon_lit_only = self.lit_only.isChecked()
        s.moon_grid = self.grid.isChecked()
        s.moon_grid_step = float(self.grid_step.currentData())
        s.moon_groups = [k for k, cb in self.groups.items() if cb.isChecked()]
        self._show_density()

    def _show_density(self) -> None:
        n, _ = MOON_DENSITY[self.density.value() - 1]
        self.density_val.setText(f"up to {n} labels")

    # ------------------------------------------------------------------ the tracker
    def _orientation(self):
        """Sensor px -> sky arcsec from the mount calibration (turned with the sky since), or None."""
        from ..imaging.moon import SkyOrientation

        cal, cam = self.ctx.calibration, self.ctx.camera
        if cal is None or cam is None:
            return None
        sa = self.ctx.sky_angle
        cal = cal.at(sa.read()) if sa is not None else cal
        o = SkyOrientation.from_object_motion(cal.J[:, 0], cal.J[:, 1])
        p = np.column_stack([o.east, o.north]) / cam.pixel_scale(self.ctx.settings.effective_focal_mm)
        return np.linalg.inv(p)

    def solved_orientation(self):
        """Sensor px -> sky arcsec: the orientation of the labels' last solve if recent, else the mount
        calibration's, else None (its scale is not to be trusted: only its turn and mirroring)."""
        from ..lunar.tracker import REUSE_ORIENTATION_S

        tr = self.tracker
        fr = tr.frame if tr is not None else None
        if fr is not None and time.time() - tr.t_solved < REUSE_ORIENTATION_S:
            return fr.px_to_sky
        return self._orientation()

    def _start_tracker(self) -> None:
        from ..lunar import maps
        from ..lunar.tracker import MoonTracker

        eng, cam = self.ctx.engine, self.ctx.camera
        self.win.ensure_lunar_maps()
        self.tracker = MoonTracker(self._shown_kind, self.win.lunar_view, maps.get,
                                   lambda: cam.pixel_scale(self.ctx.settings.effective_focal_mm), self._orientation,
                                   paused=lambda: eng.recording)
        self._tracker_engine = eng
        self.tracker.start()

    def _shown_kind(self):
        """The newest frame of the kind the preview shows: the full read-out while stabilising with the
        margin shown, else the (cropped) frame (the labels are matched against the frame being shown)."""
        eng = self.ctx.engine
        if eng is None:
            return None
        f, raw = eng.latest_pair()
        return raw if raw is not None and raw is not f and self._margin_shown else f

    def _stop_tracker(self) -> None:
        if self.tracker is not None:
            self.tracker.stop()
        self.tracker, self._tracker_engine = None, None

    def on_connected(self) -> None:
        self._stop_tracker()  # a new camera: solve afresh
        self.on_tick()

    def on_tick(self) -> None:
        eng = self.ctx.engine
        self._margin_shown = self.win.capture.show_margin.isChecked()
        # (Planet mode: not the Moon's surface; nothing to solve, and the last solve's labels must go)
        surface = self.win.capture.object_type() == "surface"
        want = self.on.isChecked() and eng is not None and eng.running and surface
        if want and (self.tracker is None or self._tracker_engine is not eng):
            self._stop_tracker()
            self._start_tracker()
        elif not want and self.tracker is not None:
            self._stop_tracker()
        tr = self.tracker
        if tr is None:
            self.status.setText("Labels off." if not self.on.isChecked()
                                else "Labels pause in Planet mode (Capture → Follow)." if not surface
                                else "Start the preview to see labels.")
        else:
            fr = tr.frame
            where = self._field_centre(fr)
            txt = f"Plate solve: {tr.status}."
            if fr is not None:
                txt += (f"\nField centre {where}, {fr.km_per_px:.2f} km/px. "
                        f"Solved {time.time() - tr.t_solved:.0f} s ago"
                        + ("; following the image." if tr.tracking else "; lost the field, solving again."))
            off = getattr(tr, "scale_off", None)
            if fr is not None and off is not None:
                txt += (f"\nThe image scale is {abs(off):.1%} {'coarser' if off > 0 else 'finer'} than the Setup tab "
                        "gives (the Barlow factor is off?). The labels use the measured scale; measure it on the "
                        "Setup tab (Image scale → Measure) so the mosaic and everything else use it too.")
            if tr.fails_in_row >= 3 and (tr.last_message.startswith("no clear match")
                                         or "image scale" in tr.last_message):
                txt += ("\nThe solves keep failing. If the Barlow factor is off, so is the image scale the "
                        "solve needs: measure it on the Setup tab (Image scale → Measure).")
            self.status.setText(txt)
        self._update_find_info()
        self._refine_goto()

    def _refine_goto(self) -> None:
        """After a Go to (open loop, ~10-20" off): once the new field is solved, centre the feature with
        the closed-loop click-to-centre (Surface mode)."""
        t0, tr, t, cam = self._refine_after, self.tracker, self.target, self.ctx.camera
        if t0 is None or tr is None or t is None or cam is None:
            return
        if time.time() - t0 > 60:
            self._refine_after = None
            return
        if tr.t_solved <= t0 or not tr.tracking:
            return
        self._refine_after = None
        tx, ty, front = tr.frame.px_of_selen(t.lat, t.lon)
        r = cam.roi
        if bool(front) and r.x <= float(tx) < r.x + r.w and r.y <= float(ty) < r.y + r.h \
                and self.win.capture.object_type() == "surface":
            self.win.mount_panel.picked(float(tx), float(ty))

    def _field_centre(self, fr) -> str:
        cam = self.ctx.camera
        if fr is None or cam is None:
            return "?"
        r = cam.roi
        lat, lon, on = fr.selen_of(r.x + r.w / 2, r.y + r.h / 2)
        return fmt_selen((float(lat), float(lon))) if bool(on) else "off the Moon"

    # ------------------------------------------------------------------ preview overlay
    def overlay(self, ov, f) -> None:
        """Labels for the frame being shown (f: its ROI gives the sensor position)."""
        from ..lunar import features as F

        tr = self.tracker
        if tr is None or f is None:
            return
        fr = tr.frame_for(f, fallback=False)  # matched to this very frame: the labels stay on the image
        if tr.frame is None:
            ov.texts.append(f"Moon: {tr.status}")
            return
        if fr is None or not tr.tracking:  # this frame does not match the solved field (slew, clouds, …)
            ov.texts.append(f"Moon: lost the field, solving again ({tr.status})")
            return
        r = f.roi
        local = fr.offset(r.x, r.y)  # frame px of the shown frame
        s = max(1e-6, self.win.view._geometry()[0])  # screen px per frame px
        n_max, min_screen = MOON_DENSITY[self.density.value() - 1]
        groups = [k for k, cb in self.groups.items() if cb.isChecked()]
        labs = F.labels(local, r.w, r.h, min_px=min_screen / s, kinds=F.kinds_of(groups),
                        lit_only=self.lit_only.isChecked())[:n_max]
        # the feature searched for first, so it always gets its label
        t = self.target
        if t is not None:
            tx, ty, front = fr.px_of_selen(t.lat, t.lon)
            tx, ty, front = float(tx), float(ty), bool(front)
            inside = front and r.x <= tx < r.x + r.w and r.y <= ty < r.y + r.h
            white = QColor(255, 255, 255)
            if inside:
                x, y, fr_ok = F.outline(fr, t)
                if fr_ok.all():
                    ov.polys.append((np.column_stack([x, y]), white, True))
                ov.circles.append((tx, ty, 6 / s, white))
                ov.labels.append((tx, ty - 14 / s, t.name, white, True))
            elif front:
                cx, cy = r.x + r.w / 2, r.y + r.h / 2
                d = np.array([tx - cx, ty - cy])
                arcmin = float(np.hypot(*(fr.px_to_sky @ d))) / 60
                L = 0.35 * min(r.w, r.h)
                v = d / max(np.hypot(*d), 1e-9) * L
                ov.arrows.append((cx, cy, float(v[0]), float(v[1]), white, f"{t.name} {arcmin:.0f}′"))
        for lb in labs:
            f_ = lb.feature
            if t is not None and f_.name == t.name:
                continue
            g = F.group_of(f_.kind)
            col = QColor(MOON_GROUPS[g][1])
            if not lb.lit:
                col.setAlpha(140)
            sx, sy = lb.x + r.x, lb.y + r.y
            strong = g == "maria"
            if g == "landing sites":
                ov.circles.append((sx, sy, 4 / s, col))
                sy -= 12 / s  # the name above the marker
            elif self.outlines.isChecked() and g in ("craters", "satellite craters") and lb.radius_px * s >= 6:
                x, y, ok = F.outline(local, f_)
                if ok.all():
                    edge = QColor(col)
                    edge.setAlpha(110 if lb.lit else 70)
                    ov.polys.append((np.column_stack([x + r.x, y + r.y]), edge, True))
            ov.labels.append((sx, sy, f_.name, col, strong))
        if self.grid.isChecked():
            self._grid_overlay(ov, local, r, s)
        age = time.time() - tr.t_solved
        ov.texts.append(f"Moon: {self._field_centre(fr)} · {fr.km_per_px:.2f} km/px · solved {age:.0f} s ago")
        if self.info is not None:
            lat, lon, sx, sy, lines, t0 = self.info
            if lat is not None:  # stays on the clicked ground when the field moves
                x, y, front = fr.px_of_selen(lat, lon)
                sx, sy = float(x), float(y)
                if not bool(front):
                    sx = None
            if sx is not None and time.monotonic() - t0 < 20 and r.x <= sx < r.x + r.w and r.y <= sy < r.y + r.h:
                ov.callout = (sx, sy, lines)

    def _grid_overlay(self, ov, local, r, s: float) -> None:
        """Latitude / longitude lines with their values at the left (parallels) and top (meridians) edge.
        Drawn under the feature labels: their labels come last, so feature names win any overlap."""
        from ..lunar import grid as G

        step = float(self.grid_step.currentData()) or G.auto_step(local.km_per_px, 90 / s)
        inset = 34 / s  # labels this far inside the edge (frame px)
        for gl in G.lines(local, r.w, r.h, step):
            main = abs(gl.value) < 1e-6
            col = GRID_MAIN if main else GRID_COLOUR
            best = None
            for seg in gl.segments:
                ov.polys.append((seg + np.array([r.x, r.y]), col, False, 1.6 if main else 1.0))
                ok = (seg[:, 0] >= inset) & (seg[:, 0] < r.w - inset) & (seg[:, 1] >= inset) & (seg[:, 1] < r.h - inset)
                if ok.any():
                    pts = seg[ok]
                    p = pts[np.argmin(pts[:, 0] if gl.kind == "lat" else pts[:, 1])]
                    key = p[0] if gl.kind == "lat" else p[1]
                    if best is None or key < best[0]:
                        best = (key, p)
            if best is not None:
                lab = QColor(col)
                lab.setAlpha(230)
                ov.labels.append((best[1][0] + r.x, best[1][1] + r.y, G.fmt(gl.kind, gl.value), lab, False))

    # ------------------------------------------------------------------ right-click: what is there
    def place_of(self, x: float, y: float) -> str:
        """A spot in the preview (sensor px) for the messages: "9.6°N 20.1°W (Copernicus)". Empty when that is not
        known: the labels are off, this picture is not solved, or the spot is beside the Moon."""
        from ..lunar import features as F

        fr = self.tracker.frame_for(self.win.view._frame, fallback=False) if self.tracker is not None else None
        if fr is None:
            return ""
        lat, lon, on = fr.selen_of(x, y)
        if not bool(on):
            return ""
        inside, near = F.at(float(lat), float(lon))
        name = inside[0][0].name if inside else f"near {near[0].name}" if near is not None else ""
        return fmt_selen((float(lat), float(lon))) + (f" ({name})" if name else "")

    def info_at(self, x: float, y: float) -> None:
        """Right-click on the preview (sensor px): the lunar position and the named features there."""
        from ..lunar import features as F
        from ..lunar.ephemeris import selen_vector

        if self.tracker is None:
            self.win.log("Turn on the labels on the Moon tab to see what is at a spot")
            return
        fr = self.tracker.frame_for(self.win.view._frame, fallback=False)  # the frame that was clicked on
        if fr is None:
            self.win.log("Moon: not plate solved yet" if self.tracker.frame is None
                         else "Moon: this image does not match the solved field (it moved?): try again in a moment")
            return
        lat, lon, on = fr.selen_of(x, y)
        if not bool(on):
            lines = ["Off the Moon"]
            lat = lon = None
        else:
            lat, lon = float(lat), float(lon)
            sun = float(np.degrees(np.arcsin(np.clip(selen_vector(lat, lon) @ fr.view.sun_vector(), -1, 1))))
            lines = [fmt_selen((lat, lon)) + (f" · Sun {sun:.0f}° up" if sun > 0 else " · night side")]
            inside, near = F.at(lat, lon)
            if inside:
                small = inside[0][0]
                lines.append(f"{small.name} ({small.kind}, {small.diameter_km:.0f} km)")
                if small.origin:
                    o = small.origin if len(small.origin) <= 70 else small.origin[:68] + "…"
                    lines.append(f"Named after: {o}")
                if len(inside) > 1:
                    big = inside[-1][0]
                    lines.append(f"In {big.name} ({big.kind}, {big.diameter_km:.0f} km)")
            elif near is not None:
                lines.append(f"Near {near[0].name} ({near[0].kind}), {near[1]:.0f} km away")
        self.info = (lat, lon, x, y, lines, time.monotonic())
        self.click_info.setText("Right-clicked: " + " · ".join(lines))

    # ------------------------------------------------------------------ find / go to
    def _find(self, text: str) -> None:
        from ..lunar import features as F

        f = F.find(text)
        if f is None:
            self.target = None
            self.find_info.setText(f"No feature called “{text.strip()}”.")
            return
        self.target = f
        self._update_find_info()

    def _clear_target(self) -> None:
        self.target = None
        self.find.clear()
        self.find_info.setText("")

    def _update_find_info(self) -> None:
        t = self.target
        if t is None:
            return
        desc = f"{t.name}: {t.kind}, {t.diameter_km:.0f} km, at {fmt_selen((t.lat, t.lon))}."
        fr = self.tracker.frame if self.tracker is not None else None
        cam = self.ctx.camera
        if fr is not None and cam is not None:
            tx, ty, front = fr.px_of_selen(t.lat, t.lon)
            r = cam.roi
            if not bool(front):
                desc += " On the far side right now (not visible from Earth)."
            elif r.x <= float(tx) < r.x + r.w and r.y <= float(ty) < r.y + r.h:
                desc += " In view (white)."
            else:
                d = np.array([float(tx) - (r.x + r.w / 2), float(ty) - (r.y + r.h / 2)])
                desc += f" {np.hypot(*(fr.px_to_sky @ d)) / 60:.0f}′ from the field centre (arrow)."
        if t.origin:
            desc += f" Named after: {t.origin}"
        self.find_info.setText(desc)

    def goto_target(self) -> None:
        """Move the mount so the searched feature comes to the field centre (open loop: which way from the mount
        calibration, how far from the plate solve); the labels solve again once the field is still."""
        typed = self.find.text().strip()
        if typed and (self.target is None or self.target.name != typed):
            self._find(typed)  # (typed without pressing Enter)
        t, m, cam = self.target, self.ctx.mount, self.ctx.camera
        fr = self.tracker.frame if self.tracker is not None else None
        if t is None:
            self.win.log(f"Moon: no feature called “{typed}”" if typed else "Moon: find a feature first")
            return
        if m is None or self.ctx.calibration is None:
            self.win.log("Moon: Go to needs a connected mount and the Mount tab calibration")
            return
        if not self.win.mount_panel.calibration_fits():
            return
        if fr is None or cam is None:
            self.win.log("Moon: not plate solved yet")
            return
        if self.ctx.engine is not None and self.ctx.engine.recording:
            self.win.log("Moon: stop recording before moving the mount")
            return
        tx, ty, front = fr.px_of_selen(t.lat, t.lon)
        if not bool(front):
            self.win.log(f"Moon: {t.name} is on the far side right now")
            return
        r = cam.roi
        d = np.array([r.x + r.w / 2 - float(tx), r.y + r.h / 2 - float(ty)])  # the object must move by this
        sa = self.ctx.sky_angle
        cal = self.ctx.calibration
        cal = cal.at(sa.read()) if sa is not None else cal
        cmd = np.linalg.solve(cal.px_per_arcsec(fr.px_to_sky, self.win.mount_panel.declination()), d)
        if not self.win.may_move_near_sun("Go to", float(cmd[0]), float(cmd[1])):
            return
        if self.ctx.lock:
            self.win.mount_panel.lock_b.setChecked(False)
        eng = self.ctx.engine
        if eng is not None:
            eng.stabilizer.pause(True)  # let the field move; the stabiliser holds the new one afterwards

        def run() -> None:
            try:
                m.goto_offset(float(cmd[0]), float(cmd[1]))
                time.sleep(0.2)
                m.wait_idle(timeout=120)
                time.sleep(1.0)
                msg = f"Moon: at {t.name}"
                self._refine_after = time.time()
            except Exception as e:  # noqa: BLE001
                msg = f"Moon: Go to failed: {e}"
            finally:
                if eng is not None:
                    eng.stabilizer.pause(False)  # (and hold the field seen now)
            if self.tracker is not None:
                self.tracker.t_solved = 0.0  # solve the new field now
            self.win.bridge.post(lambda: self.win.log(msg))

        threading.Thread(target=run, name="moon-goto", daemon=True).start()
        self.win.log(f"Moon: moving to {t.name} ({np.hypot(*(fr.px_to_sky @ d)) / 60:.0f}′)")


class MosaicPanel(Panel):
    title = "Moon mosaic"
    tab_tip = "Automatic Moon mosaic: the mount visits a grid of tiles and records each one."

    def __init__(self, win) -> None:
        super().__init__(win)
        from .moon_map import MoonMapView

        s = win.ctx.settings
        lay = QVBoxLayout(self)
        g = QGroupBox("Plan")
        self.diam = _spin(29.0, 34.5, s.moon_diam_arcmin, 0.1, 1, "′")
        self.diam_auto = QCheckBox("From the Moon's distance")
        self.diam_auto.setChecked(s.moon_diam_auto)
        self.overlap = _spin(10, 50, int(s.mosaic_overlap * 100), 5, suffix=" %")
        self.limb_margin = _spin(0, 100, int(round(s.mosaic_limb_margin * 100)), 5, suffix=" %")
        self.skip_night = QCheckBox("Skip the night side")
        self.skip_night.setChecked(s.mosaic_skip_night)
        self.frames = _spin(0, 100000, s.mosaic_frames, 100)
        self.seconds = _spin(0, 600, s.mosaic_seconds, 5, 1, " s")
        self.seconds.setSpecialValueText("off")
        self.expose_brightest = QCheckBox("Set the exposure on the brightest tile first")
        self.expose_brightest.setChecked(s.mosaic_expose_brightest)
        self.phase_label = QLabel("")
        self.phase_label.setWordWrap(True)
        self.plan = QLabel("")
        self.plan.setWordWrap(True)
        style(self.plan, "mosaicStats", "font-weight: bold;")
        _pair_grid(g, [[("Moon diameter", self.diam), (None, self.diam_auto)],
                       [("Minimum overlap", self.overlap), (None, self.skip_night)],
                       [("Past the limb", self.limb_margin), (None, QLabel(""))],
                       [("Frames per tile", self.frames), ("Seconds per tile", self.seconds)],
                       [(None, self.expose_brightest, 2)],
                       [(None, self.phase_label, 2)],
                       [(None, self.plan, 2)]])
        lay.addWidget(g)
        howto = QLabel("Point at the Moon (any part of it), then Start. The mosaic uses the full sensor "
                       "(your ROI comes back afterwards). The mount is calibrated with small GoTo moves, the "
                       "field is plate solved against a map of the Moon to find where it starts, then each tile "
                       "is placed by matching lunar features with the tiles already taken. "
                       "Tracking is set to lunar.")
        howto.setWordWrap(True)
        lay.addWidget(howto)
        row = QHBoxLayout()
        self.start_b = QPushButton("Start mosaic")
        self.stop_b = QPushButton("Stop")
        row.addWidget(self.start_b)
        row.addWidget(self.stop_b)
        lay.addLayout(row)
        self.map = MoonMapView()
        lay.addWidget(self.map, 1)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumHeight(120)
        lay.addWidget(self.logbox)
        self.start_b.clicked.connect(self.start)
        self.stop_b.clicked.connect(self.stop)
        for w in (self.diam, self.overlap, self.limb_margin, self.frames, self.seconds):
            w.valueChanged.connect(self.update_plan)
        for w in (self.diam_auto, self.skip_night, self.expose_brightest):
            w.toggled.connect(self.update_plan)
        self.diam_auto.toggled.connect(lambda on: self.diam.setEnabled(not on))
        self.diam.setEnabled(not s.moon_diam_auto)
        self._dirty = False
        self._restore: tuple | None = None  # (ROI, bit depth, crop, follow, output) to put back after the run
        self._save_map_pending = False
        self._error = False
        self._t_start = 0.0
        self._last_estimate = 0.0
        tip(self.diam, "Apparent diameter of the Moon, 29.3′ to 34.1′ depending on its distance. "
                       "Used to plan the grid of tiles.")
        tip(self.diam_auto, "Calculate the diameter from the Moon's distance right now.")
        tip(self.overlap, "Neighbouring tiles overlap at least this much. Each row is fitted to the Moon's "
                          "width there (only its sunlit part, with 'Skip the night side'), with the fewest tiles "
                          "that keep this overlap, so the actual overlap is often more (shown in the plan).\n"
                          "More overlap = more tiles, but more shared features for placing the tiles and easier "
                          "stitching. Below about 15 % placing the tiles gets unreliable.")
        tip(self.limb_margin, "How far the outer tiles reach past the Moon's limb, as a share of a tile's "
                              "shorter side. GoTo and plate-solving errors move the tiles a little: without this "
                              "margin a tile that just grazes the limb can cut it off. At least half of it is "
                              "always kept; the rest only where it does not cost another tile.\nMore = more "
                              "tiles; 0 = tiles end at the limb.")
        tip(self.skip_night, "Cover only the sunlit part of the Moon (from tonight's phase), plus the 'past the "
                             "limb' margin at the terminator.\nTurn off to capture the earthshine too.")
        tip(self.expose_brightest, "Exposure and gain are the same for every tile (one exposure stitches "
                                   "evenly), so the brightest tile decides them. With this on, the mosaic first "
                                   "goes to the tile predicted to be the brightest (NASA Moon maps lit by tonight's "
                                   "Sun; marked ☀ on the map), runs Auto exposure there with the Capture tab's "
                                   "target level and limits, and keeps that for all tiles.\n"
                                   "Off: the exposure set now is used for all tiles.")
        tip(self.frames, "Frames recorded per tile. 0 = use only the time limit.")
        tip(self.seconds, "Maximum seconds recorded per tile. 'off' = use only the frame limit.")
        tip(self.phase_label, "Tonight's Moon, and how the sensor is oriented on the sky (north/east arrows on "
                              "the map). The orientation comes from the Mount tab calibration if there is one; "
                              "the mosaic measures it itself at the start.")
        tip(self.plan, "What the mosaic will produce: tiles, frames, SER files, disk space and roughly how "
                       "long it takes at the current frame rate (estimated for the full sensor).")
        tip(self.start_b, "Switch to the full sensor, calibrate the mount with small GoTo moves, then visit "
                          "every tile, place it precisely by matching lunar features, and record one SER file "
                          "per tile.")
        tip(self.stop_b, "Stop the mosaic. The mount stops where it is and goes on tracking. Tiles recorded so far are "
                         "kept.")
        tip(self.map, "Tonight's Moon as the camera will see it, with the planned tiles in capture order.\n"
                      "Orange: planned. Green: placed by feature matching. Blue: placed via a neighbour. "
                      "Yellow: position not verified. Grey: skipped (dark). "
                      "Teal: where neighbouring tiles overlap. ☀: the tile predicted to be the brightest.\n"
                      "The captured mosaic is drawn in as the tiles come in.\n"
                      "Magenta: the camera's field of view, plate solved from the live video against a map of "
                      "the Moon (dashed: the last solved one, e.g. while the mount moves), and the path it "
                      "took since the start (circle).")
        tip(self.logbox, "Mosaic progress: each tile's position, match quality and file.")
        self.update_plan()

    # ------------------------------------------------------------------ planning
    def _phase(self):
        """Tonight's Moon (or the simulated Moon's phase when the simulator is connected)."""
        from ..imaging.moon import moon_phase

        sky = self.ctx.sky
        return sky.moon_phase() if sky is not None and hasattr(sky, "moon_phase") else moon_phase()

    def _orientation_guess(self):
        from ..imaging.moon import SkyOrientation

        cal = self.ctx.calibration
        if cal is not None:
            sky = self.ctx.sky_angle
            cal = cal.at(sky.read()) if sky is not None else cal  # turned with the sky since (alt-az, flip)
            return SkyOrientation.from_object_motion(cal.J[:, 0], cal.J[:, 1]), "from the Mount tab calibration"
        return SkyOrientation(), "assumed north up (calibrate on the Mount tab, or the mosaic measures it)"

    def _full_roi(self):
        cam = self.ctx.camera
        return cam.full_roi(cam.roi.bin) if cam is not None else None

    def _fps_full(self) -> float:
        """Frame rate to expect on the full sensor: the current rate scaled by the pixel count (read-out and
        USB bound), never faster than the exposure allows."""
        cam, eng = self.ctx.camera, self.ctx.engine
        exp_s = max(1e-5, self.win.capture.exp.value() / 1000)
        fps = eng.fps if eng is not None and eng.running else 0.0
        full, roi = self._full_roi(), cam.roi
        if fps and (roi.w, roi.h) != (full.w, full.h):
            fps *= (roi.w * roi.h) / (full.w * full.h)
        return min(fps, 1 / exp_s) if fps else 1 / exp_s

    def _settings(self, phase, orient):
        from ..control.mosaic import MosaicSettings

        cp = self.win.capture
        after = self.win.mount_panel.track.currentText()  # (the rate the Mount tab shows)
        return MosaicSettings(tracking_rate_after=after if after in TRACK_RATES else "sidereal",
                              moon_diam_arcsec=self.diam.value() * 60, min_overlap=self.overlap.value() / 100,
                              limb_margin=self.limb_margin.value() / 100,
                              frames_per_tile=self.frames.value() or None,
                              seconds_per_tile=self.seconds.value() or None,
                              out_dir=str(resolve_out_dir(cp.out_dir.text())), debayer=cp.debayer_on(),
                              phase=phase, skip_night=self.skip_night.isChecked(), orientation=orient,
                              expose_on_brightest=self.expose_brightest.isChecked(),
                              auto_exposure=cp._ae_settings(), record_template=replace(cp.record_spec(None, None), lookback_s=0.0))

    def _render_moon(self):
        """The Moon's predicted brightness now (lunar.render.render), or None without the Moon maps."""
        from ..lunar import maps
        from ..lunar.render import render

        if not maps.available():
            return None
        view = self.win.lunar_view()
        return lambda px_to_sky, centre, shape: render(view, maps.get(), px_to_sky, centre, shape)

    def _brightest(self, plan, scale: float, orient) -> tuple[int, float] | None:
        """Before the run: (index, peak relative to the median tile) of the tile predicted to be the brightest."""
        from ..control.mosaic import predict_tile_peaks

        rm = self._render_moon()
        if rm is None or not plan.tiles:
            return None
        sky_to_map = np.column_stack([orient.east, orient.north]) / scale
        try:
            peaks = predict_tile_peaks(plan, rm, np.linalg.inv(sky_to_map))
        except Exception:  # noqa: BLE001
            return None
        if not peaks.any():
            return None
        i = int(np.argmax(peaks))
        return i, float(peaks[i] / np.median(peaks[peaks > 0]))

    def update_plan(self) -> None:
        from ..control.mosaic import estimate, plan_mosaic
        from .moon_map import fmt_bytes, fmt_duration

        phase = self._phase()
        if self.diam_auto.isChecked():
            self.diam.blockSignals(True)
            self.diam.setValue(round(phase.diameter_arcsec / 60, 1))
            self.diam.blockSignals(False)
        run = self.ctx.mosaic
        if run is not None and run.active:
            return  # the running mosaic owns the map and the stats
        orient, source = self._orientation_guess()
        sky = self.ctx.sky
        now = sky.now().astimezone() if sky is not None else datetime.now().astimezone()
        when = now.strftime("%H:%M" if now.date() == datetime.now().date() else "%Y-%m-%d %H:%M")
        self.phase_label.setText(f"Moon at {when}: {phase.describe()}. Orientation {source}.")
        cam = self.ctx.camera
        if cam is None:
            self.plan.setText("Connect a camera to see the plan.")
            self.map.set_plan(None, phase, orient)
            return
        full = self._full_roi()
        scale = cam.pixel_scale(self.ctx.settings.effective_focal_mm)
        s = self._settings(phase, orient)
        p = plan_mosaic(s.moon_diam_arcsec, scale, full.w, full.h, s.min_overlap,
                        phase=phase if s.skip_night else None, orientation=orient, limb_margin=s.limb_margin)
        fps = self._fps_full()
        bpf = full.w * full.h * (2 if self.win.capture.bits.currentIndex() == 1 else 1) * (3 if s.debayer else 1)
        e = estimate(p, s, fps, bpf)
        self._last_estimate = time.monotonic()
        self.map.brightest = None
        if not p.tiles:
            self.plan.setText("Nothing to capture: the Moon is (almost) new. Turn off 'Skip the night side' "
                              "for earthshine.")
        else:
            lo, hi = (round(v * 100) for v in p.overlap_range)
            ov = f" · overlap {lo} %" if lo == hi else f" · overlap {lo}–{hi} %"
            night = " (sunlit part)" if s.skip_night and s.phase is not None else ""
            br = self._brightest(p, scale, orient)
            if br is None:
                bright = ("\nBrightest tile: needs the Moon maps (Moon tab)" if self.expose_brightest.isChecked()
                          else "")
            else:
                bright = f"\nBrightest tile: {br[0] + 1} (predicted {br[1]:.2f}× the median tile)"
            self.plan.setText(
                f"{e.tiles} tiles{night} of {full.w}×{full.h} px = {full.w * scale / 60:.1f}′×{full.h * scale / 60:.1f}′"
                f" in {p.rows} rows{ov if e.tiles > 1 else ''}\n"
                f"{e.frames:,} frames in {e.files} SER files · {fmt_bytes(e.bytes)} · "
                f"≈ {fmt_duration(e.seconds)} at ~{e.fps:.0f} fps" + bright)
            self.map.brightest = br[0] if br is not None else None
        self._error = False
        style(self.plan, "mosaicStats", "font-weight: bold;")
        self.map.set_plan(p, phase, orient)
        self.map.set_mosaic(None)
        self.map.set_live(None, None)

    def on_connected(self) -> None:
        self.update_plan()

    def _log(self, msg: str) -> None:
        def show() -> None:
            self.logbox.appendPlainText(msg)
            if msg.startswith("mosaic error"):
                self.win.log(msg)
                self._error = True
        self.win.bridge.post(show)

    # ------------------------------------------------------------------ run
    def start(self) -> None:
        from ..control.mosaic import MosaicRunner

        ctx = self.ctx
        if ctx.mount is None or ctx.engine is None or not ctx.engine.running:
            self.win.log("Moon mosaic: needs a connected mount and a running preview")
            return
        if ctx.mosaic and ctx.mosaic.active:
            return
        eng, cam = ctx.engine, ctx.camera
        if eng.recording or (ctx.sequencer is not None and ctx.sequencer.active):
            self.win.log("Moon mosaic: stop the recording first")
            return
        if self.win.capture.measuring():
            self.win.log("Moon mosaic: wait until the best exposure is measured (Capture tab)")
            return
        if not self.win.may_move_near_sun("The Moon mosaic"):
            return
        if ctx.lock:
            self.win.mount_panel.lock_b.setChecked(False)
        phase = self._phase()
        orient, _ = self._orientation_guess()
        # the full sensor, without software stabilising or ROI following (they would move the tiles)
        st = eng.stabilizer.s
        bd = 16 if self.win.capture.bits.currentIndex() == 1 else 8
        self._restore = (cam.roi, bd, st.crop_enabled, st.roi_keeper, st.output)
        st.crop_enabled, st.roi_keeper, st.output = False, False, None
        full = self._full_roi()
        if (cam.roi.x, cam.roi.y, cam.roi.w, cam.roi.h) != (full.x, full.y, full.w, full.h):
            try:
                eng.set_roi(full, bd)
                self.win.log(f"Moon mosaic: full sensor {full.w}x{full.h} bin{full.bin}")
            except Exception as e:  # noqa: BLE001
                self.win.log(f"Moon mosaic: could not switch to the full sensor: {e}")
                self._restore_camera()
                return
        ms = self._settings(phase, orient)
        from ..lunar import maps

        solve = self._solve if maps.get() is not None else None
        if solve is None:
            self.win.log("Moon mosaic: the Moon maps are not downloaded yet, so it cannot plate solve where it "
                         "starts: it assumes the field is centred on the Moon")
        run = MosaicRunner(eng, ctx.mount, cam.pixel_scale(ctx.settings.effective_focal_mm), ms, self._log,
                           sky=ctx.sky_angle, solve=solve, render_moon=self._render_moon())
        if not run.plan.tiles:
            self.win.log("Moon mosaic: nothing to capture (new Moon)")
            self._restore_camera()
            return
        run.on_update = lambda: setattr(self, "_dirty", True)
        run.on_exposure = lambda e, g: self.win.bridge.post(lambda: self.win.capture.show_exposure(e, g))
        ctx.mosaic = run
        self.logbox.clear()
        self._error = False
        self._t_start = time.monotonic()
        self.win.log(f"Moon mosaic started: {len(run.plan.tiles)} tiles")
        run.start()
        self._dirty = True

    def _solve(self, img, px_to_sky, quiet: bool = False):
        """Lunar plate solve (runs in the mosaic thread, or quietly in the live solver's)."""
        from ..lunar import maps
        from ..lunar.solver import solve
        from ..lunar.tracker import conformal

        m = maps.get()
        if m is None:
            if not quiet:
                self._log("Moon maps not downloaded yet: cannot plate solve")
            return None
        # (the measured orientation is a little skewed: the solver would keep that in its result)
        sol = solve(img, self.win.lunar_view(), m, conformal(px_to_sky))
        if not quiet:
            self._log(f"plate solve: {sol.message} (score {sol.score:.2f} vs {sol.runner_up:.2f}, "
                      f"{sol.seconds:.1f} s)" + (f", field centre at {fmt_selen(sol.centre_selen)}"
                                                  if sol.ok and sol.centre_selen else ""))
        return sol.frame if sol.ok else None

    def stop(self) -> None:
        """Stop, and the mount stays where it is, as with ■ on the Mount tab: also in the middle of a GoTo."""
        if self.ctx.mosaic is not None and self.ctx.mosaic.active:
            self.win.mount_panel.stop_everything()

    def _restore_camera(self) -> None:
        """Put the ROI and the stabiliser back as they were before the mosaic."""
        if self._restore is None:
            return
        roi, bd, crop, follow, output = self._restore
        self._restore = None
        eng = self.ctx.engine
        if eng is None:
            return
        st = eng.stabilizer.s
        st.crop_enabled, st.roi_keeper, st.output = crop, follow, output
        try:
            if (eng.camera.roi.x, eng.camera.roi.y, eng.camera.roi.w, eng.camera.roi.h) != (roi.x, roi.y, roi.w, roi.h):
                eng.set_roi(roi, bd)
                self.win.log(f"ROI back to {roi.w}x{roi.h} bin{roi.bin}")
        except Exception as e:  # noqa: BLE001
            self.win.log(f"Could not restore the ROI: {e}")

    def on_tick(self) -> None:
        from .moon_map import fmt_duration, mosaic_rect

        run = self.ctx.mosaic
        if run is None or run.state == "idle":
            # the frame rate (and the Moon) change slowly; a new plan is 0.25 s of work, so only while it shows
            if self.isVisible() and time.monotonic() - self._last_estimate > 5:
                self.update_plan()
            return
        if not run.active and self._restore is not None:
            self._restore_camera()
            self._dirty = True
            self._save_map_pending = True  # once the map shows the final state (below)
        if not self._dirty:
            return
        self._dirty = False
        tiles = run.plan.tiles
        cur = tiles.index(run.current_tile) if run.active and run.current_tile in tiles else None
        self.map.brightest = run.brightest
        self.map.set_plan(run.plan, run.s.phase, run.orientation, cur)
        with run._live_lock:
            fov, fov_t, ok, where = run.fov, run.fov_t, run.live_ok, run.fov_selen
            track = np.array([(x, y) for _, x, y in run.track]) if run.track else None
        live = run.live is not None and run.live.running
        fresh = live and ok and time.time() - fov_t < 5
        self.map.set_live(fov, track, fresh)
        c = run.canvas_all
        if (c.wt > 0).any():
            self.map.set_mosaic(c.to_uint8(), c.wt > 0.2, mosaic_rect(c))
        done = sum(1 for t in tiles if t.status in ("done", "chained", "unverified", "skipped"))
        txt = f"{run.state}: {done}/{len(tiles)} tiles"
        if run.active and done:
            per = (time.monotonic() - self._t_start) / done
            txt += f" · ≈ {fmt_duration(per * (len(tiles) - done))} left"
        elif not run.active:
            txt += f" · took {fmt_duration(time.monotonic() - self._t_start)}"
        if live and fov is not None:
            txt += f"\nlive plate solve: {fmt_selen(where) if where else 'off the disk'}"
            if not fresh:  # slewing (blurred) or a failed solve: the field shown is the last solved one
                txt += f" ({time.time() - fov_t:.0f} s ago)"
        elif live:
            txt += "\nlive plate solve: not solved yet"
        self.plan.setText(txt)
        red = run.state == "error" or self._error
        style(self.plan, "mosaicStats", "font-weight: bold;" + (" color: #ff5a4a;" if red else ""))
        if self._save_map_pending and not run.active:
            self._save_map_pending = False
            self._save_map(run)

    def _save_map(self, run) -> None:
        """The planner map as it looks at the end of the run (tiles, their status, the captured preview, the
        plate-solved path) as <prefix>-map.png next to the run's other files."""
        if run.files_prefix is None or self.map.plan is None:
            return
        path = run.files_prefix.with_name(run.files_prefix.name + "-map.png")
        hw, hh = self.map.extent()
        h = 900
        w = int(round(h * hw / hh))  # the shape of the map's content (the on-screen shape has empty sides)
        if self.map.to_image(w, h).save(str(path)):
            self._log(f"map saved: {path}")
        else:
            self._log(f"could not save the map: {path}")


# =========================================================================== collimation
# per mode: thresholds of the green / yellow zones and the scale of the target, in the measurement's units
COLLIMATION_MODES = [
    # donut: shadow offset as a fraction of the donut radius (shown in %)
    {"name": "Defocused star (donut)", "key": "donut", "good": 0.02, "warn": 0.05, "span": 0.10, "unit": "%",
     "label": "offset", "avg": 15},
    # in-focus star: flare vector (first ring centroid - core) in FWHM; thresholds tuned on the simulator
    {"name": "In-focus star", "key": "star", "good": 0.30, "warn": 0.45, "span": 0.80, "unit": "",
     "label": "asymmetry", "avg": 60},
    # planet limb: one-sided softness b/a
    {"name": "Planet limb (hint)", "key": "limb", "good": 0.10, "warn": 0.18, "span": 0.30, "unit": "",
     "label": "strength", "avg": 1},
]
HISTORY_S = 300.0  # the graph scrolls over the last 5 minutes (like the Focus graph)
MIN_TURN = 0.02  # recommended turns smaller than this (~7°) are not worth doing
LEARN_SAMPLES = 20  # donut measurements averaged per learning step
LEARN_SETTLE_S = 1.0  # ignore frames this long after "Next" (frames already in flight)


class CollimationPanel(Panel):
    title = "Collimation"
    tab_tip = "Collimation helper: defocused star, in-focus star or planet limb."
    pause_while_recording = True

    def __init__(self, win) -> None:
        super().__init__(win)
        from .collimation_view import CollimationTarget

        s = win.ctx.settings
        lay = QVBoxLayout(self)
        self.mode = QComboBox()
        self.mode.addItems([m["name"] for m in COLLIMATION_MODES])
        self.mode.setCurrentIndex(s.collimation_mode if 0 <= s.collimation_mode < self.mode.count() else 0)
        lay.addWidget(self.mode)
        self.big = QLabel("–")
        style(self.big, "collimationReadout", "font-size: 22px; font-weight: bold;")
        self.big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.big)
        self.action = QLabel("")
        style(self.action, "collimationAction", "font-size: 15px; font-weight: bold; color: #fd4;")
        self.action.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.action.setWordWrap(True)
        lay.addWidget(self.action)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.info)
        # fixed heights (2 and 3 lines) so the layout does not jump when the text changes length
        for w, lines in ((self.action, 2), (self.info, 3)):
            w.ensurePolished()  # apply the style sheet font before measuring
            w.setFixedHeight(lines * w.fontMetrics().lineSpacing() + 6)

        self.target = CollimationTarget()
        lay.addWidget(self.target, 3)
        self.plot = pg.PlotWidget()
        self.plot.setMinimumHeight(150)
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.setLabel("bottom", "time", "s")
        self.plot.getAxis("left").enableAutoSIPrefix(False)  # show 0.45, not 450 (x0.001)
        box_plot(self.plot)
        self.bands = []
        for col in ((60, 190, 90, 45), (210, 190, 60, 40), (200, 70, 60, 35)):
            band = pg.LinearRegionItem(values=(0, 1), orientation="horizontal", movable=False,
                                       brush=pg.mkBrush(*col), pen=pg.mkPen(None))
            band.setZValue(-10)
            self.plot.addItem(band)
            self.bands.append(band)
        self.zero_line = pg.InfiniteLine(pos=0, angle=0, movable=False,
                                         pen=pg.mkPen((90, 220, 120), width=2, style=Qt.PenStyle.DashLine),
                                         label="0 = collimated",
                                         labelOpts={"position": 0.97, "color": (90, 220, 120), "anchors": [(1, 1), (1, 1)]})
        self.plot.addItem(self.zero_line)
        self.raw_curve = self.plot.plot(pen=None, symbol="o", symbolSize=3, symbolBrush=(180, 180, 255, 110),
                                        symbolPen=None)
        self.smooth_curve = self.plot.plot(pen=pg.mkPen((255, 255, 255), width=2))
        lay.addWidget(self.plot, 2)

        row = QHBoxLayout()
        self.auto_exp_b = QPushButton("Auto exposure")
        b = QPushButton("Reset")
        row.addWidget(self.auto_exp_b)
        row.addWidget(b)
        lay.addLayout(row)

        # -- screws: positions, learning, recommendation ------------------------------------
        g = QGroupBox("Secondary screws")
        f = QFormLayout(g)
        self.learn_turn = _spin(0.03, 0.5, s.collimation_learn_turn, 0.025, 3, " turn")
        f.addRow("Learning turn", self.learn_turn)
        row = QHBoxLayout()
        self.learn_b = QPushButton("Learn screws…")
        self.next_b = QPushButton("Next ▶")
        self.next_b.setEnabled(False)
        self.forget_b = QPushButton("Forget")
        for w in (self.learn_b, self.next_b, self.forget_b):
            row.addWidget(w)
        f.addRow(row)
        self.learn_status = QLabel("")
        self.learn_status.setWordWrap(True)
        f.addRow(self.learn_status)
        lay.addWidget(g)

        self.help = QLabel("")
        self.help.setWordWrap(True)
        lay.addWidget(self.help)

        self.limb = LimbAnalyzer()
        self._t0 = time.monotonic()
        self._vecs: list[tuple[float, float, float]] = []  # (t, x, y) raw measurements, current mode
        self._series: list[tuple[float, float, float]] = []  # (t, raw magnitude, smoothed magnitude)
        self._tilts: list[tuple[float, float]] = []  # donut brightness slopes, for the cross-check
        self._exp_marks: list = []  # vertical lines in the graph where exposure/gain changed
        self.current: tuple[float, float] | None = None
        self.result = None
        self.learn: dict | None = None
        b.clicked.connect(self.reset)
        self.auto_exp_b.clicked.connect(self.win.capture._ae_start_once)
        self.mode.currentIndexChanged.connect(self._mode)
        self.learn_turn.valueChanged.connect(lambda v: setattr(self.ctx.settings, "collimation_learn_turn", v))
        self.learn_b.clicked.connect(self.toggle_learning)
        self.next_b.clicked.connect(self.learn_next)
        self.forget_b.clicked.connect(self.forget_learning)
        self._mode()
        self._update_learn_status()

        tip(self.mode, "Collimation method:\nDefocused star (donut): coarse adjustment, the most reliable; "
                       "needed for learning the screws.\nIn-focus star: fine tuning in good seeing.\n"
                       "Planet limb: a quick hint (direction only) from a planet in focus.")
        tip(self.big, "Main result, averaged over the last measurements. Green / yellow / red as on the target.")
        tip(self.action, "What to do next. With learned screws: which screws to turn, which way and how much "
                         "(⟳ clockwise, ⟲ counter-clockwise, seen from the front of the telescope).")
        tip(self.info, "Details: direction of the error in the image, and for the donut the brightness "
                       "cross-check (the ring is brighter on the side the shadow is offset toward).")
        tip(self.target, "Collimation target, oriented like the live image (right = right, down = down).\n"
                         "Big dot: the averaged error now. Small dots: single measurements of the last 10 s; "
                         "a wide scatter means the seeing is too poor to trust the reading.\n"
                         "Green zone = collimated, yellow = close, red = adjust.\nAfter learning the screws, "
                         "dashed arrows show where the dot moves for a clockwise learning turn of each screw "
                         "(this need not point at the screw); the screw(s) to turn are highlighted with the "
                         "turn written on the arrow.")
        tip(self.plot, "Error over time: dots are single measurements, the white line is the average.\n"
                       "After each screw turn the line should step down toward the green band and the 0 line.\n"
                       "Dotted vertical lines: exposure or gain changed there (the average restarts).\n"
                       "The graph scrolls and shows the last 5 minutes.")
        tip(b, "Clear the measurements and the graph, e.g. after a big change.")
        tip(self.auto_exp_b, "Set exposure and gain once (same as Auto once in the Capture tab), e.g. after "
                             "refocusing between the donut and the in-focus star. The exposure then stays fixed, "
                             "so the measurements stay comparable.")
        tip(self.learn_turn, "How far to turn each screw while learning (0.125 = 1/8 turn). Big enough to give "
                             "a clear change, small enough to keep the donut in view.")
        tip(self.learn_b, "Learn what each screw does (donut mode): the donut is measured, you turn screw #1 "
                          "clockwise by the learning turn and press Next, then #2 and #3.\nAfterwards the app "
                          "tells you which screws to turn, which way and how much.\nRepeat after rotating the "
                          "camera.")
        tip(self.next_b, "Press after turning the screw as asked; the donut is then measured again.")
        tip(self.forget_b, "Forget the learned screws (e.g. after rotating the camera).")
        tip(self.learn_status, "Progress of the screw learning, or which screws are learned.")
        tip(self.help, "How to use the selected method.")

    # -- mode / reset ------------------------------------------------------------------
    @property
    def cfg(self) -> dict:
        return COLLIMATION_MODES[self.mode.currentIndex()]

    def reset(self) -> None:
        """Clear everything: averages, graph and markers (Reset button, mode change)."""
        self._restart_average()
        self._series.clear()
        for m in self._exp_marks:
            self.plot.removeItem(m)
        self._exp_marks.clear()
        self.current = None
        self._t0 = time.monotonic()
        self._draw()

    def _restart_average(self) -> None:
        """Start the running averages again but keep the graph (e.g. after an exposure change)."""
        self.limb.reset()
        self._vecs.clear()
        self._tilts.clear()

    def _mode(self) -> None:
        if self.learn is not None and self.cfg["key"] != "donut":
            self.cancel_learning("learning needs the donut mode")
        self.reset()
        self.help.setText({
            "donut": "Point at a bright star high in the sky, centre it, defocus until the donut is ~60–120 px "
                     "across. The target shows where the secondary's shadow sits; the ring is thinnest (and "
                     "brightest) on that side. Learn the screws once, then follow the instructions; re-centre "
                     "the star after each turn and repeat with less defocus. Goal: offset < 2 % of the radius.",
            "star": "Fine tuning near focus (good seeing, high frame rate). The arrow is the average flare "
                    "direction of the first ring relative to the core; it should shrink to noise when "
                    "collimated. Zones are approximate (tuned on the simulator).",
            "limb": "Image Jupiter/Mars/Saturn in focus. The sharpest frames are collected and the softness of the "
                    "limb is measured all around. A consistent one-sided softness indicates coma "
                    "(miscollimation). Strength < 0.10: no significant asymmetry (the planet's own structure "
                    "contributes a little). Only the direction is reliable — confirm on a star.",
        }[self.cfg["key"]])
        c = self.cfg
        k = 100 if c["unit"] == "%" else 1
        self.plot.setLabel("left", c["label"], c["unit"])
        for band, (lo, hi) in zip(self.bands, ((0, c["good"]), (c["good"], c["warn"]), (c["warn"], 10 * c["span"]))):
            band.setRegion((lo * k, hi * k))

    # -- measurement -------------------------------------------------------------------
    def on_frame(self, f: Frame) -> None:
        if not f.exposure_sure:
            return
        # a change of exposure/gain (e.g. continuous Auto exposure) changes the brightness profile: restart
        # the running average (don't mix settings) but keep the graph, with a marker where it happened
        settings_now = (f.exposure_us, f.gain)
        if settings_now != getattr(self, "_exp_gain", settings_now):
            self._restart_average()
            if self._series:
                line = pg.InfiniteLine(pos=time.monotonic() - self._t0, angle=90, movable=False,
                                       pen=pg.mkPen((150, 150, 150, 160), style=Qt.PenStyle.DotLine))
                self.plot.addItem(line)
                self._exp_marks.append(line)
        self._exp_gain = settings_now
        lum, (sx, sy) = luma(f.data, 900)
        sc = (sx + sy) / 2  # for sizes (the two differ by well under 1 %)
        key = self.cfg["key"]
        to_sensor = lambda x, y: (f.roi.x + (x + 0.5) / sx - 0.5, f.roi.y + (y + 0.5) / sy - 0.5)  # noqa: E731
        self.result = None
        now = time.monotonic()
        vec = None
        extra = ""
        if key == "donut":
            r = analyze_donut(lum)
            if r is None:
                self.big.setText("no donut")
                return
            vec = r.offset_vec
            self._tilts = (self._tilts + [r.tilt])[-self.cfg["avg"]:]
            tilt = tuple(np.mean(self._tilts, axis=0))
            extra = (f"outer radius {r.outer_r / sc:.0f} px · brightness check: "
                     f"{tilt_agreement(self._mean(vec), tilt)}")
            self._learn_sample(vec, now)
        elif key == "star":
            r = analyze_star(lum)
            if r is None:
                self.big.setText("no star")
                return
            vec = r.vector
            extra = f"FWHM {r.fwhm / sc:.1f} px"
        else:
            self.limb.add(lum, sharpness(lum))
            h = self.limb.result()
            if h is None:
                self.big.setText(f"collecting… {self.limb.count}/10")
                return
            a = math.radians(h.angle_deg)
            vec = (h.strength * math.cos(a), h.strength * math.sin(a))
            extra = f"stability {h.confidence:.2f}, {h.frames} best of {self.limb.count} frames"
            self._vecs.clear()  # the limb result is already a running estimate

        self._vecs.append((now, vec[0], vec[1]))
        self._vecs = [v for v in self._vecs if now - v[0] < 600][-2000:]
        cur = self._mean(vec)
        self.current = cur
        if not self._series:
            self._t0 = now  # the graph starts at the first measurement, like Focus and ADC
        t = now - self._t0
        self._series.append((t, math.hypot(*vec), math.hypot(*cur)))
        self._series = [p for p in self._series if t - p[0] <= HISTORY_S]  # scrolling window, like Focus
        for m in [m for m in self._exp_marks if t - m.value() > HISTORY_S]:
            self.plot.removeItem(m)
            self._exp_marks.remove(m)
        self._readout(cur, extra)
        if key == "donut":
            self.result = ("donut", to_sensor(*r.outer), r.outer_r / sc, to_sensor(*r.inner), r.inner_r / sc,
                           (cur[0] * r.outer_r / sc * 5, cur[1] * r.outer_r / sc * 5))
        elif key == "star":
            self.result = ("star", to_sensor(*r.peak), r.fwhm / sc, cur[0], cur[1])
        else:
            self.result = ("limb", h)
        if self.plot_due():
            self._draw()

    def _mean(self, latest: tuple[float, float]) -> tuple[float, float]:
        n = self.cfg["avg"]
        pts = [(x, y) for _, x, y in self._vecs[-n:]] or [latest]
        m = np.mean(pts, axis=0)
        return float(m[0]), float(m[1])

    def _model(self):
        resp = self.ctx.settings.collimation_screw_response
        if len(resp) != 3:
            return None
        m = ScrewModel([tuple(r) for r in resp])
        return m if m.ok else None

    def _recommend(self, cur) -> list[tuple[int, float]]:
        model = self._model()
        if model is None or self.cfg["key"] != "donut" or math.hypot(*cur) < self.cfg["good"]:
            return []
        return [(i, t) for i, t in model.recommend(cur) if abs(t) >= MIN_TURN]

    def _readout(self, cur: tuple[float, float], extra: str) -> None:
        from .collimation_view import turn_text

        c = self.cfg
        m = math.hypot(*cur)
        ang = math.degrees(math.atan2(cur[1], cur[0])) % 360
        col = "#3c3" if m < c["good"] else "#cc3" if m < c["warn"] else "#c33"
        val = f"{m * 100:.1f} % of R" if c["unit"] == "%" else f"{m:.2f}"
        if c["key"] == "limb":
            word = ("no significant asymmetry" if m < c["good"] else
                    "slight asymmetry" if m < c["warn"] else "likely miscollimation")
            self.big.setText(f"<span style='color:{col}'>{word} ({val})</span>")
        else:
            self.big.setText(f"<span style='color:{col}'>{c['label']} {val}</span>")
        tip_ae = ("\nTip: turn off continuous Auto; use Auto exposure after refocusing"
                  if self.win.capture.ae_cont.isChecked() else "")
        self.info.setText(f"error toward {ang:.0f}° in the image (0° = right, 90° = down)\n{extra}{tip_ae}")
        if m < c["good"]:
            self.action.setText("✓ within tolerance\n" + ("try the in-focus star to fine-tune"
                                                           if c["key"] == "donut" else ""))
            return
        rec = self._recommend(cur)
        if rec:
            parts = [f"#{i + 1} {turn_text(t)}" for i, t in rec]
            big = max(abs(t) for _, t in rec) > 0.25
            self.action.setText("Turn " + "  ·  ".join(parts) + ("\nlarge: do half, then re-measure" if big else ""))
        elif c["key"] == "donut":
            self.action.setText("Learn the screws (below)\nto get turn instructions")
        else:
            self.action.setText("Adjust the secondary\nuse the donut mode for exact turns")

    # -- drawing -----------------------------------------------------------------------
    def _draw(self) -> None:
        from .collimation_view import ScrewMark, TargetState, turn_text

        c = self.cfg
        now = time.monotonic()
        trail = [(x, y, (now - t) / 10.0) for t, x, y in self._vecs if now - t < 10.0]
        model = self._model() if c["key"] == "donut" else None
        rec = dict(self._recommend(self.current)) if self.current is not None else {}
        marks = [ScrewMark(f"#{i + 1}", highlight=i in rec, note=turn_text(rec[i]) if i in rec else "",
                           response=tuple(r))
                 for i, r in enumerate(model.responses)] if model else []
        self.target.set_state(TargetState(c["good"], c["warn"], c["span"], c["unit"],
                                          self.current, trail, marks, self.learn_turn.value()))
        k = 100 if c["unit"] == "%" else 1
        if self._series:
            ts = [s[0] for s in self._series]
            self.raw_curve.setData(ts, [s[1] * k for s in self._series])
            self.smooth_curve.setData(ts, [s[2] * k for s in self._series])
            top = max(c["warn"] * 1.3, max(s[1] for s in self._series) * 1.1) * k
            t_end = ts[-1]
        else:
            self.raw_curve.setData([], [])
            self.smooth_curve.setData([], [])
            top = c["warn"] * 1.3 * k
            t_end = 0.0
        self.plot.setYRange(-0.04 * top, top, padding=0)
        self.plot.setXRange(max(0.0, t_end - HISTORY_S), max(t_end, 30.0), padding=0.01)

    # -- learning the screws -----------------------------------------------------------
    def toggle_learning(self) -> None:
        if self.learn is not None:
            self.cancel_learning("cancelled")
            return
        if self.cfg["key"] != "donut":
            self.mode.setCurrentIndex(0)
        self.learn = {"step": 0, "phase": "before", "buf": [], "before": None, "responses": [], "since": 0.0,
                      "turn": self.learn_turn.value()}
        self.learn_b.setText("Cancel learning")
        self.learn_turn.setEnabled(False)
        self._update_learn_status()

    def cancel_learning(self, why: str = "") -> None:
        self.learn = None
        self.learn_b.setText("Learn screws…")
        self.next_b.setEnabled(False)
        self.learn_turn.setEnabled(True)
        self._update_learn_status(f"Learning {why}." if why else "")

    def learn_next(self) -> None:
        L = self.learn
        if L is None or L["phase"] != "wait_turn":
            return
        L["phase"], L["buf"], L["since"] = "after", [], time.monotonic() + LEARN_SETTLE_S
        self.next_b.setEnabled(False)
        self._update_learn_status()

    def forget_learning(self) -> None:
        self.ctx.settings.collimation_screw_response = []
        self.win.save_settings()
        self._update_learn_status("Learned screws forgotten.")
        self._draw()

    def _learn_sample(self, vec: tuple[float, float], now: float) -> None:
        L = self.learn
        if L is None or L["phase"] not in ("before", "after") or now < L["since"]:
            return
        L["buf"].append(vec)
        if len(L["buf"]) < LEARN_SAMPLES:
            self._update_learn_status()
            return
        med = tuple(float(v) for v in np.median(np.array(L["buf"]), axis=0))
        if L["phase"] == "before":
            L["before"] = med
        else:
            d = ((med[0] - L["before"][0]) / L["turn"], (med[1] - L["before"][1]) / L["turn"])
            L["responses"].append(d)
            L["before"] = med  # the next screw starts from here
            L["step"] += 1
            if L["step"] == 3:
                self._finish_learning(L["responses"])
                return
        L["phase"], L["buf"] = "wait_turn", []
        self.next_b.setEnabled(True)
        self._update_learn_status()

    def _finish_learning(self, responses: list) -> None:
        model = ScrewModel(responses)
        self.cancel_learning()
        if not model.ok:
            self._update_learn_status("The three screws moved the shadow in too similar directions (or too "
                                      "little). Repeat with a larger learning turn.")
            return
        self.ctx.settings.collimation_screw_response = [list(r) for r in responses]
        self.win.save_settings()  # keep the learned screws even if the program is not closed normally
        self.win.log("Collimation screws learned: " + ", ".join(
            f"#{i + 1} {math.hypot(*r) * 100:.1f} %/turn toward {math.degrees(math.atan2(r[1], r[0])) % 360:.0f}°"
            for i, r in enumerate(responses)))
        self._update_learn_status()
        self._draw()

    def _update_learn_status(self, msg: str | None = None) -> None:
        L = self.learn
        if msg is not None and L is None:
            self.learn_status.setText(msg)
            return
        if L is None:
            n = len(self.ctx.settings.collimation_screw_response)
            self.learn_status.setText("Screws learned: the target shows what each one does." if n == 3 and
                                      self._model() else "Not learned yet: learn the screws to get turn instructions.")
            return
        i, turn = L["step"] + 1, L["turn"]
        if L["phase"] == "before":
            txt = f"Measuring the donut… {len(L['buf'])}/{LEARN_SAMPLES}"
        elif L["phase"] == "wait_turn":
            txt = (f"Step {i}/3: turn screw #{i} CLOCKWISE (seen from the front) by {turn:g} turn "
                   f"({turn * 360:.0f}°), keep the donut in view, then press Next.")
        else:
            txt = f"Step {i}/3: measuring after the turn… {len(L['buf'])}/{LEARN_SAMPLES}"
        self.learn_status.setText(txt)

    # -- live view overlay -------------------------------------------------------------
    def overlay(self, ov) -> None:
        r = self.result
        if r is None:
            return
        if r[0] == "donut":
            _, oc, orad, ic, irad, v = r
            green, red, yellow = QColor(80, 255, 120), QColor(255, 120, 80), QColor(255, 220, 0)
            ov.circles.append((*oc, orad, green))
            ov.circles.append((*ic, irad, red))
            ov.arrows.append((*oc, v[0], v[1], yellow, "×5"))
            ov.add_legend("circle", green, "Donut outer edge")
            ov.add_legend("circle", red, "Secondary-mirror shadow")
            ov.add_legend("arrow", yellow, "Shadow offset ×5 (zero when collimated)")
        elif r[0] == "star":
            _, pk, fwhm, vx, vy = r
            green, yellow = QColor(80, 255, 120), QColor(255, 220, 0)
            ov.circles.append((*pk, 3 * fwhm, green))
            ov.arrows.append((*pk, vx * fwhm * 10, vy * fwhm * 10, yellow, ""))
            ov.add_legend("circle", green, "Star (radius 3×FWHM)")
            ov.add_legend("arrow", yellow, "Star asymmetry / flare direction")


# =========================================================================== setup
class SetupPanel(Panel):
    title = "Setup"
    tab_tip = ("Your telescope and camera: focal length, Barlow, aperture and pixel size. Together they give the "
               "image scale (arcseconds per pixel) used by the Moon labels and plate solving, the Moon mosaic, the "
               "ADC readout and the planet rotation limit. Also: how the camera is turned (for the Object view, "
               "until lock-on is calibrated) and the longitude of Jupiter's Great Red Spot (updated from the "
               "internet once a day).")

    def __init__(self, win) -> None:
        super().__init__(win)
        s = win.ctx.settings
        lay = QVBoxLayout(self)

        g = QGroupBox("Telescope")
        self.tel_name = QLineEdit(s.telescope)
        self.tel_name.setPlaceholderText("e.g. C11, Newton 300/1500")
        self.aperture = _spin(10.0, 3000.0, s.aperture_mm, 1.0, 0, " mm")
        self.focal = _spin(50.0, 30000.0, s.focal_mm, 10.0, 0, " mm")
        self.barlow = _spin(0.2, 8.0, s.barlow or 1.0, 0.1, 3, " ×")
        self.optics_label = QLabel("")
        self.optics_label.setWordWrap(True)
        _pair_grid(g, [[("Name", self.tel_name, 2)],
                       [("Aperture", self.aperture), ("Focal length", self.focal)],
                       [("Barlow / reducer", self.barlow), (None, self.optics_label)]])
        tip(self.tel_name, "Name of the telescope, written into the recordings (SER header and the log file).")
        tip(self.aperture, "Diameter of the telescope's main mirror or lens. Gives the focal ratio; the simulator "
                           "uses it for the size of the diffraction pattern.")
        tip(self.focal, "The telescope's own (native) focal length, without Barlow or reducer: e.g. 2000 mm for a "
                        "200 mm f/10 telescope.")
        tip(self.barlow, "Barlow lens (above 1, e.g. 2 or 2.5) or focal reducer (below 1, e.g. 0.63) between "
                         "telescope and camera; 1 = none. The real factor depends on the distance to the sensor: "
                         "measure it below (Image scale → Measure), above all if a plate solve on the Moon tab "
                         "keeps failing.")
        self.tel_name.editingFinished.connect(self._name_changed)
        for w in (self.aperture, self.focal, self.barlow):
            w.valueChanged.connect(self._optics_changed)
        lay.addWidget(g)

        g = QGroupBox("Camera")
        self.cam_label = QLabel("")
        self.cam_label.setWordWrap(True)
        self.px_override = QCheckBox("Own pixel size")
        self.px_size = _spin(0.5, 30.0, s.pixel_um_override or 2.9, 0.01, 2, " µm")
        self.px_override.setChecked(s.pixel_um_override > 0)
        self.sensor = QComboBox()
        self.sensor.addItem("As the driver reports", "")
        self.sensor.addItem("Mono", "mono")
        for pat in BAYER_PATTERNS:
            self.sensor.addItem(f"Colour, {pat}", pat)
        _pair_grid(g, [[(None, self.cam_label, 2)], [(None, self.px_override), ("Pixel size", self.px_size)],
                       [("Sensor", self.sensor, 2)]])
        tip(self.sensor, "Mono or colour, and the colour camera's Bayer pattern (the colours of the sensor's "
                         "top left 2×2 pixels). Only needed if the driver reports it wrongly: a colour camera "
                         "whose preview is grey with a fine grid pattern is taken for mono (some INDI drivers), "
                         "and a wrong pattern swaps red and blue or gives a green or magenta tint (some ASCOM "
                         "drivers). Kept for this camera.")
        self.sensor.currentIndexChanged.connect(self._sensor_changed)
        tip(self.cam_label, "The connected camera, as its driver reports it.")
        tip(self.px_override, "Use this pixel size instead of the one the camera's driver reports. Only needed "
                              "if the driver reports a wrong one; not used with the simulated cameras.")
        tip(self.px_size, "Pixel size of the sensor (micrometres) to use instead of the driver's.")
        self.px_override.toggled.connect(self._pixel_changed)
        self.px_size.valueChanged.connect(self._pixel_changed)
        lay.addWidget(g)

        g = QGroupBox("Simulated camera 'Custom'")
        self.sim_w = _spin(320, 12000, s.sim_sensor_w, 8, suffix=" px")
        self.sim_h = _spin(240, 12000, s.sim_sensor_h, 2, suffix=" px")
        self.sim_px = _spin(0.5, 30.0, s.sim_pixel_um, 0.01, 2, " µm")
        self.sim_mono = QCheckBox("Mono")
        self.sim_mono.setChecked(s.sim_sensor_mono)
        note = QLabel("Choose 'Simulator Custom' as the camera; changes apply when it connects.")
        note.setWordWrap(True)
        _pair_grid(g, [[("Width", self.sim_w), ("Height", self.sim_h)],
                       [("Pixel size", self.sim_px), (None, self.sim_mono)],
                       [(None, note, 2)]])
        tip(self.sim_w, "Sensor width of the simulated 'Custom' camera, in pixels (a multiple of 8).")
        tip(self.sim_h, "Sensor height of the simulated 'Custom' camera, in pixels.")
        tip(self.sim_px, "Pixel size of the simulated 'Custom' camera. Try your own camera's sensor here.")
        tip(self.sim_mono, "A mono sensor (no colour filter) instead of a colour one. Pick the filter in front "
                           "of it on the Simulator tab.")
        for w in (self.sim_w, self.sim_h, self.sim_px):
            w.valueChanged.connect(self._sim_changed)
        self.sim_mono.toggled.connect(self._sim_changed)
        lay.addWidget(g)

        g = QGroupBox("Image scale")
        self.scale_label = QLabel("")
        self.scale_label.setWordWrap(True)
        self.scale_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.measure_b = QPushButton("Measure")
        self.use_b = QPushButton("Use")
        self.use_b.setVisible(False)
        self.measure_label = QLabel("")
        self.measure_label.setWordWrap(True)
        self.measure_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v = QVBoxLayout(g)
        v.addWidget(self.scale_label)
        row = QHBoxLayout()
        row.addWidget(self.measure_b)
        row.addWidget(self.use_b)
        row.addStretch(1)
        v.addLayout(row)
        v.addWidget(self.measure_label)
        tip(self.scale_label, "What the telescope and camera give together. Planetary imagers often aim for a "
                              "focal ratio of about 3.5 to 5 times the pixel size in µm (sharper seeing allows "
                              "more).")
        tip(self.measure_b, "Measure the real image scale on the live image, for the object picked on the Capture "
                            "tab: from the size of its disk compared with its size tonight (Jupiter, Mars, Venus, "
                            "Mercury, the Sun, the whole Moon: the disk must be wholly in the frame and not "
                            "over-exposed), or for a part of the Moon by plate solving it at many scales (up to "
                            "half a minute; longer without the Mount tab's calibration). Gives the real Barlow "
                            "factor, to use if you like.")
        tip(self.use_b, "Set the Barlow factor to the measured one. The focal length stays as typed: with no "
                        "Barlow the factor then says how far the real focal length is from it (an SCT's changes "
                        "with where it is focused).")
        tip(self.measure_label, "The last measurement: how and on what, the real focal length and image scale, "
                                "and the Barlow factor they give.")
        self.measure_b.clicked.connect(self._measure_clicked)
        self.use_b.clicked.connect(self._use_measured)
        self._measuring: threading.Thread | None = None
        self._measure_stop = threading.Event()
        self._measure_state: dict = {}  # written by the measuring thread: "progress", "result", "error"
        self._measured = None  # (real effective focal length mm, ScaleResult) of the last measurement
        lay.addWidget(g)

        g = QGroupBox("Camera orientation (Object view)")
        self.view_angle = _spin(0.0, 359.0, s.view_north_angle % 360.0, 1.0, 0, " °")
        self.view_angle.setWrapping(True)
        self.view_mirror = QCheckBox("Mirrored image (diagonal or flip mirror)")
        self.view_mirror.setChecked(s.view_mirrored)
        self.view_note = QLabel("")
        self.view_note.setWordWrap(True)
        _pair_grid(g, [[("North at", self.view_angle), (None, self.view_mirror)], [(None, self.view_note, 2)]])
        tip(self.view_angle, "Where north is on the camera's image, in degrees clockwise from the top. Only used "
                             "while lock-on is not calibrated (Mount tab): the calibration measures it, and turns "
                             "the Object view with the sky. You can also drag the Object view's picture to turn "
                             "it.")
        tip(self.view_mirror, "The image is mirrored against the sky: a star diagonal or a flip mirror in front of "
                              "the camera does this. A camera straight behind a refractor, SCT or Newtonian sees "
                              "the sky turned but not mirrored. Only used while lock-on is not calibrated.")
        tip(self.view_note, "Where the Object view's orientation comes from now.")
        self.view_angle.valueChanged.connect(self._view_changed)
        self.view_mirror.toggled.connect(self._view_changed)
        lay.addWidget(g)

        g = QGroupBox("Jupiter's Great Red Spot")
        self.grs_l2 = _spin(0.0, 359.9, s.grs_l2, 1.0, 1, " °")
        self.grs_l2.setWrapping(True)
        self.grs_date = QLineEdit(s.grs_date)
        self.grs_date.setPlaceholderText("YYYY-MM-DD")
        self.grs_drift = _spin(-10.0, 10.0, s.grs_drift, 0.05, 2, " °/month")
        self.grs_note = QLabel("")
        self.grs_note.setWordWrap(True)
        self.grs_auto = QCheckBox("Update from the internet")
        self.grs_auto.setChecked(s.grs_auto)
        self.grs_now_b = QPushButton("Update now")
        _pair_grid(g, [[("Longitude (II)", self.grs_l2), ("On", self.grs_date)],
                       [("Drift", self.grs_drift), (None, self.grs_auto)],
                       [(None, self.grs_note), (None, self.grs_now_b)]])
        tip(self.grs_l2, "The Great Red Spot's longitude in System II on the date beside it. It drifts slowly and "
                         "unevenly, so it is taken from the internet once a day (see the box). To use your own "
                         "value, from JUPOS, the BAA or ALPO, type it here: that turns the updates off. Used for "
                         "the Object view and the time the spot crosses the central meridian.")
        tip(self.grs_date, "The date the longitude holds for (year-month-day).")
        tip(self.grs_drift, "How far the spot drifts in System II longitude per month (positive: toward higher "
                            "longitudes). Recently about +1.5 to +2 °/month.")
        tip(self.grs_auto, "Once a day, ask IMCCE's JGRS service (Paris Observatory, from the JUPOS "
                           "measurements) for the longitude today and the drift over the last 60 days; if it does "
                           "not answer, read the values on Sky & Telescope's transit page. Offline, the last values "
                           "are kept. Only the dates are sent. Typing a value turns this off.")
        tip(self.grs_now_b, "Ask now (and turn the updates on).")
        tip(self.grs_note, "Where the values come from, and the longitude they give for today.")
        self.grs_l2.valueChanged.connect(self._grs_changed)
        self.grs_drift.valueChanged.connect(self._grs_changed)
        self.grs_date.editingFinished.connect(self._grs_changed)
        self.grs_auto.toggled.connect(self._grs_auto_changed)
        self.grs_now_b.clicked.connect(self._grs_update_now)
        lay.addWidget(g)

        g = QGroupBox("Computer clock")
        self.clock_check = QCheckBox("Check against internet time")
        self.clock_check.setChecked(s.clock_check)
        self.clock_correct = QCheckBox("Correct the recording times")
        self.clock_correct.setChecked(s.clock_correct)
        self.clock_now_b = QPushButton("Check now")
        self.clock_state = QLabel("")
        self.clock_state.setWordWrap(True)
        _pair_grid(g, [[(None, self.clock_check), (None, self.clock_correct)],
                       [(None, self.clock_state), (None, self.clock_now_b)]])
        tip(self.clock_check, "When the program starts and every 2 hours, ask an internet time server (pool.ntp.org) "
                              "how far the computer's clock is off, and warn in the status bar from 0.5 s. WinJUPOS "
                              "combines and derotates captures by their times, and Jupiter's surface moves 0.1″ in "
                              "about 25 seconds. Only the computer's current time is sent. The error is also written "
                              "into every recording's .txt file.")
        tip(self.clock_correct, "Add the measured error to the times in every recording (the file name, the SER "
                                "timestamps and the .txt file), so they are right even when the computer's clock "
                                "is not (setting the clock itself needs administrator rights). The .txt file says "
                                "by how much the times were corrected.")
        tip(self.clock_now_b, "Ask an internet time server now.")
        tip(self.clock_state, "The computer clock's error at the last check.")
        self.clock_check.toggled.connect(self._clock_check_changed)
        self.clock_correct.toggled.connect(self._clock_correct_changed)
        self.clock_now_b.clicked.connect(lambda: self.win.check_clock(manual=True))
        lay.addWidget(g)

        g = QGroupBox("Jet stream forecast")
        self.jet_forecast = QCheckBox("Get the forecast (Open-Meteo)")
        self.jet_forecast.setChecked(s.jet_forecast)
        self.jet_now_b = QPushButton("Get now")
        self.jet_state = QLabel("")
        self.jet_state.setWordWrap(True)
        self.jet_site = QLabel("")
        self.jet_site.setWordWrap(True)
        _pair_grid(g, [[(None, self.jet_forecast), (None, self.jet_now_b)],
                       [(None, self.jet_state, 2)],
                       [(None, self.jet_site, 2)]])
        tip(self.jet_forecast, "Fast wind high up (9–12 km, where airliners fly) makes the image boil: on many "
                               "nights it decides the seeing. With this on, the program asks Open-Meteo "
                               "(open-meteo.com, free) every 3 hours for the wind there, and the Object view shows "
                               "it now and its calmest hour tonight. Under about 20 m/s it rarely spoils the "
                               "seeing; over about 35 m/s it usually does.\n"
                               "The request carries your site's latitude and longitude, rounded to 0.1° (about "
                               "10 km), and nothing else. Off until you turn it on.\n"
                               "Weather data by Open-Meteo.com, CC BY 4.0.")
        tip(self.jet_now_b, "Ask Open-Meteo now.")
        tip(self.jet_state, "The last forecast: when it was fetched and the wind now.")
        tip(self.jet_site, "The position the forecast is for: the mount's own site when the connected mount "
                           "reports one, otherwise the latitude and longitude on the Mount tab.")
        self.jet_forecast.toggled.connect(self._jet_forecast_changed)
        self.jet_now_b.clicked.connect(lambda: self.win.fetch_jet(manual=True))
        self.show_jet_state()
        self.show_jet_site()
        lay.addWidget(g)

        from ..update import version_text

        g = QGroupBox("Program")
        self.version_label = QLabel(f"Planetary Imager {version_text()}")
        self.check_updates = QCheckBox("Look for new versions")
        self.check_updates.setChecked(s.check_updates)
        self.check_now_b = QPushButton("Check now")
        self.update_state = QLabel("")
        self.update_state.setWordWrap(True)
        self.report_b = QPushButton("Report a problem")
        self.log_folder_b = QPushButton("Open log folder")
        _pair_grid(g, [[("Version", self.version_label), (None, self.check_updates)],
                       [(None, self.update_state), (None, self.check_now_b)],
                       [(None, self.report_b), (None, self.log_folder_b)]])
        tip(self.report_b, "Something wrong, missing or confusing? Opens a text to edit and post, with what the "
                           "program knows. Nothing is sent by itself.")
        tip(self.log_folder_b, "Open the folder with the log file (app.log) and the settings (settings.json).")
        self.report_b.clicked.connect(self.win.report_problem)
        self.log_folder_b.clicked.connect(_open_log_folder)
        tip(self.version_label, "The version of this program (also in the window title and in every "
                                "recording's .txt file).")
        tip(self.check_updates, "Once a day, ask GitHub whether a newer version has been released, and say so in "
                                "a bar above the live view (never during a recording). Only the release list is "
                                "read; nothing about you or your computer is sent.")
        tip(self.check_now_b, "Ask GitHub now whether a newer version has been released.")
        tip(self.update_state, "What GitHub said the last time.")
        self.check_updates.toggled.connect(self._check_updates_changed)
        self.check_now_b.clicked.connect(lambda: self.win.check_for_update(manual=True))
        lay.addWidget(g)
        lay.addStretch(1)
        self.show_update_state()
        self.show_grs_state()
        self.show_clock_state()
        self.on_connected()

    # ------------------------------------------------------------------ new versions
    def _check_updates_changed(self, on: bool) -> None:
        self.ctx.settings.check_updates = on
        if on:
            self.win.check_for_update()
        self.win._show_update_bar()

    def show_update_state(self, text: str | None = None) -> None:
        """The last answer from GitHub (or `text`, e.g. while asking)."""
        if text is None:
            from datetime import datetime

            from .. import update

            s = self.ctx.settings
            if not s.update_checked_at:
                text = "not checked yet"
            else:
                when = datetime.fromtimestamp(s.update_checked_at).strftime("%Y-%m-%d %H:%M")
                if not s.update_latest:
                    text = f"no release published yet (checked {when})"
                elif update.is_newer(s.update_latest):
                    text = f"{update.version_text(s.update_latest)} is available (checked {when})"
                else:
                    text = f"this is the newest version (checked {when})"
        self.update_state.setText(text)

    # ------------------------------------------------------------------ the computer's clock
    def _clock_check_changed(self, on: bool) -> None:
        self.ctx.settings.clock_check = on
        if on:
            self.win.check_clock()
        self.win.show_clock_warning()

    def _jet_forecast_changed(self, on: bool) -> None:
        self.ctx.settings.jet_forecast = on
        self.jet_now_b.setEnabled(on)
        if on:
            self.win.fetch_jet(manual=True)
        else:
            self.ctx.jet = None
            self.show_jet_state()
        self.show_jet_site()

    def show_jet_site(self, site=None, source: str | None = None) -> None:
        """The position the forecast is for, and a warning while it is still the program's default."""
        if not self.ctx.settings.jet_forecast:
            self.jet_site.setText("")
            return
        if site is None:
            site, source = self.win.site_and_source()
        lat, lon = site.latitude, site.longitude
        where = (f"{abs(lat):.1f}° {'N' if lat >= 0 else 'S'}, {abs(lon):.1f}° {'E' if lon >= 0 else 'W'}")
        text = f"For {where} ({'from the mount' if source == 'mount' else 'Mount tab'})."
        if self.win.site_is_default(source):
            text += (" <b>⚠ This is the program's default position, not yours: enter your site's latitude "
                     "and longitude on the Mount tab.</b>")
        self.jet_site.setText(text)

    def show_jet_state(self, text: str | None = None) -> None:
        """The last forecast (or `text`, e.g. while asking)."""
        from .. import weather

        self.jet_now_b.setEnabled(self.ctx.settings.jet_forecast)
        if text is None:
            fc = self.ctx.jet
            if not self.ctx.settings.jet_forecast:
                text = "off: nothing is sent"
            elif fc is None:
                text = "no forecast yet"
            else:
                from datetime import timezone

                from ..bodies.info import local_hm

                now = datetime.now(timezone.utc)
                when = datetime.fromtimestamp(fc.fetched_at).strftime("%H:%M")
                text = f"{weather.summary(fc, now, local_hm)} (fetched {when}). {weather.CREDIT}"
        self.jet_state.setText(text)

    def _clock_correct_changed(self, on: bool) -> None:
        self.ctx.settings.clock_correct = on
        self.win.show_clock_warning()
        self.show_clock_state()

    def show_clock_state(self, text: str | None = None) -> None:
        """The last check (or `text`, e.g. while asking)."""
        if text is None:
            c = self.ctx.clock
            if c is None:
                text = "not checked yet"
            else:
                when = datetime.fromtimestamp(c.checked_at).strftime("%H:%M")
                text = f"{c.text()} ({c.server}, {when})"
                if self.ctx.settings.clock_correct and abs(c.error_s) >= 0.001:
                    text += f"; recording times corrected by {-c.error_s:+.3f} s"
        self.clock_state.setText(text)

    # ------------------------------------------------------------------ the Object view
    def _view_changed(self, *_) -> None:
        s = self.ctx.settings
        s.view_north_angle, s.view_mirrored = self.view_angle.value(), self.view_mirror.isChecked()
        self.win.object_view_changed()

    def show_view_orientation(self) -> None:
        """The hand-set orientation changed elsewhere (dragged or mirrored in the Object view)."""
        s = self.ctx.settings
        for w, v in ((self.view_angle, round(s.view_north_angle) % 360), (self.view_mirror, s.view_mirrored)):
            w.blockSignals(True)
            w.setValue(v) if w is self.view_angle else w.setChecked(v)
            w.blockSignals(False)

    def _grs_changed(self, *_) -> None:
        from datetime import date

        s = self.ctx.settings
        text = self.grs_date.text().strip()
        try:
            date.fromisoformat(text)
        except ValueError:
            self.grs_date.setText(s.grs_date)
            text = s.grs_date
        new = (round(self.grs_l2.value(), 1), text, round(self.grs_drift.value(), 2))
        if new == (round(s.grs_l2, 1), s.grs_date, round(s.grs_drift, 2)):
            return  # (e.g. the date field left without a change)
        s.grs_l2, s.grs_date, s.grs_drift = self.grs_l2.value(), text, self.grs_drift.value()
        s.grs_source = ""  # typed in: the user's own values
        if s.grs_auto:
            s.grs_auto = False
            self.grs_auto.blockSignals(True)
            self.grs_auto.setChecked(False)
            self.grs_auto.blockSignals(False)
        if self.ctx.sky is not None:
            self.ctx.sky.grs = (s.grs_l2, s.grs_date, s.grs_drift)
        self.show_grs_state()
        self.win.object_view_changed()

    def _grs_auto_changed(self, on: bool) -> None:
        self.ctx.settings.grs_auto = on
        if on:
            self.win.update_grs(manual=True)
        else:
            self.show_grs_state()

    def _grs_update_now(self) -> None:
        if not self.grs_auto.isChecked():
            self.grs_auto.setChecked(True)  # (asks)
        else:
            self.win.update_grs(manual=True)

    def show_grs_values(self) -> None:
        """The values changed from the internet: show them (without counting it as typing)."""
        s = self.ctx.settings
        for w, v in ((self.grs_l2, s.grs_l2), (self.grs_drift, s.grs_drift)):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self.grs_date.setText(s.grs_date)
        self.show_grs_state()

    def show_grs_state(self, state: str | None = None) -> None:
        """Where the values come from (or `state`, e.g. while asking) and the longitude today."""
        from datetime import datetime, timezone

        s = self.ctx.settings
        if state is None:
            if s.grs_source:
                when = datetime.fromtimestamp(s.grs_checked_at).strftime("%Y-%m-%d") if s.grs_checked_at else ""
                state = f"from {s.grs_source}" + (f", {when}" if when else "")
            else:
                from ..bodies.info import GRS_DEFAULT

                state = "built-in values" if (s.grs_l2, s.grs_date, s.grs_drift) == GRS_DEFAULT else "your values"
        lon = self.win.grs_longitude(datetime.now(timezone.utc))
        self.grs_note.setText(f"{state}: today about {lon:.0f}°")

    # ------------------------------------------------------------------ measuring the image scale
    def _measure_clicked(self) -> None:
        if self._measuring is not None:
            self._measure_stop.set()  # (the button says Stop while it measures)
            return
        from ..imaging import scale as image_scale

        ctx, win = self.ctx, self.win
        eng, cam = ctx.engine, ctx.camera
        key = win.capture.body_key()
        why = ("Start the preview first." if eng is None or not eng.running or cam is None
               else "Pick the object at the top left first (Jupiter, Mars, Venus, the Sun, the Moon …)."
               if not key
               else "Not while the Moon mosaic runs." if ctx.mosaic is not None and ctx.mosaic.active else "")
        if why:
            self.measure_label.setText(why)
            return
        bv = win.body_view()
        moon, orientation = None, None
        if key == "moon":
            from ..lunar import maps

            win.ensure_lunar_maps()
            moon = (win.lunar_view(), maps.get() if maps.available() else None)
            orientation = win.moon.solved_orientation()
        scale = ctx.image_scale()

        def grab():
            f, raw = eng.latest_pair()
            return raw if raw is not None else f

        state = self._measure_state = {"progress": "starting", "focal": ctx.settings.effective_focal_mm}
        stop = self._measure_stop
        stop.clear()

        def run() -> None:
            try:
                state["result"] = image_scale.measure(grab, bv, scale, moon, orientation,
                                                      progress=lambda t: state.__setitem__("progress", t),
                                                      stop=stop.is_set)
            except image_scale.ScaleError as e:
                state["error"] = str(e)
            except Exception:  # noqa: BLE001
                log.exception("measuring the image scale")
                state["error"] = "failed (see the log file)"

        self._measuring = threading.Thread(target=run, name="image-scale", daemon=True)
        self._measuring.start()
        self.measure_b.setText("Stop")
        self.use_b.setVisible(False)
        self.measure_label.setText(f"Measuring on {bv.body.name} …")
        win.log(f"Measuring the image scale on {bv.body.name}")

    def _measure_tick(self) -> None:
        """Show how far the measurement is, and its result once it is done."""
        t, st = self._measuring, self._measure_state
        if t is None:
            return
        if t.is_alive():
            self.measure_label.setText(f"Measuring: {st.get('progress', '')} …")
            return
        self._measuring = None
        self.measure_b.setText("Measure")
        if "error" in st:
            msg = "stopped" if st["error"] == "stopped" else f"could not measure: {st['error']}"
            self.measure_label.setText(msg[0].upper() + msg[1:] + ".")
            self.win.log(f"Image scale: {msg}")
            return
        r = st["result"]
        self._measured = (st["focal"] * r.factor, r)
        self._show_measured(log=True)

    def _show_measured(self, log: bool = False) -> None:
        """The last measurement against the Setup tab's values now (they may have changed since)."""
        if self._measured is None:
            return
        focal, r = self._measured
        s, cam = self.ctx.settings, self.ctx.camera
        eff = s.effective_focal_mm
        barlow = focal / s.focal_mm
        off = focal / eff - 1
        lines = [f"Measured {r.how}: real focal length {focal:.0f} mm ± {r.uncertainty:.1%}, "
                 f"{off:+.1%} from the {eff:.0f} mm set."]
        if cam is not None:
            lines[0] += f" Image scale {206.265 * cam.info.pixel_um / focal:.3f}\"/px at bin 1."
        good = 0.2 <= barlow <= 8.0
        if abs(off) <= r.uncertainty:
            lines.append(f"That agrees with the Barlow factor set ({s.barlow:.3f}×).")
        elif good:
            lines.append(f"Barlow factor {barlow:.3f}× instead of {s.barlow:.3f}×.")
        else:
            lines.append(f"That is a Barlow factor of {barlow:.2f}×, outside 0.2–8×: check the focal length.")
        self.measure_label.setText(" ".join(lines))
        self.use_b.setText(f"Use {barlow:.3f}×")
        self.use_b.setVisible(good and abs(round(barlow, 3) - s.barlow) >= 0.0005)
        if log:
            self.win.log(f"Image scale measured {r.how}: real focal length {focal:.0f} mm "
                         f"(± {r.uncertainty:.1%}), {off:+.1%} from the {eff:.0f} mm set; Barlow {barlow:.3f}×")

    def _use_measured(self) -> None:
        if self._measured is None:
            return
        barlow = round(self._measured[0] / self.ctx.settings.focal_mm, 3)
        old = self.ctx.settings.barlow
        sky = self.ctx.sky
        # the simulator: its telescope stays the same, only what the Setup tab says about it changes. (Its
        # real Barlow is set as an error against the Setup tab's: that error now shrinks to what is left)
        real = sky.optics.focal_mm * (1 + sky.optics.barlow_error_pct / 100) if sky is not None else None
        self.barlow.setValue(barlow)  # (sets it, and everything that uses the scale starts afresh)
        if sky is not None:
            sky.optics.barlow_error_pct = round((real / self.ctx.settings.effective_focal_mm - 1) * 100, 2)
            self.win.simulator.show_optics()
        self.win.log(f"Barlow factor {old:.3f}× → {barlow:.3f}×, from the measured image scale")
        self._show_measured()

    # ------------------------------------------------------------------ changes
    def _name_changed(self) -> None:
        self.ctx.settings.telescope = self.tel_name.text().strip()

    def _optics_changed(self, *_) -> None:
        s = self.ctx.settings
        s.aperture_mm, s.focal_mm, s.barlow = self.aperture.value(), self.focal.value(), self.barlow.value()
        self.win.apply_optics()
        self._show()
        self._show_measured()

    def _pixel_changed(self, *_) -> None:
        self.ctx.settings.pixel_um_override = self.px_size.value() if self.px_override.isChecked() else 0.0
        self.win.apply_optics()
        self._show()

    def _sensor_changed(self, _=None) -> None:
        if self._showing_sensor or self.ctx.camera is None:
            return
        key, kind = self.ctx.settings.camera_choice, self.sensor.currentData()
        if kind:
            self.ctx.settings.sensor_override[key] = kind
        else:
            self.ctx.settings.sensor_override.pop(key, None)
        self.win.apply_sensor()

    _showing_sensor = False

    def _show_sensor(self) -> None:
        """The sensor choice as it is for the connected camera."""
        cam = self.ctx.camera
        self._showing_sensor = True
        try:
            reported = "As the driver reports"
            if cam is not None:
                reported += f" ({sensor_text(cam.reported_bayer)})"
            self.sensor.setItemText(0, reported)
            kind = self.ctx.settings.sensor_override.get(self.ctx.settings.camera_choice, "") if cam else ""
            self.sensor.setCurrentIndex(max(0, self.sensor.findData(kind)))
        finally:
            self._showing_sensor = False

    def _sim_changed(self, *_) -> None:
        s = self.ctx.settings
        s.sim_sensor_w, s.sim_sensor_h, s.sim_pixel_um = int(self.sim_w.value()), int(self.sim_h.value()), \
            self.sim_px.value()
        s.sim_sensor_mono = self.sim_mono.isChecked()

    # ------------------------------------------------------------------ display
    def _is_sim(self) -> bool:
        return getattr(self.ctx.camera, "sky", None) is not None

    def on_connected(self) -> None:
        cam = self.ctx.camera
        if cam is not None and not self._is_sim() and not self.px_override.isChecked() \
                and self.ctx.driver_pixel_um > 0:
            self.px_size.blockSignals(True)
            self.px_size.setValue(self.ctx.driver_pixel_um)  # a starting point if the override is turned on
            self.px_size.blockSignals(False)
        self._show_sensor()
        self.on_tick()  # enables the controls
        self._show()

    def on_tick(self) -> None:
        busy = self.ctx.mosaic is not None and self.ctx.mosaic.active  # it plans and moves with the scale
        self.focal.setEnabled(not busy)
        self.barlow.setEnabled(not busy)
        self.use_b.setEnabled(not busy)
        self._measure_tick()
        self.px_override.setEnabled(not busy and not self._is_sim())
        self.px_size.setEnabled(self.px_override.isEnabled() and self.px_override.isChecked())
        eng = self.ctx.engine
        # (not while recording: the file's colour format is set by its first frame)
        self.sensor.setEnabled(self.ctx.camera is not None and not busy and not (eng is not None and eng.recording))
        if self.isVisible():
            self._show()  # the binning and the ROI can change
            _, source, manual = self.win.sky_orientation()
            if self.view_note.text() != source:
                self.view_note.setText(source)
            self.view_angle.setEnabled(manual)
            self.view_mirror.setEnabled(manual)

    def _show(self) -> None:
        s, cam = self.ctx.settings, self.ctx.camera
        eff = s.effective_focal_mm
        fr = eff / s.aperture_mm if s.aperture_mm > 0 else 0.0
        self.optics_label.setText(f"Effective {eff:.0f} mm, f/{fr:.1f}")
        if cam is None:
            self.cam_label.setText("No camera connected.")
            self.scale_label.setText("Connect a camera to see the image scale and field of view.")
            return
        i = cam.info
        drv = self.ctx.driver_pixel_um
        self.cam_label.setText(
            f"{i.name}: {i.max_width} × {i.max_height} px of {drv:g} µm "
            f"({i.max_width * drv / 1000:.1f} × {i.max_height * drv / 1000:.1f} mm)"
            + ("" if abs(i.pixel_um - drv) < 1e-9 else f"; using {i.pixel_um:g} µm") + f", {sensor_text(i.bayer)}")
        sc1 = cam.pixel_scale(eff) / (cam.roi.bin if cam.roi else 1)  # bin 1
        b = cam.roi.bin if cam.roi else 1
        lines = [f"{sc1:.3f}\"/px" + (f" ({sc1 * b:.3f}\"/px at bin {b})" if b > 1 else ""),
                 f"Full sensor: {i.max_width * sc1 / 60:.1f}′ × {i.max_height * sc1 / 60:.1f}′"]
        if cam.roi is not None:
            r = cam.roi
            lines.append(f"Region of interest: {r.w * b * sc1 / 60:.1f}′ × {r.h * b * sc1 / 60:.1f}′ "
                         f"({r.w} × {r.h} px)")
        lo, hi = 3.5 * i.pixel_um, 5.0 * i.pixel_um
        if fr > 0:
            verdict = ("coarser than" if fr < lo else "finer than" if fr > hi else "within") \
                + f" the usual f/{lo:.0f}–f/{hi:.0f}"
            lines.append(f"Sampling: f/{fr:.1f} with {i.pixel_um:g} µm pixels, {verdict} "
                         "(3.5–5 × the pixel size; good seeing allows finer).")
        self.scale_label.setText("\n".join(lines))


# =========================================================================== simulator
class SimulatorPanel(Panel):
    title = "Simulator"
    tab_tip = "Controls for the simulated sky and optics (only active with the simulated camera)."
    SLIDER_TIPS = {
        "goto_deg_s": "Top speed of the simulated mount's GoTo at 100 % (the GoTo speed on the Mount tab scales "
                      "it). Real mounts reach about 1-5 °/s.",
        "goto_accel_deg_s2": "How fast the simulated mount speeds up and slows down in a GoTo. This is what makes "
                             "short moves (Moon mosaic tiles) take a second or two, as on a real mount.",
        "focus_pos": "Simulated focuser. 0 = perfect focus. Turn it to practise with the Focus tab.",
        "seeing_fwhm": "Atmospheric seeing (blur) in arcseconds: about 1\" is good, 3\" is poor.",
        "seeing_tau_s": "How fast the seeing changes, in milliseconds: about 5 ms under a fast jet stream, 20–50 "
                        "ms on a calm night. Exposures longer than this smear the image (the image moves during "
                        "them) and dilute the lucky moments. Try the exposure advice on the Capture tab.",
        "adc_dispersion": "Simulated atmospheric dispersion (blue-red separation). Practise with the ADC tab.",
        "adc_angle_deg": "Direction of the simulated dispersion in the image.",
        "collimation_error": "Simulated miscollimation (coma). 0 = perfectly collimated. "
                             "Practise with the Collimation tab.",
        "collimation_angle_deg": "Direction of the simulated miscollimation.",
        "drift_ra": "Simulated tracking error in RA. Lock-on (Mount tab) should cancel it.",
        "drift_dec": "Simulated tracking error in Dec. Lock-on (Mount tab) should cancel it.",
        "camera_angle_deg": "Rotation of the camera in the focuser: against north (equatorial, east side of the "
                            "pier) or against the vertical (alt-az). Calibrate lock-on again after turning it.",
        "barlow_error_pct": "How far the simulated telescope's real Barlow factor is from the one on the Setup "
                            "tab, in percent (positive: a longer focal length, a finer image scale). Practise "
                            "measuring the image scale (Setup tab); with a wrong scale the Moon solves fail.\n"
                            "Using the measured Barlow factor (Setup tab) leaves the simulated telescope as it is: "
                            "this then goes back to about 0.",
    }

    def __init__(self, win) -> None:
        super().__init__(win)
        lay = QVBoxLayout(self)
        self.note = QLabel("Simulator controls (active when the simulated camera is connected). "
                           "The focus knob replaces your hand on the focuser.")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.sliders = {}
        # grouped by what they simulate: the sky, the air, the telescope, its collimation and the mount
        g = QGroupBox("Sky")
        f = QFormLayout(g)
        self.scene = QComboBox()
        self.scene.addItems(list(SCENE_NAMES))
        self.scene.setCurrentText(win.ctx.settings.sim_scene)
        f.addRow("Scene", self.scene)
        from ..hardware.sim.sky import FILTERS

        self.filter = QComboBox()
        for key, flt in FILTERS.items():
            self.filter.addItem(key if key == "None" else f"{key}: {flt.text}", key)
        i = self.filter.findData(win.ctx.settings.sim_filter)
        self.filter.setCurrentIndex(max(0, i))
        tip(self.filter, "The filter in front of the simulated camera. With a mono camera (e.g. 'Simulator "
                         "ASI462MM') this is how a planet is imaged in colour: one recording each through R, G "
                         "and B. Infrared and methane pass only a little light (raise the exposure or gain); "
                         "seeing is a little better at longer wavelengths.")
        self.filter.currentIndexChanged.connect(self._filter)
        f.addRow("Filter", self.filter)
        self._sim_when = None  # local datetime picked for the simulator; None = the real time
        self.sim_time = QDateTimeEdit(QDateTime.currentDateTime())
        self.sim_time.setCalendarPopup(True)
        self.sim_time.setDisplayFormat("yyyy-MM-dd HH:mm")
        tip(self.sim_time, "Date and time of the simulated sky. The Moon's phase, size and lit side follow it, "
                           "and the planets' turn, phase and moons (the object is assumed to be up). The clock "
                           "runs on from the moment picked. The Moon mosaic tab and the Object view use it.")
        self.sim_time.dateTimeChanged.connect(self._sim_time)
        self.now_b = QPushButton("Now")
        tip(self.now_b, "Go back to the real date and time.")
        self.now_b.clicked.connect(self._sim_now)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.sim_time, 1)
        row.addWidget(self.now_b)
        f.addRow("Date / time", row)
        lay.addWidget(g)

        g = QGroupBox("Atmosphere")
        f = QFormLayout(g)
        self._slider(f, "seeing_fwhm", "Seeing FWHM (\")", 3, 50, 10)
        self._slider(f, "seeing_tau_s", "Seeing time scale (ms)", 2, 100, 1000)
        self._slider(f, "adc_dispersion", "Dispersion B−R (\")", 0, 50, 10)
        self._slider(f, "adc_angle_deg", "Dispersion angle (°)", 0, 359, 1)
        lay.addWidget(g)

        g = QGroupBox("Telescope and camera")
        f = QFormLayout(g)
        self._slider(f, "focus_pos", "Focus knob", -600, 800, 1)
        self._slider(f, "barlow_error_pct", "Real Barlow off by (%)", -30, 30, 1)
        self._slider(f, "camera_angle_deg", "Camera rotation (°)", 0, 359, 1)
        lay.addWidget(g)

        # collimation: the error itself, and the secondary screws to practise taking it out (and the screw
        # learning) without a telescope
        g = QGroupBox("Collimation")
        v = QVBoxLayout(g)
        f = QFormLayout()
        self._slider(f, "collimation_error", "Collimation error (%)", 0, 30, 100)
        self._slider(f, "collimation_angle_deg", "Collimation angle (°)", 0, 359, 1)
        v.addLayout(f)
        v.addWidget(QLabel("Secondary screws (seen from the front)"))
        grid = QGridLayout()
        grid.setVerticalSpacing(6)
        # column headers: the turn direction (big symbol, then the words) over its two buttons
        for col, name, words in ((1, "turn_ccw", "counter-clockwise"), (3, "turn_cw", "clockwise")):
            s = QLabel()
            s.setPixmap(QIcon(theme.icon(name)).pixmap(32, 32))  # drawn icon: exact size, no font gaps
            s.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
            w = QLabel(words)
            w.setAlignment(Qt.AlignmentFlag.AlignCenter)
            for lab in (s, w):
                tip(lab, f"The two buttons below turn the simulated screw {words} (seen from the front of the "
                         "telescope).")
            grid.addWidget(s, 0, col, 1, 2)
            grid.addWidget(w, 1, col, 1, 2)
        for i in range(3):
            grid.addWidget(QLabel(f"#{i + 1}"), i + 2, 0)
            for j, (txt, turns) in enumerate((("⅛ turn", -0.125), ("1/32 turn", -1 / 32), ("1/32 turn", 1 / 32),
                                              ("⅛ turn", 0.125))):
                b = QPushButton(txt)
                way = "clockwise" if turns > 0 else "counter-clockwise"
                b.setAccessibleName(f"Turn simulated screw {i + 1} {way} {abs(turns):g} turn")
                tip(b, f"Turn simulated screw #{i + 1} {way} by {abs(turns):g} turn "
                       f"(as seen from the front of the telescope).")
                b.clicked.connect(lambda _=False, i=i, t=turns: self._turn(i, t))
                grid.addWidget(b, i + 2, j + 1)
        v.addLayout(grid)
        lay.addWidget(g)

        g = QGroupBox("Mount")
        f = QFormLayout(g)
        self.mount_info = QLabel("")
        self.mount_info.setWordWrap(True)
        self.flip_b = QPushButton("Meridian flip")
        self.flip_b.clicked.connect(self._flip)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.mount_info, 1)
        row.addWidget(self.flip_b)
        f.addRow("Type", row)
        tip(self.mount_info, "The simulated mount is of the type chosen on the Mount tab, at its latitude. "
                             "Alt-az: the field turns with the parallactic angle, set by the date and time "
                             "(move the time an hour on to see it).")
        tip(self.flip_b, "Equatorial: move the telescope to the other side of the pier. The image turns 180°; "
                         "lock-on and the mosaic should keep working without a new calibration.")
        self._slider(f, "drift_ra", "Drift RA (\"/s)", -100, 100, 100)
        self._slider(f, "drift_dec", "Drift Dec (\"/s)", -100, 100, 100)
        self._slider(f, "goto_deg_s", "GoTo top speed (°/s)", 1, 60, 10)
        self._slider(f, "goto_accel_deg_s2", "GoTo acceleration (°/s²)", 1, 50, 10)
        lay.addWidget(g)
        lay.addStretch(1)
        tip(self.scene, "Object shown by the simulated camera: the planets and the Sun as they look at the "
                        "simulated date and time (moons, the Great Red Spot, today's sunspots once downloaded), "
                        "the Moon, or a star for practising collimation.\nFollows the object picked on the "
                        "Capture tab.")
        self.scene.currentTextChanged.connect(self._scene)
        self.on_connected()

    def _slider(self, f: QFormLayout, key: str, label: str, lo: int, hi: int, scale: float) -> None:
        """A row of `f`: a slider for the simulated optics' `key` (its value × scale) and the value shown."""
        s = QSlider(Qt.Orientation.Horizontal)
        s.setRange(lo, hi)
        val = QLabel("")
        val.setMinimumWidth(48)
        row = QHBoxLayout()
        row.addWidget(s)
        row.addWidget(val)
        f.addRow(label, row)
        s.valueChanged.connect(lambda v, k=key, sc=scale, lb=val: self._set(k, v / sc, lb))
        self.sliders[key] = (s, scale, val)
        tip(s, self.SLIDER_TIPS[key])
        s.setAccessibleName(label)

    def on_connected(self) -> None:
        sky = self.ctx.sky
        self.setEnabled(sky is not None)
        if sky is None:
            return
        sky.set_time(self._sim_when)
        self.win.apply_mount_type()
        self.show_optics()

    def show_optics(self) -> None:
        """The sliders as the simulated optics are now."""
        sky = self.ctx.sky
        if sky is None:
            return
        for key, (s, scale, lb) in self.sliders.items():
            s.blockSignals(True)
            s.setValue(int(round(getattr(sky.optics, key) * scale)))
            s.blockSignals(False)
            lb.setText(self._shown(key, getattr(sky.optics, key)))

    @staticmethod
    def _shown(key: str, v: float) -> str:
        return f"{v * 1000:g}" if key == "seeing_tau_s" else f"{v:g}"  # (kept in seconds, shown in ms)

    def _set(self, key: str, v: float, lb: QLabel) -> None:
        sky = self.ctx.sky
        if sky is not None:
            setattr(sky.optics, key, v)
            lb.setText(self._shown(key, v))

    def _turn(self, index: int, turns: float) -> None:
        sky = self.ctx.sky
        if sky is None:
            return
        sky.turn_screw(index, turns)
        self.on_connected()  # show the new collimation error / angle on the sliders

    def on_tick(self) -> None:
        sky = self.ctx.sky
        if sky is None:
            return
        ra, dec = sky.target_radec()
        if sky.mount_type == "altaz":
            from ..control.field import field_rotation_rate

            ha = sky.hour_angle()
            self.mount_info.setText(f"Alt-az at {sky.latitude:.1f}°: hour angle {ha:+.1f} h, field turned "
                                    f"{sky.field_angle():+.1f}°, {field_rotation_rate(ha, dec, sky.latitude):+.1f}°/h")
        else:
            self.mount_info.setText(f"Equatorial, telescope on the {'east' if sky.pier_side == 'E' else 'west'} "
                                    "side of the pier")
        self.flip_b.setEnabled(sky.mount_type == "eq")

    def _flip(self) -> None:
        sky = self.ctx.sky
        if sky is not None:
            sky.flip()
            sa = self.ctx.sky_angle
            if sa is not None:
                sa.invalidate()
            self.win.log(f"Simulator: meridian flip, telescope now on the "
                         f"{'east' if sky.pier_side == 'E' else 'west'} side of the pier")
            self.on_tick()

    def _sim_time(self, qdt: QDateTime) -> None:
        self._sim_when = qdt.toPython().astimezone()  # the picker shows local time
        self._apply_time()

    def _sim_now(self) -> None:
        self._sim_when = None
        self.sim_time.blockSignals(True)
        self.sim_time.setDateTime(QDateTime.currentDateTime())
        self.sim_time.blockSignals(False)
        self._apply_time()

    def _apply_time(self) -> None:
        sky = self.ctx.sky
        if sky is not None:
            sky.set_time(self._sim_when)
        if self.ctx.sky_angle is not None:
            self.ctx.sky_angle.invalidate()
        self.win.mosaic.update_plan()
        self.win.object_view_changed()

    def _filter(self, _=None) -> None:
        key = self.filter.currentData()
        self.ctx.settings.sim_filter = key
        if self.ctx.sky is not None:
            self.ctx.sky.optics.filter = key
            self.win.log(f"Simulator filter: {key}")

    def show_scene(self, name: str) -> None:
        """Show `name` as the scene without acting on it (the Capture tab's object changed)."""
        self.scene.blockSignals(True)
        self.scene.setCurrentText(name)
        self.scene.blockSignals(False)

    def _scene(self, name: str) -> None:
        sky = self.ctx.sky
        self.ctx.settings.sim_scene = name
        if sky is not None:
            sky.set_scene(name)
            self.win.log(f"Simulator scene: {name}")
        # the Capture tab's object follows (a star: generic)
        self.win.capture.set_body("" if name == "star" else name, announce=False, follow_sim=False)
        if name == "moon":
            self.win.ensure_lunar_maps()
