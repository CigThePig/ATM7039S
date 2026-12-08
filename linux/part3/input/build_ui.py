#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Swap only /init in the pinned, physically tested graphical D-pad package."""
import argparse
import json
from pathlib import Path
import subprocess
import zipfile

from build import CONTENTS, GRAPHICAL_PROFILE, HERE, ROOT, SCREEN_FONT, load, require
import initramfs
import legacy_uimage
import linux_build as lb
import part3_build

PROFILE = "L0-UI"
ARTIFACT = "ATM7039S-L0-UI.zip"
GUIDE = "baremetal/recovery/L0-UI-PHYSICAL-TEST-GUIDE.md"


def row(data):
    return dict(sha256=lb.sha256(data), size=len(data))


def build_ui(args):
    require(not args.out.exists(), "Choose a fresh output directory")
    require(lb.git(args.linux, "rev-parse", "HEAD") == lb.load_lock()["sources"]["linux"]["commit"],
            "Expected the pinned Linux 6.12 source")
    request = load(ROOT / "baremetal/recovery/approval-request-l0-input-gfx.json")
    require(part3_build.fsha(args.base) == request["artifact_zip_sha256"], "Baseline ZIP hash mismatch")
    with zipfile.ZipFile(args.base) as archive:
        manifest = json.loads(archive.read("profiles.json"))
        layout = json.loads(archive.read("layout.json"))
        files = {n: archive.read(f"{GRAPHICAL_PROFILE}/boot/{n}") for n in part3_build.BOOT_FILES}
    require({n: row(data) for n, data in files.items()} == request["boot_files"],
            "Baseline boot files do not match the pinned physical candidate")
    require(manifest["build_identity"] == request["package_build"] and
            manifest["repository"]["revision"] == request["source_revision"],
            "Baseline manifest identity mismatch")

    inputs = [CONTENTS, SCREEN_FONT, ROOT / "linux/build-lock.json",
              *(HERE / n for n in ("build_ui.py", "init.c", "input_events.h", "dpad_screen.h",
                                   "interactive.h")),
              *sorted((HERE / "nolibc-compat").rglob("*.h"))]
    sources = {part3_build.rel(p): part3_build.fsha(p) for p in inputs}
    init_id = part3_build.short_id("ui-", sources)
    revision = lb.git(ROOT, "rev-parse", "HEAD")
    dirty = bool(lb.git(ROOT, "status", "--porcelain"))
    args.out.mkdir(parents=True)
    binary = args.out / "init"
    command = ["clang", *lb.load_lock()["init_cflags"], f'-DATM_BUILD_ID="{init_id}"',
               "-DATM_GRAPHICAL", "-DATM_INTERACTIVE",
               "-isystem", args.linux / "tools/include/nolibc", "-isystem", args.headers,
               "-isystem", HERE / "nolibc-compat", "-o", binary, HERE / "init.c"]
    subprocess.run(command, check=True)
    data = binary.read_bytes()
    require(b"/dev/mem" not in data and b"/dev/mmc" not in data and b"/dev/i2c" not in data,
            "Unexpected device path in UI init")
    contents = load(CONTENTS)
    _, gzip = initramfs.build(contents, {"/init": data})
    # The new ramdisk must fit entirely inside the already verified baseline region.
    require(len(gzip) <= len(legacy_uimage.payload_of(files["ramdisk.img"])),
            "UI initrd exceeds the verified graphical baseline region")
    files["ramdisk.img"] = legacy_uimage.build(gzip, "ramdisk")
    checks, _ = initramfs.check(files["ramdisk.img"], contents)
    require(all(c["passed"] for c in checks), f"Invalid ramdisk: {checks}")
    entry, = manifest["profiles"]
    entry.update(id=PROFILE, name="OpenOyster interactive prototype",
                 purpose="Verify persistent D-pad menu navigation and return to recovery",
                 boot_files={n: row(data) for n, data in files.items()},
                 init={**row(data), "identity": init_id, "objects": {}})
    package = part3_build.short_id("p3-ui-", dict(files=entry["boot_files"], init=init_id))
    manifest.update(build_identity=package, repository=dict(revision=revision, dirty=dirty),
                    reuse=dict(source_revision=request["source_revision"], package=request["package_build"],
                               artifact_zip_sha256=request["artifact_zip_sha256"],
                               identical_files=["uImage", "kernel.dtb", "uEnv.txt"]),
                    ui_inputs=sources, ui_toolchain=lb.tool_identity("clang"))
    boot = args.out / PROFILE / "boot"
    boot.mkdir(parents=True)
    for n, data in files.items():
        (boot / n).write_bytes(data)
    (args.out / "profiles.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    layout["memory_plan"]["initrd_fits_baseline"] = True
    (args.out / "layout.json").write_text(json.dumps(layout, indent=2) + "\n")
    print(f"{package} ({init_id}, source {revision}, dirty={dirty})", flush=True)
    print(f"New compressed initrd: {len(gzip)} bytes, within verified baseline region", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("base", "linux", "headers", "out"):
        parser.add_argument("--" + option, type=lambda p: Path(p).resolve(), required=True)
    build_ui(parser.parse_args())
