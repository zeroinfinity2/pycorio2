import json
import unittest

from pycorio2.driver import profile as profiles, resolutions
from pycorio2.driver.errors import NotPermitted, ValidationError
from pycorio2.driver.profile import Match, Profile, Setting, Severity, StepStatus
from pycorio2.driver.registry import REGISTRY
from pycorio2.driver.session import C2_6104A_IDENTITY, Outcome, Session, WritePolicy
from pycorio2.driver.simulator import FakeClock, Faults, LoopbackTransport, SimulatedCorio
from pycorio2.driver.state import FieldStatus


PROFILE_WRITES = WritePolicy(enabled=True, allow_high_impact=True)


def build(policy=WritePolicy()):
    clock = FakeClock()
    device = SimulatedCorio()
    device.set("aspect_adjust", 0)  # Simple, so that a profile has the mode to change as well.
    transport = LoopbackTransport(device, clock=clock, faults=Faults())
    session = Session(transport, clock=clock, policy=policy)
    session.open()
    return session, transport, device


def writes(device):
    return [packet for packet in device.received if not packet.is_read]


def stardew(**changes):
    """The maintainer's Stardew Valley settings as raw values, on the simulated unit.

    Shrink 89/96 % needs Advanced aspect adjust. The input timing is a prerequisite
    the driver only checks. Resolution entries are the simulator's.
    """
    settings = {
        "output_resolution": Setting("output_resolution", 5, output=1, label="720x240"),
        "h_shift": Setting("h_shift", 22, window="A", output=1),
        "v_shift": Setting("v_shift", 4, window="A", output=1),
        "aspect_adjust": Setting("aspect_adjust", 1, window="A", output=1, label="Advanced"),
        "shrink_enable": Setting("shrink_enable", 1, window="A", output=1, label="On"),
        "shrink_h": Setting("shrink_h", 89, window="A", output=1),
        "shrink_v": Setting("shrink_v", 96, window="A", output=1),
        "aspect_correct": Setting("aspect_correct", 0, source=0x11, label="Fill"),
        "smoothing": Setting("smoothing", 0, window="A", output=1, label="Off"),
    }
    settings.update(changes)
    return Profile("Stardew Valley", tuple(settings.values()),
                   (Setting("source_resolution", 10, window="A", output=1, label="PC 1280x960"),))


class CaptureTests(unittest.TestCase):
    def test_capture_only_reads(self):
        session, _, device = build()
        captured = profiles.capture(session, "Current")
        self.assertEqual(writes(device), [])
        keys = {item.key for item in captured.settings}
        self.assertTrue({"output_resolution", "window_source", "h_shift", "shrink_h", "aspect_correct",
                         "smoothing"} <= keys)
        source = next(item for item in captured.settings if item.key == "aspect_correct")
        self.assertEqual(source.source, 0x11)
        self.assertEqual(captured.prerequisites[0].key, "source_resolution")
        self.assertEqual(captured.firmware, 0x23A)
        self.assertEqual(captured.omitted, ())

    def test_unreadable_settings_are_listed_not_dropped(self):
        session, _, device = build()
        del device.values[device.address("smoothing")]
        captured = profiles.capture(session, "Current")
        self.assertNotIn("smoothing", {item.key for item in captured.settings})
        self.assertEqual([(item.key, item.reason.split(":")[0]) for item in captured.omitted],
                         [("smoothing", "rejected")])
        problems = profiles.validate(captured)
        self.assertIn(("smoothing", Severity.WARNING), [(item.key, item.severity) for item in problems])

    def test_json_round_trip(self):
        session, _, _ = build()
        captured = profiles.capture(session, "Current")
        loaded = Profile.loads(captured.dumps())
        self.assertEqual(loaded, captured)
        data = json.loads(captured.dumps())
        self.assertEqual((data["format"], data["version"]), ("rackio.corio.profile", 1))
        self.assertIn({"key": "aspect_correct", "value": 0, "source": "RGB2", "label": "Fill"}, data["settings"])


