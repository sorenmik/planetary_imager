"""Main window: device connection toolbar, live view, side tabs, status bar."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox, QLabel, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSplitter, QTabWidget,
    QToolBar, QToolButton,
)

from ..capture.engine import CaptureEngine
from ..capture.sequencer import Sequencer
from ..config import Settings
from ..hardware.camera import Camera
from ..hardware.mount import Mount
from .live_view import LiveView, Overlays
from .panels import (
    AdcPanel, CapturePanel, CollimationPanel, FocusPanel, MosaicPanel, MountPanel, SequencePanel, SimulatorPanel,
    copy_tips_to_labels, tip,
)

log = logging.getLogger(__name__)

SIM_MODELS = ["ASI178MC", "ASI120MC", "ASI533MC"]
MOUNT_CHOICES = ["None", "Simulator", "Simulator via OnStep protocol (TCP)", "OnStep (USB serial)", "OnStep (WiFi/TCP)"]


@dataclass
class AppContext:
    settings: Settings
    sky: object | None = None
    camera: Camera | None = None
    engine: CaptureEngine | None = None
    sequencer: Sequencer | None = None
    mount: Mount | None = None
    calibration: object | None = None
    lock: object | None = None
    mosaic: object | None = None
    fake_server: object | None = None


class Bridge(QObject):
    log = Signal(str)
    call = Signal(object)


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings, mode: str | None = None) -> None:
        """mode: None (manual), "sim" (simulated camera + mount, auto-connect) or
        "hardware" (first ZWO camera auto-connected, OnStep preselected)."""
        super().__init__()
        from .. import __version__

        self.setWindowTitle(f"Planetary Imager {__version__}" + (" — SIMULATION" if mode == "sim" else ""))
        if mode == "sim":
            settings.camera_choice = "Simulator ASI178MC"
            settings.mount_choice = "Simulator"
        elif mode == "hardware" and settings.mount_choice.startswith("Simulator"):
            settings.mount_choice = "OnStep (USB serial)"
        self.resize(1500, 950)
        self.ctx = AppContext(settings)
        self.bridge = Bridge()
        self.bridge.log.connect(self.log)
        self.bridge.call.connect(lambda fn: fn())

        # toolbar ---------------------------------------------------------------
        tb = QToolBar("Devices")
        tb.setMovable(False)
        self.addToolBar(tb)
        self.cam_combo = QComboBox()
        self.cam_combo.setMinimumWidth(230)
        self._fill_cameras()
        self.cam_btn = QPushButton("Connect camera")
        self.cam_btn.setCheckable(True)
        self.mount_combo = QComboBox()
        self.mount_combo.addItems(MOUNT_CHOICES)
        self.mount_combo.setCurrentText(settings.mount_choice if settings.mount_choice in MOUNT_CHOICES else "None")
        self.mount_btn = QPushButton("Connect mount")
        self.mount_btn.setCheckable(True)
        self.preview_btn = QPushButton("▶ Preview")
        self.preview_btn.setCheckable(True)
        self.rec_btn = QPushButton("● Record")
        self.rec_btn.setCheckable(True)
        self.rec_btn.setStyleSheet("QPushButton:checked { background: #a22; color: white; }")
        refresh = QPushButton("⟳")
        refresh.setAccessibleName("Rescan cameras")
        refresh.clicked.connect(self._fill_cameras)
        tip(self.cam_combo, "Camera to use. 'Simulator …' cameras work without any hardware.")
        tip(refresh, "Scan again for connected ZWO cameras (e.g. after plugging one in).")
        tip(self.cam_btn, "Connect or disconnect the selected camera.")
        tip(self.mount_combo, "How to reach the mount:\nNone: no mount control.\nSimulator: simulated mount.\n"
                              "Simulator via OnStep protocol: simulated mount driven through the real OnStep "
                              "driver over TCP (for testing).\nOnStep (USB serial) / (WiFi/TCP): the real mount. "
                              "Port and address are in the settings file.")
        tip(self.mount_btn, "Connect or disconnect the selected mount.")
        tip(self.preview_btn, "Start or stop the live image from the camera.")
        tip(self.rec_btn, "Start or stop recording a SER file, using the frame/duration/repeat settings on the "
                          "Sequence tab.")
        for w in (QLabel(" Camera "), self.cam_combo, refresh, self.cam_btn, QLabel("   Mount "), self.mount_combo,
                  self.mount_btn, QLabel("   "), self.preview_btn, self.rec_btn):
            tb.addWidget(w)
        ext = tb.findChild(QToolButton, "qt_toolbar_ext_button")
        if ext is not None:  # "»" shown when the window is too narrow for the toolbar
            tip(ext, "Show the toolbar buttons that do not fit in the window.")
        self.cam_btn.toggled.connect(self.toggle_camera)
        self.mount_btn.toggled.connect(self.toggle_mount)
        self.preview_btn.toggled.connect(self.toggle_preview)
        self.rec_btn.clicked.connect(self.toggle_record)

        # centre ------------------------------------------------------------------
        self.view = LiveView()
        self.view.clicked.connect(self._clicked)
        self.tabs = QTabWidget()
        self.capture = CapturePanel(self)
        self.sequence = SequencePanel(self)
        self.focus = FocusPanel(self)
        self.adc = AdcPanel(self)
        self.mount_panel = MountPanel(self)
        self.mosaic = MosaicPanel(self)
        self.collimation = CollimationPanel(self)
        self.simulator = SimulatorPanel(self)
        self.panels = [self.capture, self.sequence, self.focus, self.adc, self.mount_panel, self.mosaic,
                       self.collimation, self.simulator]
        for p in self.panels:
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setWidget(p)
            i = self.tabs.addTab(sc, p.title)
            self.tabs.setTabToolTip(i, p.tab_tip)
            copy_tips_to_labels(p)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(500)
        tip(self.view, "Live image from the camera.\nClick: pick a lunar feature for lock-on.  "
                       "Mouse wheel: zoom.  Double-click: reset zoom.\n"
                       "The legend in the corner explains the markers (turn it off on the Capture tab).")
        tip(self.logbox, "Messages: connections, saved files, warnings and errors.")
        left = QSplitter(Qt.Orientation.Vertical)
        left.addWidget(self.view)
        left.addWidget(self.logbox)
        left.setSizes([800, 120])
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(self.tabs)
        split.setSizes([1000, 480])
        self.setCentralWidget(split)

        # status bar ----------------------------------------------------------------
        self.st_fps = QLabel("–")
        self.st_rec = QLabel("")
        self.st_lock = QLabel("")
        tip(self.st_fps, "Camera frame rate, image size, frames received and frames dropped.")
        tip(self.st_rec, "Recording progress: frames, seconds and how full the write buffer is "
                         "(if it stays high, the disk is too slow).")
        tip(self.st_lock, "Lock-on state.")
        for w in (self.st_fps, self.st_rec, self.st_lock):
            self.statusBar().addPermanentWidget(w)

        self._last_seq = -1
        self._last_analysis = 0.0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._frame_tick)
        self.timer.start(30)
        self.slow = QTimer(self)
        self.slow.timeout.connect(self._slow_tick)
        self.slow.start(500)
        self.log("Ready. Choose a camera (the simulator works without hardware) and press Connect.")
        if mode is not None:
            QTimer.singleShot(0, lambda: self._autostart(mode))

    def _autostart(self, mode: str) -> None:
        if mode == "hardware":
            zwo = [i for i in range(self.cam_combo.count()) if self.cam_combo.itemText(i).startswith("ZWO")]
            if not zwo:
                QMessageBox.warning(self, "Hardware mode", "No ZWO camera found (or the ASI SDK library is "
                                    "missing — set ZWO_ASI_LIB). Pick a camera manually.")
                return
            self.cam_combo.setCurrentIndex(zwo[0])
            self.cam_btn.setChecked(True)
            self.log(f"Hardware mode: mount preselected as '{self.mount_combo.currentText()}' — "
                     "check the port in settings, then press Connect mount.")
        else:
            self.cam_btn.setChecked(True)
            if self.ctx.camera is not None:
                self.mount_btn.setChecked(True)

    # ------------------------------------------------------------------ logging
    def log(self, msg: str) -> None:
        self.logbox.appendPlainText(time.strftime("%H:%M:%S  ") + msg)

    def log_threadsafe(self, msg: str) -> None:
        self.bridge.log.emit(msg)

    # ------------------------------------------------------------------ devices
    def _fill_cameras(self) -> None:
        cur = self.cam_combo.currentText() or self.ctx.settings.camera_choice
        self.cam_combo.clear()
        self.cam_combo.addItems([f"Simulator {m}" for m in SIM_MODELS])
        try:
            from ..hardware.zwo.zwo_camera import list_cameras

            for i, name in list_cameras(self.ctx.settings.zwo_lib or None):
                self.cam_combo.addItem(f"ZWO #{i} {name}")
        except Exception as e:  # noqa: BLE001
            log.info("ZWO SDK not available: %s", e)
        idx = self.cam_combo.findText(cur)
        if idx >= 0:
            self.cam_combo.setCurrentIndex(idx)

    def toggle_camera(self, on: bool) -> None:
        ctx = self.ctx
        if not on:
            self.preview_btn.setChecked(False)
            self._disconnect_mount_if_sim()
            if ctx.engine:
                ctx.engine.stop()
            if ctx.camera:
                ctx.camera.close()
            ctx.camera = ctx.engine = ctx.sequencer = None
            ctx.sky = None
            self.cam_btn.setText("Connect camera")
            self.log("Camera disconnected")
            for p in self.panels:
                p.on_connected()
            return
        choice = self.cam_combo.currentText()
        try:
            if choice.startswith("Simulator"):
                from ..hardware.sim.camera import SimCamera
                from ..hardware.sim.sky import SimSky

                ctx.sky = SimSky(self.ctx.settings.sim_scene)
                ctx.sky.optics.focal_mm = self.ctx.settings.focal_mm
                cam = SimCamera(ctx.sky, choice.split()[-1])
            else:
                from ..hardware.zwo.zwo_camera import ZwoCamera

                idx = int(choice.split("#")[1].split()[0])
                cam = ZwoCamera(idx, self.ctx.settings.zwo_lib or None)
            cam.open()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Camera", f"Could not open camera:\n{e}")
            self.cam_btn.setChecked(False)
            return
        ctx.camera = cam
        ctx.engine = CaptureEngine(cam)
        ctx.sequencer = Sequencer(ctx.engine)
        self.capture._stab(reapply=self.capture.crop.isChecked())
        ctx.settings.camera_choice = choice
        self.cam_btn.setText("Disconnect camera")
        self.log(f"Connected {cam.info.name}: {cam.info.max_width}×{cam.info.max_height}, "
                 f"{cam.info.pixel_um} µm, {cam.pixel_scale(ctx.settings.focal_mm):.3f}\"/px at "
                 f"{ctx.settings.focal_mm:.0f} mm")
        for p in self.panels:
            p.on_connected()
        self.preview_btn.setChecked(True)

    def _disconnect_mount_if_sim(self) -> None:
        if self.mount_btn.isChecked() and self.mount_combo.currentText().startswith("Simulator"):
            self.mount_btn.setChecked(False)

    def toggle_mount(self, on: bool) -> None:
        ctx, s = self.ctx, self.ctx.settings
        if not on:
            if ctx.lock:
                self.mount_panel.lock_b.setChecked(False)
            if ctx.mosaic and ctx.mosaic.active:
                ctx.mosaic.stop()
            if ctx.mount:
                try:
                    ctx.mount.disconnect()
                except Exception:  # noqa: BLE001
                    pass
            if ctx.fake_server:
                ctx.fake_server.close()
            ctx.mount = ctx.fake_server = ctx.calibration = None
            self.mount_btn.setText("Connect mount")
            return
        choice = self.mount_combo.currentText()
        try:
            if choice == "None":
                raise RuntimeError("choose a mount")
            if choice.startswith("Simulator"):
                if ctx.sky is None:
                    raise RuntimeError("the simulated mount needs the simulated camera (they share one sky)")
                from ..hardware.sim.mount import SimMount

                sim = SimMount(ctx.sky, guide_rate=s.guide_rate)
                if "OnStep" in choice:
                    from ..hardware.onstep import OnStepMount
                    from ..hardware.sim.onstep_server import FakeOnStepServer

                    ctx.fake_server = FakeOnStepServer(sim).start()
                    m = OnStepMount.tcp(ctx.fake_server.host, ctx.fake_server.port, guide_rate=s.guide_rate)
                else:
                    m = sim
            elif choice == "OnStep (USB serial)":
                from ..hardware.onstep import OnStepMount

                m = OnStepMount.serial(s.onstep_port, s.onstep_baud, guide_rate=s.guide_rate)
            else:
                from ..hardware.onstep import OnStepMount

                m = OnStepMount.tcp(s.onstep_host, s.onstep_tcp_port, guide_rate=s.guide_rate)
            m.connect()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Mount", f"Could not connect mount:\n{e}")
            self.mount_btn.setChecked(False)
            return
        ctx.mount = m
        s.mount_choice = choice
        self.mount_btn.setText("Disconnect mount")
        self.log(f"Mount connected: {getattr(m, 'product', '') or m.name}")

    def toggle_preview(self, on: bool) -> None:
        eng = self.ctx.engine
        if eng is None:
            self.preview_btn.setChecked(False)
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
            eng.stop()
            self.preview_btn.setText("▶ Preview")

    def toggle_record(self) -> None:
        seq = self.ctx.sequencer
        if seq is None:
            self.rec_btn.setChecked(False)
            return
        if seq.active or (self.ctx.engine and self.ctx.engine.recording):
            self.sequence.stop()
        else:
            self.sequence.start()

    def _clicked(self, x: float, y: float) -> None:
        self.mount_panel.picked(x, y)

    # ------------------------------------------------------------------ loops
    def _frame_tick(self) -> None:
        eng = self.ctx.engine
        if eng is None:
            return
        f, raw = eng.latest_pair()
        if f is None or f.seq == self._last_seq:
            return
        self._last_seq = f.seq
        self.capture.run_auto_exposure(f)
        now = time.monotonic()
        current = self.panels[self.tabs.currentIndex()]
        if now - self._last_analysis > 0.066:
            self._last_analysis = now
            try:
                current.on_frame(f)
            except Exception:  # noqa: BLE001
                log.exception("panel analysis")
        ov = Overlays()
        if "object" in f.meta:
            ov.marker = f.meta["object"]
        for p in (self.adc, self.collimation):
            if current is p:
                p.overlay(ov)
        self.mount_panel.overlay(ov)
        shown = f
        if raw is not None and raw is not f and self.capture.show_margin.isChecked():
            # stabilising: show everything read from the sensor, with the saved area outlined
            shown = raw
            ov.crop_box = (f.roi.x, f.roi.y, f.roi.w, f.roi.h)
        self.view.overlays = ov
        self.view.set_frame(shown)

    def _slow_tick(self) -> None:
        ctx = self.ctx
        for p in self.panels:
            try:
                p.on_tick()
            except Exception:  # noqa: BLE001
                log.exception("panel tick")
        eng = ctx.engine
        if eng is None:
            self.st_fps.setText("–")
            return
        f = eng.latest()
        roi = f"{f.data.shape[1]}×{f.data.shape[0]}" if f is not None else ""
        self.st_fps.setText(f"{eng.fps:6.1f} fps  {roi}  frames {eng.frames}  "
                            f"dropped {ctx.camera.dropped_frames() if ctx.camera else 0}")
        rs = eng.record_status()
        busy = eng.recording or (ctx.sequencer is not None and ctx.sequencer.active)
        self.rec_btn.setChecked(busy)
        self.st_rec.setText(f"  ● REC {rs['frames']} f / {rs['elapsed']:.1f} s  queue {rs['queue'] * 100:.0f}%"
                            if rs else "")
        lk = ctx.lock
        self.st_lock.setText(f"  lock: {lk.state}" if lk else "")

    def closeEvent(self, e) -> None:  # noqa: N802
        ctx = self.ctx
        try:
            if ctx.lock:
                ctx.lock.stop()
            if ctx.mosaic and ctx.mosaic.active:
                ctx.mosaic.stop()
            if ctx.sequencer and ctx.sequencer.active:
                ctx.sequencer.stop()
            if ctx.engine:
                ctx.engine.stop()
            if ctx.camera:
                ctx.camera.close()
            if ctx.mount:
                ctx.mount.disconnect()
            if ctx.fake_server:
                ctx.fake_server.close()
        finally:
            s = ctx.settings
            s.target = self.capture.target.text()
            s.out_dir = self.capture.out_dir.text()
            s.debayer_on_save = self.capture.debayer.isChecked()
            s.max_frames = self.sequence.frames.value()
            s.max_seconds = self.sequence.seconds.value()
            s.repeat_count = self.sequence.repeat.value()
            s.interval_s = self.sequence.interval.value() * 60
            s.ae_max_exposure_ms = self.capture.ae_max.value()
            s.ae_target = self.capture.ae_target.value() / 100
            s.moon_diam_arcmin = self.mosaic.diam.value()
            s.mosaic_overlap = self.mosaic.overlap.value() / 100
            s.mosaic_frames = self.mosaic.frames.value()
            s.save()
        super().closeEvent(e)
