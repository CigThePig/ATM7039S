#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Build the OpenOyster L0-SYSTEM candidate: the integrated development profile.

L0-SYSTEM combines the physically exercised L0-NATIVE (OBS-013) and L0-PERIPH (OBS-014)
drivers in one CPU0 kernel: native CMU/reset, DMA, read-only TF1 MMC, I2C1 with the
diagnostics-only ATC2603C (RTC, ADC), PWM backlight, SoC temperature, soft TWD watchdog,
display adoption and the 22-row Koriki gamepad. It adds the block layer's partition
discovery and read-only FAT32, ext4 and squashfs, and replaces the single diagnostic
/init with a Buildroot userspace (BusyBox, musl) and the oyster launcher. The PR #15 suite
runs as one of the launcher's programs. SMP, audio, USB and networking stay disabled.

    python linux/system/build_userspace.py --out build/userspace
    python linux/system/build_system.py --userspace build/userspace --out build/system \\
        --oracle research/adb/computational/gamepad-v1.json \\
        --predictions research/adb/computational/evidence/tf1-datapath.json

Outputs (under --out): ATM7039S-OPENOYSTER-SYSTEM.zip with L0-SYSTEM/boot/{uImage,
ramdisk.img,kernel.dtb,uEnv.txt}, the optional card tree L0-SYSTEM/card/openoyster/ and
profiles.json; approval-request-l0-system.json (inactive); system-checks.json; and the
generic ARM guest kernel used by tests/system_guest.py. The isolated L0-NATIVE, L0-PERIPH
and L0-SMP profiles are built unchanged by linux/part3/native/build_native.py.
"""
import argparse
import fnmatch
import gzip
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
import tarfile
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NATIVE = ROOT / "linux/part3/native"
sys.path.insert(0, str(NATIVE))
import build_native as native  # noqa: E402
from build_native import (PATCH, GAMEPAD_PATCH, PATCH_SHA256, bench, compile_kernel, compile_tree,  # noqa: E402
                          configure, fdt, initramfs, lb, legacy_uimage, linux_artifacts, linux_memory_layout, load,
                          part3_build, require)

PROFILE = "L0-SYSTEM"
PACKAGE = "ATM7039S-OPENOYSTER-SYSTEM.zip"
REQUEST = "approval-request-l0-system.json"
GUIDE = "linux/system/README.md"
TREE = HERE / "atm7039s-rg35xx-l0-system.dts"
FRAGMENT = HERE / "system.config"
SELECTION = HERE / "initramfs.json"
USERSPACE_LOCK = HERE / "userspace-lock.json"
KORIKI = ROOT / "evidence/firmware/koriki-v1.0.json"
KORIKI_ROOTFS = ROOT / "evidence/firmware/koriki-v1.0-rootfs.json"
SERIES = [native.NATIVE_PATCH, native.PERIPH_PATCH, native.PMIC_PATCH, native.AUDIO_PATCH, native.USB_PATCH,
          native.DISPLAY_PATCH]
# Variant hooks: linux/system/usb/build_usb.py derives L0-USB from this build by replacing these.
FRAGMENTS = (FRAGMENT,)
# Extra fragments for the generic ARM guest kernel only (never the target kernel).
GUEST_FRAGMENTS = ()
EXTRA_INPUTS = []


def extra_files(args, source, kernel, members):
    """Additional initramfs files {path: (mode, data)}; they replace target files of the same path."""
    return {}


def package_files():
    """Additional files at the top of the package ZIP {name: data}."""
    return {}


# The Koriki boot files that the package replaces on the card are not reference data.
REPLACED = {"uImage", "kernel.dtb", "ramdisk.img", "uEnv.txt"}
# Koriki files whose content may legitimately change on the card (first-boot configuration).
UNSTABLE = {"batocera-boot.conf"}

SPEC = dict(
    candidate="integrated-system", name="OpenOyster system",
    purpose="Integrated native and peripheral drivers, read-only card filesystems, BusyBox/musl userspace and "
            "the OpenOyster launcher",
    experiment="L0-SYSTEM-integrated-development", tree=TREE,
    about=("CPU0 system: CMU DMA MMC I2C PWM TS WDT", "Card read-only; launcher + suite app"),
    required=("CLK_OWL_S500", "RESET_CONTROLLER", "OWL_DMA", "DMATEST", "MMC_OWL", "MMC_BLOCK", "MSDOS_PARTITION",
              "EFI_PARTITION", "VFAT_FS", "EXT4_FS", "SQUASHFS", "SQUASHFS_XZ", "BLK_DEV_LOOP", "NLS_CODEPAGE_437",
              "NLS_ISO8859_1", "I2C_OWL", "I2C_CHARDEV", "PWM_ATM7039S", "BACKLIGHT_PWM", "SENSORS_ATM7039S_TSENSOR",
              "ATM7039S_TWD_WATCHDOG", "WATCHDOG_SYSFS", "MFD_ATC260X_I2C", "RTC_DRV_ATC2603C", "RTC_INTF_SYSFS",
              "ATC2603C_ADC", "ATM7039S_DISPLAY", "FB_SIMPLE", "GPIO_RG35XX_DPAD", "KEYBOARD_GPIO_POLLED", "DEBUG_FS", "FTRACE",
              "DEVTMPFS", "TMPFS", "FUTEX", "EPOLL", "COMPAT_32BIT_TIME"),
    allowed=("MFD_ATC260X", "BLK_DEV_LOOP", "EXT4_FS", "FAT_FS", "VFAT_FS", "SQUASHFS"),
    absent=("SMP", "SOUND", "USB_SUPPORT", "NET", "SWAP", "THERMAL", "WATCHDOG_NOWAYOUT",
            "WATCHDOG_HANDLE_BOOT_ENABLED", "INPUT_ATC260X_ONKEY", "REGULATOR_ATC260X", "POWER_RESET_ATC260X",
            "CHARGER_MANAGER", "PINCTRL_OWL", "BLK_DEV_WRITE_MOUNTED", "MSDOS_FS", "EXT2_FS", "FUSE_FS",
            "SND_SOC_ATM7039S", "USB_DWC3_ATM7039S", "ATM7039S_TF1_BENCH", "DEVMEM", "MODULES"),
    symbols=("owl_mmc_request", "atm7039s_dma_interrupt", "owl_i2c_probe", "s500_clk_probe", "dmatest_run_set",
             "atm7039s_pwm_apply", "atm7039s_ts_read", "atm7039s_wdt_start", "pwm_backlight_probe",
             "atc260x_device_probe", "atc2603c_rtc_read_time", "atc2603c_adc_read_raw", "atm_disp_probe",
             "vfat_fill_super", "ext4_fill_super", "squashfs_fill_super", "loop_configure", "msdos_partition",
             "efi_partition"),
    no_symbols=("atm7039s_smp_boot_secondary", "tf1_probe", "write_mem", "atc260x_regulator_probe",
                "atc260x_onkey_probe", "atc2603c_rtc_set_time", "owl_pinctrl_probe", "atm7039s_audio_probe",
                "atm7039s_dwc3_probe", "dwc3_gadget_init", "sock_create"),
    strings=(b"actions,atm7039s-mmc", b"actions,atm7039s-dma", b"atm7039s,read-only", b"actions,atm7039s-pwm",
             b"actions,atm7039s-tsensor", b"actions,atm7039s-twd-wdt", b"actions,atm7039s-display"),
    limitations=["Use the verified spare Koriki v1.0 card in TF1. TF2 stays empty.",
                 "CPU0 only. SMP, audio, USB and networking are not built.",
                 "Native SD2 driver: reads only. Every card partition is mounted read-only; ext4 with noload, "
                 "so no journal is replayed. Nothing is written to the card.",
                 "PMIC: read-only RTC and ADC. No regulator, charger, power-off or onkey control.",
                 "Backlight brightness can be changed from the launcher (PWM0, never below 64 of 1024); "
                 "it is not saved.",
                 "Watchdog: soft timer mode only, used by the hardware suite; it never resets the board.",
                 "Display: the bootloader mode is adopted, not set.",
                 "Linux power-off is unsupported: use the established POWER-to-recovery procedure."])
DT_CHANGES_FROM_PERIPH = {("property-changed", "/:model"), ("property-added", "/aliases:mmc0"),
                          ("node-added", "/soc/mmc@b0238000"), ("node-removed", "/soc/audio@b0100000"),
                          ("node-removed", "/soc/usb-glue@b040cd00"),
                          ("node-removed", "/soc/usb-glue@b040cd00/usb@b0400000")}
# Register windows deliberately shared: the second user maps without requesting the region.
SHARED_WINDOWS = {("/gpio@b01b0000", "/soc/clock-controller@b0160000"):
                  "gamepad GPIO clock gate 0xb01600a0 (devm_ioremap, input/0002 patch)",
                  ("/soc/clock-controller@b0160000", "/soc/watchdog@b0020600"):
                  "TWD COREPLL/BUSCLK reads at CMU+0 (devm_ioremap, native/0005 patch)",
                  ("/soc/clock-controller@b0160000", "/soc/display@b02e0000"):
                  "pixel-clock readback: DEVPLL, DISPLAYPLL, LCDCLK reads only (devm_ioremap, native/0012 patch; "
                  "unused by kernels without 0012)",
                  ("/soc/display@b02e0000", "/soc/watchdog@b0020600"):
                  "both read CMU registers only (display: DEVPLL/DISPLAYPLL/LCDCLK, 0012; TWD: COREPLL/BUSCLK, 0005)"}


def row(data):
    return dict(size=len(data), sha256=lb.sha256(data))


# ------------------------------------------------------------------------------------- device tree
def enabled_nodes(tree):
    """Nodes whose own and ancestors' status allow probing."""
    nodes = tree.nodes
    ok = {}
    for path in sorted(nodes):
        node = nodes[path]
        status = fdt.strings(node["status"])[0] if "status" in node else "okay"
        parent = path.rsplit("/", 1)[0] or "/"
        ok[path] = status in ("okay", "ok") and (path == "/" or ok.get(parent, True))
    return [p for p, v in ok.items() if v]


