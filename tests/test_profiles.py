import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pycorio2 import (Address, Corio2, Flag, ProfileStore, UnsupportedOperation,
                      UnstableSnapshot, apply_profile, compare_profiles)
from pycorio2.profiles import read_json, validate_profile
from test_client import FakeCorio


class ProfileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = ProfileStore(Path(directory.name) / "profiles")

    def connect(self, hook=None, **options):
        server = FakeCorio(hook)
        self.addCleanup(server.close)
        settings = {"timeout": .35, "command_gap": 0,
                    "allow_writes": True, "allow_experimental_geometry": True}
        settings.update(options)
        client = Corio2.tcp("127.0.0.1", server.port, **settings)
        self.addCleanup(client.close)
        self.assertTrue(server.ready.wait(1))
        # C2-6104A validated shrink transition baseline.
        server.values[Address(0x104)] = 100
        server.values[Address(0x106)] = 100
        return client, server

    def writes(self, server):
        return [p for p in server.requests if p.flag == Flag.WRITE]

    def apply(self, client, desired, preview):
        return apply_profile(client, self.store, desired, preview=preview,
                             accept_local_timing_ids=True)

    def test_save_load_duplicate_names_and_backups(self):
        c, _ = self.connect()
        p = c.capture("Game / .. / Profile")
        one = self.store.save(p)
        two = self.store.save(p)
        backup = self.store.save_backup(p)
        self.assertNotEqual(one, two)
        self.assertEqual(self.store.load(one), p)
        self.assertEqual(self.store.load(backup, backup=True), p)
        self.assertEqual({x["id"] for x in self.store.list()}, {one, two})
        self.assertEqual([x["id"] for x in self.store.list(backup=True)], [backup])
        self.assertEqual(len(list(self.store.root.glob("*.json"))), 2)

    def test_path_safety_and_validation(self):
        c, _ = self.connect()
        p = c.capture("Game")
        for bad in ("../../x", "/tmp/x", "abc.json", "", ".."):
            with self.assertRaises(ValueError):
                self.store.load(bad)
        for field, value in [("horizontal_shift", True), ("vertical_zoom", 1001),
                             ("shrink_enable", -1), ("source_aspect", 5)]:
            damaged = copy.deepcopy(p)
            damaged["geometry"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.store.save(damaged)
        damaged = copy.deepcopy(p)
        del damaged["context"]["window_source"]
        with self.assertRaises(ValueError):
            validate_profile(damaged)
        self.assertFalse(self.store.root.exists())

    def test_reject_duplicate_keys(self):
        self.store.root.mkdir()
        path = self.store.root / "bad.json"
        path.write_text('{"name":"one","name":"two"}')
        with self.assertRaises(ValueError):
            read_json(path)

    def test_never_overwrite_existing_id(self):
        c, _ = self.connect()
        p = c.capture("Game")
        key = self.store.save(p)
        with patch("pycorio2.profiles.uuid.uuid4") as fake_uuid:
            fake_uuid.return_value.hex = key
            with self.assertRaises(FileExistsError):
                self.store.save({**p, "name": "Different"})
        self.assertEqual(self.store.load(key), p)

    def test_apply_enable_order_and_verified_final_state(self):
        c, s = self.connect()
        current = c.capture("Current")
        desired = copy.deepcopy(current)
        desired["geometry"].update(source_aspect=1, shrink_enable=1,
                                   horizontal_shrink=89, vertical_shrink=96,
                                   horizontal_zoom=132, vertical_zoom=127,
                                   horizontal_shift=22, vertical_shift=5, smoothing=3)
        plan = compare_profiles(current, desired)
        self.assertTrue(plan["compatible"])
        self.assertLess(plan["write_order"].index("shrink_enable"), plan["write_order"].index("horizontal_shrink"))
        result = self.apply(c, desired, current)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["writes"], 9)
        self.assertEqual(self.store.load(result["backup_id"], backup=True)["geometry"], current["geometry"])
        self.assertEqual(c.capture("Final")["geometry"], desired["geometry"])
        addresses = [p.address for p in self.writes(s)]
        self.assertEqual(addresses[0], Address(0x240, channel=0x11))
        self.assertLess(addresses.index(Address(0x18E)), addresses.index(Address(0x104)))

    def test_apply_disable_order_and_verified_final_state(self):
        c, s = self.connect()
        s.values[Address(0x18E)] = 1
        s.values[Address(0x104)] = 80
        s.values[Address(0x106)] = 90
        current = c.capture("Current")
        desired = copy.deepcopy(current)
        desired["geometry"].update(shrink_enable=0, horizontal_shrink=100, vertical_shrink=100)
        result = self.apply(c, desired, current)
        self.assertEqual(result["status"], "verified")
        self.assertEqual([p.address.function for p in self.writes(s)], [0x104, 0x106, 0x18E])

    def test_noop_has_no_writes_or_backup(self):
        c, s = self.connect()
        current = c.capture("Current")
        result = self.apply(c, current, current)
        self.assertEqual(result["writes"], 0)
        self.assertIsNone(result["backup_id"])
        self.assertFalse(self.writes(s))
        self.assertEqual(self.store.list(backup=True), [])

    def test_unconfirmed_timing_and_write_flags_block(self):
        c, s = self.connect(allow_experimental_geometry=False)
        current = c.capture("Current")
        desired = copy.deepcopy(current)
        desired["geometry"]["horizontal_shift"] = 80
        with self.assertRaises(UnsupportedOperation):
            apply_profile(c, self.store, desired, preview=current)
        with self.assertRaises(UnsupportedOperation):
            self.apply(c, desired, current)
        self.assertFalse(self.writes(s))

    def test_preflight_mismatches_block_before_writes(self):
        c, s = self.connect()
        current = c.capture("Current")
        for section, field, value in [
            ("context", "output_resolution_id", 6),
            ("identity", "firmware", 571),
            ("geometry", "aspect_change", 1),
            ("geometry", "source_aspect", 3),
            ("geometry", "vertical_shrink", 80),
        ]:
            desired = copy.deepcopy(current)
            desired[section][field] = value
            with self.subTest(field=field), self.assertRaises(UnsupportedOperation):
                self.apply(c, desired, current)
        self.assertFalse(self.writes(s))
        self.assertEqual(self.store.list(backup=True), [])

    def test_unvalidated_shrink_transition_rejected(self):
        c, _ = self.connect()
        s = c.capture("Current")
        s["geometry"]["horizontal_shrink"] = 89
        target = copy.deepcopy(s)
        target["geometry"]["shrink_enable"] = 1
        self.assertFalse(compare_profiles(s, target)["compatible"])
        self.assertFalse(compare_profiles(target, s)["compatible"])

    def test_preview_drift_blocks_before_writes(self):
        c, s = self.connect()
        current = c.capture("Current")
        desired = copy.deepcopy(current)
        desired["geometry"]["horizontal_shift"] = 82
        s.values[Address(0x0AD)] = 73
        with self.assertRaises(UnstableSnapshot):
            self.apply(c, desired, current)
        self.assertFalse(self.writes(s))

    def test_backup_failure_blocks_before_writes(self):
        c, s = self.connect()
        current = c.capture("Current")
        desired = copy.deepcopy(current)
        desired["geometry"]["horizontal_shift"] = 82
        with patch.object(self.store, "save_backup", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.apply(c, desired, current)
        self.assertFalse(self.writes(s))

    def test_partial_failure_does_not_retry_or_rollback(self):
        def hook(s, p):
            if p.flag == Flag.WRITE and p.address == Address(0xAE):
                s.values[p.address] = p.value
                return True  # Lost ACK; change may have taken effect.
            return False
        c, s = self.connect(hook, timeout=.08)
        current = c.capture("Current")
        desired = copy.deepcopy(current)
        desired["geometry"].update(horizontal_shift=80, vertical_shift=10, smoothing=3)
        result = self.apply(c, desired, current)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["completed_before_failure"], ["horizontal_shift"])
        self.assertEqual(result["pending_or_uncertain_field"], "vertical_shift")
        self.assertEqual(len(self.writes(s)), 2)
        self.assertTrue(self.store.load(result["backup_id"], backup=True))
        self.assertFalse(c.connected)

    def test_conflicting_side_effect_halts_following_writes(self):
        def hook(s, p):
            if p.flag == Flag.WRITE and p.address == Address(0xAD):
                s.values[Address(0xAE)] = 99
            return False
        c, s = self.connect(hook)
        current = c.capture("Current")
        desired = copy.deepcopy(current)
        desired["geometry"].update(horizontal_shift=80, smoothing=3)
        result = self.apply(c, desired, current)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(len(self.writes(s)), 1)
        self.assertEqual(result["pending_or_uncertain_field"], "horizontal_shift")

    def test_fast_apply_fewer_commands_and_identical_result(self):
        counts = {}
        for fast in (False, True):
            c, s = self.connect()
            preview = c.capture("Before")
            desired = copy.deepcopy(preview)
            desired["geometry"].update(shrink_enable=1, horizontal_shrink=90,
                                       vertical_shrink=95, horizontal_shift=-5, source_aspect=1)
            start = len(s.requests)
            result = apply_profile(c, self.store, desired, preview=preview,
                                   accept_local_timing_ids=True, fast=fast)
            counts[fast] = len(s.requests) - start
            self.assertEqual(result["status"], "verified")
            self.assertEqual(result["writes"], 5)
            self.assertEqual(c.capture("After")["geometry"], desired["geometry"])
            self.assertEqual([p.address.function for p in self.writes(s)],
                             [0x240, 0x18E, 0x104, 0x106, 0xAD])
        self.assertLess(counts[True], counts[False] * .7)
        print(f"Strict vs fast apply requests (5 fields): {counts[False]} vs {counts[True]}")

    def test_fast_apply_unexpected_side_effect_stops(self):
        def hook(s, p):
            if p.flag == Flag.WRITE and p.address == Address(0xAD):
                s.values[Address(0xAE)] = 99
            return False
        c, s = self.connect(hook)
        preview = c.capture("Current")
        desired = copy.deepcopy(preview)
        desired["geometry"].update(horizontal_shift=80, smoothing=3)
        result = apply_profile(c, self.store, desired, preview=preview,
                               accept_local_timing_ids=True, fast=True)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(len(self.writes(s)), 1)

    def test_fast_apply_lost_ack_no_replay(self):
        def hook(s, p):
            if p.flag == Flag.WRITE and p.address == Address(0xAE):
                s.values[p.address] = p.value
                return True
            return False
        c, s = self.connect(hook, timeout=.08)
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["geometry"].update(horizontal_shift=80, vertical_shift=10, smoothing=3)
        result = apply_profile(c, self.store, desired, preview=preview,
                               accept_local_timing_ids=True, fast=True)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["completed_before_failure"], ["horizontal_shift"])
        self.assertEqual(result["pending_or_uncertain_field"], "vertical_shift")
        self.assertEqual(len(self.writes(s)), 2)
        self.assertTrue(self.store.load(result["backup_id"], backup=True))

    def test_fast_apply_context_change_stops_before_next_write(self):
        c, s = self.connect()
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["geometry"].update(horizontal_shift=80, vertical_shift=10)
        def progress(message):
            if "Applying vertical_shift" in message:
                s.values[Address(0x083)] = 6
        result = apply_profile(c, self.store, desired, preview=preview,
                               accept_local_timing_ids=True, fast=True, progress=progress)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(len(self.writes(s)), 1)

    def test_fast_apply_requires_backup(self):
        c, s = self.connect()
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["geometry"]["horizontal_shift"] = 80
        with patch.object(self.store, "save_backup", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                apply_profile(c, self.store, desired, preview=preview,
                              accept_local_timing_ids=True, fast=True)
        self.assertFalse(self.writes(s))

    def test_fast_conflicting_preview_stops(self):
        c, s = self.connect()
        preview = c._single_snapshot("Preview")
        desired = copy.deepcopy(preview)
        desired["geometry"]["horizontal_shift"] = 80
        s.values[Address(0x0AD)] = 73
        with self.assertRaises(UnstableSnapshot):
            apply_profile(c, self.store, desired, preview=preview,
                          accept_local_timing_ids=True, fast=True)
        self.assertFalse(self.writes(s))

    def batch_apply(self, c, preview, desired, **opts):
        return apply_profile(c, self.store, desired, preview=preview,
                             accept_local_timing_ids=True, batch=True, **opts)

    def test_batch_apply_reduces_requests_and_preserves_order(self):
        counts = {}
        for mode in ("strict", "fast", "batch"):
            c, s = self.connect()
            preview = c.capture("Before")
            desired = copy.deepcopy(preview)
            desired["geometry"].update(source_aspect=1, shrink_enable=1,
                                       horizontal_shrink=90, vertical_shrink=95,
                                       horizontal_shift=-7)
            start = len(s.requests)
            result = apply_profile(c, self.store, desired, preview=preview,
                                   accept_local_timing_ids=True,
                                   fast=mode == "fast", batch=mode == "batch")
            counts[mode] = len(s.requests) - start
            self.assertEqual(result["status"], "verified")
            self.assertEqual(result["writes"], 5)
            self.assertEqual(c.capture("After")["geometry"], desired["geometry"])
            self.assertEqual([p.address.function for p in self.writes(s)],
                             [0x240, 0x18E, 0x104, 0x106, 0xAD])
            self.assertEqual(self.store.load(result["backup_id"], backup=True)["geometry"],
                             preview["geometry"])
        self.assertLess(counts["batch"], counts["fast"] * .5)
        print(f"Five-field apply counts: {counts}")

    def test_batch_disable_order(self):
        c, s = self.connect()
        s.values[Address(0x18E)] = 1
        s.values[Address(0x104)] = 90
        s.values[Address(0x106)] = 95
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["geometry"].update(shrink_enable=0, horizontal_shrink=100, vertical_shrink=100)
        result = self.batch_apply(c, preview, desired)
        self.assertEqual(result["status"], "verified")
        self.assertEqual([p.address.function for p in self.writes(s)], [0x104, 0x106, 0x18E])

    def test_batch_unsolicited_conflict_and_public_drain(self):
        import time
        from pycorio2 import Packet
        def hook(s, p):
            if p.flag == Flag.WRITE and p.address == Address(0xAD):
                s.send(Packet(Flag.VALUE, Address(0xAE), 13).encode())
            return False
        c, s = self.connect(hook)
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["geometry"].update(horizontal_shift=80, vertical_shift=10, smoothing=3)
        result = self.batch_apply(c, preview, desired)
        self.assertEqual(result["status"], "uncertain")
        self.assertIn("Unexpected value frame", result["error"])
        self.assertEqual(len(self.writes(s)), 1)
        # Public queue remains available, rather than being drained by apply.
        updates, _ = c.drain_updates()
        self.assertTrue(any(o.address == Address(0xAE) and o.raw_value == 13 for o in updates))

    def test_batch_unknown_event_halts(self):
        from pycorio2 import Packet
        def hook(s, p):
            if p.flag == Flag.WRITE and p.address == Address(0xAD):
                s.send(Packet(Flag.VALUE, Address(0x099), 10).encode())
            return False
        c, s = self.connect(hook)
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["geometry"].update(horizontal_shift=80, vertical_shift=10)
        result = self.batch_apply(c, preview, desired)
        self.assertEqual(result["status"], "uncertain")
        self.assertIn("Untracked", result["error"])
        self.assertEqual(len(self.writes(s)), 1)

    def test_batch_silent_other_field_drift_final_verification_fails(self):
        def hook(s, p):
            if p.flag == Flag.WRITE and p.address == Address(0xAD):
                s.values[Address(0xA1)] = 3  # No unsolicited message.
            return False
        c, s = self.connect(hook)
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["geometry"].update(horizontal_shift=80, vertical_shift=10)
        result = self.batch_apply(c, preview, desired)
        self.assertEqual(result["status"], "uncertain")
        self.assertIn("Unexpected value frame", result["error"])
        self.assertEqual(len(self.writes(s)), 2)

    def test_batch_context_drift_blocks_following_write(self):
        def hook(s, p):
            if p.flag == Flag.WRITE and p.address == Address(0xAD):
                s.values[Address(0x083)] = 6
            return False
        c, s = self.connect(hook)
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["geometry"].update(horizontal_shift=80, vertical_shift=10)
        result = self.batch_apply(c, preview, desired)
        self.assertEqual(result["status"], "uncertain")
        self.assertIn("Critical context", result["error"])
        self.assertEqual(len(self.writes(s)), 1)

    def test_batch_timeout_no_replay(self):
        def hook(s, p):
            if p.flag == Flag.WRITE and p.address == Address(0xAE):
                s.values[p.address] = p.value
                return True
            return False
        c, s = self.connect(hook, timeout=.08)
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["geometry"].update(horizontal_shift=80, vertical_shift=10, smoothing=3)
        result = self.batch_apply(c, preview, desired)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["completed_before_failure"], ["horizontal_shift"])
        self.assertEqual(result["pending_or_uncertain_field"], "vertical_shift")
        self.assertEqual(len(self.writes(s)), 2)
        self.assertFalse(c.connected)
        self.assertEqual(self.store.load(result["backup_id"], backup=True)["geometry"], preview["geometry"])

    def test_batch_blocked_preflight_and_backup_failure(self):
        c, s = self.connect()
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["context"]["output_resolution_id"] = 6
        with self.assertRaises(UnsupportedOperation):
            self.batch_apply(c, preview, desired)
        desired = copy.deepcopy(preview)
        desired["geometry"]["horizontal_shift"] = 80
        with patch.object(self.store, "save_backup", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.batch_apply(c, preview, desired)
        self.assertFalse(self.writes(s))

    def test_batch_noop_and_preview_drift(self):
        c, s = self.connect()
        preview = c.capture("Before")
        result = self.batch_apply(c, preview, preview)
        self.assertEqual(result["writes"], 0)
        self.assertIsNone(result["backup_id"])
        s.values[Address(0xAD)] = 73
        with self.assertRaises(UnstableSnapshot):
            self.batch_apply(c, preview, preview)
        self.assertFalse(self.writes(s))

    def test_journal_survives_public_drain_and_detects_overflow(self):
        from collections import deque
        c, s = self.connect()
        marker = c._observation_marker()
        c.read("horizontal_shift")
        c.drain_updates()
        entries, _ = c._observations_since(*marker)
        self.assertEqual(len(entries), 1)
        c._journal = deque(maxlen=2)
        marker = c._observation_marker()
        for _ in range(3):
            c.read("firmware")
        with self.assertRaises(UnstableSnapshot):
            c._observations_since(*marker)

    def test_batch_invalid_frame_stops_even_if_target_readback_matches(self):
        def hook(s, p):
            if p.flag == Flag.WRITE and p.address == Address(0xAD):
                s.send(b"F44004100AD00004900\r")
            return False
        c, s = self.connect(hook)
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["geometry"].update(horizontal_shift=80, smoothing=3)
        result = self.batch_apply(c, preview, desired)
        self.assertEqual(result["status"], "uncertain")
        self.assertIn("Invalid frame", result["error"])
        self.assertEqual(len(self.writes(s)), 1)

    def test_batch_conflicting_event_during_backup_blocks_first_write(self):
        import time
        c, s = self.connect()
        preview = c.capture("Before")
        desired = copy.deepcopy(preview)
        desired["geometry"]["horizontal_shift"] = 80
        real_save = self.store.save_backup
        def save_and_event(profile):
            key = real_save(profile)
            old = c._observation_marker()[0]
            s.event(Address(0xAE), 12)
            end = time.monotonic() + 1
            while c._observation_marker()[0] == old and time.monotonic() < end:
                time.sleep(.005)
            return key
        with patch.object(self.store, "save_backup", side_effect=save_and_event):
            result = self.batch_apply(c, preview, desired)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(len(self.writes(s)), 0)
        self.assertIsNotNone(result["backup_id"])
