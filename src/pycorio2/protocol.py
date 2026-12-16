"""CORIO2 ASCII-hex framing, independent of I/O."""
from dataclasses import dataclass
from enum import IntEnum
import re

from .errors import ProtocolError


class Flag(IntEnum):
    READ = 0x84
    WRITE = 0x04
    VALUE = 0x44


def _validate_int(name: str, value: int, low: int, high: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in {low}..{high}")


@dataclass(frozen=True)
class Address:
    """Output is one-based; channel and window are raw device address bytes."""

    function: int
    channel: int = 0
    window: int = 0x41
    output: int = 1

    def __post_init__(self) -> None:
        _validate_int("function", self.function, 0, 0x3FF)
        _validate_int("channel", self.channel, 0, 255)
        _validate_int("window", self.window, 0, 127)
        _validate_int("output", self.output, 1, 16)

    def to_bytes(self) -> bytes:
        return bytes((self.channel, self.window,
                      ((self.output - 1) << 4) | (self.function >> 8),
                      self.function & 255))


def encode_signed(value: int) -> int:
    _validate_int("signed payload", value, -(1 << 23), (1 << 23) - 1)
    return value & 0xFFFFFF


def decode_signed(raw: int) -> int:
    _validate_int("raw payload", raw, 0, 0xFFFFFF)
    return raw - (1 << 24) if raw & (1 << 23) else raw


@dataclass(frozen=True)
class Packet:
    flag: Flag
    address: Address
    value: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.flag, Flag):
            raise ValueError("unknown flag")
        if self.flag == Flag.READ:
            if self.value is not None:
                raise ValueError("read requests have no payload")
        else:
            _validate_int("raw payload", self.value, 0, 0xFFFFFF)  # type: ignore[arg-type]

    def encode(self) -> bytes:
        body = bytes((self.flag,)) + self.address.to_bytes()
        if self.value is not None:
            body += self.value.to_bytes(3, "big")
        return b"F" + (body + bytes((sum(body) & 255,))).hex().upper().encode("ascii") + b"\r"


_FRAME = re.compile(rb"F(?:[0-9A-Fa-f]{12}|[0-9A-Fa-f]{18})\r")


def decode(frame: bytes) -> Packet:
    if not _FRAME.fullmatch(frame):
        raise ProtocolError("invalid frame length, delimiters or hexadecimal characters")
    data = bytes.fromhex(frame[1:-1].decode("ascii"))
    if sum(data[:-1]) & 255 != data[-1]:
        raise ProtocolError("checksum mismatch")
    try:
        flag = Flag(data[0])
        packed = data[3]
        if packed & 0x0C:
            raise ValueError("reserved address bits")
        address = Address(((packed & 3) << 8) | data[4], data[1],
                          data[2], (packed >> 4) + 1)
        payload = int.from_bytes(data[5:8], "big") if len(data) == 9 else None
        return Packet(flag, address, payload)
    except ValueError as exc:
        raise ProtocolError(str(exc)) from exc


class FrameDecoder:
    """Bounded CR-delimited parser. Bad/oversize frames never enter state."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._discard = False
        self.invalid_frames = 0

    def feed(self, chunk: bytes) -> list[Packet]:
        packets = []
        for byte in chunk:
            if self._discard:
                if byte == 13:
                    self._discard = False
                continue
            if byte == 10 and not self._buffer:
                continue
            self._buffer.append(byte)
            if len(self._buffer) > 20:
                self._buffer.clear()
                self._discard = byte != 13
                self.invalid_frames += 1
            elif byte == 13:
                try:
                    packets.append(decode(bytes(self._buffer)))
                except ProtocolError:
                    self.invalid_frames += 1
                self._buffer.clear()
        return packets
