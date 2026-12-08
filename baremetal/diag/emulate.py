#!/usr/bin/env python3
"""Isolated execution of a diag-2 payload (Unicorn, Cortex-A9 model) against a declared machine scenario.

    python baremetal/diag/emulate.py [--profile full] [--scenario synthetic|FILE.json] [--snapshots DIR]

What this is: the payload's own instructions, executed with every memory access and coprocessor access
accounted for. What it is not: a model of the ATM7039S. Device registers answer from the scenario's declared
register file; CP15 reads answer from the scenario (or are reported as unmodelled); a PMIC/I2C model reused from
tools/uboot_runtime_models.py answers I2C1 transfers. The *synthetic* scenario (default, no firmware needed) is
self-consistent invented data for software verification; the *firmware-backed* scenario is produced by
handoff.py from the original U-Boot running to the payload entry under the PR #10 models. Neither is a physical
observation.

Enforcement (a violation stops the run and fails it):
  * fetches only inside the loaded image's code;
  * RAM reads only inside: the image, the runtime RAM (.bss/stacks), the validated DTB, kinfo and the SRAM blobs;
  * RAM writes only inside: entry_save, .data, .bss/stacks and the framebuffer; the framebuffer is never read;
  * device reads only at measurements.json MMIO addresses (plus the I2C1 transfer registers in profile full);
  * device writes only to measurements.json allowed_writes (I2C1, profile full);
  * PMIC writes (through the I2C model) only the three termination rows, in order, each bits-within-mask;
  * every MRC/MCR is a generated CP15 stub or the VBAR write.

Fault injection (tests): ``faults.abort`` (device addresses whose read raises a synchronous data abort),
``faults.undef`` (CP15 measurement ids that raise an undefined-instruction exception), ``faults.async_abort``,
``pmic.nack`` (PMIC registers that NACK), ``pmic.ignore_power_down`` (the PMIC does not remove power).
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import time
import zlib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / 'tools'))
import inventory  # noqa: E402

FB_BASE, FB_END = 0x0fc00000, 0x0fd2c000
I2C1 = 0xb0174000
PAGE = 0x1000
TIMEOUT_US = 900 * 1_000_000      # wall-clock bound of one emulated run


class Violation(Exception):
    pass


def symbols(elf_path):
    from elftools.elf.elffile import ELFFile
    with open(elf_path, 'rb') as f:
        elf = ELFFile(f)
        out = {}
        for s in elf.get_section_by_name('.symtab').iter_symbols():
            if s.name and not s.name.startswith('$'):
                out[s.name] = (s['st_value'], s['st_size'])
        secs = {s.name: (s['sh_addr'], s['sh_size']) for s in elf.iter_sections() if s['sh_flags'] & 2}
    return out, secs


# ------------------------------------------------------------------------------------------------ devices

class Pmic:
    """ATC2603C register file behind the stock I2C framing (tools/uboot_runtime_models.Atc260xPmic semantics),
    with power-down detection: clearing SYS_CTL1.EN_S1 removes power unless ``ignore_power_down``."""

    def __init__(self, regs, nack=(), ignore_power_down=False, unmodelled_is_nack=True, termination=None):
        self.regs = {int(k, 0) if isinstance(k, str) else k: v for k, v in regs.items()}
        # The reviewed power-down sequence (inventory termination rows): register, mask, value, in this order.
        if termination is None:
            termination = inventory.document()['termination']
        self.termination = [(t['pmic_reg'], t['mask'], t['value']) for t in termination]
        self.next_step = 0
        self.unmodelled_is_nack = unmodelled_is_nack
        self.unmodelled = []
        self.nack = set(nack)
        self.ignore = ignore_power_down
        self.log = []
        self.powered_off = False

    def read(self, reg):
        if reg in self.nack:
            return None
        if reg not in self.regs:
            if self.unmodelled_is_nack:
                return None
            self.unmodelled.append(reg)
            self.log.append(('r', reg, None))
            return 0
        self.log.append(('r', reg, self.regs[reg]))
        return self.regs[reg]

    def satisfied(self, step):
        t_reg, mask, required = self.termination[step]
        return t_reg in self.regs and self.regs[t_reg] & mask == required

    def write(self, reg, value):
        """Accept only a termination row, in order, changing only bits inside its mask to its value. The payload
        skips the write of a step whose register already holds the requested bits; such a step may be passed over,
        any other may not. One attempt per step, no retry."""
        step = self.next_step
        while step < len(self.termination) and self.termination[step][0] != reg and self.satisfied(step):
            step += 1
        if step >= len(self.termination):
            raise Violation(f'PMIC write {reg:#04x}={value:#06x} outside the remaining termination sequence')
        t_reg, mask, required = self.termination[step]
        if reg != t_reg:
            raise Violation(f'PMIC write to {reg:#04x} where termination step {step + 1} is {t_reg:#04x}')
        self.next_step = step + 1
        old = self.regs.get(reg, 0)
        if value & mask != required or value & ~mask & 0xffff != old & ~mask & 0xffff:
            raise Violation(f'PMIC write {reg:#04x}={value:#06x} is not {old:#06x} with mask {mask:#06x} set to '
                            f'{required:#06x}')
        if reg in self.nack:
            self.log.append(('w-nack', reg, value))
            return False
        self.log.append(('w', reg, value))
        self.regs[reg] = value
        if reg == 0x01 and not value & 1 and not self.ignore:
            self.powered_off = True
        return True


class I2c1:
    """The I2C1 controller as the stock driver uses it: CTL, DATCNT, TXDAT FIFO, CMD, FIFOSTAT, FIFOCTL, RXDAT.
    Only the two stock command words are accepted; anything else is a violation."""

    def __init__(self, pmic, regs):
        self.pmic = pmic
        self.regs = dict(regs)
        self.tx, self.rx = [], []
        self.fifostat = regs.get(0x20, 0)
        self.transfers = []

    def write(self, off, value):
        if off == 0x00:
            if value != 0x80:
                raise Violation(f'I2C1 CTL write {value:#x} (only 0x80 is reviewed)')
            self.regs[0] = value
        elif off == 0x24:
            if value != 2:
                raise Violation(f'I2C1 DATCNT {value} (PMIC transfers are 2 bytes)')
            self.regs[0x24] = value
        elif off == 0x10:
            self.tx.append(value & 0xff)
        elif off == 0x20:
            self.fifostat &= ~value
        elif off == 0x1c:
            if value != 6:
                raise Violation(f'I2C1 FIFOCTL write {value:#x}')
            self.tx.clear()
            self.rx.clear()
        elif off == 0x18:
            self.regs[0x18] = value
            self._execute(value)
        else:
            raise Violation(f'I2C1 write to +{off:#x}')

    def read(self, off):
        if off == 0x20:
            return self.fifostat
        if off == 0x14:
            if not self.rx:
                raise Violation('I2C1 RXDAT read with an empty receive FIFO')
            return self.rx.pop(0)
        if off == 0x1c:
            return 0
        return self.regs.get(off, 0)

    def _execute(self, cmd):
        tx, self.tx = self.tx, []
        self.fifostat &= ~3
        if cmd == 0x8f35:
            if len(tx) != 3 or tx[0] != 0xca or tx[2] != 0xcb:
                raise Violation(f'unexpected read framing {tx}')
            v = self.pmic.read(tx[1])
            self.transfers.append(('read', tx[1], v))
            if v is None:
                self.fifostat |= 3
                return
            self.rx += [v >> 8, v & 0xff]
        elif cmd == 0x8d05:
            if len(tx) != 4 or tx[0] != 0xca:
                raise Violation(f'unexpected write framing {tx}')
            reg, value = tx[1], tx[2] << 8 | tx[3]
            self.transfers.append(('write', reg, value))
            if not self.pmic.write(reg, value):
                self.fifostat |= 3
                return
        else:
            raise Violation(f'I2C1 command {cmd:#x} is not a stock PMIC command')
        self.fifostat |= 1


# ------------------------------------------------------------------------------------------------ scenario

def synthetic_scenario():
    """Invented, self-consistent state for software verification (declared synthetic; values chosen to exercise
    every code path). DTB built here; MMIO words taken from committed emulated evidence where available."""
    import fdtgen
    dtb = fdtgen.build(bootargs='console=ttyS3 earlyprintk clk_ignore_unused selinux=0 init=/init   '
                                'androidboot.dvfslevel=0x705x androidboot.bootdev=sd boot_dev=sd2',
                       initrd=(0x02000000, 0x023a4400), memory=(0, 0x10000000))
    accept = json.loads((ROOT / 'baremetal/uboot-acceptance-result.json').read_text())
    mmio = {int(k, 16): int(v, 16) for k, v in accept['display_registers_at_I'].items()}
    mmio.update({
        0xb01600a0: 0xffffffff, 0xb01600a4: 0xffffffff,      # every gate on (synthetic)
        0xb0168008: 0x4, 0xb0174000: 0x80, 0xb0174004: 0x10, 0xb0174020: 0x1,
        0xb0020004: 0x00000003, 0xb0021004: 0x0000fc26,
    })
    cp15 = dict(midr=0x413fc090, mpidr=0x80000000, sctlr=0x00c5087a, actlr=0x41, cpacr=0, scr=0, nsacr=0,
                vbar=0x0ff05000, cbar=0xb0020000, ttbr0=0x0fff0000, isr=0, ctr=0x83338003, clidr=0x09200003)
    return dict(
        name='synthetic', classification='synthetic: invented self-consistent values for software verification only',
        entry=dict(r0=0, r1=0, r2=0x03800000, sp=0x0debd4b8, lr=0x0ff3a000, cpsr=0x600001d3, spsr=0x600001d3,
                   r3=0x11, r4=0x44, r12=0xc), banked={},
        cp15=cp15, mmio=mmio, mmio_counters={0xb0168010: 24000 * 10, 0xb0020200: 1000},
        ram=[dict(address=0x03800000, data=dtb.hex()),
             dict(address=0x0fb00000, data=bytes(range(256)).hex() * 3 + bytes(0x88).hex()),
             dict(address=0xb4060300, data=b'AFI\x00\x00\x22\x03\x00\x00\xc2\x01\x00\x00\x00\x00\x10'.hex()),
             dict(address=0xb4062400, data=bytes(0x400).hex()), dict(address=0xb4064c00, data=bytes(0x80).hex())],
        pmic=dict(regs={0xff: 0x00ca, 0xdc: 0x0003, 0x00: 0xe0df, 0x01: 0x2001, 0x02: 0x8a00, 0x03: 0x4080,
                        0x40: 0x0b00, 0x35: 0x0000}, default=0x0000),
        faults=dict(abort=[], undef=[], async_abort=False))


def load_scenario(arg):
    if arg in (None, 'synthetic'):
        return synthetic_scenario()
    s = json.loads(Path(arg).read_text())
    for k in ('mmio', 'mmio_counters'):
        s[k] = {int(a, 0) if isinstance(a, str) else a: v for a, v in s.get(k, {}).items()}
    return s


# ------------------------------------------------------------------------------------------------ the run

def restore_entry_registers(uc, A, sc):
    """Restore supplied CPU banks before the entry mode's own registers."""
    e = sc['entry']
    cpsr = e.get('cpsr', 0x1d3)
    modes = {'usr': 0x1f, 'fiq': 0x11, 'irq': 0x12, 'svc': 0x13, 'abt': 0x17, 'und': 0x1b}
    for mode, bank in sc.get('banked', {}).items():
        uc.reg_write(A.UC_ARM_REG_CPSR, (cpsr & ~0x1f) | modes[mode])
        names = ['sp', 'lr']
        if mode != 'usr':
            names.append('spsr')
        if mode == 'fiq':
            names.extend(f'r{i}' for i in range(8, 13))
        for name in names:
            if name in bank:
                uc.reg_write(getattr(A, f'UC_ARM_REG_{name.upper()}'), bank[name])
    uc.reg_write(A.UC_ARM_REG_CPSR, cpsr)
    for i in range(13):
        uc.reg_write(getattr(A, f'UC_ARM_REG_R{i}'), e.get(f'r{i}', 0))
    uc.reg_write(A.UC_ARM_REG_SP, e.get('sp', 0))
    uc.reg_write(A.UC_ARM_REG_LR, e.get('lr', 0))
    if (cpsr & 0x1f) not in (0x10, 0x1f):
        uc.reg_write(A.UC_ARM_REG_SPSR, e.get('spsr', 0))


