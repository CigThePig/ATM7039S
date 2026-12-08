#!/usr/bin/env python3
"""Firmware-backed validation of the PR #12 part 3 composite images (recovery stage + embedded zImage).

    python tools/part3_validate.py --firmware-dir DIR --profiles build/part3 [--json OUT] [--cases a,b,...]

Local only (needs the pinned Koriki v1.0 image). One verified replay of Koriki v1.0 SD2 (256 MiB) to checkpoint I,
then process-isolated branches (tools/checkpoint_branch.py), each overlaying only /uImage, /ramdisk.img,
/kernel.dtb and /uEnv.txt and running the ORIGINAL U-Boot to its 0x8000 entry (the Part 2 acceptance checks apply
unchanged), then continuing the SAME guarded execution through:

  recovery-entry    0x8000       the recovery stage's first instruction (U-Boot handoff state recorded)
  zimage-entry      0x8000+off   the embedded zImage's first instruction after the modelled confirmation: every
                                 general-purpose register, CPSR, SPSR and the banked ABT/UND registers must equal
                                 the recovery-entry state, VBAR the inherited value, SCTLR unchanged
  decompressor-relocated ... init-irq   the Part 2 boundaries (tools/linux_offline_execution.py), at the SAME
                                 addresses as the direct boot (head.S relocation does not depend on where the
                                 zImage was entered)

Modelled operator: the recovery stage reads the power key (ATC2603C SYS_CTL2 bit 15) through the PR #10 I2C1/PMIC
models. The PR #10 PMIC model has no value for SYS_CTL2 (the firmware never reads it), so its configuration bits
are a DECLARED INJECTION of the physical OBS-003 value 0x2680; bit 15 follows the declared press timeline in modelled
T0 time (the T0 word the stage itself just read). For the power-down cases SYS_CTL1 is either the PR #10 hypothesis
(0: the stage must refuse, as diag-2 did under the same model) or the declared OBS-003 value 0x004f (the stage must
perform exactly the three termination writes through the PR #10 I2C model; power removal is not modelled).

Comparison with the direct Part 2 boot: Linux boundary addresses, registers r0-r2/CPSR, SCTLR/TTBR0, the
decompressed Image bytes and the DTB/initrd/kinfo region hashes must be identical when the same DTB and initramfs are
used (case l0-equivalence); the framebuffer differs only because the recovery stage drew its screens before the jump
(it is then constant from zimage-entry on), which is declared, not hidden.

Classification: emulated original firmware + genuine instruction execution of the compiled recovery stage and
Linux by the Unicorn ARM core under the PR #10 models. Not a hardware observation, not a Linux boot.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'baremetal'))
import linux_offline_execution as loe  # noqa: E402

T0_VAL = 0xB0168010
T0_PER_MS = 24000
OBS003_SYS_CTL2 = 0x2680
OBS003_SYS_CTL1 = 0x004F
OBS003_I2C1_STAT = 0x94      # I2C1 STAT after U-Boot's last transfer (OBS-003): TCB, STPD, IRQP; BBB clear
REC_REGION = (0x0FD2C000, 0x0FD3C000)


def _elf_symbols(path):
    from elftools.elf.elffile import ELFFile
    with open(path, 'rb') as f:
        return {s.name: s['st_value'] for s in ELFFile(f).get_section_by_name('.symtab').iter_symbols() if s.name}


class CompositeContinuation(loe.LinuxContinuation):
    """The Part 2 continuation plan with the recovery stage in front of the zImage."""

    def __init__(self, kbuild, initrd_payload_size, payload_address, stage_elf, keys=(), pmic_ctl1=None, deep=True,
                 with_record=False):
        super().__init__(kbuild, initrd_payload_size, deep=deep)
        syms = _elf_symbols(stage_elf)
        self.payload_address = payload_address
        self.halt_address = syms['cpu_wfi_halt'] + 4
        self.addresses = dict(self.addresses)
        self.addresses['recovery-entry'] = self.addresses.pop('linux-entry')
        self.addresses['zimage-entry'] = payload_address
        self.boundaries = ['recovery-entry', 'zimage-entry'] + self.boundaries[1:]
        self.stops = tuple(sorted({*self.stops, payload_address, self.halt_address}))
        self.keys = [tuple(k) for k in keys]
        self.pmic_ctl1 = pmic_ctl1
        self.with_record = with_record
        if with_record:
            self.protected = dict(self.protected, record=REC_REGION)
        self.phase = 'firmware'
        self.final_dtb_size = 0x3789          # Part 2 DTB window bound until the real final size is known
        self.recovery_fb_writes = 0
        self.recovery_protected_writes = []
        self.key_samples = []
        self.injections = [dict(what='PMIC SYS_CTL2 configuration bits', value=hex(OBS003_SYS_CTL2),
                                basis='physical OBS-003 capture (the PR #10 model has no value: firmware never '
                                      'reads it)'),
                           dict(what='PMIC SYS_CTL2 bit 15 (power key)', value=f'pressed during {self.keys} ms',
                                basis='declared modelled operator timeline (T0 time since recovery entry)')]
        self.injections.append(dict(what='I2C1 STAT (0xb0174008) reads by the recovery stage', value=hex(OBS003_I2C1_STAT),
                                    basis='physical OBS-003 value; the PR #10 I2C model holds no STAT (the firmware '
                                          'never reads it). Read only by the rcv-diag-2 termination observation, '
                                          'which displays it and makes no decision on it'))
        self.stat_reads = 0
        if pmic_ctl1 is not None:
            self.injections.append(dict(what='PMIC SYS_CTL1', value=hex(pmic_ctl1),
                                        basis='physical OBS-003 value instead of the PR #10 hypothesis 0'))
        self.plan['composite'] = dict(payload_address=hex(payload_address), halt_stop=hex(self.halt_address),
                                      injections=self.injections)

    def regions(self):
        r = dict(self.protected)
        r['dtb'] = (loe.DTB, loe.DTB + self.final_dtb_size)
        return r

    def observers(self):
        from unicorn import UC_HOOK_MEM_WRITE
        base = super().observers()

        def on_write(uc, access, address, size, value, user):
            if self.phase != 'recovery':
                return
            for name, (a, b) in self.regions().items():
                if address < b and a < address + size:
                    if name == 'framebuffer':
                        self.recovery_fb_writes += 1
                    elif name == 'record' and self.with_record:
                        pass                       # L2: the recovery stage owns the record before the jump
                    elif len(self.recovery_protected_writes) < 64:
                        self.recovery_protected_writes.append(dict(region=name, address=hex(address), size=size))
        lo = min(a for a, _ in self.regions().values())
        hi = max(b for _, b in self.regions().values())
        return base + ((UC_HOOK_MEM_WRITE, on_write, lo, hi - 1),)

    def install_operator(self, rt):
        """Wrap the PR #10 PMIC model's read of SYS_CTL2 (declared injection; every other register unchanged)."""
        pm = rt.pmic
        uc = rt.h.uc
        original = pm.read
        t0_entry = [None]

        def now_ms():
            v = struct.unpack('<I', bytes(uc.mem_read(T0_VAL, 4)))[0]
            if t0_entry[0] is None:
                t0_entry[0] = v
            return ((v - t0_entry[0]) & 0xFFFFFFFF) / T0_PER_MS

        def read(header, count):
            if len(header) == 1 and header[0] == 0x02 and count == 2:
                t = now_ms()
                v = OBS003_SYS_CTL2 | (0x8000 if any(a <= t < b for a, b in self.keys) else 0)
                pm.accesses.append(('r', 2, v))
                self.key_samples.append(round(t, 1))
                return [v >> 8, v & 0xFF]
            return original(header, count)
        pm.read = read
        i2c = rt.i2c
        i2c_read = i2c.read

        def i2c_read_obs(address):
            if address - i2c.base == 0x08 and self.phase == 'recovery':
                self.stat_reads += 1
                return OBS003_I2C1_STAT
            return i2c_read(address)
        i2c.read = i2c_read_obs
        if self.pmic_ctl1 is not None:
            pm.pmic.regs[0x01] = self.pmic_ctl1
            pm.known.add(0x01)
        now_ms()

    def run(self, rt, guard, final_dtb_size, progress=print):
        self.final_dtb_size = final_dtb_size
        self.mmio_at_entry = sum(rt.mmio_rows.values())
        self.i2c_at_entry = len(rt.i2c.transactions)
        self.gpio_at_entry = len(rt.h.gpio.log)
        first = self.snapshot(rt, 'recovery-entry', guard)
        first['all_registers'] = self._all_regs(rt)
        self.install_operator(rt)
        self.phase = 'recovery'
        self.armed = False
        terminal = None
        pmic_before = len(rt.pmic.accesses)
        for name in self.boundaries[1:]:
            progress(f'        resuming: next boundary {name} at {self.addresses[name]:#x} ...')
            guard.resume()
            terminal = guard.run()
            pc = rt.h.reg('pc')
            if terminal.get('outcome') != 'continuation-boundary':
                break
            if pc == self.halt_address:
                terminal = dict(terminal, outcome='recovery-halted')
                break
            if pc == self.error_address:
                terminal = dict(terminal, outcome='decompressor-error-path')
                break
            if pc != self.addresses[name]:
                terminal = dict(terminal, outcome='unexpected-boundary', expected=hex(self.addresses[name]))
                break
            rec = self.snapshot(rt, name, guard)
            if name == 'zimage-entry':
                rec['all_registers'] = self._all_regs(rt)
                rec['i2c_transactions_in_recovery'] = len(rt.i2c.transactions) - self.i2c_at_entry
                self.phase = 'linux'
                self.armed = True
                self.mmio_at_entry = sum(rt.mmio_rows.values())
                self.i2c_at_entry = len(rt.i2c.transactions)
                self.gpio_at_entry = len(rt.h.gpio.log)
        self.armed = False
        self.phase = 'done'
        reached = [r['boundary'] for r in self.records]
        pmic_ops = rt.pmic.accesses[pmic_before:]
        return dict(
            classification='emulated original firmware, then genuine execution of the compiled recovery stage and '
                           'Linux by the Unicorn ARM core under the PR #10 models; declared operator/PMIC injections; '
                           'caches and TLB not modelled; not a hardware observation and not a Linux boot',
            plan=self.plan, boundaries=self.records, reached=reached, deepest_boundary=reached[-1],
            completed_all_boundaries=reached == self.boundaries,
            terminal={k: (hex(v) if isinstance(v, int) and k in ('pc', 'linked_pc') else v)
                      for k, v in (terminal or {}).items()},
            protected_region_writes_after_entry=self.protected_writes,
            recovery_phase=dict(framebuffer_word_writes=self.recovery_fb_writes,
                                protected_region_writes=self.recovery_protected_writes,
                                key_samples=len(self.key_samples), first_key_sample_ms=self.key_samples[:1],
                                injected_i2c_stat_reads=self.stat_reads,
                                last_key_sample_ms=self.key_samples[-1:],
                                pmic_writes=[list(a) for a in pmic_ops if a[0] == 'w'],
                                pmic_reads=sorted({a[1] for a in pmic_ops if a[0] == 'r'})),
            kernel_log=self.kernel_log(rt) if reached[-1] in dict(loe.DEEP) else None,
            injections=self.injections)

    @staticmethod
    def _all_regs(rt):
        from unicorn import arm_const as A
        uc = rt.h.uc
        out = {f'r{i}': uc.reg_read(getattr(A, f'UC_ARM_REG_R{i}')) for i in range(13)}
        out.update(sp=uc.reg_read(A.UC_ARM_REG_SP), lr=uc.reg_read(A.UC_ARM_REG_LR),
                   cpsr=uc.reg_read(A.UC_ARM_REG_CPSR), spsr=uc.reg_read(A.UC_ARM_REG_SPSR))
        cpsr = out['cpsr']
        for mode, code in (('abt', 0x17), ('und', 0x1B)):
            uc.reg_write(A.UC_ARM_REG_CPSR, (cpsr & ~0x1F) | code)
            out[f'{mode}_sp'] = uc.reg_read(A.UC_ARM_REG_SP)
            out[f'{mode}_lr'] = uc.reg_read(A.UC_ARM_REG_LR)
            out[f'{mode}_spsr'] = uc.reg_read(A.UC_ARM_REG_SPSR)
        uc.reg_write(A.UC_ARM_REG_CPSR, cpsr)
        for nm, args in (('vbar', (15, 0, 12, 0, 0, 0, 0)), ('sctlr', (15, 0, 1, 0, 0, 0, 0))):
            try:
                out[nm] = uc.cpr_read(*args)
            except Exception:  # noqa: BLE001
                out[nm] = None
        return {k: (hex(v) if isinstance(v, int) else v) for k, v in out.items()}


