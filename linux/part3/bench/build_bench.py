#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Build and check the L0-BENCH package: several physical questions in one boot.

L0-BENCH is L0-GAMEPAD plus the five alternate Koriki pads and a read-only SD2
bench driver that runs one variant per request instead of once at probe. The
recovery stage, boot route, controller screens and Part 3 layout are those of
the physically tested L0 packages.

    python linux/part3/bench/build_bench.py --oracle research/adb/computational/gamepad-v1.json \\
        --predictions research/adb/computational/evidence/tf1-datapath.json --out build/bench
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
INPUT = HERE.parent / "input"
TF1 = HERE.parent / "tf1"
sys.path.insert(0, str(INPUT))
from build import (BASE_TREE, CONTENTS, GAMEPAD_PATCH, PATCH, PATCH_SHA256, SCREEN_FONT,  # noqa: E402
                   build_init, check_gamepad_tree, compile_kernel, compile_tree, configure,
                   enabled_config, fdt, initramfs, lb, legacy_uimage, linux_artifacts,
                   linux_memory_layout, load, part3_build, require)

PROFILE = "L0-BENCH"
PACKAGE = "ATM7039S-L0-BENCH.zip"
REQUEST = "approval-request-l0-bench.json"
GUIDE = "baremetal/recovery/L0-BENCH-PHYSICAL-TEST-GUIDE.md"
KORIKI_PATCH = HERE / "0003-linux-atm7039s-koriki-gpio.patch"
TREE = HERE / "atm7039s-rg35xx-l0-bench.dts"
SMP_TREE = HERE.parent / "dts/atm7039s-rg35xx-smp.dts"
SMP_FRAGMENT = HERE.parent / "smp.config"
SMP_PATCH = ROOT / "linux/patches/0002-atm7039s-smp.patch"
# 0003 corrects the inherited-mailbox handling of 0002 and adds the per-stage startup report (OBS-015).
SMP_PATCHES = (SMP_PATCH, ROOT / "linux/patches/0003-atm7039s-smp-startup-report.patch")
GAMEPAD_TREE = INPUT / "atm7039s-rg35xx-l0-gamepad.dts"
DRIVER = "atm7039s-tf1-bench"
KCONFIG = "ATM7039S_TF1_BENCH"
DEVICE = b"/dev/atm7039s-tf1"
GPIO_PATH, KEYS_PATH = "/gpio@b01b0000", "/gpio-keys"
POLL_PROPERTY = "anbernic,rg35xx-bench-polls"
DT_PATH = "/soc/tf1-bench@b0238000"
# PR #17: PERIPHCLK fixed clock for the TWD (OBS-017 "smp_twd: clock not found -2"); derivation in the SMP tree.
TWD_CLOCK = "/twd-periphclk"
TWD_CLOCK_HZ = 75_000_000
REG = [0xb0238000, 0x38, 0xb0260100, 0x50, 0xb0160004, 4, 0xb0160058, 4,
       0xb01600a0, 0x0c, 0xb01b004c, 0x20, 0xb01b0100, 4]
REG_NAMES = ["sd2", "dma0", "devpll", "sd2clk", "gates-reset", "pads", "power-status"]
# Rows 17-21 of gamepad-v1.json in order, reported as BTN_TRIGGER_HAPPY1-5.
ALTERNATES = (("start", 17), ("select", 18), ("menu", 19), ("volume-up", 20), ("volume-down", 21))
ALT_CODE = 0x2c0
# Button-only codes keep the console keyboard handler from opening the bench device.
VOLUME_CODES = {"volume-up": 0x2c5, "volume-down": 0x2c6}
# L0-TF1's forbidden list, less DEVTMPFS (the bench opens its device node by name) and
# BINFMT_SCRIPT (enabled in the physically tested L0-GAMEPAD kernel this one extends).
FORBIDDEN = ("BLOCK", "MMC", "DMADEVICES", "DEVMEM", "DEVKMEM", "DEVPORT", "MODULES",
             "NET", "MTD", "USB_SUPPORT", "I2C", "POWER_RESET", "CLK_OWL_S500", "OWL_PM_DOMAINS")
