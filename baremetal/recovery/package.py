#!/usr/bin/env python3
"""Recovery qualification package (PR #12 part 4): profile R only, no Linux payload.

    python baremetal/recovery/package.py build   [--out build/recovery-qualification]
    python baremetal/recovery/package.py compare DIR_A DIR_B [--json FILE]
    python baremetal/recovery/package.py verify  [--out build/recovery-qualification]
    python baremetal/recovery/package.py tested  [--rev b52ba6e...] [--json FILE]   # rebuild the tested r3 image

The corrective recovery image (rcv-diag-1) is built from the current stage sources by baremetal/recovery/build.py
(same compiler, flags, static checks and composite format as Part 3) and packaged on its own, so the operator can
download one small artifact that contains nothing but the recovery-only uImage. Profile R carries no payload: the
stage descriptor says payload kind 0, and prepare-recovery (baremetal/card.py) refuses any other image.

The package is NOT approved for physical execution. baremetal/recovery/approval-request-rq.json names the exact
uImage SHA-256 the owner may approve (inactive until `ATM7039S-BareMetal.cmd approve-recovery`).

`tested` rebuilds the physically tested image (recovery build r3-072b7b9f1b82a, revision b52ba6e) from Git history
with the historical build script, and checks it against the recorded SHA-256. Its output is used by the tests to
execute the exact tested binary under the documented PMIC pending-flag model.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DEFAULT_OUT = ROOT / 'build' / 'recovery-qualification'
PACKAGE_KIND = 'recovery-qualification'
DIAG_FORMAT = 'rcv-diag-1'
WARNING = ('NOT APPROVED FOR PHYSICAL EXECUTION (ATM7039S PR #12 part 4 recovery qualification image; the owner '
           'approves one exact uImage SHA-256 with ATM7039S-BareMetal.cmd approve-recovery)')
TESTED = dict(revision='b52ba6e7784d90e561acd9d8c4ce96f3aa44c762', part3_build='p3-2a1a244fb5f8d',
              recovery_build='r3-072b7b9f1b82a', image_name='ATM7039S part3 R',
              stage_sha256='0b39fc1ee73471e28e2d38c5a758c41c742b72891e35f579e0f2a44c1efd4565',
              uimage_sha256='2d211b0a745fb239ff772ba701a50b198abec318db953fcc9d3fc3babf623c46', uimage_size=42752,
              ctl2_config_mask='0x1fff')


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def _load_build():
    spec = importlib.util.spec_from_file_location('atm7039s_recovery_build_pkg', HERE / 'build.py')
    rb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rb)
    return rb


def image_name(build_id):
    return f'ATM7039S R {build_id}'          # <= 32 bytes; the original U-Boot prints it before the jump


def build(out=DEFAULT_OUT):
    out = Path(out).resolve()
    print(WARNING)
    rb = _load_build()
    if rb.inventory.main([]) != 0:
        raise SystemExit('recovery inventory stale')
    sdir = out / 'stage'
    stages, _ = rb.build_stage(sdir, ('R',))
    st = stages['R']
    (sdir / 'stage-manifest.json').write_text(json.dumps(stages, indent=1, sort_keys=True) + '\n')
    print(f'[1/3] stage R {st["stage"]["size"]} bytes {st["stage"]["sha256"]} ({st["build_id"]}); static checks PASS')
    img, lay = rb.compose('R', (sdir / 'rcv-R.bin').read_bytes(), st, None, None, name=image_name(st['build_id']))
    if lay['payload'] is not None:
        raise SystemExit('profile R must not carry a payload')
    bdir = out / 'R' / 'boot'
    bdir.mkdir(parents=True, exist_ok=True)
    (bdir / 'uImage').write_bytes(img)
    (bdir / 'NOT-APPROVED-FOR-PHYSICAL-EXECUTION.txt').write_text(WARNING + '\n')
    print(f'[2/3] uImage {len(img)} bytes {sha256(img)}')
    pid = 'rq-' + sha256(json.dumps(dict(stage=st['stage']['sha256'], image=sha256(img), build=st['build_id']),
                                    sort_keys=True).encode())[:13]
    clang = rb.run([rb.tool('clang'), '--version']).splitlines()[0]
    lld = rb.run([rb.tool('ld.lld'), '--version']).splitlines()[0]
    man = dict(
        schema_version=1, id='atm7039s-recovery-qualification-package', package=PACKAGE_KIND, warning=WARNING,
        build_identity=pid, diagnostic_format=DIAG_FORMAT,
        repository=dict(revision=subprocess.run(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], capture_output=True,
                                                text=True).stdout.strip() or None),
        toolchain=dict(clang=clang, lld=lld, cflags=rb.CFLAGS),
        recovery=dict(build_identity=st['build_id'], timeout_ms=rb.TIMEOUT_MS, stages={'R': dict(
            size=st['stage']['size'], sha256=st['stage']['sha256'])}, inventory_tag=st['inventory_tag']),
        profiles=[dict(id='R', built=True, name='Recovery qualification (corrective, rcv-diag-1)',
                       purpose='Recovery-stage qualification only. No Linux payload. Confirmed press -> INERT HALT; '
                               'no press -> PMIC power-down at 0 s; input failure -> 3 s diagnostic screen, then '
                               'the same power-down.',
                       physical_execution='NOT APPROVED', stage_profile='R', recovery_build=st['build_id'],
                       stage_sha256=st['stage']['sha256'], composite=lay,
                       boot_files={'uImage': dict(size=len(img), sha256=sha256(img))})],
        differences_from_tested=dict(
            tested=TESTED,
            changes=['SYS_CTL2 configuration mask 0x1fff -> 0x1ffb (bit 2 ONOFF_PRESS_PD is a documented '
                     'write-1-to-clear key-down pending flag, not configuration); bits 14/13/2 reported as pending',
                     'RAM-only power-key sample ring (256 x 28 bytes in stage .bss) and per-sample classification',
                     'live screen rows 24/25: read status, last CTL2, reference, difference, pending bits, separate '
                     'read-error and configuration-change counters',
                     'input failure: classified diagnostic screen with the last 16 samples for 3 s, then the '
                     'unchanged single power-down; timer failure: the same screen without a hold',
                     'INERT HALT screen: press duration, CTL2 at press/release, pending bits, last 5 samples',
                     'uImage name carries the recovery build identity'],
            unchanged=['PMIC transport (diag-2 pmic.c, pinned)', 'power-down gates, writes, order, single attempt',
                       'deadline (default) power-down path', 'release-arm 1 s, press 80 ms..2 s, 3 samples, 5-sample '
                       'invalid limit, 15 s window', 'no Linux payload', 'memory map and static instruction checks']),
        authorization='none: see baremetal/recovery/approval-request-rq.json (inactive)')
    (out / 'profiles.json').write_text(json.dumps(man, indent=1, sort_keys=True) + '\n')
    for extra in ('PHYSICAL-TEST-GUIDE.md', 'approval-request-rq.json'):
        if (HERE / extra).exists():
            shutil.copy2(HERE / extra, out / extra)
    print(f'[3/3] package {pid}: {out}')
    print(WARNING)
    return man


def compare(a, b):
    a, b = Path(a), Path(b)
    rows = []
    for rel in ('R/boot/uImage', 'stage/rcv-R.bin', 'stage/rcv-R.elf'):
        fa, fb = a / rel, b / rel
        rows.append(dict(file=rel, identical=fa.exists() and fb.exists() and fa.read_bytes() == fb.read_bytes(),
                         sha256_a=sha256(fa.read_bytes()) if fa.exists() else None,
                         sha256_b=sha256(fb.read_bytes()) if fb.exists() else None))
    return dict(files=rows, identical=all(r['identical'] for r in rows))


def verify(out=DEFAULT_OUT):
    out = Path(out)
    man = json.loads((out / 'profiles.json').read_text())
    rows = []
    for name, d in man['profiles'][0]['boot_files'].items():
        data = (out / 'R' / 'boot' / name).read_bytes()
        rows.append(dict(check=f'R/{name}', passed=sha256(data) == d['sha256'] and len(data) == d['size']))
    img = (out / 'R' / 'boot' / 'uImage').read_bytes()
    desc = img[64 + 0x400:64 + 0x400 + 20]
    rows.append(dict(check='descriptor: profile R, no payload', passed=desc[:8] == b'A7RCVDSC' and
                     int.from_bytes(desc[12:16], 'little') == 1 and int.from_bytes(desc[16:20], 'little') == 0))
    req = json.loads((HERE / 'approval-request-rq.json').read_text())
    rows.append(dict(check='approval request names this image', passed=req['uImage'] == sha256(img)))
    return rows


def write_request(out=DEFAULT_OUT):
    """(Re)generate the INACTIVE owner approval request for the built package (reviewed commit, never by hand)."""
    man = json.loads((Path(out) / 'profiles.json').read_text())
    prof = man['profiles'][0]
    req = dict(
        schema_version=1, active=False,
        note='INACTIVE approval REQUEST for one exact recovery-only image. It approves nothing by itself. The owner '
             'activates it locally with ATM7039S-BareMetal.cmd approve-recovery, which re-checks the downloaded '
             'image against this SHA-256 and its descriptor (profile R, no payload) and then adds one entry to '
             'approvals.json. It can never approve L0, L1 or L2: the tool accepts only profile R without a payload.',
        profile='R', package=PACKAGE_KIND, package_build=man['build_identity'],
        recovery_build=man['recovery']['build_identity'], diagnostic_format=man['diagnostic_format'],
        files=['uImage'], uImage=prof['boot_files']['uImage']['sha256'], uImage_size=prof['boot_files']['uImage']['size'],
        stage_sha256=prof['stage_sha256'], experiment='Part 4 corrective experiment RQ (phases A-D)',
        procedure='baremetal/recovery/PHYSICAL-TEST-GUIDE.md',
        supersedes_for_testing=dict(recovery_build=TESTED['recovery_build'], uImage=TESTED['uimage_sha256'],
                                    note='historical physically tested image; its approval is not carried over'))
    (HERE / 'approval-request-rq.json').write_text(json.dumps(req, indent=1) + '\n')
    return req


DRIVER = r'''
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location('hist_build', sys.argv[1])
rb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rb)
out = sys.argv[2]
rec, _ = rb.build_stage(out, ('R',))
from pathlib import Path
img, lay = rb.compose('R', (Path(out) / 'rcv-R.bin').read_bytes(), rec['R'], name=sys.argv[3])
(Path(out) / 'R.uimg').write_bytes(img)
print(json.dumps(dict(build_id=rec['R']['build_id'], stage_sha256=rec['R']['stage']['sha256'],
                      uimage_sha256=lay['image_sha256'], uimage_size=lay['image_size'])))
'''


def tested(out, rev=TESTED['revision']):
    """Rebuild the physically tested R image from Git history (historical baremetal/recovery, current unchanged
    diag-2 sources and tools). Returns the result dict; the files are left in `out`."""
    out = Path(out).resolve()
    tree = out / 'tree'
    rdir = tree / 'baremetal' / 'recovery'
    rdir.mkdir(parents=True, exist_ok=True)
    names = subprocess.run(['git', '-C', str(ROOT), 'ls-tree', '--name-only', rev, 'baremetal/recovery/'],
                           capture_output=True, text=True)
    if names.returncode:
        raise RuntimeError(f'revision {rev} not available in this clone (fetch the full history): {names.stderr}')
    for n in names.stdout.split():
        data = subprocess.run(['git', '-C', str(ROOT), 'show', f'{rev}:{n}'], capture_output=True, check=True).stdout
        (tree / n).write_bytes(data)
    for link in ('baremetal/diag', 'tools'):
        dst = tree / link
        if not dst.exists():
            os.symlink(ROOT / link, dst, target_is_directory=True)
    (out / 'driver.py').write_text(DRIVER)
    r = subprocess.run([sys.executable, str(out / 'driver.py'), str(rdir / 'build.py'), str(out / 'stage'),
                        TESTED['image_name']], capture_output=True, text=True, cwd=str(out))
    if r.returncode:
        raise RuntimeError(f'historical build failed:\n{r.stdout}{r.stderr}')
    res = json.loads(r.stdout.strip().splitlines()[-1])
    res.update(revision=rev, image=str(out / 'stage' / 'R.uimg'), elf=str(out / 'stage' / 'rcv-R.elf'),
               matches_physically_tested=res['uimage_sha256'] == TESTED['uimage_sha256'] and
               res['build_id'] == TESTED['recovery_build'] and res['stage_sha256'] == TESTED['stage_sha256'])
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build')
    b.add_argument('--out', type=Path, default=DEFAULT_OUT)
    c = sub.add_parser('compare')
    c.add_argument('a', type=Path)
    c.add_argument('b', type=Path)
    c.add_argument('--json', type=Path)
    v = sub.add_parser('verify')
    v.add_argument('--out', type=Path, default=DEFAULT_OUT)
    w = sub.add_parser('write-request', help='regenerate the inactive approval request from a built package')
    w.add_argument('--out', type=Path, default=DEFAULT_OUT)
    t = sub.add_parser('tested')
    t.add_argument('--rev', default=TESTED['revision'])
    t.add_argument('--out', type=Path, default=ROOT / 'build' / 'recovery-tested')
    t.add_argument('--json', type=Path)
    a = ap.parse_args(argv)
    if a.cmd == 'build':
        build(a.out)
        return 0
    if a.cmd == 'compare':
        r = compare(a.a, a.b)
        if a.json:
            a.json.write_text(json.dumps(r, indent=1) + '\n')
        for x in r['files']:
            print(('IDENTICAL ' if x['identical'] else 'DIFFERENT ') + x['file'])
        print('IDENTICAL' if r['identical'] else 'DIFFERENT')
        return 0 if r['identical'] else 1
    if a.cmd == 'write-request':
        r = write_request(a.out)
        print(f'wrote {HERE / "approval-request-rq.json"} (inactive) for uImage {r["uImage"]}')
        return 0
    if a.cmd == 'verify':
        rows = verify(a.out)
        for r in rows:
            print(('PASS ' if r['passed'] else 'FAIL ') + r['check'])
        return 0 if all(r['passed'] for r in rows) else 1
    with tempfile.TemporaryDirectory() if a.out is None else _nullcontext(a.out) as d:
        r = tested(d, a.rev)
    text = json.dumps(r, indent=1)
    if a.json:
        a.json.write_text(text + '\n')
    print(text)
    return 0 if r['matches_physically_tested'] else 1


class _nullcontext:
    def __init__(self, v):
        self.v = v

    def __enter__(self):
        return self.v

    def __exit__(self, *a):
        return False


if __name__ == '__main__':
    sys.exit(main())
