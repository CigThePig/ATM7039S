#!/usr/bin/env python3
"""Build, statically verify and package the ATM7039S recovery stage and its composite boot images (PR #12 part 3).

    python baremetal/recovery/build.py stage [--out DIR]                    # the four stage binaries (no payload)
    python baremetal/recovery/build.py compose --profile L0 --zimage Z --linux-build ID --out FILE.uimg

Normally driven by tools/part3_build.py, which supplies the Linux payload of each profile. Reference toolchain:
LLVM/Clang 18 (the PR #11 payload toolchain).

The stage is compiled from its own sources (start.S, main.c, record.h, rcv.ld) and these diag-2 sources, used
UNCHANGED from baremetal/diag (pinned by SHA-256 below, so a diag-2 change cannot silently enter the stage):
pmic.c (I2C1/PMIC transport and the verified write), timer.c (T0 gate/enable/advance check), console.c, lib.c,
fdt.c and, for profile L2 only, export.c with the vendored QR encoder. The generated header out/measurements.h has
the diag-2 layout (struct meas, M_* indices) so those files compile against the recovery inventory.

Composite image (the Part 2 candidate A, validated here and by tools/part3_validate.py):
    uImage payload = [stage binary, descriptor patched][zero padding to a 4 KiB boundary][Linux zImage, unchanged]
loaded by the original U-Boot at 0x7fc0 (payload at 0x8000), entered at 0x8000. The descriptor (.desc, fixed at
0x8400) carries the profile, the zImage offset/size/CRC-32/SHA-256, the confirmation timeout and the expected Linux
build identity; the stage refuses to launch a payload that does not match it. Profile R carries no payload.

Static checks (any failure stops the build): pinned diag-2 sources unchanged; ELF 32-bit ARM, entry 0x8000; loaded
image within [0x8000, 0x48000); .bss/stacks within [0x800000, 0xc00000); no undefined symbols; no FP/SIMD,
SVC/SMC/HVC/BKPT/UDF or Monitor switch; the only coprocessor write is VBAR in vbar_write; every MRC is a generated
CP15 stub or a fault-handler DFSR/DFAR read; device stores only in i2c_write32, called only from the termination
observation wrapper rcv_obs_i2c_write32 (rcv-diag-2, pmic_obs.h force-included into the unchanged pmic.c), which is
called only from pmic.c's transport functions; legacy header and CRCs valid; the embedded zImage bytes equal the input zImage.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import zlib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DIAG = ROOT / 'baremetal' / 'diag'
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / 'tools'))
import inventory  # noqa: E402
import legacy_uimage  # noqa: E402

OUT = HERE / 'out'
LOAD = ENTRY = 0x8000
STAGE_LIMIT = 0x48000
RAM_RANGE = (0x00800000, 0x00C00000)
PAYLOAD_ALIGN = 0x1000
PROFILES = {'R': 1, 'L0': 2, 'L1': 3, 'L2': 4}
TIMEOUT_MS = 15000
REFERENCE_CLANG_MAJOR = 18
OWN_SOURCES = ['start.S', 'main.c', 'record.h', 'rcv.ld', 'inventory.py', 'build.py', 'pmic_obs.h']
DIAG_REUSED = {   # path under baremetal/diag -> SHA-256 of the physically tested/reviewed diag-2 source
    'pmic.c': None, 'timer.c': None, 'console.c': None, 'lib.c': None, 'fdt.c': None, 'fdt.h': None, 'rt.h': None,
    'export.c': None, 'export.h': None, 'include/assert.h': None, 'include/stdlib.h': None, 'include/string.h': None,
    'third_party/qrcodegen/qrcodegen.c': '300eff07ee25baaa7578f20284411638154716379437391e7e689c0e6ce81403',
    'third_party/qrcodegen/qrcodegen.h': 'e82df4bff37d18b5863b9e7486fe6bda1b6cda8c3b9ecebfec473907265cb589',
    'third_party/font8x8/font8x8_basic.h': '49d8df366296b203ca3211bc0672cf2a762135bf12710735b6292756b19dffd5',
}
PINNED_FILE = HERE / 'diag2-reuse.json'
DIAG_C = ['pmic.c', 'timer.c', 'console.c', 'lib.c', 'fdt.c']
L2_DIAG_C = ['export.c', 'third_party/qrcodegen/qrcodegen.c']
CFLAGS = ['--target=armv7a-none-eabi', '-mcpu=cortex-a9', '-marm', '-mfloat-abi=soft', '-mfpu=none',
          '-mno-unaligned-access', '-ffreestanding', '-fno-builtin', '-fno-common', '-fno-pic', '-fno-stack-protector',
          '-fno-exceptions', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables', '-O2', '-g0', '-Wall',
          '-Wextra', '-Wno-unused-parameter', '-std=c11', '-ffile-prefix-map=' + str(ROOT) + '=.']
DESC_FIELDS = '<8sIIIIIIIIII16s32sI'
DESC_SIZE = struct.calcsize(DESC_FIELDS)
PROFILE_SPLIT_EXPORT = 4          # manifest "profile" byte of the pre-Linux record export (DIAG_PROFILE of export.c)


class BuildError(RuntimeError):
    pass


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def tool(name):
    for cand in (f'{name}-{REFERENCE_CLANG_MAJOR}', name, *(f'{name}-{v}' for v in range(30, 13, -1))):
        found = shutil.which(cand)
        if found:
            return found
    raise BuildError(f'{name} not found (install clang, lld and llvm)')


def run(cmd):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True)
    if r.returncode:
        raise BuildError(f'{" ".join(map(str, cmd))} failed:\n{r.stdout}{r.stderr}')
    return r.stdout + r.stderr


def clang_major():
    m = re.search(r'clang version (\d+)', run([tool('clang'), '--version']))
    return int(m.group(1)) if m else None


def reuse_digests():
    return {k: sha256((DIAG / k).read_bytes()) for k in DIAG_REUSED}


def check_reuse():
    """The diag-2 sources the stage compiles must equal the reviewed ones recorded in diag2-reuse.json."""
    pinned = json.loads(PINNED_FILE.read_text())['sources']
    now = reuse_digests()
    diff = {k: (pinned.get(k), v) for k, v in now.items() if pinned.get(k) != v}
    for k, v in DIAG_REUSED.items():
        if v and now[k] != v:
            diff[k] = (v, now[k])
    if diff:
        raise BuildError(f'reused diag-2 sources differ from baremetal/recovery/diag2-reuse.json: {diff}')


def build_id():
    """'r3-' + 13 hex digits over the stage's own sources and the reused diag-2 sources (profile-independent)."""
    h = hashlib.sha256()
    for name in OWN_SOURCES:
        h.update(name.encode() + b'\0' + (HERE / name).read_bytes() + b'\0')
    h.update((HERE / 'measurements.json').read_bytes())
    for name, digest in sorted(reuse_digests().items()):
        h.update(f'diag/{name}={digest}\0'.encode())
    return 'r3-' + h.hexdigest()[:13]