CONFIG_ADDED = {f"CONFIG_{name}": "y" for name in
                ("GPIOLIB", "GPIO_RG35XX_DPAD", "OF_GPIO", "KEYBOARD_GPIO_POLLED",
                 "INPUT_KEYBOARD", "INPUT_EVDEV", KCONFIG, "CRYPTO_LIB_SHA256")}
CONFIG_ADDED["CONFIG_GPIOLIB_FASTPATH_LIMIT"] = "512"
# Predictions are keyed by the PR #13 sentence that defines each one.
PREDICTIONS = {
    "dec6": "unchanged ACMD51 then CMD17 (repeat of Dec 6)",
    "held128": "second CMD17 immediately after the Dec 6 sequence (leftover 128 bytes first)",
}
CONTROLS = {"lba-1": "previous_lba", "lba+1": "next_lba", "word-swap": "reversed_each_32bit_word"}


def row(data):
    return dict(size=len(data), sha256=lb.sha256(data))


def classes(oracle, predictions):
    """Digest classes the driver recognises, from pinned or pre-registered sources only."""
    table = predictions["dec6_photograph"]["predictions_for_next_trial"]
    correct = table["CMD17 with no preceding short data transfer"]
    require(correct == oracle["sha256"], "PR #13 no-SCR prediction differs from the TF1 oracle")
    result = {"base-lba": oracle["sha256"], **{name: table[key] for name, key in PREDICTIONS.items()},
              **{name: oracle["controls"][key] for name, key in CONTROLS.items()}}
    require(len(set(result.values())) == len(result), "Digest classes must be distinct")
    return result


def oracle_header(oracle, digests):
    # Put the two expected digests in LBA order; remaining rows diagnose a mismatch.
    order = ("base-lba", "lba+1", *(name for name in digests if name not in ("base-lba", "lba+1")))
    lines = [f"#define TF1_LBA {oracle['lba']}u", f"#define TF1_SECTOR_BYTES {oracle['size']}u",
             "static const struct { const char *name; u8 sha256[32]; } tf1_classes[] = {"]
    for name in order:
        digest = digests[name]
        lines.append(f'\t{{ "{name}", {{ ' + ", ".join(f"0x{v:02x}" for v in bytes.fromhex(digest)) + " } },")
    return "\n".join(lines + ["};", ""])


def prepare_source(ref, out, oracle, digests):
    lock = lb.load_lock()
    pinned = lb.verify_source(ref, lock)["commit"]
    require(part3_build.fsha(PATCH) == PATCH_SHA256, "D-pad kernel patch hash changed")
    source = out / "linux-src"
    part3_build.run(["git", "clone", "-q", "--shared", "--no-checkout", ref, source])
    part3_build.run(["git", "-C", source, "checkout", "-q", "--detach", pinned])
    return source, pinned


def patch_source(source, oracle, digests):
    for patch in (PATCH, GAMEPAD_PATCH, KORIKI_PATCH):
        part3_build.run(["git", "-C", source, "apply", "--whitespace=nowarn", patch])
    misc = source / "drivers/misc"
    (misc / f"{DRIVER}.c").write_bytes((HERE / "tf1-bench.c").read_bytes())
    (misc / "tf1-bench-oracle.h").write_text(oracle_header(oracle, digests))
    with (misc / "Kconfig").open("a") as stream:
        stream.write(f'\nconfig {KCONFIG}\n\tbool "ATM7039S read-only SD2 bench"\n'
                     "\tdepends on ARCH_ACTIONS && OF && HAS_DMA\n\tselect CRYPTO_LIB_SHA256\n")
    with (misc / "Makefile").open("a") as stream:
        stream.write(f"\nobj-$(CONFIG_{KCONFIG}) += {DRIVER}.o\n")


