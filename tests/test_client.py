import socket
import threading
import time
import unittest

from pycorio2 import (Address, ConnectionLost, Corio2, FIELDS, Flag, Packet,
                      Rejected, RequestTimeout, SourceAspect, UnsupportedOperation,
                      UnstableSnapshot, WriteUncertain, decode)
from pycorio2.fields import CONTEXT_FIELDS, GEOMETRY_FIELDS, IDENTITY_FIELDS


def fake_values():
    fields = {
        "product_id": 118, "board_id": 94, "firmware": 570,
        "power_cycles": 65, "hours_in_use": 90783, "board_temperature": 36,
        "air_temperature": 31, "fan_speed": 6216, "resolution_count": 68,
        "firmware_updates": 3, "output_resolution_id": 5, "output_type": 1,
        "output_enabled": 1, "window_source": 0x11, "input_resolution_id": 10,
        "window_enabled": 1, "aspect_mode": 1, "aspect_change": 0,
        "horizontal_shift": 72, "vertical_shift": 4, "shrink_enable": 0,
        "horizontal_shrink": 89, "vertical_shrink": 96, "horizontal_zoom": 100,
        "vertical_zoom": 100, "smoothing": 0, "source_aspect": 0,
    }
    return {FIELDS[name].address(0x11): value for name, value in fields.items()}


class FakeCorio:
    def __init__(self, hook=None):
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.listener.settimeout(1)
        self.port = self.listener.getsockname()[1]
        self.values = fake_values()
        self.requests = []
        self.hook = hook
        self.conn = None
        self.ready = threading.Event()
        self.error = None
        self._send_lock = threading.Lock()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def send(self, data: bytes):
        with self._send_lock:
            self.conn.sendall(data)

    def event(self, address, value):
        self.values[address] = value
        self.send(Packet(Flag.VALUE, address, value).encode())

    def run(self):
        try:
            self.conn, _ = self.listener.accept()
            self.ready.set()
            with self.conn:
                buffer = b""
                while True:
                    chunk = self.conn.recv(4096)
                    if not chunk:
                        break
                    buffer += chunk
                    while b"\r" in buffer:
                        msg, buffer = buffer.split(b"\r", 1)
                        packet = decode(msg + b"\r")
                        self.requests.append(packet)
                        if self.hook and self.hook(self, packet):
                            continue
                        if packet.flag == Flag.WRITE:
                            self.values[packet.address] = packet.value
                        if packet.address not in self.values:
                            self.send(packet.encode())
                        else:
                            self.send(Packet(Flag.VALUE, packet.address,
                                             self.values[packet.address]).encode())
        except (ConnectionResetError, BrokenPipeError, OSError):
            pass
        except BaseException as exc:
            self.error = exc

    def close(self):
        if self.conn:
            try:
                self.conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.listener.close()
        self.thread.join(1)
        if self.error:
            raise self.error


