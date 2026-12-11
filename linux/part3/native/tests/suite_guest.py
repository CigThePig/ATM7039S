#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Drive the packaged OpenOyster suite /init in generic ARM Linux (QEMU virt).

The packaged ARM init and the packaged 22-row controller tree run on a generic
guest kernel built from the same patched sources. Pin levels are synthetic.
The ATM7039S CMU, DMA, SD2 and I2C1 hardware does not exist in QEMU, so those
tests must report N/A here. The storage tests read QEMU's SD card through the
generic SDHCI driver and the same block layer:

  synthetic   8 MiB synthetic card. The card is identified; the catalogue and
              sector checks must FAIL (negative control).
  koriki      optional --card: the first 8 MiB of the verified Koriki v1.0
              image. Every data check must PASS (positive control).
  corrupted   optional --card: a copy with one byte changed in LBA 4098.
              The sector, multiblock and repeat checks fail as designed.

QEMU cannot present a read-only SD card, so every guest disk is writable and
the protection test must FAIL here: it detects a writable disk. Drives use
snapshot=on, so no image file is modified. The read-only path of the target
driver needs the handheld.
  periph      the L0-PERIPH init with no card. The forward-ported PWM,
              temperature sensor and TWD watchdog do not exist in QEMU virt,
              so their tests must report N/A; this checks the packaged init
              and UI only, not the drivers.
  smp4/smp2   the L0-SMP init on a 4-CPU guest, and a 2-CPU negative control.

No result here is physical.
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
NATIVE = HERE.parent
sys.path.insert(0, str(NATIVE.parent / "input" / "tests"))
sys.path.insert(0, str(NATIVE.parent / "bench" / "tests"))
sys.path.insert(0, str(NATIVE.parent / "bench"))
from guest import GATE, MACHINE, Guest, display_font, guest_tree, screen_text  # noqa: E402
from gamepad_guest import bank_addr  # noqa: E402
from bench_guest import GPIO_PATH, wiring  # noqa: E402
from build_bench import KEYS_PATH, POLL_PROPERTY  # noqa: E402
from build import load, require  # noqa: E402
import initramfs  # noqa: E402
import legacy_uimage  # noqa: E402
import linux_build as lb  # noqa: E402
import part3_build  # noqa: E402
from part3_build import BOOT_FILES  # noqa: E402

IDS = ("wiring", "koriki", "drivers", "clocks", "dma", "card", "protect", "sectors", "multiblock",
       "repeat", "pmic", "backlight", "thermal", "watchdog", "rtc", "adc", "audio", "speaker", "usb", "display", "screen", "cpus", "percpu", "coherency", "irqs", "compute", "log")
STATUSES = ("NOT TESTED", "PASS", "FAIL", "PARTIAL", "INCONCLUSIVE", "N/A", "BLOCKED")
RESULT = re.compile(r"^SUITE (\w+) (NOT TESTED|PASS|FAIL|PARTIAL|INCONCLUSIVE|N/A|BLOCKED)\r?$", re.M)
JSON_LINE = re.compile(r"^SUITE-JSON (\{.*\})\r?$", re.M)
# The tests that need CPUs 0-3 online; with fewer they are BLOCKED, not run (OBS-015).
SMP_DEPENDENT = ("percpu", "coherency", "irqs", "compute")
RETRY = ("FAIL", "PARTIAL", "INCONCLUSIVE", "BLOCKED")
PASS_INK = 0xff9fe5d8
TITLE_INK = 0xfff1f5f9
NATIVE_ONLY = dict(clocks="N/A", dma="N/A", pmic="N/A", backlight="N/A", thermal="N/A", watchdog="N/A",
                   rtc="N/A", adc="N/A", audio="N/A", usb="N/A", display="N/A")
