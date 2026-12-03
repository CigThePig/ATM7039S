"""Operator CLI. Every device operation starts with an explicit owner confirmation."""
import argparse
import json
from pathlib import Path
import sys
import time

from .evidence import Capture, export, open_capture, public_summary
from .offline import V3_REFERENCE, compare, import_log, import_v3
from .policy import KORIKI, POLICY_VERSION, PROBES, PROFILES, Denied, plan
from .shutdown import investigate
from .transport import TransportError, USBSession, discover_adb, operator_lock

DEFAULT_OUTPUT = Path.home() / "ATM7039S-Research" / "captures"
APPROVAL = "APPROVE KORIKI S0"


def progress(message):
    print(message, file=sys.stderr, flush=True)


def emit(obj, as_json):
    if as_json:
        print(json.dumps(obj, indent=2, ensure_ascii=True))
    elif obj.get("kind") == "atm7039s.adb-research.capture":
        print(public_summary(obj), end="")
    elif obj.get("kind") == "atm7039s.adb-research.comparison":
        print(obj["interpretation"])
        for row in obj["measurements"]:
            print(f"{row['id']}: {row['status']} ({row['window']})")
            for field in row["fields"]:
                if field["status"] != "equal":
                    print(f"  {field['field']} — {field['status']}: {field['left']} -> {field['right']}")
    elif obj.get("kind") == "atm7039s.adb-research.shutdown":
        for row in obj["cases"]:
            print(f"{row['id']}: {row['terminal']}; physical: {row['physical']}; recovery: {row['recovery']}")
            for item in row["operations"]:
                vals = [f"0x{item[key]:04x}" if item[key] is not None else "unavailable"
                        for key in ("before", "requested", "observed")]
                print(f"  {item['register']}: {item['state']}; before/requested/observed {', '.join(vals)}")
        print(obj["conclusion"])
        print(obj["next_discriminator"])
    else:
        print(json.dumps(obj, indent=2, ensure_ascii=True))


def run_live(args):
    mode = args.mode if args.command == "capture" else args.command
    requested = plan(mode, getattr(args, "selection", None), args.profile)
    if args.owner_confirm != APPROVAL:
        raise Denied("Owner confirmation is required. See the physical validation plan before using a device.")
    with operator_lock():
        return capture_live(args, requested, discover_adb(args.adb))


def capture_live(args, requested, adb):
    started = time.monotonic()
    cap = Capture(args.output, origin="operator-usb", source="owner-authorized-session")
    active_item = "identity"
    result_counts = {"complete": 0, "skipped": 0, "failed": 0}

    def report(label):
        counts = ", ".join(f"{key} {value}" for key, value in result_counts.items())
        progress(f"{time.monotonic() - started:.1f}s, {counts} of {len(requested) + 2}: {label}")

    session = USBSession(adb, owner_approved=True, heartbeat=lambda: report(f"collecting {active_item}"))
    cap.obj["audit"] = session.audit
    cap.obj["host_audit"] = session.host_audit
    expected = ["ID-01", "ID-02", *requested]
    report("qualifying USB target")
    try:
        identity, dt = session.open()
        cap.obj["profile_confidence"] = "observed-kernel-and-dt"
        cap.obj["conditions"]["usb"] = "connected"
        cap.obj["adb_client_version"] = session.version
        cap.add("ID-01", "success", identity)
        cap.add("ID-02", "success", dt)
        result_counts["complete"] += 2
        report(f"qualified {KORIKI}, ADB {session.version}, UID 0")
        for key in requested:
            active_item = key
            report(f"{PROBES[key].subsystem} / {key}")
            try:
                data = session.measure(key)
            except TransportError as exc:
                cap.add(key, exc.status, cause=exc.cause)
                result_counts["failed"] += 1
                report(f"{key}: {exc}")
                if not session.active:
                    break
            else:
                cap.add(key, "success", data)
                result_counts["complete"] += 1
    except (TransportError, Denied, KeyboardInterrupt) as exc:
        status = (exc.status if isinstance(exc, TransportError) else
                  "skipped" if isinstance(exc, KeyboardInterrupt) else "denied-by-policy")
        seen = {item["id"] for item in cap.obj["observations"]}
        key = next((event["measurement"] for event in reversed(session.audit)
                    if event["status"] != "success" and event["measurement"] not in seen), None)
        if key is None:
            key = next((item for item in expected if item not in seen), None)
        if key is not None:
            if status == "denied-by-policy" and session.audit and session.audit[-1]["measurement"] not in seen:
                key = session.audit[-1]["measurement"]
            cap.add(key, status, cause=getattr(exc, "cause", None))
            result_counts["failed"] += 1
        report(f"stopped: {status}")
    finally:
        session.close()
    seen = {item["id"] for item in cap.obj["observations"]}
    for key in expected:
        if key not in seen:
            cap.add(key, "skipped")
            result_counts["skipped"] += 1
    clean = all(item["status"] == "success" for item in cap.obj["observations"])
    report("complete" if clean else "partial capture; review the manifest before any new session")
    progress(f"Local results: {cap.path}")
    obj = cap.finish(clean)
    emit(obj, args.json)
    if args.command == "identify" and clean:
        progress("Admitted measurement IDs: " + ", ".join(PROBES))
        progress("All other firmware profiles are offline-only. Physical qualification is pending.")
    return 0 if clean else 2


