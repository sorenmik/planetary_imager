"""The Focus tab: a sharpness graph, to focus by hand."""
from __future__ import annotations

import time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ...hardware.camera import Frame
from ...imaging.debayer import luma
from ...imaging.metrics import GOOD_FOCUS_PCT, FocusAssistant, sharpness
from .. import theme
from ..widgets import Panel, box_plot, style, tip

GAP_S = 2.0  # no pictures for so long (another tab was open): the curve is not drawn across it


class FocusPanel(Panel):
    title = "Focus"
    tab_tip = "Sharpness graph to help you focus by hand."
    pause_while_recording = True

    def __init__(self, win) -> None:
        super().__init__(win)
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.metric_combo = QComboBox()
        self.metric_combo.addItems(["laplacian", "brenner", "fft"])
        self.metric_combo.setCurrentText(win.ctx.settings.focus_metric)
        b = QPushButton("Reset best")
        b2 = QPushButton("Clear")
        row.addWidget(QLabel("Metric"))
        row.addWidget(self.metric_combo)
        row.addWidget(b)
        row.addWidget(b2)
        lay.addLayout(row)
        self.big = QLabel("–")
        self.big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        style(self.big, "focusReadout", "font-size: 34px; font-weight: bold;")
        lay.addWidget(self.big)
        self.note = QLabel("")
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.plot = pg.PlotWidget()
        self.plot.setLabel("bottom", "time", "s")
        self.plot.setLabel("left", "sharpness")
        box_plot(self.plot)
        self.raw = self.plot.plot(pen=None, symbol="o", symbolSize=3, symbolBrush=(120, 120, 255, 170), symbolPen=None)
        self.smooth = self.plot.plot(pen=pg.mkPen((80, 220, 120), width=2))
        self.best_line = pg.InfiniteLine(angle=0, pen=pg.mkPen((255, 200, 0), style=Qt.PenStyle.DashLine))
        self.plot.addItem(self.best_line)
        lay.addWidget(self.plot, 1)
        howto = QLabel("Turn the focuser slowly one way: the green curve rises, peaks and falls. "
                     "Come back until the reading is green (about 85 % of the best or more: the seeing alone moves it that "
                     "much). Seeing makes single frames jump — trust the green (90th percentile over 1.5 s) curve.")
        howto.setWordWrap(True)
        lay.addWidget(howto)
        self.fa = FocusAssistant()
        self.metric_combo.currentIndexChanged.connect(lambda _: self.fa.clear())
        b.clicked.connect(self.fa.reset_best)
        b2.clicked.connect(self.fa.clear)
        tip(self.metric_combo, "How sharpness is measured (on the planet, not the background):\n"
                               "laplacian: fine edges, a good default.\n"
                               "brenner: brightness steps between nearby pixels, a little less noise-sensitive.\n"
                               "fft: share of fine detail in the image spectrum, good on the Moon.\n"
                               "Changing it clears the graph.")
        tip(b, "Forget the best value so far (e.g. after the seeing changed). "
               "The big % reading is relative to the best.")
        tip(b2, "Clear the graph and the best value.")
        tip(self.big, "Current sharpness as a percentage of the best seen so far. Green: in focus, as well as the seeing "
                      "lets it be told (85 % of the best or more, 90 % with brenner).\nAt first nobody knows where the best "
                      "is: turn the focuser until the curve has gone up and down again.")
        tip(self.note, "What the reading needs before it can be trusted.")
        tip(self.plot, "Sharpness over time.\nBlue dots: single frames (jump with the seeing).\n"
                       "Green: smoothed (90th percentile over 1.5 s), follow this one.\nYellow dashed: best so far.")
        self._t0 = time.monotonic()
        self._taken_with: tuple | None = None  # (exposure, gain, size) of the pictures the best value comes from
        self._changed = False

    def _other_exposure(self, f: Frame) -> bool:
        """Whether this picture's sharpness cannot be compared with the best one's. (A shorter exposure alone raises it:
        less of the seeing is smeared. More gain is more noise, another size other pixels.) Small steps of a continuous auto
        exposure do not count."""
        now = (max(1, f.exposure_us), f.gain, (f.roi.w, f.roi.h, f.roi.bin))
        was = self._taken_with
        if was is None:
            self._taken_with = now
            return False
        if now == was:
            return False
        g = self.ctx.camera.controls().get("gain") if self.ctx.camera is not None else None
        step = 0.02 * (g.max - g.min) if g is not None else 0
        if 1 / 1.15 < now[0] / was[0] < 1.15 and abs(now[1] - was[1]) <= step and now[2] == was[2]:
            return False
        self._taken_with = now
        return True

    def on_frame(self, f: Frame) -> None:
        if not f.exposure_sure:
            return
        if self._other_exposure(f):
            self._changed = self.fa.best > 0
            self.fa.reset_best()
        lum, _ = luma(f.data, 700)
        v = sharpness(lum, self.metric_combo.currentText())
        if not self.fa.samples:
            self._t0 = time.monotonic()  # the graph starts at the first measurement, like ADC and Collimation
        t = time.monotonic() - self._t0
        self.fa.add(t, v)
        if not self.plot_due():
            return
        smp = list(self.fa.samples)
        ts = np.array([s.t for s in smp])
        vals = [s.value for s in smp]
        self.raw.setData(ts, vals)
        # (not across the time another tab was open: that was a flat line)
        self.smooth.setData(ts, [s.smooth for s in smp], connect=np.append(np.diff(ts) < GAP_S, False))
        self.best_line.setValue(self.fa.best)
        # y range with room around the data (autorange hugs it and makes every wiggle look big)
        ref = vals + ([self.fa.best] if self.fa.best > 0 else [])  # best is 0 until known (and after Reset)
        lo, hi = min(ref), max(ref)
        pad = max(0.3 * (hi - lo), 0.1 * abs(hi), 1e-9)
        self.plot.setYRange(max(0.0, lo - pad), hi + pad, padding=0)
        if not self.fa.through_focus():
            self.big.setText(f"<span style='color:{theme.MUTED}; font-size:20px'>Move through focus first</span>")
            self.note.setText(("The exposure, the gain or the ROI changed, so the best value starts again: keep them fixed "
                               "while you focus. " if self._changed else "")
                              + "Turn the focuser until the curve has gone up and down again.")
            return
        self._changed = False
        self.note.setText("")
        pct, good = self.fa.percent_of_best, GOOD_FOCUS_PCT[self.metric_combo.currentText()]
        col = "#3c3" if pct >= good else "#cc3" if pct >= good - 15 else "#c33"
        self.big.setText(f"<span style='color:{col}'>{pct:.0f} %</span> of best")
