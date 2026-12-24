"""The Sequence tab: how long each capture is, repeated captures, and the longest capture before the planet's rotation
smears detail."""
from __future__ import annotations

import html
import math
import shutil
import threading
import time
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QVBoxLayout

from ...capture.sequencer import SeeingTrigger, SequenceSpec
from ...config import resolve_out_dir
from ...imaging.seeing import WINDOW_S
from .. import theme
from ..moon_map import fmt_bytes
from ..record_bar import buffer_state, clock
from ..widgets import Panel, _spin, box_plot, style, tip


# the length of a capture when it follows the rotation limit: at most this much (Uranus and Neptune would allow an hour
# or more), and this for what has no limit (the Moon, a star, no object picked)
LONGEST_AUTO_S = 300
NO_LIMIT_S = 60

# the seeing graph: a reading every so many seconds, kept for so long; the widths of its time axis (minutes) and heights (″)
SEEING_EVERY_S = 2.0
SEEING_KEPT_S = 900.0
SEEING_SPANS = (2, 5, 15)
SEEING_TOPS = (1, 2, 3, 5, 10, 20)

LOOKBACK_WHY = ("The newest pictures are always kept in memory. When you see good seeing and press ● Record, the file begins with "
                "them, so that moment is saved too.")
LOOKBACK_TRIGGER = "The seeing trigger is on and sets this itself (below). Your number counts again when it is off."


def fmt_duration_s(s: float) -> str:
    from ...bodies.info import fmt_duration

    return fmt_duration(s)


