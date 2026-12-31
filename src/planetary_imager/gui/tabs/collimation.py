"""The Collimation tab: a defocused star, an in-focus star or the planet's limb."""
from __future__ import annotations

import math
import time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout)

from ...hardware.camera import Frame
from ...imaging.collimation import LimbAnalyzer, ScrewModel, analyze_donut, analyze_star, star_kind, tilt_agreement
from ...imaging.debayer import luma
from ...imaging.metrics import sharpness
from ..widgets import Panel, _spin, box_plot, style, tip

# per mode: thresholds of the green / yellow zones and the scale of the target, in the measurement's units
COLLIMATION_MODES = [
    # donut: shadow offset as a fraction of the donut radius (shown in %)
    {"name": "Defocused star (donut)", "key": "donut", "good": 0.02, "warn": 0.05, "span": 0.10, "unit": "%",
     "label": "offset", "avg": 15},
    # in-focus star: against the flare (first ring centroid - core), in FWHM; thresholds tuned on the simulator
    {"name": "In-focus star", "key": "star", "good": 0.30, "warn": 0.45, "span": 0.80, "unit": "",
     "label": "asymmetry", "avg": 60},
    # planet limb: how much softer it is on one side, in radii of the Airy disk (seeing and focus do not change that).
    # Without an error it is up to 0.2: Jupiter's and Mars' own shadow side
    {"name": "Planet limb (hint)", "key": "limb", "good": 0.25, "warn": 0.45, "span": 0.80, "unit": "",
     "label": "flare", "avg": 1},
]
LOOK_EVERY = 3  # frames: how often the picture is looked at to choose the method
SURE_AFTER = 6  # looks in a row that say the same
STAR_ARCSEC = 4.0  # a star in focus is not wider than this, in poor seeing either
HISTORY_S = 300.0  # the graph scrolls over the last 5 minutes (like the Focus graph)
MIN_TURN = 0.02  # recommended turns smaller than this (~7°) are not worth doing
MAX_PHASE_DEG = 50.0  # a planet lit from further to the side has no limb all round (Venus; Mars reaches 47)
LEARN_SAMPLES = 20  # donut measurements averaged per learning step
LEARN_SETTLE_S = 1.0  # ignore frames this long after "Next" (frames already in flight)