SMP_NA = {k: "N/A" for k in ("cpus", "percpu", "coherency", "irqs", "compute")}
STORAGE_NA = {k: "N/A" for k in ("card", "protect", "sectors", "multiblock", "repeat")}
# Owner-operated pages: "Run all" never runs them.
OWNER_ONLY = ("wiring", "koriki", "speaker", "screen")
UNTOUCHED = dict(wiring="NOT TESTED", koriki="NOT TESTED", speaker="NOT TESTED", screen="NOT TESTED", drivers="PASS")
# Verdicts each run must produce from "Run all compatible tests". log may be PASS or PARTIAL
# (the generic guest's own probe messages), so it is checked separately.
EXPECTED = {
    "synthetic": {**UNTOUCHED, **NATIVE_ONLY, **SMP_NA, "card": "PASS", "protect": "FAIL",
                  "sectors": "FAIL", "multiblock": "FAIL", "repeat": "FAIL"},
    "koriki": {**UNTOUCHED, **NATIVE_ONLY, **SMP_NA, "card": "PASS", "protect": "FAIL",
               "sectors": "PASS", "multiblock": "PASS", "repeat": "PASS"},
    "corrupted": {**UNTOUCHED, **NATIVE_ONLY, **SMP_NA, "card": "PASS", "protect": "FAIL",
                  "sectors": "PARTIAL", "multiblock": "PARTIAL", "repeat": "FAIL"},
    "smp4": {**UNTOUCHED, **NATIVE_ONLY, **STORAGE_NA, "cpus": "PASS", "percpu": "PASS",
             "coherency": "PASS", "irqs": "PASS", "compute": "PASS"},
    "periph": {**UNTOUCHED, **NATIVE_ONLY, **SMP_NA, **STORAGE_NA},
    # Negative control: two CPUs. cpus reports the missing ones; the dependent tests are BLOCKED.
    "smp2": {**UNTOUCHED, **NATIVE_ONLY, **STORAGE_NA, "cpus": "PARTIAL",
             **{k: "BLOCKED" for k in SMP_DEPENDENT}},
}
CARD_BYTES = 8 << 20


def archive_profiles(path):
    with zipfile.ZipFile(path) as archive:
        require(archive.testzip() is None, "Invalid ZIP")
        manifest = json.loads(archive.read("profiles.json"))
        profiles = {}
        for entry in manifest["profiles"]:
            files = {name: archive.read(f"{entry['id']}/boot/{name}") for name in BOOT_FILES}
            require({n: dict(size=len(d), sha256=lb.sha256(d)) for n, d in files.items()} == entry["boot_files"],
                    f"Packaged boot file hashes differ for {entry['id']}")
            ramdisk = legacy_uimage.payload_of(files["ramdisk.img"])
            cpio, _ = initramfs.gunzip_strict(ramdisk)
            binary, = [r["data"] for r in initramfs.parse_cpio(cpio) if r["name"] == "init"]
            require(lb.sha256(binary) == entry["init"]["sha256"], "Wrong packaged ARM init")
            profiles[entry["id"]] = (entry, files, ramdisk)
    require(set(profiles) == {"L0-NATIVE", "L0-PERIPH", "L0-SMP"}, f"Unexpected profiles {sorted(profiles)}")
    return manifest, profiles


