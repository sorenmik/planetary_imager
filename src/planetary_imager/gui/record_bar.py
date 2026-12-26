"""The bar under the live view. Before a recording: what the look-back buffer holds. During one: how far it is, in percent and
in time, and which part of it is from before Record. While a capture waits for good seeing: the seeing, and what it waits
for."""
from __future__ import annotations

import time
from dataclasses import dataclass

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..capture import engine as engine_mod
from . import theme
from .moon_map import fmt_bytes
from .widgets import tip

SAVED_SHOWN_S = 8.0  # how long "Saved" stays


def clock(s: float) -> str:
    """0:07, 1:50, 1:02:03."""
    s = max(0, int(s + 0.5))
    h, m = s // 3600, s // 60 % 60
    return f"{h}:{m:02d}:{s % 60:02d}" if h else f"{m}:{s % 60:02d}"


def secs(s: float) -> str:
    return f"{s:.0f} s" if s >= 9.5 or abs(s - round(s)) < 0.05 else f"{s:.1f} s"


@dataclass(frozen=True)
class BarState:
    kind: str = "off"  # off | buffer | seeing | good | recording | waiting | saved
    text: str = ""
    right: str = ""
    done: float | None = 0.0  # how much of the bar is filled (None: no end is set, all of it)
    before: float = 0.0  # ... and how much of the bar is from before Record


def buffered_s(eng, want_s: float) -> float:
    """How many seconds the look-back buffer holds. A full one is a frame or two short of want_s, and more or less so from
    frame to frame: that is want_s."""
    have = eng.lookback_status()[0]
    return want_s if have >= want_s - max(0.2, 2 * eng.frame_interval_s) else have


def buffer_state(eng, want_s: float, when: str = "you press ● Record") -> BarState:
    """What the look-back buffer holds, for a recording started now. when: what starts a recording."""
    if want_s <= 0:
        return BarState(text=f"Buffer off: a recording starts when {when}")
    if eng is None or not eng.running:
        return BarState(text="Buffer empty: it fills when the preview runs")
    have, size = buffered_s(eng, want_s), eng.lookback_status()[1]
    done = min(1.0, have / want_s)
    if have >= want_s:
        return BarState("buffer", f"Buffer ready: the last {secs(want_s)} are kept, and saved too when {when}",
                        fmt_bytes(size), 1.0)
    if size > 0.95 * engine_mod.LOOKBACK_MAX_BYTES:
        return BarState("buffer", f"Buffer ready: the last {secs(have)} are kept (of {secs(want_s)}: its memory is full), and "
                                  f"saved too when {when}", fmt_bytes(size), done)
    return BarState("buffer", f"Buffer filling: {have:.1f} of {secs(want_s)}", fmt_bytes(size), done)


def seeing_state(trigger, eng, want_s: float, capture: str = "") -> BarState:
    """A capture waits for good seeing: the seeing now, and the buffer it will begin with."""
    v, since = trigger.value, trigger.good_since  # (set by the sequencer's thread)
    have = buffered_s(eng, want_s) if want_s else 0.0
    right = " · ".join(x for x in (capture, f"the last {secs(have)} are in the buffer" if have >= 0.05 else "") if x)
    if v is not None and since is not None:
        held = min(trigger.hold_s, time.monotonic() - since)
        return BarState("good", f"Good seeing: {v:.1f}″ for {held:.0f} of {trigger.hold_s:.0f} s, then it records", right,
                        held / trigger.hold_s if trigger.hold_s else 1.0)
    text = (f"Waiting for good seeing: {v:.1f}″ now, needs {trigger.limit:.1f}″" if v is not None else
            f"Waiting for good seeing (needs {trigger.limit:.1f}″): no reading now. It needs a planet that is held still")
    return BarState("seeing", text, right, have / want_s if want_s else 0.0)


def recording_state(st: dict, fps: float, capture: str = "", snr: float | None = None) -> BarState:
    """How far a recording is. st: the engine's record_status; capture: "capture 2 of 10"; snr: of the stack so far."""
    spec, el, n = st["spec"], st["elapsed"], st["frames"]
    head = "● Recording" + (f" {capture}" if capture else "")
    right = [f"{n} frames", fmt_bytes(st["bytes"])]
    if st["before"] >= 0.05:
        right.insert(0, f"the first {secs(st['before'])} from the buffer")
    if snr is not None:  # (first: it is the last to go in a narrow window)
        right.insert(0, f"stack S/N {snr:.0f}" if snr >= 9.95 or snr < 0.05 else f"stack S/N {snr:.1f}")
    limits = []  # (how much is done, seconds left)
    if spec.max_seconds:
        limits.append((el / spec.max_seconds, spec.max_seconds - el))
    if spec.max_frames:
        limits.append((n / spec.max_frames, (spec.max_frames - n) / fps if fps > 0.5 else None))
    files = len(st["segments"])
    if limits:
        done, left = max(limits, key=lambda x: x[0])
        done = min(1.0, max(0.0, done))
        whole = el + left if left is not None else None
        text = f"{head}  {done * 100:.0f} %"
        if whole is not None:
            text += f"   {clock(el)} of {clock(whole)}   {clock(left)} left"
        else:
            text += f"   {clock(el)}"
        before = min(done, done * st["before"] / el) if el > 0 else 0.0
        if spec.segment_s:
            right.insert(0, f"file {files + 1}")
    elif spec.segment_s:  # cut into files, until it is stopped: the bar is the file's
        done, before = min(1.0, st["in_file"] / spec.segment_s), 0.0
        text = (f"{head}  {clock(el)} until you press ■ Stop   file {files + 1}: {done * 100:.0f} %, "
                f"{clock(spec.segment_s - st['in_file'])} left")
    else:
        done, before, text = None, 0.0, f"{head}  {clock(el)}   until you press ■ Stop"
    if st["ending"]:
        done, text = 1.0, f"{head}: writing the last frames to the disk"
    return BarState("recording", text, " · ".join(right), done, before)