def c_ident(ident):
    return 'M_' + re.sub(r'[^A-Za-z0-9]', '_', ident).upper()


def generate(out):
    doc = inventory.document()
    ms = doc['measurements']
    import importlib.util
    spec = importlib.util.spec_from_file_location('diag_inventory', DIAG / 'inventory.py')
    di = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(di)
    sections = []
    for m in ms:
        if m['section'] not in sections:
            sections.append(m['section'])
    gates = ['none', 'cbar'] + [g for g in di.GATES if g.startswith('en')]
    kinds = {'entry': 0, 'cp15': 1, 'mmio': 2, 'blob': 3, 'pmic': 4}
    cp15 = [m for m in ms if m['kind'] == 'cp15']
    tag = int(hashlib.sha256(inventory.serial(doc).encode()).hexdigest()[:8], 16)
    h = ['/* Generated by baremetal/recovery/build.py from baremetal/recovery/inventory.py. Do not edit. */',
         '#ifndef DIAG_MEAS_H', '#define DIAG_MEAS_H', '#include "rt.h"', f'#define M_COUNT {len(ms)}',
         f'#define INVENTORY_TAG {tag:#010x}u', f'#define BUILD_ID "{build_id()}"',
         'enum { MK_ENTRY = 0, MK_CP15 = 1, MK_MMIO = 2, MK_BLOB = 3, MK_PMIC = 4 };',
         'enum { ' + ', '.join(f'SEC_{s.upper()} = {i}' for i, s in enumerate(sections)) + ' };',
         'enum { ' + ', '.join(f'G_{g.upper().replace(".", "_")} = {i}' for i, g in enumerate(gates)) + ' };',
         'struct meas { u32 address; u16 aux; u8 kind; u8 section; u8 gate; u8 repeat; u8 probe; u8 cls; '
         'u8 control; u8 s0; u8 s1; };',
         'static const u8 GATE_REG[] = {' + ', '.join(str(di.GATES[g][0]) if g.startswith('en') else '0'
                                                       for g in gates) + '};',
         'static const u8 GATE_BIT[] = {' + ', '.join(str(di.GATES[g][1]) if g.startswith('en') else '0'
                                                       for g in gates) + '};',
         'static const struct meas MEAS[M_COUNT] = {']
    for m in ms:
        if m['kind'] == 'entry':
            aux, addr = m['slot'], 0
        elif m['kind'] == 'cp15':
            aux, addr = cp15.index(m), 0
        elif m['kind'] == 'pmic':
            aux, addr = m['pmic_reg'], 0
        else:
            aux, addr = 0, m['address']
        gate = m['gate'] if m['gate'] in gates else 'none'
        r = m['roles']
        h.append(f'    /* {m["index"]:3d} {m["id"]} */ {{{addr:#010x}u, {aux}, {kinds[m["kind"]]}, '
                 f'SEC_{m["section"].upper()}, G_{gate.upper().replace(".", "_")}, 1, {int(bool(m.get("probe")))}, '
                 f'{int(m["cls"][1])}, {int("control" in r)}, {int("s0" in r)}, {int("s1" in r)}}},')
    h.append('};')
    for m in ms:
        h.append(f'#define {c_ident(m["id"])} {m["index"]}')
    h.append('typedef u32 (*cp15_fn)(void);')
    h += [f'u32 cp15_read_{i}(void);' for i in range(len(cp15))]
    h.append('static const cp15_fn CP15_FN[] = {' + ', '.join(f'cp15_read_{i}' for i in range(len(cp15))) + '};')
    term = doc['termination']
    h.append('static const u8 TERM_REG[3] = {' + ', '.join(str(t['pmic_reg']) for t in term) + '};')
    h.append('static const u16 TERM_MASK[3] = {' + ', '.join(f'{t["mask"]:#06x}' for t in term) + '};')
    h.append('static const u16 TERM_VALUE[3] = {' + ', '.join(f'{t["value"]:#06x}' for t in term) + '};')
    h.append('void linux_handoff(u32 zimage, u32 vbar) __attribute__((noreturn));')
    h.append('#endif')
    s = ['@ Generated by baremetal/recovery/build.py: one read stub per CP15 row. Do not edit.',
         '        .syntax unified', '        .arch armv7-a', '        .arm', '        .section .text.cp15, "ax", %progbits']
    for i, m in enumerate(cp15):
        a = m['access']
        s += [f'        .global cp15_read_{i}', f'        .type cp15_read_{i}, %function',
              f'cp15_read_{i}:                     @ {m["id"]}', '        mov     r0, #0',
              f'        mrc     p15, {a["opc1"]}, r0, c{a["crn"]}, c{a["crm"]}, {a["opc2"]}', '        bx      lr']
    s.append('')
    out.mkdir(parents=True, exist_ok=True)
    (out / 'measurements.h').write_text('\n'.join(h) + '\n')
    (out / 'cp15_stubs.S').write_text('\n'.join(s) + '\n')
    return dict(cp15=[m['id'] for m in cp15], tag=tag)


