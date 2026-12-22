import unittest

from pycorio2.driver import protocol
from pycorio2.driver.errors import ParseFault, ProtocolError, ValidationError
from pycorio2.driver.protocol import Address, Packet, ParseIssue, StreamParser
from pycorio2.driver.registry import REGISTRY, Safety, Scope, Validation, source_code, source_label


# Sanitized captures from the maintainer's standalone Ethernet tests against the C2-6104A,
# without carriage returns: (request, reply, function, value). Checked here by an
# independently computed byte sum, not only by the driver's own encoder.
CAPTURES = (
    ("F840041008348", "F44004100830000050D", 0x083, 5),
    ("F84004100E2A7", "F44004100E200000168", 0x0E2, 1),
    ("F840041017036", "F4400410170000001F7", 0x170, 1),
    ("F840041008247", "F440041008200001118", 0x082, 17),
    ("F84004100F8BD", "F44004100F800000A87", 0x0F8, 10),
    ("F840041012BF1", "F440041012B000001B2", 0x12B, 1),
    ("F8400410225EC", "F4400410225000001AD", 0x225, 1),
)
REPLIES = (
    ("F44004100D200023A93", 0x0D2, 0x23A),
    ("F44004100D701629F5E", 0x0D7, 0x01629F),
    ("F440041014800001EEC", 0x148, 30),
    # Transition type Wipe, from docs/PROTOCOL.md.
    ("F44004101120000029A", 0x112, 2),
)


def independent_checksum(text):
    """Sum the hex byte pairs after F, ignoring the final pair, modulo 256."""
    pairs = [int(text[index:index + 2], 16) for index in range(1, len(text) - 2, 2)]
    return sum(pairs) % 256 == int(text[-2:], 16)


class GoldenVectorTests(unittest.TestCase):
    def test_every_capture_has_a_valid_independent_checksum(self):
        for request, reply, _, _ in CAPTURES:
            self.assertTrue(independent_checksum(request), request)
            self.assertTrue(independent_checksum(reply), reply)
        for reply, _, _ in REPLIES:
            self.assertTrue(independent_checksum(reply), reply)

    def test_read_requests_encode_exactly_as_captured(self):
        for request, _, function, _ in CAPTURES:
            address = Address(0, ord("A"), 0, function)
            self.assertEqual(protocol.read_request(address).encode(), request.encode() + b"\r")
            self.assertEqual(len(request) + 1, 14)

    def test_replies_decode_to_the_reported_values(self):
        for _, reply, function, value in CAPTURES:
            packet = protocol.decode(reply + "\r")
            self.assertEqual(len(reply) + 1, 20)
            self.assertEqual((packet.command, packet.address.function, packet.payload), (0x44, function, value))
            self.assertTrue(packet.is_reply)
            self.assertEqual(packet.address, Address(0, 0x41, 0, function))
        for reply, function, value in REPLIES:
            self.assertEqual((protocol.decode(reply).address.function, protocol.decode(reply).payload),
                             (function, value))

    def test_documented_examples(self):
        # MNL-C2-6104A-V2.22 p.42: checksum example; p.56: window B source and zoom read.
        self.assertEqual(protocol.write_request(Address(0, 0x41, 0, 0x082), 1).text(), "F0400410082000001C8")
        self.assertEqual(protocol.write_request(Address(0, 0x42, 0, 0x082), 0x11).text(), "F0400420082000011D9")
        self.assertEqual(protocol.decode("F4400420082000011 19".replace(" ", "")).payload, 0x11)
        self.assertEqual(protocol.decode("F440042008600006470").payload, 100)
        # A clamped write: shrink 110 requested, 100 returned (p.57).
        self.assertEqual(protocol.decode("F440041008700006470").payload, 100)
        # A refused read of window C: ACK clear, 20 characters (p.57).
        refusal = protocol.decode("F04004300860000 00CD".replace(" ", ""))
        self.assertTrue(refusal.is_refusal)
        self.assertFalse(refusal.is_read)

    def test_manual_examples_with_wrong_checksums_are_rejected(self):
        # Five example pairs on p.57 carry a checksum one below the byte sum. The captures
        # and the other examples follow the byte sum, so these are errata, not vectors.
        for text in ("F0400420087000032FE", "F44004200870000323E", "F04004200DA0000001F",
                     "F04004200DB00006484", "F04004200AB000000F0"):
            with self.subTest(text=text), self.assertRaises(ProtocolError) as caught:
                protocol.decode(text)
            self.assertIs(caught.exception.fault, ParseFault.BAD_CHECKSUM)


