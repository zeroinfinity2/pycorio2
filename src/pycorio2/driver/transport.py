"""Byte transports. A session owns exactly one, and only one is ever open at a time.

The interface is small so that an RS-232 transport can be added later without
changing the session. Ethernet is the supported transport today.
"""

from __future__ import annotations

import socket
from typing import Protocol, runtime_checkable

from .errors import ConnectionLost, NotConnected, TransportError


DEFAULT_PORT = 10001


@runtime_checkable
class Transport(Protocol):
    description: str

    def open(self) -> None:
        """Connect. Raises TransportError."""

    def close(self) -> None:
        """Disconnect. Safe to call more than once."""

    def send(self, data: bytes) -> None:
        """Send every byte. Raises NotConnected if nothing could have been sent,
        ConnectionLost if the connection failed, possibly part way through."""

    def recv(self, timeout: float) -> bytes:
        """Return received bytes, or b"" when nothing arrived within timeout.
        Raises ConnectionLost when the peer closes or the connection fails."""


class TcpTransport:
    """A persistent TCP connection using only the standard library."""

    def __init__(self, host: str, port: int = DEFAULT_PORT, *, connect_timeout: float = 5.0):
        if not host or not isinstance(host, str):
            raise ValueError("host is required")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("port must be 1-65535")
        if connect_timeout <= 0:
            raise ValueError("connect_timeout must be positive")
        self.host = host
        self.port = port
        self.connect_timeout = connect_timeout
        self._socket: socket.socket | None = None

    @property
    def description(self) -> str:
        return f"tcp://{self.host}:{self.port}"

    @property
    def is_open(self) -> bool:
        return self._socket is not None

    def open(self) -> None:
        if self._socket is not None:
            return
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.connect_timeout)
        except OSError as error:
            raise TransportError(f"cannot connect to {self.description}: {error}") from error
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass
        self._socket = sock

    def close(self) -> None:
        sock, self._socket = self._socket, None
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def send(self, data: bytes) -> None:
        sock = self._socket
        if sock is None:
            raise NotConnected("not connected")
        try:
            sock.settimeout(self.connect_timeout)
            sock.sendall(data)
        except OSError as error:
            self.close()
            raise ConnectionLost(f"send failed: {error}") from error

    def recv(self, timeout: float) -> bytes:
        sock = self._socket
        if sock is None:
            raise NotConnected("not connected")
        try:
            sock.settimeout(max(timeout, 0.001))
            data = sock.recv(4096)
        except socket.timeout:
            return b""
        except OSError as error:
            self.close()
            raise ConnectionLost(f"receive failed: {error}") from error
        if not data:
            self.close()
            raise ConnectionLost("connection closed by the device")
        return data
