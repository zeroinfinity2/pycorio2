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
| Complete profile capture | Prototype only, no live acceptance | Two-pass read-only capture, offline tested |
| Native preset select/recall | Preset 2 recalled in prior experiment | Deferred; fixtures verify protocol only |
| Full profile apply, timing editing, preset storage | Not established | Deferred; not exposed |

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

## Hardware acceptance procedure (0.1 steps reported by owner; new 0.2 tests pending)

1. Stop any other device clients. Install locally on a computer on the scaler's LAN.
2. Run identity and diagnostics. Compare IDs to prior results (118/94/570) and live display; check changing diagnostics against the equipment, not archived numbers.
3. Read horizontal shift and source aspect. Use watch while adjusting H shift from the panel; confirm observations follow the display. Restore original value manually.
4. Capture an Advanced RGB/DVI profile twice without changing settings. Compare context and geometry sections, ignoring capture timestamps. Confirm no visual or stored preset changes. Manually change one geometry field, capture again and inspect the difference.
5. Disconnect Ethernet during a read; confirm error, no stale cache, then reconnect with a new client.
6. Only after the read-only checks pass, individually authorize the two opt-in write tests, recording original values and verifying physical output and readback before/after manual restoration. Never run an unknown timing experiment with the CRT connected.
7. RS-232 test separately, with Ethernet client stopped, documented electrical interface and matching serial configuration.