class EncodingTests(unittest.TestCase):
    def test_output_and_high_function_bits_share_a_byte(self):
        # p.43: function 0x234 on output 2 is sent as 0x12.
        address = Address(0, 0x41, 1, 0x234)
        self.assertEqual(address.header()[2], 0x12)
        packet = protocol.decode(protocol.read_request(address).text())
        self.assertEqual(packet.address, address)

    def test_window_and_source_addressing(self):
        self.assertEqual(REGISTRY.get("h_shift").address(window="B").window, 0x42)
        self.assertEqual(REGISTRY.get("aspect_correct").address(source="RGB2"), Address(0x11, 0x41, 0, 0x240))
        self.assertEqual(REGISTRY.get("output_enable").address(output=2).output, 1)
        with self.assertRaises(ValidationError):
            REGISTRY.get("h_shift").address(window="E")
        with self.assertRaises(ValidationError):
            REGISTRY.get("aspect_correct").address()
        with self.assertRaises(ValidationError):
            REGISTRY.get("h_shift").address(source="RGB1")

    def test_signed_payload_boundaries(self):
        cases = ((-1, 0xFFFFFF), (-16, 0xFFFFF0), (-4096, 0xFFF000), (4096, 0x001000), (0, 0),
                 (protocol.SIGNED_MAX, 0x7FFFFF), (protocol.SIGNED_MIN, 0x800000))
        for value, raw in cases:
            self.assertEqual(protocol.encode_value(value, signed=True), raw)
            self.assertEqual(protocol.decode_value(raw, signed=True), value)
        self.assertEqual(protocol.decode_value(0xFFFFFF, signed=False), 0xFFFFFF)
        for value in (protocol.SIGNED_MAX + 1, protocol.SIGNED_MIN - 1):
            with self.assertRaises(ValidationError):
                protocol.encode_value(value, signed=True)
        for value in (-1, 1 << 24, 1.5, True):
            with self.assertRaises(ValidationError):
                protocol.encode_value(value, signed=False)
        packet = protocol.write_request(REGISTRY.get("h_shift").address(), -22, signed=True)
        self.assertEqual(packet.text(), "F04004100ADFFFFEA" + f"{(0x04 + 0x41 + 0xAD + 0xFF + 0xFF + 0xEA) % 256:02X}")
        self.assertEqual(protocol.decode(packet.text()).value(signed=True), -22)

    def test_address_limits(self):
        for fields in ((256, 0x41, 0, 1), (0, 0x80, 0, 1), (0, 0x41, 16, 1), (0, 0x41, 0, 0x400), (0, 0x41, 0, -1)):
            with self.assertRaises(ValidationError):
                Address(*fields)
        with self.assertRaises(ValidationError):
            Packet(protocol.CMD_WRITE, Address(0, 0x41, 0, 1))

    def test_round_trip_of_every_registry_address(self):
        for definition in REGISTRY:
            options = {"source": 0x10} if definition.scope is Scope.SOURCE else {}
            address = definition.address(**options)
            self.assertEqual(protocol.decode(protocol.read_request(address).text()).address, address)


