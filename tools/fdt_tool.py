#!/usr/bin/env python3
"""Flattened device tree parsing, structural validation, semantic and binary comparison (PR #12 part 1).

    python tools/fdt_tool.py show A.dtb
    python tools/fdt_tool.py validate A.dtb
    python tools/fdt_tool.py diff A.dtb B.dtb            # semantic + binary-layout comparison

Implemented from the Devicetree Specification v0.4 §5 (header, memory reservation block, structure block, strings
block) without importing the diag-2 host decoder (baremetal/diag/capture_format.parse_fdt), so it can check that
decoder rather than repeat its assumptions. Property values are kept as bytes; decoding is a separate view.
"""
import argparse
import hashlib
import json
import struct
import sys

MAGIC = 0xD00DFEED
FDT_BEGIN_NODE, FDT_END_NODE, FDT_PROP, FDT_NOP, FDT_END = 1, 2, 3, 4, 9
HEADER = ('magic', 'totalsize', 'off_dt_struct', 'off_dt_strings', 'off_mem_rsvmap', 'version',
          'last_comp_version', 'boot_cpuid_phys', 'size_dt_strings', 'size_dt_struct')


class FdtError(ValueError):
    pass


class Fdt:
    def __init__(self, header, reservations, nodes, order, layout, strings_used):
        self.header, self.reservations, self.nodes, self.order = header, reservations, nodes, order
        self.layout, self.strings_used = layout, strings_used

    def node(self, path):
        return self.nodes.get(path)

    def find_compatible(self, prefix):
        return [p for p in self.order if self.nodes[p].get('compatible', b'').split(b'\0')[0].startswith(prefix)]


def _cstr(blob, off, end):
    e = blob.find(b'\0', off, end)
    if e < 0:
        raise FdtError(f'unterminated string at {off:#x}')
    return blob[off:e].decode('ascii', 'strict'), e


