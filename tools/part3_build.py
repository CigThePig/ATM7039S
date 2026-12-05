#!/usr/bin/env python3
"""Reproducible build of the PR #12 part 3 experimental profiles (R, L0, L0-DEV, L1, L2, controls) and their manifest.

    python tools/part3_build.py build   [--out build/part3] [--reference build/linux] [--jobs N] [--skip-l1-kernel]
    python tools/part3_build.py compare DIR_A DIR_B [--json FILE]
    python tools/part3_build.py verify  [--out build/part3]

NOT APPROVED FOR PHYSICAL EXECUTION. Nothing here touches a microSD card or the handheld.

Inputs: the Part 2 reference build (tools/linux_build.py; must be bit-identical to the committed reference),
linux/part3/lock.json (L1 patches, config addition, init flags), linux/part3/dts/*.dts, linux/initramfs/part3/,
baremetal/recovery/ (stage sources + the reused diag-2 sources it pins). Stages:

   1 reference   Part 2 build present and identical to evidence/linux/part2-build-manifest.json
   2 stage       recovery stages R/L0/L1/L2 (baremetal/recovery/build.py, static checks)
   3 kernel-l1   Part 2 source + listed patches in a separate clone, Part 2 fragment + l1-kernel.config
   4 init        /init profiles: diagnostic L0, legacy L1/L2, and L0-DEV (nolibc only)
   5 initramfs   deterministic newc + stored gzip (tools/initramfs.py), legacy RAM-disk images
   6 dtb         linux/part3/dts (L0 = Part 2 DTS minus CPU1-3; L1 + checkpoint node; L2 + record reservation)
   7 compose     composite uImages [stage][pad 4 KiB][zImage] and the boot directories, controls
   8 layout      composite memory plan from the real artifacts, every phase (the Part 2 rules + the stage)
   9 manifest    <out>/profiles.json: components, differences, hashes, reservations, access, milestones

Outputs: <out>/<P>/boot/{uImage, ramdisk.img, kernel.dtb, uEnv.txt, NOT-APPROVED-FOR-PHYSICAL-EXECUTION.txt},
<out>/<P>/layout.json, <out>/stage/, <out>/kernel-l1/, <out>/init/, <out>/profiles.json.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import initramfs  # noqa: E402
import legacy_uimage  # noqa: E402
import linux_build as lb  # noqa: E402

LOCK = ROOT / 'linux' / 'part3' / 'lock.json'
DTS = ROOT / 'linux' / 'part3' / 'dts'
INITDIR = ROOT / 'linux' / 'initramfs' / 'part3'
DIAG = ROOT / 'baremetal' / 'diag'
RECOVERY = ROOT / 'baremetal' / 'recovery'
DEFAULT_OUT = ROOT / 'build' / 'part3'
WARNING = 'NOT APPROVED FOR PHYSICAL EXECUTION (ATM7039S PR #12 part 3 development artifact; Part 4 approves a ' \
          'specific profile and image SHA-256 only)'
STAGES = ('reference', 'stage', 'kernel-l1', 'init', 'initramfs', 'dtb', 'compose', 'layout', 'manifest')
INIT_PROFILES = (0, 2, 'l0', 1)
BOOT_FILES = ('uImage', 'ramdisk.img', 'kernel.dtb', 'uEnv.txt')
REC_REGION = (0x0FD2C000, 0x0FD3C000)
FB = (0x0FC00000, 0x0FD2C000)
KINFO = (0x0FB00000, 0x0FC00000)
STAGE_RAM = (0x00800000, 0x00C00000)
INITRD = 0x02000000
DTB = 0x03800000
DTB_WINDOW = 0x3000


class BuildError(RuntimeError):
    pass


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def fsha(p):
    return sha256(Path(p).read_bytes())


def rel(p):
    p = Path(p)
    return str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p)


def run(cmd, cwd=None, env=None, log=None):
    r = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, capture_output=True, text=True)
    if log:
        with open(log, 'a') as f:
            f.write('$ ' + ' '.join(map(str, cmd)) + '\n' + r.stdout + r.stderr)
    if r.returncode:
        raise BuildError(f'{" ".join(map(str, cmd[:6]))} ... failed:\n{(r.stdout + r.stderr)[-4000:]}')
    return r.stdout


class Progress:
    def __init__(self):
        self.t0 = time.monotonic()

    def begin(self, name):
        print(f'[{STAGES.index(name) + 1}/{len(STAGES)}] {name:<10} ({self.elapsed()})', flush=True)

    def note(self, text):
        print(f'        {text}', flush=True)

    def elapsed(self):
        s = int(time.monotonic() - self.t0)
        return f'{s // 60}m{s % 60:02d}s elapsed'


def lock():
    return json.loads(LOCK.read_text())


def identity_inputs():
    files = [LOCK, ROOT / 'linux/part3/l1-kernel.config', *sorted(DTS.glob('*.dts')), INITDIR / 'init.c',
             INITDIR / 'contents.json', INITDIR / 'linux-measurements.json', ROOT / 'tools/part3_build.py',
             *(INITDIR / name for name in lock()['init']['l0_diagnostics']),
             *sorted((ROOT / 'linux/patches').glob('*.patch'))]
    return {rel(p): fsha(p) for p in files}


def short_id(prefix, obj):
    return prefix + sha256(json.dumps(obj, sort_keys=True).encode())[:13]


# ------------------------------------------------------------------------------------------- kernel L1
def kernel_l1(out, ref_src, jobs, pr):
    lk = lock()
    l2lock = lb.load_lock()
    patches = lk['kernel_l1']['patches']
    for p in patches:
        if fsha(ROOT / p['file']) != p['sha256']:
            raise BuildError(f'{p["file"]} differs from its SHA-256 in linux/part3/lock.json')
    ident_inputs = dict(lb.input_digests(), **{p['file']: p['sha256'] for p in patches},
                        config_addition=fsha(ROOT / lk['kernel_l1']['config_addition']))
    kid = short_id('l3-', dict(linux=l2lock['sources']['linux']['commit'], inputs=ident_inputs,
                               localversion=lk['kernel_l1']['localversion']))
    src = ROOT / 'build' / 'cache' / f'linux-src-l1-{kid}'
    if not (src / '.git').exists():
        partial = src.with_name(src.name + '.partial')
        shutil.rmtree(partial, ignore_errors=True)
        run(['git', 'clone', '-q', '--shared', ref_src, partial])
        run(['git', '-C', partial, '-c', 'advice.detachedHead=false', 'checkout', '-q', l2lock['sources']['linux']['commit']])
        for p in patches:
            run(['git', '-C', partial, 'apply', '--whitespace=nowarn', ROOT / p['file']])
        partial.rename(src)
    if lb.git(src, 'rev-parse', 'HEAD') != l2lock['sources']['linux']['commit']:
        raise BuildError('L1 source clone is not at the pinned commit')
    kdir = out / 'kernel-l1'
    kdir.mkdir(parents=True, exist_ok=True)
    frag = out / 'kernel-l1-fragment.config'
    frag.write_text(lb.FRAGMENT.read_text() + (ROOT / lk['kernel_l1']['config_addition']).read_text())
    env = lb.make_env(l2lock, kid)
    env['LOCALVERSION'] = lk['kernel_l1']['localversion']
    log = out / 'logs' / 'kernel-l1.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    run(lb.make_cmd(src, kdir, f'KCONFIG_ALLCONFIG={frag}', 'allnoconfig'), env=env, log=log)
    import linux_kconfig_check as kc
    cfg = kc.parse_config((kdir / '.config').read_text())
    if cfg.get('ATM7039S_BOOT_CHECKPOINTS') != 'y':
        raise BuildError('CONFIG_ATM7039S_BOOT_CHECKPOINTS did not resolve to y')
    rows, _ = kc.check(cfg, kc.parse_config(frag.read_text()), json.loads(lb.POLICY.read_text()))
    bad = [r for r in rows if not r['passed']]
    if bad:
        raise BuildError(f'L1 .config violates the Part 2 policy: {bad}')
    pr.note(f'L1 kernel identity {kid}: compiling (incremental) ...')
    t = time.monotonic()
    p = subprocess.Popen([str(c) for c in lb.make_cmd(src, kdir, 'zImage', jobs=jobs)], env=env,
                         stdout=open(log, 'a'), stderr=subprocess.STDOUT)
    while p.poll() is None:
        time.sleep(1)
        if time.monotonic() - t > 15:
            t = time.monotonic()
            pr.note(f'still compiling ({pr.elapsed()}; log {rel(log)})')
    if p.returncode:
        raise BuildError(f'L1 kernel build failed; see {rel(log)}')
    warnings = [x for x in log.read_text(errors='replace').splitlines() if 'warning:' in x.lower()]
    return dict(identity=kid, kdir=kdir, src=src, warnings=warnings)


# ------------------------------------------------------------------------------------------------ init
def gen_init_headers(gen):
    doc = json.loads((INITDIR / 'linux-measurements.json').read_text())
    ms = doc['measurements']
    tag = int(sha256((INITDIR / 'linux-measurements.json').read_bytes())[:8], 16)
    pages = sorted({m['address'] & ~0xFFF for m in ms if m['kind'] == 'mmio' and m['linux_access'] == 'passive-read'}
                   | {0xB0174000})
    acc = {'passive-read': 1, 'driver-owned': 2, 'transaction': 3}
    term = doc['termination']
    h = ['/* Generated by tools/part3_build.py from linux/initramfs/part3/linux-measurements.json. Do not edit. */',
         '#ifndef ATM_INIT_MEAS_H', '#define ATM_INIT_MEAS_H', f'#define LM_COUNT {len(ms)}', f'#define LM_PAGES {len(pages)}',
         f'#define LM_INVENTORY_TAG {tag:#010x}u', 'enum { LK_MMIO = 2, LK_PMIC = 4 };',
         'enum { LA_PASSIVE = 1, LA_DRIVER = 2, LA_TRANSACTION = 3 };',
         'struct lmeas { unsigned int address; unsigned short pmic_reg; unsigned char kind; unsigned char access; };',
         'static const unsigned int LM_PAGE[LM_PAGES] = {' + ', '.join(f'{p:#010x}u' for p in pages) + '};',
         'static const struct lmeas LMEAS[LM_COUNT] = {']
    for m in ms:
        h.append(f'    /* {m["index"]:3d} {m["id"]} */ {{{m.get("address", 0):#010x}u, {m.get("pmic_reg", 0)}, '
                 f'{2 if m["kind"] == "mmio" else 4}, {acc[m["linux_access"]]}}},')
    h.append('};')
    for m in ms:
        h.append(f'#define LM_{m["id"].replace(".", "_").upper()} {m["index"]}')
    for i, t in enumerate(term):
        h += [f'#define TERM_REG{i} {t["pmic_reg"]}', f'#define TERM_MASK{i} {t["mask"]:#06x}',
              f'#define TERM_VALUE{i} {t["value"]:#06x}']
    h.append('#endif')
    (gen / 'init_meas.h').write_text('\n'.join(h) + '\n')
    # diag-2 layout for pmic.c (same index space as init_meas.h, so pmic.c's hw_read(M_...) calls match)
    g = ['/* Generated by tools/part3_build.py (diag-2 layout for the reused pmic.c). Do not edit. */',
         '#ifndef DIAG_MEAS_H', '#define DIAG_MEAS_H', '#include "rt.h"', f'#define M_COUNT {len(ms)}',
         'enum { MK_ENTRY = 0, MK_CP15 = 1, MK_MMIO = 2, MK_BLOB = 3, MK_PMIC = 4 };',
         'struct meas { u32 address; u16 aux; u8 kind; u8 section; u8 gate; u8 repeat; u8 probe; u8 cls; };',
         'static const struct meas MEAS[M_COUNT] = {']
    for m in ms:
        g.append(f'    {{{m.get("address", 0):#010x}u, {m.get("pmic_reg", 0)}, {2 if m["kind"] == "mmio" else 4}, '
                 f'0, 0, 1, 0, 3}},')
    g.append('};')
    for m in ms:
        g.append(f'#define M_{m["id"].replace(".", "_").upper()} {m["index"]}')
    g.append('#endif')
    (gen / 'measurements.h').write_text('\n'.join(g) + '\n')
    return tag


def build_init(out, ref_src, ref_kdir, profile, pr):
    """Build the diagnostic profiles or the Linux-only development init."""
    l0_diag = profile == 'l0'
    atm_profile = 0 if l0_diag else profile
    lk = lock()
    l2lock = lb.load_lock()
    idir = out / 'init'
    gen = idir / 'gen'
    gen.mkdir(parents=True, exist_ok=True)
    tag = gen_init_headers(gen)
    reused = []
    if profile != 1:
        reused = ['pmic.c', 'lib.c']
        if l0_diag or profile == 2:
            reused += ['export.c', 'third_party/qrcodegen/qrcodegen.c']
    inputs = dict(init=fsha(INITDIR / 'init.c'), inventory=fsha(INITDIR / 'linux-measurements.json'),
                  reused={r: fsha(DIAG / r) for r in reused}, record=fsha(RECOVERY / 'record.h'),
                  profile=profile, cflags=l2lock['init_cflags'], ocflags=lk['init']['object_cflags'])
    if l0_diag:
        inputs['diagnostics'] = {name: fsha(INITDIR / name) for name in lk['init']['l0_diagnostics']}
    ident = short_id('i3-', inputs)
    clang = shutil.which('clang-18') or shutil.which('clang')
    objs = []
    oflags = lk['init']['object_cflags'] + ['-ffile-prefix-map=' + str(ROOT) + '=.']
    for r in reused:
        o = idir / f'p{profile}-{Path(r).stem}.o'
        dp = (4 if l0_diag else 3) if r == 'export.c' else 1
        run([clang, *oflags, f'-DDIAG_PROFILE={dp}', '-I', gen, '-I', DIAG / 'include', '-I', DIAG, '-c', DIAG / r,
             '-o', o])
        objs.append(o)
    exe = idir / f'init-p{profile}'
    cflags = list(l2lock['init_cflags'])
    if l0_diag:
        cflags.append('-DATM_L0_DIAG')
    run([clang, *cflags, '-isystem', Path(ref_src) / 'tools/include/nolibc', '-isystem', Path(ref_kdir) / 'usr/include',
         '-I', gen, '-I', RECOVERY, '-I', DIAG / 'third_party/font8x8', f'-DATM_BUILD_ID="{ident}"',
         f'-DATM_PROFILE={atm_profile}', '-ffile-prefix-map=' + str(ROOT) + '=.', '-o', exe, INITDIR / 'init.c', *objs])
    data = exe.read_bytes()
    return data, ident, dict(objects={o.name: fsha(o) for o in objs}, inventory_tag=f'{tag:#010x}', size=len(data),
                             **({'diagnostic_format': 'l0-cp11-1'} if l0_diag else {}))


# -------------------------------------------------------------------------------------------- layout
def composite_layout(lay, zimage_info, decomp, initrd_payload, final_dtb_bound, record):
    """Region plan of a composite image from the real artifacts, with phase liveness, and the overlap checks."""
    import linux_memory_layout as lml
    stage_end = 0x8000 + lay['stage_size']
    regions = [dict(name='stage image', start=0x8000, end=stage_end, live=['recovery']),
               dict(name='stage RAM (.bss, stacks)', start=STAGE_RAM[0], end=STAGE_RAM[1], live=['recovery']),
               dict(name='initrd', start=INITRD, end=INITRD + initrd_payload, live=['recovery', 'relocate', 'inflate', 'kernel_early']),
               dict(name='DTB + U-Boot growth window', start=DTB, end=DTB + final_dtb_bound, live=['recovery', 'relocate', 'inflate', 'kernel_early', 'running']),
               dict(name='kinfo', start=KINFO[0], end=KINFO[1], live=['recovery', 'relocate', 'inflate', 'kernel_early', 'running']),
               dict(name='framebuffer', start=FB[0], end=FB[1], live=['recovery', 'relocate', 'inflate', 'kernel_early', 'running'])]
    if record:
        regions.append(dict(name='diagnostic record', start=REC_REGION[0], end=REC_REGION[1],
                            live=['recovery', 'relocate', 'inflate', 'kernel_early', 'running']))
    relocation = None
    if lay.get('payload'):
        pa = int(lay['payload']['address'], 16)
        z = zimage_info
        r = lml.relocation_from(decomp)
        dest = (0x8000 + z['inflated_size'] + r['reloc_code_size']) & ~255
        copy_start = pa + r['copy_start']
        copy_len = (decomp['edata'] - r['copy_start'] + 31) & ~31
        relocated_end = dest + copy_len + (decomp['stack_end'] - decomp['edata']) + z['malloc_size']
        relocation = dict(dest=hex(dest), copy_source=hex(copy_start), copy_length=hex(copy_len),
                          relocated_restart=hex(dest + decomp['restart'] - r['copy_start']),
                          relocated_end=hex(relocated_end),
                          source_destination_overlap=copy_start < dest + copy_len and dest < copy_start + copy_len)
        regions += [dict(name='page directory', start=0x4000, end=0x8000, live=['relocate', 'inflate', 'kernel_early', 'running']),
                    dict(name='zImage in place', start=pa, end=pa + lay['payload']['size'], live=['recovery', 'relocate']),
                    dict(name='decompressor in-place BSS/stack', start=pa + decomp['edata'], end=pa + decomp['stack_end'],
                         live=['relocate']),
                    dict(name='relocated decompressor + stack + malloc', start=dest, end=relocated_end, live=['relocate', 'inflate']),
                    dict(name='decompressed kernel', start=0x8000, end=0x8000 + z['inflated_size'], live=['inflate', 'kernel_early', 'running']),
                    dict(name='kernel BSS', start=0x8000 + z['inflated_size'], end=0x8000 + z['inflated_size'] + z['kernel_bss_size'],
                         live=['kernel_early', 'running'])]
    checks = []
    for i, a in enumerate(regions):
        for b in regions[i + 1:]:
            shared = sorted(set(a['live']) & set(b['live']))
            if shared and a['start'] < b['end'] and b['start'] < a['end']:
                checks.append(dict(check=f'{a["name"]} vs {b["name"]}', passed=False, phases=shared))
    if relocation:
        checks.append(dict(check='decompressor relocation source and destination do not overlap',
                           passed=not relocation['source_destination_overlap'], phases=['relocate']))
    checks.append(dict(check='stage RAM below the initrd and above every decompressor/kernel region',
                       passed=all(r['end'] <= STAGE_RAM[0] for r in regions if r['name'] in (
                           'relocated decompressor + stack + malloc', 'kernel BSS', 'zImage in place')),
                       phases=['all']))
    checks.append(dict(check='no phase overlap between live regions', passed=all(c['passed'] for c in checks),
                       phases=['all']))
    return dict(regions=[dict(r, start=hex(r['start']), end=hex(r['end'])) for r in regions], relocation=relocation,
                checks=checks, result='PASS' if all(c['passed'] for c in checks) else 'FAIL')


# --------------------------------------------------------------------------------------------- build
def build(out, ref, jobs, skip_l1=False):
    out = Path(out).resolve()
    ref = Path(ref).resolve()
    pr = Progress()
    print(WARNING)
    marker = out / 'BUILD-INCOMPLETE'
    out.mkdir(parents=True, exist_ok=True)
    marker.write_text('part 3 build in progress\n')
    (out / 'profiles.json').unlink(missing_ok=True)

    pr.begin('reference')
    cr = lb.check_reference(ref)
    if not cr['identical']:
        raise BuildError(f'{ref} is not the committed Part 2 reference build; run tools/linux_build.py build --clean')
    refman = json.loads((ref / 'manifest.json').read_text())
    ref_src = Path(os.environ.get('ATM7039S_LINUX_SRC', lb.DEFAULT_SRC)).resolve()
    lb.verify_source(ref_src, lb.load_lock())
    zimage_ref = (ref / 'kernel/arch/arm/boot/zImage').read_bytes()
    pr.note(f'Part 2 reference {refman["build_identity"]} identical to the committed manifest')

    pr.begin('stage')
    sys.path.insert(0, str(RECOVERY))
    import importlib.util
    spec = importlib.util.spec_from_file_location('atm7039s_recovery_build', RECOVERY / 'build.py')
    rb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rb)
    sdir = out / 'stage'
    if rb.inventory.main([]) != 0:
        raise BuildError('recovery inventory stale')
    stages, _ = rb.build_stage(sdir)
    for k, v in stages.items():
        pr.note(f'{k:3} {v["stage"]["size"]} bytes {v["stage"]["sha256"][:16]} ({v["build_id"]})')

    pr.begin('kernel-l1')
    import linux_artifacts
    k1 = None
    if not skip_l1:
        k1 = kernel_l1(out, ref_src, jobs, pr)
        pr.note(f'L1 zImage {(k1["kdir"] / "arch/arm/boot/zImage").stat().st_size} bytes; '
                f'compiler warnings {len(k1["warnings"])}')
        if k1['warnings']:
            raise BuildError(f'L1 kernel has compiler warnings: {k1["warnings"][:5]}')

    pr.begin('init')
    inits = {}
    for p in INIT_PROFILES:
        data, ident, info = build_init(out, ref_src, ref / 'kernel', p, pr)
        inits[p] = dict(data=data, identity=ident, **info)
        pr.note(f'init profile {p}: {len(data)} bytes ({ident})')

    pr.begin('initramfs')
    cspec = json.loads((INITDIR / 'contents.json').read_text())
    rds = {}
    for p in INIT_PROFILES:
        cpio, gz = initramfs.build(cspec, {'/init': inits[p]['data']})
        rd = legacy_uimage.build(gz, 'ramdisk')
        rows, _ = initramfs.check(rd, cspec)
        if not all(r['passed'] for r in rows):
            raise BuildError(f'initramfs {p} check failed: {rows}')
        rds[p] = dict(cpio=cpio, gz=gz, image=rd)
        (out / 'init' / f'initramfs-p{p}.cpio.gz').write_bytes(gz)
        pr.note(f'ramdisk profile {p}: {len(rd)} bytes {sha256(rd)[:16]}')

    pr.begin('dtb')
    import linux_dt_check as dtc_check
    dtbs = {}
    for p in ('L0', 'L1', 'L2'):
        target = out / 'dts' / f'atm7039s-rg35xx-{p.lower()}.dtb'
        target.parent.mkdir(parents=True, exist_ok=True)
        rc, warn = dtc_check.compile_dts(DTS / f'atm7039s-rg35xx-{p.lower()}.dts', target)
        if rc:
            raise BuildError(f'dtc {p}: {warn}')
        unexpected = [w for w in warn if 'Warning' in w and not any(e in w for e in dtc_check.EXPECTED_DTC_WARNINGS)]
        if unexpected:
            raise BuildError(f'unexpected dtc warnings {p}: {unexpected}')
        dtbs[p] = target.read_bytes()
        pr.note(f'{p} DTB {len(dtbs[p])} bytes {sha256(dtbs[p])[:16]}')

    pr.begin('compose')
    uenv = lb.UENV.read_bytes()
    kz = {'L0': (zimage_ref, refman['build_identity'], ref / 'kernel')}
    if k1:
        kz['L1'] = kz['L2'] = ((k1['kdir'] / 'arch/arm/boot/zImage').read_bytes(), k1['identity'], k1['kdir'])
    plan = [('R', 'R', None, 0, 'L0'), ('L0', 'L0', 'L0', 'l0', 'L0'),
            ('L0-DEV', 'L0', 'L0', 1, 'L0'), ('L1', 'L1', 'L1', 0, 'L1'), ('L2', 'L2', 'L2', 2, 'L2')]
    composed = {}
    for pid, sprof, kkey, initp, dkey in plan:
        if kkey and kkey not in kz:
            pr.note(f'{pid}: skipped (no L1 kernel in this build)')
            continue
        z, kid, kdir = kz[kkey] if kkey else (None, None, None)
        img, lay = rb.compose(sprof, (sdir / f'rcv-{sprof}.bin').read_bytes(), stages[sprof], z, kid,
                              # L0-DEV shares the L0 recovery descriptor and legacy image name.
                              name=f'ATM7039S part3 {"L0" if pid == "L0-DEV" else pid}')
        composed[pid] = dict(image=img, layout=lay, ramdisk=rds[initp]['image'], dtb=dtbs[dkey], kid=kid, kdir=kdir,
                             init=inits[initp], stage=stages[sprof])
    # Controls (offline only): the recovery stage in front of the unchanged Part 2 image set, and a corrupted kernel.
    img, lay = rb.compose('L0', (sdir / 'rcv-L0.bin').read_bytes(), stages['L0'], zimage_ref, refman['build_identity'],
                          name='ATM7039S part3 L0-equivalence')
    composed['L0-equivalence'] = dict(image=img, layout=lay, ramdisk=(ref / 'boot/ramdisk.img').read_bytes(),
                                      dtb=(ref / 'boot/kernel.dtb').read_bytes(), kid=refman['build_identity'],
                                      kdir=ref / 'kernel', init=None, stage=stages['L0'], control=True)
    body = bytearray(legacy_uimage.payload_of(img))
    body[int(lay['payload']['offset'], 16) + 0x4000] ^= 0xFF
    bad = legacy_uimage.build(bytes(body), 'kernel', name=b'ATM7039S part3 kernel-ctl')
    composed['L0-corrupt-kernel'] = dict(composed['L0-equivalence'], image=bad,
                                         layout=dict(lay, image_sha256=sha256(bad), note='byte flipped at zImage+0x4000; '
                                                     'uImage CRCs recomputed so the original U-Boot accepts it'))
    for pid, c in composed.items():
        bdir = out / pid / 'boot'
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / 'uImage').write_bytes(c['image'])
        (bdir / 'ramdisk.img').write_bytes(c['ramdisk'])
        (bdir / 'kernel.dtb').write_bytes(c['dtb'])
        (bdir / 'uEnv.txt').write_bytes(uenv)
        (bdir / 'NOT-APPROVED-FOR-PHYSICAL-EXECUTION.txt').write_text(WARNING + '\n')
        pr.note(f'{pid:18} uImage {len(c["image"]):>8} bytes {sha256(c["image"])[:16]}')

    pr.begin('layout')
    layouts = {}
    for pid, c in composed.items():
        lay = c['layout']
        zi = di = None
        if lay.get('payload'):
            import linux_memory_layout as lml
            zi = lml.zimage_info((Path(c['kdir']) / 'arch/arm/boot/zImage').read_bytes())
            di = linux_artifacts.decompressor_measurements(Path(c['kdir']) / 'arch/arm/boot/compressed/vmlinux')
        cl = composite_layout(lay, zi, di, len(legacy_uimage.payload_of(c['ramdisk'])),
                              len(c['dtb']) + DTB_WINDOW, pid == 'L2')
        layouts[pid] = cl
        (out / pid / 'layout.json').write_text(json.dumps(dict(lay, memory_plan=cl), indent=1, default=str) + '\n')
        pr.note(f'{pid:18} memory plan {cl["result"]}' + (f'; relocated restart {cl["relocation"]["relocated_restart"]}'
                                                          if cl['relocation'] else ''))
        if cl['result'] != 'PASS':
            raise BuildError(f'{pid}: memory plan failed: {[x for x in cl["checks"] if not x["passed"]]}')

    pr.begin('manifest')
    man = manifest(out, ref, refman, composed, layouts, stages, k1, inits, rds, dtbs)
    (out / 'profiles.json').write_text(json.dumps(man, indent=1, sort_keys=True, default=str) + '\n')
    marker.unlink()
    print(f'DONE part 3 build {man["build_identity"]}: {rel(out)} ({pr.elapsed()})')
    print(WARNING)
    return man


def manifest(out, ref, refman, composed, layouts, stages, k1, inits, rds, dtbs):
    lk = lock()
    repo = subprocess.run(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    inputs = identity_inputs()
    bid = short_id('p3-', dict(inputs=inputs, stages={k: v['stage']['sha256'] for k, v in stages.items()},
                               reference=refman['build_identity']))
    spec = json.loads((ROOT / 'specifications' / 'part3-profiles.json').read_text())
    profiles = []
    for pid in ('B', 'R', 'L0', 'L0-DEV', 'L1', 'L2', 'L0-equivalence', 'L0-corrupt-kernel'):
        design = next((p for p in spec['profiles'] if p['id'] == pid), {})
        entry = dict(id=pid, name=design.get('name'), purpose=design.get('purpose'),
                     physical_execution='NOT APPROVED', status=design.get('status'))
        if pid == 'B':
            entry.update(stage_profile=None, boot_files={f: refman['boot_files'][f] for f in BOOT_FILES},
                         kernel=dict(build_identity=refman['build_identity'], zimage_sha256=refman['kernel']['zimage']['sha256']),
                         composite=None)
            profiles.append(entry)
            continue
        c = composed.get(pid)
        if c is None:
            entry['built'] = False
            profiles.append(entry)
            continue
        bdir = out / pid / 'boot'
        entry.update(
            built=True, stage_profile=c['layout']['profile'], recovery_build=c['stage']['build_id'],
            stage_sha256=c['stage']['stage']['sha256'], composite=c['layout'],
            boot_files={f: dict(size=(bdir / f).stat().st_size, sha256=fsha(bdir / f)) for f in BOOT_FILES},
            kernel=None if not c['kid'] else dict(build_identity=c['kid'], zimage_sha256=c['layout']['payload']['sha256'],
                                                  unchanged_part2_zimage=c['layout']['payload']['sha256'] ==
                                                  refman['kernel']['zimage']['sha256'],
                                                  patches=[] if c['kid'] == refman['build_identity'] else
                                                  lk['kernel_l1']['patches']),
            kbuild_dir=str(c['kdir']) if c['kdir'] else None,
            init=None if not c.get('init') else dict(identity=c['init']['identity'], size=c['init']['size'],
                                                     objects=c['init']['objects'],
                                                     inventory_tag=c['init']['inventory_tag'],
                                                     **({'diagnostic_format': c['init']['diagnostic_format']}
                                                        if 'diagnostic_format' in c['init'] else {})),
            device_tree=dict(sha256=sha256(c['dtb']), size=len(c['dtb'])),
            memory_plan=dict(result=layouts[pid]['result'], relocation=layouts[pid]['relocation']),
            design=design)
        profiles.append(entry)
    return dict(
        schema_version=1, id='atm7039s-part3-profiles-build', warning=WARNING, build_identity=bid,
        repository=dict(revision=repo), inputs=inputs, reference=dict(build_identity=refman['build_identity'],
                                                                       boot_files=refman['boot_files']),
        recovery=dict(build_identity=next(iter(stages.values()))['build_id'], timeout_ms=lk['recovery']['confirmation_timeout_ms'],
                      stages={k: dict(size=v['stage']['size'], sha256=v['stage']['sha256']) for k, v in stages.items()}),
        kernel_l1=None if not k1 else dict(identity=k1['identity'], zimage=dict(
            size=(k1['kdir'] / 'arch/arm/boot/zImage').stat().st_size, sha256=fsha(k1['kdir'] / 'arch/arm/boot/zImage')),
            config_sha256=fsha(k1['kdir'] / '.config'), patches=lk['kernel_l1']['patches']),
        init={str(p): dict(identity=v['identity'], size=v['size'], sha256=sha256(v['data'])) for p, v in inits.items()},
        ramdisks={str(p): dict(size=len(v['image']), sha256=sha256(v['image'])) for p, v in rds.items()},
        dtbs={p: dict(size=len(b), sha256=sha256(b)) for p, b in dtbs.items()},
        profiles=profiles, authorization=lk['authorization'])


def compare(a, b):
    a, b = Path(a), Path(b)
    rows = []
    for f in sorted(p.relative_to(a) for p in a.rglob('*') if p.is_file() and 'generic-emulation' not in p.parts and (
            p.parts[-2] == 'boot' or p.name in ('rcv-R.bin', 'rcv-L0.bin', 'rcv-L1.bin', 'rcv-L2.bin', 'init-p0',
                                                 'init-p1', 'init-p2', 'init-pl0', 'zImage') or p.suffix == '.dtb')):
        pb = b / f
        rows.append(dict(file=str(f), identical=pb.exists() and fsha(a / f) == fsha(pb), sha256_a=fsha(a / f),
                         sha256_b=fsha(pb) if pb.exists() else None))
    return dict(files=rows, identical=bool(rows) and all(r['identical'] for r in rows))


def verify(out):
    out = Path(out)
    if (out / 'BUILD-INCOMPLETE').exists():
        raise BuildError(f'{out} holds an interrupted build')
    man = json.loads((out / 'profiles.json').read_text())
    rows = []
    for p in man['profiles']:
        if p['id'] == 'B' or not p.get('built'):
            continue
        for f, d in p['boot_files'].items():
            q = out / p['id'] / 'boot' / f
            rows.append(dict(check=f'{p["id"]}/{f}', passed=q.exists() and fsha(q) == d['sha256']))
    rows.append(dict(check='identity inputs unchanged', passed=identity_inputs() == man['inputs']))
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build')
    b.add_argument('--out', type=Path, default=DEFAULT_OUT)
    b.add_argument('--reference', type=Path, default=lb.DEFAULT_OUT)
    b.add_argument('--jobs', type=int, default=os.cpu_count())
    b.add_argument('--skip-l1-kernel', action='store_true')
    c = sub.add_parser('compare')
    c.add_argument('a', type=Path)
    c.add_argument('b', type=Path)
    c.add_argument('--json', type=Path)
    v = sub.add_parser('verify')
    v.add_argument('--out', type=Path, default=DEFAULT_OUT)
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'build':
            build(a.out, a.reference, a.jobs, a.skip_l1_kernel)
        elif a.cmd == 'compare':
            r = compare(a.a, a.b)
            if a.json:
                a.json.write_text(json.dumps(r, indent=1) + '\n')
            for x in r['files']:
                print(('IDENTICAL ' if x['identical'] else 'DIFFERENT ') + x['file'])
            print('IDENTICAL' if r['identical'] else 'DIFFERENT')
            return 0 if r['identical'] else 1
        else:
            rows = verify(a.out)
            for r in rows:
                print(('PASS ' if r['passed'] else 'FAIL ') + r['check'])
            return 0 if all(r['passed'] for r in rows) else 1
    except BuildError as e:
        print(f'FAIL {e}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
