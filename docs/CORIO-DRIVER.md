# CORIO2 driver

`pycorio2.driver` packages the standalone CORIO driver from RackIO's `dev`
branch at `e2d6803`. It exposes the session, polling client, register definitions
and simulator used by the RackIO scaler adapter. The existing `Corio2`,
`ReconnectingCorio2`, `pycorio2` CLI and profile store remain available.

## Try it offline

```sh
pycorio2-driver --simulate state
pycorio2-driver --simulate --json read h_shift
pycorio2-driver --simulate profile capture "Baseline" --out baseline.json
pycorio2-driver --simulate profile plan baseline.json
```

The CLI also runs as `python -m pycorio2.driver`. For Ethernet, give
`--host ADDRESS` before the command or set `CORIO_HOST`. Run
`pycorio2-driver --help` for commands and `functions` for the
[register reference](CORIO-COMMANDS.md). `info`, `state`, `probe` and
`snapshot` send inquiries, and `monitor` listens for front-panel events.
Fan 1 and PSU 1 status reads are blocked because they beeped on the C2-6104A.

## Poll from an application

```python
from pycorio2.driver import C2_6104A_WATCH, CorioClient, TcpTransport

client = CorioClient(lambda: TcpTransport("192.0.2.10", 10001), watch=C2_6104A_WATCH)
client.start()
try:
    snapshot = client.snapshot()  # Poll from an application timer.
    if snapshot.online:
        print(snapshot.generation, snapshot.value("h_shift"))
finally:
    client.close()
```

Keep one client per device. `snapshot()` is non-blocking. Use its generation
and field freshness when displaying results. Submit operations through the
client and handle their futures off the UI thread. Queued commands belong to
the session they were submitted on. An interrupted write can return an unknown
outcome, and the worker never replays it.

The protocol has no request IDs. After a timeout, that register stays
unavailable until a fresh connection so a late reply cannot satisfy another
request. Polling reconnects if a previously responsive register times out.
Registers that do not answer on a new connection are skipped for that session.
When a write and a front-panel update overlap, an observed competing report
makes the outcome uncertain.

## Writes and files

Writes default to disabled. CLI writes need `--enable-writes` and explicit
confirmation. Additional opt-ins apply to changes to source or output, actions,
and selectors. Timing edits, preset storage and erase, and saving device
settings are blocked. The register reference records which operations have
hardware evidence. RackIO's adapter uses that evidence to gate its live
controls.

Use `profile plan FILE` to see the changes before applying. Apply checks the
plan against fresh readback before it sends any writes. The CLI saves a
recovery file before the first write and stops on an unexpected result. It
never applies the recovery file automatically. Driver profile and
resolution files retain RackIO's format identifiers. The original
`pycorio2 profile-*` commands use their own profile format.

`resolutions export --out FILE --allow-selector` requires confirmation because
it moves the shared timing selector. Timing data is read only. The driver
tries to restore the original selector and stops if it observes another
operator changing it. A full export needs a readable entry count. With
`--ids`, the export can proceed using the specified entries. Use
`resolutions diff BEFORE AFTER` to compare exports.
