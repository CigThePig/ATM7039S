#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Run the linked L0-BENCH SD2 driver's ARM instructions against synthetic SD2/DMA MMIO.

The kernel's own probe, write and read paths run in Unicorn, from the
packaged vmlinux. Two card/controller models are used:

  nominal     every data transfer delivers exactly its own payload
  held-unit   the PR #13 reading of December 6: the controller hands data to
              DMA0 in 128-byte units, and a partly read unit is delivered
              first by the next transfer (SD2 reset clears it in this model)

The held-unit model is a negative control for the post-SCR read, not a model
of the observed fault. The card also requires CMD12 after CMD18 and CMD13
to report transfer state. Fault runs check containment and idle probe.

    python verify_bench.py build/bench/kernel-bench/vmlinux koriki-v1.0.img --out result.json
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MODE_ARM
from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
                               UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tf1"))
from verify_tf1 import CMU, DAT0, DMA, PADS, SD, TEI, TEIE, sectors  # noqa: E402

STK, STOP, BUFFER, DEV, USER = 0x3000000, 0x3010000, 0x3011000, 0x3013000, 0x3020000
R = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
UNIT = 128
IDENTIFY = [0, 8, 55, 41, 2, 3, 9, 7, 13]
COMMANDS = {"N": IDENTIFY + [17, 17], "D": IDENTIFY + [55, 51, 17], "M": IDENTIFY + [18, 12, 13]}
EIO, EINVAL = -5, -22


def signed(value):
    return struct.unpack("<i", struct.pack("<I", value & 0xffffffff))[0]


