"""Result container A7S1 of the ATM7039S bare-metal test suite (host side; the payload side is suite/main.c).

The optical transport is diag-2's unchanged frame protocol v1 (diag/capture_format.py assemble()); only the
reassembled bytes differ: 'A7S1' instead of diag-2's 'A7CP'. Layout (little-endian):
  header 64: 0 'A7S1' 4 u16 schema(1) 6 u16 profile 8 build id[16] 24 u32 capture id 28 u32 sections 32 u32 flags
             36 u32 registry tag 40 u32 plan CRC 44 u32 T0 start 48 u32 T0 end 52 u32 elapsed ms
             56 u32 first section offset 60 u32 length L
  section:   64-byte header (u16 test number (0 = runner), u16 verdict, u16 plan entry, u16 flags, u32 start ms,
             u32 end ms, u32 records, u32 blob bytes, u32 crash kind, u32 crash pc, u32 crash spsr, u32 reserved,
             6 x u32 parameters), records (u16 key, u8 status, u8 sample, u32 value, u32 T0), blobs
             (u16 key, u16 status, u32 address, u32 length, u32 CRC-32, data padded to 4)
  trailer:   SHA-256 of bytes [0, L)
Raw values are kept exactly; interpretations (names, derived rates, button maps) are separate fields.
"""
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / 'diag'))
import capture_format as cf  # noqa: E402
import registry  # noqa: E402

VERDICT = {0: 'not-run', 1: 'pass', 2: 'fail', 3: 'inconclusive', 4: 'crashed', 5: 'skipped', 6: 'running'}
FLAGS = {1: 'complete', 2: 'timer-verified', 4: 'vectors-installed', 8: 'plan-from-slot', 16: 'plan-invalid',
         32: 'menu', 64: 'menu-fallback-to-auto', 128: 'async-abort-pending', 256: 'pmic-identity-ok',
         512: 'truncated'}
SECTION_FLAGS = {1: 'records-truncated', 2: 'blobs-truncated'}
CRASH = {0: 'reset', 1: 'undefined instruction', 2: 'data abort', 3: 'prefetch abort', 4: 'SVC',
         5: 'reserved vector', 6: 'IRQ', 7: 'FIQ', 0x100: 'assertion/fatal'}
RUNNER_RECORDS = {0x0: 'plan from the image slot (1) or built-in default (0)', 0x1: 'plan rejection code (0 = valid)',
                  0x2: 'T0 time base verified', 0x3: 'selection: 0 auto, 1 menu, 2 menu unreadable -> auto',
                  0x4: 'end action (1 halt, 2 power-off)', 0x5: 'plan entries',
                  0x10: 'PMIC SADDR before power-down', 0x11: 'PMIC SYS_CTL1 before power-down',
                  0x12: 'PMIC SYS_CTL0 before power-down', 0x20: 'CP15 ISR at the end (bit 8: async abort pending)'}
MEASUREMENT_KEYED = {'handoff', 'capture'}


class FormatError(ValueError):
    pass


def is_suite(raw):
    return raw[:4] == b'A7S1'


def _flags(value, table):
    return [name for bit, name in table.items() if value & bit]


