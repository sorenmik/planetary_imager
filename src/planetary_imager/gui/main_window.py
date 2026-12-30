"""Main window: device connection toolbar, live view, side tabs, status bar."""
from __future__ import annotations

import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from statistics import median

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
    QPushButton, QScrollArea, QSizePolicy, QSplitter, QToolBar, QToolButton, QVBoxLayout, QWidget,
)

from ..bodies.catalog import BODIES
from ..capture.engine import CaptureEngine
from ..capture.planet_watch import PlanetWatch, sides_cut
from ..capture.sequencer import Sequencer
from ..capture import unfinished
from ..capture.snapshot import save_snapshot
from ..config import Settings
from ..control.field import Orientation, manual_px_to_sky, north_lines
from ..hardware.camera import USB_SLOW, Camera, CameraError, sensor_text
from ..hardware.mount import Mount
from ..imaging.stack_meter import StackMeter
from .. import clock, config, notices, report, update
from . import collector, theme
from .doc_view import GUIDE
from .exposure_bar import ExposureBar
from .live_view import LiveView, Overlays
from .night import Dimmer, Night
from .object_view import ObjectView
from .record_bar import RecordBar
from .shortcuts import Shortcuts
from .tab_rows import TabRows
from .start_view import StartView
from .tabs.adc import AdcPanel
from .tabs.capture import CapturePanel
from .tabs.collimation import CollimationPanel
from .tabs.focus import FocusPanel
from .tabs.moon import MoonPanel
from .tabs.flats import FlatsPanel
from .tabs.mosaic import MosaicPanel
from .tabs.mount import MountPanel
from .tabs.sequence import SequencePanel
from .tabs.setup import SetupPanel
from .tabs.simulator import SimulatorPanel
from .widgets import copy_tips_to_labels, style, tip, wheel_scrolls_only, wide_list

log = logging.getLogger(__name__)
messages = logging.getLogger("planetary_imager.messages")  # (the message list, in the log file too)

#: the last entry of the camera and mount lists: not a device, it opens the setup window
OTHER = "__other__"
WATCH_AGAIN_S, WATCH_AGAIN_RECORDING_S = 60.0, 20.0  # that the planet has left the picture is said at most this often
MERIDIAN_OK_S = 3 * 3600.0  # "Go on" near the meridian counts for this long (the next night, ask again)
MOUNT_SITE_EVERY_S = 60.0  # how often a connected mount is asked for its site


@dataclass
class AppContext:
    settings: Settings
    sky: object | None = None
    camera: Camera | None = None
    engine: CaptureEngine | None = None
    sequencer: Sequencer | None = None
    mount: Mount | None = None
    calibration: object | None = None
    sky_angle: object | None = None  # control.field.SkyAngle of the connected mount
    lock: object | None = None
    mosaic: object | None = None
    flat_dark: object | None = None  # capture.flat_dark.FlatDarkRun while a flat or a dark is made, else None
    fake_server: object | None = None
    driver_pixel_um: float = 0.0  # the connected camera's pixel size as its driver reports it
    clock: object | None = None  # clock.ClockCheck: the computer clock's error, last measured
    jet: object | None = None  # weather.JetForecast: tonight's wind high above the site

    def no_pictures(self) -> str:
        """What to do first when something needs pictures and there are none, "" when they come."""
        if self.camera is None or self.engine is None:
            return "Connect a camera first"
        return "" if self.engine.running else "Start the preview first"

    def image_scale(self) -> float | None:
        """Arcsec per (binned) pixel of the connected camera at the effective focal length, or None."""
        if self.camera is None:
            return None
        return self.camera.pixel_scale(self.settings.effective_focal_mm)


class Bridge(QObject):
    """Hands work from background threads to the window's own thread. A thread can outlive the window (the camera
    scan, a download): what it sends then is dropped."""
    call = Signal(object)
    closed = False  # the window has closed

    def post(self, fn) -> bool:
        """Run fn() on the window's thread, soon. False: the window has closed, fn will not run."""
        if self.closed:
            return False
        try:
            self.call.emit(fn)
        except RuntimeError:  # Qt has deleted it: the program is ending
            return False
        return True


class UpdateBar(QFrame):
    """A thin bar above the live view: a newer version is out. Never in the way: no dialog, and hidden while
    recording."""

    def __init__(self, win) -> None:
        super().__init__()
        self.win = win
        style(self, "updateBar", f"background: {theme.ORANGE_TINT}; border-bottom: 1px solid {theme.ORANGE};")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 3, 6, 3)
        self.text = QLabel("")
        self.open_b = QPushButton("What's new / download")
        self.skip_b = QPushButton("Skip this version")
        self.close_b = QToolButton()
        self.close_b.setText("✕")
        self.close_b.setAccessibleName("Close")
        tip(self.text, "A newer version of Planetary Imager has been released on GitHub.")
        tip(self.open_b, "Open the release page in the browser: what is new, and the downloads for Windows and "
                         "Linux. Unpack it to a folder of its own: it finds your settings by itself, and the old "
                         "folder can then be deleted.")
        tip(self.skip_b, "No reminder for this version (the next one will be shown).")
        tip(self.close_b, "Hide until the program is started again.")
        lay.addWidget(self.text, 1)
        for w in (self.open_b, self.skip_b, self.close_b):
            lay.addWidget(w)
        self.open_b.clicked.connect(self._open)
        self.skip_b.clicked.connect(win.skip_update)
        self.close_b.clicked.connect(win.dismiss_update)
        self.hide()

    def show_release(self, version: str) -> None:
        self.text.setText(f"Planetary Imager {update.version_text(version)} is available (you have "
                          f"{update.version_text()}).")

    def _open(self) -> None:
        QDesktopServices.openUrl(QUrl(self.win.ctx.settings.update_latest_url or update.RELEASES_PAGE))


