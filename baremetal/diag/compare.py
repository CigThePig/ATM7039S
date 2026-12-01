#!/usr/bin/env python3
"""Compare a physical diag-2 capture with the emulated expectation.

    python baremetal/diag/compare.py CAPTURE.bin|DECODE_DIR [--expected baremetal/diag/expected-capture.json]
                                     [--out comparison.json]

Each measurement gets exactly one class (rules in COMPARISON_RULES, documented in
reports/bare-metal-diagnostic-runtime.md §11):

  exact-match            physical raw value == expected value
  masked-match           equal after a justified field mask (rule names the mask and why)
  expected-dynamic       counters, ADCs, wake flags, FIFO/status words: no static value is expected
  model-limitation       the expectation is UNMODELLED or a declared model hypothesis; the physical value is new data
  unsupported-physical   the physical run skipped it (clock gate off, profile, dependency)
  capture-failure        the physical read faulted, timed out or NACKed
  unexpected-discrepancy modelled, static, successfully read and different: investigate (never "fixed" by
                         editing the model to agree)
  unresolved             anything else (e.g. no expectation exists for this row)

Every discrepancy lists the areas it can affect (IMPACT). The output is evidence for reconciliation, not a
verdict: a model is changed only after the reason for a difference is understood.
"""
import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import capture_format as cf  # noqa: E402

DYNAMIC_PREFIXES = ('gtimer.cnt', 'twd.counter', 'wdt.counter', 'timer.t0_val', 'timer.t1_val', 'timer.2hz',
                    'gicd.ppi_status', 'gicd.spi_status', 'gicc.hppir', 'uart3.stat', 'i2c1.fifostat', 'i2c1.stat',
                    'pmic.batvadc', 'pmic.batiadc', 'pmic.wallvadc', 'pmic.vbusvadc', 'pmic.ictempadc',
                    'pmic.sys_ctl1', 'pmic.abnormal_status', 'pmic.uv_status', 'gpio.a_dat', 'gpio.b_dat',
                    'gpio.c_dat', 'gpio.d_dat', 'gpio.e_dat', 'ddr.upctl_008', 'cp15.isr', 'entry.sp',
                    'banked.')
# Field masks: compare only the bits the boot chain configures; the others are status or self-clearing.
MASKS = {
    'i2c1.cmd': (0x7fff, 'EXEC (bit 15) self-clears when the command completes'),
    'timer.t0_ctl': (0xfffffffe, 'PD (bit 0) is a pending flag set by the running counter'),
    'timer.t1_ctl': (0xfffffffe, 'PD (bit 0) is a pending flag'),
    'sd2.sd_state': (0xffffff00, 'low byte holds live card/line status bits'),
    'pmic.sys_ctl2': (0x0fff, 'bits 15:12 are key state and W1C press flags; 11:0 are configuration'),
}
IMPACT = {
    'cpu': ['Modern Linux entry requirements', 'Future independent bootloader development'],
    'mpcore': ['Modern Linux entry requirements (SMP)'], 'gic': ['Modern Linux entry requirements (IRQ state)'],
    'timers': ['Clock configuration', 'Peripheral driver compatibility (clocksource)'],
    'watchdog': ['Power management (restart behaviour)', 'Modern Linux entry requirements'],
    'cmu': ['Clock configuration', 'Future independent bootloader development'],
    'sps': ['Power management (power domains)', 'Peripheral driver compatibility'],
    'gpio': ['Peripheral driver compatibility (pinctrl/gpio)'], 'pinmux': ['Peripheral driver compatibility'],
    'dram': ['Independent DRAM initialization', 'Existing boot-chain reconstruction'],
    'display': ['Peripheral driver compatibility (simple-framebuffer, display driver)'],
    'storage': ['Modern Linux entry requirements (DMA quiescence)', 'Peripheral driver compatibility (MMC)'],
    'uart': ['Modern Linux entry requirements (earlycon)'], 'i2c': ['Power management (PMIC access)'],
    'l2c': ['Modern Linux entry requirements (outer cache)', 'Clock configuration'],
    'pmic': ['Power management', 'Future independent bootloader development (PMIC sequence)'],
    'ram': ['Device-tree correctness', 'Existing boot-chain reconstruction'],
    'sram': ['Existing boot-chain reconstruction', 'Future independent bootloader development'],
}
COMPARISON_RULES = dict(dynamic_prefixes=DYNAMIC_PREFIXES, masks={k: [f'{m:#x}', w] for k, (m, w) in MASKS.items()})


def load_capture(path):
    p = Path(path)
    if p.is_dir():
        report = p / 'decode-report.json'
        if report.exists() and json.loads(report.read_text(encoding='utf-8')).get('result') != 'VERIFIED':
            raise ValueError(f'Decode report does not establish a verified capture: {report}')
        p = p / 'capture.bin'
    return cf.parse_capture(p.read_bytes())


