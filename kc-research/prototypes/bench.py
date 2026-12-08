#!/usr/bin/env python3
"""Deterministic retrieval benchmark for the knowledge-context prototypes.

python kc-research/prototypes/bench.py --repo . --split dev|heldout|all --out results.json
Metrics per (system, case, budget):
  fact_coverage   required facts whose pattern occurs in the returned context
  evidence_recall expected evidence paths that contributed at least one unit
  evidence_token_precision  share of returned tokens from expected-evidence paths (lower bound on precision)
  trap_exposure   stale-trap units returned WITHOUT a status banner
  tokens, units, files, latency_ms
This measures retrieval, not agent reasoning. See agent_eval/ for agent runs.
"""
import argparse, json, re, subprocess, sys, time, statistics
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from kq import units as U, systems as S

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--repo', default='.'); ap.add_argument('--split', default='all')
    ap.add_argument('--cases', default='kc-research/benchmark/cases.json')
    ap.add_argument('--budgets', default='4000,8000,16000')
    ap.add_argument('--systems', default='A0,A1,A2,A3,XD')
    ap.add_argument('--cache', default='/tmp/kc-cache'); ap.add_argument('--out')
    ap.add_argument('--no-lint-annotations', action='store_true')
    a = ap.parse_args(); root = Path(a.repo).resolve(); Path(a.cache).mkdir(parents=True, exist_ok=True)
    B = json.load(open(a.cases)); cases = [c for c in B['cases'] if a.split == 'all' or c['split'] == a.split]
    budgets = [int(x) for x in a.budgets.split(',')]
    head = subprocess.run(['git', '-C', str(root), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    files = [f for f in subprocess.run(['git', '-C', str(root), 'ls-files'], capture_output=True, text=True).stdout.split('\n')
             if f and not U.SKIP_EXT.search(f) and not f.startswith('kc-research/')]
    build = {}
    t = time.time(); units = U.build_units(root); build['units_s'] = round(time.time() - t, 2)
    if not a.no_lint_annotations:
        from kq import cli as K
        t = time.time()
        for i in K.lint(root):
            if i['check'] in ('stale-status-snapshot', 'pretest-without-outcome-pointer', 'observation-ledger-coverage'):
                S.ANNOTATIONS[i['where'].split('#')[0]] = i['message'][:240]
        build['lint_s'] = round(time.time() - t, 2)
    systems = {}
    want = a.systems.split(',')
    if 'A0' in want: t = time.time(); systems['A0'] = S.A0Grep(root, files); build['A0_s'] = round(time.time() - t, 2)
    if 'A1' in want: t = time.time(); systems['A1'] = S.A1Sections(units); build['A1_s'] = round(time.time() - t, 2)
    if 'A2' in want: t = time.time(); systems['A2'] = S.A2Index(units); build['A2_s'] = round(time.time() - t, 2)
    if 'A3' in want or 'XD' in want:
        t = time.time(); a3 = S.A3Hybrid(units, f'{a.cache}/emb-{head[:12]}.npz'); build['A3_s'] = round(time.time() - t, 2)
        if 'A3' in want: systems['A3'] = a3
        if 'XD' in want:
            xd = S.DenseOnly.__new__(S.DenseOnly); xd.__dict__ = dict(a3.__dict__); systems['XD'] = xd
    rows = []
    for c in cases:
        oracle_tokens = sum(U.ntok((root / p).read_text(encoding='utf-8', errors='ignore')) for p in c['expected_evidence'])
        for sname, sys_ in systems.items():
            for b in budgets:
                t = time.time(); got, used = sys_.retrieve(c['question'], b); ms = (time.time() - t) * 1000
                ctx = '\n'.join(r for _, r, _ in got)
                facts = {f['id']: any(re.search(p, ctx, re.I) for p in f['patterns']) for f in c['required_facts']}
                paths = [u.path for u, _, _ in got]
                exp = set(c['expected_evidence'])
                rec = sum(1 for p in exp if p in paths) / len(exp)
                etok = sum(t_ for u, _, t_ in got if u.path in exp)
                traps = set(c.get('stale_traps', [])) - exp     # a trap that is itself expected evidence is not exposure
                trap = sum(1 for u, r, _ in got if u.path in traps and 'STATUS' not in r)
                rows.append(dict(case=c['id'], split=c['split'], system=sys_.name, key=sname, budget=b,
                                 fact_coverage=sum(facts.values()) / len(facts), facts=facts,
                                 evidence_recall=rec, evidence_token_precision=etok / max(1, used),
                                 trap_exposure=trap, tokens=used, units=len(got), files=len(set(paths)),
                                 latency_ms=round(ms, 1), oracle_tokens=oracle_tokens,
                                 returned=[u.uid for u, _, _ in got]))
    summ = {}
    for sname in systems:
        for b in budgets:
            rs = [r for r in rows if r['key'] == sname and r['budget'] == b]
            for sp in sorted(set(r['split'] for r in rs)) + ['all']:
                rr = [r for r in rs if sp == 'all' or r['split'] == sp]
                if not rr: continue
                summ[f'{sname}@{b}/{sp}'] = dict(
                    fact_coverage=round(statistics.mean(r['fact_coverage'] for r in rr), 3),
                    evidence_recall=round(statistics.mean(r['evidence_recall'] for r in rr), 3),
                    evidence_token_precision=round(statistics.mean(r['evidence_token_precision'] for r in rr), 3),
                    trap_exposure=sum(r['trap_exposure'] for r in rr),
                    files=round(statistics.mean(r['files'] for r in rr), 1),
                    tokens=round(statistics.mean(r['tokens'] for r in rr)),
                    latency_ms=round(statistics.mean(r['latency_ms'] for r in rr), 1), n=len(rr))
    out = dict(revision=head, cases_sha256=__import__('hashlib').sha256(open(a.cases, 'rb').read()).hexdigest(),
               split=a.split, budgets=budgets, build_seconds=build, units=len(units),
               unit_tokens=sum(u.tokens for u in units), summary=summ, rows=rows)
    if a.out: Path(a.out).write_text(json.dumps(out, indent=1))
    print(f"revision {head[:12]} units {len(units)} build {build}")
    print(f"{'system@budget/split':34s} facts  recall prec  traps files tokens  ms")
    for k, v in summ.items():
        print(f"{k:34s} {v['fact_coverage']:.3f} {v['evidence_recall']:.3f} {v['evidence_token_precision']:.3f} "
              f"{v['trap_exposure']:5d} {v['files']:5.1f} {v['tokens']:6d} {v['latency_ms']:6.1f}")

if __name__ == '__main__':
    main()
