"""Strict public field projection. No arbitrary source strings are retained."""
import re
from uuid import UUID

from tools import runtime_capture as v3

from .policy import BUILD, COMPATIBLE, MODEL, SEP


def text(data):
    return data.decode("utf-8", errors="strict").replace("\r\n", "\n")


def sections(data, count):
    parts = re.split(rf"(?m)^{SEP}\n", text(data))
    if len(parts) != count:
        raise ValueError("invalid measurement framing")
    return [part.strip() for part in parts]


def hex_bytes(value):
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2}\s*)+", value):
        raise ValueError("invalid device-tree bytes")
    return bytes.fromhex(value)


def of_strings(value):
    raw = hex_bytes(value)
    if not raw.endswith(b"\0"):
        raise ValueError("unterminated OF string")
    return tuple(raw[:-1].decode("ascii").split("\0"))


def identity(data):
    lines = text(data).splitlines()
    if len(lines) != 5 or tuple(lines[:3]) != ("3.10.37", BUILD, "armv7l"):
        raise ValueError("unexpected kernel identity")
    if lines[3] != "0":
        raise ValueError("expected existing UID 0")
    boot = UUID(lines[4])
    if str(boot) != lines[4] or boot.int == 0:
        raise ValueError("invalid boot identity")
    return {"kernel": lines[0], "build": BUILD, "arch": "armv7l", "uid": 0}, boot


def device_tree(data):
    model, compatibles = map(of_strings, sections(data, 2))
    if model != (MODEL,) or compatibles != COMPATIBLE:
        raise ValueError("unexpected device tree")
    return {"model": MODEL, "compatible": list(COMPATIBLE)}


def boot_args(value):
    accepted = {
        "boot_dev": r"sd[012]", "androidboot.bootdev": r"sd", "allenS500": r"[01]",
        "console": r"ttyS[0-9](?:,[0-9]{1,7}[neo]?[5-8]?)?",
    }
    result = {}
    for token in value.split():
        key, _, val = token.partition("=")
        if key in accepted:
            if key in result or not re.fullmatch(accepted[key], val):
                raise ValueError("invalid or duplicate boot field")
            result[key] = val
    if not result:
        raise ValueError("missing recognized boot fields")
    return result


def cpu_mask(value):
    if not re.fullmatch(r"[0-3](?:-[0-3])?(?:,[0-3](?:-[0-3])?)*", value) or len(value) > 15:
        raise ValueError("invalid CPU mask")
    cpus = v3.cpulist(value)
    if cpus != sorted(set(cpus)):
        raise ValueError("duplicate or unordered CPU mask")
    return cpus


def topology(data):
    info, possible, present, online, nodes = sections(data, 5)
    processors = re.findall(r"(?m)^processor\s*:\s*([0-3])\s*$", info)
    parts = re.findall(r"(?m)^CPU part\s*:\s*(0x[0-9a-f]{3})\s*$", info)
    if not processors or len(processors) != len(set(processors)) or len(processors) != len(parts):
        raise ValueError("invalid cpuinfo")
    masks = {name: cpu_mask(value) for name, value in
             zip(("possible", "present", "online"), (possible, present, online))}
    if not set(masks["online"]) <= set(masks["present"]) <= set(masks["possible"]):
        raise ValueError("inconsistent CPU masks")
    cpus = list(map(int, processors))
    dt_nodes = nodes.splitlines()
    if len(dt_nodes) != len(set(dt_nodes)) or set(dt_nodes) - {"cpu@0", "cpu@1"}:
        raise ValueError("invalid CPU node list")
    return {**masks, "cpuinfo_processors": cpus, "parts": sorted(set(parts)),
            "selected_dt_nodes": dt_nodes, "cpuinfo_matches_online": sorted(cpus) == masks["online"]}


def frequency(data):
    match = re.fullmatch(r"([0-9]{1,7})\n([0-9]{1,7})\n"
                         r"(performance|powersave|userspace|ondemand|conservative|interactive)",
                         text(data).strip())
    if not match or not 0 < int(match[1]) <= int(match[2]):
        raise ValueError("invalid CPU policy")
    return {"min_kHz": int(match[1]), "max_kHz": int(match[2]), "governor": match[3]}


MEM_KEYS = ("MemTotal", "MemFree", "MemAvailable", "SwapTotal", "CmaTotal", "CmaFree")


def memory_accounting(value):
    output = {}
    for line in value.splitlines():
        key, _, field = line.partition(":")
        if key in MEM_KEYS:
            match = re.fullmatch(r"\s*([0-9]{1,12})\s+kB\s*", field)
            if not match or key in output:
                raise ValueError("invalid or duplicate memory field")
            output[key] = int(match[1])
    if not output.get("MemTotal"):
        raise ValueError("missing runtime memory total")
    return {"unit": "KiB", "fields": output}


def memory_extent(data):
    addresses, sizes, node, resources = sections(data, 4)
    if [hex_bytes(value) for value in (addresses, sizes)] != [b"\0\0\0\1"] * 2:
        raise ValueError("unsupported address-cell layout")
    reg = hex_bytes(node)
    if len(reg) != 8:
        raise ValueError("invalid memory tuple")
    start, size = v3.be_cells(reg, 1), v3.be_cells(reg[4:], 1)
    if not size or start + size > 2**32:
        raise ValueError("invalid RAM extent")
    candidates = [line for line in resources.splitlines()
                  if re.fullmatch(r"[0-9a-fA-F]{1,8}-[0-9a-fA-F]{1,8} : System RAM", line)]
    ranges = v3.iomem("\n".join(candidates))["system_ram"]
    return {"dt_start_bytes": start, "dt_size_bytes": size, "system_ram": ranges,
            "sources_agree": len(ranges) == 1 and ranges[0]["start"] == start and ranges[0]["size"] == size}