def resource_review(blob):
    """Overlapping register windows and duplicate interrupts among enabled /soc and root devices."""
    tree = fdt.parse(blob)
    windows, irqs = [], {}
    for path in enabled_nodes(tree):
        node = tree.nodes[path]
        if "reg" not in node or "compatible" not in node or path.startswith(("/cpus", "/memory", "/reserved-memory",
                                                                              "/chosen")):
            continue
        parent = path.rsplit("/", 1)[0]
        if parent.startswith("/soc/i2c@"):
            continue  # I2C client address, not MMIO
        cells = fdt.cells(node["reg"])
        for start, size in zip(cells[0::2], cells[1::2]):
            windows.append((start, start + size, path))
        if "interrupts" in node and "interrupts-extended" not in node:
            spec = tuple(fdt.cells(node["interrupts"]))
            for i in range(0, len(spec), 3):
                irqs.setdefault(spec[i:i + 3], []).append(path)
    overlaps = []
    windows.sort()
    for i, (a0, a1, pa) in enumerate(windows):
        for b0, b1, pb in windows[i + 1:]:
            if b0 >= a1:
                break
            if pa == pb:
                continue
            key = tuple(sorted((pa, pb)))
            overlaps.append(dict(a=pa, b=pb, window=[hex(max(a0, b0)), hex(min(a1, b1))],
                                 reviewed=SHARED_WINDOWS.get(key)))
    shared_irqs = {":".join(map(str, k)): v for k, v in irqs.items() if len(set(v)) > 1}
    return dict(windows=[dict(start=hex(a), end=hex(b), node=p) for a, b, p in windows], overlaps=overlaps,
                shared_interrupts=shared_irqs,
                result="PASS" if all(o["reviewed"] for o in overlaps) and not shared_irqs else "FAIL")


