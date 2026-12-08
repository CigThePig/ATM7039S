#!/usr/bin/env python3
"""Independent validation and reconciliation of the PR #11 physical diag-2 evidence (PR #12 part 1).

    python tools/physical_evidence.py validate            # identities, parse, association, comparison reproduction
    python tools/physical_evidence.py generate [--check]  # evidence/hardware/*.json from the committed inputs

Independence. The capture is parsed here from the format description (baremetal/diag/capture_format.py
docstring, main.c capture_finish) with separate code; the comparison rules are restated from the documented
policy (reports/bare-metal-diagnostic-runtime.md §11) and the two implementations are then cross-checked. A
result reproduced by both is reported as *reproduced by an independent implementation of the same rules*, not as
an independent physical confirmation: both still consume the same capture bytes and the same expectation.

Measured versus modelled. Physical values come only from ``raw/capture.bin``. Expected values come only from
the firmware-backed expectation files and keep their own provenance strings; they never replace a measurement.
"""
import argparse
import binascii
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
PHYS = ROOT / 'baremetal' / 'physical' / '2026-12-01'
RAW = PHYS / 'raw'
DIAG = ROOT / 'baremetal' / 'diag'
OUT = ROOT / 'evidence' / 'hardware'

# Identities published with OBS-003 (baremetal/physical/2026-12-01/diag2-results.md). Verified, never assumed.
PINNED = dict(
    observation='OBS-003', observation_date='2026-12-01',
    tested_revision='dd14f9981f470609bd30af4eef562f5abfc003f3', build_id='d2-7433e5718b802',
    inventory_tag='b1762eb2', profile='full', capture_id='55db8f55', capture_length=39052,
    capture_sha256='03f683c6528e67f447c0a4ec1aa1e7d4624e443e4ddb47e2dbfb25bdeaebb1cb',
    image_sha256='6c0ffd94d184a08ae4f371bbdff78cf281ea43634fa070bdab00a8f76af2865f',
    records=667, inventory_entries=662, checkpoint_a_frames=(34, 34), final_frames=(40, 40), card_checks=(21, 21),
    blobs={'ram.dtb': ('ram-dtb.bin', 28800, 'a39c03520068d425069a376e62040b397b4b190d1645db75c23558b2dc9d2783'),
           'ram.kinfo': ('ram-kinfo.bin', 904, 'cc401ce5099578287fd15c062a92893754851bdb7ca3c1fe742bbff85e2281c2'),
           'ram.afi': ('ram-afi.bin', 16, 'ef803793a40d4eb8266f8c67f875b11df38e7682e316be408cef241276c23574'),
           'ram.ini': ('ram-ini.bin', 1024, '4e9333fa11ac50ebdb725c454311e30b8798be03532358c476419ea297606247'),
           'ram.bootcode': ('ram-bootcode.bin', 128, '7da005abe5b1fcc17cb5306d7f3e46a74522d49404fa8218f24441637ff82f91')},
    corrected_counts={'exact-match': 179, 'expected-dynamic': 55, 'model-limitation': 402, 'unexpected-discrepancy': 26},
    historical_counts={'exact-match': 196, 'expected-dynamic': 55, 'model-limitation': 385, 'unexpected-discrepancy': 26},
    historical_expectation=dict(git_commit='a905fae3aacd95f3d4c012ec647b9881c55972c6',
                                path='baremetal/diag/expected-capture.json',
                                sha256='c3e9c8b7e0fdceda387de89f94b8fafd07e12e8eaaf8a5aa459cbbbc3267a25d'),
)
PR11_UNEXPECTED = ('cmu.sd2clk', 'cmu.devclken0', 'cmu.devclken1', 'cmu.devrst0', 'cmu.devrst1', 'gpio.c_outen',
                   'gpio.c_inen', 'gpio.mfp_ctl1', 'gpio.mfp_ctl3', 'gpio.pad_pullctl1', 'gpio.pad_pullctl2',
                   'gpio.debug_oen0', 'ddr.upctl_040', 'ddr.upctl_044', 'ddr.publ_004', 'ddr.publ_024', 'ddr.publ_240',
                   'ddr.publ_280', 'ddr.dmm_00', 'ddr.dmm_24', 'ddr.dmm_88', 'de.r0100', 'de.r0400', 'de.r1000',
                   'i2c1.cmd', 'i2c1.datcnt')

