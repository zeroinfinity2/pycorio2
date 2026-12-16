from copy import deepcopy
import socket
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pycorio2 import (
    ConnectionLost, ConnectionState, Corio2, FIELDS, Flag, Packet, ProfileStore,
    ReconnectingCorio2, WriteUncertain, apply_profile,
)
from pycorio2.protocol import FrameDecoder
from test_client import fake_values


class ReconnectingPeer:
    """Loopback CORIO2 peer which retains device values across sockets."""

    def __init__(self, hook=None):
        self.values = fake_values()
        self.sessions = []
        self.hook = hook
        self._stopped = threading.Event()
        self._listener = socket.socket()
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen()
        self._listener.settimeout(0.05)
        self.port = self._listener.getsockname()[1]
        self.conn = None
        self.error = None
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        try:
            while not self._stopped.is_set():
                try:
                    conn, _ = self._listener.accept()
                except TimeoutError:
                    continue
                with conn:
                    self.conn = conn
                    requests = []
                    self.sessions.append(requests)
                    self._serve_session(conn, requests)
        except OSError as exc:
            if not self._stopped.is_set():
                self.error = exc
        except Exception as exc:
            self.error = exc

    def _serve_session(self, conn, requests):
        decoder = FrameDecoder()
        try:
            while chunk := conn.recv(4096):
                for packet in decoder.feed(chunk):
                    requests.append(packet)
                    if packet.flag == Flag.WRITE:
                        self.values[packet.address] = packet.value
                    if self.hook and self.hook(self, conn, packet):
                        continue
                    reply = packet
                    if packet.address in self.values:
                        reply = Packet(Flag.VALUE, packet.address, self.values[packet.address])
                    conn.sendall(reply.encode())
        except OSError:
            pass  # a session can end independently of the listener

    def event(self, address, value):
        self.values[address] = value
        self.conn.sendall(Packet(Flag.VALUE, address, value).encode())

    def disconnect(self):
        self.conn.shutdown(socket.SHUT_RDWR)

    def close(self):
        self._stopped.set()
        self._listener.close()
        if self.conn is not None:
            try:
                self.disconnect()
            except OSError:
                pass
        self._thread.join(2)
        if self._thread.is_alive():
            raise RuntimeError("Loopback peer did not stop")
        if self.error is not None:
            raise self.error


