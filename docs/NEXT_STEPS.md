# Codex development handoff

Continue this independent package; do not copy its protocol implementation into RackIO. Start from the delivered source and run the tests. Preserve the validated defaults, packet fixtures, serialization, and no-automatic-replay rules.

## Milestone 1: baseline passed; complete experimental geometry sign-off

- 0.1 Ethernet diagnostics, live events, capture, both guarded writes and active request timeout passed per CHANGELOG.md. Run the new 0.2 supervised geometry tests one field at a time before promoting any experimental capability. Collect sanitized results and visual observations.
- Serial transport is deferred at owner request; Ethernet is current release priority.
- Strengthen transport lifecycle/cancellation tests, including a close during pending request, explicit NAKs, timeouts, clamped values and late events. Add test coverage for supported Python versions and a CI workflow.
- Verify the package name on PyPI and select a license with the owner. Create a repository, commit and push only after the owner approves publishing. Do not publish PyPI without explicit review.

## Milestone 2: software profile library (RackIO priority)

0.3.0a1 ships initial persistence, compatibility diff and guarded apply. Live test the
baseline first: capture, manually adjust H shift, compare, apply, verify image, test
a 2nd profile, and check records after restarting. Initial release uses strictly matching
local timing IDs, conservative shrink transition rules, immutable files and separate
backups. The existing acceptance items below are the broader follow-up scope.

- Add versioned, immutable named profile records separate from user-editable display names. Provide schema validation, atomic durable file persistence in a configured directory, list/show/diff/capture and unique identifiers. Protect against traversal, partial files and accidental overwrite; do not reinterpret device-local timing IDs as universal timing identity.
- Add guarded apply: preflight complete schema, identity, context, verified capabilities and every requested change before any write. Capture durable pre-apply backup, reject rather than silently skip unsupported changes, write only changed fields in verified order, independently read back each and compare a fresh complete snapshot. No automatic rollback, retries, preset storage or output timing changes. On uncertain outcome report completed/unknown changes and backup location. Reject stale/unknown context.
- Individually validate V shift, zoom, shrink, smoothing and aspect dependencies, capturing original values, small supervised changes and restoration. Promote verified fields one by one. Do not infer shrink-enable semantics from a value of zero.
- Test repeated capture stability, concurrent external control, backup errors, malformed profiles, apply preflight with zero writes, interrupted apply and no-op apply.

## Milestone 3: expand control

- Native preset selector 0x225 and recall trigger 0x226 were previously tested on channel 0x10. Add only with explicit action, safe timing/preset allowlist and readback; never store with 0x227 in this milestone.
- Read-only timing database enumeration and fingerprints; only then consider controlled output timing selection with CRT disconnected whenever timing is uncertain.
- Document model/firmware-specific capability maps; don't assume all CORIO2 models implement every selector.
- Add RackIO adapter dependency on a pinned tested release; maintain one control owner. Use asynchronous UI worker tasks and confirmed/stale/modified state, with no device operations from UI callbacks. Keep existing RackIO behavior intact.

## Current alpha constraints

No automatic reconnect, profile storage/apply, general raw write API, native preset control or timing editing. No broad model compatibility claim. Initial profile capture covers fixed Window A/output 1 context only. This is an independent foundation, not a finished RackIO integration.