def log_summary(value):
    out = {}
    patterns = {
        "smp_activated": r"SMP: Total of ([1-9][0-9]?) processors activated"
                         r"(?: \([0-9.]+ BogoMIPS\))?\.?",
        "cma_reserved_mib": r"cma: CMA: reserved ([0-9]{1,4}) MiB at [0-9a-fA-F]{8}",
        "boot_available_kib": r"Memory: ([0-9]{1,9})k/[0-9]{1,9}k available,"
                              r" [0-9]{1,9}k reserved, [0-9]{1,9}K highmem",
        "boot_code": r"## boot_dev: 0x([0-9a-f]{2})",
        "usb_state": r"android_work: sent uevent USB_STATE=(CONNECTED|DISCONNECTED|CONFIGURED)",
    }
    for line in value.splitlines():
        line = re.sub(r"^(?:<\d+>)?\[\s*\d+\.\d+\]\s*", "", line)
        for key, pattern in patterns.items():
            match = re.fullmatch(pattern, line)
            if match:
                val = match[1]
                out[key] = int(val) if key not in ("boot_code", "usb_state") else val
        if line == "adb_bind_config":
            out["adb_bind_logged"] = True
        if line == "android_usb gadget: high-speed config #1: android":
            out["high_speed_config_logged"] = True
        if re.fullmatch(r"input: atc260x_onoff as /devices/b0174000\.i2c/i2c-1/1-0065/"
                        r"atc2603c-onoff\.0/input/input[0-9]{1,2}", line):
            out["pmic_registration_logged"] = True
    if not out:
        raise ValueError("no recognized boot records")
    return out


BLOCK_NAME = r"(?:mmcblk[0-9](?:p[1-9][0-9]?)?|loop[0-9]{1,2})"


def storage(data):
    partitions, mounts, link, card_type = sections(data, 4)
    if card_type not in ("SD", "MMC"):
        raise ValueError("unsupported card type")
    ancestor = re.fullmatch(r"\.\./devices/(b023[08]000)\.mmc/mmc_host/(mmc[0-9])/"
                            r"(?:emmc_boot_card|sd_card)/block/mmcblk0", link)
    if not ancestor:
        raise ValueError("unknown MMC ancestry")
    blocks = [p for p in v3.partitions(partitions)
              if re.fullmatch(BLOCK_NAME, p["name"]) and 0 <= p["blocks"] < 2**48
              and p["major"] < 4096 and p["minor"] < 2**20]
    if not any(p["name"] == "mmcblk0" for p in blocks) or len({p["name"] for p in blocks}) != len(blocks):
        raise ValueError("invalid storage inventory")
    roles = []
    for mount in v3.mounts(mounts):
        if (mount["mountpoint"] in ("/", "/boot", "/userdata") and
                mount["fstype"] in ("ext4", "vfat", "rootfs") and
                re.fullmatch(rf"/dev/{BLOCK_NAME}", mount["device"])):
            roles.append({"role": mount["mountpoint"], "source": mount["device"][5:],
                          "type": mount["fstype"], "mode":
                          next((x for x in mount["options"].split(",") if x in ("ro", "rw")), None)})
    return {"card_type": card_type, "controller": ancestor[1], "host": ancestor[2],
            "partitions_subset": blocks, "mount_roles": roles}


def display(data):
    registry, *modes = sections(data, 3)
    if registry.splitlines() != ["0 owlfb", "1 owlfb"]:
        raise ValueError("unexpected framebuffer registration")
    return {"registered_indices": [0, 1],
            "framebuffers": [framebuffer_mode(idx, mode) for idx, mode in enumerate(modes)]}


def framebuffer_mode(idx, mode):
    match = re.fullmatch(r"([1-9][0-9]{0,4}),([1-9][0-9]{0,4})\n(8|16|24|32)", mode)
    if not match:
        raise ValueError("invalid framebuffer format")
    return {"index": idx, "driver": "owlfb", "virtual_width_px": int(match[1]),
            "virtual_height_px": int(match[2]), "bits_per_pixel": int(match[3])}


DEVICE = re.compile(r"/sys/(?:class/(?:input/event\d{1,2}|thermal/(?:thermal_zone|cooling_device)\d{1,2}|"
                    r"hwmon/hwmon\d{1,2}|power_supply/(?:battery|atc260x-usb|atc260x-wall)|"
                    r"mmc_host/mmc\d|sound/card\d)|bus/i2c/devices/i2c-\d{1,2})")


def registration(data):
    paths = text(data).splitlines()
    if not paths or len(paths) != len(set(paths)) or not all(DEVICE.fullmatch(path) for path in paths):
        raise ValueError("unknown registration metadata")
    return {"registered_paths": sorted(paths)}


PARSERS = {
    "ID-03": lambda data: boot_args(text(data)),
    "CPU-01": topology,
    "CPU-02": frequency,
    "MEM-01": lambda data: memory_accounting(text(data)),
    "MEM-02": memory_extent,
    "LOG-01": lambda data: log_summary(text(data)),
    "STO-01": storage,
    "FB-01": display,
    "DEV-01": registration,
}
