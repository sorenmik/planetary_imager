"""Fit mean orbits of the bright moons of Jupiter, Saturn, Uranus and Neptune to JPL Horizons positions.

    python scripts/fit_satellite_orbits.py

Asks JPL Horizons (https://ssd.jpl.nasa.gov/horizons/) for planet-centred positions every 6 hours over 2022-
2034, fits each moon with a Keplerian ellipse whose node and pericentre turn at constant rates (against the
planet's equator), and writes src/planetary_imager/bodies/data/satellites.json for bodies/moons.py. Prints the
fit's largest error, in the planet's radii. Run it again (with a later span) to refresh the orbits.
"""
from __future__ import annotations

import json
import math
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from planetary_imager.bodies.catalog import BODIES  # noqa: E402
from planetary_imager.bodies.ephemeris import _frame, _frame_x  # noqa: E402

OUT = ROOT / "src" / "planetary_imager" / "bodies" / "data" / "satellites.json"
START, STOP, STEP = "2022-01-01", "2034-01-01", "6 h"
EPOCH = 2461041.5  # 2026-01-01 0h TDB

# planet: [(Horizons id, name, radius km, magnitude at mean opposition)]
MOONS = {
    "jupiter": [(501, "Io", 1821.6, 5.0), (502, "Europa", 1560.8, 5.3), (503, "Ganymede", 2634.1, 4.6),
                (504, "Callisto", 2410.3, 5.7)],
    "saturn": [(602, "Enceladus", 252.1, 11.7), (603, "Tethys", 531.1, 10.2), (604, "Dione", 561.4, 10.4),
               (605, "Rhea", 763.8, 9.7), (606, "Titan", 2574.7, 8.3), (608, "Iapetus", 734.5, 11.0)],
    "uranus": [(701, "Ariel", 578.9, 14.2), (702, "Umbriel", 584.7, 14.9), (703, "Titania", 788.9, 13.7),
               (704, "Oberon", 761.4, 13.9)],
    "neptune": [(801, "Triton", 1353.4, 13.5)],
}
CENTRE = {"jupiter": "500@599", "saturn": "500@699", "uranus": "500@799", "neptune": "500@899"}
# where to start the fit, for moons whose orbits turn too fast to find it from nothing: eccentricity, and how fast
# node and pericentre turn (degrees a day). Io and Europa pull each other's pericentre round in 487 days
START_AT = {"Io": (0.004, 0.0, -0.7395), "Europa": (0.009, -0.033, -0.7395), "Ganymede": (0.002, -0.013, 0.005),
            "Callisto": (0.007, 0.0, 0.002)}


def horizons(moon: int, centre: str) -> tuple[np.ndarray, np.ndarray]:
    """(JD TDB, positions km ICRF) from Horizons' vector tables."""
    q = {"format": "text", "COMMAND": f"'{moon}'", "OBJ_DATA": "'NO'", "MAKE_EPHEM": "'YES'",
         "EPHEM_TYPE": "'VECTORS'", "CENTER": f"'{centre}'", "REF_PLANE": "'FRAME'", "REF_SYSTEM": "'ICRF'",
         "VEC_TABLE": "'1'", "VEC_CORR": "'NONE'", "OUT_UNITS": "'KM-S'", "CSV_FORMAT": "'YES'",
         "START_TIME": f"'{START}'", "STOP_TIME": f"'{STOP}'", "STEP_SIZE": f"'{STEP}'"}
    url = "https://ssd.jpl.nasa.gov/api/horizons.api?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"User-Agent": "planetary-imager-orbit-fit"})
    text = urllib.request.urlopen(req, timeout=120).read().decode()
    body = text.split("$$SOE")[1].split("$$EOE")[0]
    rows = [r.split(",") for r in body.strip().splitlines()]
    jd = np.array([float(r[0]) for r in rows])
    xyz = np.array([[float(r[2]), float(r[3]), float(r[4])] for r in rows])
    return jd, xyz


def equator_frame(planet: str) -> np.ndarray:
    """ICRF -> the planet's equatorial frame (x: ascending node on the ICRF equator, z: north pole)."""
    a0, d0 = BODIES[planet].pole((EPOCH - 2451545.0) / 36525.0)
    return _frame_x(90.0 - d0) @ _frame(90.0 + a0)