def run(profile='full', scenario=None, out=HERE / 'out', snapshots=None, timeout_us=TIMEOUT_US, image_bin=None,
        elf=None, payload=None, extra_ram=()):
    """Run one payload. ``elf``/``payload`` select another image built on this runtime (the test suite; default the
    diag-2 build in ``out``); ``extra_ram`` lists (address, size) RAM regions the payload declares it reads and
    writes (suite test regions), mapped as zero-filled RAM unless the scenario supplies their contents."""
    from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE,
                         UC_HOOK_MEM_INVALID, UC_PROT_ALL, UC_PROT_READ, UC_PROT_WRITE)
    from unicorn import arm_const as A
    sc = scenario or synthetic_scenario()
    doc = inventory.document()
    ms = doc['measurements']
    elf = Path(elf) if elf else out / f'diag2-{profile}.elf'
    if payload is None:
        payload = (image_bin or out / f'diag2-{profile}.bin').read_bytes()
    syms, secs = symbols(elf)
    sym = {k: v[0] for k, v in syms.items()}
    image_end = 0x8000 + len(payload)
    text = (secs['.entry'][0], secs['.text'][0] + secs['.text'][1])
    data_rw = [(sym['entry_save'], sym['entry_save'] + 38 * 4), (secs['.data'][0], secs['.data'][0] + secs['.data'][1]),
               (0x00100000, 0x00300000)]

    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(A.UC_CPU_ARM_CORTEX_A9)
    uc.mem_map(0, 0x00400000, UC_PROT_ALL)
    uc.mem_write(0x8000, payload)
    uc.mem_map(FB_BASE, 0x00200000, UC_PROT_READ | UC_PROT_WRITE)
    st = dict(violations=[], reads=[], writes=[], mmio_reads=[], i2c_writes=[], cp15=[], unmodelled_cp15=[],
              unmodelled_mmio=[], faults_injected=[], snapshots=[], screens={}, outcome=None, instructions=0,
              vbar_written=None, delay_calls=0, fb_writes=0)
    ram_read_ok = [(0x8000, image_end), (0x00100000, 0x00300000)]
    mapped = set()

    def map_range(a, n, prot=UC_PROT_READ):
        lo, hi = a & ~(PAGE - 1), (a + n + PAGE - 1) & ~(PAGE - 1)
        for p in range(lo, hi, PAGE):
            if p not in mapped:
                uc.mem_map(p, PAGE, prot)
                mapped.add(p)
    for a, n in extra_ram:
        map_range(a, n, UC_PROT_READ | UC_PROT_WRITE)
        ram_read_ok.append((a, a + n))
        data_rw.append((a, a + n))
    for r in sc['ram']:
        data = bytes.fromhex(r['data'])
        map_range(r['address'], len(data))
        uc.mem_write(r['address'], data)
        ram_read_ok.append((r['address'], r['address'] + len(data)))
    # Device pages: every allowlisted MMIO address (and I2C1).
    mmio_ok = {m['address']: m for m in ms if m['kind'] == 'mmio'}
    device_read_ok = set(mmio_ok)
    device_write_ok = set()
    if profile == 'full':
        device_read_ok |= {I2C1 + 0x14, I2C1 + 0x18, I2C1 + 0x1c, I2C1 + 0x20}
        device_write_ok = {w['address'] for w in doc['allowed_writes']['mmio']}
    for a in sorted(device_read_ok | device_write_ok):
        map_range(a, 4, UC_PROT_READ | UC_PROT_WRITE)
    pmic = Pmic(sc['pmic']['regs'], sc['pmic'].get('nack', ()), sc['pmic'].get('ignore_power_down', False),
                sc['pmic'].get('unmodelled_is_nack', True))
    if sc['pmic'].get('default') is not None:
        for r in range(256):
            pmic.regs.setdefault(r, sc['pmic']['default'])
    i2c = I2c1(pmic, {a - I2C1: v for a, v in sc['mmio'].items() if I2C1 <= a < I2C1 + 0x30})
    counters = dict(sc.get('mmio_counters', {}))
    # Scripted inputs (suite tests): address -> [[T0 value from which it applies, value], ...] in order, keyed on
    # the emulated T0 counter so a script is independent of how often the payload polls.
    timeline = {int(a, 0) if isinstance(a, str) else a: sorted(v) for a, v in sc.get('mmio_timeline', {}).items()}
    # In-process scripted inputs (tests only): address -> f(peek) where peek(symbol) reads a u32 payload global,
    # e.g. a simulated operator who holds the button the survey screen asks for.
    funcs = dict(sc.get('mmio_func', {}))

    def peek(name):
        return struct.unpack('<I', uc.mem_read(sym[name], 4))[0]
    counter_val = {a: sc['mmio'].get(a, 0) for a in counters}
    aborts = set(sc['faults'].get('abort', []))
    # Suite tests: an undefined-instruction exception at the first instruction of these functions (by symbol),
    # i.e. outside the probe region, to exercise crash containment.
    undef_pcs = {sym[n] for n in sc['faults'].get('undef_at', [])}
    undefs = set(sc['faults'].get('undef', []))

    # CP15 stubs: answer from the scenario at the MRC (the stub's second instruction), never from Unicorn.
    cp15_rows = [m for m in ms if m['kind'] == 'cp15']
    stub_at = {sym[f'cp15_read_{i}'] + 4: m for i, m in enumerate(cp15_rows)}
    halt_pc = sym['cpu_wfi_halt']
    halt_hits = [0]
    delay_pc = sym['delay_ms']
    probe_ldr = sym['probe_read32'] + 4
    vbar_mcr = sym['vbar_write']
    vbar = [None]

    def take_exception(uc, kind, pc, vector, lr_off, fsr=0, far=0):
        cpsr = uc.reg_read(A.UC_ARM_REG_CPSR)
        mode = 0x17 if kind == 'abort' else 0x1b
        uc.reg_write(A.UC_ARM_REG_CPSR, (cpsr & ~0x3f) | mode | 0x1c0)
        uc.reg_write(A.UC_ARM_REG_SPSR, cpsr)
        uc.reg_write(A.UC_ARM_REG_LR, pc + lr_off)
        if kind == 'abort':
            uc.reg_write(A.UC_ARM_REG_CP_REG, (15, 0, 0, 5, 0, 0, 0, fsr))     # DFSR
            uc.reg_write(A.UC_ARM_REG_CP_REG, (15, 0, 0, 6, 0, 0, 0, far))     # DFAR
        uc.reg_write(A.UC_ARM_REG_PC, (vbar[0] or 0) + vector)
        st['faults_injected'].append(dict(kind=kind, pc=pc, far=far))

    def on_code(uc, address, size, _):
        if not (text[0] <= address < text[1]):
            st['violations'].append(f'fetch outside the code at {address:#x}')
            uc.emu_stop()
            return
        if address in stub_at:
            m = stub_at[address]
            key = m['id'].split('.', 1)[1]
            if key == 'isr_after':
                key = 'isr_after' if 'isr_after' in sc['cp15'] else 'isr'
            if m['id'] in undefs:
                take_exception(uc, 'undef', address, 0x04, 4)
                return
            if key in sc['cp15']:
                v = sc['cp15'][key]
            else:
                v = 0
                st['unmodelled_cp15'].append(m['id'])
            st['cp15'].append((m['id'], v))
            uc.reg_write(A.UC_ARM_REG_R0, v)
            uc.reg_write(A.UC_ARM_REG_PC, address + 4)
            return
        if address in undef_pcs:
            take_exception(uc, 'undef', address, 0x04, 4)
            return
        if address == probe_ldr:
            a = uc.reg_read(A.UC_ARM_REG_R1)
            if a in aborts:
                take_exception(uc, 'abort', address, 0x10, 8, fsr=0x1008, far=a)
                return
        if address == vbar_mcr:
            vbar[0] = uc.reg_read(A.UC_ARM_REG_R0)
            st['vbar_written'] = vbar[0]
            uc.reg_write(A.UC_ARM_REG_PC, address + 4)
            return
        if address == delay_pc:
            st['delay_calls'] += 1
            if snapshots is not None:
                snap(uc)
        if address == halt_pc + 4:              # the WFI of cpu_wfi_halt: the runtime's terminal state
            halt_hits[0] += 1
            st['outcome'] = st['outcome'] or 'halted'
            if snapshots is not None:
                snap(uc)
            uc.emu_stop()

    def snap(uc):
        fb = bytes(uc.mem_read(FB_BASE, FB_END - FB_BASE))
        h = hashlib.sha256(fb).hexdigest()
        if h not in st['screens']:
            st['screens'][h] = len(st['screens'])
            st['snapshots'].append((len(st['snapshots']), h, fb))

    def on_read(uc, access, address, size, value, _):
        if FB_BASE <= address < FB_END + 0x100000:
            st['violations'].append(f'framebuffer read at {address:#x}')
            uc.emu_stop()
            return
        if address >= 0xb0000000 and address < 0xb4000000:
            if address not in device_read_ok or size != 4:
                st['violations'].append(f'device read {address:#x}/{size} not on the allowlist')
                uc.emu_stop()
                return
            if I2C1 <= address < I2C1 + 0x30 and profile == 'full' and address - I2C1 in (0x14, 0x18, 0x1c, 0x20):
                v = i2c.read(address - I2C1)
            elif address in funcs:
                v = funcs[address](peek) & 0xffffffff
            elif address in timeline:
                now = counter_val.get(0xb0168010, 0)
                v = sc['mmio'].get(address, 0)
                for start, value in timeline[address]:
                    if now >= start:
                        v = value
            elif address in counters:
                counter_val[address] = (counter_val[address] + counters[address]) & 0xffffffff
                v = counter_val[address]
            elif address in sc['mmio']:
                v = sc['mmio'][address]
            else:
                v = 0
                st['unmodelled_mmio'].append(address)
            st['mmio_reads'].append(address)
            uc.mem_write(address, struct.pack('<I', v))
            return
        if not any(lo <= address and address + size <= hi for lo, hi in ram_read_ok):
            st['violations'].append(f'RAM read {address:#x}/{size} outside the owned/approved regions')
            uc.emu_stop()

    def on_write(uc, access, address, size, value, _):
        if FB_BASE <= address < FB_END:
            if size != 4 or address % 4:
                st['violations'].append(f'framebuffer write {address:#x}/{size}')
                uc.emu_stop()
            st['fb_writes'] += 1
            return
        if 0xb0000000 <= address < 0xb4000000:
            if address not in device_write_ok or size != 4:
                st['violations'].append(f'device write {address:#x}={value:#x} not on the allowlist')
                uc.emu_stop()
                return
            st['i2c_writes'].append((address, value))
            try:
                i2c.write(address - I2C1, value & 0xffffffff)
            except Violation as e:
                st['violations'].append(str(e))
                uc.emu_stop()
                return
            if pmic.powered_off:
                st['outcome'] = 'power-off'
                if snapshots is not None:
                    snap(uc)
                uc.emu_stop()
            return
        if not any(lo <= address and address + size <= hi for lo, hi in data_rw):
            st['violations'].append(f'RAM write {address:#x}/{size} outside the runtime-owned regions')
            uc.emu_stop()

    def on_invalid(uc, access, address, size, value, _):
        st['violations'].append(f'unmapped access {access} at {address:#x}/{size}')
        return False

    # Code hooks only where they are needed (a global per-instruction hook makes the run impractically slow):
    # outside the code (any hit is a violation), the CP15 stubs, the probe load, the VBAR write, delay_ms and
    # the halt loop.
    uc.hook_add(UC_HOOK_CODE, on_code, begin=0, end=text[0] - 1)
    uc.hook_add(UC_HOOK_CODE, on_code, begin=text[1], end=0xffffffff)
    for a in sorted(stub_at) + [probe_ldr, vbar_mcr, delay_pc, halt_pc + 4] + sorted(undef_pcs):
        uc.hook_add(UC_HOOK_CODE, on_code, begin=a, end=a)
    uc.hook_add(UC_HOOK_MEM_READ, on_read, begin=0, end=0x7fff)
    uc.hook_add(UC_HOOK_MEM_READ, on_read, begin=image_end, end=0x000fffff)
    uc.hook_add(UC_HOOK_MEM_READ, on_read, begin=0x00300000, end=0x003fffff)
    uc.hook_add(UC_HOOK_MEM_READ, on_read, begin=0x00400000, end=0xffffffff)
    uc.hook_add(UC_HOOK_MEM_WRITE, on_write, begin=0, end=sym['entry_save'] - 1)
    uc.hook_add(UC_HOOK_MEM_WRITE, on_write, begin=sym['entry_save'] + 38 * 4, end=secs['.data'][0] - 1)
    uc.hook_add(UC_HOOK_MEM_WRITE, on_write, begin=secs['.data'][0] + secs['.data'][1], end=0x000fffff)
    uc.hook_add(UC_HOOK_MEM_WRITE, on_write, begin=0x00300000, end=0xffffffff)
    uc.hook_add(UC_HOOK_MEM_INVALID, on_invalid)

    restore_entry_registers(uc, A, sc)
    error = None
    pc = 0x8000
    # One bound for the whole run, not per emu_start call. perf_counter is high resolution on every host
    # (time.monotonic can advance in ~16 ms steps on Windows).
    deadline = time.perf_counter() + timeout_us / 1e6
    timeout_error = f'wall-clock timeout after {timeout_us / 1e6:.0f} s without halt or power-off'
    while True:
        remaining = int((deadline - time.perf_counter()) * 1e6)
        if remaining <= 0:
            error = timeout_error
            break
        try:
            uc.emu_start(pc, 0xffffffff, timeout=remaining)
        except UcError as ex:
            error = str(ex)
        if st['violations'] or st['outcome'] or error:
            break
        new_pc = uc.reg_read(A.UC_ARM_REG_PC)
        if time.perf_counter() >= deadline or (new_pc == pc and not st['faults_injected']):
            # Every hook that calls emu_stop records an outcome or a violation, so a return without either and
            # without progress can only be Unicorn's own timeout (its timer may fire before this host clock
            # shows the deadline, or before the first instruction runs). Never treat it as a halt.
            error = timeout_error
            break
        pc = new_pc
        if len(st['faults_injected']) > 1000:
            error = 'more than 1000 injected faults'
            break
    cap_len = struct.unpack('<I', uc.mem_read(sym['cap_len'], 4))[0]
    capture = bytes(uc.mem_read(sym['cap'], cap_len)) if 0 < cap_len <= 0x28000 else b''
    entry_save = bytes(uc.mem_read(sym['entry_save'], 38 * 4))
    result = dict(profile=profile, scenario=sc['name'], classification=sc['classification'], error=error,
                  outcome=st['outcome'], violations=st['violations'],
                  vbar_written=st['vbar_written'], unmodelled_cp15=sorted(set(st['unmodelled_cp15'])),
                  unmodelled_mmio=sorted(set(st['unmodelled_mmio'])), mmio_reads=len(st['mmio_reads']), mmio_read_addresses=sorted(set(st['mmio_reads'])),
                  distinct_mmio_reads=len(set(st['mmio_reads'])), i2c_writes=st['i2c_writes'],
                  pmic_log=pmic.log, unmodelled_pmic=sorted(set(pmic.unmodelled)), i2c_transfers=i2c.transfers, faults_injected=st['faults_injected'],
                  delay_calls=st['delay_calls'], fb_writes=st['fb_writes'], capture_len=cap_len,
                  capture_sha256=hashlib.sha256(capture).hexdigest(), screens=len(st['screens']))
    return result, capture, entry_save, st['snapshots']


