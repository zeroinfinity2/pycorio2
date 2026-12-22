"""CORIO2 session, polling, register, and profile APIs used by RackIO."""

from .client import C2_6104A_WATCH, Connection, CorioClient, Snapshot, WatchItem
from .errors import (ConnectionLost, CorioError, NotConnected, NotPermitted, ProtocolError,
                                 TransportError, ValidationError)
from .protocol import Address, Packet, StreamParser, decode
from .registry import REGISTRY, FunctionDef, Safety, Scope, Validation
from .session import (C2_6104A_IDENTITY, DeviceUpdate, Identity, Outcome, ReadResult, ReadStatus, Session,
                      WritePolicy, WriteResult, open_tcp)
from .state import Capability, FieldState, FieldStatus
from .transport import TcpTransport, Transport

__all__ = [
    "Address", "C2_6104A_IDENTITY", "C2_6104A_WATCH", "Capability", "Connection", "ConnectionLost", "CorioClient",
    "CorioError", "DeviceUpdate", "FieldState", "FieldStatus", "FunctionDef", "Identity", "NotConnected", "NotPermitted", "Outcome", "Packet",
    "ProtocolError", "REGISTRY", "ReadResult", "ReadStatus", "Safety", "Scope", "Session", "Snapshot",
    "StreamParser", "TcpTransport", "Transport", "TransportError", "Validation", "ValidationError",
    "WatchItem", "WritePolicy", "WriteResult", "decode", "open_tcp",
]
