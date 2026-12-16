"""Versioned geometry profiles and guarded restoration for the tested C2-6104A."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any, Mapping
import uuid

from .client import Corio2
from .batch import BatchMonitor, precheck_write, write_and_verify
from .errors import CorioError, UnsupportedOperation, UnstableSnapshot
from .fields import (CONTEXT_FIELDS, GEOMETRY_FIELDS, GEOMETRY_WRITE_RANGES,
                     IDENTITY_FIELDS, SourceAspect)

Profile = dict[str, Any]
TESTED_IDENTITY = {"product_id": 118, "board_id": 94, "firmware": 570}
_PROFILE_KEYS = {"schema_version", "name", "captured_at", "identity", "window",
                 "output", "timing_identity_verified", "context", "geometry"}
_ID = re.compile(r"[a-f0-9]{32}\Z")
_MAX_FILE_BYTES = 262144


def _integers(data: Any, names: tuple[str, ...], label: str) -> dict[str, int]:
    if type(data) is not dict or set(data) != set(names):
        raise ValueError(f"Invalid {label} fields")
    if any(type(value) is not int for value in data.values()):
        raise ValueError(f"{label} must contain integer values")
    return dict(data)


def validate_profile(data: Any) -> Profile:
    """Validate and copy the prior capture schema, without changing raw meanings."""
    if type(data) is not dict or set(data) != _PROFILE_KEYS:
        raise ValueError("Unrecognized profile shape; expected schema version 1")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValueError("Unsupported schema version")
    name = data["name"]
    if (not isinstance(name, str) or not name.strip() or len(name) > 128
            or any(ord(c) < 32 or ord(c) == 127 for c in name)):
        raise ValueError("Profile name must contain 1–128 printable characters")
    if not isinstance(data["captured_at"], str):
        raise ValueError("Missing capture timestamp")
    if datetime.fromisoformat(data["captured_at"]).utcoffset() is None:
        raise ValueError("Capture timestamp must include a timezone")
    if (data["window"] != "A" or type(data["output"]) is not int
            or data["output"] != 1 or data["timing_identity_verified"] is not False):
        raise ValueError("Only Window A / output 1 and unverified timing identity are supported")
    identity = _integers(data["identity"], IDENTITY_FIELDS, "identity")
    context = _integers(data["context"], CONTEXT_FIELDS, "context")
    geometry = _integers(data["geometry"], GEOMETRY_FIELDS, "geometry")
    if any(not 0 <= v <= 0xFFFFFF for v in (*identity.values(), *context.values())):
        raise ValueError("Identity/context value outside raw 24-bit range")
    for field, (low, high) in GEOMETRY_WRITE_RANGES.items():
        if not low <= geometry[field] <= high:
            raise ValueError(f"{field} outside documented range {low}..{high}")
    if not 0 <= geometry["source_aspect"] <= 4 or not 0 <= geometry["aspect_change"] <= 2:
        raise ValueError("Invalid source aspect or aspect change")
    if not 0x10 <= context["window_source"] <= 0x1F:
        raise ValueError("Only RGB/DVI sources can be captured in this schema")
    if any(context[f] not in (0, 1) for f in ("window_enabled", "output_enabled")):
        raise ValueError("Invalid enable flag")
    return {**data, "name": name.strip(), "identity": identity,
            "context": context, "geometry": geometry}


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def read_json(path: Path) -> Any:
    with path.open("rb") as file:
        raw = file.read(_MAX_FILE_BYTES + 1)
    if len(raw) > _MAX_FILE_BYTES:
        raise ValueError("Profile file too large")
    return json.loads(raw, object_pairs_hook=_unique_keys)


class ProfileStore:
    """Immutable local profiles; UUID paths never depend on user display names."""
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser()
        self.backups = self.root / "backups"

    @staticmethod
    def _atomic_create(directory: Path, record: dict[str, Any]) -> str:
        directory.mkdir(parents=True, exist_ok=True)
        profile_id = uuid.uuid4().hex
        dest = directory / f"{profile_id}.json"
        fd, tmp = tempfile.mkstemp(prefix=".pending-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
                json.dump(record, file, indent=2, ensure_ascii=False, allow_nan=False)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            # Hard-link publication is atomic and cannot overwrite on collision.
            # NTFS and conventional local POSIX filesystems support this. Fail
            # closed on filesystems that do not; don't fall back to replacement.
            os.link(tmp, dest)
            if os.name == "posix":
                dirfd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(dirfd)
                finally:
                    os.close(dirfd)
            return profile_id
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass

    def save(self, profile: Profile) -> str:
        return self._atomic_create(self.root, validate_profile(profile))

    def save_backup(self, profile: Profile) -> str:
        return self._atomic_create(self.backups, validate_profile(profile))

    def load(self, profile_id: str, *, backup: bool = False) -> Profile:
        if not isinstance(profile_id, str) or not _ID.fullmatch(profile_id):
            raise ValueError("Invalid profile ID; use the 32-character ID from profile-list")
        root = self.backups if backup else self.root
        path = root / f"{profile_id}.json"
        if path.is_symlink():
            raise ValueError("Symlinked profile files are not supported")
        return validate_profile(read_json(path))

    def list(self, *, backup: bool = False) -> list[dict[str, Any]]:
        root = self.backups if backup else self.root
        if not root.exists():
            return []
        out = []
        for path in root.glob("*.json"):
            # Reject unexpected entries instead of silently losing listed profiles.
            profile = self.load(path.stem, backup=backup)
            out.append({"id": path.stem, "name": profile["name"],
                        "captured_at": profile["captured_at"]})
        return sorted(out, key=lambda record: (record["captured_at"], record["id"]))


def profile_state(profile: Profile) -> dict[str, Any]:
    return {key: profile[key] for key in ("identity", "context", "geometry")}


def compare_profiles(current: Profile, desired: Profile) -> dict[str, Any]:
    """Describe changes and constraints without changing hardware."""
    current, desired = validate_profile(current), validate_profile(desired)
    blockers = []
    if current["identity"] != TESTED_IDENTITY or desired["identity"] != current["identity"]:
        blockers.append("Device identity/firmware mismatch or not the tested identity")
    if current["context"] != desired["context"]:
        blockers.append("Input/output context differs; match source, mode and timing manually")
    context = current["context"]
    if (context["window_source"] != 0x11 or context["aspect_mode"] != 1
            or context["output_type"] != 1 or context["output_enabled"] != 1
            or context["window_enabled"] != 1):
        blockers.append("Only tested RGB/DVI source 0x11, Advanced mode, enabled output/window")
    a, b = current["geometry"], desired["geometry"]
    changes = {f: {"from": a[f], "to": b[f]} for f in GEOMETRY_FIELDS if a[f] != b[f]}
    if "aspect_change" in changes:
        blockers.append("Aspect change writes have not been hardware validated")
    if "source_aspect" in changes and (a["source_aspect"] not in (0, 1)
                                        or b["source_aspect"] not in (0, 1)):
        blockers.append("Only Fill/Aspect source correction writes are validated")
    # Bench-verified transition was enabled at 100/100, width/height changed,
    # then restored to 100/100 before disabling.
    if a["shrink_enable"] == 0 and b["shrink_enable"] == 1:
        if (a["horizontal_shrink"], a["vertical_shrink"]) != (100, 100):
            blockers.append("Enable transition requires current H/V shrink 100/100")
    if a["shrink_enable"] == 1 and b["shrink_enable"] == 0:
        if (b["horizontal_shrink"], b["vertical_shrink"]) != (100, 100):
            blockers.append("Disable transition requires target H/V shrink 100/100")
    if a["shrink_enable"] == b["shrink_enable"] == 0 and "vertical_shrink" in changes:
        blockers.append("Vertical shrink writes with shrink disabled have not been validated")
    order = ["source_aspect", "horizontal_zoom", "vertical_zoom"]
    if a["shrink_enable"] == 0 and b["shrink_enable"] == 1:
        order.append("shrink_enable")
    order.extend(["horizontal_shrink", "vertical_shrink"])
    if a["shrink_enable"] == 1 and b["shrink_enable"] == 0:
        order.append("shrink_enable")
    order.extend(["horizontal_shift", "vertical_shift", "smoothing"])
    return {"compatible": not blockers, "blockers": blockers,
            "timing_identity_verified": False,
            "context_changes": {f: {"from": context[f], "to": desired["context"][f]}
                                for f in CONTEXT_FIELDS if context[f] != desired["context"][f]},
            "changes": changes, "write_order": [f for f in order if f in changes]}


def apply_profile(client: Corio2, store: ProfileStore, desired: Profile, *,
                  preview: Profile, accept_local_timing_ids: bool = False,
                  fast: bool = False, batch: bool = False, progress=lambda message: None) -> dict[str, Any]:
    """Apply only differences after fresh preflight and durable backup.

    No retry or automatic rollback. A partial write returns explicit status and
    backup ID. Readback is a best-effort state verification, not atomic execution.
    """
    desired, preview = validate_profile(desired), validate_profile(preview)
    if fast and batch:
        raise ValueError("Choose either fast or batch, not both")
    started = time.monotonic()
    if accept_local_timing_ids is not True:
        raise UnsupportedOperation("Explicitly accept matching local timing IDs; physical timing definitions are unverified")
    # The package's own reentrant operation lock also excludes all other client
    # requests while preflight, backup, writes and final reconciliation run.
    with client._operation:
        if not client._allow_writes or not client._allow_experimental_geometry:
            raise UnsupportedOperation("Profile apply requires both explicit write opt-ins")
        marker = client._observation_marker() if batch else None
        # Batch compares a fresh complete bracketed snapshot against the
        # separately approved preview instead of making a third full pass.
        current = validate_profile(client._single_snapshot("Before profile apply")
                                   if batch else client.capture("Before profile apply"))
        if profile_state(current) != profile_state(preview):
            raise UnstableSnapshot("State differs from approved preview; no writes sent")
        comparison = compare_profiles(current, desired)
        if not comparison["compatible"]:
            raise UnsupportedOperation("; ".join(comparison["blockers"]))
        order = comparison["write_order"]
        monitor = BatchMonitor(client, current, marker) if batch else None
        if monitor is not None:
            monitor.check()
        if not order:
            return {"status": "verified", "writes": 0, "backup_id": None,
                    "verified_fields": list(GEOMETRY_FIELDS),
                    "elapsed_seconds": round(time.monotonic() - started, 3)}
        if set(order) != set(comparison["changes"]):
            raise UnsupportedOperation("Cannot apply all changes; no writes sent")
        # Fail before the first device write if persistent backup creation fails.
        backup_id = store.save_backup(current)
        progress(f"Pre-apply backup saved: {backup_id}")
        expected = dict(current["geometry"])
        context = current["context"]
        completed: list[str] = []
        pending: str | None = None
        try:
            for field in order:
                # Compare all captured values before each mutation, not just the
                # target field; the snapshot itself remains best effort.
                # Fast mode reuses the immediately preceding complete verified
                # post-write snapshot. First write still gets a fresh complete
                # check after the durable backup. All writes independently
                # recheck the target and current context.
                if not batch and (not fast or not completed):
                    observed_context, observed_geometry = client._snapshot_pass()
                    if observed_context != context or observed_geometry != expected:
                        raise UnstableSnapshot("Unexpected state before next write")
                old, new = expected[field], desired["geometry"][field]
                progress(f"Applying {field}: {old} -> {new}")
                if monitor is not None:
                    precheck_write(client, monitor, field, old, context)
                pending = field
                if monitor is not None:
                    write_and_verify(client, monitor, field, new, context)
                elif fast:
                    client._fast_profile_write(field, new, expected_current=old,
                                               expected_context=context)
                elif field == "source_aspect":
                    client.set_source_aspect(SourceAspect(new), expected_current=old,
                                             expected_context=context)
                else:
                    client.set_geometry(field, new, expected_current=old, expected_context=context)
                expected[field] = new
                if not batch:
                    after_context, after_geometry = client._snapshot_pass()
                    if after_context != context or after_geometry != expected:
                        raise UnstableSnapshot(f"Unexpected state after {field} write")
                completed.append(field)
                pending = None
            # Fast mode's just-completed per-write full pass serves as first
            # final pass; a separate full pass and identity checks still follow.
            final = validate_profile(client._single_snapshot("Verify restored profile")
                                     if fast or batch else client.capture("Verify restored profile"))
            if monitor is not None:
                monitor.check()
            if profile_state(final) != profile_state(desired):
                raise UnstableSnapshot("Final captured state differs from requested profile")
            return {"status": "verified", "writes": len(completed), "backup_id": backup_id,
                    "completed_fields": completed, "verified_fields": list(GEOMETRY_FIELDS),
                    "elapsed_seconds": round(time.monotonic() - started, 3)}
        except (Exception, KeyboardInterrupt) as exc:
            return {"status": "uncertain", "backup_id": backup_id,
                    "completed_before_failure": completed, "pending_or_uncertain_field": pending,
                    "elapsed_seconds": round(time.monotonic() - started, 3),
                    "error": str(exc) or type(exc).__name__,
                    "automatic_recovery_attempted": False,
                    "note": "Inspect actual settings; do not blindly reapply backup"}
