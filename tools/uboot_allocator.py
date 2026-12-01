#!/usr/bin/env python3
"""Static and live reconstruction of the dlmalloc allocator embedded in the RG35XX U-Boot payloads (Part 4).

Three independent pieces:

* ``discover(ub)`` locates the allocator functions and their globals in one payload from instruction structure
  alone (anchored on the malloc/calloc entries ``uboot_relocation.allocator_entries`` already derives from the MMC
  driver), and fingerprints every function with branch targets inside the function kept relative and every
  literal-pool load and external call target masked. Two payloads whose fingerprints are equal execute the same
  instruction sequence; only the global addresses in the literal pools differ.
* The analytical model (``request2size``, ``bin_index``, ``Arena``/``verify``) is written from the documented
  chunk layout and is never executed in place of the firmware. ``verify`` decodes chunk headers, walks the heap
  and the bins with explicit bounds, and reports every inconsistency it finds instead of trusting the metadata.
* ``Observer`` is research instrumentation installed through ``ContinuationPolicy.observers`` (code hooks on the
  allocator entry points, a block hook for returns, write hooks over the arena) and records every allocator
  operation with its arguments, result, nesting and the object lifetimes that follow from them.

The source correspondence is the pinned ``common/dlmalloc.c`` (dlmalloc 2.6.6 as carried by U-Boot 2015.04; vendor
and upstream bytes are identical, see ``specifications/uboot-static-source-references.json``). Every behaviour this
module states as binary-supported is checked against the instruction fingerprints; source-only statements are
labelled ``source-derived``.
"""
from bisect import bisect_right, insort
from collections import Counter
import hashlib
import re
import struct

import boot_chain as boot

U32 = 1 << 32
SIZE_SZ = 4
MALLOC_ALIGNMENT = 8
MINSIZE = 16
PREV_INUSE = 1
IS_MMAPPED = 2
SIZE_BITS = PREV_INUSE | IS_MMAPPED
NAV = 128
AV_WORDS = NAV * 2 + 2
MAX_SMALLBIN_SIZE = 0x1f8          # 512 - SMALLBIN_WIDTH: request sizes below this are exact small bins
PAGE = 0x1000
DEFAULT_TRIM_THRESHOLD = 0x20000
FORMAT = 1

# Canonical normalized fingerprints (sha256 of the normalized listing, see ``fingerprint``). All four distinct
# payloads produce these; ``discover`` reports a payload whose function differs instead of assuming equivalence.
FUNCTIONS = ('sbrk', 'mem_malloc_init', 'malloc_trim', 'free', 'malloc', 'calloc', 'memalign', 'realloc')
ABSENT = dict(valloc='no function with the valloc structure (mEMALIGn(page, n) tail) exists; not linked',
              pvalloc='not linked', malloc_usable_size='not linked', malloc_stats='not linked', mallinfo='not linked',
              mallopt='not linked', malloc_simple='CONFIG_SYS_MALLOC_F_LEN is not configured: malloc begins with the '
                                                'mem_malloc_start/end test, with no GD_FLG_FULL_MALLOC_INIT branch',
              malloc_bin_reloc='CONFIG_NEEDS_MANUAL_RELOC is not configured: mem_malloc_init ends in a tail call to '
                               'memset; av_ is relocated by R_ARM_RELATIVE records instead')


class DiscoveryError(ValueError):
    pass


