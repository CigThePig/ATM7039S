"""Import selected V3 and saved-log observations and compare typed captures."""
from pathlib import Path

from . import parsers
from .evidence import MAX_IMPORT, PAYLOADS, ROOT, Capture, read_json, validate
from .policy import BUILD, MODEL, SEP

V3_REFERENCE = ROOT / "evidence" / "observations" / "OBS-001.json"


def import_log(path, base):
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_IMPORT + 1)
    if len(data) > MAX_IMPORT:
        raise ValueError("saved kernel log exceeds import bound")
    # PowerShell 5 redirection may produce a UTF-16LE BOM.
    value = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    projected = parsers.log_summary(value)
    cap = Capture(base, origin="prior-log", source="provided-koriki-log")
    cap.add("LOG-01", "success", projected)
    return cap.path, cap.finish(True)


def import_v3(path, base):
    obj = read_json(path)
    if not isinstance(obj, dict) or obj.get("format_version") != 2 or not isinstance(obj.get("summary"), dict):
        raise ValueError("expected V3 format 2 summary")
    summary = obj["summary"]
    tree = summary.get("device_tree", {})
    valid_identity = (isinstance(tree, dict) and tree.get("model") in (MODEL, [MODEL]) and
                      tree.get("compatible") == ["actions,gs705a", "actions,atm7059a"] and
                      isinstance(summary.get("kernel_version"), str) and
                      summary["kernel_version"].startswith("Linux version 3.10.37 ") and
                      summary["kernel_version"].endswith(BUILD))
    if not valid_identity:
        raise ValueError("V3 summary is outside the supported legacy profile")
    projectors = {
        "ID-02": lambda: {"model": MODEL, "compatible": tree["compatible"]},
        "ID-03": lambda: parsers.boot_args(summary["cmdline"]["raw"]),
        "CPU-01": lambda: _v3_cpu(summary, tree),
        "CPU-02": lambda: _v3_frequency(summary["cpu"]["cpufreq"]),
        "MEM-01": lambda: parsers.memory_accounting("\n".join(
            f"{key}: {val} kB" for key, val in summary["memory"]["meminfo_kB"].items())),
        "MEM-02": lambda: _v3_extent(summary, tree),
        "LOG-01": lambda: _v3_log(summary["dmesg"]),
        "STO-01": lambda: _v3_storage(summary),
        "FB-01": lambda: _v3_display(summary["display"]),
    }
    cap = Capture(base, origin="v3-summary",
                  source="repository-v3-summary" if Path(path).resolve() == V3_REFERENCE else "provided-v3-summary")
    clean = True
    for key, collect in projectors.items():
        try:
            value = collect()
            if not PAYLOADS[key](value):
                raise ValueError("unsafe legacy field")
        except KeyError:
            cap.add(key, "absent")
            clean = False
        except (ValueError, TypeError, IndexError, AttributeError, OverflowError):
            cap.add(key, "parser-failure")
            clean = False
        else:
            cap.add(key, "success", value)
    return cap.path, cap.finish(clean)


def _v3_cpu(summary, tree):
    cpu = summary["cpu"]
    info = cpu["cpuinfo"]
    cpus = [row["processor"] for row in info["per_cpu"]]
    return {"possible": cpu["possible"], "present": cpu["present"], "online": cpu["online"],
            "cpuinfo_processors": cpus, "parts": info["cpu_parts"],
            "selected_dt_nodes": [node for node in tree["cpus"] if node in ("cpu@0", "cpu@1")],
            "cpuinfo_matches_online": sorted(cpus) == cpu["online"]}


def _v3_frequency(freq):
    return parsers.frequency("\n".join(freq[name][0] for name in
                                      ("scaling_min", "scaling_max", "governor")).encode())


def _v3_extent(summary, tree):
    banks = tree["memory_banks"]
    if len(banks) != 1:
        raise ValueError("unsupported memory bank topology")
    attrs = banks[0]
    start, size = attrs["base"], attrs["size"]
    observed = summary["memory"]["iomem"]["system_ram"]
    ranges = [{key: row[key] for key in ("start", "end", "size")} for row in observed]
    return {"dt_start_bytes": start, "dt_size_bytes": size, "system_ram": ranges,
            "sources_agree": len(ranges) == 1 and ranges[0]["start"] == start and ranges[0]["size"] == size}


