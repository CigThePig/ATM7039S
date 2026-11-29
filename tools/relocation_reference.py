"""Independent reference model of the RG35XX U-Boot relocation routine.

This module never touches the emulator. It consumes verified static inputs
(payload bytes, linked bounds decoded from the routine's literals, the original
ELF32 Rel records and a destination derived from the reservation arithmetic)
and predicts what the original A32 routine must produce:

    ldr r1, =linked_base ; subs r4, r0, r1 ; beq done
    ldr r2, =copy_end
    copy: ldm r1!, {sl, fp} ; stm r0!, {sl, fp} ; cmp r1, r2 ; blo copy
    ldr r2, =rel_start ; ldr r3, =rel_end
    fix:  ldm r2!, {r0, r1} ; and r1, r1, #0xff ; cmp r1, #23 ; bne next
          add r0, r0, r4 ; ldr r1, [r0] ; add r1, r1, r4 ; str r1, [r0]
    next: cmp r2, r3 ; blo fix
    done: bx lr

The model follows those semantics exactly, including the do-while shape of
both loops, unsigned comparisons, 32-bit wrapping, the order of reads and
writes within each iteration and the use of the live (possibly overwritten)
record table. Separate research guards classify records the original routine
would accept but that would be unsafe in the modeled memory map; a guard never
changes what the original routine is predicted to do.

Memory is a sparse, page-granular model with an explicit known/unknown map
(``SparseMemory``). Host resources are bounded before allocation: the transfer
and the record walk are counted in closed form and rejected with
``NotPredictable`` when they exceed the research bounds below, instead of
allocating a contiguous host buffer spanning the source and destination.
Format history: format 1 (revision 7e53319) used a contiguous span with a
mis-grouped bounds test; format 2 is this module. See
reports/uboot-relocation-corrective-review.md.
"""
from dataclasses import dataclass, field
import hashlib
import struct

from intervals import U32, IntervalError, check_interval, covers, wrap32, wraps32

FORMAT = 2
RELATIVE = 23
STRIDE = 8
PAGE = 0x1000
MAX_TRANSFER = 64 << 20        # research bound on the monitor copy (the reference copies are < 1 MiB)
MAX_RECORDS = 1 << 20          # research bound on the relocation walk
MAX_PAGES = 1 << 16            # 256 MiB of touched model pages


def sha(data):
    return hashlib.sha256(data).hexdigest()


class NotPredictable(ValueError):
    """The original routine's behaviour is outside what the reference can model within its bounds."""

    def __init__(self, classification, message):
        super().__init__(message)
        self.classification = classification


class SparseMemory:
    """Byte-addressed 32-bit memory with an explicit known/unknown map.

    Bytes become known when loaded or written with known data. Reads return
    ``(bytes, all_known)``; an unknown byte reads as zero *and* is reported as
    unknown, never silently treated as a zero the firmware stored. Addresses
    are 32-bit: an access whose interval crosses 2**32 raises ``IntervalError``
    (the caller decides how the original instruction would behave there).
    """

    def __init__(self, max_pages=MAX_PAGES):
        self.pages, self.known = {}, {}
        self.max_pages = max_pages
        self.unknown_reads = 0

    def _check(self, address, size):
        if size < 0 or address < 0 or wraps32(address, size):
            raise IntervalError(f'access [{address:#x}, {address + size:#x}) leaves the 32-bit address space')

    def _page(self, key):
        page = self.pages.get(key)
        if page is None:
            if len(self.pages) >= self.max_pages:
                raise NotPredictable('host-resource-bound', 'reference memory page bound exceeded')
            page = self.pages[key] = bytearray(PAGE)
            self.known[key] = bytearray(PAGE)
        return page, self.known[key]

    def write(self, address, data, known=True):
        self._check(address, len(data))
        mark = (b'\x01' if known else b'\x00')
        offset = 0
        while offset < len(data):
            a = address + offset
            key, o = a >> 12, a & (PAGE - 1)
            n = min(PAGE - o, len(data) - offset)
            page, kmap = self._page(key)
            page[o:o + n] = data[offset:offset + n]
            kmap[o:o + n] = mark * n
            offset += n

    load = write

    def read(self, address, size):
        self._check(address, size)
        out, all_known, offset = bytearray(), True, 0
        while offset < size:
            a = address + offset
            key, o = a >> 12, a & (PAGE - 1)
            n = min(PAGE - o, size - offset)
            page = self.pages.get(key)
            if page is None:
                out += bytes(n)
                all_known = False
            else:
                out += page[o:o + n]
                if all_known and self.known[key].count(0, o, o + n):
                    all_known = False
            offset += n
        if not all_known:
            self.unknown_reads += 1
        return bytes(out), all_known

    def is_known(self, address, size):
        return self.read(address, size)[1]


def parse_records(table):
    if len(table) % 8:
        raise ValueError('ELF32 Rel table length is not a multiple of 8')
    return [dict(index=i, r_offset=offset, r_info=info, type=info & 0xff, symbol=info >> 8)
            for i, (offset, info) in enumerate(struct.iter_unpack('<II', table))]