STATUS_NAMES = ['ok', 'fault-undefined', 'fault-data-abort', 'skipped-gate', 'skipped-profile', 'timeout', 'nack',
                'invalid', 'skipped-dependency', 'truncated', 'not-reached']
FLAG_BITS = ['complete', 'timer-verified', 'pmic-attempted', 'pmic-identity-ok', 'vectors-installed',
             'async-abort-pending', 'fdt-valid', 'checkpoint-a-reached']

# Comparison policy restated from reports/bare-metal-diagnostic-runtime.md §11 (not imported from compare.py).
DYNAMIC = ('gtimer.cnt', 'twd.counter', 'wdt.counter', 'timer.t0_val', 'timer.t1_val', 'timer.2hz', 'gicd.ppi_status',
           'gicd.spi_status', 'gicc.hppir', 'uart3.stat', 'i2c1.fifostat', 'i2c1.stat', 'pmic.batvadc', 'pmic.batiadc',
           'pmic.wallvadc', 'pmic.vbusvadc', 'pmic.ictempadc', 'pmic.sys_ctl1', 'pmic.abnormal_status',
           'pmic.uv_status', 'gpio.a_dat', 'gpio.b_dat', 'gpio.c_dat', 'gpio.d_dat', 'gpio.e_dat', 'ddr.upctl_008',
           'cp15.isr', 'entry.sp', 'banked.')
FIELD_MASKS = {'i2c1.cmd': 0x7fff, 'timer.t0_ctl': 0xfffffffe, 'timer.t1_ctl': 0xfffffffe, 'sd2.sd_state': 0xffffff00,
               'pmic.sys_ctl2': 0x0fff}

# Diag-2 sampling order (baremetal/diag/main.c diag_main at the tested revision).
STAGE_A = ('mpcore', 'gic', 'timers', 'watchdog', 'cmu', 'sps', 'gpio', 'pinmux')
STAGE_B = ('dram', 'display', 'storage', 'uart', 'i2c', 'l2c')


class EvidenceError(ValueError):
    pass


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def tag_of(text):
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def load_inventory(text=None):
    text = text if text is not None else (DIAG / 'measurements.json').read_text()
    doc = json.loads(text)
    doc['_tag'] = tag_of(text)
    return doc


# ------------------------------------------------------------------------------------------------- capture

