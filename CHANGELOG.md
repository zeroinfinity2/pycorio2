# Changelog

## 0.4.0a3 — RackIO CORIO driver

- Add RackIO's CORIO driver as `pycorio2.driver`, with a polling client, typed
  register definitions, an offline simulator, profile planning and recovery,
  and resolution database export. The `pycorio2-driver` CLI exposes these
  features and reads the same profile and resolution export formats as RackIO.
- Treat competing write and readback reports as uncertain, isolate timed-out
  addresses until reconnect, and reject stale profile plans before writing.
- Resolve queued operations at shutdown and require a readable count for a
  full resolution export.

## 0.4.0a2 — Getting started with retro games

- The README now starts with installing from PyPI, checking the scaler over
  Ethernet, and finding the instructions for saving picture profiles.
- Maintainer publishing instructions are in a separate guide. The GitHub
  Actions workflow builds from a selected tag and publishes on manual request.
- Read-only Ethernet recovery was verified on a C2-6104A running firmware 570
  during the 0.4.0a1 validation. The client recovered after a missed heartbeat
  and read a fresh snapshot. The run sent 68 reads and zero writes.
  [Hardware validation](https://github.com/zeroinfinity2/pycorio2/pull/1)

## 0.4.0a1 — Ethernet recovery

- Adds an opt-in Ethernet supervisor with capped exponential backoff, idle
  firmware heartbeat, and read-only identity, context and supported geometry
  synchronization before publishing a new ready generation.
- Status and generation-tagged observations can be polled from a UI. Commands
  bind to one ready generation and interrupted writes or profile applies are
  never replayed. Profile records and backups use the existing schema and store.
- Adds loopback failure tests, GitHub CI and MIT distribution metadata.
- Reconnection has been exercised in simulation. Hardware evidence below
  applies to the tagged baseline.

## 0.3.2a1 — ACK-driven batch profile restoration

- Prior live 0.3.1a1 pacing benchmark: 40 reads per stage, 250 ms=12.677s,
  100 ms=6.744s, 50 ms=6.867s, 0 ms=2.859s; all 160 reads passed.
  Zero-delay H shift 72→77→72 passed readback, visible effect and full restore.
  Fast mode at zero gap successfully enabled shrink, wrote H/V shrink, and
  restored them in inverse dependency order. Both transitions verified all
  fields; CLI totals including confirmation 25.289s and 19.617s.
- New opt-in `--batch` validates approved preview against a fresh single
  bracketed snapshot, backs up, checks target and critical context per field,
  awaits ACK and independent readback, monitors observations and fully
  reconciles at the end. Strict and fast preserved. Unknown/invalid frames,
  conflicting observations, overflow and mismatches halt; no automatic replay.
- Five-field simulated counts: strict 483, fast 278, batch 95 (apply only).
  The owner reported approximately 5.75 seconds for a live three-field batch
  restore. The returned elapsed_seconds excludes the CLI preview and
  interactive confirmation.
- A silent noncritical state change may only be caught at final verification;
  do not use the panel or other device clients during batch. No timing, source,
  power or native preset commands are added.

## 0.3.1a1 — pacing and profile performance

- Owner reported successful live v0.3.0a1 two-field profile restore: status verified, 2 writes, recorded backup, all ten captured geometry fields verified. Subsequent switching between disabled baseline and enabled H/V shrink profile was reported successful, but very slow.
- Adds read-only Ethernet pacing benchmark; does not change defaults or certify accelerated writes.
- Adds explicit `--command-gap-ms` and experimental `profile-apply --fast`. Strict existing behavior stays default. Fast mode checks a complete fresh preflight/backup, then reuses previous post-write state, retains target/context check and ACK plus independent readback, compares full captured state after every field and verifies a separate final snapshot. Other-field drift between checks may be discovered after a write.
- Simulated five-field apply: 483 vs 278 request exchanges, 42% reduction, excluding CLI preview. Not a measurement on physical equipment.
- No change to profile file schema, known device capability scope, backup behavior, or no-automatic-replay semantics.

## 0.3.0a1 — software profile persistence and apply

- Adds local immutable profile capture/import/list/show/diff/apply and pre-apply backups. Same schema-1 capture records; stable generated IDs independent of friendly names. No native preset slots used.
- Applies only changed fields after explicit confirmation, identity/context and capability preflight, local timing ID acceptance and persistent backup. Shrink enable is applied before shrink changes when enabling, disabled only after restoring 100/100 if transitioning off. Untested transitions are rejected.
- Checks full captured geometry before/after each field and again at completion. No automatic retry, reapply or rollback; reports uncertain pending field and backup ID. Slow, conservative bench implementation, not yet visually/physically verified.
- Additional reported live results: a2 shrink dependency test enabled 0→1 with H shrink 100→80 and visibly narrowed image; restored the complete captured baseline. Vertical shrink 100→80→100 while enabled, with disable afterward, reported successful. Smoothing 3→0→3 passed readback and captured-state restoration, visual effect not observed. Keep this distinction.

## 0.2.0a2 — shrink dependency experiment

- Adds experimental shrink-enable (0x18E, 0/1) writes under the existing write opt-ins.
- Adds supervised `bench-shrink-dependency`: verify original 0/100/100, explicitly enable shrink, test H=80, check visual effect, restore H=100 before disabling; independently compare state after each step. No automatic writes following an uncertain outcome.
- 0.2.0a1 live validation on C2-6104A firmware 570: vertical shift 5→10→5 (visible restoration observed, initial transition not observed); H zoom 132→137→132 and V zoom 127→132→127 (both visual confirmation and complete captured-state restoration).
- H shrink 100→95 was initially reported visible, but user corrected that result; repeat readback confirmed 95 with no visual effect. Physical panel then emitted all 40 successive H-shrink values from 99 down to 80, then 81 up to 100, with no other reported events and no visible width change. Stored value/function mapping confirmed, visual application unverified. Initial profile had shrink_enable=0. Other context and timing remain unchanged in this controlled experiment.
- V shrink and smoothing still await independent live acceptance. No output timing, mode or native preset changes in this release.

## 0.2.0a1 — experimental geometry

- Adds explicit experimental write opt-in for vertical shift, independent H/V zoom and shrink, and smoothing in the previously tested Advanced-mode RGB/DVI context.
- Adds range validation, expected-current and expected-context preconditions, and no-op detection.
- Adds supervised Ethernet-only `bench-geometry` command. It compares fresh snapshots, requires separate write and restore confirmations, and reports readback and visual-effect observations. It never auto-restores after errors.
- Maintains the 0.1 protocol and read API. The new selectors are implemented and offline-tested, not yet live-validated.
- No timing, mode, shrink-enable, freeze, native-preset or profile-apply writes. Automatic reconnect remains deferred. RS-232 retained as an optional future transport, outside current hardware testing scope.

## 0.1.0a1 — validated Ethernet development baseline

Reported live by the device owner on 2026-12-16, C2-6104A product 118, board 94, firmware 570, Windows Python 3.15:

- Diagnostics returned all ten named fields. Initial power cycles 67, hours 90866, board temperature 36, air temperature 29, fan value 6272, resolution count 68, firmware updates 3.
- Unsolicited H-shift sequence 73,74,75,76,77,76,75,74,73,72: ten observations in order.
- Two-pass profile capture succeeded: window A/output 1, source 17, input ID 10, output ID 5, output type 1, enabled output/window, Advanced mode 1, aspect change 0, H/V shift 72/5, shrink enable 0, shrink 100/100, zoom 132/127, smoothing 3, source aspect 0.
- Owner reported successful H-shift write/restore and Fill/Aspect/Fill write/restore.
- Diagnostics on a fresh connection worked after interruption; power cycles then 68.
- Active firmware read after Ethernet interruption raised RequestTimeout for function 0x0D2, as designed. Passive watch had no disconnect message; this is not proof of immediate idle-loss detection.

Source baseline is preserved as the original 0.1.0a1 artifact. No public release, automatic reconnection or full profile restoration claimed.