# ----------------------------------------------------------------------------------------------- static discovery
def _ins(ub, start, end):
    return boot.disasm(ub, start, (end - start) // 4)


def _literal_loads(ub, start, end):
    """[(site, literal address, value)] for every ``ldr rX, [pc, #imm]`` in [start, end)."""
    out = []
    for i in _ins(ub, start, end):
        m = re.fullmatch(r'(\w+), \[pc, #(-?0x[0-9a-f]+|-?\d+)\]', i.op_str)
        if i.mnemonic.startswith('ldr') and m:
            lit = i.address + 8 + int(m.group(2), 0)
            out.append((i.address, lit, ub.word(lit)))
    return out


def _external_calls(ub, start, end):
    out = []
    for i in _ins(ub, start, end):
        if i.mnemonic in ('b', 'bl', 'blx') and i.op_str.startswith('#'):
            target = int(i.op_str[1:], 16)
            if not start <= target < end:
                out.append(dict(site=i.address, kind='tail' if i.mnemonic == 'b' else 'call', target=target))
    return out


def fingerprint(ub, start, end):
    """Address-independent listing: internal branches relative to ``start``, literals and external targets masked."""
    lines = []
    for i in _ins(ub, start, end):
        text = f'{i.mnemonic} {i.op_str}'
        if i.mnemonic.startswith('b') and i.op_str.startswith('#'):
            target = int(i.op_str[1:], 16)
            text = f'{i.mnemonic} ' + (f'rel{target - start:+#x}' if start <= target < end else 'external')
        lines.append(re.sub(r'\[pc, #[^\]]+\]', '[pc, LIT]', text))
    return hashlib.sha256('\n'.join(lines).encode()).hexdigest(), len(lines)


def _code_end(ub, start, limit=0x800):
    """End of the function's instructions: its first literal-pool word, or the next ``push {.., lr}`` function
    start when it has no literal pool (memalign)."""
    end = boot.function_end(ub, start, limit)
    for i in boot.disasm(ub, start + 4, (end - start - 4) // 4):
        if boot.is_push_lr(i):
            return i.address
    return end


def _function_starting_before(ub, site):
    return boot.function_start(ub, site)


def discover(ub, allocator_entries):
    """Locate the allocator functions and globals in payload ``ub``; raises ``DiscoveryError`` when the structure
    is not the one documented (never guesses)."""
    malloc, calloc = allocator_entries['malloc'], allocator_entries['calloc']
    called = {c['target'] for c in _external_calls(ub, malloc, _code_end(ub, malloc)) if c['kind'] == 'call'}
    if len(called) != 2:
        raise DiscoveryError(f'malloc calls {len(called)} distinct functions, expected sbrk and free')

    def is_sbrk(address):
        body = _ins(ub, address, _code_end(ub, address))
        return len(body) < 32 and any(i.mnemonic == 'mvn' and i.op_str.endswith('#0') for i in body)
    sbrk = [a for a in called if is_sbrk(a)]
    if len(sbrk) != 1:
        raise DiscoveryError('sbrk is not uniquely identified among malloc callees')
    sbrk, = sbrk
    free, = called - {sbrk}
    # mem_malloc_init: three stores of the arena bounds then a tail branch to memset, after sbrk's literal pool.
    init = None
    for a in range(sbrk, sbrk + 0x100, 4):
        body = boot.disasm(ub, a, 10)
        if [i.mnemonic for i in body] == ['mov', 'ldr', 'add', 'str', 'ldr', 'str', 'ldr', 'str', 'mov', 'b']:
            init = a
            break
    if init is None:
        raise DiscoveryError('mem_malloc_init structure not found after sbrk')
    memset = int(boot.disasm(ub, init + 36, 1)[0].op_str[1:], 16)
    tails = [c for c in _external_calls(ub, free, _code_end(ub, free)) if c['kind'] == 'tail']
    if len({c['target'] for c in tails}) != 1:
        raise DiscoveryError('free has no unique tail branch (malloc_trim)')
    trim = tails[0]['target']
    # memalign and realloc: the functions that tail-branch to malloc (NULL / small-alignment fast paths).
    tail_callers = sorted({_function_starting_before(ub, site) for site in boot.direct_callers(ub, malloc)
                           if boot.disasm(ub, site, 1)[0].mnemonic == 'b'})
    memalign = realloc = None
    for start in tail_callers:
        targets = {c['target'] for c in _external_calls(ub, start, _code_end(ub, start))}
        if {malloc, free} <= targets and len(targets) == 3:
            other, = targets - {malloc, free}
            # realloc copies (memcpy); memalign divides (the AEABI helper reached through blx).
            kinds = [c for c in _external_calls(ub, start, _code_end(ub, start)) if c['target'] == other]
            if boot.disasm(ub, kinds[0]['site'], 1)[0].mnemonic == 'blx':
                memalign = dict(start=start, divide_helper=other)
            else:
                realloc = dict(start=start, memcpy=other)
    if memalign is None or realloc is None:
        raise DiscoveryError(f'memalign/realloc not identified among malloc tail callers {[hex(a) for a in tail_callers]}')
    starts = dict(sbrk=sbrk, mem_malloc_init=init, malloc_trim=trim, free=free, malloc=malloc, calloc=calloc,
                  memalign=memalign['start'], realloc=realloc['start'])
    functions = {}
    for name in FUNCTIONS:
        start = starts[name]
        end = _code_end(ub, start)
        digest, count = fingerprint(ub, start, end)
        functions[name] = dict(linked=start, code_end=end, instructions=count, fingerprint=digest,
                               direct_callers=len(boot.direct_callers(ub, start)),
                               literals=[[site, lit, value] for site, lit, value in _literal_loads(ub, start, end)],
                               calls=_external_calls(ub, start, end))
    globals_ = _globals(ub, functions)
    helpers = dict(memset=memset, memcpy=realloc['memcpy'], divide=memalign['divide_helper'])
    return dict(functions=functions, globals=globals_, helpers=helpers)


def _uses(function):
    out = {}
    for site, _, value in function['literals']:
        out.setdefault(value, []).append(site)
    return out


def _globals(ub, functions):
    """Assign the literal-pool globals to their roles from how the instructions use them."""
    f = functions
    init = [value for _, _, value in f['mem_malloc_init']['literals']]
    if len(init) != 3:
        raise DiscoveryError('mem_malloc_init does not load exactly three globals')
    start, end, brk = init                               # stored from r0, ip (start + size), r0, in that order
    shared = set(_uses(f['free'])) & set(_uses(f['malloc'])) & set(_uses(f['calloc'])) & set(_uses(f['realloc']))
    if len(shared) != 1:
        raise DiscoveryError('no unique bin array shared by free, malloc, calloc and realloc')
    av, = shared
    trim = _uses(f['malloc_trim'])
    twice = [v for v, sites in trim.items() if v != av and len(sites) == 2]
    once = [v for v, sites in trim.items() if v != av and len(sites) == 1]
    if len(twice) != 1 or len(once) != 1:
        raise DiscoveryError('malloc_trim globals are not (bins, sbrk_base, sbrked_mem)')
    free_order = [v for _, _, v in f['free']['literals'] if v != av]
    if len(free_order) != 2:
        raise DiscoveryError('free does not load (trim_threshold, top_pad)')
    known = {start, end, brk, av, twice[0], once[0], *free_order}
    rest = []
    for _, _, value in f['malloc']['literals']:
        if value not in known and value not in rest:
            rest.append(value)
    if len(rest) != 2:
        raise DiscoveryError(f'malloc loads {len(rest)} unassigned globals, expected max_sbrked_mem, max_total_mem')
    rows = dict(mem_malloc_start=start, mem_malloc_end=end, mem_malloc_brk=brk, av_=av, sbrk_base=once[0],
                sbrked_mem=twice[0], trim_threshold=free_order[0], top_pad=free_order[1],
                max_sbrked_mem=rest[0], max_total_mem=rest[1])
    sizes = dict(av_=4 * AV_WORDS)
    return {name: dict(linked=address, size=sizes.get(name, 4)) for name, address in rows.items()}


def initial_values(ub, globals_, copy_end):
    """Linked initial contents of each global: words in the copied image, zero in BSS (cleared at G)."""
    out = {}
    for name, row in globals_.items():
        a = row['linked']
        if a + row['size'] <= copy_end:
            words = [ub.word(a + 4 * i) for i in range(row['size'] // 4)]
            out[name] = dict(section='data', words=words if len(words) > 1 else words[0])
        else:
            out[name] = dict(section='bss', words=0)
    return out


def check_bins_initialisation(av_linked, words):
    """av_[0..1] are zero and av_[2i+2] == av_[2i+3] == bin_at(i) == &av_[2i+2] - 8 (IAV) at link time."""
    problems = []
    if words[0] or words[1]:
        problems.append('av_[0] or av_[1] nonzero at link time')
    for i in range(NAV):
        expected = av_linked + 8 * i
        if words[2 * i + 2] != expected or words[2 * i + 3] != expected:
            problems.append(f'bin {i} is not self-linked at link time')
    return problems


# ----------------------------------------------------------------------------------------------- analytical model
def request2size(n):
    """Padded chunk size for a request of n bytes (A32: ``add r4, r0, #0xb; cmp r4, #0x16; ble 16; bic r4, #7``).
    Requests with bit 31 set are refused by ``cmp r0, #0; blt`` before this is computed (returns None)."""
    if not 0 <= n < U32:
        raise ValueError('request outside 32 bits')
    if n >= 1 << 31:
        return None
    padded = (n + SIZE_SZ + MALLOC_ALIGNMENT - 1) % U32
    signed = padded - U32 if padded & (1 << 31) else padded      # ``ble`` is a signed comparison
    return MINSIZE if signed < MINSIZE + MALLOC_ALIGNMENT - 1 else padded & ~7


def bin_index(size):
    """dlmalloc 2.6.6 ``bin_index`` as compiled (free 0x05013424.., malloc 0x050135c4..)."""
    s = size >> 9
    if s == 0:
        return size >> 3
    if s <= 4:
        return 56 + (size >> 6)
    if s <= 20:
        return 91 + (size >> 9)
    if s <= 84:
        return 110 + (size >> 12)
    if s <= 340:
        return 119 + (size >> 15)
    if s <= 1364:
        return 124 + (size >> 18)
    return 126


def extend_top_size(nb, top_pad, sbrk_base):
    """Bytes the inlined ``malloc_extend_top`` asks sbrk for (0x05013948..0x05013978)."""
    size = nb + top_pad + MINSIZE
    if sbrk_base != U32 - 1:
        size = (size + PAGE - 1) & ~(PAGE - 1)
    return size


def trim_extra(top_size, pad):
    """``malloc_trim`` release amount ((top_size - pad - MINSIZE + pagesz-1) / pagesz - 1) * pagesz; < PAGE: none."""
    extra = ((top_size - pad - MINSIZE + PAGE - 1) // PAGE - 1) * PAGE
    return extra if extra >= PAGE else 0


class Arena:
    """Bounded read-only view of allocator state. ``read(address, n) -> bytes`` (live machine or synthetic)."""

    def __init__(self, read, av, globals_values):
        self.read, self.av = read, av
        self.g = globals_values

    def word(self, address):
        return struct.unpack('<I', self.read(address, 4))[0]

    def chunk(self, address):
        prev_size, size_field = struct.unpack('<II', self.read(address, 8))
        return dict(address=address, prev_size=prev_size, size_field=size_field, size=size_field & ~SIZE_BITS,
                    prev_inuse=bool(size_field & PREV_INUSE), mmapped=bool(size_field & IS_MMAPPED))

    def bin_header(self, i):
        return self.av + 8 * i                              # bin_at(i) == &av_[2i+2] - 8

    def top(self):
        return self.word(self.av + 8)                      # av_[2]


def _finding(kind, **detail):
    return dict(kind=kind, **detail)


def verify(arena, *, max_chunks=200_000, max_bin_steps=200_000):
    """Walk the heap and every bin with explicit bounds. Returns (state, findings); never trusts a size or pointer
    before checking it. ``state`` lists chunks, free-list membership and the top/break relationship."""
    g, findings = arena.g, []
    start, end, brk = g['mem_malloc_start'], g['mem_malloc_end'], g['mem_malloc_brk']
    sbrk_base, sbrked = g['sbrk_base'], g['sbrked_mem']
    state = dict(arena=[start, end], brk=brk, sbrk_base=sbrk_base, sbrked_mem=sbrked, chunks=[], bins={},
                 top=None, initialized=not (start == 0 and end == 0))
    if not state['initialized']:
        return state, findings
    for name, ok in (('arena-reversed', start <= end), ('brk-outside-arena', start <= brk <= end),
                     ('brk-misaligned', brk % MALLOC_ALIGNMENT == 0)):
        if not ok:
            findings.append(_finding(name, start=start, end=end, brk=brk))
    top = arena.top()
    initial_top = arena.bin_header(0)
    state['top'] = top
    if sbrk_base == U32 - 1:
        state['heap_used'] = False
        if top != initial_top:
            findings.append(_finding('top-without-sbrk', top=top))
        if brk != start:
            findings.append(_finding('brk-moved-without-sbrk', brk=brk))
        return state, findings
    state['heap_used'] = True
    if sbrked != brk - sbrk_base:
        findings.append(_finding('sbrked-mem-mismatch', sbrked_mem=sbrked, brk_minus_base=brk - sbrk_base))
    first = sbrk_base + ((-sbrk_base) & 7)
    cursor, previous, steps = first, None, 0
    while cursor != top:
        steps += 1
        if steps > max_chunks:
            findings.append(_finding('heap-walk-bound', at=cursor))
            break
        if not (start <= cursor and cursor + 8 <= brk) or cursor % 8:
            findings.append(_finding('chunk-outside-heap' if cursor % 8 == 0 else 'chunk-misaligned', at=cursor))
            break
        c = arena.chunk(cursor)
        if c['size'] < MINSIZE or c['size'] % 8 or c['mmapped']:
            findings.append(_finding('invalid-chunk-size', at=cursor, size_field=c['size_field']))
            break
        nxt = cursor + c['size']
        if nxt > brk or nxt > top and cursor < top:
            findings.append(_finding('chunk-crosses-top-or-break', at=cursor, end=nxt, top=top, brk=brk))
            break
        state['chunks'].append(c)
        previous, cursor = c, nxt
    chunks = state['chunks']
    # In-use status lives in the following chunk's PREV_INUSE bit (the top chunk's for the last one).
    if cursor == top:
        if not (start <= top and top + 8 <= brk):
            findings.append(_finding('top-outside-heap', top=top))
        else:
            t = arena.chunk(top)
            state['top_chunk'] = dict(address=top, size=t['size'], prev_inuse=t['prev_inuse'], end=top + t['size'])
            if top + t['size'] != brk:
                findings.append(_finding('top-does-not-reach-break', top=top, size=t['size'], brk=brk))
            if t['size'] < MINSIZE:
                findings.append(_finding('top-smaller-than-minsize', size=t['size']))
            followers = chunks[1:] + [t]
            for c, f in zip(chunks, followers):
                c['inuse'] = f['prev_inuse']
                if not c['inuse']:
                    # A free chunk's successor records its size in prev_size, and free chunks never touch.
                    if f['prev_size'] != c['size']:
                        findings.append(_finding('free-chunk-footer-mismatch', at=c['address'],
                                                 size=c['size'], footer=f['prev_size']))
            for a, b in zip(chunks, chunks[1:]):
                if not a['inuse'] and not b['inuse']:
                    findings.append(_finding('adjacent-free-chunks', at=a['address'], next=b['address']))
            if chunks and not chunks[-1]['inuse']:
                findings.append(_finding('free-chunk-before-top', at=chunks[-1]['address']))
            if chunks and not chunks[0]['prev_inuse']:
                findings.append(_finding('first-chunk-prev-inuse-clear', at=chunks[0]['address']))
    # Bins: bounded doubly-linked traversal; every free chunk must be in exactly the bin its size selects
    # (bin 1 holds the last split remainder of any size).
    by_address = {c['address']: c for c in chunks}
    membership = Counter()
    blocks = arena.word(arena.av + 4)
    for i in range(1, NAV):
        header = arena.bin_header(i)
        fd, bk = arena.word(header + 8), arena.word(header + 12)
        members, node, back = [], fd, header
        while node != header:
            if len(members) >= max_bin_steps:
                findings.append(_finding('bin-walk-bound', bin=i))
                break
            if node not in by_address:
                findings.append(_finding('bin-member-not-a-chunk', bin=i, node=node))
                break
            if arena.word(node + 12) != back:
                findings.append(_finding('bin-back-link-mismatch', bin=i, node=node))
            c = by_address[node]
            if c.get('inuse'):
                findings.append(_finding('in-use-chunk-in-bin', bin=i, node=node))
            if i != 1 and bin_index(c['size']) != i:
                findings.append(_finding('chunk-in-wrong-bin', bin=i, node=node, size=c['size'],
                                         expected=bin_index(c['size'])))
            if node in members:
                findings.append(_finding('bin-cycle', bin=i, node=node))
                break
            members.append(node)
            membership[node] += 1
            back, node = node, arena.word(node + 8)
        if node == header and bk != back:
            # The header's bk must name the last member, or the header itself when the bin is empty.
            findings.append(_finding('bin-tail-mismatch' if members else 'empty-bin-back-link-mismatch',
                                     bin=i, bk=bk, last=back))
        if members:
            state['bins'][i] = members
            if i >= 2 and not blocks & (1 << (i // 4)):
                findings.append(_finding('nonempty-bin-without-binblock', bin=i))
    for c in chunks:
        if c.get('inuse') is False and membership[c['address']] != 1:
            findings.append(_finding('free-chunk-bin-membership', at=c['address'], count=membership[c['address']]))
    for node, count in membership.items():
        if count > 1:
            findings.append(_finding('duplicate-bin-membership', node=node, count=count))
    state['binblocks'] = blocks
    state['summary'] = summarize(state)
    return state, findings


def summarize(state):
    chunks = state['chunks']
    live = [c for c in chunks if c.get('inuse')]
    free = [c for c in chunks if c.get('inuse') is False]
    top = state.get('top_chunk')
    return dict(chunks=len(chunks), in_use=len(live), in_use_bytes=sum(c['size'] for c in live),
                free=len(free), free_bytes=sum(c['size'] for c in free),
                top=top and [top['address'], top['end']], brk=state['brk'],
                unreached_arena=[state['brk'], state['arena'][1]])


# ------------------------------------------------------------------------------------------ lifetime bookkeeping
class Lifetimes:
    """Object identities from the observed operation history (independent of the chunk metadata).

    Time is the observer's ``clock``: it advances once at every allocator entry and once at every return, so
    acquisition (the allocating call's return), resizing (an in-place ``realloc``'s return) and release (``free``'s
    entry, or a moving ``realloc``'s return) are ordered even for nested calls. An object keeps every extent it ever
    had in ``versions`` (``size`` and ``chunk_size`` from ``clock`` on); ``size`` is only the current extent and
    never rewrites an earlier one."""

    def __init__(self):
        self.live = {}            # user pointer -> object
        self.objects = []
        self.freed_ranges = []    # (start, end, object id) of released user ranges, most recent last

    @classmethod
    def seed(cls, objects):
        """Rebuild the table from an earlier run's object rows (``uboot_memory.object_row``), live and released, so a
        continuation keeps object identities, extents and the freed ranges used to classify later stores."""
        life = cls()
        for row in sorted(objects, key=lambda o: o['id']):
            obj = dict(row, chunk=row['pointer'] - 8, released_by=row.get('released_by'),
                       released=row.get('released'), reuses=row.get('reuses'),
                       versions=[dict(v) for v in row['versions']])
            if len(life.objects) != obj['id']:
                raise ValueError('object identities are not contiguous')
            life.objects.append(obj)
            if obj['released_by'] is None:
                life.live[obj['pointer']] = obj
            else:
                life.freed_ranges.append((obj['pointer'], obj['pointer'] + max(max(v['size'] for v in obj['versions']),
                                                                            1), obj['id']))
        return life

    @staticmethod
    def _chunk_size(size):
        return request2size(size) if size < 1 << 31 else None

    def allocate(self, pointer, size, event, clock=None):
        obj = dict(id=len(self.objects), pointer=pointer, size=size, chunk=pointer - 8,
                   chunk_size=self._chunk_size(size), allocated_by=event['sequence'],
                   operation=event['operation'], released_by=None, reuses=None, acquired=clock, released=None,
                   versions=[dict(size=size, chunk_size=self._chunk_size(size), clock=clock,
                                  event=event['sequence'])])
        for start, end, oid in reversed(self.freed_ranges):
            if start < pointer + max(size, 1) and pointer < end:
                obj['reuses'] = oid
                break
        if pointer in self.live:
            obj['overlaps_live'] = self.live[pointer]['id']
        self.live[pointer] = obj
        self.objects.append(obj)
        return obj

    def resize(self, obj, size, event, clock=None):
        """An in-place resize: a new version from ``clock``; the earlier extents stay recorded."""
        obj['versions'].append(dict(size=size, chunk_size=self._chunk_size(size), clock=clock,
                                    event=event['sequence']))
        obj['size'], obj['chunk_size'] = size, self._chunk_size(size)
        obj.setdefault('resized_by', []).append(event['sequence'])

    def release(self, pointer, event, clock=None):
        obj = self.live.pop(pointer, None)
        if obj is None:
            return None
        obj['released_by'] = event['sequence']
        obj['released'] = clock
        self.freed_ranges.append((pointer, pointer + max(max(v['size'] for v in obj['versions']), 1), obj['id']))
        return obj


# ----------------------------------------------------------------------------------------------- live observer
OPERATIONS = ('malloc', 'calloc', 'free', 'realloc', 'memalign', 'sbrk', 'malloc_trim', 'mem_malloc_init')
ARGUMENTS = dict(malloc=1, calloc=2, free=1, realloc=2, memalign=2, sbrk=1, malloc_trim=1, mem_malloc_init=2)


class Observer:
    """Allocator operation history through guard-installed hooks (observation only: reads registers and memory)."""

    def __init__(self, runtime, functions, *, arena, slot_sites=None):
        self.rt, self.h = runtime, runtime.h
        self.entry = {runtime.rt(row['linked']): name for name, row in functions.items() if name in OPERATIONS}
        self.ranges = sorted((runtime.rt(row['linked']), runtime.rt(row['code_end'])) for row in functions.values())
        self.arena = arena
        self.events, self.pending = [], {}
        self.sequence = 0
        self.clock = 0            # advances at every allocator entry and every return (see Lifetimes)
        self.stack = []           # outstanding calls, innermost last
        self.lifetimes = Lifetimes()
        self.slot = None
        self.slot_sites = slot_sites
        self.slot_count = 0
        self.result_checks = Counter()

    # hooks -------------------------------------------------------------------------------------------------
    def hooks(self):
        from unicorn import UC_HOOK_BLOCK, UC_HOOK_CODE
        rows = [(UC_HOOK_CODE, self.on_entry, a, a) for a in sorted(self.entry)]
        rows.append((UC_HOOK_BLOCK, self.on_block, 1, 0))
        if self.slot_sites:
            call, ret = self.slot_sites
            rows += [(UC_HOOK_CODE, self.on_slot_call, call, call), (UC_HOOK_CODE, self.on_slot_return, ret, ret)]
        return rows

    def on_slot_call(self, uc, address, size, user):
        self.slot = self.slot_count

    def on_slot_return(self, uc, address, size, user):
        self.slot_count += 1
        self.slot = None

    def on_entry(self, uc, address, size, user):
        h = self.h
        name = self.entry[address]
        args = [h.reg(f'r{i}') for i in range(ARGUMENTS[name])]
        lr, sp = h.reg('lr'), h.reg('sp')
        event = dict(sequence=self.sequence, operation=name, arguments=args, caller=self.rt.linked(lr - 4),
                     return_address=lr, depth=len(self.stack), slot=self.slot, entry_pc=address,
                     linked_pc=self.rt.linked(address), entry_clock=self.clock)
        self.clock += 1
        if self.stack:
            event['parent'] = self.stack[-1]['sequence']
        if name == 'calloc':
            event['requested'] = (args[0] * args[1]) % U32
            if args[0] * args[1] >= U32:
                event['product_overflow'] = args[0] * args[1]
        elif name in ('malloc',):
            event['requested'] = args[0]
        elif name in ('realloc', 'memalign'):
            event['requested'] = args[1]
        if name in ('free', 'realloc') and args[0]:
            event['header_before'] = self._header(args[0] - 8)
        self.sequence += 1
        self.stack.append(event)
        self.pending.setdefault((lr, sp), []).append(event)

    def _header(self, chunk):
        try:
            return list(struct.unpack('<II', bytes(self.h.uc.mem_read(chunk, 8))))
        except Exception:
            return None

    def on_block(self, uc, address, size, user):
        if not self.pending:
            return
        key = (address, self.h.reg('sp'))
        calls = self.pending.pop(key, None)
        if not calls:
            return
        # Every call pending on this (return address, SP) returns now. More than one means tail calls
        # (memalign/realloc ``b malloc``, free ``b malloc_trim``): the callee's return is the caller's return, with
        # the same r0. Innermost first, so lifetimes follow the outer operation's result.
        result = self.h.reg('r0')
        for event in reversed(calls):
            self.stack = [e for e in self.stack if e is not event]
            if len(calls) > 1:
                event['tail_call_chain'] = [e['sequence'] for e in calls]
            event['result'] = result
            event['return_clock'] = self.clock
            self.clock += 1
            self._lifetime(event, result)
            self.events.append(event)

    def _lifetime(self, event, result):
        op, outer = event['operation'], event['depth'] == 0
        lo, hi = self.arena
        done = event['return_clock']
        if op in ('malloc', 'calloc', 'memalign') and outer:
            if result:
                event['result_class'] = 'inside-arena' if lo <= result - 8 and result + event['requested'] <= hi \
                    else 'outside-arena'
                obj = self.lifetimes.allocate(result, event['requested'], event, done)
                event['object'] = obj['id']
                if obj['reuses'] is not None:
                    event['reuses_object'] = obj['reuses']
            else:
                event['result_class'] = 'null'
        elif op == 'free' and outer:
            # Ownership ends when free is entered: from then on the allocator may write the chunk.
            obj = self.lifetimes.release(event['arguments'][0], event, event['entry_clock'])
            event['object'] = obj['id'] if obj else None
            event['release_class'] = 'null-pointer' if not event['arguments'][0] else \
                'released' if obj else 'unknown-pointer'
        elif op == 'realloc' and outer:
            old, size = event['arguments']
            if old == 0:
                event['realloc_class'] = 'null-old-pointer (behaves as malloc)'
            elif result == 0:
                event['realloc_class'] = 'failed (old allocation preserved)'
            elif result == old:
                event['realloc_class'] = 'in-place'
            else:
                event['realloc_class'] = 'moved'
            prior = self.lifetimes.live.get(old)
            if result and old:
                if result == old and prior is not None:
                    self.lifetimes.resize(prior, size, event, done)
                    event['object'] = prior['id']
                else:
                    if prior is not None:
                        # The old data is read until realloc returns (memcpy), so it is released at the return.
                        self.lifetimes.release(old, event, done)
                    event['object'] = self.lifetimes.allocate(result, size, event, done)['id']
            elif result:
                event['object'] = self.lifetimes.allocate(result, size, event, done)['id']

    # summaries -----------------------------------------------------------------------------------------------
    def outer(self):
        return [e for e in self.events if e['depth'] == 0]

    def summary(self):
        ops = Counter(e['operation'] for e in self.events)
        outer = Counter(e['operation'] for e in self.outer())
        return dict(events=len(self.events), operations=dict(sorted(ops.items())),
                    outer_operations=dict(sorted(outer.items())), pending=sum(map(len, self.pending.values())),
                    live_objects=len(self.lifetimes.live), objects=len(self.lifetimes.objects))


# ----------------------------------------------------------------------------------------------- reconciliation
def reconcile(state, lifetimes, *, internal_chunks=()):
    """Compare the decoded heap with the operation history. Every in-use chunk must belong to a live object (or a
    declared internal chunk) and every live object must sit in an in-use chunk at least as large as requested."""
    findings = []
    in_use = {c['address']: c for c in state['chunks'] if c.get('inuse')}
    free = {c['address']: c for c in state['chunks'] if c.get('inuse') is False}
    claimed = set()
    for pointer, obj in sorted(lifetimes.live.items()):
        chunk = pointer - 8
        c = in_use.get(chunk)
        if c is None:
            findings.append(_finding('live-object-not-in-use-chunk', object=obj['id'], pointer=pointer,
                                     free=chunk in free))
            continue
        claimed.add(chunk)
        if c['size'] - SIZE_SZ < obj['size']:
            findings.append(_finding('live-object-larger-than-chunk', object=obj['id'], size=obj['size'],
                                     chunk_size=c['size']))
    unexplained = sorted(set(in_use) - claimed - set(internal_chunks))
    for chunk in unexplained:
        findings.append(_finding('in-use-chunk-without-live-object', chunk=chunk, size=in_use[chunk]['size']))
    return findings


# ----------------------------------------------------------------------------------------------- write ownership
SUMMARY_KEYS = ('detail', 'by_slot', 'bounds')     # ArenaWrites.summary() keys that are not store classes


class ArenaWrites:
    """Classify every CPU store inside the arena against the allocator's own state at store time.

    The complete store extent ``[address, address + size)`` is classified: it is split wherever the class can
    change (a chunk header, a requested-range end, a chunk end, the break, a freed range) and the store's class is
    the single class of its pieces, or ``crossing:<a>+<b>`` when they differ. Classes: ``allocator`` (an allocator
    call is outstanding, including its memset/memcpy), ``user-live`` (inside the requested range of a live object),
    ``user-live-padding`` (beyond the requested size but inside the object's chunk), ``header-live`` (a live chunk's
    8-byte header), ``freed`` (a released object's range that no live object covers), ``unallocated`` (at or above
    the break), ``heap-untracked`` (below the break in no observed object).

    Coverage spans are merged in both directions and re-merged after sorting, so descending or interleaved stores
    keep their coverage."""

    DETAILED = None     # every class except allocator, user-live and unallocated is recorded store by store
    DETAIL_LIMIT = 512  # store-by-store rows kept; further rows are counted in bounds.detail_omitted, never dropped
    SHOWN_SPANS = 24    # human-readable span excerpt per class; coverage itself is complete (by_slot, spans_sha256)
    ORDINARY = ('allocator', 'user-live', 'unallocated')

    def __init__(self, observer, brk_address, read_brk=None):
        self.obs, self.brk_address = observer, brk_address
        self.read_brk = read_brk
        self.counts = Counter()
        self.spans = {}
        self.sites = {}
        self._starts, self._rows = [], {}
        self.detail = []
        self.last_freed = None
        self._seq = None
        self.slot_spans = {}      # (class, runtime slot) -> spans, for classes other than allocator and user-live
        self.detail_omitted = 0

    def _brk(self):
        if self.read_brk is not None:
            return self.read_brk()
        return struct.unpack('<I', bytes(self.obs.h.uc.mem_read(self.brk_address, 4)))[0]

    def refresh(self):
        live = self.obs.lifetimes.live
        self._starts = sorted(p - 8 for p in live)
        self._rows = {p - 8: o for p, o in live.items()}

    def _piece(self, a, brk):
        """(class, exclusive limit up to which that class holds) at address ``a``."""
        i = bisect_right(self._starts, a) - 1
        nxt = self._starts[i + 1] if i + 1 < len(self._starts) else U32
        if i >= 0:
            chunk = self._starts[i]
            obj = self._rows[chunk]
            user_end = obj['pointer'] + max(obj['size'], 1)
            chunk_end = chunk + (obj['chunk_size'] or 0)
            if a < chunk + 8:
                # An in-use chunk lends its prev_size word to the preceding in-use chunk's user range (dlmalloc
                # usable size = chunk size - 4): a store there by the previous object's code is a user store.
                if a < chunk + SIZE_SZ and i > 0:
                    prev = self._rows[self._starts[i - 1]]
                    prev_end = prev['pointer'] + max(prev['size'], 1)
                    if a < prev_end:
                        return 'user-live', min(prev_end, chunk + SIZE_SZ)
                return 'header-live', min(chunk + 8, nxt)
            if a < user_end:
                return 'user-live', min(user_end, nxt)
            if a < chunk_end:
                return 'user-live-padding', min(chunk_end, nxt)
        if a >= brk:
            return 'unallocated', U32
        limit = min(nxt, brk)
        for start, end, oid in reversed(self.obs.lifetimes.freed_ranges):      # complete history (no lookback bound)
            if start <= a < end:
                self.last_freed = oid
                return 'freed', min(end, limit)
            if a < start < limit:
                limit = start
        return 'heap-untracked', limit

    def classify(self, address, size):
        if self.obs.stack:
            return 'allocator'
        if self._seq != self.obs.sequence:
            self.refresh()
            self._seq = self.obs.sequence
        brk = self._brk()
        end, cursor, kinds = address + max(size, 1), address, []
        while cursor < end:
            kind, limit = self._piece(cursor, brk)
            if kind not in kinds:
                kinds.append(kind)
            cursor = max(cursor + 1, min(end, limit))
        return kinds[0] if len(kinds) == 1 else 'crossing:' + '+'.join(kinds)

    @staticmethod
    def add_span(spans, lo, hi):
        if spans and spans[-1][0] <= hi and lo <= spans[-1][1]:
            spans[-1][0], spans[-1][1] = min(spans[-1][0], lo), max(spans[-1][1], hi)
        else:
            spans.append([lo, hi])

    def on_write(self, uc, access, address, size, value, user):
        kind = self.classify(address, size)
        self.counts[kind] += 1
        self.add_span(self.spans.setdefault(kind, []), address, address + size)
        if kind not in ('allocator', 'user-live'):
            self.add_span(self.slot_spans.setdefault((kind, self.obs.slot), []), address, address + size)
        if kind not in self.ORDINARY and len(self.detail) >= self.DETAIL_LIMIT:
            self.detail_omitted += 1
        elif kind not in self.ORDINARY:
            row = dict(kind=kind, address=address, width=size, linked_pc=self.obs.rt.linked(self.obs.h.reg('pc')),
                       slot=self.obs.slot, after_event=self.obs.sequence - 1, clock=self.obs.clock)
            if 'freed' in kind and self.last_freed is not None:
                row['freed_object'] = self.last_freed
                obj = self.obs.lifetimes.objects[self.last_freed]
                row['released_by'] = obj['released_by']
                row['object_range'] = [obj['pointer'], obj['pointer'] + obj['size']]
            self.detail.append(row)
        if kind != 'allocator':
            pc = self.obs.rt.linked(self.obs.h.reg('pc'))
            sites = self.sites.setdefault(kind, Counter())
            if len(sites) < 64 or pc in sites:
                sites[pc] += 1

    @staticmethod
    def merged(spans):
        out = []
        for lo, hi in sorted(spans):
            if out and lo <= out[-1][1]:
                out[-1][1] = max(out[-1][1], hi)
            else:
                out.append([lo, hi])
        return out

    def summary(self):
        """Per-class totals with a bounded human-readable excerpt (``spans``), the complete per-slot coverage that
        the ownership checks consume (``by_slot``, never truncated) and ``bounds``, which states every bounded
        observation explicitly (A5: nothing that a verifier consumes is cut silently)."""
        out = {}
        bounds = dict(detail_limit=self.DETAIL_LIMIT, detail_omitted=self.detail_omitted,
                      shown_spans=self.SHOWN_SPANS, spans_omitted={}, by_slot='complete')
        for kind, spans in sorted(self.spans.items()):
            merged = self.merged(spans)
            out[kind] = dict(stores=self.counts[kind], bytes=sum(b - a for a, b in merged), span_count=len(merged),
                             spans_sha256=hashlib.sha256(repr(merged).encode()).hexdigest(),
                             spans=merged[:self.SHOWN_SPANS],
                             sites=dict(sorted(self.sites.get(kind, Counter()).most_common(12))))
            if len(merged) > self.SHOWN_SPANS:
                bounds['spans_omitted'][kind] = len(merged) - self.SHOWN_SPANS
        out['detail'] = self.detail
        out['by_slot'] = [[kind, slot, self.merged(spans)] for (kind, slot), spans in
                          sorted(self.slot_spans.items(), key=lambda kv: (kv[0][0], -1 if kv[0][1] is None else kv[0][1]))]
        out['bounds'] = bounds
        return out