class Bench:
    """One boot: probe once, then send requests to the misc device."""

    def __init__(self, vmlinux, sector, next_sector, scr, model="nominal", fault=None, fault_at=None):
        with vmlinux.open("rb") as stream:
            elf = ELFFile(stream)
            self.symbols = {s.name: s["st_value"] for s in elf.get_section_by_name(".symtab").iter_symbols()
                            if s["st_value"]}
            loads = [(seg["p_vaddr"], seg["p_memsz"], seg.data()) for seg in elf.iter_segments()
                     if seg["p_type"] == "PT_LOAD" and seg["p_memsz"]]
        self.cpu = cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        pages = set()
        for start, size, data in loads:
            for page in range(start & ~4095, (start + size + 4095) & ~4095, 4096):
                if page not in pages:
                    cpu.mem_map(page, 4096)
                    pages.add(page)
            cpu.mem_write(start, data)
        for page in (SD, DMA & ~4095, CMU, PADS):
            cpu.mem_map(page, 4096)
        cpu.mem_map(STK, 0x40000)
        self.media = {4097: sector, 4098: next_sector}
        self.scr, self.model, self.fault, self.fault_at = scr, model, fault, fault_at
        self.streaming = False
        self.isolated = False
        self.registers = {
            CMU + 4: 0x1164, CMU + 0x58: 0xb, CMU + 0xa0: 0x100413be,
            CMU + 0xa8: 0xffbfffff, PADS + 0x4c: 0x40100008,
            PADS + 0x64: 0x0203e001, PADS + 0x68: 0x654, PADS + 0x100: 0x113301,
            SD + 8: 0x00040ca8, DMA + 0x24: 0,
        }
        if fault == "power-off":
            self.registers[PADS + 0x100] &= ~0x1000
        self.trace, self.reads, self.writes, self.held, self.data_ops = [], [], [], [], 0
        self.misc, self.text, self.irq, self.time = None, b"", {}, 0
        self.printk = []
        self._hooks()

    # ---- synthetic SD2, DMA0 and CMU ----
    def reg(self, address):
        return self.registers.get(address, 0)

    def word(self, address, value):
        self.cpu.mem_write(address, struct.pack("<I", value))

    def string(self, address, limit=256):
        return bytes(self.cpu.mem_read(address, limit)).split(b"\0", 1)[0].decode(errors="replace")

    def deliver(self, payload, size):
        """What DMA0 receives for one transfer of `size` bytes."""
        if self.model == "nominal":
            return payload
        queue = b"".join(self.held) + payload + bytes(-len(payload) % UNIT)
        data = queue[:size]
        retired = size // UNIT
        rest = queue[retired * UNIT:]
        self.held = [rest[i:i + UNIT] for i in range(0, len(rest), UNIT)]
        return data

    def mmio_read(self, _, access, address, size, value, user):
        assert size == 4 and address != SD + 0x28, f"unexpected MMIO read {address:#x}"
        self.reads.append(address)
        self.word(address, self.reg(address))

    def mmio_write(self, _, access, address, size, value, user):
        writable_sd = {0, 4, 8, 0xc, 0x10, 0x2c, 0x30, 0x34}
        writable_dma = {0, 4, 8, 0xc, 0x10, 0x1c, 0x20, 0x24, 0x28, 0x40}
        assert size == 4
        assert (address in (CMU + 0x58, CMU + 0xa8) or address - SD in writable_sd or
                address - DMA in writable_dma), f"unexpected MMIO write {address:#x}"
        self.writes.append(address)
        if address == CMU + 0xa8:
            assert (self.reg(address) ^ value) in (0, 0x200)
            if not value & 0x200:
                self.isolated |= self.streaming or self.fault in ("stop-crc", "stop-busy", "stop-status")
                self.registers[SD + 4] = self.registers[SD + 8] = 0
                self.held = []
        if address == CMU + 0x58:
            assert value in (0xb, 0x10c)
        if address == SD + 8:
            assert value in (TEI, TEIE)
            self.registers[address] = (self.reg(address) & ~(TEIE | (value & TEI))) | (value & TEIE)
            return
        self.registers[address] = value
        if address != SD + 4 or not value & 0x80:
            return
        mode = value & 15
        if mode == 8:
            self.registers[address] &= ~0x80
            return
        op, arg = self.reg(SD + 0xc), self.reg(SD + 0x10)
        self.trace.append(op)
        reply = {8: 0x1aa, 55: 0x20, 41: 0xc0ff8000, 3: 0x12340000,
                 12: 0x900, 13: 0x900, 51: 0x900, 17: 0x900, 18: 0x900}
        state = DAT0 | 8
        if self.streaming and op != 12:
            raise AssertionError(f"CMD{op} while card still streaming")
        if op == 12:
            assert self.streaming and arg == 0 and mode == 3
            if self.fault == "stop-crc":
                state |= 1
            elif self.fault == "stop-busy":
                state &= ~DAT0
            else:
                self.streaming = False
        if op == 13:
            assert arg == 0x12340000
            if self.fault == "stop-status" and self.trace[-2] == 12:
                reply[13] = 0xa00 # DATA state, not ready
        data_op = op in (51, 17, 18)
        hit = data_op and self.fault_at == self.data_ops
        if self.fault == "no-card" and op == 8:
            state |= 0x10
        if self.fault == "crc" and hit:
            state |= 2
        frame = (op << 40) | (reply.get(op, 0) << 8)
        self.registers[SD + 0x14] = frame & 0xffffffff
        self.registers[SD + 0x18] = frame >> 32
        self.registers[address] &= ~0x80
        self.registers[SD + 8] = state | TEI | (self.reg(SD + 8) & TEIE)
        if not data_op:
            assert mode in (0, 1, 2) or op == 12
            return
        self.data_ops += 1
        assert mode == 4 and self.reg(SD) == 0x4c0
        blocks = 2 if op == 18 else 1
        if op == 51:
            assert arg == 0
            payload = self.scr
        elif op == 18:
            assert arg == 4097
            self.streaming = True
            payload = self.media[arg] + self.media[arg + 1]
        else:
            payload = self.media[arg]
        assert self.reg(DMA) == 0x80804 and self.reg(DMA + 4) == SD + 0x28
        assert self.reg(DMA + 8) == BUFFER and self.reg(DMA + 0x24) == 1
        assert self.reg(DMA + 0xc) == self.reg(SD + 0x30) == blocks
        assert self.reg(DMA + 0x10) == self.reg(SD + 0x2c) == self.reg(SD + 0x34) == len(payload) // blocks
        if self.fault == "dma-timeout" and hit:
            return
        self.registers[DMA + 0x24] = 0
        if not (self.fault == "stale" and hit):
            data = self.deliver(payload, len(payload))
            if op == 18 and self.fault == "repeat-first-block":
                data = data[:512] * 2
            self.cpu.mem_write(BUFFER, data)

    # ---- kernel helpers ----
    def answer(self, value=0):
        self.cpu.reg_write(UC_ARM_REG_R0, value & 0xffffffff)
        self.cpu.reg_write(UC_ARM_REG_PC, self.cpu.reg_read(UC_ARM_REG_LR))

    def stack(self, index):
        return int.from_bytes(self.cpu.mem_read(self.cpu.reg_read(UC_ARM_REG_SP) + 4 * index, 4), "little")

    def kernel_call(self, _, address, size, user):
        call = self.stubs.get(address)
        if call is None:
            return
        a, b, c, d = (self.cpu.reg_read(r) for r in R)
        resources = {"sd2": SD, "dma0": DMA, "devpll": CMU + 4, "sd2clk": CMU + 0x58,
                     "gates-reset": CMU + 0xa0, "pads": PADS + 0x4c, "power-status": PADS + 0x100}
        if call == "devm_platform_ioremap_resource_byname":
            self.answer(resources[self.string(b)])
        elif call == "platform_get_irq":
            self.answer(76)
        elif call == "request_threaded_irq":
            assert d & 0x00080000, "IRQ must be requested with IRQF_NO_AUTOEN"
            self.irq.update(handler=b, dev=self.stack(1))
            self.answer()
        elif call == "dma_alloc_attrs":
            self.word(c, BUFFER)
            self.answer(BUFFER)
        elif call == "ktime_get":
            self.time += 50000000
            self.cpu.reg_write(UC_ARM_REG_R1, self.time >> 32)
            self.answer(self.time & 0xffffffff)
        elif call == "wait_for_completion_timeout":
            if self.fault == "irq-timeout" and self.fault_at == self.data_ops - 1:
                self.answer()
                return
            assert self.reg(SD + 8) & TEIE
            self.cpu.reg_write(UC_ARM_REG_R0, 76)
            self.cpu.reg_write(UC_ARM_REG_R1, self.irq["dev"])
            self.cpu.reg_write(UC_ARM_REG_PC, self.irq["handler"])
        elif call == "misc_register":
            minor, name, fops = struct.unpack("<iII", self.cpu.mem_read(a, 12))
            mode, = struct.unpack("<H", self.cpu.mem_read(a + 36, 2))
            table = struct.unpack("<16I", self.cpu.mem_read(fops, 64))
            self.misc = dict(minor=minor, name=self.string(name), mode=mode,
                             read=self.symbols["tf1_read"] in table, write=self.symbols["tf1_write"] in table)
            self.answer()
        elif call == "arm_copy_from_user":
            self.cpu.mem_write(a, bytes(self.cpu.mem_read(b, c)))
            self.answer()
        elif call == "simple_read_from_buffer":
            available = self.stack(0)
            self.text = bytes(self.cpu.mem_read(d, available))
            self.answer(available)
        elif call == "_printk":
            self.printk.append(self.string(a)[2:])
            self.answer()
        else:
            self.answer()

    def _hooks(self):
        helpers = ("devm_platform_ioremap_resource_byname", "platform_get_irq", "request_threaded_irq",
                   "enable_irq", "disable_irq", "free_irq", "dma_set_mask", "dma_set_coherent_mask",
                   "dma_alloc_attrs", "dma_free_attrs", "ktime_get", "usleep_range_state", "msleep",
                   "wait_for_completion_timeout", "complete", "_dev_notice", "_dev_err", "_printk",
                   "misc_register", "__mutex_init", "mutex_lock", "mutex_unlock", "arm_copy_from_user",
                   "simple_read_from_buffer", "__init_swait_queue_head")
        self.stubs = {self.symbols[name]: name for name in helpers if name in self.symbols}
        for address in self.stubs:
            self.cpu.hook_add(UC_HOOK_CODE, self.kernel_call, begin=address, end=address)
        for start in (SD, DMA & ~4095, CMU, PADS):
            self.cpu.hook_add(UC_HOOK_MEM_READ, self.mmio_read, begin=start, end=start + 4095)
            self.cpu.hook_add(UC_HOOK_MEM_WRITE, self.mmio_write, begin=start, end=start + 4095)

    def call(self, function, *args):
        cpu = self.cpu
        cpu.reg_write(UC_ARM_REG_SP, STOP - 64)
        for index, value in enumerate(args[4:]):
            cpu.mem_write(STOP - 64 + 4 * index, struct.pack("<I", value))
        for register, value in zip(R, args):
            cpu.reg_write(register, value)
        cpu.reg_write(UC_ARM_REG_LR, STOP)
        cpu.emu_start(self.symbols[function], STOP, count=8000000)
        assert cpu.reg_read(UC_ARM_REG_PC) == STOP, f"{function} did not return"
        return signed(cpu.reg_read(UC_ARM_REG_R0))

    # ---- the misc device as userspace sees it ----
    def probe(self):
        assert self.call("tf1_probe", DEV) == 0
        assert not self.reads and not self.writes, "probe touched hardware registers"
        return self.misc

    def write(self, data):
        self.cpu.mem_write(USER, data)
        commands = len(self.trace)
        ret = self.call("tf1_write", USER + 0x100, USER, len(data), USER + 0x200)
        assert self.reg(CMU + 0x58) == 0xb and not self.reg(DMA + 0x24) and not self.reg(SD + 8) & TEIE, \
            "controller not returned to its inherited state"
        return ret, self.trace[commands:]

    def read(self):
        self.cpu.mem_write(USER + 0x200, bytes(8))
        assert self.call("tf1_read", USER + 0x100, USER + 0x400, 4096, USER + 0x200) >= 0
        return self.text.decode()


