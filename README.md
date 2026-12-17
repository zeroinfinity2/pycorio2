# pycorio2

An independent Python library for legacy tvONE CORIO2 scalers and video processors. Built with RackIO's C2-6104A workflow in mind, but without a RackIO dependency.

**Development version 0.4.0a1** targets the C2-6104A with product ID 118,
board ID 94 and firmware 570. The tagged 0.3.2a1 baseline has live Ethernet
coverage for front-panel observations, geometry, source aspect and same-context
profile restoration. Automatic Ethernet recovery in 0.4.0a1 has loopback
coverage. See the [changelog](CHANGELOG.md) for the hardware evidence.

## Install for development

Python 3.10 or later. Ethernet is the primary supported transport and has no runtime dependencies.

```bash
python -m pip install -e .
python -m pip install -e ".[serial]"  # optional RS-232
```

## Read-only first use

Stop other software controlling the device before connecting: use one client per device. CORIO2 is bidirectional but Ethernet and serial must not be used simultaneously. Substitute your actual device IP or serial port. Default Ethernet port: 10001. Default RS-232 configuration: 57600 baud, 8N1; use a proper RS-232 interface and cable, not a TTL UART.

```bash
pycorio2 --host 192.0.2.10 identity
pycorio2 --host 192.0.2.10 diagnostics
pycorio2 --host 192.0.2.10 read horizontal_shift
pycorio2 --host 192.0.2.10 watch --seconds 30
pycorio2 --host 192.0.2.10 capture "Stardew Valley"
pycorio2 --serial COM3 identity
```

192.0.2.10 is a documentation placeholder, not your scaler's IP.

The original capture command prints a JSON document on success. The new profile-capture command persists the same versioned data, and profile-apply supports guarded restoration (below). No automatic rollback. Capture may take around 15–20 seconds at the conservative initial command pacing. Keep the input signal and front-panel controls unchanged during capture. It is a best-effort geometry snapshot, not a full device backup: resolution IDs are local database entries, not verified timing definitions. It currently supports only Window A, output 1, enabled RGB/DVI with output type 1 and Advanced aspect mode. Unsupported or unstable captures fail without producing a partial profile.

## Python API

```python
from pycorio2 import Corio2

with Corio2.tcp("192.0.2.10") as corio:
    print(corio.identity())
    print(corio.read("horizontal_shift"))
    print(corio.read("source_aspect"))  # reads active source first
    profile = corio.capture("Stardew Valley")
```

A continuous reader collects observed value frames, including changes made on the front panel. `cached(Address(...))` returns the latest observation with a monotonic timestamp, or None. `drain_updates()` returns (observations, dropped_count). It includes solicited responses as well as possible unsolicited updates. A value frame does not contain a transaction identifier; the driver cannot conclusively prove causality for simultaneous same-address events.

```python
from pycorio2 import Address, Corio2

with Corio2.tcp("192.0.2.10") as corio:
    raw = corio.read_raw(Address(0x0AD))  # unsigned payload
    print(raw)
```

Prefer named fields: they handle signed geometry and source addressing. Only use known passive raw reads; indexed functions can advance internal cursors. `FIELDS` exposes the initial named registry.

### Writes: explicitly opt in

No writes are enabled by default. The previously hardware-tested high-level write methods are `set_horizontal_shift(int)` and `set_source_aspect(SourceAspect.FILL/ASPECT)`. They require `allow_writes=True`, matching device identity, and the tested Window A/output 1 context. Source aspect writes are additionally limited to the tested source 0x11. The supported signed horizontal shift range is the vendor-documented range; the prior live test only exercised 72 and 82.

Before a hardware experiment, record the original setting, keep timing/format fixed, and use a stationary test image. An explicitly requested write is followed by an independent readback and context comparison. This is not a guarantee against concurrent physical adjustments. A failure raises an error; it never silently retries or restores values. If the result is uncertain, inspect the live configuration before retrying. Stop if timing or signal context is not known safe.

## Experimental geometry bench testing (Ethernet only)

Added in 0.2: vertical shift, H/V zoom, H/V shrink, smoothing and (in alpha 2) shrink enable. Their command codes and ranges come from the C2-6104A V2.22 manual. See CHANGELOG.md for live results. Advanced mode and the same device identity/context are required. Use the bench command on a stationary image with a known-safe fixed output timing:

