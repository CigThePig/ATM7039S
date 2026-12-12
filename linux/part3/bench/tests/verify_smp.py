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
        self.stuck = set()
        for reg in (MAILBOX, SPS, CORECTL, DEVRST1):
            self.map(reg, 4)
        for page in {reg & ~4095 for reg in self.values}:
            self.cpu.hook_add(UC_HOOK_MEM_READ, self.read_mmio, begin=page, end=page + 4095)
            self.cpu.hook_add(UC_HOOK_MEM_WRITE, self.write_mmio, begin=page, end=page + 4095)
        for name in ("__loop_const_udelay", "arch_smp_send_reschedule", "_printk", "complete",
                     "wait_for_completion_timeout", "panic", "ktime_get"):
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
        if address in self.stuck:
            return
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
        elif name == "ktime_get":
            cpu.reg_write(UC_ARM_REG_R1, 0)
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
        """Disarm, address, flag; after entry the flag and then the address are cleared."""
        entry = self.symbols["secondary_startup"] - 0xc0000000
        address = MAILBOX + (hwid - 1) * 4
        return [(address + 12, 0), (address, entry), (address + 12, 0x55aa), (address + 12, 0), (address, 0)]

    def report(self, cpu):
        """struct atm7039s_cpu_report: stage, result, addr0, flag0, addr1, flag1, sps0, sps1,
        corectl0, corectl1, entry_us (u32 each), powered_before (bool)."""
        raw = self.cpu.mem_read(self.symbols["atm7039s_report"] + 48 * cpu, 48)
        stage, result, *words = struct.unpack("<Ii9IB3x", bytes(raw))
        return dict(stage=STAGES[stage], result=result, addr1=words[2], flag1=words[3],
                    sps=(words[4], words[5]), corectl=(words[6], words[7]), powered_before=bool(raw[44]))


STAGES = ["not-attempted", "refused", "mailbox", "power", "debug-reset", "armed", "entered", "no-entry"]
ROM_WFE = 0x2222


