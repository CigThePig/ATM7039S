"""Reviewed executable policy. Reports and imported data never populate this module."""
from dataclasses import dataclass
from types import MappingProxyType

POLICY_VERSION = 1
REGISTRY_VERSION = 1
KORIKI = "koriki-v1.0-75"
MODEL = "RG35XX ATM7039 based handheld gaming console (V6C)"
COMPATIBLE = ("actions,gs705a", "actions,atm7059a")
BUILD = "#75 SMP PREEMPT Mon Jul 17 20:23:47 UTC 2023"
MAX_OPERATIONS = 12
SESSION_SECONDS = 180


class Denied(ValueError):
    """A request that the executable policy does not authorize."""


@dataclass(frozen=True)
class Probe:
    subsystem: str
    command: str | None
    source: str
    seconds: int = 5
    limit: int = 8192


# This token is also used by the parsers, which require the exact number of sections.
SEP = "__ATM_SECTION__"
BREAK = f" && printf '\\n{SEP}\\n' && "
IDENTITY = "uname -r && uname -v && uname -m && id -u && cat /proc/sys/kernel/random/boot_id"

_PROBES = {
    "ID-01": Probe("identity", IDENTITY, "Phase 0 survey; UTS, effective credentials, private boot UUID"),
    "ID-02": Probe("identity", BREAK.join((
        "od -An -v -tx1 /proc/device-tree/model",
        "od -An -v -tx1 /proc/device-tree/compatible",
    )), "OBS-001 live OF tree; selected strings only"),
    "ID-03": Probe("boot", "cat /proc/cmdline", "device/capture.sh:cmdline; selected boot fields"),
    "CPU-01": Probe("cpu", BREAK.join((
        "cat /proc/cpuinfo",
        "cat /sys/devices/system/cpu/possible",
        "cat /sys/devices/system/cpu/present",
        "cat /sys/devices/system/cpu/online",
        "for p in /proc/device-tree/cpus/cpu@0 /proc/device-tree/cpus/cpu@1; do "
        'if [ -d "$p" ]; then printf "%s\\n" "${p##*/}"; fi; done',
    )), "Phase 0 survey; reports/cpu-topology.md", limit=32768),
    "CPU-02": Probe("cpu", "cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_min_freq "
                    "/sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq "
                    "/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor",
                    "device/capture.sh:scaling policy; excludes driver-backed cpuinfo_cur_freq"),
    "MEM-01": Probe("memory", "cat /proc/meminfo", "device/capture.sh:meminfo"),
    "MEM-02": Probe("memory", BREAK.join((
        "od -An -v -tx1 /proc/device-tree/#address-cells",
        "od -An -v -tx1 /proc/device-tree/#size-cells",
        "od -An -v -tx1 /proc/device-tree/memory/reg",
        "cat /proc/iomem",
    )), "OBS-001:OF memory and software resource map", limit=32768),
    "LOG-01": Probe("logs", "dmesg", "device/capture.sh:plain dmesg; never clears or follows",
                    seconds=10, limit=262144),
    "STO-01": Probe("storage", BREAK.join((
        "cat /proc/partitions", "cat /proc/mounts", "readlink /sys/block/mmcblk0",
        "cat /sys/block/mmcblk0/device/type",
    )), "Phase 0 survey; reports/sd2-boot-path-reconciliation.md", limit=32768),
    "FB-01": Probe("display", BREAK.join((
        "cat /proc/fb",
        "cat /sys/class/graphics/fb0/virtual_size /sys/class/graphics/fb0/bits_per_pixel",
        "cat /sys/class/graphics/fb1/virtual_size /sys/class/graphics/fb1/bits_per_pixel",
    )), "Phase 0 survey; related fbsysfs.c:show_virtual/show_bpp"),
    "DEV-01": Probe("registration",
                    "for p in /sys/class/input/event[0-9]* /sys/class/thermal/thermal_zone[0-9]* "
                    "/sys/class/thermal/cooling_device[0-9]* /sys/class/hwmon/hwmon[0-9]* "
                    "/sys/class/power_supply/battery /sys/class/power_supply/atc260x-usb "
                    "/sys/class/power_supply/atc260x-wall /sys/bus/i2c/devices/i2c-[0-9]* "
                    "/sys/class/mmc_host/mmc[0-9]* /sys/class/sound/card[0-9]*; do "
                    'if [ -e "$p" ]; then printf "%s\\n" "$p"; fi; done',
                    "Phase 0 survey; sysfs existence checks only", limit=32768),
    "USB-01": Probe("usb", None, "Host USB qualification or projected existing boot messages"),
}
PROBES = MappingProxyType(_PROBES)
QUICK = ("CPU-01", "MEM-01", "ID-03")
PROFILES = MappingProxyType({
    KORIKI: "usb-adb",
    "garlicos": "offline-only",
    "anbernic-stock": "offline-only",
    "baremetal": "offline-only",
    "linux-6.12": "offline-only",
    "openoyster": "offline-only",
})


def plan(mode, selection=None, profile=KORIKI):
    if profile != KORIKI:
        raise Denied("Only the reviewed Koriki profile admits device operations.")
    if mode == "identify" and selection is None:
        return ()
    if mode == "quick" and selection is None:
        return QUICK
    if mode == "full" and selection is None:
        return tuple(key for key in PROBES if key not in ("ID-01", "ID-02"))
    if mode == "measure" and isinstance(selection, str) and selection in PROBES:
        return () if selection in ("ID-01", "ID-02") else (selection,)
    if mode == "subsystem" and selection is not None:
        matches = tuple(key for key, probe in PROBES.items() if probe.subsystem == selection)
        if matches:
            return tuple(key for key in matches if key not in ("ID-01", "ID-02"))
    raise Denied("Requested mode, measurement or subsystem is not admitted.")
