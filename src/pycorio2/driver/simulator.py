"""A simulated CORIO2 and an in-memory transport, for offline tests and demonstrations.

The simulator follows the documented protocol and the behaviour seen on the
C2-6104A: it replies with the value it holds, clamps writes to the documented
range, refuses functions it does not know with ACK clear, and reports front-panel
changes as unsolicited updates. Its identity, readings and picture settings are the
real unit's; pass silent= to make inquiries time out and inputs= to choose the
inputs. It is a model, not evidence: anything it does beyond the documented and
observed behaviour is an assumption made for testing.

Nothing here opens a socket or a device.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable

from . import protocol
from .errors import ConnectionLost, NotConnected
from .protocol import Address, Packet, StreamParser
from .registry import REGISTRY, TIMING_KEYS, Access, FunctionDef, Kind, Registry, Scope, source_code


class FakeClock:
    """A manual monotonic clock."""

    def __init__(self, start: float = 1000.0):
        self.now = start
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self.now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += max(seconds, 0.0)


# Values seen in the standalone captures from the C2-6104A, plus documented defaults.
OBSERVED = {
    "firmware_version": 570, "product_type": 118, "board_type": 94, "firmware_updates": 3, "power_cycles": 68,
    "hours_in_use": 90866, "air_temperature": 29, "board_temperature": 36, "regulator_temperature": 38,
    "pld_temperature": 31, "fan_speed": 6272, "fan1_status": 0, "psu1_status": 0, "preset_number": 1,
    "output_resolution": 5, "output_image_type": 1, "output_enable": 1, "window_source": 0x11,
    "source_resolution": 10, "window_enable": 1, "h_shift": 72, "v_shift": 5,
    "aspect_adjust": 1, "aspect_change": 0, "zoom_h": 132, "zoom_v": 127, "shrink_enable": 0, "shrink_h": 100,
    "shrink_v": 100, "smoothing": 3, "aspect_correct": 0,
}
DEFAULTS = {
    "resolution_count": 6, "still_image_count": 4, "options_installed": 1 << 15, "standby": 0, "buzzer": 1,
    "front_panel_lock": 0, "mode": 0, "output_image_type_digital": 0, "lock_source": 0x10, "lock_h_shift": 0,
    "lock_v_shift": 0, "hdcp_required": 0, "hdcp_status": 5, "output_standard": 0, "zoom": 100,
    "aspect_ratio_in": 133, "pan_h": 50, "pan_v": 50, "freeze": 0, "crop_h": 0, "crop_v": 0, "shrink": 100,
    "shrink_pos_h": 50, "shrink_pos_v": 50, "flicker_reduction": 0, "flip": 0,
    "temporal_interpolation": 0, "layer_priority": 0, "transition_type": 0,
    "tl_left": 0, "tl_top": 0, "br_right": 0, "br_bottom": 0, "hdcp_advertise": 1, "hdcp_status_dvi": 0,
    "rgb_input_type": 8, "on_source_loss": 0, "source_stable": 1, "pixel_phase": 0, "image_to_adjust": 5,
}
SILENT: frozenset[str] = frozenset()   # Keys that never answer, unless the caller names others.
WINDOWS = "ABCDZ"
SOURCES = (0x10, 0x11, 0x12, 0x13)


def default_resolutions() -> dict[int, dict[str, int]]:
    """A small timing database. Entry 6 stands in for a custom 240p timing."""
    def entry(h, v, clocks, lines, hfreq, interlaced=0, polarity=3):
        return {"interlaced": interlaced, "h_freq_coarse": hfreq, "h_freq_fine": hfreq, "h_active": h,
                "v_active": v, "h_start": 40, "v_start": 20, "clocks_per_line": clocks, "lines_per_frame": lines,
                "h_sync": 64, "v_sync": 3, "sync_polarity": polarity}
    return {
        1: entry(640, 480, 800, 525, 31469),
        2: entry(800, 600, 1056, 628, 37879),
        3: entry(1024, 768, 1344, 806, 48363),
        4: entry(1280, 720, 1650, 750, 45000),
        5: entry(720, 240, 858, 262, 15734),
        6: entry(1280, 960, 1800, 1000, 60000),
    }


@dataclass
class Faults:
    """Behaviour to inject. Counters count down as they are used."""

    drop_replies: int = 0          # Requests that get no reply at all.
    delay_next: float = 0.0        # Extra delay for the next reply.
    refuse_next: int = 0           # Requests refused with ACK clear.
    disconnect_on_send: int = 0    # Close the connection when a request arrives.
    apply_before_disconnect: bool = True
    garbage_before_reply: bytes = b""
    chunk: int | None = None       # Deliver received data this many bytes at a time.
    unsolicited_before_reply: list = field(default_factory=list)  # (address, raw) sent ahead of the reply.


class SimulatedCorio:
    """The device side: parameter store and replies."""

    def __init__(self, registry: Registry = REGISTRY, *, latency: float = 0.01,
                 resolutions: dict[int, dict[str, int]] | None = None, inputs: Iterable[int | str] = SOURCES,
                 silent: Iterable[str] | None = None):
        self.registry = registry
        self.inputs = tuple(source_code(item) for item in inputs)
        self.silent = frozenset(registry.get(key).key for key in (SILENT if silent is None else silent))
        self.latency = latency
        self.values: dict[Address, int] = {}
        self.resolutions = resolutions if resolutions is not None else default_resolutions()
        self.presets: dict[int, dict[Address, int]] = {}
        # Device-side limits narrower than the documented range, keyed by function key.
        self.limits: dict[str, tuple[int, int]] = {}
        self.received: list[Packet] = []
        self.writes: list[Packet] = []
        self.nonvolatile_writes: list[Packet] = []
        for definition in registry:
            for address in self._addresses(definition):
                value = OBSERVED.get(definition.key, DEFAULTS.get(definition.key))
                if definition.scope is Scope.WINDOW and address.window != ord("A"):
                    value = {"window_source": self.inputs[WINDOWS.index(chr(address.window)) % len(self.inputs)],
                             "window_enable": 0, "source_resolution": 0, "h_shift": 0}.get(definition.key, value)
                if value is not None:
                    self.values[address] = value & protocol.PAYLOAD_MASK
        self.values[self.address("resolution_count")] = len(self.resolutions)
        self.presets[1] = {}

    def _addresses(self, definition: FunctionDef) -> list[Address]:
        if definition.scope is Scope.WINDOW:
            return [definition.address(window=letter) for letter in WINDOWS]
        if definition.scope is Scope.SOURCE:
            return [definition.address(source=code) for code in self.inputs]
        if definition.scope is Scope.RESOLUTION:
            return [] if definition.key in TIMING_KEYS else [definition.address()]
        return [definition.address()]

    def address(self, key: str, **options) -> Address:
        return self.registry.get(key).address(**options)

    def get(self, key: str, **options) -> int:
        definition = self.registry.get(key)
        raw = self.values[definition.address(**options)]
        return protocol.decode_value(raw, signed=definition.signed)

    def set(self, key: str, value: int, **options) -> Address:
        definition = self.registry.get(key)
        address = definition.address(**options)
        self.values[address] = protocol.encode_value(value, signed=definition.signed)
        return address

    def reply(self, address: Address, raw: int) -> bytes:
        return Packet(protocol.CMD_REPLY, address, raw).encode()

    def handle(self, packet: Packet) -> list[bytes]:
        """Replies, then any unsolicited updates the request caused."""
        self.received.append(packet)
        definition = self.registry.for_address(packet.address)
        refuse = Packet(protocol.CMD_WRITE, packet.address, packet.payload or 0).encode()
        if packet.acknowledged or definition is None:
            return [refuse]
        if definition.key in self.silent:
            return []
        if definition.scope is Scope.RESOLUTION and definition.key in TIMING_KEYS:
            selected = self.values[self.address("image_to_adjust")]
            entry = self.resolutions.get(selected)
            if entry is None:
                return [refuse]
            if packet.is_read:
                return [self.reply(packet.address, protocol.encode_value(entry[definition.key], signed=False))]
            self.writes.append(packet)
            self.nonvolatile_writes.append(packet)
            entry[definition.key] = self._clamp(definition, packet.payload)
            return [self.reply(packet.address, entry[definition.key])]
        if packet.address not in self.values and definition.access is not Access.TRIGGER:
            return [refuse]
        if packet.is_read:
            if definition.access is Access.TRIGGER:
                return [refuse]
            return [self.reply(packet.address, self.values[packet.address])]
        self.writes.append(packet)
        if definition.access is Access.READ:
            return [refuse]
        value = protocol.decode_value(packet.payload, signed=definition.signed)
        if definition.kind in (Kind.ENUM, Kind.BOOLEAN) and definition.enum and value not in definition.enum:
            return [refuse]
        if definition.key == "image_to_adjust" and value not in self.resolutions:
            return [refuse]
        if definition.key in ("preset_store", "preset_erase", "store_settings"):
            self.nonvolatile_writes.append(packet)
        clamped = self._clamp(definition, packet.payload)
        if definition.access is Access.TRIGGER:
            return [self.reply(packet.address, clamped), *self._trigger(definition)]
        self.values[packet.address] = clamped
        return [self.reply(packet.address, clamped)]

    def _clamp(self, definition: FunctionDef, raw: int) -> int:
        value = protocol.decode_value(raw, signed=definition.signed)
        if definition.minimum is not None:
            value = max(value, definition.minimum)
        if definition.maximum is not None:
            value = min(value, definition.maximum)
        if definition.key in self.limits:
            low, high = self.limits[definition.key]
            value = min(max(value, low), high)
        return protocol.encode_value(value, signed=definition.signed)

    def _trigger(self, definition: FunctionDef) -> list[bytes]:
        if definition.key != "preset_load":
            return []
        preset = self.presets.get(self.values[self.address("preset_number")], {})
        updates = []
        for address, raw in preset.items():
            if self.values.get(address) != raw:
                self.values[address] = raw
                updates.append(self.reply(address, raw))
        return updates


class LoopbackTransport:
    """A Transport connected to a SimulatedCorio, with fault injection.

    With a FakeClock, waiting advances the clock and nothing sleeps. With the real
    monotonic clock it waits on a condition, so another thread can inject updates.
    """

    def __init__(self, device: SimulatedCorio | None = None, *, clock: Callable[[], float] | None = None,
                 faults: Faults | None = None, refuse_open: bool = False):
        self.device = device if device is not None else SimulatedCorio()
        self.clock = clock if clock is not None else time.monotonic
        self.faults = faults if faults is not None else Faults()
        self.refuse_open = refuse_open
        self.description = "simulated C2-6104A"
        self.opened = 0
        self.sent: list[bytes] = []
        self._parser = StreamParser()
        self._queue: list[tuple[float, bytes]] = []
        self._open = False
        self._peer_closed = False
        self._condition = threading.Condition()

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        from .errors import TransportError

        if self.refuse_open:
            raise TransportError("simulated connection refused")
        with self._condition:
            self._open = True
            self._peer_closed = False
            self._queue.clear()
            self._parser.reset()
            self.opened += 1

    def close(self) -> None:
        with self._condition:
            self._open = False
            self._queue.clear()
            self._condition.notify_all()

    def drop(self) -> None:
        """The device closes the connection."""
        with self._condition:
            self._peer_closed = True
            self._condition.notify_all()

    def schedule(self, data: bytes, delay: float = 0.0) -> None:
        with self._condition:
            self._queue.append((self.clock() + delay, data))
            self._queue.sort(key=lambda item: item[0])
            self._condition.notify_all()

    def front_panel(self, key: str, value: int, *, delay: float = 0.0, **options) -> Address:
        """Change a setting as the front panel would, and report it unsolicited."""
        address = self.device.set(key, value, **options)
        self.schedule(self.device.reply(address, self.device.values[address]), delay)
        return address

    def send(self, data: bytes) -> None:
        with self._condition:
            if not self._open:
                raise NotConnected("not connected")
            if self._peer_closed:
                raise ConnectionLost("connection closed by the device")
            self.sent.append(bytes(data))
            packets = [item for item in self._parser.feed(data) if isinstance(item, Packet)]
        faults = self.faults
        for packet in packets:
            if faults.disconnect_on_send:
                faults.disconnect_on_send -= 1
                if faults.apply_before_disconnect:
                    self.device.handle(packet)
                self.drop()
                raise ConnectionLost("connection lost while sending")
            if faults.refuse_next:
                faults.refuse_next -= 1
                self.device.received.append(packet)
                self.schedule(Packet(protocol.CMD_WRITE, packet.address, packet.payload or 0).encode(),
                              self.device.latency)
                continue
            responses = self.device.handle(packet)
            delay = self.device.latency + faults.delay_next
            faults.delay_next = 0.0
            for address, raw in faults.unsolicited_before_reply:
                self.schedule(self.device.reply(address, raw), self.device.latency / 2)
            faults.unsolicited_before_reply = []
            if faults.drop_replies:
                faults.drop_replies -= 1
                continue
            if faults.garbage_before_reply:
                self.schedule(faults.garbage_before_reply, delay)
                faults.garbage_before_reply = b""
            for response in responses:
                self.schedule(response, delay)

    def _wait(self, seconds: float) -> None:
        if isinstance(self.clock, FakeClock):
            self.clock.advance(seconds)
        else:
            self._condition.wait(seconds)

    def recv(self, timeout: float) -> bytes:
        deadline = self.clock() + timeout
        with self._condition:
            while True:
                if not self._open:
                    raise NotConnected("not connected")
                if self._peer_closed:
                    self._open = False
                    raise ConnectionLost("connection closed by the device")
                now = self.clock()
                if self._queue and self._queue[0][0] <= now:
                    return self._take(now)
                remaining = deadline - now
                if remaining <= 0:
                    return b""
                wait = remaining if not self._queue else min(remaining, self._queue[0][0] - now)
                self._wait(wait)

    def _take(self, now: float) -> bytes:
        data = bytearray()
        while self._queue and self._queue[0][0] <= now:
            data += self._queue.pop(0)[1]
        chunk = self.faults.chunk
        if chunk and len(data) > chunk:
            self._queue.insert(0, (now, bytes(data[chunk:])))
            data = data[:chunk]
        return bytes(data)
