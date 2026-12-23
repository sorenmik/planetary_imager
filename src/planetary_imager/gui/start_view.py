"""The start screen: over the live view while no camera is connected, the two ways to begin."""
from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from ..credits import HOMEPAGE
from . import theme
from .widgets import style, tip

GUIDE_URL = f"{HOMEPAGE}/blob/main/docs/user-guide.md"
WIDTH = 400


class StartView(QFrame):
    def __init__(self, view: QWidget, beside: QWidget, simulator, camera, setup) -> None:
        """view: the live view it lies on; beside: the Object view in its corner, not to be covered. The rest are
        called by the buttons."""
        super().__init__(view)
        self.view, self.beside = view, beside
        style(self, "startView", f"background: rgba(10, 10, 12, 235); border: 1px solid {theme.BORDER}; "
                                 "border-radius: 8px;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 14)
        lay.setSpacing(4)
        title = QLabel("How do you want to start?")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        style(title, "startTitle", "font-size: 15pt; border: none;")
        lay.addWidget(title)
        self.sim_b = QPushButton("Try it with the simulator")
        self.camera_b = QPushButton("Connect my camera")
        self.setup_b = QPushButton("Camera setup…")
        self.guide_b = QPushButton("User guide")
        for b, text in ((self.sim_b, "A simulated telescope, camera and mount. You need nothing."),
                        (self.camera_b, "Plug it in first.")):
            b.setStyleSheet(theme.action_button_stylesheet() + "QPushButton { font-size: 13pt; padding: 12px; }")
            lay.addSpacing(12)
            lay.addWidget(b)
            note = QLabel(text)
            note.setAlignment(Qt.AlignmentFlag.AlignCenter)
            style(note, "startNote", f"color: {theme.MUTED}; border: none;")
            lay.addWidget(note)
        self.state = QLabel("")
        self.state.setWordWrap(True)
        self.state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        style(self.state, "startState", f"color: {theme.ORANGE_HI}; border: none;")
        lay.addWidget(self.state)
        lay.addWidget(self.setup_b, 0, Qt.AlignmentFlag.AlignCenter)
        lay.addSpacing(8)
        self.guide_b.setFlat(True)
        lay.addWidget(self.guide_b, 0, Qt.AlignmentFlag.AlignCenter)
        tip(self.sim_b, "Connect a simulated camera and mount: the object you picked, as a telescope would show it. "
                        "The Simulator tab has its knobs (focus, seeing, wind …).")
        tip(self.camera_b, "Look for cameras and connect the one found. With several, choose yours in the list at the "
                           "top.")
        tip(self.setup_b, "What each kind of camera needs, and 'Find my camera'.")
        tip(self.guide_b, "Open the user guide in the browser.")
        self.sim_b.clicked.connect(simulator)
        self.camera_b.clicked.connect(camera)
        self.setup_b.clicked.connect(setup)
        self.guide_b.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(GUIDE_URL)))
        self.say("")
        view.installEventFilter(self)
        beside.installEventFilter(self)

    def say(self, text: str, setup: bool = False) -> None:
        """A line below the buttons; setup: offer Camera setup too."""
        self.state.setText(text)
        self.state.setVisible(bool(text))
        self.setup_b.setVisible(setup)
        self.place()

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        if e.type() in (e.Type.Resize, e.Type.Show, e.Type.Hide, e.Type.Move):
            self.place()
        return False

    def place(self) -> None:
        """In the middle of the live view, left of the Object view when there is room for both."""
        room = self.view.width()
        if self.beside.isVisibleTo(self.view) and self.beside.x() >= 300:
            room = self.beside.x()
        self.setFixedWidth(max(260, min(WIDTH, room - 16)))
        self.adjustSize()
        self.move(max(0, (room - self.width()) // 2), max(0, (self.view.height() - self.height()) // 2))
