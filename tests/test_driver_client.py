import logging
import threading
import time
import unittest
from unittest.mock import patch

from pycorio2.driver import protocol
from pycorio2.driver.client import Connection, CorioClient, Superseded, WatchItem
from pycorio2.driver.errors import TransportError, ValidationError
from pycorio2.driver.registry import REGISTRY
from pycorio2.driver.session import Identity, Outcome, ReadStatus, WritePolicy
from pycorio2.driver.simulator import LoopbackTransport, SimulatedCorio
from pycorio2.driver.state import FieldStatus


def wait_for(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


class Bench:
    """A client on real threads against one simulated device, with fast timings."""

    def __init__(self, policy=WritePolicy(enabled=True), factory=None, **options):
        self.device = SimulatedCorio(latency=0.002)
        self.transports = []
        settings = dict(timeout=0.15, quiet=0.05, poll_interval=0.2, reconnect_min=0.05, reconnect_max=0.2)
        settings.update(options)
        self.client = CorioClient(factory or self.factory, policy=policy, **settings)

    def factory(self):
        transport = LoopbackTransport(self.device)
        self.transports.append(transport)
        return transport

    @property
    def transport(self):
        return self.transports[-1]

    def online(self, generation=1):
        return wait_for(lambda: self.client.snapshot().online and self.client.snapshot().generation >= generation)

    def writes(self):
        return [packet for packet in self.device.received if not packet.is_read]


class ClientTests(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_close_resolves_a_concurrent_submission(self):
        client = CorioClient(lambda: None)
        client._set(connection=Connection.ONLINE)
        enqueue_started = threading.Event()
        release_enqueue = threading.Event()
        close_started = threading.Event()
        closed = threading.Event()
        futures = []
        original_put = client._queue.put_nowait

        def paused_put(operation):
            enqueue_started.set()
            release_enqueue.wait(5)
            original_put(operation)

        def close():
            close_started.set()
            client.close()
            closed.set()

        submitter = threading.Thread(target=lambda: futures.append(client.read("h_shift")))
        closer = threading.Thread(target=close)
        with patch.object(client._queue, "put_nowait", side_effect=paused_put):
            submitter.start()
            try:
                self.assertTrue(enqueue_started.wait(5))
                closer.start()
                self.assertTrue(close_started.wait(5))
                closed.wait(0.2)
            finally:
                release_enqueue.set()
                submitter.join(5)
                if closer.ident is not None:
                    closer.join(5)
        self.assertTrue(closed.is_set())
        self.assertEqual(futures[0].result(timeout=1).status, ReadStatus.NOT_SENT)
        self.assertEqual(client.snapshot().queued, 0)

    def test_polling_recovers_a_responsive_register_without_retrying_silent_ones(self):
        bench = self.bench(watch=(WatchItem("h_shift"), WatchItem("fan_speed")))
        bench.client.start()
        self.assertTrue(bench.online())
        shift = bench.device.address("h_shift")
        fan = bench.device.address("fan_speed")
        self.assertTrue(wait_for(lambda: sum(packet.address == shift for packet in bench.device.received) >= 3))
        self.assertEqual(sum(packet.address == fan for packet in bench.device.received), 1)
        bench.transport.faults.drop_replies = 1
        self.assertTrue(bench.online(generation=2))
        self.assertEqual(bench.client.snapshot().value("h_shift"), 72)

    def bench(self, **options):
        bench = Bench(**options)
        self.addCleanup(bench.client.close)
        return bench

    def test_starts_synchronizes_read_only(self):
        bench = self.bench()
        self.assertEqual(bench.client.snapshot().connection, Connection.STOPPED)
        bench.client.start()
        self.assertTrue(bench.online())
        snapshot = bench.client.snapshot()
        self.assertTrue(snapshot.synchronized)
        self.assertEqual(snapshot.value("output_resolution"), 5)
        self.assertEqual(snapshot.value("window_source"), 0x11)
        self.assertEqual(snapshot.value("aspect_correct", source=0x11), 0)
        self.assertEqual(snapshot.value("firmware_version"), 0x23A)
        self.assertEqual(bench.writes(), [])

    def test_front_panel_change_appears_in_the_snapshot(self):
        bench = self.bench()
        bench.client.start()
        self.assertTrue(bench.online())
        bench.transport.front_panel("h_shift", 90)
        self.assertTrue(wait_for(lambda: bench.client.snapshot().value("h_shift") == 90))
        self.assertEqual(bench.writes(), [])

    def test_polling_keeps_fields_fresh_and_follows_the_source(self):
        bench = self.bench()
        bench.client.start()
        self.assertTrue(bench.online())
        bench.device.set("window_source", 0x12)  # Changed without a report.
        self.assertTrue(wait_for(lambda: bench.client.snapshot().value("window_source") == 0x12))
        self.assertTrue(wait_for(lambda: bench.client.snapshot().field(
            "aspect_correct", source=0x12).status is FieldStatus.KNOWN, timeout=10))

    def test_verified_write_through_the_queue(self):
        bench = self.bench()
        bench.client.start()
        self.assertTrue(bench.online())
        result = bench.client.write("h_shift", 82).result(5)
        self.assertIs(result.outcome, Outcome.CONFIRMED)
        self.assertEqual(bench.client.snapshot().value("h_shift"), 82)
        self.assertEqual(bench.client.snapshot().last.result, result)

    def test_writes_refused_by_policy_are_never_queued(self):
        bench = self.bench(policy=WritePolicy())
        bench.client.start()
        self.assertTrue(bench.online())
        result = bench.client.write("h_shift", 82).result(1)
        self.assertIs(result.outcome, Outcome.NOT_SENT)
        self.assertEqual(bench.writes(), [])

    def test_requests_while_offline_are_not_sent_and_not_replayed(self):
        bench = self.bench()
        read = bench.client.read("h_shift").result(1)
        write = bench.client.write("h_shift", 82).result(1)
        self.assertIs(read.status, ReadStatus.NOT_SENT)
        self.assertIs(write.outcome, Outcome.NOT_SENT)
        with self.assertRaises(Superseded):
            bench.client.submit("custom", lambda session: None).result(1)
        bench.client.start()
        self.assertTrue(bench.online())
        time.sleep(0.3)
        self.assertEqual(bench.writes(), [])

    def test_reconnect_after_loss_is_a_new_generation_without_replay(self):
        bench = self.bench()
        bench.client.start()
        self.assertTrue(bench.online())
        bench.transport.faults.disconnect_on_send = 1
        result = bench.client.write("h_shift", 82).result(5)
        self.assertIs(result.outcome, Outcome.UNKNOWN)
        self.assertTrue(bench.online(generation=2))
        time.sleep(0.3)
        self.assertEqual(len(bench.writes()), 1)
        self.assertEqual(bench.client.snapshot().generation, 2)
        self.assertEqual(bench.client.snapshot().value("h_shift"), 82)

    def test_silent_device_goes_offline(self):
        bench = self.bench()
        bench.client.start()
        self.assertTrue(bench.online())
        bench.transport.faults.drop_replies = 1000
        self.assertTrue(wait_for(lambda: bench.client.snapshot().connection is not Connection.ONLINE, timeout=10))
        bench.transport.faults.drop_replies = 0
        snapshot = bench.client.snapshot()
        self.assertNotEqual(snapshot.field("output_resolution").status, FieldStatus.KNOWN)

    def test_connection_failure_retries_with_backoff(self):
        attempts = []

        def factory():
            attempts.append(time.monotonic())
            if len(attempts) < 3:
                return LoopbackTransport(SimulatedCorio(), refuse_open=True)
            return LoopbackTransport(SimulatedCorio(latency=0.002))

        bench = self.bench(factory=factory)
        bench.client.start()
        self.assertTrue(bench.online())
        self.assertEqual(len(attempts), 3)

    def test_worker_errors_are_contained(self):
        calls = []

        def factory():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("unexpected")
            return LoopbackTransport(SimulatedCorio(latency=0.002))

        bench = self.bench(factory=factory)
        bench.client.start()
        self.assertTrue(bench.online())
        bench.client.submit("boom", lambda session: (_ for _ in ()).throw(RuntimeError("bad")))
        self.assertTrue(bench.online(generation=2))

    def test_close_stops_the_worker(self):
        bench = self.bench()
        bench.client.start()
        self.assertTrue(bench.online())
        bench.client.close()
        self.assertIs(bench.client.snapshot().connection, Connection.STOPPED)
        self.assertFalse(any(thread.name == "pycorio2-corio" for thread in threading.enumerate()))
        self.assertIs(bench.client.read("h_shift").result(1).status, ReadStatus.NOT_SENT)
        self.assertFalse(bench.transport.is_open)

    def test_close_without_start(self):
        CorioClient(lambda: (_ for _ in ()).throw(TransportError("never"))).close()

    def test_deferred_fields_are_read_after_going_online(self):
        bench = self.bench(watch=(WatchItem("firmware_version"), WatchItem("air_temperature", deferred=True)))
        order = []
        original = bench.factory

        def factory():
            transport = original()
            send = transport.send

            def recorded(data):
                order.append((bench.client.snapshot().online, data))
                return send(data)
            transport.send = recorded
            return transport
        bench.client._factory = factory
        bench.client.start()
        self.assertTrue(bench.online())
        self.assertTrue(wait_for(lambda: bench.client.snapshot().value("air_temperature") == 29))
        request = protocol.read_request(REGISTRY.get("air_temperature").address()).encode()
        reads = [online for online, data in order if data == request]
        self.assertTrue(reads)
        self.assertTrue(all(reads))      # never read while synchronizing

    def test_audible_reads_are_not_polled_unless_allowed(self):
        watch = (WatchItem("fan1_status"),)
        with self.assertRaisesRegex(ValidationError, "beep"):
            CorioClient(lambda: None, watch=watch)
        CorioClient(lambda: None, watch=watch, allow_audible_reads=True)

    def test_a_client_refuses_to_write_to_the_wrong_unit(self):
        bench = Bench(expected_identity=Identity(product_type=1))
        self.addCleanup(bench.client.close)
        bench.client.start()
        self.assertTrue(bench.online())
        self.assertIs(bench.client.write("h_shift", 80).result(5).outcome, Outcome.NOT_SENT)
        self.assertEqual(bench.writes(), [])
        self.assertTrue(bench.client.snapshot().online)

    def test_unknown_watch_key_is_refused(self):
        with self.assertRaises(KeyError):
            CorioClient(lambda: None, watch=(WatchItem("nonsense"),))

    def test_snapshot_reads_stale_after_loss(self):
        bench = self.bench(reconnect_min=1.0, reconnect_max=1.0)
        bench.client.start()
        self.assertTrue(bench.online())
        bench.transport.drop()
        self.assertTrue(wait_for(lambda: bench.client.snapshot().connection is Connection.OFFLINE))
        state = bench.client.snapshot().field("output_resolution")
        self.assertIs(state.status, FieldStatus.STALE)
        self.assertEqual(state.value, 5)
        self.assertIsNone(bench.client.snapshot().value("output_resolution"))


if __name__ == "__main__":
    unittest.main()
