"""Deterministic repository -> knowledge-unit extraction.

A unit is the smallest retrievable piece: a Markdown section, one ledger record,
one dependency-spec component, one register, one Python/C definition, or an
outline of a large JSON document. Every unit keeps its exact source path and a
locator so an agent can open the primary evidence.

Nothing here is written back to the repository. Units are rebuilt from the
files Git tracks (plus untracked, non-ignored files), so the index is
reproducible and never a source of truth.
"""
from __future__ import annotations
import ast, json, posixpath, re, subprocess
from dataclasses import dataclass, field, asdict
from pathlib import Path

try:
    import tiktoken
    _ENC = tiktoken.get_encoding('cl100k_base')
    def ntok(s: str) -> int: return len(_ENC.encode(s, disallowed_special=()))
except Exception:  # portable fallback
    def ntok(s: str) -> int: return max(1, len(s) // 4)

# ---------------------------------------------------------------- identifiers
ID_RX = {
    'observation': re.compile(r'\bOBS-\d{3}\b'),
    'finding': re.compile(r'\b(?!OBS-|SR-|MR-|REL-)[A-Z]{2,7}-\d{3}\b'),
    'contradiction': re.compile(r'\bC-[A-Z0-9]+(?:-[A-Z0-9]+)*\b'),
    'safety': re.compile(r'\bSR-\d{3}\b'),
    'measurement': re.compile(r'\bMR-\d{3}\b'),
    'pr': re.compile(r'PR #(\d+)'),
    'address': re.compile(r'\b0x[0-9a-fA-F]{8}\b'),
}
DATE_RX = re.compile(r'(20\d\d-\d\d-\d\d)')

# path -> navigation hint (first match wins). These are guesses from the file
# path only: they say where a document sits, not what its evidence status is.
# Output always labels them as hints; read the record before relying on it.
PATH_CLASSES = [
    ('agent-instructions', r'(^|/)(AGENTS|CLAUDE)\.md$'),
    ('physical-record', r'^baremetal/physical/|^research/adb/evidence/|physical-validation-record|^evidence/observations'),
    ('ledger', r'^evidence/(findings|contradictions|predictions|sources|files|artifacts|observations|relations)\.json$'),
    ('generated', r'^registers/generated/|^evidence/(findings|catalogue)\.md$'),
    ('register-model', r'^registers/'),
    ('specification', r'^specifications/'),
    ('derived-evidence', r'^evidence/|^comparisons/'),
    ('computational-research', r'^research/adb/computational/'),
    ('research-narrative', r'^research/'),
    ('physical-test-guide', r'PHYSICAL-TEST-GUIDE|V3-STEP-BY-STEP|approval-request'),
    ('historical-report', r'^reports/'),
    ('reference-doc', r'^docs/'),
    ('test', r'^tests/|/tests/'),
    ('ci', r'^\.github/'),
    ('implementation', r'\.(c|h|S|dts|dtsi|patch|config)$|^linux/|^baremetal/|^device/'),
    ('tool', r'\.py$'),
    ('readme', r'README\.md$'),
    ('other', r'.'),
]
def path_class(p: str) -> str:
    return next(c for c, rx in PATH_CLASSES if re.search(rx, p))

# Status signals detected from text. Hints for the reader, never truth; the
# authoritative links are in evidence/relations.json.
PRETEST_RX = re.compile(r'"(?:physical_status|physical_validation|physical_execution|status)"\s*:\s*"(?:Pending[^"]*|not run[^"]*)"', re.I)
HIST_RX = re.compile(r'^\s*Historical (?:report|handoff|record)', re.I | re.M)
LABEL_RX = re.compile(r'\*\*(physical|source|executed|synthetic|assumption|fitted|hypothetical|model-supported|source-supported|physically demonstrated|unresolved|contradicted)\*\*', re.I)

@dataclass
class Unit:
    uid: str            # stable: path#locator
    path: str
    locator: str
    kind: str           # md-section | ledger-record | spec-component | register | code | json-key | json-outline | obs-index | text
    title: str
    text: str
    tokens: int = 0
    cls: str = ''       # path-inferred navigation hint, never an evidence class
    date: str = ''
    ids: dict = field(default_factory=dict)
    flags: list = field(default_factory=list)
    defines: list = field(default_factory=list)   # identifiers this unit is the definition of

    def finalize(self):
        self.tokens = ntok(self.text)
        self.cls = self.cls or path_class(self.path)
        m = DATE_RX.search(self.path) or DATE_RX.search(self.text[:400])
        self.date = self.date or (m.group(1) if m else '')
        ids = {}
        for k, rx in ID_RX.items():
            found = sorted(set(rx.findall(self.text)))
            if k == 'address': found = sorted({x.lower() for x in found})
            if found: ids[k] = found[:60]
        self.ids = ids
        if PRETEST_RX.search(self.text): self.flags.append('pretest-record')
        if HIST_RX.search(self.text[:600]): self.flags.append('historical')
        labs = sorted({m.lower() for m in LABEL_RX.findall(self.text)})
        if labs: self.flags.append('labels:' + ','.join(labs))
        return self

# ---------------------------------------------------------------- chunkers
MAX_UNIT = 1400   # tokens; larger sections are split by paragraph

def slug(h: str) -> str:
    s = re.sub(r'[^\w\- ]', '', h.strip().lower()).replace(' ', '-')
    return s

def md_units(path: str, text: str):
    lines = text.split('\n')
    heads = [(i, len(m.group(1)), m.group(2)) for i, l in enumerate(lines)
             for m in [re.match(r'^(#{1,4})\s+(.*)$', l)] if m]
    if not heads or heads[0][0] != 0: heads = [(0, 1, Path(path).name)] + heads
    out, stack = [], []
    for j, (i, lvl, h) in enumerate(heads):
        end = heads[j + 1][0] if j + 1 < len(heads) else len(lines)
        stack = [x for x in stack if x[0] < lvl] + [(lvl, h)]
        body = '\n'.join(lines[i:end]).strip()
        if not body: continue
        title = ' > '.join(x[1] for x in stack)
        anchor = slug(h)
        pieces = [body]
        if ntok(body) > MAX_UNIT:
            pieces, cur = [], ''
            for para in re.split(r'\n\s*\n', body):
                if cur and ntok(cur) + ntok(para) > MAX_UNIT * 0.7:
                    pieces.append(cur); cur = ''
                cur = (cur + '\n\n' + para) if cur else para
            if cur: pieces.append(cur)
            split = []
            for piece in pieces:        # tables have no blank lines: fall back to lines
                if ntok(piece) <= MAX_UNIT: split.append(piece); continue
                cur = ''
                for ln in piece.split('\n'):
                    if cur and ntok(cur) + ntok(ln) > MAX_UNIT * 0.7:
                        split.append(cur); cur = ''
                    cur = (cur + '\n' + ln) if cur else ln
                if cur: split.append(cur)
            pieces = split
        for k, piece in enumerate(pieces):
            loc = f'{anchor}' + (f'~{k+1}' if len(pieces) > 1 else '') + f'@L{i+1}'
            out.append(Unit(f'{path}#{loc}', path, loc, 'md-section', f'{path} :: {title}', piece))
    return out

def _compact(v, limit=2500):
    s = json.dumps(v, ensure_ascii=False, separators=(',', ':'))
    return s if len(s) <= limit else s[:limit] + f'... [truncated; {len(s)} chars]'

def outline(v, depth=0, maxdepth=2, key='$'):
    """Shape-and-size outline of a JSON value, with short scalar leaves."""
    pad = '  ' * depth
    s = len(json.dumps(v, ensure_ascii=False))
    if isinstance(v, dict):
        r = [f'{pad}{key}: object, {len(v)} keys, {s} bytes']
        if depth < maxdepth:
            for k, x in list(v.items())[:40]: r += outline(x, depth + 1, maxdepth, k)
            if len(v) > 40: r.append(f'{pad}  ... {len(v) - 40} more keys')
        return r
    if isinstance(v, list):
        r = [f'{pad}{key}: array[{len(v)}], {s} bytes']
        if v and depth < maxdepth: r += outline(v[0], depth + 1, maxdepth, '[0]')
        return r
    sv = json.dumps(v, ensure_ascii=False)
    return [f'{pad}{key}: {sv if len(sv) < 160 else sv[:160] + "..."}']

LEDGER_TITLES = {'findings': 'claim', 'contradictions': 'issue', 'predictions': 'question',
                 'observations': 'result', 'sources': 'scope'}

def json_units(path: str, text: str):
    try: data = json.loads(text)
    except Exception: return [Unit(f'{path}#raw', path, 'raw', 'text', path, text[:6000])]
    out = []
    stem = Path(path).stem
    if isinstance(data, list) and data and isinstance(data[0], dict) and 'id' in data[0]:
        for i, rec in enumerate(data):
            rid = str(rec.get('id', i))
            head = rec.get(LEDGER_TITLES.get(stem, 'claim'), '') or ''
            u = Unit(f'{path}#{rid}', path, rid, 'ledger-record', f'{path} :: {rid} :: {str(head)[:90]}',
                     f'{rid}\n' + _compact(rec, 6000))
            u.defines = [rid]
            out.append(u)
        return out
    if path.endswith('research-validation-dependencies.json') and isinstance(data, dict):
        for name, comp in data.get('components', {}).items():
            u = Unit(f'{path}#component:{name}', path, f'component:{name}', 'spec-component',
                     f'{path} :: component {name}', f'component {name}\n' + _compact(comp, 8000))
            u.defines = [f'component:{name}']
            out.append(u)
        rest = {k: v for k, v in data.items() if k != 'components'}
        out.append(Unit(f'{path}#meta', path, 'meta', 'json-key', f'{path} :: workflow metadata', _compact(rest, 8000)))
        return out
    if isinstance(data, dict):
        small, big = {}, []
        for k, v in data.items():
            s = json.dumps(v, ensure_ascii=False)
            (small.__setitem__(k, v) if len(s) < 5000 else big.append((k, v, len(s))))
        out.append(Unit(f'{path}#$', path, '$', 'json-outline', f'{path} :: outline + small fields',
                        '\n'.join(outline(data, maxdepth=1)) + '\n--- small fields ---\n' + _compact(small, 5000)))
        for k, v, s in big:
            body = _compact(v, 5000) if s < 20000 else '\n'.join(outline(v, maxdepth=2, key=k))
            kind = 'json-key' if s < 20000 else 'json-outline'
            out.append(Unit(f'{path}#{k}', path, k, kind, f'{path} :: {k} ({s} bytes)', body))
        return out
    return [Unit(f'{path}#$', path, '$', 'json-outline', path, '\n'.join(outline(data, maxdepth=2)))]

def register_units(path: str, text: str):
    m = json.loads(text); out = []
    for b in m['blocks']:
        for r in b['registers']:
            addr = (b['base'] or 0) + r['offset']
            fields = '; '.join(f"{f['name']}={hex(f['mask']) if isinstance(f.get('mask'), int) else f.get('bits', '')}"
                               for f in r['fields'][:24])
            body = (f"register {r['name']} block {b['id']} base {hex(b['base'])} offset {hex(r['offset'])} "
                    f"address 0x{addr:08x} confidence {r['confidence']} scope {r['scope']} "
                    f"hardware_validated {r.get('hardware_validated')}\nfields: {fields}\n"
                    f"evidence: {_compact(r['evidence'], 400)}")
            u = Unit(f'{path}#{r["name"]}@{addr:08x}', path, f'{r["name"]}', 'register',
                     f'register {r["name"]} @0x{addr:08x}', body)
            u.defines = [r['name'], f'0x{addr:08x}']
            out.append(u)
    return out

def py_units(path: str, text: str):
    try: tree = ast.parse(text)
    except Exception: return [Unit(f'{path}#raw', path, 'raw', 'code', path, text[:4000])]
    lines = text.split('\n'); out = []
    doc = ast.get_docstring(tree) or ''
    header = '\n'.join(lines[:min(len(lines), 25)])
    out.append(Unit(f'{path}#module', path, 'module', 'code', f'{path} :: module', (doc + '\n' + header)[:4000]))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            seg = '\n'.join(lines[node.lineno - 1: (node.end_lineno or node.lineno)])
            if ntok(seg) > MAX_UNIT: seg = seg[:MAX_UNIT * 3] + '\n# ... [truncated]'
            u = Unit(f'{path}#{node.name}@L{node.lineno}', path, f'{node.name}@L{node.lineno}', 'code',
                     f'{path} :: {node.name}', seg)
            u.defines = [node.name]
            out.append(u)
    return out

C_FN = re.compile(r'^[A-Za-z_][\w \*]*\b(\w+)\s*\([^;{]*\)\s*\{', re.M)
def c_units(path: str, text: str):
    out = []; starts = [(m.start(), m.group(1)) for m in C_FN.finditer(text)]
    if not starts: return [Unit(f'{path}#file', path, 'file', 'code', path, text[:5000])]
    out.append(Unit(f'{path}#prelude', path, 'prelude', 'code', f'{path} :: prelude', text[:starts[0][0]][:5000]))
    for j, (s, name) in enumerate(starts):
        e = starts[j + 1][0] if j + 1 < len(starts) else len(text)
        seg = text[s:e]
        if ntok(seg) > MAX_UNIT: seg = seg[:MAX_UNIT * 3] + '\n/* ... [truncated] */'
        line = text.count('\n', 0, s) + 1
        u = Unit(f'{path}#{name}@L{line}', path, f'{name}@L{line}', 'code', f'{path} :: {name}()', seg)
        u.defines = [name]; out.append(u)
    return out

def obs_index_units(root: Path):
    """One lookup unit per row of the human OBS index table, pointing at its record."""
    p = 'evidence/observations/README.md'; out = []
    for line in (root / p).read_text(encoding='utf-8').split('\n'):
        m = re.match(r'\|\s*\[(OBS-\d{3})\]\(([^)]+)\)\s*\|\s*([\d-]+)\s*\|\s*(.*)\|\s*$', line)
        if m:
            oid, link, date, summ = m.groups()
            target = posixpath.normpath(posixpath.join(posixpath.dirname(p), link.split('#')[0]))
            u = Unit(f'{p}#{oid}', p, oid, 'obs-index', f'{oid} ({date}) index row',
                     f'{oid} {date} {summ.strip()}\nrecord: {target}{"#" + link.split("#")[1] if "#" in link else ""}',
                     cls='physical-record', date=date)
            u.defines = [oid]; out.append(u)
    return out

def indexed_files(root):
    """Tracked files plus untracked files that .gitignore does not exclude."""
    out = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
                         capture_output=True, text=True, check=True).stdout
    return sorted(set(f for f in out.split('\0') if f))

