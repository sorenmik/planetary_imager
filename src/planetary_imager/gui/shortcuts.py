"""The keyboard shortcuts of the main window. One rule for the letters: the letter is more, Shift + the letter is less.

They are plain letters, for one hand in the dark, so they must not get in the way of typing: a text field keeps every
letter, a number box (which takes no letters) lets them through, and an open list uses them to find an entry. A tab in its own
window has them all, and so has the Help window; under a question or a setup window there are none."""
from __future__ import annotations

import html
import time
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QComboBox, QLineEdit

from ..hardware.camera import ControlRange

if TYPE_CHECKING:
    from .main_window import MainWindow

RECORD_AGAIN_S = 1.0  # a second R within this long is a bumped key: it must not end the recording just begun
HELD_S = 0.06  # presses nearer to each other than this come from a key that is held down (some 30 a second) ...
HELD_EVERY_S = 0.15  # ... and take only a step this often: else a second on E is a thousand times the exposure
GAIN_STEP_DB = 1.0

#: a third of a stop from each to the next: three steps are twice (or half) the exposure, as near as round numbers go
EXPOSURES = (1.0, 1.25, 1.6, 2.0, 2.5, 3.2, 4.0, 5.0, 6.4, 8.0)


@dataclass(frozen=True)
class Key:
    keys: tuple[str, ...]  # as Qt writes them
    shown: str
    does: str  # the method of Shortcuts
    text: str
    hold: bool = False  # goes on while the key is held down


KEYS = (
    Key(("R",), "R", "record", "Record, and stop"),
    Key(("S",), "S", "snapshot", "Snapshot: save the picture as a PNG file, also while recording"),
    Key(("P",), "P", "preview", "Preview on or off (not while recording)"),
    Key(("E",), "E", "longer", "Longer exposure (three presses: twice as long)", hold=True),
    Key(("Shift+E",), "Shift + E", "shorter", "Shorter exposure", hold=True),
    Key(("G",), "G", "gain_up", "More gain", hold=True),
    Key(("Shift+G",), "Shift + G", "gain_down", "Less gain", hold=True),
    Key(("A",), "A", "auto", "Auto once: exposure and gain (only the gain while the exposure is fixed)"),
    Key(("+", "="), "+", "zoom_in", "Zoom in", hold=True),  # (=: the same key without Shift on an English keyboard)
    Key(("-",), "−", "zoom_out", "Zoom out", hold=True),
    Key(("Z",), "Z", "fit", "Zoom: the whole picture, or 100 %"),
    Key(("N",), "N", "night", "Night mode: everything but the live picture in red, or back"),
    Key(("F1",), "F1", "show_list", "Open or close this list"),
)
LETTERS = {Qt.Key(ord(k.keys[0][-1])) for k in KEYS if k.keys[0][-1].isalpha()}


def list_html() -> str:
    """The Shortcuts tab of the Help window."""
    rows = "".join(f'<tr><td style="padding: 4px 24px 4px 0;"><b>{html.escape(k.shown)}</b></td>'
                   f'<td style="padding: 4px 0;">{html.escape(k.text)}</td></tr>' for k in KEYS)
    return (f"<h2>Keyboard shortcuts</h2><table>{rows}</table>"
            "<p>The exposure and the gain cannot change while recording: every frame of a file has the same settings.</p>"
            "<p>In a text field the letters are text. Press Enter or click the picture to leave the field.</p>"
            '<p>Everything else is in the <a href="user-guide.md">user guide</a>.</p>')


def next_exposure(ms: float, up: bool, lo: float, hi: float) -> float:
    """The next exposure (ms) of the series 1, 1.25, 1.6, 2 … above or below this one, within lo and hi. One within 1 %
    is this one: a camera makes 1.999 of 2."""
    steps = [v * 10.0 ** e for e in range(-3, 8) for v in EXPOSURES]
    new = next((v for v in steps if v > ms * 1.01), hi) if up else next((v for v in reversed(steps) if v < ms / 1.01), lo)
    return round(min(hi, max(lo, new)), 3)


def next_gain(gain: int, up: bool, r: ControlRange) -> int:
    """The gain one decibel up or down on the camera's own scale, at least one step of it."""
    new = round(r.from_db(r.to_db(gain) + (GAIN_STEP_DB if up else -GAIN_STEP_DB)))
    return r.clamp(max(new, gain + 1) if up else min(new, gain - 1))


class _NumberBox(QObject):
    """A number box takes no letters, but keeps them from the shortcuts."""

    def eventFilter(self, w, e) -> bool:  # noqa: N802
        if (e.type() == QEvent.Type.ShortcutOverride and e.key() in LETTERS
                and not e.modifiers() & ~Qt.KeyboardModifier.ShiftModifier):
            e.ignore()
            return True
        return False


class _EnterLeaves(QObject):
    """Enter ends the typing: the box takes what is in it, and lets the keyboard go."""

    def eventFilter(self, w, e) -> bool:  # noqa: N802
        if e.type() == QEvent.Type.KeyPress and e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            QTimer.singleShot(0, w.clearFocus)  # (once the box has done its own with the key)
        return False


