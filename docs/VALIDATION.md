# Protocol and validation notes

## Evidence

Primary reference: tvONE C2-6104A User Guide, MNL-C2-6104A-V2.22, serial/IP control specification and function tables (printed pages 40–55):
https://help.tvone.com/products/C2-series/C2-6104A/Resources/Multimedia/MNL-C2-6104A-US.pdf

Bench evidence: original RackIO CORIO handoff (December 2026), LIVE_RESULTS.md, corio_probe.log and corio_aspect_test.log. Only sanitized packet fixtures are copied into tests; no local endpoint, logs or private repository code is redistributed.

| Capability | Prior device evidence | Current implementation |
|---|---|---|
| TCP 10001, framing, checksums, addressing | Repeated confirmed command traces | Offline tested |
| Firmware/product/board and diagnostic values | Successfully read | Named read API and CLI; offline tested |
| Front-panel horizontal shift events | 12 unsolicited values observed | Continuous reader and bounded observation queue; offline tested |
| Horizontal shift 0x0AD | 72 → 82 → 72, readback and visual confirmation | Guarded write and readback; offline tested |
| Source aspect 0x240, channel 0x11 | Fill → Aspect → Fill, readback | Guarded write and readback; offline tested |
| Other geometry, window and resolution IDs | Confirmed reads | Named read/profile capture; offline tested |
| Serial transport 57600 8N1 | Vendor documented; no physical serial test in supplied evidence | Optional adapter excluded from current hardware scope |
| Profile capture and same-context restore | Live software profile switching and shrink-enable transitions reported | Stable capture, guarded apply and immutable local backups |
| ACK-driven batch restore | Owner reported about 5.75 seconds for a three-field restore | Opt-in batch mode with separate readback and final reconciliation |
| Automatic Ethernet recovery | Pending device acceptance | Loopback coverage for EOF, heartbeat loss, failed synchronization, and interrupted writes and batches |
| Native preset select/recall | Preset 2 recalled in prior experiment | Deferred; fixtures verify protocol only |
| Timing definition editing and preset storage | Outside the current hardware scope | Deferred |

## 0.2 experimental geometry writes

| Field | Function | Documented range | Suggested initial test |
|---|---|---|---|
| Vertical shift | 0x0AE | -4096 to 4096 | +5 |
| Horizontal zoom | 0x103 | 100 to 1000 | +2 |
| Vertical zoom | 0x105 | 100 to 1000 | +2 |
| Horizontal shrink | 0x104 | 10 to 100 | investigate enable dependency first |
| Shrink enable | 0x18E | 0 or 1 | dedicated bench-shrink-dependency test |
| Vertical shrink | 0x106 | 10 to 100 | -2 |
| Smoothing | 0x0A1 | 0 to 3 | 0 if original is 3 |

Use the supervised bench command in the README. Test one field at a time and inspect the returned state. If a test produces an unexpected change or readback, stop and inspect the hardware before proceeding. No output timing changes occur. Alpha 2 explicitly permits an experimental shrink-enable write in the dedicated supervised test.

## Packet format notes

ASCII hexadecimal, uppercase F start, CR end; read frames 14 bytes, values/write frames 20 bytes. The body checksum sums decoded bytes modulo 256, not ASCII character codes. The output number is zero-based in the wire nibble and one-based in Python. The function code occupies ten bits; reserved bits are rejected. Values are unsigned 24-bit raw values; signed interpretation is field-dependent.

Confirmed request and reply examples (each followed by CR):
- Firmware: F84004100D297 / F44004100D200023A93 (570).
- H shift read: F84004100AD72 / F44004100AD0000487A (72).
- H shift write: F04004100AD00005244 / F44004100AD00005284 (82).
- Source-aspect write: F041141024000000199 / F4411410240000001D9.

Error responses echo the rejected command without ACK; a valid unsolicited value and a valid solicited value have the same flag. The client matches the full address and, for writes, the requested payload. A clamped write can therefore expire rather than report a definitive ACK; this is intentionally treated as uncertain. A disconnected/timed-out session clears the cache. It cannot distinguish a same-address event coinciding with a request, and even repeated readbacks provide only best-effort consistency. A successful fresh read must not be interpreted as proof of causation.

## TCP behaviour measured on a C2-6104A

Measured on 2026-12-23 on one unit (118/94/570) with packet captures on a Linux
host. Horizontal and vertical shift were moved by up to 10 and put back.

- **Requests sent straight after a reply are often not acknowledged.** Of 389
  requests sent within 10 ms of the unit's last reply, 148 were sent again by
  the host's TCP after about 200 ms. Of 346 sent later than that, nearly all
  45 ms or more after it, none were. `Session.write` sends its readback at once,
  so it meets this often.
- **The unit answers both copies.** The second reply has the form of an
  unsolicited value, so a write that worked can come back as `UNKNOWN`,
  "competing reports", with the requested value as both reply and readback. A
  late copy can also carry the value before the one just written.
- **A 50 ms pause before each request removes nearly all of it.** With the pause
  2 of 531 requests were sent again, against 134 of 488 without. The median
  verified write fell from about 350 ms to 185 ms. Bursts of 20 verified writes
  were clean with 500 to 0 ms between them; a longer run with 0 ms had one late
  reply after 30 writes, so leave about 50 ms.
- **Use one connection at a time.** With a second client connected, a reply to
  its request arrived on the first client's connection, one byte ahead in the
  TCP sequence. The host holds such data back, and that connection never
  recovers.
- **A lost reply is not sent again by the unit.** The connection then stays
  silent, and only a new one helps. One loss with a single client followed a
  reply that reached the host but was not accepted. The host had counted four
  packets with a bad IP header checksum in 10.5 hours, which may be the cause.
- **Losses can repeat for an hour.** After a loss the next connection may be
  accepted and stay mute. If it is closed with a request unacknowledged, the
  host keeps resending that request. When the unit takes it some seconds later,
  the connection opened meanwhile goes out of step and is lost too. Aborting the
  mute connection (`SO_LINGER` on, 0 s) should prevent this. That follows from
  the captures. An application has closed such connections this way on the unit
  since 2026-12-23; whether it ends the repeated losses is not yet known.
- **Standby:** the unit answers reads in standby. Writing `standby` 0 woke it in
  under 30 s. It came back with its stored power-on settings, and
  `power_cycles` was one higher.

## Read-only Ethernet recovery acceptance

1. Stop other control clients. Start `ReconnectingCorio2` with writes disabled and
   the configured Ethernet endpoint. Observe synchronization and check the
   ready snapshot against the target identity (118/94/570) and live display.
2. Interrupt Ethernet while idle and record how long it takes for ready status
   and its snapshot to disappear. Restore Ethernet and wait for a new ready
   generation. Compare the fresh context and geometry with the front panel.
3. Repeat during a read. Check that the old call returns a connection error,
   updates from that generation stop and a new read succeeds on the next
   generation. Confirm a command queued for the old generation is rejected.
4. Close the supervisor during backoff and confirm that it stops reconnecting.

Use a loopback peer for interrupted-write and batch recovery tests. Observe the
uncertain result, verify the pre-apply backup, and count the commands on the
replacement connection to confirm that no writes were replayed.
