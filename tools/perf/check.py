"""Result + speed check for CPU optimisation work: does a faster version still compute the same thing?

    python tools/perf/make_data.py             # once: render the fixed frames (tools/perf/data, ~600 MB)
    python tools/perf/check.py --baseline      # on the reference code: record what it computes and how fast
    python tools/perf/check.py                 # on the changed code: compare; exit 1 on any FAIL
    options: --only planet,adc,focus,surface,solve,labels   --skip-blind   --reps N   --base FILE

The code under test is whatever `import planetary_imager` finds: the venv's editable install (this
checkout's src), or another checkout's with PYTHONPATH=<that checkout>/src (e.g. a git worktree). The Moon
maps must be in that checkout's data/lunar. Data and baselines are local (not in git): re-render the data
only together with a new baseline (the simulator's pictures change with the code).

Runs on the fixed frames from make_data.py, so every version sees the same pixels. Results are checked
against the baseline (and against the simulator's truth where there is one), with tolerances chosen so that
a faster method may differ by resampling noise, but not be worse. Plate solves and the label match are
judged where the image centre lands on the sky (and by the angle): the Moon's centre, often far outside the
image, swings with the smallest angle error.

=== APP MIRROR ===
The functions in the "app mirror" section call the code exactly as the app does (engine thread, GUI panels,
Moon tracker). If an optimisation changes how the app calls something (e.g. the ADC panel passes the
stabiliser's disk), change the app AND the mirror function here the same way, and say so in the report.
"""
from __future__ import annotations

import argparse
import json
import math
import pickle
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
DATA = HERE / "data"
BASE = HERE / "baseline.json"

import planetary_imager  # noqa: E402
from planetary_imager.capture.stabilizer import Stabilizer, StabilizerSettings  # noqa: E402
from planetary_imager.hardware.camera import Frame, Roi  # noqa: E402
from planetary_imager.imaging.adc import AdcAssistant  # noqa: E402
from planetary_imager.imaging.debayer import luma  # noqa: E402
from planetary_imager.imaging.metrics import sharpness  # noqa: E402
from planetary_imager.lunar import features as F  # noqa: E402
from planetary_imager.lunar import maps  # noqa: E402
from planetary_imager.lunar.frame import MoonFrame  # noqa: E402
from planetary_imager.lunar.tracker import MoonTracker  # noqa: E402


# ============================================================ app mirror
def make_frame(rec) -> Frame:
    return Frame(rec["data"], Roi(*rec["roi"]), rec["bayer"], 0.0, rec["seq"], bit_depth=rec["bit_depth"], meta={})


def engine_frame(rec, mode: str) -> Frame:
    """What the GUI panels get: the engine runs the stabiliser on every frame (default settings: no crop)."""
    st = Stabilizer(StabilizerSettings(mode=mode))
    return st.process(make_frame(rec), None)


def focus_value(f: Frame, method: str) -> float:
    """FocusPanel.on_frame"""
    lum, _ = luma(f.data, 700)
    return sharpness(lum, method)


def adc_update(adc: AdcAssistant, f: Frame):
    """AdcPanel.on_frame"""
    return adc.update(f.data, f.bayer)


def stabilizer_crop(mode: str) -> Stabilizer:
    """Engine stabiliser with the crop on (the camera is None: no ROI moves)."""
    return Stabilizer(StabilizerSettings(crop_enabled=True, margin=64, mode=mode, roi_keeper=False))


def make_tracker(case, latest, orientation):
    """MoonPanel._start_tracker"""
    return MoonTracker(latest, lambda: case["view"], maps.get, lambda: case["scale"], orientation,
                       paused=lambda: False)


def label_list(fr_sensor: MoonFrame, f: Frame, lit_only=False):
    """MoonPanel.overlay: labels for the shown frame (preview ~1200 px wide, density 6)."""
    r = f.roi
    local = fr_sensor.offset(r.x, r.y)
    s = 1200 / r.w
    n_max, min_screen = 25, 22
    return F.labels(local, r.w, r.h, min_px=min_screen / s, kinds=F.kinds_of(F.DEFAULT_GROUPS),
                    lit_only=lit_only)[:n_max]
# ============================================================ end of app mirror


REPS = 3
TIMES: dict[str, list[float]] = {}


