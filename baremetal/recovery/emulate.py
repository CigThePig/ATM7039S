#!/usr/bin/env python3
"""Isolated execution of a recovery-stage composite image (Unicorn, Cortex-A9 CPU model) against a declared
scenario with a scripted operator.

    python baremetal/recovery/emulate.py --image out/L0.uimg --elf out/rcv-L0.elf [--keys 3000:3300] [--json F]

What this is: the stage's own compiled instructions, every memory, device and coprocessor access accounted for, with
the power key driven by a declared timeline (``keys``: press intervals in milliseconds of modelled T0 time). What
it is not: an ATM7039S model. Device registers answer from the scenario; the I2C1 controller and the ATC2603C
register file are the diag-2 emulator models (baremetal/diag/emulate.py, reused unchanged) with SYS_CTL2 bit 15
following the key timeline. Nothing here is a physical observation; the original-firmware execution of the same
images is tools/part3_validate.py.

Enforcement (a violation stops and fails the run):
  * instruction fetches only inside the stage code until the handoff; the first fetch at the embedded zImage
    address ends the run as ``linux-handoff`` (the zImage itself is not executed here);
  * RAM reads only inside: the stage image, the embedded payload, the stage RAM, the DTB, the record (L2);
  * RAM writes only inside: the .entry save area, .data, the stage RAM, the framebuffer and (L2) the record;
    the payload, the descriptor and the DTB are never written;
  * device reads only at recovery-inventory MMIO addresses and the I2C1 transfer registers; device writes only
    to the diag-2 I2C1 allowlist; PMIC writes only the three termination rows, in order, within their masks;
  * every MRC is a generated stub (answered from the scenario); the only MCR is VBAR.

At the handoff the emulator checks the architectural state against the scenario's entry state: r0..r12, SP, LR,
CPSR, SPSR_svc, the banked ABT/UND SP/LR/SPSR and VBAR must equal the inherited values (only PC differs).
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import sys
import time
import zlib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / 'tools'))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


d2 = _load('atm7039s_diag2_emulate', ROOT / 'baremetal' / 'diag' / 'emulate.py')
rinv = _load('atm7039s_recovery_inventory', HERE / 'inventory.py')
import legacy_uimage  # noqa: E402

FB_BASE, FB_END = 0x0FC00000, 0x0FD2C000
REC_BASE, REC_END = 0x0FD2C000, 0x0FD3C000
STAGE_RAM = (0x00800000, 0x00C00000)
I2C1 = 0xB0174000
T0_VAL = 0xB0168010
PAGE = 0x1000
T0_PER_MS = 24000
TIMEOUT_S = 600


class KeyPmic(d2.Pmic):
    """diag-2 PMIC register file; SYS_CTL2 bit 15 follows the operator timeline at the current modelled time.

    ``pending_model`` (scenario key) adds the ATC2603C SYS_CTL2 pending flags as DECLARED from source, not observed:
      None            bit 15 only (the Part 3 model: the pending bits never change).
      'atc2603c'      bit 2 (ONOFF_PRESS_PD, key-down pending) latches at the start of every press that begins
                      after power-on (t > 0); bit 14 (SHORT_PRESS) latches at the release of a press shorter than
                      ``long_press_ms``; bit 13 (LONG_PRESS) latches once a press reaches ``long_press_ms``. All three
                      are write-1-to-clear (vendor atc260x-onoff.c `pnd_reg_w1c_bm`, mainline atc260x-onkey.c); the
                      stage never writes SYS_CTL2, so they stay set. A press held from power-on (starting at t <= 0)
                      does not set bit 2, consistent with OBS-003 (0x2680, bit 2 clear after a held power-on).
      'atc2603c-kdwn-only'  bit 2 only (isolates the key-down pending flag).
    The thresholds and the exact latch instants are not physically measured; tests use several variants.
    """

    def __init__(self, sc, clock):
        p = sc['pmic']
        super().__init__(p['regs'], p.get('nack', ()), p.get('ignore_power_down', False), p.get('unmodelled_is_nack', True))
        self.clock = clock
        self.keys = [tuple(k) for k in sc.get('keys', ())]
        self.ctl2_invalid = [tuple(k) for k in sc.get('ctl2_invalid', ())]     # windows where config bits change
        self.ctl2_invalid_bits = sc.get('ctl2_invalid_bits', 0x0080)
        self.ctl2_nack = [tuple(k) for k in sc.get('ctl2_nack', ())]           # windows where reg 2 NACKs
        self.pending_model = sc.get('pending_model')
        self.long_press_ms = sc.get('long_press_ms', 1000.0)
        self.kdwn_delay_ms = sc.get('kdwn_delay_ms', 0.0)
        self.key_reads = []

    def pending(self, t):
        if not self.pending_model:
            return 0
        v = 0
        for a, b in self.keys:
            if a > 0 and a + self.kdwn_delay_ms <= t:
                v |= 0x0004
            if self.pending_model == 'atc2603c':
                if a + self.long_press_ms <= t and b - a >= self.long_press_ms:
                    v |= 0x2000
                if b <= t and b - a < self.long_press_ms and a > 0:
                    v |= 0x4000
        return v

    def read(self, reg):
        if reg == 0x02:
            t = self.clock()
            if any(a <= t < b for a, b in self.ctl2_nack):
                self.key_reads.append((t, None))
                return None
            v = (self.regs[2] & 0x7fff) | self.pending(t)
            if any(a <= t < b for a, b in self.keys):
                v |= 0x8000
            if any(a <= t < b for a, b in self.ctl2_invalid):
                v ^= self.ctl2_invalid_bits
            self.key_reads.append((t, v))
            self.log.append(('r', reg, v))
            return v
        return super().read(reg)


RING_ENTRY = struct.Struct('<IIIHHHHBBBBBBH')     # main.c struct key_sample (rcv-diag-1, 28 bytes)
RING_FIELDS = ('seq', 't0', 'ms', 'raw', 'ref', 'cfg', 'diff', 'status', 'flags', 'state_before', 'state_after',
               'invalid_run', 'klass', 'pending')
DIAG_FIELDS = ('final_class', 'final_status', 'final_seq', 'last_status', 'have_raw', 'last_raw', 'ref', 'have_ref',
               'last_diff', 'diff_or', 'ref_tested', 'pending_initial', 'pending_rose', 'legacy_mask_diffs',
               'press_raw', 'release_raw', 'press_ms', 'press_samples')


def read_diagnostics(uc, sym, size):
    """The stage's RAM-only sample ring and summary (rcv-diag-1), when the image has them (the tested r3 does not)."""
    if 'key_ring' not in sym or 'rcv_diag' not in sym:
        return None
    n = struct.unpack('<I', bytes(uc.mem_read(sym['key_ring_count'], 4)))[0]
    cap = size['key_ring'] // RING_ENTRY.size
    raw = bytes(uc.mem_read(sym['key_ring'], cap * RING_ENTRY.size))
    avail = min(n, cap)
    entries = [dict(zip(RING_FIELDS, RING_ENTRY.unpack_from(raw, ((n - avail + i) % cap) * RING_ENTRY.size)))
               for i in range(avail)]
    d = struct.unpack(f'<{len(DIAG_FIELDS)}I', bytes(uc.mem_read(sym['rcv_diag'], 4 * len(DIAG_FIELDS))))
    return dict(ring_capacity=cap, ring_count=n, ring=entries, summary=dict(zip(DIAG_FIELDS, d)))


