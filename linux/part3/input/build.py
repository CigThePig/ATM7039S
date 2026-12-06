#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Build and verify the opt-in L0-INPUT package using the Part 3 boot format."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import os
import subprocess
import sys
import time
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import fdt_tool as fdt
import initramfs
import legacy_uimage
import linux_artifacts
import linux_build as lb
import linux_dt_check
import linux_memory_layout
import part3_build


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text())


def compile_tree(source, destination):
    rc, warnings = linux_dt_check.compile_dts(source, destination)
    require(rc == 0 and all(any(ignored in line for ignored in
                               linux_dt_check.EXPECTED_DTC_WARNINGS) for line in warnings),
            f"Unexpected dtc result ({rc}): {warnings}")
    return destination.read_bytes(), warnings


def check_trees(base_blob, blob):
    policy = load(linux_dt_check.POLICY)
    layout = load(linux_dt_check.LAYOUT)
    rows = linux_dt_check.check_blob(base_blob, policy, layout)
    # The reference checker describes the Part 2 four-CPU topology.
    failed = {row["check"] for row in rows if not row["passed"]}
    require(failed == {"four Cortex-A9 CPUs described (physical topology)",
                       "CPU reg values are 0..3 and the boot CPU is reg 0 (MPIDR 0x80000000)"},
            f"Unexpected Part 2 policy result on the CPU0-only L0 DT: {failed}")
    require(not fdt.validate(blob), "Candidate FDT structure is invalid")
    base, candidate = fdt.parse(base_blob), fdt.parse(blob)
    cpus = [path for path in base.nodes if path.startswith("/cpus/cpu@")]
    require(cpus == ["/cpus/cpu@0"] and fdt.cells(base.nodes[cpus[0]]["reg"]) == [0]
            and fdt.strings(base.nodes[cpus[0]]["compatible"]) == ["arm,cortex-a9"],
            "Expected the Part 3 CPU0-only baseline")
    gpio_path, keys_path = "/gpio@b01b0018", "/gpio-keys"
    contract = load(HERE / "access-contract.json")
    supported = contract["supported"]
    allowed_paths = {gpio_path, keys_path, *(f"{keys_path}/button-{key}" for key in supported)}
    diff = fdt.semantic_diff(base, candidate)
    actual = {(row["change"], row["path"]) for row in diff}
    expected = {("property-changed", "/:model"),
                *(("node-added", path) for path in allowed_paths)}
    require(actual == expected, f"Unexpected DT difference: {diff}")

    gpio = candidate.nodes[gpio_path]
    require(set(gpio) == {"compatible", "reg", "reg-names", "gpio-controller", "#gpio-cells", "phandle"}
            and fdt.strings(gpio["compatible"]) == ["anbernic,rg35xx-atm7039s-dpad-gpio"]
            and fdt.cells(gpio["reg"]) == [0xb01b0018, 12, 0xb01600a0, 4]
            and fdt.strings(gpio["reg-names"]) == ["gpio", "clock-gate"]
            and fdt.cells(gpio["#gpio-cells"]) == [2] and gpio["gpio-controller"] == b"",
            "Unexpected D-pad GPIO provider")
    phandle, = fdt.cells(gpio["phandle"])
    require(all(node.get("phandle") != gpio["phandle"] for path, node in candidate.nodes.items()
                if path != gpio_path), "Duplicate GPIO phandle")
    keys = candidate.nodes[keys_path]
    require(set(keys) == {"compatible", "label", "poll-interval"}
            and fdt.strings(keys["compatible"]) == ["gpio-keys-polled"]
            and fdt.strings(keys["label"]) == ["RG35XX D-pad"]
            and fdt.cells(keys["poll-interval"]) == [20], "Unexpected D-pad consumer")
    for key, value in supported.items():
        row = candidate.nodes[f"{keys_path}/button-{key}"]
        require(set(row) == {"label", "gpios", "linux,code", "debounce-interval"}
                and fdt.strings(row["label"]) == [key.capitalize()]
                and fdt.cells(row["gpios"]) == [phandle, value["bank_offset"], 1]
                and fdt.cells(row["linux,code"]) == [value["code"]]
                and fdt.cells(row["debounce-interval"]) == [5], f"Unexpected key: {key}")
    return diff


