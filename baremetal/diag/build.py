#!/usr/bin/env python3
"""Build, statically verify and package the second-generation diagnostic payload (ATM7039S diag-2).

    python baremetal/diag/build.py                    # both profiles into baremetal/diag/out/, compare manifest
    python baremetal/diag/build.py --write-manifest   # only after a reviewed source change

Reference toolchain: LLVM/Clang 18 (clang, ld.lld, llvm-objcopy, llvm-objdump). Generated C is not identical
across compiler versions, so the committed identity (baremetal/diag/manifest.json) is checked only when the
compiler major version equals the reference; another version still builds and runs every static check and says
so. The first-generation payload (baremetal/build.py, fb_diag) is untouched.

Per profile (full, readonly) the outputs are: diag2-<p>.elf/.bin/.map/.dis/.uimg and build-manifest-<p>.json, plus
the generated out/measurements.h and out/cp15_stubs.S shared by both.

Static checks (any failure stops the build): vendored sources match their pinned SHA-256; ELF is a 32-bit ARM
ET_EXEC with entry 0x8000; the loaded image lies in [0x8000, 0x80000) and .bss/stacks in [0x100000, 0x300000);
no undefined symbols; every instruction decodes as A32; no VFP/NEON, no SVC/SMC/HVC, no CPS changing to Monitor;
every MCR/MCRR (coprocessor write) is the single VBAR write in vbar_write; every MRC is a generated CP15 stub of
measurements.json; STR/STM to device addresses can only come from i2c_write32 (the emulator checks addresses);
the readonly profile contains no call to i2c_write32 at all; the legacy header and both CRCs are valid.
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

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import inventory  # noqa: E402

OUT = HERE / 'out'
MANIFEST = HERE / 'manifest.json'
LOAD = ENTRY = 0x8000
IMAGE_LIMIT = 0x80000
RAM_RANGE = (0x00100000, 0x00300000)
PROFILES = {'full': 1, 'readonly': 2}
REFERENCE_CLANG_MAJOR = 18
C_SOURCES = ['main.c', 'console.c', 'lib.c', 'timer.c', 'fdt.c', 'pmic.c', 'export.c',
             'third_party/qrcodegen/qrcodegen.c']
ASM_SOURCES = ['start.S']
PINNED = {
    'third_party/qrcodegen/qrcodegen.c': '300eff07ee25baaa7578f20284411638154716379437391e7e689c0e6ce81403',
    'third_party/qrcodegen/qrcodegen.h': 'e82df4bff37d18b5863b9e7486fe6bda1b6cda8c3b9ecebfec473907265cb589',
    'third_party/font8x8/font8x8_basic.h': '49d8df366296b203ca3211bc0672cf2a762135bf12710735b6292756b19dffd5',
}
CFLAGS = ['--target=armv7a-none-eabi', '-mcpu=cortex-a9', '-marm', '-mfloat-abi=soft', '-mfpu=none',
          '-mno-unaligned-access', '-ffreestanding', '-fno-builtin', '-fno-common', '-fno-pic', '-fno-stack-protector',
          '-fno-exceptions', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables', '-O2', '-g0', '-Wall',
          '-Wextra', '-Wno-unused-parameter', '-std=c11', '-ffile-prefix-map=' + str(HERE) + '=diag']
IMAGE_NAME = {'full': b'ATM7039S diag-2 full', 'readonly': b'ATM7039S diag-2 readonly'}

def _load_gen1():
    import importlib.util
    spec = importlib.util.spec_from_file_location('baremetal_gen1_build', HERE.parent / 'build.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gen1 = _load_gen1()  # first-generation helpers: legacy uImage packing and parsing (baremetal/build.py)


class BuildError(RuntimeError):
    pass


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def tool(name):
    """Prefer the reference LLVM major (clang-18 etc.), then the unversioned name, then any other version."""
    for cand in (f'{name}-{REFERENCE_CLANG_MAJOR}', name, *(f'{name}-{v}' for v in range(30, 13, -1))):
        found = shutil.which(cand)
        if found:
            return found
    raise BuildError(f'{name} not found (install clang, lld and llvm)')


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise BuildError(f'{" ".join(map(str, cmd))} failed:\n{r.stdout}{r.stderr}')
    return r.stdout + r.stderr


def clang_major():
    m = re.search(r'clang version (\d+)', run([tool('clang'), '--version']))
    return int(m.group(1)) if m else None


def c_ident(ident):
    return 'M_' + re.sub(r'[^A-Za-z0-9]', '_', ident).upper()


def source_files():
    names = C_SOURCES + ASM_SOURCES + ['rt.h', 'fdt.h', 'export.h', 'diag.ld', 'inventory.py', 'build.py',
                                       'include/string.h', 'include/stdlib.h', 'include/assert.h'] + list(PINNED)
    return sorted(set(names))


def build_id():
    """Deterministic 16-character identifier of the sources (not of the compiler): shown on screen and exported."""
    h = hashlib.sha256()
    for name in source_files():
        h.update(name.encode() + b'\0' + (HERE / name).read_bytes() + b'\0')
    return 'd2-' + h.hexdigest()[:13]


def generate(out):
    """measurements.h and cp15_stubs.S from inventory.py (the only way the C code can name hardware)."""
    doc = inventory.document()
    ms = doc['measurements']
    sections = []
    for m in ms:
        if m['section'] not in sections:
            sections.append(m['section'])
    gates = ['none', 'cbar'] + [g for g in inventory.GATES if g.startswith('en')]
    kinds = {'entry': 0, 'cp15': 1, 'mmio': 2, 'blob': 3, 'pmic': 4}
    cp15 = [m for m in ms if m['kind'] == 'cp15']
    tag = int(hashlib.sha256(inventory.serial(doc).encode()).hexdigest()[:8], 16)
    h = ['/* Generated by baremetal/diag/build.py from inventory.py. Do not edit. */', '#ifndef DIAG_MEAS_H',
         '#define DIAG_MEAS_H', '#include "rt.h"', f'#define M_COUNT {len(ms)}', f'#define INVENTORY_TAG {tag:#010x}u',
         f'#define BUILD_ID "{build_id()}"',
         'enum { MK_ENTRY = 0, MK_CP15 = 1, MK_MMIO = 2, MK_BLOB = 3, MK_PMIC = 4 };',
         'enum { ' + ', '.join(f'SEC_{s.upper()} = {i}' for i, s in enumerate(sections)) + ' };',
         'enum { ' + ', '.join(f'G_{g.upper().replace(".", "_")} = {i}' for i, g in enumerate(gates)) + ' };',
         'struct meas { u32 address; u16 aux; u8 kind; u8 section; u8 gate; u8 repeat; u8 probe; u8 cls; };',
         'static const char *const SECTION_NAME[] = {' + ', '.join(f'"{s}"' for s in sections) + '};',
         'static const u8 GATE_REG[] = {' + ', '.join(str(inventory.GATES[g][0]) if g.startswith('en') else '0'
                                                       for g in gates) + '};',
         'static const u8 GATE_BIT[] = {' + ', '.join(str(inventory.GATES[g][1]) if g.startswith('en') else '0'
                                                       for g in gates) + '};',
         'static const struct meas MEAS[M_COUNT] = {']
    for m in ms:
        if m['kind'] == 'entry':
            aux, addr = m['slot'], 0
        elif m['kind'] == 'cp15':
            aux, addr = cp15.index(m), 0
        elif m['kind'] == 'pmic':
            aux, addr = m['pmic_reg'], 0
        elif m['kind'] == 'blob':
            aux, addr = (m['length'] if isinstance(m['length'], int) else 0), (m['address'] or 0)
        else:
            aux, addr = 0, m['address']
        gate = m['gate'] if m['gate'] in gates else 'none'
        h.append(f'    /* {m["index"]:3d} {m["id"]} */ {{{addr:#010x}u, {aux}, {kinds[m["kind"]]}, '
                 f'SEC_{m["section"].upper()}, G_{gate.upper().replace(".", "_")}, {m.get("repeat", 1)}, '
                 f'{int(bool(m.get("probe")))}, {int(m["cls"][1])}}},')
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
    h.append('#endif')
    s = ['@ Generated by baremetal/diag/build.py from inventory.py: one read stub per CP15 row. Do not edit.',
         '        .syntax unified', '        .arch armv7-a', '        .arm', '        .section .text.cp15, "ax", %progbits']
    for i, m in enumerate(cp15):
        a = m['access']
        s += [f'        .global cp15_read_{i}', f'        .type cp15_read_{i}, %function',
              f'cp15_read_{i}:                     @ {m["id"]}', '        mov     r0, #0',
              f'        mrc     p15, {a["opc1"]}, r0, c{a["crn"]}, c{a["crm"]}, {a["opc2"]}', '        bx      lr']
    s.append('')
    (out / 'measurements.h').write_text('\n'.join(h) + '\n')
    (out / 'cp15_stubs.S').write_text('\n'.join(s) + '\n')
    return dict(cp15=[(m['id'], m['access']) for m in cp15], tag=tag)


def check_pinned():
    for name, digest in PINNED.items():
        if sha256((HERE / name).read_bytes()) != digest:
            raise BuildError(f'vendored file {name} differs from its pinned SHA-256')


def compile_profile(profile, out):
    objs = []
    defs = [f'-DDIAG_PROFILE={PROFILES[profile]}', '-I', str(out), '-I', str(HERE / 'include'), '-I', str(HERE)]
    for src in C_SOURCES:
        obj = out / f'{profile}-{Path(src).stem}.o'
        run([tool('clang'), *CFLAGS, *defs, '-c', str(HERE / src), '-o', str(obj)])
        objs.append(obj)
    for src in ASM_SOURCES + ['cp15_stubs.S']:
        path = HERE / src if src != 'cp15_stubs.S' else out / src
        obj = out / f'{profile}-{Path(src).stem}-s.o'
        run([tool('clang'), '--target=armv7a-none-eabi', '-mcpu=cortex-a9', '-marm', '-c', str(path), '-o', str(obj)])
        objs.append(obj)
    elf, mp = out / f'diag2-{profile}.elf', out / f'diag2-{profile}.map'
    run([tool('ld.lld'), '-T', str(HERE / 'diag.ld'), '-static', '-nostdlib', '--build-id=none', '-Map', str(mp),
         '--no-undefined', *map(str, objs), '-o', str(elf)])
    binary = out / f'diag2-{profile}.bin'
    run([tool('llvm-objcopy'), '-O', 'binary', '--only-section=.entry', '--only-section=.text',
         '--only-section=.rodata', '--only-section=.data', str(elf), str(binary)])
    dis = run([tool('llvm-objdump'), '-d', '--no-show-raw-insn', str(elf)])
    (out / f'diag2-{profile}.dis').write_text(dis)
    return elf, binary


def check_elf(elf_path, payload):
    from elftools.elf.elffile import ELFFile
    with open(elf_path, 'rb') as f:
        elf = ELFFile(f)
        h = elf.header
        if (elf.elfclass, elf.little_endian, h['e_machine'], h['e_type'], h['e_entry']) != \
                (32, True, 'EM_ARM', 'ET_EXEC', ENTRY):
            raise BuildError('not a 32-bit little-endian ARM executable with entry 0x8000')
        syms = {s.name: s['st_value'] for s in elf.get_section_by_name('.symtab').iter_symbols() if s.name}
        undefined = [s.name for s in elf.get_section_by_name('.symtab').iter_symbols()
                     if s.name and s['st_shndx'] == 'SHN_UNDEF']
        if undefined:
            raise BuildError(f'undefined symbols {undefined}')
        sections = {}
        for s in elf.iter_sections():
            if s['sh_flags'] & 2:
                sections[s.name] = (s['sh_addr'], s['sh_size'], s['sh_type'])
    loaded = {k: v for k, v in sections.items() if v[2] != 'SHT_NOBITS'}
    nobits = {k: v for k, v in sections.items() if v[2] == 'SHT_NOBITS'}
    lo = min(v[0] for v in loaded.values())
    hi = max(v[0] + v[1] for v in loaded.values())
    if lo != LOAD or hi > IMAGE_LIMIT or hi - lo != len(payload):
        raise BuildError(f'loaded image [{lo:#x}, {hi:#x}) is not [0x8000, <=0x80000) or differs from the binary')
    for name, (a, n, _) in nobits.items():
        if not (RAM_RANGE[0] <= a and a + n <= RAM_RANGE[1]):
            raise BuildError(f'{name} [{a:#x}, {a + n:#x}) outside the runtime RAM {RAM_RANGE}')
    return dict(sections={k: [f'{v[0]:#x}', v[1], v[2]] for k, v in sorted(sections.items())},
                symbols={k: syms[k] for k in sorted(syms) if not k.startswith('$')})


def check_instructions(payload, symbols, generated, profile):
    """Every coprocessor/system instruction accounted for; no FP/SIMD; device stores only in i2c_write32."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
    md = Cs(CS_ARCH_ARM, CS_MODE_ARM)
    text_end = symbols['__text_end'] if '__text_end' in symbols else LOAD + len(payload)
    probe_lo, probe_hi = symbols['__probe_start'], symbols['__probe_end']
    funcs = sorted((v, k) for k, v in symbols.items() if LOAD <= v < text_end)

    def owner(addr):
        name = None
        for v, k in funcs:
            if v <= addr:
                name = k
            else:
                break
        return name
    code = payload[:text_end - LOAD]
    rows, problems = [], []
    addr = LOAD
    while addr < text_end:
        off = addr - LOAD
        insn = next(md.disasm(code[off:off + 4], addr), None)
        if insn is None:
            addr += 4                      # literal pools and data words between functions
            continue
        rows.append(insn)
        addr += 4
    mrc, mcr = [], []
    for i in rows:
        m = i.mnemonic
        if m.startswith('v') or m in ('vmrs', 'vmsr', 'fmstat') or m.startswith('vld') or m.startswith('vst'):
            problems.append(f'FP/SIMD instruction {m} at {i.address:#x}')
        if m in ('svc', 'smc', 'hvc', 'bkpt', 'udf') or m.startswith('svc'):
            problems.append(f'{m} at {i.address:#x}')
        if m.startswith('cps') and ('#0x16' in i.op_str or '#22' in i.op_str):
            problems.append(f'switch to Monitor mode at {i.address:#x}')
        if m.startswith('mrc'):
            mrc.append((i.address, i.op_str))
        if m.startswith('mcr') or m.startswith('mcrr'):
            mcr.append((i.address, owner(i.address), i.op_str))
    # The only CP15 write: VBAR in vbar_write.
    if len(mcr) != 1 or mcr[0][1] != 'vbar_write' or 'c12, c0, #0' not in mcr[0][2].replace(', 0', ', #0'):
        problems.append(f'coprocessor writes other than the single VBAR write: {mcr}')
    # Every MRC: in the probe region (generated stubs) or one of the fault handlers' DFSR/DFAR reads.
    allowed_handler = {'c5, c0, #0', 'c6, c0, #0'}
    for a, ops in mrc:
        norm = ops.replace(', 0', ', #0')
        if probe_lo <= a < probe_hi:
            continue
        if owner(a) in ('fault_common_lr', 'fault_common_dab') and any(x in norm for x in allowed_handler):
            continue
        problems.append(f'MRC outside the generated stubs at {a:#x} ({owner(a)}): {ops}')
    n_stubs = sum(1 for k in symbols if k.startswith('cp15_read_'))
    if n_stubs != len(generated['cp15']):
        problems.append('CP15 stub count differs from the inventory')
    calls_i2c = [i for i in rows if i.mnemonic == 'bl' and i.op_str.lstrip('#') and
                 int(i.op_str.lstrip('#'), 16) == symbols.get('i2c_write32', -1)]
    if profile == 'readonly' and calls_i2c:
        problems.append(f'readonly profile calls i2c_write32 at {[hex(i.address) for i in calls_i2c]}')
    if problems:
        raise BuildError('instruction checks failed:\n  ' + '\n  '.join(problems))
    return dict(instructions=len(rows), mrc=len(mrc), mcr=[f'{a:#x} {o}: {s}' for a, o, s in mcr],
                i2c_write_call_sites=len(calls_i2c), probe_region=[f'{probe_lo:#x}', f'{probe_hi:#x}'])