class DecodeErrorTests(unittest.TestCase):
    def fault(self, text):
        with self.assertRaises(ProtocolError) as caught:
            protocol.decode(text)
        return caught.exception.fault

    def test_rejections(self):
        good = "F44004100830000050D"
        self.assertIs(self.fault("G" + good[1:]), ParseFault.BAD_START)
        self.assertIs(self.fault(good[:-1]), ParseFault.BAD_LENGTH)
        self.assertIs(self.fault(good + "00"), ParseFault.BAD_LENGTH)
        self.assertIs(self.fault(good[:5] + "Z" + good[6:]), ParseFault.BAD_HEX)
        self.assertIs(self.fault(good[:-2] + "0E"), ParseFault.BAD_CHECKSUM)
        self.assertIs(self.fault("F0400410082000001??"), ParseFault.BAD_HEX)
        self.assertIs(self.fault(""), ParseFault.BAD_START)
        self.assertIs(self.fault("F44004100830000050Dé"), ParseFault.BAD_HEX)

    def with_checksum(self, body):
        data = bytes.fromhex(body)
        return "F" + body + f"{sum(data) % 256:02X}"

    def test_unexpected_command_flags(self):
        self.assertIs(self.fault(self.with_checksum("C400410083000005")), ParseFault.BAD_COMMAND)
        self.assertIs(self.fault(self.with_checksum("4000410083000005")), ParseFault.BAD_COMMAND)
        self.assertIs(self.fault(self.with_checksum("4C00410083000005")), ParseFault.BAD_COMMAND)
        self.assertIs(self.fault(self.with_checksum("0400410083")), ParseFault.BAD_COMMAND)

    def test_reserved_address_bits(self):
        self.assertIs(self.fault(self.with_checksum("4400C10083000005")), ParseFault.RESERVED_BITS)
        self.assertIs(self.fault(self.with_checksum("4400410483000005")), ParseFault.RESERVED_BITS)

    def test_lower_case_hex_is_accepted(self):
        self.assertEqual(protocol.decode("F44004100830000050d").payload, 5)


class StreamParserTests(unittest.TestCase):
    def test_byte_at_a_time(self):
        parser = StreamParser()
        results = []
        for byte in b"F44004100830000050D\rF440041008200001118\r":
            results.extend(parser.feed(bytes((byte,))))
        self.assertEqual([item.payload for item in results], [5, 17])

    def test_several_packets_in_one_read_and_a_partial_one(self):
        parser = StreamParser()
        results = parser.feed(b"F44004100830000050D\rF440041008200001118\rF4400410")
        self.assertEqual(len(results), 2)
        self.assertEqual(parser.pending, 8)
        self.assertEqual(parser.feed(b"12B000001B2\r")[0].payload, 1)

    def test_malformed_lines_never_become_packets(self):
        parser = StreamParser()
        results = parser.feed(b"F44004100830000050E\r\nF440041008200001118\rgarbage\r")
        kinds = [item.fault if isinstance(item, ParseIssue) else "packet" for item in results]
        self.assertEqual(kinds, [ParseFault.BAD_CHECKSUM, ParseFault.JUNK, "packet", ParseFault.BAD_START])

    def test_junk_before_a_packet_is_recovered(self):
        results = StreamParser().feed(b"\x00\xffzzF44004100830000050D\r")
        self.assertIsInstance(results[0], ParseIssue)
        self.assertEqual(results[1].payload, 5)

    def test_overflow_is_bounded_and_recovers(self):
        parser = StreamParser(max_pending=64)
        results = parser.feed(b"F" * 100)
        self.assertEqual([item.fault for item in results], [ParseFault.OVERFLOW])
        self.assertEqual(parser.pending, 0)
        # The rest of the overlong line is discarded up to its carriage return.
        self.assertEqual(parser.feed(b"4400\r"), [])
        self.assertEqual(parser.feed(b"F44004100830000050D\r")[0].payload, 5)

    def test_reset_drops_partial_input(self):
        parser = StreamParser()
        parser.feed(b"F44004100")
        parser.reset()
        self.assertEqual(parser.feed(b"F44004100830000050D\r")[0].payload, 5)


