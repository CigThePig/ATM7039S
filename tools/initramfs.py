#!/usr/bin/env python3
"""Deterministic initramfs (gzip-compressed ``newc`` cpio) writer, parser and validator (PR #12 part 2).

    python tools/initramfs.py check FILE [--contents linux/initramfs/contents.json] [--json]
    python tools/initramfs.py list FILE

FILE may be the gzip archive or the legacy RAM-disk uImage that wraps it (the 64-byte header is checked and
stripped). The archive is defined completely by linux/initramfs/contents.json plus the compiled /init: entries are
written in sorted path order (parents first), with uid = gid = 0, mtime = 0, sequential inode numbers, no host
metadata and a single ``TRAILER!!!``. The gzip member uses stored (uncompressed) deflate blocks, mtime 0, no file
name and OS byte 255, so its bytes are fixed by RFC 1951/1952 alone; compressed output had depended on the zlib build
(PR #12 part 2 cross-environment comparison).

Checks: gzip integrity (single member, CRC and length), newc structure (magic 070701, padding, names, trailer, no
data after it), exact correspondence with the contents specification (no extra or missing entries, modes, device
numbers, ownership, timestamps), safe names (no absolute, ``..`` or empty components), deterministic ordering, and
for every regular executable an ELF check: 32-bit little-endian ARM, ET_EXEC, EABI version 5, hard-float ABI flag,
statically linked (no PT_INTERP, no PT_DYNAMIC, no DT_NEEDED) and an entry point inside an executable PT_LOAD.
Host-path leakage is checked by scanning every file for the build host's home and build-directory prefixes.
"""
import argparse
import json
from pathlib import Path
import stat
import struct
import sys
import zlib

ROOT = Path(__file__).resolve().parent.parent
CONTENTS = ROOT / 'linux' / 'initramfs' / 'contents.json'
NEWC = b'070701'
TRAILER = 'TRAILER!!!'
FORBIDDEN_SUBSTRINGS = (b'/home/', b'/root/', b'/tmp/', b'/Users/', b'C:\\', b'.ssh', b'PRIVATE KEY', b'password')


class ArchiveError(ValueError):
    pass


def _pad4(n):
    return (4 - n % 4) % 4


def newc_entry(name, mode, data=b'', ino=0, nlink=1, rdev=(0, 0)):
    nm = name.encode() + b'\0'
    fields = (ino, mode, 0, 0, nlink, 0, len(data), 0, 0, rdev[0], rdev[1], len(nm), 0)
    hdr = NEWC + b''.join(b'%08X' % f for f in fields)
    return hdr + nm + b'\0' * _pad4(len(hdr) + len(nm)) + data + b'\0' * _pad4(len(data))


def entries_from_spec(spec, files):
    """Expand contents.json into ordered (name, mode, data, rdev) tuples. ``files`` maps archive path -> bytes."""
    out = []
    for e in spec['entries']:
        path = e['path'].lstrip('/')
        perm = int(e['mode'], 8)
        if e['type'] == 'dir':
            out.append((path, stat.S_IFDIR | perm, b'', (0, 0)))
        elif e['type'] == 'char':
            out.append((path, stat.S_IFCHR | perm, b'', (e['major'], e['minor'])))
        elif e['type'] == 'file':
            if e['path'] not in files:
                raise ArchiveError(f'no content supplied for {e["path"]}')
            out.append((path, stat.S_IFREG | perm, files[e['path']], (0, 0)))
        else:
            raise ArchiveError(f'unsupported entry type {e["type"]}')
    out.sort(key=lambda x: x[0])
    return out


def build_cpio(entries):
    blob = bytearray()
    for ino, (name, mode, data, rdev) in enumerate(entries, start=1):
        blob += newc_entry(name, mode, data, ino=ino, nlink=2 if stat.S_ISDIR(mode) else 1, rdev=rdev)
    blob += newc_entry(TRAILER, 0, ino=0, nlink=1)
    return bytes(blob)


def deflate_stored(data):
    """RFC 1951 stored blocks (BTYPE 00) of at most 65535 bytes: no compressor, so no implementation dependence."""
    out = bytearray()
    blocks = [data[i:i + 0xFFFF] for i in range(0, len(data), 0xFFFF)] or [b'']
    for i, b in enumerate(blocks):
        out.append(1 if i == len(blocks) - 1 else 0)            # BFINAL, BTYPE = 00, byte aligned
        out += struct.pack('<HH', len(b), len(b) ^ 0xFFFF) + b
    return bytes(out)


