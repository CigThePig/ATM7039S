#!/usr/bin/env python3
"""Host-side parser and validator of the ATM7039S unified diagnostic formats (PR #12 part 3).

    python tools/diag_record.py record FILE      # an A7DR record (pre-Linux export payload or raw region copy)
    python tools/diag_record.py export FILE      # an A7DX Linux diagnostic export (contains the record)

Formats (the C writers are baremetal/recovery/record.h + main.c, linux/patches/0001-*.patch and
linux/initramfs/part3/init.c; schema details are in record.h):

A7DR record, schema 1 — header (64 B), section directory, measurement sections (S0, S1: 'MSEC' header written last
+ diag-2 capture-v1 records), checkpoint section (64 x 32 B slots, each with its own CRC-32). Validation is per
part, so a partially written record is interpreted as far as it is intact: an invalid header makes the record
unusable; an incomplete section is reported 'incomplete' without affecting the others; the checkpoint list ends at
the first slot without a marker or with a bad CRC (reported).

A7DX export, schema 1 — written by the L2 /init: 32 B header ('A7DX', u16 schema, u16 header size, u32 total
length L, init build id (16 ASCII), u32 section count), then sections (u32 fourcc type, u32 length, u32 CRC-32,
data padded to 4 bytes), then the SHA-256 of [0, L) (the frame-protocol-v1 trailer). Section types: RECD (copy of
the record region read through /dev/mem), OBSV (Linux observations, 'key=value' lines), LXMM (Linux-stage register
reads, 12-byte records indexed into linux/initramfs/part3/linux-measurements.json), KLOG (kernel log excerpt),
FDT_ (/sys/firmware/fdt), IOMM (/proc/iomem), TERM (termination pre-checks).

Every value keeps its raw form; interpretations are separate fields. Missing data stays missing: no zero or
emulation value is substituted. Pure Python, no third-party modules.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

ROOT = Path(__file__).resolve().parent.parent
RECOVERY_INVENTORY = ROOT / 'baremetal' / 'recovery' / 'measurements.json'
LINUX_INVENTORY = ROOT / 'linux' / 'initramfs' / 'part3' / 'linux-measurements.json'
STATUS = {0: 'ok', 1: 'fault-undefined', 2: 'fault-data-abort', 3: 'skipped-gate', 4: 'skipped-profile',
          5: 'timeout', 6: 'nack', 7: 'invalid', 8: 'skipped-dependency', 9: 'truncated', 10: 'not-reached',
          11: 'unsafe-at-stage', 12: 'unsupported', 13: 'not-attempted'}
SECTION_KINDS = {b'S0MS': 's0', b'S1MS': 's1', b'CKPT': 'checkpoints', b'RSVD': 'reserved'}
FLAGS = {1: 's0-complete', 2: 's1-complete', 4: 'pre-linux-export', 8: 'timer-verified'}
WRITERS = {1: 'recovery', 2: 'kernel', 3: 'userspace'}
TIME_DOMAINS = {1: 't0-ticks-nominal-24MHz', 2: 'linux-local-clock-ns', 3: 'userspace-monotonic-ns'}
CP_STATUS = {0: 'reached', 1: 'reached-recorded-late', 2: 'failed', 3: 'info'}
CHECKPOINT_NAMES = {
    0x100: 'R0 recovery stage entered', 0x101: 'R1 recovery screen and input initialised',
    0x102: 'R2 deliberate confirmation accepted', 0x103: 'R3 handoff conditions validated',
    0x110: 'R power-down path entered',
    4: 'CP4 early MMU on', 5: 'CP5 architecture and memory initialised', 6: 'CP6 interrupt controller initialised',
    0x71: 'CP7a timer initialised (no delivery claimed)', 7: 'CP7 working timer interrupt observed (jiffies advanced)',
    8: 'CP8 framebuffer console operational', 9: 'CP9 Linux userspace entered',
    10: 'CP10 diagnostic collection and export completed', 0xa1: 'CP10a pre-Linux record validated by userspace',
    11: 'CP11 automatic termination initiated', 0xb1: 'CP11 termination pre-checks failed (no PMIC write)',
}


class FormatError(ValueError):
    pass


def _inventory(path):
    try:
        return json.loads(Path(path).read_text())['measurements']
    except (OSError, KeyError, ValueError):
        return []


def checkpoint_name(code):
    return CHECKPOINT_NAMES.get(code, f'unknown checkpoint {code:#x}')


def parse_record(raw, inv=None):
    """A7DR bytes (at least the header) -> dict. Raises FormatError only for an unusable header."""
    inv = inv if inv is not None else _inventory(RECOVERY_INVENTORY)
    if len(raw) < 64 or raw[:4] != b'A7DR':
        raise FormatError('no A7DR record magic')
    schema, hsize, total, = struct.unpack_from('<HHI', raw, 4)
    if schema != 1 or hsize != 64:
        raise FormatError(f'unsupported record schema {schema} / header size {hsize}')
    profile = raw[12:16].rstrip(b'\0').decode('ascii', 'replace')
    rcv_build = raw[16:32].rstrip(b'\0').decode('ascii', 'replace')
    linux_build = raw[32:48].rstrip(b'\0').decode('ascii', 'replace')
    tag, dir_off, nsec, flags, hcrc = struct.unpack_from('<IIHHI', raw, 48)
    if dir_off != 64 or not 0 < nsec <= 16 or len(raw) < dir_off + 16 * nsec:
        raise FormatError('section directory out of bounds')
    crc = zlib.crc32(raw[dir_off:dir_off + 16 * nsec], zlib.crc32(raw[:60]))
    if crc != hcrc:
        raise FormatError(f'header CRC mismatch ({crc:#010x} != {hcrc:#010x})')
    expected_tag = None
    if RECOVERY_INVENTORY.exists():
        expected_tag = int(hashlib.sha256(RECOVERY_INVENTORY.read_text().encode()).hexdigest()[:8], 16)
    out = dict(format='A7DR', schema=schema, total_size=total, profile=profile, recovery_build=rcv_build,
               linux_build_expected=linux_build, inventory_tag=f'{tag:08x}',
               inventory_matches=None if expected_tag is None else tag == expected_tag,
               flags=[v for k, v in FLAGS.items() if flags & k], flags_raw=flags, sections={}, problems=[])
    for i in range(nsec):
        kind, off, cap, attr = struct.unpack_from('<4sIII', raw, dir_off + 16 * i)
        name = SECTION_KINDS.get(kind, kind.decode('latin-1'))
        sec = dict(kind=kind.decode('latin-1'), offset=off, capacity=cap,
                   immutable_after_handoff=bool(attr & 1), writer=WRITERS.get((attr >> 8) & 0xff))
        if off + cap > total:
            sec['state'] = 'invalid-bounds'
            out['problems'].append(f'section {name} beyond the record')
        elif off >= len(raw):
            sec['state'] = 'not-captured'
        elif name in ('s0', 's1'):
            sec.update(_measurements(raw[off:off + cap], inv))
        elif name == 'checkpoints':
            sec.update(_checkpoints(raw[off:off + cap]))
        else:
            sec['state'] = 'unused'
        out['sections'][name] = sec
    return out


def _measurements(b, inv):
    if len(b) < 16 or b[:4] != b'MSEC':
        return dict(state='incomplete', records=[])
    count, t0, crc = struct.unpack_from('<III', b, 4)
    if 16 + 12 * count > len(b):
        return dict(state='invalid-count', records=[])
    body = b[16:16 + 12 * count]
    if zlib.crc32(body) != crc:
        return dict(state='crc-mismatch', records=[])
    recs, seen = [], {}
    for k in range(count):
        idx, status, sample, value, ts = struct.unpack_from('<HBBII', body, 12 * k)
        m = inv[idx] if idx < len(inv) else None
        r = dict(order=k, index=idx, id=m['id'] if m else None, status=STATUS.get(status, f'unknown-{status}'),
                 raw=value, timestamp_t0=ts)
        if m is None:
            r['problem'] = 'index outside the recovery inventory'
        if m:
            r.update(kind=m['kind'], cls=m['cls'], address=m.get('address'), pmic_reg=m.get('pmic_reg'))
            if (idx, sample) in seen:
                r['problem'] = 'duplicate measurement'
            seen[(idx, sample)] = k
        recs.append(r)
    return dict(state='complete', t0_first=t0, count=count, records=recs)


def _checkpoints(b):
    slots, end_reason = [], 'capacity'
    for i in range(len(b) // 32):
        s = b[32 * i:32 * (i + 1)]
        if s[0] != 0xC5:
            end_reason = 'first free slot'
            break
        if zlib.crc32(s[:28]) != struct.unpack_from('<I', s, 28)[0]:
            end_reason = f'slot {i} CRC mismatch (partially written)'
            break
        writer, code, status, dom, lo, hi, a0, a1 = struct.unpack_from('<BHIIIIII', s, 1)
        slots.append(dict(slot=i, writer=WRITERS.get(writer, writer), code=code, name=checkpoint_name(code),
                          status=CP_STATUS.get(status, status), time_domain=TIME_DOMAINS.get(dom, dom),
                          time=lo | hi << 32, aux=[a0, a1]))
    return dict(state='complete', count=len(slots), slots=slots, end=end_reason)


def parse_export(raw):
    """A7DX bytes -> dict with the embedded record parsed. Raises FormatError for an unusable container."""
    if len(raw) < 64 or raw[:4] != b'A7DX':
        raise FormatError('no A7DX export magic')
    schema, hsize, total = struct.unpack_from('<HHI', raw, 4)
    if schema != 1 or hsize != 32 or total + 32 != len(raw):
        raise FormatError('export header/length inconsistent')
    if hashlib.sha256(raw[:total]).digest() != raw[total:]:
        raise FormatError('export trailer SHA-256 mismatch')
    build = raw[12:28].rstrip(b'\0').decode('ascii', 'replace')
    nsec = struct.unpack_from('<I', raw, 28)[0]
    off, sections = 32, {}
    for _ in range(nsec):
        typ, n, crc = struct.unpack_from('<4sII', raw, off)
        data = raw[off + 12:off + 12 + n]
        if len(data) != n:
            raise FormatError('section beyond the export')
        sections[typ.decode('latin-1')] = dict(length=n, crc_ok=zlib.crc32(data) == crc, data=data)
        off += 12 + ((n + 3) & ~3)
    if off != total:
        raise FormatError('sections do not end at the declared length')
    out = dict(format='A7DX', schema=schema, init_build=build, sha256=hashlib.sha256(raw).hexdigest(),
               sections={k: dict(length=v['length'], crc_ok=v['crc_ok']) for k, v in sections.items()})
    if 'RECD' in sections:
        try:
            out['record'] = parse_record(sections['RECD']['data'])
        except FormatError as e:
            out['record'] = dict(problem=str(e))
    if 'OBSV' in sections:
        obs = {}
        for line in sections['OBSV']['data'].decode('utf-8', 'replace').splitlines():
            if '=' in line:
                k, v = line.split('=', 1)
                obs[k.strip()] = v.strip()
        out['observations'] = obs
    if 'LXMM' in sections:
        inv = _inventory(LINUX_INVENTORY)
        d = sections['LXMM']['data']
        rows = []
        for k in range(len(d) // 12):
            idx, status, stage, value, ts = struct.unpack_from('<HBBII', d, 12 * k)
            m = inv[idx] if idx < len(inv) else None
            rows.append(dict(index=idx, id=m['id'] if m else None, status=STATUS.get(status, status),
                             stage=f'S{stage}', raw=value, timestamp_ms=ts, address=m.get('address') if m else None))
        out['linux_measurements'] = rows
    for key, name in (('KLOG', 'kernel_log'), ('IOMM', 'iomem'), ('TERM', 'termination')):
        if key in sections:
            out[name] = sections[key]['data'].decode('utf-8', 'replace')
    if 'FDT_' in sections:
        fdt = sections['FDT_']['data']
        out['fdt'] = dict(length=len(fdt), sha256=hashlib.sha256(fdt).hexdigest())
    out['_raw_sections'] = {k: v['data'] for k, v in sections.items()}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('kind', choices=('record', 'export'))
    ap.add_argument('file', type=Path)
    a = ap.parse_args(argv)
    raw = a.file.read_bytes()
    try:
        if a.kind == 'record':
            res = parse_record(raw)
        else:
            res = parse_export(raw)
            res.pop('_raw_sections', None)
    except FormatError as e:
        print(f'INVALID: {e}')
        return 1
    print(json.dumps(res, indent=1, default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main())
