#!/usr/bin/env python3
"""Logical memory block (LMB) reconstruction for the RG35XX U-Boot payloads (Part 4).

``discover(ub)`` locates the LMB routines from instruction structure: ``lmb_init`` is the only function that stores
the documented initial table (cnt 1, size 0, region[0] {0, 0} for both region tables, the second at +0x50) and
returns; ``lmb_add``, ``lmb_free`` and ``lmb_reserve`` follow it and enter the shared static ``lmb_add_region``;
``lmb_alloc_base`` is the caller of ``__lmb_alloc_base`` that reports failure through printf, and ``lmb_alloc`` is the
``mov r3, #0`` tail into it. The result is cross-checked against the PR #9 static landmarks.

``Model`` is an analytical interpretation of the pinned ``lib/lmb.c`` (u-boot_s500 at 0a557e37) with 32-bit
arithmetic. It is a verifier: ``uboot_memory.lmb_experiments`` executes the original routines on firmware-allocated
LMB storage and compares the bytes with the model, reporting any difference instead of adjusting the model.
"""
import struct

import boot_chain as boot

U32 = 1 << 32
MAX_LMB_REGIONS = 8
REGION_SLOTS = MAX_LMB_REGIONS + 1          # struct lmb_property region[MAX_LMB_REGIONS + 1]
REGION_SIZE = 8 + 8 * REGION_SLOTS          # cnt, size, region[]: 0x50
LMB_SIZE = 2 * REGION_SIZE                  # memory at +0, reserved at +0x50: 0xa0
LAYOUT = dict(memory=0, reserved=REGION_SIZE, cnt=0, size=4, region=8, entry=8, slots=REGION_SLOTS, total=LMB_SIZE,
              phys_addr_t=4, phys_size_t=4)
INIT_SEQUENCE = ['mov r3, #0', 'mov r2, #1', 'str r3, [r0, #8]', 'str r3, [r0, #0xc]', 'stm r0, {r2, r3}',
                 'str r3, [r0, #0x58]', 'str r3, [r0, #0x5c]', 'str r2, [r0, #0x50]', 'str r3, [r0, #0x54]', 'bx lr']


class DiscoveryError(ValueError):
    pass


def _text(i):
    return f'{i.mnemonic} {i.op_str}'


def discover(ub, landmarks=None):
    hits = []
    n = len(INIT_SEQUENCE)
    for o in range(0, len(ub.data) - 4 * n, 4):
        if struct.unpack_from('<I', ub.data, o)[0] != 0xe3a03000:            # mov r3, #0
            continue
        body = boot.disasm(ub, ub.base + o, n)
        if [_text(i) for i in body] == INIT_SEQUENCE:
            hits.append(ub.base + o)
    if len(hits) != 1:
        raise DiscoveryError(f'{len(hits)} lmb_init candidates')
    init, = hits
    add, = boot.disasm(ub, init + 0x28, 1)
    if add.mnemonic != 'b':
        raise DiscoveryError('lmb_add does not follow lmb_init')
    add_region = int(add.op_str[1:], 16)
    free = init + 0x2c
    reserve = None
    for a in range(free, free + 0x200, 4):
        pair = boot.disasm(ub, a, 2)
        if [_text(i) for i in pair] == ['add r0, r0, #0x50', f'b #{add_region:#x}'] and a > free:
            reserve = a
            break
    if reserve is None:
        raise DiscoveryError('lmb_reserve not found')
    alloc_low = reserve + 8
    if not boot.is_push_lr(boot.disasm(ub, alloc_low, 1)[0]):
        raise DiscoveryError('__lmb_alloc_base does not follow lmb_reserve')
    callers = [boot.function_start(ub, s) for s in boot.direct_callers(ub, alloc_low)]
    alloc_base = alloc = None
    for c in sorted(set(callers)):
        for a in range(c + 4, c + 0x60, 4):
            pair = boot.disasm(ub, a, 2)
            if [_text(i) for i in pair] == ['mov r3, #0', f'b #{c:#x}']:
                alloc_base, alloc = c, a
    if alloc_base is None:
        raise DiscoveryError('lmb_alloc_base / lmb_alloc not found')
    weak = alloc + 8
    found = dict(lmb_init=init, lmb_add=init + 0x28, lmb_add_region=add_region, lmb_free=free, lmb_reserve=reserve,
                 __lmb_alloc_base=alloc_low, lmb_alloc_base=alloc_base, lmb_alloc=alloc)
    if _text(boot.disasm(ub, weak, 1)[0]) == 'bx lr':
        found['board_lmb_reserve_weak_default'] = weak
    mismatches = []
    if landmarks:
        for ours, theirs in (('lmb_reserve', 'lmb_reserve'), ('lmb_init', 'bootm_lmb_init'), ('lmb_add', 'bootm_lmb_add')):
            if landmarks.get(theirs) is not None and landmarks[theirs] != found[ours]:
                mismatches.append(dict(function=ours, discovered=found[ours], landmark=landmarks[theirs]))
        if landmarks.get('board_lmb_reserve') is not None and found.get('board_lmb_reserve_weak_default') is not None \
                and landmarks['board_lmb_reserve'] != found['board_lmb_reserve_weak_default']:
            mismatches.append(dict(function='board_lmb_reserve', discovered=found['board_lmb_reserve_weak_default'],
                                   landmark=landmarks['board_lmb_reserve']))
    return dict(functions=found, landmark_mismatches=mismatches,
                fingerprints={k: _fingerprint(ub, v) for k, v in found.items()},
                not_identified=dict(lmb_is_reserved='no function with the reserved-table range test was located; '
                                                    'it may be unlinked (no direct caller in the examined paths)'))


