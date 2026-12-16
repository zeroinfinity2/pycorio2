"""Transport interface and Ethernet / optional serial adapters."""
import socket
from typing import Protocol


class Transport(Protocol):
    """recv returns b'' on EOF, raises TimeoutError on idle."""
    def send(self, data: bytes) -> None: ...
    def recv(self, size: int) -> bytes: ...
    def close(self) -> None: ...


class TCPTransport:
    def __init__(self, host: str, port: int = 10001, timeout: float = 3.0):
        self._socket = socket.create_connection((host, port), timeout)
        try:
            self._socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._socket.settimeout(timeout)
        except BaseException:
            self._socket.close()
            raise

    def send(self, data: bytes) -> None:
        self._socket.sendall(data)

    def recv(self, size: int) -> bytes:
        return self._socket.recv(size)

    def close(self) -> None:
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._socket.close()


class SerialTransport:
    """RS-232 adapter (57600 8N1 default). Requires pycorio2[serial]."""

    def __init__(self, port: str, baudrate: int = 57600, timeout: float = 3.0):
        try:
            import serial
        except ImportError as exc:
            raise ImportError("Install pycorio2[serial] to use RS-232") from exc
        self._serial = serial.Serial(port, baudrate=baudrate, bytesize=8,
                                     parity="N", stopbits=1, timeout=0.2,
                                     write_timeout=timeout)

    def send(self, data: bytes) -> None:
        if self._serial.write(data) != len(data):
            raise OSError("short serial write")

    def recv(self, size: int) -> bytes:
        # Read one byte first: do not wait for a complete 4096-byte block.
        head = self._serial.read(1)
        if not head:
            raise TimeoutError
        return head + self._serial.read(min(size - 1, self._serial.in_waiting))

    def close(self) -> None:
        self._serial.close()