class FileValidationTests(unittest.TestCase):
    def document(self, **changes):
        data = stardew().to_json()
        data.update(changes)
        return data

    def test_strict_loading(self):
        Profile.from_json(self.document())
        bad = (
            {"format": "other"}, {"version": 2}, {"name": ""}, {"surprise": 1},
            {"settings": [{"key": "nonsense", "value": 1}]},
            {"settings": [{"key": "aspect_correct", "value": 0}]},
            {"settings": [{"key": "h_shift", "value": "22"}]},
            {"settings": [{"key": "h_shift", "value": 1, "source": "RGB1"}]},
            {"settings": [{"key": "h_shift", "value": 1, "colour": 1}]},
            {"settings": [{"key": "h_shift", "value": 1}, {"key": "h_shift", "value": 2, "window": "A"}]},
        )
        for change in bad:
            with self.subTest(change=change), self.assertRaises(ValidationError):
                Profile.from_json(self.document(**change))
        with self.assertRaises(ValidationError):
            Profile.loads("{not json")

    def test_validation_problems(self):
        problem_profile = Profile("Bad", (
            Setting("source_resolution", 3, window="A", output=1),
            Setting("preset_store", 1),
            Setting("preset_load", 1),
            Setting("shrink_h", 120, window="A", output=1),
            Setting("zoom_v", 200, window="A", output=1),
        ))
        problems = {(item.key, item.severity) for item in profiles.validate(problem_profile)}
        for key in ("source_resolution", "preset_store", "preset_load", "shrink_h"):
            self.assertIn((key, Severity.ERROR), problems)
        self.assertIn(("zoom_v", Severity.WARNING), problems)
        self.assertEqual(profiles.validate(stardew()), [])


class PlanTests(unittest.TestCase):
    def test_compare_distinguishes_unknown_from_different(self):
        session, _, _ = build()
        target = stardew()
        current = profiles.read_current(session, target)
        rows = {row.setting.key: row.status for row in profiles.compare(target, current)}
        self.assertEqual(rows["output_resolution"], Match.MATCH)
        self.assertEqual(rows["h_shift"], Match.DIFFERENT)
        session.close()
        stale = session.cache.snapshot()
        self.assertTrue(all(row.status is Match.UNKNOWN for row in profiles.compare(target, stale)))

    def test_dry_run_orders_writes_and_sends_nothing(self):
        session, _, device = build()
        target = stardew()
        prepared = profiles.plan(target, profiles.read_current(session, target))
        self.assertEqual([step.setting.key for step in prepared.steps],
                         ["aspect_adjust", "shrink_enable", "shrink_h", "shrink_v", "h_shift", "v_shift", "smoothing"])
        self.assertEqual({item.key for item in prepared.unchanged}, {"output_resolution", "aspect_correct"})
        self.assertFalse(prepared.blocked)
        self.assertEqual(writes(device), [])

    def test_prerequisite_mismatch_blocks(self):
        session, _, device = build()
        device.set("source_resolution", 3, window="A")
        target = stardew()
        prepared = profiles.plan(target, profiles.read_current(session, target))
        self.assertTrue(prepared.blocked)
        self.assertIn("prerequisite", " ".join(item.message for item in prepared.problems))


