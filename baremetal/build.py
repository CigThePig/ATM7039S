#!/usr/bin/env python3
"""Build, package and statically verify the ATM7039S framebuffer diagnostic payload.

    python baremetal/build.py                 # build into baremetal/out/ and compare with baremetal/manifest.json
    python baremetal/build.py --toolchain gnu # the same with GNU binutils (arm-none-eabi-*) instead of LLVM
    python baremetal/build.py --write-manifest  # only after a reviewed source change

Outputs (baremetal/out/, not committed): fb_diag.o, fb_diag.elf, fb_diag.map, fb_diag.bin, fb_diag.dis,
fb_diag.uimg (the legacy U-Boot image that replaces /uImage on the spare card), expected-pattern.png and
build-manifest.json. The committed manifest pins the toolchain-independent identities: the raw payload and the
wrapped image. A build whose identities differ from it fails.

Static checks (all must pass, or nothing is written as a release artifact): ELF class/machine/type/entry, a
single R+X PT_LOAD at the load address whose bytes equal the raw binary, no undefined or dynamic symbols, no
sections other than .text allocated, every instruction in a small allowlist, exactly one memory instruction
(the framebuffer store), no CP15/system/branch-to-register instructions, the legacy header fields and both CRCs.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import zlib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pattern  # noqa: E402

SOURCE = HERE / 'fb_diag.s'
LINKER_SCRIPT = HERE / 'fb_diag.ld'
MANIFEST = HERE / 'manifest.json'
OUT = HERE / 'out'

LOAD = ENTRY = 0x00008000          # stock legacy kernel load/entry (uboot-linux-handoff.json kernel_header)
UIMAGE_ADDRESS = LOAD - 64         # where uEnv/bootm load the container (0x7fc0)
UIMAGE_MAGIC = 0x27051956
IH_OS_LINUX, IH_ARCH_ARM, IH_TYPE_KERNEL, IH_COMP_NONE = 5, 2, 2, 0
IMAGE_NAME = b'ATM7039S fb-diag 1'
IMAGE_TIME = 0                     # fixed for reproducibility; U-Boot only prints it

# The only instructions the payload may contain. Anything else (loads, CP15, SVC, BX, LDM/STM, ...) fails.
ALLOWED = {'cpsid', 'movw', 'movt', 'mov', 'moveq', 'movhs', 'mla', 'cmp', 'sub', 'eor', 'tst', 'add', 'str',
           'b', 'blo', 'bhs', 'dsb'}
MEMORY = {'str'}

TOOLCHAINS = {
    'llvm': dict(
        assemble=lambda tool, src, obj: [tool('llvm-mc'), '-triple=armv7a-none-eabi', '-mcpu=cortex-a9',
                                         '-filetype=obj', str(src), '-o', str(obj)],
        link=lambda tool, obj, elf, ld, mp: [tool('ld.lld'), '-T', str(ld), '-static', '-nostdlib', '--build-id=none',
                                             '-Map', str(mp), str(obj), '-o', str(elf)],
        objcopy='llvm-objcopy', objdump=['llvm-objdump', '-d', '--triple=armv7a'],
        versions=['llvm-mc', 'ld.lld', 'llvm-objcopy']),
    'gnu': dict(
        assemble=lambda tool, src, obj: [tool('arm-none-eabi-as'), '-mcpu=cortex-a9', str(src), '-o', str(obj)],
        link=lambda tool, obj, elf, ld, mp: [tool('arm-none-eabi-ld'), '-T', str(ld), '-Map', str(mp), str(obj),
                                             '-o', str(elf)],
        objcopy='arm-none-eabi-objcopy', objdump=['arm-none-eabi-objdump', '-d'],
        versions=['arm-none-eabi-as', 'arm-none-eabi-ld', 'arm-none-eabi-objcopy']),
}


class BuildError(RuntimeError):
    pass


def tool(name):
    """A tool by name, or its versioned LLVM spelling (llvm-mc-18, ld.lld-18, ...)."""
    found = shutil.which(name)
    if found is None:
        for v in range(30, 13, -1):
            found = shutil.which(f'{name}-{v}')
            if found:
                break
    if found is None:
        raise BuildError(f'{name} not found (install LLVM/lld, or binutils-arm-none-eabi with --toolchain gnu)')
    return found


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise BuildError(f'{" ".join(cmd)} failed:\n{r.stdout}{r.stderr}')
    return r.stdout


def version(name):
    return run([tool(name), '--version']).strip().splitlines()[0]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def uimage(payload):
    """Legacy U-Boot image (include/image.h image_header_t) wrapping ``payload`` exactly like the stock kernel."""
    name = IMAGE_NAME.ljust(32, b'\0')
    dcrc = zlib.crc32(payload)
    header = struct.pack('>7I4B32s', UIMAGE_MAGIC, 0, IMAGE_TIME, len(payload), LOAD, ENTRY, dcrc,
                         IH_OS_LINUX, IH_ARCH_ARM, IH_TYPE_KERNEL, IH_COMP_NONE, name)
    hcrc = zlib.crc32(header)
    return header[:4] + struct.pack('>I', hcrc) + header[8:] + payload


def parse_uimage(blob):
    magic, hcrc, ts, size, load, ep, dcrc, os_, arch, typ, comp = struct.unpack('>7I4B', blob[:32])
    zeroed = blob[:4] + b'\0\0\0\0' + blob[8:64]
    return dict(magic=magic, header_crc=hcrc, header_crc_ok=zlib.crc32(zeroed) == hcrc, time=ts, size=size,
                load=load, entry=ep, data_crc=dcrc, data_crc_ok=zlib.crc32(blob[64:64 + size]) == dcrc,
                os=os_, arch=arch, type=typ, compression=comp, name=blob[32:64].rstrip(b'\0').decode('latin-1'),
                total_length_ok=len(blob) == 64 + size)


def check_uimage(blob, payload):
    h = parse_uimage(blob)
    expect = dict(magic=UIMAGE_MAGIC, header_crc_ok=True, data_crc_ok=True, size=len(payload), load=LOAD,
                  entry=ENTRY, os=IH_OS_LINUX, arch=IH_ARCH_ARM, type=IH_TYPE_KERNEL, compression=IH_COMP_NONE,
                  total_length_ok=True)
    bad = {k: (h[k], v) for k, v in expect.items() if h[k] != v}
    if bad or blob[64:] != payload:
        raise BuildError(f'legacy image check failed: {bad or "payload bytes differ"}')
    return h


def check_elf(elf_path, payload):
    """ELF-level checks with pyelftools (pinned in requirements-firmware.txt)."""
    from elftools.elf.elffile import ELFFile
    with open(elf_path, 'rb') as f:
        elf = ELFFile(f)
        h = elf.header
        problems = []
        if (elf.elfclass, elf.little_endian, h['e_machine'], h['e_type']) != (32, True, 'EM_ARM', 'ET_EXEC'):
            problems.append('not a 32-bit little-endian ARM executable')
        if h['e_entry'] != ENTRY:
            problems.append(f'entry {h["e_entry"]:#x}')
        loads = [s for s in elf.iter_segments() if s['p_type'] == 'PT_LOAD']
        other = [s['p_type'] for s in elf.iter_segments() if s['p_type'] not in ('PT_LOAD',)]
        if other:
            problems.append(f'unexpected program headers {other}')
        if len(loads) != 1:
            problems.append(f'{len(loads)} PT_LOAD segments')
        else:
            s = loads[0]
            if (s['p_vaddr'], s['p_paddr'], s['p_filesz'], s['p_memsz']) != (LOAD, LOAD, len(payload), len(payload)):
                problems.append('PT_LOAD does not cover exactly the raw payload at the load address')
            if s['p_flags'] != 5:
                problems.append(f'PT_LOAD flags {s["p_flags"]} (expected R+X)')
            if s.data() != payload:
                problems.append('PT_LOAD bytes differ from the raw binary')
        alloc = [(s.name, s['sh_addr'], s['sh_size']) for s in elf.iter_sections() if s['sh_flags'] & 2]
        if alloc != [('.text', LOAD, len(payload))]:
            problems.append(f'allocated sections {alloc}')
        if any(s['sh_type'] in ('SHT_DYNAMIC', 'SHT_DYNSYM', 'SHT_REL', 'SHT_RELA') or s.name == '.interp'
               for s in elf.iter_sections()):
            problems.append('dynamic linking or relocation sections present')
        symtab = elf.get_section_by_name('.symtab')
        undefined = [sym.name for sym in symtab.iter_symbols() if sym.name and sym['st_shndx'] == 'SHN_UNDEF']
        if undefined:
            problems.append(f'undefined symbols {undefined}')
        symbols = {sym.name: sym['st_value'] for sym in symtab.iter_symbols() if sym.name}
    if problems:
        raise BuildError('ELF check failed: ' + '; '.join(problems))
    return dict(entry=ENTRY, load=LOAD, text_size=len(payload), symbols={k: symbols[k] for k in sorted(symbols)})


def check_instructions(payload):
    """Decode every word (capstone) and account for it against the allowlist."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
    md = Cs(CS_ARCH_ARM, CS_MODE_ARM)
    rows = [(i.address, i.mnemonic, i.op_str) for i in md.disasm(payload, LOAD)]
    if len(rows) * 4 != len(payload):
        raise BuildError('payload contains bytes that do not decode as A32 instructions')
    bad = [r for r in rows if r[1] not in ALLOWED]
    memory = [r for r in rows if r[1] in MEMORY]
    if bad:
        raise BuildError(f'instructions outside the allowlist: {bad}')
    if len(memory) != 1 or memory[0][2] != 'r3, [r5], #4':
        raise BuildError(f'expected exactly one post-indexed store, found {memory}')
    last = rows[-1]
    if last[1] != 'b' or int(last[2].lstrip('#'), 16) != last[0]:
        raise BuildError('the last instruction is not the terminal branch-to-self')
    return dict(count=len(rows), mnemonics=sorted({r[1] for r in rows}), store_address=memory[0][0],
                terminal_address=last[0], listing=[f'{a:#06x}: {m} {o}'.rstrip() for a, m, o in rows])


