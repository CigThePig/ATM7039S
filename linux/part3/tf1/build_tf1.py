#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Build the one-shot read-only TF1 boot ZIP and verify the shipped boot files."""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent / "input"))
from build import (BASE_TREE, compile_kernel, compile_tree, configure, enabled_config,
                   fdt, initramfs, lb, legacy_uimage, linux_artifacts, linux_memory_layout,
                   load, part3_build, require)

PROFILE = "L0-TF1"
PACKAGE = "ATM7039S-L0-TF1.zip"
GUIDE = "baremetal/recovery/L0-TF1-PHYSICAL-TEST-GUIDE.md"
DRIVER = "atm7039s-tf1-test"
FORBIDDEN = (
    "BLOCK", "MMC", "DMADEVICES", "DEVMEM", "DEVKMEM", "DEVPORT",
    "DEVTMPFS", "DEVTMPFS_MOUNT", "MODULES", "BINFMT_SCRIPT", "NET", "MTD",
    "USB_SUPPORT", "I2C", "POWER_RESET", "CLK_OWL_S500", "OWL_PM_DOMAINS",
)
DT_PATH = "/soc/tf1-test@b0238000"
REG = [0xb0238000, 0x38, 0xb0260100, 0x50, 0xb0160004, 4, 0xb0160058, 4,
       0xb01600a0, 0x0c, 0xb01b004c, 0x20, 0xb01b0100, 4]
INIT_FILES = {
    "entries": [
        dict(path="/dev", type="dir", mode="0755"),
        dict(path="/dev/console", type="char", mode="0600", major=5, minor=1),
        dict(path="/init", type="file", mode="0755", elf=True,
             must_contain=["ATM7039S-USERSPACE-OK", "TF1 RESULT"]),
    ]
}


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def row(data):
    return dict(size=len(data), sha256=lb.sha256(data))


def recovery_image(baseline, zimage, kernel_id):
    path = ROOT / "baremetal/recovery"
    sys.path.insert(0, str(path))
    spec = importlib.util.spec_from_file_location("tf1_recovery_build", path / "build.py")
    recovery = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recovery)
    request = load(path / "approval-request-l0-input-gfx.json")
    require(part3_build.fsha(baseline) == request["artifact_zip_sha256"],
            "Expected the exact physically tested L0-INPUT-GFX ZIP")
    with zipfile.ZipFile(baseline) as archive:
        manifest = json.loads(archive.read("profiles.json"))
        old = archive.read("L0-INPUT-GFX/boot/uImage")
    entry, = manifest["profiles"]
    record = entry["composite"]
    require(row(old) == request["boot_files"]["uImage"] and
            entry["recovery_build"] == request["recovery_build"], "Recovery baseline mismatch")
    body = legacy_uimage.payload_of(old)
    stage = body[:record["stage_size"]]
    off = int(record["descriptor"]["address"], 16) - recovery.LOAD
    end = off + recovery.DESC_SIZE
    require(lb.sha256(stage) == record["stage_sha256_patched"], "Baseline stage hash mismatch")
    image, plan = recovery.compose("L0", stage, {"desc_address": recovery.LOAD + off},
                                   zimage, kernel_id, name="ATM7039S L0-TF1")
    new_body = legacy_uimage.payload_of(image)
    require(new_body[:off] == stage[:off] and new_body[end:len(stage)] == stage[end:],
            "Unexpected executable recovery-stage change")
    return image, plan, request


def prepare_source(ref, out, oracle):
    lock = lb.load_lock()
    pinned = lb.verify_source(ref, lock)["commit"]
    source = out / "linux-src"
    part3_build.run(["git", "clone", "-q", "--shared", "--no-checkout", ref, source])
    part3_build.run(["git", "-C", source, "checkout", "-q", "--detach", pinned])
    misc = source / "drivers/misc"
    (misc / f"{DRIVER}.c").write_bytes((HERE / "tf1-test.c").read_bytes())
    (misc / "tf1-oracle.h").write_text(
        f'#define TF1_LBA {oracle["lba"]}u\n#define TF1_SECTOR_BYTES {oracle["size"]}u\n'
        "static const u8 tf1_expected_sha256[] = {" +
        ", ".join(f"0x{v:02x}" for v in bytes.fromhex(oracle["sha256"])) + "};\n")
    with (misc / "Kconfig").open("a") as stream:
        stream.write('\nconfig ATM7039S_TF1_TEST\n\tbool "ATM7039S TF1 read-only diagnostic"\n'
                     '\tdepends on ARCH_ACTIONS && OF && HAS_DMA\n\tselect CRYPTO_LIB_SHA256\n')
    with (misc / "Makefile").open("a") as stream:
        stream.write(f"\nobj-$(CONFIG_ATM7039S_TF1_TEST) += {DRIVER}.o\n")
    return source, pinned


