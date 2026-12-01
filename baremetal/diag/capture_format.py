"""Capture format v1 and optical frame protocol v1 of ATM7039S diag-2 (host side; the payload side is
main.c capture_finish() and export.c). Pure Python, no third-party modules.

Capture bytes:
  header (64 bytes, little-endian)
    0 'A7CP'  4 u16 schema (1)  6 u16 profile (1 full, 2 readonly)  8 build id (16 ASCII)
   24 u32 capture id  28 u32 record count  32 u32 blob count  36 u32 flags  40 u32 inventory tag
   44 u32 T0 at start  48 u32 T0 at finish  52 u32 records offset  56 u32 blobs offset  60 u32 length (L)
  records (12 bytes each): u16 measurement index, u8 status, u8 sample, u32 raw value, u32 T0 timestamp
  blobs: u16 measurement index, u16 status, u32 address, u32 length, u32 CRC-32, data padded to 4
  trailer: SHA-256 of bytes [0, L)
Raw values are preserved exactly as read; interpretations are added in separate fields and never replace them.
"""
import hashlib
import json
from pathlib import Path
import struct
import zlib

HERE = Path(__file__).resolve().parent
STATUS = {0: 'ok', 1: 'fault-undefined', 2: 'fault-data-abort', 3: 'skipped-gate', 4: 'skipped-profile',
          5: 'timeout', 6: 'nack', 7: 'invalid', 8: 'skipped-dependency', 9: 'truncated', 10: 'not-reached'}
FLAGS = {1: 'complete', 2: 'timer-verified', 4: 'pmic-attempted', 8: 'pmic-identity-ok', 16: 'vectors-installed',
         32: 'async-abort-pending', 64: 'fdt-valid', 128: 'checkpoint-a-reached'}
PROFILES = {1: 'full', 2: 'readonly'}


class FormatError(ValueError):
    pass


def inventory():
    return json.loads((HERE / 'measurements.json').read_text())


def inventory_tag(doc_text=None):
    text = doc_text if doc_text is not None else (HERE / 'measurements.json').read_text()
    return int(hashlib.sha256(text.encode()).hexdigest()[:8], 16)


# ------------------------------------------------------------------------------------------- frames / LZ

def lz_decompress(data, expected_len):
    out = bytearray()
    i = 0
    while i < len(data):
        c = data[i]
        i += 1
        if c < 0x80:
            n = c + 1
            if i + n > len(data):
                raise FormatError('LZ literal run beyond the stream')
            out += data[i:i + n]
            i += n
        else:
            if i + 2 > len(data):
                raise FormatError('LZ match truncated')
            n = (c & 0x7f) + 3
            d = data[i] | data[i + 1] << 8
            i += 2
            if d == 0 or d > len(out):
                raise FormatError('LZ distance outside the output')
            for _ in range(n):
                out.append(out[-d])
        if len(out) > expected_len:
            raise FormatError('LZ output longer than declared')
    if len(out) != expected_len:
        raise FormatError(f'LZ output {len(out)} bytes, manifest says {expected_len}')
    return bytes(out)


def parse_frame(raw):
    """One QR payload -> dict, or raise FormatError (corrupt or foreign data)."""
    if len(raw) < 20 or raw[:2] != b'A7':
        raise FormatError('not an ATM7039S diag frame')
    ver, typ = raw[2], raw[3]
    cid, index, count, length, checkpoint = struct.unpack_from('<IHHHH', raw, 4)
    if ver != 1:
        raise FormatError(f'unsupported protocol version {ver}')
    if len(raw) != 16 + length + 4:
        raise FormatError('frame length field does not match the symbol')
    crc = struct.unpack_from('<I', raw, 16 + length)[0]
    if zlib.crc32(raw[:16 + length]) != crc:
        raise FormatError('frame CRC mismatch')
    if index >= count or (typ == 0) != (index == 0):
        raise FormatError('inconsistent frame index/type')
    return dict(capture_id=cid, index=index, count=count, checkpoint=checkpoint, type=typ,
                payload=raw[16:16 + length])


def parse_manifest(payload):
    if len(payload) != 64:
        raise FormatError('manifest frame size')
    raw_len, stream_len = struct.unpack_from('<II', payload, 0)
    return dict(raw_len=raw_len, stream_len=stream_len, compression=payload[8], profile=PROFILES.get(payload[9]),
                flags=struct.unpack_from('<H', payload, 10)[0], sha256=payload[12:44].hex(),
                build_id=payload[44:60].decode('ascii', 'replace'), inventory_tag=struct.unpack_from('<I', payload, 60)[0])