def compile_profile(profile, out):
    p = PROFILES[profile]
    inc = ['-I', str(out), '-I', str(HERE), '-I', str(DIAG / 'include'), '-I', str(DIAG)]
    defs = [f'-DRCV_PROFILE={p}', f'-DRCV_TIMEOUT_MS={TIMEOUT_MS}']
    objs = []
    srcs = [(HERE / 'main.c', 1)] + [(DIAG / s, 1) for s in DIAG_C]
    if p == 4:
        srcs += [(DIAG / 'export.c', PROFILE_SPLIT_EXPORT), (DIAG / 'third_party/qrcodegen/qrcodegen.c', 1)]
    for src, diag_profile in srcs:
        obj = out / f'{profile}-{src.stem}.o'
        # rcv-diag-2: the pinned transport is compiled with the termination-observation wrappers (pmic_obs.h)
        obs = ['-include', str(HERE / 'pmic_obs.h')] if src.name == 'pmic.c' else []
        run([tool('clang'), *CFLAGS, *defs, f'-DDIAG_PROFILE={diag_profile}', *inc, *obs, '-c', src, '-o', obj])
        objs.append(obj)
    for src in (HERE / 'start.S', out / 'cp15_stubs.S'):
        obj = out / f'{profile}-{src.stem}-s.o'
        run([tool('clang'), '--target=armv7a-none-eabi', '-mcpu=cortex-a9', '-marm', '-c', src, '-o', obj])
        objs.append(obj)
    elf, mp = out / f'rcv-{profile}.elf', out / f'rcv-{profile}.map'
    run([tool('ld.lld'), '-T', HERE / 'rcv.ld', '-static', '-nostdlib', '--build-id=none', '-Map', mp,
         '--no-undefined', *objs, '-o', elf])
    binary = out / f'rcv-{profile}.bin'
    run([tool('llvm-objcopy'), '-O', 'binary', '--only-section=.entry', '--only-section=.desc',
         '--only-section=.text', '--only-section=.rodata', '--only-section=.data', elf, binary])
    (out / f'rcv-{profile}.dis').write_text(run([tool('llvm-objdump'), '-d', '--no-show-raw-insn', elf]))
    return elf, binary