def scenario(**over):
    """Declared synthetic scenario (software verification only): the PR #10/#11 handoff values where known."""
    dtb = _dtb()
    s = dict(
        name='recovery-synthetic', classification='synthetic: invented self-consistent values for software verification',
        entry=dict(r0=0, r1=0, r2=0x03800000, r3=0x11, r4=0x44, r5=0x55, r6=0x66, r7=0x77, r8=0x88, r9=0x99,
                   r10=0xaa, r11=0xbb, r12=0xc, sp=0x0debd4b8, lr=0x0ff3a000, cpsr=0x600001d3, spsr=0x200001d3),
        banked=dict(abt=dict(sp=0x0ff7e000, lr=0x0ff00104, spsr=0x000001d3),
                    und=dict(sp=0x0ff7f000, lr=0x0ff00108, spsr=0x000001db)),
        cp15=dict(midr=0x414fc091, sctlr=0x00c5087a, vbar=0x0ff05000, mpidr=0x80000000, cbar=0xb0020000,
                  actlr=0x41, cpacr=0, ttbr0=0x0fff0000, dacr=0x55555555, isr=0, ctr=0x83338003, clidr=0x09200003),
        mmio={0xb01600a0: 0xffffffff, 0xb01600a4: 0xffffffff, 0xb0168008: 0x4, I2C1: 0x80, I2C1 + 0x4: 0x10,
              I2C1 + 0x20: 0x1, 0xb0020004: 0x3, 0xb0021004: 0xfc26},
        t0=dict(start=0x10000000, step=2400, stop_at_ms=None, jump_at_ms=None, jump_ticks=0),
        ram=[dict(address=0x03800000, data=dtb.hex())],
        pmic=dict(regs={0xff: 0x00ca, 0xdc: 0x0003, 0x00: 0xe0df, 0x01: 0x004f, 0x02: 0x2680, 0x03: 0x4080},
                  default=0x0000),
        keys=[], faults=dict(abort=[], undef=[]), profile='L0')
    s.update(over)
    return s


