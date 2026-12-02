#!/usr/bin/env python3
"""Reproducible build of the ATM7039S experimental Linux image set (PR #12 part 2).

    python tools/linux_build.py build   [--out DIR] [--src DIR] [--clean] [--jobs N] [--allow-toolchain-mismatch]
    python tools/linux_build.py fetch   [--src DIR]
    python tools/linux_build.py verify  [--out DIR]
    python tools/linux_build.py compare DIR_A DIR_B [--json FILE]
    python tools/linux_build.py check-reference [--out DIR] [--reference evidence/linux/part2-build-manifest.json]
    python tools/linux_build.py toolchain

NOT APPROVED FOR PHYSICAL EXECUTION: the outputs are development artifacts until Part 3 establishes an approved
physical test procedure (PB-1). Nothing here touches a microSD card or the handheld.

Inputs are fixed by linux/build-lock.json (Linux commit and tree, toolchain identity, reproducibility environment),
linux/config/atm7039s-bringup.config, linux/dts/, linux/initramfs/ and linux/boot/uEnv.txt. Stages, each logged to
<out>/logs/<stage>.log with progress lines on the terminal:

  1 toolchain   identity of clang, ld.lld, llvm-objcopy, dtc, make (mismatch = error unless explicitly allowed)
  2 source      fetch (exact object) or reuse the cached checkout; verify commit, tree and a clean worktree
  3 configure   allnoconfig + fragment into <out>/kernel; tools/linux_kconfig_check.py on the real .config
  4 kernel      make zImage (incremental unless --clean)
  5 headers     make headers (UAPI for nolibc)
  6 init        clang -static against tools/include/nolibc -> <out>/initramfs/init
  7 initramfs   deterministic newc + gzip (tools/initramfs.py)
  8 dtb         dtc + tools/linux_dt_check.py on the compiled blob
  9 images      uImage, ramdisk.img (legacy headers, tools/legacy_uimage.py), kernel.dtb, uEnv.txt in <out>/boot
 10 validate    artifact inspection, uImage/initramfs checks, memory layout from the real artifacts
 11 manifest    <out>/manifest.json: every input and output hash, sizes, toolchain, validation, limitations

<out>/BUILD-INCOMPLETE exists while a build runs and is removed only after the manifest is written; ``verify``
refuses such a directory. Kernel objects stay in <out>/kernel for incremental rebuilds; ``--clean`` removes <out>.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
import zlib

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import initramfs  # noqa: E402
import legacy_uimage  # noqa: E402

LOCK = ROOT / 'linux' / 'build-lock.json'
FRAGMENT = ROOT / 'linux' / 'config' / 'atm7039s-bringup.config'
POLICY = ROOT / 'linux' / 'config' / 'kconfig-policy.json'
DTS = ROOT / 'linux' / 'dts' / 'atm7039s-rg35xx.dts'
DTSI = ROOT / 'linux' / 'dts' / 'atm7039s.dtsi'
INIT_C = ROOT / 'linux' / 'initramfs' / 'init.c'
CONTENTS = ROOT / 'linux' / 'initramfs' / 'contents.json'
UENV = ROOT / 'linux' / 'boot' / 'uEnv.txt'
DEFAULT_OUT = ROOT / 'build' / 'linux'
DEFAULT_SRC = ROOT / 'build' / 'cache' / 'linux-src'
REFERENCE = ROOT / 'evidence' / 'linux' / 'part2-build-manifest.json'
# Files whose bytes determine the outputs: their digests form the build identity.
IDENTITY_INPUTS = [LOCK, FRAGMENT, DTS, DTSI, INIT_C, CONTENTS, UENV, ROOT / 'tools' / 'linux_build.py',
                   ROOT / 'tools' / 'initramfs.py', ROOT / 'tools' / 'legacy_uimage.py']
BOOT_FILES = ('uImage', 'ramdisk.img', 'kernel.dtb', 'uEnv.txt')
STAGES = ('toolchain', 'source', 'configure', 'kernel', 'headers', 'init', 'initramfs', 'dtb', 'images', 'validate',
          'manifest')
WARNING = 'NOT APPROVED FOR PHYSICAL EXECUTION (ATM7039S PR #12 part 2 development artifact; see PB-1)'


class BuildError(RuntimeError):
    pass


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def file_sha(p):
    return sha256(Path(p).read_bytes())


def rel(p):
    p = Path(p)
    return str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p)


def load_lock():
    return json.loads(LOCK.read_text())


class Progress:
    def __init__(self, out):
        self.t0 = time.monotonic()
        self.logs = Path(out) / 'logs'
        self.logs.mkdir(parents=True, exist_ok=True)
        self.stage = None

    def begin(self, name):
        self.stage = name
        n = STAGES.index(name) + 1
        print(f'[{n:2}/{len(STAGES)}] {name:<10} ... ({self.elapsed()})', flush=True)

    def note(self, text):
        print(f'        {text}', flush=True)

    def elapsed(self):
        s = int(time.monotonic() - self.t0)
        return f'{s // 60}m{s % 60:02d}s elapsed'

    def run(self, cmd, cwd=None, env=None, log=None, heartbeat=15):
        """Run a command, streaming its output to a log file with periodic activity lines on the terminal."""
        log = self.logs / f'{log or self.stage}.log'
        with open(log, 'a') as fh:
            fh.write('$ ' + ' '.join(map(str, cmd)) + '\n')
            fh.flush()
            p = subprocess.Popen([str(c) for c in cmd], cwd=cwd, env=env, stdout=fh, stderr=subprocess.STDOUT)
            last = time.monotonic()
            while p.poll() is None:
                time.sleep(0.5)
                if time.monotonic() - last >= heartbeat:
                    last = time.monotonic()
                    print(f'        still running ({self.elapsed()}; log {rel(log)}: {log.stat().st_size} bytes)',
                          flush=True)
        if p.returncode:
            tail = log.read_text(errors='replace').splitlines()[-25:]
            raise BuildError(f'{self.stage}: command failed ({p.returncode}): {" ".join(map(str, cmd[:6]))} ...\n'
                             + '\n'.join('    ' + t for t in tail) + f'\n  full log: {rel(log)}')
        return log


def tool_identity(name):
    exe = shutil.which(name)
    if exe is None:
        return None
    try:
        out = subprocess.run([exe, '--version'], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    if name == 'llvm-objcopy':
        lines = [x for x in lines if 'version' in x.lower()] or lines
    return dict(path=exe, first_line=lines[0] if lines else '', resolved=os.path.realpath(exe))


def apt_versions(packages):
    try:
        out = subprocess.run(['dpkg-query', '-W', '-f=${Package} ${Version}\\n', *packages], capture_output=True,
                             text=True).stdout
    except OSError:
        return {}
    return dict(line.split(' ', 1) for line in out.splitlines() if ' ' in line)


def check_toolchain(lock):
    want = lock['toolchain']['identity']
    found, mismatches = {}, {}
    for name, expected in want.items():
        ident = tool_identity(name)
        found[name] = ident
        if ident is None:
            mismatches[name] = dict(expected=expected, found='missing')
        elif not ident['first_line'].startswith(expected) and expected not in ident['first_line']:
            mismatches[name] = dict(expected=expected, found=ident['first_line'])
    found['apt_packages'] = apt_versions(list(lock['toolchain']['apt_packages']))
    apt_diff = {k: dict(expected=v, found=found['apt_packages'].get(k)) for k, v in
                lock['toolchain']['apt_packages'].items() if found['apt_packages'] and found['apt_packages'].get(k) != v}
    found['python'] = platform.python_version()
    found['zlib'] = dict(compile=zlib.ZLIB_VERSION, runtime=zlib.ZLIB_RUNTIME_VERSION)
    found['host'] = dict(system=platform.system(), machine=platform.machine(), release=platform.release(),
                         os_release=_os_release())
    return found, mismatches, apt_diff


def _os_release():
    try:
        kv = dict(line.split('=', 1) for line in Path('/etc/os-release').read_text().splitlines() if '=' in line)
        return kv.get('PRETTY_NAME', '').strip('"')
    except OSError:
        return 'unknown'


def git(src, *args, check=True):
    p = subprocess.run(['git', '-C', str(src), *args], capture_output=True, text=True)
    if check and p.returncode:
        raise BuildError(f'git {" ".join(args)} failed: {p.stderr.strip()}')
    return p.stdout.strip()


def fetch_source(src, lock, progress=print):
    """Exact-object fetch of the pinned commit; returns the verified source description."""
    pin = lock['sources']['linux']
    src = Path(src)
    if not (src / '.git').exists():
        partial = src.with_name(src.name + '.partial')
        if partial.exists():
            shutil.rmtree(partial)
        partial.mkdir(parents=True)
        progress(f'fetching {pin["repository"]} {pin["commit"]} (depth 1, ~250 MB) ...')
        subprocess.run(['git', 'init', '-q', str(partial)], check=True)
        p = subprocess.run(['git', '-C', str(partial), 'fetch', '-q', '--depth', '1', pin['repository'], pin['commit']])
        if p.returncode:
            raise BuildError('source fetch failed (network or repository unavailable); nothing was left in place')
        subprocess.run(['git', '-C', str(partial), '-c', 'advice.detachedHead=false', 'checkout', '-q', 'FETCH_HEAD'],
                       check=True)
        partial.rename(src)          # only a complete checkout ever appears at the final path
    return verify_source(src, lock)


def verify_source(src, lock):
    pin = lock['sources']['linux']
    head = git(src, 'rev-parse', 'HEAD')
    tree = git(src, 'rev-parse', 'HEAD^{tree}')
    if head != pin['commit']:
        raise BuildError(f'Linux source at {src} is {head}, not the pinned {pin["commit"]}')
    if tree != pin['tree']:
        raise BuildError(f'Linux tree {tree} differs from the pinned {pin["tree"]}')
    dirty = git(src, 'status', '--porcelain', '--untracked-files=no')
    if dirty:
        raise BuildError(f'Linux worktree has local modifications:\n{dirty[:2000]}')
    if lock['sources']['patches']['applied']:
        raise BuildError('patches are listed in the lock file but patch application is not implemented')
    version = {}
    for line in (Path(src) / 'Makefile').read_text().splitlines()[:6]:
        if ' = ' in line:
            k, v = line.split(' = ', 1)
            version[k.strip()] = v.strip()
    return dict(path=str(src), commit=head, tree=tree, clean=True,
                makefile_version='.'.join(version.get(k, '?') for k in ('VERSION', 'PATCHLEVEL', 'SUBLEVEL')))


def input_digests():
    return {rel(p): file_sha(p) for p in IDENTITY_INPUTS}


def build_identity(lock, digests):
    """'l2-' + 13 hex digits of SHA-256 over the pinned source identity and every identity input digest."""
    canon = json.dumps(dict(linux=lock['sources']['linux']['commit'], tree=lock['sources']['linux']['tree'],
                            inputs=digests), sort_keys=True).encode()
    return 'l2-' + sha256(canon)[:13]


def make_env(lock, build_id):
    env = dict(os.environ)
    env.update(lock['reproducibility']['environment'])
    env['KBUILD_BUILD_VERSION'] = build_id
    for k in ('KCONFIG_CONFIG', 'KBUILD_OUTPUT', 'CROSS_COMPILE', 'CC', 'LD', 'KCFLAGS', 'KCPPFLAGS', 'KAFLAGS'):
        env.pop(k, None)
    return env


def make_cmd(src, kdir, *targets, jobs=None):
    cmd = ['make', '-C', str(src), f'O={kdir}', 'ARCH=arm', 'LLVM=1']
    cmd += [f'{k}={v}' for k, v in sorted(load_lock()['reproducibility']['make_variables'].items())]
    if jobs:
        cmd.append(f'-j{jobs}')
    return cmd + list(targets)


def count_warnings(log):
    lines = Path(log).read_text(errors='replace').splitlines()
    return [x for x in lines if 'warning:' in x.lower()]


def build(out, src, jobs, clean=False, allow_mismatch=False):
    lock = load_lock()
    out = Path(out).resolve()
    if clean and out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    marker = out / 'BUILD-INCOMPLETE'
    marker.write_text(f'build started {datetime.datetime.now(datetime.timezone.utc).isoformat()}\n')
    (out / 'manifest.json').unlink(missing_ok=True)
    pr = Progress(out)
    for f in pr.logs.glob('*.log'):
        f.unlink()
    print(WARNING)

    pr.begin('toolchain')
    tools, mismatches, apt_diff = check_toolchain(lock)
    for k, v in tools.items():
        if isinstance(v, dict) and 'first_line' in v:
            pr.note(f'{k}: {v["first_line"]}')
    if mismatches and not allow_mismatch:
        raise BuildError('toolchain differs from linux/build-lock.json: '
                         + json.dumps(mismatches, indent=1) + '\n(--allow-toolchain-mismatch records it instead)')
    if apt_diff:
        pr.note(f'apt package versions differ from the lock: {apt_diff}')

    pr.begin('source')
    source = fetch_source(src, lock, pr.note)
    pr.note(f'Linux {source["makefile_version"]} commit {source["commit"]} tree {source["tree"]} (clean)')
    digests = input_digests()
    build_id = build_identity(lock, digests)
    env = make_env(lock, build_id)
    pr.note(f'build identity {build_id}')

    kdir = out / 'kernel'
    kdir.mkdir(exist_ok=True)
    pr.begin('configure')
    pr.run(make_cmd(src, kdir, f'KCONFIG_ALLCONFIG={FRAGMENT}', 'allnoconfig'), env=env)
    base_dir = out / 'kconfig-allnoconfig'
    shutil.rmtree(base_dir, ignore_errors=True)
    pr.run(make_cmd(src, base_dir, 'allnoconfig'), env=env)
    import linux_kconfig_check as kc
    resolved = kc.parse_config((kdir / '.config').read_text())
    baseline = kc.parse_config((base_dir / '.config').read_text())
    shutil.rmtree(base_dir, ignore_errors=True)
    krows, auto = kc.check(resolved, kc.parse_config(FRAGMENT.read_text()), json.loads(POLICY.read_text()), baseline)
    want = lock['reproducibility']['expected_toolchain_probes']
    probes = {k: dict(expected=v, resolved=resolved.get(k, 'n')) for k, v in want.items()
              if resolved.get(k, 'n') != v}
    krows.append(dict(check='toolchain probe symbols in .config are the pinned values (no host rustc/pahole leak)',
                      passed=not probes, detail=probes))
    for r in krows:
        pr.note(('PASS ' if r['passed'] else 'FAIL ') + r['check'])
    if not all(r['passed'] for r in krows):
        raise BuildError('the resolved .config violates linux/config/kconfig-policy.json; not compiling')

    pr.begin('kernel')
    klog = pr.run(make_cmd(src, kdir, 'zImage', jobs=jobs), env=env)
    kwarn = count_warnings(klog)
    pr.note(f'zImage {(kdir / "arch/arm/boot/zImage").stat().st_size} bytes; compiler warnings: {len(kwarn)}')

    pr.begin('headers')
    pr.run(make_cmd(src, kdir, 'headers', jobs=jobs), env=env)

    pr.begin('init')
    idir = out / 'initramfs'
    idir.mkdir(exist_ok=True)
    clang = shutil.which('clang') or 'clang'
    cmd = [clang, *lock['init_cflags'], '-isystem', str(Path(src) / 'tools' / 'include' / 'nolibc'), '-isystem',
           str(kdir / 'usr' / 'include'), f'-DATM_BUILD_ID="{build_id}"', '-o', str(idir / 'init.tmp'), str(INIT_C)]
    pr.run(cmd, env=env)
    os.replace(idir / 'init.tmp', idir / 'init')
    init = (idir / 'init').read_bytes()
    pr.note(f'/init {len(init)} bytes')

    pr.begin('initramfs')
    spec = json.loads(CONTENTS.read_text())
    cpio, gz = initramfs.build(spec, {'/init': init})
    (idir / 'initramfs.cpio').write_bytes(cpio)
    (idir / 'initramfs.cpio.gz').write_bytes(gz)
    pr.note(f'cpio {len(cpio)} bytes, gzip {len(gz)} bytes')

    pr.begin('dtb')
    import linux_dt_check as dtc_check
    ddir = out / 'dts'
    ddir.mkdir(exist_ok=True)
    rc, dwarn = dtc_check.compile_dts(DTS, ddir / 'atm7039s-rg35xx.dtb')
    dwarn = [w.replace(str(ROOT) + os.sep, '') for w in dwarn]       # repository-relative: no host path in manifests
    (pr.logs / 'dtb.log').write_text('\n'.join(dwarn) + '\n')
    if rc:
        raise BuildError('dtc failed:\n' + '\n'.join(dwarn))
    unexpected = [w for w in dwarn if 'Warning' in w and not any(e in w for e in dtc_check.EXPECTED_DTC_WARNINGS)]
    if unexpected:
        raise BuildError(f'unexpected dtc warnings: {unexpected}')
    dtb = (ddir / 'atm7039s-rg35xx.dtb').read_bytes()

    pr.begin('images')
    bdir = out / 'boot'
    bdir.mkdir(exist_ok=True)
    zimage = (kdir / 'arch/arm/boot/zImage').read_bytes()
    (bdir / 'uImage').write_bytes(legacy_uimage.build(zimage, 'kernel'))
    (bdir / 'ramdisk.img').write_bytes(legacy_uimage.build(gz, 'ramdisk'))
    (bdir / 'kernel.dtb').write_bytes(dtb)
    shutil.copyfile(UENV, bdir / 'uEnv.txt')
    (bdir / 'NOT-APPROVED-FOR-PHYSICAL-EXECUTION.txt').write_text(WARNING + '\n')
    for f in BOOT_FILES:
        pr.note(f'{f:<12} {(bdir / f).stat().st_size:>9} bytes  {file_sha(bdir / f)}')

    pr.begin('validate')
    validation = validate(out)
    for name, v in validation.items():
        pr.note(f'{name}: {v["result"]}')
    if any(v['result'] != 'PASS' for v in validation.values()):
        bad = {k: [r for r in v.get('checks', []) if not r['passed']] for k, v in validation.items()
               if v['result'] != 'PASS'}
        raise BuildError('artifact validation failed: ' + json.dumps(bad, indent=1, default=str)[:4000])

    pr.begin('manifest')
    manifest = make_manifest(out, lock, source, tools, mismatches, apt_diff, digests, build_id, validation,
                             dict(kernel_compiler_warnings=kwarn, dtc_messages=dwarn,
                                  automatically_enabled_symbols=auto))
    (out / 'manifest.json').write_text(json.dumps(manifest, indent=1, sort_keys=True) + '\n')
    marker.unlink()
    print(f'DONE build {build_id}: {rel(out / "boot")} ({pr.elapsed()})')
    print(WARNING)
    return manifest


def validate(out):
    """Independent re-validation of a build output directory (used by build and verify)."""
    import linux_artifacts
    import linux_dt_check as dtc_check
    import linux_kconfig_check as kc
    import linux_memory_layout as lml
    out = Path(out)
    kdir, bdir = out / 'kernel', out / 'boot'
    res = {}
    res['artifacts'] = linux_artifacts.inspect(kdir)
    rows, _ = kc.check(kc.parse_config((kdir / '.config').read_text()), kc.parse_config(FRAGMENT.read_text()),
                       json.loads(POLICY.read_text()))
    res['kconfig'] = dict(checks=rows, result='PASS' if all(r['passed'] for r in rows) else 'FAIL')
    uimg = (bdir / 'uImage').read_bytes()
    rows, hdr = legacy_uimage.check(uimg, 'kernel')
    rows.append(dict(check='uImage payload = kernel zImage', passed=legacy_uimage.payload_of(uimg) ==
                     (kdir / 'arch/arm/boot/zImage').read_bytes(), detail=''))
    res['uimage'] = dict(checks=rows, header=hdr, result='PASS' if all(r['passed'] for r in rows) else 'FAIL')
    rd = (bdir / 'ramdisk.img').read_bytes()
    rows, _ = initramfs.check(rd, json.loads(CONTENTS.read_text()))
    rows.append(dict(check='ramdisk payload = initramfs.cpio.gz', passed=legacy_uimage.payload_of(rd) ==
                     (out / 'initramfs' / 'initramfs.cpio.gz').read_bytes(), detail=''))
    res['ramdisk'] = dict(checks=rows, result='PASS' if all(r['passed'] for r in rows) else 'FAIL')
    policy = json.loads(dtc_check.POLICY.read_text())
    layout = json.loads(dtc_check.LAYOUT.read_text())
    rows = dtc_check.check_blob((bdir / 'kernel.dtb').read_bytes(), policy, layout)
    res['dtb'] = dict(checks=rows, result='PASS' if all(r['passed'] for r in rows) else 'FAIL')
    uenv_ok = (bdir / 'uEnv.txt').read_bytes() == UENV.read_bytes()
    res['uenv'] = dict(checks=[dict(check='uEnv.txt identical to linux/boot/uEnv.txt', passed=uenv_ok, detail='')],
                       result='PASS' if uenv_ok else 'FAIL')
    decomp = linux_artifacts.decompressor_measurements(kdir / 'arch/arm/boot/compressed/vmlinux')
    ml = lml.run(lml.load_spec(), zimage=uimg, initrd=rd, dtb=(bdir / 'kernel.dtb').read_bytes(), decompressor=decomp)
    if ml['estimates_used'] or ml['allowances_used']:
        ml['checks'].append(dict(check='no planning estimate or allowance used', passed=False,
                                 detail=ml['estimates_used'] + ml['allowances_used']))
        ml['result'] = 'FAIL'
    res['memory_layout'] = ml
    return res


def make_manifest(out, lock, source, tools, mismatches, apt_diff, digests, build_id, validation, extra):
    out = Path(out)
    kdir = out / 'kernel'

    def art(p):
        b = Path(p).read_bytes()
        return dict(path=str(Path(p).relative_to(out)), size=len(b), sha256=sha256(b))
    repo_rev = subprocess.run(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    repo_dirty = bool(subprocess.run(['git', '-C', str(ROOT), 'status', '--porcelain', '--untracked-files=no', '--',
                                      'linux', 'tools/linux_build.py', 'tools/initramfs.py', 'tools/legacy_uimage.py'],
                                     capture_output=True, text=True).stdout.strip())
    ml = validation['memory_layout']
    return dict(
        schema_version=1, id='atm7039s-linux-part2-build-manifest', warning=WARNING,
        build_identity=build_id,
        identity_rule='l2- + first 13 hex digits of SHA-256 over {linux commit, tree, input file digests}',
        repository=dict(revision=repo_rev, build_inputs_modified_relative_to_revision=repo_dirty),
        sources=dict(linux=dict(repository=lock['sources']['linux']['repository'], commit=source['commit'],
                                tree=source['tree'], makefile_version=source['makefile_version'],
                                worktree_clean=source['clean']),
                     userspace=dict(implementation='linux/initramfs/init.c + nolibc of the pinned Linux commit',
                                    nolibc_path='tools/include/nolibc'),
                     patches=lock['sources']['patches']['applied']),
        inputs=digests,
        toolchain=dict(found=tools, identity_mismatches=mismatches, apt_version_differences=apt_diff,
                       environment=lock['reproducibility']['environment'], kbuild_build_version=build_id,
                       init_cflags=lock['init_cflags']),
        kernel=dict(release=(kdir / 'include/config/kernel.release').read_text().strip(),
                    config=art(kdir / '.config'), zimage=art(kdir / 'arch/arm/boot/zImage'),
                    image=art(kdir / 'arch/arm/boot/Image'), vmlinux=art(kdir / 'vmlinux'),
                    system_map=art(kdir / 'System.map'),
                    decompressor_elf=art(kdir / 'arch/arm/boot/compressed/vmlinux'),
                    inspection=validation['artifacts']['info'],
                    compiler_warnings=extra['kernel_compiler_warnings'],
                    automatically_enabled_symbols=extra['automatically_enabled_symbols']),
        userspace=dict(init=art(out / 'initramfs' / 'init'), cpio=art(out / 'initramfs' / 'initramfs.cpio'),
                       cpio_gz=art(out / 'initramfs' / 'initramfs.cpio.gz')),
        device_tree=dict(dtb=art(out / 'dts' / 'atm7039s-rg35xx.dtb'), dtc_messages=extra['dtc_messages']),
        boot_files={f: art(out / 'boot' / f) for f in BOOT_FILES},
        uimage_header={k: (hex(v) if isinstance(v, int) and not isinstance(v, bool) else v)
                       for k, v in validation['uimage']['header'].items()},
        memory_layout=dict(result=ml['result'], sizes=ml['sizes'], size_sources=ml['size_sources'],
                           relocation=ml['relocation'], margins=ml['margins'], regions=ml['regions']),
        validation={k: v['result'] for k, v in validation.items()},
        reproducibility='see tools/linux_build.py compare and evidence/linux/part2-reproducibility.json',
        limitations=[
            'Development artifacts only: not approved for physical execution (PB-1 unresolved).',
            'Firmware-backed acceptance (tools/linux_uboot_acceptance.py candidate) is a separate local step that '
            'needs the pinned Koriki v1.0 image; it is not part of this manifest.',
            'The 24 MHz timer rate, the alpha-byte inference and residual DMA from unsampled masters remain '
            'physically unverified.'])


def verify(out):
    out = Path(out)
    if (out / 'BUILD-INCOMPLETE').exists():
        raise BuildError(f'{out} holds an interrupted or failed build (BUILD-INCOMPLETE); rebuild it')
    manifest = json.loads((out / 'manifest.json').read_text())
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    groups = [manifest['boot_files'], {k: manifest['kernel'][k] for k in ('config', 'zimage', 'image', 'vmlinux',
                                                                          'system_map', 'decompressor_elf')},
              manifest['userspace'], manifest['device_tree'] and {'dtb': manifest['device_tree']['dtb']}]
    for g in groups:
        for name, a in g.items():
            p = out / a['path']
            ok = p.exists() and file_sha(p) == a['sha256'] and p.stat().st_size == a['size']
            add(f'{a["path"]} matches the manifest', ok, a['sha256'][:16])
    add('input files unchanged since the build (identity inputs)', input_digests() == manifest['inputs'],
        {k: v for k, v in input_digests().items() if manifest['inputs'].get(k) != v})
    validation = validate(out)
    for k, v in validation.items():
        add(f'validation: {k}', v['result'] == 'PASS', v['result'])
    return rows


def compare(a, b):
    """Byte comparison of two independent build output directories."""
    a, b = Path(a), Path(b)
    ma, mb = (json.loads((d / 'manifest.json').read_text()) for d in (a, b))
    files = [*(f'boot/{f}' for f in BOOT_FILES), 'kernel/.config', 'kernel/arch/arm/boot/zImage',
             'kernel/arch/arm/boot/Image', 'kernel/vmlinux', 'kernel/System.map', 'kernel/arch/arm/boot/compressed/vmlinux',
             'initramfs/init', 'initramfs/initramfs.cpio', 'initramfs/initramfs.cpio.gz', 'dts/atm7039s-rg35xx.dtb']
    rows = []
    for f in files:
        ha, hb = file_sha(a / f), file_sha(b / f)
        rows.append(dict(file=f, identical=ha == hb, sha256_a=ha, sha256_b=hb))
    return dict(build_identity=[ma['build_identity'], mb['build_identity']],
                toolchain=[{k: (v or {}).get('first_line') for k, v in m['toolchain']['found'].items()
                            if isinstance(v, dict) and 'first_line' in (v or {})} for m in (ma, mb)],
                hosts=[m['toolchain']['found']['host'] for m in (ma, mb)],
                files=rows, identical=all(r['identical'] for r in rows))


def check_reference(out, reference=REFERENCE):
    """Compare a build's manifest with the committed reference build (cross-environment reproducibility)."""
    ref = json.loads(Path(reference).read_text())
    got = json.loads((Path(out) / 'manifest.json').read_text())
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    add('same identity inputs as the reference (otherwise the reference does not apply)',
        ref['inputs'] == got['inputs'], {k: v for k, v in got['inputs'].items() if ref['inputs'].get(k) != v})
    add('same build identity', ref['build_identity'] == got['build_identity'],
        [ref['build_identity'], got['build_identity']])
    pairs = [(f'boot/{k}', ref['boot_files'][k], got['boot_files'][k]) for k in BOOT_FILES]
    pairs += [(f'kernel {k}', ref['kernel'][k], got['kernel'][k]) for k in ('config', 'zimage', 'image', 'vmlinux',
                                                                           'system_map', 'decompressor_elf')]
    pairs += [(f'userspace {k}', ref['userspace'][k], got['userspace'][k]) for k in ref['userspace']]
    pairs.append(('dtb', ref['device_tree']['dtb'], got['device_tree']['dtb']))
    for name, a, b in pairs:
        add(f'{name} identical to the reference', a['sha256'] == b['sha256'] and a['size'] == b['size'],
            f'{a["sha256"][:16]} vs {b["sha256"][:16]}')
    return dict(reference_host=ref['toolchain']['found'].get('host'), this_host=got['toolchain']['found'].get('host'),
                checks=rows, identical=all(r['passed'] for r in rows))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=WARNING)
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build')
    b.add_argument('--out', type=Path, default=DEFAULT_OUT)
    b.add_argument('--src', type=Path, default=Path(os.environ.get('ATM7039S_LINUX_SRC', DEFAULT_SRC)))
    b.add_argument('--jobs', type=int, default=os.cpu_count())
    b.add_argument('--clean', action='store_true', help='remove the output directory first (clean build)')
    b.add_argument('--allow-toolchain-mismatch', action='store_true')
    f = sub.add_parser('fetch')
    f.add_argument('--src', type=Path, default=Path(os.environ.get('ATM7039S_LINUX_SRC', DEFAULT_SRC)))
    v = sub.add_parser('verify')
    v.add_argument('--out', type=Path, default=DEFAULT_OUT)
    c = sub.add_parser('compare')
    c.add_argument('a', type=Path)
    c.add_argument('b', type=Path)
    c.add_argument('--json', type=Path)
    sub.add_parser('toolchain')
    r = sub.add_parser('check-reference')
    r.add_argument('--out', type=Path, default=DEFAULT_OUT)
    r.add_argument('--reference', type=Path, default=REFERENCE)
    r.add_argument('--json', type=Path)
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'build':
            build(a.out, a.src.resolve(), a.jobs, a.clean, a.allow_toolchain_mismatch)
        elif a.cmd == 'fetch':
            print(json.dumps(fetch_source(a.src.resolve(), load_lock()), indent=1))
        elif a.cmd == 'toolchain':
            found, mism, apt = check_toolchain(load_lock())
            print(json.dumps(dict(found=found, identity_mismatches=mism, apt_version_differences=apt), indent=1))
            return 1 if mism else 0
        elif a.cmd == 'verify':
            rows = verify(a.out)
            for r in rows:
                print(('PASS ' if r['passed'] else 'FAIL ') + r['check'])
            ok = all(r['passed'] for r in rows)
            print('PASS' if ok else 'FAIL')
            return 0 if ok else 1
        elif a.cmd == 'check-reference':
            r = check_reference(a.out, a.reference)
            if a.json:
                a.json.write_text(json.dumps(r, indent=1) + '\n')
            for x in r['checks']:
                print(('PASS ' if x['passed'] else 'FAIL ') + x['check'])
            print('IDENTICAL to the committed reference build' if r['identical'] else 'DIFFERENT from the reference')
            return 0 if r['identical'] else 1
        elif a.cmd == 'compare':
            r = compare(a.a, a.b)
            if a.json:
                a.json.write_text(json.dumps(r, indent=1) + '\n')
            for x in r['files']:
                print(('IDENTICAL ' if x['identical'] else 'DIFFERENT ') + x['file'])
            print('IDENTICAL' if r['identical'] else 'DIFFERENT')
            return 0 if r['identical'] else 1
    except BuildError as e:
        print(f'FAIL {e}', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('INTERRUPTED: the output directory keeps BUILD-INCOMPLETE; rerun build (incremental) or --clean',
              file=sys.stderr)
        return 130
    return 0


if __name__ == '__main__':
    sys.exit(main())