class ApplyTests(unittest.TestCase):
    def prepare(self, target=None, policy=PROFILE_WRITES):
        session, transport, device = build(policy)
        target = target or stardew()
        prepared = profiles.plan(target, profiles.read_current(session, target))
        return session, transport, device, prepared

    def test_applies_in_order_with_verification(self):
        session, _, device, prepared = self.prepare()
        report = profiles.apply(session, prepared)
        self.assertIs(report.outcome, Outcome.CONFIRMED, report.detail)
        self.assertTrue(all(step.status is StepStatus.CONFIRMED for step in report.steps))
        self.assertEqual([REGISTRY.for_address(packet.address).key for packet in writes(device)],
                         [step.setting.key for step in prepared.steps])
        for key, value in (("h_shift", 22), ("v_shift", 4), ("shrink_h", 89), ("shrink_v", 96), ("smoothing", 0),
                           ("aspect_adjust", 1)):
            self.assertEqual(device.get(key), value)
        recovery = {item.key: item.value for item in report.recovery.settings}
        self.assertEqual(recovery["h_shift"], 72)
        self.assertEqual(recovery["smoothing"], 3)

    def test_the_recovery_snapshot_is_kept_before_any_write_or_nothing_is_sent(self):
        session, _, device, prepared = self.prepare()
        kept = []
        report = profiles.apply(session, prepared, keep_recovery=lambda snapshot: kept.append(
            (snapshot, list(writes(device)))))
        self.assertIs(report.outcome, Outcome.CONFIRMED, report.detail)
        self.assertEqual(kept[0][1], [])                     # kept before the first write
        self.assertEqual(kept[0][0], report.recovery)

        session, _, device, prepared = self.prepare()

        def refuse(snapshot):
            raise OSError("disk full")
        report = profiles.apply(session, prepared, keep_recovery=refuse)
        self.assertIs(report.outcome, Outcome.NOT_SENT)
        self.assertIn("disk full", report.detail)
        self.assertEqual(writes(device), [])

    def test_policy_must_allow_every_write_before_any_is_sent(self):
        session, _, device, prepared = self.prepare(stardew(output_resolution=Setting(
            "output_resolution", 3, output=1)), policy=WritePolicy(enabled=True))
        report = profiles.apply(session, prepared)
        self.assertIs(report.outcome, Outcome.NOT_SENT)
        self.assertIn("high-impact", report.detail)
        self.assertEqual(writes(device), [])

    def test_interrupted_application_is_partial_and_not_restored(self):
        session, transport, device, prepared = self.prepare()
        original = device.received.copy()
        # aspect_adjust, shrink_enable and shrink_h succeed, then shrink_v gets no reply.
        count = {"n": 0}
        handle = device.handle

        def flaky(packet):
            responses = handle(packet)
            if not packet.is_read:
                count["n"] += 1
                if count["n"] == 4:
                    transport.faults.drop_replies = 1
            return responses

        device.handle = flaky
        report = profiles.apply(session, prepared)
        self.assertIs(report.outcome, Outcome.PARTIAL)
        statuses = [step.status for step in report.steps]
        self.assertEqual(statuses, [StepStatus.CONFIRMED, StepStatus.CONFIRMED, StepStatus.CONFIRMED,
                                    StepStatus.UNKNOWN, StepStatus.NOT_ATTEMPTED, StepStatus.NOT_ATTEMPTED,
                                    StepStatus.NOT_ATTEMPTED])
        self.assertEqual([step.setting.key for step in report.changed],
                         ["aspect_adjust", "shrink_enable", "shrink_h"])
        self.assertEqual([step.setting.key for step in report.uncertain], ["shrink_v"])
        self.assertEqual(len([packet for packet in device.received[len(original):] if not packet.is_read]), 4)
        back = profiles.recovery_plan(report, profiles.read_current(session, report.recovery))
        self.assertFalse(back.blocked)
        self.assertEqual([step.setting.key for step in back.steps],
                         ["shrink_h", "shrink_v", "shrink_enable", "aspect_adjust"])
        self.assertEqual({step.setting.key: step.setting.value for step in back.steps},
                         {"aspect_adjust": 0, "shrink_enable": 0, "shrink_h": 100, "shrink_v": 100})

    def test_stops_when_state_changed_since_the_plan(self):
        session, _, device, prepared = self.prepare()
        device.set("h_shift", 30)
        report = profiles.apply(session, prepared)
        self.assertIs(report.outcome, Outcome.NOT_SENT)
        changed = next(step for step in report.steps if step.status is StepStatus.CHANGED)
        self.assertEqual(changed.setting.key, "h_shift")
        self.assertEqual(device.get("h_shift"), 30)
        self.assertEqual(writes(device), [])

    def test_a_previously_matching_setting_must_still_match_before_any_write(self):
        session, _, device, prepared = self.prepare()
        device.set("output_resolution", 3)
        report = profiles.apply(session, prepared)
        self.assertIs(report.outcome, Outcome.NOT_SENT)
        self.assertIn("output_resolution", report.detail)
        self.assertEqual(writes(device), [])

    def test_clamped_value_stops_the_run(self):
        session, _, device, prepared = self.prepare()
        device.limits["shrink_h"] = (95, 100)
        report = profiles.apply(session, prepared)
        self.assertIs(report.outcome, Outcome.PARTIAL)
        self.assertIs(report.steps[2].status, StepStatus.CLAMPED)
        self.assertEqual(report.steps[2].after, 95)

    def test_first_step_rejected_is_rejected(self):
        session, transport, device, prepared = self.prepare()
        transport.faults.refuse_next = 1 + len(prepared.prerequisites) + len(prepared.steps)
        report = profiles.apply(session, prepared)
        self.assertIs(report.outcome, Outcome.NOT_SENT)
        self.assertIn("prerequisite", report.detail)

    def after_last_write(self, device, prepared, action):
        """Run action once the device has handled the plan's last write and its readback."""
        handle, seen = device.handle, []

        def hooked(packet):
            replies = handle(packet)
            seen.append(packet)
            last = prepared.steps[-1].setting.address()
            if len(seen) > 1 and packet.is_read and packet.address == last == seen[-2].address \
                    and not seen[-2].is_read:
                action()
            return replies
        device.handle = hooked

    def test_a_setting_moved_by_a_later_write_leaves_the_outcome_unknown(self):
        for key, value, written in (("shrink_h", 90, True), ("output_resolution", 3, False)):
            with self.subTest(key=key):
                session, _, device, prepared = self.prepare()
                self.after_last_write(device, prepared, lambda: device.set(key, value))
                report = profiles.apply(session, prepared)
                self.assertIs(report.outcome, Outcome.UNKNOWN)
                self.assertIn(f"{key} is {value}", report.detail)
                self.assertEqual([item.setting.key for item in report.moved], [key])
                self.assertEqual([item.setting.key for item in report.uncertain], [key] if written else [])
                self.assertEqual(len(writes(device)), len(prepared.steps))  # Nothing is written again.
                back = profiles.recovery_plan(report, profiles.read_current(session, report.recovery))
                self.assertIn(key, [item.key for item in back.profile.settings])

    def test_a_profile_that_cannot_be_read_again_is_unknown(self):
        for fault in ("silent", "lost"):
            with self.subTest(fault=fault):
                session, transport, device, prepared = self.prepare()
                self.after_last_write(device, prepared, lambda: (
                    setattr(device, "silent", {"v_shift"}) if fault == "silent"
                    else setattr(transport.faults, "disconnect_on_send", 1)))
                report = profiles.apply(session, prepared)
                self.assertIs(report.outcome, Outcome.UNKNOWN)
                self.assertIn("v_shift was not read", report.detail)
                self.assertIsNotNone(report.recovery)

    def test_the_wrong_unit_is_refused_before_anything_is_kept_or_written(self):
        session, _, device, prepared = self.prepare()
        session.expected_identity = C2_6104A_IDENTITY
        device.set("board_type", 1)
        kept = []
        report = profiles.apply(session, prepared, keep_recovery=kept.append)
        self.assertIs(report.outcome, Outcome.NOT_SENT)
        self.assertIn("board_type is 1", report.detail)
        self.assertEqual((kept, writes(device)), ([], []))

    def test_blocked_plan_sends_nothing(self):
        session, _, device = build(PROFILE_WRITES)
        device.set("source_resolution", 3, window="A")
        target = stardew()
        prepared = profiles.plan(target, profiles.read_current(session, target))
        report = profiles.apply(session, prepared)
        self.assertIs(report.outcome, Outcome.NOT_SENT)
        self.assertEqual(writes(device), [])


