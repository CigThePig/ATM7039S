#!/usr/bin/env python3
"""Memory-layout safety validator for the first modern Linux boot through the original U-Boot (PR #12 part 1).

    python tools/linux_memory_layout.py validate [--zimage F] [--initrd F] [--dtb F] [--decompressor-elf F] [--json]
    python tools/linux_memory_layout.py show

Inputs: specifications/linux-memory-layout.json (static ownership model and parameters). Dynamic regions are
computed from real artifacts when given (Part 2) and otherwise from the declared planning estimates, which the
report labels as estimates:

* ``--zimage``: the zImage *payload* (not the uImage). Its header (magic 0x016f2818 at +0x24, table offset at
  +0x38) gives the table with _kernel_bss_size and MALLOC_SIZE; the inflated size is the little-endian word at the
  table's piggy-size offset. A uImage is accepted too: the 64-byte legacy header is stripped after its magic is
  checked.
* ``--decompressor-elf``: ``arch/arm/boot/compressed/vmlinux`` of the same build (PR #12 part 2). Its symbols give
  the exact relocation arithmetic of compressed/head.S (``restart``, ``reloc_code_end``, ``_edata``, end of
  ``.stack``), replacing ``reloc_code_allowance`` and ``decompressor_bss_stack_allowance``; the in-place
  decompressor stack used before relocation becomes its own region.
* ``--initrd``: the ramdisk payload (or its legacy uImage); ``--dtb``: the compiled DTB (also checked for
  reservation coverage against the policy of every region).

Every check is a named result. Integer arithmetic is exact (Python ints); a region crossing 2^32 is an error, not a
wrap-around. Nothing here executes the kernel: a PASS means the declared placement rules hold for these sizes.
"""
import argparse
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / 'specifications' / 'linux-memory-layout.json'
ZIMAGE_MAGIC, ZIMAGE_TABLE_MAGIC, UIMAGE_MAGIC = 0x016F2818, 0x5A534C4B, 0x27051956
LIMIT = 1 << 32


class LayoutError(ValueError):
    pass


def num(v):
    return int(v, 0) if isinstance(v, str) else int(v)


def strip_uimage(data):
    if len(data) >= 64 and struct.unpack_from('>I', data, 0)[0] == UIMAGE_MAGIC:
        size = struct.unpack_from('>I', data, 12)[0]
        if 64 + size > len(data):
            raise LayoutError('uImage data size exceeds the file')
        return data[64:64 + size], True
    return data, False


def zimage_info(data):
    """Sizes the decompressor uses, read from a zImage the way compressed/head.S reads them."""
    data, wrapped = strip_uimage(data)
    if len(data) < 0x40:
        raise LayoutError('zImage shorter than its header')
    magic, start, end, endian, magic2, table = struct.unpack_from('<6I', data, 0x24)
    if magic != ZIMAGE_MAGIC or endian != 0x04030201 or magic2 != 0x45454545:
        raise LayoutError('not a little-endian ARM zImage (header magic)')
    if end - start != len(data) and end - start > len(data):
        raise LayoutError(f'zImage end-start {end - start:#x} exceeds file size {len(data):#x}')
    if table == 0 or table + 28 > len(data):
        raise LayoutError('zImage table offset outside the image')
    words = struct.unpack_from('<7I', data, table)
    if words[1] != ZIMAGE_TABLE_MAGIC:
        raise LayoutError('zImage table magic missing')
    piggy_size_off, bss, text_offset, malloc = words[2], words[3], words[4], words[5]
    if piggy_size_off + 4 > len(data):
        raise LayoutError('inflated-size word outside the image')
    inflated = struct.unpack_from('<I', data, piggy_size_off)[0]
    return dict(zimage_size=len(data), image_extent=end - start, inflated_size=inflated, kernel_bss_size=bss,
                text_offset=text_offset, malloc_size=malloc, uimage_wrapped=wrapped)


def load_spec(path=SPEC):
    return json.loads(Path(path).read_text())


def relocation_from(decomp):
    """compressed/head.S arithmetic (Linux v6.12) from decompressor symbol offsets (linked at 0, runs at 0x8000)."""
    return dict(reloc_code_size=(decomp['reloc_code_end'] - decomp['restart'] + 256) & ~255,
                copy_start=decomp['restart'] & ~31, edata=decomp['edata'], bss_start=decomp['bss_start'],
                stack_end=decomp['stack_end'])


