#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Verify the release-derived GPIO table and print the bounded volume witness.

Run with pyelftools, dissect.extfs, capstone and repository tools on PYTHONPATH.
The root filesystem offset is from the prior verified contiguous FAT chain.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import struct

from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
from dissect.extfs import ExtFS
from elftools.elf.elffile import ELFFile
from image_inventory import Window

HERE = Path(__file__).resolve().parent
MODULE = "/lib/modules/3.10.37/kernel/drivers/input/keyboard/gpio_keys_polled.ko"


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def read(ext, name, digest):
    with ext.get(name).open() as source:
        data = source.read()
    check(hashlib.sha256(data).hexdigest() == digest, f"SHA-256 mismatch for {name}")
    return ELFFile(io.BytesIO(data))


def main():
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("disk", type=Path, help="Expanded Koriki v1.0 release image")
    command.add_argument("--comparator", type=Path, help="Pinned earlier Batocera GPIO module")
    args = command.parse_args()
    spec = json.loads((HERE / "gamepad-v1.json").read_text())
    with args.disk.open("rb") as source:
        check(hashlib.file_digest(source, "sha256").hexdigest() == spec["disk_sha256"],
              "Expanded release image digest mismatch")
        source.seek(0)
        ext = ExtFS(Window(source, 24276992, 2411724800))
        module = read(ext, MODULE, spec["module_sha256"])
        audio = read(ext, "/usr/bin/joyaudio", spec["joystick_volume"]["binary_sha256"])

    table, = module.get_section_by_name(".symtab").get_symbol_by_name("keypad_scancodes")
    start = table["st_value"]
    table_data = module.get_section(table["st_shndx"]).data()[start:start + table["st_size"]]
    check(len(table_data) == 264 and len(spec["rows"]) == 22, "Unexpected full table extent")
    for row, record in enumerate(struct.iter_unpack("<III", table_data)):
        expected = spec["rows"][row]
        check(record == (expected["gpio"], expected["code"], expected["flag"])
              and table_data[row * 12:(row + 1) * 12].hex() == expected["source_bytes"]
              and expected["bank"] == chr(ord("A") + record[0] // 32)
              and expected["bit"] == record[0] % 32, f"Row {row} differs")
        print(row, expected["source_bytes"], *record)

    if args.comparator:
        data = args.comparator.read_bytes()
        comp = spec["comparator"]
        check(hashlib.sha256(data).hexdigest() == comp["module_sha256"], "Wrong comparator digest")
        section = ELFFile(io.BytesIO(data)).get_section_by_name(".data").data()
        offset = comp["data_offset"]
        rows = list(struct.iter_unpack("<III", section[offset:offset + 17 * 12]))
        check(rows == [(spec["rows"][i]["gpio"], code, 1) for i, code in enumerate(comp["key_codes"])],
              "Comparator table differs")
        print("Comparator agrees on all 17 primary GPIOs and polarity")

    text = audio.get_section_by_name(".text")
    base = text["sh_addr"]
    for insn in Cs(CS_ARCH_ARM, CS_MODE_ARM).disasm(text.data()[0x1057c - base:0x105c8 - base], 0x1057c):
        print(f"{insn.address:05x} {insn.mnemonic:8} {insn.op_str}")


if __name__ == "__main__":
    main()
