"""Content-addressed, versioned cache for expensive relocation experiments.

An entry is admitted only when its complete input manifest equals the manifest
computed for the requested experiment now. The manifest binds the cache schema,
evidence/checkpoint/trace/reference formats, the release and its pinned
expanded-image SHA-256, the complete scenario definition (including stopping
boundary and block budget), the startup-evidence file the predecessor
identity comes from, the source-pin specifications, the dependency versions,
the declared hypotheses and a fingerprint of the implementation source files
(the static import closure of the experiment entry module under ``tools/``,
hashed by content, so an uncommitted edit changes the key). Documentation is
not part of the fingerprint.

Admission checks, in order: parseable JSON, cache schema, key, manifest
equality, result digest, result structure. A content digest detects
corruption and accidental edits; it is not authentication against someone
able to rewrite both the result and its digest.

Legacy entries named ``RELEASE__SCENARIO.json`` (format 1 caches) carry no
identity and are never read. Writes go through a temporary file and an atomic
rename, so an interrupted run leaves no partial entry under a valid name.
"""
import ast
from collections import Counter
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform

SCHEMA = 2
TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def import_closure(entry, root=TOOLS):
    """Tool modules reachable by static imports from ``entry`` (top-level and function-level imports)."""
    seen, todo = set(), [entry]
    while todo:
        name = todo.pop()
        path = root / f'{name}.py'
        if name in seen or not path.exists():
            continue
        seen.add(name)
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Import):
                todo.extend(alias.name.split('.')[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                todo.append(node.module.split('.')[0])
    return sorted(seen)


def implementation_fingerprint(entry='uboot_relocation', root=TOOLS):
    files = {f'{name}.py': sha256((root / f'{name}.py').read_bytes()) for name in import_closure(entry, root)}
    return dict(entry=entry, files=files, sha256=sha256(canonical(files)))


def file_sha256(path):
    path = Path(path)
    return sha256(path.read_bytes()) if path.exists() else None


def dependencies():
    return dict(python=platform.python_version(), **{name: version(name) for name in ('capstone', 'unicorn')})


class Cache:
    """``mode``: 'off' (no reads or writes), 'write' (fresh execution, store results) or 'resume' (admit
    valid entries, recompute the rest)."""

    def __init__(self, directory, mode='off'):
        if mode not in ('off', 'write', 'resume'):
            raise ValueError(f'unknown cache mode {mode}')
        if mode != 'off' and directory is None:
            raise ValueError('a cache mode other than off needs a directory')
        self.directory = Path(directory) if directory is not None else None
        self.mode = mode
        self.stats = Counter()
        self.rejections = []

    def path(self, key):
        return self.directory / f'{key}.json'

    @staticmethod
    def key(manifest):
        return sha256(canonical(manifest))

    def _reject(self, reason, path):
        self.stats['rejected-' + reason] += 1
        self.rejections.append([path.name, reason])
        return None

    def load(self, manifest, validate_result=None):
        """Return a validated cached result, or None (counted as a miss or a specific rejection)."""
        if self.mode != 'resume':
            self.stats['not-read'] += 1
            return None
        key = self.key(manifest)
        path = self.path(key)
        legacy = self.directory / f"{manifest['release']}__{manifest['scenario']['name']}.json"
        if legacy.exists():
            self._reject('legacy-unidentified', legacy)
        if not path.exists():
            self.stats['miss'] += 1
            return None
        try:
            entry = json.loads(path.read_bytes())
        except (ValueError, UnicodeDecodeError):
            return self._reject('corrupt-or-truncated', path)
        if not isinstance(entry, dict) or entry.get('cache_schema') != SCHEMA:
            return self._reject('incompatible-schema', path)
        if entry.get('key') != key or entry.get('manifest') != manifest:
            return self._reject('identity-mismatch', path)
        result = entry.get('result')
        if entry.get('result_sha256') != sha256(canonical(result)):
            return self._reject('result-digest-mismatch', path)
        if not isinstance(result, dict) or not {'scenario', 'terminal', 'classification'} <= set(result) or \
                (validate_result is not None and not validate_result(result)):
            return self._reject('result-structure', path)
        self.stats['hit'] += 1
        return result

    def store(self, manifest, result, provenance=None):
        if self.mode == 'off':
            return
        key = self.key(manifest)
        self.directory.mkdir(parents=True, exist_ok=True)
        entry = dict(cache_schema=SCHEMA, key=key, manifest=manifest, result_sha256=sha256(canonical(result)),
                     provenance=provenance or {}, result=result)
        path = self.path(key)
        tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
        tmp.write_bytes(canonical(entry))
        tmp.replace(path)
        self.stats['stored'] += 1

    def report(self):
        return dict(mode=self.mode, directory=str(self.directory) if self.directory else None,
                    stats=dict(sorted(self.stats.items())), rejections=self.rejections)