def sizes_from(spec, zimage=None, initrd=None, dtb=None, decompressor=None):
    est = spec['parameters']['estimates_without_artifacts']
    p = spec['parameters']
    s = dict(uboot_fdt_growth=num(p['uboot_fdt_growth']['value']), malloc_size=num(p['malloc_size']['value']),
             reloc_code_allowance=num(p['reloc_code_allowance']['value']),
             decompressor_bss_stack_allowance=num(p['decompressor_bss_stack_allowance']['value']))
    sources = {}
    for k in ('zimage_size', 'inflated_size', 'kernel_bss_size', 'initrd_size', 'dtb_size'):
        s[k] = num(est[k]['value'])
        sources[k] = 'planning estimate'
    if zimage is not None:
        z = zimage_info(zimage)
        if z['text_offset'] != 0x8000:
            raise LayoutError(f'zImage TEXT_OFFSET {z["text_offset"]:#x} is not 0x8000')
        for k in ('zimage_size', 'inflated_size', 'kernel_bss_size', 'malloc_size'):
            s[k] = z[k]
            sources[k] = 'artifact'
    if decompressor is not None:
        r = relocation_from(decompressor)
        if zimage is not None and r['edata'] != s['zimage_size']:
            raise LayoutError(f'decompressor _edata {r["edata"]:#x} != zImage size {s["zimage_size"]:#x} (different builds?)')
        s['relocation'] = r
        s['reloc_code_allowance'] = r['reloc_code_size']
        s['decompressor_bss_stack_allowance'] = r['stack_end'] - r['edata']
        sources['reloc_code_allowance'] = sources['decompressor_bss_stack_allowance'] = 'artifact'
    else:
        sources['reloc_code_allowance'] = sources['decompressor_bss_stack_allowance'] = 'planning allowance'
    sources['uboot_fdt_growth'] = 'derived bound (PR #10 growth window; measured growth is reported by acceptance)'
    if initrd is not None:
        s['initrd_size'] = len(strip_uimage(initrd)[0])
        sources['initrd_size'] = 'artifact'
    if dtb is not None:
        if struct.unpack_from('>I', dtb, 0)[0] != 0xD00DFEED:
            raise LayoutError('DTB magic missing')
        s['dtb_size'] = struct.unpack_from('>I', dtb, 4)[0]
        sources['dtb_size'] = 'artifact'
    return s, sources


def resolve(spec, s):
    """Concrete [start, end) for every region; dynamic expressions are evaluated from the sizes."""
    k_end = 0x8000 + s['inflated_size'] + s['kernel_bss_size']
    i_end = 0x8000 + s['inflated_size']
    r = s.get('relocation')
    if r is None:
        ws_start = (0x8000 + s['inflated_size'] + s['reloc_code_allowance'] + 255) & ~255
        ws_end = ws_start + s['zimage_size'] + s['decompressor_bss_stack_allowance'] + s['malloc_size']
        inplace = (0x8000 + s['zimage_size'], 0x8000 + s['zimage_size'] + s['decompressor_bss_stack_allowance'])
    else:
        # head.S: r10 = r4 + inflated; r10 += reloc size; r10 &= ~255 -> destination of the copy of
        # [restart & ~31, _edata) rounded to 32 bytes; sp moves by the same offset; malloc sits above sp.
        ws_start = (0x8000 + s['inflated_size'] + r['reloc_code_size']) & ~255
        offset = ws_start - r['copy_start']
        ws_end = r['stack_end'] + offset + s['malloc_size']
        inplace = (0x8000 + r['bss_start'], 0x8000 + r['stack_end'])
    dyn = {'zimage': (0x8000, 0x8000 + s['zimage_size']), 'kernel-image': (0x8000, i_end), 'kernel-bss': (i_end, k_end),
           'decompressor-workspace': (ws_start, ws_end), 'decompressor-inplace-stack': inplace, 'initrd': (0x02000000, 0x02000000 + s['initrd_size']),
           'dtb': (0x03800000, 0x03800000 + s['dtb_size'] + s['uboot_fdt_growth'])}
    out = []
    for r in spec['regions']:
        if r['id'] in dyn:
            a, b = dyn[r['id']]
            if not str(r['start']).startswith('dynamic'):
                a = num(r['start'])
        else:
            a, b = num(r['start']), num(r['end'])
        out.append(dict(r, start=a, end=b))
    return out