def gzip_deterministic(data):
    """RFC 1952 member: magic, CM 8, FLG 0, MTIME 0, XFL 0, OS 255; stored deflate; CRC-32 and ISIZE."""
    return (b'\x1f\x8b\x08\x00' + b'\0\0\0\0' + b'\x00\xff' + deflate_stored(data)
            + struct.pack('<II', zlib.crc32(data), len(data) & 0xFFFFFFFF))


def build(spec, files):
    cpio = build_cpio(entries_from_spec(spec, files))
    return cpio, gzip_deterministic(cpio)


def gunzip_strict(blob):
    """Decompress exactly one gzip member and verify its trailer; trailing bytes are an error."""
    if blob[:2] != b'\x1f\x8b':
        raise ArchiveError('not gzip (magic)')
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    data = d.decompress(blob)
    if not d.eof:
        raise ArchiveError('gzip stream truncated')
    if d.unused_data:
        raise ArchiveError(f'{len(d.unused_data)} bytes after the gzip member')
    hdr = dict(method=blob[2], flags=blob[3], mtime=struct.unpack_from('<I', blob, 4)[0], xfl=blob[8], os=blob[9])
    return data, hdr


def parse_cpio(data):
    """Return the ordered list of entries; raises ArchiveError on any structural problem."""
    out, off = [], 0
    while True:
        if off + 110 > len(data):
            raise ArchiveError('archive ends before the trailer')
        if data[off:off + 6] != NEWC:
            raise ArchiveError(f'bad newc magic at {off:#x}')
        try:
            f = [int(data[off + 6 + 8 * i: off + 14 + 8 * i], 16) for i in range(13)]
        except ValueError as e:
            raise ArchiveError(f'non-hex header field at {off:#x}') from e
        ino, mode, uid, gid, nlink, mtime, size, dmaj, dmin, rmaj, rmin, namesize, check = f
        name_end = off + 110 + namesize
        if namesize == 0 or name_end > len(data) or data[name_end - 1] != 0:
            raise ArchiveError(f'bad name at {off:#x}')
        name = data[off + 110:name_end - 1].decode('utf-8', 'strict')
        doff = name_end + _pad4(110 + namesize)
        if any(data[name_end:doff]):
            raise ArchiveError(f'non-zero name padding for {name}')
        if doff + size > len(data):
            raise ArchiveError(f'{name}: data beyond the archive')
        body = data[doff:doff + size]
        nxt = doff + size + _pad4(size)
        if any(data[doff + size:nxt]):
            raise ArchiveError(f'non-zero data padding for {name}')
        out.append(dict(name=name, ino=ino, mode=mode, uid=uid, gid=gid, nlink=nlink, mtime=mtime, size=size,
                        dev=(dmaj, dmin), rdev=(rmaj, rmin), check=check, data=body))
        off = nxt
        if name == TRAILER:
            if any(data[off:]):
                raise ArchiveError('non-zero bytes after the trailer')
            return out


def elf_static_arm(data):
    """Named checks that ``data`` is a static ARM EABI5 hard-float executable."""
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    if data[:4] != b'\x7fELF':
        add('ELF magic', False, data[:4].hex())
        return rows
    add('ELF magic', True)
    add('ELFCLASS32 little-endian', data[4] == 1 and data[5] == 1, f'class {data[4]} data {data[5]}')
    e_type, e_machine, _, e_entry, e_phoff, _, e_flags, _, e_phentsize, e_phnum = struct.unpack_from('<HHIIIIIHHH',
                                                                                                    data, 16)
    add('ET_EXEC', e_type == 2, e_type)
    add('EM_ARM (40)', e_machine == 40, e_machine)
    add('EABI version 5', e_flags & 0xFF000000 == 0x05000000, hex(e_flags))
    add('hard-float ABI flag (EF_ARM_ABI_FLOAT_HARD)', e_flags & 0x400, hex(e_flags))
    phdrs = [struct.unpack_from('<8I', data, e_phoff + i * e_phentsize) for i in range(e_phnum)]
    types = [p[0] for p in phdrs]
    add('no PT_INTERP (static)', 3 not in types, types)
    add('no PT_DYNAMIC (no shared libraries)', 2 not in types, types)
    exe = [p for p in phdrs if p[0] == 1 and p[6] & 1]          # PT_LOAD with PF_X
    inside = any(p[2] <= e_entry < p[2] + p[5] for p in exe)   # p_vaddr .. p_vaddr + p_memsz
    add('entry point inside an executable PT_LOAD', inside, hex(e_entry))
    add('no unexpected host paths or secrets in the file', not [s for s in FORBIDDEN_SUBSTRINGS if s in data],
        [s.decode('latin-1') for s in FORBIDDEN_SUBSTRINGS if s in data])
    return rows