```bash
pycorio2 --host 192.0.2.10 bench-geometry vertical_shift --delta 5
```

The command captures the current state, requires typing TEST to authorize one write, verifies readback and the rest of the captured geometry, asks for visual confirmation, and requires typing RESTORE for the original value. It rechecks state before each write, verifies full captured geometry after restoration and reports the result as JSON. Each capture may take 15–20 seconds; a full bench run can take over a minute excluding prompts. If the test fails, stops unexpectedly, or detects any other change, inspect the unit and restore it manually as appropriate. No automatic retry or rollback. A hardware readback is not proof of a visible effect. In particular, the prior observed shrink-enable value of 0 has unresolved behavior in Advanced mode; do not claim visual shrink support based on percentages alone.

The Python method `set_geometry(name, value, expected_current=None, expected_context=None)` requires `allow_writes=True` and also `allow_experimental_geometry=True` for all new selectors. It independently verifies the requested raw value and the current context; the supervised bench helper additionally compares the full captured state. Both flags are off by default.

No output timing, aspect adjustment mode, source selection, freeze, power, native preset recall/store, firmware, HDCP, resolution-database or factory-reset writes are exposed in this alpha.

### Shrink dependency investigation

The 0.2.0a1 bench readback and physical front-panel event test established that
horizontal shrink is stored/updated correctly while shrink-enable=0, but even 100% to 80%
had no visible effect. Try the dedicated Ethernet-only experiment:

```bash
pycorio2 --host 192.0.2.10 bench-shrink-dependency
```

It requires Advanced mode and initial shrink enable=0, horizontal and vertical shrink=100.
Type TEST only if ready to enable shrinking and change H shrink to 80. Observe the CRT; it
then asks whether the image became narrower. Type RESTORE to return H shrink to 100 and
disable shrink. It verifies the entire captured state at each step and stops on unexpected
side effects; no automatic retry or rollback. If interrupted, inspect the unit and restore the
documented original values manually as appropriate. Allow roughly 2–3 minutes excluding prompts.
A successful readback and restoration don't establish visual effect unless the operator saw it.
Later bench tests confirmed shrink-enable transitions and H/V shrink changes
with shrink enabled. See the [changelog](CHANGELOG.md).

## Persistent software profiles (0.3 alpha)

Use a dedicated local profile directory (default `~/.pycorio2/profiles`; on Windows
this is under your user home directory). The library stores immutable JSON capture
records under generated 32-character IDs, with friendly names and UTC capture
timestamps. Duplicate friendly names are allowed. IDs, not friendly names, identify
records. Native preset slots are not consumed.

```bash
pycorio2 --host 192.0.2.10 profile-capture "Baseline"
pycorio2 profile-list
pycorio2 profile-show <profile-id>
pycorio2 --host 192.0.2.10 profile-diff <profile-id>
pycorio2 --host 192.0.2.10 profile-apply <profile-id> --accept-local-timing-ids
pycorio2 profile-list --backup
pycorio2 profile-show <backup-id> --backup
```

The apply command previews every difference, checks source, device identity, firmware,
local resolution IDs, display context, supported values and tested shrink transitions,
and asks the operator to type APPLY. `--accept-local-timing-ids` acknowledges that
matching local IDs do not verify unchanged pixel timings. Confirm the actual timing
definitions are unchanged before using it. Only same-context geometry is restored;
there are no timing writes. A fresh durable pre-apply backup is written before the
first mutation. Each changed field has independent readback and wider state checks;
the final snapshot must match every captured field. No-op restores send zero writes.
Failure stops; backup and attempted/verified fields are reported, never blindly replayed.
Backup records can be previewed/applied explicitly using `--backup` on diff/apply with
the identical safeguards. On any partial or uncertain result, inspect the unit first.

The profile store fsyncs the contents and publishes by a same-directory atomic,
non-overwriting hard link. On POSIX it also fsyncs the directory. This requires local
NTFS or a POSIX filesystem supporting hard links; unsupported filesystems fail closed.
Windows directory-entry crash durability is not guaranteed. Do not use a shared or
externally modified profile directory. A schema-1 JSON capture from an earlier release
can be imported with `pycorio2 profile-import capture.json`. Rename/delete are deferred.

