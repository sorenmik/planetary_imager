"""Cameras served by ASCOM Alpaca (HTTP, any system): found by the discovery broadcast, or at an address in the
settings (``camera_params["alpaca"]["servers"]``: "host:port" …). Images come as Alpaca's "ImageBytes" (binary)
when the server offers it, else as JSON."""
from __future__ import annotations

import json
import struct
import urllib.error
import urllib.parse
import urllib.request

import numpy as np

from .. import alpaca
from ..camera import CameraError
from ..mount import MountError
from .ascom_like import AscomLikeCamera

IMAGEBYTES = "application/imagebytes"
#: Alpaca's ImageBytes element types -> numpy
_ELEMENT = {1: "<i2", 2: "<i4", 3: "<f8", 4: "<f4", 5: "<u8", 6: "<u1", 7: "<i8", 8: "<u2"}


def parse_imagebytes(data: bytes) -> np.ndarray:
    """An ImageBytes reply as (height, width)."""
    if len(data) < 44:
        raise CameraError("Alpaca: ImageBytes reply too short")
    (version, err, _ctid, _stid, start, _img_type, tx_type, rank, d1, d2, _d3) = struct.unpack_from("<11i", data)
    if err:
        raise CameraError(f"Alpaca image: {data[start:].decode('utf-8', 'replace') or f'error 0x{err:X}'}")
    if version != 1 or rank != 2 or tx_type not in _ELEMENT:
        raise CameraError(f"Alpaca: unsupported image (version {version}, rank {rank}, type {tx_type})")
    dt = np.dtype(_ELEMENT[tx_type])
    if len(data) < start + d1 * d2 * dt.itemsize:
        raise CameraError("Alpaca: image cut short")
    return np.frombuffer(data, dt, d1 * d2, start).reshape(d1, d2).T  # [x][y], y fastest -> rows


class AlpacaCamera(AscomLikeCamera):
    def __init__(self, host: str, port: int, number: int = 0, name: str = "", timeout: float = 10.0) -> None:
        super().__init__(name or f"Alpaca camera {number}")
        self.base = f"http://{host}:{port}/api/v1/camera/{number}/"
        self.timeout = timeout

    def _request(self, method: str, prop: str, data: dict | None = None, accept: str = "application/json",
                 timeout: float | None = None) -> tuple[str, bytes]:
        q = {"ClientID": alpaca.CLIENT_ID, "ClientTransactionID": next(alpaca._transactions)}
        url = self.base + prop.lower()
        body = None
        headers = {"Accept": accept}
        if method == "GET":
            url += "?" + urllib.parse.urlencode(q)
        else:
            body = urllib.parse.urlencode({**q, **(data or {})}).encode("ascii")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:  # noqa: S310 - user's device
                return r.headers.get("Content-Type", ""), r.read()
        except urllib.error.HTTPError as e:
            raise CameraError(f"Alpaca {prop}: HTTP {e.code} {e.read().decode('utf-8', 'replace')[:200]}") from e
        except (urllib.error.URLError, OSError) as e:
            raise CameraError(f"Alpaca: cannot reach {urllib.parse.urlsplit(url).netloc}: {e}") from e

    def _json(self, method: str, prop: str, data: dict | None = None, timeout: float | None = None):
        _, payload = self._request(method, prop, data, timeout=timeout)
        try:
            reply = json.loads(payload.decode("utf-8"))
        except ValueError as e:
            raise CameraError(f"Alpaca {prop}: not a JSON reply") from e
        try:
            return alpaca._value(reply, prop)
        except MountError as e:
            raise CameraError(str(e)) from e

    def _get(self, prop: str):
        return self._json("GET", prop)

    def _put(self, prop: str, value) -> None:
        v = str(value).lower() if isinstance(value, bool) else value
        self._json("PUT", prop, {prop: v})

    def _start_exposure(self, seconds: float) -> None:
        self._json("PUT", "startexposure", {"Duration": seconds, "Light": "true"})

    def _abort(self) -> None:
        self._json("PUT", "abortexposure")

    def _image(self, w: int, h: int) -> np.ndarray:
        ctype, payload = self._request("GET", "imagearray", accept=f"{IMAGEBYTES}, application/json", timeout=120)
        if ctype.split(";")[0].strip().lower() == IMAGEBYTES:
            return parse_imagebytes(payload)
        try:
            reply = json.loads(payload.decode("utf-8"))
            value = alpaca._value(reply, "imagearray")
        except (ValueError, MountError) as e:
            raise CameraError(f"Alpaca image: {e}") from e
        return np.asarray(value, dtype=np.int64).T


def _servers(settings) -> list[tuple[str, int]]:
    from .registry import params

    found = alpaca.discover()
    for s in params(settings, "alpaca").get("servers", []) or []:
        host, _, port = str(s).rpartition(":")
        try:
            found.append((host or str(s), int(port)))
        except ValueError:
            continue
    return list(dict.fromkeys(found))


def scan(backend, settings) -> list:
    from .registry import CameraRef

    out = []
    for host, port in _servers(settings):
        try:
            devs = alpaca.devices(host, port, "camera")
        except MountError:
            continue
        for d in devs:
            out.append(CameraRef(backend.key, f"{host}:{port}/{d.number}", d.name, d.unique_id, f"{host}:{port}"))
    return out


def open_camera(backend, ref, settings, sky=None):
    addr, _, number = ref.id.rpartition("/")
    host, _, port = addr.rpartition(":")
    return AlpacaCamera(host, int(port), int(number or 0), ref.model)
