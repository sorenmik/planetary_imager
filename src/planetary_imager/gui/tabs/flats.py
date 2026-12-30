"""The Flats and darks tab: recording them for the stacking program (capture.flat_dark does the work)."""
from __future__ import annotations

import html
import logging
import math
import time
from dataclasses import replace

from PySide6.QtWidgets import QCheckBox, QComboBox, QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ...capture.flat_dark import FlatDarkRun, taken_now
from ...capture.recording import RecordResult, RecordSpec, Taken
from .. import theme
from ..moon_map import fmt_bytes, fmt_duration
from ..record_bar import BarState, recording_state
from ..widgets import Panel, _pair_grid, _spin, style, tip

log = logging.getLogger(__name__)

UNEVEN_OK_S = 180.0  # so long after a flat was refused because of its detail, pressing again records it
STACKING = ("<p><b>Afterwards:</b> your stacking program makes one master frame of each, and corrects the recording with them. "
            "In AutoStakkert that is the menu <i>Image Calibration</i>: create a master frame from the flat (and the dark), "
            "then load them as master flat and master dark before you stack.</p>")
CLOTH = ("stretch a white cloth (a T-shirt) smoothly over the front of the telescope, and light it evenly, for example with a "
         "dimmed light panel or a tablet that shows a white page.")
FLAT_FOR = {
    "sun": "<p><b>Flat of the Sun:</b> leave the solar filter on. Stretch clear cling film or a thin clear plastic bag over the "
           "front, on top of the filter, so that nothing on the Sun is sharp any more. Point at the middle of the disk, away "
           "from sunspots. In H-alpha a flat helps most: it takes out rings and uneven light.</p>",
    "moon": f"<p><b>Flat for the Moon:</b> {CLOTH}</p>",
}
FLAT_ANY = f"<p><b>Flat:</b> {CLOTH}</p>"
SAME = ("<p>Take it right after the recording. Do not turn or take off the camera, change the focus or the Barlow, or clean "
        "anything in between: the dust must stay where it is.</p>")
DARK = ("<p><b>Dark:</b> put the lid on the telescope (a cloth lets light through). Short exposures hardly need one; long ones at "
        "a high gain do, as with a methane filter.</p>")


def _through(filter_name: str) -> str:
    return f"through the filter {filter_name}" if filter_name else "without a filter"


def taken_text(t: Taken) -> str:
    """"1280×960 at (912, 560), 8 bit, gain 120, 10 ms"."""
    return (f"{t.roi.w}×{t.roi.h} at ({t.roi.x}, {t.roi.y})" + (f" bin{t.roi.bin}" if t.roi.bin > 1 else "")
            + f", {t.bit_depth}\u00a0bit, gain\u00a0{t.gain}, {t.exposure_us / 1000:.4g}\u00a0ms")