Conservative supported scope:
- Exact tested product/board/firmware and source 0x11; Advanced mode, enabled output/window.
- Matching input/output resolution IDs and output type; no verified timing fingerprint.
- Shift, zoom, tested shrink transitions, smoothing register values, Fill/Aspect.
- Aspect-change/mode writes are blocked, not silently omitted. For an enable transition
  current H/V shrink must be 100/100. For a disable transition target H/V shrink must
  be 100/100. A change to V shrink while both profiles are disabled is blocked pending
  validation. Do not normalize stored percentages.
- Timing/capture/apply are not atomic at the hardware level. Do not operate the front
  panel or other control clients while capturing/applying.
- The conservative full-state checks make apply slow (one field can take tens of
  seconds; many fields can take minutes). This is a bench-validation alpha rather
  than a fast real-time preset switcher. Optimize only after live acceptance.

Python integration:

```python
from pycorio2 import Corio2, ProfileStore, compare_profiles, apply_profile

store = ProfileStore("profiles")
with Corio2.tcp("192.0.2.10") as c:
    profile_id = store.save(c.capture("Baseline"))
    print(profile_id)

# On a deliberately approved apply, use an opt-in client; read and display
# compare_profiles(preview, desired) first and obtain operator consent.
# apply_profile(client, store, desired, preview=preview,
#               accept_local_timing_ids=True)
```

## Ethernet performance benchmark (0.3.1 alpha)

Run read-only pacing measurements on one persistent Ethernet connection:

```bash
pycorio2 --host 192.0.2.10 benchmark-pacing
```

This uses stable identity, context and geometry selectors, 40 reads per stage
(2 rounds of 20 fields), gaps of 250, 100, 50 and 0 ms **after each matching
response**, and stops on first invalid frame, request failure or unexpected
readback change. Keep the image source and front panel unchanged. The output
includes elapsed time and mean/max time per read (including the pacing delay).
A passing read stage does not certify equally fast writes. No writes occur in
the benchmark and the default pacing is not changed.

`--command-gap-ms N` before a command explicitly overrides the default. Match
the C2's ACK and independently verify the value as before; requests are never
pipelined. Reduced write pacing is experimental until live validation. For first
bench write tests, record the original value and test small changes at the
chosen gap.

A separate opt-in `profile-apply --fast` workflow reduces duplicate full snapshots
but preserves preflight, confirmed preview, durable backup, target/context
preconditions, ACK/independent target readback, full state after every changed
field and independent final full-state verification. It reuses the previous
post-write full-state read as precheck for the next field, and requires a fresh
target and context before each write. An unexpected change to another field
between these checks can be detected after the next write rather than before
it. Do not use other clients or front-panel controls during apply. The prior
strict behavior remains default. The five-field simulated regression used 483
requests in strict mode and 278 in fast mode (apply operation only, not preview).
The live fast-mode shrink-profile runs took 25.289 and 19.617 seconds including
the CLI and confirmation.

## Experimental batch restoration (0.3.2 alpha)

```bash
pycorio2 --host 192.0.2.10 --command-gap-ms 0 profile-apply <profile-id> --batch --accept-local-timing-ids
```

Batch is a distinct opt-in mode (mutually exclusive with `--fast`). The default
strict workflow is unchanged, and the default gap remains 250 ms. Zero-gap reads
and shrink/shift writes were validated on the target C2-6104A, not on all models.
The existing profile schema and local IDs are unchanged.

Batch reads a complete context-bracketed preview; after explicit approval it
re-reads a complete snapshot, requires it to match the approved preview, and
persists a backup before any mutation. Commands remain serialized. Before each
write, it independently reads the target value and critical source/input ID/output
ID/aspect-mode context. It then waits for a matching acknowledgment and separately
reads the target back. A private bounded observation journal monitors all incoming
value frames independently of the public event queue. Conflicting or untracked
value frames, invalid frames, journal overflow, or failed readback halt the batch.
It then reconciles every captured field, context, and identity in a final full
snapshot, requiring the entire target to match before returning verified.

Unlike strict/fast, the batch does not perform full geometry and noncritical
context reads after every write: a manual or hardware change that emits no
notification can be detected only when a relevant field is read or during final
verification. The device cannot uniquely distinguish solicited responses from
unsolicited events. The batch monitor is conservative: even a legitimate extra
untracked notification causes a stop. No commands are pipelined, retried, or
automatically rolled back. Do not operate the front panel or another control
client while using this mode. On uncertainty, inspect actual state and the backup.
No timing-definition or native-preset writes occur.

