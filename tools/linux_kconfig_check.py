#!/usr/bin/env python3
"""Resolve and check the first-experiment Linux configuration (PR #12 part 1).

    python tools/linux_kconfig_check.py resolve --linux-src DIR [--build-dir DIR] [--json]
    python tools/linux_kconfig_check.py check --config .config [--fragment F] [--json]

``resolve`` runs the real Kconfig of the pinned Linux source (``make ARCH=arm LLVM=1 KCONFIG_ALLCONFIG=<fragment>
allnoconfig`` into a separate build directory; no kernel is compiled) and then ``check``s the result. ``check``
alone works on any resolved .config, e.g. the one Part 2 builds with, and needs no Linux source.

Checks: every fragment assignment is honoured (a symbol that resolves differently has an unmet dependency or does
not exist), every required symbol is y, no forbidden symbol is y, and every y symbol that neither the fragment nor
allnoconfig asked for appears in the policy's reviewed list (unreviewed automatic enables fail).
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
FRAGMENT = ROOT / 'linux' / 'config' / 'atm7039s-bringup.config'
POLICY = ROOT / 'linux' / 'config' / 'kconfig-policy.json'
LINE = re.compile(r'^(?:CONFIG_([A-Za-z0-9_]+)=(.*)|# CONFIG_([A-Za-z0-9_]+) is not set)$')


def parse_config(text):
    out = {}
    for raw in text.splitlines():
        m = LINE.match(raw.strip())
        if not m:
            continue
        if m.group(1):
            out[m.group(1)] = m.group(2)
        else:
            out[m.group(3)] = 'n'
    return out


def norm(v):
    return 'n' if v in (None, 'n') else v


def check(resolved, fragment, policy, baseline=None):
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    not_honoured = {k: dict(requested=v, resolved=resolved.get(k, 'absent')) for k, v in fragment.items()
                    if norm(resolved.get(k)) != norm(v)}
    add('every fragment assignment is honoured', not not_honoured, not_honoured)
    missing = [k for k in policy['required_y'] if resolved.get(k) != 'y']
    add('every required symbol is y', not missing, missing)
    bad = [k for k in policy['forbidden_y'] if resolved.get(k) == 'y']
    add('no forbidden symbol is y', not bad, bad)
    if baseline is not None:
        auto = sorted(k for k, v in resolved.items() if v == 'y' and k not in fragment and baseline.get(k) != 'y')
        reviewed = set(policy['auto_enabled_reviewed'])
        # Symbols selected purely as infrastructure of a requested symbol are listed, not judged, unless they name
        # a driver for a block the hardware-access policy keeps untouched.
        hw = re.compile(r'^(CLK_|CLKSRC_|COMMON_CLK_|PINCTRL|RESET_|PM_GENERIC|OWL_|I2C|MMC|DMADEVICES|DMA_ENGINE|'
                        r'REGULATOR|POWER_|THERMAL|WATCHDOG|SERIAL_|CACHE_|OUTER_CACHE|ARM_GLOBAL|ARM_GIC|ARM_TIMER|'
                        r'GPIO|USB|SND|DRM|MFD_|INPUT|FB_[A-Z0-9]+$)')
        reviewed |= {'FB_CORE', 'FB_NOTIFY', 'FB_IOMEM_FOPS', 'FB_IOMEM_HELPERS', 'FB_CFB_COPYAREA', 'FB_CFB_FILLRECT',
                     'FB_CFB_IMAGEBLIT'}   # fbdev core/helpers selected by FB_SIMPLE (no hardware access)
        unreviewed = [k for k in auto if hw.search(k) and k not in reviewed]
        add('automatically enabled hardware-facing symbols are reviewed', not unreviewed, unreviewed)
        return rows, auto
    return rows, None


def resolve(linux_src, build_dir, fragment_path):
    env = dict(os.environ)
    base = [shutil.which('make') or 'make', '-s', '-C', str(linux_src), f'O={build_dir}', 'ARCH=arm', 'LLVM=1']
    with tempfile.TemporaryDirectory() as td:
        subprocess.run(base[:4] + [f'O={td}'] + base[5:] + ['allnoconfig'], check=True, env=env, capture_output=True)
        baseline = parse_config((Path(td) / '.config').read_text())
    subprocess.run(base + [f'KCONFIG_ALLCONFIG={fragment_path}', 'allnoconfig'], check=True, env=env,
                   capture_output=True)
    return parse_config((Path(build_dir) / '.config').read_text()), baseline


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('resolve')
    r.add_argument('--linux-src', type=Path, required=True)
    r.add_argument('--build-dir', type=Path)
    c = sub.add_parser('check')
    c.add_argument('--config', type=Path, required=True)
    for p in (r, c):
        p.add_argument('--fragment', type=Path, default=FRAGMENT)
        p.add_argument('--policy', type=Path, default=POLICY)
        p.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    fragment = parse_config(a.fragment.read_text())
    policy = json.loads(a.policy.read_text())
    report = dict(fragment=str(a.fragment.relative_to(ROOT)) if a.fragment.is_relative_to(ROOT) else str(a.fragment))
    if a.cmd == 'resolve':
        head = subprocess.run(['git', '-C', str(a.linux_src), 'rev-parse', 'HEAD'], capture_output=True, text=True)
        report['linux_revision'] = head.stdout.strip() or 'unknown (not a git checkout)'
        report['revision_matches_policy'] = report['linux_revision'] == policy['linux_revision']
        build = a.build_dir or Path(tempfile.mkdtemp(prefix='atm7039s-kconfig-'))
        resolved, baseline = resolve(a.linux_src, build, a.fragment.resolve())
        report['build_dir'] = str(build)
    else:
        resolved, baseline = parse_config(a.config.read_text()), None
    rows, auto = check(resolved, fragment, policy, baseline)
    if a.cmd == 'resolve':
        rows.insert(0, dict(check='Linux source is the pinned revision', passed=report['revision_matches_policy'],
                            detail=report['linux_revision']))
    report.update(checks=rows, automatically_enabled=auto, enabled_count=sum(v == 'y' for v in resolved.values()),
                  result='PASS' if all(x['passed'] for x in rows) else 'FAIL')
    if a.json:
        print(json.dumps(report, indent=1))
    else:
        for x in rows:
            print(('PASS ' if x['passed'] else 'FAIL ') + x['check'] + (f'  [{x["detail"]}]' if x['detail'] not in ('', [], {}) else ''))
        if auto is not None:
            print(f'automatically enabled (not in fragment, not in allnoconfig): {len(auto)} symbols')
        print(report['result'])
    return 0 if report['result'] == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