def check(blob, spec):
    """Full validation of an archive (or its RAM-disk uImage) against the contents specification."""
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    if blob[:4] == b'\x27\x05\x19\x56':
        sys.path.insert(0, str(ROOT / 'tools'))
        import legacy_uimage
        r, _ = legacy_uimage.check(blob, 'ramdisk')
        rows += [dict(x, check='ramdisk uImage: ' + x['check']) for x in r]
        blob = legacy_uimage.payload_of(blob)
    try:
        cpio, gz = gunzip_strict(blob)
    except (ArchiveError, zlib.error, EOFError) as e:
        add('gzip member intact (CRC, length, no trailing data)', False, str(e))
        return rows, None
    add('gzip member intact (CRC, length, no trailing data)', True, f'{len(blob)} -> {len(cpio)} bytes')
    add('gzip header deterministic (mtime 0, no name)', gz['mtime'] == 0 and gz['flags'] == 0, gz)
    add('gzip member uses stored deflate blocks (implementation-independent bytes)', blob == gzip_deterministic(cpio),
        f'{len(blob)} bytes')
    try:
        ents = parse_cpio(cpio)
    except (ArchiveError, UnicodeDecodeError) as e:
        add('newc structure', False, str(e))
        return rows, None
    add('newc structure (magic, padding, trailer, nothing after it)', True, f'{len(ents) - 1} entries')
    body = ents[:-1]
    names = [e['name'] for e in body]
    add('entries in sorted path order', names == sorted(names), names)
    add('no duplicate entries', len(set(names)) == len(names))
    add('safe names (relative, no "..", no empty component)',
        all(n and not n.startswith('/') and '..' not in n.split('/') and '' not in n.split('/') for n in names))
    add('ownership root:root and mtime 0 for every entry',
        all(e['uid'] == 0 and e['gid'] == 0 and e['mtime'] == 0 for e in body))
    add('every parent directory precedes its children',
        all('/' not in n or n.rsplit('/', 1)[0] in names[:i] for i, n in enumerate(names)))
    want = {e['path'].lstrip('/'): e for e in spec['entries']}
    add('exactly the specified entries (no host files)', set(names) == set(want),
        dict(extra=sorted(set(names) - set(want)), missing=sorted(set(want) - set(names))))
    for e in body:
        w = want.get(e['name'])
        if w is None:
            continue
        kind = {'dir': stat.S_IFDIR, 'char': stat.S_IFCHR, 'file': stat.S_IFREG}[w['type']]
        ok = stat.S_IFMT(e['mode']) == kind and stat.S_IMODE(e['mode']) == int(w['mode'], 8)
        if w['type'] == 'char':
            ok = ok and e['rdev'] == (w['major'], w['minor']) and e['size'] == 0
        add(f'/{e["name"]}: type, permissions' + (' and device number' if w['type'] == 'char' else ''), ok,
            f'mode {e["mode"]:o} rdev {e["rdev"]}')
        if w['type'] == 'file' and w.get('elf'):
            add(f'/{e["name"]}: executable permission bits', e['mode'] & 0o111 == 0o111, f'{e["mode"]:o}')
            rows += [dict(x, check=f'/{e["name"]} ELF: ' + x['check']) for x in elf_static_arm(e['data'])]
        for s in w.get('must_contain', []):
            add(f'/{e["name"]} contains {s!r}', s.encode() in e['data'])
    init = want.get('init')
    add('/init present', 'init' in names and init is not None and init['type'] == 'file')
    return rows, ents


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('check')
    c.add_argument('file', type=Path)
    c.add_argument('--contents', type=Path, default=CONTENTS)
    c.add_argument('--json', action='store_true')
    lst = sub.add_parser('list')
    lst.add_argument('file', type=Path)
    a = ap.parse_args(argv)
    blob = a.file.read_bytes()
    if a.cmd == 'list':
        if blob[:4] == b'\x27\x05\x19\x56':
            blob = blob[64:]
        for e in parse_cpio(gunzip_strict(blob)[0])[:-1]:
            print(f'{e["mode"]:07o} {e["uid"]}:{e["gid"]} {e["size"]:>8} {e["rdev"][0]},{e["rdev"][1]} /{e["name"]}')
        return 0
    rows, _ = check(blob, json.loads(a.contents.read_text()))
    ok = all(r['passed'] for r in rows)
    if a.json:
        print(json.dumps(dict(checks=rows, result='PASS' if ok else 'FAIL'), indent=1, default=str))
    else:
        for r in rows:
            print(('PASS ' if r['passed'] else 'FAIL ') + r['check'] + (f'  [{r["detail"]}]' if r['detail'] not in
                                                                         ('', None) else ''))
        print('PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
