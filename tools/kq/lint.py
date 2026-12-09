"""Knowledge-consistency checks. Read-only; needs no index.

Used by `kq lint` and by `tools/research.py validate`. Checks are relation-based
(evidence/relations.json, the ledgers and the files themselves), never guesses
from dates.

  errors    broken relative Markdown links or #anchors in checkout Markdown files
  warnings  a pre-test record whose physical status is still pending but has no
            has-outcome or superseded-by relation; an observation record that no
            finding cites
  info      tracked paths no validation-dependency component claims (kq lint only)

The observation index/ledger coverage, observation evidence and relation targets
are errors in tools/validate_observations.py, which `kq lint --ledgers` also runs.
"""
from __future__ import annotations

import fnmatch
import json
import posixpath
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from validate_observations import heading_slugs  # noqa: E402

LINK_RX = re.compile(r'\]\(([^)\s]+)\)')
FENCE_RX = re.compile(r'```.*?```', re.S)
PENDING_RX = re.compile(r'"(?:physical_status|physical_validation|physical_execution)"\s*:\s*"(?:pending|not run)[^"]*"', re.I)


def git_files(root, *patterns, include_untracked=False):
    """Checkout files matching patterns, or None when root is not a Git checkout."""
    args = ['git', '-C', str(root), 'ls-files', '-z', '--cached']
    if include_untracked:
        args += ['--others', '--exclude-standard']
    r = subprocess.run([*args, '--', *patterns], capture_output=True, text=True)
    if r.returncode or not (root / '.git').exists():
        return None
    return sorted({f for f in r.stdout.split('\0') if f and (root / f).is_file()})


def item(check, where, message):
    return dict(check=check, where=where, message=message)


def link_errors(root):
    errors, slugs = [], {}
    for f in git_files(root, '*.md', include_untracked=True) or []:   # partial copies (tests) are not checked
        text = FENCE_RX.sub('', (root / f).read_text(encoding='utf-8'))
        for link in LINK_RX.findall(text):
            if re.match(r'[a-z][a-z0-9+.-]*:', link, re.I):
                continue
            path, _, anchor = link.partition('#')
            target = posixpath.normpath(posixpath.join(posixpath.dirname(f), path)) if path else f
            if not (root / target).exists():
                errors.append(item('broken-link', f, f'{link}: {target} does not exist'))
            elif anchor and target.endswith('.md'):
                if target not in slugs:
                    slugs[target] = heading_slugs((root / target).read_text(encoding='utf-8'))
                if anchor not in slugs[target]:
                    errors.append(item('broken-anchor', f, f'{link}: no heading #{anchor} in {target}'))
    return errors


def load(root, rel):
    return json.loads((root / rel).read_text(encoding='utf-8'))


def pretest_warnings(root):
    linked = {r['subject'].partition('#')[0] for r in load(root, 'evidence/relations.json')
              if r['relation'] in ('has-outcome', 'superseded-by')}
    out = []
    files = git_files(root, '*.json', include_untracked=True)
    if files is None:
        files = sorted(p.relative_to(root).as_posix() for p in root.rglob('*.json') if '.git' not in p.parts)
    for f in files:
        if f in linked or (root / f).stat().st_size > 2_000_000:
            continue
        m = PENDING_RX.search((root / f).read_text(encoding='utf-8', errors='replace'))
        if m:
            out.append(item('pretest-without-outcome', f, f'{m.group(0)[:80]} and no has-outcome or superseded-by '
                            'relation in evidence/relations.json; add one once the physical test is recorded'))
    return out


def uncited_observation_warnings(root):
    cited = {e.get('observation') for f in load(root, 'evidence/findings.json') for e in f.get('evidence', [])}
    cited |= {x for r in load(root, 'evidence/relations.json') for x in r['objects']}
    return [item('uncited-observation', 'evidence/observations.json', f'{o["id"]} is cited by no finding or relation')
            for o in load(root, 'evidence/observations.json') if o['id'] not in cited]


def unclaimed_info(root):
    spec = load(root, 'specifications/research-validation-dependencies.json')
    globs = [g for c in spec['components'].values() for g in c.get('paths') or []]
    symbol_files = {f for c in spec['components'].values() for f in c.get('symbols') or {}}
    uncl = [f for f in git_files(root) or [] if f not in symbol_files and not any(fnmatch.fnmatch(f, g) for g in globs)]
    return [item('unclaimed-paths', 'specifications/research-validation-dependencies.json',
                 f'{len(uncl)} tracked paths claimed by no component (validate_research escalates them to full): '
                 + ', '.join(uncl[:8]))] if uncl else []


def check(root, ledgers=False, info=False):
    """Return dict(errors, warnings, info) of issue dicts."""
    root = Path(root)
    errors = link_errors(root)
    if ledgers:
        from validate_observations import validate
        errors += [item('ledger', 'evidence/', e) for e in validate(root)]
    warnings = pretest_warnings(root) + uncited_observation_warnings(root)
    return dict(errors=errors, warnings=warnings, info=unclaimed_info(root) if info else [])
