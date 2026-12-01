#!/usr/bin/env python3
"""Tiered, dependency-aware validation for ATM7039S research (see docs/research-validation-workflow.md).

Levels (each prints its plan with ``--dry-run`` before anything runs):

  quick                      firmware-free unit tests, compile check, ledger and generated-product checks,
                             committed-evidence integrity. Never opens firmware.
  targeted --component C     the tests and experiments of the named components (and their downstream ones),
                             or an explicit experiment selection (--release/--scenario/--group/--through ...).
  smoke                      quick + four representative firmware experiments compared with committed evidence.
  affected --base REV        components changed since REV (symbol-level for the large executor modules); an
                             unclaimed change selects full verification.
  full                       every test with all inputs, all 51 relocation experiments executed afresh into a
                             resumable validation campaign (never the experiment cache), byte-for-byte evidence
                             reassembly, the startup check, and the historical obligations (listed with their
                             commands; they need loader windows and sources and are run separately).

Experiments are compared with committed evidence: ``reproduced`` (identical record), ``prefix-reproduced``
(stopped at an earlier requested checkpoint; every reached checkpoint record identical) or ``mismatch``.
Every experiment executes original firmware instructions from a cold boot. Results are written atomically to a
campaign directory; ``--campaign DIR --resume`` reuses only results bound to the identical implementation
fingerprint and input manifest, and the report separates executions of this invocation from earlier ones.

Timing, memory and host data go to the report only (``--report``), never into evidence or identities.

Results are three-valued, in the report (``executed_checks_passed``, ``required_checks_complete``, ``outstanding``)
and in the exit status: 0 ``passed`` (every executed and every required check completed), 1 ``failed`` (an executed
check failed), 3 ``incomplete`` (every executed check passed, but required checks remain outstanding: historical
obligations whose tests did not execute, and at the full level every skipped test not covered by the campaign).
A campaign is bound to the committed relocation evidence it compares against; if that file changes, stored
verdicts are rejected and re-executed.
"""
import argparse
import ast
from collections import Counter
from fnmatch import fnmatch
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import subprocess
import sys
import tempfile
import time

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
SPEC = ROOT / 'specifications/research-validation-dependencies.json'
sys.path.insert(0, str(TOOLS))

FAMILIES = {'december': ('stock-221203', 'stock-221223'), 'march': ('stock-230309', 'stock-20231014', 'koriki-v1.0')}
GROUPS = ('all', 'reference', 'controls', 'corrective', 'relocation-controls', 'runtime-controls', 'capacity',
          'padding', 'fallback')
SECONDS_PER_BLOCK = 4.2e-6        # calibration for planning only (Part 3B host; see the performance report)
FIXED_SECONDS = 4.0
WORKER_MIB = 450


# ------------------------------------------------------------------ specification
def load_spec(path=SPEC):
    spec = json.loads(Path(path).read_text(encoding='utf-8'))
    for name, comp in spec['components'].items():
        for key in ('paths', 'tests', 'experiments', 'downstream'):
            comp.setdefault(key, [])
        comp.setdefault('symbols', {})
    return spec


def symbol_table(source):
    """Top-level functions/classes/assignments and class members, each mapped to its source text."""
    tree = ast.parse(source)
    out = {}
    imports = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.append(ast.dump(node))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if isinstance(node, ast.ClassDef):
                header = [ast.dump(b) for b in node.bases] + [ast.dump(d) for d in node.decorator_list]
                members = []
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        out[f'{node.name}.{item.name}'] = ast.dump(item)
                    elif isinstance(item, (ast.Assign, ast.AnnAssign)):
                        targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                        for t in targets:
                            if isinstance(t, ast.Name):
                                out[f'{node.name}.{t.id}'] = ast.dump(item)
                    else:
                        members.append(ast.dump(item))      # docstring and other statements
                out[node.name] = json.dumps([header, members])
            else:
                out[node.name] = ast.dump(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            for n in names or ['<statement>']:
                out[n] = out.get(n, '') + ast.dump(node)
        elif isinstance(node, ast.Expr) and isinstance(getattr(node, 'value', None), ast.Constant) and \
                node is tree.body[0]:
            out['<docstring>'] = ast.dump(node)
        else:
            out['<statement>'] = out.get('<statement>', '') + ast.dump(node)
    out['<imports>'] = json.dumps(imports)
    return out


def changed_symbols(old_source, new_source):
    """Symbols whose AST differs (added, removed or changed). ``None`` sources mean the file is absent."""
    if old_source is None or new_source is None:
        return None
    try:
        old, new = symbol_table(old_source), symbol_table(new_source)
    except SyntaxError:
        return None
    return sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k) and k != '<docstring>')


def git(*args):
    return subprocess.run(['git', *args], cwd=ROOT, capture_output=True, text=True)


def changed_files(base):
    """Committed changes since ``base`` plus uncommitted and untracked files."""
    files = set()
    for args in (('diff', '--name-only', f'{base}...HEAD'), ('diff', '--name-only'), ('diff', '--name-only', '--cached'),
                 ('ls-files', '--others', '--exclude-standard')):
        result = git(*args)
        if result.returncode:
            raise SystemExit(f'git {" ".join(args)} failed: {result.stderr.strip()}')
        files.update(line for line in result.stdout.splitlines() if line)
    return sorted(files)


def file_at(base, path):
    result = git('show', f'{base}:{path}')
    return result.stdout if result.returncode == 0 else None


