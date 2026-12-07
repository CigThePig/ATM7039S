#!/usr/bin/env python3
"""Test registry of the ATM7039S bare-metal test suite (baremetal/suite/).

    python baremetal/suite/registry.py            # check that tests.json equals the generator output
    python baremetal/suite/registry.py --write    # regenerate tests.json after a reviewed registry change

The registry is the only place a suite test is declared. Each test has a stable number (used on the card, in
plans and in result files), a stable id, the access classes it uses (diag-2 classes C1..C5, plus R1 for an
ordinary RAM write to a declared test region), every RAM region it may write, its parameters with defaults and
bounds, and the meaning of every result record key. build.py generates the C tables from it; plan.py validates
plans against it; the emulator enforces the declared RAM regions; result_format.py names the records with it.

Hardware is still named only through the reviewed diag-2 measurement inventory (baremetal/diag/measurements.json):
the suite adds no MMIO address of its own.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'diag'))
import inventory  # noqa: E402

JSON_PATH = HERE / 'tests.json'
SCHEMA_VERSION = 1
MAX_PARAMS = 6

# Capture order of the inventory sections (diag-2 stage A, then stage B, then the PMIC), as in diag-2 main.c.
CAPTURE_ORDER = ['mpcore', 'gic', 'timers', 'watchdog', 'cmu', 'sps', 'gpio', 'pinmux', 'dram', 'display',
                 'storage', 'uart', 'i2c', 'l2c', 'pmic']

# The physical buttons of the original RG35XX, prompted by input-survey. POWER is deliberately absent: it is the
# PMIC ON/OFF key, and holding it about 8 s triggers the PMIC hardware reset (reports/power-management-shutdown.md).
BUTTONS = ['UP', 'DOWN', 'LEFT', 'RIGHT', 'A', 'B', 'X', 'Y', 'L1', 'L2', 'R1', 'R2', 'SELECT', 'START', 'MENU',
           'VOL+', 'VOL-']

# DRAM retention test region: 64 KiB at 192 MiB. Below U-Boot's LMB reservation [0x0debd4b8, 0x10000000), above
# every stock load address (uImage 0x7fc0, initrd 0x01ffffc0 .. ~0x023a5000, DTB 0x03800000, uEnv 0x04400000),
# and far from the runtime's own memory. Nothing else in the stock chain is known to use it after DRAM init.
RETENTION_BASE = 0x0c000000
RETENTION_SIZE = 0x10000


def section_numbers():
    """Inventory section -> its SEC_* number in the generated measurements.h (order of first appearance)."""
    out = {}
    for m in inventory.document()['measurements']:
        out.setdefault(m['section'], len(out))
    return out


def capture_default_mask():
    nums = section_numbers()
    return sum(1 << nums[s] for s in CAPTURE_ORDER)


def tests():
    nums = section_numbers()
    gpio_banks = 'ABCDE'
    survey_records = {
        **{f'{0x10 + b:#x}': f'gpio.{c.lower()}_inen at the start (input-enable bits)' for b, c in enumerate(gpio_banks)},
        **{f'{0x20 + b:#x}': f'gpio.{c.lower()}_dat idle baseline (first sample)' for b, c in enumerate(gpio_banks)},
        **{f'{0x28 + b:#x}': f'gpio.{c.lower()}_dat bits that changed while idle (noise mask)'
           for b, c in enumerate(gpio_banks)},
        'P*0x100+bank': 'prompt P (1-based button number), bank 0..4: bits that differed from the idle baseline in '
                        'at least 3/4 of the samples of the hold window (the button\'s candidate GPIO bits)',
        'P*0x100+0x8+bank': 'prompt P, bank 0..4: bits that differed in any sample of the window (transients)',
        'P*0x100+0xf': 'prompt P: number of samples in the hold window',
    }
    return [
        dict(number=1, id='handoff', title='Linux-entry handoff state',
             purpose='Entry registers, banked registers and CP15 exactly as inherited from U-Boot (captured by the '
                     'runner before its vectors are installed), the final device tree, vendor kinfo and the SRAM '
                     'loader structures. Records use the diag-2 measurement indices, so diag-2 tools read them.',
             classes=['C1', 'C2'], ram_writes=[], ram_reads=[], interactive=False, params=[],
             records={'measurement index': 'diag-2 inventory rows of sections cpu, ram and sram'},
             duration='under 5 s plus the screen', status='offline-verified'),
        dict(number=2, id='capture', title='Register capture by inventory section',
             purpose='Reads the selected diag-2 inventory sections with the diag-2 rules (clock gate first, '
                     'faults recorded, PMIC identity before any other PMIC read). With every section it repeats '
                     'the physically demonstrated diag-2 capture; with a few sections it re-checks one subsystem.',
             classes=['C3', 'C4'], ram_writes=[], ram_reads=[], interactive=False,
             params=[dict(name='sections', default=capture_default_mask(), min=1, max=capture_default_mask(),
                          kind='section-mask', choices={s: nums[s] for s in CAPTURE_ORDER},
                          help='inventory sections to read (pmic needs the full profile)')],
             records={'measurement index': 'diag-2 inventory rows of the selected sections'},
             duration='about 1 minute for every section (uncached), seconds for a few', status='offline-verified'),
        dict(number=3, id='timer-rate', title='Timer rates for the Linux device tree',
             purpose='Counts the Cortex-A9 global timer and private timer against the SoC T0 timer over a fixed '
                     'interval and shows a large T0-derived stopwatch for the video. The video timestamps give '
                     'the absolute T0 rate (24 MHz is the firmware constant, never measured); the counter ratios '
                     'give the global-timer and TWD clock (PERIPHCLK) for the Linux device tree.',
             classes=['C3'], ram_writes=[], ram_reads=[], interactive=False,
             params=[dict(name='seconds', default=20, min=5, max=120, help='measurement interval (T0 seconds)')],
             records={'0x0': 'T0 value at the start', '0x1': 'T0 value at the end',
                      '0x2': 'global timer low word at the start', '0x3': 'global timer high word at the start',
                      '0x4': 'global timer low word at the end', '0x5': 'global timer high word at the end',
                      '0x6': 'global timer control', '0x7': 'TWD control', '0x8': 'TWD counter at the start',
                      '0x9': 'TWD counter at the end', '0xa': 'TWD load', '0xb': 'CMU COREPLL',
                      '0xc': 'CMU BUSCLK', '0xd': 'T0 ticks elapsed (wrap-corrected)',
                      '0xe': 'stopwatch screen updates shown'},
             duration='the chosen interval plus about 5 s', status='offline-verified'),
        dict(number=4, id='input-survey', title='Button-to-GPIO survey (interactive)',
             purpose='Prompts for each button in turn and records which GPIO data bits change while it is held '
                     '(read-only GPIO data and input-enable registers). The result is the button map for a '
                     'Linux gpio-keys node and for the suite menu (plan "menu" keys).',
             classes=['C3'], ram_writes=[], ram_reads=[], interactive=True,
             params=[dict(name='hold_ms', default=3000, min=1500, max=8000, help='time each button is held'),
                     dict(name='buttons', default=(1 << len(BUTTONS)) - 1, min=1, max=(1 << len(BUTTONS)) - 1,
                          kind='button-mask', choices={b: i for i, b in enumerate(BUTTONS)},
                          help='which buttons to prompt for')],
             records=survey_records, buttons=BUTTONS,
             duration='about 5 s per button', status='offline-verified'),
        dict(number=5, id='dram-retention', title='DRAM retention across a restart (two boots)',
             purpose='Checks a 64 KiB pattern written by the previous boot of this test, then writes a new one. '
                     'Run it, restart with the long power-key hold (PMIC reset) or a power cycle, and run it '
                     'again: the second boot reports how much of the pattern survived. Answers whether '
                     'pstore/ramoops can carry a Linux log across a reset, and whether boot-to-boot state can '
                     'be kept in DRAM.',
             classes=['C2', 'R1'], ram_writes=[[RETENTION_BASE, RETENTION_SIZE]],
             ram_reads=[[RETENTION_BASE, RETENTION_SIZE]], interactive=False,
             params=[dict(name='words', default=(RETENTION_SIZE - 16) // 4, min=256, max=(RETENTION_SIZE - 16) // 4,
                          help='32-bit pattern words after the 16-byte header (whole region by default)')],
             records={'0x0': 'previous pattern found (1) or not (0)', '0x1': 'previous boot counter',
                      '0x2': 'previous pattern words', '0x3': 'mismatched words', '0x4': 'first mismatch offset',
                      '0x5': 'first mismatch value read', '0x6': 'flipped bits in total',
                      '0x7': 'zero words in the region', '0x8': 'header word 0 as read (magic)',
                      '0x9': 'new boot counter written', '0xa': 'words that failed the immediate read-back'},
             duration='a few seconds', status='offline-verified'),
    ]


def document():
    ts = tests()
    numbers = [t['number'] for t in ts]
    ids = [t['id'] for t in ts]
    assert len(set(numbers)) == len(numbers) and len(set(ids)) == len(ids), 'duplicate test number or id'
    for t in ts:
        assert len(t['params']) <= MAX_PARAMS, t['id']
        for p in t['params']:
            assert p['min'] <= p['default'] <= p['max'], (t['id'], p['name'])
        assert set(t['classes']) <= {'C1', 'C2', 'C3', 'C4', 'R1'}, t['id']
        assert bool(t['ram_writes']) == ('R1' in t['classes']), t['id']
    return dict(
        schema_version=SCHEMA_VERSION,
        note='Generated by baremetal/suite/registry.py. Test numbers and record keys are stable: result files refer '
             'to them. Hardware is named only through baremetal/diag/measurements.json.',
        classes={'C1': 'documented architectural register read', 'C2': 'verified ordinary RAM read',
                 'C3': 'reviewed non-destructive MMIO read (diag-2 inventory)',
                 'C4': 'active peripheral transaction (I2C1 PMIC read, full profile)',
                 'C5': 'approved termination write (runner only: the diag-2 PMIC power-down)',
                 'R1': 'ordinary RAM write inside a region declared by the test (never MMIO)'},
        end_actions={'halt': 'WFI halt with an instruction screen (device stays on)',
                     'poweroff': 'the reviewed diag-2 PMIC power-down (full profile only)'},
        capture_order=CAPTURE_ORDER, tests=ts)


def serial(doc):
    return json.dumps(doc, indent=1, sort_keys=True) + '\n'


def tests_tag(doc=None):
    return int(hashlib.sha256(serial(doc or document()).encode()).hexdigest()[:8], 16)


def by_id():
    return {t['id']: t for t in document()['tests']}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--write', action='store_true')
    a = p.parse_args(argv)
    text = serial(document())
    if a.write:
        JSON_PATH.write_text(text)
        print(f'wrote {JSON_PATH}')
        return 0
    if not JSON_PATH.exists() or JSON_PATH.read_text() != text:
        print('tests.json differs from the generator; run: python baremetal/suite/registry.py --write', file=sys.stderr)
        return 1
    print(f'tests.json matches ({len(document()["tests"])} tests, tag {tests_tag():#010x})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
