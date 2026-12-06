#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Test the target driver's linked ARM instructions with synthetic SD2/DMA MMIO."""
import argparse
import hashlib
import json
from pathlib import Path
import struct

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MODE_ARM
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
    UC_ARM_REG_R3, UC_ARM_REG_SP,
)

SD, DMA, CMU, PADS = 0xb0238000, 0xb0260100, 0xb0160000, 0xb01b0000
STK, STOP, BUFFER, DEV = 0x3000000, 0x3010000, 0x3011000, 0x3013000
TEI, TEIE, DAT0 = 0x20, 0x40, 0x80
R = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
SEQUENCE = [0, 8, 55, 41, 2, 3, 9, 7, 13, 55, 51, 17]
SCR = bytes.fromhex("0205000000000000")
HERE = Path(__file__).resolve().parent


def sectors(path, oracle):
    with path.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == oracle["image_sha256"]
        size = oracle["size"]
        stream.seek((oracle["lba"] - 1) * size)
        previous, expected, following = (stream.read(size) for _ in range(3))
    reversed_words = b"".join(expected[i:i + 4][::-1] for i in range(0, size, 4))
    controls = {"previous_lba": previous, "next_lba": following, "reversed_each_32bit_word": reversed_words}
    digest = lambda b: hashlib.sha256(b).hexdigest()
    assert len(expected) == size and digest(expected) == oracle["sha256"]
    assert {k: digest(v) for k, v in controls.items()} == oracle["controls"]
    assert all(len(b) == size and b != expected for b in controls.values())
    return expected, controls


