"""A threaded CORIO client: one worker owns the connection, synchronizes and polls.

- The worker is the only code that touches the transport. Callers submit
  operations to a bounded queue and receive futures.
- Each connection is a new generation. An operation queued in one generation is
  never run in another: after a reconnect it fails as not sent, and nothing is
  replayed. A write whose outcome is unknown is never repeated.
- On connecting, the worker reads its watch list (read only), then polls it:
  operational fields often, scaling settings less often, telemetry rarely and
  static information once. Unsolicited updates keep fields current in between.
- Two consecutive missing replies prompt a liveness probe. If the probe also gets
  no reply the connection is closed and reopened with bounded backoff.
- Any unexpected error closes the connection and is logged; the worker keeps running.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Callable, Iterable

from .errors import ConnectionLost, CorioError, NotConnected, TransportError, ValidationError
from .protocol import Address
from .registry import AUDIBLE_FUNCTIONS, REGISTRY, FunctionDef, Poll, Registry, Scope
from .session import (DEFAULT_QUIET, DEFAULT_TIMEOUT, Identity, Outcome, ReadResult, ReadStatus, Session,
                                  WritePolicy, WriteResult)
from .state import Capability, FieldState, FieldStatus, StateCache
from .transport import Transport


log = logging.getLogger(__name__)

POLL_GAP = 0.05
LIVENESS_KEY = "firmware_version"


class Connection(str, Enum):
    DISABLED = "disabled"
    CONNECTING = "connecting"
    SYNCHRONIZING = "synchronizing"
    ONLINE = "online"
    OFFLINE = "offline"
    STOPPED = "stopped"


class Superseded(CorioError):
    """The operation was not sent: the connection it was queued for has ended."""


@dataclass(frozen=True)
class WatchItem:
    """A field the client keeps current. source_of names a window whose source to follow.

    A deferred field is not read during synchronization, so a slow or silent one (some
    telemetry never answers on the C2-6104A) does not hold the link back from online; it is
    read by the first poll after synchronizing instead.
    """

    key: str
    window: str = "A"
    output: int = 1
    source: int | str | None = None
    source_of: str | None = None
    poll: Poll | None = None
    deferred: bool = False


def _watch(keys: Iterable[str], **options) -> tuple[WatchItem, ...]:
    return tuple(WatchItem(key, **options) for key in keys)


DEFAULT_WATCH: tuple[WatchItem, ...] = (
    *_watch(("firmware_version", "options_installed", "resolution_count")),
    *_watch(("standby", "preset_number", "output_enable", "output_resolution", "output_image_type")),
    *_watch(("window_source", "window_enable", "source_resolution")),
    *_watch(("aspect_adjust", "aspect_change", "zoom", "zoom_h", "zoom_v", "shrink_enable", "shrink",
             "shrink_h", "shrink_v", "shrink_pos_h", "shrink_pos_v", "pan_h", "pan_v", "h_shift", "v_shift",
             "smoothing", "flicker_reduction")),
    WatchItem("aspect_correct", source_of="A"),
    *_watch(("hours_in_use", "air_temperature")),
)

C2_6104A_WATCH: tuple[WatchItem, ...] = (
    *DEFAULT_WATCH,
    WatchItem("freeze"),
    *_watch(("regulator_temperature", "pld_temperature"), deferred=True),
)


@dataclass(frozen=True)
class Activity:
    """The operation in progress, or the last one finished."""

    label: str
    started: float
    finished: float | None = None
    result: Any = None
    error: str = ""


@dataclass(frozen=True)
class Snapshot:
    connection: Connection
    generation: int
    synchronized: bool = False
    synchronized_at: float | None = None   # Wall clock.
    last_received: float | None = None     # Monotonic.
    fields: dict[Address, FieldState] = field(default_factory=dict)
    capabilities: dict[Address, Capability] = field(default_factory=dict)
    pending: Activity | None = None
    last: Activity | None = None
    queued: int = 0
    detail: str = ""
    events: tuple = ()

    def field(self, key: str, *, window: str = "A", output: int = 1, source: int | str | None = None,
              registry: Registry = REGISTRY) -> FieldState:
        address = registry.get(key).address(window=window, output=output, source=source)
        state = self.fields.get(address)
        if state is None:
            return FieldState(address, key, None, None, FieldStatus.UNKNOWN)
        return state

    def value(self, key: str, **options) -> int | None:
        """The current value, or None unless it is known and fresh."""
        state = self.field(key, **options)
        return state.value if state.status is FieldStatus.KNOWN else None

    @property
    def online(self) -> bool:
        return self.connection is Connection.ONLINE


@dataclass
class _Operation:
    label: str
    run: Callable[[Session], Any]
    generation: int | None
    future: Future
    not_sent: Callable[[str], Any]


class CorioClient:
    def __init__(self, transport_factory: Callable[[], Transport], *, timeout: float = DEFAULT_TIMEOUT,
                 quiet: float = DEFAULT_QUIET, poll_interval: float = 5.0, policy: WritePolicy = WritePolicy(),
                 watch: Iterable[WatchItem] = DEFAULT_WATCH, queue_size: int = 8, reconnect_min: float = 1.0,
                 reconnect_max: float = 30.0, listener: Callable[[object], None] | None = None,
                 clock: Callable[[], float] = time.monotonic, registry: Registry = REGISTRY, name: str = "corio",
                 allow_audible_reads: bool = False, expected_identity: Identity | None = None):
        if poll_interval <= 0 or reconnect_min <= 0 or reconnect_max < reconnect_min:
            raise ValueError("invalid timing")
        self._factory = transport_factory
        self._timeout = timeout
        self._quiet = quiet
        self._poll_interval = poll_interval
        self._policy = policy
        self._allow_audible_reads = allow_audible_reads
        self._expected_identity = expected_identity
        self._watch = tuple(watch)
        for item in self._watch:
            if registry.get(item.key).function in AUDIBLE_FUNCTIONS and not allow_audible_reads:
                raise ValidationError(f"{item.key} is not polled: reading it makes the C2-6104A beep")
        self._reconnect = (reconnect_min, reconnect_max)
        self._listener = listener
        self._clock = clock
        self._registry = registry
        self._name = name
        self._queue: queue.Queue[_Operation] = queue.Queue(maxsize=queue_size)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._cache = StateCache(registry, clock=clock)
        self._capabilities: dict[Address, Capability] = {}
        self._events: deque = deque(maxlen=50)
        self._connection = Connection.STOPPED
        self._generation = 0
        self._synchronized = False
        self._synchronized_at: float | None = None
        self._detail = ""
        self._pending: Activity | None = None
        self._last: Activity | None = None
        self._session: Session | None = None
        self._thread: threading.Thread | None = None
        self._due: dict[tuple, float] = {}

    # Public ------------------------------------------------------------------

    @property
    def policy(self) -> WritePolicy:
        return self._policy

    def start(self) -> None:
        with self._lock:
            if self._thread is not None or self._stop.is_set():
                return
            self._connection = Connection.CONNECTING
            self._thread = threading.Thread(target=self._run, name=f"pycorio2-{self._name}", daemon=True)
            self._thread.start()

    def close(self, timeout: float = 5.0) -> None:
        with self._lock:
            self._stop.set()
            thread = self._thread
        self._wake.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        self._fail_queue("client closed")
        self._set(connection=Connection.STOPPED)

    def snapshot(self) -> Snapshot:
        with self._lock:
            session = self._session
            base = Snapshot(self._connection, self._generation, self._synchronized, self._synchronized_at,
                            session.last_received if session else None, {}, dict(self._capabilities),
                            self._pending, self._last, self._queue.qsize(), self._detail, tuple(self._events))
        return replace(base, fields=self._cache.snapshot(self._max_age))

    def submit(self, label: str, run: Callable[[Session], Any], *, not_sent: Callable[[str], Any] | None = None
               ) -> Future:
        """Queue an operation for the worker. It runs only in the current connection generation.

        If it cannot run, the future resolves with not_sent(reason) when given, or
        fails with Superseded.
        """
        future: Future = Future()
        if not_sent is None:
            def not_sent(reason):
                raise Superseded(reason)
        with self._lock:
            generation = self._generation if self._connection is Connection.ONLINE else None
            operation = _Operation(label, run, generation, future, not_sent)
            if self._stop.is_set():
                reason = "client closed"
            elif generation is None:
                reason = "not connected"
            else:
                try:
                    self._queue.put_nowait(operation)
                except queue.Full:
                    reason = "the CORIO queue is full"
                else:
                    self._wake.set()
                    return future
        self._resolve_not_sent(operation, reason)
        return future

    def read(self, key: str, **address) -> Future:
        definition = self._registry.get(key)
        target = definition.address(**address)
        return self.submit(f"read {key}", lambda session: session.read_address(target),
                           not_sent=lambda reason: ReadResult(key, target, ReadStatus.NOT_SENT, detail=reason))

    def write(self, key: str, value: int, **address) -> Future:
        """Queue one verified write. Policy and range are checked now, before queueing."""
        definition = self._registry.get(key)
        target = definition.address(**address)
        reason = self._policy.refusal(definition)
        if reason is None:
            definition.check(value)
        future: Future = Future()
        if reason is not None:
            future.set_result(WriteResult(key, target, value, Outcome.NOT_SENT, detail=reason))
            return future
        return self.submit(f"write {key} {value}", lambda session: session.write(definition, value, **address),
                           not_sent=lambda why: WriteResult(key, target, value, Outcome.NOT_SENT, detail=why))

    # Internals ---------------------------------------------------------------

    def _set(self, **changes) -> None:
        with self._lock:
            for name, value in changes.items():
                setattr(self, "_" + name, value)

    def _event(self, event: object) -> None:
        with self._lock:
            self._events.append(event)
        if self._listener is not None:
            try:
                self._listener(event)
            except Exception:
                log.exception("CORIO client listener failed")

    def _interval(self, poll: Poll) -> float | None:
        return {Poll.FAST: self._poll_interval, Poll.SLOW: self._poll_interval * 6,
                Poll.TELEMETRY: self._poll_interval * 12}.get(poll)

    def _max_age(self, state: FieldState) -> float | None:
        definition = self._registry.for_address(state.address)
        if definition is None:
            return None
        interval = self._interval(definition.poll)
        return None if interval is None else interval * 3 + self._timeout * 4

    def _resolve_not_sent(self, operation: _Operation, reason: str) -> None:
        if not operation.future.set_running_or_notify_cancel():
            return
        try:
            operation.future.set_result(operation.not_sent(reason))
        except BaseException as error:  # noqa: BLE001 - delivered to the caller
            operation.future.set_exception(error)

    def _fail_queue(self, reason: str) -> None:
        while True:
            try:
                operation = self._queue.get_nowait()
            except queue.Empty:
                return
            self._resolve_not_sent(operation, reason)

    def _resolve_item(self, item: WatchItem) -> tuple[FunctionDef, Address] | None:
        definition = self._registry.get(item.key)
        source = item.source
        if item.source_of is not None:
            current = self._cache.get(self._registry.get("window_source").address(window=item.source_of))
            if current.status is not FieldStatus.KNOWN:
                return None
            source = current.raw
        try:
            if definition.scope is Scope.SOURCE:
                return definition, definition.address(source=source)
            return definition, definition.address(window=item.window, output=item.output)
        except CorioError:
            return None

    def _poll_class(self, item: WatchItem, definition: FunctionDef) -> Poll:
        return item.poll or definition.poll

    def _synchronize(self, session: Session) -> None:
        self._set(connection=Connection.SYNCHRONIZING, synchronized=False)
        now = self._clock()
        self._due.clear()
        for item in self._watch:
            if self._stop.is_set():
                return
            resolved = self._resolve_item(item)
            if resolved is None:
                continue
            definition, address = resolved
            if item.deferred:
                self._due[(item, address)] = now
                continue
            result = session.read_address(address)
            self._capabilities[address] = session.capabilities.get(address, Capability.UNTESTED)
            interval = self._interval(self._poll_class(item, definition))
            if interval is not None and result.ok:
                self._due[(item, address)] = now + interval
            self._liveness(session)
        self._set(connection=Connection.ONLINE, synchronized=True, synchronized_at=time.time(), detail="")
        log.info("CORIO synchronized, generation %d", session.generation)

    def _liveness(self, session: Session) -> None:
        if session.consecutive_no_reply < 2:
            return
        probe = session.read(LIVENESS_KEY)
        if probe.status is not ReadStatus.VALUE:
            raise ConnectionLost("the CORIO stopped replying")

    def _poll_once(self, session: Session) -> bool:
        """Read the most overdue watched field. Returns False when nothing is due."""
        now = self._clock()
        due = [(when, index, key) for index, (key, when) in enumerate(self._due.items()) if when <= now]
        if not due:
            return False
        _, _, (item, address) = min(due)
        resolved = self._resolve_item(item)
        if resolved is None or resolved[1] != address:
            # A followed source changed: poll the new address from now on.
            del self._due[(item, address)]
            if resolved is not None:
                self._due[(item, resolved[1])] = now
            return True
        definition = resolved[0]
        was_supported = session.capabilities.get(address) is Capability.SUPPORTED
        result = session.read_address(address)
        self._capabilities[address] = session.capabilities.get(address, Capability.UNTESTED)
        interval = self._interval(self._poll_class(item, definition)) or self._poll_interval
        if result.ok:
            self._due[(item, address)] = self._clock() + interval
        else:
            del self._due[(item, address)]
            if result.status is ReadStatus.NO_REPLY and was_supported:
                raise ConnectionLost(f"{definition.key} timed out after previously replying")
        self._liveness(session)
        return True

    def _execute(self, session: Session, operation: _Operation) -> None:
        if operation.future.done():
            return
        if operation.generation != session.generation:
            self._resolve_not_sent(operation, "the connection changed before the request ran")
            return
        with self._lock:
            stopped = self._stop.is_set()
            running = not stopped and operation.future.set_running_or_notify_cancel()
        if stopped:
            self._resolve_not_sent(operation, "client closed")
        if not running:
            return
        activity = Activity(operation.label, time.time())
        self._set(pending=activity)
        try:
            result = operation.run(session)
        except (ConnectionLost, NotConnected) as error:
            self._set(pending=None, last=replace(activity, finished=time.time(), error=str(error)))
            operation.future.set_exception(error)
            raise
        except BaseException as error:  # noqa: BLE001 - delivered to the caller
            self._set(pending=None, last=replace(activity, finished=time.time(), error=str(error)))
            operation.future.set_exception(error)
            if not isinstance(error, CorioError):
                raise
            return
        self._set(pending=None, last=replace(activity, finished=time.time(), result=result))
        operation.future.set_result(result)

    def _wait(self, seconds: float) -> None:
        self._wake.wait(seconds)
        self._wake.clear()

    def _connect(self) -> Session | None:
        generation = self._generation + 1
        session = Session(self._factory(), timeout=self._timeout, quiet=self._quiet, clock=self._clock,
                          registry=self._registry, policy=self._policy, cache=self._cache,
                          listener=self._event, generation=generation,
                          allow_audible_reads=self._allow_audible_reads,
                          expected_identity=self._expected_identity)
        self._set(connection=Connection.CONNECTING)
        session.open()
        self._capabilities = dict(session.capabilities)
        self._set(session=session, generation=generation)
        log.info("CORIO connected (%s), generation %d", session.transport.description, generation)
        return session

    def _disconnect(self, reason: str, level: int = logging.WARNING) -> None:
        session = self._session
        if session is not None:
            session.close()
        self._set(session=None, connection=Connection.OFFLINE, synchronized=False, detail=reason)
        self._fail_queue(reason)
        log.log(level, "CORIO offline: %s", reason)

    def _run(self) -> None:
        delay = self._reconnect[0]
        try:
            while not self._stop.is_set():
                session = self._session
                if session is None or not session.is_open:
                    self._fail_queue("not connected")
                    try:
                        session = self._connect()
                        self._synchronize(session)
                        delay = self._reconnect[0]
                    except (TransportError, ConnectionLost, NotConnected) as error:
                        self._disconnect(str(error))
                        self._wait(delay)
                        delay = min(delay * 2, self._reconnect[1])
                        continue
                    except Exception:
                        log.exception("CORIO connection failed unexpectedly")
                        self._disconnect("connection error")
                        self._wait(delay)
                        delay = min(delay * 2, self._reconnect[1])
                        continue
                try:
                    try:
                        operation = self._queue.get_nowait()
                    except queue.Empty:
                        operation = None
                    if operation is not None:
                        self._execute(session, operation)
                        self._liveness(session)
                    else:
                        self._poll_once(session)
                        # Spaces requests out for the device's embedded processor and takes updates.
                        session.pump(POLL_GAP)
                except (ConnectionLost, NotConnected) as error:
                    self._disconnect(str(error) or "connection lost")
                    self._wait(delay)
                except Exception:
                    log.exception("CORIO worker error")
                    self._disconnect("worker error")
                    self._wait(delay)
        finally:
            session = self._session
            if session is not None:
                session.close()
            self._set(session=None, connection=Connection.STOPPED, synchronized=False)
            self._fail_queue("client closed")
