#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Exercise the packaged ARM /init through GPIO, polled keys and evdev in QEMU virt."""
import argparse
import json
import os
from pathlib import Path
import re
import select
import subprocess as sub
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from build import PROFILE, load, require
import initramfs
import legacy_uimage
import part3_build

# Expectations from the Koriki module rows, independent of the built DT.
KEYS = (("Up", 22, 544), ("Down", 25, 545), ("Left", 24, 546), ("Right", 23, 547))
GATE, OUTEN, INEN, DAT = 0xb01600a0, 0xb01b0018, 0xb01b001c, 0xb01b0020
ALLOWED = sum(1 << bit for _, bit, _ in KEYS)
GPIO = "/gpio@b01b0018"
PAD = "/gpio-keys"
MACHINE = ["-machine", "virt,highmem=off", "-cpu", "cortex-a15", "-m", "2048",
           "-display", "none", "-nodefaults", "-no-reboot"]


def get(dt, path, prop, kind):
    return sub.check_output(["fdtget", "-t", kind, dt, path, prop], text=True).split()


def put(dt, path, prop, kind, values):
    sub.run(["fdtput", "-t", kind, dt, path, prop, *values], check=True)


def create(dt, path):
    sub.run(["fdtput", "-c", dt, path], check=True)


def guest_tree(qemu, src, dest, qemu_data):
    command = [qemu, *MACHINE, "-serial", "null",
               "-machine", f"dumpdtb={dest}"]
    if qemu_data:
        command += ["-L", qemu_data]
    sub.run(command, check=True, stdout=sub.DEVNULL, stderr=sub.PIPE)
    # Keep CPU, interrupt controller, timer, serial and clocks from virt.
    # RAM backing still exists in QEMU above 0x50000000; Linux cannot allocate it.
    put(dest, "/memory@40000000", "reg", "x", ["0", "40000000", "0", "10000000"])
    origins = get(src, "/", "compatible", "s")
    machine = get(dest, "/", "compatible", "s")
    machine += origins
    put(dest, "/", "compatible", "s", machine)
    create(dest, GPIO)
    if "gpio-keys" in sub.check_output(["fdtget", "-l", dest, "/"], text=True).split():
        sub.run(["fdtput", "-r", dest, PAD], check=True)
    create(dest, PAD)
    put(dest, GPIO, "compatible", "s", get(src, GPIO, "compatible", "s"))
    addr1, size1, addr2, size2 = get(src, GPIO, "reg", "x")
    put(dest, GPIO, "reg", "x", ["0", addr1, "0", size1, "0", addr2, "0", size2])
    put(dest, GPIO, "reg-names", "s", get(src, GPIO, "reg-names", "s"))
    put(dest, GPIO, "gpio-controller", "s", [])
    put(dest, GPIO, "#gpio-cells", "x", get(src, GPIO, "#gpio-cells", "x"))
    put(dest, GPIO, "phandle", "x", ["7ffffffe"])
    put(dest, PAD, "compatible", "s", get(src, PAD, "compatible", "s"))
    # fdtget whitespace tokenization is only used for cells and single strings.
    label = sub.check_output(["fdtget", "-t", "s", src, PAD, "label"], text=True).rstrip("\n")
    put(dest, PAD, "label", "s", [label])
    put(dest, PAD, "poll-interval", "x", get(src, PAD, "poll-interval", "x"))
    children = sub.check_output(["fdtget", "-l", src, PAD], text=True).split()
    for node in children:
        path = f"{PAD}/{node}"
        create(dest, path)
        _, pin, flags = get(src, path, "gpios", "x")
        code, = get(src, path, "linux,code", "x")
        put(dest, path, "gpios", "x", ["7ffffffe", pin, flags])
        put(dest, path, "linux,code", "x", [code])
        put(dest, path, "debounce-interval", "x", get(src, path, "debounce-interval", "x"))


class Guest:
    def __init__(self, process, pipe_path, serial_path):
        self.process = process
        self.send = os.open(str(pipe_path) + ".in", os.O_RDWR)
        self.receive = os.open(str(pipe_path) + ".out", os.O_RDWR)
        self.qtest_pending = b""
        self.output = bytearray()
        self.serial_path = serial_path

    def command(self, cmd):
        os.write(self.send, (cmd + "\n").encode())
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if b"\n" not in self.qtest_pending:
                ready, _, _ = select.select([self.receive], [], [], 0.1)
                if ready:
                    self.qtest_pending += os.read(self.receive, 4096)
                if self.process.poll() is not None:
                    raise RuntimeError("QEMU exited before qtest reply")
                continue
            raw, self.qtest_pending = self.qtest_pending.split(b"\n", 1)
            response = raw.decode().strip()
            if response.startswith("OK"):
                return response[2:].strip()
            if not response.startswith("IRQ "):
                raise RuntimeError(f"qtest {cmd}: {response}")
        raise TimeoutError(f"qtest command {cmd}")

    def wait(self, marker, timeout=8):
        start = len(self.output)
        while True:
            chunk = bytes(self.output[start:])
            found = chunk.find(marker)
            if found >= 0:
                end = start + found + len(marker)
                extra = bytes(self.output[end:])
                del self.output[end:]
                self.buffer = extra
                return chunk[:found + len(marker)].decode(errors="replace")
            if not hasattr(self, "buffer"):
                self.buffer = b""
            if self.buffer:
                self.output.extend(self.buffer)
                self.buffer = b""
                continue
            if timeout <= 0:
                raise TimeoutError(f"serial marker {marker!r}, tail {chunk[-300:]!r}")
            began = time.monotonic()
            readable, _, _ = select.select([self.process.stdout], [], [], min(timeout, 0.5))
            if readable:
                data = os.read(self.process.stdout.fileno(), 65536)
                if not data:
                    raise RuntimeError("guest exited")
                self.output.extend(data)
            timeout -= time.monotonic() - began


    def close(self):
        os.close(self.send)
        os.close(self.receive)
        self.serial_path.write_bytes(self.output + getattr(self, "buffer", b""))