def png(fb):
    rows = []
    for y in range(480):
        row = fb[y * 2560:(y + 1) * 2560]
        rows.append(b'\0' + b''.join(row[i + 2:i + 3] + row[i + 1:i + 2] + row[i:i + 1] for i in range(0, 2560, 4)))

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 640, 480, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(b''.join(rows), 6)) + chunk(b'IEND', b''))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--profile', choices=('full', 'readonly'), default='full')
    p.add_argument('--scenario', default='synthetic')
    p.add_argument('--snapshots', type=Path, help='write every distinct screen shown at a delay as PNG here')
    p.add_argument('--capture-out', type=Path, help='write the in-RAM capture bytes here')
    p.add_argument('--json', type=Path)
    a = p.parse_args(argv)
    res, capture, _, snaps = run(a.profile, load_scenario(a.scenario), snapshots=[] if a.snapshots else None)
    if a.snapshots:
        a.snapshots.mkdir(parents=True, exist_ok=True)
        for i, h, fb in snaps:
            (a.snapshots / f'screen-{i:03d}.png').write_bytes(png(fb))
    if a.capture_out:
        a.capture_out.write_bytes(capture)
    text = json.dumps(res, indent=1, default=lambda x: hex(x) if isinstance(x, int) else str(x))
    if a.json:
        a.json.write_text(text + '\n')
    summary = {k: v for k, v in res.items() if k not in ('pmic_log', 'i2c_transfers', 'i2c_writes')}
    print(json.dumps(summary, indent=1))
    ok = not res['violations'] and res['error'] is None and res['outcome'] in ('power-off', 'halted')
    print('PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
