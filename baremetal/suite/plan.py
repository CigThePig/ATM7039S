#!/usr/bin/env python3
"""Boot plans of the ATM7039S bare-metal test suite: which tests run, in which order, with which parameters, how
they are chosen (automatically or from an on-screen menu driven by two buttons) and how the run ends.

    python baremetal/suite/plan.py show PLAN.json          # validate and describe a plan
    python baremetal/suite/plan.py encode PLAN.json OUT    # the binary block card.py writes into the image
    python baremetal/suite/plan.py list                    # the committed plans in baremetal/suite/plans/

A plan does not change the reviewed program. The suite image has a fixed, zero-filled plan slot; card.py copies
the reviewed payload, writes the encoded plan into that slot only and recomputes the legacy uImage checksum. The
runtime validates the block again (magic, version, CRC-32, registry tag, test numbers, parameter bounds, end action
allowed for the profile) and refuses to run tests from an invalid plan.

Plan JSON:
  {"name": "session-1",                       up to 23 ASCII characters
   "end": "poweroff" | "halt",                 poweroff needs the full profile
   "checkpoint_each": false,                   one QR export cycle after every test (protects against a later hang)
   "menu": null | {"next": "C5", "select": "C7", "active": "low", "idle_timeout_s": 300,
                   "next_label": "DOWN", "select_label": "A"},
   "entries": [{"test": "handoff"}, {"test": "capture", "params": {"sections": ["gpio", "cmu"]}}, ...]}
Menu keys are GPIO bank letter + bit, as found by the input-survey test. Without "menu" the entries run in order.

Binary block (little-endian, PLAN_SLOT_SIZE bytes in the image, zero-filled when empty):
   0 'A7PL'   4 u16 version (1)   6 u16 entry count   8 u32 flags (bit 0 menu, bit 1 checkpoint after each test)
  12 u8 end (1 halt, 2 poweroff)  13 u8 next bank  14 u8 next bit  15 u8 select bank  16 u8 select bit
  17 u8 active low (1) / high (0) 18 u16 menu idle timeout (s)     20 u32 registry tag (tests.json)
  24 name (24 bytes, NUL padded)  48 next label (8)  56 select label (8)
  64 entries, 32 bytes each: u16 test number, u16 flags, 6 x u32 parameters, u32 reserved (0)
  64 + 32 n: u32 CRC-32 of bytes [0, 64 + 32 n)
"""
import argparse
import json
import secrets
from pathlib import Path
import struct
import sys
import zlib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import registry  # noqa: E402

PLANS = HERE / 'plans'
PLAN_SLOT_SIZE = 2048
MAX_ENTRIES = 32
VERSION = 1
END = {'halt': 1, 'poweroff': 2}
FLAG_MENU, FLAG_CHECKPOINT_EACH = 1, 2
BANKS = 'ABCDE'


class PlanError(ValueError):
    pass


def _key(spec, what):
    if not isinstance(spec, str) or len(spec) < 2 or spec[0].upper() not in BANKS or not spec[1:].isascii() or not spec[1:].isdigit() or len(spec) > 3:
        raise PlanError(f'menu {what} key must look like "C5" (GPIO bank A-E and bit 0-31), not {spec!r}')
    bit = int(spec[1:])
    if bit > 31:
        raise PlanError(f'menu {what} key bit {bit} is above 31')
    return BANKS.index(spec[0].upper()), bit


def _ascii(text, size, what):
    if not isinstance(text, str) or not 0 < len(text) < size or not all(32 <= ord(c) < 127 for c in text):
        raise PlanError(f'{what} must be printable ASCII of at most {size - 1} characters')
    return text.encode('ascii').ljust(size, b'\0')


