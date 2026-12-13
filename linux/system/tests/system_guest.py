#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Drive the packaged L0-SYSTEM in generic ARM Linux (QEMU virt). Nothing here is physical.

The packaged ramdisk (Buildroot userspace, oyster launcher, hardware suite) and the packaged
22-row controller tree run on a generic guest kernel built from the same patched sources with
the same L0-SYSTEM fragment. Controls are synthetic GPIO levels written through qtest. The
native ATM7039S CMU, DMA, SD2, I2C1, PWM, TSENSOR and display hardware does not exist here.
The card is QEMU's SDHCI SD card on the generic block layer, the same partition, FAT32, ext4,
squashfs and loop code the target uses. QEMU presents a writable card: the native host's
read-only enforcement cannot be emulated, so oyster-storage's block-layer read-only setting
(BLKROSET) stands in for it and is reported as such.

Trials (each on a fresh copy of a generated 256 MiB card, attached WITHOUT snapshot so any
write would reach the image file):

  card        p1 FAT32 with the package boot files, the card tree (devfs.squashfs, sample
              application), a synthetic Koriki-style root image (ext4 file boot/batocera) and a
              self-test manifest; p2 swap signature; p3 ext4 marked needs_recovery (a journal
              replay or any write would change it). Navigates every launcher page, runs the
              read-only negative controls, reference verification, read benchmark, the card's
              sample application, a deliberately unsafe mount (must be refused), the hardware
              suite (L1+R1 return) and memory reports. The image hash must be unchanged.
  corrupted   the same card with one byte of kernel.dtb changed: verification must FAIL.
  nocard      no card: the launcher and storage overview still work.
  switchroot  with explicit experimental cmdline opt-in and card marker, boot the squashfs.
  rootblocked without the cmdline opt-in, a card marker leaves the initramfs active.
  rootbroken  with the opt-in but no squashfs, staging fails and the initramfs stays usable.
  media       (L0-MEDIA) the card plus a card program that runs the packaged oyster-media audio
              checks with aplay/amixer on an emulated ES1370 PCI card (QEMU records its output to a
              WAV file, analysed here: tones, frequencies, level, durations), an SDL 1.2 game through
              oyster-padkeys and uinput on the guest framebuffer, and the page-flip test against a
              single-buffered framebuffer (must refuse). The ATM7039S I2S/PMIC audio path, amplifier
              and page flipping are not emulated.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sub
import sys
import time
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PART3 = ROOT / "linux/part3"
for p in (PART3 / "input/tests", PART3 / "bench/tests", PART3 / "bench", PART3 / "input", ROOT / "tools"):
    sys.path.insert(0, str(p))
from guest import MACHINE, Guest, guest_tree  # noqa: E402
from gamepad_guest import bank_addr  # noqa: E402
from bench_guest import GPIO_PATH, wiring  # noqa: E402
from build_bench import KEYS_PATH, POLL_PROPERTY  # noqa: E402
from guest import GATE  # noqa: E402
from build import load, require  # noqa: E402
import initramfs  # noqa: E402
import legacy_uimage  # noqa: E402
import linux_build as lb  # noqa: E402

PROFILE = "L0-SYSTEM"
BOOT_FILES = ("uImage", "ramdisk.img", "kernel.dtb", "uEnv.txt")
CARD_MIB = 256
P1_MIB, P2_MIB, P3_MIB = 160, 16, 64
HOME = ("Applications", "Files and storage", "System monitor", "Brightness", "Hardware diagnostics",
        "System information", "Exit and recovery")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(*cmd, **kw):
    return sub.run([str(c) for c in cmd], check=True, capture_output=True, text=True, **kw)


# ----------------------------------------------------------------------------------------- card
def ext4_image(path, mib, tree, label):
    run("mke2fs", "-q", "-F", "-t", "ext4", "-b", "1024", "-L", label, "-U", "6f797374-6572-4f79-8374-657200000001",
        "-E", "root_owner=0:0,hash_seed=6f797374-6572-4f79-8374-657200000002", "-d", tree, path, f"{mib}M",
        env={**os.environ, "E2FSPROGS_FAKE_TIME": "1731881708"})


MEDIA_CONTROL = """#!/bin/sh
# Generic-emulation media control (never on the handheld): ES1370 card, guest framebuffer.
export OYSTER_MEDIA_CARD=$(cat /proc/asound/card0/id)
# musl sleeps through the time32 syscalls when the value fits (CONFIG_COMPAT_32BIT_TIME).
grep -q ENS1370 /proc/asound/cards || exit 1
t0=$(cut -d' ' -f1 /proc/uptime | tr -d .); sleep 2; t1=$(cut -d' ' -f1 /proc/uptime | tr -d .)
echo "MEDIACTL sleep 2 took $((t1 - t0))0 ms"
oyster-media audio speaker
echo "MEDIACTL audio rc $?"
m() { echo "MEDIACTL $*"; echo "MEDIACTL $*" > /dev/kmsg; }
oyster-fbflip /dev/fb0 30 | while read -r line; do m "$line"; done
echo "MEDIACTL DONE"
"""