def model(p: np.ndarray, dt: np.ndarray) -> np.ndarray:
    """Positions (N x 3, equatorial frame) for parameters a, e, i, node, varpi, lambda, n, node_rate,
    varpi_rate (degrees and degrees/day; varpi = node + argument of pericentre, lambda = varpi + M)."""
    a, e, i, node, varpi, lam, n, dnode, dvarpi = p
    e = abs(e)
    om = np.radians(node + dnode * dt)
    vp = np.radians(varpi + dvarpi * dt)
    m = np.radians(lam + n * dt) - vp
    ea = m.copy()
    for _ in range(12):
        ea -= (ea - e * np.sin(ea) - m) / (1 - e * np.cos(ea))
    xp, yp = a * (np.cos(ea) - e), a * math.sqrt(1 - e * e) * np.sin(ea)
    w = vp - om
    ir = math.radians(i)
    cw, sw, co, so, ci, si = np.cos(w), np.sin(w), np.cos(om), np.sin(om), math.cos(ir), math.sin(ir)
    return np.stack([(cw * co - sw * so * ci) * xp + (-sw * co - cw * so * ci) * yp,
                     (cw * so + sw * co * ci) * xp + (-sw * so + cw * co * ci) * yp,
                     (sw * si) * xp + (cw * si) * yp], axis=1)


def first_guess(dt: np.ndarray, r: np.ndarray) -> np.ndarray:
    h = np.cross(r[:-1], r[1:]).mean(axis=0)
    h /= np.linalg.norm(h)
    i = math.degrees(math.acos(h[2]))
    node = math.degrees(math.atan2(h[0], -h[1]))
    # in-plane angle from the node, unwrapped: its slope is the mean motion
    nv = np.array([math.cos(math.radians(node)), math.sin(math.radians(node)), 0.0])
    bv = np.cross(h, nv)
    ang = np.unwrap(np.arctan2(r @ bv, r @ nv))
    n, u0 = np.polyfit(dt, np.degrees(ang), 1)
    a = float(np.linalg.norm(r, axis=1).mean())
    return np.array([a, 0.01, i, node, node, node + u0, n, 0.0, 0.0])


def fit(dt: np.ndarray, r: np.ndarray, start: tuple[float, float, float] | None = None) -> np.ndarray:
    """Levenberg-Marquardt with numerical derivatives. start: see START_AT."""
    p = first_guess(dt, r)
    if start is not None:
        p[1], p[7], p[8] = start
    lam_d = 1e-3
    res = (model(p, dt) - r).ravel()
    cost = res @ res
    steps = np.array([1e-3, 1e-6, 1e-5, 1e-5, 1e-4, 1e-6, 1e-9, 1e-7, 1e-7])
    for _ in range(200):
        jac = np.empty((res.size, p.size))
        for k in range(p.size):
            q = p.copy()
            q[k] += steps[k] * max(1.0, abs(p[k])) if k == 0 else steps[k]
            jac[:, k] = ((model(q, dt) - r).ravel() - res) / (q[k] - p[k])
        jtj, jtr = jac.T @ jac, jac.T @ res
        improved = False
        for _ in range(12):
            dp = np.linalg.solve(jtj + lam_d * np.diag(np.diag(jtj) + 1e-12), -jtr)
            q = p + dp
            r2 = (model(q, dt) - r).ravel()
            if r2 @ r2 < cost:
                p, res, cost = q, r2, r2 @ r2
                lam_d = max(lam_d / 3, 1e-12)
                improved = True
                break
            lam_d *= 4
        if not improved or np.all(np.abs(dp) < 1e-12 * (1 + np.abs(p))):
            break
    return p


def main() -> None:
    out: dict = {}
    for planet, moons in MOONS.items():
        frame = equator_frame(planet)
        rad = BODIES[planet].radius_km
        out[planet] = []
        for hid, name, rkm, mag in moons:
            jd, xyz = horizons(hid, CENTRE[planet])
            r = xyz @ frame.T
            dt = jd - EPOCH
            p = fit(dt, r, START_AT.get(name))
            err = np.linalg.norm(model(p, dt) - r, axis=1) / rad
            a, e, i, node, varpi, lam, n, dnode, dvarpi = p
            e = abs(e)  # (model() takes it so, with the same pericentre)
            print(f"{planet:8s} {name:10s} a={a / rad:6.2f} R  e={e:.4f}  i={i:6.2f}  P={360 / n:8.4f} d  "
                  f"error max {err.max():.3f} R, rms {math.sqrt((err ** 2).mean()):.3f} R")
            out[planet].append({
                "name": name, "radius_km": rkm, "mag": mag, "epoch": EPOCH, "a": a, "e": e, "i": i,
                "node": node % 360.0, "node_rate": dnode, "peri": (varpi - node) % 360.0, "peri_rate": dvarpi - dnode,
                "m0": (lam - varpi) % 360.0, "n": n - dvarpi, "frame": frame.tolist(),
                "fit": f"JPL Horizons {START}..{STOP}, max error {err.max():.3f} planet radii"})
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
