#!/usr/bin/env python3
"""kq — knowledge query prototype for ATM7039S (provider-neutral CLI).

  kq build                       rebuild the disposable index (.kq/, gitignored) from Git content
  kq status                      index vs HEAD, working tree, and upstream freshness
  kq find "question" [--budget N]  ranked context pack (A2: FTS5 BM25 + links + status banners)
  kq show ID|0xADDR|REG|path#loc exact lookup (OBS-012, BOOT-022, C-USB, SR-005, 0xb0238008, SD2_STATE, component:NAME)
  kq json FILE [--at a.b.0] [--depth N]   outline or extract a subtree of a large JSON file
  kq context PATH...             what to read and run before modifying these paths
  kq lint [--json]               knowledge consistency checks (never edits anything)
  kq handoff [--base REF]        concise generated session handoff

The index is derived data. Delete .kq/ at any time; Git stays the source of truth.
"""
from __future__ import annotations
import argparse, fnmatch, json, os, re, sqlite3, subprocess, sys, time, collections, datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from kq import units as U, systems as S

def git(root, *a, check=False):
    r = subprocess.run(['git', '-C', str(root), *a], capture_output=True, text=True)
    return r.stdout.strip() if (r.returncode == 0 or not check) else ''

def tree_digest(root):
    """Content identity of indexed inputs: hash of `git ls-files -s` plus dirty-file mtimes."""
    import hashlib
    h = hashlib.sha256(git(root, 'ls-files', '-s').encode())
    h.update(git(root, 'status', '--porcelain', '--untracked-files=no').encode())
    return h.hexdigest()[:16]

IDX = '.kq'
def idx_dir(root): return Path(root) / IDX

def cmd_build(root, a):
    t = time.time(); units = U.build_units(root); d = idx_dir(root); d.mkdir(exist_ok=True)
    (d / '.gitignore').write_text('*\n')
    U.save(units, d / 'units.jsonl')
    db = d / 'index.sqlite'
    if db.exists(): db.unlink()
    S.A2Index(units, str(db))
    meta = dict(head=git(root, 'rev-parse', 'HEAD'), branch=git(root, 'branch', '--show-current'),
                tree=tree_digest(root), built=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
                units=len(units), seconds=round(time.time() - t, 2),
                bytes=sum(p.stat().st_size for p in d.iterdir()))
    (d / 'meta.json').write_text(json.dumps(meta, indent=1))
    print(json.dumps(meta, indent=1))

def load_meta(root):
    p = idx_dir(root) / 'meta.json'
    return json.loads(p.read_text()) if p.exists() else None

def status_report(root, fetch=False):
    rep = {'head': git(root, 'rev-parse', 'HEAD'), 'branch': git(root, 'branch', '--show-current')}
    m = load_meta(root)
    if not m: rep['index'] = 'MISSING: run `kq build`'
    else:
        cur = tree_digest(root)
        if m['head'] != rep['head']:
            n = git(root, 'rev-list', '--count', f"{m['head']}..HEAD") or '?'
            rep['index'] = f"STALE: built at {m['head'][:12]}, HEAD is {rep['head'][:12]} ({n} commits newer)"
            rep['changed_since_index'] = git(root, 'diff', '--name-only', m['head'], 'HEAD').split('\n')[:30]
        elif m['tree'] != cur: rep['index'] = 'STALE: working tree changed since build (uncommitted edits)'
        else: rep['index'] = f"CURRENT (built {m['built']})"
    dirty = git(root, 'status', '--porcelain', '--untracked-files=no')
    rep['working_tree'] = 'clean' if not dirty else f'{len(dirty.splitlines())} modified tracked files'
    if fetch: subprocess.run(['git', '-C', str(root), 'fetch', '-q', 'origin'], capture_output=True)
    up = {}
    for ref in ('origin/main', f"origin/{rep['branch']}"):
        if git(root, 'rev-parse', '--verify', '-q', ref):
            behind = git(root, 'rev-list', '--count', f'HEAD..{ref}'); ahead = git(root, 'rev-list', '--count', f'{ref}..HEAD')
            up[ref] = dict(behind=int(behind or 0), ahead=int(ahead or 0),
                           fetched=datetime.datetime.fromtimestamp((Path(root) / '.git/FETCH_HEAD').stat().st_mtime).isoformat(timespec='minutes')
                           if (Path(root) / '.git/FETCH_HEAD').exists() else 'never')
    rep['upstream'] = up
    warn = [f"{r} has {v['behind']} commits you do not have" for r, v in up.items() if v['behind']]
    if warn: rep['WARNING'] = '; '.join(warn) + '. Rebase or merge before implementing.'
    return rep

