"""Byte links to a mount: serial port (USB), TCP and UDP (WiFi). All drivers talk through one of these."""
from __future__ import annotations

import contextlib
import socket
import time

from .mount import MountError


def _no_answer(got: bytes) -> str:
    return f"the mount's answer was cut short (got {got!r})" if got else "the mount does not answer"


@contextlib.contextmanager
def _link(where: str):
    """A cable that is pulled out, a network that is gone: an error of the mount's like any other, which every caller
    is prepared for (pyserial and sockets raise OSErrors)."""
    try:
        yield
    except OSError as e:
        raise MountError(f"the connection to the mount ({where}) is lost: {e}") from e


class Transport:
    def write(self, data: bytes) -> None: ...
    def read(self, n: int, timeout: float) -> bytes: ...
    def flush_input(self) -> None: ...
    def close(self) -> None: ...

    def read_until(self, term: bytes = b"#", timeout: float = 2.0) -> bytes:
        buf = b""
        t_end = time.monotonic() + timeout
        while time.monotonic() < t_end:
            c = self.read(1, max(0.01, t_end - time.monotonic()))
            if not c:
                continue
            buf += c
            if buf.endswith(term):
                return buf
        raise MountError(_no_answer(buf))

    def read_exact(self, n: int, timeout: float = 2.0) -> bytes:
        """Exactly n bytes (binary replies may contain any byte, so no terminator can be searched for)."""
        buf = b""
        t_end = time.monotonic() + timeout
        while len(buf) < n and time.monotonic() < t_end:
            buf += self.read(n - len(buf), max(0.01, t_end - time.monotonic()))
        if len(buf) < n:
            raise MountError(_no_answer(buf))
        return buf


class SerialTransport(Transport):
    def __init__(self, port: str, baud: int = 9600) -> None:
        import serial  # pyserial

        self._port = port
        try:
            self._s = serial.Serial(port, baud, timeout=0.05, write_timeout=2.0)
        except serial.SerialException as e:
            raise MountError(f"cannot open {port}: {e}") from e

    def write(self, data: bytes) -> None:
        with _link(self._port):
            self._s.write(data)

    def read(self, n: int, timeout: float) -> bytes:
        with _link(self._port):
            self._s.timeout = timeout
            return self._s.read(n)

    def flush_input(self) -> None:
        with _link(self._port):
            self._s.reset_input_buffer()

    def close(self) -> None:
        self._s.close()


class TcpTransport(Transport):
    def __init__(self, host: str, port: int = 9999, timeout: float = 3.0) -> None:
        try:
            self._s = socket.create_connection((host, port), timeout=timeout)
        except OSError as e:
            raise MountError(f"cannot reach {host}:{port}: {e}") from e
        self._name = f"{host}:{port}"
        self._s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def write(self, data: bytes) -> None:
        with _link(self._name):
            self._s.sendall(data)

    def read(self, n: int, timeout: float) -> bytes:
        with _link(self._name):
            self._s.settimeout(timeout)
            try:
                return self._s.recv(n)
            except (socket.timeout, TimeoutError):
                return b""

    def flush_input(self) -> None:
        self._s.setblocking(False)
        try:
            while self._s.recv(4096):
                pass
        except (BlockingIOError, OSError):
            pass
        finally:
            self._s.setblocking(True)

    def close(self) -> None:
        self._s.close()


class UdpTransport(Transport):
    """One command per datagram, one reply per datagram (Sky-Watcher's WiFi: UDP port 11880). Reads hand out the
    bytes of the received datagrams in order, so the same reply parsing works as over a serial port."""

    def __init__(self, host: str, port: int) -> None:
        self._addr = (host, port)
        self._s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._s.connect(self._addr)  # only datagrams from the mount are received
        except OSError as e:
            self._s.close()
            raise MountError(f"cannot reach {host}:{port}: {e}") from e
        self._buf = b""

    def write(self, data: bytes) -> None:
        try:
            self._s.send(data)
        except OSError as e:
            raise MountError(f"cannot send to {self._addr[0]}:{self._addr[1]}: {e}") from e

    def read(self, n: int, timeout: float) -> bytes:
        if not self._buf:
            self._s.settimeout(timeout)
            try:
                self._buf = self._s.recv(2048)
            except (socket.timeout, TimeoutError):
                return b""
            except OSError:  # e.g. "port unreachable" from an earlier datagram (ICMP)
                time.sleep(min(timeout, 0.05))
                return b""
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def flush_input(self) -> None:
        self._buf = b""
        self._s.setblocking(False)
        try:
            while self._s.recv(2048):
                pass
        except (BlockingIOError, OSError):
            pass
        finally:
            self._s.setblocking(True)

    def close(self) -> None:
        self._s.close()
