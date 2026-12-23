"""The setup window of a kind of device, the same for cameras and mounts (⚙ next to the toolbar's lists):

    Kind  [ ZWO                ▾]   [ Find my camera ]
    what this kind is and what it needs
    the devices found                [ Use this camera ]
    ── the chosen kind's own page ──
                                      [ OK ] [ Cancel ]

A subclass adds one page per kind (add_page), says how to look for devices (search) and what using one means
(use_found).
"""
from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from .widgets import tip

log = logging.getLogger(__name__)


class _Signals(QObject):
    call = Signal(object)


class DeviceDialog(QDialog):
    #: what the device is called in the texts: "camera", "mount"
    noun = "device"
    #: what Find looks at, for its tooltip
    find_tip = ""
    #: what OK does, for its tooltip
    ok_tip = ""

    def __init__(self, parent, title: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self._sig = _Signals()
        self._sig.call.connect(lambda fn: fn())
        self._finding = False
        self._kind = ""
        self._page: dict[str, int] = {}
        lay = QVBoxLayout(self)

        top = QHBoxLayout()
        self.kind = QComboBox()
        self.find_b = QPushButton(f"Find my {self.noun}")
        top.addWidget(QLabel("Kind"))
        top.addWidget(self.kind, 1)
        top.addWidget(self.find_b)
        lay.addLayout(top)
        tip(self.kind, f"The kind of {self.noun}: its maker, or the way it is reached (ASCOM, Alpaca, INDI). Each "
                       "kind keeps its own settings below.")
        tip(self.find_b, self.find_tip)
        self.blurb = QLabel("")
        self.blurb.setWordWrap(True)
        lay.addWidget(self.blurb)

        self.find_status = QLabel("")
        self.find_status.setWordWrap(True)
        self.found = QListWidget()
        self.found.setVisible(False)
        self.found.setMaximumHeight(130)
        self.use_b = QPushButton(f"Use this {self.noun}")
        self.use_b.setVisible(False)
        lay.addWidget(self.find_status)
        lay.addWidget(self.found)
        lay.addWidget(self.use_b)
        tip(self.found, f"The {self.noun}s found. Pick one and press 'Use this {self.noun}' (or double-click it).")
        tip(self.use_b, f"Use the selected {self.noun}.")
        self.find_b.clicked.connect(self._find)
        self.use_b.clicked.connect(self._use_found)
        self.found.itemDoubleClicked.connect(lambda _: self._use_found())

        self.pages = QStackedWidget()
        lay.addWidget(self.pages, 1)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        tip(self.buttons.button(QDialogButtonBox.StandardButton.Ok), self.ok_tip)
        tip(self.buttons.button(QDialogButtonBox.StandardButton.Cancel), "Close without changing anything.")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

    def finish(self, kinds: list[str], kind: str) -> None:
        """After the pages are added: the kinds in the list, the one shown first, and the buttons."""
        self.layout().addWidget(self.buttons)
        self.kind.addItems(kinds)
        self.kind.currentTextChanged.connect(self._kind_changed)
        self.kind.setCurrentText(kind if kind in kinds else kinds[0])
        self._kind_changed(self.kind.currentText())

    def add_page(self, kind: str, widget: QWidget) -> None:
        self._page[kind] = self.pages.addWidget(widget)

    def show_page(self, kind: str) -> None:
        self.pages.setCurrentIndex(self._page[kind])

    def chosen_kind(self) -> str:
        return self._kind

    # -- switching kinds (subclasses: blurb(), store(), load()) ---------------------------------
    def _kind_changed(self, kind: str) -> None:
        if self._kind:
            self.store(self._kind)
        self._kind = kind
        self.blurb.setText(self.kind_blurb(kind))
        self.load(kind)

    def set_kind(self, kind: str, store: bool = True) -> None:
        """Show `kind`; store=False: the shown page's widgets are not kept (their kind was just changed)."""
        if not store:
            self._kind = ""
        self.kind.blockSignals(True)
        self.kind.setCurrentText(kind)
        self.kind.blockSignals(False)
        self._kind_changed(kind)

    def kind_blurb(self, kind: str) -> str:
        return ""

    def store(self, kind: str) -> None:
        """The page's widgets into the working copy of `kind`'s settings."""

    def load(self, kind: str) -> None:
        """`kind`'s settings into its page, and show it."""

    # -- Find ------------------------------------------------------------------------------------
    def search(self, say) -> list[tuple[str, object]]:
        """(label, what use_found gets) of every device found; runs in a thread. say(text): progress."""
        return []

    def use_found(self, item) -> str:
        """Use a found device; returns the text for the status line."""
        return ""

    def nothing_found(self) -> str:
        return f"No {self.noun} found."

    def _find(self) -> None:
        if self._finding:
            return
        self._finding = True
        self.find_b.setEnabled(False)
        self.found.clear()
        self.found.setVisible(False)
        self.use_b.setVisible(False)
        self.find_status.setText(f"Looking for {self.noun}s…")

        def say(text: str) -> None:
            self._sig.call.emit(lambda: self.find_status.setText(text))

        def run() -> None:
            try:
                res = self.search(say)
            except Exception as e:  # noqa: BLE001
                log.exception("find my %s", self.noun)
                res = []
                say(f"Searching failed: {e}")
            self._sig.call.emit(lambda: self._found(res))

        threading.Thread(target=run, daemon=True, name=f"find-my-{self.noun}").start()

    def _found(self, res: list[tuple[str, object]]) -> None:
        self._finding = False
        self.find_b.setEnabled(True)
        for label, item in res:
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, item)
            self.found.addItem(it)
        if res:
            self.found.setVisible(True)
            self.use_b.setVisible(True)
            self.found.setCurrentRow(0)
            n = len(res)
            self.find_status.setText(f"{n} {self.noun}{'s' if n != 1 else ''} found.")
        else:
            self.find_status.setText(self.nothing_found())

    def _use_found(self) -> None:
        it = self.found.currentItem()
        if it is None:
            return
        text = self.use_found(it.data(Qt.ItemDataRole.UserRole))
        if text:
            self.find_status.setText(text)
