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
from build import GRAPHICAL_PROFILE, PROFILE, SCREEN_FONT, load, require
import initramfs
import legacy_uimage
import part3_build

# Expectations from the Koriki module rows, independent of the built DT.
KEYS = (("Up", 22, 544), ("Down", 25, 545), ("Left", 24, 546), ("Right", 23, 547))
GATE, OUTEN, INEN, DAT = 0xb01600a0, 0xb01b0018, 0xb01b001c, 0xb01b0020
ALLOWED = sum(1 << bit for _, bit, _ in KEYS)
GPIO = "/gpio@b01b0018"
PAD = "/gpio-keys"
FB = 0xb0300000
TARGET_FB = "/chosen/framebuffer@fc00000"
# Screen sampling coordinates are the visible tile bounds, in KEYS order.
TILES = ((230, 94), (230, 298), (38, 196), (422, 196))
MACHINE = ["-machine", "virt,highmem=off", "-cpu", "cortex-a15", "-m", "2048",
           "-display", "none", "-nodefaults", "-no-reboot"]


def get(dt, path, prop, kind):
    return sub.check_output(["fdtget", "-t", kind, dt, path, prop], text=True).split()


def put(dt, path, prop, kind, values):
    sub.run(["fdtput", "-t", kind, dt, path, prop, *values], check=True)


def create(dt, path):
    sub.run(["fdtput", "-c", dt, path], check=True)


def guest_tree(qemu, src, dest, qemu_data, graphical=False, swapped=False, gpio_path=GPIO):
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
    create(dest, gpio_path)
    if "gpio-keys" in sub.check_output(["fdtget", "-l", dest, "/"], text=True).split():
        sub.run(["fdtput", "-r", dest, PAD], check=True)
    create(dest, PAD)
    put(dest, gpio_path, "compatible", "s", get(src, gpio_path, "compatible", "s"))
    addr1, size1, addr2, size2 = get(src, gpio_path, "reg", "x")
    put(dest, gpio_path, "reg", "x", ["0", addr1, "0", size1, "0", addr2, "0", size2])
    put(dest, gpio_path, "reg-names", "s", get(src, gpio_path, "reg-names", "s"))
    put(dest, gpio_path, "gpio-controller", "s", [])
    put(dest, gpio_path, "#gpio-cells", "x", get(src, gpio_path, "#gpio-cells", "x"))
    put(dest, gpio_path, "phandle", "x", ["7ffffffe"])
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
        if swapped and code in ("220", "223"):
            code = "223" if code == "220" else "220"
        put(dest, path, "linux,code", "x", [code])
        put(dest, path, "debounce-interval", "x", get(src, path, "debounce-interval", "x"))

    if graphical:
        # Use the target format and geometry with RAM outside the guest's
        # allocatable memory. The guest runs real simplefb and fbdev.
        framebuffer = f"/chosen/framebuffer@{FB:x}"
        put(dest, "/chosen", "#address-cells", "x", ["2"])
        put(dest, "/chosen", "#size-cells", "x", ["2"])
        put(dest, "/chosen", "ranges", "s", [])
        create(dest, framebuffer)
        _, size = get(src, TARGET_FB, "reg", "x")
        put(dest, framebuffer, "reg", "x", ["0", f"{FB:x}", "0", size])
        for prop in ("compatible", "format"):
            put(dest, framebuffer, prop, "s", get(src, TARGET_FB, prop, "s"))
        for prop in ("width", "height", "stride"):
            put(dest, framebuffer, prop, "x", get(src, TARGET_FB, prop, "x"))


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

    def wait(self, marker, timeout=8, kick=None):
        """Wait for marker on the serial console.

        kick (seconds) sends a read-only qtest query after that long without
        console output. QEMU 8.2 TCG occasionally leaves an idle guest asleep
        (pending timers and sdhci-pci completions not delivered) until some
        host-side event wakes its main loop; the query is such an event and
        touches no guest state. It cannot rescue a guest that is genuinely
        hung, and every marker is still required within the same timeout.
        """
        start = len(self.output)
        quiet = time.monotonic()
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
                quiet = time.monotonic()
            elif kick is not None and time.monotonic() - quiet >= kick:
                self.command("endianness")
                self.kicks = getattr(self, "kicks", 0) + 1
                quiet = time.monotonic()
            timeout -= time.monotonic() - began


    def close(self):
        os.close(self.send)
        os.close(self.receive)
        self.serial_path.write_bytes(self.output + getattr(self, "buffer", b""))