SKIP_EXT = re.compile(r'\.(png|jpg|jpeg|gif|bin|img|zip|gz|ttf|pdf|ico)$', re.I)
def iter_units(root: Path, files=None):
    root = Path(root)
    if files is None:
        files = indexed_files(root)
    for f in files:
        if not f or SKIP_EXT.search(f): continue
        p = root / f
        if not p.is_file(): continue
        try: text = p.read_text(encoding='utf-8')
        except Exception: continue
        if f == 'registers/canonical/hardware.json': us = register_units(f, text)
        elif f.endswith('.md'): us = md_units(f, text)
        elif f.endswith('.json'): us = json_units(f, text) if len(text) < 12_000_000 else []
        elif f.endswith('.py'): us = py_units(f, text)
        elif re.search(r'\.(c|h)$', f): us = c_units(f, text)
        else:
            us = [Unit(f'{f}#file', f, 'file', 'text', f, text[:8000])]
        for u in us: yield u.finalize()
    for u in obs_index_units(root): yield u.finalize()

def build_units(root):
    return list(iter_units(Path(root)))

def save(units, path):
    with open(path, 'w', encoding='utf-8') as fh:
        for u in units: fh.write(json.dumps(asdict(u), ensure_ascii=False) + '\n')

def load(path):
    return [Unit(**json.loads(l)) for l in open(path, encoding='utf-8')]