MEDIA_GAME = """#!/bin/sh
export OYSTER_MEDIA_CARD=$(cat /proc/asound/card0/id) OYSTER_FB=/dev/fb0
oyster-media game ltris > /tmp/game.log 2>&1 &
game=$!
for i in 1 2 3 4 5; do
	sleep 1
	if pidof ltris >/dev/null && grep -q "OpenOyster pad keyboard" /proc/bus/input/devices &&
	   grep -q "PADKEYS ready" /tmp/game.log; then
		echo "MEDIACTL game alive with padkeys" > /dev/kmsg
		break
	fi
done
wait "$game"
"""

MEDIA_CLEAN = """#!/bin/sh
left=$(pidof ltris oyster-padkeys oyster-media)
if [ -n "$left" ]; then
	for pid in $left; do
		[ ! -r "/proc/$pid/stat" ] || echo "MEDIACTL residual: $(cut -d' ' -f1-8 "/proc/$pid/stat")"
	done
	echo "MEDIACTL stale process IDs: $left"
	exit 1
fi
if grep -q "OpenOyster pad keyboard" /proc/bus/input/devices; then
	echo "MEDIACTL stale virtual keyboard"
	exit 1
fi
for f in /tmp/oyster-timeout.pid /tmp/oyster-cancel.pid; do
	[ -f "$f" ] || continue
	pid=$(cat "$f")
	if [ -r "/proc/$pid/stat" ]; then
		echo "MEDIACTL stale descendant $pid"
		exit 1
	fi
done
echo "MEDIACTL no residual processes or keyboard"
"""

MEDIA_TIMEOUT = """#!/bin/sh
(sh -c 'trap "" TERM; exec sleep 90') &
echo "$!" > "/tmp/oyster-$1.pid"
echo "MEDIACTL $1 app alive" > /dev/kmsg
exec >/dev/null 2>&1
exec sleep 90
"""


