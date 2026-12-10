#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Drive the packaged L0-BENCH DT and ARM initrd in generic ARM Linux (QEMU virt).

The real gpio-keys-polled, evdev and simplefb drivers run on the packaged
22-row tree. Pin levels are synthetic. Two wirings are exercised:

  primary    every control on its primary pad; the five alternate pads idle high
  alternate  the five shared controls on C21/C20/C7/C8/C9 and the five A pads
             held low, the L0-only reading of the December 6 photograph

The guest has no SD bench device, so every SD test must report "unavailable".
No result here is physical.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess as sub
import sys
import time
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "input" / "tests"))
sys.path.insert(0, str(HERE.parent))
from guest import FB, GATE, MACHINE, Guest, display_font, guest_tree, screen_text  # noqa: E402
from gamepad_guest import HELD, LIGHT, TESTED, TILES, UNTESTED, bank_addr, pixel, wait_for  # noqa: E402
from build_bench import KEYS_PATH, POLL_PROPERTY, PROFILE, check_tree  # noqa: E402
from build import compile_tree, load, require  # noqa: E402
import initramfs  # noqa: E402
import legacy_uimage  # noqa: E402
import linux_build as lb  # noqa: E402
import part3_build  # noqa: E402
from part3_build import BOOT_FILES  # noqa: E402

GPIO_PATH = "/gpio@b01b0000"
SHARED = ("start", "select", "menu", "volume-up", "volume-down")
A_PADS = (14, 15, 16, 19, 20)
# Row labels as the bench prints them, in gamepad-v1.json row order.
LABELS = ("Up C22", "Down C25", "Left C24", "Right C23", "A C27", "B C28", "X C26", "Y C29",
          "Start A14", "Select A15", "L1 D18", "R1 D20", "L2 D21", "R2 D19", "Menu A16",
          "Vol+ A20", "Vol- A19", "Start C21", "Select C20", "Menu C7", "Vol+ C8", "Vol- C9")
UNKNOWN = 0xffefbe72


def archive_files(path):
    with zipfile.ZipFile(path) as archive:
        require(archive.testzip() is None, "Invalid ZIP")
        manifest = json.loads(archive.read("profiles.json"))
        entry, = manifest["profiles"]
        require(entry["id"] == PROFILE, "Unexpected profile")
        files = {name: archive.read(f"{PROFILE}/boot/{name}") for name in BOOT_FILES}
    require({name: dict(size=len(data), sha256=lb.sha256(data)) for name, data in files.items()}
            == entry["boot_files"], "Packaged boot file hashes differ")
    ramdisk = legacy_uimage.payload_of(files["ramdisk.img"])
    cpio, _ = initramfs.gunzip_strict(ramdisk)
    binary, = [r["data"] for r in initramfs.parse_cpio(cpio) if r["name"] == "init"]
    require(lb.sha256(binary) == entry["init"]["sha256"], "Wrong packaged ARM init")
    return manifest, entry, files, ramdisk


def wiring(oracle, kind):
    """Control -> GPIO the control is soldered to, and GPIOs held low regardless."""
    rows = oracle["rows"]
    pins = {rows[key["row"]]["control"]: rows[key["row"]]["gpio"] for key in oracle["primary"]}
    stuck = ()
    if kind == "alternate":
        for row in rows[17:]:
            pins[row["control"]] = row["gpio"]
        stuck = A_PADS
    return pins, stuck