class RecordBar(QWidget):
    def __init__(self, win) -> None:
        super().__init__()
        self.win = win
        self.state: BarState | None = None
        self._saved: tuple[float, BarState] | None = None
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.fontMetrics().height() + 12)
        self.setAccessibleName("Look back and recording progress")
        tip(self, "Before a recording (blue): the look-back buffer. The newest pictures are always kept in memory, as many "
                  "seconds as set on the Sequence tab. When you press ● Record the file begins with them, so the steady "
                  "moment that made you press it is saved as well. The buffer starts again after a recording, and when "
                  "the exposure, gain or image size changes.\n"
                  "With the seeing trigger (Sequence tab) ● Record waits: the bar shows the seeing now and what it waits "
                  "for, turns green when the seeing is good, and then the recording starts by itself.\n"
                  "During a recording (red): how much is done, the time so far and the time left. The blue part at the "
                  "beginning came from the buffer.\n"
                  "Stack S/N: how far the fine detail stands above the noise in a stack of this file so far (of its best "
                  "quarter). Higher is cleaner, and four times the frames double it. There is no number to reach: compare "
                  "captures of the same object with it. 0: no fine detail in the picture (out of focus, bad seeing).")
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(200)
        self.hide()

    def saved(self, text: str, right: str = "") -> None:
        """A recording was saved: say so for a moment."""
        self._saved = time.monotonic(), BarState("saved", text, right, 1.0)

    def now(self) -> BarState | None:
        """What to show; None: nothing (no camera)."""
        ctx = self.win.ctx
        eng, seq, mosaic = ctx.engine, ctx.sequencer, ctx.mosaic
        if eng is None:
            return None
        if mosaic is not None and mosaic.active:
            return self.win.mosaic.bar_state()
        st = eng.record_status()
        if ctx.flat_dark is not None:
            return self.win.flats.bar_state(st)
        n = seq.spec.repeat_count if seq is not None and seq.active and seq.spec is not None else 1
        which = f"{seq.index} of {n}" if n else f"{seq.index}"
        if st.get("spec") is not None:
            self._saved = None
            frames = st["frames"] - sum(r.frames for r in st["segments"])  # (this file's, when the capture is cut)
            return recording_state(st, eng.fps, f"capture {which}" if n != 1 else "", self.win.stack_snr(st["start"], frames))
        if seq is not None and seq.active and seq.state == "seeing":
            return seeing_state(seq.spec.trigger, eng, eng.lookback_s, f"capture {which}" if n != 1 else "")
        if seq is not None and seq.active and seq.state == "waiting" and seq.next_start:
            left, every = max(0.0, seq.next_start - time.monotonic()), seq.spec.interval_s
            return BarState("waiting", f"The next capture starts in {clock(left)}", f"{which} done",
                            1 - min(1.0, left / every))
        if self._saved is not None and time.monotonic() - self._saved[0] < SAVED_SHOWN_S:
            return self._saved[1]
        return buffer_state(eng, eng.lookback_s, self.win.sequence.buffer_when())

    def refresh(self) -> None:
        s = self.now()
        if s == self.state:
            return
        self.state = s
        self.setVisible(s is not None)
        self.win.snapshot_b.setVisible(s is not None)  # (at its right end)
        self.win.exposure_bar.setVisible(s is not None)  # (above it)
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        s = self.state
        if s is None:
            return
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor(theme.PANEL))
        colour = QColor({"recording": theme.RECORDING, "saved": theme.SAVED, "good": theme.SAVED}.get(s.kind, theme.BUFFER))
        done = 1.0 if s.done is None else s.done
        if s.done is None or s.kind in ("waiting", "buffer", "seeing"):  # (no bright bar all night long)
            colour = colour.darker(190)
        if s.kind != "off":
            p.fillRect(QRectF(0, 0, w * done, h), colour)
            p.fillRect(QRectF(0, 0, w * s.before, h), QColor(theme.BUFFER))
        p.setPen(QColor({"off": theme.MUTED, "seeing": theme.ORANGE_HI}.get(s.kind, theme.TEXT)))
        area, fm = self.rect().adjusted(10, 0, -10, 0), self.fontMetrics()
        room = area.width() - fm.horizontalAdvance(s.text)
        p.drawText(area, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   fm.elidedText(s.text, Qt.TextElideMode.ElideRight, area.width()))
        parts = s.right.split(" · ") if s.right else []
        while parts and fm.horizontalAdvance(" · ".join(parts)) > room - 20:  # (a narrow window: the last ones go first)
            parts.pop()
        p.drawText(area, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, " · ".join(parts))
        p.end()