def png(rgb_rows, width, height):
    """Minimal deterministic PNG (RGB, 8 bit) from ``rgb_rows`` (bytes per row)."""
    raw = b''.join(b'\0' + r for r in rgb_rows)

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))


def expected_png():
    rows = []
    for y in range(pattern.HEIGHT):
        rows.append(b''.join(struct.pack('>I', pattern.pixel(x, y))[1:] for x in range(pattern.WIDTH)))
    return png(rows, pattern.WIDTH, pattern.HEIGHT)


def build(toolchain='llvm', out=OUT):
    tc = TOOLCHAINS[toolchain]
    out.mkdir(parents=True, exist_ok=True)
    obj, elf, mp = out / 'fb_diag.o', out / 'fb_diag.elf', out / 'fb_diag.map'
    run(tc['assemble'](tool, SOURCE, obj))
    run(tc['link'](tool, obj, elf, LINKER_SCRIPT, mp))
    binary = out / 'fb_diag.bin'
    run([tool(tc['objcopy']), '-O', 'binary', str(elf), str(binary)])
    dis = run([tool(tc['objdump'][0])] + tc['objdump'][1:] + [str(elf)])
    (out / 'fb_diag.dis').write_text(dis)
    payload = binary.read_bytes()
    elf_info = check_elf(elf, payload)
    insns = check_instructions(payload)
    image = uimage(payload)
    header = check_uimage(image, payload)
    (out / 'fb_diag.uimg').write_bytes(image)
    (out / 'expected-pattern.png').write_bytes(expected_png())
    identity = dict(
        payload=dict(file='fb_diag.bin', size=len(payload), sha256=sha256(payload)),
        image=dict(file='fb_diag.uimg', card_name='uImage', size=len(image), sha256=sha256(image),
                   load_address_on_card_path=f'{UIMAGE_ADDRESS:#x}', header=dict(
                       magic=f'{header["magic"]:#010x}', header_crc=f'{header["header_crc"]:#010x}',
                       data_crc=f'{header["data_crc"]:#010x}', time=header['time'], size=header['size'],
                       load=f'{header["load"]:#x}', entry=f'{header["entry"]:#x}', os='linux (5)', arch='arm (2)',
                       type='kernel (2)', compression='none (0)', name=header['name'])),
        entry=f'{ENTRY:#x}', load=f'{LOAD:#x}', executable_extent=[f'{LOAD:#x}', f'{LOAD + len(payload):#x}'],
        instructions=insns['count'], terminal_address=f'{insns["terminal_address"]:#x}',
        framebuffer=dict(base=f'{pattern.FB_BASE:#x}', end=f'{pattern.FB_END:#x}', width=pattern.WIDTH,
                         height=pattern.HEIGHT, bytes_per_pixel=4, stride=pattern.STRIDE,
                         assumed_word_layout='0xAARRGGBB, alpha 0xff'),
        expected_pattern=pattern.DESCRIPTION,
        expected_pattern_png_sha256=sha256((out / 'expected-pattern.png').read_bytes()),
        source_sha256={p.name: sha256(p.read_bytes()) for p in (SOURCE, LINKER_SCRIPT)},
        baseline=dict(release='koriki-v1.0', replaced_card_file='/uImage',
                      replaced_file_sha256='1b792401ae06904c85441a07f7e3b7fe32e80aef2a85211ef529fefee461f174',
                      replaced_file_size=5541472))
    record = dict(identity=identity,
                  build=dict(toolchain=toolchain, tools={n: version(n) for n in tc['versions']},
                             python=sys.version.split()[0], elf_sha256=sha256(elf.read_bytes()), elf=elf_info,
                             source_revision=_git_revision()),
                  disassembly=insns['listing'])
    (out / 'build-manifest.json').write_text(json.dumps(record, indent=1, sort_keys=True) + '\n')
    return record


