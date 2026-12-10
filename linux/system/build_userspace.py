#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Build the OpenOyster userspace with the pinned Buildroot release.

    python linux/system/build_userspace.py --out build/userspace [--jobs N]

Produces, under --out:
  br/                      the Buildroot output directory (toolchain, target, images)
  rootfs.tar               the complete target tree (input of the L0-SYSTEM initramfs split)
  devfs.squashfs           the complete target tree as a read-only squashfs for the card
  userspace.json           identity, versions, sizes and the target ABI checks

The Buildroot release tarball is fetched once into build/cache/buildroot and checked against
userspace-lock.json. Buildroot verifies every package source with its own hash files.
An unchanged identity reuses the existing output (Buildroot itself is incremental).
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import time
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LOCK = HERE / "userspace-lock.json"
EXTERNAL = HERE / "buildroot"
OYSTER = HERE / "oyster"
FONT = ROOT / "baremetal/diag/third_party/font8x8/font8x8_basic.h"
CACHE = ROOT / "build/cache/buildroot"


class BuildError(Exception):
    pass


def require(ok, message):
    if not ok:
        raise BuildError(message)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def identity(lock):
    files = sorted(p for d in (EXTERNAL, OYSTER) for p in d.rglob("*") if p.is_file())
    digest = hashlib.sha256()
    digest.update(lock["buildroot"]["sha256"].encode())
    for p in [*files, FONT, LOCK]:
        digest.update(str(p.relative_to(ROOT)).encode() + b"\0" + sha256(p).encode() + b"\0")
    return "us-" + digest.hexdigest()[:13]


def fetch(lock):
    br = lock["buildroot"]
    CACHE.mkdir(parents=True, exist_ok=True)
    tarball = CACHE / Path(br["url"]).name
    if not tarball.exists() or sha256(tarball) != br["sha256"]:
        print(f"  downloading {br['url']}", flush=True)
        partial = tarball.with_suffix(".partial")
        urllib.request.urlretrieve(br["url"], partial)
        require(sha256(partial) == br["sha256"], "Buildroot tarball hash differs from userspace-lock.json")
        partial.rename(tarball)
    source = CACHE / f"buildroot-{br['version']}"
    if not (source / "Makefile").exists():
        with tarfile.open(tarball) as archive:
            archive.extractall(CACHE, filter="tar")
    return source


def make(source, out, env, *targets, log=None):
    cmd = ["make", "-C", str(source), f"O={out}", f"BR2_EXTERNAL={EXTERNAL}", *targets]
    with open(log or os.devnull, "a") as handle:
        process = subprocess.Popen(cmd, env=env, stdout=handle, stderr=subprocess.STDOUT)
        start = time.monotonic()
        while process.poll() is None:
            time.sleep(30)
            stamps = sorted((out / "build").glob("*/.stamp_installed"), key=lambda p: p.stat().st_mtime)
            last = stamps[-1].parent.name if stamps else "toolchain"
            print(f"  buildroot {' '.join(targets) or 'all'}: {int(time.monotonic() - start)} s, "
                  f"{len(stamps)} packages installed, last {last}", flush=True)
    require(process.returncode == 0, f"Buildroot failed; see {log}")


def readelf(path, *args):
    return subprocess.run(["llvm-readelf", *args, str(path)], capture_output=True, text=True).stdout