def make_card(work, archive, corrupt=False, switch_root=False, root_broken=False, media=False):
    """MBR card: p1 FAT32 (boot + openoyster), p2 swap signature, p3 ext4 with needs_recovery set."""
    work.mkdir(parents=True)
    p1 = work / "p1"
    (p1 / "boot").mkdir(parents=True)
    with zipfile.ZipFile(archive) as z:
        for name in BOOT_FILES:
            (p1 / name).write_bytes(z.read(f"{PROFILE}/boot/{name}"))
        for info in z.infolist():
            prefix = f"{PROFILE}/card/"
            if info.filename.startswith(prefix) and not info.is_dir():
                target = p1 / info.filename[len(prefix):]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(info))
    if corrupt:
        data = bytearray((p1 / "kernel.dtb").read_bytes())
        data[-1] ^= 1
        (p1 / "kernel.dtb").write_bytes(bytes(data))
    if switch_root:
        (p1 / "openoyster/switch-root").write_bytes(b"")
    if root_broken:
        (p1 / "openoyster/devfs.squashfs").unlink()
    # A Koriki-style root image: ext4 as a file on the FAT partition, read through a read-only loop.
    rootfs = work / "rootfs-tree"
    (rootfs / "etc").mkdir(parents=True)
    (rootfs / "etc/oyster-sample.txt").write_text("synthetic root image file\n")
    ext4_image(p1 / "boot/batocera", 8, rootfs, "rootfs")
    share = work / "share-tree"
    (share / "data").mkdir(parents=True)
    (share / "data/sample.bin").write_bytes(hashlib.sha256(b"oyster share").digest() * 4096)
    p3 = work / "p3.img"
    ext4_image(p3, P3_MIB, share, "share")
    run("debugfs", "-w", "-R", "feature needs_recovery", p3)
    require("needs_recovery" in run("dumpe2fs", "-h", p3).stdout, "needs_recovery flag not set")
    # Self-test manifest (positive control) over all three filesystems, and a deliberately unsafe app.
    lines = []
    for rel in ("uImage", "kernel.dtb", "openoyster/README.txt"):
        data = (p1 / rel).read_bytes()  # after corruption: the self-test manifest describes the card as made
        lines.append(f"{hashlib.sha256(data).hexdigest()} {len(data)} mmcblk0p1/{rel}")
    sample = (rootfs / "etc/oyster-sample.txt").read_bytes()
    lines.append(f"{hashlib.sha256(sample).hexdigest()} {len(sample)} koriki-rootfs/etc/oyster-sample.txt")
    blob = (share / "data/sample.bin").read_bytes()
    lines.append(f"{hashlib.sha256(blob).hexdigest()} {len(blob)} mmcblk0p3/data/sample.bin")
    (p1 / "openoyster/selftest.sha256").write_text("\n".join(lines) + "\n")
    control = p1 / "openoyster/apps/control"
    control.mkdir(parents=True)
    (control / "unsafe.app").write_text("name=Unsafe mount control\nexec=unsafe.sh\nmode=text\ntimeout=20\n"
                                        "about=Test card only: mounts without ro/noload; must be refused\n")
    (control / "unsafe.sh").write_text(
        "#!/bin/sh\nmkdir -p /tmp/unsafe\n"
        "if mount -t ext4 -o rw /dev/mmcblk0p3 /tmp/unsafe; then echo CONTROL MOUNTED-RW; umount /tmp/unsafe; fi\n"
        "if mount -t ext4 /dev/mmcblk0p3 /tmp/unsafe; then echo CONTROL MOUNTED-REPLAY; umount /tmp/unsafe; fi\n"
        "if dd if=/dev/zero of=/dev/mmcblk0p3 bs=512 count=1 seek=100 2>/dev/null; then echo CONTROL WROTE; fi\n"
        "echo CONTROL DONE\n")
    if media:
        folder = p1 / "openoyster/apps/media"
        folder.mkdir(parents=True)
        (folder / "media.app").write_text("name=Media control (generic card)\nexec=media.sh\nmode=text\ntimeout=240\n"
                                          "about=Test card only: oyster-media on the emulated ES1370\n")
        (folder / "media.sh").write_text(MEDIA_CONTROL)
        for index, title, command, mode, seconds in (
            ("n", "Graphical lifecycle control", "game.sh", "graphical", 45),
            ("o", "Media cleanup control", "clean.sh", "text", 5),
            ("p", "Text timeout control", "timeout.sh timeout", "text", 3),
            ("q", "Text cancel control", "timeout.sh cancel", "text", 60),
            ("r", "Missing program control", "does-not-exist", "text", 5),
        ):
            (folder / f"{index}.app").write_text(f"name={title}\nexec={command}\nmode={mode}\ntimeout={seconds}\n")
        for file, script in (("game.sh", MEDIA_GAME), ("clean.sh", MEDIA_CLEAN), ("timeout.sh", MEDIA_TIMEOUT)):
            (folder / file).write_text(script)
    fat = work / "p1.img"
    run("mkfs.vfat", "-F", "32", "-s", "1", "-n", "OYSTERTEST", "-i", "4f595354", "-C", fat, str(P1_MIB * 1024))
    for item in sorted(p1.iterdir()):
        run("mcopy", "-s", "-m", "-i", fat, item, "::/")
    disk = work / "card.img"
    with disk.open("wb") as f:
        f.truncate(CARD_MIB << 20)
    layout = (f"label: dos\nlabel-id: 0x4f595354\nstart=2048, size={P1_MIB * 2048}, type=c, bootable\n"
              f"size={P2_MIB * 2048}, type=82\nsize={P3_MIB * 2048}, type=83\n")
    sub.run(["sfdisk", "-q", str(disk)], input=layout, text=True, check=True, capture_output=True)
    with disk.open("r+b") as f:
        for start_mib, image in ((1, fat), (1 + P1_MIB, None), (1 + P1_MIB + P2_MIB, p3)):
            f.seek(start_mib << 20)
            if image is None:
                f.seek((start_mib << 20) + 4096 - 10)
                f.write(b"SWAPSPACE2")
            else:
                f.write(image.read_bytes())
    return disk