def lines(text, prefix):
    return [line for line in text.splitlines() if line.startswith(prefix)]


def classes_of(text):
    return [line.split()[1].removeprefix("class=") for line in text.splitlines()
            if line.startswith("read") and " class=" in line]


def scenario(vmlinux, sector, next_sector, scr, name, model, steps, fault=None, fault_at=None):
    bench = Bench(vmlinux, sector, next_sector, scr, model, fault, fault_at)
    misc = bench.probe()
    assert misc == dict(minor=255, name="atm7039s-tf1", mode=0o600, read=True, write=True), misc
    runs = []
    previous_text = ""
    for data, wanted_ret, wanted in steps:
        before = (len(bench.reads), len(bench.writes))
        ret, commands = bench.write(data)
        text = bench.read()
        assert ret == wanted_ret, (name, data, ret, text)
        if wanted is None:
            assert not commands, f"{name}: rejected write issued SD commands {commands}"
            assert before == (len(bench.reads), len(bench.writes)), f"{name}: rejected write touched MMIO"
            assert text == previous_text, f"{name}: rejected write erased a result"
        else:
            assert commands == COMMANDS[data.decode()][:len(commands)], (name, commands)
            if wanted_ret == 1:
                assert commands == COMMANDS[data.decode()], (name, commands)
            assert lines(text, "variant=")[0].startswith(f"variant={data.decode()}"), text
            if wanted_ret == 1:
                assert len(lines(text, "scr state=")) == (data == b"D"), text
                assert len(lines(text, "stop status=00000900")) == (data == b"M"), text
            if isinstance(wanted, list):
                assert classes_of(text) == wanted and "result=ok" in text, (name, text)
            else:
                assert f"result=fail stage={wanted}" in text and "disabled=1" in text, (name, text)
        runs.append(dict(write=data.decode(errors="replace"), ret=ret, commands=commands,
                         classes=classes_of(text), text=text))
        previous_text = text
    if fault in ("stop-crc", "stop-busy", "stop-status") or (fault == "irq-timeout" and fault_at == 4):
        assert bench.isolated and not bench.reg(CMU + 0xa8) & 0x200, "failed CMD18 was not isolated"
    return dict(misc=misc, runs=runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("vmlinux", type=Path)
    parser.add_argument("image", type=Path)
    parser.add_argument("--predictions", type=Path, required=True, help="PR #13 evidence/tf1-datapath.json")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    oracle = json.loads((HERE.parent / "tf1/oracle.json").read_text())
    sector, controls = sectors(args.image, oracle)
    dec6 = json.loads(args.predictions.read_text())["dec6_photograph"]
    # The card answers with the SCR transcribed from the December 6 photograph.
    scr = bytes.fromhex(dec6["transcription"]["scr"])
    held = b"".join([scr, bytes(120), sector[:384]])
    modeled = {hashlib.sha256(held).hexdigest(),
               hashlib.sha256(sector[384:] + sector[:384]).hexdigest(), oracle["sha256"]}
    assert modeled == set(dec6["predictions_for_next_trial"].values()), \
        "The held-unit model no longer reproduces the PR #13 predictions"
    ok = lambda variant, classes: (variant.encode(), 1, classes)
    fail = lambda variant, stage: (variant.encode(), EIO, stage)
    refused = lambda data, ret=EIO: (data, ret, None)
    n = ok("N", ["correct", "correct"])
    d = ok("D", ["correct"])
    m = ok("M", ["correct", "correct"])
    cases = {
        "nominal N D M": ("nominal", [n, d, m], None, None),
        "held-unit after SCR only": ("held-unit", [n, ok("D", ["dec6"]), m], None, None),
        "out-of-order and duplicate requests": (
            "nominal", [refused(b"D", EINVAL), n, refused(b"N", EINVAL),
                        refused(b"M", EINVAL), d, refused(b"D", EINVAL), m, refused(b"M", EINVAL)], None, None),
        "invalid requests": ("nominal", [refused(b"X", EINVAL), refused(b"NN", EINVAL), refused(b"n", EINVAL),
                                         n], None, None),
        "no card": ("nominal", [fail("N", "card command"), refused(b"N")], "no-card", None),
        "SCR DMA timeout disables": ("nominal", [n, fail("D", "DMA completion"),
                                                 refused(b"N"), refused(b"M")], "dma-timeout", 2),
        "multi-block IRQ timeout isolates": ("nominal", [n, d, fail("M", "SD2 data IRQ"),
                                                         refused(b"M")], "irq-timeout", 4),
        "second CMD17 CRC disables": ("nominal", [fail("N", "SD2 data IRQ"), refused(b"D")], "crc", 1),
        "CMD12 CRC isolates": ("nominal", [n, d, fail("M", "card command"), refused(b"M")], "stop-crc", None),
        "DAT0 busy after CMD12 isolates": ("nominal", [n, d, fail("M", "card command"), refused(b"M")],
                                          "stop-busy", None),
        "CMD13 wrong state after CMD12 isolates": ("nominal", [n, d, fail("M", "card command"), refused(b"M")],
                                                   "stop-status", None),
        "repeated first sector is not a match": ("nominal", [n, d, ok("M", ["correct", "base-lba"])],
                                                 "repeat-first-block", None),
        "stale sector disables": ("nominal", [fail("N", "DMA completion"), refused(b"D")], "stale", 0),
        "power-off: reject on request": (
            "nominal", [fail("N", "inherited power/pads"), refused(b"D")], "power-off", None),
    }
    report = {}
    for name, (model, steps, fault, fault_at) in cases.items():
        report[name] = scenario(args.vmlinux, sector, controls["next_lba"], scr, name, model, steps, fault, fault_at)
        print(f"{name}: " + "; ".join(f"{r['write']}={r['ret']} {','.join(r['classes'])}".rstrip()
                                      for r in report[name].get("runs") or []), flush=True)
    unmatched = bytes([sector[0] ^ 0xff]) + sector[1:]
    assert hashlib.sha256(unmatched).hexdigest() not in modeled | set(oracle["controls"].values())
    controls["unmatched"] = unmatched
    for label, key in (("lba-1", "previous_lba"), ("lba+1", "next_lba"),
                       ("word-swap", "reversed_each_32bit_word"), ("unmatched", "unmatched")):
        report[label] = scenario(args.vmlinux, controls[key], controls["next_lba"], scr, label, "nominal",
                                 [ok("N", [label, "correct"])])
        print(f"{label}: classified by the linked driver", flush=True)
    if args.out:
        args.out.write_text(json.dumps({"kind": "synthetic-MMIO-linked-ARM", "models": ["nominal", "held-unit"],
                                        "vmlinux_sha256": hashlib.sha256(args.vmlinux.read_bytes()).hexdigest(),
                                        "scenarios": report}, indent=2) + "\n")


if __name__ == "__main__":
    main()
