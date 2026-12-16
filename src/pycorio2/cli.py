"""Read-only diagnostics and explicitly confirmed Ethernet bench testing."""
import argparse
import json
import sys
from pathlib import Path

from .client import Corio2
from .bench import geometry_bench, shrink_dependency_bench
from .errors import CorioError
from .fields import FIELDS, GEOMETRY_WRITE_RANGES
from .profiles import ProfileStore, apply_profile, compare_profiles, read_json
from .pacing import benchmark_read_pacing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CORIO2 diagnostics and supervised geometry tests")
    endpoints = parser.add_mutually_exclusive_group()
    endpoints.add_argument("--host", help="CORIO Ethernet host or IP")
    endpoints.add_argument("--serial", help="RS-232 port (requires serial extra)")
    parser.add_argument("--port", type=int, default=10001)
    parser.add_argument("--baudrate", type=int, default=57600)
    parser.add_argument("--command-gap-ms", type=float, default=250, help="Opt-in pacing override; default 250 ms")
    parser.add_argument("--profiles-dir", type=Path,
                        default=Path.home() / ".pycorio2" / "profiles",
                        help="Persistent profile directory")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("identity")
    commands.add_parser("diagnostics")
    pace = commands.add_parser("benchmark-pacing", help="Read-only progressively shorter command gaps")
    pace.add_argument("--rounds", type=int, default=2)
    read = commands.add_parser("read")
    read.add_argument("field", choices=FIELDS)
    capture = commands.add_parser("capture")
    capture.add_argument("name")
    watch = commands.add_parser("watch", help="Listen to unsolicited value frames")
    watch.add_argument("--seconds", type=float, default=30)
    bench = commands.add_parser("bench-geometry", help="Explicitly confirmed Ethernet write test")
    bench.add_argument("field", choices=GEOMETRY_WRITE_RANGES)
    target = bench.add_mutually_exclusive_group(required=True)
    target.add_argument("--delta", type=int, help="Change relative to live original")
    target.add_argument("--value", type=int, help="Absolute target")
    commands.add_parser("bench-shrink-dependency",
                        help="Supervised shrink-enable + H shrink test")
    save = commands.add_parser("profile-capture", help="Capture and save a new named profile")
    save.add_argument("name")
    list_profiles = commands.add_parser("profile-list")
    list_profiles.add_argument("--backup", action="store_true")
    show = commands.add_parser("profile-show")
    show.add_argument("id")
    show.add_argument("--backup", action="store_true")
    import_profile = commands.add_parser("profile-import", help="Import schema-1 captured JSON")
    import_profile.add_argument("path", type=Path)
    diff = commands.add_parser("profile-diff")
    diff.add_argument("id")
    diff.add_argument("--backup", action="store_true")
    apply = commands.add_parser("profile-apply", help="Preview and explicitly confirm restore")
    apply.add_argument("id")
    apply.add_argument("--backup", action="store_true")
    modes = apply.add_mutually_exclusive_group()
    modes.add_argument("--fast", action="store_true", help="Opt-in optimized verification workflow")
    modes.add_argument("--batch", action="store_true", help="Opt-in ACK-driven batch with final full verification")
    apply.add_argument("--accept-local-timing-ids", action="store_true",
                       help="Confirm timing definitions are unchanged; local IDs are not fingerprints")
    args = parser.parse_args(argv)
    testing = args.command in ("bench-geometry", "bench-shrink-dependency")
    profile_apply = args.command == "profile-apply"
    local = args.command in ("profile-list", "profile-show", "profile-import")
    if not local and not (args.host or args.serial):
        parser.error("A device endpoint is required")
    if (testing or args.command == "benchmark-pacing" or args.command.startswith("profile-") and not local) and not args.host:
        parser.error("Profile operations and geometry testing are Ethernet-only for now")
    store = ProfileStore(args.profiles_dir)
    try:
        if local:
            if args.command == "profile-list":
                data = store.list(backup=args.backup)
            elif args.command == "profile-show":
                data = store.load(args.id, backup=args.backup)
            else:
                data = {"id": store.save(read_json(args.path))}
            print(json.dumps(data, indent=2))
            return 0
        client = (Corio2.tcp(args.host, args.port, command_gap=args.command_gap_ms / 1000, allow_writes=testing or profile_apply,
                             allow_experimental_geometry=testing or profile_apply) if args.host else
                  Corio2.serial(args.serial, args.baudrate, command_gap=args.command_gap_ms / 1000))
        with client:
            if args.command == "watch":
                import time
                end = time.monotonic() + args.seconds
                while time.monotonic() < end:
                    if not client.connected:
                        raise CorioError("Disconnected while watching")
                    observations, dropped = client.drain_updates()
                    if dropped:
                        print(f"Dropped {dropped} observations", file=sys.stderr)
                    for item in observations:
                        print(json.dumps({"sequence": item.sequence,
                                          "address": vars(item.address),
                                          "raw_value": item.raw_value}), flush=True)
                    time.sleep(0.1)
                return 0
            if args.command == "benchmark-pacing":
                data = benchmark_read_pacing(client, rounds=args.rounds,
                                             report=lambda msg: print(msg, file=sys.stderr, flush=True))
                print(json.dumps(data, indent=2))
                return 0 if data["status"] == "passed" else 1
            elif args.command == "profile-capture":
                print("Capturing a stable profile...", file=sys.stderr, flush=True)
                profile = client.capture(args.name)
                data = {"id": store.save(profile), "profile": profile}
            elif args.command in ("profile-diff", "profile-apply"):
                desired = store.load(args.id, backup=args.backup)
                print("Reading current configuration...", file=sys.stderr, flush=True)
                preview = (client._single_snapshot("Current configuration")
                           if profile_apply and (args.fast or args.batch) else client.capture("Current configuration"))
                data = compare_profiles(preview, desired)
                if profile_apply:
                    print(json.dumps(data, indent=2), file=sys.stderr, flush=True)
                    if not data["compatible"]:
                        print(json.dumps({"status": "blocked", **data}, indent=2))
                        return 1
                    if not args.accept_local_timing_ids:
                        raise CorioError("No writes sent. Verify the timing definitions are unchanged and pass --accept-local-timing-ids")
                    print("Type APPLY to authorize these changes: ", file=sys.stderr, end="", flush=True)
                    if input().strip() != "APPLY":
                        print(json.dumps({"status": "cancelled", "writes": 0}))
                        return 0
                    data = apply_profile(
                        client, store, desired, preview=preview, accept_local_timing_ids=True, fast=args.fast, batch=args.batch,
                        progress=lambda message: print(message, file=sys.stderr, flush=True))
                    print(json.dumps(data, indent=2))
                    return 0 if data["status"] == "verified" else 1
            elif args.command == "bench-shrink-dependency":
                data = shrink_dependency_bench(client)
            elif args.command == "bench-geometry":
                data = geometry_bench(client, args.field, delta=args.delta, value=args.value)
            elif args.command == "identity":
                data = client.identity()
            elif args.command == "diagnostics":
                data = client.diagnostics()
            elif args.command == "read":
                data = {args.field: client.read(args.field)}
            else:
                data = client.capture(args.name)
            print(json.dumps(data, indent=2))
        return 0
    except (CorioError, OSError, ValueError, ImportError, EOFError) as exc:
        print(f"pycorio2: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