def reserved_memory_from_dtb(dtb):
    sys.path.insert(0, str(ROOT / 'tools'))
    import fdt_tool
    f = fdt_tool.parse(dtb)
    out = []
    for p in f.order:
        if p.startswith('/reserved-memory/'):
            n = f.nodes[p]
            reg = fdt_tool.cells(n.get('reg', b''))
            for i in range(0, len(reg) - 1, 2):
                out.append(dict(path=p, start=reg[i], end=reg[i] + reg[i + 1], no_map='no-map' in n))
    return out, [(a, a + n) for a, n in f.reservations]


def check(spec, regions, dtb=None, diagnostic=None):
    rows = []

    def add(cid, ok, detail):
        rows.append(dict(check=cid, passed=bool(ok), detail=detail))
    ram = (num(spec['ram']['start']), num(spec['ram']['end']))
    byid = {r['id']: r for r in regions}
    if diagnostic is not None:
        byid['diag-marker'] = diagnostic
        regions = regions + [diagnostic]
    for r in regions:
        ok = 0 <= r['start'] < r['end'] <= LIMIT
        if r['start'] == r['end'] and r['id'] == 'kernel-bss':
            ok = True
        add(f'C10-range:{r["id"]}', ok and ram[0] <= r['start'] and r['end'] <= ram[1],
            f'[{r["start"]:#x}, {r["end"]:#x})' + ('' if r['end'] <= LIMIT else ' crosses 2^32'))
    initrd_start = byid['initrd']['start']
    add('C1-kernel-below-initrd', byid['kernel-bss']['end'] <= initrd_start,
        f'kernel end {byid["kernel-bss"]["end"]:#x}, initrd {initrd_start:#x}')
    add('C2-workspace-below-initrd', byid['decompressor-workspace']['end'] <= initrd_start,
        f'workspace end {byid["decompressor-workspace"]["end"]:#x}')
    add('C3-initrd-below-dtb', byid['initrd']['end'] <= byid['dtb']['start'],
        f'initrd end {byid["initrd"]["end"]:#x}, dtb {byid["dtb"]["start"]:#x}')
    add('C4-dtb-growth', byid['dtb']['end'] <= byid['uboot-runtime']['start'],
        f'dtb+growth end {byid["dtb"]["end"]:#x}, U-Boot LMB {byid["uboot-runtime"]["start"]:#x}')
    images = ('zimage', 'kernel-image', 'kernel-bss', 'decompressor-workspace', 'initrd', 'dtb')
    add('C5-images-below-inherited', all(byid[i]['end'] <= byid['kinfo']['start'] for i in images),
        max(byid[i]['end'] for i in images))
    for r in regions:
        if r['linux_policy'] in ('reserve', 'reserve-no-map'):
            add(f'C6-page-alignment:{r["id"]}', r['start'] % 0x1000 == 0 and r['end'] % 0x1000 == 0,
                f'[{r["start"]:#x}, {r["end"]:#x})')
    add('C7-dtb-alignment', byid['dtb']['start'] % 8 == 0, f'{byid["dtb"]["start"]:#x}')
    phases = list(spec['phases'])
    conflicts = []
    for ph in phases:
        live = [r for r in regions if ph in r['live']]
        for i, a in enumerate(live):
            for b in live[i + 1:]:
                if a['start'] < b['end'] and b['start'] < a['end']:
                    conflicts.append(dict(phase=ph, a=a['id'], b=b['id'],
                                          overlap=[hex(max(a['start'], b['start'])), hex(min(a['end'], b['end']))]))
    add('C9-no-overlap-per-phase', not conflicts, conflicts[:20])
    if dtb is not None:
        rm, memreserve = reserved_memory_from_dtb(dtb)
        for r in regions:
            if r['linux_policy'] not in ('reserve', 'reserve-no-map'):
                continue
            need_nomap = r['linux_policy'] == 'reserve-no-map'
            cov = [x for x in rm if x['start'] <= r['start'] and r['end'] <= x['end'] and (x['no_map'] or not need_nomap)]
            add(f'C8-reservation-coverage:{r["id"]}', bool(cov),
                cov[0]['path'] if cov else f'no /reserved-memory child covers [{r["start"]:#x}, {r["end"]:#x})'
                + (' with no-map' if need_nomap else ''))
        for x in rm:
            owners = [r['id'] for r in regions if r['start'] < x['end'] and x['start'] < r['end']
                      and r['linux_policy'] in ('reserve', 'reserve-no-map')]
            add(f'C8-no-unexplained-reservation:{x["path"]}', bool(owners), owners)
    return rows