def check_tree(native_blob, periph_blob, blob):
    require(not fdt.validate(blob), "L0-SYSTEM FDT structure is invalid")
    diff = fdt.semantic_diff(fdt.parse(periph_blob), fdt.parse(blob))
    got = {(r["change"], r["path"]) for r in diff}
    require(got == DT_CHANGES_FROM_PERIPH, f"Unexpected L0-SYSTEM DT changes from L0-PERIPH: {sorted(got)}")
    mmc = "/soc/mmc@b0238000"
    a, b = fdt.parse(native_blob).nodes[mmc], fdt.parse(blob).nodes[mmc]
    require({k: v for k, v in a.items() if k != "phandle"} == {k: v for k, v in b.items() if k != "phandle"},
            "The L0-SYSTEM TF1 node differs from the physically tested L0-NATIVE node")
    nodes = fdt.parse(blob).nodes
    require(not any(p.startswith(("/soc/audio@", "/soc/usb-glue@")) for p in nodes), "Audio/USB nodes present")
    require("interrupts" not in nodes["/soc/i2c@b0174000/pmic@65"] and
            fdt.strings(nodes["/soc/interrupt-controller@b01b0200"]["status"]) == ["disabled"],
            "PMIC must stay diagnostics-only without SIRQ")
    review = resource_review(blob)
    require(review["result"] == "PASS", f"Unreviewed resource sharing: {review['overlaps']} {review['shared_interrupts']}")
    return diff, review


