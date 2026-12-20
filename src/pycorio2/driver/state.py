"""Per-field device state reported by the CORIO, kept apart from anything requested.

Only decoded, checksum-valid packets from the device update a field. A field
records where its value came from, when, and in which connection generation. A
snapshot marks a field STALE when its generation has ended or it is older than
its allowed age, so an old value is never shown as current.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from enum import Enum
from typing import Callable, Mapping

from .protocol import Address
from .registry import REGISTRY, FunctionDef, Registry


class Origin(str, Enum):
    REPLY = "reply"              # Reply to a read.
    WRITE_REPLY = "write_reply"  # Reply to a write. It reports the value the device holds.
    READBACK = "readback"        # Verification read after a write.
    UNSOLICITED = "unsolicited"  # Front panel, IR, macro or preset changes.


class FieldStatus(str, Enum):
    KNOWN = "known"              # Reported in the current generation and fresh enough.
    STALE = "stale"              # Last reported value, no longer current.
    UNSUPPORTED = "unsupported"  # The device refused the request (ACK clear).
    NO_REPLY = "no_reply"        # The device did not answer, while the link answered other requests.
    UNKNOWN = "unknown"          # Never reported.


class Capability(str, Enum):
    UNTESTED = "untested"
    SUPPORTED = "supported"
    REJECTED = "rejected"
    NO_REPLY = "no_reply"


@dataclass(frozen=True)
class FieldState:
    address: Address
    key: str | None
    raw: int | None
    value: int | None
    status: FieldStatus
    origin: Origin | None = None
    updated: float | None = None   # Monotonic time of the last report.
    wall: float | None = None      # Wall-clock time of the last report, for display and export.
    generation: int | None = None

    @property
    def current(self) -> bool:
        return self.status is FieldStatus.KNOWN


class StateCache:
    """Thread-safe store of reported field values."""

    def __init__(self, registry: Registry = REGISTRY, *, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time):
        self._registry = registry
        self._clock = clock
        self._wall = wall
        self._lock = threading.Lock()
        self._fields: dict[Address, FieldState] = {}
        self._generation = 0
        self._connected = False

    def _key(self, address: Address) -> tuple[str | None, FunctionDef | None]:
        definition = self._registry.for_address(address)
        return (definition.key if definition else None), definition

    def begin(self, generation: int) -> None:
        """A new connection generation. Earlier values become stale."""
        with self._lock:
            self._generation = generation
            self._connected = True

    def end(self) -> None:
        with self._lock:
            self._connected = False

    @property
    def generation(self) -> int:
        return self._generation

    def report(self, address: Address, raw: int, origin: Origin, generation: int) -> FieldState:
        key, definition = self._key(address)
        signed = definition.signed if definition else False
        value = raw - (1 << 24) if signed and raw & 0x800000 else raw
        state = FieldState(address, key, raw, value, FieldStatus.KNOWN, origin, self._clock(), self._wall(),
                           generation)
        with self._lock:
            if generation == self._generation:
                self._fields[address] = state
        return state

    def mark(self, address: Address, status: FieldStatus, generation: int) -> None:
        """Record a refusal or missing reply, keeping any earlier value as stale information."""
        key, _ = self._key(address)
        with self._lock:
            if generation != self._generation:
                return
            previous = self._fields.get(address)
            if previous is not None and previous.raw is not None:
                self._fields[address] = replace(previous, status=status, generation=generation)
            else:
                self._fields[address] = FieldState(address, key, None, None, status, generation=generation)

    def get(self, address: Address, *, max_age: float | None = None) -> FieldState:
        with self._lock:
            state = self._fields.get(address)
            generation, connected = self._generation, self._connected
        if state is None:
            key, _ = self._key(address)
            return FieldState(address, key, None, None, FieldStatus.UNKNOWN)
        return self._judge(state, generation, connected, max_age)

    def snapshot(self, max_age: Mapping[str, float] | Callable[[FieldState], float | None] | None = None
                 ) -> dict[Address, FieldState]:
        with self._lock:
            fields = dict(self._fields)
            generation, connected = self._generation, self._connected
        result = {}
        for address, state in fields.items():
            if callable(max_age):
                age = max_age(state)
            elif max_age is not None:
                age = max_age.get(state.key or "")
            else:
                age = None
            result[address] = self._judge(state, generation, connected, age)
        return result

    def _judge(self, state: FieldState, generation: int, connected: bool, max_age: float | None) -> FieldState:
        if state.status is not FieldStatus.KNOWN:
            return state
        if (not connected or state.generation != generation
                or (max_age is not None and state.updated is not None and self._clock() - state.updated > max_age)):
            return replace(state, status=FieldStatus.STALE)
        return state