class ShrinkOrderTests(unittest.TestCase):
    """Shrink on: enable, then the levels. Off: the levels to 100 %, then disable."""

    def bench(self, enable=0, h=100, v=100, mode=1):
        session, transport, device = build(PROFILE_WRITES)
        for key, value in (("shrink_enable", enable), ("shrink_h", h), ("shrink_v", v), ("aspect_adjust", mode)):
            device.set(key, value)
        return session, transport, device

    def plan(self, session, **values):
        target = Profile("Shrink", tuple(Setting(key, value, window="A", output=1) for key, value in values.items()))
        return profiles.plan(target, profiles.read_current(session, target))

    def test_turning_on_enables_first(self):
        session, _, device = self.bench()
        report = profiles.apply(session, self.plan(session, shrink_h=89, shrink_v=96, shrink_enable=1))
        self.assertIs(report.outcome, Outcome.CONFIRMED, report.detail)
        self.assertEqual([step.setting.key for step in report.steps], ["shrink_enable", "shrink_h", "shrink_v"])

    def test_turning_off_restores_the_levels_first(self):
        session, _, device = self.bench(enable=1, h=89, v=96)
        report = profiles.apply(session, self.plan(session, shrink_enable=0, shrink_h=100, shrink_v=100, h_shift=80))
        self.assertIs(report.outcome, Outcome.CONFIRMED, report.detail)
        self.assertEqual([REGISTRY.for_address(packet.address).key for packet in writes(device)],
                         ["shrink_h", "shrink_v", "shrink_enable", "h_shift"])

    def test_leaving_advanced_waits_until_shrink_is_off(self):
        session, _, device = self.bench(enable=1, h=89)
        report = profiles.apply(session, self.plan(session, aspect_adjust=0, shrink_enable=0, shrink_h=100))
        self.assertIs(report.outcome, Outcome.CONFIRMED, report.detail)
        self.assertEqual([step.setting.key for step in report.steps], ["shrink_h", "shrink_enable", "aspect_adjust"])

    def test_a_change_the_bench_has_not_tried_is_refused(self):
        cases = (
            ("on from 89 %", dict(h=89), dict(shrink_enable=1), "shrink_h"),
            ("on from 89 %, even back to 100", dict(h=89), dict(shrink_enable=1, shrink_h=100), "shrink_h"),
            ("off to 89 %", dict(enable=1), dict(shrink_enable=0, shrink_h=89), "shrink_h"),
            ("off with V left at 96 %", dict(enable=1, v=96), dict(shrink_enable=0, shrink_h=100), "shrink_v"),
            ("on in Simple", dict(mode=0), dict(shrink_enable=1), "aspect_adjust"),
            ("on into Simple", dict(), dict(shrink_enable=1, aspect_adjust=0), "aspect_adjust"),
            ("off in Simple", dict(enable=1, mode=0), dict(shrink_enable=0), "aspect_adjust"),
        )
        for name, state, values, key in cases:
            with self.subTest(name):
                session, _, device = self.bench(**state)
                prepared = self.plan(session, **values)
                self.assertTrue(prepared.blocked)
                self.assertIn(key, " ".join(item.message for item in prepared.problems))
                self.assertIs(profiles.apply(session, prepared).outcome, Outcome.NOT_SENT)
                self.assertEqual(writes(device), [])

    def test_an_unread_shrink_state_is_refused(self):
        for silent in ("shrink_enable", "shrink_v", "aspect_adjust"):
            with self.subTest(silent):
                session, _, device = self.bench()
                device.silent = {silent}
                self.assertTrue(self.plan(session, shrink_enable=1).blocked)

    def test_a_level_moved_since_the_plan_stops_the_change(self):
        for values in (dict(shrink_enable=1), dict(shrink_enable=1, shrink_h=89)):
            with self.subTest(values=values):
                session, _, device = self.bench()
                prepared = self.plan(session, **values)
                self.assertFalse(prepared.blocked)
                device.set("shrink_h", 89)
                report = profiles.apply(session, prepared)
                self.assertIs(report.outcome, Outcome.NOT_SENT)
                self.assertEqual(writes(device), [])

    def test_no_check_when_shrink_enable_does_not_change(self):
        session, _, _ = self.bench(enable=1, h=89, v=96)
        prepared = self.plan(session, shrink_enable=1, shrink_h=80, shrink_v=80)
        self.assertEqual((prepared.blocked, prepared.requires), (False, ()))

    def test_recovery_goes_back_in_the_right_order(self):
        session, _, device = self.bench()
        report = profiles.apply(session, self.plan(session, shrink_enable=1, shrink_h=89, shrink_v=96))
        back = profiles.recovery_plan(report, profiles.read_current(session, report.recovery))
        self.assertFalse(back.blocked)
        self.assertEqual([step.setting.key for step in back.steps], ["shrink_h", "shrink_v", "shrink_enable"])

    def test_shrink_set_with_shrink_off_warns(self):
        def warned(**values):
            target = Profile("Shrink", tuple(Setting(key, value, window="A", output=1)
                                             for key, value in values.items()))
            return {item.key for item in profiles.validate(target)
                    if item.severity is Severity.WARNING and "shrink_enable" in item.message}
        self.assertEqual(warned(aspect_adjust=1, shrink_enable=0, shrink_h=89, shrink_v=100), {"shrink_h"})
        self.assertEqual(warned(aspect_adjust=1, shrink_v=96), {"shrink_v"})
        self.assertEqual(warned(aspect_adjust=1, shrink_enable=1, shrink_h=89), set())