# ------------------------------------------------------------------------------------- userspace
def tar_members(path):
    with tarfile.open(path) as archive:
        members = {}
        for m in archive.getmembers():
            name = "/" + str(PurePosixPath(m.name)).lstrip("./").lstrip("/")
            if name == "/":
                continue
            data = archive.extractfile(m).read() if m.isfile() else b""
            members[name] = dict(type="dir" if m.isdir() else "link" if m.issym() else "hard" if m.islnk() else
                                 "file" if m.isfile() else "other", mode=m.mode, data=data,
                                 target=m.linkname, size=m.size)
        return members


def needed(data):
    """DT_NEEDED sonames of an ELF (llvm-readelf on a temporary copy)."""
    import tempfile
    with tempfile.NamedTemporaryFile() as tmp:
        tmp.write(data)
        tmp.flush()
        out = subprocess.run(["llvm-readelf", "-d", tmp.name], capture_output=True, text=True).stdout
    return [line.split("[")[1].split("]")[0] for line in out.splitlines() if "(NEEDED)" in line]


def resolve(members, path, depth=0):
    """Follow symlinks inside the target tree."""
    entry = members.get(path)
    while entry and entry["type"] == "link" and depth < 16:
        target = entry["target"]
        path = str(PurePosixPath(path).parent / target) if not target.startswith("/") else target
        path = os.path.normpath(path)
        entry = members.get(path)
        depth += 1
    return path, entry


def select(members, selection):
    """Paths of the initramfs: the selected patterns, their parents, symlink targets and shared libraries."""
    chosen = set()
    if selection.get("busybox_links"):
        chosen |= {p for p, m in members.items() if m["type"] == "link" and resolve(members, p)[0] == "/bin/busybox"}
    for pattern in selection["include"]:
        chosen |= {p for p in members if fnmatch.fnmatchcase(p, pattern)}
    chosen -= {p for p in chosen if any(fnmatch.fnmatchcase(p, x) for x in selection["exclude"])}
    libdirs = ("/lib", "/usr/lib")
    pending = list(chosen)
    while pending:
        path = pending.pop()
        real, entry = resolve(members, path)
        if entry is None:
            chosen.discard(path)
            continue
        if real != path and real not in chosen:
            chosen.add(real)
            pending.append(real)
        if entry["type"] == "file" and entry["data"][:4] == b"\x7fELF":
            for soname in needed(entry["data"]):
                for d in libdirs:
                    candidate = f"{d}/{soname}"
                    if candidate in members and candidate not in chosen:
                        chosen.add(candidate)
                        pending.append(candidate)
                        break
    for path in list(chosen):
        parent = str(PurePosixPath(path).parent)
        while parent != "/":
            chosen.add(parent)
            parent = str(PurePosixPath(parent).parent)
    broken = sorted(p for p in chosen if members[p]["type"] == "link" and resolve(members, p)[0] not in chosen)
    chosen -= set(broken)
    return sorted(chosen), broken