class ClientTests(unittest.TestCase):
    def connect(self, hook=None, **options):
        server = FakeCorio(hook)
        self.addCleanup(server.close)
        defaults = {"timeout": 0.35, "command_gap": 0}
        defaults.update(options)
        client = Corio2.tcp("127.0.0.1", server.port, **defaults)
        self.addCleanup(client.close)
        self.assertTrue(server.ready.wait(1))
        return client, server

    def wait(self, predicate):
        until = time.monotonic() + 1
        while not predicate():
            if time.monotonic() >= until:
                self.fail("Timed out waiting for condition")
            time.sleep(0.005)

    def test_identity_diagnostics(self):
        c, server = self.connect()
        self.assertEqual(c.identity(), {"product_id": 118, "board_id": 94, "firmware": 570})
        self.assertEqual(c.diagnostics()["hours_in_use"], 90783)
        self.assertTrue(all(p.flag == Flag.READ for p in server.requests))

    def test_idle_panel_update(self):
        c, server = self.connect()
        address = Address(0xAD)
        server.event(address, 73)
        self.wait(lambda: c.cached(address) is not None)
        self.assertEqual(c.cached(address).raw_value, 73)
        observations, dropped = c.drain_updates()
        self.assertEqual([o.raw_value for o in observations], [73])
        self.assertEqual(dropped, 0)
        c.close()
        self.assertIsNone(c.cached(address))

    def test_fragment_event_and_bad_checksum(self):
        def hook(s, p):
            reply = Packet(Flag.VALUE, p.address, 570).encode()
            s.send(b"F44004100AD00004900\r" +
                   Packet(Flag.VALUE, Address(0xAD), 74).encode() + reply[:6])
            s.send(reply[6:])
            return True
        c, _ = self.connect(hook)
        self.assertEqual(c.read("firmware"), 570)
        self.assertEqual(c.invalid_frames, 1)
        self.assertEqual(c.cached(Address(0xAD)).raw_value, 74)

    def test_timeout_retires_session(self):
        c, s = self.connect(lambda *_: True, timeout=0.08)
        with self.assertRaises(RequestTimeout):
            c.read("firmware")
        self.assertFalse(c.connected)
        with self.assertRaises(ConnectionLost):
            c.read("firmware")
        self.assertEqual(len(s.requests), 1)

    def test_rejected_echo(self):
        c, _ = self.connect()
        with self.assertRaises(Rejected):
            c.read_raw(Address(0x3FF))
        self.assertEqual(c.read("firmware"), 570)

    def test_reads_that_make_the_unit_beep_are_refused_unsent(self):
        c, s = self.connect()
        for address in (Address(0x271), Address(0x27F), Address(0x27F, channel=0x11)):
            with self.subTest(address=address), self.assertRaisesRegex(UnsupportedOperation, "beep"):
                c.read_raw(address)
        self.assertEqual(s.requests, [])
        with self.assertRaises(Rejected):  # Allowed on purpose: sent, and this fake refuses it.
            c.read_raw(Address(0x271), allow_audible=True)
        self.assertEqual(len(s.requests), 1)

    def test_disconnect(self):
        c, s = self.connect()
        s.conn.shutdown(socket.SHUT_RDWR)
        self.wait(lambda: not c.connected)
        with self.assertRaises(ConnectionLost):
            c.read("firmware")

    def test_default_read_only(self):
        c, s = self.connect()
        with self.assertRaises(UnsupportedOperation):
            c.set_horizontal_shift(82)
        self.assertEqual(s.requests, [])

    def test_verified_write_and_source_address(self):
        c, s = self.connect(allow_writes=True)
        c.set_horizontal_shift(-16)
        self.assertEqual(c.read("horizontal_shift"), -16)
        c.set_source_aspect(SourceAspect.ASPECT)
        self.assertEqual(c.read("source_aspect"), 1)
        writes = [p for p in s.requests if p.flag == Flag.WRITE]
        self.assertEqual(writes, [Packet(Flag.WRITE, Address(0xAD), 0xFFFFF0),
                                  Packet(Flag.WRITE, Address(0x240, channel=0x11), 1)])

    def test_write_no_repeat_if_no_ack(self):
        def hook(s, p):
            if p.flag == Flag.WRITE:
                s.values[p.address] = p.value
                return True
            return False
        c, s = self.connect(hook, timeout=0.08, allow_writes=True)
        with self.assertRaises(WriteUncertain):
            c.set_horizontal_shift(82)
        self.assertFalse(c.connected)
        self.assertEqual(len([p for p in s.requests if p.flag == Flag.WRITE]), 1)

    def test_write_readback_mismatch(self):
        def hook(s, p):
            if p.flag == Flag.WRITE:
                s.send(Packet(Flag.VALUE, p.address, p.value).encode())
                return True
            return False
        c, s = self.connect(hook, allow_writes=True)
        with self.assertRaises(WriteUncertain):
            c.set_horizontal_shift(82)
        self.assertEqual(c.read("horizontal_shift"), 72)
        self.assertEqual(len([p for p in s.requests if p.flag == Flag.WRITE]), 1)

    def test_unverified_identity_blocks_write(self):
        c, s = self.connect(allow_writes=True)
        s.values[Address(0xD2)] = 999
        with self.assertRaises(UnsupportedOperation):
            c.set_horizontal_shift(82)
        self.assertFalse(any(p.flag == Flag.WRITE for p in s.requests))

    def test_capture(self):
        c, s = self.connect()
        profile = c.capture("Stardew Valley")
        self.assertEqual(profile["name"], "Stardew Valley")
        self.assertEqual(profile["geometry"]["horizontal_shrink"], 89)
        self.assertEqual(profile["geometry"]["shrink_enable"], 0)
        self.assertEqual(profile["geometry"]["source_aspect"], 0)
        self.assertFalse(profile["timing_identity_verified"])
        self.assertEqual(set(profile["geometry"]), set(GEOMETRY_FIELDS))
        self.assertEqual(set(profile["context"]), set(CONTEXT_FIELDS))
        self.assertEqual(set(profile["identity"]), set(IDENTITY_FIELDS))
        self.assertTrue(all(p.flag == Flag.READ for p in s.requests))

    def test_capture_detects_geometry_change(self):
        count = 0
        def hook(s, p):
            nonlocal count
            if p.address == Address(0xAD):
                count += 1
                s.values[p.address] = 72 + count
            return False
        c, _ = self.connect(hook)
        with self.assertRaises(UnstableSnapshot):
            c.capture("unstable")

    def test_concurrent_requests(self):
        c, s = self.connect()
        results = []
        threads = [threading.Thread(target=lambda name=n: results.append(c.read(name)))
                   for n in ("firmware", "product_id", "hours_in_use", "horizontal_shift")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(1)
        self.assertCountEqual(results, [570, 118, 90783, 72])
        self.assertEqual(len(s.requests), 4)

    def test_same_address_event_is_ambiguous(self):
        # The first matching value is intentionally indistinguishable on wire.
        def hook(s, p):
            s.send(Packet(Flag.VALUE, p.address, 73).encode() +
                   Packet(Flag.VALUE, p.address, 72).encode())
            return True
        c, _ = self.connect(hook)
        self.assertEqual(c.read("horizontal_shift"), 73)
        self.wait(lambda: c.cached(Address(0xAD)).raw_value == 72)

    def test_bounded_update_queue(self):
        c, s = self.connect()
        a = Address(0xAD)
        s.send(b"".join(Packet(Flag.VALUE, a, i).encode() for i in range(300)))
        self.wait(lambda: c.cached(a) is not None and c.cached(a).raw_value == 299)
        observations, dropped = c.drain_updates()
        self.assertEqual(len(observations), 256)
        self.assertEqual(dropped, 44)
        self.assertEqual(observations[0].raw_value, 44)

    def test_close_wakes_pending_request(self):
        c, s = self.connect(lambda *_: True, timeout=1)
        errors = []
        def work():
            try:
                c.read("firmware")
            except ConnectionLost as exc:
                errors.append(exc)
        thread = threading.Thread(target=work)
        thread.start()
        self.wait(lambda: len(s.requests) == 1)
        c.close()
        thread.join(0.5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)

    def test_clamped_write_is_uncertain(self):
        def hook(s, p):
            if p.flag == Flag.WRITE:
                s.values[p.address] = 80
                s.send(Packet(Flag.VALUE, p.address, 80).encode())
                return True
            return False
        c, s = self.connect(hook, timeout=0.08, allow_writes=True)
        with self.assertRaises(WriteUncertain):
            c.set_horizontal_shift(82)
        self.assertEqual(s.values[Address(0xAD)], 80)
        self.assertFalse(c.connected)
        self.assertEqual(len([p for p in s.requests if p.flag == Flag.WRITE]), 1)

    def test_write_blocked_on_unsupported_source(self):
        c, s = self.connect(allow_writes=True)
        s.values[Address(0x082)] = 0x10
        with self.assertRaises(UnsupportedOperation):
            c.set_source_aspect(SourceAspect.ASPECT)
        self.assertFalse(any(p.flag == Flag.WRITE for p in s.requests))

    def test_experimental_geometry_requires_both_flags(self):
        for options in ({}, {"allow_writes": True}, {"allow_experimental_geometry": True}):
            with self.subTest(options=options):
                c, s = self.connect(**options)
                with self.assertRaises(UnsupportedOperation):
                    c.set_geometry("vertical_shift", 10)
                self.assertEqual(s.requests, [])

    def test_experimental_geometry_ranges_and_addressing(self):
        c, s = self.connect(allow_writes=True, allow_experimental_geometry=True)
        cases = [
            ("vertical_shift", -7, 0x0AE, 0xFFFFF9),
            ("horizontal_zoom", 132, 0x103, 132),
            ("vertical_zoom", 127, 0x105, 127),
            ("horizontal_shrink", 92, 0x104, 92),
            ("vertical_shrink", 95, 0x106, 95),
            ("smoothing", 3, 0x0A1, 3),
        ]
        for name, value, function, raw in cases:
            with self.subTest(name=name):
                c.set_geometry(name, value)
                self.assertEqual(c.read(name), value)
                self.assertEqual([p for p in s.requests if p.flag == Flag.WRITE][-1],
                                 Packet(Flag.WRITE, Address(function), raw))
        before = len(s.requests)
        for name, value in [("horizontal_zoom", 99), ("vertical_zoom", 1001),
                            ("horizontal_shrink", 9), ("vertical_shrink", 101),
                            ("smoothing", 4), ("vertical_shift", True)]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                c.set_geometry(name, value)
        for name in ("aspect_mode", "output_resolution_id", "freeze"):
            with self.subTest(name=name), self.assertRaises(UnsupportedOperation):
                c.set_geometry(name, 1)
        self.assertEqual(len(s.requests), before)

    def test_no_op_geometry_write_and_stale_precondition(self):
        c, s = self.connect(allow_writes=True, allow_experimental_geometry=True)
        c.set_geometry("vertical_shift", 4)
        with self.assertRaises(UnstableSnapshot):
            c.set_geometry("vertical_shift", 8, expected_current=5)
        with self.assertRaises(UnstableSnapshot):
            c.set_geometry("vertical_shift", 8, expected_context={})
        self.assertFalse(any(p.flag == Flag.WRITE for p in s.requests))

    def test_bench_requires_two_confirmations(self):
        from pycorio2.bench import geometry_bench
        c, s = self.connect(allow_writes=True, allow_experimental_geometry=True)
        answers = iter(["TEST", "yes", "RESTORE"])
        result = geometry_bench(c, "vertical_shift", delta=3,
                                prompt=lambda _: next(answers), report=lambda _: None)
        self.assertEqual(result["status"], "restored")
        self.assertEqual(result["original"], 4)
        self.assertEqual(result["tested"], 7)
        self.assertTrue(result["captured_state_restored"])
        writes = [p for p in s.requests if p.flag == Flag.WRITE]
        self.assertEqual(writes, [Packet(Flag.WRITE, Address(0xAE), 7),
                                  Packet(Flag.WRITE, Address(0xAE), 4)])

    def test_bench_cancellation_sends_no_write(self):
        from pycorio2.bench import geometry_bench
        c, s = self.connect(allow_writes=True, allow_experimental_geometry=True)
        result = geometry_bench(c, "vertical_shift", delta=3,
                                prompt=lambda _: "CANCEL", report=lambda _: None)
        self.assertEqual(result["status"], "cancelled")
        self.assertFalse(any(p.flag == Flag.WRITE for p in s.requests))

    def test_bench_declined_restore_does_not_replay(self):
        from pycorio2.bench import geometry_bench
        c, s = self.connect(allow_writes=True, allow_experimental_geometry=True)
        responses = iter(["TEST", "no", "CANCEL"])
        result = geometry_bench(c, "vertical_shift", delta=3,
                                prompt=lambda _: next(responses), report=lambda _: None)
        self.assertEqual(result["status"], "restore_declined")
        self.assertEqual(len([p for p in s.requests if p.flag == Flag.WRITE]), 1)

    def test_bench_detects_side_effect_and_stops(self):
        from pycorio2.bench import geometry_bench
        def hook(s, packet):
            if packet.flag == Flag.WRITE:
                s.values[Address(0xAD)] = 73
            return False
        c, s = self.connect(hook, allow_writes=True, allow_experimental_geometry=True)
        with self.assertRaises(UnstableSnapshot):
            geometry_bench(c, "vertical_shift", delta=3,
                           prompt=lambda _: "TEST", report=lambda _: None)
        self.assertEqual(len([p for p in s.requests if p.flag == Flag.WRITE]), 1)

    def test_bench_prewrite_drift_blocks_all_writes(self):
        from pycorio2.bench import geometry_bench
        c, s = self.connect(allow_writes=True, allow_experimental_geometry=True)
        def confirm(_):
            s.values[Address(0xAD)] = 73
            return "TEST"
        with self.assertRaises(UnstableSnapshot):
            geometry_bench(c, "vertical_shift", delta=3,
                           prompt=confirm, report=lambda _: None)
        self.assertFalse(any(p.flag == Flag.WRITE for p in s.requests))

    def test_shrink_dependency_success_and_restoration(self):
        from pycorio2.bench import shrink_dependency_bench
        c, s = self.connect(allow_writes=True, allow_experimental_geometry=True)
        s.values[Address(0x104)] = 100
        s.values[Address(0x106)] = 100
        answers = iter(["TEST", "yes", "RESTORE"])
        result = shrink_dependency_bench(c, prompt=lambda _: next(answers), report=lambda _: None)
        self.assertEqual(result["status"], "restored")
        self.assertTrue(result["captured_state_restored"])
        self.assertEqual(result["visual_effect"], "yes")
        self.assertEqual([p for p in s.requests if p.flag == Flag.WRITE], [
            Packet(Flag.WRITE, Address(0x18E), 1),
            Packet(Flag.WRITE, Address(0x104), 80),
            Packet(Flag.WRITE, Address(0x104), 100),
            Packet(Flag.WRITE, Address(0x18E), 0),
        ])

    def test_shrink_dependency_wrong_baseline_rejected(self):
        from pycorio2.bench import shrink_dependency_bench
        c, s = self.connect(allow_writes=True, allow_experimental_geometry=True)
        with self.assertRaises(ValueError):
            shrink_dependency_bench(c, prompt=lambda _: "TEST", report=lambda _: None)
        self.assertFalse(any(p.flag == Flag.WRITE for p in s.requests))

    def test_shrink_dependency_cancel(self):
        from pycorio2.bench import shrink_dependency_bench
        c, s = self.connect(allow_writes=True, allow_experimental_geometry=True)
        s.values[Address(0x104)] = 100
        s.values[Address(0x106)] = 100
        result = shrink_dependency_bench(c, prompt=lambda _: "CANCEL", report=lambda _: None)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["writes_attempted"], 0)
        self.assertFalse(any(p.flag == Flag.WRITE for p in s.requests))

    def test_shrink_dependency_enable_side_effect_blocks_shrink(self):
        from pycorio2.bench import shrink_dependency_bench
        def hook(s, packet):
            if packet.flag == Flag.WRITE and packet.address == Address(0x18E):
                s.values[Address(0x106)] = 50
            return False
        c, s = self.connect(hook, allow_writes=True, allow_experimental_geometry=True)
        s.values[Address(0x104)] = 100
        s.values[Address(0x106)] = 100
        with self.assertRaises(UnstableSnapshot):
            shrink_dependency_bench(c, prompt=lambda _: "TEST", report=lambda _: None)
        self.assertEqual([p for p in s.requests if p.flag == Flag.WRITE],
                         [Packet(Flag.WRITE, Address(0x18E), 1)])

    def test_shrink_dependency_no_visual_effect_restores_but_reports_no(self):
        from pycorio2.bench import shrink_dependency_bench
        c, s = self.connect(allow_writes=True, allow_experimental_geometry=True)
        s.values[Address(0x104)] = 100
        s.values[Address(0x106)] = 100
        answers = iter(["TEST", "no", "RESTORE"])
        result = shrink_dependency_bench(c, prompt=lambda _: next(answers), report=lambda _: None)
        self.assertEqual(result["visual_effect"], "no")
        self.assertTrue(result["readback_verified"])
        self.assertTrue(result["captured_state_restored"])

    def test_shrink_dependency_restore_declined(self):
        from pycorio2.bench import shrink_dependency_bench
        c, s = self.connect(allow_writes=True, allow_experimental_geometry=True)
        s.values[Address(0x104)] = 100
        s.values[Address(0x106)] = 100
        answers = iter(["TEST", "yes", "CANCEL"])
        result = shrink_dependency_bench(c, prompt=lambda _: next(answers), report=lambda _: None)
        self.assertEqual(result["status"], "restore_declined")
        self.assertFalse(result["captured_state_restored"])
        self.assertEqual(len([p for p in s.requests if p.flag == Flag.WRITE]), 2)

    def test_shrink_dependency_uncertain_restore_never_disables_automatically(self):
        from pycorio2.bench import shrink_dependency_bench
        def hook(s, packet):
            if (packet.flag == Flag.WRITE and packet.address == Address(0x104)
                    and packet.value == 100):
                return True
            return False
        c, s = self.connect(hook, timeout=0.08, allow_writes=True,
                            allow_experimental_geometry=True)
        s.values[Address(0x104)] = 100
        s.values[Address(0x106)] = 100
        answers = iter(["TEST", "yes", "RESTORE"])
        with self.assertRaises(WriteUncertain):
            shrink_dependency_bench(c, prompt=lambda _: next(answers), report=lambda _: None)
        self.assertEqual([p for p in s.requests if p.flag == Flag.WRITE], [
            Packet(Flag.WRITE, Address(0x18E), 1),
            Packet(Flag.WRITE, Address(0x104), 80),
            Packet(Flag.WRITE, Address(0x104), 100),
        ])
