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
would accept but that would be unsafe in the modeled memory map.
"""
from dataclasses import dataclass, field
import hashlib
import struct

U32 = 1 << 32
RELATIVE = 23
STRIDE = 8


def sha(data):
    return hashlib.sha256(data).hexdigest()


class SparseMemory:
    """Byte-addressed sparse memory with an explicit unknown-byte policy."""

    def __init__(self):
        self.pages = {}
        self.unknown_reads = []

    def load(self, address, data):
        for offset in range(0, len(data)):
            self._page(address + offset)[(address + offset) & 0xfff] = data[offset]
        return self

    def _page(self, address, create=True):
        key = (address & (U32 - 1)) >> 12
        page = self.pages.get(key)
        if page is None and create:
            page = self.pages[key] = bytearray(0x1000)
            page.extend(b'')  # page contents start as zero; reads track that separately
            self.pages[key] = page
            self.known = getattr(self, 'known', set())
        return page

    def write(self, address, data):
        self.known = getattr(self, 'known', set())
        for index, byte in enumerate(data):
            a = (address + index) % U32
            self._page(a)[a & 0xfff] = byte
            self.known.add(a)

    def read(self, address, size):
        self.known = getattr(self, 'known', set())
        out = bytearray()
        for index in range(size):
            a = (address + index) % U32
            if a not in self.known:
                self.unknown_reads.append(a)
            page = self._page(a, create=False)
            out.append(page[a & 0xfff] if page is not None else 0)
        return bytes(out)

    def word(self, address):
        return struct.unpack('<I', self.read(address, 4))[0]

    def put_word(self, address, value):
        self.write(address, struct.pack('<I', value % U32))


class FastImage:
    """Contiguous known memory for the reference path; falls back to sparse outside it."""

    def __init__(self, start, data):
        self.start, self.data = start, bytearray(data)
        self.extra = SparseMemory()

    def _inside(self, address, size):
        return self.start <= address and address + size <= self.start + len(self.data)

    def read(self, address, size):
        if self._inside(address, size):
            o = address - self.start
            return bytes(self.data[o:o + size])
        return self.extra.read(address, size)

    def write(self, address, data):
        if self._inside(address, len(data)):
            o = address - self.start
            self.data[o:o + len(data)] = data
        else:
            self.extra.write(address, data)

    def word(self, address):
        return struct.unpack('<I', self.read(address, 4))[0]

    def put_word(self, address, value):
        self.write(address, struct.pack('<I', value % U32))


def parse_records(table):
    if len(table) % 8:
        raise ValueError('ELF32 Rel table length is not a multiple of 8')
    return [dict(index=i, r_offset=offset, r_info=info, type=info & 0xff, symbol=info >> 8)
            for i, (offset, info) in enumerate(struct.iter_unpack('<II', table))]


def copy_iterations(base, copy_end):
    """The do-while loop copies once, then repeats while src < copy_end (unsigned)."""
    count, src = 0, base
    while True:
        count += 1
        src = (src + STRIDE) % U32
        if not src < copy_end:
            return count
        if count > U32 // STRIDE:
            raise ValueError('copy loop does not terminate')


def bss_stores(start, end):
    """The clear loop tests before each store: while r0 < r1 store word, advance 4."""
    if start % 4:
        raise ValueError('unaligned BSS start')
    return 0 if start >= end else (end - start + 3) // 4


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


def predict(inputs):
    """Return the expected relocation products using the routine semantics."""
    p = inputs
    delta = (p.destination - p.base) % U32
    result = dict(delta=delta, destination=p.destination, linked_base=p.base)
    if delta == 0:
        result.update(zero_delta=True, iterations=0, transfer=[p.base, p.base], records=[], writes=[],
                      continuation=p.continuation, relocated_sha256=None)
        return result
    iterations = copy_iterations(p.base, p.copy_end)
    transfer = iterations * STRIDE
    span_end = max(p.base + len(p.image), p.destination + transfer, p.rel_end)
    span_start = min(p.base, p.destination)
    memory = bytearray(span_end - span_start)
    known = bytearray(span_end - span_start)

    def put(address, data):
        o = address - span_start
        memory[o:o + len(data)] = data
        known[o:o + len(data)] = b'\x01' * len(data)

    def get(address, size):
        o = address - span_start
        if not 0 <= o and o + size <= len(memory):
            raise ValueError(f'reference access outside modeled span at {address:#x}')
        return bytes(memory[o:o + size]), all(known[o:o + size])

    if p.preexisting is not None:
        put(p.destination, p.preexisting)
    put(p.base, p.image)
    src, dst = p.base, p.destination
    unknown_copy = []
    for _ in range(iterations):
        data, ok = get(src, STRIDE)
        if not ok:
            unknown_copy.append(src)
        put(dst, data)
        src += STRIDE
        dst += STRIDE
    copied, _ = get(p.destination, transfer)
    result.update(zero_delta=False, iterations=iterations, transfer=[p.base, p.base + transfer],
                  nominal_copy=[p.base, p.copy_end], extra_bytes=transfer - (p.copy_end - p.base),
                  destination_interval=[p.destination, p.destination + transfer],
                  copied_sha256=sha(copied), unknown_copy_reads=unknown_copy,
                  source_overwritten=p.destination < p.base + transfer and p.base < p.destination + transfer)
    # Relocation walk reads the live table, which an overlapping copy may have modified.
    records, writes = [], []
    address = p.rel_start
    monitor = (p.destination, p.destination + p.monitor_extent)
    copied_interval = (p.destination, p.destination + transfer)
    while True:
        raw, _ = get(address, 8)
        offset, info = struct.unpack('<II', raw)
        index = (address - p.rel_start) // 8
        row = dict(index=index, record_address=address, r_offset=offset, r_info=info,
                   type=info & 0xff, symbol=info >> 8)
        address += 8
        if info & 0xff == RELATIVE:
            target = (offset + delta) % U32
            row['runtime_patch_address'] = target
            guards = []
            if target % 4:
                guards.append('misaligned-target')
            if not monitor[0] <= target and target + 4 <= monitor[1]:
                guards.append('outside-reserved-monitor')
            elif not copied_interval[0] <= target and target + 4 <= copied_interval[1]:
                guards.append('outside-copied-image')
            if target + 4 > p.capacity:
                guards.append('outside-modeled-ram')
            if row['symbol']:
                guards.append('nonzero-symbol-index')
            row['guards'] = guards
            if 'outside-modeled-ram' in guards or not (span_start <= target and target + 4 <= span_end):
                row['classification'] = 'not-predictable-outside-model'
                records.append(row)
                if not address < p.rel_end:
                    break
                continue
            old, ok = get(target, 4)
            before = struct.unpack('<I', old)[0]
            after = (before + delta) % U32
            put(target, struct.pack('<I', after))
            row.update(original_word=before, expected_word=after, known_input=ok,
                       linked_patch_address=offset,
                       classification='applied' if not guards else 'applied-but-guarded')
            writes.append((target, after))
        else:
            row['classification'] = 'skipped-by-firmware-type'
        records.append(row)
        if not address < p.rel_end:
            break
    relocated, _ = get(p.destination, transfer)
    duplicates = len(writes) - len({a for a, _ in writes})
    result.update(records=records, writes=writes, duplicate_targets=duplicates,
                  relocated_sha256=sha(relocated), relocated=relocated,
                  continuation=(p.continuation + delta) % U32,
                  bss=dict(runtime=[(p.bss_start + delta) % U32, (p.bss_end + delta) % U32],
                           stores=bss_stores((p.bss_start + delta) % U32, (p.bss_end + delta) % U32)))
    after_bss = bytearray(relocated)
    lo, hi = result['bss']['runtime']
    for a in range(lo, min(hi, p.destination + transfer), 1):
        if p.destination <= a:
            after_bss[a - p.destination] = 0
    result['post_bss_sha256'] = sha(bytes(after_bss))
    tables = {}
    patched = {a: v for a, v in writes}
    for name, (start, count) in p.tables.items():
        rows = []
        for i in range(count):
            linked = start + 4 * i
            runtime = (linked + delta) % U32
            word = struct.unpack_from('<I', relocated, runtime - p.destination)[0]
            original = struct.unpack_from('<I', p.image, linked - p.base)[0]
            rows.append(dict(index=i, linked_slot=linked, runtime_slot=runtime, linked_target=original,
                             expected_runtime_target=word, relocated=runtime in patched))
        tables[name] = rows
    result['tables'] = tables
    return result


def summary(prediction):
    """Drop bulky members for evidence."""
    keep = {k: v for k, v in prediction.items() if k not in ('relocated', 'records', 'writes')}
    records = prediction.get('records', [])
    keep['record_count'] = len(records)
    keep['write_count'] = len(prediction.get('writes', []))
    keep['classifications'] = {}
    for row in records:
        keep['classifications'][row['classification']] = keep['classifications'].get(row['classification'], 0) + 1
    keep['write_set_sha256'] = sha(b''.join(struct.pack('<II', a, v) for a, v in prediction.get('writes', [])))
    return keep