def elf_info(elf_path, payload):
    from elftools.elf.elffile import ELFFile
    with open(elf_path, 'rb') as f:
        elf = ELFFile(f)
        h = elf.header
        if (elf.elfclass, elf.little_endian, h['e_machine'], h['e_type'], h['e_entry']) != \
                (32, True, 'EM_ARM', 'ET_EXEC', ENTRY):
            raise BuildError('not a 32-bit little-endian ARM executable with entry 0x8000')
        symtab = elf.get_section_by_name('.symtab')
        syms = {s.name: s['st_value'] for s in symtab.iter_symbols() if s.name}
        sizes = {s.name: s['st_size'] for s in symtab.iter_symbols() if s.name}
        undefined = [s.name for s in symtab.iter_symbols() if s.name and s['st_shndx'] == 'SHN_UNDEF']
        if undefined:
            raise BuildError(f'undefined symbols {undefined}')
        sections = {s.name: (s['sh_addr'], s['sh_size'], s['sh_type']) for s in elf.iter_sections()
                    if s['sh_flags'] & 2}
    loaded = {k: v for k, v in sections.items() if v[2] != 'SHT_NOBITS'}
    nobits = {k: v for k, v in sections.items() if v[2] == 'SHT_NOBITS'}
    lo = min(v[0] for v in loaded.values())
    hi = max(v[0] + v[1] for v in loaded.values())
    if lo != LOAD or hi > STAGE_LIMIT or hi - lo != len(payload):
        raise BuildError(f'loaded image [{lo:#x}, {hi:#x}) is not [0x8000, <={STAGE_LIMIT:#x}) or differs from the binary')
    for name, (a, n, _) in nobits.items():
        if not (RAM_RANGE[0] <= a and a + n <= RAM_RANGE[1]):
            raise BuildError(f'{name} [{a:#x}, {a + n:#x}) outside the stage RAM {RAM_RANGE}')
    if sizes.get('rcv_desc') != DESC_SIZE or syms['rcv_desc'] != 0x8400:
        raise BuildError(f'descriptor is not {DESC_SIZE} bytes at 0x8400: {syms.get("rcv_desc")} {sizes.get("rcv_desc")}')
    return dict(sections={k: [f'{v[0]:#x}', v[1], v[2]] for k, v in sorted(sections.items())},
                symbols={k: v for k, v in syms.items() if not k.startswith('$')},
                sizes={k: v for k, v in sizes.items() if not k.startswith('$')})