The result includes `elapsed_seconds` for the apply operation after approval
(including preflight, backup and final verification, excluding the CLI preview
and human confirmation delay). A five-field simulated comparison was 483 exchanges
strict, 278 fast and 95 batch, excluding preview. The owner reported that a
three-field batch restore took approximately 5.75 seconds on the target device.

## Automatic Ethernet recovery

Use `ReconnectingCorio2` in long-running Ethernet applications. Construction
starts a background worker. The single-session `Corio2.tcp()` and CLI continue
to surface connection errors directly.

The worker reports `CONNECTING`, `SYNCHRONIZING`, `READY`, `BACKOFF`, or
`CLOSED`. Before each `READY` generation it reads fresh identity and context,
plus geometry for a supported profile context. The snapshot is read-only and
describes state at synchronization time. `geometry` is `None` in other modes.
Use observations and explicit reads for changes after synchronization.

On an idle session the worker checks for a firmware reply. Defaults are a
10-second heartbeat interval, a 3-second connection/request timeout and 250 ms
between commands. The probe uses the ordinary serialized request path and
skips busy sessions. After connection or synchronization failure, attempts back off
exponentially from 0.5 seconds to a 30-second cap. Successful synchronization
resets the delay. `status.detail` and the monotonic `status.retry_at` describe
a scheduled retry when available.

### Integrating with RackIO

Keep one connection supervisor per device and pass the endpoint from RackIO
configuration. On a UI timer, read `connection.status` and poll
`connection.drain_updates()`. The drain returns `(generation, observations,
dropped_count)` for the ready session. Mark displayed values stale while the
state is unavailable and install the snapshot on a new generation. Use updates
that match the displayed generation. If some observations were dropped, refresh
the affected display with explicit reads.

Capture the displayed generation when the user requests an operation. With
asyncio, use `asyncio.to_thread` for commands and shutdown.

```python
import asyncio

from pycorio2 import ReconnectingCorio2

connection = ReconnectingCorio2("192.0.2.10")

async def read_shift(displayed_generation: int) -> int:
    return await asyncio.to_thread(
        connection.run,
        lambda client: client.read("horizontal_shift"),
        generation=displayed_generation,
    )

async def stop() -> None:
    await asyncio.to_thread(connection.close)
```

Use the supplied single-session client only inside the callback. A queued
operation for a retired generation fails with `ConnectionLost`. Discard late
results if the displayed generation has changed. Cancelling an asyncio task
waiting for a worker does not cancel commands already running on that worker.

Recovery only opens a fresh session and reads state. An interrupted write
surfaces its existing error, such as `WriteUncertain`; an interrupted profile
apply can return `status="uncertain"` and a backup ID. Inspect the new live
state and request fresh approval before any further write. Recovery never
replays a command, resumes a profile apply, or applies a backup.

## Test

```bash
python -m unittest discover -s tests -v
```

Install editable first, or set Python's import path to `src`. The suite uses standard-library unittest, recorded/sanitized wire frames, and a loopback fake TCP peer; it requires no scaler or external network.

See [protocol and validation notes](docs/VALIDATION.md) and [development handoff](docs/NEXT_STEPS.md).

See [CHANGELOG.md](CHANGELOG.md) for the live baseline and incremental changes.

## License and publishing

See the [MIT license](LICENSE). Run `python -m build` to prepare a source
distribution and wheel locally.

PyPI publication requires the repository owner's explicit approval. In
GitHub Actions, run **Publish tagged release to PyPI** from `main` and enter
the tag, such as `v0.4.0a1`. The tag must point to a commit on `main` and
match the version in that commit's `pyproject.toml`.

The default run builds, checks, and tests the tagged package and saves the
wheel and source distribution for review. Select **Upload to production
PyPI** when starting an approved publish run. To retry a partial upload,
rerun the failed publish job so it can reuse the original build. The job
checks the hashes of files already on PyPI before sending the remaining files.

Before the first publish with this workflow, create the GitHub Actions
environment `pypi` and restrict deployments to the `main` branch. In the
`pycorio2` project on PyPI, add a GitHub Trusted Publisher with owner
`zeroinfinity2`, repository `pycorio2`, workflow filename
`publish-pypi.yml`, and environment `pypi`. [PyPI Trusted Publishing setup](https://docs.pypi.org/trusted-publishers/adding-a-publisher/)
