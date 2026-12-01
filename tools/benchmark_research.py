#!/usr/bin/env python3
"""Reproducible performance measurement for the firmware-backed research tools.

Measurements are host-specific and nondeterministic. They are written only to
the JSON file named by ``--output`` (or printed), never into evidence, cache
manifests or checkpoint identities.

Each workload runs in a fresh child process (``fork`` where available) so peak
resident memory and process start-up are measured per workload. Phase timing
wraps existing entry points from outside (``PhaseClock``); the instrumented
code paths are the production ones and the wrapped functions are restored
afterwards. A ``--profile`` run adds cProfile, which slows execution several
times; its wall-clock figures are therefore reported separately and must not
be compared with ordinary measurements.

    python tools/benchmark_research.py list
    python tools/benchmark_research.py run relocation-short --firmware-dir FW --repeat 2 --output a.json
    python tools/benchmark_research.py run runtime-december runtime-koriki --firmware-dir FW
    python tools/benchmark_research.py compare BEFORE.json AFTER.json
"""
import argparse
from contextlib import contextmanager
import cProfile
import io
import json
import os
from pathlib import Path
import platform
import pstats
import resource
import sys
import time

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

# name: (kind, release, scenario, stopping checkpoint or None, description)
WORKLOADS = {
    'relocation-short': ('experiment', 'koriki-v1.0', 'sd2-reference', 'relocation-fixups-complete',
                         'boot chain to B, monitor copy and all relocation fixups (checkpoint E)'),
    'relocation-bss': ('experiment', 'stock-221203', 'sd2-reference', 'relocated-bss-cleared',
                       'December family through the relocated BSS clear (checkpoint G)'),
    'runtime-december': ('experiment', 'stock-221203', 'sd2-reference', None,
                         'December family full runtime reference to main_loop (checkpoint I)'),
    'runtime-koriki': ('experiment', 'koriki-v1.0', 'sd2-reference', None,
                       'March family (Koriki) full runtime reference to main_loop (checkpoint I)'),
    'control-copy-bound': ('experiment', 'koriki-v1.0', 'relocation-copy-bound', None,
                           'negative control: unexpected write during the monitor copy'),
    'control-unknown-peripheral': ('experiment', 'koriki-v1.0', 'unknown-peripheral', None,
                                   'negative control: withheld SPS model during runtime initialization'),
    'startup-to-b': ('startup', 'koriki-v1.0', 'sd2-reference', None,
                     'boot chain and U-Boot startup to checkpoint B only'),
    'firmware-verify': ('verify', 'koriki-v1.0', None, None, 'full SHA-256 verification of one expanded image'),
    'firmware-free-relocation-tests': ('unittest', None, 'tests.test_uboot_relocation', None,
                                       'relocation unit tests without firmware'),
}


class PhaseClock:
    """Wrap named callables and accumulate their monotonic wall time; restore on exit."""

    def __init__(self):
        self.totals, self.counts, self.marks, self._patched = {}, {}, [], []
        self.t0 = time.perf_counter()

    def wrap(self, owner, attribute, phase):
        original = getattr(owner, attribute)

        def timed(*args, **kwargs):
            start = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                self.totals[phase] = self.totals.get(phase, 0.0) + time.perf_counter() - start
                self.counts[phase] = self.counts.get(phase, 0) + 1
        self._patched.append((owner, attribute, original))
        setattr(owner, attribute, timed)

    def mark(self, label):
        self.marks.append([label, round(time.perf_counter() - self.t0, 4)])

    def restore(self):
        for owner, attribute, original in reversed(self._patched):
            setattr(owner, attribute, original)
        self._patched.clear()


@contextmanager
def instrumented(clock):
    import hashlib
    import predram_analysis as pre
    import uboot_relocation as reloc
    import uboot_startup as startup
    import unified_boot_chain as chain
    import uboot_analysis as static
    clock.wrap(pre, 'load_image', 'firmware-identity-verification-and-loader-extraction')
    clock.wrap(chain.Release, '__enter__', 'image-open-total (includes verification)')
    clock.wrap(startup.Release, 'execute', 'boot-chain-and-startup-to-B')
    clock.wrap(reloc.Runtime, '__init__', 'policy-transition-and-reference-prediction')
    clock.wrap(reloc.Runtime, 'state_identity', 'checkpoint-state-identity (hashing)')
    clock.wrap(reloc.Runtime, 'evidence', 'evidence-summary')
    clock.wrap(static, 'serial', 'json-serialization')
    original_checkpoint = reloc.Runtime.checkpoint

    def checkpoint(self, name):
        clock.mark(f'checkpoint {reloc.LETTERS[name]} {name} reached')
        original_checkpoint(self, name)
    clock._patched.append((reloc.Runtime, 'checkpoint', original_checkpoint))
    reloc.Runtime.checkpoint = checkpoint
    original_return = reloc.Runtime._dispatch_return

    def dispatch_return(self, uc, address, size, user):
        label = self.active['label'] if self.active else None
        original_return(self, uc, address, size, user)
        if label:
            clock.mark(f'slot {label} returned')
    clock._patched.append((reloc.Runtime, '_dispatch_return', original_return))
    reloc.Runtime._dispatch_return = dispatch_return
    try:
        yield clock
    finally:
        clock.restore()
    del hashlib


