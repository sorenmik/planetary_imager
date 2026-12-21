"""The mount connection window: which kind of mount, and how it is reached (port, address, driver...).
"Find my mount" fills it in; ASCOM and INDI get help to install what they need."""
from __future__ import annotations

import logging
import subprocess
import threading

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QProgressDialog, QPushButton, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from ..hardware import connections
from ..hardware.connections import KINDS, SIM_PROTOCOLS
from .panels import tip

log = logging.getLogger(__name__)

LINK_NAMES = {"serial": "USB / serial", "tcp": "WiFi / network", "udp": "WiFi (UDP)"}
BAUDS = ["9600", "19200", "38400", "57600", "115200"]


class _Signals(QObject):
    call = Signal(object)


def _spin(lo: int, hi: int, v: int) -> QSpinBox:
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setValue(int(v))
    return s


class MountDialog(QDialog):
    def __init__(self, parent, settings, kind: str) -> None:
        super().__init__(parent)
        self.setWindowTitle("Mount connection")
        self.settings = settings
        self.params = {k: connections.params_for(settings, k) for k in KINDS}
        self._sig = _Signals()
        self._sig.call.connect(lambda fn: fn())
        self._finding = False
        self._kind = ""
        lay = QVBoxLayout(self)

        top = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.addItems(connections.kind_names())
        self.find_b = QPushButton("Find my mount")
        top.addWidget(QLabel("Mount"))
        top.addWidget(self.kind, 1)
        top.addWidget(self.find_b)
        lay.addLayout(top)
        tip(self.kind, "The kind of mount, or how to reach it (ASCOM, Alpaca, INDI for any other mount).")
        tip(self.find_b, "Look for mounts on the USB/serial ports, on the mounts' own WiFi networks, on Alpaca and "
                         "on INDI. Plug the mount in (or join its WiFi) and switch it on first. Takes a few "
                         "seconds; it only asks each device who it is.")
        self.blurb = QLabel("")
        self.blurb.setWordWrap(True)
        lay.addWidget(self.blurb)

        self.found = QListWidget()
        self.found.setVisible(False)
        self.found.setMaximumHeight(130)
        self.use_b = QPushButton("Use this mount")
        self.use_b.setVisible(False)
        self.find_status = QLabel("")
        self.find_status.setWordWrap(True)
        lay.addWidget(self.find_status)
        lay.addWidget(self.found)
        lay.addWidget(self.use_b)
        tip(self.found, "The mounts found. Pick one and press 'Use this mount' (or double-click it).")
        tip(self.use_b, "Fill in the connection of the selected mount.")
        self.find_b.clicked.connect(self._find)
        self.use_b.clicked.connect(self._use_found)
        self.found.itemDoubleClicked.connect(lambda _: self._use_found())

        self.pages = QStackedWidget()
        lay.addWidget(self.pages, 1)
        self._page = {}
        self._build_none()
        self._build_sim()
        self._build_link()
        self._build_ascom()
        self._build_alpaca()
        self._build_indi()

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        tip(bb.button(QDialogButtonBox.StandardButton.Ok), "Keep these settings (connect with the toolbar's "
                                                           "'Connect mount').")
        tip(bb.button(QDialogButtonBox.StandardButton.Cancel), "Close without changing anything.")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.kind.currentTextChanged.connect(self._kind_changed)
        self.kind.setCurrentText(kind if kind in connections.kind_names() else "None")
        self._kind_changed(self.kind.currentText())
        self.resize(560, 460)

    # -- pages ----------------------------------------------------------------------------
    def _build_none(self) -> None:
        w = QWidget()
        self._page["None"] = self.pages.addWidget(w)

    def _build_sim(self) -> None:
        w = QWidget()
        f = QFormLayout(w)
        self.protocol = QComboBox()
        self.protocol.addItems(SIM_PROTOCOLS)
        f.addRow("Protocol", self.protocol)
        tip(self.protocol, "Direct: the simulated mount itself.\nThe others put the simulated mount behind a "
                           "simulated controller of that kind, driven by the app's real driver for it: a way to "
                           "try a driver without the mount.")
        self._page["Simulator"] = self.pages.addWidget(w)

    def _build_link(self) -> None:
        w = QWidget()
        f = QFormLayout(w)
        self.link = QComboBox()
        self.serial_port = QComboBox()
        self.serial_port.setEditable(True)
        self.refresh_b = QPushButton("⟳")
        self.refresh_b.setAccessibleName("Scan the serial ports again")
        row = QHBoxLayout()
        row.addWidget(self.serial_port, 1)
        row.addWidget(self.refresh_b)
        self.baud = QComboBox()
        self.baud.setEditable(True)
        self.host = QLineEdit()
        self.net_port = _spin(1, 65535, 9999)
        f.addRow("Connection", self.link)
        self._port_row = QWidget()
        self._port_row.setLayout(row)
        f.addRow("Port", self._port_row)
        f.addRow("Speed (baud)", self.baud)
        f.addRow("Address", self.host)
        f.addRow("Network port", self.net_port)
        self._link_form = f
        tip(self.link, "USB / serial: a cable to the mount (or its hand controller).\nWiFi / network: the "
                       "mount's WiFi (join its network first) or a serial-to-network adapter.")
        tip(self.serial_port, "The serial port of the mount (COM3, /dev/ttyUSB0...). 'Find my mount' fills it "
                              "in.")
        tip(self.refresh_b, "Scan the serial ports again (e.g. after plugging the mount in).")
        tip(self.baud, "Serial speed. The usual value for this mount is filled in; 'Automatic' tries both of "
                       "Sky-Watcher's speeds.")
        tip(self.host, "The mount's network address (IP), e.g. 192.168.4.1.")
        tip(self.net_port, "The mount's network port.")
        self.link.currentIndexChanged.connect(self._link_changed)
        self.refresh_b.clicked.connect(self._fill_ports)
        self._page["link"] = self.pages.addWidget(w)
        self._fill_ports()

    def _build_ascom(self) -> None:
        from ..hardware import ascom

        w = QWidget()
        v = QVBoxLayout(w)
        self.ascom_status = QLabel("")
        self.ascom_status.setWordWrap(True)
        v.addWidget(self.ascom_status)
        f = QFormLayout()
        self.ascom_driver = QComboBox()
        self.ascom_driver.setEditable(True)
        f.addRow("Driver", self.ascom_driver)
        v.addLayout(f)
        row = QHBoxLayout()
        self.choose_b = QPushButton("Choose…")
        self.setup_b = QPushButton("Driver settings…")
        self.install_b = QPushButton("Install ASCOM Platform…")
        self.drivers_b = QPushButton("Find my mount's driver (web)")
        for b in (self.choose_b, self.setup_b, self.install_b, self.drivers_b):
            row.addWidget(b)
        v.addLayout(row)
        v.addStretch(1)
        tip(self.ascom_driver, "The mount's ASCOM driver (its ProgID). Pick it from the list or with ASCOM's "
                               "Chooser.")
        tip(self.choose_b, "Open ASCOM's Chooser to pick the mount's driver.")
        tip(self.setup_b, "Open the chosen driver's own settings window (COM port, site...).")
        tip(self.install_b, "Download the latest ASCOM Platform from the ASCOM Initiative (GitHub, about 140 MB) "
                            "and start its installer. Windows asks for permission.")
        tip(self.drivers_b, "Open ASCOM's list of mount drivers in the browser: install your mount's driver "
                            "after the Platform.")
        self.choose_b.clicked.connect(self._ascom_choose)
        self.setup_b.clicked.connect(self._ascom_setup)
        self.install_b.clicked.connect(self._ascom_install)
        self.drivers_b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(ascom.DRIVERS_PAGE)))
        self._page["ASCOM"] = self.pages.addWidget(w)

    def _build_alpaca(self) -> None:
        w = QWidget()
        f = QFormLayout(w)
        self.alp_host = QLineEdit()
        self.alp_port = _spin(1, 65535, 11111)
        self.alp_dev = _spin(0, 99, 0)
        f.addRow("Address", self.alp_host)
        f.addRow("Port", self.alp_port)
        f.addRow("Device number", self.alp_dev)
        tip(self.alp_host, "The Alpaca server's address ('Find my mount' finds Alpaca servers on this network).")
        tip(self.alp_port, "The Alpaca server's HTTP port.")
        tip(self.alp_dev, "The mount's device number on the server (usually 0).")
        self._page["Alpaca"] = self.pages.addWidget(w)

    def _build_indi(self) -> None:
        w = QWidget()
        v = QVBoxLayout(w)
        self.indi_status = QLabel("")
        self.indi_status.setWordWrap(True)
        v.addWidget(self.indi_status)
        inst = QHBoxLayout()
        self.indi_cmd = QLineEdit()
        self.indi_cmd.setReadOnly(True)
        self.indi_copy = QPushButton("Copy")
        self.indi_install = QPushButton("Install INDI")
        inst.addWidget(self.indi_cmd, 1)
        inst.addWidget(self.indi_copy)
        inst.addWidget(self.indi_install)
        self._indi_inst = QWidget()
        self._indi_inst.setLayout(inst)
        v.addWidget(self._indi_inst)
        f = QFormLayout()
        self.indi_host = QLineEdit()
        self.indi_port = _spin(1, 65535, 7624)
        self.indi_driver = QComboBox()
        self.indi_driver.setEditable(True)
        self.indi_device = QLineEdit()
        self.indi_devport = QLineEdit()
        f.addRow("Server", self.indi_host)
        f.addRow("Port", self.indi_port)
        f.addRow("Driver", self.indi_driver)
        f.addRow("Device", self.indi_device)
        f.addRow("Mount's port", self.indi_devport)
        v.addLayout(f)
        v.addStretch(1)
        tip(self.indi_cmd, "The command that installs INDI on this computer: copy it into a terminal.")
        tip(self.indi_copy, "Copy the install command.")
        tip(self.indi_install, "Install INDI now (your system asks for your password).")
        tip(self.indi_host, "'localhost': INDI on this computer (the app starts it with the driver below). Or "
                            "another computer's address, where INDI already runs (a Raspberry Pi...).")
        tip(self.indi_port, "The INDI server's port (7624).")
        tip(self.indi_driver, "The INDI driver of the mount, started by the app (only for INDI on this "
                              "computer; leave it empty when the server already runs).")
        tip(self.indi_device, "The mount's name on the server; empty: the first mount found.")
        tip(self.indi_devport, "The mount's serial port for the driver (/dev/ttyUSB0...); empty: the driver's "
                               "own setting.")
        self.indi_copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.indi_cmd.text()))
        self.indi_install.clicked.connect(self._indi_install)
        self._page["INDI"] = self.pages.addWidget(w)

    # -- switching kinds ---------------------------------------------------------------------
    def _kind_changed(self, kind: str) -> None:
        if self._kind:
            self._store(self._kind)
        self._kind = kind
        k = KINDS[kind]
        self.blurb.setText(k.blurb)
        p = self.params[kind]
        if kind == "Simulator":
            self.protocol.setCurrentText(p["protocol"])
        elif k.links:
            self.link.blockSignals(True)
            self.link.clear()
            for ln in k.links:
                self.link.addItem(LINK_NAMES[ln], ln)
            self.link.setCurrentIndex(max(0, self.link.findData(p["link"])))
            self.link.blockSignals(False)
            self.baud.clear()
            if kind == "Sky-Watcher":
                self.baud.addItem("Automatic")
            self.baud.addItems(BAUDS)
            self.baud.setCurrentText("Automatic" if not p["baud"] else str(p["baud"]))
            if p["port"]:
                self.serial_port.setCurrentText(p["port"])
            self._link_changed()
        elif kind == "ASCOM":
            self._ascom_refresh()
            self.ascom_driver.setCurrentText(p["prog_id"])
        elif kind == "Alpaca":
            self.alp_host.setText(p["host"])
            self.alp_port.setValue(int(p["port"]))
            self.alp_dev.setValue(int(p["device"]))
        elif kind == "INDI":
            self._indi_refresh()
            self.indi_host.setText(p["host"])
            self.indi_port.setValue(int(p["port"]))
            self.indi_driver.setCurrentText(p["driver"])
            self.indi_device.setText(p["device"])
            self.indi_devport.setText(p["device_port"])
        self.pages.setCurrentIndex(self._page["link" if k.links else kind])

    def _link_changed(self) -> None:
        kind = self._kind
        if not KINDS[kind].links:
            return
        ln = self.link.currentData()
        p = self.params[kind]
        serial = ln == "serial"
        f = self._link_form
        for wdg, show in ((self._port_row, serial), (self.baud, serial), (self.host, not serial),
                          (self.net_port, not serial)):
            wdg.setVisible(show)
            f.labelForField(wdg).setVisible(show)
        if not serial:
            key = "udp_port" if ln == "udp" else "tcp_port"
            self.host.setText(str(p.get("host", "")))
            self.net_port.setValue(int(p.get(key) or KINDS[kind].defaults.get(key) or 1))

    def _store(self, kind: str) -> None:
        """The widgets' values into the working copy of `kind`'s settings."""
        k, p = KINDS[kind], self.params[kind]
        if kind == "Simulator":
            p["protocol"] = self.protocol.currentText()
        elif k.links:
            ln = self.link.currentData() or p["link"]
            p["link"] = ln
            if ln == "serial":
                p["port"] = self.serial_port.currentText().strip()
                b = self.baud.currentText().strip()
                p["baud"] = int(b) if b.isdigit() else 0 if kind == "Sky-Watcher" else KINDS[kind].defaults["baud"]
            else:
                p["host"] = self.host.text().strip()
                p["udp_port" if ln == "udp" else "tcp_port"] = self.net_port.value()
        elif kind == "ASCOM":
            p["prog_id"] = self._ascom_prog_id()
        elif kind == "Alpaca":
            p.update(host=self.alp_host.text().strip(), port=self.alp_port.value(), device=self.alp_dev.value())
        elif kind == "INDI":
            p.update(host=self.indi_host.text().strip() or "localhost", port=self.indi_port.value(),
                     driver=self._indi_driver_name(), device=self.indi_device.text().strip(),
                     device_port=self.indi_devport.text().strip())

    def accept(self) -> None:
        self._store(self._kind)
        s = self.settings
        s.mount_params = {**(s.mount_params or {}), **{k: dict(v) for k, v in self.params.items()}}
        s.mount_choice = self._kind
        super().accept()

    def chosen(self) -> str:
        return self._kind

    # -- serial ports -------------------------------------------------------------------------
    def _fill_ports(self) -> None:
        from ..hardware.detect import serial_ports

        cur = self.serial_port.currentText()
        self.serial_port.clear()
        for port, desc in serial_ports():
            self.serial_port.addItem(port)
            self.serial_port.setItemData(self.serial_port.count() - 1, desc, Qt.ItemDataRole.ToolTipRole)
        if cur:
            self.serial_port.setCurrentText(cur)

    # -- Find my mount ------------------------------------------------------------------------
    def _find(self) -> None:
        if self._finding:
            return
        from ..hardware.detect import find_mounts

        self._finding = True
        self.find_b.setEnabled(False)
        self.found.clear()
        self.found.setVisible(False)
        self.use_b.setVisible(False)

        def say(text: str) -> None:
            self._sig.call.emit(lambda: self.find_status.setText(text))

        def run() -> None:
            try:
                res = find_mounts(say)
            except Exception as e:  # noqa: BLE001
                log.exception("find my mount")
                res = []
                say(f"Searching failed: {e}")
            self._sig.call.emit(lambda: self._found(res))

        threading.Thread(target=run, daemon=True, name="find-my-mount").start()

    def _found(self, res) -> None:
        self._finding = False
        self.find_b.setEnabled(True)
        for f in res:
            it = QListWidgetItem(f.label)
            it.setData(Qt.ItemDataRole.UserRole, f)
            self.found.addItem(it)
        if res:
            self.found.setVisible(True)
            self.use_b.setVisible(True)
            self.found.setCurrentRow(0)
        else:
            self.find_status.setText("No mount found. Check that it is switched on and plugged in (or that this "
                                     "computer is on its WiFi), then try again; or fill the connection in "
                                     "below.")

    def _use_found(self) -> None:
        it = self.found.currentItem()
        if it is None:
            return
        f = it.data(Qt.ItemDataRole.UserRole)
        if f.kind not in connections.kind_names():
            return
        self._store(self._kind)
        self.params[f.kind] = {**self.params[f.kind], **f.params}
        self._kind = ""  # do not store the old page over the found values
        self.kind.blockSignals(True)
        self.kind.setCurrentText(f.kind)
        self.kind.blockSignals(False)
        if "port" in f.params and f.params.get("link") == "serial":
            if self.serial_port.findText(f.params["port"]) < 0:
                self.serial_port.addItem(f.params["port"])
        self._kind_changed(f.kind)
        self.find_status.setText(f"Using {f.label}. Press OK, then 'Connect mount'.")

    # -- ASCOM --------------------------------------------------------------------------------
    def _ascom_prog_id(self) -> str:
        i = self.ascom_driver.currentIndex()
        text = self.ascom_driver.currentText().strip()
        if i >= 0 and self.ascom_driver.itemText(i) == text and self.ascom_driver.itemData(i):
            return str(self.ascom_driver.itemData(i))
        return text

    def _ascom_refresh(self) -> None:
        from ..hardware import ascom

        installed = ascom.platform_installed()
        cur = self._ascom_prog_id() or self.params["ASCOM"]["prog_id"]
        self.ascom_driver.clear()
        for prog_id, name in ascom.telescope_drivers():
            self.ascom_driver.addItem(f"{name}  ({prog_id})", prog_id)
        if cur:
            i = self.ascom_driver.findData(cur)
            if i >= 0:
                self.ascom_driver.setCurrentIndex(i)
            else:
                self.ascom_driver.setCurrentText(cur)
        if installed:
            n = self.ascom_driver.count()
            self.ascom_status.setText(f"The ASCOM Platform is installed, with {n} mount driver{'s' if n != 1 else ''}."
                                      " If your mount's driver is missing, install it from its maker (the web "
                                      "button lists them), then press Choose…")
        else:
            self.ascom_status.setText("The ASCOM Platform is not installed. 'Install ASCOM Platform…' downloads it "
                                      "and starts its installer; then install your mount's own ASCOM driver.")
        for b in (self.choose_b, self.setup_b):
            b.setEnabled(installed)
        self.install_b.setText("Install ASCOM Platform…" if not installed else "Update ASCOM Platform…")

    def _ascom_choose(self) -> None:
        from ..hardware import ascom

        try:
            prog_id = ascom.choose(self._ascom_prog_id())
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "ASCOM", str(e))
            return
        if prog_id:
            self.params["ASCOM"]["prog_id"] = prog_id
            self._ascom_refresh()
            i = self.ascom_driver.findData(prog_id)
            if i >= 0:
                self.ascom_driver.setCurrentIndex(i)
            else:
                self.ascom_driver.setCurrentText(prog_id)

    def _ascom_setup(self) -> None:
        from ..hardware import ascom

        prog_id = self._ascom_prog_id()
        if not prog_id:
            QMessageBox.information(self, "ASCOM", "Choose the driver first.")
            return
        try:
            ascom.setup_dialog(prog_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "ASCOM", str(e))

    def _ascom_install(self) -> None:
        from ..hardware import ascom

        if QMessageBox.question(
                self, "Install the ASCOM Platform",
                "Download the latest ASCOM Platform from the ASCOM Initiative's releases on GitHub (about 140 MB) "
                "and start its installer?\n\nWindows asks for permission to install it. After the Platform, "
                "install your mount's own ASCOM driver from its maker.") != QMessageBox.StandardButton.Yes:
            return
        dlg = QProgressDialog("Finding the latest ASCOM Platform…", "Cancel", 0, 100, self)
        dlg.setWindowTitle("ASCOM Platform")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(0)
        cancel = threading.Event()
        dlg.canceled.connect(cancel.set)

        def progress(done: int, total: int) -> None:
            pct = int(done * 100 / total) if total else 0
            self._sig.call.emit(lambda: (dlg.setLabelText(f"Downloading… {done / 1e6:.0f} of {total / 1e6:.0f} MB"),
                                         dlg.setValue(min(99, pct))))

        def run() -> None:
            try:
                rel = ascom.latest_platform()
                path = ascom.download_platform(rel, progress, cancel)
                self._sig.call.emit(lambda: self._ascom_downloaded(dlg, rel, path))
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                self._sig.call.emit(lambda: (dlg.reset(), None if cancel.is_set() else QMessageBox.warning(
                    self, "ASCOM Platform", f"Could not download the ASCOM Platform:\n{msg}\n\nYou can get it "
                                            f"from {ascom.PLATFORM_PAGE}")))

        threading.Thread(target=run, daemon=True, name="ascom-download").start()

    def _ascom_downloaded(self, dlg, rel, path) -> None:
        from ..hardware import ascom

        dlg.setValue(100)
        dlg.reset()
        try:
            ascom.run_installer(path)
        except OSError as e:
            QMessageBox.warning(self, "ASCOM Platform", f"Could not start the installer {path}:\n{e}")
            return
        QMessageBox.information(self, "ASCOM Platform",
                                f"The installer of the ASCOM Platform {rel.version} has started. When it has "
                                "finished, install your mount's ASCOM driver, then press Choose… here.")
        self._ascom_refresh()

    # -- INDI ---------------------------------------------------------------------------------
    def _indi_driver_name(self) -> str:
        i = self.indi_driver.currentIndex()
        text = self.indi_driver.currentText().strip()
        if i >= 0 and self.indi_driver.itemText(i) == text and self.indi_driver.itemData(i):
            return str(self.indi_driver.itemData(i))
        return text

    def _indi_refresh(self) -> None:
        from ..hardware import indi

        cur = self._indi_driver_name() or self.params["INDI"]["driver"]
        self.indi_driver.clear()
        installed = indi.indiserver_path() is not None
        drivers = indi.installed_drivers() if installed else []
        for label, prog in drivers or indi.KNOWN_DRIVERS:
            self.indi_driver.addItem(f"{label}  ({prog})", prog)
        i = self.indi_driver.findData(cur)
        if i >= 0:
            self.indi_driver.setCurrentIndex(i)
        else:
            self.indi_driver.setCurrentText(cur)
        hint = indi.install_hint()
        if installed:
            self.indi_status.setText(f"INDI is installed ({len(drivers)} mount drivers). Pick the mount's driver: "
                                     "the app starts and stops INDI with it.")
            self._indi_inst.setVisible(False)
        else:
            self.indi_status.setText("INDI is not installed on this computer. " + (
                "Install it with the command below, or connect to an INDI server on another computer. "
                if hint.command else "") + hint.note)
            self.indi_cmd.setText(hint.command)
            self._indi_inst.setVisible(bool(hint.command))
            self.indi_install.setVisible(hint.pkexec is not None)
            self._indi_pkexec = hint.pkexec

    def _indi_install(self) -> None:
        cmd = getattr(self, "_indi_pkexec", None)
        if not cmd:
            return
        self.indi_install.setEnabled(False)
        self.indi_status.setText("Installing INDI… (your system asks for your password)")

        def run() -> None:
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)  # noqa: S603
                ok, why = r.returncode == 0, (r.stderr or r.stdout).strip()[-300:]
            except (OSError, subprocess.SubprocessError) as e:
                ok, why = False, str(e)

            def done() -> None:
                self.indi_install.setEnabled(True)
                self._indi_refresh()
                if not ok:
                    QMessageBox.warning(self, "INDI", f"INDI was not installed:\n{why}")

            self._sig.call.emit(done)

        threading.Thread(target=run, daemon=True, name="indi-install").start()
