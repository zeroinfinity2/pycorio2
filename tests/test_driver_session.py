import unittest
from dataclasses import replace

from pycorio2.driver import protocol
from pycorio2.driver.errors import NotPermitted, ParseFault, UnknownFunction, ValidationError
from pycorio2.driver.protocol import Address, ParseIssue
from pycorio2.driver.registry import REGISTRY, Registry, Validation
from pycorio2.driver.session import (C2_6104A_IDENTITY, DeviceUpdate, Identity, Outcome, ReadStatus, Session,
                                    StrayRefusal, WritePolicy)
from pycorio2.driver.simulator import FakeClock, Faults, LoopbackTransport, SimulatedCorio
from pycorio2.driver.state import Capability, FieldStatus, Origin


ALL = WritePolicy(enabled=True, allow_selectors=True, allow_actions=True, allow_high_impact=True)


def build(policy=WritePolicy(enabled=True), **faults):
    clock = FakeClock()
    device = SimulatedCorio()
    transport = LoopbackTransport(device, clock=clock, faults=Faults(**faults))
    events = []
    session = Session(transport, clock=clock, policy=policy, listener=events.append)
    session.open()
    return session, transport, device, clock, events


def writes(device):
    return [packet for packet in device.received if not packet.is_read]


class ReadTests(unittest.TestCase):
    def test_audible_diagnostics_are_never_sent_by_key_or_address(self):
        session, _, device, _, _ = build()
        for key in ("fan1_status", "psu1_status"):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValidationError, "beep"):
                    session.read(key)
                with self.assertRaisesRegex(ValidationError, "beep"):
                    session.read_address(REGISTRY.get(key).address())
        self.assertEqual(device.received, [])

    def test_no_address_form_gets_around_the_beep_refusal(self):
        session, _, device, _, _ = build()
        for function in (0x271, 0x27F):
            for address in (Address(0, ord("B"), 0, function), Address(0, ord("A"), 1, function),
                            Address(0x11, ord("A"), 0, function), Address(0, ord("a"), 0, function)):
                with self.subTest(address=address), self.assertRaisesRegex(ValidationError, "beep"):
                    session.read_address(address)
        self.assertEqual(device.received, [])

    def test_a_registry_without_the_flag_does_not_lift_the_beep_refusal(self):
        plain = Registry(replace(item, audible=False) for item in REGISTRY)
        device = SimulatedCorio(plain)
        session = Session(LoopbackTransport(device, clock=FakeClock()), registry=plain)
        session.open()
        with self.assertRaisesRegex(ValidationError, "beep"):
            session.read("psu1_status")
        self.assertEqual(device.received, [])

    def test_a_caller_can_deliberately_allow_audible_reads(self):
        device = SimulatedCorio()
        session = Session(LoopbackTransport(device, clock=FakeClock()), allow_audible_reads=True)
        session.open()
        self.assertTrue(session.read("psu1_status").ok)
        self.assertEqual(len(device.received), 1)

    def test_the_buzzer_is_an_ordinary_guarded_setting(self):
        definition = REGISTRY.get("buzzer")
        self.assertEqual((definition.function, definition.validation), (0x0CB, Validation.DOCUMENTED))
        session, _, device, _, _ = build(policy=WritePolicy())
        with self.assertRaises(NotPermitted):
            session.write("buzzer", 0)
        self.assertEqual(device.received, [])
        session, _, device, _, _ = build(policy=WritePolicy(enabled=True))
        self.assertIs(session.write("buzzer", 0).outcome, Outcome.CONFIRMED)
        self.assertEqual(device.get("buzzer"), 0)
        self.assertEqual(device.nonvolatile_writes, [])
        with self.assertRaises(ValidationError):
            session.write("buzzer", 2)

    def test_read_reports_value_and_updates_state(self):
        session, _, _, _, _ = build()
        result = session.read("h_shift")
        self.assertEqual((result.status, result.value), (ReadStatus.VALUE, 72))
        state = session.cache.get(result.address)
        self.assertEqual((state.status, state.origin, state.generation), (FieldStatus.KNOWN, Origin.REPLY, 1))
        self.assertIs(session.capabilities[result.address], Capability.SUPPORTED)

    def test_signed_values_decode(self):
        session, _, device, _, _ = build()
        device.set("h_shift", -22)
        self.assertEqual(session.read("h_shift").value, -22)

    def test_the_simulator_answers_as_the_unit_does(self):
        session, _, _, _, _ = build()
        for key, value in (("product_type", 118), ("board_type", 94), ("firmware_version", 570),
                           ("power_cycles", 68), ("board_temperature", 36), ("fan_speed", 6272),
                           ("aspect_adjust", 1), ("zoom_h", 132), ("zoom_v", 127), ("v_shift", 5)):
            with self.subTest(key=key):
                self.assertEqual(session.read(key).value, value)

    def test_the_simulator_takes_its_inputs_and_silent_reads_from_the_caller(self):
        device = SimulatedCorio(inputs=("RGB1", "RGB2", "SDI1"), silent=("fan_speed",))
        session = Session(LoopbackTransport(device, clock=FakeClock()))
        session.open()
        self.assertTrue(session.read("aspect_correct", source="SDI1").ok)
        self.assertIs(session.read("aspect_correct", source="RGB3").status, ReadStatus.REJECTED)
        self.assertIs(session.read("fan_speed").status, ReadStatus.NO_REPLY)
        with self.assertRaises(UnknownFunction):
            SimulatedCorio(silent=("nonsense",))

    def test_unsupported_optional_function_does_not_fail_the_session(self):
        session, _, device, clock, _ = build()
        device.silent = {"product_type"}
        start = clock()
        result = session.read("product_type")
        self.assertIs(result.status, ReadStatus.NO_REPLY)
        self.assertGreaterEqual(clock() - start, session.timeout)
        self.assertTrue(session.is_open)
        self.assertIs(session.capabilities[result.address], Capability.NO_REPLY)
        self.assertIs(session.cache.get(result.address).status, FieldStatus.NO_REPLY)
        self.assertEqual(session.read("firmware_version").value, 0x23A)
        self.assertEqual(session.consecutive_no_reply, 0)

    def test_refused_read(self):
        session, _, _, _, _ = build()
        result = session.read_address(protocol.Address(0, ord("A"), 0, 0x3F0))
        self.assertIs(result.status, ReadStatus.REJECTED)
        self.assertIs(session.capabilities[result.address], Capability.REJECTED)
        self.assertIs(session.cache.get(result.address).status, FieldStatus.UNSUPPORTED)

    def test_unsolicited_update_during_a_read_is_recorded_separately(self):
        session, transport, device, _, events = build()
        other = device.address("v_shift")
        transport.faults.unsolicited_before_reply = [(other, 4)]
        result = session.read("h_shift")
        self.assertEqual(result.value, 72)
        self.assertEqual(session.cache.get(other).value, 4)
        self.assertEqual(session.cache.get(other).origin, Origin.UNSOLICITED)
        self.assertEqual([event.key for event in events if isinstance(event, DeviceUpdate)], ["v_shift"])

    def test_front_panel_changes_update_state_while_idle(self):
        session, transport, _, _, events = build()
        transport.front_panel("h_shift", 90)
        self.assertEqual(session.pump(0.2), 1)
        address = REGISTRY.get("h_shift").address()
        self.assertEqual(session.cache.get(address).value, 90)
        self.assertEqual(events[-1].origin, Origin.UNSOLICITED)

    def test_fragmented_and_combined_replies(self):
        session, transport, _, _, _ = build(chunk=3)
        self.assertEqual(session.read("output_resolution").value, 5)
        transport.faults.chunk = None
        transport.front_panel("v_shift", 3)
        transport.front_panel("h_shift", 70)
        self.assertEqual(session.read("window_enable").value, 1)
        self.assertEqual(session.cache.get(REGISTRY.get("h_shift").address()).value, 70)

    def test_malformed_input_never_updates_state(self):
        session, transport, _, _, events = build()
        address = REGISTRY.get("h_shift").address()
        transport.schedule(b"F44004100AD00005A00\r")  # Wrong checksum for 90.
        session.pump(0.2)
        self.assertIs(session.cache.get(address).status, FieldStatus.UNKNOWN)
        self.assertIsInstance(events[0], ParseIssue)
        self.assertIs(events[0].fault, ParseFault.BAD_CHECKSUM)
        transport.faults.garbage_before_reply = b"\x00junk"
        self.assertEqual(session.read("h_shift").value, 72)
        self.assertEqual(session.issues, 2)

    def test_late_reply_never_satisfies_a_later_request(self):
        session, transport, device, clock, events = build()
        transport.faults.delay_next = session.timeout + session.quiet + 0.4
        first = session.read("h_shift")
        self.assertIs(first.status, ReadStatus.NO_REPLY)
        device.set("h_shift", 80)  # The late reply still says 72.
        second = session.read("h_shift")
        self.assertIs(second.status, ReadStatus.NO_REPLY)
        self.assertEqual(len(device.received), 1)
        session.pump(session.quiet + 1)
        self.assertEqual([event for event in events if isinstance(event, DeviceUpdate)], [])
        self.assertIs(session.cache.get(device.address("h_shift")).status, FieldStatus.NO_REPLY)
        session.close()
        session.open()
        self.assertEqual(session.read("h_shift").value, 80)

    def test_late_reply_is_discarded_while_other_addresses_remain_available(self):
        session, transport, _, _, _ = build()
        transport.faults.delay_next = 1.2
        self.assertIs(session.read("h_shift").status, ReadStatus.NO_REPLY)
        self.assertEqual(session.read("v_shift").value, 5)
        self.assertIs(session.cache.get(REGISTRY.get("h_shift").address()).status, FieldStatus.NO_REPLY)

    def test_stray_refusal_is_reported_not_applied(self):
        session, transport, _, _, events = build()
        address = REGISTRY.get("zoom").address()
        transport.schedule(protocol.Packet(protocol.CMD_WRITE, address, 500).encode())
        session.pump(0.1)
        self.assertIsInstance(events[0], StrayRefusal)
        self.assertIs(session.cache.get(address).status, FieldStatus.UNKNOWN)

    def test_reads_that_make_the_scaler_beep_are_refused_unsent(self):
        session, transport, _, _, _ = build()
        for key in ("fan1_status", "psu1_status"):
            with self.assertRaises(ValidationError):
                session.read(key)
        self.assertEqual(transport.sent, [])

    def test_closed_session_sends_nothing(self):
        session, transport, _, _, _ = build()
        session.close()
        self.assertIs(session.read("h_shift").status, ReadStatus.NOT_SENT)
        self.assertIs(session.write("h_shift", 80).outcome, Outcome.NOT_SENT)
        self.assertEqual(transport.sent, [])


