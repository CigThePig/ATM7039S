#!/usr/bin/env python3
"""Linux-stage hardware access inventory of the PR #12 part 3 /init (profiles L0 and L2).

    python linux/initramfs/part3/inventory.py            # check linux-measurements.json is current
    python linux/initramfs/part3/inventory.py --write    # regenerate (reviewed changes only)

Rows are diag-2 rows selected by id (address, width, semantics, evidence unchanged). A register that PR #11 read
safely *before* Linux is not assumed safe *under* Linux: every row carries a Linux-stage classification and only
``passive-read`` rows are ever read (through an O_SYNC /dev/mem mapping of the containing page, 32-bit aligned):

  passive-read      configuration/status register of a block no Linux driver in this kernel owns
                    (CONFIG_CLK_ACTIONS, PINCTRL, MMC, DMADEVICES, I2C, display drivers are all off), no read side
                    effect per the diag-2 review: read in stage S3 (userspace entry) and S4 (before termination)
  driver-owned      a Linux driver owns the block (GIC: irq-gic; Owl T0/T1: timer-owl): NOT read; Linux-provided
                    state (/proc/interrupts, clocksource/clockevent sysfs, /proc/timer_list) is used instead
  transaction       I2C1 PMIC access with controller writes (diag-2 pmic.c transport): only the termination gates
                    and the termination itself (S4), and in L2 the read-only SYS_CTL0..3 observations
  not-at-this-stage everything else of the diag-2 inventory (listed by section, never accessed)

The termination writes are the three diag-2 rows, unchanged (``termination``). The /init refuses any address that
is not a passive-read row or an I2C1 transfer register (allowed_writes is the diag-2 I2C1 list).
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
OUT_JSON = HERE / 'linux-measurements.json'


def _diag():
    spec = importlib.util.spec_from_file_location('atm7039s_diag2_inventory_l', ROOT / 'baremetal/diag/inventory.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PASSIVE_PREFIX = ('cmu.', 'sps.', 'de.', 'lcd.', 'sd2.sd_en', 'sd2.sd_ctl', 'sd2.sd_state', 'dma.ch0_start',
                  'dma.ch1_start', 'dma.ch2_start', 'dma.ch3_start', 'i2c1.ctl', 'i2c1.clkdiv', 'i2c1.stat',
                  'i2c1.fifostat', 'l2c.ctrl', 'l2c.aux_ctrl', 'scu.ctrl', 'scu.config', 'scu.power', 'wdt.ctrl',
                  'twd.ctrl', 'gtimer.ctrl', 'gpio.mfp_ctl', 'ddr.upctl_008', 'ddr.upctl_080', 'ddr.publ_00c')
DRIVER_OWNED = {'gicd.': 'irq-gic owns the distributor (use /proc/interrupts)',
                'gicc.': 'irq-gic owns the CPU interface; GICC_IAR is an acknowledge register',
                'timer.': 'timer-owl owns T0 (clocksource) and T1 (clock event); use the clocksource/clockevent sysfs'}
TRANSACTION = ('pmic.saddr', 'pmic.sys_ctl0', 'pmic.sys_ctl1', 'pmic.sys_ctl2', 'pmic.sys_ctl3')
CONTROL = ('cmu.devclken0', 'cmu.devclken1', 'i2c1.ctl', 'i2c1.clkdiv')


def rows():
    di = _diag()
    doc = di.document()
    out = []
    for m in doc['measurements']:
        ident = m['id']
        cls = None
        reason = None
        if ident.startswith(PASSIVE_PREFIX) and m['kind'] == 'mmio':
            cls, reason = 'passive-read', 'no Linux driver owns this block in the experimental kernel; reviewed ' \
                                          'non-destructive configuration/status register (diag-2)'
        elif m['kind'] == 'pmic' and ident in TRANSACTION:
            cls, reason = 'transaction', 'I2C1 read with the diag-2 stock-framing transport; no I2C driver in Linux'
        else:
            for pre, why in DRIVER_OWNED.items():
                if ident.startswith(pre):
                    cls, reason = 'driver-owned', why
        if cls is None:
            continue
        r = {k: m[k] for k in ('id', 'name', 'kind', 'cls', 'width', 'gate', 'section', 'purpose', 'evidence',
                               'semantics') if k in m}
        if m['kind'] == 'mmio':
            r['address'] = m['address']
        if m['kind'] == 'pmic':
            r['pmic_reg'] = m['pmic_reg']
        r['linux_access'] = cls
        r['linux_reason'] = reason
        r['control'] = ident in CONTROL or ident in TRANSACTION
        r['source'] = 'baremetal/diag/inventory.py (diag-2 reviewed row)'
        out.append(r)
    for i, r in enumerate(out):
        r['index'] = i
    return out, doc


def document():
    ms, doc = rows()
    di = _diag()
    secs = sorted({m['section'] for m in doc['measurements']} - {m['section'] for m in ms})
    return dict(
        schema_version=1, id='atm7039s-linux-stage-measurements',
        status='PR #12 part 3: Linux-stage (S3/S4) access classification of diag-2 rows for the part 3 /init.',
        diag2_inventory_sha256=hashlib.sha256(di.serial(doc).encode()).hexdigest(),
        classes={'passive-read': 'read through O_SYNC /dev/mem (32-bit aligned), S3 and S4',
                 'driver-owned': 'never read; Linux-provided state used instead',
                 'transaction': 'I2C1 PMIC read (diag-2 transport), termination gates and S4 only',
                 'not-at-this-stage': 'never accessed under Linux'},
        not_at_this_stage_sections=secs,
        counts={c: sum(1 for m in ms if m['linux_access'] == c) for c in ('passive-read', 'driver-owned',
                                                                          'transaction')},
        measurements=ms, termination=doc['termination'],
        allowed_writes=dict(mmio=doc['allowed_writes']['mmio'], ram='none outside the process; the record region '
                            '[0x0fd2c000, 0x0fd3c000) checkpoint slots only (profile L2)'))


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
        print('linux-measurements.json differs from inventory.py', file=sys.stderr)
        return 1
    print('linux-stage inventory: linux-measurements.json is current')
    return 0


if __name__ == '__main__':
    sys.exit(main())