def cpio_archive(members, paths, extra):
    """newc archive: root-owned, mtime 0, sorted, hard links as copies; extra = {path: (mode, data)}."""
    entries = []
    for path in paths:
        if path in extra:
            continue
        m = members[path]
        perm = m["mode"] & 0o7777
        name = path.lstrip("/")
        if m["type"] == "dir":
            entries.append((name, stat.S_IFDIR | perm, b"", (0, 0)))
        elif m["type"] == "link":
            entries.append((name, stat.S_IFLNK | 0o777, m["target"].encode(), (0, 0)))
        elif m["type"] == "file":
            entries.append((name, stat.S_IFREG | perm, m["data"], (0, 0)))
        elif m["type"] == "hard":
            entries.append((name, stat.S_IFREG | perm, members["/" + m["target"].lstrip("./")]["data"], (0, 0)))
    for path, (mode, data) in extra.items():
        kind = stat.S_IFMT(mode) or stat.S_IFREG
        entries.append((path.lstrip("/"), kind | (mode & 0o7777), data if kind != stat.S_IFCHR else b"",
                        data if kind == stat.S_IFCHR else (0, 0)))
    for path in {str(PurePosixPath(p).parent) for p in extra}:
        while path not in ("/", "") and path.lstrip("/") not in {e[0] for e in entries}:
            entries.append((path.lstrip("/"), stat.S_IFDIR | 0o755, b"", (0, 0)))
            path = str(PurePosixPath(path).parent)
    entries.sort(key=lambda e: e[0])
    cpio = initramfs.build_cpio(entries)
    compressed = gzip.compress(cpio, compresslevel=9, mtime=0)
    return cpio, compressed, len(entries)


def reference_manifest(boot_files):
    """SHA-256 references the device can check without any card write."""
    lines = ["# OpenOyster reference files: <sha256> <size> <media mount>/<path>",
             "# Koriki v1.0 boot partition files the package does not replace (evidence/firmware/koriki-v1.0.json)"]
    for c in load(KORIKI)["components"]:
        loc = c["location"]
        if loc["kind"] == "fat-file" and c["id"] not in REPLACED and c["id"] not in UNSTABLE:
            lines.append(f"{c['sha256']} {c['size']} mmcblk0p1{loc['path']}")
    rootfs = load(KORIKI_ROOTFS)
    lines.append(f"# Koriki v1.0 root image {rootfs['container_path']} files "
                 "(evidence/firmware/koriki-v1.0-rootfs.json; read through a read-only loop at /media/koriki-rootfs)")
    for c in rootfs["components"]:
        if " " not in c["path"]:
            lines.append(f"{c['sha256']} {c['size']} koriki-rootfs{c['path']}")
    lines.append("# This package's boot files as installed on the card (ramdisk.img cannot list itself)")
    for name in ("uImage", "kernel.dtb", "uEnv.txt"):
        lines.append(f"{boot_files[name]['sha256']} {boot_files[name]['size']} mmcblk0p1/{name}")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------- build
def verify_userspace_file(path, recorded):
    require(path.is_file(), f"Missing userspace artifact {path.name}; build userspace first")
    require(path.stat().st_size == recorded["size"], f"Userspace artifact {path.name} size mismatch")
    require(part3_build.fsha(path) == recorded["sha256"], f"Userspace artifact {path.name} SHA-256 mismatch")


def verify_userspace(directory):
    """Do not advertise the checked userspace identity for changed output bytes."""
    manifest = load(directory / "userspace.json")
    for name in ("rootfs.tar", "devfs.squashfs"):
        verify_userspace_file(directory / name, manifest["outputs"][name])
    return manifest