def parse(raw):
    if len(raw) < 96 or raw[:4] != b'A7S1':
        raise FormatError('not an A7S1 suite result')
    (schema, profile) = struct.unpack_from('<HH', raw, 4)
    build_id = raw[8:24].decode('ascii', 'replace')
    (cid, nsec, flags, tag, plan_crc, t0s, t0e, elapsed, first, length) = struct.unpack_from('<10I', raw, 24)
    if schema != 1 or profile not in cf.PROFILES or length + 32 != len(raw) or first != 64:
        raise FormatError('bad schema, length or layout')
    if hashlib.sha256(raw[:length]).digest() != raw[length:]:
        raise FormatError('SHA-256 trailer mismatch')
    doc = registry.document()
    registry_matches = tag == registry.tests_tag()
    tests = {t['number']: t for t in doc['tests']} if registry_matches else {}
    if not 1 <= nsec <= 33:
        raise FormatError('invalid result section count')
    inv = cf.inventory()['measurements']
    sections, off = [], first
    entries_seen = set()
    for _ in range(nsec):
        if off + 64 > length:
            raise FormatError('section header beyond the data')
        number, verdict, entry, sflags = struct.unpack_from('<4H', raw, off)
        start_ms, end_ms, nrec, blen, ckind, cpc, cspsr, _ = struct.unpack_from('<8I', raw, off + 8)
        params = list(struct.unpack_from('<6I', raw, off + 40))
        if verdict not in (1, 2, 3, 4, 5) or sflags & ~3 or end_ms < start_ms:
            raise FormatError('invalid section verdict, flags or timing')
        if number == 0:
            if entry != 0xffff or len(sections) != nsec - 1 or not flags & 1:
                raise FormatError('runner section outside a final export')
        elif entry >= 32 or entry in entries_seen or (registry_matches and number not in tests):
            raise FormatError('invalid or repeated test entry')
        entries_seen.add(entry)
        t = tests.get(number)
        name = 'runner' if number == 0 else (t['id'] if t else f'#{number}')
        rec_off = off + 64
        if rec_off + 12 * nrec + blen > length:
            raise FormatError(f'section {name} beyond the data')
        records = []
        for i in range(nrec):
            key, st, sample, value, t0 = struct.unpack_from('<HBBII', raw, rec_off + 12 * i)
            records.append(dict(key=key, status=cf.STATUS.get(st, st), sample=sample, value=value, t0=t0,
                                name=key_name(name, key, inv, t)))
        blobs, b = [], rec_off + 12 * nrec
        end = b + blen
        while b < end:
            if end - b < 16:
                raise FormatError(f'blob header of {name} beyond its section')
            key, st, addr, n, crc = struct.unpack_from('<HHIII', raw, b)
            next_blob = b + 16 + ((n + 3) & ~3)
            if next_blob > end:
                raise FormatError(f'blob {key} of {name} beyond its section')
            data = raw[b + 16:b + 16 + n]
            if zlib.crc32(data) != crc or any(raw[b + 16 + n:next_blob]):
                raise FormatError(f'blob {key} of {name} CRC or padding mismatch')
            blobs.append(dict(key=key, name=key_name(name, key, inv, t), status=cf.STATUS.get(st, st),
                              address=addr, length=n, sha256=hashlib.sha256(data).hexdigest(), data=data))
            b = next_blob
        sec = dict(test=name, number=number, verdict=VERDICT.get(verdict, verdict),
                   entry=None if entry == 0xffff else entry + 1, flags=_flags(sflags, SECTION_FLAGS),
                   start_ms=start_ms, end_ms=end_ms, records=records, blobs=blobs)
        if t:
            sec['params'] = {p['name']: params[k] for k, p in enumerate(t['params'])}
        if verdict == 4:
            sec['crash'] = dict(kind=CRASH.get(ckind, ckind), pc=f'{cpc:#010x}', spsr=f'{cspsr:#010x}')
        sec['interpretation'] = interpret(sec)
        sections.append(sec)
        off = end
    if off != length or bool(flags & 1) != (sections[-1]['number'] == 0):
        raise FormatError('result length or completion flags disagree with its sections')
    return dict(format='A7S1', schema=schema, profile=cf.PROFILES.get(profile, profile), build_id=build_id,
                capture_id=f'{cid:08x}', flags=_flags(flags, FLAGS), flags_raw=flags, registry_tag=f'{tag:08x}',
                registry_matches=registry_matches, plan_crc=f'{plan_crc:08x}', t0_start=t0s,
                t0_end=t0e, elapsed_ms=elapsed, sha256=hashlib.sha256(raw).hexdigest(), sections=sections)


def verify_transport(raw, capture_id, checkpoint, manifest):
    parsed = parse(raw)
    expected = (parsed['capture_id'], parsed['build_id'], parsed['profile'], parsed['flags_raw'],
                int(parsed['registry_tag'], 16))
    observed = (f'{capture_id:08x}', manifest['build_id'], manifest['profile'], manifest['flags'],
                manifest['inventory_tag'])
    if expected != observed:
        raise FormatError('suite result identity differs from the optical transport')
    if 'complete' in parsed['flags']:
        if checkpoint != 0xffff:
            raise FormatError('final suite result has a non-final checkpoint')
    elif not 0x101 <= checkpoint <= 0x120 or parsed['sections'][-1]['entry'] != checkpoint - 0x100:
        raise FormatError('suite checkpoint does not match the last completed entry')
    return parsed