def parse_capture(raw, inventory):
    """Strict independent parse of capture format v1. Raises EvidenceError on any inconsistency."""
    ms = inventory['measurements']
    if len(raw) < 64 + 32:
        raise EvidenceError('capture shorter than header + trailer')
    if raw[:4] != b'A7CP':
        raise EvidenceError('bad capture magic')
    schema, profile = struct.unpack_from('<HH', raw, 4)
    if schema != 1:
        raise EvidenceError(f'unsupported capture schema {schema}')
    try:
        build = raw[8:24].decode('ascii').rstrip('\0')
    except UnicodeDecodeError as e:
        raise EvidenceError('build id is not ASCII') from e
    cid, nrec, nblob, flags, tag, t_start, t_finish, rec_off, blob_off, length = struct.unpack_from('<10I', raw, 24)
    if length != len(raw) - 32:
        raise EvidenceError(f'declared length {length} does not leave a 32-byte trailer ({len(raw)} bytes)')
    if hashlib.sha256(raw[:length]).digest() != raw[length:]:
        raise EvidenceError('trailer SHA-256 does not match the capture body')
    if rec_off != 64:
        raise EvidenceError('records do not start after the header')
    if blob_off != rec_off + 12 * nrec or blob_off > length:
        raise EvidenceError('blob offset inconsistent with the record count')
    records, seen = [], {}
    for k in range(nrec):
        idx, status, sample, value, ts = struct.unpack_from('<HBBII', raw, rec_off + 12 * k)
        if idx >= len(ms):
            raise EvidenceError(f'record {k}: measurement index {idx} outside the inventory')
        if status >= len(STATUS_NAMES):
            raise EvidenceError(f'record {k}: unknown status {status}')
        key = (idx, sample)
        if key in seen:
            raise EvidenceError(f'record {k}: duplicate sample {sample} of measurement {ms[idx]["id"]}')
        seen[key] = k
        if sample and (idx, sample - 1) not in seen:
            raise EvidenceError(f'record {k}: sample {sample} of {ms[idx]["id"]} precedes sample {sample - 1}')
        if sample >= ms[idx].get('repeat', 1):
            raise EvidenceError(f'record {k}: sample {sample} exceeds the declared repeat of {ms[idx]["id"]}')
        if ms[idx]['width'] < 32 and ms[idx]['kind'] != 'blob' and value >> ms[idx]['width']:
            raise EvidenceError(f'record {k}: value wider than {ms[idx]["width"]} bits')
        records.append(dict(order=k, index=idx, id=ms[idx]['id'], status=STATUS_NAMES[status], sample=sample,
                            raw=value, t0=ts))
    blobs, o = [], blob_off
    for _ in range(nblob):
        if o + 16 > length:
            raise EvidenceError('blob header beyond the capture body')
        idx, status, address, n, crc = struct.unpack_from('<HHIII', raw, o)
        if idx >= len(ms) or ms[idx]['kind'] != 'blob':
            raise EvidenceError(f'blob names non-blob measurement {idx}')
        data = raw[o + 16:o + 16 + n]
        if len(data) != n:
            raise EvidenceError('blob data beyond the capture body')
        if n and binascii.crc32(data) != crc:
            raise EvidenceError(f'blob {ms[idx]["id"]}: CRC-32 mismatch')
        if any(raw[o + 16 + n:o + 16 + ((n + 3) & ~3)]):
            raise EvidenceError(f'blob {ms[idx]["id"]}: non-zero alignment padding')
        blobs.append(dict(index=idx, id=ms[idx]['id'], status=STATUS_NAMES[status] if status < len(STATUS_NAMES)
                          else f'unknown-{status}', address=address, length=n, sha256=sha256(data) if n else None,
                          data=data))
        o += 16 + ((n + 3) & ~3)
    if o != length:
        raise EvidenceError('blob area does not end at the declared body length')
    return dict(schema=schema, profile={1: 'full', 2: 'readonly'}.get(profile, f'unknown-{profile}'), build_id=build,
                capture_id=f'{cid:08x}', flags=[n for i, n in enumerate(FLAG_BITS) if flags >> i & 1], flags_raw=flags,
                inventory_tag=f'{tag:08x}', t0_start=t_start, t0_finish=t_finish, records=records, blobs=blobs,
                sha256=sha256(raw), length=len(raw))


def initial_and_repeats(parsed):
    first, repeats = {}, []
    for r in parsed['records']:
        if r['sample'] == 0:
            first[r['id']] = r
        else:
            repeats.append(r)
    return first, repeats


def stage_of(m, record=None):
    """When diag-2 sampled a measurement, relative to the payload entry (main.c diag_main)."""
    if m['kind'] == 'entry':
        if m['id'].startswith('banked.'):
            return 'entry-stub-banked'          # read in the entry stub after CPS switches, before any C code
        return 'payload-entry'                  # stored by the entry stub before any register changed
    if m['kind'] == 'cp15':
        if m['id'] == 'cp15.isr_after':
            return 'after-pmic-capture'
        return 'post-entry-c-runtime' if not m.get('probe') else 'post-vector-install'
    if m['kind'] == 'blob':
        return 'post-entry-before-stage-a'
    if m['kind'] == 'pmic':
        return 'pmic-capture-after-stage-b'
    if m['section'] in STAGE_A:
        return 'stage-a'
    if m['section'] in STAGE_B:
        return 'stage-b-after-checkpoint-a-export'
    return 'unknown'


# ------------------------------------------------------------------------------------------- comparison