class ResolutionTests(unittest.TestCase):
    def test_unreadable_count_aborts_full_export_before_touching_selector(self):
        session, transport, device = build(WritePolicy(enabled=True, allow_selectors=True))
        transport.faults.drop_replies = 1
        with self.assertRaisesRegex(resolutions.Interrupted, "cannot read the resolution count") as caught:
            resolutions.read_database(session)
        self.assertEqual(caught.exception.export.entries, ())
        self.assertEqual(writes(device), [])

        export = resolutions.read_database(session, [2])
        self.assertEqual([entry.id for entry in export.entries], [2])
        self.assertIsNone(export.count)
        self.assertTrue(export.selector_restored)

    def test_reading_needs_the_selector_permission(self):
        session, transport, device = build(WritePolicy(enabled=True))
        with self.assertRaises(NotPermitted):
            resolutions.read_database(session)
        self.assertEqual(writes(device), [])

    def test_reads_entries_and_restores_the_selector(self):
        session, _, device = build(WritePolicy(enabled=True, allow_selectors=True))
        export = resolutions.read_database(session)
        self.assertEqual([entry.id for entry in export.entries], [1, 2, 3, 4, 5, 6])
        self.assertEqual(export.entries[4].label, "720x240p 60.05Hz")
        self.assertTrue(export.selector_restored)
        self.assertEqual(device.get("image_to_adjust"), 5)
        self.assertEqual(device.nonvolatile_writes, [])
        self.assertEqual({REGISTRY.for_address(packet.address).key for packet in writes(device)},
                         {"image_to_adjust"})
        self.assertEqual(resolutions.Export.loads(export.dumps()).entries, export.entries)

    def test_missing_entries_are_listed(self):
        session, _, device = build(WritePolicy(enabled=True, allow_selectors=True))
        export = resolutions.read_database(session, [2, 9])
        self.assertEqual(([entry.id for entry in export.entries], export.missing), ([2], (9,)))
        self.assertEqual(device.get("image_to_adjust"), 5)

    def test_front_panel_selector_change_stops_the_read(self):
        session, transport, device = build(WritePolicy(enabled=True, allow_selectors=True))
        for delay in (0.05, 0.3):
            with self.subTest(delay=delay):
                device.set("image_to_adjust", 5)
                transport.front_panel("image_to_adjust", 3, delay=delay)
                with self.assertRaises(resolutions.Interrupted) as caught:
                    resolutions.read_database(session)
                self.assertIn("someone else", str(caught.exception))
                export = caught.exception.export
                self.assertFalse(export.selector_restored)
                self.assertIn("left as the other user set it", export.notes)
                # No restore write is sent over the other user's choice.
                selector = device.address("image_to_adjust")
                self.assertNotIn(5, [packet.payload for packet in writes(device) if packet.address == selector])
                device.received.clear()
                self.assertEqual(device.nonvolatile_writes, [])
                session.pump(2.0)

    def test_restores_after_a_failed_read(self):
        session, transport, device = build(WritePolicy(enabled=True, allow_selectors=True))
        original = device.handle

        def lose_timing(packet):
            if packet.is_read and REGISTRY.for_address(packet.address).key == "v_sync" \
                    and device.get("image_to_adjust") == 2:
                return []
            return original(packet)

        device.handle = lose_timing
        with self.assertRaises(resolutions.Interrupted) as caught:
            resolutions.read_database(session)
        self.assertIn("entry 2: v_sync no_reply", str(caught.exception))
        self.assertEqual([entry.id for entry in caught.exception.export.entries], [1])
        self.assertTrue(caught.exception.export.selector_restored)
        self.assertEqual(device.get("image_to_adjust"), 5)

    def test_timing_data_is_never_written(self):
        session, _, device = build(WritePolicy(enabled=True, allow_selectors=True, allow_actions=True,
                                               allow_high_impact=True))
        for key in ("h_active", "v_active", "h_freq_coarse", "interlaced", "sync_polarity"):
            with self.assertRaises(NotPermitted):
                session.write(key, 100)
        self.assertEqual(writes(device), [])

    def test_diff(self):
        session, _, device = build(WritePolicy(enabled=True, allow_selectors=True))
        before = resolutions.read_database(session)
        device.resolutions[6]["h_active"] = 1440
        del device.resolutions[1]
        device.resolutions[7] = dict(device.resolutions[5])
        after = resolutions.read_database(session, [1, 2, 3, 4, 5, 6, 7])
        changes = [(item.id, item.change, item.fields) for item in resolutions.diff(before, after)]
        self.assertEqual(changes, [(1, "removed", ()), (6, "changed", ("h_active",)), (7, "added", ())])


if __name__ == "__main__":
    unittest.main()