def check_config(base, candidate):
    a, b = enabled_config(base), enabled_config(candidate)
    added = {key: b[key] for key in b.keys() - a.keys()}
    removed = {key: a[key] for key in a.keys() - b.keys()}
    changed = {key: [a[key], b[key]] for key in a.keys() & b.keys() if a[key] != b[key]}
    require(added == CONFIG_ADDED and not changed and
            removed == {"CONFIG_DEVMEM": "y", "CONFIG_STRICT_DEVMEM": "y"},
            f"Unexpected Kconfig changes: {added=}, {removed=}, {changed=}")
    require(not any(f"CONFIG_{symbol}" in b for symbol in FORBIDDEN), "A forbidden option is enabled")
    return dict(added=added, removed=removed, changed=changed)


def check_tree(base_blob, gamepad_blob, blob, oracle):
    """The bench tree is the checked gamepad tree plus exactly the reviewed additions."""
    check_gamepad_tree(base_blob, gamepad_blob, oracle)
    require(not fdt.validate(blob), "Candidate FDT structure is invalid")
    gamepad, tree = fdt.parse(gamepad_blob), fdt.parse(blob)
    diff = fdt.semantic_diff(gamepad, tree)
    expected = {("property-changed", "/:model"), ("property-changed", f"{GPIO_PATH}:compatible"),
                ("property-added", f"{KEYS_PATH}:{POLL_PROPERTY}"),
                ("node-added", DT_PATH),
                *(("property-changed", f"{KEYS_PATH}/button-{name}:linux,code") for name in VOLUME_CODES),
                *(("node-added", f"{KEYS_PATH}/button-{name}-alt") for name, _ in ALTERNATES)}
    require({(r["change"], r["path"]) for r in diff} == expected, f"Unexpected bench DT changes: {diff}")
    require(tree.nodes[KEYS_PATH][POLL_PROPERTY] == b"", "Expected a boolean bench-poll property")
    require(fdt.strings(tree.nodes[GPIO_PATH]["compatible"]) == ["anbernic,rg35xx-atm7039s-koriki-gpio"],
            "Unexpected GPIO layout")
    phandle, = fdt.cells(tree.nodes[GPIO_PATH]["phandle"])
    for index, (name, number) in enumerate(ALTERNATES):
        source = oracle["rows"][number]
        node = tree.nodes[f"{KEYS_PATH}/button-{name}-alt"]
        require(source["control"] == name and source["bank"] == "C" and
                fdt.cells(node["gpios"]) == [phandle, source["gpio"], source["flag"]] and
                fdt.cells(node["linux,code"]) == [ALT_CODE + index] and
                fdt.cells(node["debounce-interval"]) == [5], f"Unexpected alternate row {name}")
    for name, code in VOLUME_CODES.items():
        require(fdt.cells(tree.nodes[f"{KEYS_PATH}/button-{name}"]["linux,code"]) == [code],
                f"Unexpected bench code for {name}")
    codes = [fdt.cells(n["linux,code"])[0] for p, n in tree.nodes.items() if p.startswith(KEYS_PATH + "/")]
    require(len(codes) == 22 and len(set(codes)) == 22, "Each of the 22 rows needs its own code")
    node = tree.nodes[DT_PATH]
    require(set(node) == {"compatible", "reg", "reg-names", "interrupts"} and
            fdt.strings(node["compatible"]) == ["anbernic,rg35xx-atm7039s-tf1-bench"] and
            fdt.cells(node["reg"]) == REG and fdt.cells(node["interrupts"]) == [0, 44, 4] and
            fdt.strings(node["reg-names"]) == REG_NAMES, "TF1 bench DT resources differ from the reviewed map")
    return diff