def classify(mid, phys, exp):
    if phys is None:
        return 'unresolved'
    if phys['status'] in ('skipped-gate', 'skipped-profile', 'skipped-dependency', 'not-reached'):
        return 'unsupported-physical'
    if phys['status'] != 'ok':
        return 'capture-failure'
    if mid.startswith(DYNAMIC):
        return 'expected-dynamic'
    if exp is None:
        return 'unresolved'
    if exp['status'] != 'ok' or 'UNMODELLED' in exp['provenance']:
        return 'model-limitation'
    pv, ev = phys['raw'], int(exp['value'], 16)
    if pv == ev:
        return 'exact-match'
    if mid in FIELD_MASKS and (pv ^ ev) & FIELD_MASKS[mid] == 0:
        return 'masked-match'
    if mid.startswith('pmic.') and 'hypothes' in exp['provenance']:
        return 'model-limitation'
    return 'unexpected-discrepancy'


def compare(parsed, inventory, expected):
    first, _ = initial_and_repeats(parsed)
    exp = {}
    for r in expected['records']:
        if r['sample'] == 0:
            exp.setdefault(r['id'], r)
    rows = []
    for m in inventory['measurements']:
        rows.append(dict(id=m['id'], cls=classify(m['id'], first.get(m['id']), exp.get(m['id']))))
    counts = {}
    for r in rows:
        counts[r['cls']] = counts.get(r['cls'], 0) + 1
    return dict(counts=dict(sorted(counts.items())), rows=rows,
                unexpected=[r['id'] for r in rows if r['cls'] == 'unexpected-discrepancy'])


def git_show(rev, path):
    return subprocess.run(['git', '-C', str(ROOT), 'show', f'{rev}:{path}'], check=True, capture_output=True).stdout


# ------------------------------------------------------------------------------------------ published files

def parse_register_text(text):
    """diag2-register-values.txt -> ({index: value}, [(index, sample, value)])."""
    initial, extra, mode = {}, [], 'initial'
    for line in text.splitlines():
        if line.startswith('# Additional samples'):
            mode = 'extra'
            continue
        if not line.strip() or line.startswith('#'):
            continue
        if mode == 'initial':
            m = re.match(r'(\d+):\s+(.*)$', line)
            if not m:
                raise EvidenceError(f'malformed register line {line!r}')
            base = int(m.group(1))
            for i, v in enumerate(m.group(2).split()):
                if base + i in initial:
                    raise EvidenceError(f'index {base + i} listed twice')
                initial[base + i] = int(v, 16)
        else:
            i, s, v = line.split()
            extra.append((int(i), int(s), int(v, 16)))
    return initial, extra


