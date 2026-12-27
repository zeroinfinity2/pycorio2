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
Fan 1 and PSU 1 status reads made the C2-6104A beep, so no command sends them.
In code they are refused, raw reads included, unless the session or client is
created with `allow_audible_reads=True`.

## Command-line tool

`pycorio2-driver`, or `python -m pycorio2.driver`, reads and, when you allow it, sets a CORIO2 through the polling driver. It is another tool than `pycorio2`, with its own commands and its own profile format. It needs Python 3.10 or later and no other packages.

### Connection options

Give these before the command.

| Option | Meaning |
|---|---|
| `--host` | The device's address, or the environment variable `CORIO_HOST`. There is no built-in address. |
| `--port` | TCP port, 10001 by default, or `CORIO_PORT`. |
| `--timeout` | How long a reply may take, 1 second by default. |
| `--connect-timeout` | How long connecting may take, 5 seconds by default. |
| `--json` | Print one JSON document instead of text. Questions go to standard error. |
| `--simulate` | Use the built-in simulated C2-6104A, without a network. |

### Commands

| Command | Sends | What it does |
|---|---|---|
| `functions [--markdown]` | Nothing | Lists every function the driver knows. `--markdown` prints the [reference table](CORIO-COMMANDS.md). |
| `decode <packet>… [--file F]` | Nothing | Explains recorded packets, such as `F44004101120000029A`. |
| `info` | Reads | Which unit it is, with its temperatures, fan and hours. |
| `state` | Reads | The settings the driver watches. |
| `read <key> [--window W] [--output N] [--source S]` | Reads | One setting, by its name in the reference table. |
| `read-raw <function> [--window W] [--output N] [--channel C]` | Reads | One function by its hex code, for example `0AD`. |
| `probe` | Reads | Reads every function once, and reports which answered, which were refused and which timed out. |
| `monitor [--seconds S]` | Nothing | Prints changes as they arrive, for example from the front panel. |
| `snapshot [--out F]` | Reads | Saves the watched settings as JSON. |
| `profile capture <name> [--out F] [--window W] [--notes T]` | Reads | Saves the present settings as a profile. What could not be read is listed in it. |
| `profile check <file>` | Nothing | Checks a profile file. |
| `profile compare <file>` | Reads | Compares a profile with the device. |
| `profile plan <file>` | Reads | Lists what applying it would write, in order. |
| `profile apply <file> [--recovery-out F]` | Writes | Applies a profile and reads everything back. |
| `write <key> <value> [--window W] [--output N] [--source S]` | Writes | Writes one setting and reads it back. |
| `resolutions count` | Reads | How many timing entries the unit has, and which are in use. |
| `resolutions export --out F [--ids 1-20,45] --allow-selector` | The selector | Saves the timing entries to a file. |
| `resolutions diff <before> <after>` | Nothing | Compares two exports. |

Reading Fan 1 or PSU 1 status makes a C2-6104A beep, so no command reads them.

### Writing

Nothing is written unless you ask for it twice:

1. Add `--enable-writes`. Some settings need one more option:
   - `--allow-high-impact` for what changes the input, the output resolution or the power state, such as `window_source` or `output_resolution`;
   - `--allow-high-impact` and `--allow-actions` together for something that acts at once, such as `take` or `preset_load`;
   - `--allow-selector` for a selector, a setting that says what other functions refer to.
2. Type `YES` when asked, or add `--yes`. Without a terminal and without `--yes`, nothing is written.

Storing and erasing presets, storing settings, the baud rate, button emulation and every timing value are refused whatever you add.

Every write is read back, and the tool prints how it ended:

| Outcome | Meaning |
|---|---|
| `confirmed` | The reply and a fresh readback both show the value you asked for. |
| `clamped` | Both show another value, the same one: the device chose it. |
| `rejected` | The device refused the write. |
| `acknowledged` | An action was accepted. There is nothing to read back. |
| `unknown` | It may or may not have worked: no reply, a lost connection, a readback that differs, or a change from elsewhere at the same time. |
| `not_sent` | It was refused before anything was sent, or there was no connection. |
| `partial` | A profile changed some settings and not others. |

An `unknown` write is never repeated. Read the setting and look at the picture before you try again.

**`profile apply`** first saves the present settings in a recovery file, `corio-recovery-<id>.json` in the working directory unless you name another. It stops at the first result that is not confirmed and prints how to go back, but does not go back by itself. To do so, apply the recovery file.

**`resolutions export`** needs `--allow-selector` and your `YES`, not `--enable-writes`. It changes only the selector "image to adjust", which the front-panel menu uses too, and puts it back at the end. If somebody else changes it meanwhile, the export stops and leaves it alone. The unit gives timings and no names, so each entry is named after its timing, for example `720x240p 60.05Hz`. Your own entries look the same as the factory's: compare with an earlier export to find them.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | It worked. |
| 1 | It did not: a read failed, a write was not confirmed, a packet or a profile was not valid, two things compared differ, or a capture lacks settings. |
| 2 | Something in the command is wrong: an option, a value, a file, no address, or a function that is never read. |
| 3 | It could not connect, or the connection was lost. |
| 4 | Refused: an option that allows it is missing, it is always refused, or you did not say `YES`. |

### Examples

Try it without a device first:

```sh
pycorio2-driver --simulate write h_shift 82 --enable-writes --yes
```

With one, replace `192.0.2.10` with its address:

```sh
export CORIO_HOST=192.0.2.10
pycorio2-driver info
pycorio2-driver --json state > state.json
pycorio2-driver monitor --seconds 60
pycorio2-driver profile capture "Stardew Valley" --out stardew.json
pycorio2-driver profile plan stardew.json
```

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

The `buzzer` setting was turned Off and On again on a C2-6104A on 2026-12-22 and
read back each time. The manual says that Off also silences the unit's
front-panel confirmations; that has not been checked by ear.

To write only to the unit you expect, give its identity. Product, board and
firmware are read once per connection before the first write, and a wrong or
unread value refuses every write unsent:

```python
from pycorio2.driver import C2_6104A_IDENTITY, WritePolicy

client = CorioClient(factory, policy=WritePolicy(enabled=True), expected_identity=C2_6104A_IDENTITY)
```

Use `profile plan FILE` to see the changes before applying. Apply checks the
plan against fresh readback before it sends any writes. The CLI saves a
recovery file before the first write and stops on an unexpected result. After
the last write it reads the whole profile again; if a setting moved or cannot be
read, the outcome is unknown. It never applies the recovery file automatically.

Shrink is turned on before its levels move from 100 %, and off after they
return. Other ways of changing `shrink_enable` have not been tried and are
refused. A level set while shrink is off reads back but does not change the
picture, so the plan warns.

Driver profile and resolution files retain RackIO's format identifiers. The
original `pycorio2 profile-*` commands use their own profile format.

`resolutions export --out FILE --allow-selector` requires confirmation because
it moves the shared timing selector. Timing data is read only. The driver
tries to restore the original selector and stops if it observes another
operator changing it. A full export needs a readable entry count. With
`--ids`, the export can proceed using the specified entries. Use
`resolutions diff BEFORE AFTER` to compare exports.
