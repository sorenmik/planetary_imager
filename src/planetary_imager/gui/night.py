"""Night mode: every window in red alone, so that the eyes stay used to the dark. Only the live view keeps its colours: the
user has to see what the camera takes. It is dimmed, by as much as the user likes, and red too if they want that (Dimmer).

A layer lies on top of each window. Qt draws a window from the bottom up into one picture (the backing store), and shows
that. When it comes to the layer, everything below is in the picture, and the layer makes it red there: texts, graphs and
pictures, whatever colour they were drawn in. So no other code has to know about night mode, and nothing new can shine
through. (The live view draws its own texts in red: see LiveView.night.)"""
from __future__ import annotations

import ctypes
import sys

import cv2
import numpy as np
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QRegion
from PySide6.QtWidgets import QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel, QSlider, QWidget

from . import theme
from .widgets import style, tip

NAME = "nightLayer"
STRIP_PX = 60_000  # pixels at a time: they fit the processor's cache, which is three times as fast
#: brightness -> red: black stays black and white full red, but red looks darker than white, so the greys in between (the
#: messages, the names of the tabs) are lifted
LIFT = np.interp(np.arange(256), (0, 40, 90, 155, 210, 255), (0, 38, 112, 185, 225, 255)).round().astype(np.uint8)