def validate(phys_dir=PHYS, inventory_text=None, expected_tested=None, run_git=True):
    """Every check, as rows of {check, passed, detail}. Never raises for a failed check; raises only on
    unreadable inputs."""
    rows = []

    def check(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
        return ok
    raw_dir = Path(phys_dir) / 'raw'
    raw = (raw_dir / 'capture.bin').read_bytes()
    check('capture length', len(raw) == PINNED['capture_length'], len(raw))
    check('capture SHA-256', sha256(raw) == PINNED['capture_sha256'], sha256(raw))
    inv_text = inventory_text if inventory_text is not None else (DIAG / 'measurements.json').read_text()
    inv = load_inventory(inv_text)
    check('inventory tag of the measurement definitions', inv['_tag'] == PINNED['inventory_tag'], inv['_tag'])
    if run_git:
        try:
            tested = git_show(PINNED['tested_revision'], 'baremetal/diag/measurements.json').decode()
            check('inventory identical to the tested revision', tested == inv_text, PINNED['tested_revision'])
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            check('inventory identical to the tested revision', False, f'git unavailable: {e}')
    try:
        p = parse_capture(raw, inv)
    except EvidenceError as e:
        check('capture parses under format v1', False, str(e))
        return rows, None
    check('capture parses under format v1', True)
    check('capture id', p['capture_id'] == PINNED['capture_id'], p['capture_id'])
    check('build id', p['build_id'] == PINNED['build_id'], p['build_id'])
    check('profile', p['profile'] == PINNED['profile'], p['profile'])
    check('capture inventory tag', p['inventory_tag'] == PINNED['inventory_tag'], p['inventory_tag'])
    check('record count', len(p['records']) == PINNED['records'], len(p['records']))
    check('all record statuses ok', all(r['status'] == 'ok' for r in p['records']),
          sorted({r['status'] for r in p['records']}))
    first, repeats = initial_and_repeats(p)
    ids = [m['id'] for m in inv['measurements']]
    check('every inventory entry has exactly one initial sample', set(first) == set(ids) and len(first) == len(ids),
          f'{len(first)} initial / {len(ids)} entries')
    check('repeat samples belong to measurements declaring repeats',
          all(inv['measurements'][r['index']]['repeat'] > r['sample'] for r in repeats), len(repeats))
    check('capture flags', set(p['flags']) == {'complete', 'timer-verified', 'pmic-attempted', 'pmic-identity-ok',
                                               'vectors-installed', 'fdt-valid', 'checkpoint-a-reached'}, p['flags'])
    ts = [r['t0'] for r in p['records'] if r['t0']]
    check('record timestamps non-decreasing (T0, wrap-free in this run)', ts == sorted(ts), f'{len(ts)} stamped')
    for b in p['blobs']:
        name, n, digest = PINNED['blobs'][b['id']]
        check(f'blob {b["id"]} length and SHA-256 in the capture', b['length'] == n and b['sha256'] == digest,
              f'{b["length"]} {b["sha256"]}')
        f = raw_dir / name
        data = f.read_bytes() if f.exists() else None
        check(f'published {name} equals the capture bytes', data == b['data'], 'missing' if data is None else len(data))
    reg_text = (Path(phys_dir) / 'diag2-register-values.txt').read_text()
    initial, extra = parse_register_text(reg_text)
    check('published register text: one value per inventory index', sorted(initial) == list(range(len(ids))),
          len(initial))
    mism = [i for i, v in initial.items() if first[ids[i]]['raw'] != v]
    check('published register text equals capture initial samples', not mism, mism[:10])
    rep = sorted((r['index'], r['sample'], r['raw']) for r in repeats)
    check('published additional samples equal capture repeats', sorted(extra) == rep, len(extra))
    rep_doc = json.loads((Path(phys_dir) / 'diag2-decode-report.json').read_text())
    att = {a['checkpoint']: a for a in rep_doc['attempts']}
    fin, cpa = att.get('final', {}), att.get('A', {})
    check('decode report: final frames 40/40 verified', (fin.get('frames_seen'), fin.get('frames_expected')) ==
          PINNED['final_frames'] and fin.get('result') == 'verified' and not fin.get('missing'), fin.get('frames_seen'))
    check('decode report: checkpoint A frames 34/34 verified', (cpa.get('frames_seen'), cpa.get('frames_expected')) ==
          PINNED['checkpoint_a_frames'] and cpa.get('result') == 'verified', cpa.get('frames_seen'))
    man = fin.get('manifest', {})
    check('decode manifest raw length equals capture', man.get('raw_len') == len(raw), man.get('raw_len'))
    check('decode manifest SHA equals capture trailer', man.get('sha256') == raw[-32:].hex(), man.get('sha256'))
    check('decode manifest build and inventory tag', man.get('build_id') == p['build_id'] and
          f'{man.get("inventory_tag", 0):08x}' == p['inventory_tag'])
    check('decode report capture id', all(a['capture_id'] == p['capture_id'] for a in rep_doc['attempts']))
    check('checkpoint A raw length is a proper prefix size', cpa.get('manifest', {}).get('raw_len', 0) < len(raw))
    # Card integrity counts from the published prepare/restore logs.
    checks = 0
    passed = 0
    for name in ('diag2-prepare.json', 'diag2-restore.json'):
        def walk(o):
            nonlocal checks, passed
            if isinstance(o, dict):
                if o.get('status') in ('PASS', 'FAIL', 'WARNING'):
                    checks += 1
                    passed += o['status'] == 'PASS'
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        walk(json.loads((Path(phys_dir) / name).read_text()))
    check('card integrity checks recorded in prepare/restore logs', checks == passed == PINNED['card_checks'][0],
          f'{passed}/{checks}')
    exp_t = expected_tested or json.loads((DIAG / 'expected-capture-tested.json').read_text())
    check('tested expectation is for the tested build', exp_t['build_id'] == p['build_id'], exp_t['build_id'])
    cmp_c = compare(p, inv, exp_t)
    check('corrected comparison counts reproduced', cmp_c['counts'] == dict(sorted(PINNED['corrected_counts'].items())),
          cmp_c['counts'])
    check('corrected unexpected set equals the published discrepancy register',
          tuple(cmp_c['unexpected']) == PR11_UNEXPECTED, cmp_c['unexpected'])
    tsv = (Path(phys_dir) / 'diag2-discrepancies.tsv').read_text().splitlines()[1:]
    tsv_rows = [line.split('\t') for line in tsv if line.strip()]
    check('discrepancy TSV physical values equal the capture',
          all(int(v, 16) == first[i]['raw'] for i, v, _ in tsv_rows) and len(tsv_rows) == 26)
    exp_map = {r['id']: r for r in exp_t['records'] if r['sample'] == 0}
    check('discrepancy TSV expected values equal the tested expectation',
          all(int(e, 16) == int(exp_map[i]['value'], 16) for i, _, e in tsv_rows))
    hist = None
    if run_git:
        try:
            htext = git_show(PINNED['historical_expectation']['git_commit'], PINNED['historical_expectation']['path'])
            ok = sha256(htext) == PINNED['historical_expectation']['sha256']
            check('historical expectation identity', ok, sha256(htext))
            hist = compare(p, inv, json.loads(htext))
            check('historical comparison counts reproduced (preserved, superseded)',
                  hist['counts'] == dict(sorted(PINNED['historical_counts'].items())), hist['counts'])
            moved = [a['id'] for a, b in zip(hist['rows'], cmp_c['rows']) if a['cls'] != b['cls']]
            check('historical -> corrected: exactly 17 PMIC rows moved exact -> model-limitation',
                  len(moved) == 17 and all(i.startswith('pmic.') for i in moved), moved)
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            check('historical expectation identity', False, f'git unavailable: {e}')
    # Cross-check against the PR #11 implementation (same rules, different code).
    try:
        sys.path.insert(0, str(DIAG))
        import capture_format as cf
        import compare as pr11
        theirs = pr11.compare(cf.parse_capture(raw), exp_t)
        check('cross-check: PR #11 comparator agrees row by row',
              {r['id']: r['cls'] for r in theirs['rows']} == {r['id']: r['cls'] for r in cmp_c['rows']})
        check('cross-check: dynamic-rule list identical to the PR #11 comparator',
              tuple(pr11.DYNAMIC_PREFIXES) == DYNAMIC and {k: v[0] for k, v in pr11.MASKS.items()} == FIELD_MASKS)
    except Exception as e:  # noqa: BLE001 - reported as a failed check
        check('cross-check: PR #11 comparator agrees row by row', False, repr(e))
    return rows, dict(parsed=p, inventory=inv, corrected=cmp_c, historical=hist, expected=exp_t)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('validate')
    g = sub.add_parser('generate')
    g.add_argument('--check', action='store_true', help='fail if the committed outputs differ')
    a = ap.parse_args(argv)
    rows, ctx = validate()
    if a.cmd == 'validate':
        for r in rows:
            print(('PASS ' if r['passed'] else 'FAIL ') + r['check'] + (f'  [{r["detail"]}]' if r['detail'] != '' else ''))
        bad = [r for r in rows if not r['passed']]
        print(f'{len(rows) - len(bad)}/{len(rows)} checks passed')
        return 1 if bad else 0
    import physical_reconciliation as pr
    outputs = pr.build_all(rows, ctx)
    stale = []
    for path, doc in outputs.items():
        text = json.dumps(doc, indent=1, sort_keys=False) + '\n'
        if a.check:
            if not path.exists() or path.read_text() != text:
                stale.append(str(path.relative_to(ROOT)))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            print(f'wrote {path.relative_to(ROOT)}')
    if stale:
        print('stale generated evidence: ' + ', '.join(stale))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
