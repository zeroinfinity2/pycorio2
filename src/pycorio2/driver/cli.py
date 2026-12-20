"""Diagnostic command line for the CORIO2 driver. Runs without RackIO.

    python -m pycorio2.driver --host <address> info
    python -m pycorio2.driver decode F44004100830000050D

Reads are the default. Anything that sends a write needs --enable-writes, shows
what it will send, and asks for confirmation unless --yes is given. Preset store,
power-on store and timing data are never written.

Exit codes: 0 success, 1 the device did not confirm, 2 usage, 3 connection
failure, 4 refused by the write policy or not confirmed by the operator.
"""

from __future__ import annotations

import argparse
import dataclasses
import enum
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Sequence

from .. import __version__
from . import profile as profiles, resolutions
from .client import C2_6104A_WATCH
from .errors import CorioError, NotPermitted, ProtocolError, TransportError, ValidationError
from .protocol import Address, ParseIssue, StreamParser
from .registry import REGISTRY, FunctionDef, Scope, source_code, source_label
from .session import DeviceUpdate, Outcome, Session, WritePolicy


EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_CONNECTION, EXIT_REFUSED = 0, 1, 2, 3, 4


class Refused(Exception):
    pass


def jsonable(value: Any) -> Any:
    if isinstance(value, Address):
        return {"channel": value.channel, "window": value.window_letter, "output": value.output + 1,
                "function": f"0x{value.function:03X}"}
    if isinstance(value, enum.Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        if hasattr(value, "to_json"):
            return value.to_json()
        return {item.name: jsonable(getattr(value, item.name)) for item in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {str(key if not isinstance(key, Address) else str(key)): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


class Output:
    def __init__(self, as_json: bool):
        self.as_json = as_json
        self.data: dict[str, Any] = {}

    def line(self, text: str = "") -> None:
        if not self.as_json:
            print(text)

    def put(self, key: str, value: Any) -> None:
        self.data[key] = jsonable(value)

    def finish(self) -> None:
        if self.as_json:
            print(json.dumps(self.data, indent=2))


def where(definition: FunctionDef, address: Address) -> str:
    if definition.scope is Scope.SOURCE:
        return source_label(address.channel)
    if definition.scope is Scope.WINDOW:
        return f"window {address.window_letter}"
    if definition.scope is Scope.OUTPUT:
        return f"output {address.output + 1}"
    return ""


def address_options(args) -> dict:
    options = {}
    if getattr(args, "window", None):
        options["window"] = args.window
    if getattr(args, "output", None):
        options["output"] = args.output
    if getattr(args, "source", None):
        options["source"] = source_code(args.source)
    return options


# Connection -----------------------------------------------------------------

def make_session(args, policy: WritePolicy = WritePolicy(), listener=None) -> Session:
    if args.simulate:
        from .simulator import LoopbackTransport

        transport = LoopbackTransport()
    else:
        host = args.host or os.environ.get("CORIO_HOST")
        if not host:
            raise ValidationError("give --host or set CORIO_HOST (or use --simulate)")
        from .transport import TcpTransport

        transport = TcpTransport(host, args.port, connect_timeout=args.connect_timeout)
    session = Session(transport, timeout=args.timeout, policy=policy, listener=listener)
    session.open()
    return session


def confirm(args, lines: Sequence[str]) -> None:
    print("About to send to the CORIO:", file=sys.stderr)
    for text in lines:
        print("  " + text, file=sys.stderr)
    if args.yes:
        return
    if not sys.stdin.isatty():
        raise Refused("not confirmed: run interactively or add --yes")
    print("Type YES to send: ", end="", file=sys.stderr, flush=True)
    if input().strip() != "YES":
        raise Refused("not confirmed by the operator")


def write_policy(args) -> WritePolicy:
    if not getattr(args, "enable_writes", False):
        raise Refused("this command writes to the CORIO; add --enable-writes after approval")
    return WritePolicy(enabled=True, allow_selectors=getattr(args, "allow_selector", False),
                       allow_actions=getattr(args, "allow_actions", False),
                       allow_high_impact=getattr(args, "allow_high_impact", False))


# Commands --------------------------------------------------------------------

def cmd_functions(args, out: Output) -> int:
    items = list(REGISTRY)
    if args.markdown:
        print("| Key | Function | Scope | Access | Range or values | Safety | Validation | Manual | Notes |")
        print("|---|---|---|---|---|---|---|---|---|")
        for item in items:
            values = ", ".join(f"{key} {name}" for key, name in item.enum.items()) or (
                f"{item.minimum}..{item.maximum}" if item.minimum is not None else "")
            print(f"| `{item.key}` | `0x{item.function:03X}` | {item.scope.value} | {item.access.value} | "
                  + " ".join(part for part in (values, item.unit) if part) + f" | {item.safety.name.lower()}"
                  f"{' (high impact)' if item.high_impact else ''} | {item.validation.name.lower()}"
                  f"{': ' + item.observed if item.observed else ''} | p.{item.doc.page} "
                  f"{item.doc.item} | {item.notes.replace('|', '/')} |")
        return EXIT_OK
    out.put("functions", [{"key": item.key, "function": f"0x{item.function:03X}", "name": item.name,
                           "scope": item.scope, "access": item.access, "kind": item.kind, "minimum": item.minimum,
                           "maximum": item.maximum, "unit": item.unit, "enum": item.enum, "safety": item.safety.name,
                           "high_impact": item.high_impact, "validation": item.validation.name,
                           "observed": item.observed, "doc": str(item.doc), "notes": item.notes} for item in items])
    for item in items:
        out.line(f"{item.key:24} 0x{item.function:03X} {item.scope.value:10} {item.access.value:10} "
                 f"{item.safety.name.lower():10} {item.validation.name.lower()}")
    return EXIT_OK


def cmd_decode(args, out: Output) -> int:
    texts = list(args.packets)
    if args.file:
        texts.append(Path(args.file).read_text(encoding="ascii", errors="replace"))
    parser = StreamParser(max_pending=4096)
    status = EXIT_OK
    decoded = []
    for text in texts:
        data = text.encode("ascii", "replace").replace(b"\\r", b"\r").replace(b"\r\n", b"\r").replace(b"\n", b"\r")
        if not data.endswith(b"\r"):
            data += b"\r"
        for item in parser.feed(data):
            if isinstance(item, ParseIssue):
                status = EXIT_FAILED
                decoded.append({"error": item.error.fault.value, "detail": str(item.error),
                                "raw": item.error.raw.decode("ascii", "replace")})
                out.line(f"INVALID  {item.error.raw.decode('ascii', 'replace')!r}: {item.error}")
                continue
            definition = REGISTRY.for_address(item.address)
            kind = ("read request" if item.is_read else "reply" if item.is_reply
                    else "refusal or write request")
            value = None if item.payload is None else item.value(signed=definition.signed if definition else False)
            name = definition.key if definition else "undescribed"
            described = definition.describe(value) if definition and value is not None else ""
            decoded.append({"packet": item.text(), "command": f"0x{item.command:02X}", "kind": kind,
                            "address": jsonable(item.address), "function": name, "raw": item.payload,
                            "value": value, "described": described})
            out.line(f"{item.text():20} {kind:24} {name:20} {item.address}"
                     + (f"  value {value}" + (f" ({described})" if described and described != str(value) else "")
                        if value is not None else ""))
    out.put("packets", decoded)
    return status


def read_all(session: Session, items) -> list:
    rows = []
    source = None
    for item in items:
        definition = REGISTRY.get(item.key)
        if definition.scope is Scope.SOURCE:
            if source is None:
                continue
            address = definition.address(source=source)
        else:
            address = definition.address(window=item.window, output=item.output)
        result = session.read_address(address)
        if item.key == "window_source" and result.ok and item.window == "A":
            source = result.value
        rows.append((definition, address, result))
    return rows


def show_rows(out: Output, rows, title: str) -> None:
    out.put(title, [{"key": definition.key, "where": where(definition, address), "status": result.status,
                     "value": result.value, "described": definition.describe(result.value) if result.ok else None,
                     "detail": result.detail} for definition, address, result in rows])
    for definition, address, result in rows:
        text = definition.describe(result.value) if result.ok else result.status.value.replace("_", " ")
        out.line(f"{definition.key:24} {where(definition, address):12} {text}")


def cmd_info(args, out: Output) -> int:
    session = make_session(args)
    try:
        keys = ("firmware_version", "product_type", "board_type", "options_installed", "resolution_count",
                "still_image_count", "hours_in_use", "power_cycles", "firmware_updates", "air_temperature",
                "board_temperature", "regulator_temperature", "pld_temperature", "fan_speed",
                "standby")
        rows = [(REGISTRY.get(key), REGISTRY.get(key).address(), session.read(key)) for key in keys]
        out.line(f"CORIO via {session.transport.description}")
        show_rows(out, rows, "info")
        return EXIT_OK if rows[0][2].ok else EXIT_FAILED
    finally:
        session.close()


def cmd_state(args, out: Output) -> int:
    session = make_session(args)
    try:
        rows = read_all(session, C2_6104A_WATCH)
        show_rows(out, rows, "state")
        return EXIT_OK if any(result.ok for _, _, result in rows) else EXIT_FAILED
    finally:
        session.close()


def cmd_read(args, out: Output) -> int:
    session = make_session(args)
    try:
        definition = REGISTRY.get(args.key)
        result = session.read(definition, **address_options(args))
        show_rows(out, [(definition, result.address, result)], "read")
        return EXIT_OK if result.ok else EXIT_FAILED
    finally:
        session.close()


def cmd_read_raw(args, out: Output) -> int:
    address = Address(int(args.channel, 0), ord(args.window.upper()), args.output - 1, int(args.function, 16))
    session = make_session(args)
    try:
        result = session.read_address(address)
        out.put("read", result)
        out.line(f"{address}: " + (f"{result.raw} (0x{result.raw:06X})" if result.ok else result.status.value))
        return EXIT_OK if result.ok else EXIT_FAILED
    finally:
        session.close()


def cmd_probe(args, out: Output) -> int:
    session = make_session(args)
    try:
        source = session.read("window_source")
        rows = []
        for definition in REGISTRY:
            if not definition.readable or definition.audible or definition.scope is Scope.RESOLUTION:
                continue
            if definition.scope is Scope.SOURCE and not source.ok:
                continue
            address = definition.address(source=source.value) if definition.scope is Scope.SOURCE else \
                definition.address()
            rows.append((definition, address, session.read_address(address)))
        out.put("capabilities", [{"key": definition.key, "where": where(definition, address),
                                  "capability": session.capabilities.get(address), "value": result.value,
                                  "documented": str(definition.doc), "validation": definition.validation.name}
                                 for definition, address, result in rows])
        for definition, address, result in rows:
            out.line(f"{definition.key:24} {where(definition, address):12} "
                     f"{session.capabilities.get(address).value:10} "
                     f"{definition.describe(result.value) if result.ok else ''}")
        return EXIT_OK
    finally:
        session.close()


def cmd_monitor(args, out: Output) -> int:
    events = []

    def listener(event):
        if isinstance(event, DeviceUpdate):
            definition = REGISTRY.for_address(event.address)
            text = definition.describe(event.value) if definition else str(event.raw)
            events.append({"time": time.strftime("%H:%M:%S"), "key": event.key, "address": jsonable(event.address),
                           "value": event.value, "described": text})
            out.line(f"{time.strftime('%H:%M:%S')} {event.key or 'undescribed':24} {event.address}  {text}")
        else:
            out.line(f"{time.strftime('%H:%M:%S')} {type(event).__name__}: {getattr(event, 'error', event)}")

    session = make_session(args, listener=listener)
    out.line(f"Monitoring {session.transport.description}; press Ctrl+C to stop.")
    try:
        deadline = None if args.seconds is None else time.monotonic() + args.seconds
        while deadline is None or time.monotonic() < deadline:
            session.pump(0.5 if deadline is None else min(0.5, max(deadline - time.monotonic(), 0)))
    except KeyboardInterrupt:
        pass
    finally:
        session.close()
    out.put("events", events)
    return EXIT_OK


def cmd_snapshot(args, out: Output) -> int:
    session = make_session(args)
    try:
        rows = read_all(session, C2_6104A_WATCH)
        data = {"format": "rackio.corio.snapshot", "version": 1, "captured": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "fields": [{"key": definition.key, "where": where(definition, address), "address": jsonable(address),
                            "status": result.status.value, "raw": result.raw, "value": result.value}
                           for definition, address, result in rows]}
        text = json.dumps(data, indent=2) + "\n"
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
            out.line(f"Saved {len(rows)} fields to {args.out}")
        else:
            print(text, end="")
        return EXIT_OK
    finally:
        session.close()


def load_profile(path: str) -> profiles.Profile:
    return profiles.Profile.loads(Path(path).read_text(encoding="utf-8"))


def show_problems(out: Output, problems) -> None:
    out.put("problems", problems)
    for problem in problems:
        out.line(f"{problem.severity.value.upper():8} {problem.key}: {problem.message}")


def cmd_profile_capture(args, out: Output) -> int:
    session = make_session(args)
    try:
        captured = profiles.capture(session, args.name, window=args.window or "A", notes=args.notes or "")
    finally:
        session.close()
    text = captured.dumps()
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        out.line(f"Saved profile {captured.name!r} with {len(captured.settings)} settings to {args.out}")
    elif not out.as_json:
        print(text, end="")
    out.put("profile", captured)
    for item in captured.omitted:
        out.line(f"NOT CAPTURED {item.key} {item.where}: {item.reason}")
    return EXIT_OK if not captured.omitted else EXIT_FAILED


def cmd_profile_check(args, out: Output) -> int:
    loaded = load_profile(args.file)
    problems = profiles.validate(loaded)
    out.line(f"Profile {loaded.name!r}: {len(loaded.settings)} settings, {len(loaded.prerequisites)} prerequisites")
    show_problems(out, problems)
    return EXIT_FAILED if any(item.severity is profiles.Severity.ERROR for item in problems) else EXIT_OK


def show_plan(out: Output, prepared: profiles.Plan) -> None:
    out.put("plan", {"steps": [{"key": step.setting.key, "where": step.setting.where(), "from": step.current,
                                "to": step.setting.value, "high_impact": step.high_impact} for step in prepared.steps],
                     "unchanged": [item.key for item in prepared.unchanged], "blocked": prepared.blocked})
    for check in prepared.prerequisites:
        out.line(f"PREREQUISITE {check.setting.key} {check.setting.where()}: expected {check.setting.value}, "
                 f"{check.status.value}" + (f" ({check.current})" if check.current is not None else ""))
    for number, step in enumerate(prepared.steps, 1):
        definition = step.setting.definition()
        out.line(f"{number:2}. {step.setting.key:20} {step.setting.where():12} "
                 f"{definition.describe(step.current)} -> {definition.describe(step.setting.value)}"
                 + ("  [high impact]" if step.high_impact else ""))
    if not prepared.steps:
        out.line("Nothing to change.")
    show_problems(out, prepared.problems)


def cmd_profile_compare(args, out: Output, *, as_plan: bool = False) -> int:
    loaded = load_profile(args.file)
    session = make_session(args)
    try:
        current = profiles.read_current(session, loaded)
        capabilities = dict(session.capabilities)
    finally:
        session.close()
    if as_plan:
        prepared = profiles.plan(loaded, current, capabilities=capabilities)
        out.line(f"Dry run for {loaded.name!r}. Nothing was written.")
        show_plan(out, prepared)
        return EXIT_FAILED if prepared.blocked else EXIT_OK
    rows = profiles.compare(loaded, current)
    out.put("comparison", [{"key": row.setting.key, "where": row.setting.where(), "saved": row.setting.value,
                            "current": row.current, "status": row.status, "detail": row.detail} for row in rows])
    for row in rows:
        out.line(f"{row.status.value:9} {row.setting.key:20} {row.setting.where():12} saved {row.setting.value}, "
                 f"current {row.current if row.current is not None else row.detail}")
    return EXIT_OK if all(row.status is profiles.Match.MATCH for row in rows) else EXIT_FAILED


def cmd_profile_apply(args, out: Output) -> int:
    loaded = load_profile(args.file)
    policy = write_policy(args)
    recovery_path = Path(args.recovery_out or f"corio-recovery-{uuid.uuid4().hex}.json")
    saved_recovery = False

    def keep_recovery(snapshot: profiles.Profile) -> None:
        nonlocal saved_recovery
        with recovery_path.open("x", encoding="utf-8") as stream:
            stream.write(snapshot.dumps())
            stream.flush()
            os.fsync(stream.fileno())
        saved_recovery = True

    session = make_session(args, policy)
    try:
        current = profiles.read_current(session, loaded)
        prepared = profiles.plan(loaded, current, capabilities=dict(session.capabilities))
        show_plan(out, prepared)
        if prepared.blocked:
            out.line("The plan is blocked; nothing was written.")
            return EXIT_FAILED
        if not prepared.steps:
            return EXIT_OK
        confirm(args, [f"{step.setting.key} {step.setting.where()} -> {step.setting.value}" for step in prepared.steps])
        report = profiles.apply(session, prepared, keep_recovery=keep_recovery)
        after = session.cache.snapshot()
    finally:
        session.close()
    out.put("report", {"outcome": report.outcome, "detail": report.detail, "steps": report.steps})
    out.line(f"Outcome: {report.outcome.value}. {report.detail}")
    for step in report.steps:
        out.line(f"  {step.status.value:13} {step.setting.key:20} before {step.before} after {step.after} {step.detail}")
    if saved_recovery:
        out.put("recovery_path", str(recovery_path))
        out.line(f"Recovery snapshot saved to {recovery_path} before writing.")
        back = profiles.recovery_plan(report, after)
        if back is not None and report.outcome is not Outcome.CONFIRMED:
            out.line("Recovery plan (not executed):")
            show_plan(out, back)
    return EXIT_OK if report.outcome is Outcome.CONFIRMED else EXIT_FAILED


def cmd_write(args, out: Output) -> int:
    definition = REGISTRY.get(args.key)
    policy = write_policy(args)
    reason = policy.refusal(definition)
    if reason:
        raise Refused(reason)
    definition.check(args.value)
    session = make_session(args, policy)
    try:
        options = address_options(args)
        before = session.read(definition, **options) if definition.readable else None
        confirm(args, [f"{definition.key} {where(definition, definition.address(**options))}: "
                       f"{definition.describe(before.value) if before is not None and before.ok else 'unknown'} -> "
                       f"{definition.describe(args.value)}"])
        result = session.write(definition, args.value, **options)
    finally:
        session.close()
    out.put("write", result)
    out.line(f"{result.outcome.value}: reply {result.reply}, readback {result.readback}. {result.detail}")
    return EXIT_OK if result.outcome in (Outcome.CONFIRMED, Outcome.ACKNOWLEDGED) else EXIT_FAILED


def parse_ids(text: str) -> list[int]:
    ids = []
    for part in text.split(","):
        if "-" in part:
            low, high = (int(value) for value in part.split("-", 1))
            ids.extend(range(low, high + 1))
        elif part.strip():
            ids.append(int(part))
    return ids


def cmd_resolutions_count(args, out: Output) -> int:
    session = make_session(args)
    try:
        total = resolutions.count(session)
        current = session.read("output_resolution")
        detected = session.read("source_resolution")
    finally:
        session.close()
    out.put("count", total)
    out.put("output_resolution", current.value)
    out.put("source_resolution_window_a", detected.value)
    out.line(f"Resolutions in database: {total if total is not None else 'unknown'}")
    out.line(f"Output resolution entry: {current.value if current.ok else current.status.value}")
    out.line(f"Window A input entry: {detected.value if detected.ok else detected.status.value}")
    return EXIT_OK if total is not None else EXIT_FAILED


def cmd_resolutions_export(args, out: Output) -> int:
    if not args.allow_selector:
        raise Refused("reading timings changes the shared 'image to adjust' selector; add --allow-selector")
    args.enable_writes = True
    policy = write_policy(args)
    ids = parse_ids(args.ids) if args.ids else None
    session = make_session(args, policy)
    try:
        confirm(args, ["image_to_adjust (selector) for each entry " + (args.ids or "1..count")
                       + ", then restored. Timing values are read only."])
        try:
            export = resolutions.read_database(session, ids)
            status = EXIT_OK
        except resolutions.Interrupted as error:
            export = error.export
            out.line(f"STOPPED: {error}")
            status = EXIT_FAILED
    finally:
        session.close()
    Path(args.out).write_text(export.dumps(), encoding="utf-8")
    out.put("export", {"entries": len(export.entries), "missing": export.missing,
                       "selector_restored": export.selector_restored})
    out.line(f"Saved {len(export.entries)} entries to {args.out}; selector restored: {export.selector_restored}")
    for entry in export.entries:
        out.line(f"  {entry.id:4} {entry.label:24} {entry.fingerprint}")
    return status


def cmd_resolutions_diff(args, out: Output) -> int:
    before = resolutions.Export.loads(Path(args.before).read_text(encoding="utf-8"))
    after = resolutions.Export.loads(Path(args.after).read_text(encoding="utf-8"))
    changes = resolutions.diff(before, after)
    out.put("differences", changes)
    for change in changes:
        out.line(f"{change.id:4} {change.change} {' '.join(change.fields)}")
    if not changes:
        out.line("No differences.")
    return EXIT_OK if not changes else EXIT_FAILED


# Parser ------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pycorio2-driver",
                                     description="tvONE CORIO2 diagnostics (read only unless --enable-writes)")
    parser.add_argument("--version", action="version", version=f"pycorio2-driver {__version__}")
    parser.add_argument("--host", help="device address (or CORIO_HOST)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("CORIO_PORT", "10001")))
    parser.add_argument("--timeout", type=float, default=1.0, help="reply timeout in seconds")
    parser.add_argument("--connect-timeout", type=float, default=5.0)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--simulate", action="store_true", help="use the built-in simulator; no network")
    commands = parser.add_subparsers(dest="command", required=True)

    def address(sub, source=True):
        sub.add_argument("--window", help="window letter, default A")
        sub.add_argument("--output", type=int, help="output number, default 1")
        if source:
            sub.add_argument("--source", help="source such as RGB2 for source settings")

    def writes(sub):
        sub.add_argument("--enable-writes", action="store_true", help="allow writes (after approval)")
        sub.add_argument("--allow-high-impact", action="store_true",
                         help="allow writes that change resolution, source, enable or power state")
        sub.add_argument("--yes", action="store_true", help="do not ask for confirmation")

    sub = commands.add_parser("functions", help="list the function registry (offline)")
    sub.add_argument("--markdown", action="store_true")
    sub.set_defaults(handler=cmd_functions, offline=True)
    sub = commands.add_parser("decode", help="decode recorded packets (offline)")
    sub.add_argument("packets", nargs="*")
    sub.add_argument("--file")
    sub.set_defaults(handler=cmd_decode, offline=True)
    commands.add_parser("info", help="identification and telemetry").set_defaults(handler=cmd_info)
    commands.add_parser("state", help="read the watched scaler state").set_defaults(handler=cmd_state)
    sub = commands.add_parser("read", help="read one registry function")
    sub.add_argument("key")
    address(sub)
    sub.set_defaults(handler=cmd_read)
    sub = commands.add_parser("read-raw", help="read any function code (read only)")
    sub.add_argument("function", help="hex function code, such as 0AD")
    sub.add_argument("--window", default="A")
    sub.add_argument("--output", type=int, default=1)
    sub.add_argument("--channel", default="0")
    sub.set_defaults(handler=cmd_read_raw)
    commands.add_parser("probe", help="report which registry functions answer").set_defaults(handler=cmd_probe)
    sub = commands.add_parser("monitor", help="print unsolicited updates")
    sub.add_argument("--seconds", type=float)
    sub.set_defaults(handler=cmd_monitor)
    sub = commands.add_parser("snapshot", help="save the watched state as JSON")
    sub.add_argument("--out")
    sub.set_defaults(handler=cmd_snapshot)

    profile = commands.add_parser("profile", help="software profiles").add_subparsers(dest="action", required=True)
    sub = profile.add_parser("capture", help="read current settings into a profile (read only)")
    sub.add_argument("name")
    sub.add_argument("--out")
    sub.add_argument("--window")
    sub.add_argument("--notes")
    sub.set_defaults(handler=cmd_profile_capture)
    sub = profile.add_parser("check", help="validate a profile file (offline)")
    sub.add_argument("file")
    sub.set_defaults(handler=cmd_profile_check, offline=True)
    sub = profile.add_parser("compare", help="compare a profile with the device (read only)")
    sub.add_argument("file")
    sub.set_defaults(handler=cmd_profile_compare)
    sub = profile.add_parser("plan", help="dry run: list the writes needed (read only)")
    sub.add_argument("file")
    sub.set_defaults(handler=lambda args, out: cmd_profile_compare(args, out, as_plan=True))
    sub = profile.add_parser("apply", help="apply a profile with verification (writes)")
    sub.add_argument("file")
    sub.add_argument("--recovery-out")
    writes(sub)
    sub.set_defaults(handler=cmd_profile_apply)

    sub = commands.add_parser("write", help="write one setting with verification (writes)")
    sub.add_argument("key")
    sub.add_argument("value", type=int)
    address(sub)
    writes(sub)
    sub.add_argument("--allow-actions", action="store_true", help="allow triggers such as preset load")
    sub.add_argument("--allow-selector", action="store_true")
    sub.set_defaults(handler=cmd_write)

    res = commands.add_parser("resolutions", help="resolution database (read only)").add_subparsers(
        dest="action", required=True)
    res.add_parser("count", help="database size and the entries in use").set_defaults(handler=cmd_resolutions_count)
    sub = res.add_parser("export", help="back up timing entries via the selector")
    sub.add_argument("--out", required=True)
    sub.add_argument("--ids", help="entries such as 1-20,45")
    sub.add_argument("--allow-selector", action="store_true", help="permit changing and restoring the selector")
    sub.add_argument("--yes", action="store_true")
    sub.set_defaults(handler=cmd_resolutions_export)
    sub = res.add_parser("diff", help="compare two exports (offline)")
    sub.add_argument("before")
    sub.add_argument("after")
    sub.set_defaults(handler=cmd_resolutions_diff, offline=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    out = Output(args.json)
    try:
        status = args.handler(args, out)
    except Refused as error:
        print(f"refused: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except NotPermitted as error:
        print(f"refused: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except TransportError as error:
        print(f"connection failed: {error}", file=sys.stderr)
        return EXIT_CONNECTION
    except (ValidationError, ProtocolError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    except OSError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_FAILED
    except CorioError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_FAILED
    out.finish()
    return status


if __name__ == "__main__":
    sys.exit(main())
