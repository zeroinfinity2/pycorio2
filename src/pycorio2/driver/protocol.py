"""CORIO2 ASCII-hex packets: encoding, decoding and an incremental stream parser.

Source: tvONE C2-6104A User Guide v2.22 (March 2019), "Serial / IP control
specification", printed pages 41-44. Version 2.20 of the guide has the same text.

A packet is the letter ``F``, ASCII-hex bytes, and a carriage return:

    write  F CMD CHA WIN OUTFH FUNC PAY2 PAY1 PAY0 CS CR    20 characters with CR
    read   F CMD CHA WIN OUTFH FUNC CS CR                   14 characters with CR

- CMD bit 7 is read (1) or write (0). Bit 6 is ACK, sent as 0 and returned as 1
  when the device accepted the message. Bit 2 must be set. The other bits are
  reserved and zero.
- CHA is the source channel for source settings, and 0 otherwise.
- WIN is the window letter in ASCII, such as 0x41 for window A.
- OUTFH holds the output in bits 7-4 (0 = output 1) and function bits 9-8 in bits 1-0.
- FUNC holds function bits 7-0.
- The payload is a 24-bit value, most significant byte first. Signed functions
  use two's complement, so FFFFF0 is -16.
- CS is the sum of every byte after the F, modulo 256.

Messages from the device are always 20-character writes. A reply has ACK set and
carries the value the device actually holds, which can differ from a requested
value after clamping. A negative acknowledgement (ACK clear) otherwise matches
the message it refuses. Front-panel changes arrive as unsolicited replies with the
same layout, so a received packet has no transaction identifier.
"""

from __future__ import annotations

import string
from dataclasses import dataclass
from typing import Iterator, Union

from .errors import ParseFault, ProtocolError, ValidationError


SOP = ord("F")
EOP = 0x0D
LF = 0x0A

READ_FLAG = 0x80
ACK_FLAG = 0x40
REQUIRED_BIT = 0x04
RESERVED_BITS = 0x3B

CMD_WRITE = REQUIRED_BIT            # 0x04: write request, or a refused message from the device
CMD_READ = READ_FLAG | REQUIRED_BIT  # 0x84: read request
CMD_REPLY = ACK_FLAG | REQUIRED_BIT  # 0x44: accepted reply or unsolicited update

# Characters before the carriage return.
READ_CHARS = 13
WRITE_CHARS = 19

MAX_FUNCTION = 0x3FF
MAX_OUTPUT = 0x0F
PAYLOAD_BITS = 24
PAYLOAD_MASK = (1 << PAYLOAD_BITS) - 1
SIGNED_MIN = -(1 << (PAYLOAD_BITS - 1))
SIGNED_MAX = (1 << (PAYLOAD_BITS - 1)) - 1

_HEX = frozenset(string.hexdigits.encode())


def checksum(data: bytes) -> int:
    """Additive byte sum modulo 256."""
    return sum(data) & 0xFF


def encode_value(value: int, *, signed: bool) -> int:
    """Turn a value into the unsigned 24-bit payload, refusing anything that does not fit."""
    if type(value) is not int:
        raise ValidationError("payload must be an int")
    if signed:
        if not SIGNED_MIN <= value <= SIGNED_MAX:
            raise ValidationError(f"{value} does not fit a signed 24-bit payload")
        return value & PAYLOAD_MASK
    if not 0 <= value <= PAYLOAD_MASK:
        raise ValidationError(f"{value} does not fit an unsigned 24-bit payload")
    return value


def decode_value(raw: int, *, signed: bool) -> int:
    """Interpret an unsigned 24-bit payload."""
    if not 0 <= raw <= PAYLOAD_MASK:
        raise ValueError("payload outside 24 bits")
    if signed and raw & (1 << (PAYLOAD_BITS - 1)):
        return raw - (1 << PAYLOAD_BITS)
    return raw


@dataclass(frozen=True, order=True)
class Address:
    """Channel, window, output and function: the fields a reply is matched on.

    output is the protocol's zero-based output number: 0 is output 1.
    """

    channel: int
    window: int
    output: int
    function: int

    def __post_init__(self):
        for name, value, limit in (("channel", self.channel, 0xFF), ("window", self.window, 0x7F),
                                   ("output", self.output, MAX_OUTPUT), ("function", self.function, MAX_FUNCTION)):
            if type(value) is not int or not 0 <= value <= limit:
                raise ValidationError(f"{name} {value!r} is outside 0..{limit:#x}")

    @property
    def window_letter(self) -> str:
        return chr(self.window) if 0x20 < self.window < 0x7F else f"0x{self.window:02X}"

    def header(self) -> bytes:
        """CHA, WIN, OUTFH and FUNC as four bytes."""
        return bytes((self.channel, self.window, (self.output << 4) | (self.function >> 8),
                      self.function & 0xFF))

    def __str__(self) -> str:
        text = f"fn 0x{self.function:03X} win {self.window_letter} out {self.output + 1}"
        return text + (f" cha 0x{self.channel:02X}" if self.channel else "")