def loop_count(start, bound, stride):
    """Iterations of ``do { ...; p += stride } while (p < bound)`` with 32-bit unsigned p, in closed form.

    Raises ``NotPredictable('non-terminating-loop')`` when p would wrap through 2**32 before reaching the
    bound, which makes the original loop run indefinitely.
    """
    check_interval(start, start, what='loop start')
    check_interval(bound, bound, what='loop bound')
    first = start + stride
    if first >= U32:                       # the first increment wraps
        first -= U32
        if first >= bound:
            return 1
        start, first = first - stride, first
    if first >= bound:
        return 1
    count = 1 + -(-(bound - first) // stride)
    if start + stride * count >= U32:
        raise NotPredictable('non-terminating-loop', 'loop pointer wraps through 2**32 before the bound')
    return count


def copy_iterations(base, copy_end):
    """The do-while loop copies once, then repeats while src < copy_end (unsigned)."""
    return loop_count(base, copy_end, STRIDE)


def bss_stores(start, end):
    """The clear loop tests before each store: while r0 < r1 store word, advance 4."""
    if start % 4:
        raise ValueError('unaligned BSS start')
    if start >= end:
        return 0
    count = -(-(end - start) // 4)
    if start + 4 * count >= U32:
        raise NotPredictable('non-terminating-loop', 'BSS pointer wraps through 2**32 before the bound')
    return count


@dataclass
class Inputs:
    base: int                 # linked base literal (relocate+0x4c)
    copy_end: int             # copy bound literal
    rel_start: int
    rel_end: int
    bss_start: int
    bss_end: int
    destination: int          # r0 at entry, derived independently
    image: bytes              # linked bytes starting at base (payload), long enough for the transfer
    continuation: int         # linked return address formed by the CRT (crt + 0x58)
    capacity: int             # modeled RAM bytes from address 0
    monitor_extent: int       # bss_end - base, as reserved
    tables: dict = field(default_factory=dict)   # name -> (linked start, count)
    preexisting: bytes | None = None  # destination bytes before the copy if known (else unknown)


def validate(p):
    """Reject inputs that are not 32-bit values or that would need unbounded host work, before allocating."""
    for name in ('base', 'copy_end', 'rel_start', 'rel_end', 'bss_start', 'bss_end', 'destination', 'continuation'):
        value = getattr(p, name)
        if not isinstance(value, int) or not 0 <= value < U32:
            raise IntervalError(f'{name} {value!r} is not a 32-bit address')
    if not 0 <= p.capacity <= U32 or not 0 <= p.monitor_extent <= U32:
        raise IntervalError('capacity or monitor extent outside the 32-bit address space')
    if wraps32(p.base, len(p.image)):
        raise IntervalError('linked image crosses the top of the address space')
    if len(p.image) > MAX_TRANSFER + (MAX_RECORDS * 8):
        raise NotPredictable('host-resource-bound', 'linked image larger than the research bound')


def predict(inputs):
    """Return the expected relocation products using the routine semantics."""
    p = inputs
    validate(p)
    delta = wrap32(p.destination - p.base)
    result = dict(format=FORMAT, delta=delta, destination=p.destination, linked_base=p.base)
    if delta == 0:
        result.update(zero_delta=True, iterations=0, transfer=[p.base, p.base], records=[], writes=[],
                      continuation=p.continuation, relocated_sha256=None)
        return result
    iterations = copy_iterations(p.base, p.copy_end)
    transfer = iterations * STRIDE
    if transfer > MAX_TRANSFER:
        raise NotPredictable('host-resource-bound', f'transfer of {transfer:#x} bytes exceeds the research bound')
    if wraps32(p.destination, transfer) or wraps32(p.base, transfer):
        raise NotPredictable('address-space-wrap', 'monitor copy crosses the top of the 32-bit address space')
    walk = loop_count(p.rel_start, p.rel_end, STRIDE)
    if walk > MAX_RECORDS:
        raise NotPredictable('host-resource-bound', f'relocation walk of {walk} records exceeds the research bound')
    memory = SparseMemory()
    if p.preexisting is not None:
        memory.write(p.destination, p.preexisting)
    memory.load(p.base, p.image)
    src, dst = p.base, p.destination
    unknown_copy = []
    for _ in range(iterations):
        data, ok = memory.read(src, STRIDE)
        if not ok:
            unknown_copy.append(src)
        memory.write(dst, data, known=ok)
        src += STRIDE
        dst += STRIDE
    copied, _ = memory.read(p.destination, transfer)
    copy_len = p.copy_end - p.base if p.copy_end >= p.base else 0
    result.update(zero_delta=False, iterations=iterations, transfer=[p.base, p.base + transfer],
                  nominal_copy=[p.base, p.copy_end], extra_bytes=transfer - (p.copy_end - p.base),
                  destination_interval=[p.destination, p.destination + transfer],
                  copied_sha256=sha(copied), unknown_copy_reads=unknown_copy,
                  source_overwritten=p.destination < p.base + transfer and p.base < p.destination + transfer)
    # Relocation walk reads the live table, which an overlapping copy may have modified.
    records, writes, unpredictable = [], [], []
    monitor = (p.destination, p.destination + p.monitor_extent)
    initialized = (p.destination, p.destination + copy_len)
    address = p.rel_start
    for index in range(walk):
        if wraps32(address, 8):
            raise NotPredictable('address-space-wrap', 'relocation record crosses the top of the address space')
        raw, record_known = memory.read(address, 8)
        offset, info = struct.unpack('<II', raw)
        row = dict(index=index, record_address=address, r_offset=offset, r_info=info,
                   type=info & 0xff, symbol=info >> 8)
        if not record_known:
            row['record_known'] = False
        address += 8
        if info & 0xff != RELATIVE:
            row['classification'] = 'skipped-by-firmware-type'
            records.append(row)
            continue
        target = wrap32(offset + delta)
        row['runtime_patch_address'] = target
        guards = []
        if target % 4:
            guards.append('misaligned-target')
        if not covers(*monitor, target, 4):
            guards.append('outside-reserved-monitor')
        elif not covers(*initialized, target, 4):
            guards.append('outside-copied-image')
        if wraps32(target, 4):
            guards.append('crosses-32-bit-boundary')
        if not covers(0, p.capacity, target, 4):
            guards.append('outside-modeled-ram')
        if row['symbol']:
            guards.append('nonzero-symbol-index')
        row['guards'] = guards
        row['target_region'] = ('initialized-image' if covers(*initialized, target, 4) else
                                'runtime-bss' if covers(*monitor, target, 4) else 'outside-monitor')
        if 'outside-modeled-ram' in guards:
            # The original ldr/str would access memory the model does not back: no value is manufactured.
            row['classification'] = 'not-predictable-outside-model'
            records.append(row)
            continue
        old, ok = memory.read(target, 4)
        before = struct.unpack('<I', old)[0]
        after = wrap32(before + delta)
        row.update(linked_patch_address=offset, known_input=ok)
        if not ok:
            # The firmware stores (unknown + delta); the byte contents stay unknown.
            memory.write(target, struct.pack('<I', after), known=False)
            row.update(original_word=None, expected_word=None, classification='applied-unknown-input')
            unpredictable.append(target)
        else:
            memory.write(target, struct.pack('<I', after))
            row.update(original_word=before, expected_word=after,
                       classification='applied' if not guards else 'applied-but-guarded')
            writes.append((target, after))
        records.append(row)
    relocated, _ = memory.read(p.destination, transfer)
    duplicates = len(writes) - len({a for a, _ in writes})
    bss_lo, bss_hi = wrap32(p.bss_start + delta), wrap32(p.bss_end + delta)
    result.update(records=records, writes=writes, unpredictable_writes=unpredictable, duplicate_targets=duplicates,
                  relocated_sha256=sha(relocated), relocated=relocated,
                  continuation=wrap32(p.continuation + delta),
                  bss=dict(runtime=[bss_lo, bss_hi], stores=bss_stores(bss_lo, bss_hi)))
    after_bss = bytearray(relocated)
    lo = max(bss_lo, p.destination) - p.destination
    hi = min(bss_hi, p.destination + transfer) - p.destination
    if lo < hi:
        after_bss[lo:hi] = bytes(hi - lo)
    result['post_bss_sha256'] = sha(bytes(after_bss))
    tables = {}
    patched = {a for a, _ in writes}
    for name, (start, count) in p.tables.items():
        rows = []
        for i in range(count):
            linked = start + 4 * i
            runtime = wrap32(linked + delta)
            if not (covers(p.destination, p.destination + transfer, runtime, 4) and
                    covers(p.base, p.base + len(p.image), linked, 4)):
                raise IntervalError(f'table {name} entry {i} lies outside the copied image')
            word = struct.unpack_from('<I', relocated, runtime - p.destination)[0]
            original = struct.unpack_from('<I', p.image, linked - p.base)[0]
            rows.append(dict(index=i, linked_slot=linked, runtime_slot=runtime, linked_target=original,
                             expected_runtime_target=word, relocated=runtime in patched))
        tables[name] = rows
    result['tables'] = tables
    return result


def summary(prediction):
    """Drop bulky members for evidence."""
    keep = {k: v for k, v in prediction.items() if k not in ('relocated', 'records', 'writes', 'unpredictable_writes')}
    records = prediction.get('records', [])
    keep['record_count'] = len(records)
    keep['write_count'] = len(prediction.get('writes', []))
    keep['unpredictable_write_count'] = len(prediction.get('unpredictable_writes', []))
    keep['classifications'] = {}
    for row in records:
        keep['classifications'][row['classification']] = keep['classifications'].get(row['classification'], 0) + 1
    keep['write_set_sha256'] = sha(b''.join(struct.pack('<II', a, v) for a, v in prediction.get('writes', [])))
    return keep