def _param_value(test, p, value):
    kind = p.get('kind')
    if kind in ('section-mask', 'button-mask') and isinstance(value, list):
        choices = p['choices']
        unknown = [v for v in value if not isinstance(v, str) or v not in choices]
        if unknown:
            raise PlanError(f'{test["id"]}.{p["name"]}: unknown {unknown}; choose from {sorted(choices)}')
        value = sum(1 << choices[v] for v in set(value))
    if not isinstance(value, int) or isinstance(value, bool):
        raise PlanError(f'{test["id"]}.{p["name"]} must be an integer' + (' or a list of names' if kind else ''))
    if kind in ('section-mask', 'button-mask'):
        allowed = sum(1 << b for b in p['choices'].values())
        if value & ~allowed or not value:
            raise PlanError(f'{test["id"]}.{p["name"]}={value:#x} selects nothing or an unknown bit')
    elif not p['min'] <= value <= p['max']:
        raise PlanError(f'{test["id"]}.{p["name"]}={value} outside [{p["min"]}, {p["max"]}]')
    return value


def normalize(plan, profile='full'):
    """Validate a plan dict and return it with every default filled in. Raises PlanError."""
    if not isinstance(plan, dict):
        raise PlanError('a plan is a JSON object')
    unknown = set(plan) - {'name', 'end', 'checkpoint_each', 'menu', 'entries', 'description'}
    if unknown:
        raise PlanError(f'unknown plan fields {sorted(unknown)}')
    reg = registry.by_id()
    end = plan.get('end', 'poweroff' if profile == 'full' else 'halt')
    if not isinstance(end, str) or end not in END:
        raise PlanError(f'end must be one of {sorted(END)}')
    if end == 'poweroff' and profile != 'full':
        raise PlanError('end "poweroff" needs the full profile (the readonly image has no I2C code)')
    entries = plan.get('entries')
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_ENTRIES:
        raise PlanError(f'entries must be a list of 1..{MAX_ENTRIES} tests')
    out_entries = []
    for e in entries:
        if isinstance(e, str):
            e = dict(test=e)
        if not isinstance(e, dict) or not isinstance(e.get('test'), str) or e['test'] not in reg:
            raise PlanError(f'unknown test in {e!r}; known: {sorted(reg)}')
        extra = set(e) - {'test', 'params', 'checkpoint'}
        if extra:
            raise PlanError(f'unknown entry fields {sorted(extra)}')
        t = reg[e['test']]
        given = e.get('params', {})
        if not isinstance(given, dict):
            raise PlanError(f'{t["id"]}.params must be an object')
        checkpoint = e.get('checkpoint', False)
        if not isinstance(checkpoint, bool):
            raise PlanError(f'{t["id"]}.checkpoint must be true or false')
        names = {p['name'] for p in t['params']}
        if set(given) - names:
            raise PlanError(f'{t["id"]} has no parameter(s) {sorted(set(given) - names)}; it takes {sorted(names)}')
        params = {}
        for p in t['params']:
            params[p['name']] = _param_value(t, p, given.get(p['name'], p['default']))
        if t['id'] == 'capture' and profile != 'full':
            pmic_bit = 1 << registry.section_numbers()['pmic']
            params['sections'] &= ~pmic_bit
            if not params['sections']:
                raise PlanError('capture: only "pmic" selected, which the readonly profile cannot read')
        out_entries.append(dict(test=t['id'], number=t['number'], params=params,
                                checkpoint=checkpoint))
    menu = plan.get('menu')
    if menu is not None:
        if not isinstance(menu, dict) or set(menu) - {'next', 'select', 'active', 'idle_timeout_s', 'next_label',
                                                       'select_label'}:
            raise PlanError('menu must be an object with next, select, active, idle_timeout_s, *_label')
        nb, nbit = _key(menu.get('next'), 'next')
        sb, sbit = _key(menu.get('select'), 'select')
        if (nb, nbit) == (sb, sbit):
            raise PlanError('menu next and select must be different keys')
        active = menu.get('active', 'low')
        if active not in ('low', 'high'):
            raise PlanError('menu active must be "low" or "high"')
        idle = menu.get('idle_timeout_s', 300)
        if not isinstance(idle, int) or not 30 <= idle <= 1800:
            raise PlanError('menu idle_timeout_s must be 30..1800')
        menu = dict(next=f'{BANKS[nb]}{nbit}', select=f'{BANKS[sb]}{sbit}', active=active, idle_timeout_s=idle,
                    next_label=menu.get('next_label', f'{BANKS[nb]}{nbit}'),
                    select_label=menu.get('select_label', f'{BANKS[sb]}{sbit}'))
        _ascii(menu['next_label'], 8, 'next_label')
        _ascii(menu['select_label'], 8, 'select_label')
    if any(e['test'] == 'dram-retention' for e in out_entries) and (profile != 'full' or
            len(out_entries) != 1 or menu is not None):
        raise PlanError('dram-retention requires a dedicated automatic full-profile plan')
    name = plan.get('name', 'unnamed')
    _ascii(name, 24, 'name')
    if not isinstance(plan.get('checkpoint_each', False), bool):
        raise PlanError('checkpoint_each must be true or false')
    description = plan.get('description', '')
    if not isinstance(description, str) or not all(c.isprintable() for c in description):
        raise PlanError('description must be a single line of printable text')
    return dict(name=name, description=description, end=end,
                checkpoint_each=plan.get('checkpoint_each', False), menu=menu, entries=out_entries)