def check_package(archive_path, source, kernel, base_dtb, oracle):
    with zipfile.ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read("profiles.json"))
        entry, = manifest["profiles"]
        files = {name: archive.read(f"{PROFILE}/boot/{name}") for name in lb.BOOT_FILES}
    require(entry["boot_files"] == {name: row(blob) for name, blob in files.items()},
            "Boot file hashes differ from the ZIP manifest")
    image = legacy_uimage.payload_of(files["uImage"])
    kernel_image = image[int(entry["composite"]["payload"]["offset"], 16):]
    require(kernel_image == (kernel / "arch/arm/boot/zImage").read_bytes(),
            "The ZIP does not contain the checked linked kernel")
    extracted = kernel / "zip-kernel.config"
    extracted.write_bytes(subprocess.check_output([source / "scripts/extract-ikconfig", kernel / "arch/arm/boot/zImage"]))
    cfg = enabled_config(extracted)
    require("CONFIG_ATM7039S_TF1_TEST" in cfg and "CONFIG_CRYPTO_LIB_SHA256" in cfg and
            not any(f"CONFIG_{symbol}" in cfg for symbol in FORBIDDEN),
            "Packaged kernel does not have the required restricted config")
    nm = subprocess.check_output(["llvm-nm", kernel / "vmlinux"], text=True)
    require(" tf1_probe\n" in nm and " tf1_irq\n" in nm and
            all(f" {symbol}\n" not in nm for symbol in ("mmc_add_host", "register_blkdev", "write_mem")),
            "Unexpected linked storage or memory interface")
    require(bytes.fromhex(oracle["sha256"]) in (kernel / "vmlinux").read_bytes(),
            "Pinned digest is absent from the linked kernel")

    dt = files["kernel.dtb"]
    require(not fdt.validate(dt), "Packaged DT failed structural validation")
    tree = fdt.parse(dt)
    diff = fdt.semantic_diff(fdt.parse(base_dtb), tree)
    require({(r["change"], r["path"]) for r in diff} ==
            {("property-changed", "/:model"), ("node-added", DT_PATH)}, "Unexpected packaged DT delta")
    node = tree.nodes[DT_PATH]
    require(set(node) == {"compatible", "reg", "reg-names", "interrupts"} and
            fdt.strings(node["compatible"]) == ["anbernic,rg35xx-atm7039s-tf1-test"] and
            fdt.cells(node["reg"]) == REG and fdt.cells(node["interrupts"]) == [0, 44, 4] and
            fdt.strings(node["reg-names"]) ==
            ["sd2", "dma0", "devpll", "sd2clk", "gates-reset", "pads", "power-status"],
            "Packaged TF1 DT resources differ from the reviewed map")
    checks, _ = initramfs.check(files["ramdisk.img"], INIT_FILES)
    require(all(check["passed"] for check in checks), f"Invalid packaged initramfs: {checks}")
    require(files["uEnv.txt"] == lb.UENV.read_bytes(), "The ZIP changes the stock boot route")
    return dict(forbidden_config_absent=FORBIDDEN, dt_delta=diff, initramfs=checks,
                kernel_config=row(extracted.read_bytes()), recovery_stage_bytes_checked=True)


