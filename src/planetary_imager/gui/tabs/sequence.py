"""The Sequence tab: how long each capture is, repeated captures, and the longest capture before the planet's rotation
smears detail."""
from __future__ import annotations

import html
import math
import threading
import time

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QVBoxLayout

from ...capture.sequencer import SequenceSpec
from .. import theme
from ..widgets import Panel, _spin, box_plot, style, tip


# the length of a capture when it follows the rotation limit: at most this much (Uranus and Neptune would allow an hour
# or more), and this for what has no limit (the Moon, a star, no object picked)
LONGEST_AUTO_S = 300
NO_LIMIT_S = 60


def fmt_duration_s(s: float) -> str:
    from ...bodies.info import fmt_duration

    return fmt_duration(s)


class SequencePanel(Panel):
    title = "Sequence"
    tab_tip = ("How long each capture is, and repeated captures for timelapses. Shows the longest capture "
               "before the planet's rotation smears detail.")

    def __init__(self, win) -> None:
        super().__init__(win)
        s = win.ctx.settings
        lay = QVBoxLayout(self)
        g = QGroupBox("Each capture stops at whichever limit comes first")
        f = QFormLayout(g)
        self.frames = _spin(0, 1_000_000, s.max_frames, 100)
        self.frames.setSpecialValueText("off")
        self.seconds = _spin(0, 3600, s.max_seconds, 10, 1, " s")
        self.seconds.setSpecialValueText("off")
        self.seconds_auto = QCheckBox("As long as the rotation allows")
        self.seconds_auto.setChecked(s.seconds_auto)
        self._following = False  # the duration is being set from the limit (not typed)
        self.lookback = _spin(0, 30, s.lookback_s, 1, 0, " s")
        self.lookback.setSpecialValueText("off")
        f.addRow("Frames", self.frames)
        f.addRow("Duration", self.seconds)
        f.addRow("", self.seconds_auto)
        f.addRow("Look back", self.lookback)
        lay.addWidget(g)
        self.lookback.valueChanged.connect(self._lookback_changed)
        tip(self.lookback, "Start each recording this many seconds before you press Record: the moment of steady "
                           "air that made you press it is in the file. The frames are kept in memory while "
                           "not recording (at most 512 MB: fewer seconds with large frames at a high frame "
                           "rate). Frames and Duration count these seconds too. 'off' keeps nothing.")
        g = QGroupBox("Files")
        f = QFormLayout(g)
        self.split = QComboBox()
        self.split.addItem("One file per capture", "off")
        self.split.addItem("Cut at the rotation limit", "rotation")
        self.split.addItem("Cut every …", "fixed")
        self.split.setCurrentIndex(max(0, self.split.findData(s.split_mode)))
        self.split_s = _spin(10, 3600, s.split_seconds, 10, 0, " s")
        f.addRow("Files", self.split)
        f.addRow("Each file", self.split_s)
        self.frame_log = QCheckBox("Frame log (.csv) beside each file")
        self.frame_log.setChecked(s.frame_log)
        f.addRow(self.frame_log)
        lay.addWidget(g)
        tip(self.frame_log, "A .csv file beside each SER file, one row per frame: its time, sharpness, the "
                            "planet's position and the brightness. Shows how the seeing went through the "
                            "capture, and lets you pick its best part, without opening the video.")
        g = QGroupBox("Seeing")
        v = QVBoxLayout(g)
        self.seeing = QLabel("Start the preview.")
        self.seeing.setWordWrap(True)
        v.addWidget(self.seeing)
        self.seeing_plot = pg.PlotWidget()
        self.seeing_plot.setFixedHeight(110)
        self.seeing_plot.setMouseEnabled(False, False)
        self.seeing_plot.setLabel("bottom", "minutes ago")
        self.seeing_plot.setLabel("left", "seeing", "″")
        box_plot(self.seeing_plot)
        self.seeing_plot.invertX(True)
        self.seeing_curve = self.seeing_plot.plot(pen=pg.mkPen(theme.ORANGE, width=2))
        v.addWidget(self.seeing_plot)
        lay.addWidget(g)
        tip(self.seeing, "Seeing from how the planet's image moves (the air tilts the light as a whole): the "
                         "same physics as a seeing monitor, here with your telescope. Given as the blur a long "
                         "exposure would have at 500 nm, with Fried's r0 (the size of the steady cells of "
                         "air) and how fast the motion changes (the exposure should be well below that). "
                         "Needs a planet's disk and the image scale (Setup). Wind shaking the telescope reads "
                         "as poor seeing; very large telescopes read a little too good.")
        tip(self.seeing_plot, "The seeing over the last 15 minutes: lower is better. Record when it dips.")
        self._seeing_hist: list[tuple[float, float]] = []
        g = QGroupBox("Stack meter")
        v = QVBoxLayout(g)
        self.meter = QLabel("Start the preview.")
        self.meter.setWordWrap(True)
        v.addWidget(self.meter)
        row = QHBoxLayout()
        row.addWidget(QLabel("Aim (S/N)"))
        self.meter_aim = _spin(2, 200, s.stack_target, 1, 0)
        row.addWidget(self.meter_aim)
        row.addStretch(1)
        v.addLayout(row)
        lay.addWidget(g)
        tip(self.meter_aim, "The stack meter's aim: signal-to-noise of the fine detail in the stack. 10 is a rule "
                            "of thumb; raise it if your stacks still look noisy after sharpening, lower it if "
                            "they are smooth with fewer frames."),
        tip(self.meter, "How much of the finest detail a stack will show above its noise (signal-to-noise), "
                        "measured on the preview without the noise bias, assuming the stacking program keeps "
                        "the best quarter of the frames. Before recording: how many frames, and how long, "
                        "it takes to reach the aim (10, a rule of thumb). While recording: where this capture "
                        "is now. Compare captures and nights by the number rather than trusting the aim."),
        self.split.currentIndexChanged.connect(lambda _: self._split_changed())
        self.split_s.valueChanged.connect(lambda _: self._hint())
        tip(self.split, "One file per capture: each capture is one SER file.\n"
                        "Cut at the rotation limit: a capture is recorded without a break, as long as you like, "
                        "and saved as several files, each no longer than the object's rotation limit (shown "
                        "below). Each file can be stacked as it is; WinJUPOS derotates the stacks and adds them "
                        "up. No frame is lost between two files, and each is named by its own mid time.\n"
                        "Cut every …: the same with a length of your own.\n"
                        "With both limits above off, a capture runs until you press Stop.")
        tip(self.split_s, "Length of each file when cutting every so many seconds.")
        g = QGroupBox("Repeat (timelapse)")
        f = QFormLayout(g)
        self.repeat = _spin(0, 10000, s.repeat_count)
        self.repeat.setSpecialValueText("until stopped")
        self.interval = _spin(0, 24 * 60, s.interval_s / 60, 1, 1, " min")
        self.interval.setSpecialValueText("back to back")
        f.addRow("Captures", self.repeat)
        f.addRow("Every (start to start)", self.interval)
        lay.addWidget(g)
        self.plan = QLabel("")
        self.plan.setWordWrap(True)
        lay.addWidget(self.plan)
        self.status = QLabel("idle")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        style(self.hint, "rotationHint", f"color: {theme.MUTED};")
        self.hint.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.hint)
        lay.addStretch(1)
        self.frames.valueChanged.connect(self._hint)
        self.seconds.valueChanged.connect(self._seconds_changed)
        self.seconds_auto.toggled.connect(lambda _: self.follow_limit())
        tip(self.frames, "Stop each capture after this many frames. 'off' = no frame limit. With both limits off, "
                         "Record runs until you press Stop.")
        tip(self.seconds, "Stop each capture after this many seconds. 'off' = no time limit.\n"
                          "Stay within the planet's rotation limit (shown below).")
        tip(self.seconds_auto, "Set the duration from the picked object: the longest capture before its rotation smears "
                               f"detail (shown below), at most {LONGEST_AUTO_S // 60} minutes. {NO_LIMIT_S} s for the "
                               "Moon, a star and anything else without a limit.\n"
                               "Typing a duration turns this off. When a capture is cut into files (above) it has no "
                               "limit: it runs until you press Stop.")
        tip(self.repeat, "Number of captures. 1 = a single capture.\n"
                         "More, or 'until stopped', repeats the capture for a timelapse.")
        tip(self.interval, "Time from the start of one capture to the start of the next.\n"
                           "'back to back' starts the next capture straight away.")
        tip(self.plan, "What ● Record at the top of the window does with these settings.")
        tip(self.status, "Progress of the sequence and a summary of the last saved file.")
        tip(self.hint, "Planets (and the Sun) rotate: a capture longer than this smears detail when stacked. "
                       "The limit is how long a feature at the centre of the disk takes to move by the finest "
                       "detail the telescope resolves (Dawes' limit, or one pixel if that is coarser); the user "
                       "guide shows how it is worked out. Pick the object at the top left.")
        self._segments_logged = 0
        self._results_seen = 0
        self._meter_state = ""
        self.split_s.setEnabled(self.split.currentData() == "fixed")
        self.seconds.blockSignals(True)  # (the hint needs the whole window, which is still being made)
        self.follow_limit()
        self.seconds.blockSignals(False)

    def _split_changed(self) -> None:
        self.split_s.setEnabled(self.split.currentData() == "fixed")
        self.follow_limit()
        self._hint()

    def _seconds_changed(self) -> None:
        if not self._following:  # typed: that is the length wanted
            self.seconds_auto.setChecked(False)
        self._hint()

    def auto_seconds(self) -> float:
        """The length of a capture from the object's rotation limit (s; 0: until stopped, for one that is cut)."""
        if self.split.currentData() != "off":
            return 0.0
        lim = self.rotation_limit()
        if lim is None:
            return float(NO_LIMIT_S)
        lim = min(lim, LONGEST_AUTO_S)
        return float(max(10, math.floor(lim) if lim < 30 else 5 * math.floor(lim / 5)))

    def follow_limit(self) -> None:
        """Set the duration from the rotation limit, when that is wanted (never during a recording)."""
        seq = self.ctx.sequencer
        if not self.seconds_auto.isChecked() or (seq is not None and seq.active):
            return
        s = self.auto_seconds()
        if s != self.seconds.value():
            self._following = True
            try:
                self.seconds.setValue(s)
            finally:
                self._following = False

    def rotation_limit(self) -> float | None:
        """The longest capture before the picked object's rotation smears detail (s), or None."""
        from ...bodies.info import blur_allowed, rotation_limit_s

        key = self.win.capture.body_key()
        if not key or key == "moon":
            return None
        try:
            bv = self.win.body_view()
        except Exception:  # noqa: BLE001
            return None
        # (not info_context(): it asks for the length of a capture, which asks for this limit again, endlessly)
        return rotation_limit_s(bv, blur_allowed(self.ctx.settings.aperture_mm, self.ctx.image_scale()))

    def segment_seconds(self) -> float | None:
        """How long each file of a cut capture is (s), or None (one file per capture)."""
        mode = self.split.currentData()
        if mode == "fixed":
            return float(self.split_s.value())
        if mode == "rotation":
            lim = self.rotation_limit()
            return max(10.0, math.floor(lim)) if lim else None
        return None

    def capture_seconds(self) -> float | None:
        """How long one capture (one file, when cut) of the planned sequence lasts (s), or None (no frame
        rate yet, or until stopped)."""
        whole = None
        if self.seconds.value():
            whole = float(self.seconds.value())
        else:
            eng = self.ctx.engine
            fps = eng.fps if eng is not None and eng.running else 0.0
            if self.frames.value() and fps > 0.5:
                whole = self.frames.value() / fps
        seg = self.segment_seconds()
        if seg is not None:
            return min(seg, whole) if whole is not None else seg
        return whole

    def _hint(self) -> None:
        """The longest capture before the object's rotation smears detail, and a quiet warning if the planned
        one is longer (bodies.info)."""
        from ...bodies.info import blur_allowed, capture_warning, fmt_duration, rotation_limit_s

        key = self.win.capture.body_key()
        if not key or key == "moon":
            self.hint.setText("")
            return
        try:
            bv = self.win.body_view()
        except Exception:  # noqa: BLE001
            self.hint.setText("")
            return
        ctx = self.win.info_context(bv)
        blur = blur_allowed(ctx.aperture_mm, ctx.scale_arcsec_px)
        lim = rotation_limit_s(bv, blur)
        if lim is None:
            self.hint.setText("")
            return
        msg = html.escape(f"Longest capture for {bv.body.name} now: about {fmt_duration(lim)} (until its "
                          f"rotation moves detail by {blur:.2f}″).")
        seg = self.segment_seconds()
        if seg is not None:
            msg += html.escape(f" Each file: {fmt_duration(seg)}.")
        warn = capture_warning(bv, ctx)
        if warn:
            msg += f" <span style='color:{theme.ORANGE}'>{html.escape(warn)}</span>"
        if self.hint.text() != msg:
            self.hint.setText(msg)

    def start(self) -> None:
        eng = self.ctx.engine
        if eng is None or not eng.running:
            self.win.log("Start the preview first")
            return
        if self.win.capture.measuring():
            self.win.log("Not recording yet: the best exposure is still being measured (Capture tab)")
            return
        if self.ctx.mosaic is not None and self.ctx.mosaic.active:
            self.win.log("The Moon mosaic is running: it records its tiles by itself")
            return
        self.follow_limit()
        seg = self.segment_seconds()
        if self.split.currentData() == "rotation" and seg is None:
            name = self.win.capture.body.currentText()
            self.win.log(f"No rotation limit for {name}: each capture is one file")
        rec = self.win.capture.record_spec(self.frames.value(), self.seconds.value())
        rec.segment_s = seg
        spec = SequenceSpec(rec, repeat_count=self.repeat.value(), interval_s=self.interval.value() * 60 or None)
        self._segments_logged = self._results_seen = 0
        try:
            self.ctx.sequencer.start(spec)
            self.win.log(f"Recording: {self.plan_text()}")
        except Exception as e:  # noqa: BLE001
            self.win.log(f"Sequence: {e}")
        self.win.capture.show_locked()

    def stop(self) -> None:
        if self.ctx.sequencer:
            threading.Thread(target=self.ctx.sequencer.stop, daemon=True).start()

    def plan_text(self) -> str:
        """When a recording started now ends: "stops by itself after 3000 frames (about 30 s)"."""
        frames, seconds = int(self.frames.value()), self.seconds.value()
        eng = self.ctx.engine
        fps = eng.fps if eng is not None and eng.running else 0.0
        ends = []
        if frames:
            ends.append(f"{frames} frames" + (f" (about {fmt_duration_s(frames / fps)})" if fps > 0.5 else ""))
        if seconds:
            ends.append(fmt_duration_s(seconds))
        txt = "stops by itself after " + " or ".join(ends) if ends else "runs until you press Stop"
        if len(ends) > 1:
            txt += ", whichever comes first"
        n, every = int(self.repeat.value()), self.interval.value()
        if n != 1 and ends:
            start = f", a new one every {every:g} min" if every else ""
            txt += f"; then the next capture{start}, " + (f"{n} in all" if n else "until you press Stop")
        return txt

    def show_plan(self) -> None:
        txt = f"● Record {self.plan_text()}."
        if self.plan.text() != txt:
            self.plan.setText(txt)
            tip(self.win.rec_btn, f"Record a SER file with the settings on the Sequence tab. Now set: it "
                                  f"{self.plan_text()}.\nWhile recording this button is ■ Stop: it ends the capture and "
                                  "any repeats, or the Moon mosaic. What is recorded so far is kept.")

    def progress_text(self, rs: dict) -> str:
        """For the status bar: "● REC 512 of 3000 f / 5.1 s" (rs: the engine's record_status)."""
        mosaic = self.ctx.mosaic is not None and self.ctx.mosaic.active  # (it has limits of its own)
        frames, seconds = (0, 0.0) if mosaic else (int(self.frames.value()), self.seconds.value())
        return (f"  ● REC {rs['frames']}" + (f" of {frames}" if frames else "") + f" f / {rs['elapsed']:.1f}"
                + (f" of {seconds:g}" if seconds else "") + " s")

    def on_tick(self) -> None:
        self.follow_limit()  # (it changes slowly with the distance, at once with the telescope and the image scale)
        self.show_plan()
        seq = self.ctx.sequencer
        if seq is None:
            return
        txt = f"state: {seq.state}"
        if seq.active:
            txt += f", capture {seq.index}" + (f"/{self.repeat.value()}" if self.repeat.value() else "")
        if seq.state == "waiting" and seq.next_start:
            txt += f", next in {max(0, seq.next_start - time.monotonic()):.0f} s"
        eng = self.ctx.engine
        st = eng.record_status() if eng is not None else {}
        saved = st.get("segments", [])
        if saved:
            txt += f", file {len(saved) + 1}"
        for r in saved[self._segments_logged:]:  # a cut capture: each file as it is saved
            self.win.log(f"Saved {r.path.name} ({r.frames} frames, {fmt_duration_s(r.duration_s)})")
        self._segments_logged = len(saved) if st else 0
        new = seq.results[self._results_seen:]
        self._results_seen += len(new)
        for r in new:
            if r.error:
                self.win.log(f"⚠ The recording failed after {r.frames} frames: {r.error}")
                self.win.recording_failed(r.error, r.frames)
            elif len(r.segments) > 1 and r.path is not None:
                self.win.log(f"Saved {r.path.name}: the capture was cut into {len(r.segments)} files")
            elif r.path is not None:
                self.win.log(f"Saved {r.path} ({r.frames} frames, {fmt_duration_s(r.duration_s)}, "
                             f"{r.dropped} dropped)")
        if seq.results:
            r = seq.results[-1]
            name = r.path.name if r.path else "–"
            if len(r.segments) > 1:
                name = f"{len(r.segments)} files, the last {name}"
            txt += f"\nlast: {name} — {r.frames} frames, {r.fps:.1f} fps, dropped {r.dropped}"
        self.status.setText(txt)
        self._hint()
        self._show_meter(st, saved)
        self._show_seeing()

    def _lookback_changed(self) -> None:
        eng = self.ctx.engine
        if eng is not None:
            eng.lookback_s = self.lookback.value()

    def _show_seeing(self) -> None:
        eng = self.ctx.engine
        now = time.time()
        r = None
        if eng is None or not eng.running:
            txt = "Start the preview."
        else:
            f = eng.latest()
            exp = f.exposure_us * 1e-6 if f is not None else 0.0
            scale = self.ctx.image_scale()
            r = eng.seeing.reading(scale, self.ctx.settings.aperture_mm, exp)
            if r is None:
                txt = ("Set the telescope's focal length and the camera on the Setup tab." if not scale else
                       "Needs a planet's disk in the image (not the Moon or the Sun), held still for a few seconds.")
            else:
                txt = f"Seeing {r.fwhm_arcsec:.1f}″ (r0 {r.r0_m * 100:.0f} cm)"
                if r.tau_ms is not None:
                    txt += f", the air changes in about {r.tau_ms:.0f} ms"
                txt += "."
                if r.averaged:
                    txt += " The exposure is long for this air: the reading is too good."
                if not self._seeing_hist or now - self._seeing_hist[-1][0] >= 2.0:
                    self._seeing_hist.append((now, r.fwhm_arcsec))
        self._seeing_hist = [p for p in self._seeing_hist if p[0] > now - 900]
        if self.seeing.text() != txt:
            self.seeing.setText(txt)
        bar = f"  seeing {r.fwhm_arcsec:.1f}″" if r is not None else ""
        if self.win.st_seeing.text() != bar:
            self.win.st_seeing.setText(bar)
        if self._seeing_hist:
            self.seeing_curve.setData([(now - t) / 60 for t, _ in self._seeing_hist],
                                      [v for _, v in self._seeing_hist])
    def _show_meter(self, st: dict, saved: list) -> None:
        from ...imaging.stack_meter import meter_text

        eng = self.ctx.engine
        if eng is None or not eng.running:
            txt, state = "Start the preview.", "none"
        else:
            recorded = st["frames"] - sum(r.frames for r in saved) if st else None  # (this file, when cut)
            limit = None
            if recorded is None:
                limit = self.segment_seconds() or self.rotation_limit()
            txt, state = meter_text(self.win.stack_meter.estimate(), eng.fps, recorded, limit,
                                    target=self.meter_aim.value(), clipped=self.win.meter_clipped)
        if self.meter.text() != txt:
            self.meter.setText(txt)
        if state != self._meter_state:
            self._meter_state = state
            col = {"enough": "#5ad278", "nodetail": theme.ORANGE, "clipped": theme.ORANGE}.get(state, theme.TEXT)
            style(self.meter, "stackMeter", f"color: {col};")
        bar = ""
        if st and state in ("short", "enough"):
            est = self.win.stack_meter.estimate()
            bar = (f"  stack S/N {est.snr(st['frames'] - sum(r.frames for r in saved)):.1f}"
                   f"/{self.meter_aim.value():g}")
        if self.win.st_stack.text() != bar:
            self.win.st_stack.setText(bar)
