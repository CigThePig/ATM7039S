"""Offline analysis of existing shutdown observations. No transport dependency."""
from .evidence import read_json

MAIN = "https://github.com/CigThePig/ATM7039S/blob/a902794654f769286959946e51f8a3188e64910b/"
PR12 = "https://github.com/CigThePig/ATM7039S/blob/5501593fc5f3cd8e7e2793e2ccf7fe4d7ee7c417/"
CLASSES = (
    "unattempted", "initial-read-failed", "write-failed", "readback-failed", "unchanged",
    "unexpected-modified", "preserved-bits-changed", "verified",
    "final-request-reported-complete", "final-already-clear",
)
ANOMALIES = (
    "completion-with-exec-or-busy", "read-completion-without-two-reported-rx-bytes",
    "cecb-already-set-before-first-poll", "no-measured-time-advance",
)
PHASES = ("identity", "power-release", "en-s1-prerequisite", "wake-prerequisite",
          "sys-ctl0", "sys-ctl3", "sys-ctl1")


def word(val):
    if val is not None and (type(val) is not int or not 0 <= val <= 0xffff):
        raise ValueError("invalid shutdown word")
    return val


def controller_word(val):
    if val is not None and (type(val) is not int or not 0 <= val <= 0xffffffff):
        raise ValueError("invalid controller status word")
    return val


def operation(reg, state, before=None, requested=None, observed=None, completion=None):
    values = [word(val) for val in (before, requested, observed)]
    if state not in CLASSES + ("unavailable",) or (state == "unattempted" and any(
            val is not None for val in values)):
        raise ValueError("invalid shutdown observation")
    return {"register": reg, "state": state, "before": before, "requested": requested,
            "observed": observed, "software_reported_completion": completion}


def historical():
    """Curated transcriptions, with no control path and no claim of new observations."""
    return [
        {"id": "OBS-003", "environment": "baremetal-diag2", "power": "unspecified",
         "usb": "unavailable", "physical": "owner-reported off", "recovery": "Koriki restoration confirmed",
         "terminal": "unavailable", "operations": [],
         "separate_pre_shutdown_values": {"SYS_CTL3": 0x4080, "SYS_CTL1": 0x004f},
         "source": MAIN + "baremetal/physical/2026-12-01/diag2-results.md"},
        {"id": "OBS-005", "environment": "baremetal-RQ", "power": "unspecified", "usb": "unavailable",
         "physical": "automatic shutdown failed", "recovery": "separate later recovery trials",
         "terminal": "SYS_CTL3 write/verify mismatch", "operations": [
             operation("SYS_CTL3", "unchanged", 0x42a0, 0x02a0, 0x42a0, True),
             operation("SYS_CTL1", "unattempted")],
         "source": PR12 + "baremetal/physical/2026-12-02-recovery-RQ/README.md"},
        {"id": "OBS-006", "environment": "baremetal-RQ2", "power": "unspecified", "usb": "unavailable",
         "physical": "owner-reported off", "recovery": "documented INERT HALT route",
         "terminal": "unavailable", "operations": [],
         "separate_pre_shutdown_values": {"SYS_CTL3": 0x4080},
         "source": PR12 + "baremetal/physical/2026-12-02-recovery-RQ2/README.md"},
        {"id": "OBS-007", "environment": "linux-6.12-L0", "power": "battery-only procedure",
         "usb": "disconnected by procedure", "physical": "automatic shutdown failed",
         "recovery": "owner-reported recovery followed by Koriki restoration",
         "terminal": "SYS_CTL3 write/verify mismatch", "operations": [
             operation("SYS_CTL0", "verified", 0xe0cb, 0xe04b, 0xe04b, True),
             operation("SYS_CTL3", "unchanged", 0x4080, 0x0080, 0x4080, True),
             operation("SYS_CTL1", "unattempted")],
         "separate_pre_shutdown_values": {"SYS_CTL1_prerequisite": 0x200f},
         "source": PR12 + "baremetal/physical/2026-12-03-linux-L0/README.md"},
        {"id": "Koriki-reference", "environment": "koriki-restored", "power": "unspecified",
         "usb": "unavailable", "physical": "owner-reported normal shutdown after restoration",
         "recovery": "not applicable", "terminal": "unavailable", "operations": [],
         "source": PR12 + "baremetal/physical/2026-12-03-linux-L0/README.md"},
    ]


