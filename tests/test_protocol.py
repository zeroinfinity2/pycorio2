import unittest

from pycorio2 import Address, Flag, Packet, ProtocolError, decode, decode_signed, encode_signed
from pycorio2.protocol import FrameDecoder


class ProtocolTests(unittest.TestCase):
    def test_hardware_golden_frames(self):
        fixtures = [
            (Flag.READ, Address(0x0D2), None, b"F84004100D297\r"),
            (Flag.VALUE, Address(0x0D2), 570, b"F44004100D200023A93\r"),
            (Flag.VALUE, Address(0x0AD), 72, b"F44004100AD0000487A\r"),
            (Flag.WRITE, Address(0x0AD), 82, b"F04004100AD00005244\r"),
            (Flag.VALUE, Address(0x0AD), 82, b"F44004100AD00005284\r"),
            (Flag.READ, Address(0x240, channel=0x11), None, b"F841141024018\r"),
            (Flag.WRITE, Address(0x240, channel=0x11), 1, b"F041141024000000199\r"),
            (Flag.VALUE, Address(0x240, channel=0x11), 1, b"F4411410240000001D9\r"),
            (Flag.WRITE, Address(0x225, channel=0x10), 2, b"F04104102250000027E\r"),
            (Flag.VALUE, Address(0x226, channel=0x10), 1, b"F4410410226000001BE\r"),
        ]
        for flag, address, value, wire in fixtures:
            with self.subTest(wire=wire):
                self.assertEqual(Packet(flag, address, value).encode(), wire)
                self.assertEqual(decode(wire), Packet(flag, address, value))

    def test_signed_boundaries(self):
        for v in (-8388608, -16, -1, 0, 1, 8388607):
            self.assertEqual(decode_signed(encode_signed(v)), v)
        self.assertEqual(encode_signed(-16), 0xFFFFF0)
        with self.assertRaises(ValueError):
            encode_signed(8388608)
        with self.assertRaises(ValueError):
            decode_signed(-1)

    def test_output_nibble(self):
        addr = Address(0x234, channel=0, window=0x42, output=2)
        packet = Packet(Flag.READ, addr)
        self.assertEqual(addr.to_bytes(), b"\x00\x42\x12\x34")
        self.assertEqual(decode(packet.encode()), packet)

    def test_reject_bad_frames(self):
        for frame in (b"F84004100D296\r", b"F84004100D2??\r", b"bad\r",
                      b"F84004100D297\n", b"F84004100D297\r\r"):
            with self.subTest(frame=frame), self.assertRaises(ProtocolError):
                decode(frame)

    def test_invalid_inputs(self):
        for kwargs in ({"function": 1024}, {"function": -1}, {"function": True},
                       {"function": 0, "output": 0}, {"function": 0, "window": 128},
                       {"function": 0, "channel": 256}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Address(**kwargs)
        with self.assertRaises(ValueError):
            Packet(Flag.READ, Address(0), 1)
        with self.assertRaises(ValueError):
            Packet(Flag.WRITE, Address(0), -1)

    def test_fragment_coalesce_and_recover(self):
        stream = FrameDecoder()
        a = b"F44004100AD0000487A\r"
        b = b"F44004100AD0000497B\r"
        self.assertEqual(stream.feed(a[:5]), [])
        self.assertEqual(stream.feed(a[5:] + b), [decode(a), decode(b)])
        self.assertEqual(stream.feed(b"broken\r" + b"X" * 4000 + b"\r" + a), [decode(a)])
        self.assertEqual(stream.invalid_frames, 2)
