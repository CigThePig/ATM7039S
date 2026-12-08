#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Drive the exact packaged controller DT and ARM initrd in generic ARM Linux."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess as sub
import time
import zipfile

from guest import FB, GATE, MACHINE, Guest, display_font, guest_tree, put, screen_text
from build import GAMEPAD_PROFILE, check_gamepad_tree, load, require
import initramfs
import legacy_uimage
import linux_build as lb
import part3_build
from part3_build import BOOT_FILES

BASE = 0xb01b0000
GPIO_PATH = "/gpio@b01b0000"
# Independently specify the visible layout. A test may catch rendering or cap-order errors.
TILES = dict(up=(117, 159), down=(117, 267), left=(42, 213), right=(192, 213),
             a=(530, 213), b=(455, 267), x=(455, 159), y=(380, 213),
             start=(361, 339), select=(207, 339), l1=(51, 98), r1=(521, 98),
             l2=(128, 98), r2=(444, 98), menu=(284, 339),
             **{"volume-up": (247, 98), "volume-down": (324, 98)})
UNTESTED, TESTED, HELD = 0xff394954, 0xff246754, 0xffacefd9
LIGHT, DARK = 0xfff1f5f9, 0xff111923


def pixel(guest, x, y):
    return int(guest.command(f"readl {FB + 4 * (640 * y + x):#x}"), 16)


def wait_for(check, reason, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.055)
    raise ValueError(reason)


def archive_files(path):
    with zipfile.ZipFile(path) as archive:
        require(archive.testzip() is None, "Invalid ZIP")
        manifest = json.loads(archive.read("profiles.json"))
        entry, = manifest["profiles"]
        require(entry["id"] == GAMEPAD_PROFILE, "Unexpected profile")
        files = {name: archive.read(f"{GAMEPAD_PROFILE}/boot/{name}") for name in BOOT_FILES}
    require({name: dict(size=len(data), sha256=lb.sha256(data)) for name, data in files.items()}
            == entry["boot_files"], "Packaged boot file hashes differ")
    ramdisk = legacy_uimage.payload_of(files["ramdisk.img"])
    cpio, _ = initramfs.gunzip_strict(ramdisk)
    binary, = [r["data"] for r in initramfs.parse_cpio(cpio) if r["name"] == "init"]
    require(lb.sha256(binary) == entry["init"]["sha256"], "Wrong packaged ARM init")
    return manifest, entry, files, ramdisk


def project_rows(oracle):
    return {row["control"]: oracle["rows"][row["row"]]["gpio"] for row in oracle["primary"]}


def bank_addr(bank):
    return BASE + 12 * bank