class ReconnectionTests(unittest.TestCase):
    def peer(self, hook=None):
        peer = ReconnectingPeer(hook)
        self.addCleanup(peer.close)
        return peer

    def connect(self, peer, **options):
        defaults = dict(timeout=0.3, command_gap=0, heartbeat_interval=2,
                        initial_backoff=0.05, max_backoff=0.2)
        connection = ReconnectingCorio2("127.0.0.1", peer.port, **(defaults | options))
        self.addCleanup(connection.close)
        return connection

    def wait(self, check):
        deadline = time.monotonic() + 4
        while not (result := check()):
            if time.monotonic() >= deadline:
                self.fail("Timed out waiting for simulated connection")
            time.sleep(0.005)
        return result

    def ready(self, connection, generation):
        def check():
            status = connection.status
            if status.state is ConnectionState.READY and status.generation == generation:
                return status
            return None
        return self.wait(check)

    def test_eof_refreshes_snapshot_and_discards_old_updates(self):
        shift = FIELDS["horizontal_shift"].address()
        temperature = FIELDS["air_temperature"].address()
        source = FIELDS["window_source"].address()
        peer = self.peer()
        connection = self.connect(peer, initial_backoff=0.15)
        first = self.ready(connection, 1)
        self.assertEqual(first.snapshot.identity["firmware"], 570)
        self.assertEqual(first.snapshot.geometry["horizontal_shift"], 72)
        with self.assertRaises(TypeError):
            first.snapshot.context["window_source"] = 0
        connection.drain_updates()
        peer.event(temperature, 29)
        observed = self.wait(lambda: connection.drain_updates()[1])
        self.assertEqual([(item.address, item.raw_value) for item in observed], [(temperature, 29)])
        peer.event(temperature, 30)
        peer.values[shift] = 80
        peer.values[source] = 0x12
        peer.values[FIELDS["source_aspect"].address(0x12)] = 1
        peer.disconnect()

        self.wait(lambda: connection.status.state is ConnectionState.BACKOFF)
        self.assertIsNone(connection.status.snapshot)
        self.assertEqual(connection.drain_updates(), (None, [], 0))
        second = self.ready(connection, 2)
        self.assertGreater(second.snapshot.synchronized_at, first.snapshot.synchronized_at)
        self.assertEqual(second.snapshot.geometry["horizontal_shift"], 80)
        self.assertEqual(second.snapshot.context["window_source"], 0x12)
        self.assertEqual(second.snapshot.geometry["source_aspect"], 1)
        generation, updates, dropped = connection.drain_updates()
        self.assertEqual((generation, dropped), (2, 0))
        self.assertTrue(updates)
        self.assertNotIn(temperature, [item.address for item in updates])
        stale = Mock()
        with self.assertRaises(ConnectionLost):
            connection.run(stale, generation=first.generation)
        stale.assert_not_called()

    def test_never_exposes_a_socket_while_synchronizing(self):
        release = threading.Event()

        def hold_first_read(peer, conn, packet):
            if len(peer.sessions[0]) == 1:
                release.wait(2)
            return False

        peer = self.peer(hold_first_read)
        connection = self.connect(peer, timeout=1)
        self.addCleanup(release.set)
        self.wait(lambda: peer.sessions and peer.sessions[0])
        self.assertEqual(connection.status.state, ConnectionState.SYNCHRONIZING)
        self.assertIsNone(connection.status.snapshot)
        self.assertEqual(connection.drain_updates(), (None, [], 0))
        pending = Mock()
        with self.assertRaises(ConnectionLost):
            connection.run(pending, generation=0)
        pending.assert_not_called()
        release.set()
        self.ready(connection, 1)

    def test_recovers_when_an_idle_peer_stops_responding(self):
        ready = threading.Event()
        heartbeat = threading.Event()
        firmware = FIELDS["firmware"].address()

        def stall_heartbeat(peer, conn, packet):
            if len(peer.sessions) == 1 and ready.is_set() and packet.address == firmware:
                heartbeat.set()
                return True
            return False

        peer = self.peer(stall_heartbeat)
        connection = self.connect(peer, heartbeat_interval=0.05)
        first = self.ready(connection, 1)
        ready.set()
        self.assertTrue(heartbeat.wait(2))
        second = self.ready(connection, 2)
        self.assertEqual(second.snapshot.identity, first.snapshot.identity)
        self.assertTrue(all(packet.flag == Flag.READ for session in peer.sessions for packet in session))

    def test_retries_with_capped_backoff_and_resets_after_ready(self):
        peer = self.peer()
        tcp = Corio2.tcp
        attempts = []
        retry_deadlines = []
        fail_attempts = {1, 2, 3, 4, 6}
        publish = ReconnectingCorio2._publish

        def connect(*args, **kwargs):
            attempts.append(time.monotonic())
            if len(attempts) in fail_attempts:
                raise ConnectionRefusedError("simulated connection refusal")
            return tcp(*args, **kwargs)

        def record_status(connection, status):
            if status.retry_at is not None:
                retry_deadlines.append(status.retry_at)
            return publish(connection, status)

        with (patch.object(Corio2, "tcp", side_effect=connect),
              patch.object(ReconnectingCorio2, "_publish", record_status),
              patch("pycorio2.reconnect.time", SimpleNamespace(monotonic=lambda: 0))):
            connection = self.connect(peer, initial_backoff=0.025, max_backoff=0.07)
            try:
                self.ready(connection, 1)
                self.assertEqual(len(attempts), 5)
                for delay, minimum in zip(
                    [later - earlier for earlier, later in zip(attempts, attempts[1:])],
                    [0.025, 0.05, 0.07, 0.07],
                ):
                    self.assertGreaterEqual(delay, minimum - 0.002)
                peer.disconnect()
                self.ready(connection, 2)
                self.assertEqual(len(attempts), 7)
                self.assertGreaterEqual(attempts[6] - attempts[5], 0.023)
                self.assertEqual(retry_deadlines, [0.025, 0.05, 0.07, 0.07, 0.025, 0.05])
            finally:
                connection.close()

    def test_sync_failure_retries_and_never_bumps_generation(self):
        source = FIELDS["window_source"].address()
        shift = FIELDS["horizontal_shift"].address()
        changes = []

        def change_context(peer, conn, packet):
            if len(peer.sessions) == 1 and packet.address == shift:
                peer.values[source] = 0x12
                changes.append(True)
            return False

        peer = self.peer(change_context)
        peer.values[FIELDS["source_aspect"].address(0x12)] = 1
        connection = self.connect(peer)
        status = self.ready(connection, 1)
        self.assertEqual(changes, [True])
        self.assertEqual(len(peer.sessions), 2)
        self.assertEqual(status.snapshot.context["window_source"], 0x12)

    def test_unsupported_geometry_context_allows_read_only_observation(self):
        peer = self.peer()
        peer.values[FIELDS["aspect_mode"].address()] = 0
        connection = self.connect(peer)
        status = self.ready(connection, 1)
        self.assertIsNone(status.snapshot.geometry)
        self.assertEqual(status.snapshot.context["aspect_mode"], 0)
        self.assertEqual(connection.run(lambda client: client.read("aspect_mode"), generation=1), 0)

    def test_uncertain_write_is_never_replayed(self):
        def lose_ack(peer, conn, packet):
            if packet.flag == Flag.WRITE:
                conn.shutdown(socket.SHUT_RDWR)
                return True
            return False

        peer = self.peer(lose_ack)
        connection = self.connect(peer, allow_writes=True)
        self.ready(connection, 1)
        operation = Mock(side_effect=lambda client: client.set_horizontal_shift(80))
        with self.assertRaises(WriteUncertain):
            connection.run(operation, generation=1)
        operation.assert_called_once()
        second = self.ready(connection, 2)
        self.assertEqual(second.snapshot.geometry["horizontal_shift"], 80)
        self.assertEqual(sum(packet.flag == Flag.WRITE for packet in peer.sessions[0]), 1)
        self.assertTrue(all(packet.flag == Flag.READ for packet in peer.sessions[1]))

    def test_interrupted_read_requires_an_explicit_new_call(self):
        temperature = FIELDS["air_temperature"].address()

        def disconnect_during_read(peer, conn, packet):
            if len(peer.sessions) == 1 and packet.address == temperature:
                conn.shutdown(socket.SHUT_RDWR)
                return True
            return False

        peer = self.peer(disconnect_during_read)
        connection = self.connect(peer)
        self.ready(connection, 1)
        with self.assertRaises(ConnectionLost):
            connection.run(lambda client: client.read("air_temperature"), generation=1)
        self.ready(connection, 2)
        self.assertNotIn(temperature, [packet.address for packet in peer.sessions[1]])
        self.assertEqual(connection.run(lambda client: client.read("air_temperature"), generation=2), 31)

    def test_interrupted_batch_keeps_backup_and_never_resumes(self):
        vertical = FIELDS["vertical_shift"].address()

        def lose_ack(peer, conn, packet):
            if packet.flag == Flag.WRITE and packet.address == vertical:
                conn.shutdown(socket.SHUT_RDWR)
                return True
            return False

        peer = self.peer(lose_ack)
        connection = self.connect(peer, allow_writes=True, allow_experimental_geometry=True)
        self.ready(connection, 1)
        preview = connection.run(lambda client: client.capture("Before"), generation=1)
        desired = deepcopy(preview)
        desired["geometry"].update(horizontal_shift=80, vertical_shift=10, smoothing=1)
        with tempfile.TemporaryDirectory() as root:
            store = ProfileStore(root)
            result = connection.run(
                lambda client: apply_profile(client, store, desired, preview=preview,
                                             accept_local_timing_ids=True, batch=True),
                generation=1,
            )
            self.assertEqual(result["status"], "uncertain")
            self.assertFalse(result["automatic_recovery_attempted"])
            self.assertEqual(result["completed_before_failure"], ["horizontal_shift"])
            self.assertEqual(result["pending_or_uncertain_field"], "vertical_shift")
            backup = store.load(result["backup_id"], backup=True)
            self.assertEqual(backup["geometry"], preview["geometry"])
        second = self.ready(connection, 2)
        self.assertEqual(second.snapshot.geometry["horizontal_shift"], 80)
        self.assertEqual(second.snapshot.geometry["vertical_shift"], 10)
        self.assertEqual(second.snapshot.geometry["smoothing"], 0)
        self.assertTrue(all(packet.flag == Flag.READ for packet in peer.sessions[1]))

    def test_close_cancels_backoff(self):
        peer = self.peer()
        with patch.object(Corio2, "tcp", side_effect=ConnectionRefusedError) as tcp:
            connection = self.connect(peer, initial_backoff=30, max_backoff=30)
            self.wait(lambda: connection.status.retry_at is not None)
            connection.close()
            self.assertEqual(connection.status.state, ConnectionState.CLOSED)
            self.assertIsNone(connection.status.snapshot)
            tcp.assert_called_once()

    def test_close_retires_a_socket_with_sync_in_flight(self):
        peer = self.peer(lambda *_: True)
        connection = self.connect(peer, timeout=1)
        self.wait(lambda: peer.sessions and peer.sessions[0])
        connection.close()
        self.assertEqual(connection.status.state, ConnectionState.CLOSED)
        self.assertEqual(connection.status.generation, 0)
        self.assertEqual(len(peer.sessions), 1)