def display_font():
    # Decode the shared bitmap font, independently of screen_draw and its mapping.
    source = SCREEN_FONT.read_text()
    rows = re.findall(r"\{ *([0-9a-fA-F, x]+)\}", source)
    require(len(rows) == 128, "Could not decode the 128-glyph bitmap font")
    return {
        tuple(int(byte, 16) for byte in row.split(",") if byte.strip()): chr(code)
        for code, row in enumerate(rows)
        if 32 <= code < 127
    }


def screen_text(guest, font, x, y, length, scale, foreground):
    characters = [[0] * 8 for _ in range(length)]
    for row in range(8):
        address = FB + ((y + row * scale) * 640 + x) * 4
        response = guest.command(f"read {address:#x} {length * 8 * scale * 4}")
        data = bytes.fromhex(response.removeprefix("0x"))
        require(len(data) == length * 8 * scale * 4, "Short framebuffer read")
        for index, glyph in enumerate(characters):
            for col in range(8):
                pos = (index * 8 + col) * scale * 4
                if int.from_bytes(data[pos:pos + 4], "little") == foreground:
                    glyph[row] |= 1 << col
    return "".join(font.get(tuple(glyph), "?") for glyph in characters).rstrip()


def read_tiles(guest, font):
    tiles = {}
    for (direction, _, _), (x, y) in zip(KEYS, TILES):
        color = int(guest.command(f"readl {FB + (y * 640 + x) * 4:#x}"), 16)
        require(color in (0xff263444, 0xff93e2b6), f"Unexpected {direction} tile color {color:#x}")
        ink = 0xff111923 if color == 0xff93e2b6 else 0xfff1f5f9
        tiles[direction] = {
            "label": screen_text(guest, font, x + 12, y + 10, len(direction), 3, ink),
            "state": screen_text(guest, font, x + 12, y + 43, 8, 2, ink),
            "presses": screen_text(guest, font, x + 12, y + 78, 10, 1, ink),
            "releases": screen_text(guest, font, x + 94, y + 78, 10, 1, ink),
            "lit": color == 0xff93e2b6,
        }
    return tiles


def graphical_trial(guest, idle, swapped):
    font = display_font()
    expected = {direction: dict(label=direction, state="RELEASED", presses="0", releases="0", lit=False)
                for direction, _, _ in KEYS}
    observed = []
    held = set()
    last_edge = None

    guest.wait(b"Up:up  Down:up  Left:up  Right:up", timeout=6)
    initial = read_tiles(guest, font)
    require(initial == expected, f"Initial framebuffer mismatch: {initial}")
    if not swapped:
        sequence = [
            ("up tap", "Up", 1), ("up tap release", "Up", 0),
            ("down tap", "Down", 1), ("down tap release", "Down", 0),
            ("left tap", "Left", 1), ("left tap release", "Left", 0),
            ("right tap", "Right", 1), ("right tap release", "Right", 0),
            ("up hold begins", "Up", 1), ("up hold and right overlap", "Right", 1),
            ("up releases while right stays held", "Up", 0), ("all released", "Right", 0),
        ]
    else:
        sequence = [("swap control first C22 press", "Up", 1)]

    for step, direction, value in sequence:
        bit, code = next((bit, code) for key, bit, code in KEYS if key == direction)
        if value:
            held.add(bit)
        else:
            held.remove(bit)
        guest.command(f"writel {DAT:#x} {idle & ~sum(1 << held_bit for held_bit in held):#x}")
        deadline = time.monotonic() + 4
        while True:
            guest.wait(b"\x1b[K", timeout=max(0, deadline - time.monotonic()))
            line = guest.wait(b"\n", timeout=max(0, deadline - time.monotonic()))
            match = re.search(r" (\d+)/(\d+)\r?\n$", line)
            edge = tuple(map(int, match.groups())) if match else None
            if edge is not None and edge != last_edge:
                break
        last_edge = edge
        key = expected[direction]
        count = "presses" if value else "releases"
        key[count] = str(int(key[count]) + 1)
        key.update(state="HELD" if value else "RELEASED", lit=bool(value))
        tiles = read_tiles(guest, font)
        if swapped:
            require(edge == (547, 1) and tiles["Right"]["lit"] and not tiles["Up"]["lit"] and
                    tiles["Right"]["presses"] == "1" and tiles["Up"]["presses"] == "0",
                    f"Wrong swap-control signature: {edge=} {tiles=}")
            require(edge != (code, value) and tiles != expected, "Swapped mapping passed")
            return dict(result="EXPECTED_MISMATCH", step=step, gpio=bit,
                        expected_event=[code, value], observed_event=list(edge),
                        expected_tiles=expected, framebuffer_tiles=tiles)
        require(edge == (code, value) and tiles == expected,
                f"{step}: expected {(code, value)} and {expected}; got {edge} and {tiles}")
        observed.append(dict(step=step, gpio=bit, event=list(edge), framebuffer_tiles=tiles))
        print(f"  {step}: event, tile labels, state and counts verified", flush=True)
        if step == "up hold begins":
            time.sleep(0.6)
            held_tiles = read_tiles(guest, font)
            require(held_tiles == expected, "Hold changed the framebuffer or edge counts")
            observed.append(dict(step="up still held after 600 ms", framebuffer_tiles=held_tiles))

    return dict(initial_tiles=initial, checkpoints=observed), expected, font


