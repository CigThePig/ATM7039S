#!/usr/bin/env python3
"""Hardware-state reconciliation of a PR #12 part 3 diagnostic export (host side).

    python tools/part3_reconcile.py EXPORT.bin|RECORD.bin|DECODE_DIR [--out DIR] [--no-previous]

Inputs: an A7DX Linux export (or only the A7DR pre-Linux record, when Linux did not get that far), the emulation
reference (baremetal/diag/expected-capture.json), the previous physical capture (OBS-003) and the reviewed rules
specifications/part3-reconciliation.json. Outputs (in --out): reconciliation.json (every row, every stage, its
classification and provenance) and summary.md (concise human summary). No value is invented: a missing or unsafe
measurement is reported as such; emulated values are never substituted for physical ones.

Classifications (one per comparison):
  exact-match, masked-match           equal (after a reviewed field mask)
  expected-preserved                  protected invariant / unmanaged state equal across stages
  expected-transition                 changed, and a rule names the owner and stage of that change
  naturally-changing                  counter/ADC/live status: plausibility only
  known-model-discrepancy             the emulation has no prediction (UNMODELLED) or a declared hypothesis
  unexpected-change                   changed with no rule naming an owner: listed with its implication
  missing                             not measured at one of the stages (status given)
  unsafe-to-compare                   driver-owned under Linux or not measured by design
  unresolved                          anything else

The primary result is NOT a match percentage: it is the list of unexpected changes with their owner/stage context.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'baremetal' / 'diag'))
import diag_record  # noqa: E402

RULES = ROOT / 'specifications' / 'part3-reconciliation.json'
EXPECTED = ROOT / 'baremetal' / 'diag' / 'expected-capture.json'
PREVIOUS = ROOT / 'baremetal' / 'physical' / '2026-12-01' / 'raw' / 'capture.bin'


def _diag_compare():
    import importlib.util
    spec = importlib.util.spec_from_file_location('atm7039s_diag_compare', ROOT / 'baremetal/diag/compare.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def load_inputs(path):
    p = Path(path)
    if p.is_dir():
        for name in ('export.bin', 'record.bin'):
            if (p / name).exists():
                p = p / name
                break
    raw = p.read_bytes()
    if raw[:4] == b'A7DX':
        ex = diag_record.parse_export(raw)
        ex.pop('_raw_sections', None)
        return ex.get('record') if isinstance(ex.get('record'), dict) and 'sections' in ex.get('record', {}) else None, ex
    if raw[:4] == b'A7DR':
        body = raw[:-32] if len(raw) % 16 == 0 and raw[-32:] == hashlib.sha256(raw[:-32]).digest() else raw
        return diag_record.parse_record(body), None
    raise ValueError(f'{p}: neither an A7DX export nor an A7DR record')


def stage_values(record, export):
    """id -> {stage: (status, raw)}; only ok rows carry a value."""
    out = {}
    if record:
        for st in ('s0', 's1'):
            for r in record['sections'].get(st, {}).get('records', []):
                if r['id']:
                    out.setdefault(r['id'], {})[st.upper()] = (r['status'], r['raw'])
    if export:
        for r in export.get('linux_measurements', []):
            if r['id']:
                out.setdefault(r['id'], {})[r['stage']] = (r['status'], r['raw'])
    return out


def reference_values(no_previous=False):
    emu = {}
    if EXPECTED.exists():
        for r in json.loads(EXPECTED.read_text())['records']:
            if r.get('sample', 0) == 0:
                emu[r['id']] = (r['status'], r.get('value'), r.get('provenance', ''))
    prev = {}
    if PREVIOUS.exists() and not no_previous:
        import capture_format as cf
        parsed = cf.parse_capture(PREVIOUS.read_bytes())
        for r in parsed['records']:
            if r['sample'] == 0:
                prev[r['id']] = (r['status'], r['raw'])
    return emu, prev


def _rule(rules, ident, key):
    for item in rules[key]:
        if any(ident.startswith(p) for p in item['prefixes']):
            return item
    return None


def _dynamic(rules, dc, ident):
    return ident.startswith(tuple(rules['naturally_changing']['prefixes'])) or ident.startswith(dc.DYNAMIC_PREFIXES)


def _mask(rules, dc, ident):
    if ident in rules['masks']:
        return rules['masks'][ident][0]
    if ident in dc.MASKS:
        return dc.MASKS[ident][0]
    return 0xFFFFFFFF


def compare_pair(rules, dc, ident, a, b, stage_pair, invariant_context):
    """Two (status, raw) observations of one row -> classification dict."""
    if a is None or b is None:
        return dict(cls='missing', detail='not measured at both stages')
    if a[0] != 'ok' or b[0] != 'ok':
        if 'unsafe-at-stage' in (a[0], b[0]):
            return dict(cls='unsafe-to-compare', detail=f'{a[0]} / {b[0]}')
        return dict(cls='missing', detail=f'status {a[0]} / {b[0]}')
    if a[1] == b[1]:
        inv = _rule(rules, ident, 'protected_invariants') if invariant_context else None
        return dict(cls='expected-preserved' if inv else 'exact-match')
    if _dynamic(rules, dc, ident):
        return dict(cls='naturally-changing', detail=f'{a[1]:#x} -> {b[1]:#x}')
    m = _mask(rules, dc, ident)
    if m != 0xFFFFFFFF and (a[1] & m) == (b[1] & m):
        return dict(cls='masked-match', detail=f'mask {m:#x}')
    for t in rules['expected_transitions']:
        if t['stage'] == stage_pair and ident.startswith(tuple(t['prefixes'])):
            return dict(cls='expected-transition', owner=t['owner'], detail=f'{a[1]:#x} -> {b[1]:#x}: {t["why"]}')
    inv = _rule(rules, ident, 'protected_invariants')
    return dict(cls='unexpected-change', implication=inv['implication'] if inv else 'review',
                why=inv['why'] if inv else 'no rule names an owner for this change', detail=f'{a[1]:#x} -> {b[1]:#x}')


def compare_emulation(dc, ident, phys, emu):
    if phys is None or phys[0] != 'ok':
        return dict(cls='missing', detail='no physical value' if phys is None else phys[0])
    e = emu.get(ident)
    if e is None:
        return dict(cls='unresolved', detail='no emulation prediction for this row')
    status, value, prov = e
    if status != 'ok' or value in (None, 'UNMODELLED') or 'hypothesis' in prov.lower() or 'UNMODELLED' in prov:
        return dict(cls='known-model-discrepancy', detail=prov[:120])
    v = int(value, 16) if isinstance(value, str) else value
    if v == phys[1]:
        return dict(cls='exact-match')
    if ident.startswith(dc.DYNAMIC_PREFIXES):
        return dict(cls='naturally-changing')
    m = dc.MASKS.get(ident, (0xFFFFFFFF,))[0]
    if (v & m) == (phys[1] & m):
        return dict(cls='masked-match')
    return dict(cls='unexpected-change', implication='model', detail=f'model {v:#x} observed {phys[1]:#x}',
                why='observed value differs from the original-firmware emulation: reconcile the model, never edit it '
                    'to agree before the reason is understood')


def timing(record):
    """Durations inside each time domain only (never across domains)."""
    out = {}
    if not record:
        return out
    slots = record['sections'].get('checkpoints', {}).get('slots', [])
    by_dom = {}
    for s in slots:
        by_dom.setdefault(s['time_domain'], []).append(s)
    for dom, ss in by_dom.items():
        rows = []
        for a, b in zip(ss, ss[1:]):
            if dom == 't0-ticks-nominal-24MHz':
                d = ((b['time'] - a['time']) & 0xFFFFFFFF) / 24000.0
                unit = 'ms at the nominal 24 MHz (single 32-bit difference, valid below ~179 s)'
            else:
                d = (b['time'] - a['time']) / 1e6
                unit = 'ms'
            rows.append(dict(start=a['name'], end=b['name'], duration=round(d, 3), unit=unit))
        out[dom] = rows
    return out


def reconcile(path, no_previous=False):
    rules = json.loads(RULES.read_text())
    dc = _diag_compare()
    record, export = load_inputs(path)
    vals = stage_values(record, export)
    emu, prev = reference_values(no_previous)
    rows = []
    for ident in sorted(vals):
        st = vals[ident]
        row = dict(id=ident, stages={k: dict(status=v[0], raw=f'{v[1]:#010x}' if v[0] == 'ok' else None)
                                     for k, v in sorted(st.items())})
        row['vs_emulation'] = compare_emulation(dc, ident, st.get('S0'), emu)
        if prev and ident in prev and st.get('S0'):
            row['vs_previous_physical'] = compare_pair(rules, dc, ident, prev[ident], st['S0'], 'previous->S0', True)
        if 'S1' in st:
            row['recovery_S0_S1'] = compare_pair(rules, dc, ident, st.get('S0'), st['S1'], 'S0->S1', True)
        if ident.startswith(tuple(rules['driver_owned_under_linux'])) and ('S3' in st or 'S4' in st):
            row['linux_S1_S3'] = dict(cls='unsafe-to-compare', detail='driver-owned under Linux: Linux-provided state used')
        elif 'S3' in st:
            base = st.get('S1') or st.get('S0')
            row['linux_S1_S3'] = compare_pair(rules, dc, ident, base, st['S3'], 'S1->S3', True)
            if 'S4' in st:
                row['linux_S3_S4'] = compare_pair(rules, dc, ident, st['S3'], st['S4'], 'S3->S4', True)
        elif 'S4' in st:
            base = st.get('S1') or st.get('S0')
            row['linux_S1_S4'] = compare_pair(rules, dc, ident, base, st['S4'], 'S1->S4', True)
        rows.append(row)
    keys = ('vs_emulation', 'vs_previous_physical', 'recovery_S0_S1', 'linux_S1_S3', 'linux_S3_S4', 'linux_S1_S4')
    counts = {k: {} for k in keys}
    unexpected = []
    for r in rows:
        for k in keys:
            if k in r:
                c = r[k]['cls']
                counts[k][c] = counts[k].get(c, 0) + 1
                if c == 'unexpected-change':
                    unexpected.append(dict(id=r['id'], comparison=k, **{x: r[k].get(x) for x in
                                                                         ('implication', 'why', 'detail')}))
    stages_present = sorted({s for r in rows for s in r['stages']})
    coverage = {s: dict(measured=sum(1 for r in rows if r['stages'].get(s, {}).get('status') == 'ok'),
                        not_ok=sum(1 for r in rows if s in r['stages'] and r['stages'][s]['status'] != 'ok'))
                for s in stages_present}
    milestones = [dict(name=s['name'], writer=s['writer'], status=s['status'], time_domain=s['time_domain'])
                  for s in (record or {}).get('sections', {}).get('checkpoints', {}).get('slots', [])]
    return dict(
        classification='host-side reconciliation of the identified input; the physical status of the result is '
                       'the physical status of the input (an emulated or fixture input gives a non-physical result)',
        input=dict(path=str(path), kind='A7DX export' if export else 'A7DR record',
                   record_profile=(record or {}).get('profile'), recovery_build=(record or {}).get('recovery_build'),
                   linux_build_expected=(record or {}).get('linux_build_expected'),
                   init_build=(export or {}).get('init_build'), observations=(export or {}).get('observations')),
        provenance=dict(emulation=str(EXPECTED.relative_to(ROOT)) if EXPECTED.exists() else None,
                        previous_physical=None if no_previous else str(PREVIOUS.relative_to(ROOT)),
                        rules=str(RULES.relative_to(ROOT)), rules_sha256=hashlib.sha256(RULES.read_bytes()).hexdigest()),
        stages_present=stages_present, coverage=coverage, counts=counts, unexpected_changes=unexpected,
        milestones=milestones, timing=timing(record), rows=rows)


def summary_md(res):
    lines = ['# ATM7039S part 3 hardware-state reconciliation', '',
             f'Input: {res["input"]["kind"]} `{res["input"]["path"]}`; profile {res["input"]["record_profile"]}; '
             f'recovery {res["input"]["recovery_build"]}; Linux expected {res["input"]["linux_build_expected"]}; '
             f'init {res["input"]["init_build"]}', '', f'> {res["classification"]}', '',
             '## Milestones', '']
    lines += [f'* {m["name"]} ({m["writer"]}, {m["status"]}, {m["time_domain"]})' for m in res['milestones']] or ['* none']
    lines += ['', '## Unexpected changes (review)', '']
    lines += [f'* `{u["id"]}` [{u["comparison"]}] {u["detail"]} - implication {u["implication"]}: {u["why"]}'
              for u in res['unexpected_changes']] or ['* none']
    lines += ['', '## Classification counts', '', '| comparison | counts |', '|---|---|']
    lines += [f'| {k} | {", ".join(f"{c} {n}" for c, n in sorted(v.items()))} |' for k, v in res['counts'].items() if v]
    lines += ['', '## Coverage', '', '| stage | measured | not ok |', '|---|---:|---:|']
    lines += [f'| {s} | {c["measured"]} | {c["not_ok"]} |' for s, c in res['coverage'].items()]
    lines += ['', '## Timing (per time domain; no cross-domain subtraction)', '']
    for dom, rows in res['timing'].items():
        lines.append(f'* {dom}: ' + '; '.join(f'{r["start"].split()[0]}->{r["end"].split()[0]} {r["duration"]}'
                                               for r in rows))
    return '\n'.join(lines) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('input', type=Path)
    ap.add_argument('--out', type=Path)
    ap.add_argument('--no-previous', action='store_true', help='do not compare with the OBS-003 capture')
    a = ap.parse_args(argv)
    res = reconcile(a.input, a.no_previous)
    out = a.out or (a.input if a.input.is_dir() else a.input.parent) / 'reconciliation'
    out.mkdir(parents=True, exist_ok=True)
    (out / 'reconciliation.json').write_text(json.dumps(res, indent=1, default=str) + '\n')
    (out / 'summary.md').write_text(summary_md(res))
    print(summary_md(res)[:4000])
    print(f'RECONCILIATION FINISHED: {len(res["unexpected_changes"])} unexpected change(s); outputs in {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
