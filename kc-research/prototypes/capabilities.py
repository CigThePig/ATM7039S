#!/usr/bin/env python3
"""Deterministic capability tests for the kq prototype (no LLM involved).

python kc-research/prototypes/capabilities.py --repo . --out results/capabilities.json
Each test states its expectation; results are PASS/FAIL with measured numbers.
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from kq import units as U, systems as S, cli as K

def run(cmd, cwd):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--repo', default='.'); ap.add_argument('--out')
    a = ap.parse_args(); root = Path(a.repo).resolve(); res = {}
    units = U.build_units(root); R = S.Resolver(units)

    # T1 exact lookup: addresses and register names resolve to the canonical register unit
    probes = {'0xb0238008': 'SD2_STATE', '0xb0260128': 'DMA0_ACP_ATTRIBUTE', '0xb01600a0': 'CMU_DEVCLKEN0',
              '0xb0238028': 'SD2_DAT', 'SD2_STATE': 'SD2_STATE', 'CMU_SD2CLK': 'CMU_SD2CLK'}
    t1 = {}
    for k, want in probes.items():
        hits = [u for u in R.resolve([k]) if u.kind == 'register']
        t1[k] = dict(found=[u.locator for u in hits][:3], expected=want,
                     ok=(want in [u.locator for u in hits]) if want else True)
    res['T1_exact_register_lookup'] = dict(results=t1, passed=sum(v['ok'] for v in t1.values()), total=len(t1),
        note='Lookups return the canonical model entry (source-derived, inferred); they do not add research knowledge about the register.')

    # T2 identifier coverage: every OBS id mentioned anywhere resolves to a definition
    mentioned = sorted({o for u in units for o in u.ids.get('observation', [])})
    ledger = {o['id'] for o in json.loads((root / 'evidence/observations.json').read_text())}
    resolved = [o for o in mentioned if R.resolve([o])]
    fids = {f['id'] for f in json.loads((root / 'evidence/findings.json').read_text())}
    cids = {c['id'] for c in json.loads((root / 'evidence/contradictions.json').read_text())}
    sr = sorted({x for u in units for x in u.ids.get('safety', [])})
    res['T2_identifier_resolution'] = dict(observations_mentioned=len(mentioned), in_machine_ledger=len(ledger & set(mentioned)),
        resolvable_via_kq=len(resolved), findings_resolvable=sum(1 for f in fids if R.resolve([f])), findings=len(fids),
        contradictions_resolvable=sum(1 for c in cids if R.resolve([c])), contradictions=len(cids),
        safety_ids=len(sr), safety_resolvable=sum(1 for x in sr if R.resolve([x])))

    # T3 revision awareness in a disposable clone
    tmp = Path(tempfile.mkdtemp(prefix='kq-rev-'))
    try:
        run(['git', 'clone', '-q', '--no-hardlinks', str(root), str(tmp / 'r')], tmp)
        r = tmp / 'r'; kq = [sys.executable, str(Path(__file__).parent / 'kq' / 'cli.py'), '--repo', str(r)]
        t = time.time(); b = run(kq + ['build'], r); build_s = time.time() - t
        s0 = json.loads(run(kq + ['status'], r).stdout)['index']
        (r / 'docs' / 'clock-notes.md').write_text((r / 'docs' / 'clock-notes.md').read_text() + '\nedit\n')
        s1 = json.loads(run(kq + ['status'], r).stdout)['index']
        run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-qam', 'x'], r)
        s2 = json.loads(run(kq + ['status'], r).stdout)['index']
        # simulate an upstream commit the session does not have
        run(['git', 'branch', '-f', 'upstream-sim', 'HEAD'], r)
        run(['git', 'checkout', '-q', 'HEAD~1'], r)
        run(['git', 'update-ref', 'refs/remotes/origin/main', 'upstream-sim'], r)
        st = json.loads(run(kq + ['status'], r).stdout)
        meta = json.loads((r / '.kq' / 'meta.json').read_text())
        res['T3_revision_awareness'] = dict(fresh=s0, after_uncommitted_edit=s1, after_new_commit=s2,
            behind_upstream_warning=st.get('WARNING', ''), build_seconds=round(build_s, 2), index_bytes=meta['bytes'],
            ok=s0.startswith('CURRENT') and s1.startswith('STALE') and s2.startswith('STALE') and 'commits you do not have' in st.get('WARNING', ''))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # T4 lint recall against issues identified manually during the audit (before lint was written)
    known = {
        'obs-ledger-gap': lambda i: i['check'] == 'observation-ledger-coverage',
        'pretest-gamepad': lambda i: i['check'] == 'pretest-without-outcome-pointer' and 'part3-gamepad' in i['where'],
        'pretest-tf1': lambda i: i['check'] == 'pretest-without-outcome-pointer' and 'part3-tf1' in i['where'],
        'pretest-bench': lambda i: i['check'] == 'pretest-without-outcome-pointer' and 'bench-review' in i['where'],
        'stale-check-results': lambda i: 'check-results' in i['where'],
        'stale-validation-status': lambda i: 'validation-status' in i['where'],
        'gamepad-unmeasured-sentence': lambda i: i['check'] == 'possibly-superseded-statement' and 'gamepad.md' in i['where'],
        'findings-ledger-frozen': lambda i: i['check'] == 'findings-ledger-freshness',
        'contradiction-free-text-status': lambda i: i['check'] == 'contradiction-status-vocabulary',
        'register-model-unlinked': lambda i: i['check'] == 'register-model-unlinked-observations',
        'C-CPU-stale-open': lambda i: 'C-CPU' in i['where'],
        'adb-research-hidden-downstream': lambda i: 'adb-research' in i['message'] and 'downstream' in i['message'],
        'offset-0x28-ambiguity': lambda i: '0x28' in i['message'],
    }
    t = time.time(); issues = K.lint(root); lint_s = time.time() - t
    found = {k: any(f(i) for i in issues) for k, f in known.items()}
    matched = [i for i in issues if any(f(i) for f in known.values())]
    res['T4_lint_recall'] = dict(known=len(known), detected=sum(found.values()), detail=found, lint_items=len(issues),
        items_not_matching_known=[f"{i['check']}: {i['where']}" for i in issues if i not in matched], seconds=round(lint_s, 2))

    # T5 large evidence extraction cost
    big = []
    for f, at in [('evidence/firmware/uboot-allocator.json', 'layout'), ('evidence/firmware/uboot-relocation.json', 'limits'),
                  ('evidence/firmware/uboot-relocation.json', 'checkpoints'), ('evidence/firmware/uboot-memory-layout.json', 'display_static')]:
        full = U.ntok((root / f).read_text())
        p = run([sys.executable, str(Path(__file__).parent / 'kq' / 'cli.py'), '--repo', str(root), 'json', f, '--at', at], root)
        o = run([sys.executable, str(Path(__file__).parent / 'kq' / 'cli.py'), '--repo', str(root), 'json', f, '--depth', '1'], root)
        big.append(dict(file=f, at=at, full_file_tokens=full, outline_tokens=U.ntok(o.stdout), extract_tokens=U.ntok(p.stdout)))
    res['T5_large_json'] = big

    # T6 handoff size
    p = run([sys.executable, str(Path(__file__).parent / 'kq' / 'cli.py'), '--repo', str(root), 'handoff', '--base', 'origin/main'], root)
    res['T6_handoff'] = dict(tokens=U.ntok(p.stdout), text=p.stdout)

    # T7 scaling: replicate units 10x and measure FTS build + query latency
    t = time.time(); A = S.A2Index(units); b1 = time.time() - t
    q = 'SD2 MEMRDY readiness after SCR transfer'
    t = time.time(); [A.retrieve(q, 8000) for _ in range(5)]; q1 = (time.time() - t) / 5
    big_units = []
    for k in range(10):
        for u in units:
            v = U.Unit(**{**u.__dict__, 'uid': f'{u.uid}~{k}', 'defines': list(u.defines)}); big_units.append(v)
    t = time.time(); A10 = S.A2Index(big_units); b10 = time.time() - t
    t = time.time(); [A10.retrieve(q, 8000) for _ in range(5)]; q10 = (time.time() - t) / 5
    res['T7_scaling'] = dict(units=len(units), build_s=round(b1, 2), query_ms=round(q1 * 1000, 1),
                             units_x10=len(big_units), build_s_x10=round(b10, 2), query_ms_x10=round(q10 * 1000, 1))
    out = json.dumps(res, indent=1)
    if a.out: Path(a.out).write_text(out)
    for k, v in res.items():
        if k == 'T6_handoff': print(k, {'tokens': v['tokens']}); continue
        print(k, json.dumps(v)[:900])

if __name__ == '__main__':
    main()