def check_kernel(source, kernel, digests):
    config = kernel / "zip-kernel.config"
    config.write_bytes(subprocess.check_output([source / "scripts/extract-ikconfig",
                                                kernel / "arch/arm/boot/zImage"]))
    cfg = enabled_config(config)
    require(f"CONFIG_{KCONFIG}" in cfg and not any(f"CONFIG_{s}" in cfg for s in FORBIDDEN),
            "Linked kernel does not have the restricted bench config")
    nm = subprocess.check_output(["llvm-nm", kernel / "vmlinux"], text=True)
    require(all(f" {symbol}\n" in nm for symbol in ("tf1_probe", "tf1_irq", "tf1_run", "tf1_write")) and
            all(f" {symbol}\n" not in nm for symbol in ("mmc_add_host", "register_blkdev", "write_mem")),
            "Unexpected linked storage or memory interface")
    vmlinux = (kernel / "vmlinux").read_bytes()
    require(all(bytes.fromhex(d) in vmlinux for d in digests.values()), "A digest class is not linked")
    return row(config.read_bytes())


def build_smp(source, out, fragment, bench_dtb, jobs, env):
    for patch in SMP_PATCHES:
        part3_build.run(["git", "-C", source, "apply", "--whitespace=nowarn", patch])
    smp_fragment = out / "smp.fragment"
    smp_fragment.write_text(fragment.read_text() + SMP_FRAGMENT.read_text())
    kernel = out / "kernel-smp"
    smp_env = {**env, "LOCALVERSION": "-atm7039s-smp"}
    configure(source, kernel, smp_fragment, smp_env)
    cfg = enabled_config(kernel / ".config")
    needed = {"CONFIG_SMP": "y", "CONFIG_NR_CPUS": "4", "CONFIG_HAVE_ARM_SCU": "y",
              "CONFIG_HAVE_ARM_TWD": "y", "CONFIG_ARM_ERRATA_764369": "y"}
    require(all(cfg.get(k) == v for k, v in needed.items()) and
            not any(f"CONFIG_{name}" in cfg for name in
                    (*FORBIDDEN, KCONFIG, "HOTPLUG_CPU", "PM", "PM_GENERIC_DOMAINS")),
            "SMP candidate resolved an unexpected hardware feature")
    compile_kernel(source, kernel, jobs, smp_env)
    require(linux_artifacts.inspect(kernel)["result"] == "PASS", "SMP ARM artifact inspection failed")
    nm = subprocess.check_output(["llvm-nm", kernel / "vmlinux"], text=True)
    require(all(f" {s}\n" in nm for s in ("atm7039s_smp_boot_secondary", "atm7039s_smp_secondary_init",
                                           "atm7039s_smp_prepare_cpus", "atm7039s_smp_report_init", "secondary_startup")) and
            " tf1_probe\n" not in nm, "SMP candidate is missing its enable method or links TF1")
    dtb, warnings = compile_tree(SMP_TREE, out / "smp.dtb")
    require(not fdt.validate(dtb), "SMP FDT structure is invalid")
    tree = fdt.parse(dtb).nodes
    require([fdt.cells(tree[f"/cpus/cpu@{i}"]["reg"]) for i in range(4)] == [[0], [1], [2], [3]] and
            fdt.strings(tree["/cpus"]["enable-method"]) == ["actions,atm7039s-smp"] and
            fdt.cells(tree["/soc/scu@b0020000"]["reg"]) == [0xb0020000, 0x100] and
            fdt.cells(tree["/soc/timer@b0020600"]["reg"]) == [0xb0020600, 0x20] and
            fdt.cells(tree["/soc/timer@b0020600"]["interrupts"]) == [1, 13, 0xf01] and
            fdt.strings(tree[TWD_CLOCK]["compatible"]) == ["fixed-clock"] and
            fdt.cells(tree[TWD_CLOCK]["clock-frequency"]) == [TWD_CLOCK_HZ] and
            fdt.cells(tree["/soc/timer@b0020600"]["clocks"]) == fdt.cells(tree[TWD_CLOCK]["phandle"]) and
            fdt.cells(tree["/soc/smp-control@b0168050"]["reg"]) ==
            [0xb0168050, 0x18, 0xb01b0100, 4, 0xb016009c, 4, 0xb01600ac, 4],
            "SMP tree differs from the reviewed resources")
    diff = fdt.semantic_diff(fdt.parse(bench_dtb), fdt.parse(dtb))
    expected = {("property-changed", "/:model"), ("property-added", "/cpus:enable-method"),
                ("node-removed", DT_PATH), ("node-added", "/soc/scu@b0020000"),
                ("node-added", "/soc/timer@b0020600"), ("node-added", "/soc/smp-control@b0168050"),
                ("node-added", TWD_CLOCK), *(("node-added", f"/cpus/cpu@{i}") for i in range(1, 4))}
    require({(r["change"], r["path"]) for r in diff} == expected, f"Unexpected SMP DT changes: {diff}")
    (out / "smp-checks.json").write_text(json.dumps(
        dict(scope="offline candidate; no physical package", config=needed, dt_delta_from_bench=diff,
             dt_warnings=warnings, dtb=row(dtb), zimage=row((kernel / "arch/arm/boot/zImage").read_bytes())),
        indent=2) + "\n")


