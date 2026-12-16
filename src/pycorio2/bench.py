"""Explicit, supervised one-field write/readback/restore workflow."""
import json
import sys
from typing import Any, Callable

from .client import Corio2
from .errors import CorioError, UnstableSnapshot
from .fields import GEOMETRY_WRITE_RANGES


def _state(profile: dict[str, Any]) -> dict[str, Any]:
    return {key: profile[key] for key in ("identity", "context", "geometry")}


def geometry_bench(client: Corio2, field: str, *, delta: int | None = None,
                   value: int | None = None, prompt: Callable[[str], str] = input,
                   report: Callable[[str], None] = lambda msg: print(msg, file=sys.stderr, flush=True)
                   ) -> dict[str, Any]:
    """Perform only explicitly confirmed writes; never auto-restore on errors."""
    if field not in GEOMETRY_WRITE_RANGES:
        raise ValueError(f"Unsupported bench field: {field}")
    if (delta is None) == (value is None):
        raise ValueError("Choose exactly one of delta or value")
    report("Capturing initial state; keep the input and front panel unchanged...")
    before = client.capture("Before bench test")
    original = before["geometry"][field]
    target = original + delta if delta is not None else value
    low, high = GEOMETRY_WRITE_RANGES[field]
    if type(target) is not int or not low <= target <= high or not low <= original <= high:
        raise ValueError(f"Both original and target must be in {low}..{high}")
    if target == original:
        raise ValueError("Choose a target different from the original")
    report(json.dumps(_state(before), indent=2))
    report(f"Test {field}: {original} -> {target}. Keep display timing fixed.")
    if prompt("Type TEST to authorize this single write: ").strip() != "TEST":
        return {"status": "cancelled", "writes_attempted": 0}
    # Check all fields again after the user has approved; not an atomic transaction.
    report("Checking for changes since the baseline...")
    if _state(client.capture("Pre-write check")) != _state(before):
        raise UnstableSnapshot("Configuration changed; no test write sent")
    try:
        report(f"Writing {target}; original value was {original}.")
        client.set_geometry(field, target, expected_current=original,
                            expected_context=before["context"])
        report("Readback matched. Inspect the CRT. Capturing post-write state...")
        after = client.capture("After bench write")
        expected = _state(before)
        expected["geometry"] = dict(expected["geometry"], **{field: target})
        if _state(after) != expected:
            report("Unexpected change detected; observed state follows:")
            report(json.dumps(_state(after), indent=2))
            raise UnstableSnapshot("Test may have changed other settings; inspect manually")
        visible = prompt("Did the expected visual effect occur? [yes/no/not-observed]: ").strip().lower()
        if visible not in ("yes", "no", "not-observed"):
            visible = "not-observed"
        if prompt(f"Type RESTORE to write the original {field}={original}: ").strip() != "RESTORE":
            return {"status": "restore_declined", "field": field, "original": original,
                    "observed": target, "visual_effect": visible}
        report("Checking full state before restoring...")
        if _state(client.capture("Pre-restore check")) != expected:
            raise UnstableSnapshot("Configuration changed; no restore write sent")
        client.set_geometry(field, original, expected_current=target,
                            expected_context=before["context"])
        report("Checking restored configuration...")
        restored = client.capture("After restoration")
        if _state(restored) != _state(before):
            report(json.dumps(_state(restored), indent=2))
            raise UnstableSnapshot("Restoration readback differs; inspect manually")
        return {"status": "restored", "field": field, "original": original,
                "tested": target, "visual_effect": visible, "readback_verified": True,
                "captured_state_restored": True}
    except BaseException:
        report(f"Test interrupted or uncertain. No automatic replay. Inspect {field} "
               f"and other settings on the unit; original was {original}.")
        raise


def shrink_dependency_bench(
    client: Corio2, *,
    prompt: Callable[[str], str] = input,
    report: Callable[[str], None] = lambda msg: print(msg, file=sys.stderr, flush=True),
) -> dict[str, Any]:
    """Test documented shrink enable before changing H shrink, and restore.

    Only the 0/100/100 starting configuration is accepted. The test preserves
    Advanced mode and timing context, and never auto-restores on errors.
    """
    report("Capturing initial state; keep the signal and front panel unchanged...")
    before = _state(client.capture("Before shrink dependency test"))
    if any(before["geometry"][field] != expected for field, expected in (
        ("shrink_enable", 0), ("horizontal_shrink", 100), ("vertical_shrink", 100)
    )):
        report(json.dumps(before, indent=2))
        raise ValueError("Expected shrink disabled with H/V shrink both 100%; no writes sent")
    enabled = {**before, "geometry": {**before["geometry"], "shrink_enable": 1}}
    tested = {**enabled, "geometry": {**enabled["geometry"], "horizontal_shrink": 80}}
    report(json.dumps(before, indent=2))
    report("Test sequence: shrink_enable 0 -> 1, then horizontal_shrink 100 -> 80. "
           "No timing/mode changes. Observe the image.")
    if prompt("Type TEST to authorize both test writes: ").strip() != "TEST":
        return {"status": "cancelled", "writes_attempted": 0}

    def check(name: str, expected: dict[str, Any]) -> None:
        report(f"Checking full captured state: {name}...")
        current = _state(client.capture(name))
        if current != expected:
            report("Unexpected state:")
            report(json.dumps(current, indent=2))
            raise UnstableSnapshot(f"Unexpected state during {name}; no further writes sent")

    check("Pre-test check", before)
    try:
        report("Enabling shrink at H/V 100%...")
        client.set_geometry("shrink_enable", 1, expected_current=0,
                            expected_context=before["context"])
        check("After enabling shrink", enabled)
        report("Setting horizontal shrink to 80%; observe the change now...")
        client.set_geometry("horizontal_shrink", 80, expected_current=100,
                            expected_context=before["context"])
        check("After horizontal shrink", tested)
        visual = prompt("Did the image become narrower? [yes/no/not-observed]: ").strip().lower()
        if visual not in ("yes", "no", "not-observed"):
            visual = "not-observed"
        result = {"test": "shrink_enable_dependency",
                  "original": {"shrink_enable": 0, "horizontal_shrink": 100},
                  "tested": {"shrink_enable": 1, "horizontal_shrink": 80},
                  "visual_effect": visual, "readback_verified": True}
        if prompt("Type RESTORE to restore horizontal shrink to 100%, then disable shrink: ").strip() != "RESTORE":
            return {**result, "status": "restore_declined", "captured_state_restored": False}
        check("Pre-restore check", tested)
        report("Restoring horizontal shrink to 100%...")
        client.set_geometry("horizontal_shrink", 100, expected_current=80,
                            expected_context=before["context"])
        check("After restoring horizontal shrink", enabled)
        report("Restoring shrink enable to 0...")
        client.set_geometry("shrink_enable", 0, expected_current=1,
                            expected_context=before["context"])
        check("Final restoration check", before)
        return {**result, "status": "restored", "captured_state_restored": True}
    except BaseException:
        report("Test interrupted or uncertain. No automatic replay. Original shrink_enable=0, "
               "horizontal_shrink=100, vertical_shrink=100. Inspect the unit before further writes.")
        raise
