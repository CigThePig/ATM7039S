"""kq: knowledge query for ATM7039S. Read-only; never edits the repository.

  python tools/kq build                    rebuild the local index (.kq/, git-ignored)
  python tools/kq status [--fetch]         index freshness vs HEAD and working tree; upstream as of last fetch
  python tools/kq find "question" [--budget N]   ranked context pack with status banners
  python tools/kq show ID|0xADDR|REG|path#loc    exact lookup (OBS-012, BOOT-022, C-USB, SR-005, 0xb0238008,
                                           SD2_STATE, component:NAME)
  python tools/kq json FILE [--at a.b.ID] [--depth N]   outline or extract part of a large JSON file
  python tools/kq context PATH...          what to read and run before changing these paths
  python tools/kq lint [--json] [--ledgers]      knowledge-consistency checks
  python tools/kq handoff [--base REF]     short generated session handoff

The index is derived data; delete .kq/ at any time. Classes shown as "path hint"
are guessed from file paths for navigation only: they are not evidence status.
"""
from __future__ import annotations

import argparse
import datetime
import fnmatch
import hashlib
import json
import posixpath
import re
import subprocess
import sys
import time
from pathlib import Path

from . import lint as L
from . import search as S
from . import units as U

IDX = '.kq'
FORMAT = 2