def _dtb():
    d = _load('atm7039s_diag2_fdtgen', ROOT / 'baremetal' / 'diag' / 'fdtgen.py')
    return d.build(bootargs='console=ttyS3 console=tty0 clk_ignore_unused rdinit=/init loglevel=8 panic=0',
                   initrd=(0x02000000, 0x02003000), memory=(0, 0x10000000))


def run(image, elf, sc, snapshots=None, timeout_s=TIMEOUT_S, stop_at_handoff=True):
    from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE,
                         UC_HOOK_MEM_INVALID, UC_PROT_ALL, UC_PROT_READ, UC_PROT_WRITE)
    from unicorn import arm_const as A
    doc = rinv.document()
    ms = doc['measurements']
    hdr = legacy_uimage.parse(image)
    body = legacy_uimage.payload_of(image)
    syms, secs = d2.symbols(elf)
    sym = {k: v[0] for k, v in syms.items()}
    stage_end = sym['__image_end']
    desc = body[sym['rcv_desc'] - 0x8000:sym['rcv_desc'] - 0x8000 + 112]
    payload_off, payload_size = struct.unpack_from('<II', desc, 20)
    payload_addr = 0x8000 + payload_off if payload_size else None
    text = (0x8000, sym['__text_end'])
    entry_rw = (sym['handoff_target'], sym['entry_save'] + 24 * 4)
    data_sec = secs.get('.data', (stage_end, 0))
    writable = [entry_rw, (data_sec[0], data_sec[0] + data_sec[1]), STAGE_RAM]
    readable = [(0x8000, 0x8000 + len(body)), STAGE_RAM]
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(A.UC_CPU_ARM_CORTEX_A9)
    uc.mem_map(0, 0x01000000, UC_PROT_ALL)
    uc.mem_write(0x7fc0, image)
    uc.mem_map(FB_BASE, 0x00200000, UC_PROT_READ | UC_PROT_WRITE)
    record_rw = 'L2' == sc.get('profile')
    if record_rw:
        writable.append((REC_BASE, REC_END))
        readable.append((REC_BASE, REC_END))
    st = dict(violations=[], outcome=None, fb_dirty=False, snapshots=[], screens={}, vbar=[], mmio_reads=0,
              i2c_writes=[], handoff=None, t0_reads=0, first_screen=None)
    mapped = set()

    def map_range(a, n, prot=UC_PROT_READ):
        for p in range(a & ~(PAGE - 1), (a + n + PAGE - 1) & ~(PAGE - 1), PAGE):
            if p not in mapped and not (p < 0x01000000 or FB_BASE <= p < FB_BASE + 0x200000):
                uc.mem_map(p, PAGE, prot)
                mapped.add(p)
    for r in sc['ram']:
        data = bytes.fromhex(r['data'])
        map_range(r['address'], len(data))
        uc.mem_write(r['address'], data)
        readable.append((r['address'], r['address'] + len(data)))
    dtb_region = (0x03800000, 0x03800000 + len(bytes.fromhex(sc['ram'][0]['data'])))
    mmio_ok = {m['address'] for m in ms if m['kind'] == 'mmio'}
    device_read_ok = mmio_ok | {I2C1 + 0x14, I2C1 + 0x18, I2C1 + 0x1c, I2C1 + 0x20}
    device_write_ok = {w['address'] for w in doc['allowed_writes']['mmio']}
    for a in sorted(device_read_ok | device_write_ok):
        map_range(a, 4, UC_PROT_READ | UC_PROT_WRITE)

    t0 = dict(sc['t0'])
    clock_state = dict(value=t0['start'], ms=0.0, reads=0, stopped=False, jumped=False)

    def now_ms():
        return clock_state['ms']

    pokes = sorted((tuple(x) for x in sc.get('pokes', ())), key=lambda x: x[0])   # (ms, symbol, offset, u32)
    poke_done = []

    def t0_read():
        clock_state['reads'] += 1
        cs = clock_state
        while len(poke_done) < len(pokes) and cs['ms'] >= pokes[len(poke_done)][0]:
            _, name, off, val = pokes[len(poke_done)]
            uc.mem_write(sym[name] + off, struct.pack('<I', val & 0xffffffff))
            poke_done.append(name)
        if t0.get('stop_at_ms') is not None and cs['ms'] >= t0['stop_at_ms']:
            cs['stopped'] = True
            return cs['value']
        step = t0['step']
        if t0.get('jump_at_ms') is not None and not cs['jumped'] and cs['ms'] >= t0['jump_at_ms']:
            cs['jumped'] = True
            step += t0['jump_ticks']
        cs['value'] = (cs['value'] + step) & 0xffffffff
        cs['ms'] += step / T0_PER_MS
        return cs['value']
    pmic = KeyPmic(sc, now_ms)
    if sc['pmic'].get('default') is not None:
        for r in range(256):
            pmic.regs.setdefault(r, sc['pmic']['default'])
    i2c = d2.I2c1(pmic, {a - I2C1: v for a, v in sc['mmio'].items() if I2C1 <= a < I2C1 + 0x30})
    aborts = set(sc['faults'].get('abort', []))

    cp15_rows = [m for m in ms if m['kind'] == 'cp15']
    stub_at = {sym[f'cp15_read_{i}'] + 4: m for i, m in enumerate(cp15_rows)}
    halt_pc = sym['cpu_wfi_halt']
    probe_ldr = sym['probe_read32'] + 4
    vbar_mcr = sym['vbar_write']
    snap_pcs = [sym[n] for n in ('con_line', 'con_status', 'export_draw', 'fb_fill') if n in sym]
    vbar = [sc['cp15'].get('vbar', 0)]

    def snap(uc, force=False):
        if snapshots is None or not (st['fb_dirty'] or force):
            return
        st['fb_dirty'] = False
        fb = bytes(uc.mem_read(FB_BASE, FB_END - FB_BASE))
        h = hashlib.sha256(fb).hexdigest()
        if h not in st['screens']:
            st['screens'][h] = len(st['screens'])
            st['snapshots'].append((len(st['snapshots']), h, fb, round(now_ms())))

    def take_exception(uc, pc, far):
        cpsr = uc.reg_read(A.UC_ARM_REG_CPSR)
        uc.reg_write(A.UC_ARM_REG_CPSR, (cpsr & ~0x3f) | 0x17 | 0x1c0)
        uc.reg_write(A.UC_ARM_REG_SPSR, cpsr)
        uc.reg_write(A.UC_ARM_REG_LR, pc + 8)
        uc.reg_write(A.UC_ARM_REG_CP_REG, (15, 0, 0, 5, 0, 0, 0, 0x1008))
        uc.reg_write(A.UC_ARM_REG_CP_REG, (15, 0, 0, 6, 0, 0, 0, far))
        uc.reg_write(A.UC_ARM_REG_PC, vbar[0] + 0x10)

    def regs_now(uc):
        names = [f'r{i}' for i in range(13)] + ['sp', 'lr', 'cpsr']
        out = {n: uc.reg_read(getattr(A, f'UC_ARM_REG_{n.upper()}')) for n in names}
        out['spsr'] = uc.reg_read(A.UC_ARM_REG_SPSR)
        cpsr = out['cpsr']
        banked = {}
        for mode, code in (('abt', 0x17), ('und', 0x1b)):
            uc.reg_write(A.UC_ARM_REG_CPSR, (cpsr & ~0x1f) | code)
            banked[mode] = dict(sp=uc.reg_read(A.UC_ARM_REG_SP), lr=uc.reg_read(A.UC_ARM_REG_LR),
                                spsr=uc.reg_read(A.UC_ARM_REG_SPSR))
        uc.reg_write(A.UC_ARM_REG_CPSR, cpsr)
        out['banked'] = banked
        out['sctlr'] = uc.reg_read(A.UC_ARM_REG_CP_REG, (15, 0, 1, 0, 0, 0, 0))
        return out

    def on_code(uc, address, size, _):
        if payload_addr is not None and address == payload_addr:
            st['handoff'] = regs_now(uc)
            st['handoff']['pc'] = address
            st['handoff']['vbar'] = vbar[0]
            st['outcome'] = 'linux-handoff'
            snap(uc, force=True)
            uc.emu_stop()
            return
        if not (text[0] <= address < text[1]):
            st['violations'].append(f'fetch outside the stage code at {address:#x}')
            uc.emu_stop()
            return
        if address in stub_at:
            m = stub_at[address]
            key = m['id'].split('.', 1)[1]
            v = vbar[0] if key == 'vbar' else sc['cp15'].get(key, 0)
            uc.reg_write(A.UC_ARM_REG_R0, v)
            uc.reg_write(A.UC_ARM_REG_PC, address + 4)
            return
        if address == probe_ldr:
            a = uc.reg_read(A.UC_ARM_REG_R1)
            if a in aborts:
                take_exception(uc, address, a)
            return
        if address == vbar_mcr:
            vbar[0] = uc.reg_read(A.UC_ARM_REG_R0)
            st['vbar'].append(vbar[0])
            uc.reg_write(A.UC_ARM_REG_PC, address + 4)
            return
        if address in snap_pcs:
            snap(uc)
            return
        if address == halt_pc + 4:
            st['outcome'] = st['outcome'] or 'halted'
            snap(uc, force=True)
            uc.emu_stop()

    def on_read(uc, access, address, size, value, _):
        if FB_BASE <= address < FB_END:
            st['violations'].append(f'framebuffer read at {address:#x}')
            uc.emu_stop()
            return
        if 0xb0000000 <= address < 0xb4000000:
            if address not in device_read_ok or size != 4:
                st['violations'].append(f'device read {address:#x}/{size} not on the allowlist')
                uc.emu_stop()
                return
            if address - I2C1 in (0x14, 0x18, 0x1c, 0x20) and I2C1 <= address < I2C1 + 0x30:
                try:
                    v = i2c.read(address - I2C1)
                except d2.Violation as e:
                    st['violations'].append(str(e))
                    uc.emu_stop()
                    return
            elif address == T0_VAL:
                v = t0_read()
                st['t0_reads'] += 1
            else:
                v = sc['mmio'].get(address, 0)
            st['mmio_reads'] += 1
            uc.mem_write(address, struct.pack('<I', v))
            return
        if not any(lo <= address and address + size <= hi for lo, hi in readable):
            st['violations'].append(f'RAM read {address:#x}/{size} outside the permitted regions')
            uc.emu_stop()

    def on_write(uc, access, address, size, value, _):
        if FB_BASE <= address < FB_END:
            st['fb_dirty'] = True
            return
        if 0xb0000000 <= address < 0xb4000000:
            if address not in device_write_ok or size != 4:
                st['violations'].append(f'device write {address:#x}={value:#x} not on the allowlist')
                uc.emu_stop()
                return
            st['i2c_writes'].append((address, value & 0xffffffff))
            try:
                i2c.write(address - I2C1, value & 0xffffffff)
            except d2.Violation as e:
                st['violations'].append(str(e))
                uc.emu_stop()
                return
            if pmic.powered_off:
                st['outcome'] = 'power-off'
                snap(uc, force=True)
                uc.emu_stop()
            return
        if not any(lo <= address and address + size <= hi for lo, hi in writable):
            st['violations'].append(f'RAM write {address:#x}/{size} outside the permitted regions (pc '
                                    f'{uc.reg_read(A.UC_ARM_REG_PC):#x})')
            uc.emu_stop()

    def on_invalid(uc, access, address, size, value, _):
        st['violations'].append(f'unmapped access {access} at {address:#x}/{size}')
        return False

    uc.hook_add(UC_HOOK_CODE, on_code, begin=0, end=text[0] - 1)
    uc.hook_add(UC_HOOK_CODE, on_code, begin=text[1], end=0xffffffff)
    hooks = sorted(stub_at) + [probe_ldr, vbar_mcr, halt_pc + 4] + snap_pcs
    for a in hooks:
        uc.hook_add(UC_HOOK_CODE, on_code, begin=a, end=a)
    uc.hook_add(UC_HOOK_MEM_READ, on_read, begin=0, end=0xffffffff)
    for lo, hi in ((0, entry_rw[0]), (entry_rw[1], 0xffffffff)):
        uc.hook_add(UC_HOOK_MEM_WRITE, on_write, begin=lo, end=hi - 1)
    uc.hook_add(UC_HOOK_MEM_INVALID, on_invalid)
    d2.restore_entry_registers(uc, A, sc)
    t_start = time.monotonic()
    error = None
    pc = 0x8000
    deadline = t_start + timeout_s
    while True:
        remaining = int((deadline - time.monotonic()) * 1e6)
        if remaining <= 0:
            error = f'wall-clock timeout after {timeout_s} s'
            break
        try:
            uc.emu_start(pc, 0xffffffff, timeout=remaining)
        except UcError as ex:
            error = str(ex)
        if st['violations'] or st['outcome'] or error:
            break
        new_pc = uc.reg_read(A.UC_ARM_REG_PC)
        if new_pc == pc:
            break
        pc = new_pc
    payload_intact = None
    if payload_addr:
        payload_intact = bytes(uc.mem_read(payload_addr, payload_size)) == body[payload_off:payload_off + payload_size]
    record = bytes(uc.mem_read(REC_BASE, 0x4900)) if record_rw else None
    sizes = {k: v[1] for k, v in syms.items()}
    diag = read_diagnostics(uc, sym, sizes)
    res = dict(profile=sc.get('profile'), scenario=sc['name'], classification=sc['classification'], error=error,
               outcome=st['outcome'], violations=st['violations'], modelled_ms=round(now_ms(), 1),
               t0_reads=st['t0_reads'], t0_stopped=clock_state['stopped'], mmio_reads=st['mmio_reads'],
               i2c_writes=len(st['i2c_writes']), pmic_writes=[e for e in pmic.log if e[0].startswith('w')],
               pmic_transfers=len(i2c.transfers), key_samples=len(pmic.key_reads), vbar_writes=st['vbar'],
               handoff=st['handoff'], payload_address=payload_addr, payload_intact=payload_intact,
               powered_off=pmic.powered_off, screens=len(st['screens']), wall_s=round(time.monotonic() - t_start, 1),
               image=dict(sha256=hashlib.sha256(image).hexdigest(), name=hdr['name']), diagnostics=diag,
               key_reads=pmic.key_reads, pokes=poke_done)
    if st['handoff']:
        res['handoff_check'] = handoff_check(st['handoff'], sc)
    return res, record, st['snapshots']