def assemble(frames):
    """frames: parsed frames of one capture id and checkpoint (duplicates allowed). Returns (capture bytes,
    report). Raises FormatError when frames are missing, inconsistent or the integrity check fails."""
    if not frames:
        raise FormatError('no frames')
    ids = {(f['capture_id'], f['checkpoint'], f['count']) for f in frames}
    if len(ids) != 1:
        raise FormatError(f'frames from different captures/checkpoints: {sorted(ids)}')
    count = frames[0]['count']
    by_index = {}
    for f in frames:
        prev = by_index.get(f['index'])
        if prev is not None and prev['payload'] != f['payload']:
            raise FormatError(f'two different payloads for frame {f["index"]}')
        by_index[f['index']] = f
    missing = [i for i in range(count) if i not in by_index]
    if missing:
        raise FormatError(f'missing frames {missing} of {count}')
    man = parse_manifest(by_index[0]['payload'])
    stream = b''.join(by_index[i]['payload'] for i in range(1, count))
    if len(stream) != man['stream_len']:
        raise FormatError('stream length differs from the manifest')
    raw = lz_decompress(stream, man['raw_len']) if man['compression'] == 1 else stream
    if man['compression'] not in (0, 1) or len(raw) != man['raw_len']:
        raise FormatError('bad compression or length')
    # The manifest SHA-256 is the capture's own trailer: SHA-256 of bytes [0, L), L = raw length - 32.
    if hashlib.sha256(raw[:-32]).hexdigest() != man['sha256'] or raw[-32:].hex() != man['sha256']:
        raise FormatError('capture SHA-256 differs from the manifest')
    return raw, dict(manifest=man, frames=count, duplicates=len(frames) - count)


# -------------------------------------------------------------------------------------------- capture

def parse_capture(raw, inv=None):
    inv = inv or inventory()
    ms = inv['measurements']
    if len(raw) < 96 or raw[:4] != b'A7CP':
        raise FormatError('not a diag-2 capture')
    (schema, profile) = struct.unpack_from('<HH', raw, 4)
    build_id = raw[8:24].decode('ascii', 'replace')
    cid, nrec, nblob, flags, tag, t0, t1, rec_off, blob_off, length = struct.unpack_from('<10I', raw, 24)
    if schema != 1:
        raise FormatError(f'capture schema {schema}')
    if length + 32 != len(raw) or hashlib.sha256(raw[:length]).digest() != raw[length:]:
        raise FormatError('capture trailer SHA-256 mismatch')
    if rec_off != 64 or blob_off != 64 + 12 * nrec or blob_off > length:
        raise FormatError('record/blob offsets inconsistent')
    records = []
    for k in range(nrec):
        idx, status, sample, value, ts = struct.unpack_from('<HBBII', raw, rec_off + 12 * k)
        if idx >= len(ms):
            raise FormatError(f'record {k} names measurement {idx} outside the inventory')
        m = ms[idx]
        records.append(dict(order=k, index=idx, id=m['id'], cls=m['cls'], kind=m['kind'], status=STATUS.get(status,
                            f'unknown-{status}'), sample=sample, raw=value, timestamp_t0=ts,
                            address=m.get('address'), width=m['width']))
    blobs = []
    off = blob_off
    for _ in range(nblob):
        idx, status, address, n, crc = struct.unpack_from('<HHIII', raw, off)
        data = raw[off + 16:off + 16 + n]
        if len(data) != n:
            raise FormatError('blob beyond the capture')
        blobs.append(dict(index=idx, id=ms[idx]['id'], status=STATUS.get(status, f'unknown-{status}'), address=address,
                          length=n, crc32_ok=(zlib.crc32(data) == crc) if n else None,
                          sha256=hashlib.sha256(data).hexdigest() if n else None, data=data))
        off += 16 + ((n + 3) & ~3)
    if off != length:
        raise FormatError('blob area does not end at the declared length')
    return dict(schema=schema, profile=PROFILES.get(profile), build_id=build_id, capture_id=f'{cid:08x}',
                flags=[v for k, v in FLAGS.items() if flags & k], flags_raw=flags, inventory_tag=f'{tag:08x}',
                inventory_matches=tag == inventory_tag(), t0_start=t0, t0_finish=t1, records=records, blobs=blobs,
                sha256=hashlib.sha256(raw).hexdigest())


def values(parsed):
    """id -> list of raw values (status ok) in sample order; the comparison and reports use this."""
    out = {}
    for r in parsed['records']:
        out.setdefault(r['id'], []).append(r)
    return out


def parse_fdt(blob):
    """Host-side decode of the exported device tree (all properties, raw bytes kept as hex)."""
    magic, total, off_struct, off_strings, off_rsv, version, _, cpuid, size_strings, size_struct = \
        struct.unpack_from('>10I', blob, 0)
    if magic != 0xd00dfeed or total != len(blob):
        raise FormatError('DTB header')
    rsv = []
    o = off_rsv
    while o + 16 <= total:
        a, n = struct.unpack_from('>QQ', blob, o)
        if not a and not n:
            break
        rsv.append([a, n])
        o += 16
    nodes = {}
    path = []
    o = off_struct
    end = off_struct + size_struct
    while o < end:
        tag = struct.unpack_from('>I', blob, o)[0]
        o += 4
        if tag == 1:
            e = blob.index(b'\0', o)
            path.append(blob[o:e].decode('ascii', 'replace'))
            nodes['/'.join(path) or '/'] = {}
            o = (e + 4) & ~3
        elif tag == 2:
            path.pop()
        elif tag == 3:
            n, no = struct.unpack_from('>II', blob, o)
            o += 8
            e = blob.index(b'\0', off_strings + no)
            name = blob[off_strings + no:e].decode('ascii', 'replace')
            nodes['/'.join(path) or '/'][name] = blob[o:o + n].hex()
            o = (o + n + 3) & ~3
        elif tag == 4:
            continue
        elif tag == 9:
            break
        else:
            raise FormatError(f'bad FDT tag {tag}')
    return dict(version=version, boot_cpuid=cpuid, totalsize=total, reservations=rsv, nodes=nodes)


def text_prop(hexvalue):
    return bytes.fromhex(hexvalue).rstrip(b'\0').decode('ascii', 'replace')
