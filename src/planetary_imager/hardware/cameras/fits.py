"""Reading the FITS images INDI camera drivers send: one 2-D image, 8/16/32-bit integer or float, optionally
zlib-compressed (".fits.z"). Only what that needs, no general FITS support."""
from __future__ import annotations

import zlib

import numpy as np

BLOCK = 2880
_TYPES = {8: ">u1", 16: ">i2", 32: ">i4", -32: ">f4", -64: ">f8"}


def header(data: bytes) -> tuple[dict[str, object], int]:
    """(the cards, where the data starts)."""
    cards: dict[str, object] = {}
    pos = 0
    while pos + 80 <= len(data):
        card = data[pos:pos + 80].decode("ascii", "replace")
        pos += 80
        key = card[:8].strip()
        if key == "END":
            return cards, -(-pos // BLOCK) * BLOCK
        if card[8:10] != "= ":
            continue
        raw = card[10:].split("/", 1)[0].strip() if not card[10:].strip().startswith("'") else card[10:].strip()
        if raw.startswith("'"):
            cards[key] = raw[1:].split("'", 1)[0].rstrip()
        elif raw in ("T", "F"):
            cards[key] = raw == "T"
        else:
            try:
                cards[key] = int(raw)
            except ValueError:
                try:
                    cards[key] = float(raw)
                except ValueError:
                    cards[key] = raw
    raise ValueError("not a FITS file: no END card")


def read(data: bytes, fmt: str = ".fits") -> tuple[np.ndarray, dict[str, object]]:
    """(the image as (height, width), its header). Integer images keep their values (BZERO applied)."""
    if fmt.endswith(".z"):
        data = zlib.decompress(data)
    cards, start = header(data)
    bitpix = int(cards.get("BITPIX", 0))
    if bitpix not in _TYPES:
        raise ValueError(f"FITS: BITPIX {bitpix} is not supported")
    naxis = int(cards.get("NAXIS", 0))
    if naxis != 2:
        raise ValueError(f"FITS: {naxis} axes; only 2-D (raw) images are supported")
    w, h = int(cards["NAXIS1"]), int(cards["NAXIS2"])
    dt = np.dtype(_TYPES[bitpix])
    n = w * h * dt.itemsize
    if len(data) < start + n:
        raise ValueError("FITS: the image data is cut short")
    img = np.frombuffer(data, dt, w * h, start).reshape(h, w)
    bzero, bscale = float(cards.get("BZERO", 0) or 0), float(cards.get("BSCALE", 1) or 1)
    if bitpix == 16 and bzero == 32768 and bscale == 1:
        return (img.view(">u2") ^ 0x8000).astype(np.uint16), cards  # the usual unsigned 16-bit
    if bitpix > 0 and bscale == 1 and bzero == 0:
        return img.astype(np.uint16 if bitpix == 8 else img.dtype.newbyteorder("=")), cards
    return img.astype(np.float64) * bscale + bzero, cards


def write(img: np.ndarray, cards: dict[str, object] | None = None) -> bytes:
    """A minimal FITS file of a 2-D uint8 or uint16 image (for the tests' fake servers)."""
    h, w = img.shape
    if img.dtype == np.uint8:
        head = {"SIMPLE": True, "BITPIX": 8, "NAXIS": 2, "NAXIS1": w, "NAXIS2": h}
        body = img.astype(">u1").tobytes()
    else:
        head = {"SIMPLE": True, "BITPIX": 16, "NAXIS": 2, "NAXIS1": w, "NAXIS2": h, "BZERO": 32768, "BSCALE": 1}
        body = (img.astype(np.uint16) ^ 0x8000).astype(">u2").tobytes()
    head.update(cards or {})
    lines = []
    for k, v in head.items():
        val = "T" if v is True else "F" if v is False else f"'{v}'" if isinstance(v, str) else str(v)
        lines.append(f"{k:<8}= {val:>20}".ljust(80))
    lines.append("END".ljust(80))
    text = "".join(lines).encode("ascii")
    text += b" " * (-len(text) % BLOCK)
    return text + body + b"\0" * (-len(body) % BLOCK)
