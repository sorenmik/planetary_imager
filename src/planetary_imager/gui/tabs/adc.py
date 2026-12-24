"""The ADC tab: the colour dispersion, to set the atmospheric dispersion corrector."""
from __future__ import annotations

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ...hardware.camera import Frame
from ...imaging.adc import AdcAssistant
from ..widgets import Panel, box_plot, style, tip

GRAPH_S = 30  # the graph shows the readings of the last so many seconds


class AdcPanel(Panel):
    title = "ADC"
    tab_tip = "Measures colour dispersion to help you set the ADC."
    pause_while_recording = True

    def __init__(self, win) -> None:
        super().__init__(win)
        lay = QVBoxLayout(self)
        self.big = QLabel("–")
        style(self.big, "adcReadout", "font-size: 26px; font-weight: bold;")
        self.big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.big)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.plot = pg.PlotWidget()
        self.plot.setLabel("left", "dispersion", "px")
        self.plot.setLabel("bottom", "time", "s")
        box_plot(self.plot)
        self.plot.setMouseEnabled(x=False, y=False)  # y range is managed (always includes 0)
        # 0 = no dispersion: the goal, drawn as a distinct line
        self.zero_line = pg.InfiniteLine(pos=0, angle=0, movable=False,
                                         pen=pg.mkPen((90, 220, 120), width=2, style=Qt.PenStyle.DashLine),
                                         label="0 = fully corrected",
                                         labelOpts={"position": 0.97, "color": (90, 220, 120), "anchors": [(1, 1), (1, 1)]})
        self.plot.addItem(self.zero_line)
        self.curve = self.plot.plot(pen=pg.mkPen((255, 120, 80), width=2))
        lay.addWidget(self.plot, 1)
        row = QHBoxLayout()
        b = QPushButton("Reset")
        self.always_arrow = QCheckBox("Always show arrow in preview")
        self.always_arrow.setChecked(win.ctx.settings.adc_always_arrow)
        row.addWidget(b)
        row.addWidget(self.always_arrow)
        lay.addLayout(row)
        howto = QLabel("1) Prisms at zero: rotate the whole ADC until the arrow is parallel to the horizon's vertical "
                     "(level lever horizontal).\n2) Spread the prisms until the arrow is as short as possible. "
                     "Blue is pulled toward the zenith, so the arrow points 'up' in the sky when under-corrected.\n"
                     "Measured on the planet's outline. On Mars, Venus and Mercury it is good to about 0.1–0.2″: when the "
                     "arrow is that short, judge the last bit by the colour fringes in the picture.")
        howto.setWordWrap(True)
        lay.addWidget(howto)
        self.adc = AdcAssistant()
        b.clicked.connect(lambda: (self.adc.reset(), self._update_plot()))
        self.result = None
        self._update_plot()
        tip(self.big, "Measured atmospheric dispersion: how far the blue image is shifted from the red one, "
                      "in pixels and arcseconds. Measured on the planet's outline, so that a polar cap or the phase "
                      "does not count. Adjust the ADC to make it as small as possible.")
        tip(self.info, "Direction of the blue→red shift in the image, whether it is getting better, "
                       "and the best value so far.")
        tip(self.plot, f"Dispersion over the last {GRAPH_S} seconds: watch it drop while you adjust the ADC.\n"
                       "The green dashed line at 0 is the goal (no dispersion); the scale always includes it.")
        tip(b, "Clear the history and the best value.")
        tip(self.always_arrow, "Keep measuring and drawing the dispersion arrow on the live view while other tabs "
                               "are open (e.g. while focusing or recording).\nOff: the arrow is shown only while "
                               "the ADC tab is open.")

    @property
    def always_active(self) -> bool:
        return self.always_arrow.isChecked()

    def _update_plot(self) -> None:
        h = self.adc.history
        h = [(t, v) for t, v in h if t >= h[-1][0] - GRAPH_S]
        self.curve.setData([t for t, _ in h], [v for _, v in h])
        top = max(0.5, max(v for _, v in h) * 1.15) if h else 1.0  # at least 0.5 px so seeing jitter is not magnified
        self.plot.setYRange(-0.04 * top, top, padding=0)  # a little below 0 so the zero line is not on the axis

    def on_frame(self, f: Frame) -> None:
        if not f.bayer and f.data.ndim == 2:  # mono: no colours to compare
            self.result = None
            self.big.setText("needs a colour camera")
            self.info.setText("The ADC helper compares the blue and the red image of the planet, so it needs a "
                              "colour camera. With a mono camera, set the ADC with a colour camera first, or "
                              "leave it out: through one filter (R, G, B, IR) there is little dispersion.")
            return
        r = self.adc.update(f.data, f.bayer)
        self.result = (r, f)
        if r is None:
            self.big.setText("no planet")
            return
        if not self.plot_due():
            return
        scale = self.ctx.camera.pixel_scale(self.ctx.settings.effective_focal_mm)
        self.big.setText(f"{r.magnitude:.2f} px  ({r.magnitude * scale:.2f}\")")
        tr = self.adc.trend
        trend = "improving ▼" if tr < -0.005 else "worse ▲" if tr > 0.005 else "steady"
        best = f"{self.adc.best:.2f} px" if self.adc.best is not None else "–"
        self.info.setText(f"direction {r.angle_deg:.0f}° (image frame, 0° = right, 90° = down)\n"
                          f"trend: {trend}    best: {best}")
        self._update_plot()

    def overlay(self, ov) -> None:
        if self.result is None or self.result[0] is None:
            return
        r, f = self.result
        # start the arrow at the planet centre detected in the frame being shown (the green cross): the
        # ADC result can be a few frames old (analysis is throttled) and uses its own (B+R)/2 centre.
        # Surface (Moon, Sun): there is no planet centre, so start it at the middle of the preview.
        if self.win.capture.object_type() == "surface":
            sx, sy = f.roi.x + f.roi.w / 2, f.roi.y + f.roi.h / 2
        elif ov.marker is not None:
            sx, sy = ov.marker
        else:
            sx, sy = f.roi.x + r.center[0], f.roi.y + r.center[1]
        col = QColor(80, 160, 255)
        ov.arrows.append((sx, sy, r.dx * 20, r.dy * 20, col, "B−R ×20"))
        ov.add_legend("arrow", col, "Atmospheric dispersion: blue→red shift ×20 (shrink with ADC)")
