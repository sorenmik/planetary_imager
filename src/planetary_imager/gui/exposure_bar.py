"""The strip under the live view: the histogram and the peak in percent of full scale, the exposure, the gain and Auto. It
is seen from every tab: also while focusing or setting the ADC the picture must be neither too dark nor burnt out."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from ..hardware.camera import Frame
from ..imaging.autoexpose import count_clipped, measure_level
from . import theme
from .widgets import _spin, copy_tips_to_labels, style, tip, wheel_scrolls_only

if TYPE_CHECKING:
    from .tabs.capture import CapturePanel

EVERY_S = 0.2  # nobody reads it more often
BINS = 128
LINES = (0.25, 0.5, 0.75)  # of full scale: the histogram's dotted lines
ROOMY = 620  # the strip's width from which the clipped pixels' share fits too


def brightness_counts(d: np.ndarray) -> np.ndarray:
    """How many of the frame's values are in each of BINS equal steps from black to full scale."""
    # A part of the pixels is plenty for a display. The step is odd: 2 or 4 would see one colour of a Bayer sensor only.
    # (bincount is ~10x faster than np.histogram on integer data)
    step = 5 if d.size > 1_000_000 else 3
    sub = np.ascontiguousarray(d[::step, ::step]).ravel()
    return np.bincount(sub >> (1 if d.dtype == np.uint8 else 9), minlength=BINS)[:BINS]


def _small(f: QFont) -> QFont:
    f.setPointSizeF(max(6.0, f.pointSizeF() - 1.5))
    return f


