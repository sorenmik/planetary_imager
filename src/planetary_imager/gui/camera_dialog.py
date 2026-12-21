"""Camera setup: which of the makers' libraries the app uses (the ones the app cannot include come from the maker's
own software, or a file chosen here), and where to look for INDI and Alpaca cameras."""
from __future__ import annotations

import sys

from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QPushButton, QSpinBox, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ..hardware.cameras import registry
from .panels import tip

_HOW = {"bundled": "comes with the app", "installed": "found (the maker's software)", "chosen": "chosen here",
        "missing": "not found"}


class CameraDialog(QDialog):
    def __init__(self, parent, settings) -> None:
        super().__init__(parent)
        self.setWindowTitle("Camera setup")
        self.settings = settings
        self.paths: dict[str, str] = dict(getattr(settings, "sdk_paths", None) or {})
        lay = QVBoxLayout(self)
        intro = QLabel("The app includes the libraries of makers whose licence allows it. For the others, install "
                       "the maker's own capture software (or its driver package), or choose the library file "
                       "here; the camera then appears in the camera list.")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        self.backends = [b for b in registry.backends() if registry.library(b) is not None]
        self.table = QTableWidget(len(self.backends), 3)
        self.table.setHorizontalHeaderLabels(["Maker", "Library", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        tip(self.table, "Each maker's camera library: where the app finds it. 'Choose…' picks another file (for "
                        "example the one in the maker's capture software's folder); 'Default' goes back to the "
                        "usual search.")
        for row, b in enumerate(self.backends):
            self.table.setItem(row, 0, QTableWidgetItem(b.label if b.key == b.sdk and b.module != ".touptek"
                                                        else f"{b.label} ({b.key})"))
            cell = QWidget()
            h = QHBoxLayout(cell)
            h.setContentsMargins(2, 0, 2, 0)
            choose = QPushButton("Choose…")
            clear = QPushButton("Default")
            choose.clicked.connect(lambda _=False, b=b: self._choose(b))
            clear.clicked.connect(lambda _=False, b=b: self._clear(b))
            tip(choose, f"Choose the {b.label} library file ({registry.library(b).filename()}).")
            tip(clear, "Use the library the app finds by itself.")
            h.addWidget(choose)
            h.addWidget(clear)
            self.table.setCellWidget(row, 2, cell)
            self._show(row)
        lay.addWidget(self.table, 1)

        net = QGroupBox("Network cameras")
        f = QFormLayout(net)
        p = registry.params(settings, "indi")
        self.indi_host = QLineEdit(str(p.get("host") or "localhost"))
        self.indi_port = QSpinBox()
        self.indi_port.setRange(1, 65535)
        self.indi_port.setValue(int(p.get("port") or 7624))
        row = QHBoxLayout()
        row.addWidget(self.indi_host, 1)
        row.addWidget(QLabel("port"))
        row.addWidget(self.indi_port)
        f.addRow("INDI server", row)
        tip(self.indi_host, "The computer running the INDI server with the camera's driver (this one: localhost; "
                            "a Raspberry Pi: its name or address).")
        self.alpaca = QLineEdit(", ".join(registry.params(settings, "alpaca").get("servers", []) or []))
        self.alpaca.setPlaceholderText("found by itself; or host:port, …")
        f.addRow("Alpaca servers", self.alpaca)
        tip(self.alpaca, "Alpaca cameras are found by the discovery broadcast. Servers it does not reach (another "
                         "network) can be listed here as host:port, separated by commas.")
        lay.addWidget(net)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        tip(bb.button(QDialogButtonBox.StandardButton.Ok), "Keep these settings and scan for cameras again.")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.resize(720, 520)

    def _show(self, row: int) -> None:
        b = self.backends[row]
        tmp = type("S", (), {"sdk_paths": self.paths})()
        where, how = registry.library_status(b, tmp)
        item = QTableWidgetItem(f"{_HOW.get(how, how)}: {where}" if how != "missing" or where else _HOW["missing"])
        item.setToolTip(where)
        self.table.setItem(row, 1, item)

    def _choose(self, b) -> None:
        spec = registry.library(b)
        filt = f"{b.label} library ({spec.filename()});;" + ("Libraries (*.dll)" if sys.platform.startswith("win")
                                                             else "Libraries (*.so*)")
        path, _ = QFileDialog.getOpenFileName(self, f"The {b.label} camera library", "", filt)
        if path:
            self.paths[b.sdk] = path
            self._show(self.backends.index(b))

    def _clear(self, b) -> None:
        self.paths.pop(b.sdk, None)
        self._show(self.backends.index(b))

    def apply(self) -> None:
        s = self.settings
        s.sdk_paths = dict(self.paths)
        params = dict(getattr(s, "camera_params", None) or {})
        params["indi"] = {"host": self.indi_host.text().strip() or "localhost", "port": self.indi_port.value()}
        servers = [x.strip() for x in self.alpaca.text().split(",") if x.strip()]
        params["alpaca"] = {"servers": servers}
        s.camera_params = params