def timed(key, fn, reps=None):
    """Run fn reps times (the result of the last run is returned), record the median ms under key."""
    reps = reps or REPS
    ts, out = [], None
    for _ in range(reps):
        t = time.perf_counter()
        out = fn()
        ts.append((time.perf_counter() - t) * 1000)
    TIMES.setdefault(key, []).append(float(np.median(ts)))
    return out


def load(name):
    with open(DATA / f"{name}.pkl", "rb") as fh:
        return pickle.load(fh)


def j(x):
    if x is None:
        return None
    if isinstance(x, (tuple, list, np.ndarray)):
        return [j(v) for v in x]
    if isinstance(x, (np.floating, np.integer)):
        return float(x)
    return x


# ------------------------------------------------------------ measurements (values only, no judging)
def m_planet():
    out = {}
    for c in load("planet"):
        for i, rec in enumerate(c["frames"]):
            f = timed(f"stab_planet/{c['name']}", lambda: stabilizer_crop("planet").process(make_frame(rec), None))
            obj = f.meta.get("object")
            out[f"{c['name']}#{i}"] = dict(object=j(obj), disk_r=j(f.meta.get("disk_r")),
                                           crop=[f.roi.x, f.roi.y, f.roi.w, f.roi.h], truth=j(rec["truth"]))
    return out


def m_adc():
    out = {}
    for c in load("planet"):
        for i, rec in enumerate(c["frames"]):
            f = engine_frame(rec, "planet")
            r = timed(f"adc/{c['name']}", lambda: adc_update(AdcAssistant(), f))
            scale = 206.265 * 2.4 / c["focal"]
            disp_px = c["adc_truth"][0] / scale
            out[f"{c['name']}#{i}"] = None if r is None else dict(
                raw=[r.raw_dx, r.raw_dy], center=j(r.center), truth=[0.0, disp_px])  # angle 90: +y
    return out


METHODS = ("laplacian", "brenner", "fft")


def m_focus():
    out = {}
    for sw in load("sweeps"):
        mode = "surface" if sw["name"].startswith("moon") else "planet"
        curves = {m: [] for m in METHODS}
        for p in sw["points"]:
            fs = [engine_frame(rec, mode) for rec in p["frames"]]
            for m in METHODS:
                vals = [timed(f"focus_{m}/{sw['name']}", lambda f=f: focus_value(f, m)) for f in fs]
                curves[m].append(float(np.mean(vals)))
        out[sw["name"]] = dict(offsets=[p["offset"] for p in sw["points"]], curves=curves)
    return out


def m_surface():
    out = {}
    for c in load("surface"):
        st = stabilizer_crop("surface")
        rows = []
        for i, rec in enumerate(c["frames"]):
            f = make_frame(rec)
            t = time.perf_counter()
            o = st.process(f, None)
            if i > 0:
                TIMES.setdefault(f"stab_surface/{c['name']}", []).append((time.perf_counter() - t) * 1000)
            rows.append(dict(crop=[o.roi.x, o.roi.y], response=float(st.surface_response), truth=j(rec["truth"])))
        w = c["frames"][0]["roi"][2]
        out[c["name"]] = dict(rows=rows, small_scale=min(1.0, 320 / w))
    return out


def _mid(f: Frame) -> list[float]:
    """The image centre, sensor px."""
    return [f.roi.x + (f.roi.w - 1) / 2, f.roi.y + (f.roi.h - 1) / 2]


def _solve_state(tr):
    fr = tr.frame
    return None if fr is None else dict(centre=j(fr.centre), m=j(fr.px_to_sky))


