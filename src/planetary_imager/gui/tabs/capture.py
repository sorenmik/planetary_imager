"""The Capture tab: the display, the camera's controls, region of interest, auto exposure, the object
being imaged and where the recordings go."""
from __future__ import annotations

import datetime as dt
import logging
import math
import sys
import threading
import time
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QSlider, QStyle, QVBoxLayout, QWidget,
)

from ... import stacker
from ...capture import object_memory
from ...capture.engine import RecordSpec
from ...bodies.catalog import BODIES, ORDER, by_name
from ...config import out_dir_problem, resolve_out_dir
from ...control.guiding import planet_missing
from ...hardware.camera import Frame
from ...imaging.autoexpose import AutoExposure, AutoExposureSettings, measure_level
from .. import theme
from ..widgets import Panel, _pair_grid, _spin, box_plot, tip

log = logging.getLogger(__name__)

SURFACE_WORDS = ("moon", "lunar", "luna", "måne", "sun", "solar", "solen")  # target names -> Surface
GONE_AFTER_S, GONE_AGAIN_S = 3.0, 60.0  # Continuous sees nothing any more: told after so long, and at most so often
ADVICE_INTRO = ("Measures which exposure keeps the most detail in tonight's air. Takes about 5 seconds, longer on a slow "
                "computer.")
STACKER_FAILED_S = 10.0  # Planetary Stacker ended with an error within so long: it did not start at all
# to choose from; any other can be typed (Planetary Stacker knows these and the usual other names for them)
FILTER_NAMES = ("L", "R", "G", "B", "IR", "UV", "CH4", "Ha", "CaK")
ROI_PRESETS = ["320x240", "480x480", "640x480", "800x600", "1024x768", "1280x960", "Full"]

# the exposure advice graph's ticks (ms, on its log axis)
EXPOSURE_TICKS_MS = tuple(m * 10.0 ** e for e in range(-2, 4) for m in (1, 2, 5))


def _clear_row(name: str) -> QWidget:
    """A plain holder for a row of buttons inside a group box, without the theme's window background."""
    w = QWidget()
    w.setObjectName(name)
    w.setStyleSheet(f"#{name} {{ background: transparent; }}")
    return w


def telescope_text(s) -> str:
    """The telescope for the recording's metadata: name and effective focal length (and the Barlow). Short and
    plain ASCII after the name: the SER header keeps 40 bytes."""
    txt = f"{s.telescope.strip()} f={s.effective_focal_mm:.0f}mm".strip()
    if abs((s.barlow or 1.0) - 1.0) > 1e-6:
        txt += f" ({s.focal_mm:.0f}mm x{s.barlow:g})"
    return txt


def ask_stacker(parent) -> bool:
    """Planetary Stacker was not found: what it is and where to get it. True: the user has it, and will choose its file."""
    box = QMessageBox(QMessageBox.Icon.Information, "Planetary Stacker", "Planetary Stacker was not found on this computer.",
                      parent=parent)
    box.setInformativeText(
        "It is the program for the next step: it aligns, stacks, derotates and sharpens your recordings. It is free, and "
        f"this is its page:\n{stacker.PAGE}\n\nYou have it already? Choose its program file, {stacker.file_name()}. That is "
        "asked only once.")
    choose = box.addButton("Choose the program file…", QMessageBox.ButtonRole.AcceptRole)
    get = box.addButton("Open the web page", QMessageBox.ButtonRole.ActionRole)
    box.setEscapeButton(box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole))
    box.setDefaultButton(choose)
    box.exec()
    if box.clickedButton() is get:
        QDesktopServices.openUrl(QUrl(stacker.PAGE))
    return box.clickedButton() is choose