def with_preparation_trial(plan, profile):
    """Give each installed retention trial a fresh identifier shared by its two boots."""
    n = normalize(plan, profile)
    if n['entries'][0]['test'] != 'dram-retention':
        return plan
    n['entries'][0]['params']['trial'] = secrets.randbelow(0xffffffff) + 1
    entries = [{k: v for k, v in e.items() if k != 'number'} for e in n['entries']]
    return dict(n, entries=entries)


def encode(plan, profile='full'):
    n = normalize(plan, profile)
    reg = {t['id']: t for t in registry.document()['tests']}
    flags = (FLAG_MENU if n['menu'] else 0) | (FLAG_CHECKPOINT_EACH if n['checkpoint_each'] else 0)
    m = n['menu'] or {}
    nb, nbit = _key(m['next'], 'next') if m else (0, 0)
    sb, sbit = _key(m['select'], 'select') if m else (0, 0)
    head = struct.pack('<4sHHIBBBBBBHI', b'A7PL', VERSION, len(n['entries']), flags, END[n['end']], nb, nbit, sb, sbit,
                       1 if m.get('active', 'low') == 'low' else 0, m.get('idle_timeout_s', 0),
                       registry.tests_tag())
    head += _ascii(n['name'], 24, 'name')
    head += _ascii(m['next_label'], 8, 'label') + _ascii(m['select_label'], 8, 'label') if m else bytes(16)
    assert len(head) == 64
    body = b''
    for e in n['entries']:
        t = reg[e['test']]
        values = [e['params'][p['name']] for p in t['params']]
        values += [0] * (registry.MAX_PARAMS - len(values))
        body += struct.pack('<HH6II', e['number'], 1 if e['checkpoint'] else 0, *values, 0)
    blob = head + body
    blob += struct.pack('<I', zlib.crc32(blob))
    if len(blob) > PLAN_SLOT_SIZE:
        raise PlanError('plan larger than the slot')
    return blob.ljust(PLAN_SLOT_SIZE, b'\0')


