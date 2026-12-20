"""Typed errors raised by the CORIO2 driver."""

from __future__ import annotations

from enum import Enum

from ..errors import CorioError


class ParseFault(str, Enum):
    """Why a received line was not accepted as a packet."""

    BAD_START = "bad_start"
    BAD_LENGTH = "bad_length"
    BAD_HEX = "bad_hex"
    BAD_CHECKSUM = "bad_checksum"
    BAD_COMMAND = "bad_command"
    RESERVED_BITS = "reserved_bits"
    OVERFLOW = "overflow"
    JUNK = "junk"


class ProtocolError(CorioError):
    """A line that is not a valid CORIO2 packet. It never updates device state."""

    def __init__(self, fault: ParseFault, detail: str = "", raw: bytes = b""):
        self.fault = ParseFault(fault)
        self.raw = bytes(raw)
        super().__init__(f"{self.fault.value}: {detail}" if detail else self.fault.value)


class TransportError(CorioError):
    """The transport failed or is not open."""


class NotConnected(TransportError):
    """Nothing was sent, because there is no open connection."""


class ConnectionLost(TransportError):
    """The connection closed or failed. A request in flight has an unknown outcome."""


class ValidationError(CorioError, ValueError):
    """A request was refused before sending: bad function, address or value."""


class NotPermitted(CorioError):
    """A write was refused before sending by the write policy or the function's safety class."""


class UnknownFunction(ValidationError, KeyError):
    """No registry entry has that key."""

    def __str__(self):  # KeyError would quote the message
        return str(self.args[0]) if self.args else "unknown function"
