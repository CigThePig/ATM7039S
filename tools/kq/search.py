"""Ranked retrieval over knowledge units: identifier resolution, SQLite FTS5 BM25,
link expansion and status banners from evidence/relations.json.

Lexical only. Known weak spot: broad USB questions (USB controller, OTG, ADB
gadget) rank poorly; use grep there.
"""
from __future__ import annotations

import collections
import json
import posixpath
import re
import sqlite3
from pathlib import Path

from .units import ID_RX, ntok

STOP = set('''a an the of and or to in on for with by from at as is are was were be been being this that these those it its
what which who whom whose when where why how does do did done can could should would will may might must not no yes
than then there their them they we our you your i me my about into over under after before during between without within
currently current established identify explain recover locate determine relevant applicable exactly complete including
investigate status known what's adding new original applies apply must re-validate change if happened first much less many
evidence situations might lead incorrect conclusion repository agent agents
retrieve find list describe show give summarize summarise reconstruct tell'''.split())


def terms(q):
    q2 = q.replace('’', "'")
    special = set()
    for k, rx in ID_RX.items():
        special |= {f'PR #{m}' for m in rx.findall(q2)} if k == 'pr' else set(rx.findall(q2))
    special |= set(re.findall(r'\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b', q2))           # REGISTER_NAMES
    special |= set(re.findall(r'\b[A-Z]{2,}[0-9]*(?:-[A-Z0-9]+)+\b', q2))       # L0-BENCH
    special |= set(re.findall(r'\b[a-z_]+\.(?:py|json|md|c)\b', q2))            # file names
    words = [w.lower() for w in re.findall(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*[A-Za-z0-9_]|[A-Za-z0-9]", q2)]
    words = [w.strip('.') for w in words if len(w) >= 3 and w.lower() not in STOP]
    return sorted(special), sorted(set(words))


def toks(text):
    out = []
    for w in re.findall(r'0x[0-9a-f]+|[a-z0-9_]+(?:-[a-z0-9_]+)*', text.lower()):
        out.append(w)
        if '_' in w or '-' in w:
            out += [p for p in re.split(r'[_\-]', w) if len(p) > 1]
    return out


# ------------------------------------------------------------------ relations
class Relations:
    """Banners for units that are the subject of a relation in evidence/relations.json."""

    def __init__(self, root):
        p = Path(root) / 'evidence/relations.json'
        self.rels = json.loads(p.read_text(encoding='utf-8')) if p.exists() else []

    def matching(self, u):
        for r in self.rels:
            path, _, frag = r['subject'].partition('#')
            if r['subject'] in u.defines or (path == u.path and (
                    not frag or section_has_anchor(u, frag) or (frag.startswith('/') and u.kind != 'md-section'))):
                yield r

    def for_unit(self, u):
        out = []
        for r in self.matching(u):
            what = r['relation'] + (f" ({r['outcome']})" if r.get('outcome') else '')
            out.append(f"STATUS [{r['id']}]: {r['subject']} {what} {', '.join(r['objects'])}. {r.get('basis', '')}".strip())
        return out


BANNERS = {
    'pretest-record': 'NOTE: contains a pending physical-status field (pre-test record); see the STATUS line or kq lint for its outcome.',
    'historical': 'NOTE: describes itself as historical; check later records before relying on it.',
}


def banner(u, rel):
    b = rel.for_unit(u) if rel else []
    b += [BANNERS[f] for f in u.flags if f in BANNERS]
    if u.cls == 'generated':
        b.append('NOTE: generated view; the canonical source is the ledger or model it was generated from.')
    return '\n'.join(b)


def render(u, rel=None):
    b = banner(u, rel)
    head = f'### {u.uid}  [path hint: {u.cls}{"; date " + u.date if u.date else ""}]'
    return head + '\n' + (b + '\n' if b else '') + u.text + '\n'


def fill(ranked, budget, rel=None, per_file_cap=4):
    out, used, seen, per = [], 0, set(), collections.Counter()
    for u in ranked:
        if u.uid in seen or (per_file_cap and per[u.path] >= per_file_cap):
            continue
        r = render(u, rel)
        t = ntok(r)
        if used + t > budget:
            continue
        out.append((u, r, t))
        used += t
        seen.add(u.uid)
        per[u.path] += 1
        if budget - used < 60:
            break
    return out, used


REG_QUERY = re.compile(r'\b0x[0-9a-fA-F]{4,}\b|\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b|\bregisters?\b', re.I)


def rankable(u, q):
    """Registers are a lookup table: rank them only for register-shaped questions."""
    return u.kind != 'register' or bool(REG_QUERY.search(q))


# ------------------------------------------------------------------ identifiers
def section_has_anchor(unit, anchor):
    if unit.kind != 'md-section':
        return False
    section = unit.locator.split('@L', 1)[0].split('~', 1)[0]
    return section == anchor


class Resolver:
    def __init__(self, units):
        self.by_def = collections.defaultdict(list)
        self.by_path = collections.defaultdict(list)
        for u in units:
            for d in u.defines:
                self.by_def[d.lower()].append(u)
            self.by_path[u.path].append(u)
            if u.kind == 'md-section':
                m = re.match(r'#+\s*([A-Z]{1,4}-\d{3})\b', u.text)      # '### SR-005'
                if m:
                    self.by_def[m.group(1).lower()].append(u)

    def resolve(self, special):
        out = []
        for s in special:
            key = s.lower()
            hits = list(self.by_def.get(key, []))
            if not hits and key.startswith('sd_'):
                hits = self.by_def.get('sd2_' + key[3:], [])
            for u in hits[:6]:
                out.append(u)
                if u.kind == 'obs-index':                              # follow to the record
                    m = re.search(r'record: ([^\s#]+)(?:#(\S+))?', u.text)
                    if m:
                        secs = self.by_path.get(m.group(1), [])
                        want = m.group(2)
                        out += ([x for x in secs if want and section_has_anchor(x, want)] or secs[:1])[:1]
        return out


# ------------------------------------------------------------------ ranked index
CLASS_PRIOR = {'physical-record': 1.25, 'computational-research': 1.15, 'ledger': 1.1, 'specification': 1.05,
               'reference-doc': 1.05, 'research-narrative': 1.05, 'readme': 1.0, 'historical-report': 0.9,
               'derived-evidence': 0.95, 'implementation': 0.9, 'tool': 0.85, 'test': 0.75, 'register-model': 0.9,
               'physical-test-guide': 0.85, 'generated': 0.4, 'ci': 0.8, 'agent-instructions': 0.9, 'other': 0.8}
CURRENT_Q = re.compile(r'\b(current|currently|latest|now|status|today)\b', re.I)
CURRENT_H = re.compile(r'\b(current|baseline|status|latest|next)\b', re.I)


class Index:
    def __init__(self, units, rel=None):
        self.units, self.rel = units, rel
        self.by_uid = {u.uid: u for u in units}
        self.res = Resolver(units)
        self.db = sqlite3.connect(':memory:')
        self.db.execute("CREATE VIRTUAL TABLE u USING fts5(uid UNINDEXED, title, ids, body, tokenize=\"unicode61 tokenchars '_'\")")
        self.db.executemany('INSERT INTO u VALUES (?,?,?,?)',
                            [(u.uid, u.title, ' '.join(sum(u.ids.values(), []) + u.defines), u.text) for u in units])
        self.obs = {d: us[0] for d, us in self.res.by_def.items() if d.startswith('obs-') and us}

    def fts(self, q, limit=300):
        special, words = terms(q)
        qt = sorted(set(t for t in toks(' '.join(special + words)) if len(t) > 1))
        if not qt:
            return []
        expr = ' OR '.join('"' + t.replace('"', '') + '"' for t in qt)
        cur = self.db.execute('SELECT uid, bm25(u, 0.0, 4.0, 6.0, 1.0) FROM u WHERE u MATCH ? ORDER BY 2 LIMIT ?', (expr, limit))
        return [(self.by_uid[uid], -s) for uid, s in cur if rankable(self.by_uid[uid], q)]

    def score(self, hits, q):
        cur = bool(CURRENT_Q.search(q))
        out = []
        for u, s in hits:
            if cur and CURRENT_H.search(u.title.split('::')[-1]):
                s *= 1.6
            out.append((s * CLASS_PRIOR.get(u.cls, 1.0), u))
        out.sort(key=lambda x: (-x[0], x[1].uid))
        return [u for _, u in out]

    def follow(self, ref):
        if ref.lower() in self.res.by_def:
            return self.res.by_def[ref.lower()][:1]
        path, _, anchor = ref.partition('#')
        hits = self.res.by_path.get(path, [])
        if anchor and path.endswith('.md'):
            hits = [u for u in hits if section_has_anchor(u, anchor)]
        return hits[:1]

    def expand(self, ranked, q, k=8):
        res = []
        best_by_path = None
        for i, u in enumerate(ranked):
            res.append(u)
            if i < 6 and u.kind == 'md-section':                    # cited repository documents
                for t in re.findall(r'\]\(([^)\s#]+\.md)', u.text)[:4]:
                    tp = posixpath.normpath(posixpath.join(posixpath.dirname(u.path), t))
                    if tp != u.path and tp in self.res.by_path:
                        if best_by_path is None:
                            best_by_path = {}
                            for match, _ in self.fts(q, limit=400):
                                best_by_path.setdefault(match.path, match)
                        res.append(best_by_path.get(tp, self.res.by_path[tp][0]))
            if i < k:
                if self.rel:
                    refs = [ref for relation in self.rel.matching(u) for ref in relation['objects']]
                    for ref in refs[:3]:
                        res += self.follow(ref)
                for o in u.ids.get('observation', [])[:3]:
                    if o.lower() in self.obs:
                        res.append(self.obs[o.lower()])
        return res

    def rank(self, q):
        special, _ = terms(q)
        return self.res.resolve(special) + self.expand(self.score(self.fts(q), q), q)

    def retrieve(self, q, budget):
        return fill(self.rank(q), budget, self.rel)