class IdentityTests(unittest.TestCase):
    """The optional check that the unit is the expected one before anything is written."""

    def session(self, expected=C2_6104A_IDENTITY, **options):
        device = SimulatedCorio(**options)
        transport = LoopbackTransport(device, clock=FakeClock())
        session = Session(transport, clock=transport.clock, policy=ALL, expected_identity=expected)
        session.open()
        return session, transport, device

    def test_the_expected_unit_is_read_once_per_connection_then_written(self):
        session, _, device = self.session()
        self.assertEqual(device.received, [])  # Reading alone needs no check.
        self.assertIs(session.write("h_shift", 80).outcome, Outcome.CONFIRMED)
        self.assertEqual([REGISTRY.for_address(packet.address).key for packet in device.received],
                         ["product_type", "board_type", "firmware_version", "h_shift", "h_shift"])
        session.write("h_shift", 72)
        self.assertEqual(len(device.received), 7)
        session.close()
        session.open()
        device.set("firmware_version", 571)
        self.assertIs(session.write("h_shift", 80).outcome, Outcome.NOT_SENT)

    def test_a_wrong_or_unread_identity_refuses_every_write_unsent(self):
        for key in ("product_type", "board_type", "firmware_version"):
            for fault in ("wrong", "silent"):
                with self.subTest(key=key, fault=fault):
                    session, _, device = self.session(silent=(key,) if fault == "silent" else ())
                    if fault == "wrong":
                        device.set(key, 1)
                    for name, value in (("h_shift", 80), ("window_source", 0x10), ("preset_load", 1)):
                        result = session.write(name, value)
                        self.assertIs(result.outcome, Outcome.NOT_SENT)
                        self.assertIn(key, result.detail)
                    self.assertEqual(writes(device), [])

    def test_losing_the_connection_during_the_check_is_not_sent(self):
        session, transport, device = self.session()
        transport.faults.disconnect_on_send = 1
        self.assertIs(session.write("h_shift", 80).outcome, Outcome.NOT_SENT)
        self.assertEqual(writes(device), [])

    def test_only_the_given_values_are_checked_and_one_is_needed(self):
        session, _, device = self.session(Identity(product_type=118))
        device.set("firmware_version", 1)
        self.assertIs(session.write("h_shift", 80).outcome, Outcome.CONFIRMED)
        with self.assertRaises(ValueError):
            Identity()

    def test_without_an_expected_identity_nothing_is_checked(self):
        session, _, device = self.session(None)
        session.write("h_shift", 80)
        self.assertEqual(len(device.received), 2)