def decode(blob, profile='full'):
    """Decode and validate the exact on-card representation for this profile."""
    if len(blob) != PLAN_SLOT_SIZE:
        raise PlanError('incorrect plan slot length')
    if not any(blob):
        return dict(empty=True)
    magic, version, count, flags, end, nb, nbit, sb, sbit, low, idle, tag = struct.unpack_from(
        '<4sHHIBBBBBBHI', blob)
    if magic != b'A7PL' or version != VERSION or not 1 <= count <= MAX_ENTRIES:
        raise PlanError('bad magic, version or entry count')
    length = 64 + 32 * count
    crc, = struct.unpack_from('<I', blob, length)
    if crc != zlib.crc32(blob[:length]):
        raise PlanError('plan CRC-32 mismatch')
    if tag != registry.tests_tag():
        raise PlanError('unrecognized test registry')
    nums = {t['number']: t for t in registry.document()['tests']}
    entries = []
    for i in range(count):
        num, fl, *params = struct.unpack_from('<HH6II', blob, 64 + 32 * i)
        if num not in nums:
            raise PlanError(f'unknown test number {num}')
        t = nums[num]
        entries.append(dict(test=t['id'], checkpoint=bool(fl & 1),
                            params={p['name']: params[k] for k, p in enumerate(t['params'])}))
    try:
        menu = None
        if flags & FLAG_MENU:
            menu = dict(next=f'{BANKS[nb]}{nbit}', select=f'{BANKS[sb]}{sbit}', active='low' if low else 'high',
                        idle_timeout_s=idle, next_label=blob[48:56].rstrip(b'\0').decode('ascii'),
                        select_label=blob[56:64].rstrip(b'\0').decode('ascii'))
        plan = dict(name=blob[24:48].rstrip(b'\0').decode('ascii'), end={v: k for k, v in END.items()}.get(end),
                    checkpoint_each=bool(flags & FLAG_CHECKPOINT_EACH), menu=menu, entries=entries)
    except (IndexError, UnicodeDecodeError) as e:
        raise PlanError('invalid key bank or text field') from e
    if encode(plan, profile) != blob:
        raise PlanError('invalid reserved fields, padding, flags or profile-specific parameters')
    return dict(normalize(plan, profile), empty=False, registry_tag=tag, registry_tag_matches=True, crc32=crc)


def load(name_or_path):
    p = Path(name_or_path)
    if not p.suffix and not p.exists():
        p = PLANS / f'{name_or_path}.json'
    if not p.is_file():
        raise PlanError(f'plan {name_or_path} not found (committed plans: {", ".join(committed())})')
    try:
        return json.loads(p.read_text(encoding='utf-8')), p
    except (OSError, UnicodeError, ValueError) as e:
        raise PlanError(f'{p}: not valid JSON ({e})') from e


def committed():
    return sorted(p.stem for p in PLANS.glob('*.json'))


def describe(n):
    lines = [f'plan "{n["name"]}": {len(n["entries"])} test(s), end: {n["end"]}' +
             (', QR checkpoint after every test' if n['checkpoint_each'] else '')]
    if n.get('description'):
        lines.append(f'  {n["description"]}')
    if n['menu']:
        m = n['menu']
        lines.append(f'  menu: NEXT = {m["next_label"]} (GPIO {m["next"]}), SELECT = {m["select_label"]} '
                     f'(GPIO {m["select"]}), active {m["active"]}, idle timeout {m["idle_timeout_s"]} s')
    else:
        lines.append('  no menu: the tests run one after another automatically')
    for i, e in enumerate(n['entries'], 1):
        ps = ', '.join(f'{k}={v:#x}' if k in ('sections', 'buttons') else f'{k}={v}' for k, v in e['params'].items())
        lines.append(f'  {i:2}. {e["test"]}' + (f' ({ps})' if ps else '') + (' + checkpoint' if e['checkpoint'] else ''))
    return '\n'.join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    for name in ('show', 'encode'):
        s = sub.add_parser(name)
        s.add_argument('plan')
        s.add_argument('--profile', choices=('full', 'readonly'), default='full')
        if name == 'encode':
            s.add_argument('out', type=Path)
    sub.add_parser('list')
    a = p.parse_args(argv)
    try:
        if a.cmd == 'list':
            for name in committed():
                plan, _ = load(name)
                print(describe(normalize(plan)) + '\n')
            return 0
        plan, _ = load(a.plan)
        n = normalize(plan, a.profile)
        if a.cmd == 'show':
            print(describe(n))
        else:
            a.out.write_bytes(encode(plan, a.profile))
            print(f'wrote {a.out} ({PLAN_SLOT_SIZE} bytes)')
    except PlanError as e:
        print(f'PLAN INVALID: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