def _fingerprint(ub, start, count=24):
    import hashlib
    import re
    rows = []
    for i in boot.disasm(ub, start, count):
        t = _text(i)
        if i.mnemonic.startswith('b') and i.op_str.startswith('#'):
            t = i.mnemonic + f' rel{int(i.op_str[1:], 16) - start:+#x}'
        rows.append(re.sub(r'\[pc, #[^\]]+\]', '[pc, LIT]', t))
    return hashlib.sha256('\n'.join(rows).encode()).hexdigest()


# ------------------------------------------------------------------------------------------------- analytical model
def w(v):
    return v % U32


class Region:
    def __init__(self):
        self.cnt, self.size = 1, 0
        self.region = [[0, 0] for _ in range(REGION_SLOTS)]


class Model:
    """``lib/lmb.c`` with 32-bit ``phys_addr_t``/``phys_size_t`` (both 4 bytes in this build). Signed results
    (``long``) are returned as Python ints; ``__lmb_alloc_base`` returns an address or 0."""

    def __init__(self):
        self.memory, self.reserved = Region(), Region()

    # helpers exactly as in the source
    @staticmethod
    def _adjacent(b1, s1, b2, s2):
        if b2 == w(b1 + s1):
            return 1
        if b1 == w(b2 + s2):
            return -1
        return 0

    @staticmethod
    def _overlap(b1, s1, b2, s2):
        return b1 < w(b2 + s2) and b2 < w(b1 + s1)

    def _remove(self, rgn, r):
        for i in range(r, rgn.cnt - 1):
            rgn.region[i] = list(rgn.region[i + 1])
        rgn.cnt -= 1

    def add_region(self, rgn, base, size):
        base, size = w(base), w(size)
        if rgn.cnt == 1 and rgn.region[0][1] == 0:
            rgn.region[0] = [base, size]
            return 0
        coalesced = 0
        i = 0
        while i < rgn.cnt:
            rb, rs = rgn.region[i]
            if rb == base and rs == size:
                return 0
            adj = self._adjacent(base, size, rb, rs)
            if adj > 0:
                rgn.region[i] = [w(rb - size), w(rs + size)]
                coalesced += 1
                break
            if adj < 0:
                rgn.region[i][1] = w(rs + size)
                coalesced += 1
                break
            i += 1
        if i < rgn.cnt - 1 and self._adjacent(*rgn.region[i], *rgn.region[i + 1]):
            # lmb_coalesce_regions(i, i + 1): region[i].size += region[i+1].size; remove i + 1
            rgn.region[i][1] = w(rgn.region[i][1] + rgn.region[i + 1][1])
            self._remove(rgn, i + 1)
            coalesced += 1
        if coalesced:
            return coalesced
        if rgn.cnt >= MAX_LMB_REGIONS:
            return -1
        i = rgn.cnt - 1
        while i >= 0:
            if base < rgn.region[i][0]:
                rgn.region[i + 1] = list(rgn.region[i])
            else:
                rgn.region[i + 1] = [base, size]
                break
            i -= 1
        if base < rgn.region[0][0]:
            rgn.region[0] = [base, size]
        rgn.cnt += 1
        return 0

    def add(self, base, size):
        return self.add_region(self.memory, base, size)

    def reserve(self, base, size):
        return self.add_region(self.reserved, base, size)

    def free(self, base, size):
        rgn = self.reserved
        base, size = w(base), w(size)
        end = w(base + size)
        begin = rend = 0
        i = 0
        while i < rgn.cnt:
            begin = rgn.region[i][0]
            rend = w(begin + rgn.region[i][1])
            if begin <= base and end <= rend:
                break
            i += 1
        if i == rgn.cnt:
            return -1
        if begin == base and rend == end:
            self._remove(rgn, i)
            return 0
        if begin == base:
            rgn.region[i] = [end, w(rgn.region[i][1] - size)]
            return 0
        if rend == end:
            rgn.region[i][1] = w(rgn.region[i][1] - size)
            return 0
        rgn.region[i][1] = w(base - rgn.region[i][0])
        return self.add_region(rgn, end, w(rend - end))

    def alloc_base(self, size, align, max_addr):
        size, align, max_addr = w(size), w(align), w(max_addr)

        def down(a, s):
            return a & w(~w(s - 1))
        for i in range(self.memory.cnt - 1, -1, -1):
            lbase, lsize = self.memory.region[i]
            if lsize < size:
                continue
            if max_addr == 0:
                base = down(w(lbase + lsize - size), align)
            elif lbase < max_addr:
                base = w(lbase + lsize)
                if base < lbase:
                    base = U32 - 1
                base = min(base, max_addr)
                base = down(w(base - size), align)
            else:
                continue
            while base and lbase <= base:
                j = next((k for k in range(self.reserved.cnt)
                          if self._overlap(base, size, *self.reserved.region[k])), -1)
                if j < 0:
                    if self.add_region(self.reserved, base, w((size + align - 1) & w(~w(align - 1)))) < 0:
                        return 0
                    return base
                res_base = self.reserved.region[j][0]
                if res_base < size:
                    break
                base = down(w(res_base - size), align)
        return 0

    def alloc(self, size, align):
        return self.alloc_base(size, align, 0)

    # serialization matching the compiled struct layout
    def to_bytes(self):
        out = b''
        for rgn in (self.memory, self.reserved):
            out += struct.pack('<II', rgn.cnt, rgn.size)
            out += b''.join(struct.pack('<II', *r) for r in rgn.region)
        return out

    @classmethod
    def from_bytes(cls, data):
        m = cls()
        for k, rgn in enumerate((m.memory, m.reserved)):
            o = k * REGION_SIZE
            rgn.cnt, rgn.size = struct.unpack_from('<II', data, o)
            rgn.region = [list(struct.unpack_from('<II', data, o + 8 + 8 * j)) for j in range(REGION_SLOTS)]
        return m


def decode(data):
    """Readable LMB table (only the first ``cnt`` entries are meaningful; counts are bounded by the slot array)."""
    out = {}
    for k, name in enumerate(('memory', 'reserved')):
        o = k * REGION_SIZE
        cnt, size = struct.unpack_from('<II', data, o)
        rows = [list(struct.unpack_from('<II', data, o + 8 + 8 * j)) for j in range(min(cnt, REGION_SLOTS))]
        out[name] = dict(cnt=cnt, size=size, regions=rows, cnt_exceeds_slots=cnt > REGION_SLOTS)
    return out
