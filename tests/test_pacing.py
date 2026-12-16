import unittest

from pycorio2 import Address, Corio2, Flag
from pycorio2.pacing import benchmark_read_pacing
from test_client import FakeCorio


class PacingTests(unittest.TestCase):
    def connect(self, hook=None, **settings):
        server = FakeCorio(hook)
        self.addCleanup(server.close)
        client = Corio2.tcp("127.0.0.1", server.port, timeout=.08, command_gap=0, **settings)
        self.addCleanup(client.close)
        self.assertTrue(server.ready.wait(1))
        return client, server

    def test_all_read_only_and_gap_restored(self):
        c, s = self.connect(allow_writes=True)
        result = benchmark_read_pacing(c, gaps_ms=[1, 0], rounds=2)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["fastest_successful_read_gap_ms"], 0)
        self.assertFalse(result["write_pacing_validated"])
        self.assertEqual([a["reads"] for a in result["stages"]], [40, 40])
        self.assertEqual(c._gap, 0)
        self.assertTrue(all(p.flag == Flag.READ for p in s.requests))

    def test_stop_after_timeout(self):
        seen = 0
        def hook(s, p):
            nonlocal seen
            seen += 1
            return seen >= 23
        c, _ = self.connect(hook)
        result = benchmark_read_pacing(c, gaps_ms=[1, 0], rounds=1)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["fastest_successful_read_gap_ms"], 1)
        self.assertFalse(c.connected)
        self.assertEqual(c._gap, 0)

    def test_stop_on_state_change(self):
        count = 0
        def hook(s, p):
            nonlocal count
            if p.address == Address(0xAD):
                count += 1
                s.values[p.address] += 1
            return False
        c, _ = self.connect(hook)
        result = benchmark_read_pacing(c, gaps_ms=[0], rounds=2)
        self.assertEqual(result["status"], "stopped")
        self.assertIn("changed", result["stages"][0]["error"])
        self.assertIsNone(result["fastest_successful_read_gap_ms"])