def exercise(args, swapped=False):
    out = args.build.resolve()
    require(not (out / "BUILD-INCOMPLETE").exists(), "Input build is incomplete")
    manifest = load(out / "profiles.json")
    entry, = manifest["profiles"]
    profile = GRAPHICAL_PROFILE if args.graphical else PROFILE
    require(entry["id"] == profile, f"Expected the {profile} profile")
    boot = out / profile / "boot"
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

    checks = out / ("guest-swap-check" if swapped else "guest-check")
    checks.mkdir(exist_ok=True)
    tree = checks / "input.dtb"
    guest_tree(args.qemu, boot / "kernel.dtb", tree, args.qemu_data, args.graphical, swapped)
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
                guest.wait(f'{profile} build {entry["init"]["identity"]}'.encode(), timeout=20)
                guest.wait(b"RG35XX D-pad registered.")
                start = time.monotonic()
                if args.graphical:
                    display = graphical_trial(guest, idle, swapped)
                    if swapped:
                        (checks / "result.json").write_text(json.dumps(display, indent=2) + "\n")
                        print("PASS: swapped mapping rejected by event and framebuffer checks", flush=True)
                        return
                    display, expected_tiles, font = display
                    verified = [item["event"] for item in display["checkpoints"] if "event" in item]
                else:
                    guest.wait(b"Up:up  Down:up  Left:up  Right:up")
                    for direction, bit, code in KEYS:
                        for level, word in ((1, idle & ~(1 << bit)), (0, idle)):
                            guest.command(f"writel {DAT:#x} {word:#x}")
                            # Consume the next update line to prevent a prefix match such as 544/10.
                            guest.wait(f"  {code}/{level}\r".encode(), timeout=4)
                            verified.append([code, level])
                        print(f"  {direction} press and release", flush=True)
                print("  Waiting for the packaged 60-second window to finish", flush=True)
                guest.wait(f"{profile} COMPLETE (window ended)".encode(), timeout=68)
                final = guest.wait(b"Leave recovery alone to power off.", timeout=5)
                elapsed = time.monotonic() - start
                require(elapsed >= 58, f"The packaged window ended too soon ({elapsed:.2f} s)")
                for direction, _, _ in KEYS:
                    count = 2 if args.graphical and direction in ("Up", "Right") else 1
                    require(re.search(rf"^{direction} +{count} +{count} +0 +up\r?$", final, re.MULTILINE),
                            f"Wrong counts or final state for {direction}")
                require("Queue loss notices 0\r" in final and "Directions observed (press and release): 4/4" in final
                        and "Linux PMIC shutdown disabled." in final, f"Unexpected completion: {final!r}")
                if args.graphical:
                    display["final_tiles"] = read_tiles(guest, font)
                    display["completion"] = screen_text(guest, font, 24, 412, 15, 2, 0xfff1f5f9)
                    require(display["final_tiles"] == expected_tiles and
                            display["completion"] == "Window complete", "Unexpected completion framebuffer")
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
    if args.graphical:
        result["display"] = display
        result["scope"] += "; real VT, simplefb/fbdev and framebuffer pixels in QEMU RAM"
    (checks / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print("PASS: real evdev edges, all keys released, zero repeats and queue loss.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--qemu", default="qemu-system-arm")
    parser.add_argument("--qemu-data")
    parser.add_argument("--graphical", action="store_true", help="Check framebuffer and swapped-map control")
    args = parser.parse_args()
    exercise(args)
    if args.graphical:
        exercise(args, swapped=True)
