"""Public Python API for legacy CORIO2 processors."""
from .client import Corio2, Observation
from .errors import (ConnectionLost, CorioError, ProtocolError, Rejected,
                     RequestTimeout, UnsupportedOperation, UnstableSnapshot, WriteUncertain)
from .fields import FIELDS, GEOMETRY_WRITE_RANGES, SourceAspect
from .profiles import ProfileStore, apply_profile, compare_profiles, validate_profile
from .protocol import Address, Flag, Packet, decode, decode_signed, encode_signed
from .reconnect import ConnectionSnapshot, ConnectionState, ConnectionStatus, ReconnectingCorio2

__version__ = "0.4.0a4"

__all__ = [
    "Address", "Corio2", "CorioError", "ConnectionLost", "FIELDS", "GEOMETRY_WRITE_RANGES", "Flag",
    "ConnectionSnapshot", "ConnectionState", "ConnectionStatus", "ReconnectingCorio2",
    "Observation", "Packet", "ProfileStore", "apply_profile", "compare_profiles", "validate_profile", "ProtocolError", "Rejected", "RequestTimeout",
    "SourceAspect", "UnsupportedOperation", "UnstableSnapshot", "WriteUncertain",
    "decode", "decode_signed", "encode_signed",
]