def check_gamepad_tree(base_blob, blob, oracle):
    require(not fdt.validate(blob), "Candidate FDT structure is invalid")
    base, tree = fdt.parse(base_blob), fdt.parse(blob)
    gpio_path, keys_path = "/gpio@b01b0000", "/gpio-keys"
    keys = oracle["primary"]
    rows = oracle["rows"]
    require(len(keys) == 17 and len(rows) == 22, "Expected the primary Koriki layout")
    children = {f"{keys_path}/button-{key['control']}" for key in keys}
    expected = {("property-changed", "/:model"),
                *(("node-added", p) for p in children | {gpio_path, keys_path})}
    diff = fdt.semantic_diff(base, tree)
    require({(r["change"], r["path"]) for r in diff} == expected, f"Unexpected gamepad DT changes: {diff}")

    gpio = tree.nodes[gpio_path]
    require(set(gpio) == {"compatible", "reg", "reg-names", "gpio-controller", "#gpio-cells", "phandle"}
            and fdt.strings(gpio["compatible"]) == ["anbernic,rg35xx-atm7039s-gamepad-gpio"]
            and fdt.cells(gpio["reg"]) == [0xb01b0000, 0x30, 0xb01600a0, 4]
            and fdt.strings(gpio["reg-names"]) == ["gpio", "clock-gate"]
            and fdt.cells(gpio["#gpio-cells"]) == [2] and gpio["gpio-controller"] == b"",
            "Unexpected gamepad GPIO provider")
    phandle, = fdt.cells(gpio["phandle"])
    require(all(n.get("phandle") != gpio["phandle"] for p, n in tree.nodes.items() if p != gpio_path),
            "Duplicate GPIO phandle")
    consumer = tree.nodes[keys_path]
    require(set(consumer) == {"compatible", "label", "poll-interval"}
            and fdt.strings(consumer["compatible"]) == ["gpio-keys-polled"]
            and fdt.strings(consumer["label"]) == ["RG35XX Gamepad"]
            and fdt.cells(consumer["poll-interval"]) == [20], "Unexpected gamepad consumer")
    for key in keys:
        source = rows[key["row"]]
        name = key["control"]
        row = tree.nodes[f"{keys_path}/button-{name}"]
        require(set(row) == {"label", "gpios", "linux,code", "debounce-interval"}
                and fdt.strings(row["label"]) == [key["label"]]
                and fdt.cells(row["gpios"]) == [phandle, source["gpio"], source["flag"]]
                and fdt.cells(row["linux,code"]) == [key["linux_code"]]
                and fdt.cells(row["debounce-interval"]) == [5], f"Unexpected gamepad mapping: {name}")
    return diff


def enabled_config(path):
    return dict(re.findall(r"^(CONFIG_\w+)=(.*)$", path.read_text(), re.M))


def check_config(base, candidate):
    a, b = enabled_config(base), enabled_config(candidate)
    added = {key: b[key] for key in b.keys() - a.keys()}
    removed = {key: a[key] for key in a.keys() - b.keys()}
    changed = {key: [a[key], b[key]] for key in a.keys() & b.keys() if a[key] != b[key]}
    expected = {f"CONFIG_{name}": "y" for name in
                ("GPIOLIB", "GPIO_RG35XX_DPAD", "OF_GPIO", "KEYBOARD_GPIO_POLLED", "INPUT_KEYBOARD", "INPUT_EVDEV")}
    expected["CONFIG_GPIOLIB_FASTPATH_LIMIT"] = "512"
    require(added == expected and not changed and removed == {"CONFIG_DEVMEM": "y", "CONFIG_STRICT_DEVMEM": "y"},
            f"Unexpected Kconfig changes: {added=}, {removed=}, {changed=}")
    return {"added": added, "removed": removed, "changed": changed}


PATCH = HERE / "0001-linux-atm7039s-dpad-gpio.patch"
PATCH_SHA256 = "1e780c12e7f8b6d7c80f87eb46b322c89d6f3be6b7fd31a54a7fcb3573ac737b"
GAMEPAD_PATCH = HERE / "0002-linux-atm7039s-gamepad-gpio.patch"
GAMEPAD_PROFILE = "L0-GAMEPAD"
GAMEPAD_ARTIFACT = "ATM7039S-L0-GAMEPAD.zip"
GAMEPAD_GUIDE = "baremetal/recovery/L0-GAMEPAD-PHYSICAL-TEST-GUIDE.md"
CONTENTS = ROOT / "linux/initramfs/part3/contents.json"
BASE_TREE = ROOT / "linux/part3/dts/atm7039s-rg35xx-l0.dts"
PROFILE = "L0-INPUT"
GRAPHICAL_PROFILE = "L0-INPUT-GFX"
SCREEN_FONT = ROOT / "baremetal/diag/third_party/font8x8/font8x8_basic.h"