def m_solve(skip_blind=False):
    out = {}
    cases = load("solves")
    for c in cases:
        cur = [None]
        tr = make_tracker(c, lambda: cur[0], lambda c=c: c["M"])
        fs = [make_frame(r) for r in c["frames"]]
        res = dict(steps=[])
        for k, f in enumerate(fs):
            cur[0] = f
            step = {}
            if k > 0:
                ok_follow = tr._follow(f)
                step["followed"] = bool(ok_follow)
                if k == 1:  # labels match on this very frame (frame_for), timed without its caches
                    def ff(shrunk: bool = False):
                        tr._cache = None
                        if not shrunk:  # (the small copy kept with the frame: the app's stabiliser makes it)
                            f.meta.pop("small_luma", None)
                        return tr.frame_for(f)
                    fr = timed(f"frame_for/{c['name']}", ff)
                    timed(f"frame_for_shrunk/{c['name']}", lambda: ff(True))  # as for a stabilised frame
                    step["frame_for"] = None if fr is None else dict(centre=j(fr.centre), m=j(fr.px_to_sky))

                    def follow():
                        f.meta.pop("small_luma", None)
                        return tr._follow(f)
                    timed(f"follow/{c['name']}", follow)
            t = time.perf_counter()
            tr._solve(f)
            TIMES.setdefault(f"solve{k}/{c['name']}", []).append((time.perf_counter() - t) * 1000)
            step["ok"] = tr.status.startswith("solved")
            step["status"] = tr.status
            step["state"] = _solve_state(tr) if step["ok"] else None
            step["truth"] = j(c["frames"][k]["truth"])
            step["mid"] = _mid(f)
            if not step["ok"]:
                tr.t_solved = 0.0  # (a failed solve keeps the old one: do not judge that)
            res["steps"].append(step)
            tr._next_try = 0.0
        res["M"] = j(c["M"])
        res["scale"] = c["scale"]
        out[c["name"]] = res
    if not skip_blind:
        c = next(c for c in cases if c["name"] == "2500mm_full_8bit")
        f = make_frame(c["frames"][0])
        tr = make_tracker(c, lambda: f, lambda: None)
        t = time.perf_counter()
        tr._solve(f)
        TIMES.setdefault("solve_blind/2500mm_full_8bit", []).append((time.perf_counter() - t) * 1000)
        ok = tr.status.startswith("solved")
        out["blind_2500mm_full_8bit"] = dict(steps=[dict(ok=ok, status=tr.status, state=_solve_state(tr) if ok else None,
                                                         truth=j(c["frames"][0]["truth"]), mid=_mid(f))],
                                             M=j(c["M"]), scale=c["scale"])
    # a frame of pure noise must not solve
    c = cases[4]
    rng = np.random.default_rng(1)
    rec = dict(c["frames"][0])
    rec["data"] = rng.poisson(40, rec["data"].shape).astype(np.uint8)
    f = make_frame(rec)
    tr = make_tracker(c, lambda: f, lambda: c["M"])
    tr._solve(f)
    out["junk"] = dict(ok=tr.status.startswith("solved"), status=tr.status)
    return out


def m_labels():
    out = {}
    for c in load("solves"):
        rec = c["frames"][0]
        f = make_frame(rec)
        fr = MoonFrame(c["view"], np.asarray(c["M"]), tuple(rec["truth"]))
        for lit in (False, True):
            labs = timed(f"labels/{c['name']}", lambda: label_list(fr, f, lit))
            out[f"{c['name']}/lit{int(lit)}"] = [[lb.feature.name, lb.x, lb.y, lb.radius_px, lb.lit] for lb in labs]
    return out


MEASURES = {"planet": m_planet, "adc": m_adc, "focus": m_focus, "surface": m_surface, "solve": m_solve,
            "labels": m_labels}


# ------------------------------------------------------------ judging
class Report:
    def __init__(self):
        self.fails, self.notes = [], []

    def check(self, ok, what):
        if not ok:
            self.fails.append(what)

    def note(self, s):
        self.notes.append(s)


def spearman(a, b):
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def judge_planet(b, n, R):
    for k, bb in b.items():
        nn = n[k]
        if bb["object"] is None or nn["object"] is None:
            R.check(bb["object"] is None and nn["object"] is None, f"planet {k}: disk found {bb['object'] is not None} -> {nn['object'] is not None}")
            continue
        d = math.dist(bb["object"], nn["object"])
        R.check(d <= 0.15, f"planet {k}: centre moved {d:.3f} px vs baseline (tol 0.15)")
        R.check(abs(nn["disk_r"] / bb["disk_r"] - 1) <= 0.02, f"planet {k}: disk radius {bb['disk_r']:.1f} -> {nn['disk_r']:.1f}")
        dc = max(abs(bb["crop"][0] - nn["crop"][0]), abs(bb["crop"][1] - nn["crop"][1]))
        R.check(dc <= 2 and bb["crop"][2:] == nn["crop"][2:], f"planet {k}: crop {bb['crop']} -> {nn['crop']}")