def handoff_check(h, sc):
    """The state at the first zImage instruction against the inherited entry state (only PC may differ)."""
    e = sc['entry']
    rows = []
    for n in [f'r{i}' for i in range(13)] + ['sp', 'lr', 'cpsr', 'spsr']:
        rows.append(dict(item=n, expected=e.get(n, 0), got=h[n], ok=h[n] == e.get(n, 0)))
    for mode in ('abt', 'und'):
        for k in ('sp', 'lr', 'spsr'):
            want = sc['banked'][mode][k]
            rows.append(dict(item=f'{mode}_{k}', expected=want, got=h['banked'][mode][k],
                             ok=h['banked'][mode][k] == want))
    rows.append(dict(item='vbar', expected=sc['cp15']['vbar'], got=h['vbar'], ok=h['vbar'] == sc['cp15']['vbar']))
    rows.append(dict(item='sctlr MMU/D-cache off', expected=0, got=h['sctlr'] & 5, ok=h['sctlr'] & 5 == 0))
    return dict(rows=rows, ok=all(r['ok'] for r in rows))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--image', type=Path, required=True)
    p.add_argument('--elf', type=Path, required=True)
    p.add_argument('--profile', default='L0')
    p.add_argument('--keys', default='', help='press intervals in ms, e.g. 3000:3300,5000:5100')
    p.add_argument('--snapshots', type=Path)
    p.add_argument('--json', type=Path)
    a = p.parse_args(argv)
    keys = [tuple(float(x) for x in k.split(':')) for k in a.keys.split(',') if k]
    sc = scenario(profile=a.profile, keys=keys)
    res, record, snaps = run(a.image.read_bytes(), a.elf, sc, snapshots=[] if a.snapshots else None)
    if a.snapshots:
        a.snapshots.mkdir(parents=True, exist_ok=True)
        for i, h, fb, t in snaps:
            (a.snapshots / f'screen-{i:03d}-{t:06d}ms.png').write_bytes(d2.png(fb))
    text = json.dumps(res, indent=1, default=lambda x: hex(x) if isinstance(x, int) else str(x))
    if a.json:
        a.json.write_text(text + '\n')
    print(text)
    return 0 if not res['violations'] and not res['error'] else 1


if __name__ == '__main__':
    sys.exit(main())