def build_init(binary, linux, kbuild, identity=None, source=HERE / "init.c", graphical=False, gamepad=False):
    cflags = lb.load_lock()["init_cflags"]
    defines = [f'-DATM_BUILD_ID="{identity}"'] if identity is not None else []
    if graphical:
        defines.append("-DATM_GRAPHICAL")
    if gamepad:
        defines += ["-DATM_INTERACTIVE", "-DATM_GAMEPAD"]
    subprocess.run(["clang", *cflags, *defines,
                    "-isystem", linux / "tools/include/nolibc",
                    "-isystem", kbuild / "usr/include",
                    "-isystem", HERE / "nolibc-compat",
                    "-o", binary, source], check=True)
    return binary.read_bytes()


def configure(linux, kbuild, fragment, env):
    kbuild.mkdir()
    part3_build.run(lb.make_cmd(linux, kbuild, f"KCONFIG_ALLCONFIG={fragment}", "allnoconfig"),
                    env=env, log=kbuild / "configure.log")


def compile_kernel(linux, kbuild, jobs, env):
    log = kbuild / "build.log"
    start = time.monotonic()
    with log.open("wb") as stream:
        command = lb.make_cmd(linux, kbuild, "headers", "zImage", jobs=jobs)
        with subprocess.Popen(command, env=env, stdout=stream, stderr=subprocess.STDOUT) as proc:
            while True:
                try:
                    code = proc.wait(timeout=15)
                    break
                except subprocess.TimeoutExpired:
                    print(f"  {kbuild.name} compiling ({int(time.monotonic() - start)} s; {log})", flush=True)
    require(code == 0, f"Kernel build failed. See {log}")
    require(not lb.count_warnings(log), f"Kernel build emitted warnings. See {log}")