class FreeSpace:
    """How much room there is on the disk of the recordings. It is asked in a thread every 10 s: a network drive that is
    gone takes its time to say so."""

    def __init__(self) -> None:
        self.folder = ""
        self.bytes: int | None = None  # None: not known (yet)
        self._asked = 0.0
        self._asking = False

    def look(self, folder: str) -> int | None:
        now = time.monotonic()
        if not self._asking and (folder != self.folder or now - self._asked > 10):
            if folder != self.folder:
                self.folder, self.bytes = folder, None
            self._asked, self._asking = now, True
            threading.Thread(target=self._ask, args=(folder,), name="free-space", daemon=True).start()
        return self.bytes if folder == self.folder else None

    def _ask(self, folder: str) -> None:
        p = Path(folder)
        try:
            while not p.exists() and p != p.parent:  # (nothing recorded there yet)
                p = p.parent
            self.bytes = shutil.disk_usage(p).free
        except OSError:
            self.bytes = None
        self._asking = False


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
        self.sound = QCheckBox("Sound at the end")
        self.sound.setChecked(s.end_sound)
        f.addRow("", self.sound)
        self.free = FreeSpace()
        self._was_active = False
        self._plan_shown = ""  # in the Record button's tooltip
        lay.addWidget(g)
        g = QGroupBox("Look back (buffer)")
        f = QFormLayout(g)
        f.addRow("Start before Record", self.lookback)
        self.buffer = QLabel("")
        self.buffer.setWordWrap(True)
        f.addRow(self.buffer)
        self.lookback_why = why = QLabel(LOOKBACK_WHY)
        why.setWordWrap(True)
        style(why, "lookbackWhy", f"color: {theme.MUTED};")
        f.addRow(why)
        lay.addWidget(g)
        tip(self.buffer, "What is in the look-back buffer now. The bar under the live image shows it too. It starts again after "
                         "a recording, and when the exposure, gain or image size changes.")
        tip(self.sound, "The computer's warning sound when a recording has ended by itself: the last capture of a sequence, "
                        "one that failed, or the Moon mosaic. Not when you press Stop.")
        tip(self.lookback, "Start each recording this many seconds before you press Record: the moment of steady "
                           "air that made you press it is in the file. The frames are kept in memory while "
                           "not recording (at most 512 MB: fewer seconds with large frames at a high frame "
                           "rate). Frames and Duration count these seconds too, and at most half of a capture is "
                           "from before Record. 'off' keeps nothing.\n"
                           "With the seeing trigger on this number does not count: the trigger takes what it needs.")
        g = QGroupBox("Seeing trigger")
        f = QFormLayout(g)
        self.trigger = QCheckBox("● Record waits for good seeing")
        self.trigger.setChecked(s.seeing_trigger)
        self.limit = _spin(0.3, 10, s.seeing_limit, 0.1, 1, " ″")
        self.hold = _spin(1, 30, s.seeing_hold_s, 1, 0, " s")
        f.addRow(self.trigger)
        f.addRow("This good or better", self.limit)
        f.addRow("For at least", self.hold)
        self.trigger_note = QLabel("")
        self.trigger_note.setWordWrap(True)
        self.trigger_note.setTextFormat(Qt.TextFormat.RichText)
        style(self.trigger_note, "triggerNote", f"color: {theme.MUTED};")
        f.addRow(self.trigger_note)
        lay.addWidget(g)
        self.lookback.valueChanged.connect(self._set_buffer)
        self.hold.valueChanged.connect(self._set_buffer)
        self.trigger.toggled.connect(self._set_buffer)
        self._scale: float | None = None  # arcsec per pixel, for the trigger's thread
        self._was_seeing = False
        tip(self.trigger, "Press ● Record, and the recording starts by itself when the seeing gets good. The bar under the live "
                          "image shows the seeing and what it waits for. The file begins with pictures from the buffer, from "
                          "about when the seeing got good. With more than one capture, each waits for good seeing.\n"
                          "■ Stop ends the waiting. While it waits you can change the numbers; turn this off to start at "
                          "once.\n"
                          "Needs a seeing reading, so a planet: the Moon and the Sun are recorded at once. A capture that has "
                          "started goes on to its end, also when the seeing gets worse.")
        tip(self.limit, "The seeing it waits for, in arcseconds: lower is better. Choose it from the graph below, where it is the "
                        "dashed line: a little above the dips of tonight. With a long exposure the readings are too good, so "
                        "compare with the graph rather than with a forecast.")
        tip(self.hold, "The seeing must stay that good for this long before the recording starts, so that one lucky reading does "
                       "not start it. Each reading is the mean of 5 seconds.")
        tip(self.trigger_note, "How much the recording takes from the buffer: the seconds of good seeing it waited for, and "
                               f"{WINDOW_S:.0f} s more, as each reading is the mean of {WINDOW_S:.0f} seconds and so shows good "
                               "seeing late. Up to about 3 of these seconds are from before the seeing got good.\n"
                               "And how often the seeing was good enough in the time the graph shows. If it never was, raise the "
                               "limit.")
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
        # behind the curve: what a recording started now would take from the buffer, and what was recorded
        self._bands = {}
        for what, colour in (("buffer", theme.BUFFER), ("recorded", theme.RECORDING)):
            c = QColor(colour)
            c.setAlpha(110)
            self._bands[what] = pg.BarGraphItem(x0=[], x1=[], y0=[], y1=[], brush=c, pen=None)
            self.seeing_plot.addItem(self._bands[what])
        self.seeing_curve = self.seeing_plot.plot(pen=pg.mkPen(theme.ORANGE, width=2), connect="finite")
        self.limit_line = pg.InfiniteLine(s.seeing_limit, angle=0, pen=pg.mkPen(theme.TEXT, style=Qt.PenStyle.DashLine))
        self.seeing_plot.addItem(self.limit_line)
        self._seeing_axes(SEEING_SPANS[0], SEEING_TOPS[0])
        self._recorded: dict[float, float] = {}  # the recordings the graph shows: start -> end
        v.addWidget(self.seeing_plot)
        self._key = (f"<span style='color:{theme.BUFFER}'>■</span> kept in the buffer now &nbsp; "
                     f"<span style='color:{theme.RECORDING}'>■</span> recorded")
        self.key = key = QLabel(self._key)
        style(key, "seeingKey", f"color: {theme.MUTED};")
        v.addWidget(key)
        lay.addWidget(g)
        tip(self.seeing, "Seeing from how the planet's image moves (the air tilts the light as a whole): the "
                         "same physics as a seeing monitor, here with your telescope. Given as the blur a long "
                         "exposure would have at 500 nm, with Fried's r0 (the size of the steady cells of "
                         "air) and how fast the motion changes (the exposure should be well below that). "
                         "Needs a planet's disk and the image scale (Setup). Wind shaking the telescope reads "
                         "as poor seeing; very large telescopes read a little too good.")
        tip(self.seeing_plot, "The seeing over the last 15 minutes, now at the right: lower is better. Record when it dips. "
                              "A reading is the mean of 5 seconds, so a dip shows a few seconds late. The buffer "
                              "(blue) has them: a recording started now begins there.")
        tip(key, "Blue: the pictures in the look-back buffer. They become the start of a recording when you press "
                 "Record. Red: the time that was recorded. Dashed: the seeing trigger waits until the curve is below it.")
        self._seeing_hist: list[tuple[float, float]] = []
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
        self.plan.setTextFormat(Qt.TextFormat.RichText)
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
        tip(self.plan, "What ● Record at the top of the window does with these settings, how big the recording gets at the "
                       "current frame rate, and how much room there is on the disk of the output folder.")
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
        if not self.seconds_auto.isChecked() or (seq is not None and seq.active and seq.state != "seeing"):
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
        why = self.no_seeing() if self.trigger.isChecked() else ""
        self._scale = self.ctx.image_scale()
        trigger = SeeingTrigger(self._read_seeing, self.limit.value(), self.hold.value(), self.waits())
        spec = SequenceSpec(self._record_spec(), repeat_count=self.repeat.value(),
                            interval_s=self.interval.value() * 60 or None, trigger=trigger)
        self._segments_logged = self._results_seen = 0
        before = round(self.before_s())
        try:
            self.ctx.sequencer.start(spec)
            self._was_active = True
            self._was_seeing = trigger.on
            if trigger.on:
                self.win.log(f"Waiting for good seeing ({self.good_text()}). The recording then {self.ends_text()}")
            else:
                self.win.log((f"{why}, so it does not wait. " if why else "") + f"Recording: {self.ends_text()}"
                             + (f". The first {before} s come from the buffer, from before you pressed Record" if before
                                else ""))
            room, tight = self.room_text()
            if tight:
                self.win.log(f"⚠ The disk may get full: {room}")
        except Exception as e:  # noqa: BLE001
            self.win.log(f"Sequence: {e}")
        self.win.capture.show_locked()

    def stop(self) -> None:
        if self.ctx.sequencer:
            threading.Thread(target=self.ctx.sequencer.stop, daemon=True).start()

    def _record_spec(self):
        rec = self.win.capture.record_spec(self.frames.value(), self.seconds.value())
        rec.segment_s = self.segment_seconds()
        return rec

    # -- the seeing trigger ------------------------------------------------------
    def no_seeing(self) -> str:
        """Why there can be no seeing reading with this object and telescope, "" when there can."""
        if self.win.capture.object_type() == "surface":
            return "The Moon and the Sun (Surface) give no seeing reading"
        if self.ctx.camera is not None and not self.ctx.image_scale():
            return "Without the telescope's focal length (Setup tab) there is no seeing reading"
        return ""

    def waiting(self) -> bool:
        """A capture waits for good seeing now."""
        seq = self.ctx.sequencer
        return seq is not None and seq.active and seq.state == "seeing"

    def keep_s(self) -> float:
        """How many seconds the look-back buffer keeps: what the trigger takes (SeeingTrigger.before_s) when that starts the
        next recording, else the look back that is set."""
        by_trigger = self.waits() or (self.waiting() and self.trigger.isChecked())
        return self.hold.value() + WINDOW_S if by_trigger else self.lookback.value()

    def buffer_when(self) -> str:
        """What starts the next recording, for the buffer's text."""
        if self.waiting():
            return "the seeing gets good"
        return "the seeing trigger starts a recording" if self.waits() else "you press ● Record"

    def _set_buffer(self) -> None:
        eng = self.ctx.engine
        if eng is not None:
            eng.lookback_s = self.keep_s()

    def waits(self) -> bool:
        """A capture started now waits for good seeing."""
        return self.trigger.isChecked() and not self.no_seeing()

    def good_text(self) -> str:
        return f"{self.limit.value():.1f}″ or better for {self.hold.value():.0f} s"

    def _read_seeing(self) -> float | None:
        """For the trigger, in the sequencer's thread."""
        eng = self.ctx.engine
        r = eng.seeing_now(self._scale, self.ctx.settings.aperture_mm) if eng is not None else None
        return r.fwhm_arcsec if r is not None else None

    def _follow_trigger(self, seq) -> None:
        """What is changed while a capture waits for good seeing counts for it, and it is told when the waiting ends."""
        self._scale = self.ctx.image_scale()
        t = seq.spec.trigger if seq.spec is not None else None
        waiting = self.waiting()
        if t is not None and seq.active:
            t.limit, t.hold_s = self.limit.value(), self.hold.value()
            # (picking the Moon while it waits must not start a recording: only turning the trigger off does)
            t.on = self.trigger.isChecked() if waiting else self.waits()
        if waiting:
            seq.spec.record = self._record_spec()
        elif self._was_seeing and t is not None:
            if seq.told_to_stop:
                self.win.log("No longer waiting for good seeing")
            else:
                self.win.log(f"Good seeing ({t.value:.1f}″): recording" if t.on and t.value is not None else "Recording")
        self._was_seeing = waiting

    def show_trigger(self) -> None:
        """The note under the trigger, and its limit in the graph."""
        on, whole = self.trigger.isChecked(), self.capture_limit_s()
        notes = []
        why = self.no_seeing() if on else ""
        if why:
            notes.append(f"<span style='color:{theme.ORANGE}'>{html.escape(why)}: ● Record starts at once.</span>")
        else:
            if on:
                need = self.hold.value() + WINDOW_S
                notes.append(f"The file begins {need:.0f} s before the start: {self.hold.value():.0f} s of good seeing + "
                             f"{WINDOW_S:.0f} s because the reading is late." if not whole or whole >= 2 * need else
                             f"The file begins {whole / 2:.0f} s before the start: at most half of a capture comes from the "
                             f"buffer. With {2 * need:.0f} s or longer it would be {need:.0f} s.")
            notes.append(self.share_text())
        txt = "<br>".join(n for n in notes if n)
        if self.trigger_note.text() != txt:
            self.trigger_note.setText(txt)
            self.trigger_note.setVisible(bool(txt))
        for w in (self.limit, self.hold):
            w.setEnabled(on)
        by_trigger = self.waits()
        self.lookback.setEnabled(not by_trigger)
        why = LOOKBACK_TRIGGER if by_trigger else LOOKBACK_WHY
        if self.lookback_why.text() != why:
            self.lookback_why.setText(why)
        self.limit_line.setVisible(on)
        self.limit_line.setValue(self.limit.value())
        key = self._key + (" &nbsp; ╌ the trigger's limit" if on else "")
        if self.key.text() != key:
            self.key.setText(key)

    def share_text(self) -> str:
        """How often the seeing was good enough lately: without it the limit is a guess."""
        h = self._seeing_hist
        if len(h) < 30:  # (a minute of readings)
            return ""
        minutes = max(1, round((time.time() - h[0][0]) / 60))
        share = sum(round(v, 1) <= self.limit.value() + 1e-6 for _, v in h) / len(h)
        if not share:
            return f"In the last {minutes} min it was never this good: the best was {min(v for _, v in h):.1f}″."
        return f"In the last {minutes} min it was this good {max(1, share * 100):.0f} % of the time."

    def plan_text(self) -> str:
        """What Record does now: "waits for good seeing (1.5″ or better for 3 s), then stops by itself after 2 min"."""
        if not self.waits():
            return self.ends_text()
        each = " before each capture" if self.repeat.value() != 1 else ""
        return f"waits for good seeing ({self.good_text()}){each}, then {self.ends_text()}"

    def ends_text(self) -> str:
        """When a recording ends: "stops by itself after 3000 frames (about 30 s)"."""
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

    def room_text(self) -> tuple[str, bool]:
        """How big the recording gets (at the current frame rate) and how much room there is; whether that is too
        little: "5.4 GB, 212.0 GB free on the disk"."""
        eng = self.ctx.engine
        f = eng.latest() if eng is not None and eng.running else None
        free = self.free.look(str(resolve_out_dir(self.win.capture.out_dir.text())))
        room = f"{fmt_bytes(free)} free on the disk" if free is not None else ""
        if f is None or eng.fps < 0.5:
            return room, False
        rgb = self.win.capture.debayer_on() and self.ctx.camera.info.bayer is not None
        rate = f.data.nbytes * (3 if rgb else 1) * eng.fps
        lengths = [x for x in (self.frames.value() / eng.fps, self.seconds.value()) if x]
        n = int(self.repeat.value())
        if not lengths:
            need, txt = None, f"{fmt_bytes(rate * 60)} a minute"
        else:
            one = rate * min(lengths)
            need, txt = one * max(1, n), f"about {fmt_bytes(one)}" + (" a capture" if n != 1 else "")
            if n > 1:
                txt += f", {fmt_bytes(need)} in all"
        tight = free is not None and (free < need if need is not None else free < rate * 60)
        return ", ".join(t for t in (txt, room) if t), tight

    def before_s(self) -> float:
        """How much of a capture started now would come from the look-back buffer (s)."""
        eng, whole = self.ctx.engine, self.capture_limit_s()
        if eng is None or not eng.running or self.keep_s() <= 0:
            return 0.0
        have = min(eng.lookback_status()[0], self.keep_s())
        return min(have, whole / 2) if whole else have

    def capture_limit_s(self) -> float | None:
        """When a capture ends (s), as far as that is known; None: when it is stopped."""
        eng = self.ctx.engine
        fps = eng.fps if eng is not None and eng.running else 0.0
        ends = [self.seconds.value()] if self.seconds.value() else []
        if self.frames.value() and fps > 0.5:
            ends.append(self.frames.value() / fps)
        return min(ends) if ends else None

    def before_text(self) -> str:
        """For the plan: "The first 10 s are in the buffer already: it ends 1 min 50 s after you press it"."""
        before, whole = round(self.before_s()), self.capture_limit_s()
        if self.waits():
            before = round(min(self.keep_s(), whole / 2) if whole else self.keep_s())
            return f" The file begins with the {before} s before that, from the buffer." if before >= 1 else ""
        if before < 1:
            return ""
        return (f" The first {before} s are in the buffer already"
                + (f": it ends {fmt_duration_s(whole - before)} after you press it." if whole else "."))

    def show_plan(self) -> None:
        room, tight = self.room_text()
        plan = self.plan_text()
        txt = f"● Record {plan}." + self.before_text()
        if room:
            shown = html.escape(room[0].upper() + room[1:] + (": too little." if tight else "."))
            txt += "<br>" + (f"<span style='color:{theme.ORANGE}'>⚠ {shown}</span>" if tight else shown)
        if self.plan.text() != txt:
            self.plan.setText(txt)
        if self._plan_shown != plan:
            self._plan_shown = plan
            tip(self.win.rec_btn, f"Record a SER file with the settings on the Sequence tab. Now set: it "
                                  f"{plan}.\nWhile recording this button is ■ Stop: it ends the capture and "
                                  "any repeats, or the Moon mosaic. What is recorded so far is kept.")

    def progress_text(self, rs: dict) -> str:
        """For the status bar: "● REC 512 of 3000 f / 5.1 s" (rs: the engine's record_status)."""
        mosaic = self.ctx.mosaic is not None and self.ctx.mosaic.active  # (it has limits of its own)
        frames, seconds = (0, 0.0) if mosaic else (int(self.frames.value()), self.seconds.value())
        return (f"  ● REC {rs['frames']}" + (f" of {frames}" if frames else "") + f" f / {rs['elapsed']:.1f}"
                + (f" of {seconds:g}" if seconds else "") + f" s, {fmt_bytes(rs['bytes'])}")

    def show_buffer(self) -> None:
        eng, st = self.ctx.engine, self.ctx.engine.record_status() if self.ctx.engine is not None else {}
        if st:
            by = ("the seeing trigger started it" if "SeeingTrigger_s" in st["spec"].extra else "you pressed Record")
            txt = (f"This recording began {st['before']:.1f} s before {by}." if st["before"] >= 0.05 else
                   "This recording began when it was started.") + " The buffer fills again after it."
        else:
            s = buffer_state(eng, self.keep_s(), self.buffer_when())
            txt = s.text + (f" ({s.right})" if s.right else "") + "."
        if self.buffer.text() != txt:
            self.buffer.setText(txt)

    def on_tick(self) -> None:
        if self.ctx.sequencer is not None:
            self._follow_trigger(self.ctx.sequencer)
        self._set_buffer()  # (another object or telescope: with or without the trigger)
        self.show_buffer()
        self.show_trigger()
        self.follow_limit()  # (it changes slowly with the distance, at once with the telescope and the image scale)
        self.show_plan()
        seq = self.ctx.sequencer
        if seq is None:
            return
        txt = f"state: {'waiting for good seeing' if seq.state == 'seeing' else seq.state}"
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
        ended = self._was_active and not seq.active
        self._was_active = seq.active
        if ended and not seq.told_to_stop:
            self.win.end_sound()
        new = seq.results[self._results_seen:]
        self._results_seen += len(new)
        for r in new:
            if not r.error and r.path is not None:
                self.win.record_bar.saved(f"✓ Saved  {clock(r.duration_s)}, {r.frames} frames", r.path.name)
            if r.error:
                self.win.log(f"⚠ The recording failed after {r.frames} frames: {r.error}")
                self.win.recording_failed(r.error, r.frames)
            elif len(r.segments) > 1 and r.path is not None:
                self.win.log(f"Saved {r.path.name}: the capture was cut into {len(r.segments)} files")
            elif r.path is not None:
                try:
                    size = f", {fmt_bytes(r.path.stat().st_size)}"
                except OSError:  # (moved away already)
                    size = ""
                before = f", the first {r.before_s:.1f} s from the buffer" if r.before_s >= 0.05 else ""
                self.win.log(f"Saved {r.path} ({r.frames} frames, {fmt_duration_s(r.duration_s)}{before}, "
                             f"{r.dropped} dropped{size})")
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

    def _show_seeing(self) -> None:
        eng = self.ctx.engine
        now = time.time()
        r = None
        if eng is None or not eng.running:
            txt = "Start the preview."
        else:
            scale = self.ctx.image_scale()
            r = eng.seeing_now(scale, self.ctx.settings.aperture_mm)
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
                if not self._seeing_hist or now - self._seeing_hist[-1][0] >= SEEING_EVERY_S:
                    self._seeing_hist.append((now, r.fwhm_arcsec))
        self._seeing_hist = [p for p in self._seeing_hist if p[0] > now - SEEING_KEPT_S]
        if self.seeing.text() != txt:
            self.seeing.setText(txt)
        bar = f"  seeing {r.fwhm_arcsec:.1f}″" if r is not None else ""
        if self.win.st_seeing.text() != bar:
            self.win.st_seeing.setText(bar)
        self._draw_seeing(now, r.fwhm_arcsec if r is not None else None)

    def _seeing_axes(self, minutes: float, top: float) -> None:
        self._seeing_view = minutes, top
        self.seeing_plot.setXRange(-0.01 * minutes, minutes, padding=0)
        self.seeing_plot.setYRange(0, top, padding=0)

    def _draw_seeing(self, now: float, latest: float | None) -> None:
        """The axis stands still and the curve moves along it, steadily. (An axis that fits itself to the curve does the
        opposite: its numbers moved while the curve stood still, and both jumped at each new reading.)"""
        pts = self._seeing_hist + ([(now, latest)] if latest is not None else [])  # (the curve reaches until now)
        xs, ys = [], []
        for i, (t, v) in enumerate(pts):
            if i and t - pts[i - 1][0] > 3 * SEEING_EVERY_S:  # no reading for a while: a gap
                xs.append(math.nan)
                ys.append(math.nan)
            xs.append((now - t) / 60)
            ys.append(v)
        self.seeing_curve.setData(xs, ys)
        oldest, highest = (now - pts[0][0]) / 60 if pts else 0.0, max((v for _, v in pts), default=0.0)
        if self.trigger.isChecked():
            highest = max(highest, self.limit.value())
        axes = (next((m for m in SEEING_SPANS if oldest <= m), SEEING_SPANS[-1]),
                next((h for h in SEEING_TOPS if highest * 1.1 <= h), SEEING_TOPS[-1]))
        if axes != self._seeing_view:
            self._seeing_axes(*axes)
        eng = self.ctx.engine
        st = eng.record_status() if eng is not None else {}
        if st.get("start"):
            self._recorded[st["start"]] = now
        self._recorded = {a: b for a, b in self._recorded.items() if b > now - SEEING_KEPT_S}
        kept = eng.lookback_status()[0] if eng is not None and eng.running else 0.0
        for what, bands in (("recorded", list(self._recorded.items())), ("buffer", [(now - kept, now)] if kept else [])):
            self._bands[what].setOpts(x0=[(now - b) / 60 for _, b in bands], x1=[(now - a) / 60 for a, _ in bands],
                                      y0=[0.0] * len(bands), y1=[SEEING_TOPS[-1]] * len(bands))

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
