"""Blocking, thread-safe single-session client for synchronous or worker-thread use."""
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import math
import threading
import time
from typing import Any, Mapping

from .driver.registry import AUDIBLE_FUNCTIONS
from .errors import (ConnectionLost, CorioError, Rejected, RequestTimeout,
                     UnsupportedOperation, UnstableSnapshot, WriteUncertain)
from .fields import (CONTEXT_FIELDS, FIELDS, GEOMETRY_FIELDS,
                     GEOMETRY_WRITE_RANGES, IDENTITY_FIELDS, SourceAspect)
from .protocol import Address, Flag, FrameDecoder, Packet, decode_signed, encode_signed
from .transport import SerialTransport, TCPTransport, Transport

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Observation:
    """A value frame, not necessarily an unsolicited event or a causal ACK."""
    sequence: int
    timestamp: float  # monotonic clock
    address: Address
    raw_value: int


@dataclass
class _Pending:
    request: Packet
    reply: Packet | None = None


class Corio2:
    """Own one persistent transport; use a fresh instance after connection loss.

    A single reader thread tracks value frames even while idle. Public operations
    serialize on one reentrant lock. No automatic retries or replay occur.
    """

    def __init__(self, transport: Transport, *, timeout: float = 3.0,
                 command_gap: float = 0.25, allow_writes: bool = False,
                 allow_experimental_geometry: bool = False):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        if not math.isfinite(command_gap) or command_gap < 0:
            raise ValueError("command_gap must be nonnegative and finite")
        self._transport = transport
        self._timeout = timeout
        self._gap = command_gap
        self._allow_writes = allow_writes
        self._allow_experimental_geometry = allow_experimental_geometry
        self._operation = threading.RLock()
        self._condition = threading.Condition()
        self._closed = False
        self._reason = "closed"
        self._pending: _Pending | None = None
        self._last_completed = 0.0
        self._sequence = 0
        self._cache: OrderedDict[Address, Observation] = OrderedDict()
        self._updates: deque[Observation] = deque(maxlen=256)
        # Independent bounded journal for short exclusive operations. Public
        # update drains must not consume observations used by a batch guard.
        self._journal: deque[Observation] = deque(maxlen=1024)
        self._dropped = 0
        self._invalid = 0
        self._reader = threading.Thread(target=self._read_loop, name="pycorio2-reader", daemon=True)
        self._reader.start()

    @classmethod
    def tcp(cls, host: str, port: int = 10001, **options: Any) -> "Corio2":
        transport = TCPTransport(host, port, options.get("timeout", 3.0))
        try:
            return cls(transport, **options)
        except BaseException:
            transport.close()
            raise

    @classmethod
    def serial(cls, port: str, baudrate: int = 57600, **options: Any) -> "Corio2":
        transport = SerialTransport(port, baudrate, options.get("timeout", 3.0))
        try:
            return cls(transport, **options)
        except BaseException:
            transport.close()
            raise

    @property
    def connected(self) -> bool:
        with self._condition:
            return not self._closed

    @property
    def invalid_frames(self) -> int:
        with self._condition:
            return self._invalid

    def __enter__(self) -> "Corio2":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _retire(self, reason: str) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._reason = reason
            self._cache.clear()
            self._updates.clear()
            self._journal.clear()
            self._condition.notify_all()
        try:
            self._transport.close()
        except OSError:
            logger.debug("transport close failed", exc_info=True)

    def close(self) -> None:
        self._retire("closed by caller")
        if threading.current_thread() is not self._reader:
            self._reader.join(timeout=self._timeout + 0.5)

    def _wait_for_disconnect(self, timeout: float) -> str | None:
        with self._condition:
            if self._condition.wait_for(lambda: self._closed, timeout=timeout):
                return self._reason
            return None

    def _heartbeat_if_idle(self, interval: float) -> None:
        # A queued heartbeat could delay a caller or interleave with a profile
        # operation. Skip it when the operation lock is busy.
        if not self._operation.acquire(blocking=False):
            return
        try:
            if time.monotonic() - self._last_completed >= interval:
                self.read("firmware")
        finally:
            self._operation.release()

    def cached(self, address: Address) -> Observation | None:
        """Last observation, with age available from its monotonic timestamp."""
        with self._condition:
            return self._cache.get(address)

    def drain_updates(self) -> tuple[list[Observation], int]:
        """Return queued observations and number dropped since last drain.

        Includes solicited replies; values alone cannot establish event causality.
        """
        with self._condition:
            updates, dropped = list(self._updates), self._dropped
            self._updates.clear()
            self._dropped = 0
            return updates, dropped

    def _observation_marker(self) -> tuple[int, int]:
        with self._condition:
            if self._closed:
                raise ConnectionLost(self._reason)
            return self._sequence, self._invalid

    def _observations_since(self, sequence: int, invalid_before: int) -> tuple[list[Observation], int]:
        with self._condition:
            if self._closed:
                raise ConnectionLost(self._reason)
            if self._invalid != invalid_before:
                raise UnstableSnapshot("Invalid frame observed during batch")
            if self._journal and sequence < self._journal[0].sequence - 1:
                raise UnstableSnapshot("Observation journal overflow; batch state uncertain")
            return [item for item in self._journal if item.sequence > sequence], self._sequence

    def _receive(self, packet: Packet) -> None:
        if packet.flag == Flag.VALUE and packet.value is not None:
            self._sequence += 1
            observation = Observation(self._sequence, time.monotonic(), packet.address, packet.value)
            self._cache[packet.address] = observation
            self._cache.move_to_end(packet.address)
            if len(self._cache) > 1024:
                self._cache.popitem(last=False)
            if len(self._updates) == self._updates.maxlen:
                self._dropped += 1
            self._updates.append(observation)
            self._journal.append(observation)
        p = self._pending
        if p is None or p.reply is not None or packet.address != p.request.address:
            return
        # The documented rejection echoes the entire outgoing packet.
        if packet == p.request or (
            packet.flag == Flag.VALUE and
            (p.request.flag == Flag.READ or packet.value == p.request.value)
        ):
            p.reply = packet
            self._condition.notify_all()

    def _read_loop(self) -> None:
        decoder = FrameDecoder()
        try:
            while self.connected:
                try:
                    chunk = self._transport.recv(4096)
                except TimeoutError:
                    continue
                if not chunk:
                    self._retire("peer disconnected")
                    return
                packets = decoder.feed(chunk)
                with self._condition:
                    if self._closed:
                        return
                    self._invalid = decoder.invalid_frames
                    for packet in packets:
                        self._receive(packet)
        except Exception as exc:
            self._retire(f"reader failed: {exc}")

    def _exchange(self, request: Packet) -> int:
        with self._operation:
            delay = self._gap - (time.monotonic() - self._last_completed)
            with self._condition:
                if delay > 0:
                    self._condition.wait_for(lambda: self._closed, timeout=delay)
                if self._closed:
                    raise ConnectionLost(self._reason)
                pending = _Pending(request)
                self._pending = pending
            try:
                self._transport.send(request.encode())
                with self._condition:
                    self._condition.wait_for(lambda: self._closed or pending.reply is not None,
                                             timeout=self._timeout)
                    if self._closed:
                        raise ConnectionLost(self._reason)
                    if pending.reply is None:
                        raise RequestTimeout(f"No matching response for {request.address}")
                    reply = pending.reply
                if reply == request:
                    raise Rejected(f"Device rejected {request.address}")
                assert reply.value is not None
                return reply.value
            except Rejected:
                raise
            except BaseException as exc:
                # Late responses cannot leak into a subsequent operation.
                self._retire(str(exc) or "request interrupted")
                if isinstance(exc, OSError):
                    raise ConnectionLost(str(exc)) from exc
                raise
            finally:
                with self._condition:
                    self._pending = None
                    self._last_completed = time.monotonic()

    def read_raw(self, address: Address, *, allow_audible: bool = False) -> int:
        """Read a raw unsigned 24-bit value at a caller-selected address.

        Use known passive functions; some indexed protocol reads advance device
        cursors. Named reads are preferred for known C2-6104A settings. The two
        that make the unit beep are refused unless ``allow_audible`` is set.
        """
        if address.function in AUDIBLE_FUNCTIONS and not allow_audible:
            raise UnsupportedOperation(f"Reading 0x{address.function:03X} makes the C2-6104A beep")
        return self._exchange(Packet(Flag.READ, address))

    def read(self, name: str, *, source: int | None = None) -> int:
        field = FIELDS[name]
        with self._operation:
            if field.source_addressed and source is None:
                source = self.read("window_source")
            raw = self.read_raw(field.address(source))
            return decode_signed(raw) if field.signed else raw

    def identity(self) -> dict[str, int]:
        with self._operation:
            return {name: self.read(name) for name in IDENTITY_FIELDS}

    def diagnostics(self) -> dict[str, int]:
        with self._operation:
            return {name: self.read(name) for name in (
                *IDENTITY_FIELDS, "power_cycles", "hours_in_use",
                "board_temperature", "air_temperature", "fan_speed",
                "resolution_count", "firmware_updates")}

    def _context(self) -> dict[str, int]:
        return {name: self.read(name) for name in CONTEXT_FIELDS}

    @staticmethod
    def _validate_context(context: dict[str, int]) -> None:
        if (not 0x10 <= context["window_source"] <= 0x1F
                or context["aspect_mode"] != 1
                or context["output_type"] != 1
                or context["output_enabled"] != 1
                or context["window_enabled"] != 1):
            raise UnsupportedOperation("Initial profile support requires RGB/DVI, "
                                       "Advanced aspect mode, output type 1 and enabled window/output")

    def _snapshot_pass(self, context: dict[str, int] | None = None) -> tuple[dict[str, int], dict[str, int]]:
        if context is None:
            context = self._context()
        self._validate_context(context)
        geometry = {name: self.read(name, source=context["window_source"])
                    for name in GEOMETRY_FIELDS}
        if self._context() != context:
            raise UnstableSnapshot("Source, mode or resolution changed during capture")
        return context, geometry

    def _single_snapshot(self, name: str) -> dict[str, Any]:
        """One context-bracketed geometry pass; used only for fast preview/final reconciliation."""
        with self._operation:
            identity = self.identity()
            context, geometry = self._snapshot_pass()
            if self.identity() != identity:
                raise UnstableSnapshot("Identity changed during snapshot")
            return {"schema_version": 1, "name": name.strip(),
                    "captured_at": datetime.now(timezone.utc).isoformat(),
                    "identity": identity, "window": "A", "output": 1,
                    "timing_identity_verified": False,
                    "context": context, "geometry": geometry}

    def capture(self, name: str) -> dict[str, Any]:
        """Capture a best-effort stable Window A/output 1 geometry profile.

        Two complete passes and context checks; does not write to the device or
        claim a complete scaler backup. Any missing/unstable field aborts.
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError("profile name must be nonempty")
        with self._operation:
            identity = self.identity()
            one = self._snapshot_pass()
            two = self._snapshot_pass()
            if one != two:
                raise UnstableSnapshot("Configuration differed between capture passes")
            if self.identity() != identity:
                raise UnstableSnapshot("Identity changed during capture")
            context, geometry = two
            return {"schema_version": 1, "name": name.strip(),
                    "captured_at": datetime.now(timezone.utc).isoformat(),
                    "identity": identity, "window": "A", "output": 1,
                    "timing_identity_verified": False,
                    "context": context, "geometry": geometry}

    def _write_guard(self) -> dict[str, int]:
        if not self._allow_writes:
            raise UnsupportedOperation("Writes disabled; opt in with allow_writes=True")
        identity = self.identity()
        if identity != {"product_id": 118, "board_id": 94, "firmware": 570}:
            raise UnsupportedOperation("Writes limited to the tested identity/firmware in this alpha")
        context = self._context()
        self._validate_context(context)
        return context

    def _write_verified(self, address: Address, raw: int, context: dict[str, int], *, check_context: bool = True) -> None:
        # No retries; an ACK can be indistinguishable from an event.
        try:
            self._exchange(Packet(Flag.WRITE, address, raw))
            actual = self.read_raw(address)
            if actual != raw or (check_context and self._context() != context):
                raise WriteUncertain("Readback or context mismatch; inspect actual settings")
        except WriteUncertain:
            raise
        except CorioError as exc:
            raise WriteUncertain("Write attempted; reconcile live state before retrying") from exc

    def set_geometry(self, name: str, value: int, *,
                     expected_current: int | None = None,
                     expected_context: Mapping[str, int] | None = None) -> None:
        """Set a single geometry field, with independent readback.

        Other than horizontal shift, selectors retain a separate explicit
        opt-in. See CHANGELOG.md for hardware evidence.
        Optional preconditions help coordinated operations detect drift.
        """
        if name not in GEOMETRY_WRITE_RANGES:
            raise UnsupportedOperation(f"Geometry write not supported: {name}")
        low, high = GEOMETRY_WRITE_RANGES[name]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{name} must be an integer in {low}..{high}")
        if name != "horizontal_shift" and not self._allow_experimental_geometry:
            raise UnsupportedOperation("Experimental geometry requires "
                                       "allow_experimental_geometry=True")
        with self._operation:
            context = self._write_guard()
            if expected_context is not None and context != expected_context:
                raise UnstableSnapshot("Context changed before write; no write sent")
            current = self.read(name)
            if expected_current is not None and current != expected_current:
                raise UnstableSnapshot("Geometry changed before write; no write sent")
            if self._context() != context:
                raise UnstableSnapshot("Context changed before write; no write sent")
            if current == value:
                return
            field = FIELDS[name]
            raw = encode_signed(value) if field.signed else value
            self._write_verified(field.address(), raw, context)

    def set_horizontal_shift(self, value: int) -> None:
        self.set_geometry("horizontal_shift", value)

    def set_source_aspect(self, value: SourceAspect, *,
                          expected_current: int | None = None,
                          expected_context: Mapping[str, int] | None = None) -> None:
        if not isinstance(value, SourceAspect) or value not in (SourceAspect.FILL, SourceAspect.ASPECT):
            raise UnsupportedOperation("Only Fill and Aspect have independent live write tests")
        with self._operation:
            context = self._write_guard()
            # Restrict this first alpha to the exact source tested.
            if context["window_source"] != 0x11:
                raise UnsupportedOperation("Only source 0x11 has been hardware write-tested")
            if expected_context is not None and context != expected_context:
                raise UnstableSnapshot("Context changed before write; no write sent")
            address = FIELDS["source_aspect"].address(context["window_source"])
            current = self.read_raw(address)
            if expected_current is not None and current != expected_current:
                raise UnstableSnapshot("Source aspect changed before write; no write sent")
            if self._context() != context:
                raise UnstableSnapshot("Context changed before write; no write sent")
            if current == int(value):
                return
            self._write_verified(address, int(value), context)

    def _fast_profile_write(self, name: str, value: int, *, expected_current: int,
                            expected_context: dict[str, int]) -> None:
        """Internal apply operation after validated identity and full preflight.

        Recheck target/context before sending, then ACK and independent target
        readback. Caller MUST follow with a complete context-bracketed snapshot
        under the same operation lock. No other public API uses this shortcut.
        """
        if not self._allow_writes or not self._allow_experimental_geometry:
            raise UnsupportedOperation("Both profile write flags are required")
        with self._operation:
            self._validate_context(expected_context)
            if name == "source_aspect":
                if (expected_context["window_source"] != 0x11
                        or value not in (0, 1) or expected_current not in (0, 1)):
                    raise UnsupportedOperation("Unsupported source-aspect write")
                address = FIELDS[name].address(expected_context["window_source"])
                raw = value
                expected_raw = expected_current
            elif name in GEOMETRY_WRITE_RANGES:
                low, high = GEOMETRY_WRITE_RANGES[name]
                if (type(value) is not int or not low <= value <= high
                        or type(expected_current) is not int
                        or not low <= expected_current <= high):
                    raise ValueError("Geometry value outside documented range")
                field = FIELDS[name]
                address = field.address()
                raw = encode_signed(value) if field.signed else value
                expected_raw = encode_signed(expected_current) if field.signed else expected_current
            else:
                raise UnsupportedOperation("Unsupported geometry field")
            if self.read_raw(address) != expected_raw or self._context() != expected_context:
                raise UnstableSnapshot("Target or context changed before write")
            self._write_verified(address, raw, expected_context, check_context=False)