def check_instructions(payload, symbols, n_cp15, profile):
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
    md = Cs(CS_ARCH_ARM, CS_MODE_ARM)
    text_end = symbols['__text_end']
    probe_lo, probe_hi = symbols['__probe_start'], symbols['__probe_end']
    funcs = sorted((v, k) for k, v in symbols.items() if LOAD <= v < text_end and not k.startswith('__'))

    def owner(addr):
        name = None
        for v, k in funcs:
            if v <= addr:
                name = k
            else:
                break
        return name
    rows = []
    addr = LOAD
    while addr < text_end:
        off = addr - LOAD
        if symbols['rcv_desc'] <= addr < symbols['rcv_desc'] + DESC_SIZE:
            addr += 4
            continue
        insn = next(md.disasm(payload[off:off + 4], addr), None)
        addr += 4
        if insn is not None:
            rows.append(insn)
    problems, mrc, mcr = [], [], []
    for i in rows:
        m = i.mnemonic
        if m.startswith('v') or m in ('vmrs', 'vmsr', 'fmstat'):
            problems.append(f'FP/SIMD instruction {m} at {i.address:#x}')
        if m in ('svc', 'smc', 'hvc', 'bkpt', 'udf') or m.startswith('svc'):
            problems.append(f'{m} at {i.address:#x}')
        if m.startswith('cps') and ('#0x16' in i.op_str or '#22' in i.op_str):
            problems.append(f'switch to Monitor mode at {i.address:#x}')
        if m.startswith('mrc'):
            mrc.append((i.address, i.op_str))
        if m.startswith('mcr'):
            mcr.append((i.address, owner(i.address), i.op_str))
    if len(mcr) != 1 or mcr[0][1] != 'vbar_write' or 'c12, c0' not in mcr[0][2]:
        problems.append(f'coprocessor writes other than the single VBAR write: {mcr}')
    for a, ops in mrc:
        norm = ops.replace(', 0', ', #0')
        if probe_lo <= a < probe_hi:
            continue
        if owner(a) in ('fault_common_lr', 'fault_common_dab') and ('c5, c0, #0' in norm or 'c6, c0, #0' in norm):
            continue
        problems.append(f'MRC outside the generated stubs at {a:#x} ({owner(a)}): {ops}')
    if sum(1 for k in symbols if k.startswith('cp15_read_')) != n_cp15:
        problems.append('CP15 stub count differs from the inventory')
    def callers_of(name):
        target = symbols[name]
        return sorted({owner(i.address) for i in rows if i.mnemonic == 'bl' and i.op_str.lstrip('#') and
                       int(i.op_str.lstrip('#'), 16) == target})
    # rcv-diag-2: device stores go transport -> rcv_obs_i2c_write32 (observation wrapper, pmic_obs.h) -> i2c_write32
    callers = callers_of('i2c_write32')
    if callers != ['rcv_obs_i2c_write32']:
        problems.append(f'i2c_write32 called other than from the observation wrapper: {callers}')
    wrapped = callers_of('rcv_obs_i2c_write32')
    if not wrapped or not set(wrapped) <= {'pmic_read', 'pmic_write', 'pmic_write_verified', 'recover'}:
        problems.append(f'the I2C write wrapper is called outside the diag-2 PMIC transport: {wrapped}')
    callers = wrapped
    vbar_calls = sorted({owner(i.address) for i in rows if i.mnemonic == 'bl' and i.op_str.lstrip('#') and
                         int(i.op_str.lstrip('#'), 16) == symbols['vbar_write']})
    if vbar_calls != ['linux_handoff', 'rcv_main']:
        problems.append(f'vbar_write callers {vbar_calls} (expected rcv_main to install, linux_handoff to restore)')
    if problems:
        raise BuildError('instruction checks failed:\n  ' + '\n  '.join(problems))
    return dict(instructions=len(rows), mrc=len(mrc), mcr=[f'{a:#x} {o}: {s}' for a, o, s in mcr],
                i2c_write_callers=callers, vbar_write_callers=vbar_calls,
                probe_region=[f'{probe_lo:#x}', f'{probe_hi:#x}'])


