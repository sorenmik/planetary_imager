"""The tabs beside the live view, in rows: Qt's own tab widget has one row only, and ten tabs in a row made the side pane
half as wide as the picture. The pages are numbered through the rows, and the methods are called as QTabWidget's."""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLineEdit, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from .widgets import tip


class TabButton(QPushButton):
    double_clicked = Signal()

    def __init__(self, title: str) -> None:
        super().__init__(title)
        self.setObjectName("tab")
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # (a click leaves the focus where it was, as with Qt's tabs)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    def mouseDoubleClickEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()


class TabRows(QWidget):
    double_clicked = Signal(int)  # a tab was double-clicked: its index
    menu_wanted = Signal(int, QPoint)  # ... or right-clicked: its index, where on the screen

    def __init__(self, rows: int, corner: QWidget) -> None:
        """corner: a widget at the right end of the tabs."""
        super().__init__()
        self._tabs: list[tuple[TabButton, QWidget, int]] = []  # (tab, page, row), row after row
        self._group = QButtonGroup(self)  # one of them is the current one, whatever its row
        self._head = QWidget()
        head = QHBoxLayout(self._head)
        head.setContentsMargins(4, 2, 4, 2)
        head.setSpacing(4)
        lines = QVBoxLayout()
        lines.setSpacing(0)
        self._rows = []
        for _ in range(rows):
            row = QHBoxLayout()
            row.setSpacing(0)
            row.addStretch(1)
            lines.addLayout(row)
            self._rows.append(row)
        head.addLayout(lines, 1)
        head.addWidget(corner)
        self._stack = QStackedWidget()
        self._stack.setObjectName("tabPages")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._head)
        lay.addWidget(self._stack, 1)

    # -- the tabs ----------------------------------------------------------------------
    def insertTab(self, index: int, page: QWidget, title: str, row: int) -> int:  # noqa: N802
        """Put a page before the index-th (which must fit its row: the pages go row after row)."""
        b = TabButton(title)
        b.clicked.connect(lambda: self.setCurrentWidget(page))
        b.double_clicked.connect(lambda: self.double_clicked.emit(self.indexOf(page)))
        b.customContextMenuRequested.connect(lambda pos: self.menu_wanted.emit(self.indexOf(page), b.mapToGlobal(pos)))
        first = sum(r < row for _, _, r in self._tabs)
        self._rows[row].insertWidget(index - first, b)
        self._tabs.insert(index, (b, page, row))
        self._group.addButton(b)
        self._stack.addWidget(page)
        if len(self._tabs) == 1:
            self.setCurrentIndex(0)
        return index

    def addTab(self, page: QWidget, title: str, row: int) -> int:  # noqa: N802
        return self.insertTab(sum(r <= row for _, _, r in self._tabs), page, title, row)

    def removeTab(self, index: int) -> None:  # noqa: N802
        """Take a page out (it is not deleted). If it was the current one, the next in its row takes its place."""
        b, page, row = self._tabs.pop(index)
        was_current = b.isChecked()
        self._group.removeButton(b)
        self._rows[row].removeWidget(b)
        b.hide()
        for signal in (b.clicked, b.double_clicked, b.customContextMenuRequested):
            signal.disconnect()  # (what they call holds this widget: the last one deleted would take its parent with it)
        b.deleteLater()
        self._stack.removeWidget(page)
        if was_current and self._tabs:
            same = index < len(self._tabs) and self._tabs[index][2] == row
            self.setCurrentIndex(index if same else max(0, index - 1))

    def count(self) -> int:
        return len(self._tabs)

    def widget(self, index: int) -> QWidget | None:
        return self._tabs[index][1] if 0 <= index < len(self._tabs) else None

    def indexOf(self, page: QWidget) -> int:  # noqa: N802
        return next((i for i, (_, p, _) in enumerate(self._tabs) if p is page), -1)

    def currentIndex(self) -> int:  # noqa: N802
        return next((i for i, (b, _, _) in enumerate(self._tabs) if b.isChecked()), -1)

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        if 0 <= index < len(self._tabs):
            b, page, _ = self._tabs[index]
            b.setChecked(True)
            if self._stack.currentWidget() is page:
                return
            self._stack.setCurrentWidget(page)
            # Qt gives the keyboard back to the field that had it when the page was last shown. Not to a text field: a
            # shortcut (R) would be typed into it
            field = page.focusWidget()
            if isinstance(field, QLineEdit):
                field.clearFocus()

    def setCurrentWidget(self, page: QWidget) -> None:  # noqa: N802
        self.setCurrentIndex(self.indexOf(page))

    def tabText(self, index: int) -> str:  # noqa: N802
        return self._tabs[index][0].text() if 0 <= index < len(self._tabs) else ""

    def row(self, index: int) -> int:
        return self._tabs[index][2]

    def tabToolTip(self, index: int) -> str:  # noqa: N802
        return self._tabs[index][0].toolTip()

    def setTabToolTip(self, index: int, text: str) -> None:  # noqa: N802
        tip(self._tabs[index][0], text)

    def head_width(self) -> int:
        """What the widest row of tabs needs."""
        return self._head.minimumSizeHint().width()

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        """Ctrl+Tab and Ctrl+Shift+Tab: the next and the previous tab, as in Qt's tab widget."""
        step = {Qt.Key.Key_Tab: 1, Qt.Key.Key_Backtab: -1}.get(e.key())
        if step and e.modifiers() & Qt.KeyboardModifier.ControlModifier and self._tabs:
            self.setCurrentIndex((self.currentIndex() + step) % len(self._tabs))
            return
        super().keyPressEvent(e)
