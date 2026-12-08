#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Check the exact L0-UI initrd in an ARM guest, with independent pixel assertions."""
import argparse
import json
import os
from pathlib import Path
import subprocess as sub
import time

from guest import (ALLOWED, DAT, FB, GATE, INEN, MACHINE, OUTEN, Guest,
                   display_font, guest_tree, screen_text)
from build_ui import PROFILE, row
from build import load, require
import initramfs
import legacy_uimage
import part3_build


def run(args):
    build = args.build.resolve()
    boot = build / PROFILE / "boot"
    manifest = load(build / "profiles.json")
    entry, = manifest["profiles"]
    require(entry["id"] == PROFILE, "Wrong package profile")
    require({n: row((boot / n).read_bytes()) for n in part3_build.BOOT_FILES} == entry["boot_files"],
            "Boot file integrity failure")
    gzip = legacy_uimage.payload_of((boot / "ramdisk.img").read_bytes())
    cpio, _ = initramfs.gunzip_strict(gzip)
    binary, = [r["data"] for r in initramfs.parse_cpio(cpio) if r["name"] == "init"]
    require(row(binary)["sha256"] == entry["init"]["sha256"], "Packaged init digest mismatch")
    checks = build / "ui-guest"
    checks.mkdir()
    tree = checks / "input.dtb"
    guest_tree(args.qemu, boot / "kernel.dtb", tree, args.qemu_data, graphical=True)
    ramdisk = checks / "packaged.cpio.gz"
    ramdisk.write_bytes(gzip)
    pipe = checks / "qt"
    for suffix in (".in", ".out"):
        os.mkfifo(str(pipe) + suffix)
    command = [args.qemu, *MACHINE, "-serial", "stdio", "-monitor", "none",
               "-chardev", f"pipe,path={pipe},id=test", "-qtest", "chardev:test",
               "-qtest-log", "/dev/null", "-kernel", args.kernel.resolve(), "-initrd", ramdisk,
               "-dtb", tree, "-append", "console=ttyAMA0 loglevel=6 panic=-1 mem=256M"]
    idle = ALLOWED | (1 << 26) | 64
    for address, value in ((GATE, 0x100413be), (OUTEN, 0x8001c000 | ALLOWED),
                           (INEN, 0x40), (DAT, idle)):
        command += ["-device", f"loader,addr={address:#x},data={value:#x},data-len=4"]
    if args.qemu_data:
        command += ["-L", args.qemu_data]
    observations = []
    with (checks / "qemu.log").open("wb") as log, sub.Popen(command, stdin=sub.DEVNULL,
                                                           stdout=sub.PIPE, stderr=log) as proc:
        guest = Guest(proc, pipe, checks / "serial.log")
        font = display_font()
        try:
            def page(name, selected, timeout=5):
                guest.wait(f"UI {name} selected={selected}".encode(), timeout=timeout)
                title = screen_text(guest, font, 24, 106, len(name), 3, 0xfff1f5f9)
                require(title == name, f"Expected heading {name!r}, got {title!r}")
                if name == "Home":
                    colors = [int(guest.command(f"readl {FB + (y * 640 + 24) * 4:#x}"), 16)
                              for y in (174, 248)]
                    require(colors[selected] == 0xff93e2b6 and colors[1 - selected] == 0xff263444,
                            f"Wrong highlighted row for selection {selected}: {colors}")
                observations.append(dict(page=name, selected=selected))
                print(f"Verified page {name}, selection {selected}", flush=True)

            def level(bit=None):
                guest.command(f"writel {DAT:#x} {idle if bit is None else idle & ~(1 << bit):#x}")

            def release():
                level()
                time.sleep(0.12)  # allow multiple 20ms GPIO polls

            guest.wait(f'{PROFILE} build {entry["init"]["identity"]}'.encode(), timeout=25)
            page("Home", 0)
            for bit, name, selected in ((25, "Home", 1), (23, "About this build", 1),
                                        (24, "Home", 1), (22, "Home", 0),
                                        (23, "Input status", 0)):
                level(bit)
                page(name, selected)
                release()
            level(25)
            deadline = time.monotonic() + 5
            while screen_text(guest, font, 144, 215, 8, 2, 0xfff1f5f9) != "HELD":
                require(time.monotonic() < deadline, "No HELD pixels for Down")
                time.sleep(0.05)
            release()
            deadline = time.monotonic() + 5
            while screen_text(guest, font, 144, 215, 8, 2, 0xfff1f5f9) != "RELEASED":
                require(time.monotonic() < deadline, "No RELEASED pixels for Down")
                time.sleep(0.05)
            t = time.monotonic()
            time.sleep(62)
            level(24)
            page("Home", 0)
            observations.append(dict(down_held_and_released=True, idle_seconds=int(time.monotonic() - t)))
            release()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except sub.TimeoutExpired:
                proc.kill()
                proc.wait()
            guest.close()
    result = dict(result="PASS", package=manifest["build_identity"], revision=manifest["repository"]["revision"],
                  packaged_init_sha256=entry["init"]["sha256"], guest_kernel_sha256=part3_build.fsha(args.kernel),
                  scope="Generic ARM Linux with real evdev and framebuffer backed by synthetic RAM",
                  observations=observations)
    (checks / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print("PASS: menu, live held state and navigation after 62 seconds idle", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", required=True, type=Path)
    parser.add_argument("--kernel", required=True, type=Path)
    parser.add_argument("--qemu", default="qemu-system-arm")
    parser.add_argument("--qemu-data")
    run(parser.parse_args())