def assemble(out, linux, kernel, cfg, graphical=False, gamepad_oracle=None):
    gamepad = gamepad_oracle is not None
    graphical = graphical or gamepad
    profile = GAMEPAD_PROFILE if gamepad else GRAPHICAL_PROFILE if graphical else PROFILE
    boot = out / profile / "boot"
    boot.mkdir(parents=True)
    zimage = (kernel / "arch/arm/boot/zImage").read_bytes()
    baseline_dtb, _ = compile_tree(BASE_TREE, out / "baseline.dtb")
    tree = HERE / ("atm7039s-rg35xx-l0-gamepad.dts" if gamepad else "atm7039s-rg35xx-l0-input.dts")
    dtb, warnings = compile_tree(tree, boot / "kernel.dtb")
    dt_diff = (check_gamepad_tree(baseline_dtb, dtb, load(gamepad_oracle))
               if gamepad else check_trees(baseline_dtb, dtb))
    if gamepad:
        original_dpad, _ = compile_tree(HERE / "atm7039s-rg35xx-l0-input.dts", out / "baseline-dpad.dtb")
        check_trees(baseline_dtb, original_dpad)
    require(linux_artifacts.inspect(kernel)["result"] == "PASS", "ARM artifact inspection failed")

    source_files = [*lb.IDENTITY_INPUTS, *sorted(HERE.glob("*.py")), *sorted(HERE.glob("*.c")),
                    *sorted(HERE.rglob("*.h")), PATCH, CONTENTS, BASE_TREE, HERE / "access-contract.json",
                    HERE / "l0-input.config", HERE / "atm7039s-rg35xx-l0-input.dts"]
    if graphical:
        source_files.append(SCREEN_FONT)
    if gamepad:
        source_files.extend([tree, GAMEPAD_PATCH])
    sources = {part3_build.rel(path): part3_build.fsha(path) for path in source_files}
    if gamepad:
        sources["PR13/computational/gamepad-v1.json"] = part3_build.fsha(gamepad_oracle)
    patch_set = [PATCH_SHA256]
    if gamepad:
        patch_set.append(part3_build.fsha(GAMEPAD_PATCH))
    lock = lb.load_lock()
    config_sha = part3_build.fsha(kernel / ".config")
    kid = part3_build.short_id("li-", dict(source=lock["sources"]["linux"]["commit"], config=config_sha,
                                         patch=patch_set if gamepad else PATCH_SHA256, zimage=lb.sha256(zimage)))
    init_id = part3_build.short_id("og-" if gamepad else "ig-" if graphical else "ii-",
                                   dict(kernel=kid, inputs=sources, dtb=lb.sha256(dtb)))
    init = build_init(out / "init", linux, kernel, init_id, graphical=graphical, gamepad=gamepad)
    require(not any(p in init for p in (b"/dev/mem", b"/dev/mmc", b"/dev/i2c")),
            "Input init contains an unexpected direct device path")
    contents = load(CONTENTS)
    _, gzip = initramfs.build(contents, {"/init": init})
    ramdisk = legacy_uimage.build(gzip, "ramdisk")
    cpio_checks, _ = initramfs.check(ramdisk, contents)
    require(all(row["passed"] for row in cpio_checks), f"initramfs check failed: {cpio_checks}")

    path = ROOT / "baremetal/recovery"
    sys.path.insert(0, str(path))
    spec = importlib.util.spec_from_file_location("recovery_build", path / "build.py")
    recovery = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recovery)
    require(recovery.inventory.main([]) == 0, "Recovery inventory stale")
    stage_dir = out / "stage"
    stages, _ = recovery.build_stage(stage_dir, ("L0",))
    stage = stages["L0"]
    image, plan = recovery.compose("L0", (stage_dir / "rcv-L0.bin").read_bytes(), stage, zimage, kid,
                                   name=f"ATM7039S part3 {profile}")
    measurements = linux_artifacts.decompressor_measurements(kernel / "arch/arm/boot/compressed/vmlinux")
    bounds = part3_build.composite_layout(plan, linux_memory_layout.zimage_info(zimage), measurements,
                                          len(gzip), len(dtb) + part3_build.DTB_WINDOW, False)
    require(bounds["result"] == "PASS", f"Placement failed: {bounds}")
    for name, data in {"uImage": image, "ramdisk.img": ramdisk, "uEnv.txt": lb.UENV.read_bytes()}.items():
        (boot / name).write_bytes(data)
    boot_files = {name: dict(size=(boot / name).stat().st_size, sha256=part3_build.fsha(boot / name))
                  for name in part3_build.BOOT_FILES}
    revision = lb.git(ROOT, "rev-parse", "HEAD")
    prefix = "p3-gamepad-" if gamepad else "p3-input-gfx-" if graphical else "p3-input-"
    identity = part3_build.short_id(prefix, dict(files=boot_files, init=init_id, kernel=kid))
    entry = dict(id=profile, built=True, name="OpenOyster controller UI" if gamepad else f"{profile} D-pad diagnostic",
                 purpose=("Exercise OpenOyster and 17 conventional controls in one boot" if gamepad else
                          "Single D-pad and POWER recovery trial on the original RG35XX"),
                 physical_execution="NOT APPROVED", stage_profile="L0", recovery_build=stage["build_id"],
                 stage_sha256=stage["stage"]["sha256"], composite=plan, boot_files=boot_files,
                 init=dict(identity=init_id, sha256=lb.sha256(init), size=len(init), objects={}),
                 kernel=dict(build_identity=kid, zimage_sha256=lb.sha256(zimage), config_sha256=config_sha,
                             source=lock["sources"]["linux"]["commit"], patch_sha256=PATCH_SHA256))
    if gamepad:
        entry["kernel"]["patch_series_sha256"] = patch_set
    manifest = dict(schema_version=1, id="atm7039s-part3-profiles-build", build_identity=identity,
                    repository=dict(revision=revision, dirty=bool(lb.git(ROOT, "status", "--porcelain"))),
                    toolchain={name: lb.tool_identity(name) for name in ("clang", "ld.lld", "dtc", "make")},
                    recovery=dict(build_identity=stage["build_id"],
                                  timeout_ms=part3_build.lock()["recovery"]["confirmation_timeout_ms"]),
                    inputs=sources, profiles=[entry])
    (out / "profiles.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    (out / "layout.json").write_text(json.dumps(dict(composite=plan, memory_plan=bounds), indent=2) + "\n")
    (out / "target-checks.json").write_text(json.dumps(
        dict(config_delta=cfg, dt_delta=dt_diff, dt_warnings=warnings, initramfs_checks=cpio_checks),
        indent=2, sort_keys=True) + "\n")
    (boot / "NOT-APPROVED-FOR-PHYSICAL-EXECUTION.txt").write_text(part3_build.WARNING + "\n")
    if gamepad:
        package_gamepad(out, manifest, entry, original=out / GAMEPAD_ARTIFACT)
    print(f"Packaged {identity} at {revision}.", flush=True)


def package_gamepad(out, manifest, entry, original):
    entries = {f"{GAMEPAD_PROFILE}/boot/{name}": value for name, value in entry["boot_files"].items()}
    with zipfile.ZipFile(original, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in (*entries, "profiles.json", "layout.json"):
            archive.writestr(zipfile.ZipInfo(path), (out / path).read_bytes(),
                             compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(original) as archive:
        require(archive.testzip() is None and json.loads(archive.read("profiles.json")) == manifest,
                "Invalid gamepad archive or manifest")
        for path, expected in entries.items():
            data = archive.read(path)
            require(dict(size=len(data), sha256=lb.sha256(data)) == expected, f"Archive mismatch: {path}")
    request = dict(status="inactive", profile=GAMEPAD_PROFILE, candidate="controller-ui",
                   experiment="PR12-OpenOyster-full-controller", procedure=GAMEPAD_GUIDE,
                   source_revision=manifest["repository"]["revision"], package_build=manifest["build_identity"],
                   recovery_build=entry["recovery_build"], kernel_build=entry["kernel"]["build_identity"],
                   userspace_build=entry["init"]["identity"], artifact_zip_sha256=part3_build.fsha(original),
                   boot_files=entry["boot_files"],
                   limitations=["Use the verified spare Koriki v1.0 card in TF1.",
                                "This trial checks the primary controller wiring and uses the established POWER recovery."])
    (out / "approval-request-l0-gamepad.json").write_text(json.dumps(request, indent=2) + "\n")



def build(reference, out, jobs, graphical=False, gamepad_oracle=None):
    lock = lb.load_lock()
    lc = lb.verify_source(reference, lock)
    require(part3_build.fsha(PATCH) == PATCH_SHA256, "D-pad kernel patch hash changed")
    out.mkdir(parents=True, exist_ok=True)
    require(not any(out.iterdir()), "Choose a fresh or empty output directory")
    marker = out / "BUILD-INCOMPLETE"
    marker.touch()
    env = lb.make_env(lock, "atm7039s-input")
    env["LOCALVERSION"] = "-atm7039s-input"
    print(f"[1/4] Prepare pinned Linux {lc['commit']}", flush=True)
    # Use a private checkout because the legacy and guest profiles use distinct configurations.
    linux = out / "linux-src"
    part3_build.run(["git", "clone", "-q", "--shared", "--no-checkout", reference, linux])
    part3_build.run(["git", "-C", linux, "checkout", "-q", "--detach", lc["commit"]])
    baseline = out / "kernel-base"
    configure(linux, baseline, lb.FRAGMENT, env)
    part3_build.run(["git", "-C", linux, "apply", "--whitespace=nowarn", PATCH])
    if gamepad_oracle:
        part3_build.run(["git", "-C", linux, "apply", "--whitespace=nowarn", GAMEPAD_PATCH])

    print("[2/4] Resolve and build target kernel", flush=True)
    target = out / "kernel-input"
    target_fragment = out / "target.fragment"
    target_fragment.write_text(lb.FRAGMENT.read_text() + (HERE / "l0-input.config").read_text())
    configure(linux, target, target_fragment, env)
    cfg = check_config(baseline / ".config", target / ".config")
    compile_kernel(linux, target, jobs, env)
    print("[3/4] Build generic ARM guest kernel for real evdev", flush=True)
    guest_fragment = out / "guest.fragment"
    guest_fragment.write_text(target_fragment.read_text() + (HERE / "tests/virt.config").read_text())
    guest = out / "kernel-guest"
    configure(linux, guest, guest_fragment, env)
    require("CONFIG_COMPAT_32BIT_TIME" not in enabled_config(guest / ".config"),
            "The ABI regression guest must reproduce the disabled time32 syscall")
    compile_kernel(linux, guest, jobs, env)

    print("[4/4] Assemble, check DT and verify the Part 3 layout", flush=True)
    assemble(out, linux, target, cfg, graphical, gamepad_oracle)
    marker.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--linux", type=Path, default=lb.DEFAULT_SRC, help="Clean pinned Linux source")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1))
    parser.add_argument("--graphical", action="store_true", help="Package L0-INPUT-GFX")
    parser.add_argument("--gamepad-oracle", type=Path,
                        help="Build L0-GAMEPAD using PR #13 computational/gamepad-v1.json")
    args = parser.parse_args()
    try:
        build(args.linux.resolve(), args.out.resolve(), args.jobs, args.graphical, args.gamepad_oracle)
    except (OSError, ValueError, lb.BuildError, part3_build.BuildError) as error:
        parser.exit(1, f"L0-INPUT build failed: {error}\n")


if __name__ == "__main__":
    main()
