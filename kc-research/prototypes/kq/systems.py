"""Competing retrieval prototypes over the shared knowledge units.

A0  current workflow, simulated: keyword grep over files, then read whole files
    (first 2000 lines) in match order until the budget is spent.
A1  repo-native, no persisted index: identifier resolution + section-level
    TF-IDF ranking + status banners. Pure Python, recomputed per query.
A2  structured index: SQLite FTS5 BM25 over units with field weights,
    metadata-aware ranking, identifier resolution, link expansion
    (pre-test record -> later physical record sharing an artifact id;
    cited OBS -> index row) and status banners.
A3  hybrid: A2 + dense embeddings (bge-small, local ONNX) fused with
    reciprocal-rank fusion, plus deterministic directory roll-up units.

No system is given case-specific rules. All share the budget filler.
"""
from __future__ import annotations
import math, re, sqlite3, collections, json, os, posixpath
from pathlib import Path
from .units import Unit, ntok, ID_RX

STOP = set('''a an the of and or to in on for with by from at as is are was were be been being this that these those it its
what which who whom whose when where why how does do did done can could should would will may might must not no yes
than then there their them they we our you your i me my about into over under after before during between without within
currently current established identify explain recover locate determine relevant applicable exactly complete including
investigate status known what's adding new original applies apply must re-validate change if happened first much less many
evidence situations might lead incorrect conclusion repository agent agents
retrieve find list describe show give summarize summarise reconstruct tell'''.split())

