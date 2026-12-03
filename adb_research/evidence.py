"""Versioned typed manifest, atomic host storage and privacy-safe export."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
from uuid import uuid4

from . import VERSION
from .parsers import BLOCK_NAME, DEVICE, MEM_KEYS
from .policy import BUILD, COMPATIBLE, KORIKI, MODEL, POLICY_VERSION, PROBES, PROFILES, REGISTRY_VERSION

KIND = "atm7039s.adb-research.capture"
SCHEMA = 1
MAX_IMPORT = 1024 * 1024
STATUSES = frozenset({
    "success", "present-unprobed", "absent", "unsupported", "denied-by-policy",
    "permission-denied", "unqualified", "skipped", "timed-out", "truncated", "invalid",
    "disconnected", "remote-state-uncertain", "partial-capture", "transport-failure",
    "parser-failure",
})
CAUSES = STATUSES | {"remote-exit-unavailable", "exit-status-mismatch", "cancelled"}
ORIGINS = ("operator-usb", "v3-summary", "prior-log", "simulated")
SOURCES = ("repository-v3-summary", "provided-v3-summary", "provided-koriki-log", "test-fixture",
           "owner-authorized-session")
ROOT = Path(__file__).resolve().parents[1]


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def revision():
    try:
        output = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT,
                                capture_output=True, timeout=2, check=True).stdout.strip()
        return output.decode("ascii") if re.fullmatch(rb"[0-9a-f]{40}", output) else None
    except (OSError, subprocess.SubprocessError):
        return None


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def object_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def invalid_constant(_):
    raise ValueError("non-finite JSON value")


def read_json(path):
    with Path(path).open("rb") as handle:
        data = handle.read(MAX_IMPORT + 1)
    if len(data) > MAX_IMPORT:
        raise ValueError("input exceeds file limit")
    try:
        return json.loads(data, object_pairs_hook=object_keys, parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        raise ValueError("invalid JSON input") from None


def atomic_json(path, obj):
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                     dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(obj, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.close()
            temp.replace(path)
        finally:
            if temp.exists():
                temp.unlink()


def literal(*allowed):
    return lambda value: any(type(value) is type(x) and value == x for x in allowed)


def pattern(expr):
    spec = re.compile(expr)
    return lambda value: isinstance(value, str) and len(value) <= 256 and spec.fullmatch(value) is not None


def integer(value):
    return type(value) is int and 0 <= value <= 2**63 - 1


def sequence(rule, limit):
    return lambda value: isinstance(value, list) and len(value) <= limit and all(rule(x) for x in value)


def fields(required, optional=None):
    optional = optional or {}
    rules = required | optional

    def check(value):
        return (isinstance(value, dict) and required.keys() <= value.keys() <= rules.keys()
                and all(rules[key](val) for key, val in value.items()))
    return check


BOOL = literal(True, False)
UTC = pattern(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+00:00")
SHA = pattern(r"[0-9a-f]{64}")
GOVERNOR = literal("performance", "powersave", "userspace", "ondemand", "conservative", "interactive")
CPU_LIST = sequence(literal(0, 1, 2, 3), 4)
USB_STATE = literal("CONNECTED", "DISCONNECTED", "CONFIGURED")
LOG_RULE = fields({}, {
    "smp_activated": integer, "boot_available_kib": integer, "cma_reserved_mib": integer,
    "boot_code": pattern(r"[0-9a-f]{2}"), "usb_state": USB_STATE, "adb_bind_logged": BOOL,
    "high_speed_config_logged": BOOL, "pmic_registration_logged": BOOL,
})
PAYLOADS = {
    "ID-01": fields({"kernel": literal("3.10.37"), "build": literal(BUILD),
                     "arch": literal("armv7l"), "uid": literal(0)}),
    "ID-02": fields({"model": literal(MODEL),
                     "compatible": lambda val: val == list(COMPATIBLE)}),
    "ID-03": fields({}, {"boot_dev": pattern(r"sd[012]"), "androidboot.bootdev": literal("sd"),
                        "allenS500": literal("0", "1"),
                        "console": pattern(r"ttyS[0-9](?:,[0-9]{1,7}[neo]?[5-8]?)?")}),
    "CPU-01": fields({"possible": CPU_LIST, "present": CPU_LIST, "online": CPU_LIST,
                      "cpuinfo_processors": CPU_LIST, "parts": sequence(pattern(r"0x[0-9a-f]{3}"), 4),
                      "selected_dt_nodes": sequence(literal("cpu@0", "cpu@1"), 2),
                      "cpuinfo_matches_online": BOOL}),
    "CPU-02": fields({"min_kHz": integer, "max_kHz": integer, "governor": GOVERNOR}),
    "MEM-01": fields({"unit": literal("KiB"),
                      "fields": fields({"MemTotal": integer}, {key: integer for key in MEM_KEYS[1:]})}),
    "MEM-02": fields({"dt_start_bytes": integer, "dt_size_bytes": integer, "sources_agree": BOOL,
                      "system_ram": sequence(fields({"start": integer, "end": integer, "size": integer}), 16)}),
    "LOG-01": LOG_RULE,
    "STO-01": fields({"card_type": literal("SD", "MMC"),
                      "controller": literal("b0230000", "b0238000"), "host": pattern(r"mmc[0-9]"),
                      "partitions_subset": sequence(fields({"name": pattern(BLOCK_NAME), "major": integer,
                                                             "minor": integer, "blocks": integer}), 32),
                      "mount_roles": sequence(fields({"role": literal("/", "/boot", "/userdata"),
                                                       "source": pattern(BLOCK_NAME), "type": literal("ext4", "vfat", "rootfs"),
                                                       "mode": literal("ro", "rw", None)}), 16)}),
    "FB-01": fields({"registered_indices": sequence(literal(0, 1), 2),
                     "framebuffers": sequence(fields({"index": literal(0, 1), "driver": literal("owlfb"),
                                                       "virtual_width_px": integer, "virtual_height_px": integer,
                                                       "bits_per_pixel": literal(8, 16, 24, 32)}), 2)}),
    "DEV-01": fields({"registered_paths": sequence(pattern(DEVICE.pattern), 64)}),
    "USB-01": fields({"transport": literal("usb"), "host_state": literal("device")}),
}
MANIFEST = fields({
    "kind": literal(KIND), "schema": literal(SCHEMA), "tool_version": pattern(r"\d{1,3}\.\d{1,3}\.\d{1,3}"),
    "registry_version": literal(REGISTRY_VERSION), "policy_version": literal(POLICY_VERSION),
    "session_id": pattern(r"[0-9a-f]{32}"), "repo_revision": lambda value: value is None or pattern(r"[0-9a-f]{40}")(value),
    "origin": literal(*ORIGINS), "source": literal(*SOURCES), "profile": literal(*PROFILES),
    "profile_confidence": literal("observed-kernel-and-dt", "declared", "synthetic"),
    "authorization": literal("owner-confirmed", "offline-only"),
    "conditions": fields({"usb": literal("connected", "unknown", "disconnected"),
                          "external_power_class": literal("unknown"), "power_outcome": literal("unobserved")}),
    "state": literal("open", "complete", "partial-capture"),
    "started_utc": UTC, "started_monotonic_ns": integer,
    "finished_utc": lambda val: val is None or UTC(val),
    "adb_client_version": lambda val: val is None or pattern(r"1\.0\.[0-9]{1,3}")(val),
    "observations": sequence(lambda val: isinstance(val, dict), len(PROBES)),
    "audit": sequence(fields({"measurement": literal(*PROBES), "operation": literal("fixed-registry-shell"),
                              "limit_bytes": integer, "deadline_seconds": integer, "monotonic_ns": integer,
                              "status": literal(*STATUSES)}, {"cause": literal(*CAUSES), "output_bytes": integer}),
                      len(PROBES)),
    "host_audit": sequence(fields({"operation": literal("version", "devices", "usb-selector", "transport-selector"),
                                    "monotonic_ns": integer, "status": literal(*STATUSES)}), 160),
})


def validate(obj):
    if not isinstance(obj, dict):
        raise ValueError("invalid capture envelope")
    record = dict(obj)
    checksum = record.pop("sha256", None)
    if not MANIFEST(record):
        raise ValueError("invalid or unsupported capture schema")
    if not SHA(checksum) or checksum != digest(record):
        raise ValueError("manifest integrity failure")
    if (record["state"] == "open") != (record["finished_utc"] is None):
        raise ValueError("inconsistent capture completion")
    expected_source = {
        "operator-usb": ("owner-authorized-session",), "v3-summary": SOURCES[:2],
        "prior-log": ("provided-koriki-log",), "simulated": ("test-fixture",),
    }
    if (record["source"] not in expected_source[record["origin"]] or
            (record["origin"] == "operator-usb") != (record["authorization"] == "owner-confirmed")):
        raise ValueError("inconsistent provenance")
    if record["origin"] == "operator-usb" and record["profile"] != KORIKI:
        raise ValueError("unsupported executable profile")
    seen = set()
    for entry in record["observations"]:
        item = dict(entry)
        check = item.pop("sha256", None)
        item_keys = fields({"id": literal(*PROBES), "status": literal(*STATUSES), "data": lambda _: True,
                            "sample_utc": UTC, "monotonic_ns": integer}, {"cause": literal(*CAUSES)})
        if not item_keys(item) or item["id"] in seen:
            raise ValueError("invalid or duplicate observation")
        if not SHA(check) or check != digest(item):
            raise ValueError("item integrity failure")
        if item["status"] == "success":
            if not PAYLOADS[item["id"]](item["data"]):
                raise ValueError("unrecognized public data")
        elif item["data"] is not None:
            raise ValueError("failed observations cannot carry public payloads")
        seen.add(item["id"])
    if record["state"] == "complete" and (not seen or any(
            item["status"] != "success" for item in record["observations"])):
        raise ValueError("inconsistent complete capture")
    return obj


class Capture:
    """Create a local session directory and checkpoint a bounded, public-safe manifest."""

    def __init__(self, base, *, origin, source, profile=KORIKI):
        stamp = uuid4().hex
        live = origin == "operator-usb"
        self.path = Path(base) / stamp
        self.obj = {
            "kind": KIND, "schema": SCHEMA, "tool_version": VERSION, "registry_version": REGISTRY_VERSION,
            "policy_version": POLICY_VERSION, "repo_revision": revision(), "session_id": stamp,
            "origin": origin, "source": source, "profile": profile,
            "profile_confidence": "synthetic" if origin == "simulated" else "declared",
            "authorization": "owner-confirmed" if live else "offline-only",
            "conditions": {"usb": "unknown", "external_power_class": "unknown", "power_outcome": "unobserved"},
            "state": "open", "started_utc": utc(), "started_monotonic_ns": time.monotonic_ns(),
            "finished_utc": None, "adb_client_version": None,
            "observations": [], "audit": [], "host_audit": [],
        }
        self.path.mkdir(parents=True, exist_ok=False)
        self.checkpoint()

    def checkpoint(self):
        envelope = {**self.obj, "sha256": digest(self.obj)}
        validate(envelope)
        atomic_json(self.path / "manifest.json", envelope)
        return envelope

    def add(self, key, status, data=None, cause=None):
        if self.obj["state"] != "open":
            raise ValueError("capture is closed")
        item = {"id": key, "status": status, "data": data, "sample_utc": utc(),
                "monotonic_ns": time.monotonic_ns()}
        if cause:
            item["cause"] = cause
        self.obj["observations"].append({**item, "sha256": digest(item)})
        try:
            self.checkpoint()
        except BaseException:
            self.obj["observations"].pop()
            raise

    def finish(self, clean):
        if self.obj["state"] != "open":
            raise ValueError("capture is closed")
        self.obj["state"] = "complete" if clean else "partial-capture"
        self.obj["finished_utc"] = utc()
        return self.checkpoint()


def open_capture(path):
    path = Path(path)
    return validate(read_json(path / "manifest.json" if path.is_dir() else path))


def public_summary(obj):
    validated = validate(obj)
    lines = ["# ATM7039S research capture", "", f"Profile: {validated['profile']}",
             f"Origin: {validated['origin']} ({validated['source']})",
             f"State: {validated['state']}", f"Session: {validated['session_id']}", "",
             "Items are sequential. The manifest contains individual typed observations and timestamps.", ""]
    for item in validated["observations"]:
        lines.append(f"- {item['id']} — {item['status']}")
        if item["status"] != "success":
            continue
        data = item["data"]
        if item["id"] == "ID-01":
            lines.append(f"  Linux {data['kernel']} {data['build']}, {data['arch']}, UID {data['uid']}")
        elif item["id"] == "ID-02":
            lines.append(f"  {data['model']}")
    return "\n".join(lines) + "\n"


def export(obj, destination):
    """Export only the validated, typed manifest and its generated summary."""
    slug = validate(obj)["session_id"]
    folder = Path(destination) / f"public-{slug}"
    folder.mkdir(parents=True, exist_ok=False)
    atomic_json(folder / "manifest.json", obj)
    (folder / "README.md").write_text(public_summary(obj), encoding="utf-8")
    return folder