def get_units(root):
    p = idx_dir(root) / 'units.jsonl'
    if p.exists():
        m = load_meta(root)
        if m and m['head'] == git(root, 'rev-parse', 'HEAD') and m['tree'] == tree_digest(root):
            return U.load(p)
        sys.stderr.write('kq: index stale or missing; rebuilding in memory (run `kq build` to persist)\n')
    return U.build_units(root)

def cmd_find(root, a):
    units = get_units(root); s = S.A2Index(units)
    got, used = s.retrieve(a.query, a.budget)
    st = status_report(root)
    print(f"<!-- kq find | HEAD {st['head'][:12]} | index {st['index'].split(':')[0]} | {used} tokens | {len(got)} units -->")
    for u, r, t in got: print(r)

def cmd_show(root, a):
    units = get_units(root); res = S.Resolver(units); hits = []
    for key in a.ids:
        if '#' in key:
            hits += [u for u in units if u.uid.startswith(key)]
        else:
            hits += res.resolve([key])
            if key.lower().startswith('component:') or not hits:
                hits += [u for u in units if key.lower() in [d.lower() for d in u.defines]]
    seen = set()
    for u in hits:
        if u.uid in seen: continue
        seen.add(u.uid); print(S.render(u))
    if not seen: print('no exact definition found; try `kq find`')

def pick(cur, part):
    # list elements may be addressed by index or by an identifying field (post-evaluation fix, see F.4)
    if isinstance(cur, list):
        if part.lstrip('-').isdigit(): return cur[int(part)]
        for el in cur:
            if isinstance(el, dict) and part in (el.get('id'), el.get('obs_id'), el.get('name'), el.get('observation_id')): return el
        raise SystemExit(f'kq json: no list element with id {part!r}')
    if part not in cur: raise SystemExit(f'kq json: key {part!r} not found; keys: {list(cur)[:20]}')
    return cur[part]

def cmd_json(root, a):
    data = json.loads((Path(root) / a.file).read_text(encoding='utf-8'))
    cur = data
    if a.at:
        for part in a.at.split('.'):
            cur = pick(cur, part)
    s = json.dumps(cur, ensure_ascii=False)
    if len(s) <= a.max_bytes and not a.outline: print(json.dumps(cur, indent=1, ensure_ascii=False))
    else:
        print('\n'.join(U.outline(cur, maxdepth=a.depth, key=a.at or '$')))
        if len(s) > a.max_bytes: print(f'[{len(s)} bytes; narrow with --at, or raise --max-bytes]')

def load_spec(root):
    return json.loads((Path(root) / 'specifications/research-validation-dependencies.json').read_text())

def claims(spec, path):
    out = []
    for name, c in spec['components'].items():
        if any(fnmatch.fnmatch(path, g) for g in c.get('paths', [])) or path in c.get('symbols', {}): out.append(name)
    return out

def downstream(spec, comps):
    seen, todo = set(), list(comps)
    while todo:
        c = todo.pop()
        if c in seen: continue
        seen.add(c); todo += spec['components'].get(c, {}).get('downstream', [])
    return sorted(seen)