class CapturePanel(Panel):
    title = "Capture"
    tab_tip = ("Camera settings, region of interest, auto exposure, the object being imaged (and its Object "
               "view) and the output folder.")

    def __init__(self, win) -> None:
        super().__init__(win)
        s = win.ctx.settings
        lay = QVBoxLayout(self)

        g = QGroupBox("Camera")
        self.exp = _spin(0.032, 60000, 10, 0.5, 3, " ms")
        self.exp.ensurePolished()
        self.exp.setMinimumWidth(self.exp.minimumSizeHint().width())  # (not for a camera's longest, 2000 s: too wide)
        self.gain = _spin(0, 600, 250, 10)
        self.offset = _spin(0, 600, 10)
        self.wb_r = _spin(1, 99, 52)
        self.wb_b = _spin(1, 99, 95)
        self.bw = _spin(40, 100, 80, suffix=" %")
        self.hs = QCheckBox("High speed")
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
        self.applied_roi: tuple[str, int] | None = None  # (size, bin) last chosen, saved in the settings
        self.bin = QComboBox()
        self.bin.addItems(["1"])
        b1 = QPushButton("Centre on sensor")
        b2 = QPushButton("Centre on object")
        self.middle_b, self.centre_b = b1, b2
        tip(b1, "Move the region of interest to the middle of the sensor.")
        tip(b2, "Move the region of interest so that the planet detected in the image (the green + on the live view) "
                "is in its middle.")
        # (activated: picked by the user, also the size that is shown already)
        self.roi_combo.activated.connect(lambda _: self._size_picked())
        self.bin.activated.connect(lambda _: self._size_picked())
        b1.clicked.connect(lambda: self.apply_roi())
        b2.clicked.connect(lambda: self.apply_roi(on_object=True))
        self.crop = QCheckBox("Software stabilise (crop around planet)")
        self.crop.setChecked(s.crop_enabled)
        self.margin = _spin(16, 512, s.crop_margin, 16, suffix=" px")
        self.keeper = QCheckBox("Move ROI to follow planet")
        self.keeper.setChecked(s.roi_keeper)
        self.show_margin = QCheckBox("Show it in the preview")
        self.show_margin.setChecked(s.show_margin)
        _pair_grid(g, [[("Size", self.roi_combo), ("Binning", self.bin)],
                       [(None, b1), (None, b2)],
                       [(None, self.crop, 2)],
                       [("Crop margin", self.margin), (None, self.show_margin)],
                       [(None, self.keeper, 2)]])
        # crop on/off and margin change what is read from the sensor -> re-apply the ROI (same position).
        # Margin clicks are collected for 300 ms so the camera is restarted once, not on every step.
        self._margin_timer = QTimer(self)
        self._margin_timer.setSingleShot(True)
        self._margin_timer.setInterval(300)
        self._margin_timer.timeout.connect(lambda: self._stab(reapply=self.crop.isChecked()))
        # another telescope or Barlow: the object's settings for it, once the number typed or clicked is final
        self._optics_timer = QTimer(self)
        self._optics_timer.setSingleShot(True)
        self._optics_timer.setInterval(1000)
        self._optics_timer.timeout.connect(self._optics_settled)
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
        self.adv_label = QLabel(ADVICE_INTRO)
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
        # (not kept for the next start: a filter that nobody told is better than last week's)
        self.filter = QComboBox()
        self.filter.setEditable(True)
        self.filter.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.filter.addItems(["", *FILTER_NAMES])
        self.filter.lineEdit().setPlaceholderText("none")
        self._simulated_filter = False  # it was set by the simulator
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
        self.stacker_b = QPushButton("Open in Planetary Stacker")
        self._stacker_has: list[Path] = []  # the folders of the Planetary Stackers that were started here and still run
        self.stacker_file_b = QPushButton("…")
        self.stacker_file_b.setFixedWidth(28)
        self.stacker_file_b.setAccessibleName("Choose the program file of Planetary Stacker")
        self.stacker_b.clicked.connect(self._open_in_stacker)
        self.stacker_file_b.clicked.connect(self._choose_stacker)
        nrow = QHBoxLayout()
        nrow.addWidget(self.stacker_b, 1)
        nrow.addWidget(self.stacker_file_b)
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
        f.addRow("Filter", self.filter)
        f.addRow("Folder", row)
        f.addRow("Next step", nrow)
        f.addRow(self.debayer)
        lay.addWidget(g)

        g = QGroupBox("Display")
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
        lay.insertWidget(0, g)  # built last (it uses the view), shown first
        lay.addStretch(1)
        self.stretch.toggled.connect(lambda v: setattr(win.view, "stretch", v))
        self.legend.toggled.connect(lambda v: (setattr(win.view, "show_legend", v), win.view.update()))
        self.clipping.toggled.connect(lambda v: setattr(win.view, "mark_clipped", v))
        self.object_view.toggled.connect(lambda v: win.object_view_changed())
        self.gamma.valueChanged.connect(lambda v: setattr(win.view, "gamma", v / 100))
        self._tips()

    def _tips(self) -> None:
        tip(self.exp, "Exposure time of each frame.\nPlanets: short (about 2–15 ms) to freeze the seeing. "
                      "Moon: about 1–5 ms.\nLonger = brighter, but blurrier and a lower frame rate.\n"
                      "Keys: E longer, Shift + E shorter")
        tip(self.gain, "Sensor amplification. Higher gain = brighter image at the same exposure, but more noise.\n"
                       "For planets prefer a short exposure with high gain: stacking removes the noise.\n"
                       "Keys: G more, Shift + G less")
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
                            "and smaller files. Pick a size a bit larger than the planet. It is used at once, around "
                            "the planet when it is in the image.")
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
                          "Waits while recording, so all frames in a SER file have the same settings.\nKey: A")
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
        tip(self.filter, "The filter in front of the camera. It goes into the file's name (…-Jupiter-R.ser) and into its .txt file, "
                         "so that a stacking program knows which recording is which. Choose it again when you turn the "
                         "filter wheel; pick one, or type any other name.\n"
                         "It is empty after each start. With the simulated camera it follows the Simulator tab.")
        tip(self.body, "What you are imaging. A planet, the Moon or the Sun gets the Object view in the corner "
                       "of the preview: a simulation of it as it looks now (phase, axis, moons, the Great Red "
                       "Spot, today's sunspots), turned and mirrored like your camera shows it, with facts such "
                       "as its size, altitude and how long you can capture before its rotation blurs the "
                       "detail.\nPicking one also fills in the target name and Planet or Surface, and sets the "
                       "exposure, gain and image size it was last recorded with (with this camera and telescope).\n"
                       "Generic: any other object (no Object view).")
        tip(self.object_view, "Show the Object view in the top right corner of the preview (when a planet, the "
                              "Moon or the Sun is picked as the object, at the top left).")
        tip(self.out_dir, "Folder where the SER files and their capture logs are saved.")
        tip(self.stacker_b, "Open the last night's recordings in Planetary Stacker, the program for the next step: it "
                            "aligns, stacks, derotates and sharpens your recordings. It is a program of its own and goes on "
                            "when this one is closed.\nNot while something records: reading the recordings could cost frames.")
        tip(self.stacker_file_b, "Choose the program file of Planetary Stacker. Only needed when it is not found by itself "
                                 "(it looks beside this program), or to use another copy.")
        self.out_dir.editingFinished.connect(self.check_out_dir)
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
        if ctx.flat_dark is not None:
            return f"not while a {ctx.flat_dark.spec.kind} is recorded"
        if self._advising is not None:
            return "not while the best exposure is being measured"
        return ""

    def object_locked(self) -> str:
        """Why another object cannot be picked now, "" when it can: a file, and all captures of a sequence, are named after
        one object. (While a capture waits for good seeing it follows the object picked.)"""
        return (self.locked() or "not between the captures of a sequence (they are all of one object)") if self._busy() else ""

    def show_locked(self) -> None:
        """Grey out what may not change now (see locked())."""
        free = not self.locked()
        for w in (self.body, self.target, self.filter, self.win.simulator.scene):
            w.setEnabled(not self._busy())
        for w in (self.exp, self.gain, self.offset, self.wb_r, self.wb_b, self.bw, self.hs):
            w.setEnabled(free and w not in self._missing)
        for w in (self.bits, self.roi_combo, self.bin, self.middle_b, self.crop, self.margin, self.keeper,
                  self.planet_b, self.surface_b):
            w.setEnabled(free)
        self.centre_b.setEnabled(free and self.object_type() != "surface")
        self.win.exposure_bar.refresh()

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
            self._ae = None  # (Continuous looks again: at this setting there may be nothing to see)
        try:
            cam.set_control(name, int(v))
        except Exception as e:  # noqa: BLE001
            self.win.log(f"{name}: {e}")

    _loading = False
    _camera_key = ""  # the connected camera (CameraRef.key): the camera widgets hold its values

    def on_connected(self) -> None:
        cam = self.ctx.camera
        self.show_sensor()
        self.forget_advice()
        if cam is None:
            self._keep_camera_values(self.ctx.settings)
            self._camera_key = ""
            return
        s = self.ctx.settings
        self._recordings = self.ctx.engine.recordings
        self._loading = True
        try:
            ctr = cam.controls()
            self._missing = tuple(w for name, w in (
                ("exposure", self.exp), ("gain", self.gain), ("offset", self.offset), ("wb_r", self.wb_r),
                ("wb_b", self.wb_b), ("bandwidth", self.bw), ("high_speed", self.hs)) if name not in ctr)
            # the values this camera had last are pushed to it; without one, show the camera's own. Gain, offset,
            # white balance and bandwidth are its own (even one maker's cameras have other ranges, and good
            # values); the exposure is the same everywhere
            own = (s.camera_settings.get(s.camera_choice)  # (by its model: saved before its serial number was known)
                   or s.camera_settings.get(f"{s.camera_choice.partition(':')[0]}:{s.camera_model}") or {})
            saved = {**own, "exposure": None if s.exposure_ms is None else s.exposure_ms * 1000}
            for name, w, scale in (("exposure", self.exp, 1000), ("gain", self.gain, 1), ("offset", self.offset, 1),
                                   ("wb_r", self.wb_r, 1), ("wb_b", self.wb_b, 1), ("bandwidth", self.bw, 1)):
                c = ctr.get(name)
                if c is None:
                    continue
                w.setRange(c.min / scale, c.max / scale)
                self._push(name, saved.get(name))
                w.setValue(cam.get_control(name) / scale)
            self.bw.setSuffix(" %" if ctr.get("bandwidth") and ctr["bandwidth"].unit == "%" else "")
            if "high_speed" in ctr:
                self._push("high_speed", saved.get("high_speed"))
                self.hs.setChecked(bool(cam.get_control("high_speed")))
            self.bin.clear()
            self.bin.addItems([str(b) for b in cam.info.bins])
            if str(s.binning) in [str(b) for b in cam.info.bins]:
                self.bin.setCurrentText(str(s.binning))
            if s.roi_size is None:  # nothing saved: keep the camera's own ROI and bit depth
                self.bits.setCurrentIndex(1 if cam.bit_depth == 16 else 0)
                full = cam.full_roi(cam.roi.bin)
                self._show_size("Full" if (cam.roi.w, cam.roi.h) == (full.w, full.h) else f"{cam.roi.w}x{cam.roi.h}",
                                cam.roi.bin)
        finally:
            self._loading = False
        self.show_locked()
        self._camera_key = s.camera_choice
        if s.roi_size is not None:
            self.apply_roi(keep_position=False)  # last session's ROI size, binning and bit depth, centred
        self._recall()

    def _push(self, name: str, v: float | None) -> None:
        """Send a value kept in the settings to the camera, within the range it has now."""
        cam = self.ctx.camera
        c = cam.controls().get(name)
        if v is None or c is None or not c.writable:
            return
        try:
            cam.set_control(name, c.clamp(v))
        except Exception as e:  # noqa: BLE001
            self.win.log(f"{name}: {e}")

    def _keep_camera_values(self, s) -> None:
        """The connected camera's values into the settings: for this camera, and the exposure for every one."""
        if not self._camera_key:  # (only values that came from, or went to, a camera)
            return
        s.exposure_ms = self.exp.value()
        s.camera_settings[self._camera_key] = {
            **{name: int(w.value()) for name, w in (("gain", self.gain), ("offset", self.offset), ("wb_r", self.wb_r),
                                                    ("wb_b", self.wb_b), ("bandwidth", self.bw))
               if w not in self._missing},
            **({} if self.hs in self._missing else {"high_speed": int(self.hs.isChecked())})}

    # ------------------------------------------------------------------ each object's own settings
    _recordings = 0  # the engine's recordings seen by _note_recording()
    _as_recorded = False  # exposure and gain are the picked object's, from its last recording with this telescope
    _optics = (0.0, 0.0)  # the telescope that _recall() was last asked for

    def _optics_now(self) -> tuple[float, float]:
        s = self.ctx.settings
        return s.effective_focal_mm, s.aperture_mm

    def _note_recording(self) -> None:
        """A recording has started: remember for its object what it is taken with (locked until it ends)."""
        ctx, s = self.ctx, self.ctx.settings
        eng, cam = ctx.engine, ctx.camera
        if eng is None or cam is None or eng.recordings == self._recordings:
            return
        f = eng.latest()
        if f is None or not ("object" in f.meta or measure_level(f.data, f.bit_depth).found):
            if not eng.recording:  # (nothing was seen till the end: these are no good settings for it)
                self._recordings = eng.recordings
            return
        self._recordings = eng.recordings
        mosaic = ctx.mosaic is not None and ctx.mosaic.active
        body = "moon" if mosaic else s.target_body
        if not body or not self._camera_key:  # (Generic: any object, each with its own brightness)
            return
        roi = self.win.mosaic.roi_before() if mosaic else cam.roi  # (a mosaic takes the full sensor by itself)
        size, binning = self.applied_roi or (f"{roi.w}x{roi.h}", roi.bin)
        new = object_memory.ObjectMemory(
            self._camera_key, body, *self._optics_now(), exposure_ms=self.exp.value(),
            gain=None if self.gain in self._missing else int(self.gain.value()), roi_size=size, binning=binning,
            bit_depth=16 if self.bits.currentIndex() == 1 else 8, date=dt.date.today().isoformat())
        if object_memory.remember(s.object_settings, new):
            s.save()  # (at once: the night's work is not lost with the program)

    def _busy(self) -> bool:
        """The settings may not change by themselves: also between the captures of a running sequence, which stay
        those of its object. (While it waits for good seeing it follows the object picked.)"""
        seq = self.ctx.sequencer
        return bool(self.locked()) or (seq is not None and seq.active and seq.state != "seeing")

    def _recall(self, other_telescope: bool = False) -> None:
        """The object, the camera or the telescope changed: set what this object was last recorded with. Never recorded
        with this camera: nothing changes. Only with another telescope: a start for the new one, except when the
        telescope is what changed (other_telescope): then what is set now is the better start."""
        self._as_recorded = False
        s, optics = self.ctx.settings, self._optics_now()
        self._optics = optics
        if not self._camera_key or not s.target_body:
            return
        m = object_memory.recall(s.object_settings, self._camera_key, s.target_body, optics)
        if m is None:
            return
        name, now = BODIES[s.target_body].name, object_memory.optics_text(optics)
        same = object_memory.same_optics(m.optics, optics)
        if other_telescope and not same:
            self.win.log(f"{name}: not recorded at {now} yet. Press Auto once and check the image size")
            return
        if self.exposure_fixed() and abs(m.exposure_ms - self.exp.value()) > 0.001:
            self.set_exposure_fixed(False)
        self._use_size(m.roi_size, m.binning, m.bit_depth)
        self._ae_once, self._ae = False, None  # (an Auto once still running was for the settings before)
        self._push("exposure", m.exposure_ms * 1000)
        self._push("gain", m.gain)
        self._show_camera_values()
        self._as_recorded = same
        self.win.log(f"{name}: {m.text()}, as recorded{m.when()}" + ("" if same else (
            f" at {object_memory.optics_text(m.optics)} (now {now}). Press Auto once and check the image size")))

    def _use_size(self, size: str, binning: int, bit_depth: int) -> None:
        """The image size, binning and bit depth, as if picked from the lists; nothing when they are set already."""
        bits = 1 if bit_depth == 16 else 0
        if ((size, binning) == self.applied_roi and bits == self.bits.currentIndex()
                or self.roi_combo.findText(size) < 0 or self.bin.findText(str(binning)) < 0):
            return
        self._show_size(size, binning)
        self.bits.blockSignals(True)  # (one change of the camera, not two)
        self.bits.setCurrentIndex(bits)
        self.bits.blockSignals(False)
        self._size_picked()

    def optics_changed(self) -> None:
        """The telescope or the Barlow on the Setup tab was changed (perhaps not for the last time)."""
        self._optics_timer.start()

    def _optics_settled(self) -> None:
        if self.ctx.camera is None or object_memory.same_optics(self._optics, self._optics_now()):
            return
        if self._busy():
            self._optics_timer.start()
            return
        self.forget_advice()
        self._recall(other_telescope=True)

    def same_telescope(self) -> None:
        """The Setup tab's numbers were corrected; nothing changed on the telescope."""
        self._optics_timer.stop()
        self._optics = self._optics_now()

    def store_settings(self, s) -> None:
        """Copy this tab's values into the settings (saved by the main window)."""
        self._note_recording()  # (one started just before the window closes)
        s.target = self.target.text()
        s.object_type = self.object_type()
        s.target_body = self.body_key()
        s.object_view = self.object_view.isChecked()
        s.out_dir = self.out_dir.text()
        s.debayer_on_save = self.debayer.isChecked()
        s.ae_max_exposure_ms = self.ae_max.value()
        s.ae_target = self.ae_target.value() / 100
        self._keep_camera_values(s)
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
        Object view follow, and the camera gets what the object was last recorded with."""
        self._note_recording()  # (still the previous object's)
        was_body = self.ctx.settings.target_body
        if key != was_body and (why := self.object_locked()):
            self.win.log(f"Object not changed: {why}")
            self.body.setCurrentIndex(max(0, self.body.findData(was_body or "")))
            self.win.simulator.show_scene(self.ctx.settings.sim_scene)
            return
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
        if key != was_body:
            self._ae = None  # (Continuous: this one may be much dimmer, and not seen yet)
            self.forget_advice()
            self._recall()
        self.first_picture()
        if self.ctx.engine is not None and not self.ctx.engine.recording:
            self.ctx.engine.new_object()

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Output folder", str(resolve_out_dir(self.out_dir.text())))
        if d:
            self.out_dir.setText(d)
            self.check_out_dir()

    _checked_dir = ""  # the output folder looked at last

    def check_out_dir(self) -> None:
        """Can recordings go there? Told now, and not when the planet is in view and Record is pressed."""
        text = self.out_dir.text()
        if text == self._checked_dir:
            return
        self._checked_dir = text
        folder = resolve_out_dir(text)

        def look() -> None:
            if problem := out_dir_problem(folder):
                self.win.log_threadsafe(f"⚠ Recordings cannot safely go to the output folder {folder}: {problem}. Choose another "
                                        "one on the Capture tab")

        threading.Thread(target=look, name="output-folder", daemon=True).start()

    def _open_out_dir(self) -> None:
        d = resolve_out_dir(self.out_dir.text())
        d.mkdir(parents=True, exist_ok=True)  # nothing recorded yet: open the (empty) folder anyway
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d.resolve())))

    # -- the next step: Planetary Stacker (stacker.py)
    _stacker_told: Path | None = None  # the user knows that it has this folder open

    def _open_in_stacker(self) -> None:
        """Start it with the folder of the last night. The disk is asked in a thread: a network drive that is gone takes
        its time."""
        if not self._stacker_may_start():
            return
        self.stacker_b.setEnabled(False)
        chosen, out_dir = self.ctx.settings.stacker_path, resolve_out_dir(self.out_dir.text())
        eng = self.ctx.engine
        last = eng.last_result.path if eng is not None and eng.last_result is not None else None

        def work() -> None:
            folder, program = stacker.last_night(out_dir, last), stacker.find(chosen)
            self.win.bridge.post(lambda: self._stacker_found(program, folder, out_dir))

        threading.Thread(target=work, name="stacker", daemon=True).start()

    def _stacker_may_start(self) -> bool:
        if self.win.busy():
            self.win.log("Planetary Stacker: not while something records (reading the recordings could cost frames). Press the "
                         "button again afterwards")
        return not self.win.busy()

    def _stacker_found(self, program: stacker.Program | None, folder: Path | None, out_dir: Path) -> None:
        self.stacker_b.setEnabled(True)
        if program is None:
            if ask_stacker(self.win) and self._choose_stacker():
                self._open_in_stacker()
        elif folder is None:
            self.win.log(f"Planetary Stacker: there are no recordings in {out_dir} yet")
        elif folder in self._stacker_has and folder != self._stacker_told:
            self._stacker_told = folder  # (pressed once more: a second window it is)
            self.win.log(f"Planetary Stacker has {folder} open already: press ⟳ (F5) in its window to see new recordings there. "
                         "Press the button again to open a second window")
        elif self._stacker_may_start():  # (Record may have been pressed meanwhile)
            self._stacker_told = None
            self.stacker_b.setEnabled(False)  # (starting it can take a second: a virus scanner reads it first)
            threading.Thread(target=self._start_stacker, args=(program, folder), name="stacker", daemon=True).start()

    def _start_stacker(self, program: stacker.Program, folder: Path) -> None:
        """(In a thread, which waits until it has ended.)"""
        other = "Choose another program file with … beside the button (Capture tab)"
        try:
            running = stacker.start(program, folder)
        except OSError as e:
            self.win.log_threadsafe(f"⚠ Planetary Stacker could not be started: {e.strerror or e} ({program.command[0]}). "
                                    f"{other}")
            return
        finally:
            self.win.bridge.post(lambda: self.stacker_b.setEnabled(True))
        self.win.log_threadsafe(f"Opened in Planetary Stacker: {folder}")
        began = time.monotonic()
        self._stacker_has.append(folder)
        code = running.wait()
        self._stacker_has.remove(folder)
        if code and time.monotonic() - began < STACKER_FAILED_S:
            self.win.log_threadsafe(f"⚠ Planetary Stacker ended at once (code {code}): {program.command[0]}. {other}")

    def _choose_stacker(self) -> bool:
        """The user picks its program file, which is remembered. False: nothing (usable) was picked."""
        known = self.ctx.settings.stacker_path
        what = f"Planetary Stacker ({stacker.NAME}*.exe);;Programs (*.exe)" if sys.platform == "win32" else ""
        path, _ = QFileDialog.getOpenFileName(self, "The program file of Planetary Stacker", known, what)
        if not path:
            return False
        if why := stacker.problem(path):
            QMessageBox.warning(self, "Planetary Stacker", f"Planetary Stacker cannot be started from {path}: {why}.\n\nIts "
                                                           f"program file is called {stacker.file_name()}.")
            return False
        self.ctx.settings.stacker_path = str(Path(path))
        self.win.save_settings()
        self.win.log(f"Planetary Stacker: {Path(path)}")
        return True

    def _show_size(self, size: str, binning: int) -> None:
        """The lists show this size and binning (when they have it)."""
        self.roi_combo.setCurrentText(size)
        self.bin.setCurrentText(str(binning))

    def _size_picked(self) -> None:
        """A size or binning picked from the lists: used at once. Around the planet when the image shows it, else around
        what is in the middle now."""
        eng = self.ctx.engine
        f = eng.latest() if eng is not None else None
        planet = f is not None and "object" in f.meta and self.object_type() != "surface"
        self.apply_roi(on_object=planet, keep_position=not planet)

    def apply_roi(self, on_object: bool = False, keep_position: bool = False) -> None:
        cam, eng = self.ctx.camera, self.ctx.engine
        if cam is None or eng is None:
            return
        if self.locked():
            self.win.log(f"Region of interest not changed: {self.locked()}")
            if self.applied_roi is not None:
                self._show_size(*self.applied_roi)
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
            if self.applied_roi is not None:  # (still that one)
                self._show_size(*self.applied_roi)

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

    def forget_advice(self) -> None:
        """Another object, camera or telescope: the last advice was not for it."""
        if self._advising is not None:
            return  # (it is on its way, and says itself when it fails)
        self._advice = None
        self.adv_label.setText(ADVICE_INTRO)
        self.adv_plot.setVisible(False)
        self._show_fix()

    def _advise_clicked(self) -> None:
        if self._advising is not None:
            self._adv_stop.set()
            return
        from ...imaging import detail, exposure_advice

        ctx = self.ctx
        eng, cam = ctx.engine, ctx.camera
        why = (f"{ctx.no_pictures()}." if ctx.no_pictures()
               else "Not while recording." if eng.recording or (ctx.sequencer is not None and ctx.sequencer.active)
               else "Not while the Moon mosaic runs." if ctx.mosaic is not None and ctx.mosaic.active
               else f"Not while a {ctx.flat_dark.spec.kind} is recorded." if ctx.flat_dark is not None else "")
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
        if cam is not None and self._camera_key:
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
        from ...imaging.exposure_advice import fmt_ms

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
        black (Venus and Uranus differ by a factor of thousands). Not when the object has just got the settings of its
        last recording. Not with a real camera: the telescope may not point at the object yet, and on empty sky Auto
        ends at the highest gain."""
        eng, cam, scene = self.ctx.engine, self.ctx.camera, self.ctx.settings.sim_scene
        if self.ctx.sky is None or eng is None or self.locked() or (scene == self._picture_of and not connected):
            return
        self._picture_of = scene
        middle = cam.centered_roi(cam.roi.w, cam.roi.h, None, None, cam.roi.bin)
        if (middle.x, middle.y) != (cam.roi.x, cam.roi.y):  # (it follows a drifting object)
            eng.set_roi(middle)
        if not self.exposure_fixed() and not self._as_recorded:
            self._ae_start_once()
            self._ae_skip = 8  # (the next previews may still show the previous object)

    def _ae_start_once(self) -> None:
        self._ae = AutoExposure(self._ae_settings())
        self._ae_once = True
        self._ae_skip = 0
        self._ae_waits = None

    #: Auto once ended at the highest gain with nothing in the picture: (the exposure and gain it left, previews in a row that
    #: showed something since). It goes on by itself when something comes into the picture, unless these were changed meanwhile
    _ae_waits: tuple[tuple[int, int], int] | None = None

    def nothing_seen(self) -> bool:
        """Auto once found nothing in the picture and went to the highest gain. What comes into it now is white."""
        cam = self.ctx.camera
        return (self._ae_waits is not None and cam is not None
                and self._ae_waits[0] == (cam.get_control("exposure"), cam.get_control("gain")))

    def _look_out(self, f: Frame) -> None:
        """Auto once goes on when something has come into the picture."""
        setting, seen = self._ae_waits
        if not self.nothing_seen():
            self._ae_waits = None
        elif (f.exposure_us, f.gain) == setting:
            seen = seen + 1 if measure_level(f.data, f.bit_depth).found else 0
            self._ae_waits = setting, seen
            if seen >= 3:  # (one alone may be a satellite, or a hand that shook the telescope)
                self.win.log("Auto once: there is something in the picture now. It goes on")
                self._ae_start_once()

    _planet_with: tuple[int, int] | None = None  # the exposure and gain the planet was last seen with

    def run_auto_exposure(self, f: Frame) -> None:
        """Called on every preview frame (from the main window)."""
        if "object" in f.meta:
            self._planet_with = f.exposure_us, f.gain
        if self.ctx.camera is None or self._advising is not None or self.ctx.flat_dark is not None:
            return  # (nor during the exposure advice's burst, a flat and a dark: they set the exposure themselves)
        if self.ctx.engine.recording:
            return  # never change exposure or gain inside a SER file ("Auto once" waits until it ends)
        if self.ctx.mosaic is not None and self.ctx.mosaic.active:
            self._ae_once = False  # one exposure for every tile of a mosaic (the mosaic sets it itself)
            self.ae_status.setText("exposure fixed during the Moon mosaic")
            return
        active = self._ae_once or self.ae_cont.isChecked()
        if not active:
            if self._ae_waits is not None:
                self._look_out(f)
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
        hold = not self._ae_once
        there = not (hold and planet_missing(f, self._planet_with))
        ch = self._ae.step(f.data, f.bit_depth, f.exposure_us, f.gain, hold=hold, there=there)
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
        self._tell_gone(self._ae.gone)
        if self._ae.gone:
            txt = (f"<span style='color:{theme.ORANGE}'>the object is not seen any more: the exposure and gain stay as they are. "
                   "Auto once searches again</span>")
        elif not lv.found and lim == "top":
            txt = (f"<span style='color:{theme.ORANGE}'>nothing is seen in the picture, also at the highest gain. Is the "
                   "object in it, and the cap off? Auto goes on by itself when it comes into the picture</span>")
        elif lim is not None:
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
            if not lv.found and lim == "top":
                self._ae_waits = (cam.get_control("exposure"), cam.get_control("gain")), 0

    _gone_since: float | None = None  # when Continuous saw nothing any more
    _gone_told = -GONE_AGAIN_S

    def _tell_gone(self, gone: bool) -> None:
        """Continuous sees nothing any more: said once it is no passing wisp of cloud, and not for every cloud."""
        now = time.monotonic()
        if not gone:
            self._gone_since = None
        elif self._gone_since is None:
            self._gone_since = now
        elif now - self._gone_since >= GONE_AFTER_S and now - self._gone_told >= GONE_AGAIN_S:
            self._gone_told = now
            self.win.log("Auto (Continuous): the object is not seen in the picture any more. The exposure and gain stay as they "
                         "are until it is back")

    def on_tick(self) -> None:
        eng = self.ctx.engine
        self._advice_tick()
        self._note_recording()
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
        self.win.note_orientation()
        return RecordSpec(out_dir=str(resolve_out_dir(self.out_dir.text())), target=self.target.text() or "Target", tag=tag,
                          filter=self.filter_name(),
                          max_frames=max_frames or None, max_seconds=max_seconds or None,
                          debayer=self.debayer_on(), observer=s.observer,
                          telescope=telescope_text(s), aperture_mm=s.aperture_mm, focal_mm=s.effective_focal_mm,
                          body=self.body_key(), extra=self.win.clock_record_info(),
                          time_correction_s=self.win.time_correction(),
                          frame_log=self.win.sequence.frame_log.isChecked() if hasattr(self.win, "sequence")
                          else s.frame_log,
                          lookback_s=self.win.sequence.lookback.value() if hasattr(self.win, "sequence")
                          else s.lookback_s, measured=self.win.measured_lines, setup=self.win.setup_lines)

    def filter_name(self) -> str:
        """The filter in front of the camera, "" when there is none (or nobody told)."""
        name = self.filter.currentText().strip()
        return "" if name.lower() in ("none", "-") else name

    def simulated_filter(self, name: str | None) -> None:
        """The filter in front of the simulated camera; None: the camera is a real one, whose filter only the user knows."""
        if name is not None or self._simulated_filter:
            self.filter.setCurrentText("" if name in (None, "None") else name)
        self._simulated_filter = name is not None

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