def classify_changes(spec, changes, base=None, read_old=None, read_new=None):
    """Map changed files to components. Returns (components, reasons, unclaimed)."""
    read_old = read_old or (lambda p: file_at(base, p))
    read_new = read_new or (lambda p: (ROOT / p).read_text(encoding='utf-8') if (ROOT / p).exists() else None)
    comps, reasons, unclaimed = set(), {}, []
    symbol_files = {f for c in spec['components'].values() for f in c['symbols']}
    for path in changes:
        if path in symbol_files:
            symbols = changed_symbols(read_old(path), read_new(path))
            if symbols is None:
                unclaimed.append(f'{path} (added, removed or unparsable)')
                continue
            for symbol in symbols:
                owners = [n for n, c in spec['components'].items()
                          if any(fnmatch(symbol, pat) for pat in c['symbols'].get(path, ()))]
                if not owners:
                    unclaimed.append(f'{path}:{symbol}')
                for n in owners:
                    comps.add(n)
                    reasons.setdefault(n, []).append(f'{path}:{symbol} changed')
            continue
        owners = [n for n, c in spec['components'].items() if any(fnmatch(path, pat) for pat in c['paths'])]
        if not owners:
            unclaimed.append(path)
        for n in owners:
            comps.add(n)
            reasons.setdefault(n, []).append(f'{path} changed')
    return comps, reasons, unclaimed


def closure(spec, comps):
    out, todo = set(), list(comps)
    while todo:
        name = todo.pop()
        if name in out:
            continue
        out.add(name)
        todo.extend(spec['components'][name]['downstream'])
    return out


# ------------------------------------------------------------------ experiments
def matrix():
    import uboot_analysis as static
    import uboot_relocation as reloc
    return [(release, name) for release in static.RELEASES for name in reloc.scenario_matrix(release, 'all')]


def in_group(name, group):
    import uboot_relocation as reloc
    return {'all': True, 'reference': name in reloc.REFERENCES,
            'controls': name not in reloc.REFERENCES and name not in reloc.CORRECTIVE_CONTROLS,
            'corrective': name in reloc.CORRECTIVE_CONTROLS,
            'relocation-controls': name in reloc.RELOCATION_CONTROLS or name in reloc.CORRECTIVE_CONTROLS,
            'runtime-controls': name in reloc.RUNTIME_CONTROLS, 'capacity': name in reloc.CAPACITIES,
            'padding': name in reloc.PADDING, 'fallback': name == 'afi-fallback-496m'}[group]


def parse_experiment(text):
    key, _, through = text.partition('@')
    release, _, scenario = key.partition('/')
    return dict(release=release, scenario=scenario, through=through or None)


def experiment_id(row):
    return f"{row['release']}/{row['scenario']}" + (f"@{row['through']}" if row['through'] else '')


def select(releases=None, families=None, media=None, capacities=None, scenarios=None, groups=None, through=None):
    """Explicit selection over the 51-experiment matrix; every criterion given must match."""
    rels = set(releases or ())
    for fam in families or ():
        rels.update(FAMILIES[fam])
    rows = []
    for release, name in matrix():
        if rels and release not in rels:
            continue
        if scenarios and name not in scenarios:
            continue
        if groups and not any(in_group(name, g) for g in groups):
            continue
        if media and not any(name.startswith(m + '-') for m in media):
            continue
        if capacities and name not in capacities:
            continue
        rows.append(dict(release=release, scenario=name, through=through))
    return rows


def experiment_set(spec, name):
    entry = spec['experiment_sets'][name]
    if 'experiments' in entry:
        return [parse_experiment(e) for e in entry['experiments']]
    sel = entry['selector']
    return select(groups=[sel.get('group', 'all')], through=sel.get('through'))


def normalize(rows):
    """Drop requested checkpoints at or after a scenario's own stop; de-duplicate; validate names."""
    import uboot_relocation as reloc
    valid = set(matrix())
    out, seen = [], set()
    for row in rows:
        if (row['release'], row['scenario']) not in valid:
            raise SystemExit(f'unknown experiment {experiment_id(row)}')
        own = reloc.SCENARIOS[row['scenario']].through
        through = row['through']
        if through is not None:
            if through not in reloc.CHECKPOINTS:
                raise SystemExit(f'unknown checkpoint {through}')
            if reloc.CHECKPOINTS.index(through) >= reloc.CHECKPOINTS.index(own):
                through = None
        row = dict(row, through=through)
        if experiment_id(row) not in seen:
            seen.add(experiment_id(row))
            out.append(row)
    return out


def estimate(row, committed):
    """Planning estimate from the committed block counts (seconds on the calibration host)."""
    try:
        run = committed['releases'][row['release']]['scenarios'][row['scenario']]
    except (KeyError, TypeError):
        return None
    blocks = run.get('blocks') or 0
    if row['through']:
        cp = (run.get('checkpoints') or {}).get(row['through'])
        blocks = cp['blocks'] if cp else blocks
    return round(FIXED_SECONDS + blocks * SECONDS_PER_BLOCK, 1)


# ------------------------------------------------------------------ host resources
def resources():
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 1)
    quota = None
    try:
        q, period = Path('/sys/fs/cgroup/cpu.max').read_text().split()
        if q != 'max':
            quota = max(1, int(int(q) / int(period)))
    except (OSError, ValueError):
        pass
    available = None
    try:
        for line in Path('/proc/meminfo').read_text().splitlines():
            if line.startswith('MemAvailable'):
                available = int(line.split()[1]) // 1024
    except OSError:
        pass
    cgroup = cgroup_memory_available_mib()
    if cgroup is not None:
        available = cgroup if available is None else min(available, cgroup)
    return dict(cpus=cpus, cpu_quota=quota, mem_available_mib=available, cgroup_memory_available_mib=cgroup,
                worker_peak_mib_estimate=WORKER_MIB)