def cmd_context(root, a):
    spec = load_spec(root); units = get_units(root)
    for p in a.paths:
        cs = claims(spec, p); ds = downstream(spec, cs)
        print(f'## {p}\nclaimed by: {", ".join(cs) or "NOTHING (unclaimed: validate_research escalates to full)"}')
        if ds != cs: print(f'downstream closure: {", ".join(ds)}')
        tests = sorted({t for c in ds for t in spec['components'][c].get('tests', [])})
        exps = sorted({e for c in ds for e in spec['components'][c].get('experiments', [])})
        impact = sorted({spec['components'][c].get('impact', '?') for c in cs})
        print(f'impact: {", ".join(impact)}   tests: {", ".join(tests) or "-"}   experiments: {", ".join(exps) or "-"}')
        for c in cs:
            n = spec['components'][c].get('note')
            if n: print(f'note[{c}]: {n[:400]}')
        # knowledge that names this file (docs, records, findings) — read before changing behaviour
        base = Path(p).name
        refs = collections.Counter()
        import posixpath
        for u in units:
            if u.path == p or u.kind == 'code': continue
            hit = p in u.text or (len(base) > 6 and base in u.text)
            if not hit and u.kind == 'md-section':      # resolve relative Markdown links
                for t in re.findall(r'\]\(([^)\s#]+)', u.text):
                    if not t.startswith('http') and posixpath.normpath(posixpath.join(posixpath.dirname(u.path), t)) == p:
                        hit = True; break
            if hit: refs[(u.path, u.cls)] += 1
        d = posixpath.dirname(p)
        while d:                                          # directory READMEs up the tree
            if (Path(root) / d / 'README.md').exists(): refs[(f'{d}/README.md', 'readme')] += 1
            d = posixpath.dirname(d)
        pri = {'physical-record': 0, 'computational-research': 1, 'ledger': 1, 'reference-doc': 2, 'research-narrative': 2,
               'readme': 2, 'specification': 3, 'historical-report': 4, 'derived-evidence': 4}
        merged = {}
        for (path, cls), n in refs.items():
            c0, n0 = merged.get(path, (cls, 0)); merged[path] = (c0 if pri.get(c0, 5) <= pri.get(cls, 5) else cls, n0 + n)
        ranked = sorted((((path, c), n) for path, (c, n) in merged.items()), key=lambda kv: (pri.get(kv[0][1], 5), -kv[1]))
        print('read first (documents that cite this path):')
        for (path, cls), n in ranked[:a.limit]: print(f'  - {path} [{cls}] ({n} mentions)')
        print(f'run: python tools/validate_research.py targeted --component {cs[0]} --dry-run' if cs else
              'run: python tools/validate_research.py affected --base origin/main --dry-run')
        print()

# ------------------------------------------------------------------ lint
UNCERTAIN = re.compile(r'[^.\n]*\b(remains? unmeasured|not yet (?:tested|measured|known)|pending owner|has yet to|remain(?:s)? unknown|is unknown)\b[^.\n]*[.\n]', re.I)