def parse(blob):
    """Parse ``blob`` strictly. Raises FdtError for any structural defect."""
    if len(blob) < 40:
        raise FdtError('shorter than the FDT header')
    h = dict(zip(HEADER, struct.unpack_from('>10I', blob, 0)))
    if h['magic'] != MAGIC:
        raise FdtError('bad magic')
    if h['totalsize'] > len(blob):
        raise FdtError(f'totalsize {h["totalsize"]} exceeds the blob ({len(blob)})')
    if h['version'] < 17 or h['last_comp_version'] > 17:
        raise FdtError(f'unsupported version {h["version"]}/{h["last_comp_version"]}')
    total = h['totalsize']
    for name, off, size in (('struct', h['off_dt_struct'], h['size_dt_struct']),
                            ('strings', h['off_dt_strings'], h['size_dt_strings'])):
        if off + size > total or off + size < off:
            raise FdtError(f'{name} block outside totalsize')
    if h['off_dt_struct'] % 4 or h['off_mem_rsvmap'] % 8:
        raise FdtError('misaligned block offset')
    rsv, o = [], h['off_mem_rsvmap']
    while True:
        if o + 16 > total:
            raise FdtError('reservation map not terminated')
        a, n = struct.unpack_from('>QQ', blob, o)
        o += 16
        if a == 0 and n == 0:
            break
        if a + n > 1 << 64:
            raise FdtError('reservation overflows 64 bits')
        rsv.append([a, n])
    rsv_end = o
    s_off, s_end = h['off_dt_strings'], h['off_dt_strings'] + h['size_dt_strings']
    nodes, order, path, used = {}, [], [], set()
    o, end = h['off_dt_struct'], h['off_dt_struct'] + h['size_dt_struct']
    ended = False
    while o < end:
        tag = struct.unpack_from('>I', blob, o)[0]
        o += 4
        if tag == FDT_BEGIN_NODE:
            name, e = _cstr(blob, o, end)
            if not path and name != '':
                raise FdtError('root node has a name')
            path.append(name)
            p = '/' + '/'.join(path[1:]) if len(path) > 1 else '/'
            if p in nodes:
                raise FdtError(f'duplicate node {p}')
            nodes[p] = {}
            order.append(p)
            o = (e + 1 + 3) & ~3
        elif tag == FDT_END_NODE:
            if not path:
                raise FdtError('unbalanced END_NODE')
            path.pop()
        elif tag == FDT_PROP:
            if not path:
                raise FdtError('property outside a node')
            n, no = struct.unpack_from('>II', blob, o)
            o += 8
            if s_off + no >= s_end:
                raise FdtError('property name offset outside the strings block')
            pname, _ = _cstr(blob, s_off + no, s_end)
            used.add(no)
            if o + n > end:
                raise FdtError(f'property {pname} value beyond the structure block')
            p = '/' + '/'.join(path[1:]) if len(path) > 1 else '/'
            if pname in nodes[p]:
                raise FdtError(f'duplicate property {p}:{pname}')
            nodes[p][pname] = bytes(blob[o:o + n])
            o = (o + n + 3) & ~3
        elif tag == FDT_NOP:
            continue
        elif tag == FDT_END:
            ended = True
            break
        else:
            raise FdtError(f'bad structure tag {tag:#x} at {o - 4:#x}')
    if path or not ended:
        raise FdtError('structure block not terminated with balanced nodes and FDT_END')
    blocks = sorted([('header', 0, 40), ('rsvmap', h['off_mem_rsvmap'], rsv_end),
                     ('struct', h['off_dt_struct'], h['off_dt_struct'] + h['size_dt_struct']),
                     ('strings', s_off, s_end)], key=lambda b: b[1])
    for a, b in zip(blocks, blocks[1:]):
        if a[2] > b[1]:
            raise FdtError(f'{a[0]} overlaps {b[0]}')
    gaps, cur = [], 0
    for name, s, e in blocks:
        if s > cur:
            gaps.append([cur, s])
        cur = max(cur, e)
    if cur < total:
        gaps.append([cur, total])
    layout = dict(blocks=[dict(name=n, start=s, end=e) for n, s, e in blocks], gaps=gaps,
                  data_end=max(e for _, _, e in blocks), free_bytes=sum(e - s for s, e in gaps))
    return Fdt(h, rsv, nodes, order, layout, used)


def validate(blob):
    """List of structural problems (empty when valid)."""
    try:
        f = parse(blob)
    except FdtError as e:
        return [str(e)]
    problems = []
    if f.header['totalsize'] != len(blob):
        problems.append(f'blob length {len(blob)} differs from totalsize {f.header["totalsize"]}')
    for p, props in f.nodes.items():
        for name in ('#address-cells', '#size-cells', 'phandle', 'interrupt-parent'):
            if name in props and len(props[name]) != 4:
                problems.append(f'{p}:{name} is not one cell')
    phandles = {}
    for p, props in f.nodes.items():
        if 'phandle' in props:
            v = int.from_bytes(props['phandle'], 'big')
            if v in (0, 0xffffffff) or v in phandles:
                problems.append(f'{p}: invalid or duplicate phandle {v:#x}')
            phandles[v] = p
    for p, props in f.nodes.items():
        if 'interrupt-parent' in props and int.from_bytes(props['interrupt-parent'], 'big') not in phandles:
            problems.append(f'{p}: interrupt-parent references a missing phandle')
    return problems


def text(value):
    return value.rstrip(b'\0').decode('ascii', 'replace')


def strings(value):
    return [s.decode('ascii', 'replace') for s in value.rstrip(b'\0').split(b'\0')] if value else []


def cells(value):
    return [int.from_bytes(value[i:i + 4], 'big') for i in range(0, len(value) - len(value) % 4, 4)]