def abi_checks(target):
    """Every ELF in the target: ARM, EABI5, hard-float, ARMv7, musl loader; nothing beyond NEONv1/VFPv3."""
    rows, problems = [], []
    for path in sorted(target.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        with open(path, "rb") as f:
            if f.read(4) != b"\x7fELF":
                continue
        header = readelf(path, "-h")
        attrs = readelf(path, "-A")
        program = readelf(path, "-l")
        rel = "/" + str(path.relative_to(target))
        interp = re.search(r"Requesting program interpreter: (\S+)]", program)
        flags = re.search(r"Flags:\s+0x([0-9a-fA-F]+)", header)
        flags = int(flags[1], 16) if flags else 0
        # e_flags: EF_ARM_EABIMASK 0xff000000 == EABI version 5; EF_ARM_ABI_FLOAT_HARD 0x400.
        row = dict(path=rel, machine=bool(re.search(r"Machine:\s+ARM\s*$", header, re.M)),
                   eabi5=(flags & 0xFF000000) == 0x05000000, hard_float=bool(flags & 0x400),
                   cpu_arch=(re.search(r"TagName: CPU_arch\s+Description: ([^\n]+)", attrs) or [None, None])[1],
                   fp_arch=(re.search(r"TagName: FP_arch\s+Description: (\S+)", attrs) or [None, None])[1],
                   simd=(re.search(r"TagName: Advanced_SIMD_arch\s+Description: (\S+)", attrs) or [None, None])[1],
                   vfp_args=(re.search(r"TagName: ABI_VFP_args\s+Description: ([^\n]+)", attrs) or [None, None])[1],
                   interpreter=interp[1] if interp else None)
        ok = (row["machine"] and row["eabi5"] and row["hard_float"] and
              row["fp_arch"] in (None, "VFPv1", "VFPv2", "VFPv3", "VFPv3-D16") and row["simd"] in (None, "NEONv1") and
              row["interpreter"] in (None, "/lib/ld-musl-armhf.so.1"))
        if row["cpu_arch"] not in (None,) and not row["cpu_arch"].startswith(("ARM v7", "ARMv7", "v7")):
            ok = False
        if not ok:
            problems.append(row)
        rows.append(row)
    return rows, problems


def build(args):
    lock = json.loads(LOCK.read_text())
    uid = identity(lock)
    out = args.out
    br_out = out / "br"
    out.mkdir(parents=True, exist_ok=True)
    stamp = out / "userspace.json"
    if stamp.exists() and json.loads(stamp.read_text()).get("identity") == uid and not args.force:
        print(f"{uid} unchanged: {stamp}", flush=True)
        return
    print("[1/4] Pinned Buildroot release", flush=True)
    source = fetch(lock)
    env = {**os.environ, "BR2_DL_DIR": str(CACHE / "dl"), "GIT_CEILING_DIRECTORIES": str(CACHE),
           "OYSTER_BUILD_ID": uid, "LC_ALL": "C", "TZ": "UTC", "BR2_JLEVEL": str(args.jobs)}
    env.pop("SOURCE_DATE_EPOCH", None)  # Buildroot sets its own from the release
    print(f"[2/4] Configure {lock['buildroot']['defconfig']} ({uid})", flush=True)
    make(source, br_out, env, lock["buildroot"]["defconfig"], log=out / "buildroot.log")
    config = (br_out / ".config").read_text()
    require(f"# Buildroot {lock['buildroot']['version']} Configuration" in config,
            "Buildroot version string carries local VCS data; check GIT_CEILING_DIRECTORIES")
    # The launcher identity is rebuilt every time: it is a local package.
    for stale in br_out.glob("build/oyster-*"):
        subprocess.run(["rm", "-rf", str(stale)], check=True)
    print("[3/4] Build toolchain, packages and images", flush=True)
    make(source, br_out, env, log=out / "buildroot.log")
    images = br_out / "images"
    tar, squash = images / "rootfs.tar", images / "rootfs.squashfs"
    require(tar.exists() and squash.exists(), "Buildroot did not produce rootfs.tar and rootfs.squashfs")
    for name, path in (("rootfs.tar", tar), ("devfs.squashfs", squash)):
        (out / name).write_bytes(path.read_bytes())
    print("[4/4] Target ABI and content checks", flush=True)
    rows, problems = abi_checks(br_out / "target")
    require(not problems, f"Target ELF files outside the Cortex-A9 hard-float ABI: {problems[:5]}")
    versions = {}
    for pkg in sorted((br_out / "build").iterdir()):
        if (pkg / ".stamp_target_installed").exists() or (pkg / ".stamp_installed").exists():
            versions[pkg.name.rsplit("-", 1)[0] if re.search(r"-[0-9]", pkg.name) else pkg.name] = pkg.name
    gcc = subprocess.run([str(br_out / "host/bin/arm-buildroot-linux-musleabihf-gcc"), "--version"],
                         capture_output=True, text=True).stdout.splitlines()[0]
    manifest = dict(schema_version=1, id="openoyster-userspace", identity=uid,
                    buildroot=lock["buildroot"]["version"], compiler=gcc,
                    defconfig=lock["buildroot"]["defconfig"],
                    outputs={name: dict(size=(out / name).stat().st_size, sha256=sha256(out / name))
                             for name in ("rootfs.tar", "devfs.squashfs")},
                    elf_files=len(rows), abi_problems=problems,
                    abi_summary=sorted({(r["cpu_arch"] or "-", r["fp_arch"] or "-", r["simd"] or "-",
                                         r["vfp_args"] or "-") for r in rows}),
                    packages=sorted(versions.values()))
    stamp.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    print(f"{uid} | rootfs.tar {manifest['outputs']['rootfs.tar']['sha256'][:16]} | "
          f"devfs.squashfs {manifest['outputs']['devfs.squashfs']['sha256'][:16]}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "build/userspace")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    parser.add_argument("--force", action="store_true", help="Rebuild even if the identity is unchanged")
    args = parser.parse_args()
    args.out = args.out.resolve()
    try:
        build(args)
    except (BuildError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Userspace build failed: {error}\n")


if __name__ == "__main__":
    main()
