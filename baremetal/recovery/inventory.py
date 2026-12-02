#!/usr/bin/env python3
"""Measurement inventory of the ATM7039S recovery stage (PR #12 part 3). Single source of truth for every hardware
access the recovery stage can make.

    python baremetal/recovery/inventory.py            # check: measurements.json equals this module's output
    python baremetal/recovery/inventory.py --write    # regenerate (reviewed changes only)

No row is new: every MMIO, CP15 and PMIC row is selected *by id* from the reviewed diag-2 allowlist
(baremetal/diag/inventory.py), which the 2026-12-01 physical run read successfully at the same handoff point
(OBS-003). Address, width, access class, clock-gate prerequisite, semantics and evidence are copied unchanged; this
module only adds the recovery role of each row:

  control   read by every profile (R, L0, L1, L2): the time base, the I2C1 readiness gates, the PMIC identity and
            power-key register, the CP15 registers the handoff restores or checks.
  s0        profile L2 only: the pre-Linux snapshot at the original U-Boot handoff, before any recovery activity
            beyond the control reads (stage S0 of the unified diagnostic record).
  s1        profile L2 only: the subset re-read immediately before the jump to Linux (stage S1), so that changes
            made by the recovery stage can be separated from changes made by Linux.

Excluded rows of diag-2 stay excluded. The PMIC write rows are the three diag-2 termination rows, unchanged
(``termination``). Nothing here widens the diag-2 allowlist: tests check that every row equals its diag-2 source.

The recovery stage does not use the diag-2 probe-class CP15 rows (SCR, SDER, NSACR, MVBAR): they need a fault to
be taken to be informative, and the recovery stage keeps the inherited exception state as untouched as possible.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent


def _load_diag_inventory():
    import importlib.util
    spec = importlib.util.spec_from_file_location('atm7039s_diag2_inventory', ROOT / 'baremetal' / 'diag' / 'inventory.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


diag_inventory = _load_diag_inventory()

OUT_JSON = HERE / 'measurements.json'
SCHEMA_VERSION = 1

# Entry registers saved by start.S (slot = word index in entry_save). Read from the saved copy, no hardware access.
ENTRY_SLOTS = [f'r{i}' for i in range(13)] + ['sp', 'lr', 'cpsr', 'spsr', 'stub_address',
                                              'abt_sp', 'abt_lr', 'abt_spsr', 'und_sp', 'und_lr', 'und_spsr']

CONTROL = [
    # time base (diag-2 timer.c)
    'cmu.devclken0', 'cmu.devclken1', 'timer.t0_ctl', 'timer.t0_val',
    # PMIC bus readiness (diag-2 pmic.c pmic_bus_ready)
    'i2c1.ctl', 'i2c1.clkdiv',
    # handoff: VBAR is restored before the jump, SCTLR is checked (MMU/caches off), MIDR shown on screen
    'cp15.sctlr', 'cp15.vbar', 'cp15.midr',
    # PMIC: identity, wake/EN_S1 gates, the power key (SYS_CTL2 bit 15) and the S4 selection register
    'pmic.saddr', 'pmic.sys_ctl0', 'pmic.sys_ctl1', 'pmic.sys_ctl2', 'pmic.sys_ctl3',
]

S0_SECTIONS = ('mpcore', 'gic', 'timers', 'watchdog', 'cmu', 'sps', 'gpio', 'pinmux', 'dram', 'display', 'storage',
               'uart', 'i2c', 'l2c')
S0_PMIC = ('pmic.saddr', 'pmic.chip_ver', 'pmic.sys_ctl0', 'pmic.sys_ctl1', 'pmic.sys_ctl2', 'pmic.sys_ctl3',
           'pmic.sys_ctl4', 'pmic.sys_ctl5', 'pmic.sys_ctl6', 'pmic.sys_ctl7', 'pmic.sys_ctl8', 'pmic.sys_ctl9',
           'pmic.dc1_ctl0', 'pmic.dc2_ctl0', 'pmic.dc3_ctl0', 'pmic.switch_ctl', 'pmic.charger_ctl0',
           'pmic.charger_ctl1', 'pmic.apds_ctl', 'pmic.batvadc', 'pmic.wallvadc', 'pmic.vbusvadc', 'pmic.ictempadc',
           'pmic.abnormal_status')
S1_IDS_PREFIX = ('gicd.ctlr', 'gicd.isenabler', 'gicd.ispendr', 'gicd.isactiver', 'gicc.ctlr', 'gicc.pmr',
                 'gicc.hppir', 'scu.ctrl', 'scu.power', 'timer.', 'wdt.ctrl', 'cmu.', 'de.', 'lcd.', 'sd2.sd_en',
                 'sd2.sd_ctl', 'sd2.sd_state', 'dma.ch0_start', 'dma.ch1_start', 'dma.ch2_start', 'dma.ch3_start',
                 'i2c1.', 'l2c.ctrl', 'cp15.sctlr', 'cp15.vbar', 'cp15.ttbr0', 'cp15.dacr', 'cp15.actlr',
                 'pmic.sys_ctl0', 'pmic.sys_ctl1', 'pmic.sys_ctl2', 'pmic.sys_ctl3')


def _diag_rows():
    doc = diag_inventory.document()
    return doc, {m['id']: m for m in doc['measurements']}


def rows():
    doc, by_id = _diag_rows()
    out = []

    def add(m, roles):
        r = {k: v for k, v in m.items() if k not in ('index', 'repeat')}
        r['diag2_index'] = m['index']
        r['source'] = 'baremetal/diag/inventory.py (diag-2 reviewed row, unchanged)'
        r['roles'] = roles
        r['repeat'] = 1
        out.append(r)
    for i, slot in enumerate(ENTRY_SLOTS):
        out.append(dict(id=f'rentry.{slot}', name=f'entry {slot}', kind='entry', cls='C1', slot=i, width=32,
                        gate='none', section='cpu', purpose='inherited register at the recovery-stage entry (saved by '
                        'start.S before any change); restored before the jump to Linux', evidence=['arm-arm'],
                        source='baremetal/recovery/start.S', roles=['control', 's0'], repeat=1,
                        semantics='saved copy in RAM; no hardware access', side_effects='none',
                        safety='architectural register value saved at entry'))
    s0_ids = []
    for m in doc['measurements']:
        if m['kind'] == 'cp15' and not m.get('probe') and m['id'] != 'cp15.isr_after':
            s0_ids.append(m['id'])
        elif m['kind'] == 'mmio' and m['section'] in S0_SECTIONS:
            s0_ids.append(m['id'])
    s0_ids += list(S0_PMIC)
    s1_ids = [i for i in s0_ids if i.startswith(S1_IDS_PREFIX)]
    seen = set()
    for ident in CONTROL + s0_ids:
        if ident in seen:
            continue
        seen.add(ident)
        roles = []
        if ident in CONTROL:
            roles.append('control')
        if ident in s0_ids:
            roles.append('s0')
        if ident in s1_ids:
            roles.append('s1')
        add(by_id[ident], roles)
    for i, r in enumerate(out):
        r['index'] = i
    return out


def document():
    doc, _ = _diag_rows()
    ms = rows()
    return dict(
        schema_version=SCHEMA_VERSION, id='atm7039s-recovery-measurements',
        status='PR #12 part 3. Generated by baremetal/recovery/inventory.py from the reviewed diag-2 allowlist; every '
               'row is a diag-2 row selected by id (address, class, gate, semantics and evidence unchanged).',
        diag2_inventory_sha256=hashlib.sha256(diag_inventory.serial(doc).encode()).hexdigest(),
        sources=doc['sources'], gates=doc.get('gates', {}),
        roles=dict(control='every profile (R, L0, L1, L2)', s0='profile L2: snapshot at the U-Boot handoff',
                   s1='profile L2: re-read immediately before the jump to Linux'),
        counts=dict(total=len(ms), control=sum('control' in m['roles'] for m in ms),
                    s0=sum('s0' in m['roles'] for m in ms), s1=sum('s1' in m['roles'] for m in ms)),
        measurements=ms, termination=doc['termination'],
        allowed_writes=dict(
            mmio=doc['allowed_writes']['mmio'],
            ram='the recovery stage owns [0x00800000, 0x00c00000) (.bss and stacks), its own entry save area, the '
                'inherited framebuffer [0x0fc00000, 0x0fd2c000) and, in profile L2 only, the reserved diagnostic '
                'record [0x0fd2c000, 0x0fd3c000)',
            cp15=['VBAR: set to the recovery vectors after it was saved; restored to the saved value before the jump']),
        excluded=doc.get('excluded', []))


def serial(doc):
    return json.dumps(doc, indent=1, sort_keys=True) + '\n'


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--write', action='store_true')
    a = p.parse_args(argv)
    text = serial(document())
    if a.write:
        OUT_JSON.write_text(text)
        print(f'wrote {OUT_JSON}')
        return 0
    if not OUT_JSON.exists() or OUT_JSON.read_text() != text:
        print('baremetal/recovery/measurements.json differs from inventory.py (run with --write after review)',
              file=sys.stderr)
        return 1
    print('recovery inventory: measurements.json is current')
    return 0


if __name__ == '__main__':
    sys.exit(main())
