"""Opt-in supervision for Ethernet sessions."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
import logging
import math
import threading
import time
from types import MappingProxyType
from typing import TypeVar

from .client import Corio2, Observation
from .errors import ConnectionLost, CorioError, UnsupportedOperation, UnstableSnapshot

logger = logging.getLogger(__name__)
T = TypeVar("T")


class ConnectionState(str, Enum):
    CONNECTING = "connecting"
    SYNCHRONIZING = "synchronizing"
    READY = "ready"
    BACKOFF = "backoff"
    CLOSED = "closed"


@dataclass(frozen=True)
class ConnectionSnapshot:
    """Read-only state from the start of a ready generation."""

    identity: Mapping[str, int]
    context: Mapping[str, int]
    geometry: Mapping[str, int] | None
    synchronized_at: float  # monotonic clock


@dataclass(frozen=True)
class ConnectionStatus:
    state: ConnectionState
    generation: int  # zero before the first successful synchronization
    snapshot: ConnectionSnapshot | None = None
    detail: str | None = None
    retry_at: float | None = None  # monotonic clock


def _synchronize(client: Corio2) -> ConnectionSnapshot:
    identity = client.identity()
    context = client._context()
    try:
        client._validate_context(context)
    except UnsupportedOperation:
        # Identity and context are still useful for read-only integrations
        # outside the window/output mode supported by geometry profiles.
        geometry = None
        if client._context() != context:
            raise UnstableSnapshot("Context changed during connection synchronization")
    else:
        _, values = client._snapshot_pass(context)
        geometry = MappingProxyType(values)
    if client.identity() != identity:
        raise UnstableSnapshot("Identity changed during connection synchronization")
    return ConnectionSnapshot(
        MappingProxyType(identity), MappingProxyType(context), geometry, time.monotonic()
    )


class ReconnectingCorio2:
    """Own one Ethernet connection and replace retired sessions in the background.

    Poll status and drain_updates from a UI thread. Run commands on an
    application worker using the generation captured when the command was
    requested. Each call uses a single Corio2 session.
    """

    def __init__(self, host: str, port: int = 10001, *, timeout: float = 3.0,
                 command_gap: float = 0.25, heartbeat_interval: float = 10.0,
                 initial_backoff: float = 0.5, max_backoff: float = 30.0,
                 allow_writes: bool = False, allow_experimental_geometry: bool = False):
        for name, value in (
            ("timeout", timeout), ("heartbeat_interval", heartbeat_interval),
            ("initial_backoff", initial_backoff), ("max_backoff", max_backoff),
        ):
            if not math.isfinite(value) or not 0 < value <= threading.TIMEOUT_MAX:
                raise ValueError(f"{name} must be positive and within the supported timeout range")
        if not math.isfinite(command_gap) or not 0 <= command_gap <= threading.TIMEOUT_MAX:
            raise ValueError("command_gap must be nonnegative and within the supported timeout range")
        if initial_backoff > max_backoff:
            raise ValueError("initial_backoff cannot exceed max_backoff")
        self._host, self._port = host, port
        self._options = dict(timeout=timeout, command_gap=command_gap, allow_writes=allow_writes,
                             allow_experimental_geometry=allow_experimental_geometry)
        self._heartbeat_interval = heartbeat_interval
        self._initial_backoff, self._max_backoff = initial_backoff, max_backoff
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._client: Corio2 | None = None
        self._status = ConnectionStatus(ConnectionState.CONNECTING, 0)
        self._worker = threading.Thread(target=self._supervise, name="pycorio2-reconnect", daemon=True)
        self._worker.start()

    def __enter__(self) -> "ReconnectingCorio2":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def status(self) -> ConnectionStatus:
        """Return current status without waiting on socket I/O."""
        with self._lock:
            status = self._status
            if status.state is ConnectionState.READY and self._client is not None:
                detail = self._client._wait_for_disconnect(0)
                if detail is not None:
                    return ConnectionStatus(ConnectionState.BACKOFF, status.generation, detail=detail)
            return status

    def drain_updates(self) -> tuple[int | None, list[Observation], int]:
        """Return (ready generation, observations, dropped count), without socket I/O."""
        with self._lock:
            client = self._client
            if self._status.state is not ConnectionState.READY or client is None:
                return None, [], 0
            updates, dropped = client.drain_updates()
            if not client.connected:
                return None, [], 0
            return self._status.generation, updates, dropped

    def run(self, operation: Callable[[Corio2], T], /, *, generation: int) -> T:
        """Run one blocking operation on the requested ready generation.

        The callback receives a single-session client for the duration of the
        call. It is invoked at most once. Selection raises ConnectionLost
        unless the requested generation is currently ready.
        """
        with self._lock:
            status, client = self._status, self._client
            if (status.state is not ConnectionState.READY or generation != status.generation
                    or client is None or not client.connected):
                raise ConnectionLost(f"Connection generation {generation} is not ready")
        return operation(client)

    def close(self) -> None:
        """Stop reconnecting, retire the current session, and join the worker."""
        with self._lock:
            self._stop.set()
            client = self._client
            self._status = ConnectionStatus(ConnectionState.CLOSED, self._status.generation)
        if client is not None:
            client.close()
        self._worker.join()

    def _publish(self, status: ConnectionStatus) -> bool:
        with self._lock:
            if self._stop.is_set():
                return False
            self._status = status
            return True

    def _supervise(self) -> None:
        generation = 0
        delay = self._initial_backoff
        while self._publish(ConnectionStatus(ConnectionState.CONNECTING, generation)):
            client = None
            try:
                client = Corio2.tcp(self._host, self._port, **self._options)
                with self._lock:
                    if self._stop.is_set():
                        return
                    self._client = client
                    self._status = ConnectionStatus(ConnectionState.SYNCHRONIZING, generation)
                snapshot = _synchronize(client)
                reason = client._wait_for_disconnect(0)
                if reason is not None:
                    raise ConnectionLost(reason)
                if not self._publish(ConnectionStatus(ConnectionState.READY, generation + 1, snapshot)):
                    return
                generation += 1
                delay = self._initial_backoff
                while True:
                    reason = client._wait_for_disconnect(self._heartbeat_interval)
                    if reason is not None:
                        raise ConnectionLost(reason)
                    client._heartbeat_if_idle(self._heartbeat_interval)
            except (OSError, CorioError) as exc:
                detail = str(exc) or type(exc).__name__
            except Exception as exc:
                logger.exception("Ethernet supervisor stopped")
                self._publish(ConnectionStatus(ConnectionState.CLOSED, generation, detail=str(exc)))
                return
            finally:
                if client is not None:
                    client.close()
                with self._lock:
                    self._client = None
            if not self._publish(ConnectionStatus(ConnectionState.BACKOFF, generation,
                                                  detail=detail, retry_at=time.monotonic() + delay)):
                return
            if self._stop.wait(delay):
                return
            delay = min(self._max_backoff, delay * 2)