class CollimationPanel(Panel):
    title = "Collimation"
    tab_tip = "Collimation helper: defocused star, in-focus star or planet limb."
    pause_while_recording = True

    def __init__(self, win) -> None:
        super().__init__(win)
        from ..collimation_view import CollimationTarget

        s = win.ctx.settings
        lay = QVBoxLayout(self)
        self.mode = QComboBox()
        self.mode.addItems([m["name"] for m in COLLIMATION_MODES])
        self.mode.setCurrentIndex(s.collimation_mode if 0 <= s.collimation_mode < self.mode.count() else 0)
        self.auto = QCheckBox("Choose by the object")
        self.auto.setChecked(s.collimation_auto)
        row = QHBoxLayout()
        row.addWidget(self.mode, 1)
        row.addWidget(self.auto)
        lay.addLayout(row)
        self.big = QLabel("–")
        style(self.big, "collimationReadout", "font-size: 22px; font-weight: bold;")
        self.big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.big)
        self.action = QLabel("")
        style(self.action, "collimationAction", "font-size: 15px; font-weight: bold; color: #fd4;")
        self.action.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.action.setWordWrap(True)
        lay.addWidget(self.action)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.info)
        # fixed heights (2 and 3 lines) so the layout does not jump when the text changes length
        for w, lines in ((self.action, 2), (self.info, 3)):
            w.ensurePolished()  # apply the style sheet font before measuring
            w.setFixedHeight(lines * w.fontMetrics().lineSpacing() + 6)

        self.target = CollimationTarget()
        lay.addWidget(self.target, 3)
        self.plot = pg.PlotWidget()
        self.plot.setMinimumHeight(150)
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.setLabel("bottom", "time", "s")
        self.plot.getAxis("left").enableAutoSIPrefix(False)  # show 0.45, not 450 (x0.001)
        box_plot(self.plot)
        self.bands = []
        for col in ((60, 190, 90, 45), (210, 190, 60, 40), (200, 70, 60, 35)):
            band = pg.LinearRegionItem(values=(0, 1), orientation="horizontal", movable=False,
                                       brush=pg.mkBrush(*col), pen=pg.mkPen(None))
            band.setZValue(-10)
            self.plot.addItem(band)
            self.bands.append(band)
        self.zero_line = pg.InfiniteLine(pos=0, angle=0, movable=False,
                                         pen=pg.mkPen((90, 220, 120), width=2, style=Qt.PenStyle.DashLine),
                                         label="0 = collimated",
                                         labelOpts={"position": 0.97, "color": (90, 220, 120), "anchors": [(1, 1), (1, 1)]})
        self.plot.addItem(self.zero_line)
        self.raw_curve = self.plot.plot(pen=None, symbol="o", symbolSize=3, symbolBrush=(180, 180, 255, 110),
                                        symbolPen=None)
        self.smooth_curve = self.plot.plot(pen=pg.mkPen((255, 255, 255), width=2))
        lay.addWidget(self.plot, 2)

        row = QHBoxLayout()
        self.auto_exp_b = QPushButton("Auto exposure")
        b = QPushButton("Reset")
        row.addWidget(self.auto_exp_b)
        row.addWidget(b)
        lay.addLayout(row)

        # -- screws: positions, learning, recommendation ------------------------------------
        g = QGroupBox("Secondary screws")
        f = QFormLayout(g)
        self.learn_turn = _spin(0.03, 0.5, s.collimation_learn_turn, 0.025, 3, " turn")
        f.addRow("Learning turn", self.learn_turn)
        row = QHBoxLayout()
        self.learn_b = QPushButton("Learn screws…")
        self.next_b = QPushButton("Next ▶")
        self.next_b.setEnabled(False)
        self.forget_b = QPushButton("Forget")
        for w in (self.learn_b, self.next_b, self.forget_b):
            row.addWidget(w)
        f.addRow(row)
        self.learn_status = QLabel("")
        self.learn_status.setWordWrap(True)
        f.addRow(self.learn_status)
        lay.addWidget(g)

        self.help = QLabel("")
        self.help.setWordWrap(True)
        lay.addWidget(self.help)

        self.limb = LimbAnalyzer()
        self._t0 = time.monotonic()
        self._vecs: list[tuple[float, float, float]] = []  # (t, x, y) raw measurements, current mode
        self._series: list[tuple[float, float, float]] = []  # (t, raw magnitude, smoothed magnitude)
        self._tilts: list[tuple[float, float]] = []  # donut brightness slopes, for the cross-check
        self._exp_marks: list = []  # vertical lines in the graph where exposure/gain changed
        self.current: tuple[float, float] | None = None
        self.result = None
        self.learn: dict | None = None
        b.clicked.connect(self.reset)
        self.auto_exp_b.clicked.connect(self.win.capture._ae_start_once)
        self._looks: list[str | None] = []  # what the last looks at the picture said (star_kind)
        self._n = 0
        self.mode.currentIndexChanged.connect(self._mode)
        self.mode.activated.connect(lambda _: self.auto.setChecked(False))  # (picked by hand: it stays)
        self.auto.toggled.connect(lambda on: self.object_changed() if on else None)
        self.learn_turn.valueChanged.connect(lambda v: setattr(self.ctx.settings, "collimation_learn_turn", v))
        self.learn_b.clicked.connect(self.toggle_learning)
        self.next_b.clicked.connect(self.learn_next)
        self.forget_b.clicked.connect(self.forget_learning)
        self._mode()
        self.object_changed()  # (the object of the last session)
        self._update_learn_status()

        tip(self.mode, "Collimation method:\nDefocused star (donut): coarse adjustment, the most reliable; "
                       "needed for learning the screws.\nIn-focus star: fine tuning in good seeing.\n"
                       "Planet limb: a quick hint (direction only) from a planet in focus.")
        tip(self.auto, "Choose the method from the object and the picture: the planet's limb for a planet, and for a star the "
                       "donut or the in-focus star, whichever is seen.\nPicking a method by hand turns this off.")
        tip(self.big, "Main result, averaged over the last measurements. Green / yellow / red as on the target.")
        tip(self.action, "What to do next. With learned screws: which screws to turn, which way and how much "
                         "(⟳ clockwise, ⟲ counter-clockwise, seen from the front of the telescope).")
        tip(self.info, "Details: direction of the error in the image, the same for all three methods: to where a defocused "
                       "star's shadow is off. In focus the flare points to the opposite side.\nFor the donut also the "
                       "brightness cross-check (the ring is brighter on the side the shadow is offset toward).")
        tip(self.target, "Collimation target, oriented like the live image (right = right, down = down).\n"
                         "Big dot: the averaged error now. Small dots: single measurements of the last 10 s; "
                         "a wide scatter means the seeing is too poor to trust the reading.\n"
                         "Green zone = collimated, yellow = close, red = adjust.\nAfter learning the screws, "
                         "dashed arrows show where the dot moves for a clockwise learning turn of each screw "
                         "(this need not point at the screw); the screw(s) to turn are highlighted with the "
                         "turn written on the arrow.")
        tip(self.plot, "Error over time: dots are single measurements, the white line is the average.\n"
                       "After each screw turn the line should step down toward the green band and the 0 line.\n"
                       "Dotted vertical lines: exposure or gain changed there (the average restarts).\n"
                       "The graph scrolls and shows the last 5 minutes.")
        tip(b, "Clear the measurements and the graph, e.g. after a big change.")
        tip(self.auto_exp_b, "Set exposure and gain once (same as Auto once in the Capture tab), e.g. after "
                             "refocusing between the donut and the in-focus star. The exposure then stays fixed, "
                             "so the measurements stay comparable.")
        tip(self.learn_turn, "How far to turn each screw while learning (0.125 = 1/8 turn). Big enough to give "
                             "a clear change, small enough to keep the donut in view.")
        tip(self.learn_b, "Learn what each screw does (donut mode): the donut is measured, you turn screw #1 "
                          "clockwise by the learning turn and press Next, then #2 and #3.\nAfterwards the app "
                          "tells you which screws to turn, which way and how much.\nRepeat after rotating the "
                          "camera.")
        tip(self.next_b, "Press after turning the screw as asked; the donut is then measured again.")
        tip(self.forget_b, "Forget the learned screws (e.g. after rotating the camera).")
        tip(self.learn_status, "Progress of the screw learning, or which screws are learned.")
        tip(self.help, "How to use the selected method.")

    # -- mode / reset ------------------------------------------------------------------
    @property
    def cfg(self) -> dict:
        return COLLIMATION_MODES[self.mode.currentIndex()]

    def reset(self) -> None:
        """Clear everything: averages, graph and markers (Reset button, mode change)."""
        self._restart_average()
        self._series.clear()
        for m in self._exp_marks:
            self.plot.removeItem(m)
        self._exp_marks.clear()
        self.current = None
        self._t0 = time.monotonic()
        self._draw()

    def _restart_average(self) -> None:
        """Start the running averages again but keep the graph (e.g. after an exposure change)."""
        self.limb.reset()
        self._vecs.clear()
        self._tilts.clear()

    def _planet(self) -> bool:
        from ...bodies.catalog import BODIES

        b = BODIES.get(self.win.capture.body_key())
        return b is not None and b.kind == "planet"

    def _choose(self, key: str) -> None:
        self.mode.setCurrentIndex([m["key"] for m in COLLIMATION_MODES].index(key))

    def object_changed(self) -> None:
        """Another object was picked: its method, until the picture says something else (a star before the planet)."""
        self._looks.clear()
        if not self.auto.isChecked() or self.learn is not None:
            return
        if self._planet():
            self._choose("limb")
        elif self.cfg["key"] == "limb":
            self._choose("donut")

    def _look(self, lum, sc: float) -> None:
        """Choose the method from the picture, when it has said the same for a while (seeing, clouds)."""
        self._n += 1
        if not self.auto.isChecked() or self.learn is not None or self._n % LOOK_EVERY:
            return
        arcsec = self.ctx.camera.pixel_scale(self.ctx.settings.effective_focal_mm)
        widest = STAR_ARCSEC
        if self._planet():
            widest = min(widest, self.win.body_view().diameter_arcsec / 2)
        self._looks = (self._looks + [star_kind(lum, widest / arcsec * sc)])[-SURE_AFTER:]
        if len(self._looks) < SURE_AFTER or len(set(self._looks)) > 1:
            return
        kind = self._looks[0] or ("limb" if self._planet() else None)
        if kind is not None and kind != self.cfg["key"]:
            self._choose(kind)

    def _mode(self) -> None:
        if self.learn is not None and self.cfg["key"] != "donut":
            self.cancel_learning("learning needs the donut mode")
        self.reset()
        self.help.setText({
            "donut": "Point at a bright star high in the sky, centre it, defocus until the donut is ~60–120 px "
                     "across. The target shows where the secondary's shadow sits; the ring is thinnest (and "
                     "brightest) on that side. Learn the screws once, then follow the instructions; re-centre "
                     "the star after each turn and repeat with less defocus. Goal: offset < 2 % of the radius.",
            "star": "Fine tuning near focus (good seeing, high frame rate). The arrow in the live image is the average flare "
                    "direction of the first ring relative to the core; it should shrink to noise when "
                    "collimated. The target shows the error, on the opposite side: where the donut shows it too. "
                    "Zones are approximate (tuned on the simulator).",
            "limb": "Image Jupiter/Mars/Saturn in focus. The sharpest frames are collected and the softness of the "
                    "limb is measured all around. A flare always to the same side indicates coma (miscollimation). "
                    "It is given in radii of the telescope's Airy disk. Under 0.25 it says nothing: the planet's own shadow "
                    "side reads up to 0.2. This is only a hint, best near the planet's opposition: check it on a star.",
        }[self.cfg["key"]])
        c = self.cfg
        k = 100 if c["unit"] == "%" else 1
        self.plot.setLabel("left", c["label"], c["unit"])
        for band, (lo, hi) in zip(self.bands, ((0, c["good"]), (c["good"], c["warn"]), (c["warn"], 10 * c["span"]))):
            band.setRegion((lo * k, hi * k))

    # -- measurement -------------------------------------------------------------------
    def on_frame(self, f: Frame) -> None:
        if not f.exposure_sure:
            return
        # a change of exposure/gain (e.g. continuous Auto exposure) changes the brightness profile: restart
        # the running average (don't mix settings) but keep the graph, with a marker where it happened
        settings_now = (f.exposure_us, f.gain)
        if settings_now != getattr(self, "_exp_gain", settings_now):
            self._restart_average()
            if self._series:
                line = pg.InfiniteLine(pos=time.monotonic() - self._t0, angle=90, movable=False,
                                       pen=pg.mkPen((150, 150, 150, 160), style=Qt.PenStyle.DotLine))
                self.plot.addItem(line)
                self._exp_marks.append(line)
        self._exp_gain = settings_now
        lum, (sx, sy) = luma(f.data, 900)
        sc = (sx + sy) / 2  # for sizes (the two differ by well under 1 %)
        self._look(lum, sc)
        key = self.cfg["key"]
        to_sensor = lambda x, y: (f.roi.x + (x + 0.5) / sx - 0.5, f.roi.y + (y + 0.5) / sy - 0.5)  # noqa: E731
        self.result = None
        now = time.monotonic()
        vec = None
        extra = ""
        if key == "donut":
            r = analyze_donut(lum)
            if r is None:
                self._nothing("no donut")
                return
            vec = r.offset_vec
            self._tilts = (self._tilts + [r.tilt])[-self.cfg["avg"]:]
            tilt = tuple(np.mean(self._tilts, axis=0))
            extra = (f"outer radius {r.outer_r / sc:.0f} px · brightness check: "
                     f"{tilt_agreement(self._mean(vec), tilt)}")
            self._learn_sample(vec, now)
        elif key == "star":
            r = analyze_star(lum)
            if r is None:
                self._nothing("no star")
                return
            vec = (-r.vector[0], -r.vector[1])  # the flare points away from where the donut's shadow is off
            extra = f"FWHM {r.fwhm / sc:.1f} px"
        else:
            view = self.win.body_view() if self._planet() else None
            if view is not None and view.phase_angle > MAX_PHASE_DEG:
                self._nothing("use a star")
                self.info.setText(f"{self.win.capture.body.currentText()} is only {view.illuminated * 100:.0f} % lit: its shadow "
                                  "side is soft, whatever the collimation. Point at a bright star")
                return
            self.limb.add(lum, sharpness(lum))
            h = self.limb.result()
            if h is None:
                self.big.setText(f"collecting… {self.limb.count}/10")
                return
            a, s = math.radians(h.angle_deg), self.ctx.settings
            airy = 1.22 * 550e-9 / (s.aperture_mm / 1000) * 206265  # arcsec
            flare = h.flare / sc * self.ctx.camera.pixel_scale(s.effective_focal_mm) / airy
            vec = (-flare * math.cos(a), -flare * math.sin(a))  # (against the flare, as for the star)
            extra = f"stability {h.confidence:.2f}, {h.frames} best of {self.limb.count} frames"
            self._vecs.clear()  # the limb result is already a running estimate

        self._vecs.append((now, vec[0], vec[1]))
        self._vecs = [v for v in self._vecs if now - v[0] < 600][-2000:]
        cur = self._mean(vec)
        self.current = cur
        if not self._series:
            self._t0 = now  # the graph starts at the first measurement, like Focus and ADC
        t = now - self._t0
        self._series.append((t, math.hypot(*vec), math.hypot(*cur)))
        self._series = [p for p in self._series if t - p[0] <= HISTORY_S]  # scrolling window, like Focus
        for m in [m for m in self._exp_marks if t - m.value() > HISTORY_S]:
            self.plot.removeItem(m)
            self._exp_marks.remove(m)
        if key != "donut":
            extra += f" · flare toward {math.degrees(math.atan2(-cur[1], -cur[0])) % 360:.0f}°"
        self._readout(cur, extra)
        if key == "donut":
            self.result = ("donut", to_sensor(*r.outer), r.outer_r / sc, to_sensor(*r.inner), r.inner_r / sc,
                           (cur[0] * r.outer_r / sc * 5, cur[1] * r.outer_r / sc * 5))
        elif key == "star":
            self.result = ("star", to_sensor(*r.peak), r.fwhm / sc, -cur[0], -cur[1])  # (the flare, as it is seen)
        else:
            self.result = ("limb", h)
        if self.plot_due():
            self._draw()

    def _nothing(self, what: str) -> None:
        """Nothing to measure: say what is needed."""
        body = self.win.capture.body.currentText()
        self.big.setText(what)
        self.action.setText("")
        self.info.setText(
            f"{body} cannot be used for collimation: point at a bright star or a planet, and pick it at the top left "
            "(Generic for a star)" if self.win.capture.body_key() in ("moon", "sun") else
            "Point at a bright star and defocus it, or use the method for a planet" if self._planet() else
            "Point at a bright star. In focus or defocused, both can be used. For a planet, pick it at the top left")

    def _mean(self, latest: tuple[float, float]) -> tuple[float, float]:
        n = self.cfg["avg"]
        pts = [(x, y) for _, x, y in self._vecs[-n:]] or [latest]
        m = np.mean(pts, axis=0)
        return float(m[0]), float(m[1])

    def _model(self):
        resp = self.ctx.settings.collimation_screw_response
        if len(resp) != 3:
            return None
        m = ScrewModel([tuple(r) for r in resp])
        return m if m.ok else None

    def _recommend(self, cur) -> list[tuple[int, float]]:
        model = self._model()
        if model is None or self.cfg["key"] != "donut" or math.hypot(*cur) < self.cfg["good"]:
            return []
        return [(i, t) for i, t in model.recommend(cur) if abs(t) >= MIN_TURN]

    def _readout(self, cur: tuple[float, float], extra: str) -> None:
        from ..collimation_view import turn_text

        c = self.cfg
        m = math.hypot(*cur)
        ang = math.degrees(math.atan2(cur[1], cur[0])) % 360
        col = "#3c3" if m < c["good"] else "#cc3" if m < c["warn"] else "#c33"
        val = f"{m * 100:.1f} % of R" if c["unit"] == "%" else f"{m:.2f}"
        if c["key"] == "limb":
            word = ("no flare to one side" if m < c["good"] else
                    "slight flare to one side" if m < c["warn"] else "likely miscollimated")
            self.big.setText(f"<span style='color:{col}'>{word} ({val})</span>")
        else:
            self.big.setText(f"<span style='color:{col}'>{c['label']} {val}</span>")
        tip_ae = ("\nTip: turn off continuous Auto; use Auto exposure after refocusing"
                  if self.win.capture.ae_cont.isChecked() else "")
        self.info.setText(f"error toward {ang:.0f}° in the image (0° = right, 90° = down)\n{extra}{tip_ae}")
        if m < c["good"]:
            self.action.setText("✓ nothing to see here\na star shows smaller errors" if c["key"] == "limb" else
                                "✓ within tolerance\n" + ("try the in-focus star to fine-tune"
                                                           if c["key"] == "donut" else ""))
            return
        rec = self._recommend(cur)
        if rec:
            parts = [f"#{i + 1} {turn_text(t)}" for i, t in rec]
            big = max(abs(t) for _, t in rec) > 0.25
            self.action.setText("Turn " + "  ·  ".join(parts) + ("\nlarge: do half, then re-measure" if big else ""))
        elif c["key"] == "donut":
            self.action.setText("Learn the screws (below)\nto get turn instructions")
        elif c["key"] == "limb":  # (only a hint: nobody should turn a screw because of it)
            self.action.setText("Check it on a star\nbefore you turn a screw")
        else:
            self.action.setText("Adjust the secondary\nuse the donut mode for exact turns")

    # -- drawing -----------------------------------------------------------------------
    def _draw(self) -> None:
        from ..collimation_view import ScrewMark, TargetState, turn_text

        c = self.cfg
        now = time.monotonic()
        trail = [(x, y, (now - t) / 10.0) for t, x, y in self._vecs if now - t < 10.0]
        model = self._model() if c["key"] == "donut" else None
        rec = dict(self._recommend(self.current)) if self.current is not None else {}
        marks = [ScrewMark(f"#{i + 1}", highlight=i in rec, note=turn_text(rec[i]) if i in rec else "",
                           response=tuple(r))
                 for i, r in enumerate(model.responses)] if model else []
        self.target.set_state(TargetState(c["good"], c["warn"], c["span"], c["unit"],
                                          self.current, trail, marks, self.learn_turn.value()))
        k = 100 if c["unit"] == "%" else 1
        if self._series:
            ts = [s[0] for s in self._series]
            self.raw_curve.setData(ts, [s[1] * k for s in self._series])
            self.smooth_curve.setData(ts, [s[2] * k for s in self._series])
            top = max(c["warn"] * 1.3, max(s[1] for s in self._series) * 1.1) * k
            t_end = ts[-1]
        else:
            self.raw_curve.setData([], [])
            self.smooth_curve.setData([], [])
            top = c["warn"] * 1.3 * k
            t_end = 0.0
        self.plot.setYRange(-0.04 * top, top, padding=0)
        self.plot.setXRange(max(0.0, t_end - HISTORY_S), max(t_end, 30.0), padding=0.01)

    # -- learning the screws -----------------------------------------------------------
    def toggle_learning(self) -> None:
        if self.learn is not None:
            self.cancel_learning("cancelled")
            return
        if self.cfg["key"] != "donut":
            self.mode.setCurrentIndex(0)
        self.learn = {"step": 0, "phase": "before", "buf": [], "before": None, "responses": [], "since": 0.0,
                      "turn": self.learn_turn.value()}
        self.learn_b.setText("Cancel learning")
        self.learn_turn.setEnabled(False)
        self._update_learn_status()

    def cancel_learning(self, why: str = "") -> None:
        self.learn = None
        self.learn_b.setText("Learn screws…")
        self.next_b.setEnabled(False)
        self.learn_turn.setEnabled(True)
        self._update_learn_status(f"Learning {why}." if why else "")

    def learn_next(self) -> None:
        L = self.learn
        if L is None or L["phase"] != "wait_turn":
            return
        L["phase"], L["buf"], L["since"] = "after", [], time.monotonic() + LEARN_SETTLE_S
        self.next_b.setEnabled(False)
        self._update_learn_status()

    def forget_learning(self) -> None:
        self.ctx.settings.collimation_screw_response = []
        self.win.save_settings()
        self._update_learn_status("Learned screws forgotten.")
        self._draw()

    def _learn_sample(self, vec: tuple[float, float], now: float) -> None:
        L = self.learn
        if L is None or L["phase"] not in ("before", "after") or now < L["since"]:
            return
        L["buf"].append(vec)
        if len(L["buf"]) < LEARN_SAMPLES:
            self._update_learn_status()
            return
        med = tuple(float(v) for v in np.median(np.array(L["buf"]), axis=0))
        if L["phase"] == "before":
            L["before"] = med
        else:
            d = ((med[0] - L["before"][0]) / L["turn"], (med[1] - L["before"][1]) / L["turn"])
            L["responses"].append(d)
            L["before"] = med  # the next screw starts from here
            L["step"] += 1
            if L["step"] == 3:
                self._finish_learning(L["responses"])
                return
        L["phase"], L["buf"] = "wait_turn", []
        self.next_b.setEnabled(True)
        self._update_learn_status()

    def _finish_learning(self, responses: list) -> None:
        model = ScrewModel(responses)
        self.cancel_learning()
        if not model.ok:
            self._update_learn_status("The three screws moved the shadow in too similar directions (or too "
                                      "little). Repeat with a larger learning turn.")
            return
        self.ctx.settings.collimation_screw_response = [list(r) for r in responses]
        self.win.save_settings()  # keep the learned screws even if the program is not closed normally
        self.win.log("Collimation screws learned: " + ", ".join(
            f"#{i + 1} {math.hypot(*r) * 100:.1f} %/turn toward {math.degrees(math.atan2(r[1], r[0])) % 360:.0f}°"
            for i, r in enumerate(responses)))
        self._update_learn_status()
        self._draw()

    def _update_learn_status(self, msg: str | None = None) -> None:
        L = self.learn
        if msg is not None and L is None:
            self.learn_status.setText(msg)
            return
        if L is None:
            n = len(self.ctx.settings.collimation_screw_response)
            self.learn_status.setText("Screws learned: the target shows what each one does." if n == 3 and
                                      self._model() else "Not learned yet: learn the screws to get turn instructions.")
            return
        i, turn = L["step"] + 1, L["turn"]
        if L["phase"] == "before":
            txt = f"Measuring the donut… {len(L['buf'])}/{LEARN_SAMPLES}"
        elif L["phase"] == "wait_turn":
            txt = (f"Step {i}/3: turn screw #{i} CLOCKWISE (seen from the front) by {turn:g} turn "
                   f"({turn * 360:.0f}°), keep the donut in view, then press Next.")
        else:
            txt = f"Step {i}/3: measuring after the turn… {len(L['buf'])}/{LEARN_SAMPLES}"
        self.learn_status.setText(txt)

    # -- live view overlay -------------------------------------------------------------
    def overlay(self, ov) -> None:
        r = self.result
        if r is None:
            return
        if r[0] == "donut":
            _, oc, orad, ic, irad, v = r
            green, red, yellow = QColor(80, 255, 120), QColor(255, 120, 80), QColor(255, 220, 0)
            ov.circles.append((*oc, orad, green))
            ov.circles.append((*ic, irad, red))
            ov.arrows.append((*oc, v[0], v[1], yellow, "×5"))
            ov.add_legend("circle", green, "Donut outer edge")
            ov.add_legend("circle", red, "Secondary-mirror shadow")
            ov.add_legend("arrow", yellow, "Shadow offset ×5 (zero when collimated)")
        elif r[0] == "star":
            _, pk, fwhm, vx, vy = r
            green, yellow = QColor(80, 255, 120), QColor(255, 220, 0)
            ov.circles.append((*pk, 3 * fwhm, green))
            ov.arrows.append((*pk, vx * fwhm * 10, vy * fwhm * 10, yellow, ""))
            ov.add_legend("circle", green, "Star (radius 3×FWHM)")
            ov.add_legend("arrow", yellow, "Star asymmetry / flare direction")