def row_xy(index):
    return 27 + 306 * (index // 11), 72 + 31 * (index % 11)


@contextmanager
def boot(args, entry, files, ramdisk, rows, stuck, directory):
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
    command = [args.qemu, *MACHINE, "-serial", "stdio", "-monitor", "none",
               "-chardev", f"pipe,path={fifo},id=test", "-qtest", "chardev:test",
               "-qtest-log", "/dev/null", "-kernel", args.kernel,
               "-initrd", root, "-dtb", target_dt,
               "-append", "console=ttyAMA0 loglevel=6 panic=-1 mem=256M"]
    mask = [sum(1 << gpio % 32 for gpio in rows if gpio // 32 == bank) for bank in range(4)]
    idle = [word | 0x80000001 for word in mask]
    for gpio in stuck:
        idle[gpio // 32] &= ~(1 << gpio % 32)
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
            guest.wait(f'{PROFILE} build {entry["init"]["identity"]}'.encode(), timeout=30)
            yield guest, mask, idle, out, ins
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except sub.TimeoutExpired:
                proc.kill()
                proc.wait()
            guest.close()


def trial(args, guest, regs, rows, pins, stuck, kind):
    mask, idle, out, ins = regs
    font = display_font()
    words = idle.copy()

    def drive(*gpios):
        target = idle.copy()
        for gpio in gpios:
            target[gpio // 32] &= ~(1 << gpio % 32)
        for bank in range(4):
            if words[bank] != target[bank]:
                guest.command(f"writel {bank_addr(bank) + 8:#x} {target[bank]:#x}")
        words[:] = target

    def press(*controls):
        drive(*(pins[c] for c in controls))

    def release():
        drive()
        time.sleep(0.1)

    def page(name, selected):
        guest.wait(f"UI {name} selected={selected}".encode(), timeout=10)

    def text(x, y, length, scale, color=LIGHT):
        return screen_text(guest, font, x, y, length, scale, color)

    def row_fill(index):
        x, y = row_xy(index)
        return pixel(guest, x + 2, y + 2)

    def tile(name):
        return pixel(guest, *TILES[name])

    def exit_chord(name, selected):
        press("up", "b")
        page(name, selected)
        release()

    # The first real sample is available before the menu.
    held = "".join(label + "," for label, gpio in zip(LABELS, rows) if gpio in stuck)
    guest.wait(f"BENCH first-poll held={held}\r\n".encode(), timeout=10)
    decision = "drop-A" if stuck else "undecided"
    if stuck:
        guest.wait(b"BENCH koriki drop-A frame=1", timeout=5)
    page("Home", 0)
    for bank, allow in enumerate(mask):
        for offset, expected in ((0, out[bank] & ~allow), (4, ins[bank] | allow), (8, idle[bank])):
            observed = int(guest.command(f"readl {bank_addr(bank) + offset:#x}"), 16)
            require(observed == expected, f"Bank {bank} +{offset}: {observed:#x} vs {expected:#x}")
    require(int(guest.command(f"readl {GATE:#x}"), 16) == 0x100413be, "GPIO gate changed")
    press("down")
    page("Home", 1)
    release()
    press("up")
    page("Home", 0)
    release()
    press("a")
    page("Tests", 0)
    release()

    # Controller wiring: all 22 pads, each with its own row.
    press("a")
    page("Controller wiring", 0)
    release()
    for index, gpio in enumerate(rows):
        if gpio in stuck:
            wait_for(lambda: row_fill(index) == HELD, f"Stuck row {index} not shown held")
            continue
        wait_for(lambda: row_fill(index) == UNTESTED, f"Row {index} not initially untested")
        drive(gpio)
        wait_for(lambda: row_fill(index) == HELD, f"Row {index} never held")
        held = [i for i, g in enumerate(rows) if row_fill(i) == HELD]
        require(held == sorted({index, *(rows.index(g) for g in stuck)}), f"Wrong held rows for {index}: {held}")
        drive()
        wait_for(lambda: row_fill(index) == TESTED, f"Row {index} never tested")
    tested = 22 - len(stuck)
    wait_for(lambda: text(83, 418, 2, 1) == str(tested), f"Expected {tested} tested rows")
    exit_chord("Tests", 0)

    # Koriki rule: 17 controls from the selected group.
    press("down")
    page("Tests", 1)
    release()
    press("a")
    page("Controller (Koriki rule)", 1)
    release()
    require(text(430, 23, len(decision), 2, 0xff9fe5d8) == decision, "Wrong Koriki decision shown")
    for name in TILES:
        wait_for(lambda: tile(name) == UNTESTED, f"{name} not initially untested")
        press(name)
        wait_for(lambda: tile(name) == HELD, f"{name} never held")
        require([k for k in TILES if tile(k) == HELD] == [name], f"Wrong held control for {name}")
        drive()
        wait_for(lambda: tile(name) == TESTED, f"{name} never tested")
    wait_for(lambda: text(129, 72, 2, 2) == "17", "Expected 17 tested controls")
    if not stuck:
        # Undecided: both groups stay live, as in Koriki before a decision.
        drive(85)
        wait_for(lambda: tile("start") == HELD, "Alternate Start pad ignored while undecided")
        release()
    exit_chord("Tests", 1)

    # SD detail pages never run the test, even when opened first.
    press("down")
    page("Tests", 2)
    release()
    press("a")
    page("SD read", 2)
    release()
    require(text(147, 110, 7, 2, UNKNOWN) == "not-run", "Viewing a result ran the SD test")
    press("b")
    page("Tests", 2)
    release()
    for selected in (3, 4, 5):
        press("down")
        page("Tests", selected)
        release()
    press("a")
    for variant in "NDM":
        guest.wait(f"BENCH sd {variant} unavailable".encode(), timeout=5)
    page("Results", 0)
    release()
    require(text(235, 88, len(decision), 2, 0xff9fe5d8) == decision, "Results decision differs")
    first_poll = [text(155, 134 + 18 * s, 4, 1) for s in range(5)]
    require(first_poll == (["HELD"] * 5 if stuck else ["up"] * 5), f"First-poll A pads: {first_poll}")
    press("b")
    page("Home", 0)
    release()
    press("a")
    page("Tests", 0)
    release()
    for selected in range(1, 6):
        press("down")
        page("Tests", selected)
        release()
    press("a")
    repeated = guest.wait(b"UI Results selected=0", timeout=5)
    require("BENCH sd" not in repeated, "Repeating the action ran SD checks again")
    return dict(wiring=kind, koriki=decision, rows_tested=tested, controls_tested=17,
                sd="unavailable (no device in guest)", first_poll_a_pads=first_poll)


def run(args):
    oracle = load(args.oracle)
    manifest, entry, files, ramdisk = archive_files(args.zip)
    base, _ = compile_tree(Path(lb.ROOT) / "linux/part3/dts/atm7039s-rg35xx-l0.dts", args.out / "base.dtb")
    gamepad, _ = compile_tree(HERE.parents[1] / "input/atm7039s-rg35xx-l0-gamepad.dts", args.out / "gamepad.dtb")
    check_tree(base, gamepad, files["kernel.dtb"], oracle)
    rows = [row["gpio"] for row in oracle["rows"]]
    results = {}
    for kind in ("primary", "alternate"):
        pins, stuck = wiring(oracle, kind)
        with boot(args, entry, files, ramdisk, rows, stuck, args.out / kind) as (guest, *regs):
            results[kind] = trial(args, guest, regs, rows, pins, stuck, kind)
        print(f"{kind}: {results[kind]}", flush=True)
    both_trigger_groups = (*A_PADS, 71, 72, 73)
    with boot(args, entry, files, ramdisk, rows, both_trigger_groups,
              args.out / "both-trigger-groups") as (guest, *_):
        held = "".join(label + "," for label, gpio in zip(LABELS, rows) if gpio in both_trigger_groups)
        guest.wait(f"BENCH first-poll held={held}\r\n".encode(), timeout=10)
        guest.wait(b"BENCH koriki drop-A frame=1", timeout=5)
        guest.wait(b"UI Home selected=0")
    results["both_trigger_groups"] = dict(koriki="drop-A", first_sample=True)
    result = dict(package=manifest["build_identity"], source=manifest["repository"]["revision"],
                  zip_sha256=part3_build.fsha(args.zip), boot_files=entry["boot_files"],
                  scope="Generic ARM Linux, packaged init and 22-row GPIO DT with synthetic pin levels",
                  kernel_sha256=part3_build.fsha(args.kernel), trials=results)
    (args.out / "result.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("zip", "oracle", "kernel", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--qemu", default="qemu-system-arm")
    parser.add_argument("--qemu-data")
    options = parser.parse_args()
    options.out.mkdir()
    run(options)