def build_stage(out=OUT, profiles=tuple(PROFILES)):
    out = Path(out)
    check_reuse()
    gen = generate(out)
    rec = {}
    for profile in profiles:
        elf, binary = compile_profile(profile, out)
        payload = binary.read_bytes()
        info = elf_info(elf, payload)
        insns = check_instructions(payload, info['symbols'], len(gen['cp15']), profile)
        rec[profile] = dict(profile=profile, build_id=build_id(), stage=dict(file=binary.name, size=len(payload),
                            sha256=sha256(payload)), elf_sha256=sha256(elf.read_bytes()),
                            sections=info['sections'], static_checks=insns, inventory_tag=f'{gen["tag"]:#010x}',
                            key_symbols={k: f'{info["symbols"][k]:#x}' for k in
                                         ('_start', 'linux_handoff', 'entry_save', 'handoff_target', 'rcv_desc',
                                          'vectors', '__probe_start', '__probe_end', '__bss_start', '__bss_end',
                                          '__svc_stack_top', '__image_end', 'rcv_main') if k in info['symbols']},
                            image_end=info['symbols']['__image_end'], desc_address=info['symbols']['rcv_desc'],
                            timeout_ms=TIMEOUT_MS)
    return rec, gen


def descriptor(profile, payload_offset, zimage, linux_build):
    kind = 0 if zimage is None else 1
    z = zimage or b''
    lb = (linux_build or '').encode()[:16].ljust(16, b'\0')
    flags = 1 if PROFILES[profile] == 4 else 0
    fields = [b'A7RCVDSC', 1, PROFILES[profile], kind, payload_offset if kind else 0, len(z),
              zlib.crc32(z) if kind else 0, TIMEOUT_MS, flags, 0x0FD2C000 if flags else 0, 0x10000 if flags else 0,
              lb, hashlib.sha256(z).digest() if kind else bytes(32)]
    body = struct.pack(DESC_FIELDS[:-1], *fields)
    return body + struct.pack('<I', zlib.crc32(body))