def key_name(test, key, inv, t):
    if test in MEASUREMENT_KEYED:
        return inv[key]['id'] if key < len(inv) else f'#{key}'
    if test == 'runner':
        return RUNNER_RECORDS.get(key, f'{key:#x}')
    if test == 'input-survey':
        if key >= 0x100:
            p, low = key >> 8, key & 0xff
            if low not in (*range(5), *range(8, 13), 15):
                return f'{key:#x}'
            button = registry.BUTTONS[p - 1] if p - 1 < len(registry.BUTTONS) else f'#{p}'
            if low == 0xf:
                return f'{button}: samples'
            kind = 'stable' if low < 8 else 'any'
            return f'{button}: gpio.{"abcde"[low & 7]}_dat {kind} change'
    recs = (t or {}).get('records', {})
    return recs.get(f'{key:#x}', f'{key:#x}')


def _vals(sec):
    return {r['key']: r for r in sec['records']}


def interpret(sec):
    """Derived, clearly labelled values. Never replaces a raw record."""
    v = _vals(sec)
    ok = lambda k: k in v and v[k]['status'] == 'ok'  # noqa: E731
    if sec['test'] == 'timer-rate':
        out = {}
        if ok(0xd) and v[0xd]['value']:
            ticks = v[0xd]['value']
            out['t0_seconds_at_24mhz'] = ticks / 24e6
            if all(ok(k) for k in (0x2, 0x3, 0x4, 0x5)):
                g = (v[0x5]['value'] << 32 | v[0x4]['value']) - (v[0x3]['value'] << 32 | v[0x2]['value'])
                out['global_timer_ticks'] = g
                out['global_timer_hz_if_t0_is_24mhz'] = round(g * 24e6 / ticks)
                out['note'] = ('rates assume T0 = 24 MHz (firmware constant); correct them with the stopwatch '
                               'video: real T0 rate = 24 MHz x (stopwatch seconds / video seconds)')
        return out
    if sec['test'] == 'input-survey':
        buttons = {}
        for p, name in enumerate(registry.BUTTONS, 1):
            bits = []
            for bank in range(5):
                r = v.get((p << 8) + bank)
                if r and ok((p << 8) + bank):
                    bits += [f'{"ABCDE"[bank]}{b}' for b in range(32) if r['value'] >> b & 1]
            if ok((p << 8) + 0xf) and all(ok((p << 8) + bank) for bank in range(5)):
                buttons[name] = bits[0] if len(bits) == 1 else (bits or None)
        return dict(button_map=buttons,
                    note='a single bit per button is a candidate mapping; confirm active level from the idle '
                         'baseline (1 at idle usually means active-low with a pull-up)')
    if sec['test'] == 'dram-retention':
        out = {}
        if ok(0x0):
            out['previous_pattern_found'] = bool(v[0x0]['value'])
            if v[0x0]['value'] and ok(0x2) and ok(0x3) and 0 <= v[0x3]['value'] <= v[0x2]['value']:
                words = v[0x2]['value']
                out['words_intact'] = words - v[0x3]['value']
                out['words_checked'] = words
                out['retained_fraction'] = (words - v[0x3]['value']) / words if words else None
        return out
    return {}


def summary(parsed):
    lines = [f"suite result {parsed['capture_id']} build {parsed['build_id']} profile {parsed['profile']} "
             f"flags {','.join(parsed['flags'])}"]
    for s in parsed['sections']:
        extra = f" crash {s['crash']}" if 'crash' in s else ''
        lines.append(f"  {s['entry'] or '-':>2} {s['test']:16} {s['verdict']:12} records {len(s['records']):4} "
                     f"blobs {len(s['blobs'])}{extra}")
        if s['interpretation']:
            lines.append('       ' + json.dumps({k: v for k, v in s['interpretation'].items() if k != 'note'}))
    return '\n'.join(lines)


def to_json(parsed):
    """JSON-safe copy (blob bytes replaced by their hashes)."""
    return dict(parsed, sections=[dict(s, blobs=[{k: v for k, v in b.items() if k != 'data'} for b in s['blobs']])
                                  for s in parsed['sections']])