def ask_solar_filter(parent) -> bool:
    box = QMessageBox(QMessageBox.Icon.Warning, "The Sun", "Is the solar filter on?", parent=parent)
    box.setInformativeText(
        "The Sun may only be imaged through a certified solar filter over the front of the telescope, or with a "
        "telescope or wedge made for the Sun. Cover or remove the finder too.\n\nWithout it the sunlight destroys the "
        "camera, and blinds anybody who looks through the telescope.")
    yes = box.addButton("Yes, the filter is on", QMessageBox.ButtonRole.AcceptRole)
    no = box.addButton("No", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    box.setEscapeButton(no)
    box.exec()
    return box.clickedButton() is yes


def ask_near_sun(parent, distance_deg: float, what: str) -> bool:
    box = QMessageBox(QMessageBox.Icon.Warning, "The Sun", f"The Sun is only {distance_deg:.0f}° away.", parent=parent)
    box.setInformativeText(
        f"{what} moves the telescope by itself. Sunlight in the telescope destroys the camera, and blinds anybody who "
        "looks through it. If the mount changes sides of the pier on the way, it can swing right across the Sun.\n\n"
        "Go on only if you stay at the telescope and can switch the mount off at once.")
    go = box.addButton("Go on", QMessageBox.ButtonRole.AcceptRole)
    no = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    box.setEscapeButton(no)
    box.exec()
    return box.clickedButton() is go


def ask_meridian(parent, what: str, instead: str) -> bool:
    box = QMessageBox(QMessageBox.Icon.Warning, "Close to the meridian",
                      "The telescope could turn over to the other side of the pier.", parent=parent)
    box.setInformativeText(
        f"{what} moves the telescope with a GoTo, and the object is close to the meridian (its highest point, in the "
        "south or north). Some mounts use the next GoTo there, however small, to swing the telescope over to the other "
        "side of the pier. The picture is upside down afterwards.\n\nGo on only if you stay at the telescope and see to it "
        f"that no cable is caught and nothing is hit. {instead}")
    go = box.addButton("Go on", QMessageBox.ButtonRole.AcceptRole)
    no = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    box.setEscapeButton(no)
    box.exec()
    return box.clickedButton() is go


def ask_close(parent, what: str) -> bool:
    return _ask_stop(parent, "Close the program?", what, "Closing the program", "Stop and close")


def ask_disconnect(parent, what: str) -> bool:
    return _ask_stop(parent, "Disconnect the camera?", what, "Disconnecting the camera", "Stop and disconnect")


def _ask_stop(parent, title: str, what: str, doing: str, button: str) -> bool:
    box = QMessageBox(QMessageBox.Icon.Warning, title, what, parent=parent)
    box.setInformativeText(f"{doing} stops it. What is recorded so far is kept.")
    yes = box.addButton(button, QMessageBox.ButtonRole.AcceptRole)
    no = box.addButton("Go on recording", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    box.setEscapeButton(no)
    box.exec()
    return box.clickedButton() is yes


class UnfinishedBar(QFrame):
    """A thin bar above the live view: a recording was broken off, and can be finished. Hidden while recording."""

    def __init__(self, win) -> None:
        super().__init__()
        style(self, "unfinishedBar", f"background: {theme.ORANGE_TINT}; border-bottom: 1px solid {theme.ORANGE};")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 3, 6, 3)
        self.text = QLabel("")
        self.finish_b = QPushButton("Finish it")
        self.close_b = QToolButton()
        self.close_b.setText("✕")
        self.close_b.setAccessibleName("Close")
        tip(self.text, "The program or the computer stopped while it recorded. The frames were saved.")
        tip(self.finish_b, "Give the file its name, the times of its frames and its .txt file, so that every program can read it. "
                           "No frame is changed.")
        tip(self.close_b, "Hide until the program is started again.")
        lay.addWidget(self.text, 1)
        lay.addWidget(self.finish_b)
        lay.addWidget(self.close_b)
        self.finish_b.clicked.connect(win.finish_unfinished)
        self.close_b.clicked.connect(win.dismiss_unfinished)
        self.hide()

    def show_found(self, found: list[unfinished.Unfinished]) -> None:
        u, n = found[-1], len(found)
        which = f"{u.target}, {datetime.fromtimestamp(u.start, timezone.utc):%Y-%m-%d %H:%M} UTC, {u.frames:,} frames"
        self.text.setText(f"A recording was broken off: {which}" if n == 1 else
                          f"{n} recordings were broken off, the last one: {which}")
        self.finish_b.setText("Finish it" if n == 1 else "Finish them")


class DetachedPanel(QWidget):
    """A side tab shown in its own window. Its "Put back" button, or closing the window, puts the tab back. (The button,
    because on Linux the window may have no X: under GNOME on Wayland Qt draws the title bar, and leaves the X out when it
    cannot read GNOME's setting for it.)"""

    def __init__(self, parent: QWidget, title: str, content: QWidget, on_close) -> None:
        # Qt.Tool: stays above the main window and is not a separate taskbar entry; the keyboard shortcuts work in it
        super().__init__(parent, Qt.WindowType.Tool)
        self.setWindowTitle(f"{title} — Planetary Imager")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(content)
        content.show()
        self.back = QToolButton()
        self.back.setText("⇲ Put back")
        self.back.setAccessibleName("Put the tab back")
        tip(self.back, "Close this window and put its tab back in the main window.")
        self.back.clicked.connect(self.close)
        top = QHBoxLayout()
        top.setContentsMargins(4, 2, 4, 2)
        top.addStretch(1)
        top.addWidget(self.back)
        lay.insertLayout(0, top)  # (added after the content: the keyboard goes to the content first)
        self._on_close = on_close

    def closeEvent(self, e) -> None:  # noqa: N802
        self._on_close()  # takes the content back into the tabs before this window is deleted
        super().closeEvent(e)


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings, mode: str | None = None) -> None:
        """mode: None (manual), "sim" (simulated camera + mount, auto-connect) or
        "hardware" (the first real camera auto-connected; a real mount kind preselected, OnStep if it was the
        simulator)."""
        super().__init__()
        collector.only_on_this_thread()
        self.setWindowTitle(f"Planetary Imager {update.version_text()}" + (" — SIMULATION" if mode == "sim" else ""))
        if mode == "sim":
            settings.camera_choice = "sim:ASI178MC"
            settings.mount_choice = "Simulator"
        elif mode == "hardware" and settings.mount_choice == "Simulator":
            settings.mount_choice = "OnStep"
        self.resize(1500, 950)
        self.ctx = AppContext(settings)
        self.bridge = Bridge()
        self.bridge.call.connect(lambda fn: fn())

        # toolbar ---------------------------------------------------------------
        tb = QToolBar("Devices")
        tb.setMovable(False)
        self.addToolBar(tb)
        self.cam_combo = QComboBox()
        self.cam_combo.setMinimumWidth(190)
        self._cam_refs: dict = {}  # combo item data (CameraRef.key) -> CameraRef
        self._scan_token = 0  # the camera scan running in the background (its number), see _fill_cameras
        self._after_scan: list = []  # called (on the GUI thread) when that scan is done
        self._fill_cameras(announce=False)
        self.cam_btn = QPushButton("Connect camera")
        self.cam_btn.setCheckable(True)
        self.mount_combo = QComboBox()
        self.mount_combo.setMinimumWidth(150)
        self._found_mounts: list = []  # what the toolbar's ⟳ found (detect.Found)
        self._finding_mounts = False
        self._mount_index = 0  # the list's entry before "Other mount…" was picked
        self._fill_mounts()
        self.mount_find_btn = QPushButton("⟳")
        self.mount_find_btn.setAccessibleName("Find mounts")
        self.mount_find_btn.clicked.connect(self.find_mounts)
        self.mount_setup_btn = QPushButton("⚙")
        self.mount_setup_btn.setAccessibleName("Mount setup")
        self.mount_btn = QPushButton("Connect mount")
        self.mount_btn.setCheckable(True)
        self._mount_connecting = None  # the connect running in the background (a token), None when none
        self._mount_site: tuple | None = None  # (mount, its Site or None, when it was asked): see read_mount_site
        self._failed_box: QMessageBox | None = None  # see recording_failed
        self._maps_thread: threading.Thread | None = None  # see ensure_lunar_maps
        self._was_silent = False  # the camera sent no pictures at the last look
        self.preview_btn = QPushButton("▶ Preview")
        self.preview_btn.setCheckable(True)
        self.rec_btn = QPushButton("● Record")
        self.rec_btn.setCheckable(True)
        self.rec_btn.setStyleSheet(theme.record_button_stylesheet())
        self.rec_btn.setMinimumWidth(self.rec_btn.sizeHint().width() + 8)  # (it does not jump when it says Stop)
        refresh = QPushButton("⟳")
        refresh.setAccessibleName("Rescan cameras")
        refresh.clicked.connect(lambda: self._fill_cameras(announce=True))
        self.cam_setup_btn = QPushButton("⚙")
        self.cam_setup_btn.setAccessibleName("Camera setup")
        self.cam_setup_btn.clicked.connect(self.camera_setup)
        tip(self.cam_setup_btn, "Camera setup: what each kind of camera needs (the maker's library, the INDI and "
                                "Alpaca servers, the ASCOM drivers), and 'Find my camera'.")
        tip(self.cam_combo, "The camera to use: the cameras found and the simulated ones ('Simulator …', no "
                            "hardware needed). 'Other camera…' opens Camera setup for a camera not in the list.")
        tip(refresh, "Look for cameras again (e.g. after plugging one in).")
        tip(self.cam_btn, "Connect or disconnect the selected camera.")
        tip(self.mount_combo, "The mount to use: None (no mount control), the simulated one, the mounts set up and "
                              "the ones ⟳ found. 'Other mount…' opens Mount setup for a mount not in the list.")
        tip(self.mount_find_btn, "Look for mounts: on the USB/serial ports, the mounts' own WiFi, Alpaca and INDI "
                                 "(it asks each device who it is; a few seconds). The mounts found join the list.")
        tip(self.mount_setup_btn, "Mount setup: the kind of mount and its port, address or driver, and 'Find my "
                                  "mount'.")
        tip(self.mount_btn, "Connect or disconnect the selected mount.")
        tip(self.preview_btn, "Start or stop the live image from the camera.\nKey: P")

        self.help_btn = QPushButton("Help")
        self.help_btn.clicked.connect(lambda: self.toggle_help())
        self._help = None  # its window, once it has been opened
        self._planet_watch = PlanetWatch()
        self._scale_timer = QTimer(self)
        self._scale_timer.setSingleShot(True)
        self._scale_timer.setInterval(1000)
        self._scale_timer.timeout.connect(self._tell_scale)
        self._watch_told: dict[str, float] = {}  # "cut" | "gone" -> when it was last said
        tip(self.help_btn, "The user guide, the keyboard shortcuts (F1) and how the program works inside; the version, the "
                           "licence, and the credits (the camera makers' SDKs included, the data and the libraries it "
                           "uses).")
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        for w in (QLabel(" Camera "), self.cam_combo, refresh, self.cam_setup_btn, self.cam_btn, QLabel("   Mount "),
                  self.mount_combo, self.mount_find_btn, self.mount_setup_btn, self.mount_btn, QLabel("   "),
                  self.preview_btn, self.rec_btn, spacer, self.help_btn):
            tb.addWidget(w)
        ext = tb.findChild(QToolButton, "qt_toolbar_ext_button")
        if ext is not None:  # "»" shown when the window is too narrow for the toolbar
            tip(ext, "Show the toolbar buttons that do not fit in the window.")
        self.cam_btn.toggled.connect(self.toggle_camera)
        self.mount_btn.toggled.connect(self.toggle_mount)
        self.mount_setup_btn.clicked.connect(self.mount_setup)
        self.mount_combo.currentIndexChanged.connect(self._mount_selected)
        self.cam_combo.currentIndexChanged.connect(self._camera_selected)
        self._mount_tooltip()
        self.preview_btn.toggled.connect(self.toggle_preview)
        self.rec_btn.clicked.connect(self.toggle_record)

        # centre ------------------------------------------------------------------
        self.logbox = QPlainTextEdit()  # (before the tabs: one may have something to say while it is built)
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(500)
        self.view = LiveView()
        vz = self.ctx.settings.view_zoom
        try:
            self.view.zoom = "fit" if vz == "fit" else min(6400.0, max(1.0, float(vz)))
        except (TypeError, ValueError):
            self.view.zoom = "fit"
        self.view.zoom_changed = lambda z: setattr(self.ctx.settings, "view_zoom", z)
        self.view.clicked.connect(self._clicked)
        self.view.right_clicked.connect(self._right_clicked)
        self.capture = CapturePanel(self)
        self.exposure_bar = ExposureBar(self.capture)  # (under the live view, for every tab)
        self.sequence = SequencePanel(self)
        self.focus = FocusPanel(self)
        self.adc = AdcPanel(self)
        self.mount_panel = MountPanel(self)
        self.moon = MoonPanel(self)
        self.mosaic = MosaicPanel(self)
        self.flats = FlatsPanel(self)
        self.mount_panel.update_track_mode()
        self.collimation = CollimationPanel(self)
        self.setup = SetupPanel(self)
        self.simulator = SimulatorPanel(self)
        # The capture panel comes first: on connect it applies the ROI before the others see the camera.
        self.panels = [self.capture, self.sequence, self.mount_panel, self.moon, self.mosaic, self.flats, self.focus,
                       self.adc, self.collimation, self.setup, self.simulator]
        # the tabs, each row in the order of a night. Top: set up and adjust the equipment (or the simulated one);
        # bottom: take pictures, what is only for the Moon, and last what few need
        self.tab_rows = [[self.setup, self.mount_panel, self.collimation, self.focus, self.adc, self.simulator],
                         [self.capture, self.sequence, self.moon, self.mosaic, self.flats]]
        self.tab_order = [p for row in self.tab_rows for p in row]
        # detaching tabs: double-click a tab, right-click → Detach, or the ⇱ button at the end of the tabs
        det = QToolButton()
        det.setText("⇱")
        det.setAccessibleName("Detach tab")
        tip(det, "Open the current tab in its own window, so it stays visible while you use another tab.\n"
                 "“Put back” in that window puts the tab back.")
        det.clicked.connect(lambda: self.detach_panel(self._panel_at(self.tabs.currentIndex())))
        self.tabs = TabRows(len(self.tab_rows), det)
        self.tabs.double_clicked.connect(lambda i: self.detach_panel(self._panel_at(i)))
        self.tabs.menu_wanted.connect(self._tab_menu)
        self._scroll: dict = {}  # panel -> its scroll area (the page in the tab widget / detached window)
        self._detached: dict = {}  # panel -> DetachedPanel window
        for p in self.tab_order:
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setWidget(p)
            self._scroll[p] = sc
            self._insert_tab(p)
            copy_tips_to_labels(p)
            theme.caps_group_titles(p)
            wheel_scrolls_only(p)
        self.tabs.setCurrentWidget(self._scroll[self.capture])
        # the object comes first in the toolbar: the first choice of the night, and much follows from it
        before = tb.actions()[0]
        tb.insertWidget(before, QLabel(" Object "))
        tb.insertWidget(before, self.capture.body)
        self.sequence.show_plan()  # (what Record will do, in its tooltip)
        self.object_view = ObjectView(self.view, self)  # the inset in the live view's top right corner
        self.object_view_changed()
        self.start_view = StartView(self.view, self.object_view, self.start_simulator, self.connect_my_camera,
                                    self.camera_setup, lambda: self.show_help(GUIDE))
        tip(self.view, "Live image from the camera.\nClick: pick a lunar feature for lock-on.\n"
                       "Mouse wheel: zoom around the pointer, in steps from 12.5 % to 1600 % and Fit (100 % = "
                       "one camera pixel per screen pixel). Drag: move the image when it is larger than the "
                       "view. Double-click: Fit ↔ 100 %. Keys: + and − zoom, Z is Fit ↔ 100 %.\n"
                       "Bottom right: the zoom and how much sky one screen pixel shows.\n"
                       "The legend in the corner explains the markers (turn it off on the Capture tab).")
        tip(self.logbox, "Messages: connections, saved files, warnings and errors.")
        left = QSplitter(Qt.Orientation.Vertical)
        self.record_bar = RecordBar(self)
        self.snapshot_b = QPushButton("Snapshot")
        self.snapshot_b.setFixedHeight(self.record_bar.height())
        self.snapshot_b.clicked.connect(self.snapshot)
        self.snapshot_b.hide()  # (it comes and goes with the bar)
        tip(self.snapshot_b, "Save the picture as a PNG file in the output folder, also while recording. It has the camera's own "
                             "data, 8 or 16 bits, in colour from a colour camera: stretch, gamma and night mode are not in "
                             "it.\nKey: S")
        self._snapshots = ThreadPoolExecutor(1, "snapshot")  # (one after the other: each finds a name of its own)
        picture = QWidget()
        pl = QVBoxLayout(picture)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(0)
        pl.addWidget(self.view, 1)
        pl.addWidget(self.exposure_bar)
        under = QHBoxLayout()
        under.setSpacing(0)
        under.addWidget(self.record_bar, 1)
        under.addWidget(self.snapshot_b)
        pl.addLayout(under)
        left.addWidget(picture)
        left.addWidget(self.logbox)
        left.setSizes([850, 75])
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(self.tabs)
        split.setSizes([1000, 480])  # replaced on first show by _fit_tabs_width
        split.setStretchFactor(0, 1)  # when the window grows (e.g. maximizing), the live view gets the room
        split.setStretchFactor(1, 0)
        central = QWidget()
        cl = QVBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        self.update_bar = UpdateBar(self)
        cl.addWidget(self.update_bar)
        self.unfinished_bar = UnfinishedBar(self)
        cl.addWidget(self.unfinished_bar)
        cl.addWidget(split, 1)
        self.setCentralWidget(central)
        self._split = split
        self._tabs_fitted = False
        self._tabs_dragged = False  # the user has given the side pane a width: keep it
        split.splitterMoved.connect(lambda *_: setattr(self, "_tabs_dragged", True))

        # status bar ----------------------------------------------------------------
        self.st_fps = QLabel("–")
        self.st_rec = QLabel("")
        self.st_lock = QLabel("")
        self.st_clock = QLabel("")
        style(self.st_clock, "clockWarning", f"color: {theme.ORANGE};")
        self.st_clock.setVisible(False)
        tip(self.st_clock, "The computer's clock is wrong by this much (checked against an internet time server). "
                           "WinJUPOS combines and derotates captures by their times: synchronise the clock, or "
                           "let the app correct the recording times (Setup tab, Computer clock).")
        tip(self.st_fps, "Camera frame rate, image size, frames received and frames dropped.")
        tip(self.st_rec, "Recording progress: frames, seconds and how full the write buffer is "
                         "(if it stays high, the disk is too slow).")
        tip(self.st_lock, "Lock-on state.")
        self.st_seeing = QLabel("")
        tip(self.st_seeing, "Seeing (at 500 nm) from how the planet's image moves: Sequence tab.")
        self.report_b = QPushButton("Report a problem")
        self.report_b.setFlat(True)
        tip(self.report_b, "Something wrong, missing or confusing? Opens a text with what the program knows (version, "
                           "camera, the last messages), for GitHub or the forum. You can change it, and nothing is "
                           "sent by itself.")
        self.report_b.clicked.connect(self.report_problem)
        self.night = Night(self.view)
        self.dimmer = Dimmer(self.view, settings)
        self.night_b = QPushButton("Night mode")
        self.night_b.setCheckable(True)
        tip(self.night_b, "Everything but the live picture in red, so that your eyes stay used to the dark; the picture is "
                          "dimmed.\nKey: N")
        self.night_b.toggled.connect(self.set_night)
        for w in (self.st_clock, self.st_fps, self.st_rec, self.st_seeing, self.st_lock, self.night_b, self.report_b):
            self.statusBar().addPermanentWidget(w)

        self.shortcuts = Shortcuts(self)
        self._last_seq = -1
        self._applied_scale: float | None = None  # image scale of the last apply_optics (bin 1)
        self._last_analysis = 0.0
        self._last_preview = 0.0
        # the stack's S/N (imaging.stack_meter), for the bar under the live view: fed from the preview of a recording
        self.stack_meter = StackMeter()
        self._meter_key: float | None = None  # the recording it measures (its start)
        self._orientation: Orientation | None = None  # how the sky lies on the picture (note_orientation)
        self._flip_told: float | None = None  # the meridian flip during a recording that was told last
        self._meter_t = 0.0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._frame_tick)
        self.timer.start(30)
        self.slow = QTimer(self)
        self.slow.timeout.connect(self._slow_tick)
        self.slow.start(500)
        self.log("Ready. Start with one of the two buttons, or choose a camera at the top and press Connect camera.")
        self.capture.check_out_dir()
        report.on_error = lambda what: self.bridge.post(lambda: self._internal_error(what))
        notices.show_with(self.log_threadsafe)
        config.check_saving()
        if report.crashed_last_time():
            self.log("⚠ The program stopped unexpectedly the last time. Please report it: \"Report a problem\", at the "
                     "bottom right (the cause is filled in).")
        self._update_thread: threading.Thread | None = None
        self._update_dismissed = False
        self._unfinished: list[unfinished.Unfinished] = []
        QTimer.singleShot(3000, self.look_for_unfinished)
        self._grs_thread: threading.Thread | None = None
        from ..bodies.grs_online import RETRY_S

        self._grs_last_try = time.time() - RETRY_S + 6.0  # the first try a few seconds after the start
        self._clock_thread: threading.Thread | None = None
        self._clock_last_try = time.time() - clock.RETRY_S + 3.0  # the first check a few seconds after the start
        self._jet_thread: threading.Thread | None = None
        self._jet_last_try = 0.0
        age = time.time() - settings.update_checked_at
        if settings.check_updates and not 0 <= age < update.CHECK_EVERY_S:
            QTimer.singleShot(5000, self.check_for_update)  # (after the start: the camera comes first)
        if mode is not None:
            QTimer.singleShot(0, lambda: self._autostart(mode))
        self.night_b.setChecked(settings.night_mode)

    def _autostart(self, mode: str) -> None:
        if mode == "hardware":
            if self._scan_token and self._scanning:  # the cameras are still being looked for
                self._after_scan.append(lambda: self._autostart(mode))
                return
            from ..hardware.cameras.registry import BACKENDS

            real = [i for i in range(self.cam_combo.count())
                    if (r := self._cam_refs.get(self.cam_combo.itemData(i))) is not None and r.backend != "sim"
                    and BACKENDS[r.backend].native]
            if not real:
                QMessageBox.warning(self, "Hardware mode", "No camera found (is it plugged in, and is the maker's "
                                    "driver installed?). Pick a camera manually.")
                return
            if self.cam_combo.currentIndex() not in real:  # (else it is the one used the last time)
                self.cam_combo.setCurrentIndex(real[0])
            self.cam_btn.setChecked(True)
            self.log(f"Hardware mode: mount preselected as '{self.mount_combo.currentText()}' — "
                     "check it (⟳ looks for mounts, ⚙ sets one up), then press Connect mount.")
        else:
            self.start_simulator()

    # ------------------------------------------------------------------ the start screen's two buttons
    def start_simulator(self) -> None:
        """Connect a simulated camera and mount."""
        ref = self._cam_refs.get(self.cam_combo.currentData())
        if ref is None or ref.backend != "sim":
            self.select_camera("sim:ASI178MC")
        self.cam_btn.setChecked(True)
        if self.ctx.camera is None:
            return
        if self.ctx.mount is None:
            self.mount_combo.setCurrentIndex(self.mount_combo.findData("Simulator"))
            self.mount_btn.setChecked(True)
        self.log("This is the simulator. The image starts out of focus, as on a real night: the Focus tab shows how "
                 "sharp it is, and the Simulator tab has the focuser, the seeing and the wind.")

    def connect_my_camera(self) -> None:
        """Look for cameras, then connect the one there is."""
        self.start_view.say("Looking for cameras …")
        self._after_scan.append(self._connect_found_camera)
        self._fill_cameras(announce=True)

    def _connect_found_camera(self) -> None:
        from ..hardware.cameras import registry

        if self.ctx.camera is not None:
            return
        found = [r for r in self._last_scan if r.backend != "sim"]
        if not found:
            self.start_view.say("No camera found. Is it plugged in, and is the maker's driver installed? Then try again.",
                                setup=True)
            return
        s = self.ctx.settings
        mine = registry.remembered(found, s.camera_choice, s.camera_model)  # (the one used the last time)
        if len(found) > 1 and len(mine) != 1:
            self.start_view.say(f"{len(found)} cameras found: choose yours in the list at the top, then press Connect "
                                "camera.")
            self.cam_combo.showPopup()
            return
        self.start_view.say("")
        self.select_camera((mine if len(found) > 1 else found)[0].key)
        self.cam_btn.setChecked(True)
        if self.ctx.camera is not None and self.ctx.mount is None:
            self.log("A mount too? Press ⟳ next to the mount list: it looks for yours.")

    # ------------------------------------------------------------------ new versions
    def check_for_update(self, manual: bool = False) -> None:
        """Ask GitHub, in a thread, whether a newer version has been released."""
        if self._update_thread is not None and self._update_thread.is_alive():
            return
        if not manual and not self.ctx.settings.check_updates:
            return

        def run() -> None:
            try:
                rel, err = update.latest_release(), None
            except Exception as e:  # noqa: BLE001  (offline, GitHub down, a proxy ...)
                rel, err = None, e
            self.bridge.post(lambda: self._update_answer(rel, err, manual))

        self.setup.show_update_state("asking GitHub …")
        self._update_thread = threading.Thread(target=run, name="update-check", daemon=True)
        self._update_thread.start()

    def _update_answer(self, rel, err, manual: bool) -> None:
        s = self.ctx.settings
        if err is not None:
            log.info("update check failed: %s", err)
            if manual:
                self.log(f"Could not reach GitHub to look for a new version ({err}).")
            self.setup.show_update_state("could not reach GitHub")
            return
        s.update_checked_at = time.time()
        s.update_latest = rel.version if rel is not None else ""
        s.update_latest_url = rel.url if rel is not None else ""
        if manual:
            if rel is not None and update.is_newer(rel.version):
                self.log(f"Planetary Imager {update.version_text(rel.version)} is available (you have "
                         f"{update.version_text()}): {rel.url}")
                self._update_dismissed = False
                if s.update_skip == rel.version:
                    s.update_skip = ""  # asked for it: show it again
            elif rel is None:
                self.log(f"No version has been released yet. You have {update.version_text()}.")
            else:
                self.log(f"You have the newest version ({update.version_text()}).")
        self.setup.show_update_state()
        self._show_update_bar()

    def update_available(self) -> str | None:
        """The newer version to tell the user about, or None."""
        s = self.ctx.settings
        if s.check_updates and update.is_newer(s.update_latest) and s.update_latest != s.update_skip:
            return s.update_latest
        return None

    def _show_update_bar(self) -> None:
        """Show the bar when a newer version is out, but not while recording or running a mosaic."""
        v = None if self._update_dismissed else self.update_available()
        busy = self.busy()
        if v is not None and not busy:
            self.update_bar.show_release(v)
        self.update_bar.setVisible(v is not None and not busy)

    def skip_update(self) -> None:
        self.ctx.settings.update_skip = self.ctx.settings.update_latest
        self._show_update_bar()

    def dismiss_update(self) -> None:
        self._update_dismissed = True
        self._show_update_bar()

    # ------------------------------------------------------------------ recordings that were broken off
    def look_for_unfinished(self) -> None:
        out_dir = config.resolve_out_dir(self.capture.out_dir.text())

        def look() -> None:
            try:
                found, more = unfinished.find(out_dir)
            except OSError:  # (the drive is not connected)
                return
            self.bridge.post(lambda: self._unfinished_found(found, more))

        threading.Thread(target=look, name="unfinished", daemon=True).start()

    def _unfinished_found(self, found: list[unfinished.Unfinished], more: bool) -> None:
        self._unfinished = found
        self._show_unfinished_bar()
        if more:  # (perhaps from a moment ago: the program was started again at once)
            QTimer.singleShot(int(1000 * unfinished.RESTED_S), self.look_for_unfinished)

    def _show_unfinished_bar(self) -> None:
        wanted = bool(self._unfinished) and not self.busy()
        if wanted:
            self.unfinished_bar.show_found(self._unfinished)
        self.unfinished_bar.setVisible(wanted)

    def dismiss_unfinished(self) -> None:
        self._unfinished = []
        self._show_unfinished_bar()

    def finish_unfinished(self) -> None:
        those, self._unfinished = self._unfinished, []
        self._show_unfinished_bar()

        def work() -> None:
            for u in those:
                try:
                    done = unfinished.finish(u.path)
                except (OSError, ValueError) as e:
                    log.warning("finishing %s", u.path, exc_info=True)
                    self.log_threadsafe(f"⚠ The recording {u.path.name} could not be finished: {e}")
                else:
                    self.log_threadsafe(f"Finished the recording that was broken off: {done} ({u.frames:,} frames)")

        threading.Thread(target=work, name="unfinished", daemon=True).start()

    # ------------------------------------------------------------------ the computer's clock
    def _maybe_check_clock(self) -> None:
        s = self.ctx.settings
        if not s.clock_check or (self._clock_thread is not None and self._clock_thread.is_alive()):
            return
        c = self.ctx.clock
        wait = clock.CHECK_EVERY_S if c is not None and c.checked_at >= self._clock_last_try else clock.RETRY_S
        if time.time() - self._clock_last_try >= wait:
            self.check_clock()

    def check_clock(self, manual: bool = False) -> None:
        """Measure the computer clock's error against an internet time server, in a thread."""
        if self._clock_thread is not None and self._clock_thread.is_alive():
            return
        self._clock_last_try = time.time()

        def run() -> None:
            try:
                res, err = clock.check(), None
            except Exception as e:  # noqa: BLE001  (offline, UDP blocked by a firewall ...)
                res, err = None, e
            self.bridge.post(lambda: self._clock_answer(res, err, manual))

        self.setup.show_clock_state("asking an internet time server …")
        self._clock_thread = threading.Thread(target=run, name="clock-check", daemon=True)
        self._clock_thread.start()

    def _clock_answer(self, res, err, manual: bool) -> None:
        if err is not None:
            log.info("clock check failed: %s", err)
            if manual:
                self.log(f"Could not reach an internet time server to check the clock ({err}).")
            self.setup.show_clock_state()
            return
        before = self.ctx.clock
        self.ctx.clock = res
        self.setup.show_clock_state()
        self.show_clock_warning()
        if res.is_off:
            if manual or before is None or not before.is_off:
                fix = ("the recording times are corrected by it (Setup tab)" if self.ctx.settings.clock_correct
                       else "synchronise it (Windows: Settings → Time & language → Date & time → Sync now; Linux: "
                            "timedatectl set-ntp true), or let the app correct the recording times (Setup tab)")
                self.log(f"⚠ The computer's clock is {res.text()} ({res.server}). WinJUPOS combines and derotates "
                         f"captures by their times: {fix}.")
        elif manual or before is None:
            self.log(f"Computer clock: {res.text()} ({res.server}).")

    def show_clock_warning(self) -> None:
        c = self.ctx.clock
        txt = ""
        if self.ctx.settings.clock_check and c is not None and c.is_off:
            txt = f"⚠ clock {c.text()}" + (" (times corrected)" if self.ctx.settings.clock_correct else "") + "  "
        self.st_clock.setText(txt)
        self.st_clock.setVisible(bool(txt))

    def time_correction(self) -> float:
        """Seconds to add to the recordings' times: the clock's error with the sign turned, when asked for. For the simulated
        camera, what leads to the simulated date too: the planet has the size and the turn that it has then."""
        c = self.ctx.clock
        return self._simulated_s() - (c.error_s if self.ctx.settings.clock_correct and c is not None else 0.0)

    def _simulated_s(self) -> float:
        """How far the simulated date is from now, in seconds; 0 with a real camera."""
        off = self.ctx.sky.time_offset.total_seconds() if self.ctx.sky is not None else 0.0
        return off if abs(off) > 1.0 else 0.0

    def clock_record_info(self) -> dict:
        """The clock's error for the recordings' .txt files."""
        c, simulated = self.ctx.clock, {"SimulatedDate": "yes"} if self._simulated_s() else {}
        if c is None:
            return {"ClockError_s": "not checked", **simulated}
        when = datetime.fromtimestamp(c.checked_at, timezone.utc).isoformat(timespec="seconds")
        return {**simulated, "ClockError_s": f"{c.error_s:+.3f}", "ClockChecked_UTC": when, "ClockServer": c.server}

    # ------------------------------------------------------------------ logging
    def log(self, msg: str) -> None:
        self.logbox.appendPlainText(time.strftime("%H:%M:%S  ") + msg)
        messages.info("%s", msg)

    def log_threadsafe(self, msg: str) -> None:
        self.bridge.post(lambda: self.log(msg))

    # ------------------------------------------------------------------ devices
    _scanning = False
    _last_scan: list = []  # the real cameras the last scan found
    _cam_wanted = ""  # the key of the camera used the last time, until a scan finds it or another one is picked

    def _fill_cameras(self, announce: bool = False) -> None:
        """The simulated cameras at once, then the real ones from a scan in the background (some makers' SDKs
        take a few seconds). announce: say in the log what was found and which makers' libraries are missing."""
        from ..hardware.cameras import registry

        s = self.ctx.settings
        cur = self._cam_wanted or self.cam_combo.currentData() or s.camera_choice
        sims = registry.scan(s, ["sim"]).cameras
        self._set_camera_items(sims, cur)  # (a real camera is not among them: it stays wanted)
        self._scan_token += 1
        token = self._scan_token
        self._scanning = True
        # the connected camera's own SDK is not asked again (some, QHY's, do not like a scan while a camera
        # streams): its cameras from the last scan stay in the list
        busy = None
        if self.ctx.camera is not None:
            ref = self._cam_refs.get(self.cam_combo.currentData())
            busy = ref.backend if ref is not None else None
        kept = [r for r in self._last_scan if r.backend == busy]
        others = [b.key for b in registry.backends() if b.key not in ("sim", busy)]

        def run() -> None:
            res = registry.scan(s, others)
            res.cameras = kept + res.cameras
            self.bridge.post(lambda: self._scan_done(token, sims, res, announce))

        threading.Thread(target=run, daemon=True, name="camera-scan").start()

    def _scan_done(self, token: int, sims: list, res, announce: bool) -> None:
        if token != self._scan_token:  # an older scan: a newer one is running
            return
        self._scanning = False
        self._last_scan = res.cameras
        self._set_camera_items(sims + res.cameras, self._cam_wanted or self.cam_combo.currentData()
                               or self.ctx.settings.camera_choice)
        log.info("cameras found: %s; not available: %s", [c.key for c in res.cameras], res.problems)
        if announce:
            from ..hardware.cameras.registry import BACKENDS, label

            names = ", ".join(label(c) for c in res.cameras) or "none"
            self.log(f"Cameras found: {names}")
            from ..hardware import sdk_store

            # the makers whose library comes with the app on this platform (not every maker's on every platform)
            bundled = {a.vendor for a in sdk_store.assets(platform=sdk_store.platform_tag() or "")}
            missing = {k for k, why in res.problems.items()
                       if BACKENDS[k].native and "library" in why and "not found" in why}
            ours = sorted({BACKENDS[k].label for k in missing if BACKENDS[k].sdk in bundled})
            if ours:
                self.log("Missing camera libraries that come with the app: " + ", ".join(ours)
                         + " (from source: run scripts/fetch_sdks.py)")
            if missing - {k for k in missing if BACKENDS[k].sdk in bundled}:
                self.log("Cameras of other makers (Player One, QHY, SVBONY, Altair, Omegon and the other ToupTek-made "
                         "brands) need the maker's own software installed, or its library chosen with ⚙ (Camera setup).")
        todo, self._after_scan = self._after_scan, []
        for fn in todo:
            fn()

    def _set_camera_items(self, refs: list, cur: str) -> None:
        from ..hardware.cameras.registry import label

        self.cam_combo.blockSignals(True)
        self.cam_combo.clear()
        self._cam_refs = {}
        seen: dict[str, int] = {}
        for r in refs:
            text = label(r)
            seen[text] = seen.get(text, 0) + 1
            if seen[text] > 1:  # two cameras of the same model
                text += f" ({seen[text]})"
            key = r.key if r.key not in self._cam_refs else f"{r.key}#{seen[label(r)]}"
            self._cam_refs[key] = r
            self.cam_combo.addItem(text, key)
        self.cam_combo.addItem("Other camera…", OTHER)
        wide_list(self.cam_combo)
        idx = self._camera_item(cur)
        if idx >= 0:
            self.cam_combo.setCurrentIndex(idx)
        self._cam_wanted = "" if idx >= 0 else cur
        self._cam_index = self.cam_combo.currentIndex()
        self.cam_combo.blockSignals(False)

    def _camera_item(self, key: str) -> int:
        """Where the camera saved as `key` is in the list (-1: it is not there)."""
        from ..hardware.cameras import registry

        idx = self.cam_combo.findData(key)
        if idx < 0:  # by model: older settings, or the camera's serial is not known before it is opened
            s = self.ctx.settings
            mine = registry.remembered(list(self._cam_refs.values()), key,
                                       s.camera_model if key == s.camera_choice else "")
            idx = next((i for i in range(self.cam_combo.count())
                        if self._cam_refs.get(self.cam_combo.itemData(i)) in mine), -1)
        return idx

    def _camera_selected(self, index: int) -> None:
        if self.cam_combo.itemData(index) == OTHER:  # not a camera: Camera setup, and the list stays as it was
            self.cam_combo.blockSignals(True)
            self.cam_combo.setCurrentIndex(self._cam_index)
            self.cam_combo.blockSignals(False)
            QTimer.singleShot(0, self.camera_setup)
            return
        self._cam_index = index
        self._cam_wanted = ""

    # ------------------------------------------------------------------ problems
    def report_problem(self) -> None:
        """The text of a problem report, to edit and post (report_dialog)."""
        from .report_dialog import ReportDialog

        last = self.logbox.toPlainText().splitlines()[-40:]
        ReportDialog(self, self.report_facts(), last).exec()

    def report_facts(self) -> list[str]:
        """What a problem report says about the equipment and the settings. Never the site or the observer."""
        ctx, s = self.ctx, self.ctx.settings
        cam, eng, mount = ctx.camera, ctx.engine, ctx.mount
        scr = self.screen()
        out = [f"Screen {scr.size().width()}×{scr.size().height()} at {scr.devicePixelRatio() * 100:.0f} %, window "
               f"{self.width()}×{self.height()}, tab {self.tabs.tabText(self.tabs.currentIndex())}"]
        if cam is None:
            out.append("Camera: none")
        else:
            r = cam.roi
            line = f"Camera: {cam.info.name}, {r.w}×{r.h} bin {r.bin}, {cam.bit_depth} bit"
            try:
                line += f", {cam.get_control('exposure') / 1000:g} ms, gain {cam.get_control('gain')}"
            except Exception:  # noqa: BLE001  (a camera without gain, or one that no longer answers)
                pass
            out.append(line + (f", {eng.fps:.0f} fps, dropped {cam.dropped_frames()}" if eng is not None and eng.running
                               else ", preview off"))
        out.append("Mount: " + ("none" if mount is None else s.mount_choice))
        out.append(f"Telescope: {s.focal_mm:g} mm × {s.barlow:g}, aperture {s.aperture_mm:g} mm")
        out.append(f"Object: {self.capture.body.currentText()}, {self.capture.object_type()}")
        return out

    def _internal_error(self, what: str) -> None:
        """An error inside the program: say so once (the details are in the log file)."""
        self.log(f"⚠ Something went wrong inside the program ({what}). Please report it: \"Report a problem\", at the "
                 "bottom right.")

    def set_night(self, on: bool) -> None:
        self.ctx.settings.night_mode = on
        self.view.night = on
        self.view.update()
        self.night.set(on)
        self.dimmer.pop_up()

    def show_help(self, page: str = "") -> None:
        """Open the Help window: the user guide, the keyboard shortcuts, design.md, and about the program. It stays open
        beside the work, like a detached tab: the keyboard stays where it is, and the shortcuts go on working. It opens on
        the monitor the program is on. page: see AboutDialog.open; "": as it was left, at first the user guide."""
        from .about_dialog import AboutDialog

        if self._help is None:
            self._help = AboutDialog(self, self.ctx.settings)
            self._put_beside(self._help)
        elif not self._help.isVisible():
            self._help.fill(self.ctx.settings)
            if not self.screen().geometry().contains(self._help.frameGeometry().center()):
                self._put_beside(self._help)  # (the program is on another monitor now)
        if page:
            self._help.open(page)
        self._help.show()

    def toggle_help(self, page: str = "") -> None:
        """Open the Help window (at a page), or close it: with a page only when it shows that one."""
        if self._help is not None and (self._help.shows(page) if page else self._help.isVisible()):
            self._help.close()
        else:
            self.show_help(page)

    def _put_beside(self, win: QWidget) -> None:
        """At the main window's right edge, not on top of the live view: on the same monitor, and wholly on it. (A monitor to
        the left of the main one, or above it, has negative coordinates.)"""
        g, room = self.frameGeometry(), self.screen().availableGeometry().adjusted(0, 0, -16, -40)  # (less its frame)
        win.setScreen(self.screen())
        win.resize(win.size().boundedTo(room.size()))
        win.move(max(room.left(), min(g.right() - win.width() - 20, room.right() - win.width())),
                 max(room.top(), min(g.top() + 80, room.bottom() - win.height())))

    def camera_setup(self) -> None:
        """Camera setup (⚙, or 'Other camera…'): the same layout as Mount setup."""
        from .camera_dialog import CameraDialog, kind_of

        s = self.ctx.settings
        ref = self._cam_refs.get(self.cam_combo.currentData())
        busy = ref.backend if ref is not None and self.ctx.camera is not None else None
        d = CameraDialog(self, s, kind_of(ref.backend) if ref is not None else "Simulator", busy,
                         [r for r in self._last_scan if r.backend == busy])
        if d.exec():
            d.apply()
            s.save()
            chosen = d.chosen()
            if chosen:
                s.camera_choice, s.camera_model = chosen, ""
                self._after_scan.append(lambda: self.select_camera(chosen))
            self._fill_cameras(announce=True)

    def select_camera(self, key: str) -> bool:
        """Pick a camera in the list by its key (False: not in the list)."""
        idx = self._camera_item(key)
        if idx >= 0:
            self.cam_combo.setCurrentIndex(idx)
            self._cam_wanted = ""
        return idx >= 0

    def toggle_camera(self, on: bool) -> None:
        ctx = self.ctx
        if not on:
            what = self._still_recording()
            if what and not ask_disconnect(self, what):
                self.cam_btn.blockSignals(True)
                self.cam_btn.setChecked(True)
                self.cam_btn.blockSignals(False)
                return
            if ctx.mosaic is not None and ctx.mosaic.active:
                self.mount_panel.stop_everything(wait=True)
            self.preview_btn.setChecked(False)  # (ends a recording too, and waits for its file)
            self.sequence.on_tick()  # (what was saved is told; without the sequencer nobody would)
            self._disconnect_mount_if_sim()
            if ctx.engine:
                ctx.engine.stop()
            if ctx.camera:
                try:
                    ctx.camera.close()
                except Exception as e:  # noqa: BLE001 (unplugged, or it no longer answers: let go of it all the same)
                    log.exception("closing the camera")
                    self.log(f"Camera: {e}")
            ctx.camera = ctx.engine = ctx.sequencer = None
            ctx.sky = None
            self.cam_btn.setText("Connect camera")
            self.log("Camera disconnected")
            self.show_recording()
            self.st_rec.setText("")
            for p in self.panels:
                p.on_connected()
            self.view.clear()
            self._planet_watch.reset()
            self._show_alert("")
            self.exposure_bar.clear()
            self.view.empty_text = ""
            self.start_view.say("")
            self.start_view.show()
            return
        from ..hardware.cameras import registry

        self._cam_wanted = ""  # (a scan still running keeps the camera that is in use now)
        ref = self._cam_refs.get(self.cam_combo.currentData())
        if (ref is not None and ref.backend != "sim" and self.capture.body_key() == "sun"
                and not self.solar_filter_fitted(connecting=True)):
            self.log("Camera not connected: fit the solar filter first, or pick another object.")
            self.cam_btn.setChecked(False)
            return
        try:
            if ref is None:
                raise RuntimeError("choose a camera")
            if ref.backend == "sim":
                from ..hardware.sim.sky import SimSky

                s = self.ctx.settings
                ctx.sky = SimSky(s.sim_scene)
                ctx.sky.grs = (s.grs_l2, s.grs_date, s.grs_drift)
                ctx.sky.optics.filter = s.sim_filter
            self.capture.simulated_filter(None if ctx.sky is None else ctx.sky.optics.filter)
            cam = registry.open_camera(ref, self.ctx.settings, ctx.sky)
            cam.open()
        except Exception as e:  # noqa: BLE001
            ctx.sky = None
            QMessageBox.warning(self, "Camera", f"Could not open camera:\n{e}")
            self.cam_btn.setChecked(False)
            return
        ctx.camera = cam
        self.start_view.hide()
        self.view.empty_text = "No image yet: press ▶ Preview"
        ctx.driver_pixel_um = cam.info.pixel_um
        self.apply_optics(quiet=True)
        ctx.engine = CaptureEngine(cam)
        ctx.engine.lookback_s = self.sequence.keep_s()
        ctx.sequencer = Sequencer(ctx.engine)
        self.capture._stab(reapply=self.capture.crop.isChecked())
        if ref.backend != "sim" and cam.info.serial:  # remember it by its serial number from now on
            ref = replace(ref, serial=cam.info.serial)
        if ref.matches(ctx.settings.guide_cal_camera):  # the lock-on calibration was made with this camera
            ctx.settings.guide_cal_camera = ref.key
        ctx.settings.camera_choice, ctx.settings.camera_model = ref.key, ref.model
        self.apply_sensor(announce=False)
        self.cam_btn.setText("Disconnect camera")
        overridden = cam.info.bayer != cam.reported_bayer
        self.log(f"Connected {cam.info.name}: {cam.info.max_width}×{cam.info.max_height}, "
                 f"{cam.info.pixel_um:g} µm, {sensor_text(cam.info.bayer)}"
                 f"{' (set on the Setup tab)' if overridden else ''}, {ctx.image_scale():.3f}\"/px at "
                 f"{ctx.settings.effective_focal_mm:.0f} mm")
        if cam.info.usb_slow:
            self.log(f"⚠ {cam.info.name} is {USB_SLOW}.")
        if ctx.sky is not None and ctx.settings.sim_scene != "star":
            # the simulated sky shows this object: the Capture tab's object is it
            self.capture.set_body(ctx.settings.sim_scene, announce=False, follow_sim=False)
        for p in self.panels:
            p.on_connected()
        QTimer.singleShot(0, self._fit_tabs_width)
        self.capture.first_picture(connected=True)  # (the simulator only: a real camera keeps the values saved)
        self.preview_btn.setChecked(True)

    _solar_filter = False  # confirmed in this session

    def solar_filter_fitted(self, connecting: bool = False) -> bool:
        """Before a real camera shows the Sun: ask, once each session, whether the telescope has its solar filter.
        Without a camera there is nothing to show yet (it is asked when one is connected)."""
        if self._solar_filter or (not connecting and (self.ctx.camera is None or self.ctx.sky is not None)):
            return True
        self._solar_filter = ask_solar_filter(self)
        return self._solar_filter

    _near_sun_ok: str | None = None  # the object for which "Go on" was the answer
    _meridian_ok: tuple[tuple | None, float] = (None, 0.0)  # the same: (object, side of the pier), and when

    def _sun_matters(self) -> bool:
        """Whether a real mount could point at the Sun by mistake: not when the Sun is the object (the solar filter was
        asked for), and not when it has set."""
        from ..control.sun import sun_is_up
        from ..hardware.sim.mount import SimMount

        m = self.ctx.mount
        if m is None or isinstance(m, SimMount) or self.ctx.fake_server is not None or self.capture.body_key() == "sun":
            return False
        site, source = self.site_and_source()
        return self.site_is_default(source) or sun_is_up(site)

    def sun_distance(self, d_ra_arcsec: float = 0.0, d_dec_arcsec: float = 0.0) -> float | None:
        """How near the Sun the mount says it points, or how near it comes on this relative GoTo (degrees). None: not
        known, or the Sun does not matter now."""
        from ..control.sun import sun_distance_deg

        at = self.mount_panel.radec() if self._sun_matters() else None
        return None if at is None else sun_distance_deg(*at, d_ra_arcsec, d_dec_arcsec)

    def may_move_near_sun(self, what: str, d_ra_arcsec: float = 0.0, d_dec_arcsec: float = 0.0) -> bool:
        """Before the program sends the mount somewhere by itself: ask when that is near the Sun, once for each object
        picked. By the mount's own position, and by the object's (a mount that is not aligned does not know its own)."""
        from ..bodies.ephemeris import view
        from ..control.sun import NEAR_SUN_DEG

        key = self.capture.body_key()
        if self._near_sun_ok == key or not self._sun_matters():
            return True
        d = min(self.sun_distance(d_ra_arcsec, d_dec_arcsec) or 180.0, view(key).elongation if key else 180.0)
        if d >= NEAR_SUN_DEG:
            return True
        if not ask_near_sun(self, d, what):
            self.log(f"{what} cancelled: the Sun is {d:.0f}° away")
            return False
        self._near_sun_ok = key
        return True

    def may_move_at_meridian(self, what: str, instead: str, within_h: float = 0.1) -> bool:
        """Before a GoTo that could take the telescope to the other side of the pier, now or in the next within_h hours:
        ask, once for each object and side of the pier. instead: what else the user can do."""
        sa = self.ctx.sky_angle
        key = (self.capture.body_key(), sa.pier_side if sa is not None else None)
        ok, when = self._meridian_ok
        if ok == key and time.monotonic() - when < MERIDIAN_OK_S or not self.mount_panel.goto_may_flip(within_h):
            return True
        if not ask_meridian(self, what, instead):
            self.log(f"{what} cancelled: close to the meridian the telescope could turn over to the other side of the pier")
            return False
        self._meridian_ok = key, time.monotonic()
        return True

    def _disconnect_mount_if_sim(self) -> None:
        if self.mount_btn.isChecked() and self._mount_selection()[0] == "Simulator":
            self.mount_btn.setChecked(False)

    # the mount list: like the camera list, the mounts that can be connected now -------------------
    def _fill_mounts(self, select: str | None = None) -> None:
        """None, Simulator, the mounts set up (the current one, then the recent ones), the ones ⟳ found, and
        'Other mount…' (Mount setup). An entry's data: its kind, or 'found:<n>' for a found one."""
        from ..hardware import connections

        s, combo = self.ctx.settings, self.mount_combo
        kinds = connections.kind_names()
        cur = combo.currentData()
        if select is None:
            select = cur if isinstance(cur, str) and cur != OTHER and not cur.startswith("found:") \
                else s.mount_choice
        combo.blockSignals(True)
        combo.clear()
        listed: list[str] = []
        for kind in ["None", "Simulator", s.mount_choice, *(s.mount_recent or [])]:
            if kind in kinds and kind not in listed:
                listed.append(kind)
                combo.addItem(connections.short_label(kind, connections.params_for(s, kind)), kind)
        for i, f in enumerate(self._found_mounts):
            if f.kind not in kinds:
                continue
            saved = connections.params_for(s, f.kind)
            if f.kind in listed and {**saved, **f.params} == saved:  # the same as a mount already listed
                continue
            combo.addItem(f.label, f"found:{i}")
        combo.addItem("Other mount…", OTHER)
        idx = combo.findData(select)
        if idx < 0 and select.startswith("found:"):  # found, and the same as a mount already listed
            idx = combo.findData(self._found_mounts[int(select[6:])].kind)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)
        wide_list(combo)
        self._mount_index = combo.currentIndex()
        if hasattr(self, "mount_btn"):
            self._mount_tooltip()

    def _mount_selection(self) -> tuple[str, dict]:
        """The kind and settings of the mount picked in the list."""
        from ..hardware import connections

        s = self.ctx.settings
        key = self.mount_combo.currentData()
        if isinstance(key, str) and key.startswith("found:"):
            f = self._found_mounts[int(key[6:])]
            return f.kind, {**connections.params_for(s, f.kind), **f.params}
        if key not in connections.KINDS:
            return "None", {}
        return key, connections.params_for(s, key)

    def _mount_selected(self, index: int) -> None:
        if self.mount_combo.itemData(index) == OTHER:  # not a mount: Mount setup, and the list stays as it was
            self.mount_combo.blockSignals(True)
            self.mount_combo.setCurrentIndex(self._mount_index)
            self.mount_combo.blockSignals(False)
            QTimer.singleShot(0, self.mount_setup)
            return
        self._mount_index = index
        self._mount_tooltip()

    def _mount_tooltip(self) -> None:
        from ..hardware import connections

        kind, p = self._mount_selection()
        if kind in connections.KINDS:
            self.mount_combo.setToolTip(f"<qt>{connections.describe(kind, p)}<br><br>"
                                        f"{connections.KINDS[kind].blurb}</qt>")

    def choose_mount(self, kind: str) -> None:
        """Make `kind` (with its saved settings) one of the mounts in the list, and pick it."""
        s = self.ctx.settings
        if kind not in ("None", "Simulator"):
            s.mount_recent = [kind] + [k for k in (s.mount_recent or []) if k != kind][:5]
        self._fill_mounts(select=kind)

    def mount_setup(self) -> None:
        """Mount setup (⚙, or 'Other mount…'): the same layout as Camera setup."""
        from .mount_dialog import MountDialog

        kind, p = self._mount_selection()
        dlg = MountDialog(self, self.ctx.settings, kind, p)
        if dlg.exec():
            if self.mount_btn.isChecked() and dlg.chosen() != kind:
                self.mount_btn.setChecked(False)
            self.choose_mount(dlg.chosen())

    def find_mounts(self) -> None:
        """The toolbar's ⟳: Find my mount in the background; what it finds joins the list."""
        if self._finding_mounts:
            return
        if self.ctx.mount is not None or self._mount_connecting is not None:
            self.log("Disconnect the mount before looking for mounts: the search asks every port, the mount's too.")
            return
        from ..hardware import detect

        self._finding_mounts = True
        self.mount_find_btn.setEnabled(False)
        self.log("Looking for mounts: the USB/serial ports, the mounts' own WiFi, Alpaca and INDI…")

        def run() -> None:
            try:
                res = detect.find_mounts(lambda text: log.info("find my mount: %s", text))
            except Exception:  # noqa: BLE001
                log.exception("find my mount")
                res = []
            self.bridge.post(lambda: self._mounts_found(res))

        threading.Thread(target=run, daemon=True, name="find-mounts").start()

    def _mounts_found(self, res: list) -> None:
        from ..hardware import connections

        self._finding_mounts = False
        self.mount_find_btn.setEnabled(True)
        self._found_mounts = list(res)
        if res:
            self.log("Mounts found: " + ", ".join(f.label for f in res))
        else:
            self.log("No mount found: is it switched on and plugged in (or this computer on its WiFi)? ⚙ (Mount "
                     "setup) sets its connection by hand.")
        kind, p = self._mount_selection()
        # nothing usable picked yet: the first mount found
        self._fill_mounts(select="found:0" if res and (kind == "None" or not connections.is_set_up(kind, p))
                          else None)

    def toggle_mount(self, on: bool) -> None:
        ctx, s = self.ctx, self.ctx.settings
        if not on:
            if self._mount_leaving is not None:
                self.mount_btn.setText("Disconnecting…")
            self._mount_connecting = None  # a connect still running is dropped when it finishes
            m, srv = ctx.mount, ctx.fake_server
            ended = self.mount_panel.halt_all() if m else None  # (it stops now, whatever else takes its time)
            if m:
                self.log("Mount disconnected")
            ctx.mount = ctx.fake_server = ctx.calibration = ctx.sky_angle = None
            self.mount_panel.forget_calibration_display()
            self.mount_panel.mount_connected(None)
            if m:
                self.mount_btn.setText("Connect mount")
                self._let_go_of_mount(m, srv, ended)
            elif self._mount_leaving is None:
                self.mount_btn.setText("Connect mount")
            return
        if self._mount_leaving is not None:  # (it is connected as soon as it is free, see _let_go_of_mount)
            self.mount_btn.setText("Connecting…")
            return
        from ..hardware import connections

        kind, p = self._mount_selection()
        try:
            m, srv = connections.make_mount(kind, p, guide_rate=s.guide_rate, latitude=s.latitude_deg,
                                            longitude=s.longitude_deg, sky=ctx.sky, mount_type=s.mount_type)
        except Exception as e:  # noqa: BLE001
            self._mount_failed(e)
            return
        if kind == "Simulator":  # all on this computer: at once
            try:
                connections.connect(m, srv)
            except Exception as e:  # noqa: BLE001
                self._mount_failed(e)
                return
            self._mount_ready(kind, p, m, srv)
            return
        # a real mount can take seconds to answer (INDI starts a server, serial ports are tried...)
        token = object()
        self._mount_connecting = token
        self.mount_btn.setText("Connecting…")
        self.log(f"Connecting to the mount: {connections.describe(kind, p)}")

        def run() -> None:
            try:
                connections.connect(m, srv)
                self.read_mount_site(m)
                err = None
            except Exception as e:  # noqa: BLE001
                err = e
            if not self.bridge.post(lambda: self._mount_connect_done(token, kind, p, m, srv, err)) and err is None:
                try:
                    m.disconnect()  # the window has closed meanwhile
                except Exception:  # noqa: BLE001
                    log.exception("closing")

        threading.Thread(target=run, daemon=True, name="mount-connect").start()

    _mount_leaving: threading.Thread | None = None  # it waits until the mount stands still, and closes the link

    def _let_go_of_mount(self, m: Mount, srv, ended) -> None:
        """Close the link once everything that moved the mount has ended (else a move goes on without the program). A real
        one takes its time: a Sky-Watcher slows down, stands still and is told to track again. Connecting waits for that."""
        from ..hardware.sim.mount import SimMount

        def run() -> None:
            ended()
            try:
                m.disconnect()
            except Exception:  # noqa: BLE001
                log.exception("disconnecting the mount")
            if srv:
                srv.close()

        def work() -> None:
            run()
            self.bridge.post(done)

        def done() -> None:
            self._mount_leaving = None
            self.mount_btn.setText("Connect mount")
            if self.mount_btn.isChecked():
                self.toggle_mount(True)

        if isinstance(m, SimMount):  # all on this computer: at once
            run()
            return
        self.mount_btn.setText("Disconnecting…")
        self._mount_leaving = threading.Thread(target=work, daemon=True, name="mount-disconnect")
        self._mount_leaving.start()

    def _mount_connect_done(self, token, kind, p, m, srv, err) -> None:
        if token is not self._mount_connecting:  # given up meanwhile (Disconnect pressed)
            if err is None:
                try:
                    m.disconnect()
                except Exception:  # noqa: BLE001
                    pass
            return
        self._mount_connecting = None
        if err is not None:
            self._mount_failed(err)
            return
        self._mount_ready(kind, p, m, srv)

    def _mount_failed(self, e: Exception) -> None:
        QMessageBox.warning(self, "Mount", f"Could not connect mount:\n{e}")
        self.mount_btn.setChecked(False)
        self.mount_btn.setText("Connect mount")

    def _mount_ready(self, kind: str, p: dict, m: Mount, srv) -> None:
        from ..control.field import MOUNT_TYPES, SkyAngle
        from ..hardware import connections

        ctx, s = self.ctx, self.ctx.settings
        ctx.mount, ctx.fake_server = m, srv
        ctx.sky_angle = SkyAngle(m, s.mount_type, s.latitude_deg)
        self.apply_slew_speed()
        s.mount_choice = kind
        if ctx.sky_angle.dec_follows is None:
            ctx.sky_angle.dec_follows = s.guide_dec_follows.get(self.mount_panel.mount_key())
        s.mount_params = {**(s.mount_params or {}), kind: dict(p)}  # a found mount's connection is kept
        self.choose_mount(kind)
        self.mount_btn.setText("Disconnect mount")
        self.log(f"Mount connected: {m.describe()} ({connections.describe(kind, p)})")
        try:
            said = m.get_alignment()
        except Exception:  # noqa: BLE001
            said = None
        if said in MOUNT_TYPES and said != s.mount_type:
            self.log(f"The mount says it is set up {MOUNT_TYPES[said].lower()}, but the Mount tab says "
                     f"{MOUNT_TYPES[s.mount_type].lower()}: check the Type on the Mount tab (field rotation and "
                     "lock-on depend on it)")
        if m.driven_as_type and said == "altaz" and not s.site_set and ctx.sky is None:
            self.log("⚠ This mount is steered along the sky from here, for the place on the Mount tab: enter its latitude "
                     "and longitude there")
        if m.aligned() is False:
            self.log("⚠ The mount is not aligned yet. Do the alignment on its hand controller first: until then it "
                     "refuses every GoTo, also a mosaic's")
        self.mount_panel.restore_calibration()
        self.mount_panel.mount_connected(m)

    # -- the real Moon (lunar package) ---------------------------------------------------------
    def ensure_lunar_maps(self) -> None:
        """Load the NASA Moon maps in the background. The downloaded program has them; from source (or when their file
        turns out to be damaged) they are downloaded first (about 115 MB, of which 21 MB are kept)."""
        from ..lunar import maps

        t = self._maps_thread
        if maps.loaded() or (t is not None and t.is_alive()):  # (after a failure: picking the Moon tries again)
            return
        if not maps.available():
            self.log("The Moon maps (NASA LRO) are needed for plate solving the Moon and its names: downloading "
                     "them once in the background (about 115 MB)")
        self._maps_thread = threading.Thread(target=lambda: maps.ensure(self.log_threadsafe), daemon=True,
                                             name="moon-maps")
        self._maps_thread.start()

    def read_mount_site(self, m: Mount) -> None:
        """Ask the mount where it stands: when it is connected and once a minute after (it may be set on the hand
        controller meanwhile). In the background: the window needs the site several times a second, and a slow
        mount would hold it up each time."""
        from ..lunar.ephemeris import Site

        known = self._mount_site
        if known is not None and known[0] is m and time.monotonic() - known[2] < MOUNT_SITE_EVERY_S:
            return
        site = None
        try:
            lat, lon = m.get_latitude(), m.get_longitude()
            if lat is not None and lon is not None:
                site = Site(lat, lon)
        except Exception:  # noqa: BLE001
            site = known[1] if known is not None and known[0] is m else None  # (no answer this time)
        self._mount_site = (m, site, time.monotonic())

    def lunar_site(self):
        """Where we observe from: the simulator's site, the mount's, or the Mount tab's."""
        return self.site_and_source()[0]

    def site_and_source(self):
        """(site, where it comes from): "mount" when the connected mount reports its site, otherwise "tab"
        (the Mount tab's latitude and longitude, which the simulator uses too)."""
        from ..lunar.ephemeris import Site

        ctx, s = self.ctx, self.ctx.settings
        if ctx.sky is not None:
            return ctx.sky.site(), "tab"
        known = self._mount_site
        if ctx.mount is not None and known is not None and known[0] is ctx.mount and known[1] is not None:
            return known[1], "mount"
        return Site(s.latitude_deg, s.longitude_deg), "tab"

    def site_is_default(self, source: str) -> bool:
        """True when the site is still the program's default position: taken from the Mount tab, never
        entered there, and equal to the defaults."""
        from ..config import Settings

        s, d = self.ctx.settings, Settings()
        return (source == "tab" and not s.site_set
                and (s.latitude_deg, s.longitude_deg) == (d.latitude_deg, d.longitude_deg))

    def lunar_view(self):
        """The Moon now (the simulated time with the simulated camera), seen from our site."""
        from ..lunar.ephemeris import moon_view

        if self.ctx.sky is not None:
            return self.ctx.sky.moon_view()
        return moon_view(None, self.lunar_site())

    # -- the object imaged (bodies package): the Object view, its facts and the rotation limit ------------
    def body_changed(self, key: str, sync_sim: bool = True) -> None:
        """The object picked on the Capture tab changed ("" = generic): the simulator shows it too."""
        if not hasattr(self, "simulator"):
            return  # (still building the window)
        self._planet_watch.reset()
        s = self.ctx.settings
        if sync_sim and key and key != s.sim_scene:
            self.simulator.show_scene(key)
            s.sim_scene = key
            if self.ctx.sky is not None:
                self.ctx.sky.set_scene(key)
                self.log(f"Simulator scene: {key}")
            if key == "moon":
                self.ensure_lunar_maps()
        if key == "sun":
            from ..bodies import sun_data

            sun_data.source().refresh(self.log_threadsafe)  # today's image and sunspots (at most hourly)
        self.sequence.follow_limit()
        self.sequence._hint()
        self.collimation.object_changed()
        self.mount_panel.rate_for_object()
        self.object_view_changed()

    def object_view_changed(self) -> None:
        if hasattr(self, "object_view"):
            self.object_view.refresh(force=True)

    def body_now(self):
        """The time the Object view is for: the simulated time with the simulated camera, else now (UTC)."""
        return self.ctx.sky.now() if self.ctx.sky is not None else datetime.now(timezone.utc)

    def body_view(self):
        """The picked object now (bodies.ephemeris.BodyView), seen from our site."""
        from ..bodies.ephemeris import view

        return view(self.capture.body_key(), self.body_now(), self.lunar_site())

    def grs_longitude(self, when) -> float:
        from ..bodies.info import grs_longitude

        s = self.ctx.settings
        return grs_longitude(when, s.grs_l2, s.grs_date, s.grs_drift)

    def _maybe_fetch_jet(self) -> None:
        """The jet stream forecast, when turned on: every 3 hours, again when the site moves by 0.1°, half an
        hour after a failure."""
        from .. import weather

        if not self.ctx.settings.jet_forecast:
            return
        now = time.time()
        fc = self.ctx.jet
        site, source = self.site_and_source()
        self.setup.show_jet_site(site, source)
        moved = fc is not None and (round(site.latitude, 1), round(site.longitude, 1)) != (fc.lat, fc.lon)
        if fc is not None and not moved and now - fc.fetched_at < weather.CHECK_EVERY_S:
            return
        if self._jet_last_try and now - self._jet_last_try < weather.RETRY_S and not moved:
            return  # (asked lately: a failure waits half an hour)
        self.fetch_jet()

    def fetch_jet(self, manual: bool = False) -> None:
        """Ask Open-Meteo for the wind high above the site, in a thread."""
        from .. import weather

        if self._jet_thread is not None and self._jet_thread.is_alive():
            return
        self._jet_last_try = time.time()
        site = self.lunar_site()
        lat, lon = site.latitude, site.longitude

        def run() -> None:
            try:
                fc, err = weather.fetch(lat, lon), None
            except Exception as e:  # noqa: BLE001
                fc, err = None, e
            self.bridge.post(lambda: self._jet_answer(fc, err, manual))

        self.setup.show_jet_state("asking …")
        self._jet_thread = threading.Thread(target=run, name="jet-forecast", daemon=True)
        self._jet_thread.start()

    def _jet_answer(self, fc, err, manual: bool) -> None:
        if not self.ctx.settings.jet_forecast:  # turned off while asking
            self.setup.show_jet_state()
            return
        if err is not None:
            log.info("jet stream forecast failed: %s", err)
            if manual:
                self.log(f"Could not get the jet stream forecast ({err}).")
            self.setup.show_jet_state("could not get the forecast: trying again later")
            return
        self.ctx.jet = fc
        self.setup.show_jet_state()

    def _maybe_update_grs(self) -> None:
        """Once a day (an hour after a failure) ask the internet for the Great Red Spot's longitude."""
        from ..bodies import grs_online

        s = self.ctx.settings
        now = time.time()
        if not s.grs_auto or now - self._grs_last_try < grs_online.RETRY_S \
                or 0 <= now - s.grs_checked_at < grs_online.CHECK_EVERY_S:
            return
        self.update_grs()

    def update_grs(self, manual: bool = False) -> None:
        """Fetch the Great Red Spot's longitude and drift in a thread (IMCCE JGRS, else Sky & Telescope)."""
        from ..bodies import grs_online

        if self._grs_thread is not None and self._grs_thread.is_alive():
            return
        self._grs_last_try = time.time()

        def run() -> None:
            try:
                val, err = grs_online.fetch(), None
            except Exception as e:  # noqa: BLE001
                val, err = None, e
            self.bridge.post(lambda: self._grs_answer(val, err, manual))

        self.setup.show_grs_state("asking …")
        self._grs_thread = threading.Thread(target=run, name="grs-update", daemon=True)
        self._grs_thread.start()

    def _grs_answer(self, val, err, manual: bool) -> None:
        s = self.ctx.settings
        if err is not None:
            log.info("GRS update failed: %s", err)
            if manual:
                self.log(f"Could not get the Great Red Spot's longitude ({err}); keeping the last values.")
            self.setup.show_grs_state("could not update: using the last values")
            return
        if not s.grs_auto:  # turned off while asking
            self.setup.show_grs_state()
            return
        changed = (round(s.grs_l2, 1), s.grs_date, round(s.grs_drift, 2)) != (val.l2, val.on, val.drift)
        s.grs_l2, s.grs_date, s.grs_drift = val.l2, val.on, val.drift
        s.grs_source, s.grs_checked_at = val.source, time.time()
        if self.ctx.sky is not None:
            self.ctx.sky.grs = (s.grs_l2, s.grs_date, s.grs_drift)
        self.setup.show_grs_values()
        if changed or manual:
            self.log(f"Jupiter's Great Red Spot: System II {val.l2:.1f}° on {val.on}, drifting "
                     f"{val.drift:+.2f}°/month ({val.source}).")
            self.object_view_changed()

    _by_hand: tuple[tuple[float, bool], float] | None = None  # north as it was set by hand, and since when

    def orientation(self) -> Orientation:
        """How the sky lies on the picture (px_to_sky: unit scale): the Moon's plate solve, else the lock-on calibration
        turned with the sky since, else the Setup tab's angle and mirror."""
        from ..lunar.tracker import conformal

        if self.capture.body_key() == "moon":
            tr = self.moon.tracker
            fr = tr.frame if tr is not None else None
            if fr is not None:
                return Orientation(conformal(fr.px_to_sky, 1.0), "plate solve", tr.t_solved)
        try:
            m = self.moon._orientation()
        except Exception:  # noqa: BLE001
            m = None
        if m is not None:
            return Orientation(conformal(m, 1.0), "calibration", time.time())
        s = self.ctx.settings
        hand = s.view_north_angle, s.view_mirrored
        if self._by_hand is None or self._by_hand[0] != hand:
            self._by_hand = hand, time.time() if self._by_hand is not None else 0.0
        # (equatorial: it was right when it was set, and a meridian flip since then has turned the picture)
        return Orientation(manual_px_to_sky(*hand), "by hand" if any(hand) else "assumed",
                           self._by_hand[1] if s.mount_type == "eq" else time.time())

    def sky_orientation(self):
        """(unit-scale image px -> sky (east, north), where that comes from, set by hand?), see orientation."""
        o, s = self.orientation(), self.ctx.settings
        if o.source == "plate solve":
            return o.px_to_sky, "Turned as the image: from the Moon's plate solve.", False
        if o.source == "calibration":
            return o.px_to_sky, "Turned as the image: from the lock-on calibration (Mount tab).", False
        return (o.px_to_sky,
                f"Not calibrated: north set to {s.view_north_angle:.0f}° on the image"
                + (", mirrored" if s.view_mirrored else "") + ". Calibrate lock-on (Mount tab) to turn it "
                "automatically, or drag the picture to match the image.", True)

    def note_orientation(self) -> None:
        """Keep how the sky lies on the picture for setup_lines, which may not ask the window's controls."""
        o, cal = self.orientation(), self.ctx.calibration
        if o.source == "calibration" and cal.other_side(self.ctx.sky_angle):
            o = replace(o, source="assumed")  # (the telescope may have turned over since: then it is upside down)
        self._orientation = o

    def info_context(self, bv, events=None):
        """What bodies.info needs about this setup."""
        from ..bodies import sun_data
        from ..bodies.info import InfoContext

        ctx, s = self.ctx, self.ctx.settings
        cam = ctx.camera
        ic = InfoContext(self.lunar_site(), s.aperture_mm, ctx.image_scale(), cam.info.pixel_um if cam else None,
                         s.effective_focal_mm, self.sequence.capture_seconds(),
                         self.grs_longitude(bv.when) if bv.body.key == "jupiter" else None, events,
                         jet=ctx.jet if s.jet_forecast else None)
        if bv.body.key == "sun":
            d = sun_data.source().get()
            if d is not None:
                ic.sun_regions, ic.sun_image_time, ic.sun_regions_date = d.regions, d.image_time, d.regions_date
        return ic

    def apply_slew_speed(self) -> None:
        """Send the GoTo speed (Mount tab) to the mount."""
        m, pct = self.ctx.mount, self.ctx.settings.slew_percent
        if m is None:
            return
        try:
            ok = m.set_slew_speed(pct)
        except Exception as e:  # noqa: BLE001
            log.warning("GoTo speed: %s", e)
            if pct != 100:
                self.log(f"The mount did not accept the GoTo speed {pct} %: {e}")
            return
        if not ok and pct != 100:
            self.log(f"{m.describe()} keeps its own GoTo speed (set on the mount): the GoTo speed {pct} % on the "
                     "Mount tab is for OnStep and the simulated mount")

    def apply_mount_type(self) -> None:
        """Mount type / latitude changed (Mount tab): tell the field-rotation reader and the simulator."""
        ctx, s = self.ctx, self.ctx.settings
        if ctx.sky_angle is not None:
            ctx.sky_angle.mount_type, ctx.sky_angle.latitude_deg = s.mount_type, s.latitude_deg
            ctx.sky_angle.invalidate()
        if ctx.sky is not None:
            ctx.sky.mount_type, ctx.sky.latitude, ctx.sky.longitude = s.mount_type, s.latitude_deg, s.longitude_deg
        if ctx.mount is not None:
            ctx.mount.set_site(s.latitude_deg, s.longitude_deg)
        if getattr(self, "setup", None) is not None:
            self.setup.show_jet_site()

    def apply_sensor(self, announce: bool = True) -> None:
        """The sensor chosen on the Setup tab for the connected camera (settings.sensor_override: mono or a
        Bayer pattern instead of what its driver reports), and what depends on it."""
        cam = self.ctx.camera
        if cam is None:
            return
        kind = self.ctx.settings.sensor_override.get(self.ctx.settings.camera_choice, "")
        before = cam.info.bayer
        try:
            cam.override_sensor(kind)
        except CameraError as e:
            self.log(f"Sensor: {e}")
            return
        if not announce:
            return
        self.capture.show_sensor()
        self.setup.on_connected()
        if cam.info.bayer != before:
            self.log(f"Camera sensor now read as {sensor_text(cam.info.bayer)}"
                     + ("" if kind else " (as its driver reports)"))

    def apply_optics(self, quiet: bool = False) -> None:
        """Telescope or camera settings changed (Setup tab), or a camera connected: give the camera its pixel
        size, the simulator the optics, and let everything that converts pixels to arcseconds start afresh."""
        ctx, s = self.ctx, self.ctx.settings
        cam = ctx.camera
        old, self._applied_scale = self._applied_scale, None  # "/px at bin 1, as applied last
        if cam is not None and not getattr(cam, "sky", None):  # a real camera: the pixel size override
            px = s.pixel_um_override if s.pixel_um_override > 0 else ctx.driver_pixel_um
            if px > 0 and px != cam.info.pixel_um:
                cam.info = replace(cam.info, pixel_um=px)
        if ctx.sky is not None:  # the simulator renders what the settings say the telescope is
            ctx.sky.optics.focal_mm = s.effective_focal_mm
            ctx.sky.optics.aperture_mm = s.aperture_mm
        if cam is None:
            return
        new = self._applied_scale = cam.info.pixel_um * 206.265 / s.effective_focal_mm  # bin 1
        if quiet or old is None or abs(new - old) < 1e-9 * old:
            return
        self.moon._stop_tracker()  # its last solve has the old scale; it starts again on the next tick
        self.mosaic.plan_changed()
        if self._scale_told is None:
            self._scale_told = old
        self._scale_timer.start()

    _scale_told: float | None = None  # the scale before the changes that are not told yet

    def _tell_scale(self) -> None:
        """Once the number has been left alone for a second: typing "2500" are four focal lengths."""
        ctx, s, before = self.ctx, self.ctx.settings, self._scale_told
        self._scale_told = None
        if ctx.camera is None or before is None or self._applied_scale is None or abs(self._applied_scale - before) < 1e-9 * before:
            return
        self.log(f"Image scale now {ctx.image_scale():.3f}\"/px ({s.effective_focal_mm:.0f} mm, "
                 f"{ctx.camera.info.pixel_um:g} µm)"
                 + (". If it really changed on the telescope (another Barlow), calibrate lock-on again (Mount tab)"
                    if ctx.calibration is not None else ""))

    def toggle_preview(self, on: bool) -> None:
        eng = self.ctx.engine
        if eng is None:
            self.preview_btn.setChecked(False)
            if on:
                self.view.say(self.ctx.no_pictures())
                self.log(self.ctx.no_pictures())
            return
        if on:
            try:
                eng.start()
                self.preview_btn.setText("■ Stop preview")
            except Exception as e:  # noqa: BLE001
                self.log(f"Preview: {e}")
                self.preview_btn.setChecked(False)
        else:
            if self.ctx.sequencer and self.ctx.sequencer.active:
                self.ctx.sequencer.stop()
            self.flats.abort()
            eng.stop()
            self.preview_btn.setText("▶ Preview")

    def toggle_record(self) -> None:
        """The one button for every recording: it starts what the Sequence tab says, and stops whatever records."""
        ctx = self.ctx
        if ctx.mosaic is not None and ctx.mosaic.active:
            self.mosaic.stop()
        elif ctx.flat_dark is not None:
            self.flats.stop()
        elif (ctx.sequencer is not None and ctx.sequencer.active) or (ctx.engine is not None and ctx.engine.recording):
            self.sequence.stop()
        else:
            self.sequence.start()
        self.show_recording()

    def snapshot(self) -> None:
        """Save the newest picture as a PNG file, in the background."""
        eng = self.ctx.engine
        f = eng.latest() if eng is not None else None
        if f is None:
            self.view.say("Snapshot: no picture from a camera yet")
            return
        spec = self.capture.record_spec(None, None, "snapshot")

        def work() -> None:
            try:
                told, shown = f"Snapshot saved: {save_snapshot(f, spec)}", "Snapshot saved"
            except Exception as e:  # noqa: BLE001
                log.exception("snapshot")
                told = f"⚠ The snapshot could not be saved: {e}. Check the output folder (Capture tab) and the free disk space."
                shown = "The snapshot could not be saved: see the messages"
            self.bridge.post(lambda: (self.log(told), self.view.say(shown)))

        self._snapshots.submit(work)

    def busy(self) -> bool:
        """Something records, or is about to: a recording, repeated captures (also between two), a Moon mosaic, a flat or a
        dark."""
        ctx = self.ctx
        return bool((ctx.engine is not None and ctx.engine.recording)
                    or (ctx.sequencer is not None and ctx.sequencer.active)
                    or (ctx.mosaic is not None and ctx.mosaic.active) or ctx.flat_dark is not None)

    def show_recording(self) -> None:
        """The Record button: "■ Stop" while something records, greyed out while the best exposure is measured (the
        exposure jumps about then)."""
        busy = self.busy()
        self.rec_btn.setChecked(busy)
        self.rec_btn.setText("■ Stop" if busy else "● Record")
        self.rec_btn.setEnabled(busy or not self.capture.measuring())

    def end_sound(self) -> None:
        """A recording has ended by itself: whoever stands at the telescope does not look at the screen."""
        if self.sequence.sound.isChecked():
            QApplication.beep()

    def warn(self, msg: str) -> None:
        """Something that cannot wait until the next look at the screen: in the messages, with a sound."""
        self.log("⚠ " + msg)
        self.end_sound()

    def _still_recording(self) -> str:
        """What closing the program or disconnecting the camera would break off, "" for nothing."""
        ctx = self.ctx
        if ctx.mosaic is not None and ctx.mosaic.active:
            return "The Moon mosaic is still running."
        if ctx.flat_dark is not None:
            return f"A {ctx.flat_dark.spec.kind} is being recorded."
        if ctx.engine is not None and ctx.engine.recording:
            return "A recording is still running."
        if ctx.sequencer is not None and ctx.sequencer.active and ctx.sequencer.state == "seeing":
            return "A capture is waiting for good seeing: it has not started yet."
        if ctx.sequencer is not None and ctx.sequencer.active:
            return "The repeated captures have not ended: the next one is still to come."
        return ""

    def recording_failed(self, why: str, frames: int) -> None:
        """Say so in a window of its own: the message list is easily missed at the telescope."""
        if self._failed_box is not None:
            self._failed_box.close()  # (one at a time, the newest)
        what = f"The recording broke off after {frames} frames" if frames else "Nothing was recorded"
        self._failed_box = box = QMessageBox(
            QMessageBox.Icon.Warning, "Recording", f"{what}:\n{why}\n\nCheck "
            + ("the camera's cable, then disconnect and connect it again."
               if self.ctx.engine is not None and self.ctx.engine.silent_s else
               "the output folder on the Capture tab and the free disk space."),
            QMessageBox.StandardButton.Ok, self)
        box.open()  # (not exec: the live view goes on)

    def _clicked(self, x: float, y: float) -> None:
        self.mount_panel.picked(x, y)  # Surface: bring the spot to the centre

    def _right_clicked(self, x: float, y: float) -> None:
        self.moon.info_at(x, y)  # Moon labels: what is there

    # ------------------------------------------------------------------ detachable tabs
    def _panel_at(self, index: int):
        w = self.tabs.widget(index) if index >= 0 else None
        return next((p for p, sc in self._scroll.items() if sc is w), None)

    def _insert_tab(self, p) -> int:
        """Give a panel its tab, in its place among those that are not detached."""
        before = self.tab_order[:self.tab_order.index(p)]
        row = next(r for r, row in enumerate(self.tab_rows) if p in row)
        i = self.tabs.insertTab(sum(q not in self._detached for q in before), self._scroll[p], p.title, row)
        self.tabs.setTabToolTip(i, p.tab_tip + "\nDouble-click or right-click to open it in its own window.")
        return i

    def _tab_menu(self, index: int, where) -> None:
        p = self._panel_at(index)
        if p is None:
            return
        menu = QMenu(self)
        menu.addAction(f"Detach “{p.title}” into its own window", lambda: self.detach_panel(p))
        menu.exec(where)

    def detach_panel(self, p) -> None:
        if p is None or p in self._detached:
            return
        sc = self._scroll[p]
        size = self.tabs.size()
        self.tabs.removeTab(self.tabs.indexOf(sc))
        win = DetachedPanel(self, p.title, sc, on_close=lambda: self.attach_panel(p))
        top = win.layout().itemAt(0).sizeHint().height()  # (the row with "Put back": not at the panel's cost)
        win.resize(max(380, size.width()), max(420, min(size.height(), 700)) + top)
        self._put_beside(win)
        self._detached[p] = win
        win.show()
        self.log(f"“{p.title}” opened in its own window; “Put back” there puts the tab back")

    def attach_panel(self, p) -> None:
        if self._detached.pop(p, None) is None:
            return
        self.tabs.setCurrentIndex(self._insert_tab(p))

    def visible_panels(self) -> list:
        """The current tab, detached panels and panels set to always run (e.g. ADC "always show arrow"):
        these get live frames and draw overlays."""
        current = self._panel_at(self.tabs.currentIndex())
        return [p for p in self.panels if p is current or p in self._detached or p.always_active]

    # ------------------------------------------------------------------ is the planet still there?
    _gone_told = False
    planet_warned_at = -math.inf  # (with a sound)
    _watched_size: tuple[int, int] | None = None

    _size_told: tuple | None = None

    def _tell_planet_size(self) -> None:
        """How large the picked planet should be in the picture: the stabiliser does not take one of its moons for it then.
        Not for the Generic object: that can be anything, and another one the next minute."""
        ctx, key = self.ctx, self.capture.body_key()
        size, scale = ctx.engine.stabilizer.size, ctx.image_scale() if key and not BODIES[key].surface else None
        now = size, key, scale and scale / ctx.camera.roi.bin, self.body_now().date()  # (Mars can be five times as large)
        if now != self._size_told:
            self._size_told = now
            size.expect(key, self.body_view().diameter_arcsec / now[2] if scale else None)

    def _watch_planet(self, f, raw, now: float) -> None:
        """Say when the planet is cut off at the edge of the picture, or has left it: on the live view as long as it is so,
        in the messages, and with a sound while it is recorded. (A mosaic, a flat and the exposure advice are no pictures of
        a planet to look after.)"""
        ctx, watch = self.ctx, self._planet_watch
        if (self.capture.object_type() != "planet" or ctx.flat_dark is not None or self.capture.measuring()
                or (ctx.mosaic is not None and ctx.mosaic.active)):
            watch.reset()
            self._show_alert("")
            return
        if not f.roi_sure:
            return
        if f.data.shape[:2] != self._watched_size:  # (a small planet may not be found on a whole sensor, nor one that fills
            self._watched_size = f.data.shape[:2]  # the picture: it is missed only after it was seen in this size)
            watch.reset()
        box = f.meta.get("disk_box")
        # (found on a small copy, 128 px wide: half a pixel of that is the edge. The crop's edge is not one of the sensor's)
        near = 0.5 * max(f.roi.w, f.roi.h) / 128 if raw is None or raw.roi == f.roi else 0.0
        sides = None if box is None else sides_cut(box, (f.roi.x, f.roi.y, f.roi.w, f.roi.h), near)
        what = watch.look(now, sides, (f.exposure_us, f.gain))
        body = self.capture.body.currentText() if self.capture.body_key() else "The object"
        at = " and ".join(watch.sides)
        text = {"cut": f"{body} is cut off at the {at} edge of the picture",
                "gone": f"{body} has left the picture at the {at} edge" if at else
                        f"{body} is not seen any more: clouds, or it has left the picture"}.get(watch.state, "")
        self._show_alert(text)
        if what in ("cut", "gone"):
            recording = ctx.engine is not None and ctx.engine.recording
            if now - self._watch_told.get(what, -math.inf) < (WATCH_AGAIN_RECORDING_S if recording else WATCH_AGAIN_S):
                return  # (broken clouds: it stands on the live view all the same)
            self._watch_told[what] = now
            self._gone_told = what == "gone"
            if recording:
                self.planet_warned_at = now
                self.warn(f"{text}. The recording goes on")
            else:
                self.log(f"⚠ {text}")
        elif what == "back" and self._gone_told:
            self._gone_told = False
            self.log(f"{body} is in the picture again")

    def _show_alert(self, text: str) -> None:
        if self.view.alert != text:
            self.view.alert = text
            self.view.update()

    # ------------------------------------------------------------------ loops
    def _frame_tick(self) -> None:
        eng = self.ctx.engine
        if eng is None:
            return
        f, raw = eng.latest_pair()
        if f is None or f.seq == self._last_seq:
            return
        now = time.monotonic()
        recording = eng.recording
        if recording and now - self._last_preview < 0.1:
            return  # recording: ~10 preview frames/s are enough, the CPU goes to the camera and the writer
        self._last_seq = f.seq
        self._last_preview = now
        try:
            self._feed_stack_meter(f, now)
        except Exception:  # noqa: BLE001
            log.exception("stack S/N")
        self.capture.run_auto_exposure(f)
        try:
            self._tell_planet_size()
            self._watch_planet(f, raw, now)
        except Exception:  # noqa: BLE001
            log.exception("planet watch")
        if self.isMinimized():
            return  # (nobody sees the rest)
        visible = self.visible_panels()
        if recording:  # analysis tabs pause (and say so) while recording
            for p in visible:
                if p.pause_while_recording and p.big.text() != "paused while recording":
                    p.big.setText("paused while recording")
            visible = [p for p in visible if not p.pause_while_recording]
        if now - self._last_analysis > 0.066:
            self._last_analysis = now
            for p in visible:
                try:
                    p.on_frame(f)
                except Exception:  # noqa: BLE001
                    log.exception("panel analysis")
            try:
                self.exposure_bar.on_frame(f)
            except Exception:  # noqa: BLE001
                log.exception("exposure bar")
        ov = Overlays()
        if "object" in f.meta:
            ov.marker = f.meta["object"]
            if not self.capture.body_key():  # (Generic: a star, for one)
                ov.marker_text = "Detected centre of the object"
        if "surface_match" in f.meta:
            self._surface_legend(ov, f.meta["surface_match"])
        for p in (self.adc, self.collimation):
            if p in visible:
                p.overlay(ov)
        self.mount_panel.overlay(ov, f)
        shown = f
        if raw is not None and raw is not f and self.capture.show_margin.isChecked():
            # stabilising: show everything read from the sensor, with the saved area outlined
            shown = raw
            ov.crop_box = (f.roi.x, f.roi.y, f.roi.w, f.roi.h)
        try:
            self.moon.overlay(ov, shown)
        except Exception:  # noqa: BLE001
            log.exception("Moon labels")
        self.view.overlays = ov
        self.view.set_frame(shown)

    def _feed_stack_meter(self, f, now: float) -> None:
        """While recording: measure the fine detail of a preview frame (about 10 a second), for the stack's S/N."""
        from ..imaging import detail

        key = self.ctx.engine.record_status().get("start")
        if key != self._meter_key:  # (a new recording, or none any more)
            self._meter_key = key
            self.stack_meter.reset()
        if key is None or (self.ctx.mosaic is not None and self.ctx.mosaic.active) or self.ctx.flat_dark is not None:
            return
        if now - self._meter_t < 0.1 or f.data.ndim != 2:
            return
        self._meter_t = now
        cam, s = self.ctx.camera, self.ctx.settings
        if cam is None:
            return
        band = detail.band_for(s.aperture_mm, s.effective_focal_mm, cam.info.pixel_um, f.roi.bin)
        centre = radius = None
        if "object" in f.meta and f.meta.get("disk_r"):
            ox, oy = f.meta["object"]
            centre, radius = (ox - f.roi.x, oy - f.roi.y), f.meta["disk_r"]
        from ..imaging.autoexpose import count_clipped
        from ..imaging.exposure_advice import MAX_CLIPPED

        x, y, bw, bh = box = detail.disk_box(f.data, centre, radius)
        part = f.data[y:y + bh, x:x + bw]
        if part.size > 0 and count_clipped(part, cam.bit_depth) / part.size > MAX_CLIPPED:
            return  # (flat white has no detail)
        self.stack_meter.add(detail.measure(f.data, f.bayer, band, box))

    def stack_snr(self, start: float | None, frames: int) -> float | None:
        """The S/N of a stack of this many frames of the recording that began at start; None: not measured (yet), or that of
        another recording."""
        est = self.stack_meter.estimate() if start is not None and start == self._meter_key else None
        return est.snr(frames) if est is not None else None

    def measured_lines(self, start: float, frames: int) -> dict[str, str]:
        """For the .txt of a recorded file (RecordSpec.measured; in the writer's thread)."""
        snr = self.stack_snr(start, frames)
        return {} if snr is None else {"StackSNR": f"{snr:.1f}"}

    def setup_lines(self, first: float, last: float) -> dict[str, str]:
        """For the .txt of a recorded file (RecordSpec.setup; in the writer's thread): where north was, and the seeing."""
        lines = north_lines(self._orientation, self.ctx.sky_angle, first, last) if self._orientation is not None else {}
        sky = self.ctx.sky_angle
        seeing = self.sequence.seeing_during(first, last, sky.turned_over(first, last) if sky is not None else None)
        if seeing:
            lines |= {"Seeing_arcsec": f"{median(seeing):.2f}", "SeeingBest_arcsec": f"{min(seeing):.2f}"}
        return lines

    @staticmethod
    def _surface_legend(ov, r: float) -> None:
        """What the surface stabiliser is locked on to, and how well the current frame matches."""
        from ..capture.stabilizer import SURFACE_GOOD_RESPONSE, SURFACE_MIN_RESPONSE

        if r < 0:
            ov.add_legend("dot", QColor(140, 140, 140), "Surface lock paused: the mount is moving the field")
            return
        if r >= SURFACE_GOOD_RESPONSE:
            col, state = QColor(90, 210, 120), "good"
        elif r >= SURFACE_MIN_RESPONSE:
            col, state = QColor(255, 200, 60), "weak (focus, seeing or clouds?)"
        else:
            col, state = QColor(255, 80, 70), "lost: holding the last position"
        ov.add_legend("dot", col, f"Surface lock on the whole frame: match {state} ({r:.2f})")

    def _watch_flip(self) -> None:
        """Say when the telescope turns over during a recording."""
        sky, start = self.ctx.sky_angle, self.ctx.engine.record_status().get("start")
        when = sky.turned_over(start, time.time()) if sky is not None and start is not None else None
        if when is not None and when != self._flip_told:
            self._flip_told = when
            self.warn("The telescope has turned over to the other side of the pier (meridian flip): from now on the picture "
                      "is upside down. Stop, and start a new recording")

    def _slow_tick(self) -> None:
        ctx = self.ctx
        try:
            self.view.arcsec_per_px = ctx.image_scale()  # (the zoom label's sky per screen pixel)
        except Exception:  # noqa: BLE001
            self.view.arcsec_per_px = None
        if ctx.engine is not None and ctx.engine.recording:
            self.note_orientation()
            self._watch_flip()
        self._show_update_bar()
        self._show_unfinished_bar()
        self._maybe_update_grs()
        self._maybe_check_clock()
        self._maybe_fetch_jet()
        try:
            self.object_view.refresh()
        except Exception:  # noqa: BLE001
            log.exception("Object view")
        for p in self.panels:
            try:
                p.on_tick()
            except Exception:  # noqa: BLE001
                log.exception("panel tick")
        eng = ctx.engine
        if eng is None:
            self.st_fps.setText("–")
            self._was_silent = False
            return
        f = eng.latest()
        roi = f"{f.data.shape[1]}×{f.data.shape[0]}" if f is not None else ""
        self.st_fps.setText(f"⚠ no pictures for {eng.silent_s:.0f} s" if eng.silent_s else
                            f"{eng.fps:6.1f} fps  {roi}  frames {eng.frames}  "
                            f"dropped {ctx.camera.dropped_frames() if ctx.camera else 0}")
        if bool(eng.silent_s) != self._was_silent:
            self._was_silent = bool(eng.silent_s)
            self.log(f"⚠ No pictures from the camera for {eng.silent_s:.0f} s. Check its cable, then disconnect and "
                     "connect it again. If that does not help: disconnect, unplug the camera, plug it in and connect "
                     f"it.{' (' + eng.error + ')' if eng.error else ''}" if eng.silent_s
                     else "The camera sends pictures again")
        if ctx.camera is not None and ctx.camera.settings_changed:
            ctx.camera.settings_changed = False
            self.capture._show_camera_values()
        rs = eng.record_status()
        self.show_recording()
        self.st_rec.setText(self.sequence.progress_text(rs) + f"  queue {rs['queue'] * 100:.0f}%" if rs else "")
        lk = ctx.lock
        self.st_lock.setText(f"  lock: {lk.state}" if lk else "")

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        if not self._tabs_fitted:  # once the window has its real (maximized) size
            self._tabs_fitted = True
            QTimer.singleShot(0, lambda: self._fit_tabs_width(first=True))

    def _fit_tabs_width(self, first: bool = False) -> None:
        """Make the side pane just wide enough for the rows of tabs and for every page (no sideways scrolling). Again
        when a camera is connected: its controls can need more room. It never gets narrower by itself."""
        if self._tabs_dragged:
            return
        bar = self._scroll[self.setup].verticalScrollBar().sizeHint().width()
        need = max(self.tabs.head_width(), max(p.minimumSizeHint().width() for p in self.panels) + bar + 4)  # (4: frames)
        total = sum(self._split.sizes())
        need = min(need, total - 400)  # always leave room for the live view
        if first or need > self._split.sizes()[1]:
            self._split.setSizes([total - need, need])

    def closeEvent(self, e) -> None:  # noqa: N802
        ctx = self.ctx
        what = self._still_recording()
        if what and not ask_close(self, what):
            e.ignore()
            return
        report.on_error = None
        notices.show_with(None)
        if self._help is not None:
            self._help.close()
        self.timer.stop()
        self.slow.stop()
        self._mount_connecting = None  # a connect still running lets go of the mount when it finishes
        # the mount first, and each step on its own: one that fails must not leave the mount moving or a file open
        steps = [lambda: self.mount_panel.stop_everything(wait=True), self.moon._stop_tracker, self.flats.abort,
                 self._snapshots.shutdown]
        if ctx.sequencer and ctx.sequencer.active:
            steps.append(ctx.sequencer.stop)
        steps += [x.stop for x in (ctx.engine,) if x]
        steps += [x.close for x in (ctx.camera,) if x]
        steps += [x.disconnect for x in (ctx.mount,) if x]
        steps += [x.close for x in (ctx.fake_server,) if x]
        if self._mount_leaving is not None:  # (a mount that was disconnected a moment ago may still slow down)
            steps.append(lambda t=self._mount_leaving: t.join(30.0))
        for step in steps + [self.save_settings]:
            try:
                step()
            except Exception:  # noqa: BLE001
                log.exception("closing")
        self.bridge.closed = True
        self.night.set(False)  # (the setting is saved: it comes back at the next start)
        super().closeEvent(e)

    def save_settings(self) -> None:
        """Copy the values of all tabs into the settings and write settings.json (config.SETTINGS_FILE)."""
        s = self.ctx.settings
        try:
            self.capture.store_settings(s)
            self.mount_panel.store_settings(s)
            s.max_frames = int(self.sequence.frames.value())
            s.max_seconds = self.sequence.seconds.value()
            s.seconds_auto = self.sequence.seconds_auto.isChecked()
            s.repeat_count = int(self.sequence.repeat.value())
            s.interval_s = self.sequence.interval.value() * 60
            s.split_mode = self.sequence.split.currentData()
            s.split_seconds = self.sequence.split_s.value()
            s.frame_log = self.sequence.frame_log.isChecked()
            s.end_sound = self.sequence.sound.isChecked()
            s.lookback_s = self.sequence.lookback.value()
            s.seeing_trigger = self.sequence.trigger.isChecked()
            s.seeing_limit = self.sequence.limit.value()
            s.seeing_hold_s = self.sequence.hold.value()
            s.focus_metric = self.focus.metric_combo.currentText()
            s.moon_diam_arcmin = self.mosaic.diam.value()
            s.moon_diam_auto = self.mosaic.diam_auto.isChecked()
            s.mosaic_skip_night = self.mosaic.skip_night.isChecked()
            s.mosaic_overlap = self.mosaic.overlap.value() / 100
            s.mosaic_limb_margin = self.mosaic.limb_margin.value() / 100
            s.mosaic_frames = int(self.mosaic.frames.value())
            s.mosaic_seconds = self.mosaic.seconds.value()
            s.mosaic_expose_brightest = self.mosaic.expose_brightest.isChecked()
            s.flat_dark_frames = int(self.flats.frames.value())
            s.adc_always_arrow = self.adc.always_arrow.isChecked()
            s.collimation_mode = self.collimation.mode.currentIndex()
            s.collimation_auto = self.collimation.auto.isChecked()
        except Exception:  # noqa: BLE001
            log.exception("collecting settings")  # still save what we have
        s.save()