class FlatsPanel(Panel):
    title = "Flats and darks"
    tab_tip = ("Record flats and darks for your stacking program. Only if you want them: they help with the Moon and the Sun, "
               "hardly ever with planets.")

    def __init__(self, win) -> None:
        super().__init__(win)
        self._was_moving = (False, True)  # (Software stabilise, Move ROI) before "Keep the image area still"
        self._said: tuple[str, bool] = ("", False)  # how the last one ended (HTML), and whether that is a warning
        lay = QVBoxLayout(self)
        about = QLabel("You can do without these. They can make a stack of the Moon or the Sun cleaner: a <b>flat</b> takes out the "
                       "shadows of dust, dark corners and rings, a <b>dark</b> takes out hot pixels and the sensor's glow. They "
                       "are only recorded here; your stacking program applies them. Planets rarely need either.")
        about.setWordWrap(True)
        lay.addWidget(about)

        g = QGroupBox("Before you record the object")
        v = QVBoxLayout(g)
        self.still = QCheckBox("Keep the image area still on the sensor")
        self.still.toggled.connect(self._keep_still)
        v.addWidget(self.still)
        self.still_why = QLabel("")
        self.still_why.setWordWrap(True)
        v.addWidget(self.still_why)
        lay.addWidget(g)

        g = QGroupBox("Record")
        self.made_for = QComboBox()
        self.made_for.addItem("The last recording", "last")
        self.made_for.addItem("The settings now", "now")
        self.frames = _spin(10, 10000, win.ctx.settings.flat_dark_frames, 100)
        self.match = QLabel("")
        self.match.setWordWrap(True)
        self.size = QLabel("")
        self.size.setWordWrap(True)
        self.flat_b = QPushButton("Record flat")
        self.dark_b = QPushButton("Record dark")
        self.stop_b = QPushButton("Stop")
        row = QHBoxLayout()
        for b in (self.flat_b, self.dark_b, self.stop_b):
            row.addWidget(b)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        style(self.status, "flatStatus", "font-weight: bold;")
        _pair_grid(g, [[("Made for", self.made_for), ("Frames", self.frames)], [(None, self.match, 2)], [(None, self.size, 2)],
                       [(None, row, 2)], [(None, self.status, 2)]])
        lay.addWidget(g)

        g = QGroupBox("How to take them")
        v = QVBoxLayout(g)
        self.howto = QLabel("")
        self.howto.setWordWrap(True)
        v.addWidget(self.howto)
        lay.addWidget(g)
        lay.addStretch(1)

        self.flat_b.clicked.connect(lambda: self.start("flat"))
        self.dark_b.clicked.connect(self._dark_clicked)
        self.stop_b.clicked.connect(self.stop)
        self.made_for.currentIndexChanged.connect(lambda _: self.on_tick())
        self.frames.valueChanged.connect(lambda _: self.on_tick())
        tip(self.still, "The dust stays in one place on the sensor. A flat or a dark therefore fits best when all pictures of "
                        "a recording come from the same part of the sensor. This turns off 'Software stabilise' and 'Move ROI "
                        "to follow planet' (Capture tab); untick it to have them back.")
        tip(self.made_for, "What the flat or dark has to fit. The last recording: the same part of the sensor, bit depth, gain "
                           "and white balance, and for a dark the same exposure, also when you have changed them since. The "
                           "settings now: for a recording you make afterwards.")
        tip(self.frames, "How many frames a flat or a dark gets. The stacking program averages them; a few hundred are "
                         "plenty, and more do not hurt.")
        tip(self.flat_b, "Finds the exposure by itself (the histogram a little above the middle), records, and sets the exposure "
                         "back. Light the cloth first. The file's name ends in -flat.")
        tip(self.dark_b, "Waits until you have covered the telescope, records with the exposure and gain of the recording it is "
                         "for, and sets everything back. The file's name ends in -dark.")
        tip(self.stop_b, "Stop the flat or dark. What is recorded so far is kept.")
        self.on_tick()

    # ------------------------------------------------------------------ the image area
    def _keep_still(self, on: bool) -> None:
        cap = self.win.capture
        if cap.locked():
            return
        if on:
            self._was_moving = cap.crop.isChecked(), cap.keeper.isChecked()
            crop, keeper = False, False
        else:
            crop, keeper = self._was_moving if any(self._was_moving) else (False, True)
        cap.crop.setChecked(crop)
        cap.keeper.setChecked(keeper)
        self._show_still()

    def _show_still(self) -> None:
        cap = self.win.capture
        still = not (cap.crop.isChecked() or cap.keeper.isChecked())
        self.still.blockSignals(True)
        self.still.setChecked(still)
        self.still.blockSignals(False)
        self.still.setEnabled(not cap.locked())
        lock = "Let the mount hold the object: <b>Mount</b> tab → <i>Lock</i> (calibrate it once first)."
        if still:
            txt = f"✓ Every frame comes from the same part of the sensor. {lock}"
        else:
            what = " and ".join(f"<i>{n}</i>" for n, b in (("Software stabilise", cap.crop), ("Move ROI to follow planet",
                                                                                            cap.keeper)) if b.isChecked())
            txt = (f"{what} (Capture tab) can move it while you record. Good for planets, but most stacking programs "
                   f"cannot use a flat or dark then. Planetary Stacker can, if it moves only a little. {lock}")
        self._put(self.still_why, txt)

    # ------------------------------------------------------------------ what it is made for
    def _made_for(self) -> tuple[Taken | None, str, RecordSpec | None]:
        """How the pictures were taken that it is for, their file and its RecordSpec ("" and None: the settings now).
        (None, "", None): there is no camera, or no recording yet."""
        eng = self.ctx.engine
        if eng is None:
            return None, "", None
        if self.made_for.currentData() == "now":
            return replace(taken_now(eng), debayered=self.win.capture.debayer_on()), "", None
        if eng.last_light is None:
            return None, "", None
        spec, result = eng.last_light
        return result.taken, result.path.name if len(result.segments) < 2 else result.segments[0].name, spec

    def _show_match(self) -> None:
        run = self.ctx.flat_dark
        if run is not None:  # (what it says stays: the camera is set differently now)
            return
        eng = self.ctx.engine
        try:
            like, name, _ = self._made_for()
        except Exception:  # noqa: BLE001 (the camera does not answer)
            like, name = None, ""
        size = ""
        if eng is None:
            txt = "Connect a camera first."
        elif like is None:
            txt = "Nothing recorded yet with this camera. Record the object first, or choose <i>The settings now</i>."
        else:
            txt = (f"<b>{html.escape(name)}</b>: " if name else "") + taken_text(like) + "."
            if like.moves:
                txt += (f"<br><span style='color:{theme.ORANGE}'>⚠ Its image area moved on the sensor ({like.moves} times). Planetary "
                        "Stacker can still use a flat or dark, if it moved by less than a tenth of its size. Other programs cannot: "
                        "for them, tick the box above and record the object again.</span>")
            n, r = int(self.frames.value()), like.roi
            size = fmt_bytes(n * r.w * r.h * (2 if like.bit_depth == 16 else 1) * (3 if like.debayered else 1))
            if eng.running and eng.fps > 0.5 and (eng.camera.roi.w, eng.camera.roi.h) == (r.w, r.h):
                size += f", about {fmt_duration(n / eng.fps)}"
            size = f"{size} for each."
        self._put(self.match, txt)
        self._put(self.size, size)

    @staticmethod
    def _put(label: QLabel, txt: str) -> None:
        if label.text() != txt:
            label.setText(txt)

    # ------------------------------------------------------------------ run
    def _why_not(self) -> str:
        """Why none can be recorded now, "" when one can."""
        ctx = self.ctx
        if ctx.no_pictures():
            return f"{ctx.no_pictures()}."
        if ctx.engine.recording or (ctx.sequencer is not None and ctx.sequencer.active):
            return "Stop the recording first."
        if ctx.mosaic is not None and ctx.mosaic.active:
            return "Not while the Moon mosaic runs."
        if self.win.capture.measuring():
            return "Not while the best exposure is being measured (Capture tab)."
        return ""

    def _dark_clicked(self) -> None:
        run = self.ctx.flat_dark
        if run is None:
            self.start("dark")
        else:
            run.go()

    _uneven_at = -math.inf  # when a flat was refused because of its detail: pressed again soon, it is recorded

    def start(self, kind: str) -> None:
        ctx, win = self.ctx, self.win
        if ctx.flat_dark is not None:
            return
        why = self._why_not()
        if not why and not win.mount_panel.free_for(f"Record {kind}"):
            why = "Not while the mount is busy (see the messages)."
        like, name, for_spec = (None, "", None) if why else self._made_for()
        if not why and like is None:
            why = "Record the object first, or choose “The settings now”."
        through = win.capture.filter_name()
        if not why and kind == "flat" and for_spec is not None and for_spec.filter != through:
            why = (f"{name} was recorded {_through(for_spec.filter)}, and now the Capture tab says {_through(through)}. A flat needs "
                   "the same filter: the dust on it shows too.")
        if why:
            self._say(why, warn=True)
            return
        spec = replace(win.capture.record_spec(int(self.frames.value()), None, kind), kind=kind, debayer=like.debayered,
                       filter=through if kind == "flat" else "", lookback_s=0.0, frame_log=False, measured=None, setup=None)
        if for_spec is not None:  # (beside the recording, whatever is picked now)
            spec = replace(spec, target=for_spec.target, body=for_spec.body, out_dir=for_spec.out_dir,
                           extra={**spec.extra, "MadeFor": name})
        if win.mount_panel.lock_b.isChecked():
            win.log("Lock-on is off now: there is nothing to follow while the telescope is covered. Lock again afterwards "
                    "(Mount tab)")
        win.mount_panel.let_go()
        run = FlatDarkRun(ctx.engine, spec, like,
                          on_exposure=lambda e, g: win.bridge.post(lambda: win.capture.show_exposure(e, g)),
                          on_end=lambda: win.bridge.post(lambda: self._ended(run)),
                          uneven_ok=time.monotonic() - self._uneven_at < UNEVEN_OK_S)
        self._said = "", False
        ctx.flat_dark = run
        run.start()
        win.log(f"Recording a {kind}" + (f" for {name}" if name else ""))
        self._changed()

    def stop(self) -> None:
        if self.ctx.flat_dark is not None:
            self.ctx.flat_dark.stop()

    def abort(self) -> None:
        """Stop, and wait until the camera is as it was: the preview, the camera or the program is being closed."""
        run = self.ctx.flat_dark
        if run is None:
            return
        run.stop(wait=True)
        try:
            now = taken_now(run.engine)
            self.win.capture.show_exposure(now.exposure_us, now.gain)
        except Exception:  # noqa: BLE001 (it was unplugged)
            log.exception("reading the camera")
        self._ended(run)

    def _changed(self) -> None:
        """One has started or ended: what the rest of the window lets the user do."""
        self.win.capture.show_locked()
        self.win.show_recording()
        self.on_tick()

    def _ended(self, run: FlatDarkRun) -> None:
        if self.ctx.flat_dark is not run:  # (told already)
            return
        self.ctx.flat_dark = None
        kind, r = run.spec.kind, run.result
        self._uneven_at = time.monotonic() if run.uneven else -math.inf
        if r is not None and r.path is not None and not r.error:
            self._saved(run, r)
        elif run.error:
            self._say(f"No {kind}: {run.error}.", warn=True)
            self.win.log(f"⚠ No {kind} recorded: {run.error}")
            if r is not None:  # (the recording itself failed: the disk, or the camera)
                self.win.recording_failed(run.error, r.frames)
        else:
            self._say("Stopped: nothing was recorded.")
        if not run.stopped:
            self.win.end_sound()
        self._changed()

    def _saved(self, run: FlatDarkRun, r: RecordResult) -> None:
        kind = run.spec.kind
        what = f"{r.frames} frames at {r.taken.exposure_us / 1000:.4g} ms"
        early = " (stopped early)" if run.stopped else ""
        self.win.record_bar.saved(f"✓ Saved a {kind}: {what}{early}", r.path.name)
        self.win.log(f"Saved {r.path} ({what}{early})")
        for note in run.notes:
            self.win.log(f"⚠ The {kind}: {note[0].lower() + note[1:]}")
        after = "Take the cloth off again." if kind == "flat" else "Take the lid off again."
        notes = "".join(f"<br><span style='color:{theme.ORANGE}'>⚠ {html.escape(n)}.</span>" for n in run.notes)
        self._say(f"✓ {html.escape(r.path.name)}: {what}{early}. {after}{notes}")

    def _say(self, txt: str, warn: bool = False) -> None:
        self._said = txt, warn
        self._show_status()

    # ------------------------------------------------------------------ what is shown
    def _now(self) -> str:
        """What the running one does."""
        run = self.ctx.flat_dark
        if run.phase == "covering":
            return "Put the lid on the telescope. The recording starts by itself when the picture is dark."
        if run.phase == "recording":
            n = self.ctx.engine.record_status().get("frames", 0)
            return f"Recording the {run.spec.kind}: {n} of {run.spec.max_frames} frames"
        if run.phase == "exposure":
            return f"Finding the exposure: {run.exposure_us / 1000:.4g} ms"
        return "Setting the camera"

    def bar_state(self, st: dict) -> BarState:
        """For the bar under the live view. st: the engine's record_status."""
        run = self.ctx.flat_dark
        if st.get("spec") is not None:
            return recording_state(st, self.ctx.engine.fps, f"a {run.spec.kind}")
        return BarState("seeing", f"{run.spec.kind.capitalize()}: {self._now()[0].lower() + self._now()[1:]}")

    def _show_status(self) -> None:
        run = self.ctx.flat_dark
        txt, warn = (html.escape(self._now()), False) if run is not None else self._said
        style(self.status, "flatStatus", "font-weight: bold;" + (f" color: {theme.ORANGE};" if warn else ""))
        self._put(self.status, txt)
        self.status.setVisible(bool(txt))

    def on_connected(self) -> None:
        self._said = "", False
        self.on_tick()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self.on_tick()

    def on_tick(self) -> None:
        if not self.isVisible():  # (the camera is asked for its settings: not for nothing)
            return
        run = self.ctx.flat_dark
        ready = run is None and self.ctx.engine is not None
        self.flat_b.setEnabled(ready)
        covering = run is not None and run.phase == "covering"
        self.dark_b.setEnabled(ready or covering)
        text = "It is covered: record now" if covering else "Record dark"
        if self.dark_b.text() != text:
            self.dark_b.setText(text)
        self.stop_b.setEnabled(run is not None)
        self.made_for.setEnabled(run is None)
        self.frames.setEnabled(run is None)
        self._show_still()
        self._show_match()
        self._show_status()
        self._put(self.howto, FLAT_FOR.get(self.win.capture.body_key(), FLAT_ANY) + SAME + DARK + STACKING)