def _v3_log(log):
    result = {}
    if type(log.get("smp_activated")) is int:
        result["smp_activated"] = log["smp_activated"]
    if isinstance(log.get("memory_line"), dict) and "available_kB" in log["memory_line"]:
        result["boot_available_kib"] = log["memory_line"]["available_kB"]
    if not result:
        raise ValueError("no supported V3 log facts")
    return result


def _v3_storage(summary):
    storage = summary["storage"]
    model = summary["storage_model"]
    boot = model["boot_disk"]
    ctrl = model["boot_controller"]
    card = model["mmc_cards"]["emmc_boot_card"]
    link = storage["block_sysfs"]["entries"][boot]["link"]
    partitions = ["major minor blocks name"] + [
        "{major} {minor} {blocks} {name}".format(**row) for row in storage["partitions_parsed"]
    ]
    mounts = ["{device} {mountpoint} {fstype} {options}".format(**row) for row in storage["mounts"]]
    result = parsers.storage(f"\n{SEP}\n".join(
        ("\n".join(partitions), "\n".join(mounts), link, card["type"])).encode())
    if result["controller"] != ctrl:
        raise ValueError("storage source inconsistency")
    return result


def _v3_display(display):
    registered = display["fb"].splitlines()
    if registered != ["0 owlfb", "1 owlfb"]:
        raise ValueError("unexpected V3 framebuffer registration")
    recorded = [parsers.framebuffer_mode(idx, display[f"fb{idx}-virtual_size"] + "\n" +
                                         display[f"fb{idx}-bits_per_pixel"])
                for idx in (0, 1) if f"fb{idx}-virtual_size" in display]
    if not recorded:
        raise ValueError("no V3 framebuffer geometry")
    return {"registered_indices": [0, 1], "framebuffers": recorded}


DYNAMIC = frozenset(("CPU-01", "CPU-02", "MEM-01", "LOG-01", "STO-01", "FB-01", "DEV-01", "USB-01"))


def compare(left, right):
    a, b = validate(left), validate(right)
    rows = []
    ai, bi = ({row["id"]: row for row in obj["observations"]} for obj in (a, b))
    for key in sorted(ai.keys() | bi.keys()):
        x, y = ai.get(key), bi.get(key)
        x_status, y_status = (item["status"] if item else "absent" for item in (x, y))
        status, delta = "missing", []
        if x_status == y_status == "success":
            if a["profile"] != b["profile"] or ((a["origin"] == "simulated") != (b["origin"] == "simulated")):
                status = "incompatible"
            else:
                lx, ry = x["data"], y["data"]
                # Match fields that the two captures actually reported.
                if key == "MEM-01":
                    lx, ry = lx["fields"], ry["fields"]
                if key == "FB-01":
                    lx, ry = ({"registered_indices": val["registered_indices"], **{
                        f"fb{mode['index']}_virtual_mode": mode for mode in val["framebuffers"]
                    }} for val in (lx, ry))
                delta = [{"field": field, "left": lx.get(field), "right": ry.get(field),
                          "status": ("missing" if field not in lx or field not in ry else
                                     "equal" if lx[field] == ry[field] else "different")}
                         for field in sorted(lx.keys() | ry.keys())]
                labels = {entry["status"] for entry in delta}
                status = "different" if "different" in labels else "partial-overlap" if "missing" in labels else "equal"
        rows.append({"id": key, "status": status, "left_status": x_status, "right_status": y_status,
                     "left_sample_utc": x["sample_utc"] if x else None,
                     "right_sample_utc": y["sample_utc"] if y else None,
                     "window": "independent capture windows" if key in DYNAMIC else "separate observations",
                     "fields": delta})
    context = [{key: obj[key] for key in ("profile", "profile_confidence", "origin", "source",
                                         "conditions", "started_utc", "finished_utc")} for obj in (a, b)]
    return {"schema": 1, "kind": "atm7039s.adb-research.comparison", "context": context, "measurements": rows,
            "interpretation": "Differences are descriptive. Capture windows and conditions may differ."}