def verify(vmlinux):
    passed = []

    # Positive: the OBS-003 handoff state, with the ATM7051-style ROM marker in every flag slot.
    dev = Launch(vmlinux)
    for hwid in (1, 2, 3):
        dev.values[MAILBOX + 12 + (hwid - 1) * 4] = ROM_WFE
    assert dev.boot(1) == 0
    assert dev.writes == [(MAILBOX + 12, 0), (DEVRST1, 0xdfefffff), (DEVRST1, 0xffefffff)] + dev.expected_mailbox(1)
    assert dev.report(1)["flag1"] == 0 and dev.report(1)["stage"] == "armed"
    dev.writes.clear()
    assert dev.boot(2) == 0
    assert dev.writes == [(MAILBOX + 16, 0), (CORECTL, 0xbf), (SPS, 0x00113321), (CORECTL, 0xbf),
                          (CORECTL, 0xff)] + dev.expected_mailbox(2)
    assert dev.report(2)["sps"] == (0x00113301, 0x00313321) and dev.report(2)["corectl"] == (0xff, 0xff)
    dev.writes.clear()
    assert dev.boot(3) == 0
    assert dev.writes == [(MAILBOX + 20, 0), (CORECTL, 0x7f), (SPS, 0x00313361), (CORECTL, 0x7f),
                          (CORECTL, 0xff)] + dev.expected_mailbox(3)
    assert dev.ipis == [1, 2, 3]
    passed.append("three cores from the OBS-003 handoff state with a ROM ready marker in every flag slot")

    # Stale BOOT flags must be cleared before ANY power/reset release, including
    # CPU2/3 when powered off or acknowledged but held in reset.
    for hwid in (1, 2, 3):
        for powered in ((False, True) if hwid > 1 else (True,)):
            dev = Launch(vmlinux)
            slot = MAILBOX + (hwid - 1) * 4
            dev.values[slot + 12] = 0x55aa
            dev.values[slot] = 0x1234
            if powered and hwid > 1:
                dev.values[SPS] |= 1 << (19 + hwid)
                dev.values[CORECTL] &= ~(1 << (4 + hwid))
            assert dev.boot(hwid) == 0
            assert dev.writes[0] == (slot + 12, 0)
            assert dev.writes[-5:] == dev.expected_mailbox(hwid)
    passed.append("stale flags cleared before power/reset release on every secondary")

    # Negative: power acknowledgement timeout keeps that core in reset; the next core is still attempted.
    dev = Launch(vmlinux)
    dev.power_ack = False
    assert dev.boot(2) == -110
    assert dev.writes == [(MAILBOX + 16, 0), (CORECTL, 0xbf), (SPS, 0x00113321)] and not dev.ipis
    assert dev.report(2)["stage"] == "power" and dev.report(2)["result"] == -110
    assert dev.boot(3) == -110 and dev.writes[3:] == [(MAILBOX + 20, 0), (CORECTL, 0x3f), (SPS, 0x00113361)] and not dev.ipis
    passed.append("SPS acknowledgement timeout: core held in reset, never armed, reported at the power stage")

    # Already acknowledged but held in reset: the vendor post-power release, no SPS write.
    dev = Launch(vmlinux)
    dev.values[SPS] = 0x00313321
    dev.values[CORECTL] = 0xbb
    assert dev.boot(2) == 0
    assert dev.writes[:3] == [(MAILBOX + 16, 0), (CORECTL, 0xbf), (CORECTL, 0xff)] and dev.report(2)["powered_before"]
    passed.append("powered core held in reset is released with clock first")

    # Negative: a flag slot that cannot be cleared is never armed.
    dev = Launch(vmlinux)
    dev.values[MAILBOX + 12] = ROM_WFE
    dev.stuck.add(MAILBOX + 12)
    assert dev.boot(1) == -5 and not dev.ipis
    assert (MAILBOX, dev.symbols["secondary_startup"] - 0xc0000000) not in dev.writes
    assert dev.report(1)["stage"] == "mailbox"
    assert dev.writes == [(MAILBOX + 12, 0)]
    for hwid in (2, 3):
        dev = Launch(vmlinux)
        slot = MAILBOX + 12 + (hwid - 1) * 4
        dev.values[slot] = 0x55aa
        dev.stuck.add(slot)
        assert dev.boot(hwid) == -5 and not dev.ipis
        assert dev.writes == [(slot, 0)]
    passed.append("unclearable flag slot: no power/reset writes or arming")

    # Negative: an address slot that does not read back is retired and not flagged.
    dev = Launch(vmlinux)
    dev.stuck.add(MAILBOX + 4)
    assert dev.boot(2) == -5 and not dev.ipis and (MAILBOX + 16, 0x55aa) not in dev.writes
    passed.append("unverified address slot: flag never set")

    # Negative: an armed core that never enters halts with the startup data intact.
    dev = Launch(vmlinux)
    dev.secondary_ack = False
    dev.boot(1)
    assert dev.panics == 1 and dev.writes[-5:] == dev.expected_mailbox(1)
    assert dev.ipis == [1] and dev.report(1)["stage"] == "no-entry" and dev.report(1)["result"] == -110
    dev.call("atm7039s_smp_secondary_init", 1)
    assert dev.debug_completions == 0
    passed.append("secondary-entry timeout halts before ARM reclaims startup data, reported as no-entry")

    # Negative: prepare did not complete (resources, SCU): every core is refused without MMIO.
    dev = Launch(vmlinux)
    dev.cpu.mem_write(dev.symbols["atm7039s_smp_ready"], b"\x00")
    assert dev.boot(1) == -19 and dev.boot(2) == -19 and not dev.writes and not dev.ipis
    assert dev.report(1)["stage"] == "refused"
    passed.append("prepare failure refuses every core without register access")

    dev = Launch(vmlinux)
    dev.word(dev.symbols["atm7039s_expected_cpu"], 2)
    dev.call("atm7039s_smp_secondary_init", 1)
    dev.call("atm7039s_smp_secondary_init", 2)
    assert dev.debug_completions == 1 and dev.report(2)["stage"] == "entered"
    passed.append("completion only from the expected CPU")

    return dict(scope="linked ARM CPU launch code with synthetic MMIO and IPI/completion stubs", passed=passed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vmlinux", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = json.dumps(verify(args.vmlinux), indent=2) + "\n"
    if args.out:
        args.out.write_text(result)
    print(result, end="")