def capabilities():
    return {"tool": "ATM7039S Research", "policy": POLICY_VERSION, "profiles": dict(PROFILES),
            "measurements": {key: {"subsystem": probe.subsystem, "classification": "S0",
                                   "access": "fixed-shell" if probe.command else "host-only",
                                   "source": probe.source, "host_timeout_s": probe.seconds,
                                   "max_output_bytes": probe.limit, "physically_qualified": False}
                             for key, probe in PROBES.items()},
            "excluded": ["S1", "S2", "S3", "unqualified"]}


def menu():
    print("ATM7039S Research — offline-verified; physical qualification pending.")
    print("Output defaults to ~/ATM7039S-Research/captures. Enter 0 to exit.")
    options = {"1": ["identify"], "2": ["capture", "quick"], "3": ["capture", "full"],
               "4": ["subsystem"], "5": ["measure"], "6": ["import-v3"],
               "7": ["compare"], "8": ["shutdown"], "9": ["export"], "10": ["capabilities"],
               "11": ["import-log"], "12": ["inspect"]}
    prompts = {"4": ("Subsystem",), "5": ("Measurement ID",),
               "6": ("V3 JSON path (blank for public OBS-001)",),
               "7": ("First capture directory or manifest", "Second capture directory or manifest"),
               "9": ("Capture directory or manifest", "Export destination"),
               "11": ("Saved kernel log path",), "12": ("Capture directory or manifest",)}
    while True:
        print("\n1 Identify  2 Quick  3 Full  4 Subsystem  5 Measurement  6 Import V3")
        print("7 Compare  8 Shutdown evidence  9 Export  10 Capabilities  11 Import log  12 Inspect  0 Exit")
        choice = input("> ").strip()
        if choice == "0":
            return 0
        if choice not in options:
            print("Choose a listed option.")
            continue
        params = options[choice][:]
        answers = [input(prompt + ": ").strip().strip('"') for prompt in prompts.get(choice, ())]
        if choice == "6" and answers == [""]:
            answers = []
        elif any(not value or value.startswith("-") for value in answers):
            print("Supply a valid value or use an absolute file path.")
            continue
        params.extend(answers)
        if choice in ("1", "2", "3", "4", "5"):
            print("Owner only. Use only the authorized original RG35XX running standard Koriki #75.")
            print("Review adb_research/README.md and the physical validation plan before continuing.")
            if input(f"Type {APPROVAL} to proceed: ") != APPROVAL:
                continue
            adb = input("ADB executable path (blank for discovery): ").strip().strip('"')
            params.extend(["--owner-confirm", APPROVAL])
            if adb:
                params.extend(["--adb", adb])
        main(params)


def arguments(argv):
    cli = argparse.ArgumentParser(description="ATM7039S offline evidence and owner-operated USB toolkit")
    cli.add_argument("--json", action="store_true", help="emit machine-readable results")
    cli.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="host capture directory")
    sub = cli.add_subparsers(dest="command", required=True)
    for name in ("identify", "capture", "measure", "subsystem"):
        p = sub.add_parser(name)
        p.add_argument("--profile", default=KORIKI, choices=tuple(PROFILES))
        p.add_argument("--adb", type=Path)
        p.add_argument("--owner-confirm")
        if name == "capture":
            p.add_argument("mode", choices=("quick", "full"))
        elif name in ("measure", "subsystem"):
            p.add_argument("selection")
    for name in ("inspect", "validate", "import-log", "import-v3"):
        p = sub.add_parser(name)
        if name == "import-v3":
            p.add_argument("path", type=Path, nargs="?", default=V3_REFERENCE)
        else:
            p.add_argument("path", type=Path)
    p = sub.add_parser("compare")
    p.add_argument("left", type=Path)
    p.add_argument("right", type=Path)
    p = sub.add_parser("export")
    p.add_argument("path", type=Path)
    p.add_argument("destination", type=Path)
    p = sub.add_parser("shutdown")
    p.add_argument("--decoded-part6", type=Path)
    for name in ("capabilities", "menu"):
        sub.add_parser(name)
    return cli.parse_args(argv)


def main(argv=None):
    args = arguments(argv)
    try:
        if args.command in ("identify", "capture", "measure", "subsystem"):
            return run_live(args)
        if args.command == "menu":
            return menu()
        if args.command in ("inspect", "validate"):
            emit(open_capture(args.path), args.json)
        elif args.command in ("import-v3", "import-log"):
            importer = import_v3 if args.command == "import-v3" else import_log
            saved, result = importer(args.path, args.output)
            progress(f"Local results: {saved}")
            emit(result, args.json)
        elif args.command == "compare":
            emit(compare(open_capture(args.left), open_capture(args.right)), args.json)
        elif args.command == "export":
            progress(f"Public export: {export(open_capture(args.path), args.destination)}")
        elif args.command == "shutdown":
            emit(investigate(args.decoded_part6), args.json)
        elif args.command == "capabilities":
            emit(capabilities(), True)
        return 0
    except (Denied, TransportError) as exc:
        progress(str(exc))
        return 2
    except (ValueError, OSError):
        progress("Local input, format, integrity or storage check failed. No raw input was printed.")
        return 2
    except (KeyboardInterrupt, EOFError):
        progress("Cancelled. Any unfinished host manifest remains partial.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
