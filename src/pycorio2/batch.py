"""Experimental ACK-driven geometry update with a separate observation journal.

All operations occur under the caller's exclusive client operation lock. Only
geometry selectors approved by the existing plan may be mutated. The value
stream cannot distinguish unsolicited updates from replies; unexpected
observations are handled conservatively. Events are not guaranteed for every
setting, so final live state reconciliation is mandatory.
"""
from typing import Any

from .client import Corio2
from .errors import UnstableSnapshot
from .fields import CONTEXT_FIELDS, FIELDS, GEOMETRY_FIELDS, IDENTITY_FIELDS
from .protocol import Address, encode_signed

# Check critical addressing, timing IDs and scaling mode immediately before
# each write. Other context fields are checked at preflight and final snapshot
# and monitored via the value stream; they may lack unsolicited notifications.
_CRITICAL_CONTEXT = ("window_source", "input_resolution_id", "output_resolution_id", "aspect_mode")


def _raw(field: str, value: int) -> int:
    return encode_signed(value) if FIELDS[field].signed else value


class BatchMonitor:
    def __init__(self, client: Corio2, profile: dict[str, Any],
                 marker: tuple[int, int]):
        self.client = client
        self.cursor, self.invalid_before = marker
        self.expected: dict[Address, int] = {}
        self.labels: dict[Address, str] = {}
        source = profile["context"]["window_source"]
        for section, names in (("identity", IDENTITY_FIELDS),
                               ("context", CONTEXT_FIELDS), ("geometry", GEOMETRY_FIELDS)):
            for field in names:
                address = FIELDS[field].address(source)
                self.expected[address] = _raw(field, profile[section][field])
                self.labels[address] = field

    def check(self) -> None:
        values, cursor = self.client._observations_since(self.cursor, self.invalid_before)
        for item in values:
            if item.address not in self.expected:
                raise UnstableSnapshot(f"Untracked value frame during batch: {item.address}")
            if item.raw_value != self.expected[item.address]:
                raise UnstableSnapshot(f"Unexpected value frame for {self.labels[item.address]}: "
                                       f"expected {self.expected[item.address]}, got {item.raw_value}")
        self.cursor = cursor

    def set_expected(self, field: str, value: int, source: int) -> None:
        address = FIELDS[field].address(source)
        self.expected[address] = _raw(field, value)


def precheck_write(client: Corio2, monitor: BatchMonitor, field: str,
                   current: int, context: dict[str, int]) -> None:
    """Fresh target and critical context reads immediately before an approved write."""
    monitor.check()
    address = FIELDS[field].address(context["window_source"])
    if client.read_raw(address) != _raw(field, current):
        raise UnstableSnapshot(f"Target {field} changed before write")
    for name in _CRITICAL_CONTEXT:
        if client.read(name) != context[name]:
            raise UnstableSnapshot(f"Critical context {name} changed before write")
    monitor.check()


def write_and_verify(client: Corio2, monitor: BatchMonitor, field: str,
                     value: int, context: dict[str, int]) -> None:
    """ACK and independent target readback; no per-field full snapshot."""
    monitor.set_expected(field, value, context["window_source"])
    client._write_verified(FIELDS[field].address(context["window_source"]),
                           _raw(field, value), context, check_context=False)
    monitor.check()