@dataclass(frozen=True)
class Packet:
    """One decoded or to-be-encoded message. payload is None only for a read request."""

    command: int
    address: Address
    payload: int | None = None

    def __post_init__(self):
        if type(self.command) is not int or not 0 <= self.command <= 0xFF:
            raise ValidationError("command must be one byte")
        if self.payload is not None and not 0 <= self.payload <= PAYLOAD_MASK:
            raise ValidationError("payload must be 24 bits")
        if self.payload is None and not self.is_read:
            raise ValidationError("only a read request has no payload")

    @property
    def is_read(self) -> bool:
        return bool(self.command & READ_FLAG)

    @property
    def acknowledged(self) -> bool:
        return bool(self.command & ACK_FLAG)

    @property
    def is_reply(self) -> bool:
        """An accepted reply or unsolicited update from the device (0x44)."""
        return self.command == CMD_REPLY and self.payload is not None

    @property
    def is_refusal(self) -> bool:
        """A negative acknowledgement from the device: ACK clear."""
        return not self.acknowledged

    def value(self, *, signed: bool = False) -> int | None:
        return None if self.payload is None else decode_value(self.payload, signed=signed)

    def body(self) -> bytes:
        data = bytes((self.command,)) + self.address.header()
        if self.payload is not None:
            data += self.payload.to_bytes(3, "big")
        return data

    def encode(self) -> bytes:
        """The complete packet, including F and the carriage return."""
        data = self.body()
        return b"F" + (data + bytes((checksum(data),))).hex().upper().encode("ascii") + b"\r"

    def text(self) -> str:
        """The packet without its carriage return, for logs."""
        return self.encode()[:-1].decode("ascii")


def read_request(address: Address) -> Packet:
    return Packet(CMD_READ, address)


def write_request(address: Address, value: int, *, signed: bool = False) -> Packet:
    return Packet(CMD_WRITE, address, encode_value(value, signed=signed))


def decode(line: bytes | str) -> Packet:
    """Decode one packet without its carriage return. Raises ProtocolError."""
    if isinstance(line, str):
        try:
            line = line.encode("ascii")
        except UnicodeEncodeError:
            raise ProtocolError(ParseFault.BAD_HEX, "non-ASCII text") from None
    line = bytes(line)
    if line.endswith(b"\r"):
        line = line[:-1]
    if not line or line[0] != SOP:
        raise ProtocolError(ParseFault.BAD_START, "packet must start with F", line)
    if len(line) not in (READ_CHARS, WRITE_CHARS):
        raise ProtocolError(ParseFault.BAD_LENGTH, f"{len(line) + 1} characters with CR", line)
    digits = line[1:]
    if not _HEX.issuperset(digits):
        raise ProtocolError(ParseFault.BAD_HEX, "non-hex character", line)
    data = bytes.fromhex(digits.decode("ascii"))
    body, received = data[:-1], data[-1]
    if checksum(body) != received:
        raise ProtocolError(ParseFault.BAD_CHECKSUM,
                            f"sum {checksum(body):02X}, packet says {received:02X}", line)
    command = body[0]
    if not command & REQUIRED_BIT or command & RESERVED_BITS:
        raise ProtocolError(ParseFault.BAD_COMMAND, f"command 0x{command:02X}", line)
    short = len(line) == READ_CHARS
    if short != bool(command & READ_FLAG):
        raise ProtocolError(ParseFault.BAD_COMMAND,
                            f"command 0x{command:02X} with a {len(line) + 1}-character packet", line)
    window, outfh = body[2], body[3]
    if window & 0x80 or outfh & 0x0C:
        raise ProtocolError(ParseFault.RESERVED_BITS, "reserved window or output bits set", line)
    address = Address(body[1], window, outfh >> 4, ((outfh & 0x03) << 8) | body[4])
    payload = None if short else int.from_bytes(body[5:8], "big")
    return Packet(command, address, payload)


@dataclass(frozen=True)
class ParseIssue:
    """A discarded line or run of bytes. Kept for diagnostics, never applied."""

    error: ProtocolError

    @property
    def fault(self) -> ParseFault:
        return self.error.fault


ParseResult = Union[Packet, ParseIssue]


class StreamParser:
    """Split a byte stream at carriage returns and decode each line.

    Lines may arrive split across reads or several in one read. Bytes are buffered
    only up to max_pending; past that the partial line is discarded up to the next
    carriage return. A line with junk before a well-formed packet yields the junk as
    an issue and the packet. Line feeds are treated as junk.
    """

    def __init__(self, max_pending: int = 256):
        if max_pending < WRITE_CHARS + 1:
            raise ValueError("max_pending too small for one packet")
        self._max = max_pending
        self._buffer = bytearray()
        self._discarding = False

    def reset(self) -> None:
        self._buffer.clear()
        self._discarding = False

    @property
    def pending(self) -> int:
        return len(self._buffer)

    def feed(self, data: bytes) -> list[ParseResult]:
        results: list[ParseResult] = []
        self._buffer += data
        while True:
            end = self._buffer.find(EOP)
            if end < 0:
                break
            line = bytes(self._buffer[:end])
            del self._buffer[:end + 1]
            if self._discarding:
                self._discarding = False
                continue
            results.extend(self._line(line))
        if len(self._buffer) > self._max:
            dropped = bytes(self._buffer)
            self._buffer.clear()
            self._discarding = True
            results.append(ParseIssue(ProtocolError(ParseFault.OVERFLOW,
                                                    f"{len(dropped)} bytes without a carriage return",
                                                    dropped[:64])))
        return results

    def _line(self, line: bytes) -> Iterator[ParseResult]:
        if not line:
            return
        try:
            yield decode(line)
            return
        except ProtocolError as error:
            first = error
        # The carriage return anchors the end of a packet, so try a packet that ends the line.
        for size in (WRITE_CHARS, READ_CHARS):
            if len(line) > size and line[-size] == SOP:
                try:
                    packet = decode(line[-size:])
                except ProtocolError:
                    continue
                yield ParseIssue(ProtocolError(ParseFault.JUNK, f"{len(line) - size} bytes before a packet",
                                               line[:-size]))
                yield packet
                return
        yield ParseIssue(first)