class WriteTests(unittest.TestCase):
    def test_confirmed_write_is_read_back(self):
        session, _, device, _, _ = build()
        session.read("h_shift")
        result = session.write("h_shift", 82)
        self.assertEqual((result.outcome, result.reply, result.readback, result.previous),
                         (Outcome.CONFIRMED, 82, 82, 72))
        self.assertEqual(device.get("h_shift"), 82)
        self.assertEqual([packet.is_read for packet in device.received], [True, False, True])

    def test_clamped_by_the_device(self):
        session, _, device, _, _ = build()
        device.limits["h_shift"] = (-200, 200)
        result = session.write("h_shift", 500)
        self.assertEqual((result.outcome, result.final), (Outcome.CLAMPED, 200))

    def test_out_of_documented_range_is_not_sent(self):
        session, transport, _, _, _ = build()
        with self.assertRaises(ValidationError):
            session.write("shrink_h", 110)
        with self.assertRaises(ValidationError):
            session.write("smoothing", 9)
        self.assertEqual(transport.sent, [])

    def test_refused_write(self):
        session, transport, device, _, _ = build()
        transport.faults.refuse_next = 1
        result = session.write("h_shift", 82)
        self.assertIs(result.outcome, Outcome.REJECTED)
        self.assertEqual(device.get("h_shift"), 72)
        self.assertEqual(len(writes(device)), 1)

    def test_no_reply_is_unknown_and_never_resent(self):
        session, transport, device, _, _ = build()
        transport.faults.drop_replies = 1
        result = session.write("h_shift", 82)
        self.assertIs(result.outcome, Outcome.UNKNOWN)
        self.assertIsNone(result.readback)
        self.assertIs(session.write("h_shift", 83).outcome, Outcome.NOT_SENT)
        self.assertEqual(len(device.received), 1)
        self.assertEqual(len(writes(device)), 1)

    def test_connection_lost_during_a_write(self):
        session, transport, device, _, _ = build(disconnect_on_send=1)
        result = session.write("h_shift", 82)
        self.assertIs(result.outcome, Outcome.UNKNOWN)
        self.assertIn("connection lost", result.detail)
        self.assertFalse(session.is_open)
        self.assertEqual(device.get("h_shift"), 82)
        self.assertEqual(len(writes(device)), 1)

    def test_unsolicited_value_ahead_of_the_reply(self):
        # A front-panel report resembles a reply, so multiple replies make the write uncertain.
        session, transport, device, _, _ = build()
        address = device.address("h_shift")
        transport.faults.unsolicited_before_reply = [(address, 90)]
        result = session.write("h_shift", 82)
        self.assertIs(result.outcome, Outcome.UNKNOWN)
        self.assertTrue(result.contended)
        self.assertEqual(result.reply, 90)
        self.assertEqual(result.readback, 82)

    def test_update_after_readback_in_same_batch_wins(self):
        session, _, device, _, _ = build()
        address = device.address("h_shift")
        handle = device.handle

        def change_with_readback(packet):
            replies = handle(packet)
            if packet.is_read and packet.address == address:
                device.set("h_shift", 95)
                return replies + [device.reply(address, 95)]
            return replies

        device.handle = change_with_readback
        result = session.write("h_shift", 82)
        self.assertIs(result.outcome, Outcome.UNKNOWN)
        self.assertTrue(result.contended)
        self.assertEqual(result.final, 95)
        self.assertEqual(session.cache.get(address).value, 95)
        self.assertEqual(len(writes(device)), 1)

    def test_contended_difference_is_unknown_not_clamped(self):
        session, transport, device, _, _ = build()
        device.limits["h_shift"] = (-200, 200)
        transport.front_panel("h_shift", 60)
        session.pump(0.1)
        result = session.write("h_shift", 500)
        self.assertIs(result.outcome, Outcome.UNKNOWN)
        self.assertTrue(result.contended)

    def test_change_after_the_reply_is_unknown(self):
        session, transport, device, _, _ = build()
        transport.front_panel("h_shift", 95, delay=0.015)
        result = session.write("h_shift", 82)
        self.assertIs(result.outcome, Outcome.UNKNOWN)
        self.assertEqual(result.readback, 95)

    def test_policy_refuses_before_sending(self):
        session, transport, _, _, _ = build(policy=WritePolicy())
        with self.assertRaises(NotPermitted):
            session.write("h_shift", 80)
        session.policy = WritePolicy(enabled=True)
        for key, value in (("output_resolution", 3), ("preset_load", 1), ("image_to_adjust", 2),
                           ("source_resolution", 3)):
            with self.subTest(key=key), self.assertRaises(NotPermitted):
                session.write(key, value)
        session.policy = ALL
        for key in ("preset_store", "preset_erase", "store_settings", "h_active", "interlaced", "baud_rate",
                    "emulate_button"):
            with self.subTest(key=key), self.assertRaises(NotPermitted):
                session.write(key, 1)
        self.assertEqual(transport.sent, [])

    def test_preset_load_is_acknowledged_and_reports_its_changes(self):
        session, _, device, _, events = build(policy=ALL)
        device.presets[1] = {device.address("h_shift"): 22, device.address("v_shift"): 4}
        result = session.write("preset_load", 1)
        self.assertIs(result.outcome, Outcome.ACKNOWLEDGED)
        session.pump(0.1)
        updates = {event.key: event.value for event in events if isinstance(event, DeviceUpdate)}
        self.assertEqual(updates, {"h_shift": 22, "v_shift": 4})

    def test_source_setting_write(self):
        session, _, device, _, _ = build()
        result = session.write("aspect_correct", 1, source="RGB2")
        self.assertIs(result.outcome, Outcome.CONFIRMED)
        self.assertEqual(device.get("aspect_correct", source=0x11), 1)
        self.assertEqual(device.get("aspect_correct", source=0x10), 0)


