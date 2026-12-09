#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Check the linked ATM7039S CPU launch code with synthetic registers and an IPI stub."""

import argparse
import json
from pathlib import Path
import struct

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MODE_ARM
from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
                               UC_ARM_REG_R8, UC_ARM_REG_SP)

MAILBOX, SPS, CORECTL, DEVRST1 = 0xb0168050, 0xb01b0100, 0xb016009c, 0xb01600ac
STACK, STOP = 0x03000000, 0x03001000


class Launch:
    def __init__(self, vmlinux):
        self.cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        self.pages = set()
        with vmlinux.open("rb") as stream:
            elf = ELFFile(stream)
            self.symbols = {s.name: s["st_value"] for s in elf.get_section_by_name(".symtab").iter_symbols()
                            if s["st_value"]}
            for seg in elf.iter_segments():
                if seg["p_type"] == "PT_LOAD" and seg["p_memsz"]:
                    self.map(seg["p_vaddr"], seg["p_memsz"])
                    self.cpu.mem_write(seg["p_vaddr"], seg.data())
        self.map(STACK, 8192)
        self.values = {SPS: 0x00113301, CORECTL: 0xff, DEVRST1: 0xffefffff,
                       **{MAILBOX + offset: 0 for offset in range(0, 24, 4)}}
        self.writes, self.ipis = [], []
        self.debug_completions = 0
        self.panics = 0
        self.power_ack, self.secondary_ack = True, True
        for reg in (MAILBOX, SPS, CORECTL, DEVRST1):
            self.map(reg, 4)
        for page in {reg & ~4095 for reg in self.values}:
            self.cpu.hook_add(UC_HOOK_MEM_READ, self.read_mmio, begin=page, end=page + 4095)
            self.cpu.hook_add(UC_HOOK_MEM_WRITE, self.write_mmio, begin=page, end=page + 4095)
        for name in ("__loop_const_udelay", "arch_smp_send_reschedule", "_printk", "complete",
                     "wait_for_completion_timeout", "panic"):
            address = self.symbols[name]
            self.cpu.hook_add(UC_HOOK_CODE, self.stub, name, begin=address, end=address)
        for name, value in (("atm7039s_boot", MAILBOX), ("atm7039s_sps", SPS),
                            ("atm7039s_corectl", CORECTL), ("atm7039s_devrst1", DEVRST1)):
            self.word(self.symbols[name], value)
        self.cpu.mem_write(self.symbols["atm7039s_smp_ready"], b"\x01")
        self.cpu.mem_write(self.symbols["__cpu_logical_map"], struct.pack("<4I", 0, 1, 2, 3))
        if "__fixup_pv_table" in self.symbols:
            # The linked kernel still contains the placeholder offsets from head.S.
            self.cpu.reg_write(UC_ARM_REG_R8, 0)  # ATM7039S physical DDR base
            self.call("__fixup_pv_table", 0)

    def map(self, address, size):
        for page in range(address & ~4095, (address + size + 4095) & ~4095, 4096):
            if page not in self.pages:
                self.cpu.mem_map(page, 4096)
                self.pages.add(page)

    def word(self, address, value):
        self.cpu.mem_write(address, struct.pack("<I", value))

    def read_mmio(self, cpu, access, address, size, value, user):
        assert size == 4 and address in self.values, f"Unexpected MMIO read {address:#x}"
        self.word(address, self.values[address])

    def write_mmio(self, cpu, access, address, size, value, user):
        assert size == 4 and address in self.values, f"Unexpected MMIO write {address:#x}"
        self.writes.append((address, value))
        self.values[address] = value
        if address == SPS and self.power_ack:
            self.values[address] |= (value & 0x60) << 16

    def stub(self, cpu, address, size, name):
        ret = 0
        if name == "arch_smp_send_reschedule":
            hwid = cpu.reg_read(UC_ARM_REG_R0)
            slot = MAILBOX + (hwid - 1) * 4
            assert self.values[slot + 12] == 0x55aa
            self.ipis.append(hwid)
        elif name == "wait_for_completion_timeout":
            ret = int(self.secondary_ack)
        elif name == "complete":
            self.debug_completions += 1
        elif name == "panic":
            self.panics += 1
            cpu.reg_write(UC_ARM_REG_PC, STOP)
            return
        cpu.reg_write(UC_ARM_REG_R0, ret)
        cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

    def call(self, symbol, core):
        cpu = self.cpu
        cpu.reg_write(UC_ARM_REG_R0, core)
        cpu.reg_write(UC_ARM_REG_R1, 0)
        cpu.reg_write(UC_ARM_REG_SP, STOP - 16)
        cpu.reg_write(UC_ARM_REG_LR, STOP)
        cpu.emu_start(self.symbols[symbol], STOP, count=1000000)
        assert cpu.reg_read(UC_ARM_REG_PC) == STOP, symbol
        return struct.unpack("<i", struct.pack("<I", cpu.reg_read(UC_ARM_REG_R0)))[0]

    def boot(self, cpu):
        return self.call("atm7039s_smp_boot_secondary", cpu)

    def expected_mailbox(self, hwid):
        entry = self.symbols["secondary_startup"] - 0xc0000000
        address = MAILBOX + (hwid - 1) * 4
        return [(address, entry), (address + 12, 0x55aa), (address + 12, 0), (address, 0)]


