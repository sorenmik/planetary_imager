"""ASCOM Alpaca mounts: the ASCOM interface over HTTP, on any system. Alpaca devices answer a UDP broadcast on
port 32227 ("alpacadiscovery1") with their HTTP port; their management API lists the devices behind it.

Alpaca servers: OnStepX's and many WiFi mounts' own, ASCOM Remote and the ASCOM Platform's Alpaca bridge on a
Windows PC, OpenAstro AlpacaBridge for INDI drivers, the ASCOM Omni-Simulators...
"""
from __future__ import annotations

import itertools
import json
import logging
import random
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .ascom_common import PARAMS, AscomLikeMount
from .mount import MountError

log = logging.getLogger(__name__)

DISCOVERY_PORT = 32227
DISCOVERY_MESSAGE = b"alpacadiscovery1"
CLIENT_ID = random.randint(1, 65535)
_transactions = itertools.count(1)


@dataclass
class AlpacaDevice:
    host: str
    port: int
    number: int
    name: str
    unique_id: str = ""

    def label(self) -> str:
        return f"{self.name} ({self.host}:{self.port}, device {self.number})"


def _http(method: str, url: str, data: dict | None = None, timeout: float = 5.0) -> dict:
    body = None
    headers = {"Accept": "application/json"}
    if data is not None:
        body = urllib.parse.urlencode(data).encode("ascii")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - the user's own device
            payload = r.read()
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace").strip()
        raise MountError(f"Alpaca: HTTP {e.code} {text[:200]}") from e
    except (urllib.error.URLError, OSError) as e:
        raise MountError(f"Alpaca: cannot reach {urllib.parse.urlsplit(url).netloc}: {e}") from e
    try:
        return json.loads(payload.decode("utf-8"))
    except ValueError as e:
        raise MountError(f"Alpaca: not a JSON reply from {url}") from e


def _value(reply: dict, what: str):
    err = int(reply.get("ErrorNumber", 0) or 0)
    if err:
        raise MountError(f"{what}: {reply.get('ErrorMessage') or f'Alpaca error 0x{err:X}'}")
    return reply.get("Value")


def discover(timeout: float = 1.5, targets: tuple[str, ...] = ("255.255.255.255", "127.0.0.1"),
             port: int = DISCOVERY_PORT) -> list[tuple[str, int]]:
    """(host, HTTP port) of every Alpaca server that answers the discovery broadcast."""
    found: dict[tuple[str, int], None] = {}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.bind(("", 0))
        for t in targets:
            try:
                s.sendto(DISCOVERY_MESSAGE, (t, port))
            except OSError:
                pass
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            s.settimeout(left)
            try:
                data, addr = s.recvfrom(1024)
            except (socket.timeout, TimeoutError):
                break
            except OSError:
                continue
            try:
                p = int(json.loads(data.decode("utf-8"))["AlpacaPort"])
            except (ValueError, KeyError, TypeError):
                continue
            found[(addr[0], p)] = None
    finally:
        s.close()
    return list(found)


def devices(host: str, port: int, kind: str = "telescope", timeout: float = 3.0) -> list[AlpacaDevice]:
    """The devices of one kind ("telescope", "camera" ...) an Alpaca server offers."""
    reply = _http("GET", f"http://{host}:{port}/management/v1/configureddevices?ClientID={CLIENT_ID}"
                         f"&ClientTransactionID={next(_transactions)}", timeout=timeout)
    out = []
    for d in _value(reply, "Alpaca devices") or []:
        if str(d.get("DeviceType", "")).lower() == kind:
            out.append(AlpacaDevice(host, port, int(d.get("DeviceNumber", 0)), str(d.get("DeviceName", "")),
                                    str(d.get("UniqueID", ""))))
    return out


def telescopes(host: str, port: int, timeout: float = 3.0) -> list[AlpacaDevice]:
    """The telescopes (mounts) an Alpaca server offers."""
    return devices(host, port, "telescope", timeout)


class AlpacaMount(AscomLikeMount):
    name = "Alpaca"

    def __init__(self, host: str, port: int = 11111, device: int = 0, guide_rate: float = 0.5) -> None:
        super().__init__(guide_rate)
        self.base = f"http://{host}:{port}/api/v1/telescope/{int(device)}"

    def _ids(self) -> dict:
        return {"ClientID": CLIENT_ID, "ClientTransactionID": next(_transactions)}

    @staticmethod
    def _form(v) -> str:
        if isinstance(v, bool):
            return "True" if v else "False"
        return str(v)

    def _get(self, name: str, *args):
        q = {**dict(zip(PARAMS.get(name, ()), (self._form(a) for a in args))), **self._ids()}
        url = f"{self.base}/{name.lower()}?{urllib.parse.urlencode(q)}"
        return _value(_http("GET", url), name)

    def _set(self, name: str, value) -> None:
        _value(_http("PUT", f"{self.base}/{name.lower()}", {name: self._form(value), **self._ids()}), name)

    def _call(self, name: str, *args):
        data = {**dict(zip(PARAMS.get(name, ()), (self._form(a) for a in args))), **self._ids()}
        timeout = 120.0 if name == "SlewToCoordinates" else 10.0
        return _value(_http("PUT", f"{self.base}/{name.lower()}", data, timeout=timeout), name)