class StateTests(unittest.TestCase):
    def test_values_are_stale_after_disconnect_and_in_a_new_generation(self):
        session, transport, _, clock, _ = build()
        address = session.read("h_shift").address
        session.close()
        self.assertIs(session.cache.get(address).status, FieldStatus.STALE)
        again = Session(transport, clock=clock, cache=session.cache, generation=2)
        again.open()
        self.assertIs(again.cache.get(address).status, FieldStatus.STALE)
        self.assertEqual(again.read("h_shift").generation, 2)
        self.assertIs(again.cache.get(address).status, FieldStatus.KNOWN)

    def test_fields_age_out(self):
        session, _, _, clock, _ = build()
        address = session.read("h_shift").address
        self.assertIs(session.cache.get(address, max_age=10).status, FieldStatus.KNOWN)
        clock.advance(11)
        self.assertIs(session.cache.get(address, max_age=10).status, FieldStatus.STALE)
        self.assertEqual(session.cache.get(address, max_age=10).value, 72)

    def test_reports_from_an_ended_generation_are_ignored(self):
        session, _, _, _, _ = build()
        address = REGISTRY.get("h_shift").address()
        session.cache.begin(2)
        session.cache.report(address, 5, Origin.REPLY, 1)
        self.assertIs(session.cache.get(address).status, FieldStatus.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