def classify(mid, phys, exp, section):
    if phys is None:
        return 'unresolved', 'not in the physical capture'
    if phys['status'] in ('skipped-gate', 'skipped-profile', 'skipped-dependency', 'not-reached'):
        return 'unsupported-physical', phys['status']
    if phys['status'] != 'ok':
        return 'capture-failure', phys['status']
    if any(mid.startswith(p) for p in DYNAMIC_PREFIXES):
        return 'expected-dynamic', 'no static expectation (counter/status/ADC/flags)'
    if exp is None:
        return 'unresolved', 'no expectation for this row'
    if 'UNMODELLED' in exp['provenance'] or exp['status'] != 'ok':
        return 'model-limitation', exp['provenance'] if exp['status'] == 'ok' else f'expected status {exp["status"]}'
    pv, ev = phys['raw'], int(exp['value'], 16)
    if pv == ev:
        return 'exact-match', ''
    if mid in MASKS and pv & MASKS[mid][0] == ev & MASKS[mid][0]:
        return 'masked-match', MASKS[mid][1]
    if mid.startswith('pmic.') and 'hypothes' in exp['provenance']:
        return 'model-limitation', 'PMIC model value is a declared hypothesis'
    return 'unexpected-discrepancy', f'physical {pv:#010x} expected {ev:#010x}'


def compare(parsed, expected):
    inv = {m['id']: m for m in cf.inventory()['measurements']}
    exp = {}
    for r in expected['records']:
        exp.setdefault(r['id'], r)          # first sample is the static expectation
    phys = {}
    for r in parsed['records']:
        phys.setdefault(r['id'], r)
    rows, counts = [], {}
    for mid, m in inv.items():
        cls, why = classify(mid, phys.get(mid), exp.get(mid), m['section'])
        counts[cls] = counts.get(cls, 0) + 1
        p = phys.get(mid)
        rows.append(dict(id=mid, section=m['section'], cls=cls, reason=why,
                         physical=None if p is None else (f'{p["raw"]:#010x}' if p['status'] == 'ok' else p['status']),
                         expected=exp[mid]['value'] if mid in exp else None,
                         impact=IMPACT.get(m['section'], []) if cls == 'unexpected-discrepancy' else []))
    blob = {}
    edtb = expected.get('dtb') or {}
    for b in parsed['blobs']:
        if b['id'] == 'ram.dtb' and b['length']:
            f = cf.parse_fdt(b['data'])
            chosen = {k: (cf.text_prop(v) if k == 'bootargs' else v) for k, v in f['nodes'].get('/chosen', {}).items()}
            blob['dtb'] = dict(sha256_match=b['sha256'] == edtb.get('sha256'), physical_sha256=b['sha256'],
                               expected_sha256=edtb.get('sha256'), chosen_physical=chosen,
                               chosen_expected=edtb.get('chosen'),
                               chosen_differences=sorted(k for k in set(chosen) | set(edtb.get('chosen') or {})
                                                         if chosen.get(k) != (edtb.get('chosen') or {}).get(k)))
    eb = {b['id']: b for b in expected.get('blobs', [])}
    for b in parsed['blobs']:
        if b['id'] != 'ram.dtb':
            blob[b['id']] = dict(status=b['status'], sha256=b['sha256'], expected_sha256=eb.get(b['id'], {}).get('sha256'),
                                 match=b['sha256'] is not None and b['sha256'] == eb.get(b['id'], {}).get('sha256'))
    return dict(classification='physical-versus-emulated comparison (rules: compare.py COMPARISON_RULES)',
                physical=dict(capture_id=parsed['capture_id'], build_id=parsed['build_id'], profile=parsed['profile'],
                              flags=parsed['flags'], sha256=parsed['sha256'], inventory_matches=parsed['inventory_matches']),
                expected=dict(build_id=expected.get('build_id'), classification=expected.get('classification')),
                build_matches=parsed['build_id'] == expected.get('build_id'), counts=counts, rules=COMPARISON_RULES,
                discrepancies=[r for r in rows if r['cls'] == 'unexpected-discrepancy'], blobs=blob, rows=rows)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('capture')
    p.add_argument('--expected', type=Path, default=HERE / 'expected-capture.json')
    p.add_argument('--out', type=Path)
    a = p.parse_args(argv)
    result = compare(load_capture(a.capture), json.loads(a.expected.read_text()))
    text = json.dumps(result, indent=1) + '\n'
    if a.out:
        a.out.write_text(text)
    print(json.dumps(dict(counts=result['counts'], build_matches=result['build_matches'],
                          discrepancies=[(d['id'], d['reason']) for d in result['discrepancies']][:40],
                          blobs={k: {x: y for x, y in v.items() if x != 'chosen_physical'} for k, v in result['blobs'].items()}),
                     indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