def build(args):
    require(not args.out.exists(), "Choose a fresh output directory")
    args.out.mkdir(parents=True)
    marker = args.out / "BUILD-INCOMPLETE"
    marker.touch()
    oracle = load(HERE / "oracle.json")
    source_inputs = [*lb.IDENTITY_INPUTS, BASE_TREE, *(HERE / n for n in
                     ("atm7039s-rg35xx-l0-tf1.dts", "build_tf1.py", "init.c", "oracle.json", "tf1-test.c"))]
    inputs = {part3_build.rel(p): part3_build.fsha(p) for p in source_inputs}
    revision = lb.git(ROOT, "rev-parse", "HEAD")
    dirty = bool(lb.git(ROOT, "status", "--porcelain"))
    identity = part3_build.short_id("tf1-", inputs)

    print("[1/4] Prepare pinned Linux and TF1 configuration", flush=True)
    source, pinned = prepare_source(args.linux, args.out, oracle)
    fragment = args.out / "target.config"
    fragment.write_text(lb.FRAGMENT.read_text() + "\nCONFIG_ATM7039S_TF1_TEST=y\n" +
                        "".join(f"# CONFIG_{symbol} is not set\n" for symbol in
                                ("DEVMEM", "STRICT_DEVMEM", "DEVTMPFS", "DEVTMPFS_MOUNT", "BINFMT_SCRIPT")))
    env = lb.make_env(lb.load_lock(), identity)
    env["LOCALVERSION"] = "-atm7039s-tf1"
    kernel = args.out / "kernel"
    configure(source, kernel, fragment, env)
    print("[2/4] Compile the target kernel", flush=True)
    compile_kernel(source, kernel, args.jobs, env)
    require(linux_artifacts.inspect(kernel)["result"] == "PASS", "ARM artifact inspection failed")
    zimage = (kernel / "arch/arm/boot/zImage").read_bytes()
    kernel_id = part3_build.short_id("ktf1-", row(zimage))
    init_id = part3_build.short_id("itf1-", inputs)

    print("[3/4] Compose with the pinned L0 recovery stage", flush=True)
    elf = args.out / "init"
    subprocess.run(["clang", *lb.load_lock()["init_cflags"], f'-DATM_BUILD_ID="{init_id}"',
                    "-isystem", source / "tools/include/nolibc", "-isystem", kernel / "usr/include",
                    "-isystem", HERE.parent / "input/nolibc-compat", "-o", elf, HERE / "init.c"], check=True)
    binary = elf.read_bytes()
    _, gzip = initramfs.build(INIT_FILES, {"/init": binary})
    dtb, _ = compile_tree(HERE / "atm7039s-rg35xx-l0-tf1.dts", args.out / "kernel.dtb")
    base_dtb, _ = compile_tree(BASE_TREE, args.out / "baseline.dtb")
    image, plan, baseline = recovery_image(args.baseline, zimage, kernel_id)
    bounds = part3_build.composite_layout(plan, linux_memory_layout.zimage_info(zimage),
                linux_artifacts.decompressor_measurements(kernel / "arch/arm/boot/compressed/vmlinux"),
                len(gzip), len(dtb) + part3_build.DTB_WINDOW, False)
    require(bounds["result"] == "PASS", f"Boot placement failed: {bounds}")

    files = dict(uImage=image, **{"kernel.dtb": dtb, "ramdisk.img": legacy_uimage.build(gzip, "ramdisk"),
                                  "uEnv.txt": lb.UENV.read_bytes()})
    boot_files = {name: row(blob) for name, blob in files.items()}
    package_id = part3_build.short_id("p3-tf1-", dict(files=boot_files, source=revision))
    recovery = baseline["recovery_build"]
    entry = dict(id=PROFILE, built=True, name="TF1 read-only SD2/DMA0",
                 purpose="One SDHC/SDXC discovery, SCR and fixed-sector digest", stage_profile="L0",
                 recovery_build=recovery, composite=plan, boot_files=boot_files,
                 init=dict(**row(binary), identity=init_id, objects={}),
                 kernel=dict(build_identity=kernel_id, source=pinned, **row(zimage)))
    manifest = dict(schema_version=1, id="atm7039s-part3-profiles-build", build_identity=package_id,
                    repository=dict(revision=revision, dirty=dirty), profiles=[entry], inputs=inputs,
                    recovery=dict(build_identity=recovery, timeout_ms=part3_build.lock()["recovery"]["confirmation_timeout_ms"]),
                    recovery_zip_sha256=baseline["artifact_zip_sha256"], oracle=oracle,
                    toolchain={name: lb.tool_identity(name) for name in ("clang", "ld.lld", "dtc", "make")})
    print("[4/4] Check the archive, linked kernel, DT and initramfs", flush=True)
    archive_path = args.out / PACKAGE
    with zipfile.ZipFile(archive_path, "w") as archive:
        for name, blob in files.items():
            archive.writestr(f"{PROFILE}/boot/{name}", blob)
        archive.writestr("profiles.json", json.dumps(manifest, sort_keys=True, indent=2))
        archive.writestr("layout.json", json.dumps(dict(composite=plan, memory_plan=bounds), indent=2))
    checks = check_package(archive_path, source, kernel, base_dtb, oracle)
    write_json(args.out / "target-checks.json", checks)
    write_json(args.out / "approval-request-l0-tf1.json",
               dict(status="inactive", profile=PROFILE, candidate="tf1-read-only",
                    experiment="PR12-L0-TF1-SD2-read-only", procedure=GUIDE,
                    artifact_zip_sha256=part3_build.fsha(archive_path), package_build=package_id,
                    recovery_build=recovery, kernel_build=kernel_id, userspace_build=init_id,
                    source_revision=revision, boot_files=boot_files,
                    limitations=["One boot on the verified spare Koriki v1.0 card in TF1.",
                                 "The handheld issues SD discovery, one SCR read and one fixed-LBA read.",
                                 "Use the established POWER-to-recovery procedure."]))
    marker.unlink()
    print(f"{package_id} | {part3_build.fsha(archive_path)} | {archive_path}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--linux", type=Path, default=lb.DEFAULT_SRC)
    parser.add_argument("--baseline", type=Path, required=True, help="Pinned physically tested graphical ZIP")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    for field in ("linux", "baseline", "out"):
        setattr(args, field, getattr(args, field).resolve())
    build(args)