class _OpenList(QObject):
    """An open list finds an entry by its first letter: no shortcuts until it closes. (Qt offers a key to the field that
    has the keyboard in the main window before the list gets it, so the list itself cannot keep it.)"""

    def eventFilter(self, w, e) -> bool:  # noqa: N802
        if e.type() in (QEvent.Type.Show, QEvent.Type.Hide):
            self.parent().enable(e.type() == QEvent.Type.Hide)
        return False


class Shortcuts(QObject):
    """Made last, when the window has all its tabs."""

    def __init__(self, win: "MainWindow") -> None:
        super().__init__(win)
        self.win = win
        self._recorded = -RECORD_AGAIN_S  # when R was last pressed
        self._came: dict[str, float] = {}  # for each key that can be held down: when it last came ...
        self._stepped: dict[str, float] = {}  # ... and when it last did something
        self._all: list[QShortcut] = []
        for k in KEYS:
            for keys in k.keys:
                s = QShortcut(QKeySequence(keys), win)  # (Qt lets the main window's work in a tab's own window too)
                s.setAutoRepeat(k.hold)
                s.activated.connect(partial(self.press, k))
                self._all.append(s)
        number, enter, opened = _NumberBox(self), _EnterLeaves(self), _OpenList(self)
        for w in win.findChildren(QAbstractSpinBox):
            w.installEventFilter(number)
            w.installEventFilter(enter)
        for w in win.findChildren(QLineEdit):
            if not isinstance(w.parent(), (QAbstractSpinBox, QComboBox)):
                w.installEventFilter(enter)
        for w in win.findChildren(QComboBox):
            w.view().installEventFilter(opened)

    def enable(self, on: bool) -> None:
        for s in self._all:
            s.setEnabled(on)

    def press(self, k: Key) -> None:
        if QApplication.activePopupWidget() is not None:  # (a menu is open)
            return
        if k.hold and self._held(k.does):
            return
        getattr(self, k.does)()

    def _held(self, name: str) -> bool:
        """This press is one too many of a key that is held down."""
        now = time.monotonic()
        held = now - self._came.get(name, -1.0) < HELD_S
        self._came[name] = now
        if held and now - self._stepped.get(name, -1.0) < HELD_EVERY_S:
            return True
        self._stepped[name] = now
        return False

    # -- what the keys do --------------------------------------------------------------
    def record(self) -> None:
        now = time.monotonic()
        if now - self._recorded < RECORD_AGAIN_S:
            return
        if not self.win.rec_btn.isEnabled():
            self.win.view.say("Record: not while the best exposure is being measured")
            return
        self._recorded = now
        self.win.rec_btn.click()

    def snapshot(self) -> None:
        self.win.snapshot()

    def preview(self) -> None:
        if self.win.busy():
            self.win.view.say("The preview stays on until the recording is stopped (R)")
        else:
            self.win.preview_btn.toggle()

    def _may_set(self, what: str, box=None) -> bool:
        """The camera takes a new exposure or gain now. Else the picture says why not."""
        cap = self.win.capture
        why = ("connect a camera first" if cap.ctx.camera is None else
               cap.locked() or ("this camera has no such setting" if box is not None and not box.isEnabled() else ""))
        if why:
            self.win.view.say(f"{what}: {why}")
        else:
            self.win.exposure_bar.take_typed()
        return not why

    def _exposure(self, up: bool) -> None:
        box = self.win.capture.exp
        if not self._may_set("Exposure", box):
            return
        box.interpretText()  # (a number typed, without Enter)
        box.setValue(next_exposure(box.value(), up, box.minimum(), box.maximum()))
        end = box.maximum() if up else box.minimum()
        self.win.view.say(f"Exposure {box.value():.10g} ms"
                          + ((": the camera's longest" if up else ": the camera's shortest") if box.value() == end else ""))

    def _gain(self, up: bool) -> None:
        box = self.win.capture.gain
        if not self._may_set("Gain", box):
            return
        box.interpretText()
        r = self.win.ctx.camera.controls()["gain"]
        box.setValue(next_gain(box.value(), up, r))
        end = r.max if up else r.min
        self.win.view.say(f"Gain {box.value()}" + ((": the highest" if up else ": the lowest") if box.value() == end else ""))

    def longer(self) -> None:
        self._exposure(True)

    def shorter(self) -> None:
        self._exposure(False)

    def gain_up(self) -> None:
        self._gain(True)

    def gain_down(self) -> None:
        self._gain(False)

    def auto(self) -> None:
        b = self.win.capture.ae_once
        if self._may_set(b.text()):
            b.click()
            self.win.view.say(b.text())

    def zoom_in(self) -> None:
        self.win.view.step_zoom(1)

    def zoom_out(self) -> None:
        self.win.view.step_zoom(-1)

    def fit(self) -> None:
        self.win.view.toggle_fit()

    def night(self) -> None:
        self.win.night_b.toggle()

    def show_list(self) -> None:
        self.win.toggle_help("shortcuts")