def _execute(name, firmware_dir):
    kind, release, scenario, through, _ = WORKLOADS[name]
    if kind == 'verify':
        import predram_analysis as pre
        pre.load_image(Path(firmware_dir) / f'{release}.img')
        return dict(outcome='verified')
    if kind == 'unittest':
        import unittest
        env = dict(os.environ)
        os.environ.pop('ATM_FIRMWARE_DIR', None)
        sys.path.insert(0, str(TOOLS.parent / 'tests'))
        suite = unittest.defaultTestLoader.loadTestsFromName(scenario.removeprefix('tests.'))
        result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
        os.environ.clear()
        os.environ.update(env)
        return dict(outcome='ok' if result.wasSuccessful() else 'failed', tests=result.testsRun,
                    skipped=len(result.skipped))
    import uboot_relocation as reloc
    import uboot_startup as startup
    if kind == 'startup':
        with startup.Release(firmware_dir, release) as fw:
            st, failure = fw.execute(startup.SCENARIOS[scenario], through=startup.CHECKPOINTS[1])
            # The reached checkpoint identities are the startup products; identical_result compares them, not only
            # arrival at the boundary.
            return dict(outcome=(st.terminal or {}).get('outcome') if st else 'failed',
                        checkpoints={k: v['sha256'] for k, v in sorted(st.checkpoints.items())} if st else None)
    if through is not None:
        base = reloc.SCENARIOS[scenario]
        reloc.SCENARIOS[scenario] = reloc.Scenario(base.name, startup=base.startup, control=base.control,
                                                   budget=base.budget, through=through)
    result = reloc.observe(firmware_dir, release, scenario)
    return dict(outcome=result['terminal']['outcome'], blocks=result.get('blocks'),
                block_trace_sha256=result.get('block_trace_sha256'),
                cpu_write_trace_sha256=result.get('cpu_write_trace_sha256'),
                mmio_trace_sha256=result.get('mmio_trace_sha256'),
                checkpoints={k: v['sha256'] for k, v in (result.get('checkpoints') or {}).items()})


def measure_child(name, firmware_dir, profile=False, profile_out=None):
    """Run one workload in this (child) process; return the measurement record."""
    clock = PhaseClock()
    start_wall, start_cpu = time.perf_counter(), time.process_time()
    profiler = cProfile.Profile() if profile else None
    with instrumented(clock):
        if profiler:
            profiler.enable()
        outcome = _execute(name, firmware_dir)
        if profiler:
            profiler.disable()
    wall, cpu = time.perf_counter() - start_wall, time.process_time() - start_cpu
    record = dict(workload=name, description=WORKLOADS[name][4], wall_seconds=round(wall, 3),
                  cpu_seconds=round(cpu, 3), peak_rss_mib=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                                                                 / 1024, 1),
                  phases={k: dict(seconds=round(v, 3), calls=clock.counts[k]) for k, v in sorted(clock.totals.items())},
                  timeline=clock.marks, result=outcome, profiled=profile)
    if profiler:
        stream = io.StringIO()
        stats = pstats.Stats(profiler, stream=stream)
        stats.sort_stats('tottime').print_stats(30)
        record['profile_top_tottime'] = stream.getvalue().splitlines()[:60]
        if profile_out:
            stats.dump_stats(profile_out)
    return record


def measure(name, firmware_dir, profile=False, profile_out=None):
    """Fork a child so each measurement has its own peak RSS and fresh interpreter state."""
    if 'fork' not in __import__('multiprocessing').get_all_start_methods():
        return measure_child(name, firmware_dir, profile, profile_out)
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read)
        try:
            data = json.dumps(measure_child(name, firmware_dir, profile, profile_out)).encode()
        except BaseException as error:  # report, never hang the parent
            data = json.dumps(dict(workload=name, error=f'{type(error).__name__}: {error}')).encode()
        with os.fdopen(write, 'wb') as out:
            out.write(data)
        os._exit(0)
    os.close(write)
    with os.fdopen(read, 'rb') as stream:
        data = stream.read()
    os.waitpid(pid, 0)
    return json.loads(data)


