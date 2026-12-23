"""The Focus tab: a sharpness graph, to focus by hand."""
from __future__ import annotations

import time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ...hardware.camera import Frame
from ...imaging.debayer import luma
from ...imaging.metrics import FocusAssistant, sharpness
from ..widgets import Panel, box_plot, style, tip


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
        self.plot = pg.PlotWidget()
        self.plot.setLabel("bottom", "time", "s")
        self.plot.setLabel("left", "sharpness")
        box_plot(self.plot)
        self.raw = self.plot.plot(pen=None, symbol="o", symbolSize=3, symbolBrush=(120, 120, 255, 120))
        self.smooth = self.plot.plot(pen=pg.mkPen((80, 220, 120), width=2))
        self.best_line = pg.InfiniteLine(angle=0, pen=pg.mkPen((255, 200, 0), style=Qt.PenStyle.DashLine))
        self.plot.addItem(self.best_line)
        lay.addWidget(self.plot, 1)
        howto = QLabel("Turn the focuser slowly one way: the green curve rises, peaks and falls. "
                     "Come back until the reading is close to 100 % of the best. Seeing makes single frames "
                     "jump — trust the green (90th percentile over 1.5 s) curve.")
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
        tip(self.big, "Current sharpness as a percentage of the best seen so far. Green: within 5 % of best.")
        tip(self.plot, "Sharpness over time.\nBlue dots: single frames (jump with the seeing).\n"
                       "Green: smoothed (90th percentile over 1.5 s), follow this one.\nYellow dashed: best so far.")
        self._t0 = time.monotonic()

    def on_frame(self, f: Frame) -> None:
        lum, _ = luma(f.data, 700)
        v = sharpness(lum, self.metric_combo.currentText())
        t = time.monotonic() - self._t0
        self.fa.add(t, v)
        if not self.plot_due():
            return
        smp = list(self.fa.samples)
        ts = np.array([s.t for s in smp])
        vals = [s.value for s in smp]
        self.raw.setData(ts, vals)
        self.smooth.setData(ts, [s.smooth for s in smp])
        self.best_line.setValue(self.fa.best)
        # y range with room around the data (autorange hugs it and makes every wiggle look big)
        ref = vals + ([self.fa.best] if self.fa.best > 0 else [])  # best is 0 until known (and after Reset)
        lo, hi = min(ref), max(ref)
        pad = max(0.3 * (hi - lo), 0.1 * abs(hi), 1e-9)
        self.plot.setYRange(max(0.0, lo - pad), hi + pad, padding=0)
        pct = self.fa.percent_of_best
        col = "#3c3" if pct > 95 else "#cc3" if pct > 80 else "#c33"
        self.big.setText(f"<span style='color:{col}'>{pct:.0f} %</span> of best")