def _s0_address(address):
    if address is None:
        return False
    a = int(address, 16) if isinstance(address, str) else address
    inv = json.loads((ROOT / 'baremetal/recovery/measurements.json').read_text())['measurements']
    return any(m.get('address') == a and 's0' in m['roles'] for m in inv)


MARKER_SURFACE = (0x0FC00000, 0x0FC00000 + 20 * 2560)


def composite_checks(res, direct=None, markers=False):
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    by = {r['boundary']: r for r in res['boundaries']}
    a, z = by.get('recovery-entry'), by.get('zimage-entry')
    add('reached the embedded zImage after the modelled confirmation', z is not None and z['at_expected_address'],
        res['terminal'].get('outcome'))
    if a and z:
        diff = {k: (a['all_registers'][k], z['all_registers'][k]) for k in a['all_registers']
                if a['all_registers'][k] != z['all_registers'][k]}
        add('zImage entered with every register, CPSR, SPSR, banked ABT/UND register, VBAR and SCTLR equal to the '
            'U-Boot handoff state (only PC differs)', not diff, diff)
        add('DTB, initrd and kinfo unchanged by the recovery stage',
            all(a['region_sha256'][k] == z['region_sha256'][k] for k in ('dtb', 'initrd', 'kinfo')),
            {k: (a['region_sha256'][k][:12], z['region_sha256'][k][:12]) for k in ('dtb', 'initrd', 'kinfo')})
    add('no recovery-stage store into the DTB, initrd or kinfo', not res['recovery_phase']['protected_region_writes'],
        res['recovery_phase']['protected_region_writes'][:4])
    add('no PMIC write on the Linux-launch path', not res['recovery_phase']['pmic_writes'],
        res['recovery_phase']['pmic_writes'])
    add('every planned Linux boundary reached in order', res['completed_all_boundaries'], res['reached'])
    for name in ('decompressor-relocated', 'decompression-complete', 'kernel-entry', 'kernel-virtual'):
        r = by.get(name)
        add(f'{name}: at the planned address', r is not None and r['at_expected_address'], r and r['reached_pc'])
    b2 = by.get('decompression-complete')
    add('decompressed kernel byte-identical to arch/arm/boot/Image',
        b2 is not None and b2['decompressed_image']['identical_to_Image'])
    b3 = by.get('kernel-entry')
    add('kernel entered with r0 = 0, r2 = DTB and MMU/D-cache off',
        b3 is not None and b3['registers']['r0'] == '0x0' and b3['registers']['r2'] == hex(loe.DTB)
        and int(b3['cp15']['sctlr'], 16) & 5 == 0, b3 and b3['registers'])
    linux = [r for r in res['boundaries'] if r['boundary'] not in ('recovery-entry',)]
    if linux and not markers:
        add('framebuffer constant from zimage-entry on (Linux early boot draws nothing)',
            len({r['region_sha256']['framebuffer'] for r in linux}) == 1)
        add('DTB, initrd and kinfo constant through every Linux boundary',
            all(len({r['region_sha256'][k] for r in linux}) == 1 for k in ('dtb', 'initrd', 'kinfo')))
    pw = res['protected_region_writes_after_entry']
    if markers:
        outside = [w for w in pw if not (w['region'] == 'framebuffer' and
                                         MARKER_SURFACE[0] <= int(w['physical'], 16) < MARKER_SURFACE[1])]
        add('Linux stores into protected regions only on the declared marker surface (framebuffer rows 0-19)',
            not outside, outside[:4])
        m = res.get('marker_pixels')
        if m is not None:
            add('CP4 and CP5 tiles drawn by the instrumented kernel before init_IRQ, and the checkpoint word of the '
                'latest (rightmost) marker CP5 complete', m.get('CP4') and m.get('CP5') and m.get('word_of_latest_CP5'), m)
            add('no CP6/CP7 marker before init_IRQ (markers never claim a later step)', not m.get('CP6') and
                not m.get('CP7'), m)
    else:
        add('no store into a protected region after the zImage entry', not pw, pw[:4])
    last = res['boundaries'][-1] if res['boundaries'] else {}
    add('no MMIO, I2C or GPIO access by Linux code', last.get('mmio_accesses_since_entry') == 0
        and last.get('i2c_transactions_since_entry') == 0 and last.get('gpio_log_entries_since_entry') == 0,
        {k: last.get(k) for k in ('mmio_accesses_since_entry', 'i2c_transactions_since_entry',
                                  'gpio_log_entries_since_entry')})
    if direct is not None:
        dby = {r['boundary']: r for r in direct['boundaries']}
        same_addr = all(by[n]['reached_pc'] == dby[n]['reached_pc'] for n in dby if n in by and n != 'linux-entry')
        add('every Linux boundary at the same address as the direct boot', same_addr)
        cmp = {}
        for n, r in by.items():
            if n in dby and n not in ('linux-entry',):
                d = dby[n]
                diff = [k for k in ('r0', 'r1', 'r2', 'cpsr') if r['registers'][k] != d['registers'][k]]
                diff += [k for k in ('sctlr', 'ttbr0') if r['cp15'][k] != d['cp15'][k]]
                diff += [f'region:{k}' for k in ('dtb', 'initrd', 'kinfo') if r['region_sha256'][k] != d['region_sha256'][k]]
                if diff:
                    cmp[n] = diff
        add('same r0-r2/CPSR, SCTLR/TTBR0 and DTB/initrd/kinfo hashes as the direct boot at every shared boundary '
            '(same DTB and initramfs)', not cmp, cmp)
        if res.get('kernel_log') and direct.get('kernel_log'):
            add('identical decoded kernel log up to init_IRQ', res['kernel_log']['records'] ==
                direct['kernel_log']['records'])
    return rows