def host():
    from importlib.metadata import version
    info = dict(platform=platform.platform(), python=platform.python_version(), machine=platform.machine(),
                cpus=os.cpu_count(), usable_cpus=len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity')
                else os.cpu_count())
    try:
        quota = Path('/sys/fs/cgroup/cpu.max').read_text().split()
        info['cgroup_cpu_max'] = ' '.join(quota)
    except OSError:
        pass
    try:
        info['mem_total_mib'] = int(next(line for line in Path('/proc/meminfo').read_text().splitlines()
                                         if line.startswith('MemTotal')).split()[1]) // 1024
    except (OSError, StopIteration):
        pass
    for name in ('unicorn', 'capstone'):
        try:
            info[name] = version(name)
        except Exception:
            info[name] = None
    try:
        import subprocess
        info['revision'] = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=TOOLS.parent, capture_output=True,
                                          text=True).stdout.strip()
        info['dirty'] = bool(subprocess.run(['git', 'status', '--porcelain', '--', 'tools'], cwd=TOOLS.parent,
                                            capture_output=True, text=True).stdout.strip())
    except OSError:
        pass
    return info


def compare(before, after):
    """Pair workloads by name over *all* their samples (``--repeat``): report median wall/CPU/RSS before and after,
    the sample counts, and ``identical_result`` only when every sample on both sides has the same result digest."""
    from statistics import median

    def samples(report):
        out = {}
        for row in report['measurements']:
            out.setdefault(row['workload'], []).append(row)
        return out
    a, b = samples(before), samples(after)
    rows = []
    for name, new in b.items():
        old = a.get(name)
        if not old or any('error' in r for r in old + new):
            continue
        wall_a, wall_b = median(r['wall_seconds'] for r in old), median(r['wall_seconds'] for r in new)
        digests = {repr(r['result']) for r in old + new}
        rows.append(dict(workload=name, before_samples=len(old), after_samples=len(new),
                         before_wall=wall_a, after_wall=wall_b,
                         wall_speedup=round(wall_a / wall_b, 2) if wall_b else None,
                         before_cpu=median(r['cpu_seconds'] for r in old),
                         after_cpu=median(r['cpu_seconds'] for r in new),
                         before_rss=max(r['peak_rss_mib'] for r in old), after_rss=max(r['peak_rss_mib'] for r in new),
                         identical_result=len(digests) == 1,
                         profiled=any(r.get('profiled') for r in old + new)))
    return dict(before_host=before.get('host'), after_host=after.get('host'), rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('list')
    run = sub.add_parser('run')
    run.add_argument('workloads', nargs='+', choices=WORKLOADS)
    run.add_argument('--firmware-dir', type=Path, default=os.getenv('ATM_FIRMWARE_DIR'))
    run.add_argument('--repeat', type=int, default=1)
    run.add_argument('--profile', action='store_true', help='cProfile (slows execution; reported separately)')
    run.add_argument('--profile-out', type=Path)
    run.add_argument('--label', default='')
    run.add_argument('--output', type=Path)
    cmp = sub.add_parser('compare')
    cmp.add_argument('before', type=Path)
    cmp.add_argument('after', type=Path)
    args = parser.parse_args()
    if args.command == 'list':
        for name, (kind, release, scenario, through, text) in WORKLOADS.items():
            print(f'{name:32} {kind:10} {release or "-":15} {scenario or "-":28} {through or "-":28} {text}')
        return
    if args.command == 'compare':
        print(json.dumps(compare(json.loads(args.before.read_text()), json.loads(args.after.read_text())), indent=1))
        return
    needs = [w for w in args.workloads if WORKLOADS[w][0] not in ('unittest',)]
    if needs and not args.firmware_dir:
        parser.error('set ATM_FIRMWARE_DIR or pass --firmware-dir')
    rows = []
    for name in args.workloads:
        for i in range(args.repeat):
            row = measure(name, args.firmware_dir, args.profile, args.profile_out)
            row['repeat'] = i
            rows.append(row)
            print(json.dumps({k: row.get(k) for k in ('workload', 'repeat', 'wall_seconds', 'cpu_seconds',
                                                      'peak_rss_mib', 'error')}), file=sys.stderr, flush=True)
    doc = dict(kind='research-benchmark', nondeterministic=True, label=args.label, host=host(), measurements=rows)
    text = json.dumps(doc, indent=1, sort_keys=True) + '\n'
    if args.output:
        args.output.write_text(text)
    else:
        print(text, end='')


if __name__ == '__main__':
    main()
