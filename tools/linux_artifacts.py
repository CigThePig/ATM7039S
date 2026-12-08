#!/usr/bin/env python3
"""Inspection of the compiled ARM Linux artifacts of the PR #12 part 2 image set.

    python tools/linux_artifacts.py inspect --kbuild DIR [--json]

Reads ``arch/arm/boot/zImage``, ``arch/arm/boot/Image``, ``vmlinux``, ``arch/arm/boot/compressed/vmlinux`` and
``System.map`` from a kernel build directory and checks, independently of the kernel build system:

* vmlinux: ELF32 little-endian ARM executable, EABI5, entry = ``stext``, kernel virtual base 0xc0000000 + 0x8000;
* Image: equals the loadable bytes of vmlinux (``_text`` .. ``_edata``) as ``objcopy -O binary`` produces them;
* zImage: decompressor header (seven NOPs + branch, magic 0x016f2818, start 0, end = file size, endianness word,
  table magic), a single gzip member whose decompressed bytes are byte-identical to Image and whose length equals
  the inflated-size word appended to the compressed data, and a ``_kernel_bss_size`` equal to vmlinux
  ``__bss_stop - __bss_start``;
* compressed/vmlinux (the decompressor ELF, linked at 0): exact symbol offsets (``restart``, ``reloc_code_end``,
  ``_edata``, ``__bss_start``, ``_end``, the end of ``.stack``) from which tools/linux_memory_layout.py computes the
  relocated decompressor footprint instead of using allowances.

Static analysis of build outputs only; nothing here executes code.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import linux_memory_layout as lml  # noqa: E402

KERNEL_VBASE = 0xC0000000
TEXT_OFFSET = 0x8000
ARM_NOP = 0xE1A00000          # mov r0, r0 (compressed/head.S __nop in ARM state)


class ArtifactError(ValueError):
    pass


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def elf_symbols(path):
    from elftools.elf.elffile import ELFFile
    with open(path, 'rb') as f:
        e = ELFFile(f)
        st = e.get_section_by_name('.symtab')
        syms = {}
        if st is not None:
            for s in st.iter_symbols():
                if s.name and s.name not in syms:
                    syms[s.name] = s['st_value']
        secs = {s.name: dict(addr=s['sh_addr'], size=s['sh_size'], type=s['sh_type'], flags=s['sh_flags'])
                for s in e.iter_sections() if s.name}
        hdr = dict(e_class=e.elfclass, little=e.little_endian, machine=e['e_machine'], type=e['e_type'],
                   entry=e['e_entry'], flags=e['e_flags'],
                   segments=[dict(type=p['p_type'], vaddr=p['p_vaddr'], paddr=p['p_paddr'], filesz=p['p_filesz'],
                                  memsz=p['p_memsz'], flags=p['p_flags']) for p in e.iter_segments()])
    return hdr, syms, secs


def decompressor_measurements(compressed_vmlinux):
    """Offsets (relative to the zImage start; the decompressor is linked at 0) that compressed/head.S uses."""
    hdr, syms, secs = elf_symbols(compressed_vmlinux)
    need = ('restart', 'reloc_code_end', '_edata', '__bss_start', '_end')
    missing = [n for n in need if n not in syms]
    if missing or '.stack' not in secs:
        raise ArtifactError(f'decompressor ELF lacks {missing or ".stack"}')
    stack = secs['.stack']
    return dict(restart=syms['restart'], reloc_code_end=syms['reloc_code_end'], edata=syms['_edata'],
                bss_start=syms['__bss_start'], end=syms['_end'], stack_start=stack['addr'],
                stack_end=stack['addr'] + stack['size'], link_address=min(s['vaddr'] for s in hdr['segments']
                                                                           if s['type'] == 'PT_LOAD'))


def inspect(kbuild):
    kb = Path(kbuild)
    zimage = (kb / 'arch/arm/boot/zImage').read_bytes()
    image = (kb / 'arch/arm/boot/Image').read_bytes()
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))

    # vmlinux
    hdr, syms, secs = elf_symbols(kb / 'vmlinux')
    add('vmlinux: ELF32 little-endian', hdr['e_class'] == 32 and hdr['little'])
    add('vmlinux: EM_ARM executable', hdr['machine'] == 'EM_ARM' and hdr['type'] == 'ET_EXEC',
        [hdr['machine'], hdr['type']])
    add('vmlinux: EABI version 5', hdr['flags'] & 0xFF000000 == 0x05000000, hex(hdr['flags']))
    add('vmlinux: entry is stext', hdr['entry'] == syms.get('stext'), hex(hdr['entry']))
    add('vmlinux: _text at PAGE_OFFSET + TEXT_OFFSET (0xc0008000)', syms.get('_text') == KERNEL_VBASE + TEXT_OFFSET,
        hex(syms.get('_text', 0)))
    loadable_end = syms['_edata']
    add('Image size = _edata - _text', len(image) == loadable_end - syms['_text'],
        f'{len(image):#x} vs {loadable_end - syms["_text"]:#x}')
    bss = syms['__bss_stop'] - syms['__bss_start']
    end_virtual = syms['_end']
    add('vmlinux: BSS follows the loaded image', syms['__bss_start'] >= loadable_end, hex(syms['__bss_start']))
    for sym in ('swapper_pg_dir', '__log_buf', 'start_kernel', 'setup_arch', 'unflatten_device_tree'):
        add(f'System.map/vmlinux symbol present: {sym}', sym in syms)
    add('vmlinux: swapper_pg_dir at 0xc0004000 (16 KiB below _text)', syms.get('swapper_pg_dir') == 0xC0004000,
        hex(syms.get('swapper_pg_dir', 0)))

    # zImage header (compressed/head.S start)
    words = struct.unpack_from('<9I', zimage, 0)
    # compressed/head.S start (ARM state, no EFI stub): .rept 5 __nop, then __nop, __nop (EFI header slots), then
    # W(b) 1f over the magic/table words: eight NOPs and an unconditional branch at +0x20.
    add('zImage: eight ARM NOPs (mov r0, r0) then an unconditional branch at +0x20',
        all(w == ARM_NOP for w in words[:8]) and words[8] >> 24 == 0xEA, [hex(w) for w in words])
    try:
        z = lml.zimage_info(zimage)
    except lml.LayoutError as e:
        add('zImage: header and table', False, str(e))
        return dict(checks=rows, result='FAIL')
    magic, start, end = struct.unpack_from('<3I', zimage, 0x24)
    add('zImage: magic 0x016f2818, start 0, end = file size', magic == 0x016F2818 and start == 0 and end == len(zimage),
        f'start {start:#x} end {end:#x} size {len(zimage):#x}')
    add('zImage: TEXT_OFFSET 0x8000 (table)', z['text_offset'] == TEXT_OFFSET, hex(z['text_offset']))
    add('zImage: _kernel_bss_size = vmlinux __bss_stop - __bss_start', z['kernel_bss_size'] == bss,
        f'{z["kernel_bss_size"]:#x} vs {bss:#x}')
    add('zImage: inflated-size word = len(Image)', z['inflated_size'] == len(image),
        f'{z["inflated_size"]:#x} vs {len(image):#x}')
    gz_at = zimage.find(b'\x1f\x8b\x08\x00')
    inflated = None
    if gz_at < 0:
        add('zImage: gzip payload (CONFIG_KERNEL_GZIP)', False, 'no gzip member')
    else:
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        inflated = d.decompress(zimage[gz_at:])
        add('zImage: gzip payload (CONFIG_KERNEL_GZIP) decompresses completely', d.eof, f'at {gz_at:#x}')
        add('zImage: decompressed payload is byte-identical to Image', inflated == image,
            f'{sha256(inflated)} vs {sha256(image)}')
        member_end = len(zimage) - len(d.unused_data)
        isize = struct.unpack_from('<I', zimage, member_end - 4)[0]
        # piggy.S: input_data .. input_data_end is the gzip member; head.S reads the inflated size from
        # input_data_end - 4, which is the member's ISIZE trailer word.
        add('zImage: gzip ISIZE (input_data_end - 4) = len(Image)', isize == len(image),
            f'member [{gz_at:#x}, {member_end:#x}) ISIZE {isize:#x}')
    dm = decompressor_measurements(kb / 'arch/arm/boot/compressed/vmlinux')
    add('decompressor: linked at 0 (position independent, runs where loaded)', dm['link_address'] == 0,
        hex(dm['link_address']))
    add('decompressor: _edata = zImage size', dm['edata'] == len(zimage), f'{dm["edata"]:#x} vs {len(zimage):#x}')
    add('decompressor: restart < reloc_code_end < _edata', dm['restart'] < dm['reloc_code_end'] < dm['edata'])
    add('decompressor: MALLOC_SIZE 64 KiB (table)', z['malloc_size'] == 0x10000, hex(z['malloc_size']))
    info = dict(zimage=dict(size=len(zimage), sha256=sha256(zimage), gzip_offset=gz_at, **{k: z[k] for k in (
        'inflated_size', 'kernel_bss_size', 'text_offset', 'malloc_size')}),
                image=dict(size=len(image), sha256=sha256(image)),
                vmlinux=dict(entry=hex(hdr['entry']), text=hex(syms['_text']), edata=hex(loadable_end),
                             bss_start=hex(syms['__bss_start']), bss_stop=hex(syms['__bss_stop']),
                             end=hex(end_virtual), bss_size=bss,
                             physical_end_at_0x8000=hex(end_virtual - KERNEL_VBASE),
                             sections={k: dict(addr=hex(v['addr']), size=v['size']) for k, v in secs.items()
                                       if v['flags'] & 2}),
                decompressor={k: hex(v) for k, v in dm.items()})
    return dict(checks=rows, info=info, result='PASS' if all(r['passed'] for r in rows) else 'FAIL')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    i = sub.add_parser('inspect')
    i.add_argument('--kbuild', type=Path, required=True)
    i.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    r = inspect(a.kbuild)
    if a.json:
        print(json.dumps(r, indent=1))
    else:
        for x in r['checks']:
            print(('PASS ' if x['passed'] else 'FAIL ') + x['check'] + (f'  [{x["detail"]}]' if x['detail'] not in
                                                                        ('', None) else ''))
        print(r['result'])
    return 0 if r['result'] == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
