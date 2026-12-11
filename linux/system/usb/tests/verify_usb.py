#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Check the linked L0-USB glue code (0008 + 0010) with synthetic registers.

Runs the ARM code from vmlinux under unicorn: the PHY callbacks the DWC3 core calls after
its soft resets, and the removal cleanup. Every MMIO access is checked against the glue's
four windows and recorded in order. The expected PHY values, their order and the VDCTRL
strobe protocol are written out here from the vendor 3.10 core.c (dwc3_core_init() analog
values for IC_ATM7059A, dwc3_phy_init(DWC3_MODE_DEVICE), setphy() at 0xb040ce00/0xb040ce10),
not derived from the patch. The analog register offsets (ANA02 ... PAGE1_REG0B) are the ones
the 0008 review took from the vendor headers; they are not re-derived here.
"""

import argparse
import json
from pathlib import Path
import struct

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MODE_ARM
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R8, UC_ARM_REG_SP

PHY, PHY_SIZE = 0xb040cd00, 0x120
USBPLL, USBECS, SPS = 0xb0160080, 0xb0168080, 0xb01b0100
DEBUG_LDO = PHY + 0x20
STACK, STOP = 0x03000000, 0x03001000
GLUE, FAKE_PHY, FAKE_PDEV = 0x04000000, 0x04001000, 0x04002000
# struct atm7039s_dwc3 (32-bit ARM): dev, phy, usbpll, usbecs, sps, reset, usb2 (pointers), slew,
# initial_usbpll, initial_usbecs, initial_debug_ldo, programmed_power_on, programmed_after_reset (u32),
# powered_here (bool).
FIELDS = dict(phy=4, usbpll=8, usbecs=12, sps=16, slew=28, initial_usbpll=32, initial_usbecs=36,
              initial_debug_ldo=40, programmed_power_on=44, programmed_after_reset=48, powered_here=52)


def vendor_phy_writes(slew=2):
    """dwc3_core_init() analog block, then dwc3_phy_init(device) on ports 0 and 1 via setphy()."""
    analog = [(0x08, 0x6046), (0x38, 0x2010), (0x3c, 0x8000), (0x68, 0), (0x88, 0x13), (0x98, 0x4),
              (0x9c, 0x22ed), (0xa0, 0xf802), (0xa4, 0x3080), (0xac, 0x2030), (0x3c, 1 << 14)]
    page1, page0 = 0x80 | 0x20 | 0x10 | 0x08 | 0x03, 0x80 | 0x10 | 0x08 | 0x03
    device = [(0xf4, page1), (0xe0, 0x20 | 0x10 | 0x04 | 0x01), (0xf4, page1),
              (0xe1, slew << 5 | 0x08 | 0x04 | 0x03), (0xf4, page0), (0xe6, 0x80 | 0x40 | 0x08 | 0x03),
              (0xf4, page0), (0xe7, 0x70 | 0x01), (0xf4, page0), (0xe4, 0x97)]
    writes = [(PHY + off, value) for off, value in analog]
    for port in (0, 1):
        vdctrl = PHY + 0x100 + 0x10 * port
        for reg, value in device:
            v, lo, hi = value << 8, reg & 15, reg >> 4 & 15
            writes += [(vdctrl, v | lo | 0x10), (vdctrl, v | lo), (vdctrl, v | lo | 0x10),
                       (vdctrl, v | hi | 0x10), (vdctrl, v | hi), (vdctrl, v | hi | 0x10)]
    return writes


class Glue:
    def __init__(self, vmlinux, sps=0x00113301 | 1 << 10 | 1 << 14, usbpll=0x7f, usbecs=0xb0000000,
                 initial=dict(usbpll=0x00, usbecs=0x0000c000, debug_ldo=0), powered_here=False,
                 reset_result=0):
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
        self.values = {USBPLL: usbpll, USBECS: usbecs, SPS: sps,
                       **{PHY + off: 0 for off in range(0, PHY_SIZE, 4)}}
        self.values[DEBUG_LDO] = 1 << 20
        self.events = []
        self.reset_result = reset_result
        for page in {reg & ~4095 for reg in self.values}:
            self.map(page, 4096)
            self.cpu.hook_add(UC_HOOK_MEM_READ, self.read_mmio, begin=page, end=page + 4095)
            self.cpu.hook_add(UC_HOOK_MEM_WRITE, self.write_mmio, begin=page, end=page + 4095)
        for name in ("reset_control_assert", "of_platform_depopulate", "__loop_udelay", "__loop_const_udelay",
                     "arm_heavy_mb"):
            if name in self.symbols:
                address = self.symbols[name]
                self.cpu.hook_add(UC_HOOK_CODE, self.stub, name, begin=address, end=address)
        self.map(GLUE, 0x3000)
        # Every pointer-sized field of the fake phy and platform device points at the glue state,
        # so phy_get_drvdata() and platform_get_drvdata() find it whatever their offsets.
        self.cpu.mem_write(FAKE_PHY, struct.pack("<I", GLUE) * 1024)
        self.cpu.mem_write(FAKE_PDEV, struct.pack("<I", GLUE) * 1024)
        for field, value in (("phy", PHY), ("usbpll", USBPLL), ("usbecs", USBECS), ("sps", SPS), ("slew", 2),
                             ("initial_usbpll", initial["usbpll"]), ("initial_usbecs", initial["usbecs"]),
                             ("initial_debug_ldo", initial["debug_ldo"])):
            self.word(GLUE + FIELDS[field], value)
        self.cpu.mem_write(GLUE + FIELDS["powered_here"], bytes([int(powered_here)]))
        if "__fixup_pv_table" in self.symbols:
            self.cpu.reg_write(UC_ARM_REG_R8, 0)
            self.call("__fixup_pv_table", 0)

    def map(self, address, size):
        for page in range(address & ~4095, (address + size + 4095) & ~4095, 4096):
            if page not in self.pages:
                self.cpu.mem_map(page, 4096)
                self.pages.add(page)

    def word(self, address, value):
        self.cpu.mem_write(address, struct.pack("<I", value))

    def field(self, name):
        return struct.unpack("<I", bytes(self.cpu.mem_read(GLUE + FIELDS[name], 4)))[0]

    def read_mmio(self, cpu, access, address, size, value, user):
        assert size == 4 and address in self.values, f"Unexpected MMIO read {address:#x}"
        self.word(address, self.values[address])

    def write_mmio(self, cpu, access, address, size, value, user):
        assert size == 4 and address in self.values, f"Unexpected MMIO write {address:#x}"
        self.events.append(("w", address, value))
        self.values[address] = value

    def stub(self, cpu, address, size, name):
        ret = 0
        if name == "reset_control_assert":
            self.events.append(("reset-assert",))
            ret = self.reset_result
        elif name == "of_platform_depopulate":
            self.events.append(("depopulate",))
        cpu.reg_write(UC_ARM_REG_R0, ret & 0xffffffff)
        cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

    def call(self, symbol, argument):
        cpu = self.cpu
        cpu.reg_write(UC_ARM_REG_R0, argument)
        cpu.reg_write(UC_ARM_REG_SP, STOP - 16)
        cpu.reg_write(UC_ARM_REG_LR, STOP)
        cpu.emu_start(self.symbols[symbol], STOP, count=2000000)
        assert cpu.reg_read(UC_ARM_REG_PC) == STOP, symbol
        return struct.unpack("<i", struct.pack("<I", cpu.reg_read(UC_ARM_REG_R0)))[0]

    def writes(self):
        return [(a, v) for kind, *rest in self.events if kind == "w" for a, v in [rest]]


def verify(vmlinux):
    passed = []
    expected = vendor_phy_writes()

    glue = Glue(vmlinux)
    assert glue.call("atm7039s_usb2_power_on", FAKE_PHY) == 0
    assert glue.writes() == expected, "PHY power-on programming differs from the vendor sequence"
    assert glue.field("programmed_power_on") == 1 and glue.field("programmed_after_reset") == 0
    passed.append(f"power_on (after the core's DCTL soft reset): the vendor analog block and device-mode PHY "
                  f"on both ports, {len(expected)} writes in vendor order")

    glue.events.clear()
    assert glue.call("atm7039s_usb2_calibrate", FAKE_PHY) == 0
    assert glue.writes() == expected and glue.field("programmed_after_reset") == 1
    passed.append("calibrate (after the gadget-connect soft reset): the same programming again, counted apart")

    for writes in (expected,):
        assert not any(a in (USBPLL, USBECS, SPS) for a, _ in writes)
    passed.append("PHY callbacks touch only the glue PHY window: no PLL, power-domain or VBUS/ID writes")

    # Removal after this driver powered the domain: reset first, then PLL and LDO restored, domain off.
    glue = Glue(vmlinux, usbecs=0xb000c060 | 1 << 31 | 3 << 28, powered_here=True,
                initial=dict(usbpll=0x00, usbecs=0x0000c000, debug_ldo=0))
    glue.call("atm7039s_dwc3_remove", FAKE_PDEV)
    kinds = [e[0] for e in glue.events]
    assert kinds[:2] == ["depopulate", "reset-assert"], kinds
    assert glue.values[USBPLL] & 0x7f == 0 and glue.values[SPS] & 1 << 10 == 0
    assert glue.values[USBECS] & (1 << 31 | 3 << 28 | 1 << 15 | 1 << 14) == 0x0000c000
    assert glue.values[USBECS] & 0x60 == 0x60, "VBUS/ID sense bits must be left alone"
    assert DEBUG_LDO not in [a for a, _ in glue.writes()], "bias goes with the domain"
    assert glue.values[SPS] & ~(1 << 10) == (0x00113301 | 1 << 14) & ~(1 << 10)
    assert glue.field("powered_here") & 0xff == 0
    passed.append("remove: core removed, USB3 reset held, PLL enables, LDO, reference select and pull-ups "
                  "restored, power domain off (powered here); VBUS/ID bits untouched")

    # Removal when the domain was already on: it stays on, the bias is restored instead.
    glue = Glue(vmlinux, powered_here=False, initial=dict(usbpll=0x10, usbecs=0, debug_ldo=0))
    glue.call("atm7039s_dwc3_remove", FAKE_PDEV)
    assert glue.values[SPS] & 1 << 10 and glue.values[USBPLL] & 0x7f == 0x10
    assert glue.values[DEBUG_LDO] & 1 << 20 == 0
    passed.append("remove: a domain powered before the driver stays on; PLL enables and bias go back to "
                  "what probe found")

    # Negative: the reset cannot be held: nothing is written.
    glue = Glue(vmlinux, powered_here=True, reset_result=-22)
    glue.call("atm7039s_dwc3_remove", FAKE_PDEV)
    assert not glue.writes() and glue.values[SPS] & 1 << 10
    passed.append("remove with a reset error: no register is changed and the domain stays on")

    # Negative control: a different slew value changes exactly the 0xe1 data byte.
    other = vendor_phy_writes(slew=5)
    assert other != expected and sum(a != b for a, b in zip(other, expected)) == 12
    passed.append("negative control: the expected sequence is sensitive to the PHY slew field")

    return dict(scope="linked ARM USB glue callbacks and removal with synthetic MMIO and reset stubs",
                passed=passed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vmlinux", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = json.dumps(verify(args.vmlinux), indent=2) + "\n"
    if args.out:
        args.out.write_text(result)
    print(result, end="")