def judge_adc(b, n, R):
    errs_b, errs_n = [], []
    for k, bb in b.items():
        nn = n[k]
        if bb is None or nn is None:
            R.check(bb is None and nn is None, f"adc {k}: result {bb is not None} -> {nn is not None}")
            continue
        vb, vn = np.array(bb["raw"]), np.array(nn["raw"])
        d = float(np.hypot(*(vb - vn)))
        tol = 0.03 + 0.03 * float(np.hypot(*vb))
        R.check(d <= tol, f"adc {k}: B-R vector {vb.round(3)} -> {vn.round(3)} (|d| {d:.3f} > {tol:.3f})")
        R.check(math.dist(bb["center"], nn["center"]) <= 0.5, f"adc {k}: centre moved {math.dist(bb['center'], nn['center']):.2f} px")
        t = np.array(bb["truth"])
        errs_b.append(np.hypot(*(vb - t)))
        errs_n.append(np.hypot(*(vn - t)))
    if errs_b:
        R.note(f"adc: mean |B-R - truth| baseline {np.mean(errs_b):.3f} px, now {np.mean(errs_n):.3f} px")


def judge_focus(b, n, R):
    for sw, bb in b.items():
        offs = bb["offsets"]
        for m in METHODS:
            cb, cn = np.array(bb["curves"][m]), np.array(n[sw]["curves"][m])
            rb, rn = cb / cb.max(), cn / cn.max()
            ib, inn = int(np.argmax(cb)), int(np.argmax(cn))
            R.check(ib == inn or rn[ib] >= 0.98, f"focus {sw} {m}: peak at {offs[ib]} -> {offs[inn]} (new curve at old peak {rn[ib]:.3f})")
            rho = spearman(cb, cn)
            R.check(rho >= 0.95, f"focus {sw} {m}: rank correlation with baseline {rho:.3f} < 0.95")
            rng_b, rng_n = 1 - rb.min(), 1 - rn.min()
            R.check(rng_n >= 0.8 * rng_b, f"focus {sw} {m}: contrast (1-min/max) {rng_b:.3f} -> {rng_n:.3f} (< 80 %)")
            R.note(f"focus {sw} {m}: max |ratio change| {np.max(np.abs(rb - rn)):.3f}, contrast {rng_b:.3f} -> {rng_n:.3f}")


def judge_surface(b, n, R):
    for k, bb in b.items():
        nn = n[k]
        f = bb["small_scale"]
        tol = 2 + 0.25 / f
        rows_b, rows_n = bb["rows"], nn["rows"]
        t0 = np.array(rows_b[0]["truth"])
        c0b, c0n = np.array(rows_b[0]["crop"]), np.array(rows_n[0]["crop"])
        for i in range(1, len(rows_b)):
            ts = np.array(rows_b[i]["truth"]) - t0
            eb = float(np.max(np.abs(np.array(rows_b[i]["crop"]) - c0b - ts)))
            en = float(np.max(np.abs(np.array(rows_n[i]["crop"]) - c0n - ts)))
            R.check(en <= eb + tol, f"surface {k} #{i}: crop error vs truth {eb:.1f} -> {en:.1f} px (tol +{tol:.1f})")
            rb, rn = rows_b[i]["response"], rows_n[i]["response"]
            R.check(rn >= 0.7 * rb, f"surface {k} #{i}: match response {rb:.3f} -> {rn:.3f}")


def _sky_err(est: dict, step: dict, M) -> float:
    """Arcsec between where `est` (centre: the Moon's, sensor px; m: px_to_sky) and the truth put the image
    centre on the sky."""
    mid = np.asarray(step["mid"], float)
    e = np.asarray(est["m"]) @ (mid - np.asarray(est["centre"])) - np.asarray(M) @ (mid - np.asarray(step["truth"]))
    return float(np.hypot(*e))


def _angle_err(est: dict, M) -> float:
    r = np.asarray(est["m"]) @ np.linalg.inv(np.asarray(M))
    return math.degrees(math.atan2(r[1, 0] - r[0, 1], r[0, 0] + r[1, 1]))


