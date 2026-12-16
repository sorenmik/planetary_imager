"""WinJUPOS-compatible file naming and settings sidecar."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path


def safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.+-]", "_", s.strip()) or "Target"


def winjupos_stem(target: str, mid_utc: float, tag: str = "") -> str:
    """'2026-12-16-2134_5-Jupiter[-tag]' — time is the capture midpoint, UTC, tenths of a minute."""
    dt = datetime.fromtimestamp(mid_utc, timezone.utc)
    tenth = int((dt.second + dt.microsecond / 1e6) / 6)
    stem = f"{dt:%Y-%m-%d-%H%M}_{tenth}-{safe(target)}"
    return f"{stem}-{safe(tag)}" if tag else stem


def capture_dir(root: str | Path, target: str, start_utc: float) -> Path:
    d = Path(root) / safe(target) / datetime.fromtimestamp(start_utc, timezone.utc).strftime("%Y-%m-%d")
    d.mkdir(parents=True, exist_ok=True)
    return d


def unique(path: Path) -> Path:
    if not path.exists():
        return path
    i = 1
    while True:
        p = path.with_name(f"{path.stem}_{i}{path.suffix}")
        if not p.exists():
            return p
        i += 1


def write_sidecar(path: Path, info: dict) -> None:
    lines = [f"{k}={v}" for k, v in info.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