def _branch(rt, record, files, uenv, contract, budget, spec):
    import linux_uboot_acceptance as lua
    import legacy_uimage
    linux = None
    if spec['mode'] == 'direct':
        linux = loe.LinuxContinuation(spec['kbuild'], len(legacy_uimage.payload_of(files['ramdisk'])), deep=True)
    else:
        linux = CompositeContinuation(spec['kbuild'], len(legacy_uimage.payload_of(files['ramdisk'])),
                                      spec['payload_address'], spec['stage_elf'], keys=spec.get('keys', ()),
                                      pmic_ctl1=spec.get('pmic_ctl1'), with_record=spec.get('record', False))
    result, final = lua.continue_to_entry(rt, files['image'], files['dtb'], uenv, files['ramdisk'], budget,
                                          progress=lambda *_: None, linux=linux)
    checks = lua.acceptance_checks(result, final, files['dtb'], contract)
    checks += lua.real_artifact_checks(result, final, files['dtb'], files['image'], files['ramdisk'], uenv)
    out = dict(acceptance_checks=checks, accepted=all(c['passed'] for c in checks),
               linux_execution=result.get('linux_execution'), guard=result['guard'],
               console_tail=result['console_tail'][-600:], final_dtb=result.get('final_dtb'),
               image_sha256=hashlib.sha256(files['image']).hexdigest())
    if spec.get('markers') and result.get('linux_execution'):
        fb = bytes(rt.h.uc.mem_read(MARKER_SURFACE[0], MARKER_SURFACE[1] - MARKER_SURFACE[0]))

        px = lambda x, y: struct.unpack_from('<I', fb, y * 2560 + 4 * x)[0]  # noqa: E731

        def tile(n):
            return all(px(16 * n + i, y) == 0xFF00C000 for y in range(16) for i in range(16))

        def word(n):       # 32 columns wide: only the rightmost (latest) marker's word is complete by design
            w = 0x41540000 | n
            return all(px(16 * n + b, y) == (0xFFFFFFFF if (w >> (31 - b)) & 1 else 0xFF000000)
                       for y in range(16, 20) for b in range(32))
        result['linux_execution']['marker_pixels'] = {f'CP{n}': tile(n) for n in (4, 5, 6, 7)}
        result['linux_execution']['marker_pixels']['word_of_latest_CP5'] = word(5)
    if spec.get('record') and result.get('linux_execution'):
        try:
            raw = bytes(rt.h.uc.mem_read(REC_REGION[0], 0x4900))
            import diag_record
            out['record'] = diag_record.parse_record(raw)
            for s in out['record']['sections'].values():
                s.pop('records', None)
        except Exception as e:  # noqa: BLE001 - reported
            out['record'] = dict(problem=str(e))
    return out