def judge_solve(b, n, R):
    for k, bb in b.items():
        if k == "junk":
            R.check(not n["junk"]["ok"], f"solve junk: a noise frame solved ({n['junk']['status']})")
            continue
        if k not in n:
            continue
        nn, M = n[k], bb["M"]
        for i, (sb, sn) in enumerate(zip(bb["steps"], nn["steps"])):
            if not sb["ok"]:
                R.note(f"solve {k} step {i}: baseline did not solve; now {'solved' if sn['ok'] else 'not solved'}")
                continue
            R.check(sn["ok"], f"solve {k} step {i}: solved -> not solved ({sn['status']})")
            if not sn["ok"]:
                continue
            eb, en = _sky_err(sb["state"], sb, M), _sky_err(sn["state"], sn, M)
            ab, an = _angle_err(sb["state"], M), _angle_err(sn["state"], M)
            R.check(en <= eb + 1.5, f"solve {k} step {i}: image centre error {eb:.2f}\" -> {en:.2f}\" (tol +1.5\")")
            R.check(abs(an) <= abs(ab) + 0.2, f"solve {k} step {i}: angle error {ab:.3f} -> {an:.3f} deg")
            if sb.get("frame_for") is not None:
                ff = sn.get("frame_for")
                R.check(ff is not None, f"solve {k}: frame_for lost the match")
                if ff is not None:  # the label match on the next frame, in px at the image centre
                    tb = _sky_err(sb["frame_for"], sb, M) / bb["scale"]
                    tn = _sky_err(ff, sn, M) / nn["scale"]
                    R.check(tn <= tb + 1.0, f"solve {k}: frame_for error at the image centre {tb:.2f} -> {tn:.2f} px")


def judge_labels(b, n, R):
    for k, lb in b.items():
        ln = n[k]
        R.check([x[0] for x in lb] == [x[0] for x in ln], f"labels {k}: names differ")
        if len(lb) == len(ln) and lb:
            d = max(max(abs(a[1] - c[1]), abs(a[2] - c[2]), abs(a[3] - c[3])) for a, c in zip(lb, ln))
            R.check(d <= 1e-3, f"labels {k}: positions moved {d:.4f} px")
            R.check([x[4] for x in lb] == [x[4] for x in ln], f"labels {k}: lit flags differ")


JUDGES = {"planet": judge_planet, "adc": judge_adc, "focus": judge_focus, "surface": judge_surface,
          "solve": judge_solve, "labels": judge_labels}


def timing_table(bt, nt):
    print("\n## Timing (median ms per call; ratio = baseline / now)")
    groups = {}
    for key in sorted(set(bt) | set(nt)):
        op = key.split("/")[0]
        groups.setdefault(op, []).append(key)
    for op, keys in groups.items():
        print(f"\n{op}")
        for key in keys:
            b, nw = bt.get(key), nt.get(key)
            b = float(np.median(b)) if b else float("nan")
            nw = float(np.median(nw)) if nw else float("nan")
            print(f"  {key.split('/', 1)[1]:<26} {b:9.2f} -> {nw:9.2f}   x{b / nw if nw else float('nan'):.2f}")


def main():
    global REPS
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--only", default=",".join(MEASURES))
    ap.add_argument("--skip-blind", action="store_true")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--base", default=str(BASE), help="baseline file to write or compare against")
    a = ap.parse_args()
    REPS = a.reps
    base_file = Path(a.base)
    print(f"code under test: {Path(planetary_imager.__file__).parent}")
    if maps.get() is None:
        sys.exit("Moon maps are missing")
    parts = [p for p in a.only.split(",") if p]
    values = {}
    for p in parts:
        t = time.perf_counter()
        values[p] = m_solve(a.skip_blind) if p == "solve" else MEASURES[p]()
        print(f"measured {p} in {time.perf_counter() - t:.1f} s", flush=True)
    if a.baseline:
        old = json.loads(base_file.read_text()) if base_file.exists() else {"values": {}, "times": {}}
        old["values"].update(values)
        old["times"].update(TIMES)
        base_file.write_text(json.dumps(old, indent=1))
        print(f"baseline written: {base_file}")
        return 0
    base = json.loads(base_file.read_text())
    R = Report()
    for p in parts:
        JUDGES[p](base["values"][p], values[p], R)
    timing_table({k: v for k, v in base["times"].items() if k in TIMES}, TIMES)
    print("\n## Notes")
    for s in R.notes:
        print("  " + s)
    print(f"\n## Result: {'PASS' if not R.fails else f'FAIL ({len(R.fails)})'}")
    for s in R.fails:
        print("  FAIL " + s)
    return 1 if R.fails else 0


if __name__ == "__main__":
    sys.exit(main())