def run(vmlinux, expected, fault):
    with vmlinux.open("rb") as stream:
        elf = ELFFile(stream)
        symbols = {sym.name: sym["st_value"] for sym in elf.get_section_by_name(".symtab").iter_symbols()
                   if sym["st_value"]}
        loads = [(seg["p_vaddr"], seg["p_memsz"], seg.data()) for seg in elf.iter_segments()
                 if seg["p_type"] == "PT_LOAD" and seg["p_memsz"]]
    machine = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    pages = set()
    for start, size, data in loads:
        for page in range(start & ~4095, (start + size + 4095) & ~4095, 4096):
            if page not in pages:
                machine.mem_map(page, 4096)
                pages.add(page)
        machine.mem_write(start, data)
    for page in (SD, DMA & ~4095, CMU, PADS):
        machine.mem_map(page, 4096)
    machine.mem_map(STK, 0x20000)

    resources = {
        "sd2": SD, "dma0": DMA, "devpll": CMU + 4, "sd2clk": CMU + 0x58,
        "gates-reset": CMU + 0xa0, "pads": PADS + 0x4c, "power-status": PADS + 0x100,
    }
    registers = {
        CMU + 4: 0x1164, CMU + 0x58: 0xb, CMU + 0xa0: 0x100413be,
        CMU + 0xa8: 0xffbfffff, PADS + 0x4c: 0x40100008,
        PADS + 0x64: 0x0203e001, PADS + 0x68: 0x654, PADS + 0x100: 0x113301,
        SD + 8: 0x00040ca8, DMA + 0x24: 0,
    }
    writable_sd = {0, 4, 8, 0xc, 0x10, 0x2c, 0x30, 0x34}
    writable_dma = {0, 4, 8, 0xc, 0x10, 0x1c, 0x20, 0x24, 0x28, 0x40}
    trace, result, messages = [], [], []
    rca = 0x12340000
    irq = {}
    time = 0

    if fault == "power-off":
        registers[PADS + 0x100] &= ~0x1000

    def reg(address):
        return registers.get(address, 0)

    def word(address, value):
        machine.mem_write(address, struct.pack("<I", value))

    def string(address):
        return bytes(machine.mem_read(address, 256)).split(b"\0", 1)[0].decode(errors="replace")

    def mmio_read(_, access, address, size, value, user_data):
        assert size == 4 and address != SD + 0x28, f"unexpected MMIO read {address:#x}"
        word(address, reg(address))

    def mmio_write(_, access, address, size, value, user_data):
        assert size == 4
        assert (address in (CMU + 0x58, CMU + 0xa8) or address - SD in writable_sd or
                address - DMA in writable_dma), f"unexpected MMIO write {address:#x}"
        if address == CMU + 0xa8:
            assert (reg(address) ^ value) in (0, 0x200)
            if not value & 0x200:
                registers[SD + 4] = registers[SD + 8] = 0
        if address == CMU + 0x58:
            assert value in (0xb, 0x10c)
        if address == SD + 8:
            assert value in (TEI, TEIE)
            registers[address] = (reg(address) & ~(TEIE | (value & TEI))) | (value & TEIE)
            return
        registers[address] = value
        if address != SD + 4 or not value & 0x80:
            return
        mode = value & 15
        if mode == 8:
            registers[address] &= ~0x80
            return
        assert len(trace) < len(SEQUENCE)
        op, arg = reg(SD + 0xc), reg(SD + 0x10)
        assert SEQUENCE[len(trace)] == op
        trace.append(op)
        reply = {8: 0x1aa, 55: 0x20, 41: 0xc0ff8000, 3: rca, 13: 0x900, 51: 0x900, 17: 0x900}
        state = DAT0 | 8
        if fault == "command-timeout" and op == 8:
            return
        if fault == "bad-r1" and op == 17:
            reply[17] |= 1 << 22
        if fault == "no-card" and op == 8:
            state |= 0x10
        if fault == "crc" and op == 51:
            state |= 2
        frame = (op << 40) | (reply.get(op, 0) << 8)
        registers[SD + 0x14] = frame & 0xffffffff
        registers[SD + 0x18] = frame >> 32
        registers[address] &= ~0x80
        registers[SD + 8] = state | TEI | (reg(SD + 8) & TEIE)
        if op not in (51, 17):
            assert mode in (0, 1, 2)
            return
        assert mode == 4 and reg(SD) == 0x4c0
        assert arg == (4097 if op == 17 else 0)
        payload = SCR if op == 51 else expected
        assert reg(DMA) == 0x80804 and reg(DMA + 4) == SD + 0x28
        assert reg(DMA + 8) == BUFFER and reg(DMA + 0x24) == 1
        assert reg(DMA + 0xc) == reg(SD + 0x30) == 1
        assert reg(DMA + 0x10) == reg(SD + 0x2c) == reg(SD + 0x34) == len(payload)
        assert not reg(DMA + 0x1c) and not reg(DMA + 0x20)
        if fault == "dma-timeout" and op == 51:
            return
        registers[DMA + 0x24] = 0
        if fault != "stale" and not (fault == "stale-sector" and op == 17):
            machine.mem_write(BUFFER, payload + (b"!" if fault == "overrun" else b""))

    def answer(value=0):
        machine.reg_write(UC_ARM_REG_R0, value)
        machine.reg_write(UC_ARM_REG_PC, machine.reg_read(UC_ARM_REG_LR))

    helpers = ("devm_platform_ioremap_resource_byname", "platform_get_irq", "request_threaded_irq",
               "enable_irq", "free_irq", "dma_set_mask", "dma_set_coherent_mask", "dma_alloc_attrs",
               "ktime_get", "usleep_range_state", "__const_udelay", "msleep",
               "wait_for_completion_timeout", "complete", "_dev_notice", "_dev_err", "_printk")
    stubs = {symbols[name]: name for name in helpers if name in symbols}

    def kernel_call(_, address, size, user_data):
        nonlocal time
        call = stubs.get(address)
        if call is None:
            return
        a, b, c, d = (machine.reg_read(regnum) for regnum in R)
        if call == "devm_platform_ioremap_resource_byname":
            answer(resources[string(b)])
        elif call == "platform_get_irq":
            answer(76)
        elif call == "request_threaded_irq":
            irq.update(handler=b, dev=int.from_bytes(machine.mem_read(machine.reg_read(UC_ARM_REG_SP) + 4, 4), "little"))
            answer()
        elif call == "dma_alloc_attrs":
            word(c, BUFFER)
            answer(BUFFER)
        elif call == "ktime_get":
            time += 50000000
            machine.reg_write(UC_ARM_REG_R1, time >> 32)
            answer(time & 0xffffffff)
        elif call == "wait_for_completion_timeout":
            if fault == "irq-timeout":
                answer()
                return
            assert reg(SD + 8) & TEIE
            machine.reg_write(UC_ARM_REG_R0, 76)
            machine.reg_write(UC_ARM_REG_R1, irq["dev"])
            machine.reg_write(UC_ARM_REG_PC, irq["handler"])
        elif call == "_printk":
            fmt = string(a)
            if "TF1 RESULT" in fmt:
                result.append(("FAIL", string(b), c, struct.unpack("<i", struct.pack("<I", d))[0])
                              if "FAIL" in fmt else ("PASS", b))
            answer()
        elif call in ("_dev_notice", "_dev_err"):
            messages.append(string(b))
            answer()
        else:
            answer()

    for address in stubs:
        machine.hook_add(UC_HOOK_CODE, kernel_call, begin=address, end=address)
    for start in (SD, DMA & ~4095, CMU, PADS):
        machine.hook_add(UC_HOOK_MEM_READ, mmio_read, begin=start, end=start + 4095)
        machine.hook_add(UC_HOOK_MEM_WRITE, mmio_write, begin=start, end=start + 4095)
    machine.reg_write(UC_ARM_REG_SP, STOP - 16)
    machine.reg_write(UC_ARM_REG_LR, STOP)
    machine.reg_write(UC_ARM_REG_R0, DEV)
    machine.emu_start(symbols["tf1_probe"], STOP, count=4000000)
    assert machine.reg_read(UC_ARM_REG_PC) == STOP, f"ARM instructions did not return in {fault}"
    assert len(result) == 1, (fault, result, messages, trace)
    assert reg(CMU + 0x58) == 0xb and not reg(DMA + 0x24) and not reg(SD + 8) & TEIE
    return dict(result=result[0], commands=trace)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vmlinux", type=Path)
    parser.add_argument("image", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    oracle = json.loads((HERE / "oracle.json").read_text())
    expected, controls = sectors(args.image, oracle)
    tests = {
        "nominal": (expected, ("PASS", oracle["lba"])),
        "no-card": (expected, ("FAIL", "card command", 8, -84)),
        "command-timeout": (expected, ("FAIL", "card command", 8, -110)),
        "power-off": (expected, ("FAIL", "inherited power/pads", 0, -19)),
        "irq-timeout": (expected, ("FAIL", "SD2 data IRQ", 51, -110)),
        "dma-timeout": (expected, ("FAIL", "DMA completion", 51, -110)),
        "crc": (expected, ("FAIL", "SD2 data IRQ", 51, -84)),
        "bad-r1": (expected, ("FAIL", "SD2 data IRQ", 17, -71)),
        "stale": (expected, ("FAIL", "DMA completion", 51, -5)),
        "stale-sector": (expected, ("FAIL", "DMA completion", 17, -5)),
        "overrun": (expected, ("FAIL", "DMA completion", 51, -5)),
        **{k: (v, ("FAIL", "sector SHA-256", 17, -74)) for k, v in controls.items()},
    }
    report = {}
    for fault, (data, wanted) in tests.items():
        observed = run(args.vmlinux, data, fault)
        assert observed["result"] == wanted, (fault, observed, wanted)
        if fault == "nominal":
            assert observed["commands"] == SEQUENCE
        report[fault] = observed
        print(f"{fault}: {wanted}", flush=True)
    if args.out:
        args.out.write_text(json.dumps({"kind": "synthetic-MMIO-linked-ARM", "tests": report}, indent=2) + "\n")


if __name__ == "__main__":
    main()
