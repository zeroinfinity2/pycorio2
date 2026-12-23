# Development status

## Hardware baseline

`v0.3.2a1` is the hardware-validated development baseline. The initial target
is a C2-6104A with firmware 570, product ID 118 and board ID 94. Details are
recorded in the [changelog](../CHANGELOG.md) and [validation notes](VALIDATION.md).

## v0.4 Ethernet recovery

- Review the feature branch and GitHub CI matrix before merging.
- Confirm recovery on the target unit using the read-only procedure in the
  validation notes. Record time to detect a quiet outage, time to reach ready,
  and whether the new snapshot and observations match the front panel.
- Keep a single connection owner in RackIO. Poll ready generations and
  observations from the UI and dispatch commands on a worker. When a write
  outcome is uncertain, use the new session to inspect live state before
  requesting another write.
- Keep the separate profile and backup directories, schema 1, and existing
  context and shrink-dependency checks.

## Driver pacing and connection loss

From the [TCP measurements](VALIDATION.md#tcp-behaviour-measured-on-a-c2-6104a):

- Hold each request until 50 ms after the last bytes received or the connection
  opening, in the driver's transport, with the pause configurable.
- Report a contended write as confirmed when reply and readback both equal the
  requested value.
- Abort a connection that is lost with a request outstanding, then check on the
  unit that repeated losses stop.

## Release preparation

Check the source distribution and wheel, including their MIT license metadata.
Obtain the repository owner's approval before publishing to PyPI. RS-232 and
native presets are deferred. Output timing definition edits are outside this
milestone.
