"""One connection, one outstanding request at a time, and verified outcomes.

The CORIO2 protocol has no transaction identifier. A reply is recognised by its
channel, window, output and function matching the request, which is also what an
unsolicited front-panel update for the same setting looks like. The session
therefore:

- sends one request and waits for the first packet with the same address;
- treats every other packet as an unsolicited update and records it as reported state;
- reads a written setting back before deciding the outcome, and reports
  observed contention as uncertain;
- after a timeout, waits for the line to go quiet before the next request and
  leaves that address unavailable until a fresh connection;
- never repeats a request on its own, and never resends a write.

A session is not thread-safe. The threaded client gives it a single owner.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from dataclasses import dataclass, fields
from enum import Enum
from typing import Callable

from . import protocol
from .errors import (ConnectionLost, CorioError, NotConnected, NotPermitted, TransportError,
                                 ValidationError)
from .protocol import Address, Packet, ParseIssue, StreamParser
from .registry import AUDIBLE_FUNCTIONS, REGISTRY, Access, FunctionDef, Registry, Safety
from .state import Capability, FieldStatus, Origin, StateCache
from .transport import Transport


log = logging.getLogger(__name__)

# The manual expects a reply within about 30 ms and calls 1 s without one a fault.
DEFAULT_TIMEOUT = 1.0
# After a timeout, wait this long without input before querying another address.
DEFAULT_QUIET = 1.0
# A setting reported unsolicited this recently is being changed by someone else.
CONTENTION_WINDOW = 2.0
RECV_SLICE = 0.1


class ReadStatus(str, Enum):
    VALUE = "value"
    REJECTED = "rejected"
    NO_REPLY = "no_reply"
    NOT_SENT = "not_sent"


class Outcome(str, Enum):
    """The result of a write or a sequence of writes.

    Only CONFIRMED means the device acknowledged the write and a readback showed the
    requested value. CLAMPED means the device holds a different value it chose itself.
    UNKNOWN means the write may or may not have taken effect.
    """

    CONFIRMED = "confirmed"
    ACKNOWLEDGED = "acknowledged"  # A trigger was accepted. Its effects are not verified by it.
    CLAMPED = "clamped"
    REJECTED = "rejected"
    UNKNOWN = "unknown"
    NOT_SENT = "not_sent"
    PARTIAL = "partial"


@dataclass(frozen=True)
class ReadResult:
    key: str | None
    address: Address
    status: ReadStatus
    raw: int | None = None
    value: int | None = None
    generation: int | None = None
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status is ReadStatus.VALUE


@dataclass(frozen=True)
class WriteResult:
    key: str
    address: Address
    requested: int
    outcome: Outcome
    reply: int | None = None      # Value in the device's reply to the write.
    readback: int | None = None   # Value read back afterwards.
    previous: int | None = None   # Value reported before the write, if known.
    contended: bool = False       # The setting was being changed by someone else.
    generation: int | None = None
    detail: str = ""

    @property
    def final(self) -> int | None:
        """The last value the device reported for the setting, if any."""
        return self.readback if self.readback is not None else self.reply


@dataclass(frozen=True)
class DeviceUpdate:
    """A packet that changed reported state outside a request/reply pair."""

    address: Address
    key: str | None
    raw: int
    value: int
    origin: Origin
    generation: int


@dataclass(frozen=True)
class StrayRefusal:
    """A refusal that matched no outstanding request."""

    packet: Packet


Listener = Callable[[object], None]


@dataclass(frozen=True)
class WritePolicy:
    """Which writes may be sent. Everything is refused by default.

    PERSISTENT and PROTECTED functions are refused whatever the policy says: this
    driver does not store presets or settings and never edits timing data.
    """

    enabled: bool = False
    allow_selectors: bool = False
    allow_actions: bool = False
    allow_high_impact: bool = False

    def refusal(self, definition: FunctionDef) -> str | None:
        if definition.access is Access.READ:
            return f"{definition.key} is read only"
        if definition.safety is Safety.PROTECTED:
            return f"{definition.key} is protected and is never written by this driver"
        if definition.safety is Safety.PERSISTENT:
            return f"{definition.key} writes non-volatile memory and is blocked"
        if not self.enabled:
            return "writes are not enabled"
        if definition.safety is Safety.SELECTOR and not self.allow_selectors:
            return f"{definition.key} is a selector; selector writes are not enabled"
        if definition.safety is Safety.ACTION and not self.allow_actions:
            return f"{definition.key} triggers device behaviour; actions are not enabled"
        if definition.high_impact and not self.allow_high_impact:
            return f"{definition.key} can change the picture or power state; high-impact writes are not enabled"
        return None


@dataclass(frozen=True)
class Identity:
    """The unit a program expects to write to. A field left None is not checked."""

    product_type: int | None = None
    board_type: int | None = None
    firmware_version: int | None = None

    def __post_init__(self):
        if all(getattr(self, item.name) is None for item in fields(self)):
            raise ValueError("an identity needs at least one value")


# The unit behind the registry's recorded evidence.
C2_6104A_IDENTITY = Identity(product_type=118, board_type=94, firmware_version=570)


class Session:
    def __init__(self, transport: Transport, *, timeout: float = DEFAULT_TIMEOUT, quiet: float = DEFAULT_QUIET,
                 clock: Callable[[], float] = time.monotonic, registry: Registry = REGISTRY,
                 policy: WritePolicy = WritePolicy(), cache: StateCache | None = None,
                 listener: Listener | None = None, generation: int = 1, allow_audible_reads: bool = False,
                 expected_identity: Identity | None = None):
        if timeout <= 0 or quiet < 0:
            raise ValueError("timeout must be positive and quiet not negative")
        self.transport = transport
        self.timeout = timeout
        self.quiet = quiet
        self.clock = clock
        self.registry = registry
        self.policy = policy
        self.cache = cache if cache is not None else StateCache(registry, clock=clock)
        self.listener = listener
        self.generation = generation
        self.allow_audible_reads = allow_audible_reads
        self.expected_identity = expected_identity
        self._identified = False
        self.parser = StreamParser()
        self.capabilities: dict[Address, Capability] = {}
        self.issues = 0
        self.consecutive_no_reply = 0
        self.last_received: float | None = None
        self._open = False
        self._resync = False
        self._timed_out: set[Address] = set()
        self._recent: dict[Address, float] = {}
        # Unsolicited updates per address, so callers can detect concurrent changes.
        self.unsolicited: Counter[Address] = Counter()

    # Connection --------------------------------------------------------------

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        self.transport.open()
        self.parser.reset()
        self._open = True
        self._identified = False
        self._resync = False
        self._timed_out.clear()
        self._recent.clear()
        self.unsolicited.clear()
        self.consecutive_no_reply = 0
        self.cache.begin(self.generation)

    def close(self) -> None:
        self._open = False
        self.cache.end()
        try:
            self.transport.close()
        except Exception:  # Closing must not raise into shutdown paths.
            log.debug("transport close failed", exc_info=True)

    def _lost(self, error: Exception) -> None:
        self._open = False
        self.cache.end()
        try:
            self.transport.close()
        except Exception:
            log.debug("transport close failed", exc_info=True)

    # Receiving ---------------------------------------------------------------

    def _emit(self, event: object) -> None:
        if self.listener is not None:
            try:
                self.listener(event)
            except Exception:
                log.exception("CORIO event listener failed")

    def _receive(self, timeout: float) -> list[Packet]:
        """Read once and return valid packets. Malformed input is reported and dropped."""
        if not self._open:
            raise NotConnected("session is not open")
        try:
            data = self.transport.recv(timeout)
        except ConnectionLost as error:
            self._lost(error)
            raise
        if not data:
            return []
        self.last_received = self.clock()
        packets = []
        for item in self.parser.feed(data):
            if isinstance(item, ParseIssue):
                self.issues += 1
                log.warning("CORIO discarded input: %s", item.error)
                self._emit(item)
            else:
                packets.append(item)
        return packets

    def _apply_unsolicited(self, packet: Packet) -> None:
        if packet.address in self._timed_out:
            return
        if packet.is_reply:
            state = self.cache.report(packet.address, packet.payload, Origin.UNSOLICITED, self.generation)
            self._recent[packet.address] = self.clock()
            self.unsolicited[packet.address] += 1
            self.capabilities[packet.address] = Capability.SUPPORTED
            self._emit(DeviceUpdate(packet.address, state.key, state.raw, state.value, Origin.UNSOLICITED,
                                    self.generation))
        elif packet.is_refusal and not packet.is_read:
            self._emit(StrayRefusal(packet))
        else:
            # A request-shaped packet from the device is unexpected; it never updates state.
            self.issues += 1
            self._emit(StrayRefusal(packet))

    def pump(self, duration: float) -> int:
        """Process unsolicited traffic for duration seconds. Returns packets handled."""
        deadline = self.clock() + duration
        handled = 0
        while True:
            remaining = deadline - self.clock()
            if remaining <= 0:
                return handled
            for packet in self._receive(min(remaining, RECV_SLICE)):
                self._apply_unsolicited(packet)
                handled += 1

    def _settle(self) -> None:
        """Give the device quiet time after a timeout before sending again."""
        if not self._resync:
            return
        quiet_until = self.clock() + self.quiet
        limit = self.clock() + max(self.quiet * 4, self.timeout * 2)
        while self.clock() < quiet_until and self.clock() < limit:
            packets = self._receive(min(quiet_until - self.clock(), RECV_SLICE))
            for packet in packets:
                self._apply_unsolicited(packet)
            if packets:
                quiet_until = self.clock() + self.quiet
        self._resync = False

    def _exchange(self, request: Packet, origin: Origin) -> Packet | None:
        """Record the matched reply before processing later packets in the same batch."""
        self._settle()
        try:
            self.transport.send(request.encode())
        except ConnectionLost as error:
            self._lost(error)
            raise
        deadline = self.clock() + self.timeout
        while True:
            remaining = deadline - self.clock()
            if remaining <= 0:
                self._resync = True
                self._timed_out.add(request.address)
                self.consecutive_no_reply += 1
                return None
            for index, packet in enumerate(packets := self._receive(min(remaining, RECV_SLICE))):
                if packet.address == request.address and not packet.is_read:
                    if packet.is_reply:
                        self.cache.report(packet.address, packet.payload, origin, self.generation)
                        if origin is Origin.REPLY:
                            self.capabilities[packet.address] = Capability.SUPPORTED
                    elif origin is Origin.REPLY:
                        self.cache.mark(packet.address, FieldStatus.UNSUPPORTED, self.generation)
                        self.capabilities[packet.address] = Capability.REJECTED
                    for later in packets[index + 1:]:
                        self._apply_unsolicited(later)
                    self.consecutive_no_reply = 0
                    return packet
                self._apply_unsolicited(packet)

    # Requests ----------------------------------------------------------------

    def _resolve(self, key: str | FunctionDef, window, output, source) -> tuple[FunctionDef, Address]:
        definition = self.registry.get(key)
        return definition, definition.address(window=window, output=output, source=source)

    def _refuse_audible(self, address: Address) -> None:
        if address.function in AUDIBLE_FUNCTIONS and not self.allow_audible_reads:
            raise ValidationError(f"function 0x{address.function:03X} is not read: reading it makes the "
                                  "C2-6104A beep (allow_audible_reads permits it)")

    def read(self, key: str | FunctionDef, *, window: str | int = "A", output: int = 1,
             source: int | str | None = None) -> ReadResult:
        definition, address = self._resolve(key, window, output, source)
        if not definition.readable:
            raise ValidationError(f"{definition.key} cannot be read")
        return self.read_address(address)

    def read_address(self, address: Address) -> ReadResult:
        """Read an address, refusing the ones that make the C2-6104A beep unless the session allows them."""
        self._refuse_audible(address)
        definition = self.registry.for_address(address)
        key = definition.key if definition is not None else None
        if not self._open:
            return ReadResult(key, address, ReadStatus.NOT_SENT, generation=self.generation, detail="not connected")
        if address in self._timed_out:
            return ReadResult(key, address, ReadStatus.NO_REPLY, generation=self.generation,
                              detail="an earlier request timed out; a fresh connection is required")
        reply = self._exchange(protocol.read_request(address), Origin.REPLY)
        if reply is None:
            self.cache.mark(address, FieldStatus.NO_REPLY, self.generation)
            self.capabilities.setdefault(address, Capability.NO_REPLY)
            if self.capabilities[address] is not Capability.SUPPORTED:
                self.capabilities[address] = Capability.NO_REPLY
            return ReadResult(key, address, ReadStatus.NO_REPLY, generation=self.generation,
                              detail=f"no reply within {self.timeout:g} s")
        if reply.is_refusal:
            return ReadResult(key, address, ReadStatus.REJECTED, generation=self.generation,
                              detail="the device refused the request")
        return ReadResult(key, address, ReadStatus.VALUE, reply.payload,
                          reply.value(signed=definition is not None and definition.signed), self.generation)

    def identity_refusal(self) -> str | None:
        """Why this unit may not be written, or None. Read once per connection, before its first write."""
        if self.expected_identity is None or self._identified:
            return None
        for item in fields(Identity):
            expected = getattr(self.expected_identity, item.name)
            if expected is None:
                continue
            try:
                result = self.read(item.name)
            except (ConnectionLost, NotConnected) as error:
                return f"{item.name} was not read ({error}), expected {expected}"
            if not result.ok:
                return f"{item.name} was not read ({result.status.value}), expected {expected}"
            if result.value != expected:
                return f"{item.name} is {result.value}, expected {expected}"
        self._identified = True
        return None

    def _known(self, address: Address) -> int | None:
        state = self.cache.get(address)
        return state.value if state.status is FieldStatus.KNOWN else None

    def write(self, key: str | FunctionDef, value: int, *, window: str | int = "A", output: int = 1,
              source: int | str | None = None) -> WriteResult:
        """Write one setting and verify it. Raises NotPermitted or ValidationError before sending."""
        definition, address = self._resolve(key, window, output, source)
        reason = self.policy.refusal(definition)
        if reason is not None:
            raise NotPermitted(reason)
        definition.check(value)
        if definition.readable:
            self._refuse_audible(address)  # The write would be read back.
        request = protocol.write_request(address, value, signed=definition.signed)
        previous = self._known(address)

        def result(outcome, detail="", **values):
            return WriteResult(definition.key, address, value, outcome, previous=previous,
                               generation=self.generation, detail=detail, **values)

        if not self._open:
            return result(Outcome.NOT_SENT, "not connected")
        if address in self._timed_out:
            return result(Outcome.NOT_SENT, "an earlier request timed out; a fresh connection is required")
        refusal = self.identity_refusal()
        if refusal is not None:
            return result(Outcome.NOT_SENT, refusal)
        previous = self._known(address)  # The identity reads may have brought in a change.
        recent = self._recent.get(address)
        observed = self.unsolicited[address]
        contended = recent is not None and self.clock() - recent < CONTENTION_WINDOW
        try:
            reply = self._exchange(request, Origin.WRITE_REPLY)
        except NotConnected:
            return result(Outcome.NOT_SENT, "not connected")
        except ConnectionLost as error:
            return result(Outcome.UNKNOWN, f"connection lost during the write: {error}", contended=contended)
        if reply is None:
            self.cache.mark(address, FieldStatus.NO_REPLY, self.generation)
            return result(Outcome.UNKNOWN, "no reply to the write", contended=contended)
        if reply.is_refusal:
            return result(Outcome.REJECTED, "the device refused the write", contended=contended)
        if not definition.readable:
            # A trigger has nothing to read back; its reply is all there is.
            if contended or self.unsolicited[address] != observed:
                return result(Outcome.UNKNOWN, "competing reports during the write",
                              reply=reply.payload, contended=True)
            return result(Outcome.ACKNOWLEDGED, "trigger accepted; read the affected settings to verify",
                          reply=reply.payload)
        replied = reply.value(signed=definition.signed)
        readback = self._verify(address, signed=definition.signed)
        contended = contended or self.unsolicited[address] != observed
        if readback is None:
            return result(Outcome.UNKNOWN, "the readback failed", reply=replied, contended=contended)
        if contended or replied != readback:
            return result(Outcome.UNKNOWN, "competing reports during the write or readback", reply=replied,
                          readback=self.cache.get(address).value, contended=True)
        if readback == value:
            return result(Outcome.CONFIRMED, reply=replied, readback=readback)
        return result(Outcome.CLAMPED, f"the device holds {readback}", reply=replied, readback=readback)

    def _verify(self, address: Address, *, signed: bool) -> int | None:
        try:
            reply = self._exchange(protocol.read_request(address), Origin.READBACK)
        except (ConnectionLost, NotConnected):
            return None
        if reply is None:
            self.cache.mark(address, FieldStatus.NO_REPLY, self.generation)
            return None
        if reply.is_refusal:
            return None
        return reply.value(signed=signed)


def open_tcp(host: str, port: int = 10001, *, connect_timeout: float = 5.0, **options) -> Session:
    """Convenience for scripts: an open session on a TCP transport."""
    from .transport import TcpTransport

    session = Session(TcpTransport(host, port, connect_timeout=connect_timeout), **options)
    session.open()
    return session


__all__ = ["C2_6104A_IDENTITY", "CorioError", "DeviceUpdate", "Identity", "Outcome", "ReadResult", "ReadStatus",
           "Session", "StrayRefusal", "TransportError", "WritePolicy", "WriteResult", "open_tcp"]