def run(spec, zimage=None, initrd=None, dtb=None, with_diagnostic=False, decompressor=None):
    s, sources = sizes_from(spec, zimage, initrd, dtb, decompressor)
    regions = resolve(spec, s)
    diag = None
    if with_diagnostic:
        d = spec['diagnostic_region_candidate']
        diag = dict(id=d['id'], start=num(d['start']), end=num(d['end']), live=list(spec['phases']),
                    linux_policy='reserve-no-map', owner='diagnostic', kind='diagnostic')
    rows = check(spec, regions, dtb, diag)
    images = [r for r in regions if r['id'] in ('kernel-bss', 'decompressor-workspace', 'initrd', 'dtb',
                                                 'decompressor-inplace-stack')]
    byid = {r['id']: r for r in regions}
    margins = dict(
        kernel_end_to_initrd=byid['initrd']['start'] - byid['kernel-bss']['end'],
        workspace_end_to_initrd=byid['initrd']['start'] - byid['decompressor-workspace']['end'],
        initrd_end_to_dtb=byid['dtb']['start'] - byid['initrd']['end'],
        dtb_window_end_to_uboot_runtime=byid['uboot-runtime']['start'] - byid['dtb']['end'],
        highest_image_end_to_kinfo=byid['kinfo']['start'] - max(r['end'] for r in images))
    return dict(sizes={k: hex(v) for k, v in s.items() if isinstance(v, int)},
                relocation={k: hex(v) for k, v in s.get('relocation', {}).items()}, size_sources=sources,
                estimates_used=sorted(k for k, v in sources.items() if v == 'planning estimate'),
                allowances_used=sorted(k for k, v in sources.items() if v == 'planning allowance'),
                margins={k: hex(v) for k, v in margins.items()},
                regions=[dict(id=r['id'], start=hex(r['start']), end=hex(r['end']), policy=r['linux_policy'])
                         for r in regions], checks=rows, result='PASS' if all(r['passed'] for r in rows) else 'FAIL')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    v = sub.add_parser('validate')
    v.add_argument('--zimage', type=Path)
    v.add_argument('--initrd', type=Path)
    v.add_argument('--dtb', type=Path)
    v.add_argument('--decompressor-elf', type=Path, help='arch/arm/boot/compressed/vmlinux of the same build')
    v.add_argument('--spec', type=Path, default=SPEC)
    v.add_argument('--with-diagnostic-region', action='store_true')
    v.add_argument('--json', action='store_true')
    sub.add_parser('show')
    a = ap.parse_args(argv)
    if a.cmd == 'show':
        spec = load_spec()
        s, _ = sizes_from(spec)
        for r in resolve(spec, s):
            print(f'[{r["start"]:#010x}, {r["end"]:#010x})  {r["linux_policy"]:<34} {r["id"]}')
        return 0
    spec = load_spec(a.spec)
    rd = lambda p: p.read_bytes() if p else None  # noqa: E731
    try:
        decomp = None
        if a.decompressor_elf:
            import linux_artifacts
            decomp = linux_artifacts.decompressor_measurements(a.decompressor_elf)
        res = run(spec, rd(a.zimage), rd(a.initrd), rd(a.dtb), a.with_diagnostic_region, decomp)
    except LayoutError as e:
        print(f'FAIL invalid artifact: {e}')
        return 2
    if a.json:
        print(json.dumps(res, indent=1))
    else:
        for r in res['checks']:
            print(('PASS ' if r['passed'] else 'FAIL ') + r['check'] + f'  [{r["detail"]}]')
        print('margins: ' + ', '.join(f'{k} {v}' for k, v in res['margins'].items()))
        if res['allowances_used']:
            print('NOTE decompressor allowances used for: ' + ', '.join(res['allowances_used'])
                  + ' (pass --decompressor-elf for the measured relocation)')
        if res['estimates_used']:
            print('NOTE planning estimates used for: ' + ', '.join(res['estimates_used']) + ' (not an artifact check)')
        print(res['result'])
    return 0 if res['result'] == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