def synthetic_card(path):
    # Deterministic, non-zero content; it cannot match the Koriki catalogue.
    block = hashlib.sha256(b"ATM7039S synthetic suite card").digest() * 16
    path.write_bytes(block * (CARD_BYTES // len(block)))


def corrupted_card(source, path):
    data = bytearray(source.read_bytes()[:CARD_BYTES])
    require(len(data) == CARD_BYTES, "--card must hold at least 8 MiB")
    data[4098 * 512 + 100] ^= 0x01  # Inside the loader window, outside LBA 4097 and u-boot.
    path.write_bytes(bytes(data))


@contextmanager
def boot(args, profile, entry, files, ramdisk, rows, directory, kernel, cpus=1, card=None):
    directory.mkdir()
    source_dt = directory / "packaged.dtb"
    source_dt.write_bytes(files["kernel.dtb"])
    target_dt = directory / "guest.dtb"
    machine = [*MACHINE, "-smp", str(cpus)]
    # The virt tree is dumped with the same CPU count, so its cpu nodes match.
    if cpus == 1:
        guest_tree(args.qemu, source_dt, target_dt, args.qemu_data, graphical=True, gpio_path=GPIO_PATH)
    else:
        dump_smp_tree(args, source_dt, target_dt, cpus)
    sub.run(["fdtput", "-t", "s", target_dt, KEYS_PATH, POLL_PROPERTY], check=True)
    fifo = directory / "qtest"
    for suffix in (".in", ".out"):
        os.mkfifo(str(fifo) + suffix)
    root = directory / "packaged.cpio.gz"
    root.write_bytes(ramdisk)
    command = [args.qemu, *machine, "-serial", "stdio", "-monitor", "none",
               "-chardev", f"pipe,path={fifo},id=test", "-qtest", "chardev:test",
               "-qtest-log", "/dev/null", "-kernel", kernel, "-initrd", root, "-dtb", target_dt,
               "-append", "console=ttyAMA0 loglevel=6 panic=-1 mem=256M"]
    if card is not None:
        command += ["-device", "sdhci-pci", "-drive",
                    f"if=none,id=card,format=raw,snapshot=on,file={card}",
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
    with (directory / "qemu.log").open("wb") as log, sub.Popen(command, stdin=sub.DEVNULL,
                                                               stdout=sub.PIPE, stderr=log) as proc:
        guest = Guest(proc, fifo, directory / "serial.log")
        try:
            guest.wait(f'{profile} build {entry["init"]["identity"]}'.encode(), timeout=60)
            yield guest, idle
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except sub.TimeoutExpired:
                proc.kill()
                proc.wait()
            guest.close()


def dump_smp_tree(args, source_dt, target_dt, cpus):
    # guest_tree dumps the single-CPU virt tree; build it, then take the cpus
    # node of a virt tree dumped with the requested CPU count.
    guest_tree(args.qemu, source_dt, target_dt, args.qemu_data, graphical=True, gpio_path=GPIO_PATH)
    smp_dt = target_dt.with_suffix(".smp.dtb")
    command = [args.qemu, *MACHINE, "-smp", str(cpus), "-serial", "null", "-machine", f"dumpdtb={smp_dt}"]
    if args.qemu_data:
        command += ["-L", args.qemu_data]
    sub.run(command, check=True, stdout=sub.DEVNULL, stderr=sub.PIPE)
    listing = sub.check_output(["fdtget", "-l", smp_dt, "/cpus"], text=True).split()
    for index in range(1, cpus):
        node = f"/cpus/cpu@{index}"
        require(f"cpu@{index}" in listing, f"QEMU virt tree lacks {node}")
        sub.run(["fdtput", "-c", target_dt, node], check=True)
        for prop, kind in (("compatible", "s"), ("device_type", "s"), ("enable-method", "s"), ("reg", "x")):
            values = sub.check_output(["fdtget", "-t", kind, smp_dt, node, prop], text=True).split()
            sub.run(["fdtput", "-t", kind, target_dt, node, prop, *values], check=True)


class Driver:
    def __init__(self, guest, pins, idle):
        self.guest, self.pins, self.idle, self.words = guest, pins, idle, idle.copy()
        self.log = []

    def wait(self, marker, timeout=10):
        text = self.guest.wait(marker.encode(), timeout=timeout)
        self.log.append(text)
        return text

    def drive(self, *gpios):
        target = self.idle.copy()
        for gpio in gpios:
            target[gpio // 32] &= ~(1 << gpio % 32)
        for bank in range(4):
            if self.words[bank] != target[bank]:
                self.guest.command(f"writel {bank_addr(bank) + 8:#x} {target[bank]:#x}")
        self.words[:] = target

    def key(self, control, page, selected, timeout=10):
        self.drive(self.pins[control])
        text = self.wait(f"UI {page} selected={selected}", timeout)
        self.drive()
        time.sleep(0.1)
        return text


def results(text):
    found = {}
    for test, status in RESULT.findall(text):
        found[test] = status
    return found


def json_results(text):
    """The structured export: one SUITE-JSON object per test between BEGIN and END."""
    require(text.count("SUITE-JSON-BEGIN ") == 1 and text.count("SUITE-JSON-END") == 1, "JSON export framing")
    begin = text.index("SUITE-JSON-BEGIN ")
    header = json.loads(text[begin:].split("\n", 1)[0].split(" ", 1)[1].strip())
    body = text[begin:text.index("SUITE-JSON-END")]
    tests = [json.loads(m) for m in JSON_LINE.findall(body)]
    require(header.get("schema") == 1 and [t["id"] for t in tests] == list(IDS), f"JSON export tests {header}")
    require(all(t["status"] in STATUSES and isinstance(t["lines"], list) for t in tests), "JSON export fields")
    return header, {t["id"]: t for t in tests}


def trial(guest, pins, idle, name, font):
    d = Driver(guest, pins, idle)
    d.wait("BENCH first-poll held=")
    d.wait("UI Home selected=0")
    d.key("down", "Home", 1)
    run = d.key("a", "Results", 0, timeout=400)
    first = results(run)
    require(set(first) == set(IDS) - set(OWNER_ONLY), f"{name}: tests run {sorted(first)}")
    first.update({k: "NOT TESTED" for k in OWNER_ONLY})
    expected = EXPECTED[name]
    differ = {k: (first[k], v) for k, v in expected.items() if first[k] != v}
    require(not differ, f"{name}: verdicts differ (got, expected): {differ}")
    require(first["log"] in ("PASS", "PARTIAL"), f"{name}: log verdict {first['log']}")
    # The Results page draws each verdict in its status colour.
    for index, test in enumerate(IDS):
        if first[test] == "PASS":
            shown = screen_text(guest, font, 123, 70 + 12 * index, 4, 1, PASS_INK)
            require(shown == "PASS", f"{name}: Results row {test} shows {shown!r}")
    # The suite title bar: a scale-2 logo that ends before the title (the bench's overlapped).
    require(screen_text(guest, font, 27, 21, 10, 2, PASS_INK) == "OpenOyster", f"{name}: logo not at scale 2")
    require(screen_text(guest, font, 211, 21, 7, 2, TITLE_INK) == "Results", f"{name}: title not clear of logo")
    d.key("b", "Home", 0)

    # Repeat failed: only FAIL, PARTIAL, INCONCLUSIVE and BLOCKED tests run again.
    d.key("down", "Home", 1)
    d.key("down", "Home", 2)
    again = d.key("a", "Results", 0, timeout=400)
    rerun = set(re.findall(r"^SUITE (\w+) running\r?$", again, re.M))
    retry = {k for k, v in first.items() if v in RETRY}
    require(rerun == retry, f"{name}: repeat-failed ran {sorted(rerun)}, expected {sorted(retry)}")
    second = results(again)
    require(all(second[k] == first[k] for k in retry if k != "log"), f"{name}: repeat verdicts changed {second}")
    d.key("b", "Home", 0)

    # Export: every test, one summary line each.
    for selected in range(1, 5):
        d.key("down", "Home", selected)
    exported = d.key("a", "Exported", 0)  # The SUITE lines precede the page report.
    require("SUITE export " in exported and set(results(exported)) == set(IDS), f"{name}: export incomplete")
    header, structured = json_results(exported)
    exported_status = results(exported)
    require({k: v["status"] for k, v in structured.items()} == exported_status,
            f"{name}: JSON and SUITE lines disagree")
    for test in SMP_DEPENDENT:
        if structured[test]["status"] == "BLOCKED":
            require("prerequisite" in structured[test]["summary"] and
                    any("needs 0-3" in line for line in structured[test]["lines"]),
                    f"{name}: BLOCKED {test} does not name its prerequisite")
    d.key("b", "Home", 0)

    # Test list: open details, run one test again, and open an interactive page.
    d.key("a", "Tests", 0)
    for selected in range(1, 7):
        d.key("down", "Tests", selected)
    d.key("x", "Details", 6)
    d.drive(pins["a"])  # Details stays open with the same selection; the test runs again.
    one = d.wait("SUITE protect running", timeout=10)
    one += d.wait("SUITE protect ", timeout=30)
    d.drive()
    time.sleep(0.3)
    d.key("b", "Tests", 6)
    for selected in range(5, -1, -1):
        d.key("up", "Tests", selected)
    d.key("a", "Controller wiring", 0)
    d.drive(pins["up"], pins["b"])
    d.wait("UI Tests selected=0", timeout=10)
    d.drive()
    return dict(first_run=first, repeat_failed=sorted(rerun), exported=True, json_export=header,
                single_rerun="protect")


def run(args):
    oracle = load(args.oracle)
    manifest, profiles = archive_profiles(args.zip)
    rows = [row["gpio"] for row in oracle["rows"]]
    pins, _ = wiring(oracle, "primary")
    font = display_font()
    trials = {}
    plans = [("synthetic", "L0-NATIVE", args.native_kernel, 1, args.out / "synthetic.img")]
    if args.card:
        koriki = args.out / "koriki.img"
        shutil.copyfile(args.card, koriki)
        with koriki.open("r+b") as stream:
            stream.truncate(CARD_BYTES)
        plans += [("koriki", "L0-NATIVE", args.native_kernel, 1, koriki),
                  ("corrupted", "L0-NATIVE", args.native_kernel, 1, args.out / "corrupted.img")]
        corrupted_card(koriki, args.out / "corrupted.img")
    plans += [("periph", "L0-PERIPH", args.native_kernel, 1, None),
              ("smp4", "L0-SMP", args.smp_kernel, 4, None),
              ("smp2", "L0-SMP", args.smp_kernel, 2, None)]
    synthetic_card(args.out / "synthetic.img")
    for name, profile, kernel, cpus, card in plans:
        entry, files, ramdisk = profiles[profile]
        with boot(args, profile, entry, files, ramdisk, rows, args.out / name, kernel, cpus, card) as (guest, idle):
            trials[name] = trial(guest, pins, idle, name, font)
            trials[name].update(profile=profile, cpus=cpus, card=None if card is None else dict(
                image=name, sha256=part3_build.fsha(card), guest_disk="writable, snapshot=on"))
        print(f"{name}: {trials[name]['first_run']}", flush=True)
    for name in ("synthetic", "koriki", "corrupted"):
        path = args.out / f"{name}.img"
        if path.exists():
            path.unlink()  # Never keep card images with the results.
    result = dict(package=manifest["build_identity"], source=manifest["repository"]["revision"],
                  zip_sha256=part3_build.fsha(args.zip),
                  scope="Generic ARM Linux (QEMU virt), packaged suite init and controller DT; "
                        "synthetic pin levels; QEMU SDHCI card. Not physical.",
                  kernels=dict(native=part3_build.fsha(args.native_kernel), smp=part3_build.fsha(args.smp_kernel)),
                  koriki_positive_control=bool(args.card), trials=trials)
    (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("zip", "oracle", "native-kernel", "smp-kernel", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--card", type=Path, help="Verified Koriki v1.0 image (first 8 MiB suffice). Local only.")
    parser.add_argument("--qemu", default="qemu-system-arm")
    parser.add_argument("--qemu-data")
    options = parser.parse_args()
    options.out.mkdir()
    run(options)
