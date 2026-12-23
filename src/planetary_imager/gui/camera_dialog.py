"""Camera setup (⚙ next to the camera list): per kind of camera, what it needs. The makers' libraries (the ones the
app cannot include come from the maker's own software, or a file chosen here), the INDI and Alpaca servers, the
ASCOM drivers; "Find my camera" looks for cameras with these settings. The window's layout is the one the mount
setup has too (device_dialog.DeviceDialog)."""
from __future__ import annotations

import dataclasses
import sys

from PySide6.QtWidgets import (QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
                               QMessageBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from ..hardware.cameras import registry
from .device_dialog import DeviceDialog
from .widgets import tip

_HOW = {"bundled": "comes with the app", "installed": "found (the maker's software)", "chosen": "chosen here",
        "missing": "not found"}

#: the kind that holds the brands ToupTek makes cameras for (each with its own copy of ToupTek's library)
TOUPTEK = "ToupTek family"


def camera_kinds() -> dict[str, list[registry.Backend]]:
    """The kinds of camera shown in the window, in the list's order, and the backends of each: the simulator,
    each maker (the ToupTek-made brands together), then ASCOM, Alpaca and INDI."""
    out: dict[str, list[registry.Backend]] = {}
    for b in registry.BACKENDS.values():
        if not b.available():  # (on this system)
            continue
        out.setdefault(TOUPTEK if b.module == ".touptek" else b.label, []).append(b)
    return out


def kind_of(backend: str) -> str:
    """The kind (camera_kinds' name) of a backend key."""
    b = registry.BACKENDS.get(backend)
    if b is None:
        return "Simulator"
    return TOUPTEK if b.module == ".touptek" else b.label



def _and(items: list[str]) -> str:
    """Join names as text: A / A and B / A, B and C."""
    return " and ".join(items) if len(items) < 3 else ", ".join(items[:-1]) + " and " + items[-1]

class CameraDialog(DeviceDialog):
    noun = "camera"
    find_tip = ("Look for connected cameras of every kind, with the settings in this window (a library just "
                "chosen, the servers). Plug the camera in first.")
    ok_tip = "Keep these settings and look for cameras again (connect with the toolbar's 'Connect camera')."

    def __init__(self, parent, settings, kind: str = "Simulator", busy: str | None = None,
                 kept: list | None = None) -> None:
        """busy: the backend of the connected camera, not asked again while it streams (kept: its cameras)."""
        super().__init__(parent, "Camera setup")
        self.settings = settings
        self.busy, self.kept = busy, list(kept or [])
        self.paths: dict[str, str] = dict(getattr(settings, "sdk_paths", None) or {})
        self._chosen: str | None = None
        self._rows: dict[str, tuple[QTableWidget, int]] = {}  # backend key -> its library table and row
        self.kinds = camera_kinds()
        for name, backends in self.kinds.items():
            if name == "Simulator":
                self._build_sim()
            elif name == "ASCOM":
                self._build_ascom()
            elif name == "Alpaca":
                self._build_alpaca()
            elif name == "INDI":
                self._build_indi()
            else:
                self._build_maker(name, backends)
        self.finish(list(self.kinds), kind)
        self.resize(640, 500)

    # -- pages ------------------------------------------------------------------------------------
    def _build_sim(self) -> None:
        sims = [c.model for c in registry.scan(self.settings, ["sim"]).cameras]
        w = QWidget()
        v = QVBoxLayout(w)
        text = QLabel(f"The simulated cameras ({', '.join(sims)}) are always in the camera list. The sky they "
                      "look at, the seeing and the filter are set on the Simulator tab, and so is the Custom "
                      "camera's sensor.")
        text.setWordWrap(True)
        v.addWidget(text)
        v.addStretch(1)
        self.add_page("Simulator", w)

    def _build_maker(self, name: str, backends: list) -> None:
        from ..hardware import sdk_store

        from ..hardware.native import platform_tag

        # included for this computer's platform (a maker's library may be pinned for some platforms only)
        bundled = {a.vendor for a in sdk_store.assets(platform=platform_tag() or "")}
        w = QWidget()
        v = QVBoxLayout(w)
        included = [b for b in backends if b.sdk in bundled]
        if name == TOUPTEK:
            text = ("Each brand has its own copy of ToupTek's library. "
                    + (f"{_and([b.label + chr(39) + 's' for b in included])} come with the app; the others' cannot. "
                       if included else "They cannot come with the app. ")
                    + "For another brand, install its capture software (AltairCapture, ToupSky …) or its driver "
                      "package: the app finds the brand's library there. Or choose the library file, e.g. from "
                      "that software's folder.")
        elif included:
            text = (f"The {name} library comes with the app. Install {name}'s camera driver (Windows) or its udev "
                    "rules (Linux), then plug the camera in.")
        else:
            text = (f"The {name} library cannot come with the app. Install {name}'s own capture software (or its "
                    "driver package): the app finds the library there. Or choose the library file, e.g. from "
                    "the capture software's folder.")
        hint = QLabel(text)
        hint.setWordWrap(True)
        v.addWidget(hint)
        table = QTableWidget(len(backends), 3)
        table.setHorizontalHeaderLabels(["Maker", "Library", ""])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hh = table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        tip(table, "Each library: where the app finds it. 'Choose…' picks another file (for example the one in "
                   "the maker's capture software's folder); 'Default' goes back to the usual search.")
        for row, b in enumerate(backends):
            table.setItem(row, 0, QTableWidgetItem(b.label if b.module != ".touptek" else f"{b.label} ({b.key})"))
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
            table.setCellWidget(row, 2, cell)
            self._rows[b.key] = (table, row)
            self._show(b)
        v.addWidget(table, 1)
        self.add_page(name, w)

    def _build_ascom(self) -> None:
        w = QWidget()
        v = QVBoxLayout(w)
        self.ascom_status = QLabel("")
        self.ascom_status.setWordWrap(True)
        v.addWidget(self.ascom_status)
        self.ascom_list = QListWidget()
        v.addWidget(self.ascom_list, 1)
        self.ascom_setup_b = QPushButton("Driver settings…")
        row = QHBoxLayout()
        row.addWidget(self.ascom_setup_b)
        row.addStretch(1)
        v.addLayout(row)
        tip(self.ascom_list, "The ASCOM camera drivers installed on this computer. Their cameras appear in the "
                             "camera list by themselves.")
        tip(self.ascom_setup_b, "Open the selected driver's own settings window.")
        self.ascom_setup_b.clicked.connect(self._ascom_setup)
        self.add_page("ASCOM", w)

    def _build_alpaca(self) -> None:
        w = QWidget()
        f = QFormLayout(w)
        self.alpaca = QLineEdit(", ".join(registry.params(self.settings, "alpaca").get("servers", []) or []))
        self.alpaca.setPlaceholderText("found by itself; or host:port, …")
        f.addRow("Alpaca servers", self.alpaca)
        tip(self.alpaca, "Alpaca cameras are found by the discovery broadcast. Servers it does not reach (another "
                         "network) can be listed here as host:port, separated by commas.")
        self.add_page("Alpaca", w)

    def _build_indi(self) -> None:
        w = QWidget()
        f = QFormLayout(w)
        p = registry.params(self.settings, "indi")
        self.indi_host = QLineEdit(str(p.get("host") or "localhost"))
        self.indi_port = QSpinBox()
        self.indi_port.setRange(1, 65535)
        self.indi_port.setValue(int(p.get("port") or 7624))
        f.addRow("Server", self.indi_host)
        f.addRow("Port", self.indi_port)
        tip(self.indi_host, "The computer running the INDI server with the camera's driver (this one: localhost; "
                            "a Raspberry Pi: its name or address).")
        tip(self.indi_port, "The INDI server's port (7624).")
        self.add_page("INDI", w)

    # -- kinds ------------------------------------------------------------------------------------
    def kind_blurb(self, kind: str) -> str:
        backends = self.kinds.get(kind, [])
        if kind == TOUPTEK:
            brands = ", ".join(b.label for b in backends if b.key != "toupcam")
            return f"Cameras ToupTek makes, sold under its own name and as {brands}."
        return backends[0].blurb if backends else ""

    def load(self, kind: str) -> None:
        if kind == "ASCOM":
            self._ascom_refresh()
        self.show_page(kind)

    # -- libraries ----------------------------------------------------------------------------------
    def _show(self, b) -> None:
        table, row = self._rows[b.key]
        tmp = type("S", (), {"sdk_paths": self.paths})()
        where, how = registry.library_status(b, tmp)
        item = QTableWidgetItem(f"{_HOW.get(how, how)}: {where}" if how != "missing" or where else _HOW["missing"])
        item.setToolTip(where)
        table.setItem(row, 1, item)

    def library_text(self, key: str) -> str:
        table, row = self._rows[key]
        return table.item(row, 1).text()

    def _choose(self, b) -> None:
        spec = registry.library(b)
        filt = f"{b.label} library ({spec.filename()});;" + ("Libraries (*.dll)" if sys.platform.startswith("win")
                                                             else "Libraries (*.so*)")
        path, _ = QFileDialog.getOpenFileName(self, f"The {b.label} camera library", "", filt)
        if path:
            self.set_library(b.key, path)

    def set_library(self, key: str, path: str | None) -> None:
        """The library file for this backend's maker (None: the usual search)."""
        b = registry.BACKENDS[key]
        if path:
            self.paths[b.sdk] = path
        else:
            self.paths.pop(b.sdk, None)
        for other in self._rows:  # brands that share the maker's library show the change too
            if registry.BACKENDS[other].sdk == b.sdk:
                self._show(registry.BACKENDS[other])

    def _clear(self, b) -> None:
        self.set_library(b.key, None)

    # -- ASCOM -------------------------------------------------------------------------------------
    def _ascom_refresh(self) -> None:
        from ..hardware import ascom

        self.ascom_list.clear()
        drivers = ascom.drivers("Camera")
        for prog_id, name in drivers:
            self.ascom_list.addItem(f"{name}  ({prog_id})")
            self.ascom_list.item(self.ascom_list.count() - 1).setData(256, prog_id)
        if not ascom.platform_installed():
            self.ascom_status.setText("The ASCOM Platform is not installed. Install it and the camera's ASCOM "
                                      "driver (Mount setup → ASCOM can download the Platform).")
        else:
            n = len(drivers)
            self.ascom_status.setText(f"The ASCOM Platform is installed, with {n} camera driver{'s' if n != 1 else ''}"
                                      ". A camera with an ASCOM driver appears in the camera list as 'ASCOM …'.")
        self.ascom_setup_b.setEnabled(bool(drivers))

    def _ascom_setup(self) -> None:
        from ..hardware import ascom

        it = self.ascom_list.currentItem()
        if it is None:
            QMessageBox.information(self, "ASCOM", "Choose a driver in the list first.")
            return
        try:
            ascom.setup_dialog(it.data(256))
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "ASCOM", str(e))

    # -- Find --------------------------------------------------------------------------------------
    def _camera_params(self) -> dict:
        params = dict(getattr(self.settings, "camera_params", None) or {})
        if hasattr(self, "indi_host"):
            params["indi"] = {"host": self.indi_host.text().strip() or "localhost", "port": self.indi_port.value()}
        if hasattr(self, "alpaca"):
            params["alpaca"] = {"servers": [x.strip() for x in self.alpaca.text().split(",") if x.strip()]}
        return params

    def working_settings(self):
        """The settings with this window's values, for a search before OK."""
        return dataclasses.replace(self.settings, sdk_paths=dict(self.paths), camera_params=self._camera_params())

    def _find(self) -> None:
        self._search_settings = self.working_settings()  # read here: the search runs in another thread
        super()._find()

    def search(self, say) -> list:
        which = [b.key for b in registry.backends() if b.key not in ("sim", self.busy)]
        res = registry.scan(self._search_settings, which)
        return [(registry.label(c), c) for c in self.kept + res.cameras]

    def nothing_found(self) -> str:
        return ("No camera found. Check that it is plugged in and that its maker's driver is installed. For a "
                "maker whose library is not included, install the maker's own software, or choose the library "
                "file on the maker's page here (Kind).")

    def use_found(self, ref) -> str:
        self._chosen = ref.key
        self.set_kind(kind_of(ref.backend))
        return f"Using {registry.label(ref)}. Press OK, then 'Connect camera'."

    def chosen(self) -> str | None:
        """The camera picked with 'Use this camera' (its key), or None."""
        return self._chosen

    # -- OK ----------------------------------------------------------------------------------------
    def apply(self) -> None:
        s = self.settings
        s.sdk_paths = dict(self.paths)
        s.camera_params = self._camera_params()