def lint(root):
    root = Path(root); units = get_units(root); issues = []
    def add(kind, sev, where, msg): issues.append(dict(check=kind, severity=sev, where=where, message=msg))
    obs_ledger = {o['id'] for o in json.loads((root / 'evidence/observations.json').read_text())}
    idx = [u for u in units if u.kind == 'obs-index']
    obs_dates = {u.defines[0]: u.date for u in idx}
    missing = sorted(set(obs_dates) - obs_ledger)
    if missing: add('observation-ledger-coverage', 'warn', 'evidence/observations.json',
                    f'{len(missing)} of {len(obs_dates)} indexed observations have no machine-readable record: {", ".join(missing)}')
    latest_obs = max(obs_dates.values()) if obs_dates else ''
    # pre-test records without a forward pointer to their physical outcome
    art = collections.defaultdict(set)
    for u in units:
        if u.cls == 'physical-record':
            for x in u.ids.get('artifact', []): art[x].add(u.path)
    for u in units:
        if 'pretest-record' in u.flags:
            later = sorted({p for x in u.ids.get('artifact', []) for p in art.get(x, ())})
            m = U.PRETEST_RX.search(u.text)
            add('pretest-without-outcome-pointer', 'warn', u.path,
                f'status field {m.group(0)[:70]} — later physical record(s) sharing an artifact id: {", ".join(later) or "none found"}')
    # status snapshots older than the latest physical record
    for p in ('evidence/check-results.json', 'evidence/validation-status.json'):
        if (root / p).exists():
            t = (root / p).read_text()
            d = U.DATE_RX.search(t)
            if d and latest_obs and d.group(1) < latest_obs:
                add('stale-status-snapshot', 'warn', p, f'dated {d.group(1)}; latest physical observation is {latest_obs} ({max(obs_dates, key=obs_dates.get)})')
    # findings ledger freshness
    fl = git(root, 'log', '-1', '--format=%ad', '--date=short', '--', 'evidence/findings.json')
    if fl and latest_obs and fl < latest_obs:
        later = [o for o, d in obs_dates.items() if d > fl]
        cited = {o for u in units if u.path == 'evidence/findings.json' for o in u.ids.get('observation', [])}
        add('findings-ledger-freshness', 'info', 'evidence/findings.json',
            f'last changed {fl}; {len(later)} later observations ({later[0]}..{later[-1]}) are cited by no finding' if later and not (set(later) & cited) else f'last changed {fl}')
    # possibly superseded uncertainty statements in documents that also cite the latest observations
    late = {o for o, d in obs_dates.items() if latest_obs and d >= sorted(obs_dates.values())[-3]}
    by_path = collections.defaultdict(set)
    for u in units:
        for o in u.ids.get('observation', []): by_path[u.path].add(o)
    for u in units:
        if u.kind != 'md-section' or 'historical' in u.flags or u.cls == 'historical-report': continue
        if not (by_path[u.path] & late): continue
        for m in UNCERTAIN.finditer(u.text):
            add('possibly-superseded-statement', 'review', f'{u.path}#{u.locator}',
                f'"{m.group(0).strip()[:140]}" — the same document cites {", ".join(sorted(by_path[u.path] & late))}')
    # contradiction records: free-text status, and open ones whose findings carry later hardware observations
    F = {f['id']: f for f in json.loads((root / 'evidence/findings.json').read_text())}
    for c in json.loads((root / 'evidence/contradictions.json').read_text()):
        st = c['status'].split()[0].strip('.,:').lower()
        if st not in ('resolved', 'open', 'unresolved', 'reinterpreted'):
            add('contradiction-status-vocabulary', 'info', f"evidence/contradictions.json#{c['id']}", f'status does not start with a controlled term: "{c["status"][:60]}"')
        if st in ('open', 'unresolved'):
            hw = [f for f in c['findings'] if F.get(f, {}).get('validation') == 'hardware-observation']
            if hw: add('open-contradiction-with-hardware-finding', 'review', f"evidence/contradictions.json#{c['id']}",
                       f'status "{c["status"][:50]}" but cited finding(s) {", ".join(hw)} rest on hardware observation')
    # register model vs physical knowledge: addresses measured in physical records whose model entry is unverified
    regs = {u.defines[1]: u for u in units if u.kind == 'register'}
    phys_addr = collections.defaultdict(set)
    for u in units:
        if u.cls in ('physical-record', 'computational-research'):
            for ad in u.ids.get('address', []): phys_addr[ad].add(u.path)
    linked = [(ad, regs[ad].locator, sorted(ps)) for ad, ps in phys_addr.items() if ad in regs and 'confidence inferred' in regs[ad].text]
    if linked: add('register-model-unlinked-observations', 'info', 'registers/canonical/hardware.json',
                   f'{len(linked)} inferred registers are discussed in physical/computational records but carry no link to them, e.g. ' +
                   '; '.join(f'{r} ({ad}) <- {ps[0]}' for ad, r, ps in sorted(linked)[:5]))
    # dependency spec: unclaimed tracked paths
    spec = load_spec(root)
    files = [f for f in git(root, 'ls-files').split('\n') if f]
    uncl = [f for f in files if not claims(spec, f)]
    if uncl: add('unclaimed-paths', 'info', 'specifications/research-validation-dependencies.json',
                 f'{len(uncl)} tracked paths claimed by no component, e.g. {", ".join(uncl[:6])}')
    return issues