class RegistryTests(unittest.TestCase):
    def test_candidate_functions_match_the_manual(self):
        expected = {"output_resolution": 0x083, "output_image_type": 0x0E2, "output_enable": 0x170,
                    "window_source": 0x082, "source_resolution": 0x0F8, "window_enable": 0x12B, "h_shift": 0x0AD,
                    "v_shift": 0x0AE, "shrink_h": 0x104, "shrink_v": 0x106, "aspect_correct": 0x240,
                    "aspect_adjust": 0x102, "smoothing": 0x0A1, "preset_number": 0x225, "preset_load": 0x226,
                    "preset_store": 0x227, "firmware_version": 0x0D2, "hours_in_use": 0x0D7,
                    "air_temperature": 0x148, "standby": 0x281, "hdcp_advertise": 0x237}
        for key, function in expected.items():
            self.assertEqual(REGISTRY.get(key).function, function, key)
        self.assertIs(REGISTRY.get("aspect_correct").scope, Scope.SOURCE)
        self.assertEqual(REGISTRY.get("aspect_correct").enum[0], "Fill")
        self.assertEqual(REGISTRY.get("smoothing").enum[0], "Off")
        self.assertEqual(REGISTRY.get("aspect_adjust").enum[1], "Advanced")

    def test_every_entry_is_documented_and_consistent(self):
        for definition in REGISTRY:
            with self.subTest(key=definition.key):
                self.assertTrue(41 <= definition.doc.page <= 60)
                self.assertTrue(definition.doc.item)
                if definition.minimum is not None and definition.maximum is not None:
                    self.assertLessEqual(definition.minimum, definition.maximum)
                if definition.validation >= Validation.READ_OBSERVED:
                    self.assertTrue(definition.observed)

    def test_validation_reflects_only_recorded_evidence(self):
        observed = {item.key for item in REGISTRY if item.validation >= Validation.READ_OBSERVED}
        self.assertEqual(observed, {"firmware_version", "hours_in_use", "air_temperature", "preset_number",
                                    "output_enable", "output_resolution", "output_image_type", "window_source",
                                    "source_resolution", "window_enable", "h_shift", "transition_type",
                                    "regulator_temperature", "pld_temperature", "fan1_status", "psu1_status",
                                    "product_type", "board_type", "power_cycles", "board_temperature", "fan_speed",
                                    "resolution_count", "firmware_updates", "aspect_adjust", "aspect_change",
                                    "v_shift", "zoom_h", "zoom_v", "shrink_enable", "shrink_h", "shrink_v",
                                    "smoothing", "aspect_correct"})
        written = {item.key for item in REGISTRY if item.validation >= Validation.WRITE_OBSERVED}
        self.assertEqual(written, {"h_shift", "v_shift", "zoom_h", "zoom_v", "shrink_enable", "shrink_h",
                                   "shrink_v", "smoothing", "aspect_correct", "transition_type"})
        self.assertFalse(any(item.validation is Validation.HARDWARE_VALIDATED for item in REGISTRY))

    def test_nonvolatile_and_timing_functions_are_never_writable(self):
        for key in ("preset_store", "preset_erase", "store_settings", "interlaced", "h_active", "sync_polarity",
                    "baud_rate", "emulate_button"):
            self.assertGreaterEqual(REGISTRY.get(key).safety, Safety.PERSISTENT, key)

    def test_lookup_by_address(self):
        self.assertEqual(REGISTRY.for_address(Address(0, 0x41, 0, 0x0AD)).key, "h_shift")
        self.assertEqual(REGISTRY.for_address(Address(0x11, 0x41, 0, 0x240)).key, "aspect_correct")
        self.assertIsNone(REGISTRY.for_address(Address(0, 0x61, 0, 0x0AD)))
        self.assertIsNone(REGISTRY.for_address(Address(0, 0x41, 0, 0x3FF)))

    def test_values_are_checked_before_sending(self):
        shrink = REGISTRY.get("shrink_h")
        self.assertEqual(shrink.check(89), 89)
        for value in (9, 101, "89", 89.0):
            with self.assertRaises(ValidationError):
                shrink.check(value)
        with self.assertRaises(ValidationError):
            REGISTRY.get("output_image_type").check(5)
        with self.assertRaises(ValidationError):
            REGISTRY.get("window_source").check(0x20)

    def test_source_names(self):
        for text, code in (("RGB1", 0x10), ("rgb2", 0x11), ("CV3", 0x32), ("SDI1", 0x50), ("OUT1", 0xD0),
                           ("TC2", 0xF1), ("0x11", 0x11), (17, 0x11)):
            self.assertEqual(source_code(text), code)
        self.assertEqual(source_label(0x11), "RGB2")
        for text in ("RGB0", "XYZ", 0x20, None):
            with self.assertRaises(ValidationError):
                source_code(text)


if __name__ == "__main__":
    unittest.main()
