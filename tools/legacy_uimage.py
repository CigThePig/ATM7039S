#!/usr/bin/env python3
"""Legacy U-Boot image (``image_header_t``) writer, parser and checker for the PR #12 Linux boot files.

    python tools/legacy_uimage.py show FILE [--json]
    python tools/legacy_uimage.py check FILE --kind kernel|ramdisk [--json]

Format (U-Boot include/image.h): 64-byte big-endian header ``magic 0x27051956, hcrc, time, size, load, ep, dcrc,
os, arch, type, comp, name[32]`` followed by the payload. ``hcrc`` is the CRC-32 of the header with the hcrc field
zeroed; ``dcrc`` is the CRC-32 of the payload. This is the same arithmetic as ``mkimage`` (cross-checked in
tests.test_linux_part2 when mkimage is installed) and as baremetal/build.py, generalised to the ramdisk type.

The PR #12 profiles mirror the original Koriki v1.0 boot files, read from the pinned card image:
* kernel: ``-A arm -O linux -T kernel -C none -a 0x8000 -e 0x8000`` (Koriki: name "Linux-3.10.37");
* ramdisk: ``-A arm -O linux -T ramdisk -C none -a 0 -e 0`` (Koriki: empty name, load/entry 0; the original U-Boot
  bootm takes the ramdisk address from its command, 0x1ffffc0, and does not relocate it).
The timestamp is fixed (``time`` = 0 by default) so the header is deterministic.
"""
import argparse
import json
from pathlib import Path
import struct
import sys
import zlib

MAGIC = 0x27051956
HEADER = 64
OS_LINUX, ARCH_ARM = 5, 2
TYPE_KERNEL, TYPE_RAMDISK = 2, 3
COMP_NONE = 0
PROFILES = {
    'kernel': dict(os=OS_LINUX, arch=ARCH_ARM, type=TYPE_KERNEL, compression=COMP_NONE, load=0x8000, entry=0x8000),
    'ramdisk': dict(os=OS_LINUX, arch=ARCH_ARM, type=TYPE_RAMDISK, compression=COMP_NONE, load=0, entry=0),
}
NAMES = {'kernel': b'ATM7039S Linux 6.12 EXPERIMENTAL', 'ramdisk': b''}


class ImageError(ValueError):
    pass


def build(payload, kind, name=None, timestamp=0):
    """Return header + payload for the ``kind`` profile. ``name`` is at most 32 bytes (NUL padded)."""
    p = PROFILES[kind]
    name = NAMES[kind] if name is None else name
    if len(name) > 32:
        raise ImageError('image name longer than 32 bytes')
    header = struct.pack('>7I4B32s', MAGIC, 0, timestamp, len(payload), p['load'], p['entry'], zlib.crc32(payload),
                         p['os'], p['arch'], p['type'], p['compression'], name.ljust(32, b'\0'))
    return header[:4] + struct.pack('>I', zlib.crc32(header)) + header[8:] + payload


def parse(blob):
    """Decode the header and verify both CRCs; never raises for content errors (they are reported as fields)."""
    if len(blob) < HEADER:
        raise ImageError(f'shorter than the {HEADER}-byte legacy header')
    magic, hcrc, ts, size, load, ep, dcrc, os_, arch, typ, comp = struct.unpack_from('>7I4B', blob, 0)
    zeroed = blob[:4] + b'\0\0\0\0' + blob[8:HEADER]
    payload = blob[HEADER:HEADER + size]
    return dict(magic=magic, magic_ok=magic == MAGIC, header_crc=hcrc, header_crc_ok=zlib.crc32(zeroed) == hcrc,
                time=ts, size=size, load=load, entry=ep, data_crc=dcrc,
                data_crc_ok=len(payload) == size and zlib.crc32(payload) == dcrc, os=os_, arch=arch, type=typ,
                compression=comp, name=blob[32:64].rstrip(b'\0').decode('latin-1'),
                total_length_ok=len(blob) == HEADER + size)


def payload_of(blob):
    h = parse(blob)
    if not h['magic_ok']:
        raise ImageError('legacy image magic missing')
    return blob[HEADER:HEADER + h['size']]


def check(blob, kind):
    """Named checks against the PR #12 profile; returns (rows, header)."""
    h = parse(blob)
    p = PROFILES[kind]
    rows = []

    def add(name, ok, detail):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    add('magic 0x27051956', h['magic_ok'], hex(h['magic']))
    add('header CRC', h['header_crc_ok'], hex(h['header_crc']))
    add('payload CRC', h['data_crc_ok'], hex(h['data_crc']))
    add('file length = 64 + size', h['total_length_ok'], f'{len(blob)} vs {HEADER + h["size"]}')
    for field in ('os', 'arch', 'type', 'compression', 'load', 'entry'):
        add(f'{field} = {p[field]:#x}', h[field] == p[field], hex(h[field]))
    return rows, h


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('show')
    s.add_argument('file', type=Path)
    c = sub.add_parser('check')
    c.add_argument('file', type=Path)
    c.add_argument('--kind', choices=sorted(PROFILES), required=True)
    for x in (s, c):
        x.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    blob = a.file.read_bytes()
    try:
        if a.cmd == 'show':
            h = parse(blob)
            print(json.dumps(h, indent=1) if a.json else '\n'.join(f'{k}: {v:#x}' if isinstance(v, int) and not
                                                                     isinstance(v, bool) else f'{k}: {v}'
                                                                     for k, v in h.items()))
            return 0 if h['magic_ok'] and h['header_crc_ok'] and h['data_crc_ok'] else 1
        rows, _ = check(blob, a.kind)
    except ImageError as e:
        print(f'FAIL {e}')
        return 2
    if a.json:
        print(json.dumps(rows, indent=1))
    else:
        for r in rows:
            print(('PASS ' if r['passed'] else 'FAIL ') + r['check'] + f'  [{r["detail"]}]')
    return 0 if all(r['passed'] for r in rows) else 1


if __name__ == '__main__':
    sys.exit(main())