def cases_from(profiles_dir, direct_dir):
    """Branch specifications from tools/part3_build.py output (profiles.json) and the Part 2 direct build."""
    pd = Path(profiles_dir)
    man = json.loads((pd / 'profiles.json').read_text())
    direct = Path(direct_dir)

    def files(boot):
        b = Path(boot)
        return dict(image=(b / 'uImage').read_bytes(), ramdisk=(b / 'ramdisk.img').read_bytes(),
                    dtb=(b / 'kernel.dtb').read_bytes(), uenv=(b / 'uEnv.txt').read_bytes())
    out = [dict(name='direct-part2', mode='direct', files=files(direct / 'boot'), kbuild=str(direct / 'kernel'),
                expect='init-irq')]
    for p in man['profiles']:
        if p['id'] in ('B', 'L0-equivalence', 'L0-corrupt-kernel') or not p.get('built'):
            continue
        boot = pd / p['id'] / 'boot'
        stage_elf = str(pd / 'stage' / f'rcv-{p["stage_profile"]}.elf')
        base = dict(mode='composite', files=files(boot), stage_elf=stage_elf,
                    payload_address=int(p['composite']['payload']['address'], 16) if p['composite']['payload'] else 0,
                    kbuild=p.get('kbuild_dir'), record=p['id'] == 'L2')
        if p['id'] == 'R':
            out.append(dict(base, name='R-confirmed-inert', keys=[(3000, 3300)], expect='recovery-halted',
                            kbuild=str(direct / 'kernel')))
            out.append(dict(base, name='R-timeout-pr10-pmic', keys=[], expect='recovery-halted',
                            kbuild=str(direct / 'kernel')))
            out.append(dict(base, name='R-timeout-obs003-pmic', keys=[], pmic_ctl1=OBS003_SYS_CTL1,
                            expect='recovery-halted-after-3-writes', kbuild=str(direct / 'kernel')))
            continue
        if p['id'] == 'L2':
            # The S0 snapshot reads registers the PR #10 models never needed (the guard stops rather than invent a
            # value): the firmware-backed run of L2 ends at that model boundary; its Linux side is the L1 kernel
            # (validated by L1-confirmed) and its record path is validated in isolation and in generic emulation.
            out.append(dict(base, name='L2-confirmed', keys=[(3000, 3300)], expect='model-boundary-in-s0'))
        else:
            out.append(dict(base, name=f'{p["id"]}-confirmed', keys=[(3000, 3300)], expect='init-irq',
                            markers=p['id'] == 'L1'))
    eq = pd / 'L0-equivalence' / 'boot'
    if eq.exists():
        lay = json.loads((pd / 'L0-equivalence' / 'layout.json').read_text())
        out.append(dict(name='L0-equivalence-control', mode='composite', files=files(eq),
                        stage_elf=str(pd / 'stage' / 'rcv-L0.elf'), payload_address=int(lay['payload']['address'], 16),
                        kbuild=str(direct / 'kernel'), keys=[(3000, 3300)], expect='init-irq', compare_direct=True))
        bad = pd / 'L0-corrupt-kernel' / 'boot'
        if bad.exists():
            out.append(dict(name='L0-corrupted-embedded-kernel', mode='composite', files=files(bad),
                            stage_elf=str(pd / 'stage' / 'rcv-L0.elf'), payload_address=int(lay['payload']['address'], 16),
                            kbuild=str(direct / 'kernel'), keys=[(3000, 3300)], expect='recovery-halted'))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--firmware-dir', type=Path, required=True)
    ap.add_argument('--profiles', type=Path, default=ROOT / 'build' / 'part3')
    ap.add_argument('--direct', type=Path, default=ROOT / 'build' / 'linux')
    ap.add_argument('--cases', default='')
    ap.add_argument('--json', type=Path)
    a = ap.parse_args(argv)
    import checkpoint_branch
    import linux_uboot_acceptance as lua
    import uboot_memory as mem
    contract = json.loads((ROOT / 'specifications' / 'linux-bringup-contract.json').read_text())
    cases = cases_from(a.profiles, a.direct)
    if a.cases:
        want = set(a.cases.split(','))
        cases = [c for c in cases if c['name'] in want or c['name'] == 'direct-part2']
    rec = mem.committed_record(lua.RELEASE, lua.SCENARIO, mem.I)
    print(f'[1/2] replaying {lua.RELEASE} {lua.SCENARIO} to checkpoint I once for {len(cases)} branches (~2 min) ...',
          flush=True)
    results = {}
    t0 = time.monotonic()
    with mem.reloc.replay(a.firmware_dir, lua.RELEASE, lua.SCENARIO, mem.I, rec['sha256']) as (rt, record):
        for i, c in enumerate(cases, 1):
            print(f'[2/2] branch {i}/{len(cases)} {c["name"]} (expect {c["expect"]}) ...', flush=True)
            spec = {k: v for k, v in c.items() if k not in ('files',)}
            res, status = checkpoint_branch.branch(rt, record, _branch, c['files'], c['files']['uenv'], contract,
                                                   900_000_000, spec)
            if not res.get('ok'):
                results[c['name']] = dict(outcome='harness-error', error=res.get('error'), tb=res.get('traceback'))
                print(f'      harness error: {res.get("error")}', flush=True)
                continue
            results[c['name']] = dict(res['result'], spec={k: v for k, v in spec.items() if k != 'kbuild'})
            le = res['result'].get('linux_execution') or {}
            print(f'      accepted by U-Boot: {res["result"]["accepted"]}; deepest {le.get("deepest_boundary")}; '
                  f'terminal {le.get("terminal", {}).get("outcome")} ({time.monotonic() - t0:.0f} s)', flush=True)
    direct = (results.get('direct-part2') or {}).get('linux_execution')
    summary = {}
    for c in cases:
        r = results.get(c['name'], {})
        le = r.get('linux_execution') or {}
        rows = []
        if c['mode'] == 'composite' and le:
            if c['expect'] == 'init-irq':
                rows = composite_checks(le, direct if c.get('compare_direct') else None, markers=c.get('markers', False))
            elif c['expect'] == 'model-boundary-in-s0':
                term = le.get('terminal', {})
                rows = [dict(check='the guard stopped at a register the PR #10 models do not hold (no value invented)',
                             passed=term.get('outcome') in ('unmodeled-mmio-read', 'unmodeled-peripheral'),
                             detail={k: term.get(k) for k in ('outcome', 'address', 'detail')}),
                        dict(check='that register is an S0 row of the reviewed recovery inventory',
                             passed=_s0_address(term.get('address')), detail=term.get('address')),
                        dict(check='no PMIC write and no store into the DTB, initrd or kinfo before the boundary',
                             passed=not le['recovery_phase']['pmic_writes'] and
                             not le['recovery_phase']['protected_region_writes'], detail='')]
            else:
                term = le.get('terminal', {}).get('outcome')
                writes = le.get('recovery_phase', {}).get('pmic_writes', [])
                rows = [dict(check='recovery stage halted, Linux never entered', passed=term == 'recovery-halted'
                             and 'zimage-entry' not in le['reached'], detail=term)]
                regs = [w[1] for w in writes]
                if c['expect'] == 'recovery-halted-after-3-writes':
                    # each step writes only if the register does not already hold the target bits (diag-2 rule)
                    ok = regs == [r for r in (0, 3, 1) if r in regs] and regs[-1:] == [1] and not writes[-1][2] & 1
                    rows.append(dict(check='PMIC writes: the termination rows in order (a step whose register '
                                     'already holds its target is skipped), ending with the EN_S1 clear', passed=ok,
                                     detail=writes))
                else:
                    rows.append(dict(check='no PMIC write', passed=not writes, detail=writes))
                rows.append(dict(check='no recovery-stage store into the DTB, initrd or kinfo',
                                 passed=not le['recovery_phase']['protected_region_writes'], detail=''))
        elif c['mode'] == 'direct' and le:
            rows = [dict(check=x['check'], passed=x['passed'], detail=x.get('detail', '')) for x in loe.checks(
                le, 0)]
        rows.insert(0, dict(check='original U-Boot accepted the image set (Part 2 acceptance checks)',
                            passed=bool(r.get('accepted')), detail=[x['check'] for x in r.get('acceptance_checks', [])
                                                                    if not x['passed']]))
        summary[c['name']] = dict(expect=c['expect'], passed=all(x['passed'] for x in rows), checks=rows,
                                  deepest=le.get('deepest_boundary'), terminal=le.get('terminal', {}).get('outcome'))
        print(('PASS ' if summary[c['name']]['passed'] else 'FAIL ') + c['name'])
        for x in rows:
            print(('      PASS ' if x['passed'] else '      FAIL ') + x['check'] +
                  ('' if x['passed'] else f'  [{str(x["detail"])[:300]}]'))
    if a.json:
        a.json.write_text(json.dumps(dict(summary=summary, results=results), indent=1, default=str) + '\n')
    ok = all(s['passed'] for s in summary.values())
    print('PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