class Histogram(QWidget):
    """The counts on a log scale, from 0 to 100 %, with dotted lines at 25, 50 and 75 %."""

    def __init__(self) -> None:
        super().__init__()
        self.heights: np.ndarray | None = None  # 0..1, from black to full scale
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumWidth(50)
        self.setMaximumWidth(480)

    def show_counts(self, counts: np.ndarray | None) -> None:
        self.heights = None if counts is None else np.log10(counts + 1.0) / max(1.0, np.log10(counts.max() + 1.0))
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        w, base = self.width() - 1.0, self.height() - 1.0
        p.fillRect(self.rect(), QColor(theme.FIELD))
        if self.heights is not None:
            x = np.linspace(0, w, BINS + 1)
            top = base - self.heights * (base - 2)
            edge = QPolygonF([QPointF(a, t) for i, t in enumerate(top) for a in (x[i], x[i + 1])])
            fill = QColor(theme.ORANGE)
            fill.setAlpha(80)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawPolygon(QPolygonF([QPointF(0, base), *edge, QPointF(w, base)]))
            p.setPen(QPen(QColor(theme.ORANGE), 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline(edge)
        p.setPen(QColor(theme.MUTED))
        p.drawLine(QPointF(0, base), QPointF(w, base))
        p.setPen(QPen(QColor(theme.MUTED), 1, Qt.PenStyle.DotLine))
        for share in LINES:
            x = round(share * w)
            p.drawLine(x, 0, x, int(base))
        p.end()


class ExposureBar(QWidget):
    """The exposure and the gain are the Capture tab's: its boxes talk to the camera, those here follow them and set them."""

    def __init__(self, capture: "CapturePanel") -> None:
        super().__init__()
        self.capture = capture
        self._shown = 0.0
        self._warned: bool | None = None  # whether the level is in the colour of a warning
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Brightness, exposure and gain")
        # (locked while recording, but there to be read: not as faint as elsewhere)
        self.setStyleSheet(f"QSpinBox:disabled, QDoubleSpinBox:disabled {{ color: {theme.MUTED}; }}")
        self.hist = Histogram()
        self.hist.setAccessibleName("Histogram")
        self.peak, self.clipped = QLabel(), QLabel()
        self.exp, self.gain = self._twin(capture.exp), self._twin(capture.gain)
        self.auto_b = QPushButton("Auto")
        self.auto_b.clicked.connect(lambda: capture.win.shortcuts.auto())

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 6, 4)
        lay.setSpacing(10)
        lay.addWidget(self.hist, 1)
        level = QVBoxLayout()
        level.setSpacing(0)
        level.addStretch(1)
        level.addWidget(self.peak)
        level.addWidget(self.clipped)
        level.addStretch(1)
        lay.addLayout(level)
        for name, w in (("Exposure", self.exp), ("Gain", self.gain), ("", self.auto_b)):
            col = QVBoxLayout()
            col.setSpacing(1)
            col.addStretch(1)
            if name:
                lab = QLabel(name)
                lab.setBuddy(w)
                lab.setFont(_small(lab.font()))
                style(lab, "settingName", f"color: {theme.MUTED};")
                col.addWidget(lab)
            col.addWidget(w)
            lay.addLayout(col)
        self.auto_b.setFixedHeight(self.exp.sizeHint().height())
        lay.addStretch()  # (what is left beside the widest histogram)
        self.clear()
        self._tips()
        copy_tips_to_labels(self)
        wheel_scrolls_only(self)  # (the wheel zooms just above: one turn too low must not change the exposure)
        self.hide()  # (it comes and goes with the bar below it)

    def _tips(self) -> None:
        tip(self.hist, "Histogram: how many pixels are how bright (log scale). Left = black, right = full scale; the dotted "
                       "lines are at 25, 50 and 75 %.\n"
                       "A spike at the right edge means clipped (over-exposed) pixels.")
        for w in (self.peak, self.clipped):
            tip(w, "Peak: how bright the brightest part of the object is, in % of full scale. A few brighter pixels "
                   "do not count.\nClipped: how many pixels are at full scale (over-exposed, their detail is lost), and "
                   "their share of the object's pixels.")
        tip(self.auto_b, "Auto once: adjust exposure and gain (only the gain while the exposure is fixed) until the target "
                         "level on the Capture tab is reached, then stop.\nKey: A")

    def _twin(self, box):
        """A second box for a setting of the Capture tab."""
        w = _spin(box.minimum(), box.maximum(), box.value(), box.singleStep(),
                  box.decimals() if isinstance(box, QDoubleSpinBox) else None, box.suffix())
        w.ensurePolished()
        w.setFixedWidth(w.minimumSizeHint().width())
        w.setToolTip(box.toolTip())
        w.setAccessibleDescription(box.accessibleDescription())
        w.valueChanged.connect(box.setValue)
        box.valueChanged.connect(lambda _: self._follow(w, box))
        return w

    @staticmethod
    def _follow(w, box) -> None:
        """Show what the Capture tab's box shows. (Only what differs: a number being typed here stays.)"""
        was = w.blockSignals(True)  # (another camera's range must not send the old value, cut to fit, to the camera)
        if (w.minimum(), w.maximum()) != (box.minimum(), box.maximum()):
            w.setRange(box.minimum(), box.maximum())
        if w.value() != box.value():
            w.setValue(box.value())
        w.blockSignals(was)

    def refresh(self) -> None:
        """What may be changed now, as on the Capture tab (which calls this)."""
        for w, box in ((self.exp, self.capture.exp), (self.gain, self.capture.gain)):
            self._follow(w, box)
            w.setEnabled(box.isEnabled())
        self.auto_b.setEnabled(not self.capture.locked())

    def take_typed(self) -> None:
        """A number typed here, without Enter: use it."""
        self.exp.interpretText()
        self.gain.interpretText()

    def clear(self) -> None:
        """No picture yet from this camera."""
        self.hist.show_counts(None)
        self._show_level("Peak –", "")

    def on_frame(self, f: Frame) -> None:
        now = time.monotonic()
        if now - self._shown < EVERY_S:
            return
        self._shown = now
        self.hist.show_counts(brightness_counts(f.data))
        lv, n = measure_level(f.data, f.bit_depth), count_clipped(f.data, f.bit_depth)
        count = f"{n:,}".replace(",", " ")  # (a thin space between thousands)
        if n >= 1_000_000:
            count = f"{n / 1e6:.1f} M"
        share = f" ({lv.clipped * 100:.2f} %)" if lv.clipped >= 0.0001 and self.width() >= ROOMY else ""
        self._show_level(f"Peak {lv.level * 100:.0f} %", f"{count} clipped{share}" if n else "none clipped", n > 0)

    def _show_level(self, peak: str, clipped: str, warn: bool = False) -> None:
        self.peak.setText(peak)
        self.clipped.setText(clipped)
        if warn != self._warned:
            self._warned = warn
            style(self.peak, "peakLevel", f"color: {theme.ORANGE if warn else theme.TEXT};")
            style(self.clipped, "clippedCount", f"color: {theme.ORANGE if warn else theme.MUTED};")

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        longest = "888 888 clipped" + (" (88.88 %)" if self.width() >= ROOMY else "")
        self.clipped.setFixedWidth(self.clipped.fontMetrics().horizontalAdvance(longest) + 2)  # (so that nothing jumps)