def build(args):
    args.out.mkdir(parents=True, exist_ok=True)
    require(not any(args.out.iterdir()), "Choose a fresh or empty output directory")
    marker = args.out / "BUILD-INCOMPLETE"
    marker.touch()
    userspace = verify_userspace(args.userspace)
    oracle = load(bench.TF1 / "oracle.json")
    digests = bench.classes(oracle, load(args.predictions))
    spans = native.regions()
    env = lb.make_env(lb.load_lock(), "atm7039s-system")
    native.PROFILES[PROFILE] = SPEC  # reuse the reviewed kernel and header checks

    print("[1/7] Prepare pinned Linux with the input, Koriki GPIO and native 0004-0009 patches", flush=True)
    source, pinned = bench.prepare_source(args.linux, args.out, oracle, digests)
    for patch in (PATCH, GAMEPAD_PATCH, bench.KORIKI_PATCH, *SERIES):
        part3_build.run(["git", "-C", source, "apply", "--whitespace=nowarn", patch])
    series = [PATCH_SHA256, *(part3_build.fsha(p) for p in (GAMEPAD_PATCH, bench.KORIKI_PATCH, *SERIES))]
    parts = (lb.FRAGMENT, native.INPUT / "l0-input.config", native.NATIVE_FRAGMENT, native.PERIPH_FRAGMENT,
             *FRAGMENTS)

    print("[2/7] Compile the L0-SYSTEM kernel and its generic ARM guest", flush=True)
    system_env = {**env, "LOCALVERSION": "-atm7039s-system"}
    kernel = args.out / "kernel-system"
    configure(source, kernel, native.fragment(args.out, "system", *parts), system_env)
    compile_kernel(source, kernel, args.jobs, system_env)
    require(linux_artifacts.inspect(kernel)["result"] == "PASS", "ARM artifact inspection failed")
    kernel_checks = native.check_kernel(PROFILE, source, kernel)
    guest = args.out / "kernel-guest-system"
    configure(source, guest, native.fragment(args.out, "guest-system", *parts, native.INPUT / "tests/virt.config",
                                             native.GUEST_FRAGMENT, *GUEST_FRAGMENTS), system_env)
    compile_kernel(source, guest, args.jobs, system_env)

    print("[3/7] Device tree and resource review", flush=True)
    bench_dtb, _ = compile_tree(bench.TREE, args.out / "bench.dtb")
    native_dtb, _ = compile_tree(native.NATIVE_TREE, args.out / "native.dtb")
    periph_dtb, _ = compile_tree(native.PERIPH_TREE, args.out / "periph.dtb")
    dtb, warnings = compile_tree(TREE, args.out / "system.dtb")
    dt_diff, review = check_tree(native_dtb, periph_dtb, dtb)

    print("[4/7] Identities and the hardware suite as a launcher program", flush=True)
    zimage = (kernel / "arch/arm/boot/zImage").read_bytes()
    kid = native.kernel_identity(pinned, kernel, series)
    inputs_files = [*lb.IDENTITY_INPUTS, *sorted(HERE.glob("*.py")), TREE, *FRAGMENTS, SELECTION, USERSPACE_LOCK,
                    native.SUITE, *SERIES, native.NATIVE_TREE, native.PERIPH_TREE, native.NATIVE_FRAGMENT,
                    native.PERIPH_FRAGMENT, bench.TREE, bench.KORIKI_PATCH, PATCH, GAMEPAD_PATCH,
                    bench.TF1 / "oracle.json", KORIKI, KORIKI_ROOTFS, *EXTRA_INPUTS]
    inputs = {part3_build.rel(p): part3_build.fsha(p) for p in inputs_files}
    init_id = part3_build.short_id("os-", dict(kernel=kid, inputs=inputs, dtb=lb.sha256(dtb), profile=PROFILE,
                                               userspace=userspace["identity"],
                                               rootfs=userspace["outputs"]["rootfs.tar"]["sha256"]))
    suite = native.build_suite_init(args.out, PROFILE, source, kernel, init_id,
                                    native.oracle_header(PROFILE, oracle, digests, spans))
    stage_info = native.recovery_stage(args.out)
    recovery, stage_dir, stage = stage_info
    image, plan = recovery.compose("L0", (stage_dir / "rcv-L0.bin").read_bytes(), stage, zimage, kid,
                                   name=f"ATM7039S part3 {PROFILE}")
    uenv = lb.UENV.read_bytes()
    boot_rows = {"uImage": row(image), "kernel.dtb": row(dtb), "uEnv.txt": row(uenv)}

    print("[5/7] Initramfs from the Buildroot target", flush=True)
    # Recheck against the original manifest after the long kernel build.
    rootfs = args.userspace / "rootfs.tar"
    verify_userspace_file(rootfs, userspace["outputs"]["rootfs.tar"])
    members = tar_members(rootfs)
    verify_userspace_file(rootfs, userspace["outputs"]["rootfs.tar"])
    selection = load(SELECTION)
    paths, broken = select(members, selection)
    reference = reference_manifest(boot_rows).encode()
    profile_file = f"OPENOYSTER_PROFILE={PROFILE}\nOPENOYSTER_BUILD={init_id}\nOPENOYSTER_KERNEL={kid}\n".encode()
    extra = {"/usr/libexec/oyster/suite": (0o100755, suite),
             "/usr/share/oyster/reference.sha256": (0o100644, reference),
             "/etc/openoyster-profile": (0o100644, profile_file),
             "/dev/console": (stat.S_IFCHR | 0o600, (5, 1)),
             "/dev/null": (stat.S_IFCHR | 0o666, (1, 3)),
             **extra_files(args, source, kernel, members)}
    cpio, compressed, count = cpio_archive(members, paths, extra)
    ramdisk = legacy_uimage.build(compressed, "ramdisk")
    listing = initramfs.parse_cpio(cpio)
    names = {e["name"] for e in listing}
    for required in selection["required"]:
        require(required.lstrip("/") in names, f"initramfs lacks {required}")
    require(not any(fnmatch.fnmatchcase("/" + n, x) for n in names for x in selection["forbidden"]),
            "initramfs contains a forbidden path")
    bounds = part3_build.composite_layout(
        plan, linux_memory_layout.zimage_info(zimage),
        linux_artifacts.decompressor_measurements(kernel / "arch/arm/boot/compressed/vmlinux"),
        len(compressed), len(dtb) + part3_build.DTB_WINDOW, False)
    require(bounds["result"] == "PASS", f"{PROFILE} placement failed: {bounds}")
    require(len(compressed) <= selection["budget_compressed_bytes"],
            f"initramfs {len(compressed)} bytes exceeds the {selection['budget_compressed_bytes']} byte budget")

    print("[6/7] Boot files, card tree and package", flush=True)
    boot = args.out / PROFILE / "boot"
    boot.mkdir(parents=True)
    files = {"uImage": image, "ramdisk.img": ramdisk, "kernel.dtb": dtb, "uEnv.txt": uenv}
    for name, data in files.items():
        (boot / name).write_bytes(data)
    devfs = (args.userspace / "devfs.squashfs").read_bytes()
    require(row(devfs) == userspace["outputs"]["devfs.squashfs"], "Userspace artifact devfs.squashfs changed before packaging")
    card = {"openoyster/devfs.squashfs": devfs,
            "openoyster/README.txt": (HERE / "card-README.txt").read_bytes()}
    for path, m in members.items():
        if path.startswith("/usr/share/oyster/card/") and m["type"] == "file":
            card[path[len("/usr/share/oyster/card/"):]] = m["data"]
    card_dir = args.out / PROFILE / "card"
    for path, data in card.items():
        (card_dir / path).parent.mkdir(parents=True, exist_ok=True)
        (card_dir / path).write_bytes(data)
    entry = dict(id=PROFILE, built=True, name=SPEC["name"], purpose=SPEC["purpose"],
                 physical_execution="NOT APPROVED", stage_profile="L0", recovery_build=stage["build_id"],
                 stage_sha256=stage["stage"]["sha256"], composite=plan,
                 boot_files={n: row(d) for n, d in files.items()},
                 card_files={n: row(d) for n, d in card.items()},
                 init=dict(identity=init_id, sha256=lb.sha256(ramdisk), size=len(ramdisk), objects={},
                           userspace=userspace["identity"], buildroot=userspace["buildroot"],
                           compiler=userspace["compiler"], entries=count, cpio_bytes=len(cpio),
                           compressed_bytes=len(compressed)),
                 kernel=dict(build_identity=kid, zimage_sha256=lb.sha256(zimage),
                             config_sha256=part3_build.fsha(kernel / ".config"), source=pinned,
                             patch_sha256=PATCH_SHA256, patch_series_sha256=series))
    revision = lb.git(ROOT, "rev-parse", "HEAD")
    identity = part3_build.short_id("p3-system-", {PROFILE: dict(files=entry["boot_files"], card=entry["card_files"],
                                                                 init=init_id, kernel=kid)})
    manifest = dict(schema_version=1, id="atm7039s-openoyster-system-build", build_identity=identity,
                    repository=dict(revision=revision, dirty=bool(lb.git(ROOT, "status", "--porcelain"))),
                    toolchain={name: lb.tool_identity(name) for name in ("clang", "ld.lld", "dtc", "make")},
                    recovery=dict(build_identity=stage["build_id"],
                                  timeout_ms=part3_build.lock()["recovery"]["confirmation_timeout_ms"]),
                    inputs=inputs, profiles=[entry], tf1_classes=digests, regions=spans)
    (args.out / "profiles.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    archive_path = args.out / PACKAGE
    members_zip = {f"{PROFILE}/boot/{n}": d for n, d in files.items()}
    members_zip.update({f"{PROFILE}/card/{n}": d for n, d in card.items()})
    members_zip.update(package_files())
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, data in sorted(members_zip.items()):
            archive.writestr(zipfile.ZipInfo(path), data, compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr(zipfile.ZipInfo("profiles.json"), (args.out / "profiles.json").read_bytes(),
                         compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(archive_path) as archive:
        require(archive.testzip() is None and all(archive.read(p) == d for p, d in members_zip.items()),
                "Invalid system archive")
    zip_sha = part3_build.fsha(archive_path)
    request = dict(status="inactive", profile=PROFILE, candidate=SPEC["candidate"], experiment=SPEC["experiment"],
                   procedure=GUIDE, source_revision=revision, package_build=identity,
                   recovery_build=stage["build_id"], kernel_build=kid, userspace_build=init_id,
                   artifact_zip_sha256=zip_sha, boot_files=entry["boot_files"], limitations=SPEC["limitations"])
    (args.out / REQUEST).write_text(json.dumps(request, indent=2) + "\n")

    print("[7/7] Checks record", flush=True)
    meminfo = dict(zimage=len(zimage), inflated=linux_memory_layout.zimage_info(zimage)["inflated_size"],
                   bss=linux_memory_layout.zimage_info(zimage)["kernel_bss_size"], initramfs_unpacked=len(cpio),
                   initramfs_compressed=len(compressed), devfs=len(card["openoyster/devfs.squashfs"]))
    checks = dict(kernel=kernel_checks, dt_delta_from_periph=dt_diff, dt_warnings=warnings, resources=review,
                  composite=plan, memory_plan=bounds, memory=meminfo,
                  initramfs=dict(entries=count, broken_links_dropped=broken, paths=paths + sorted(extra)),
                  reference_manifest=reference.decode().splitlines())
    (args.out / "system-checks.json").write_text(json.dumps(checks, indent=2, sort_keys=True) + "\n")
    marker.unlink()
    print(f"{identity} | {zip_sha} | {archive_path}", flush=True)
    print(f"  kernel {kid}, init {init_id}, userspace {userspace['identity']}; initramfs {len(compressed)} bytes "
          f"({len(cpio)} unpacked, {count} entries)", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--linux", type=Path, default=lb.DEFAULT_SRC, help="Clean pinned Linux source")
    parser.add_argument("--userspace", type=Path, default=ROOT / "build/userspace")
    parser.add_argument("--oracle", type=Path, required=True, help="PR #13 computational/gamepad-v1.json")
    parser.add_argument("--predictions", type=Path, required=True,
                        help="PR #13 computational/evidence/tf1-datapath.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1))
    args = parser.parse_args()
    for name in ("linux", "userspace", "oracle", "predictions", "out"):
        setattr(args, name, getattr(args, name).resolve())
    try:
        build(args)
    except (OSError, ValueError, KeyError, lb.BuildError, part3_build.BuildError,
            subprocess.CalledProcessError) as error:
        parser.exit(1, f"System build failed: {error}\n")


if __name__ == "__main__":
    main()