def redden(px: np.ndarray) -> None:
    """Pixels (rows × columns × blue, green, red, alpha), in place: how bright each looks, in red alone. A pixel that is
    red alone already stays as it is, so it does no harm when one is done twice (at the edge of a part that is redrawn)."""
    rows = max(1, STRIP_PX // max(1, px.shape[1]))
    for y in range(0, px.shape[0], rows):
        part = px[y:y + rows]
        bright = cv2.LUT(cv2.cvtColor(part, cv2.COLOR_BGRA2GRAY), LIFT)
        b, g, r, a = cv2.split(part)
        cv2.copyTo(r, cv2.compare(cv2.bitwise_or(b, g), 0, cv2.CMP_EQ), bright)
        none = np.zeros_like(bright)
        part[...] = cv2.merge((none, none, bright, a))


class _Layer(QWidget):
    def __init__(self, win: QWidget, keep: QWidget) -> None:
        super().__init__(win)
        self.keep = keep if win.isAncestorOf(keep) else None
        self.setObjectName(NAME)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.bar = _red_title_bar(win)
        win.installEventFilter(self)
        self.setGeometry(win.rect())
        self.raise_()
        self.show()

    def eventFilter(self, win, e) -> bool:  # noqa: N802
        if e.type() == QEvent.Type.Resize:
            self.resize(win.size())
        elif e.type() == QEvent.Type.ChildAdded and e.child() is not self:
            self.raise_()
        return False

    def _kept(self) -> QRegion:
        """The live view, without what lies on it (the Object view, the start screen); nothing if it is to be red too."""
        if self.keep is None or self.keep.night_red or not self.keep.isVisible():
            return QRegion()
        at = self.keep.mapTo(self.parentWidget(), QPoint(0, 0))
        kept = QRegion(QRect(at, self.keep.size()))
        for w in self.keep.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
            if w.isVisible():
                kept -= QRegion(w.geometry().translated(at))
        return kept

    def paintEvent(self, e) -> None:  # noqa: N802
        red = e.region() - self._kept()
        p = QPainter(self)
        picture, to_px = p.paintEngine().paintDevice(), p.deviceTransform()
        if isinstance(picture, QImage) and picture.depth() == 32:
            px = np.frombuffer(picture.bits(), np.uint8).reshape(picture.height(), picture.bytesPerLine() // 4, 4)
            w, h = picture.width(), picture.height()
            for r in red:
                q = to_px.mapRect(QRectF(r)).toAlignedRect()  # (with a scaled screen the edges fall between pixels)
                part = px[max(0, q.top()):min(h, q.bottom() + 1), max(0, q.left()):min(w, q.right() + 1)]
                if part.size:
                    redden(part)
        else:  # a picture of another kind (a screen of 16 bits): only the red that is in it already
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
            for r in red:
                p.fillRect(r, QColor(255, 0, 0))
        p.end()


class Night(QObject):
    """Turns night mode on and off for all windows there are, and for those that open meanwhile: lists, menus, tooltips
    and questions are windows too."""

    def __init__(self, keep: QWidget) -> None:
        """keep: stays as it is (the live view)."""
        super().__init__()
        self.keep = keep
        self.on = False

    def set(self, on: bool) -> None:
        if on == self.on:
            return
        self.on = on
        app = QApplication.instance()
        # Windows' own window for choosing a file is white: Qt's instead
        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, on)
        if on:
            app.installEventFilter(self)
        else:
            app.removeEventFilter(self)
        for w in app.topLevelWidgets():
            layer = self._layer(w)
            if on and w.isVisible() and layer is None:
                _Layer(w, self.keep)
            elif not on and layer is not None:
                w.removeEventFilter(layer)
                _title_bar_back(w, layer.bar)
                layer.hide()
                layer.deleteLater()

    def eventFilter(self, w, e) -> bool:  # noqa: N802
        if e.type() == QEvent.Type.Show and isinstance(w, QWidget) and w.isWindow() and self._layer(w) is None:
            _Layer(w, self.keep)
        return False

    @staticmethod
    def _layer(w: QWidget) -> _Layer | None:
        return w.findChild(QWidget, NAME, Qt.FindChildOption.FindDirectChildrenOnly)


class Dimmer(QFrame):
    """On the live view, at the bottom in the middle: how bright the picture is shown in night mode (a slider), and whether
    it is red too. It comes up when night mode is turned on and when the mouse moves over the picture, and goes when it is
    left alone."""

    STAYS_MS = 3000

    def __init__(self, view: QWidget, settings) -> None:
        super().__init__(view)
        self.view, self.settings = view, settings
        self._mouse_at = None
        # a click beside the slider is not one on the picture (that can move the telescope)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        style(self, "dimmer", f"background: rgba(10, 10, 12, 225); border: 1px solid {theme.BORDER}; border-radius: 4px;")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(10)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(10, 100)  # percent
        self.slider.setPageStep(10)
        self.slider.setFixedWidth(140)
        self.slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # (the keyboard stays where it is, also when this goes)
        tip(self.slider, "How bright the live picture is in night mode. Only on the screen: the saved data is not changed.")
        self.percent = QLabel()
        for w in (QLabel("Preview brightness"), self.slider, self.percent):
            w.setToolTip(self.slider.toolTip())
            lay.addWidget(w)
        self.percent.setMinimumWidth(self.percent.fontMetrics().horizontalAdvance("100 %"))
        self.red = QCheckBox("Red")
        self.red.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        tip(self.red, "The live picture in red too, like the rest: best for your eyes, but the colours of the object and of the "
                      "marks are gone. Only on the screen: the saved data is not changed.")
        lay.addWidget(self.red)
        self.red.setChecked(settings.night_red)
        self.red.toggled.connect(self._set)
        self.slider.setValue(settings.night_preview)
        self.slider.valueChanged.connect(self._set)
        self._set()
        self._leave = QTimer(self)
        self._leave.setSingleShot(True)
        self._leave.timeout.connect(self._left_alone)
        self.hide()
        view.installEventFilter(self)

    def _set(self) -> None:
        percent, red = self.slider.value(), self.red.isChecked()
        self.settings.night_preview, self.settings.night_red = percent, red
        self.percent.setText(f"{percent} %")
        self.view.night_light, self.view.night_red = percent / 100, red
        self.view.update()

    def pop_up(self) -> None:
        """Show it for a moment (by day, and without a picture, hide it)."""
        if not (self.view.night and self.view.has_picture()):
            self.hide()
            return
        self._place()
        self.show()
        self.raise_()
        self._leave.start(self.STAYS_MS)

    def _left_alone(self) -> None:
        if self.view.night and (self.underMouse() or self.slider.isSliderDown()):
            self._leave.start(self.STAYS_MS)
        else:
            self.hide()

    def _place(self) -> None:
        self.adjustSize()
        self.move((self.view.width() - self.width()) // 2, self.view.height() - self.height() - 12)

    def eventFilter(self, view, e) -> bool:  # noqa: N802
        if e.type() == QEvent.Type.MouseMove:
            at = e.position()
            if at != self._mouse_at and not e.buttons():  # (Windows also sends moves that are none; not while dragging)
                self.pop_up()
            self._mouse_at = at
        elif e.type() == QEvent.Type.Resize and self.isVisible():
            self._place()
        return False


# -- the title bar, which Windows draws itself ---------------------------------------------
_DARK, _BORDER, _BAR, _TEXT = 20, 34, 35, 36  # DWMWINDOWATTRIBUTE (the colours: Windows 11; older ones refuse them)
_DEFAULT = 0xFFFFFFFF


def _set(win: QWidget, what: int, value: int) -> bool:
    v = ctypes.c_uint32(value)
    return ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(win.winId())), what, ctypes.byref(v), 4) == 0


def _red_title_bar(win: QWidget) -> int | None:
    """Dark, with red text. Returns whether it was dark, to put it back (None: it has none, or not on Windows)."""
    if (sys.platform != "win32" or QApplication.platformName() != "windows"
            or win.windowType() not in (Qt.WindowType.Window, Qt.WindowType.Dialog, Qt.WindowType.Tool)):
        return None
    was = ctypes.c_uint32(0)
    ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(int(win.winId())), _DARK, ctypes.byref(was), 4)
    for what, value in ((_DARK, 1), (_BAR, 0x000018), (_TEXT, 0x0000B0), (_BORDER, 0x000040)):  # (blue, green, red)
        _set(win, what, value)
    return was.value


def _title_bar_back(win: QWidget, was: int | None) -> None:
    if was is not None:
        for what, value in ((_DARK, was), (_BAR, _DEFAULT), (_TEXT, _DEFAULT), (_BORDER, _DEFAULT)):
            _set(win, what, value)
