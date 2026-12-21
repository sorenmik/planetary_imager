"""Is the computer's clock right? Asks an internet time server (SNTP, RFC 4330).

WinJUPOS derotates and combines captures by their times, so the times in the file names, the SER header and
the .txt file must be right: Jupiter's surface moves 0.1″ at the centre of the disk in about 25 seconds, and
a computer that is not synchronised drifts by seconds a week. The app cannot set the clock (that needs
administrator rights), so it measures the error, warns, writes it into every recording's .txt file and, if
asked, corrects the recordings' times by it.

One small UDP packet to a public time server, holding only the computer's current time; no account.
"""
from __future__ import annotations

import socket
import struct
import time
from dataclasses import dataclass

SERVERS = ("pool.ntp.org", "time.cloudflare.com", "time.google.com")
PORT = 123
NTP_EPOCH = 2208988800  # seconds from 1900-01-01 (NTP) to 1970-01-01 (Unix)
TIMEOUT_S = 2.0
SAMPLES = 3  # queries per check; the one with the shortest round trip is kept
CHECK_EVERY_S = 2 * 3600.0  # a check while the program runs (the clock drifts slowly)
RETRY_S = 600.0  # after a failure (offline ...)
WARN_S = 0.5  # an error this large is shown as a warning


@dataclass(frozen=True)
class ClockCheck:
    error_s: float  # the computer's clock minus the true time: positive = the computer is fast
    uncertainty_s: float  # half the round trip: the error is right to about this
    server: str
    checked_at: float  # time.time() of the check (the computer's clock)

    @property
    def is_off(self) -> bool:
        return abs(self.error_s) >= WARN_S

    def text(self) -> str:
        """"0.04 s fast", "2.3 s slow", "right (to 0.01 s)"."""
        e = self.error_s
        if abs(e) < max(0.01, self.uncertainty_s):
            return f"right (to {max(0.01, self.uncertainty_s):.2f} s)"
        return f"{_fmt(abs(e))} {'fast' if e > 0 else 'slow'}"


def _fmt(s: float) -> str:
    if s < 10:
        return f"{s:.2f} s"
    if s < 120:
        return f"{s:.0f} s"
    if s < 7200:
        return f"{s / 60:.0f} min"
    return f"{s / 3600:.1f} h"


def to_ntp(t: float) -> bytes:
    """Unix time -> the 64-bit NTP timestamp (32 bits of seconds, 32 of fraction)."""
    t += NTP_EPOCH
    sec = int(t)
    return struct.pack("!II", sec & 0xFFFFFFFF, int((t - sec) * 2**32) & 0xFFFFFFFF)


def from_ntp(b: bytes) -> float:
    sec, frac = struct.unpack("!II", b)
    return sec - NTP_EPOCH + frac / 2**32


def request(t1: float) -> bytes:
    """A client request (version 4, mode 3) carrying the send time in its transmit field; the server echoes it
    back as the originate time, which ties the answer to this request."""
    return bytes([0x23]) + bytes(39) + to_ntp(t1)


def parse(reply: bytes, sent: bytes, t4: float) -> tuple[float, float]:
    """(offset, round trip) from a server's reply; offset = true time minus the computer's. Raises ValueError
    for anything that is not a usable answer to `sent`."""
    if len(reply) < 48:
        raise ValueError("short reply")
    mode, stratum = reply[0] & 0x7, reply[1]
    if mode != 4:
        raise ValueError(f"not a server reply (mode {mode})")
    if stratum == 0 or stratum > 15:
        raise ValueError(f"server not synchronised (stratum {stratum})")
    if reply[24:32] != sent[40:48]:
        raise ValueError("reply to another request")
    t1 = from_ntp(sent[40:48])
    t2, t3 = from_ntp(reply[32:40]), from_ntp(reply[40:48])
    rtt = (t4 - t1) - (t3 - t2)
    if rtt < 0 or rtt > 2 * TIMEOUT_S:
        raise ValueError(f"implausible round trip {rtt:.3f} s")
    return ((t2 - t1) + (t3 - t4)) / 2, rtt


def query(server: str, port: int = PORT, timeout: float = TIMEOUT_S) -> tuple[float, float]:
    """One SNTP exchange: (offset, round trip). Raises OSError or ValueError."""
    addr = socket.getaddrinfo(server, port, type=socket.SOCK_DGRAM)[0]
    with socket.socket(addr[0], socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        pkt = request(time.time())
        s.sendto(pkt, addr[4])
        while True:
            data, _ = s.recvfrom(512)
            t4 = time.time()
            try:
                return parse(data, pkt, t4)
            except ValueError as e:
                if "another request" not in str(e):
                    raise  # (a late answer to an earlier packet: wait for ours)


def check(servers: tuple[str, ...] = SERVERS, port: int = PORT, samples: int = SAMPLES,
          timeout: float = TIMEOUT_S) -> ClockCheck:
    """Measure the clock's error against the first server that answers. Raises OSError when none does."""
    last: Exception | None = None
    for server in servers:
        best: tuple[float, float] | None = None
        for _ in range(samples):
            try:
                off, rtt = query(server, port, timeout)
            except (OSError, ValueError) as e:
                last = e
                continue
            if best is None or rtt < best[1]:
                best = (off, rtt)
        if best is not None:
            return ClockCheck(-best[0], best[1] / 2, server, time.time())
    raise OSError(f"no time server answered ({last})")