def _git_revision():
    try:
        rev = run(['git', '-C', str(HERE), 'rev-parse', 'HEAD']).strip()
        dirty = run(['git', '-C', str(HERE), 'status', '--porcelain', '--', '.']).strip()
        return rev + ('-dirty' if dirty else '')
    except (BuildError, OSError):
        return None


def committed_identity():
    return json.loads(MANIFEST.read_text())['identity']


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--toolchain', choices=sorted(TOOLCHAINS), default='llvm')
    p.add_argument('--out', type=Path, default=OUT)
    p.add_argument('--write-manifest', action='store_true', help='replace the committed identity (reviewed changes only)')
    a = p.parse_args(argv)
    record = build(a.toolchain, a.out)
    ident = record['identity']
    if a.write_manifest:
        MANIFEST.write_text(json.dumps(dict(
            note='Committed identity of the reviewed payload. build.py must reproduce it exactly; the operator '
                 'tool accepts only an image with this SHA-256.',
            identity=ident, reference_build={k: record['build'][k] for k in ('toolchain', 'tools')},
            disassembly=record['disassembly']), indent=1, sort_keys=True) + '\n')
        print(f'wrote {MANIFEST}')
    elif committed_identity() != ident:
        diff = sorted(k for k in set(ident) | set(committed_identity()) if ident.get(k) != committed_identity().get(k))
        print(f'BUILD DIFFERS from the committed manifest: {diff}', file=sys.stderr)
        return 1
    print(f'payload {ident["payload"]["size"]} bytes sha256 {ident["payload"]["sha256"]}')
    print(f'image   {ident["image"]["size"]} bytes sha256 {ident["image"]["sha256"]} -> {a.out / "fb_diag.uimg"}')
    print('static checks: PASS; identity matches the committed manifest' if not a.write_manifest else
          'static checks: PASS')
    return 0


if __name__ == '__main__':
    sys.exit(main())