def import_part6(path):
    """Project a decoded PR #12 export.json. Leave original wire validation to its decoder."""
    obj = read_json(path)
    if not isinstance(obj, dict) or obj.get("format") != "A7DX" or obj.get("schema") != 1:
        raise ValueError("expected a decoded A7DX v1 export")
    header, trace, sections = (obj.get(key) for key in ("observations", "l0_termination", "sections"))
    if not all(isinstance(part, dict) for part in (header, trace, sections)):
        raise ValueError("missing decoded shutdown fields")
    if (header.get("experiment"), header.get("format"), header.get("profile")) != (
            "PR12-P7-L0-shutdown-diagnostics", "l0-cp11-1", "L0"):
        raise ValueError("unexpected shutdown experiment")
    sim = trace.get("simulated")
    issued = trace.get("en_s1_command_issued")
    if (trace.get("schema") != "l0-cp11-1" or type(sim) is not bool or type(issued) is not bool or
            header.get("backend") != ("SIMULATED" if sim else "atm7039s") or
            not all(isinstance(sections.get(name), dict) and sections[name].get("crc_ok") is True
                    for name in ("OBSV", "CTHD", "CTOP", "CTXF", "CTGT"))):
        raise ValueError("unexpected shutdown format or failed decoded integrity flag")
    transfers = trace.get("transfers")
    rows = trace.get("operations")
    dropped = trace.get("dropped")
    if (not isinstance(transfers, list) or len(transfers) > 112 or
            not isinstance(rows, list) or len(rows) != 3 or type(dropped) is not int or not 0 <= dropped <= 2**32-1):
        raise ValueError("invalid shutdown row count")
    operations, hardware_status = [], []
    for row, reg in zip(rows, (0, 3, 1)):
        if not isinstance(row, dict) or type(row.get("register")) is not int or row["register"] != reg:
            raise ValueError("unexpected shutdown register")
        classification = row.get("classification")
        report = True if classification in ("verified", "unchanged", "unexpected-modified",
                                             "preserved-bits-changed", "final-request-reported-complete") else None
        observed = word(row.get("observed"))
        if classification == "final-request-reported-complete":
            # The source may copy the intended word into the observed slot without read-back.
            observed = None
        operations.append(operation(f"SYS_CTL{reg}", classification, row.get("before"),
                                    row.get("expected"), observed, report))
    for seq, row in enumerate(transfers, 1):
        if not isinstance(row, dict) or row.get("sequence") != seq or row.get("phase") not in PHASES:
            raise ValueError("unexpected shutdown transfer")
        state, anomalies = row.get("result"), row.get("anomalies")
        if (state not in ("access-failed", "nack", "completed", "poll-cap", "timeout") or
                not isinstance(anomalies, list) or len(anomalies) > len(ANOMALIES) or
                any(item not in ANOMALIES for item in anomalies)):
            raise ValueError("unexpected transport classification")
        hardware_status.append({"sequence": seq, "phase": row["phase"], "software_result": state,
                                "anomalies": anomalies,
                                "fifo_before": controller_word(row.get("fifo_before")),
                                "fifo_last": controller_word(row.get("fifo_last")),
                                "command_after": controller_word(row.get("command_after")),
                                "stat_after": controller_word(row.get("stat_after"))})
    return {"id": "Part6-provided-export", "environment": "linux-6.12-L0", "simulated": sim,
            "state": "provided decoder projection; original wire and physical provenance not verified",
            "usb": "unavailable", "power": "unavailable",
            "physical": "unavailable", "recovery": "unavailable",
            "terminal": operations[1]["state"], "operations": operations, "controller_status": hardware_status,
            "en_s1_command_issued": issued, "dropped": dropped}


def investigate(decoded_path=None):
    out = historical()
    if decoded_path:
        out.append(import_part6(decoded_path))
    mismatch = lambda case: any(op["register"] == "SYS_CTL3" and op["state"] == "unchanged"
                                and op["before"] == op["observed"] for op in case["operations"])
    return {"kind": "atm7039s.adb-research.shutdown", "schema": 1, "cases": out,
            "historical_shared_class": [case["id"] for case in out[:5] if mismatch(case)],
            "open_hypotheses": ["premature or stale completion", "stale RX", "incomplete write",
                                "delayed register visibility", "different transport sequencing"],
            "conclusion": "Software completion and unchanged read-back leave the electrical cause unresolved.",
            "next_discriminator": "Use the existing Part 6 diagnostic trace and fault injections under PR #12 review.",
            "limits": "USB connection state is not a physical shutdown observation."}