def cgroup_memory_available_mib(root=Path('/sys/fs/cgroup')):
    """Remaining cgroup v2 memory allowance (memory.max - memory.current) in MiB; None without a limit."""
    try:
        limit = (root / 'memory.max').read_text().strip()
        if limit == 'max':
            return None
        used = int((root / 'memory.current').read_text().strip())
        return max(0, (int(limit) - used) // (1024 * 1024))
    except (OSError, ValueError):
        return None


def auto_jobs(res, count):
    limit = min(res['cpus'], res['cpu_quota'] or res['cpus'])
    if res['mem_available_mib']:
        limit = min(limit, max(1, (res['mem_available_mib'] - 1024) // WORKER_MIB))
    return max(1, min(limit, count))


# ------------------------------------------------------------------ planning
def plan(args, spec):
    level = args.level
    p = dict(level=level, tests=[], commands=[], experiments=[], historical=[], notes=[], components={},
             unclaimed=[], firmware_required=False, compile_check=level in ('quick', 'smoke', 'affected', 'full'),
             evidence_integrity=level in ('quick', 'smoke', 'affected', 'full'))
    comps = set()
    if level in ('quick', 'smoke', 'full'):
        p['tests'] = list(spec['quick_tests'])
        p['commands'] = [list(c) for c in spec['ledger_commands']]
    if level == 'targeted':
        for name in args.component or ():
            if name not in spec['components']:
                raise SystemExit(f'unknown component {name}; choose from {", ".join(spec["components"])}')
        comps = closure(spec, set(args.component or ()))
        p['components'] = {c: ['requested' if c in (args.component or ()) else 'downstream of a requested component']
                           for c in sorted(comps)}
    if level == 'affected':
        changes = changed_files(args.base)
        direct, reasons, unclaimed = classify_changes(spec, changes, args.base)
        comps = closure(spec, direct)
        p['changed_files'] = changes
        p['components'] = {c: reasons.get(c, ['downstream of a changed component']) for c in sorted(comps)}
        escalate = [c for c in changes if any(fnmatch(c, pat) for pat in spec.get('escalate_to_full', ()))]
        unclaimed = [u for u in unclaimed if u not in escalate] + [f'{c} (escalate_to_full)' for c in escalate]
        p['unclaimed'] = unclaimed
        if unclaimed:
            p['notes'].append('unclaimed changes select full verification: ' + ', '.join(unclaimed[:12]))
            level = 'full'
            p['escalated_to'] = 'full'
        for path in changes:
            if fnmatch(path, 'tests/test_*.py'):
                p['tests'].append('tests.' + Path(path).stem)
    if level == 'full':
        comps = set(spec['components'])
        p['tests'] = ['discover']
        p['commands'] = [list(c) for c in spec['ledger_commands']]
        p['full_relocation_campaign'] = True
        p['startup_check'] = True
        p['firmware_required'] = True
    for name in sorted(comps):
        comp = spec['components'][name]
        p['tests'].extend(comp['tests'])
        if comp.get('ledger_checks'):
            p['commands'].extend(list(c) for c in spec['ledger_commands'])
        if comp.get('startup_check'):
            p['startup_check'] = True
        if level != 'full':
            for set_name in comp['experiments']:
                for row in experiment_set(spec, set_name):
                    row = dict(row, reason=f'{name} ({comp["impact"]}): experiment set {set_name}')
                    p['experiments'].append(row)
        if comp.get('reassemble'):
            p['notes'].append(f'{name}: evidence is derived; reassemble it from campaign results '
                              '(validate_research.py full --campaign DIR --resume) rather than re-executing')
    for ob in spec['historical_obligations']:
        if level == 'full' or set(ob['components']) & comps:
            p['historical'].append(dict(ob, reason='full verification' if level == 'full' else
                                        'depends on ' + ', '.join(sorted(set(ob['components']) & comps))))
    if p['tests'] != ['discover']:
        # A required obligation completes only when its tests run in this invocation, so their modules are
        # always part of the plan (otherwise the plan could never complete).
        for ob in p['historical']:
            for test in ob.get('tests') or ():
                module = '.'.join(test.split('.')[:2])
                if module not in p['tests']:
                    p['tests'].append(module)
    if level == 'smoke':
        p['experiments'] = [dict(r, reason='smoke set') for r in experiment_set(spec, 'smoke')]
    explicit = any(getattr(args, k, None) for k in ('release', 'family', 'medium', 'capacity', 'scenario', 'group',
                                                    'experiment'))
    if explicit:
        criteria = any(getattr(args, k, None) for k in ('release', 'family', 'medium', 'capacity', 'scenario', 'group'))
        rows = select(args.release, args.family, args.medium, args.capacity, args.scenario, args.group,
                      args.through) if criteria else []
        # --through applies to named experiments too; an explicit '@checkpoint' in the name wins.
        rows += [dict(r, through=r['through'] or args.through) for r in map(parse_experiment, args.experiment or ())]
        p['experiments'] = [dict(r, reason='explicit selection') for r in rows]
    elif args.through and p['experiments']:
        p['experiments'] = [dict(r, through=args.through) for r in p['experiments']]
    if level == 'full':
        p['experiments'] = [dict(r, reason='full verification: every experiment, fresh') for r in select()]
    # Merge reasons for duplicates, then normalize.
    merged = {}
    for row in p['experiments']:
        key = experiment_id(normalize([row])[0])
        merged.setdefault(key, dict(normalize([row])[0], reasons=[]))['reasons'].append(row['reason'])
    # A run to a later checkpoint compares every earlier checkpoint record, so keep only the latest stop per
    # (release, scenario); the reasons of the dropped variants are kept.
    import uboot_relocation as reloc
    latest = {}
    for key, row in merged.items():
        pair = (row['release'], row['scenario'])
        order = len(reloc.CHECKPOINTS) if row['through'] is None else reloc.CHECKPOINTS.index(row['through'])
        if pair not in latest or order > latest[pair][0]:
            if pair in latest:
                row['reasons'] = latest[pair][1]['reasons'] + row['reasons']
            latest[pair] = (order, row)
        else:
            latest[pair][1]['reasons'].extend(row['reasons'])
    merged = {experiment_id(row): row for _, row in latest.values()}
    committed = _committed()
    p['experiments'] = []
    for key, row in merged.items():
        row.pop('reason', None)
        row['id'] = key
        row['estimate_seconds'] = estimate(row, committed)
        p['experiments'].append(row)
    p['experiments'].sort(key=lambda r: -(r['estimate_seconds'] or 0))
    if p['experiments']:
        p['firmware_required'] = True
    p['tests'] = list(dict.fromkeys(p['tests']))
    if 'discover' in p['tests']:
        p['tests'] = ['discover']
    p['commands'] = [list(c) for c in dict.fromkeys(tuple(c) for c in p['commands'])]
    total = sum(r['estimate_seconds'] or 0 for r in p['experiments'])
    p['experiment_cpu_seconds_estimate'] = round(total, 1)
    return p


def _committed():
    import uboot_relocation as reloc
    try:
        return json.loads(reloc.EVIDENCE.read_bytes())
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ campaign journal
def manifest_identity(rows):
    """Implementation fingerprint and per-experiment input manifests (as the experiment cache computes them)."""
    import experiment_cache as cache
    import uboot_relocation as reloc
    fingerprint = cache.implementation_fingerprint()
    reloc._FINGERPRINT.clear()
    reloc._FINGERPRINT.update(fingerprint)
    manifests = {}
    for row in rows:
        m = reloc.experiment_manifest(row['release'], row['scenario'])
        m['scenario'] = dict(m['scenario'], through=row['through'] or m['scenario']['through'])
        manifests[row['id']] = cache.Cache.key(m)
    return fingerprint, manifests


class Campaign:
    """A directory of atomically written per-experiment results bound to one implementation and input manifest.

    Layout: ``campaign.json`` (plan identity), ``results/<n>.json`` (completed), ``results/<n>.running``
    (started, not completed), ``invocations.jsonl``. A result is complete only when its JSON file exists, parses
    and carries the campaign key; a ``.running`` marker without a result is an interrupted experiment and is
    re-executed. Results are never taken from the experiment cache.
    """

    def __init__(self, directory, identity, resume=False):
        self.dir = Path(directory)
        self.results_dir = self.dir / 'results'
        self.key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        self.identity = identity
        meta = self.dir / 'campaign.json'
        if meta.exists():
            stored = json.loads(meta.read_text())
            if not resume:
                raise SystemExit(f'{self.dir} already holds a campaign; pass --resume or choose a new directory')
            if stored.get('key') != self.key:
                raise SystemExit(f'{self.dir} was planned for a different implementation, input manifest or '
                                 'experiment list; incompatible results are never mixed. Start a new campaign.')
        else:
            self.results_dir.mkdir(parents=True, exist_ok=True)
            self._atomic(meta, dict(key=self.key, identity=identity, created=time.time()))
        self.results_dir.mkdir(parents=True, exist_ok=True)
        self.invocation = sum(1 for _ in (self.dir / 'invocations.jsonl').open()) if \
            (self.dir / 'invocations.jsonl').exists() else 0

    @staticmethod
    def _atomic(path, value):
        tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(value, sort_keys=True))
        tmp.replace(path)

    def _name(self, experiment):
        return hashlib.sha256(experiment.encode()).hexdigest()[:24]

    def load(self, experiment):
        """A completed result, or None and why. A verdict is reused only if it was compared against the committed
        evidence this campaign is bound to (``identity['expected_evidence_sha256']``); otherwise the experiment is
        executed and compared again."""
        path = self.results_dir / f'{self._name(experiment)}.json'
        if not path.exists():
            return None, ('interrupted' if path.with_suffix('.running').exists() else 'unstarted')
        try:
            row = json.loads(path.read_text())
        except (OSError, ValueError):
            return None, 'rejected-corrupt'
        if row.get('campaign') != self.key or row.get('experiment') != experiment:
            return None, 'rejected-identity'
        expected = self.identity.get('expected_evidence_sha256')
        if expected is None or row.get('compared_against') != expected:
            return None, 'rejected-stale-comparison'
        return row, 'completed'

    def start(self, experiment):
        self._atomic(self.results_dir / f'{self._name(experiment)}.running',
                     dict(experiment=experiment, invocation=self.invocation, pid=os.getpid(), started=time.time()))

    def finish(self, experiment, row):
        row = dict(row, campaign=self.key, experiment=experiment, invocation=self.invocation)
        self._atomic(self.results_dir / f'{self._name(experiment)}.json', row)
        marker = self.results_dir / f'{self._name(experiment)}.running'
        if marker.exists():
            marker.unlink()

    def log(self, record):
        with (self.dir / 'invocations.jsonl').open('a') as out:
            out.write(json.dumps(record, sort_keys=True) + '\n')


def committed_evidence_sha256():
    """SHA-256 of the committed relocation evidence that verdicts are compared against."""
    import uboot_relocation as reloc
    return hashlib.sha256(reloc.EVIDENCE.read_bytes()).hexdigest()


def _run_experiment(task):
    """Worker: one fresh experiment in its own process (results compared with committed evidence).

    The comparison uses the exact committed bytes whose digest the campaign is bound to; if the file changed
    after planning, the experiment is an error rather than a verdict against unknown evidence."""
    firmware, row, keep_result, expected_evidence = task
    import uboot_relocation as reloc
    start_wall, start_cpu = time.perf_counter(), time.process_time()
    try:
        data = reloc.EVIDENCE.read_bytes()
        compared_against = hashlib.sha256(data).hexdigest()
        if compared_against != expected_evidence:
            raise RuntimeError(f'committed evidence changed during the campaign ({compared_against[:12]}, '
                               f'planned {expected_evidence[:12]})')
        scenario = reloc.with_through(row['scenario'], row['through'])
        result = json.loads(reloc.static.serial(reloc.observe_scenario(firmware, row['release'], scenario)))
        verdict = reloc.compare_with_committed(row['release'], row['scenario'], result, json.loads(data))
        record = dict(status=verdict['status'], verdict=verdict, outcome=result['terminal']['outcome'],
                      blocks=result.get('blocks'), compared_against=compared_against)
        if keep_result:
            record['result'] = result
    except Exception as error:   # report, never mask: a harness error is a failed experiment
        record = dict(status='error', error=f'{type(error).__name__}: {error}')
    record.update(wall_seconds=round(time.perf_counter() - start_wall, 2),
                  cpu_seconds=round(time.process_time() - start_cpu, 2),
                  peak_rss_mib=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1), pid=os.getpid())
    return row['id'], record


def run_experiments(rows, firmware, jobs, campaign, keep_results=False, out=sys.stderr):
    """Execute rows (longest first) in isolated worker processes; reuse completed campaign results."""
    status, records, todo = {}, {}, []
    campaign.rejected = {}
    for row in rows:
        existing, state = campaign.load(row['id'])
        if state.startswith('rejected'):
            campaign.rejected[row['id']] = state
        if existing is not None:
            records[row['id']] = dict(existing, provenance=f'fresh execution in campaign invocation '
                                                           f'{existing["invocation"]} (reused, not re-executed now)')
            status[row['id']] = 'reused'
        else:
            status[row['id']] = state
            todo.append(row)
    if todo:
        import multiprocessing
        for row in todo:
            campaign.start(row['id'])
        tasks = [(firmware, row, keep_results, campaign.identity['expected_evidence_sha256']) for row in todo]
        pool = None
        if jobs > 1 and 'fork' in multiprocessing.get_all_start_methods():
            # One task per worker process: each experiment gets a fresh process and Unicorn instance.
            pool = multiprocessing.get_context('fork').Pool(min(jobs, len(tasks)), maxtasksperchild=1)
            iterator = pool.imap_unordered(_run_experiment, tasks)
        else:
            iterator = map(_run_experiment, tasks)
        try:
            for experiment, record in iterator:
                record['provenance'] = f'fresh execution in this invocation ({campaign.invocation})'
                campaign.finish(experiment, record)
                records[experiment] = record
                status[experiment] = 'executed'
                print(f"  {record['status']:18} {experiment:58} {record['wall_seconds']:7.1f}s "
                      f"{record.get('peak_rss_mib', 0):6.0f} MiB", file=out, flush=True)
        finally:
            if pool is not None:
                pool.terminate()
                pool.join()
    return records, status


# ------------------------------------------------------------------ tests and commands
def run_tests(modules, env_extra=None, firmware=None):
    """Run unittest modules in a subprocess and return counts (a JSON line from the child)."""
    env = dict(os.environ)
    if firmware:
        env['ATM_FIRMWARE_DIR'] = str(firmware)
    else:
        # Firmware-free levels (quick, smoke tests) suppress every firmware-derived input, including the extracted
        # stock loaders that enable the DDR/DRAM regeneration tests. Explicit env_extra still applies.
        env.pop('ATM_FIRMWARE_DIR', None)
        env.pop('ATM7039S_STOCK_LOADERS', None)
    env.update(env_extra or {})
    start = time.perf_counter()
    proc = subprocess.run([sys.executable, str(Path(__file__)), '_unittest', *modules], cwd=ROOT, env=env,
                          capture_output=True, text=True)
    lines = [line for line in proc.stdout.splitlines() if line.startswith('{"unittest"')]
    result = json.loads(lines[-1])['unittest'] if lines else dict(error=proc.stderr[-4000:])
    result['wall_seconds'] = round(time.perf_counter() - start, 2)
    result['returncode'] = proc.returncode
    result['tail'] = proc.stderr.splitlines()[-12:] if proc.returncode else []
    return result


def load_suite(modules):
    """The suite ``python -m unittest`` would build from the repository root. ``tests/`` is not a package, so
    discovery starts there (as ``discover -s tests``) while the root stays importable for ``tests.*`` imports."""
    import unittest
    for path in (str(ROOT), str(ROOT / 'tests')):
        if path not in sys.path:
            sys.path.insert(0, path)
    loader = unittest.defaultTestLoader
    if modules == ['discover']:
        return loader.discover(str(ROOT / 'tests'))
    return unittest.TestSuite(loader.loadTestsFromName(m if m.startswith('tests.') else 'tests.' + m)
                              for m in modules)


def _norm_id(tid):
    return tid if tid.startswith('tests.') or tid.startswith('unittest.') else 'tests.' + tid


def _started_result_class():
    """A TextTestResult that records every test whose run actually started. A class- or module-level skip or setup
    error (``setUpClass`` raising ``SkipTest`` or an exception) is reported against a placeholder and never starts
    the class's tests, so those tests are not executed and cannot discharge an obligation."""
    import unittest

    class StartedResult(unittest.TextTestResult):
        started = set()

        def startTest(self, test):
            StartedResult.started.add(_norm_id(test.id()))
            super().startTest(test)
    return StartedResult


def _unittest_child(modules):
    import unittest
    suite = load_suite(modules)
    planned = _ids(suite)                    # before running: unittest releases each test from its suite after it runs
    result_class = _started_result_class()
    runner = unittest.TextTestRunner(stream=sys.stderr, verbosity=1, resultclass=result_class)
    result = runner.run(suite)
    skipped = Counter(reason for _, reason in result.skipped)
    failed_ids = sorted('tests.' + t.id() if not t.id().startswith('tests.') else t.id()
                        for t, _ in result.failures + result.errors)
    skipped_ids = sorted(['tests.' + t.id() if not t.id().startswith('tests.') else t.id(), reason]
                         for t, reason in result.skipped)
    print(json.dumps(dict(unittest=dict(run=result.testsRun, failures=len(result.failures), errors=len(result.errors),
                                        skipped=len(result.skipped), skip_reasons=dict(skipped.most_common(12)),
                                        failed=[str(t) for t, _ in result.failures + result.errors][:20],
                                        failed_ids=failed_ids, skipped_ids=skipped_ids,
                                        executed_ids=sorted((planned & result_class.started) -
                                                            {i for i, _ in skipped_ids}),
                                        not_started=sorted(planned - result_class.started)[:50]))))
    sys.exit(0 if result.wasSuccessful() else 1)


def _ids(suite):
    import unittest
    out = set()
    for item in suite:
        if item is None:                     # a test already run and released by its suite
            continue
        if isinstance(item, unittest.TestSuite):
            out |= _ids(item)
        else:
            tid = item.id()
            out.add(tid if tid.startswith('tests.') or tid.startswith('unittest.') else 'tests.' + tid)
    return out


def completion(p, spec, report, campaign_complete):
    """Required checks: executed and passed, or outstanding (with the reason and how to discharge it).

    A historical obligation is completed only when every test it names executed and passed in this invocation.
    At the full level, every skipped test is also an outstanding required check unless ``skips_covered_by``
    names a check this invocation completed (the full relocation campaign)."""
    tests = report.get('tests') or {}
    executed, failed = set(tests.get('executed_ids', ())), set(tests.get('failed_ids', ()))
    skipped = dict((i, r) for i, r in tests.get('skipped_ids', ()))
    rows, outstanding = [], []
    for ob in p['historical']:
        names = ob.get('tests') or []
        if names and all(n in executed and n not in failed for n in names):
            rows.append(dict(id=ob['id'], status='completed', evidence='tests executed and passed: ' + ', '.join(names)))
            continue
        if names:
            why = '; '.join(f'{n}: ' + ('failed' if n in failed else skipped.get(n, 'not executed in this invocation'))
                            for n in names if not (n in executed and n not in failed))
        else:
            why = 'command-only obligation; this tool does not execute it'
        row = dict(id=ob['id'], status='outstanding', reason=why, needs=ob.get('inputs', []),
                   discharge=ob.get('command') or 'run with the inputs it needs: ' + ', '.join(names))
        rows.append(row)
        outstanding.append(dict(kind='historical-obligation', **row))
    claimed = {n for ob in p['historical'] for n in ob.get('tests') or []}
    covered = spec.get('skips_covered_by', {})
    if (p.get('escalated_to') or p['level']) == 'full':      # an escalated affected plan is a full plan
        for tid, reason in sorted(skipped.items()):
            if tid in claimed:
                continue
            if covered.get(tid) == 'full_relocation_campaign' and campaign_complete:
                rows.append(dict(id=tid, status='covered', evidence='the full relocation campaign executed the same '
                                                                     'code, inputs and assertions afresh'))
                continue
            outstanding.append(dict(kind='skipped-test', id=tid, reason=reason))
    return rows, outstanding


def run_command(cmd):
    start = time.perf_counter()
    proc = subprocess.run([sys.executable, *cmd], cwd=ROOT, capture_output=True, text=True)
    return dict(command=' '.join(cmd), returncode=proc.returncode, wall_seconds=round(time.perf_counter() - start, 2),
                tail=(proc.stdout + proc.stderr).splitlines()[-6:])


def compile_check():
    errors = []
    for path in sorted(TOOLS.glob('*.py')) + sorted((ROOT / 'tests').glob('*.py')):
        try:
            compile(path.read_bytes(), str(path), 'exec', dont_inherit=True)
        except SyntaxError as error:
            errors.append(f'{path.name}: {error}')
    return dict(files=len(list(TOOLS.glob('*.py'))) + len(list((ROOT / 'tests').glob('*.py'))), errors=errors)


def evidence_integrity(spec):
    """Committed evidence documents parse, carry their declared formats and keep their recorded digests."""
    import uboot_relocation as reloc
    rows = []
    for name, expected in sorted(spec.get('evidence_digests', {}).items()):
        path = ROOT / name
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
        rows.append(dict(path=name, sha256=digest, expected=expected, ok=digest == expected))
    doc = json.loads(reloc.EVIDENCE.read_bytes())
    rows.append(dict(path='relocation formats', ok=(doc['format_version'], doc['checkpoint_format'],
                                                     doc['trace_format']) == (reloc.VERSION, reloc.CHECKPOINT_FORMAT,
                                                                              reloc.TRACE_FORMAT)))
    return rows


# ------------------------------------------------------------------ main
def describe(p, jobs, res):
    lines = [f"validation level: {p['level']}" + (f" (escalated to {p['escalated_to']})" if p.get('escalated_to') else '')]
    for comp, why in p['components'].items():
        lines.append(f'  component {comp}: ' + '; '.join(why[:3]) + (' ...' if len(why) > 3 else ''))
    if p['unclaimed']:
        lines.append('  unclaimed changes: ' + ', '.join(p['unclaimed'][:10]))
    if p['compile_check']:
        lines.append('  compile check: tools/*.py tests/*.py')
    if p['evidence_integrity']:
        lines.append('  committed-evidence integrity check')
    lines.append(f"  tests: {', '.join(p['tests']) or 'none'}")
    for c in p['commands']:
        lines.append('  command: python ' + ' '.join(c))
    if p.get('startup_check'):
        lines.append('  startup evidence check: python tools/uboot_startup.py --firmware-dir FW check (41 scenarios)')
    if p['experiments']:
        lines.append(f"  experiments: {len(p['experiments'])} fresh original-instruction executions, "
                     f"~{p['experiment_cpu_seconds_estimate']:.0f} CPU-s estimated, {jobs} worker(s) "
                     f"({res['cpus']} CPUs, {res['mem_available_mib']} MiB available)")
        for row in p['experiments']:
            lines.append(f"    {row['id']:60} ~{row['estimate_seconds'] or 0:6.1f}s  " + '; '.join(row['reasons'][:2]))
    if p.get('full_relocation_campaign'):
        lines.append('  relocation evidence: reassembled from the campaign results and compared byte for byte')
    for ob in p['historical']:
        how = ('tests ' + ', '.join(ob['tests'])) if ob.get('tests') else ob.get('command', '')
        lines.append(f"  required historical check {ob['id']}: {ob['description']} -- {ob['reason']}; "
                     f"needs {', '.join(ob.get('inputs', [])) or '-'}; discharged by {how}")
    for note in p['notes']:
        lines.append('  note: ' + note)
    return '\n'.join(lines)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == '_unittest':
        return _unittest_child(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('level', choices=('quick', 'targeted', 'smoke', 'affected', 'full', 'list'))
    parser.add_argument('--component', action='append')
    parser.add_argument('--base', default='origin/main')
    parser.add_argument('--release', action='append')
    parser.add_argument('--family', action='append', choices=FAMILIES)
    parser.add_argument('--medium', action='append', choices=('sd0', 'sd2'))
    parser.add_argument('--capacity', action='append', choices=('128m', '512m', 'afi-fallback-496m'))
    parser.add_argument('--scenario', action='append')
    parser.add_argument('--group', action='append', choices=GROUPS)
    parser.add_argument('--experiment', action='append', help='RELEASE/SCENARIO[@CHECKPOINT]')
    parser.add_argument('--through', help='stop every selected experiment at this checkpoint')
    parser.add_argument('--firmware-dir', type=Path, default=os.getenv('ATM_FIRMWARE_DIR'))
    parser.add_argument('--jobs', type=int, help='worker processes (default: from CPUs, quota and memory)')
    parser.add_argument('--campaign', type=Path, help='campaign directory (default: a new temporary directory)')
    parser.add_argument('--resume', action='store_true', help='reuse compatible completed results in --campaign')
    parser.add_argument('--no-tests', action='store_true', help='skip unit tests (experiments only)')
    parser.add_argument('--dry-run', action='store_true', help='print the plan and exit')
    parser.add_argument('--report', type=Path, help='machine-readable report (nondeterministic timing included)')
    parser.add_argument('--spec', type=Path, default=SPEC)
    args = parser.parse_args(argv)
    spec = load_spec(args.spec)
    if args.level == 'list':
        for name, comp in spec['components'].items():
            print(f"{name:28} {comp['impact']:12} {comp['description']}")
        for name, entry in spec['experiment_sets'].items():
            print(f"set {name:24} {entry['description']}")
        return 0
    p = plan(args, spec)
    res = resources()
    jobs = args.jobs or auto_jobs(res, len(p['experiments']) or 1)
    print(describe(p, jobs, res), flush=True)
    if args.dry_run:
        if args.report:
            args.report.write_text(json.dumps(dict(plan=p, resources=res, jobs=jobs, dry_run=True), indent=1) + '\n')
        return 0
    if p['firmware_required'] and not args.firmware_dir:
        parser.error('this plan executes firmware experiments: set ATM_FIRMWARE_DIR or pass --firmware-dir')
    started = time.time()
    report = dict(kind='research-validation', nondeterministic_fields=['wall_seconds', 'cpu_seconds', 'peak_rss_mib',
                                                                      'started', 'host'],
                  level=p['level'], plan=p, resources=res, jobs=jobs, started=started,
                  host=dict(platform=platform.platform(), python=platform.python_version()),
                  revision=git('rev-parse', 'HEAD').stdout.strip(), dirty=bool(git('status', '--porcelain').stdout.strip()))
    failed = []
    if p['compile_check']:
        report['compile'] = compile_check()
        failed += report['compile']['errors']
    if p['evidence_integrity']:
        report['evidence_integrity'] = evidence_integrity(spec)
        failed += [r['path'] for r in report['evidence_integrity'] if not r['ok']]
    if p['tests'] and not args.no_tests:
        fw = args.firmware_dir if p['level'] in ('full', 'targeted', 'affected') else None
        report['tests'] = run_tests(p['tests'], firmware=fw)
        t = report['tests']
        print(f"tests: {t.get('run')} run, {t.get('failures')} failed, {t.get('errors')} errors, "
              f"{t.get('skipped')} skipped in {t['wall_seconds']}s", flush=True)
        if t['returncode']:
            failed.append('tests')
    report['commands'] = []
    for cmd in p['commands']:
        row = run_command(cmd)
        report['commands'].append(row)
        print(f"command {row['command']}: rc={row['returncode']} {row['wall_seconds']}s", flush=True)
        if row['returncode']:
            failed.append(row['command'])
    if p.get('startup_check') and p['firmware_required']:
        row = run_command(['tools/uboot_startup.py', '--firmware-dir', str(args.firmware_dir), 'check'])
        report['startup_check'] = row
        print(f"startup check: rc={row['returncode']} {row['wall_seconds']}s", flush=True)
        if row['returncode']:
            failed.append('startup check')
    if p['experiments']:
        identity_fp, manifests = manifest_identity(p['experiments'])
        # The committed evidence the verdicts are compared against is part of the identity: if it changes, a
        # campaign cannot be resumed and every stored verdict is rejected (review issue 2).
        identity = dict(fingerprint=identity_fp['sha256'], manifests=manifests,
                        full=bool(p.get('full_relocation_campaign')),
                        expected_evidence_sha256=committed_evidence_sha256())
        directory = args.campaign or Path(tempfile.mkdtemp(prefix='atm-campaign-'))
        campaign = Campaign(directory, identity, resume=args.resume)
        print(f'campaign {directory} (invocation {campaign.invocation})', flush=True)
        begin = time.perf_counter()
        records, status = run_experiments(p['experiments'], str(args.firmware_dir), jobs, campaign,
                                          keep_results=bool(p.get('full_relocation_campaign')))
        elapsed = round(time.perf_counter() - begin, 1)
        counts = Counter(r['status'] for r in records.values())
        origin = Counter(status.values())
        report['experiments'] = dict(campaign=str(directory), invocation=campaign.invocation, elapsed_seconds=elapsed,
                                     outcomes=dict(counts), executed_this_invocation=origin.get('executed', 0),
                                     reused_from_earlier_invocations=origin.get('reused', 0),
                                     interrupted_before=sum(1 for s in status.values() if s == 'interrupted'),
                                     rejected_and_re_executed=dict(sorted(campaign.rejected.items())),
                                     compared_against=campaign.identity['expected_evidence_sha256'],
                                     cache_reads=0,
                                     rows={k: {kk: vv for kk, vv in v.items() if kk != 'result'}
                                           for k, v in sorted(records.items())})
        campaign.log(dict(invocation=campaign.invocation, started=started, elapsed_seconds=elapsed,
                          executed=sorted(k for k, s in status.items() if s == 'executed'),
                          reused=sorted(k for k, s in status.items() if s == 'reused')))
        bad = [k for k, v in records.items() if v['status'] not in ('reproduced', 'prefix-reproduced')]
        failed += bad
        print(f"experiments: {dict(counts)}; executed now {origin.get('executed', 0)}, reused from earlier "
              f"invocations {origin.get('reused', 0)}, cache reads 0, {elapsed}s", flush=True)
        if p.get('full_relocation_campaign') and not bad:
            import uboot_relocation as reloc
            results = {(r['release'], r['scenario']): records[r['id']]['result'] for r in p['experiments']}
            data = reloc.evidence_bytes(reloc.assemble(results))
            same = data == reloc.EVIDENCE.read_bytes()
            report['relocation_evidence'] = dict(reassembled_sha256=hashlib.sha256(data).hexdigest(), identical=same,
                                                 provenance='fresh executions bound to one implementation fingerprint '
                                                            'and input manifest' +
                                                            (' across resumed invocations'
                                                             if origin.get('reused') else ' in one invocation'))
            print(f"relocation evidence reassembled: {'identical' if same else 'DIFFERS'} "
                  f"({report['relocation_evidence']['provenance']})", flush=True)
            if not same:
                failed.append('relocation evidence')
    campaign_complete = bool(p.get('full_relocation_campaign')) and \
        (report.get('relocation_evidence') or {}).get('identical') is True
    report['required_checks'], outstanding = completion(p, spec, report, campaign_complete)
    for row in report['required_checks']:
        print(f"required check {row['id']}: {row['status']}" +
              (f" ({row['reason']})" if row.get('reason') else ''), flush=True)
    report['elapsed_seconds'] = round(time.time() - started, 1)
    report['failed'] = failed
    report['outstanding'] = outstanding
    # Three distinct results (review issue 3): never read "passed" as "complete" unless both flags say so.
    report['executed_checks_passed'] = not failed
    report['required_checks_complete'] = not failed and not outstanding
    report['status'] = 'failed' if failed else ('incomplete' if outstanding else 'passed')
    summary = {'failed': 'FAILED: executed checks failed',
               'incomplete': f'INCOMPLETE: all executed checks passed; {len(outstanding)} required check(s) outstanding',
               'passed': 'passed: every executed and required check completed'}[report['status']]
    print(f"{p['level']} validation {summary} ({report['elapsed_seconds']}s)" +
          (f": {failed[:8]}" if failed else ''), flush=True)
    if args.report:
        args.report.write_text(json.dumps(report, indent=1, sort_keys=True, default=str) + '\n')
    return {'failed': 1, 'incomplete': 3, 'passed': 0}[report['status']]


if __name__ == '__main__':
    sys.exit(main())
