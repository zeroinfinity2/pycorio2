"""Errors surfaced by the protocol and client."""

class CorioError(Exception):
    """Base error."""

class ProtocolError(CorioError):
    """Invalid or unsupported wire frame."""

class ConnectionLost(CorioError):
    """Session is no longer usable; open a fresh session."""

class RequestTimeout(ConnectionLost):
    """No matching response; session retired to avoid late replies."""

class Rejected(CorioError):
    """Device echoed the request with the ACK bit clear."""

class WriteUncertain(CorioError):
    """A write was attempted; actual state must be checked before retrying."""

class UnsupportedOperation(CorioError):
    """Operation is outside the enabled hardware capability."""

class UnstableSnapshot(CorioError):
    """Repeated readings did not establish a stable configuration."""