# ----------------------------------------------------------------------------------------- guest
@contextmanager
def boot(args, files, ramdisk, rows, directory, card=None, sd_root=False):
    directory.mkdir()
    source_dt = directory / "packaged.dtb"
    source_dt.write_bytes(files["kernel.dtb"])
    target_dt = directory / "guest.dtb"
    guest_tree(args.qemu, source_dt, target_dt, args.qemu_data, graphical=True, gpio_path=GPIO_PATH)
    sub.run(["fdtput", "-t", "s", target_dt, KEYS_PATH, POLL_PROPERTY], check=True)
    fifo = directory / "qtest"
    for suffix in (".in", ".out"):
        os.mkfifo(str(fifo) + suffix)
    root = directory / "packaged.cpio.gz"
    root.write_bytes(ramdisk)
    command = [args.qemu, *MACHINE, "-smp", "1", "-serial", "stdio", "-monitor", "none",
               "-chardev", f"pipe,path={fifo},id=test", "-qtest", "chardev:test",
               "-qtest-log", "/dev/null", "-kernel", args.kernel, "-initrd", root, "-dtb", target_dt,
               "-append", "console=ttyAMA0 loglevel=6 panic=-1 mem=256M rdinit=/init oyster.echo=1"
               + (" oyster.experimental_sd_root=1" if sd_root else "")]
    if PROFILE == "L0-MEDIA":
        command += ["-audiodev", f"wav,id=snd0,path={directory / 'audio.wav'}", "-device", "ES1370,audiodev=snd0"]
    if card is not None:
        command += ["-device", "sdhci-pci", "-drive", f"if=none,id=card,format=raw,file={card}",
                    "-device", "sd-card,drive=card"]
    mask = [sum(1 << gpio % 32 for gpio in rows if gpio // 32 == bank) for bank in range(4)]
    idle = [word | 0x80000001 for word in mask]
    out = [word | 0x80000001 for word in mask]
    ins = [(word & 0x55555555) | 0x401 for word in mask]
    initial = [(GATE, 0x100413be)]
    for bank in range(4):
        initial.extend((bank_addr(bank) + offset, value)
                       for offset, value in zip((0, 4, 8), (out[bank], ins[bank], idle[bank])))
    for address, value in initial:
        command += ["-device", f"loader,addr={address:#x},data={value:#x},data-len=4"]
    if args.qemu_data:
        command += ["-L", args.qemu_data]
    with (directory / "qemu.log").open("wb") as log, sub.Popen([str(c) for c in command], stdin=sub.DEVNULL,
                                                               stdout=sub.PIPE, stderr=log) as proc:
        guest = Guest(proc, fifo, directory / "serial.log")
        try:
            yield guest, idle
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except sub.TimeoutExpired:
                proc.kill()
                proc.wait()


class Driver:
    def __init__(self, guest, pins, idle):
        self.guest, self.pins, self.idle, self.words = guest, pins, idle, idle.copy()
        self.log = []

    def wait(self, marker, timeout=20):
        # kick: see Guest.wait; long silent programs (the O_DIRECT read benchmark) otherwise stall
        # intermittently in QEMU, which is an emulator wakeup issue and not a guest result.
        text = self.guest.wait(marker.encode(), timeout=timeout, kick=5)
        self.log.append(text)
        return text

    def drive(self, *controls):
        target = self.idle.copy()
        for control in controls:
            gpio = self.pins[control]
            target[gpio // 32] &= ~(1 << gpio % 32)
        for bank in range(4):
            if self.words[bank] != target[bank]:
                self.guest.command(f"writel {bank_addr(bank) + 8:#x} {target[bank]:#x}")
        self.words[:] = target

    def press(self, control, marker=None, timeout=20):
        self.drive(control)
        text = self.wait(marker, timeout) if marker else ""
        if not marker:
            time.sleep(0.25)
        self.drive()
        time.sleep(0.15)
        return text

    def home(self, index):
        """From Home selected=0, open page index (D-pad down, then A)."""
        for i in range(1, index + 1):
            self.press("down", f"OYSTER UI OpenOyster selected={i}")
        return self.press("a", "OYSTER UI ")

    def run_text(self, name, finished, timeout=120):
        """A runs the selected text program; returns its echoed output up to the viewer."""
        self.drive("a")
        text = self.wait(f"OYSTER EXIT {name} status=", timeout)
        self.drive()
        text += self.wait("OYSTER UI Viewer", 10)
        require(finished in text, f"{name}: '{finished}' not in output:\n{text[-3000:]}")
        return text


def outputs(text):
    return [m for m in re.findall(r"OYSTER OUT (.*?)\r?$", text, re.M)]


def boot_report(d, profile_marker=True):
    text = d.wait(f"{PROFILE} build ", 90) if profile_marker else ""
    text += d.wait(f"OYSTER READY {PROFILE} ", 60)
    return dict(storage=re.findall(r"STORAGE (.*?)\r?$", text, re.M),
                memory=re.findall(r"MEMORY (.*?)\r?$", text, re.M), log=text)


def trial_card(d, entry):
    result = {}
    report = boot_report(d)
    storage = "\n".join(report["storage"])
    for needle in (r"mmcblk0p1\s+vfat read-only", r"mmcblk0p3\s+ext4 read-only .*noload", r"koriki-rootfs\s+ext4",
                   r"devfs\s+squashfs", r"SCAN OK"):
        require(re.search(needle, storage), f"storage scan lacks {needle!r}:\n{storage}")
    require("mmcblk0p2" in storage and "no supported filesystem" in storage, "swap partition handling")
    result["storage_scan"] = report["storage"]
    result["memory_after_boot"] = report["memory"]
    d.wait("OYSTER UI OpenOyster selected=0", 20)
    # Files and storage: overview, verify, read-only checks, read speed.
    d.home(1)
    text = d.run_text("Storage overview", "options:", 30)
    result["storage_overview"] = outputs(text)
    d.press("b", "OYSTER UI Files and storage selected=0")
    d.press("down", "OYSTER UI Files and storage selected=1")
    d.press("a", "OYSTER UI /media selected=0")
    d.press("b", "OYSTER UI Files and storage selected=1")
    d.press("down", "OYSTER UI Files and storage selected=2")
    text = d.run_text("Verify reference files", "VERIFY ", 180)
    out = outputs(text)
    verdict = [line for line in out if line.startswith("VERIFY ")][-1]
    require(verdict.startswith("VERIFY PARTIAL") and "bad=0" in verdict, f"verify verdict {verdict}")
    require(any(line.startswith("OK       mmcblk0p1/kernel.dtb") for line in out) and
            any(line.startswith("OK       koriki-rootfs/etc/oyster-sample.txt") for line in out) and
            any(line.startswith("OK       mmcblk0p3/data/sample.bin") for line in out) and
            any(line.startswith("MISSING  koriki-rootfs/bin/busybox") for line in out),
            f"verify lines: {out}")
    result["verify"] = dict(verdict=verdict, lines=len(out))
    d.press("b", "OYSTER UI Files and storage selected=2")
    d.press("down", "OYSTER UI Files and storage selected=3")
    text = d.run_text("Read-only checks", "ROTEST ", 60)
    out = outputs(text)
    require(out[-1].startswith("ROTEST PASS"), f"read-only checks: {out}")
    for needle in ("PASS mmcblk0 write refused (zero-length probe): Operation not permitted",
                   "PASS mmcblk0p1 write open refused: Resource busy",
                   "PASS /media/mmcblk0p3 mounted with noload"):
        require(any(line.startswith(needle) for line in out), f"read-only checks lack {needle!r}: {out}")
    result["rotest"] = out
    d.press("b", "OYSTER UI Files and storage selected=3")
    d.press("down", "OYSTER UI Files and storage selected=4")
    text = d.run_text("Read speed", "BENCH OK", 200)
    result["bench"] = outputs(text)
    result["emulator_wakeup_queries"] = getattr(d.guest, "kicks", 0)
    d.press("b", "OYSTER UI Files and storage selected=4")
    d.press("b", "OYSTER UI OpenOyster selected=1")
    d.press("up", "OYSTER UI OpenOyster selected=0")
    # Applications: built-in first (sorted), then the card's by folder: control, then hello (last).
    names = sorted(p.name for p in builtin_apps())
    builtin = len(names)
    last = builtin + 1
    d.press("a", "OYSTER UI Applications selected=0")
    position = 0

    def goto(index):
        nonlocal position
        while position < index:
            position += 1
            d.press("down", f"OYSTER UI Applications selected={position}")

    for app, title, finished in (("50-processes.app", "Processes", "oyster"),
                                 ("51-memory.app", "Memory details", "MemAvailable"),
                                 ("66-hello-dev.app", "Development tools list", "stress-ng"),
                                 ("70-stress.app", "Stress test (dev filesystem)", "successful run completed")):
        goto(names.index(app))
        text = d.run_text(title, finished, 120)
        result[app[3:-4]] = outputs(text)
        d.press("b", f"OYSTER UI Applications selected={position}")
    goto(last)
    text = d.run_text("Hello (from the card)", "HELLO-OYSTER OK", 30)
    hello = outputs(text)
    require(any("6978.336839 (expected 6978.336839)" in line for line in hello), f"hello float: {hello}")
    require(any("/media/mmcblk0p1/openoyster/apps/hello" in line for line in hello), f"hello cwd: {hello}")
    result["card_application"] = hello
    d.press("b", f"OYSTER UI Applications selected={last}")
    d.press("up", f"OYSTER UI Applications selected={last - 1}")
    text = d.run_text("Unsafe mount control", "CONTROL DONE", 30)
    control = outputs(text)
    require(not any(x in line for line in control for x in ("MOUNTED-RW", "MOUNTED-REPLAY", "CONTROL WROTE")),
            f"unsafe control succeeded: {control}")
    result["unsafe_control"] = control
    d.press("b", f"OYSTER UI Applications selected={last - 1}")
    d.press("b", "OYSTER UI OpenOyster selected=0")
    # System monitor, brightness (no backlight in the guest), information, exit page.
    d.home(2)
    d.wait("OYSTER UI Monitor selected=0", 5)
    d.press("b", "OYSTER UI OpenOyster selected=2")
    d.press("down", "OYSTER UI OpenOyster selected=3")
    d.press("a", "OYSTER UI Viewer")
    d.press("b", "OYSTER UI OpenOyster selected=3")
    d.press("down", "OYSTER UI OpenOyster selected=4")
    d.press("a", "OYSTER UI Hardware diagnostics selected=0")
    # The hardware suite as a launched program; L1+R1 for two seconds returns.
    d.drive("a")
    d.wait("OYSTER RUN Hardware suite", 10)
    d.drive()
    text = d.wait("UI Home selected=0", 30)
    d.drive("l1", "r1")
    text += d.wait("OYSTER STOP Hardware suite (L1+R1)", 10)
    d.drive()
    text += d.wait("OYSTER UI Hardware diagnostics selected=0", 10)
    result["suite_launch"] = "suite reached its Home page and returned with L1+R1"
    d.press("down", "OYSTER UI Hardware diagnostics selected=1")
    text = d.run_text("Kernel log", "OYSTER", 20)
    errors = [line for line in outputs(text) if re.search(r"(?i)\b(error|fail|oops|bug:)", line)]
    result["kernel_log_error_lines"] = errors[:40]
    d.press("b", "OYSTER UI Hardware diagnostics selected=1")
    d.press("b", "OYSTER UI OpenOyster selected=4")
    d.press("down", "OYSTER UI OpenOyster selected=5")
    d.press("a", "OYSTER UI Viewer")
    d.press("b", "OYSTER UI OpenOyster selected=5")
    d.press("down", "OYSTER UI OpenOyster selected=6")
    d.press("a", "OYSTER UI Viewer")
    d.press("b", "OYSTER UI OpenOyster selected=6")
    result["pages_visited"] = list(HOME)
    return result


def builtin_apps():
    apps = list((ROOT / "linux/system/oyster/apps").glob("*.app"))
    if PROFILE == "L0-MEDIA":
        apps += list((ROOT / "linux/system/media/apps").glob("*.app"))
    return apps


def wav_analysis(path):
    """Tones in QEMU's recording of the ES1370 output: 50 ms windows, RMS level, zero-crossing pitch."""
    import struct
    import wave
    with wave.open(str(path)) as w:
        rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    require(width == 2, f"unexpected recording sample width {width}")
    left = struct.unpack(f"<{len(raw) // 2}h", raw[:len(raw) // 2 * 2])[::channels]
    step = rate // 20
    windows = []
    for i in range(0, len(left) - step, step):
        chunk = left[i:i + step]
        rms = (sum(x * x for x in chunk) / step) ** 0.5
        crossings = sum(1 for a, b in zip(chunk, chunk[1:]) if (a < 0) != (b < 0))
        windows.append((rms, crossings * 10))  # crossings per 50 ms -> Hz: n / 2 / 0.05
    loud = [(r, f) for r, f in windows if r > 100]
    bands = {hz: sum(1 for _, f in loud if abs(f - hz) <= hz * 0.06) * 0.05 for hz in (330, 440, 660)}
    peak_rms = max((r for r, _ in loud), default=0)
    return dict(rate=rate, seconds_recorded=round(len(left) / rate, 2), seconds_with_tone=round(len(loud) * 0.05, 2),
                seconds_by_frequency=bands, peak_rms=round(peak_rms, 1),
                level_dbfs=round(20 * __import__("math").log10(peak_rms * 2 ** 0.5 / 32767), 1) if peak_rms else None)


def trial_media(d, directory):
    boot_report(d)
    d.wait("OYSTER UI OpenOyster selected=0", 20)
    d.press("a", "OYSTER UI Applications selected=0")
    # Exercise the packaged Home app through init, simplefb, evdev and the
    # original supervisor. Return from the existing monitor, then stop Home.
    d.press("a", "OYSTER HOME page=0 game=0")
    d.press("right", "OYSTER HOME page=0 game=1")
    d.press("a", "OYSTER HOME page=4 game=1")
    d.press("a", "OYSTER HOME page=6 game=1")
    d.press("b", "OYSTER HOME page=4 game=1")
    d.press("b", "OYSTER HOME page=0 game=1")
    d.press("r1", "OYSTER HOME page=1 game=1")
    d.press("r1", "OYSTER HOME page=2 game=1")
    d.press("down", "OYSTER HOME page=2 game=1 tool=1")
    d.press("a", "OYSTER UI Monitor selected=0")
    d.press("b", "OYSTER HOME page=2 game=0 tool=1")
    d.drive("l1", "r1")
    d.wait("OYSTER STOP OpenOyster Home (L1+R1)", 10)
    d.drive()
    d.wait("OYSTER UI Applications selected=0", 15)
    target = len(builtin_apps()) + 2          # card programs: control, hello, media
    for position in range(1, target + 1):
        d.press("down", f"OYSTER UI Applications selected={position}")
    text = d.run_text("Media control (generic card)", "MEDIACTL DONE", 240)
    out = outputs(text)
    lines = {m[0]: m[1] for m in (re.match(r"MEDIA (\S+) (PASS|FAIL|N/A)", x).groups()
                                  for x in out if re.match(r"MEDIA \S+ (PASS|FAIL|N/A)", x))}
    for name in ("card", "wav-48k", "wav-44k1", "repeat", "interrupt", "after-interrupt"):
        require(lines.get(name) == "PASS", f"media {name}: {lines.get(name)} in {out}")
    require(lines.get("pa-up") == "N/A" and lines.get("shutdown") == "N/A", f"driver checks not N/A: {out}")
    slept = [int(m) for m in re.findall(r"MEDIACTL sleep 2 took (\d+) ms", "\n".join(out))]
    require(slept and 1900 <= slept[0] <= 4000, f"shell sleep 2: {slept} ms (time32 syscalls?)")
    for needle in ("MEDIACTL audio rc 0", "MEDIACTL FBFLIP RESULT FAIL not a double-buffered 32 bpp framebuffer"):
        require(any(line.startswith(needle) for line in out), f"media control lacks {needle!r}: {out}")
    d.press("b", f"OYSTER UI Applications selected={target}")

    def select(offset):
        d.press("down", f"OYSTER UI Applications selected={target + offset}")

    # Exit the actual SDL launch through the launcher's group signal and shoulder chord.
    select(1)
    d.press("a", "OYSTER RUN Graphical lifecycle control")
    d.wait("MEDIACTL game alive with padkeys", 20)
    d.drive("l1", "r1")
    d.wait("OYSTER STOP Graphical lifecycle control (L1+R1)", 10)
    d.drive()
    d.wait(f"OYSTER UI Applications selected={target + 1}", 15)
    select(2)
    cleanup = "MEDIACTL no residual processes or keyboard"
    d.run_text("Media cleanup control", cleanup, 10)
    d.press("b", f"OYSTER UI Applications selected={target + 2}")

    select(3)
    d.press("a", "MEDIACTL timeout app alive")
    d.wait("OYSTER STOP Text timeout control (timeout)", 10)
    d.wait("OYSTER UI Viewer", 10)
    d.press("b", f"OYSTER UI Applications selected={target + 3}")

    select(4)
    d.press("a", "MEDIACTL cancel app alive")
    d.drive("b")
    d.wait("OYSTER STOP Text cancel control (B)", 10)
    d.drive()
    d.wait("OYSTER UI Viewer", 10)
    time.sleep(0.15)                  # allow the debounced release before pressing B again
    d.press("b", f"OYSTER UI Applications selected={target + 4}")

    select(5)
    missing = d.run_text("Missing program control", "cannot run ", 15)
    require("Missing program control status=127" in missing, f"failed exec did not return 127: {missing}")
    d.press("b", f"OYSTER UI Applications selected={target + 5}")
    for offset in (4, 3, 2):
        d.press("up", f"OYSTER UI Applications selected={target + offset}")
    d.run_text("Media cleanup control", cleanup, 10)
    return dict(lines=out, results=lines, lifecycle=["Home puzzle", "monitor return", "Home chord",
                                                 "SDL chord", "closed-output timeout", "B cancel", "failed exec"])


def check_recording(directory):
    audio = wav_analysis(directory / "audio.wav")
    bands = audio["seconds_by_frequency"]
    # Played: 2 s 440 Hz, 2 s 660 Hz, 3 x 2 s 440 Hz, ~1 s 330 Hz (cut short), 2 s 440 Hz.
    require(9.0 <= bands[440] <= 11.5, f"440 Hz tone time {bands[440]}: {audio}")
    require(1.5 <= bands[660] <= 2.3, f"660 Hz tone time {bands[660]}: {audio}")
    require(0.5 <= bands[330] <= 2.5, f"330 Hz (interrupted) tone time {bands[330]}: {audio}")
    require(audio["level_dbfs"] is not None and -36 <= audio["level_dbfs"] <= -24, f"tone level: {audio}")
    return audio


def trial_corrupted(d):
    boot_report(d)
    d.wait("OYSTER UI OpenOyster selected=0", 20)
    d.home(1)
    d.press("down", "OYSTER UI Files and storage selected=1")
    d.press("down", "OYSTER UI Files and storage selected=2")
    text = d.run_text("Verify reference files", "VERIFY ", 180)
    out = outputs(text)
    require(any(line.startswith("MISMATCH mmcblk0p1/kernel.dtb") for line in out) and
            out[-1].startswith("VERIFY FAIL"), f"corrupted card not detected: {out}")
    return dict(verify=[line for line in out if line.startswith(("MISMATCH", "VERIFY"))])


def trial_nocard(d):
    report = boot_report(d)
    require(any("SCAN OK mounted=0" in line for line in report["storage"]), f"no-card scan: {report['storage']}")
    d.wait("OYSTER UI OpenOyster selected=0", 20)
    d.home(1)
    text = d.run_text("Storage overview", "DEVICE", 30)
    return dict(storage_scan=report["storage"], overview=outputs(text), memory_after_boot=report["memory"])


def trial_switchroot(d):
    text = d.wait("switching to the SD root filesystem", 90)
    text += d.wait(f"{PROFILE} build ", 60)
    text += d.wait("OYSTER READY", 60)
    require("switch failed" not in text, "switch_root failed")
    d.wait("OYSTER UI OpenOyster selected=0", 20)
    d.home(1)
    text = d.run_text("Storage overview", "DEVICE", 30)
    out = outputs(text)
    require(any(re.search(r"^loop\d+ .* squashfs\s+/$", line) for line in out), f"root not on squashfs: {out}")
    require(any(re.search(r"^loop\d+ .* ext4\s+/media/koriki-rootfs$", line) for line in out),
            f"Koriki root image not carried into the SD root: {out}")
    return dict(overview=out)


def trial_root_fallback(d, marker):
    d.wait(marker, 90)
    report = boot_report(d)
    require("switching to the SD root" not in report["log"], report["log"])
    d.wait("OYSTER UI OpenOyster selected=0", 20)
    d.home(1)
    out = outputs(d.run_text("Storage overview", "DEVICE", 30))
    require(any("mmcblk0p1" in line and "/media/mmcblk0p1" in line for line in out),
            f"fallback lost the card mount: {out}")
    require(not any(re.search(r"^loop\d+ .* squashfs\s+/$", line) for line in out), out)
    return dict(overview=out, fallback=marker)


def unpack(zip_path):
    with zipfile.ZipFile(zip_path) as z:
        manifest = json.loads(z.read("profiles.json"))
        entry, = manifest["profiles"]
        files = {n: z.read(f"{PROFILE}/boot/{n}") for n in BOOT_FILES}
    require({n: dict(size=len(d), sha256=lb.sha256(d)) for n, d in files.items()} == entry["boot_files"],
            "Packaged boot files differ from profiles.json")
    ramdisk = legacy_uimage.payload_of(files["ramdisk.img"])
    return manifest, entry, files, ramdisk


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--oracle", type=Path, required=True)
    parser.add_argument("--kernel", type=Path, required=True, help="kernel-guest-system zImage")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--qemu", default="qemu-system-arm")
    parser.add_argument("--qemu-data")
    parser.add_argument("--only", nargs="*", choices=("card", "corrupted", "nocard", "switchroot", "rootblocked", "rootbroken", "media"))
    parser.add_argument("--profile", default=PROFILE, choices=("L0-SYSTEM", "L0-USB", "L0-MEDIA"),
                        help="L0-USB: the same userspace plus oyster-link (QEMU has no USB device controller); "
                             "L0-MEDIA: adds the media trial on an emulated ES1370 card")
    args = parser.parse_args()
    globals()["PROFILE"] = args.profile
    args.out.mkdir(parents=True)
    oracle = load(args.oracle)
    rows = [row["gpio"] for row in oracle["rows"]]
    pins, _ = wiring(oracle, "primary")
    manifest, entry, files, ramdisk = unpack(args.zip)
    trials = {}
    default = ("card", "corrupted", "nocard", "switchroot")
    if PROFILE == "L0-SYSTEM":
        default += ("rootblocked", "rootbroken")
    elif PROFILE == "L0-MEDIA":
        default += ("media",)
    for name in args.only or default:
        card = None
        if name != "nocard":
            card = make_card(args.out / f"{name}-card", args.zip, corrupt=name == "corrupted",
                             switch_root=name in ("switchroot", "rootblocked", "rootbroken"),
                             root_broken=name == "rootbroken", media=name == "media")
        before = sha(card) if card else None
        start = time.monotonic()
        with boot(args, files, ramdisk, rows, args.out / name, card,
                  sd_root=name in ("switchroot", "rootbroken")) as (guest, idle):
            d = Driver(guest, pins, idle)
            try:
                if name == "card":
                    result = trial_card(d, entry)
                elif name == "media":
                    result = trial_media(d, args.out / name)
                elif name in ("rootblocked", "rootbroken"):
                    marker = ("SD root marker ignored" if name == "rootblocked" else "SD root staging failed")
                    result = trial_root_fallback(d, marker)
                else:
                    result = dict(corrupted=trial_corrupted, nocard=trial_nocard, switchroot=trial_switchroot)[name](d)
            finally:
                (args.out / name / "serial.log").write_bytes(bytes(guest.output))
        if name == "media":
            result["recording"] = check_recording(args.out / name)
        if card:
            after = sha(card)
            require(after == before, f"{name}: the card image changed during the trial (write reached the card)")
            result["card_image_unchanged"] = dict(sha256=after, attached="writable, no snapshot")
            if name == "card":
                with card.open("rb") as f:
                    f.seek((1 + P1_MIB + P2_MIB) << 20)
                    p3 = args.out / "p3-after.img"
                    p3.write_bytes(f.read(P3_MIB << 20))
                require("needs_recovery" in run("dumpe2fs", "-h", p3).stdout, "ext4 journal flag cleared")
                result["ext4_needs_recovery_preserved"] = True
                p3.unlink()
            shutil.rmtree(card.parent)
        result["seconds"] = round(time.monotonic() - start, 1)
        trials[name] = result
        print(f"{name}: PASS ({result['seconds']} s)", flush=True)
    out = dict(package=manifest["build_identity"], source=manifest["repository"]["revision"],
               zip_sha256=hashlib.sha256(args.zip.read_bytes()).hexdigest(), init=entry["init"]["identity"],
               scope="Generic ARM Linux (QEMU virt) with the packaged L0-SYSTEM ramdisk and controller DT; "
                     "synthetic pin levels; QEMU SDHCI card on the generic block layer. Not physical.",
               kernel=hashlib.sha256(args.kernel.read_bytes()).hexdigest(), trials=trials)
    (args.out / "result.json").write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