def exercise(args):
    out = args.build.resolve()
    require(not (out / "BUILD-INCOMPLETE").exists(), "Input build is incomplete")
    manifest = load(out / "profiles.json")
    entry, = manifest["profiles"]
    require(entry["id"] == PROFILE, "Expected the L0-INPUT profile")
    boot = out / PROFILE / "boot"
    for name in part3_build.BOOT_FILES:
        path = boot / name
        expected = entry["boot_files"][name]
        require(path.stat().st_size == expected["size"] and part3_build.fsha(path) == expected["sha256"],
                f"Manifest mismatch for {name}")
    gzip = legacy_uimage.payload_of((boot / "ramdisk.img").read_bytes())
    cpio, _ = initramfs.gunzip_strict(gzip)
    records = initramfs.parse_cpio(cpio)
    binary, = [item["data"] for item in records if item["name"] == "init"]
    require(part3_build.sha256(binary) == entry["init"]["sha256"], "Packaged /init hash mismatch")

    checks = out / "guest-check"
    checks.mkdir(exist_ok=True)
    tree = checks / "input.dtb"
    guest_tree(args.qemu, boot / "kernel.dtb", tree, args.qemu_data)
    initrd = checks / "packaged.cpio.gz"
    initrd.write_bytes(gzip)

    pipe = checks / "qt"
    fifos = (Path(str(pipe) + ".in"), Path(str(pipe) + ".out"))
    for path in fifos:
        os.mkfifo(path)
    kernel = out / "kernel-guest/arch/arm/boot/zImage"
    command = [args.qemu, *MACHINE, "-serial", "stdio", "-monitor", "none",
               "-chardev", f"pipe,path={pipe},id=test", "-qtest", "chardev:test",
               "-qtest-log", "/dev/null", "-kernel", kernel, "-initrd", initrd, "-dtb", tree,
               "-append", "console=ttyAMA0 loglevel=6 panic=-1 mem=256M"]
    # only the ordinary RAM standing in for GPIO on the virtual machine
    idle = ALLOWED | (1 << 26) | 64
    for address, value in ((GATE, 0x100413be), (OUTEN, 0x8001c000 | ALLOWED),
                           (INEN, 0x40), (DAT, idle)):
        command += ["-device", f"loader,addr={address:#x},data={value:#x},data-len=4"]
    if args.qemu_data:
        command += ["-L", args.qemu_data]
    verified = []
    print("Booting packaged ARM /init. Expect four real evdev press/release pairs.", flush=True)
    try:
        with (checks / "qemu.log").open("wb") as log, sub.Popen(
                command, stdin=sub.DEVNULL, stdout=sub.PIPE, stderr=log) as proc:
            guest = Guest(proc, pipe, checks / "serial.log")
            try:
                guest.wait(f'L0-INPUT build {entry["init"]["identity"]}'.encode(), timeout=20)
                guest.wait(b"RG35XX D-pad registered.")
                start = time.monotonic()
                guest.wait(b"Up:up  Down:up  Left:up  Right:up")
                for direction, bit, code in KEYS:
                    for level, word in ((1, idle & ~(1 << bit)), (0, idle)):
                        guest.command(f"writel {DAT:#x} {word:#x}")
                        # Consume the next update line to prevent a prefix match such as 544/10.
                        guest.wait(f"  {code}/{level}\r".encode(), timeout=4)
                        verified.append([code, level])
                    print(f"  {direction} press and release", flush=True)
                print("  Waiting for the packaged 60-second window to finish", flush=True)
                guest.wait(b"L0-INPUT COMPLETE (window ended)", timeout=68)
                final = guest.wait(b"Leave recovery alone to power off.", timeout=5)
                elapsed = time.monotonic() - start
                require(elapsed >= 58, f"The packaged window ended too soon ({elapsed:.2f} s)")
                for direction, _, _ in KEYS:
                    require(re.search(rf"^{direction} +1 +1 +0 +up\r?$", final, re.MULTILINE),
                            f"Wrong counts or final state for {direction}")
                require("Queue loss notices 0\r" in final and "Directions observed (press and release): 4/4" in final
                        and "Linux PMIC shutdown disabled." in final, f"Unexpected completion: {final!r}")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except sub.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                guest.close()
    finally:
        for path in fifos:
            path.unlink()
    result = dict(result="PASS", scope="Generic ARM Linux and evdev with synthetic GPIO RAM",
                  package=manifest["build_identity"], revision=manifest["repository"]["revision"],
                  packaged_init_sha256=entry["init"]["sha256"], guest_kernel_sha256=part3_build.fsha(kernel),
                  observed_edges=verified, final_keys={direction: "up" for direction, _, _ in KEYS},
                  repeats=0, queue_loss=0)
    (checks / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print("PASS: real evdev edges, all keys released, zero repeats and queue loss.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--qemu", default="qemu-system-arm")
    parser.add_argument("--qemu-data")
    exercise(parser.parse_args())