def compose(profile, stage_bin, stage_rec, zimage=None, linux_build=None, name=None):
    """Return (uImage bytes, layout dict). The zImage is appended unchanged at a 4 KiB boundary."""
    if (zimage is None) != (profile == 'R'):
        raise BuildError('profile R carries no payload; L0/L1/L2 need a zImage')
    stage = bytearray(stage_bin)
    off = stage_rec['desc_address'] - LOAD
    if bytes(stage[off:off + 8]) != b'A7RCVDSC':
        raise BuildError('descriptor placeholder not found in the stage binary')
    payload_offset = (len(stage) + PAYLOAD_ALIGN - 1) // PAYLOAD_ALIGN * PAYLOAD_ALIGN if zimage else 0
    stage[off:off + DESC_SIZE] = descriptor(profile, payload_offset, zimage, linux_build)
    body = bytes(stage)
    if zimage is not None:
        if struct.unpack_from('<I', zimage, 0x24)[0] != 0x016F2818:
            raise BuildError('payload is not a zImage (magic 0x016f2818 at +0x24)')
        body = body + bytes(payload_offset - len(stage)) + zimage
    img = legacy_uimage.build(body, 'kernel', name=(name or f'ATM7039S recovery {profile}').encode())
    rows, hdr = legacy_uimage.check(img, 'kernel')
    if not all(r['passed'] for r in rows):
        raise BuildError(f'legacy image check failed: {rows}')
    lay = dict(profile=profile, stage_size=len(stage), stage_sha256_patched=sha256(body[:len(stage)]),
               descriptor=dict(address=f'{stage_rec["desc_address"]:#x}', size=DESC_SIZE,
                               sha256=sha256(bytes(stage[off:off + DESC_SIZE]))),
               payload=None, image_size=len(img), image_sha256=sha256(img), header=hdr)
    if zimage is not None:
        emb = body[payload_offset:payload_offset + len(zimage)]
        if emb != zimage:
            raise BuildError('embedded zImage differs from the input')
        lay['payload'] = dict(kind='zImage', offset=f'{payload_offset:#x}', address=f'{LOAD + payload_offset:#x}',
                              size=len(zimage), sha256=sha256(zimage), crc32=f'{zlib.crc32(zimage):#010x}',
                              end_address=f'{LOAD + payload_offset + len(zimage):#x}',
                              padding=payload_offset - len(stage), linux_build=linux_build)
    return img, lay


def write_reuse_pin():
    PINNED_FILE.write_text(json.dumps(dict(
        note='SHA-256 of the diag-2 sources the recovery stage compiles unchanged (baremetal/diag). A difference stops '
             'baremetal/recovery/build.py: the reviewed transport, timer check and drawing code cannot change silently.',
        sources=reuse_digests()), indent=1, sort_keys=True) + '\n')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('stage')
    s.add_argument('--out', type=Path, default=OUT)
    sub.add_parser('pin-reuse', help='record the current diag-2 source digests (reviewed change only)')
    c = sub.add_parser('compose')
    c.add_argument('--profile', choices=sorted(PROFILES), required=True)
    c.add_argument('--zimage', type=Path)
    c.add_argument('--linux-build')
    c.add_argument('--out', type=Path, required=True)
    c.add_argument('--stage-dir', type=Path, default=OUT)
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'pin-reuse':
            write_reuse_pin()
            print(f'wrote {PINNED_FILE}')
            return 0
        if inventory.main([]) != 0:
            return 1
        if a.cmd == 'stage':
            rec, _ = build_stage(a.out)
            (a.out / 'stage-manifest.json').write_text(json.dumps(rec, indent=1, sort_keys=True) + '\n')
            for k, r in rec.items():
                print(f'{k:3} stage {r["stage"]["size"]:6} bytes  sha256 {r["stage"]["sha256"]}  ({r["build_id"]})')
            print(f'static checks: PASS (clang {clang_major()})')
            return 0
        rec, _ = build_stage(a.stage_dir, (a.profile,))
        z = a.zimage.read_bytes() if a.zimage else None
        img, lay = compose(a.profile, (a.stage_dir / f'rcv-{a.profile}.bin').read_bytes(), rec[a.profile], z,
                           a.linux_build)
        a.out.write_bytes(img)
        print(json.dumps(lay, indent=1, default=str))
        return 0
    except BuildError as e:
        print(f'FAIL {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