def view(name, value):
    """Human-readable view of a property value (the raw bytes remain authoritative)."""
    if not value:
        return True
    printable = all(32 <= c < 127 or c == 0 for c in value) and value.endswith(b'\0') and value[0] != 0
    if printable and b'\0\0' not in value:
        s = strings(value)
        return s[0] if len(s) == 1 else s
    if len(value) % 4 == 0:
        return [f'{c:#x}' for c in cells(value)]
    return value.hex()


def semantic_diff(a, b):
    """Node/property differences from tree ``a`` to ``b`` (order-independent)."""
    out = []
    for p in sorted(set(a.nodes) | set(b.nodes)):
        if p not in b.nodes:
            out.append(dict(path=p, change='node-removed'))
            continue
        if p not in a.nodes:
            out.append(dict(path=p, change='node-added', properties=sorted(b.nodes[p])))
            continue
        for k in sorted(set(a.nodes[p]) | set(b.nodes[p])):
            va, vb = a.nodes[p].get(k), b.nodes[p].get(k)
            if va == vb:
                continue
            change = 'property-added' if va is None else 'property-removed' if vb is None else 'property-changed'
            out.append(dict(path=f'{p}:{k}', change=change, before=None if va is None else view(k, va),
                            after=None if vb is None else view(k, vb)))
    if a.reservations != b.reservations:
        out.append(dict(path='/memreserve/', change='reservations-changed',
                        before=[[hex(x), hex(n)] for x, n in a.reservations],
                        after=[[hex(x), hex(n)] for x, n in b.reservations]))
    return out


def binary_diff(blob_a, blob_b):
    """Byte-level comparison with the differing ranges attributed to FDT blocks of ``blob_b``."""
    n = max(len(blob_a), len(blob_b))
    ranges, start = [], None
    for i in range(n):
        d = i >= len(blob_a) or i >= len(blob_b) or blob_a[i] != blob_b[i]
        if d and start is None:
            start = i
        elif not d and start is not None:
            ranges.append([start, i])
            start = None
    if start is not None:
        ranges.append([start, n])
    try:
        lay = parse(blob_b).layout
    except FdtError:
        lay = dict(blocks=[], gaps=[])
    regions = [(b['name'], b['start'], b['end']) for b in lay['blocks']] + [('free', s, e) for s, e in lay['gaps']]

    def where(s, e):
        return sorted({name for name, rs, re in regions if rs < e and s < re}) or ['outside']
    return dict(length_a=len(blob_a), length_b=len(blob_b), differing_bytes=sum(e - s for s, e in ranges),
                ranges=[dict(start=s, end=e, blocks=where(s, e)) for s, e in ranges[:200]], range_count=len(ranges),
                identical=not ranges)


def summary(f):
    root = f.nodes['/']
    return dict(header={k: v for k, v in f.header.items()}, reservations=[[hex(a), hex(n)] for a, n in f.reservations],
                nodes=len(f.nodes), properties=sum(len(v) for v in f.nodes.values()),
                model=view('model', root.get('model', b'')), compatible=strings(root.get('compatible', b'')),
                layout=f.layout)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('show')
    s.add_argument('dtb')
    v = sub.add_parser('validate')
    v.add_argument('dtb')
    d = sub.add_parser('diff')
    d.add_argument('a')
    d.add_argument('b')
    a = ap.parse_args(argv)
    if a.cmd == 'show':
        blob = open(a.dtb, 'rb').read()
        f = parse(blob)
        print(json.dumps(dict(sha256=hashlib.sha256(blob).hexdigest(), **summary(f),
                              tree={p: {k: view(k, v) for k, v in f.nodes[p].items()} for p in f.order}), indent=1))
    elif a.cmd == 'validate':
        problems = validate(open(a.dtb, 'rb').read())
        print('\n'.join(problems) or 'valid')
        return 1 if problems else 0
    else:
        ba, bb = open(a.a, 'rb').read(), open(a.b, 'rb').read()
        print(json.dumps(dict(semantic=semantic_diff(parse(ba), parse(bb)), binary=binary_diff(ba, bb)), indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