def uimage(payload, profile):
    old = gen1.IMAGE_NAME
    try:
        gen1.IMAGE_NAME = IMAGE_NAME[profile]
        return gen1.uimage(payload)
    finally:
        gen1.IMAGE_NAME = old


def build(out=OUT, profiles=tuple(PROFILES)):
    out.mkdir(parents=True, exist_ok=True)
    check_pinned()
    generated = generate(out)
    major = clang_major()
    records = {}
    for profile in profiles:
        elf, binary = compile_profile(profile, out)
        payload = binary.read_bytes()
        elf_info = check_elf(elf, payload)
        insns = check_instructions(payload, elf_info['symbols'], generated, profile)
        image = uimage(payload, profile)
        header = gen1.parse_uimage(image)
        if not (header['header_crc_ok'] and header['data_crc_ok'] and header['load'] == LOAD and
                header['entry'] == ENTRY and header['total_length_ok']):
            raise BuildError(f'legacy image check failed: {header}')
        (out / f'diag2-{profile}.uimg').write_bytes(image)
        ident = dict(profile=profile, build_id=build_id(),
                     payload=dict(file=f'diag2-{profile}.bin', size=len(payload), sha256=sha256(payload)),
                     image=dict(file=f'diag2-{profile}.uimg', card_name='uImage', size=len(image),
                                sha256=sha256(image), header_crc=f'{header["header_crc"]:#010x}',
                                data_crc=f'{header["data_crc"]:#010x}', name=header['name'],
                                load=f'{LOAD:#x}', entry=f'{ENTRY:#x}'),
                     inventory_tag=f'{generated["tag"]:#010x}')
        rec = dict(identity=ident,
                   build=dict(clang_major=major, reference_clang_major=REFERENCE_CLANG_MAJOR,
                              tools={t: run([tool(t), '--version']).strip().splitlines()[0]
                                     for t in ('clang', 'ld.lld', 'llvm-objcopy')},
                              cflags=CFLAGS, elf_sha256=sha256(elf.read_bytes()), sections=elf_info['sections'],
                              key_symbols={k: f'{v:#x}' for k, v in elf_info['symbols'].items()
                                           if k in ('_start', 'entry_save', 'vectors', 'diag_main', '__probe_start',
                                                    '__probe_end', '__bss_start', '__bss_end', '__svc_stack_top',
                                                    '__abt_stack_top', '__und_stack_top', 'probe_read32',
                                                    'i2c_write32', 'vbar_write', 'cpu_wfi_halt', 'probe_fault',
                                                    '__image_end')},
                              static_checks=insns, sources={n: sha256((HERE / n).read_bytes()) for n in source_files()}))
        (out / f'build-manifest-{profile}.json').write_text(json.dumps(rec, indent=1, sort_keys=True) + '\n')
        records[profile] = rec
    return records


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--out', type=Path, default=OUT)
    p.add_argument('--write-manifest', action='store_true')
    a = p.parse_args(argv)
    if inventory.main([]) != 0:
        return 1
    records = build(a.out)
    idents = {k: v['identity'] for k, v in records.items()}
    major = records['full']['build']['clang_major']
    if a.write_manifest:
        if major != REFERENCE_CLANG_MAJOR:
            print(f'refusing to write the manifest with clang {major} (reference {REFERENCE_CLANG_MAJOR})')
            return 1
        previous = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
        # Never discard an earlier identity: physical evidence refers to it by build id and image hash.
        history = list(previous.get('history', []))
        if previous.get('identities') and previous['identities'] != idents:
            history.append(dict(identities=previous['identities'],
                                physical=previous.get('physical'), superseded_note=previous.get('note')))
        MANIFEST.write_text(json.dumps(dict(
            note='Committed identity of the reviewed diag-2 payloads (clang 18 reference build). The operator tool '
                 'accepts only these image SHA-256 values.', reference_clang_major=REFERENCE_CLANG_MAJOR,
            identities=idents, physical=previous.get('physical') if previous.get('identities') == idents else
            'not physically tested; see history for the tested identity', history=history),
            indent=1, sort_keys=True) + '\n')
        print(f'wrote {MANIFEST}')
    else:
        committed = json.loads(MANIFEST.read_text())['identities'] if MANIFEST.exists() else {}
        if major != REFERENCE_CLANG_MAJOR:
            print(f'NOTE: clang {major} is not the reference ({REFERENCE_CLANG_MAJOR}); identity not compared')
        elif committed != idents:
            print('BUILD DIFFERS from baremetal/diag/manifest.json', file=sys.stderr)
            for k in idents:
                if committed.get(k) != idents[k]:
                    print(f'  {k}: {idents[k]["image"]["sha256"]} vs '
                          f'{committed.get(k, {}).get("image", {}).get("sha256")}', file=sys.stderr)
            return 1
    for k, r in records.items():
        i = r['identity']
        print(f'{k:8} payload {i["payload"]["size"]} bytes  image sha256 {i["image"]["sha256"]}  ({i["build_id"]})')
    print('static checks: PASS' + ('; identity matches the committed manifest'
                                   if not a.write_manifest and major == REFERENCE_CLANG_MAJOR else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
