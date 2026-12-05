#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Execute linked ARM GPIO callbacks against a synthetic three-word register model."""
import argparse
from pathlib import Path
import struct

from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn import UC_MEM_READ, UC_MODE_ARM, Uc
from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_LR, UC_ARM_REG_PC
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_SP

BASE = 0xb01b0018
OUTEN, INEN, DAT = range(BASE, BASE + 12, 4)
CONTEXT, STACK, END = 0x10000, 0x11000, 0x12000


def word(value):
    return struct.pack("<I", value)


def run(vmlinux, function, pin, initial, sticky=None):
    cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    with vmlinux.open("rb") as file:
        elf = ELFFile(file)
        table = elf.get_section_by_name(".symtab")
        symbols = {sym.name: sym["st_value"] for sym in table.iter_symbols()}
        text = elf.get_section_by_name(".text")
        addr = text["sh_addr"]
        lower = addr & ~4095
        upper = (addr + text["sh_size"] + 4095) & ~4095
        cpu.mem_map(lower, upper - lower)
        cpu.mem_write(addr, text.data())

    cpu.mem_map(CONTEXT, 0x3000)
    cpu.mem_map(BASE & ~4095, 4096)
    cpu.mem_write(CONTEXT, word(BASE))
    for address, value in initial.items():
        cpu.mem_write(address, word(value))
    observed = []

    def helper(uc, address, size, data):
        # Model only the software context lookup. No register action here.
        uc.reg_write(UC_ARM_REG_R0, CONTEXT)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def access(uc, kind, address, size, value, data):
        assert address in initial and size == 4, (address, size)
        if kind == UC_MEM_READ:
            if address == sticky:
                uc.mem_write(address, word(initial[address]))
            observed.append(("read", address))
        else:
            observed.append(("write", address, value))

    lookup = symbols["gpiochip_get_data"]
    cpu.hook_add(UC_HOOK_CODE, helper, begin=lookup, end=lookup)
    cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, access,
                 begin=BASE & ~4095, end=(BASE & ~4095) + 4095)
    cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
    cpu.reg_write(UC_ARM_REG_SP, STACK + 4096)
    cpu.reg_write(UC_ARM_REG_LR, END)
    cpu.reg_write(UC_ARM_REG_R1, pin)
    cpu.emu_start(symbols[function], END, count=500)
    assert cpu.reg_read(UC_ARM_REG_PC) == END, "callback did not return"
    result = struct.unpack("<i", word(cpu.reg_read(UC_ARM_REG_R0)))[0]
    return result, observed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vmlinux", type=Path)
    image = parser.parse_args().vmlinux
    direction = "rg35xx_dpad_direction_input"
    get = "rg35xx_dpad_get"
    for pin in range(22, 26):
        bit = 1 << pin
        initial = {OUTEN: 0xa5a51441 | bit, INEN: 0x40000040 & ~bit, DAT: bit}
        expected = [("read", OUTEN), ("write", OUTEN, initial[OUTEN] & ~bit),
                    ("read", OUTEN), ("read", INEN), ("write", INEN, initial[INEN] | bit),
                    ("read", INEN)]
        assert run(image, direction, pin, initial) == (0, expected)
        assert run(image, direction, pin, initial, sticky=OUTEN) == (-5, expected[:3])
        assert run(image, direction, pin, initial, sticky=INEN) == (-5, expected)
        assert run(image, get, pin, initial) == (1, [("read", DAT)])
        assert run(image, get, pin, dict(initial) | {DAT: 0}) == (0, [("read", DAT)])
        configured = dict(initial) | {OUTEN: initial[OUTEN] & ~bit, INEN: initial[INEN] | bit}
        assert run(image, direction, pin, configured) == (0, [("read", OUTEN), ("read", INEN)])
    for pin in (0, 21, 26, 31, 32, 0xffffffff):
        assert run(image, direction, pin, initial) == (-22, [])
        assert run(image, get, pin, initial) == (-22, [])
    print("PASS linked ARM callbacks: four pins, exact RMW order/masks, sticky errors, "
          "already-configured paths, raw input levels and six invalid offsets")
    print("Synthetic MMIO and software-context shim. No board behavior inferred.")


if __name__ == "__main__":
    main()