def verify(vmlinux):
    dev = Launch(vmlinux)
    assert dev.boot(1) == 0
    assert dev.writes == [(DEVRST1, 0xdfefffff), (DEVRST1, 0xffefffff)] + dev.expected_mailbox(1)
    dev.writes.clear()
    assert dev.boot(2) == 0
    assert dev.writes == [(CORECTL, 0xbf), (SPS, 0x00113321), (CORECTL, 0xbf),
                          (CORECTL, 0xff)] + dev.expected_mailbox(2)
    dev.writes.clear()
    assert dev.boot(3) == 0
    assert dev.writes == [(CORECTL, 0x7f), (SPS, 0x00313361), (CORECTL, 0x7f),
                          (CORECTL, 0xff)] + dev.expected_mailbox(3)
    assert dev.ipis == [1, 2, 3]

    dev = Launch(vmlinux)
    dev.power_ack = False
    assert dev.boot(2) == -110
    assert dev.writes == [(CORECTL, 0xbf), (SPS, 0x00113321)] and not dev.ipis
    assert dev.boot(3) == -19 and len(dev.writes) == 2

    dev = Launch(vmlinux)
    dev.secondary_ack = False
    dev.boot(1)
    assert dev.panics == 1 and dev.writes[-4:] == dev.expected_mailbox(1)
    assert dev.ipis == [1]
    dev.call("atm7039s_smp_secondary_init", 1)
    assert dev.debug_completions == 0

    dev = Launch(vmlinux)
    dev.values[MAILBOX + 12] = 0x55aa
    assert dev.boot(1) == -16 and dev.boot(2) == -19 and not dev.writes and not dev.ipis

    dev = Launch(vmlinux)
    dev.word(dev.symbols["atm7039s_expected_cpu"], 2)
    dev.call("atm7039s_smp_secondary_init", 1)
    dev.call("atm7039s_smp_secondary_init", 2)
    assert dev.debug_completions == 1

    return dict(scope="linked ARM CPU launch code with synthetic MMIO and IPI/completion stubs",
                passed=["three CPU mailboxes and ordered CMU/SPS operations", "SPS acknowledgement timeout",
                        "secondary-entry timeout halts before ARM reclaims startup data", "busy mailbox refusal",
                        "completion only from the expected CPU"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vmlinux", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = json.dumps(verify(args.vmlinux), indent=2) + "\n"
    if args.out:
        args.out.write_text(result)
    print(result, end="")