@contextmanager
def boot(args, entry, files, ramdisk, pins, mode, directory):
    directory.mkdir()
    source_dt = directory / "packaged.dtb"
    source_dt.write_bytes(files["kernel.dtb"])
    target_dt = directory / "guest.dtb"
    guest_tree(args.qemu, source_dt, target_dt, args.qemu_data, graphical=True,
               gpio_path=GPIO_PATH)

    if mode == "swapped":
        put(target_dt, "/gpio-keys/button-l1", "linux,code", "x", ["137"])
        put(target_dt, "/gpio-keys/button-r1", "linux,code", "x", ["136"])
    if mode == "inverted":
        put(target_dt, "/gpio-keys/button-menu", "gpios", "x", ["7ffffffe", "10", "0"])
    if mode == "invalid":
        put(target_dt, "/gpio-keys/button-menu", "gpios", "x", ["7ffffffe", "47", "1"])

    fifo = directory / "qtest"
    for suffix in (".in", ".out"):
        os.mkfifo(str(fifo) + suffix)
    root = directory / "packaged.cpio.gz"
    root.write_bytes(ramdisk)
    command = [args.qemu, *MACHINE, "-serial", "stdio", "-monitor", "none",
               "-chardev", f"pipe,path={fifo},id=test", "-qtest", "chardev:test",
               "-qtest-log", "/dev/null", "-kernel", args.kernel,
               "-initrd", root, "-dtb", target_dt,
               "-append", "console=ttyAMA0 loglevel=6 panic=-1 mem=256M"]
    mask = [sum(1 << pin % 32 for pin in pins.values() if pin // 32 == bank) for bank in range(4)]
    idle = [word | 0x80000001 for word in mask]
    out = [word | 0x80000001 for word in mask]
    # Set a mix of preconfigured and unconfigured input bits in every bank.
    ins = [(word & 0x55555555) | 0x401 for word in mask]
    initial = [(GATE, 0x100413be)]
    for bank in range(4):
        initial.extend((bank_addr(bank) + offset, value)
                       for offset, value in zip((0, 4, 8), (out[bank], ins[bank], idle[bank])))
    for address, value in initial:
        command += ["-device", f"loader,addr={address:#x},data={value:#x},data-len=4"]
    if args.qemu_data:
        command += ["-L", args.qemu_data]
    with (directory / "qemu.log").open("wb") as log, sub.Popen(command, stdin=sub.DEVNULL,
                                                               stdout=sub.PIPE, stderr=log) as proc:
        guest = Guest(proc, fifo, directory / "serial.log")
        try:
            guest.wait(f'{GAMEPAD_PROFILE} build {entry["init"]["identity"]}'.encode(), timeout=30)
            yield guest, mask, idle, out, ins
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except sub.TimeoutExpired:
                proc.kill()
                proc.wait()
            guest.close()


def run_forward(args, guest, pins, regs, mode):
    mask, idle, out, ins = regs
    font = display_font()
    drive_words = idle.copy()

    def drive(*controls):
        next_words = idle.copy()
        for name in controls:
            pin = pins[name]
            next_words[pin // 32] &= ~(1 << pin % 32)
        for bank in range(4):
            if drive_words[bank] != next_words[bank]:
                guest.command(f"writel {bank_addr(bank) + 8:#x} {next_words[bank]:#x}")
        drive_words[:] = next_words

    def selected(row):
        return pixel(guest, 27, 111 + row * 83) == 0xff9fe5d8

    def page(name, row):
        guest.wait(f"UI {name} selected={row}".encode(), timeout=8)
        if name == "Home":
            require(selected(row), f"Incorrect highlighted row {row}")
        if name == "Controller":
            require(screen_text(guest, font, 430, 23, len(name), 2, LIGHT) == name, "Controller title missing")

    def color(name):
        return pixel(guest, *TILES[name])

    def wait_tile(name, fill):
        wait_for(lambda: color(name) == fill, f"{name} never changed to {fill:#x}")
        # qtest may see a tile after its fill and before its glyphs.
        time.sleep(0.025)

    def release():
        drive()
        time.sleep(0.1)

    page("Home", 0)
    for bank, allow in enumerate(mask):
        for offset, expected in ((0, out[bank] & ~allow), (4, ins[bank] | allow), (8, idle[bank])):
            observed = int(guest.command(f"readl {bank_addr(bank) + offset:#x}"), 16)
            require(observed == expected, f"Wrong bank {bank}, register +{offset}: {observed:#x} vs {expected:#x}")
    require(int(guest.command(f"readl {GATE:#x}"), 16) == 0x100413be, "GPIO gate changed")

    drive("down")
    page("Home", 1)
    release()
    drive("a")
    page("About this build", 1)
    require(screen_text(guest, font, 27, 109, 16, 3, LIGHT) == "About this build", "About heading differs")
    release()
    drive("b")
    page("Home", 1)
    release()
    drive("up")
    page("Home", 0)
    release()
    drive("a")
    page("Controller", 0)
    release()

    if mode == "swapped":
        drive("l1")
        wait_tile("r1", HELD)
        require(color("l1") == UNTESTED, "Shoulder swap did not produce the expected wrong tile")
        return "L1 GPIO lit only R1"
    if mode == "inverted":
        wait_tile("menu", HELD)
        drive("menu")
        wait_tile("menu", UNTESTED)
        return "Idle Menu reported held, physical low released it"

    for key in pins:
        require(color(key) == UNTESTED, f"{key} not initially untested")
    for key in pins:
        x, y = TILES[key]
        drive(key)
        wait_tile(key, HELD)
        require([k for k in pins if color(k) == HELD] == [key], f"Wrong held control for {key}")
        require(screen_text(guest, font, x + 6, y + 24, 1, 1, DARK) == "1", f"Missing {key} press")
        drive()
        wait_tile(key, TESTED)
        require(screen_text(guest, font, x + 38, y + 24, 1, 1, LIGHT) == "1", f"Missing {key} release")
    wait_for(lambda: screen_text(guest, font, 129, 72, 2, 2, LIGHT) == "17", "Expected 17 verified buttons")

    for first, second in (("up", "right"), ("up", "a"), ("b", "l2"), ("volume-up", "r2")):
        drive(first)
        wait_tile(first, HELD)
        drive(first, second)
        wait_tile(second, HELD)
        require(color(first) == HELD, f"Overlap released {first}")
        require(screen_text(guest, font, 469, 72, 1, 2, LIGHT) == "2", "Held counter did not show 2")
        time.sleep(0.25)
        require(color(first) == color(second) == HELD, "Stable hold did not stay active")
        drive(second)
        wait_tile(first, TESTED)
        require(color(second) == HELD, f"Partial release cleared {second}")
        drive()
        wait_tile(second, TESTED)

    drive("up", "b")
    wait_tile("up", HELD)
    wait_tile("b", HELD)
    release()
    require(color("b") == TESTED, "Short chord should stay in diagnostics")
    time.sleep(args.idle)
    drive("b")
    wait_tile("b", HELD)
    release()
    drive("up", "b")
    page("Home", 0)
    release()
    drive("a")
    page("Controller", 0)
    require(screen_text(guest, font, 129, 72, 2, 2, LIGHT) == "17", "Progress did not survive going Home")
    return dict(controls=len(pins), overlaps=4, idle_seconds=args.idle, direction_masks=True,
                short_chord_stayed=True, long_chord_exited=True, menu_a_b=True)


def run(args):
    oracle = load(args.oracle)
    manifest, entry, files, ramdisk = archive_files(args.zip)
    check_gamepad_tree(args.baseline_dtb.read_bytes(), files["kernel.dtb"], oracle)
    pins = project_rows(oracle)
    results = {}
    for mode in ("positive", "swapped", "inverted", "invalid"):
        with boot(args, entry, files, ramdisk, pins, mode, args.out / mode) as (guest, *regs):
            if mode == "invalid":
                guest.wait(b"Controller unavailable", timeout=8)
                require(int(guest.command(f"readl {bank_addr(2) + 4:#x}"), 16) & (1 << 7) == 0,
                        "An excluded alias was input-enabled")
                results[mode] = "Excluded C7 prevents gpio-keys binding"
            else:
                results[mode] = run_forward(args, guest, pins, regs, mode)
        print(f"{mode}: {results[mode]}", flush=True)
    result = dict(package=manifest["build_identity"], source=manifest["repository"]["revision"],
                  zip_sha256=part3_build.fsha(args.zip), boot_files=entry["boot_files"],
                  scope="Generic ARM Linux, packaged init and GPIO DT with synthetic register/framebuffer RAM",
                  kernel_sha256=part3_build.fsha(args.kernel), trials=results)
    (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("zip", "oracle", "kernel", "baseline-dtb", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--qemu", default="qemu-system-arm")
    parser.add_argument("--qemu-data")
    parser.add_argument("--idle", type=int, default=62)
    options = parser.parse_args()
    options.out.mkdir()
    run(options)