def git(root, *a):
    r = subprocess.run(['git', '-C', str(root), *a], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ''


def tree_digest(root):
    """Content identity of the indexed inputs.

    Hashes the index entries (`git ls-files -s`: path, mode, blob id) and, for
    every path that differs from the index or is untracked and not ignored, the
    path plus the blob id of its current content (`git hash-object`). Editing a
    file again after a build therefore changes the digest even though
    `git status` reports the same line.
    """
    h = hashlib.sha256(f'kq{FORMAT}\0'.encode())
    h.update(git(root, 'ls-files', '-s').encode())
    out = subprocess.run(['git', '-C', str(root), 'status', '--porcelain', '-z', '--untracked-files=all'],
                         capture_output=True, text=True, check=True).stdout
    entries, paths = out.split('\0'), []
    i = 0
    while i < len(entries):
        e = entries[i]
        i += 1
        if not e:
            continue
        code, path = e[:2], e[3:]
        if code[0] in 'RC':          # rename/copy: the original path follows
            i += 1
        if path.startswith(IDX + '/'):
            continue
        paths.append(path)
    paths.sort()
    present = [p for p in paths if (Path(root) / p).is_file()]
    blobs = dict(zip(present, subprocess.run(['git', '-C', str(root), 'hash-object', '--stdin-paths'],
                                             input='\n'.join(present), capture_output=True, text=True,
                                             check=True).stdout.split() if present else []))
    for p in paths:
        h.update(f'\0{p}\0{blobs.get(p, "absent")}'.encode())
    return h.hexdigest()[:20]


def idx_dir(root):
    return Path(root) / IDX


def load_meta(root):
    p = idx_dir(root) / 'meta.json'
    try:
        m = json.loads(p.read_text())
        return m if m.get('format') == FORMAT else None
    except (OSError, ValueError):
        return None


def cmd_build(root, a):
    t = time.time()
    tree = tree_digest(root)
    units = U.build_units(root)
    d = idx_dir(root)
    d.mkdir(exist_ok=True)
    (d / '.gitignore').write_text('*\n')
    U.save(units, d / 'units.jsonl')
    meta = dict(format=FORMAT, head=git(root, 'rev-parse', 'HEAD'), branch=git(root, 'branch', '--show-current'),
                tree=tree, built=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
                units=len(units), seconds=round(time.time() - t, 2))
    (d / 'meta.json').write_text(json.dumps(meta, indent=1))
    print(json.dumps(meta, indent=1))


def index_state(root, head=None):
    head = head or git(root, 'rev-parse', 'HEAD')
    m = load_meta(root)
    if not m:
        return 'MISSING', 'run `python tools/kq build` (queries rebuild in memory meanwhile)', m
    if m['head'] != head:
        n = git(root, 'rev-list', '--count', f"{m['head']}..HEAD") or '?'
        return 'STALE', f"built at {m['head'][:12]} ({m['branch'] or 'detached'}), HEAD is {head[:12]} ({n} commits not in the index)", m
    if m['tree'] != tree_digest(root):
        return 'STALE', 'working-tree content changed since the build', m
    return 'CURRENT', f"built {m['built']}", m


def status_report(root, fetch=False):
    rep = {'head': git(root, 'rev-parse', 'HEAD'), 'branch': git(root, 'branch', '--show-current') or '(detached)'}
    state, why, m = index_state(root, rep['head'])
    rep['index'] = f'{state}: {why}'
    if state == 'STALE' and m and m['head'] != rep['head']:
        rep['changed_since_index'] = git(root, 'diff', '--name-only', m['head'], 'HEAD').split('\n')[:30]
    dirty = git(root, 'status', '--porcelain', '--untracked-files=normal')
    rep['working_tree'] = 'clean' if not dirty else f'{len(dirty.splitlines())} changed or untracked paths'
    fh = Path(git(root, 'rev-parse', '--git-path', 'FETCH_HEAD') or '.git/FETCH_HEAD')
    fh = fh if fh.is_absolute() else Path(root) / fh
    if fetch:
        r = subprocess.run(['git', '-C', str(root), 'fetch', '-q', 'origin'], capture_output=True, text=True)
        rep['fetch'] = 'fetched origin now' if r.returncode == 0 else f'fetch failed: {r.stderr.strip()[:200]}'
    last = datetime.datetime.fromtimestamp(fh.stat().st_mtime).isoformat(timespec='minutes') if fh.exists() else 'never'
    rep['upstream_note'] = (f'Remote-tracking refs as of the last fetch ({last}). '
                            + ('' if fetch else 'Not fetched now: the remote may have moved; run `kq status --fetch` to check.'))
    up = {}
    for ref in sorted({'origin/main', f"origin/{rep['branch']}"}):
        if git(root, 'rev-parse', '--verify', '-q', ref):
            up[ref] = dict(behind=int(git(root, 'rev-list', '--count', f'HEAD..{ref}') or 0),
                           ahead=int(git(root, 'rev-list', '--count', f'{ref}..HEAD') or 0))
    rep['upstream_as_of_last_fetch'] = up
    warn = [f"{r} had {v['behind']} commits you do not have" for r, v in up.items() if v['behind']]
    if warn:
        rep['WARNING'] = '; '.join(warn) + ' (as of the last fetch). Merge or rebase before implementing.'
    return rep


def get_units(root):
    state, why, _ = index_state(root)
    if state == 'CURRENT':
        return U.load(idx_dir(root) / 'units.jsonl')
    sys.stderr.write(f'kq: index {state} ({why}); using a fresh in-memory build. Run `python tools/kq build` to persist.\n')
    return U.build_units(root)


HINT_NOTE = ('<!-- "path hint" labels are guessed from file paths for navigation only; they are not evidence status. '
             'STATUS lines come from evidence/relations.json. Open the cited record before relying on a unit. -->')


def cmd_find(root, a):
    units = get_units(root)
    rel = S.Relations(root)
    got, used = S.Index(units, rel).retrieve(a.query, a.budget)
    print(f"<!-- kq find | HEAD {git(root, 'rev-parse', 'HEAD')[:12]} | {used} tokens | {len(got)} units -->")
    print(HINT_NOTE)
    if re.search(r'\busb\b|\botg\b|\badb gadget\b|\bgadget\b', a.query, re.I):
        print('<!-- USB questions are a known weak spot for kq; also grep, e.g. `git grep -n -i usb -- evidence research docs`. -->')
    for _, r, _ in got:
        print(r)


def cmd_show(root, a):
    units = get_units(root)
    res, rel, seen = S.Resolver(units), S.Relations(root), set()
    for key in a.ids:
        if '#' in key:
            hits = [u for u in units if u.uid.startswith(key)]
        else:
            hits = res.resolve([key]) or [u for u in units if key.lower() in (d.lower() for d in u.defines)]
        for u in hits:
            if u.uid not in seen:
                seen.add(u.uid)
                print(S.render(u, rel))
    if not seen:
        print('no exact definition found; try `python tools/kq find`')


def pick(cur, part):
    if isinstance(cur, list):
        if part.lstrip('-').isdigit():
            return cur[int(part)]
        for el in cur:
            if isinstance(el, dict) and part in (el.get('id'), el.get('obs_id'), el.get('name'), el.get('observation_id')):
                return el
        raise SystemExit(f'kq json: no list element with index or id {part!r}')
    if not isinstance(cur, dict) or part not in cur:
        raise SystemExit(f'kq json: key {part!r} not found; keys: {list(cur)[:20] if isinstance(cur, dict) else type(cur).__name__}')
    return cur[part]


def cmd_json(root, a):
    p = Path(a.file) if Path(a.file).is_absolute() else Path(root) / a.file
    cur = json.loads(p.read_text(encoding='utf-8'))
    for part in (a.at.split('.') if a.at else []):
        cur = pick(cur, part)
    s = json.dumps(cur, ensure_ascii=False)
    if len(s) <= a.max_bytes and not a.outline:
        print(json.dumps(cur, indent=1, ensure_ascii=False))
    else:
        print('\n'.join(U.outline(cur, maxdepth=a.depth, key=a.at or '$')))
        if len(s) > a.max_bytes:
            print(f'[{len(s)} bytes; narrow with --at (dotted keys, list indexes or element ids), or raise --max-bytes]')


def load_spec(root):
    return json.loads((Path(root) / 'specifications/research-validation-dependencies.json').read_text())


def claims(spec, path):
    return [n for n, c in spec['components'].items()
            if any(fnmatch.fnmatch(path, g) for g in c.get('paths') or []) or path in (c.get('symbols') or {})]


def closure(spec, comps):
    seen, todo = set(), list(comps)
    while todo:
        c = todo.pop()
        if c not in seen:
            seen.add(c)
            todo += spec['components'].get(c, {}).get('downstream', [])
    return sorted(seen)


PRI = {'physical-record': 0, 'computational-research': 1, 'ledger': 1, 'reference-doc': 2, 'research-narrative': 2,
       'readme': 2, 'specification': 3, 'historical-report': 4, 'derived-evidence': 4}


def cmd_context(root, a):
    spec, units = load_spec(root), get_units(root)
    for p in a.paths:
        cs = claims(spec, p)
        ds = closure(spec, cs)
        print(f'## {p}\nclaimed by: {", ".join(cs) or "NOTHING (unclaimed: validate_research escalates to full)"}')
        if set(ds) != set(cs):
            print(f'downstream closure: {", ".join(ds)}')
        tests = sorted({t for c in ds for t in spec['components'][c].get('tests', [])})
        exps = sorted({e for c in ds for e in spec['components'][c].get('experiments', [])})
        impact = sorted({spec['components'][c].get('impact', '?') for c in cs})
        print(f'impact: {", ".join(impact)}   tests: {", ".join(tests) or "-"}   experiments: {", ".join(exps) or "-"}')
        for c in cs:
            if spec['components'][c].get('note'):
                print(f'note[{c}]: {spec["components"][c]["note"][:400]}')
        base, refs = Path(p).name, {}
        for u in units:
            if u.path == p or u.kind == 'code':
                continue
            hit = p in u.text or (len(base) > 6 and base in u.text)
            if not hit and u.kind == 'md-section':
                hit = any(not t.startswith('http') and posixpath.normpath(posixpath.join(posixpath.dirname(u.path), t)) == p
                          for t in re.findall(r'\]\(([^)\s#]+)', u.text))
            if hit:
                c0, n0 = refs.get(u.path, (u.cls, 0))
                refs[u.path] = (c0 if PRI.get(c0, 5) <= PRI.get(u.cls, 5) else u.cls, n0 + 1)
        d = posixpath.dirname(p)
        while d:
            if (Path(root) / d / 'README.md').exists():
                refs.setdefault(f'{d}/README.md', ('readme', 1))
            d = posixpath.dirname(d)
        ranked = sorted(refs.items(), key=lambda kv: (PRI.get(kv[1][0], 5), -kv[1][1], kv[0]))
        print('read first (documents that cite this path; path hints only):')
        for path, (cls, n) in ranked[:a.limit]:
            print(f'  - {path} [path hint: {cls}] ({n} mentions)')
        if cs:
            components = ' '.join(f'--component {name}' for name in cs)
            print(f'run: python tools/validate_research.py targeted {components} --dry-run')
        else:
            print('run: python tools/validate_research.py affected --base origin/main --dry-run')
        print()


def cmd_lint(root, a):
    r = L.check(root, ledgers=a.ledgers, info=True)
    if a.json:
        print(json.dumps(r, indent=1))
    else:
        for sev in ('errors', 'warnings', 'info'):
            for i in r[sev]:
                print(f"[{sev[:-1] if sev != 'info' else 'info'}] {i['check']}: {i['where']}\n    {i['message']}")
        print(f"\n{len(r['errors'])} errors, {len(r['warnings'])} warnings, {len(r['info'])} info")
    if r['errors']:
        sys.exit(1)


def cmd_handoff(root, a):
    st, spec = status_report(root), load_spec(root)
    base = a.base if git(root, 'rev-parse', '--verify', '-q', a.base) else 'HEAD~1'
    changed = [f for f in git(root, 'diff', '--name-only', f'{base}...HEAD').split('\n') if f]
    porcelain = subprocess.run(['git', '-C', str(root), 'status', '--porcelain'], capture_output=True, text=True).stdout
    dirty = [l[3:].split(' -> ')[-1] for l in porcelain.split('\n') if l]
    comps = sorted({c for f in changed + dirty for c in claims(spec, f)})
    uncl = sorted({f for f in changed + dirty if not claims(spec, f)})
    obs = json.loads((Path(root) / 'evidence/observations.json').read_text(encoding='utf-8'))[-3:]
    r = L.check(root)
    print(f"# Handoff: {st['branch']} @ {st['head'][:12]} ({datetime.date.today()})\n")
    print(f"- Base `{base}`; {len(changed)} committed changes, {len(dirty)} uncommitted. Index: {st['index']}.")
    for ref, v in st['upstream_as_of_last_fetch'].items():
        print(f"- {ref}: ahead {v['ahead']}, behind {v['behind']}")
    print(f"- {st['upstream_note']}")
    if st.get('WARNING'):
        print(f"- **{st['WARNING']}**")
    print(f"- Components touched: {', '.join(comps) or 'none'}" + (f"; unclaimed: {', '.join(uncl[:8])}" if uncl else ''))
    print(f'- Validation plan: `python tools/validate_research.py affected --base {base} --dry-run`')
    print('\n## Latest observation records')
    for o in obs:
        print(f"- {o['id']} {o['date']} {o['plan_test']}: {o.get('result', '')[:200]}")
    print('\n## Knowledge-consistency items (kq lint)')
    items = [('error', i) for i in r['errors']] + [('warning', i) for i in r['warnings']]
    for sev, i in items[:8]:
        print(f"- [{sev}] {i['check']}: {i['where']}: {i['message'][:180]}")
    if not items:
        print('- none')
    print('\n## Session notes (fill in)\n- Question worked on:\n- Result and evidence class (physical / executed / synthetic / fitted / predicted):\n- Open items and next step:')


def main(argv=None):
    ap = argparse.ArgumentParser(prog='kq', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--repo', default=None, help='repository root (default: the one containing this tool)')
    sp = ap.add_subparsers(dest='cmd', required=True)
    sp.add_parser('build')
    p = sp.add_parser('status')
    p.add_argument('--fetch', action='store_true', help='run `git fetch origin` first')
    p = sp.add_parser('find')
    p.add_argument('query')
    p.add_argument('--budget', type=int, default=6000, help='approximate token budget')
    p = sp.add_parser('show')
    p.add_argument('ids', nargs='+')
    p = sp.add_parser('json')
    p.add_argument('file')
    p.add_argument('--at', help='dotted path: keys, list indexes or element ids, e.g. checkpoints.3 or OBS-007.capture')
    p.add_argument('--depth', type=int, default=2)
    p.add_argument('--max-bytes', type=int, default=6000)
    p.add_argument('--outline', action='store_true')
    p = sp.add_parser('context')
    p.add_argument('paths', nargs='+')
    p.add_argument('--limit', type=int, default=12)
    p = sp.add_parser('lint')
    p.add_argument('--json', action='store_true')
    p.add_argument('--ledgers', action='store_true', help='also run the ledger validation (needs jsonschema)')
    p = sp.add_parser('handoff')
    p.add_argument('--base', default='origin/main')
    a = ap.parse_args(argv)
    root = Path(a.repo).resolve() if a.repo else Path(__file__).resolve().parents[2]
    if a.cmd == 'status':
        print(json.dumps(status_report(root, a.fetch), indent=1))
    else:
        globals()['cmd_' + a.cmd](root, a)