def terms(q: str):
    q2 = q.replace('’', "'")
    special = set()
    for k, rx in ID_RX.items():
        if k == 'pr':
            special |= {f'PR #{m}' for m in rx.findall(q2)}
        else:
            special |= set(rx.findall(q2))
    special |= set(re.findall(r'\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b', q2))           # REGISTER_NAMES
    special |= set(re.findall(r'\b[A-Z]{2,}[0-9]*(?:-[A-Z0-9]+)+\b', q2))       # L0-BENCH, L0-GAMEPAD
    special |= set(re.findall(r'\b[a-z_]+\.(?:py|json|md|c)\b', q2))            # file names
    words = [w.lower() for w in re.findall(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*[A-Za-z0-9_]|[A-Za-z0-9]", q2)]
    words = [w.strip('.') for w in words if len(w) >= 3 and w.lower() not in STOP]
    return sorted(special), sorted(set(words))

def toks(text: str):
    t = text.lower()
    base = re.findall(r'0x[0-9a-f]+|[a-z0-9_]+(?:-[a-z0-9_]+)*', t)
    out = []
    for w in base:
        out.append(w)
        if '_' in w or '-' in w: out += [p for p in re.split(r'[_\-]', w) if len(p) > 1]
    return out

BANNERS = {
    'pretest-record': 'STATUS: pre-test record (frozen before the physical trial). A later physical outcome may supersede its status fields.',
    'historical': 'STATUS: historical report. Check the current baseline and later physical records before relying on it.',
}
def banner(u: Unit):
    b = [BANNERS[f] for f in u.flags if f in BANNERS]
    if u.path in ANNOTATIONS: b.append('STATUS (kq lint): ' + ANNOTATIONS[u.path])
    if u.cls == 'generated': b.append('STATUS: generated view; the canonical source is the ledger/model it was generated from.')
    return '\n'.join(b)

REG_QUERY = re.compile(r'\b0x[0-9a-fA-F]{4,}\b|\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b|\bregisters?\b', re.I)
def rankable(u: Unit, q: str):
    """Registers are a lookup table: rank them only for register-shaped questions."""
    return u.kind != 'register' or bool(REG_QUERY.search(q))

ANNOTATIONS = {}   # path -> status note derived from `kq lint` (set by the caller)
def render(u: Unit, with_banner=True):
    b = banner(u) if with_banner else ''
    return f'### {u.uid}  [{u.cls}{" " + u.date if u.date else ""}]\n' + (b + '\n' if b else '') + u.text + '\n'

def fill(ranked, budget, with_banner=True, per_file_cap=None):
    out, used, seen, per = [], 0, set(), collections.Counter()
    for u in ranked:
        if u.uid in seen: continue
        if per_file_cap and per[u.path] >= per_file_cap: continue
        r = render(u, with_banner); t = ntok(r)
        if used + t > budget: continue
        out.append((u, r, t)); used += t; seen.add(u.uid); per[u.path] += 1
        if budget - used < 60: break
    return out, used

# ------------------------------------------------------------------ A0
class A0Grep:
    name = 'A0-grep-whole-files'
    def __init__(self, root: Path, files):
        self.root = root; self.texts = {}
        for f in files:
            try: self.texts[f] = (root / f).read_text(encoding='utf-8')
            except Exception: pass
        self.low = {f: t.lower() for f, t in self.texts.items()}
    def retrieve(self, q, budget):
        special, words = terms(q)
        keys = [s.lower() for s in special] + words
        df = {k: sum(1 for t in self.low.values() if k in t) for k in keys}
        n = len(self.low)
        scores = {}
        for f, t in self.low.items():
            s = sum(math.log(n / (1 + df[k])) for k in keys if df[k] and k in t)
            if s > 0: scores[f] = s
        ranked = sorted(scores, key=lambda f: (-scores[f], f))
        out, used = [], 0
        for f in ranked:
            text = '\n'.join(self.texts[f].split('\n')[:2000])       # Read tool default
            t = ntok(text) + 10
            if used + t > budget:
                if budget - used > 400:                               # partial read of the top of the file
                    lines, acc = [], 0
                    for ln in text.split('\n'):
                        acc += ntok(ln) + 1
                        if used + acc > budget - 20: break
                        lines.append(ln)
                    text = '\n'.join(lines); t = ntok(text) + 10
                    u = Unit(f'{f}#head', f, 'head', 'file', f, text).finalize()
                    out.append((u, f'### {f}\n{text}\n', t)); used += t
                break
            u = Unit(f'{f}#file', f, 'file', 'file', f, text)
            u.finalize()
            out.append((u, f'### {f}\n{text}\n', t)); used += t
        return out, used

# ------------------------------------------------------------------ shared ID resolution
class Resolver:
    def __init__(self, units):
        self.by_def = collections.defaultdict(list)
        self.by_path = collections.defaultdict(list)
        for u in units:
            for d in u.defines: self.by_def[d.lower()].append(u)
            self.by_path[u.path].append(u)
        # md headings that look like an ID definition (e.g. '### SR-005')
        for u in units:
            if u.kind == 'md-section':
                m = re.match(r'#+\s*([A-Z]{1,4}-\d{3})\b', u.text)
                if m: self.by_def[m.group(1).lower()].append(u)
    def resolve(self, special):
        out = []
        for s in special:
            key = s.lower()
            hits = self.by_def.get(key, [])
            if not hits and key.startswith('0x'):
                hits = self.by_def.get(key, [])
            if not hits and re.fullmatch(r'[a-z0-9_]+', key):          # register by name prefix variants
                hits = [u for k in (key, 'sd2_' + key.split('sd_')[-1] if key.startswith('sd_') else key)
                        for u in self.by_def.get(k, [])]
            for u in hits[:6]:
                out.append(u)
                if u.kind == 'obs-index':                              # follow to the record's first section
                    m = re.search(r'record: ([^\s#]+)(?:#(\S+))?', u.text)
                    if m:
                        secs = self.by_path.get(m.group(1), [])
                        want = m.group(2)
                        pick = [x for x in secs if want and x.locator.startswith(want)] or secs[:1]
                        out += pick[:1]
        return out

# ------------------------------------------------------------------ A1
class A1Sections:
    name = 'A1-sections+ids'
    def __init__(self, units):
        self.units = [u for u in units if u.cls != 'generated']   # canonical over generated duplicates
        self.res = Resolver(units)
        self.tf = []; df = collections.Counter()
        for u in self.units:
            c = collections.Counter(toks(u.title + ' ' + u.text)); self.tf.append(c); df.update(c.keys())
        self.df = df; self.N = len(self.units)
    def rank(self, q):
        special, words = terms(q)
        qt = set(toks(' '.join(special + words)))
        idf = {t: math.log(self.N / (1 + self.df.get(t, 0))) for t in qt if self.df.get(t)}
        sc = []
        for u, c in zip(self.units, self.tf):
            if not rankable(u, q): continue
            s = sum(w * (1 + math.log(c[t])) for t, w in idf.items() if c.get(t))
            if s: sc.append((s / math.sqrt(1 + u.tokens / 200), u))
        sc.sort(key=lambda x: (-x[0], x[1].uid))
        return self.res.resolve(special) + [u for _, u in sc]
    def retrieve(self, q, budget):
        return fill(self.rank(q), budget, with_banner=True, per_file_cap=None)

# ------------------------------------------------------------------ A2
CLASS_PRIOR = {'physical-record': 1.25, 'computational-research': 1.15, 'ledger': 1.1, 'specification': 1.05,
               'reference-doc': 1.05, 'research-narrative': 1.05, 'readme': 1.0, 'historical-report': 0.9,
               'derived-evidence': 0.95, 'implementation': 0.9, 'tool': 0.85, 'test': 0.75, 'register-model': 0.9,
               'physical-test-guide': 0.85, 'generated': 0.4, 'ci': 0.8, 'agent-instructions': 0.9, 'other': 0.8}

class A2Index:
    name = 'A2-fts5+links'
    def __init__(self, units, db=':memory:'):
        self.units = units; self.by_uid = {u.uid: u for u in units}
        self.res = Resolver(units)
        self.db = sqlite3.connect(db)
        self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS u USING fts5(uid UNINDEXED, title, ids, body, "
                        "tokenize=\"unicode61 tokenchars '_'\")")
        rows = []
        for u in units:
            idtext = ' '.join(sum(u.ids.values(), [])) + ' ' + ' '.join(u.defines)
            rows.append((u.uid, u.title, idtext, u.text))
        self.db.executemany('INSERT INTO u VALUES (?,?,?,?)', rows); self.db.commit()
        # artifact-id links: pretest records -> physical records sharing an artifact identifier
        art = collections.defaultdict(set)
        for u in units:
            if u.cls == 'physical-record':
                for a in u.ids.get('artifact', []): art[a].add(u.uid)
        self.later = {}
        for u in units:
            if 'pretest-record' in u.flags:
                linked = set()
                for a in u.ids.get('artifact', []): linked |= art.get(a, set())
                self.later[u.uid] = sorted(linked)
        self.obs = {d: us[0] for d, us in self.res.by_def.items() if d.startswith('obs-') and us}
    def fts(self, q, limit=300):
        special, words = terms(q)
        qtoks = sorted(set(t for t in toks(' '.join(special + words)) if len(t) > 1))
        if not qtoks: return []
        expr = ' OR '.join('"' + t.replace('"', '') + '"' for t in qtoks)
        cur = self.db.execute('SELECT uid, bm25(u, 0.0, 4.0, 6.0, 1.0) AS s FROM u WHERE u MATCH ? ORDER BY s LIMIT ?',
                              (expr, limit))
        hits = [(self.by_uid[uid], -s) for uid, s in cur if rankable(self.by_uid[uid], q)]
        return hits[:limit]
    CURRENT_Q = re.compile(r'\b(current|currently|latest|now|status|today)\b', re.I)
    CURRENT_H = re.compile(r'\b(current|baseline|status|latest|next)\b', re.I)
    def score(self, hits, q=''):
        out = []; cur = bool(self.CURRENT_Q.search(q))
        for u, s in hits:
            if cur and self.CURRENT_H.search(u.title.split('::')[-1]): s *= 1.6
            s *= CLASS_PRIOR.get(u.cls, 1.0)
            if u.date >= '2026-12-01': s *= 1.1                     # newer project phase
            out.append((s, u))
        out.sort(key=lambda x: (-x[0], x[1].uid))
        return [u for _, u in out]
    def best_in(self, path, q):
        hits = [u for u, _ in self.fts(q, limit=400) if u.path == path]
        return hits[0] if hits else (self.res.by_path.get(path) or [None])[0]
    def expand(self, ranked, k=8, q=''):
        res = []
        for i, u in enumerate(ranked):
            res.append(u)
            if i < 6 and q and u.kind == 'md-section':          # follow cited repository documents
                for t in re.findall(r'\]\(([^)\s#]+\.md)', u.text)[:4]:
                    if t.startswith('http'): continue
                    tp = posixpath.normpath(posixpath.join(posixpath.dirname(u.path), t))
                    if tp != u.path and tp in self.res.by_path:
                        b = self.best_in(tp, q)
                        if b: res.append(b)
            if i < k:
                for lu in self.later.get(u.uid, [])[:2]: res.append(self.by_uid[lu])
                for o in u.ids.get('observation', [])[:3]:
                    if o.lower() in self.obs: res.append(self.obs[o.lower()])
        return res
    def rank(self, q):
        special, _ = terms(q)
        return self.res.resolve(special) + self.expand(self.score(self.fts(q), q), q=q)
    def retrieve(self, q, budget):
        return fill(self.rank(q), budget, with_banner=True, per_file_cap=4)

# ------------------------------------------------------------------ A3
def rollup_units(units):
    """Deterministic directory roll-ups (no LLM text): files, first heading, dates, flags."""
    by_dir = collections.defaultdict(list)
    for u in units:
        if u.kind in ('md-section', 'json-outline') and (u.locator.endswith('@L1') or u.locator == '$'):
            by_dir[posixpath.dirname(u.path) or '.'].append(u)
    out = []
    for d, us in sorted(by_dir.items()):
        lines = [f'Directory {d}: {len(us)} documents']
        for u in sorted(us, key=lambda x: x.path):
            first = u.text.split('\n')
            summ = next((l for l in first[1:] if l.strip() and not l.startswith(('#', '|', '!'))), '')[:160]
            fl = ','.join(f for f in u.flags if not f.startswith('labels'))
            lines.append(f'- {u.path} [{u.cls}{" " + u.date if u.date else ""}{" " + fl if fl else ""}] {first[0][:80]} — {summ}')
        out.append(Unit(f'{d}/#rollup', d, 'rollup', 'rollup', f'roll-up {d}', '\n'.join(lines)[:6000]).finalize())
    return out

class A3Hybrid(A2Index):
    name = 'A3-hybrid-dense+rollup'
    def __init__(self, units, emb_cache, model='BAAI/bge-small-en-v1.5'):
        import numpy as np
        ups = rollup_units(units)
        super().__init__(units + ups)
        self.np = np
        from fastembed import TextEmbedding
        self.model = TextEmbedding(model)
        uids = [u.uid for u in self.units]
        if emb_cache and os.path.exists(emb_cache):
            z = np.load(emb_cache, allow_pickle=True)
            cached = dict(zip(z['uids'], z['vecs']))
        else: cached = {}
        missing = [u for u in self.units if u.uid not in cached]
        if missing:
            texts = [(u.title + '\n' + u.text)[:2000] for u in missing]
            for u, v in zip(missing, self.model.embed(texts, batch_size=64)): cached[u.uid] = v
            if emb_cache: np.savez(emb_cache, uids=np.array(list(cached)), vecs=np.array(list(cached.values())))
        self.M = np.array([cached[x] for x in uids], dtype='float32')
        self.M /= np.linalg.norm(self.M, axis=1, keepdims=True) + 1e-9
    def dense(self, q, limit=300):
        v = self.np.array(list(self.model.query_embed([q]))[0], dtype='float32'); v /= self.np.linalg.norm(v)
        s = self.M @ v; idx = self.np.argsort(-s)[:limit * 2]
        return [self.units[i] for i in idx if rankable(self.units[i], q)][:limit]
    def rank(self, q):
        special, _ = terms(q)
        lex = self.score(self.fts(q), q); den = self.dense(q)
        rrf = collections.defaultdict(float)
        for lst in (lex, den):
            for r, u in enumerate(lst): rrf[u.uid] += 1 / (60 + r)
        fused = sorted(rrf, key=lambda x: (-rrf[x], x))
        return self.res.resolve(special) + self.expand([self.by_uid[x] for x in fused], q=q)

class DenseOnly(A3Hybrid):
    name = 'X-dense-only'
    def rank(self, q):
        return self.dense(q)