def recovery_module():
    path = ROOT / "baremetal/recovery"
    sys.path.insert(0, str(path))
    spec = importlib.util.spec_from_file_location("bench_recovery_build", path / "build.py")
    recovery = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recovery)
    return recovery


def build(args):
    args.out.mkdir(parents=True, exist_ok=True)
    require(not any(args.out.iterdir()), "Choose a fresh or empty output directory")
    marker = args.out / "BUILD-INCOMPLETE"
    marker.touch()
    oracle = load(TF1 / "oracle.json")
    gamepad_oracle = load(args.oracle)
    digests = classes(oracle, load(args.predictions))
    lock = lb.load_lock()
    env = lb.make_env(lock, "atm7039s-bench")
    env["LOCALVERSION"] = "-atm7039s-bench"

    print("[1/5] Prepare pinned Linux, patches and bench driver", flush=True)
    source, pinned = prepare_source(args.linux, args.out, oracle, digests)
    baseline = args.out / "kernel-base"
    configure(source, baseline, lb.FRAGMENT, env)
    patch_source(source, oracle, digests)
    fragment = args.out / "target.fragment"
    fragment.write_text(lb.FRAGMENT.read_text() + (INPUT / "l0-input.config").read_text() +
                        f"CONFIG_{KCONFIG}=y\n")
    kernel = args.out / "kernel-bench"
    configure(source, kernel, fragment, env)
    cfg = check_config(baseline / ".config", kernel / ".config")

    print("[2/5] Compile the target kernel", flush=True)
    compile_kernel(source, kernel, args.jobs, env)
    require(linux_artifacts.inspect(kernel)["result"] == "PASS", "ARM artifact inspection failed")
    kernel_config = check_kernel(source, kernel, digests)

    print("[3/5] Compile the generic ARM guest kernel for the UI test", flush=True)
    guest_fragment = args.out / "guest.fragment"
    guest_fragment.write_text(fragment.read_text() + (INPUT / "tests/virt.config").read_text())
    guest = args.out / "kernel-guest"
    configure(source, guest, guest_fragment, env)
    compile_kernel(source, guest, args.jobs, env)

    print("[4/5] Device tree, init and recovery stage", flush=True)
    boot = args.out / PROFILE / "boot"
    boot.mkdir(parents=True)
    base_dtb, _ = compile_tree(BASE_TREE, args.out / "baseline.dtb")
    gamepad_dtb, _ = compile_tree(GAMEPAD_TREE, args.out / "gamepad.dtb")
    dtb, warnings = compile_tree(TREE, boot / "kernel.dtb")
    dt_diff = check_tree(base_dtb, gamepad_dtb, dtb, gamepad_oracle)

    zimage = (kernel / "arch/arm/boot/zImage").read_bytes()
    source_files = [*lb.IDENTITY_INPUTS, *sorted(HERE.glob("*.py")), *sorted(HERE.glob("*.c")),
                    KORIKI_PATCH, TREE, *sorted(INPUT.glob("*.h")), INPUT / "l0-input.config",
                    GAMEPAD_TREE, PATCH, GAMEPAD_PATCH, CONTENTS, BASE_TREE, SCREEN_FONT,
                    TF1 / "oracle.json"]
    inputs = {part3_build.rel(p): part3_build.fsha(p) for p in source_files}
    inputs["research/adb/computational/gamepad-v1.json"] = part3_build.fsha(args.oracle)
    inputs["research/adb/computational/evidence/tf1-datapath.json"] = part3_build.fsha(args.predictions)
    patch_set = [PATCH_SHA256, part3_build.fsha(GAMEPAD_PATCH), part3_build.fsha(KORIKI_PATCH)]
    config_sha = part3_build.fsha(kernel / ".config")
    kid = part3_build.short_id("kb-", dict(source=pinned, config=config_sha, patch=patch_set,
                                          zimage=lb.sha256(zimage)))
    init_id = part3_build.short_id("ob-", dict(kernel=kid, inputs=inputs, dtb=lb.sha256(dtb)))
    init = build_init(args.out / "init", source, kernel, init_id, source=HERE / "init.c",
                      graphical=True, gamepad=True)
    require(DEVICE in init and not any(p in init for p in (b"/dev/mem", b"/dev/mmc", b"/dev/i2c")),
            "Bench init device paths differ from the reviewed set")
    contents = load(CONTENTS)
    _, gzip = initramfs.build(contents, {"/init": init})
    ramdisk = legacy_uimage.build(gzip, "ramdisk")
    cpio_checks, _ = initramfs.check(ramdisk, contents)
    require(all(r["passed"] for r in cpio_checks), f"initramfs check failed: {cpio_checks}")

    recovery = recovery_module()
    require(recovery.inventory.main([]) == 0, "Recovery inventory stale")
    stage_dir = args.out / "stage"
    stages, _ = recovery.build_stage(stage_dir, ("L0",))
    stage = stages["L0"]
    image, plan = recovery.compose("L0", (stage_dir / "rcv-L0.bin").read_bytes(), stage, zimage, kid,
                                   name=f"ATM7039S part3 {PROFILE}")
    bounds = part3_build.composite_layout(
        plan, linux_memory_layout.zimage_info(zimage),
        linux_artifacts.decompressor_measurements(kernel / "arch/arm/boot/compressed/vmlinux"),
        len(gzip), len(dtb) + part3_build.DTB_WINDOW, False)
    require(bounds["result"] == "PASS", f"Placement failed: {bounds}")
    for name, data in {"uImage": image, "ramdisk.img": ramdisk, "uEnv.txt": lb.UENV.read_bytes()}.items():
        (boot / name).write_bytes(data)
    files = {name: (boot / name).read_bytes() for name in part3_build.BOOT_FILES}
    boot_files = {name: row(data) for name, data in files.items()}
    require(files["uEnv.txt"] == lb.UENV.read_bytes(), "The package changes the stock boot route")

    print("[5/5] Package and check the archive", flush=True)
    revision = lb.git(ROOT, "rev-parse", "HEAD")
    identity = part3_build.short_id("p3-bench-", dict(files=boot_files, init=init_id, kernel=kid))
    entry = dict(id=PROFILE, built=True, name="OpenOyster test bench",
                 purpose="Controller wiring, Koriki selection and read-only SD variants in one boot",
                 physical_execution="NOT APPROVED", stage_profile="L0", recovery_build=stage["build_id"],
                 stage_sha256=stage["stage"]["sha256"], composite=plan, boot_files=boot_files,
                 init=dict(identity=init_id, sha256=lb.sha256(init), size=len(init), objects={}),
                 kernel=dict(build_identity=kid, zimage_sha256=lb.sha256(zimage), config_sha256=config_sha,
                             source=pinned, patch_sha256=PATCH_SHA256, patch_series_sha256=patch_set))
    manifest = dict(schema_version=1, id="atm7039s-part3-profiles-build", build_identity=identity,
                    repository=dict(revision=revision, dirty=bool(lb.git(ROOT, "status", "--porcelain"))),
                    toolchain={name: lb.tool_identity(name) for name in ("clang", "ld.lld", "dtc", "make")},
                    recovery=dict(build_identity=stage["build_id"],
                                  timeout_ms=part3_build.lock()["recovery"]["confirmation_timeout_ms"]),
                    inputs=inputs, profiles=[entry], tf1_classes=digests)
    (args.out / "profiles.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    (args.out / "layout.json").write_text(json.dumps(dict(composite=plan, memory_plan=bounds), indent=2) + "\n")
    archive_path = args.out / PACKAGE
    entries = {f"{PROFILE}/boot/{name}": data for name, data in files.items()}
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, data in entries.items():
            archive.writestr(zipfile.ZipInfo(path), data, compress_type=zipfile.ZIP_DEFLATED)
        for path in ("profiles.json", "layout.json"):
            archive.writestr(zipfile.ZipInfo(path), (args.out / path).read_bytes(),
                             compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(archive_path) as archive:
        require(archive.testzip() is None and json.loads(archive.read("profiles.json")) == manifest and
                all(archive.read(p) == d for p, d in entries.items()), "Invalid bench archive")
    (args.out / "target-checks.json").write_text(json.dumps(
        dict(config_delta=cfg, forbidden_config_absent=FORBIDDEN, kernel_config=kernel_config,
             dt_delta_from_gamepad=dt_diff, dt_warnings=warnings, initramfs_checks=cpio_checks),
        indent=2, sort_keys=True) + "\n")
    request = dict(status="inactive", profile=PROFILE, candidate="test-bench",
                   experiment="L0-BENCH-tf1-consecutive-and-multiblock", procedure=GUIDE,
                   source_revision=revision, package_build=identity, recovery_build=stage["build_id"],
                   kernel_build=kid, userspace_build=init_id,
                   artifact_zip_sha256=part3_build.fsha(archive_path), boot_files=boot_files,
                   limitations=["Use the verified spare Koriki v1.0 card in TF1.",
                                "Input-only GPIO for all 22 Koriki rows, including five pads L0-GAMEPAD left alone.",
                                "SD tests only read two fixed sectors. A transport failure disables SD reads until restart.",
                                "Use the established POWER-to-recovery procedure."])
    (args.out / REQUEST).write_text(json.dumps(request, indent=2) + "\n")
    if args.with_smp:
        print("[SMP] Compile the isolated offline candidate", flush=True)
        build_smp(source, args.out, fragment, dtb, args.jobs, env)
    marker.unlink()
    print(f"{identity} | {request['artifact_zip_sha256']} | {archive_path}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--linux", type=Path, default=lb.DEFAULT_SRC, help="Clean pinned Linux source")
    parser.add_argument("--oracle", type=Path, required=True, help="PR #13 computational/gamepad-v1.json")
    parser.add_argument("--predictions", type=Path, required=True,
                        help="PR #13 computational/evidence/tf1-datapath.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1))
    parser.add_argument("--with-smp", action="store_true", help="also cross-build the offline SMP kernel/DT")
    args = parser.parse_args()
    for name in ("linux", "oracle", "predictions", "out"):
        setattr(args, name, getattr(args, name).resolve())
    try:
        build(args)
    except (OSError, ValueError, lb.BuildError, part3_build.BuildError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"L0-BENCH build failed: {error}\n")


if __name__ == "__main__":
    main()