def cmd_lint(root, a):
    issues = lint(root)
    if a.json: print(json.dumps(issues, indent=1)); return
    for i in issues: print(f"[{i['severity']}] {i['check']}: {i['where']}\n    {i['message']}")
    print(f'\n{len(issues)} items ({collections.Counter(i["severity"] for i in issues)})')

# ------------------------------------------------------------------ handoff
def cmd_handoff(root, a):
    root = Path(root); st = status_report(root); spec = load_spec(root)
    base = a.base if git(root, 'rev-parse', '--verify', '-q', a.base) else 'HEAD~1'
    changed = [f for f in git(root, 'diff', '--name-only', f'{base}...HEAD').split('\n') if f]
    dirty = [l[3:] for l in git(root, 'status', '--porcelain').split('\n') if l]
    comps = sorted({c for f in changed + dirty for c in claims(spec, f)})
    uncl = sorted({f for f in changed + dirty if not claims(spec, f)})
    units = get_units(root)
    obs = sorted([u for u in units if u.kind == 'obs-index'], key=lambda u: u.defines[0])[-3:]
    iss = lint(root)
    print(f"# Handoff — {st['branch']} @ {st['head'][:12]} ({datetime.date.today()})\n")
    print(f"- Base `{base}`; {len(changed)} committed changes, {len(dirty)} uncommitted. Index: {st['index']}.")
    for r, v in st['upstream'].items(): print(f"- {r}: ahead {v['ahead']}, behind {v['behind']} (last fetch {v['fetched']})")
    if st.get('WARNING'): print(f"- **{st['WARNING']}**")
    print(f"- Components touched: {', '.join(comps) or 'none'}" + (f"; unclaimed: {', '.join(uncl[:8])}" if uncl else ''))
    print(f"- Validation plan: `python tools/validate_research.py affected --base {base} --dry-run`")
    print('\n## Latest physical observations')
    for u in obs: print(f'- {u.text.splitlines()[0][:220]}')
    print('\n## Knowledge-consistency items (kq lint)')
    for i in iss[:8]: print(f"- [{i['severity']}] {i['check']}: {i['message'][:200]}")
    if len(iss) > 8: print(f'- ... {len(iss) - 8} more (`kq lint`)')
    print('\n## Session notes (fill in)\n- Question worked on:\n- Result and evidence class (physical / executed / synthetic / fitted / predicted):\n- Open items and next step:')

def main(argv=None):
    ap = argparse.ArgumentParser(prog='kq', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--repo', default='.')
    sp = ap.add_subparsers(dest='cmd', required=True)
    sp.add_parser('build'); p = sp.add_parser('status'); p.add_argument('--fetch', action='store_true')
    p = sp.add_parser('find'); p.add_argument('query'); p.add_argument('--budget', type=int, default=6000)
    p = sp.add_parser('show'); p.add_argument('ids', nargs='+')
    p = sp.add_parser('json'); p.add_argument('file'); p.add_argument('--at'); p.add_argument('--depth', type=int, default=2)
    p.add_argument('--max-bytes', type=int, default=6000); p.add_argument('--outline', action='store_true')
    p = sp.add_parser('context'); p.add_argument('paths', nargs='+'); p.add_argument('--limit', type=int, default=12)
    p = sp.add_parser('lint'); p.add_argument('--json', action='store_true')
    p = sp.add_parser('handoff'); p.add_argument('--base', default='origin/main')
    a = ap.parse_args(argv); root = Path(a.repo).resolve()
    if a.cmd == 'status': print(json.dumps(status_report(root, a.fetch), indent=1))
    else: globals()['cmd_' + a.cmd](root, a)

if __name__ == '__main__':
    main()
