"""Firmware-free tests of the analytical allocator model, and firmware-backed checks of the static discovery."""
import json
import os
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import uboot_allocator as alloc  # noqa: E402

FW = os.environ.get('ATM_FIRMWARE_DIR')
AV = 0x1000
HEAP = 0x10000


class Memory:
    def __init__(self):
        self.bytes = bytearray(0x40000)

    def read(self, address, n):
        if address < 0 or address + n > len(self.bytes):
            raise IndexError('outside synthetic memory')
        return bytes(self.bytes[address:address + n])

    def put(self, address, *words):
        for i, w in enumerate(words):
            struct.pack_into('<I', self.bytes, address + 4 * i, w & 0xffffffff)

    def word(self, address):
        return struct.unpack_from('<I', self.bytes, address)[0]


def bin_hdr(i):
    return AV + 8 * i


def synthetic_heap():
    """A: in-use 0x20; B: free 0x30 in its small bin; C: in-use 0x18; top 0x1000 reaching brk."""
    m = Memory()
    for i in range(alloc.NAV):                            # IAV: every bin self-linked
        m.put(bin_hdr(i) + 8, bin_hdr(i), bin_hdr(i))
    a, b, c, top = HEAP, HEAP + 0x20, HEAP + 0x50, HEAP + 0x68
    m.put(a, 0, 0x20 | 1)
    m.put(b, 0, 0x30 | 1)
    hb = bin_hdr(alloc.bin_index(0x30))
    m.put(b + 8, hb, hb)                                  # fd, bk
    m.put(hb + 8, b, b)
    m.put(c, 0x30, 0x18)                                  # B free: C.prev_size = 0x30, PREV_INUSE clear
    m.put(top, 0, 0x1000 | 1)
    m.put(AV + 8, top)                                    # av_[2] = top
    m.put(AV + 4, 1 << (alloc.bin_index(0x30) // 4))      # binblocks
    brk = top + 0x1000
    g = dict(mem_malloc_start=HEAP, mem_malloc_end=HEAP + 0x20000, mem_malloc_brk=brk, sbrk_base=HEAP,
             sbrked_mem=brk - HEAP, trim_threshold=0x20000, top_pad=0, max_sbrked_mem=0, max_total_mem=0)
    return m, g, dict(a=a, b=b, c=c, top=top, brk=brk, bin=hb)


def check(m, g):
    return alloc.verify(alloc.Arena(m.read, AV, g))


def kinds(findings):
    return {f['kind'] for f in findings}


class Arithmetic(unittest.TestCase):
    def test_request2size_matches_the_compiled_sequence(self):
        for n, size in ((0, 16), (1, 16), (12, 16), (13, 24), (20, 24), (21, 32), (328, 336), (0x7ffffff4, 0x7ffffff8)):
            self.assertEqual(alloc.request2size(n), size, n)
        for n in (0x7ffffff5, 0x7ffffffc, 0x7fffffff):     # padded word is negative as signed: ble selects MINSIZE
            self.assertEqual(alloc.request2size(n), alloc.MINSIZE, hex(n))
        self.assertIsNone(alloc.request2size(0x80000000))  # cmp r0, #0; blt: refused before rounding
        with self.assertRaises(ValueError):
            alloc.request2size(1 << 32)

    def test_bin_index_boundaries(self):
        for size, index in ((16, 2), (0x1f8, 63), (0x200, 64), (0x9f8, 95), (0xa00, 96), (0x2800, 111),
                            (0xa800, 120), (0x2a000, 124), (0x40000, 125), (0xaa800, 126), (0x2a8000, 126)):
            self.assertEqual(alloc.bin_index(size), index, hex(size))

    def test_extend_and_trim_arithmetic(self):
        self.assertEqual(alloc.extend_top_size(0x20, 0, 0xffffffff), 0x30)        # first extension: no rounding
        self.assertEqual(alloc.extend_top_size(0x20, 0, 0x1000), 0x1000)
        self.assertEqual(alloc.extend_top_size(0x1000, 0, 0x1000), 0x2000)
        self.assertEqual(alloc.trim_extra(0x100f, 0), 0)
        self.assertEqual(alloc.trim_extra(0x1fff, 0), 0x1000)
        self.assertEqual(alloc.trim_extra(0x2010, 0), 0x1000)
        self.assertEqual(alloc.trim_extra(0x40000, 0), 0x3f000)


class Verify(unittest.TestCase):
    def test_consistent_heap_has_no_findings(self):
        m, g, k = synthetic_heap()
        state, findings = check(m, g)
        self.assertEqual(findings, [])
        self.assertEqual([c['inuse'] for c in state['chunks']], [True, False, True])
        self.assertEqual(state['bins'], {alloc.bin_index(0x30): [k['b']]})
        self.assertEqual(state['top_chunk']['end'], k['brk'])
        self.assertEqual(state['summary']['free_bytes'], 0x30)

    def test_uninitialised_and_unused_allocator(self):
        m, g, _ = synthetic_heap()
        state, findings = check(m, dict(g, mem_malloc_start=0, mem_malloc_end=0))
        self.assertFalse(state['initialized'])
        m2 = Memory()
        m2.put(AV + 8, bin_hdr(0))
        state, findings = check(m2, dict(g, sbrk_base=0xffffffff, mem_malloc_brk=HEAP))
        self.assertEqual((state['heap_used'], findings), (False, []))
        state, findings = check(m2, dict(g, sbrk_base=0xffffffff, mem_malloc_brk=HEAP + 8))
        self.assertIn('brk-moved-without-sbrk', kinds(findings))

    def mutate(self, fn):
        m, g, k = synthetic_heap()
        g = fn(m, g, k) or g
        return kinds(check(m, g)[1])

    def test_negative_controls_are_detected(self):
        cases = {
            'invalid-chunk-size': lambda m, g, k: m.put(k['a'] + 4, 0x21 | 6),
            'free-chunk-footer-mismatch': lambda m, g, k: m.put(k['c'], 0x28),
            'bin-back-link-mismatch': lambda m, g, k: m.put(k['b'] + 12, 0x1234),
            'bin-member-not-a-chunk': lambda m, g, k: m.put(k['bin'] + 8, k['b'] + 8),
            'top-does-not-reach-break': lambda m, g, k: dict(g, mem_malloc_brk=k['brk'] + 8, sbrked_mem=k['brk'] + 8 - HEAP),
            'sbrked-mem-mismatch': lambda m, g, k: dict(g, sbrked_mem=1),
            'brk-outside-arena': lambda m, g, k: dict(g, mem_malloc_end=k['brk'] - 8),
            'chunk-crosses-top-or-break': lambda m, g, k: m.put(k['c'] + 4, 0x2000),
            'nonempty-bin-without-binblock': lambda m, g, k: m.put(AV + 4, 0),
            # an empty bin whose fd still names its header but whose bk is corrupted (review finding)
            'empty-bin-back-link-mismatch': lambda m, g, k: m.put(bin_hdr(10) + 12, 0xfffffff8),
            'bin-tail-mismatch': lambda m, g, k: m.put(k['bin'] + 12, k['bin']),
        }
        for expected, fn in cases.items():
            self.assertIn(expected, self.mutate(fn), expected)

    def test_in_use_chunk_in_a_bin_and_duplicate_membership(self):
        def fn(m, g, k):                       # A linked into a bin while in use (double free-like state)
            hb = bin_hdr(alloc.bin_index(0x20))
            m.put(k['a'] + 8, hb, hb)
            m.put(hb + 8, k['a'], k['a'])
            m.put(AV + 4, m.word(AV + 4) | 1 << (alloc.bin_index(0x20) // 4))
        self.assertIn('in-use-chunk-in-bin', self.mutate(fn))

        def dup(m, g, k):                      # B in its bin and also in bin 1 (last remainder)
            m.put(bin_hdr(1) + 8, k['b'], k['b'])
        found = self.mutate(dup)
        self.assertIn('duplicate-bin-membership', found)

    def test_bin_cycle_and_walk_bounds_terminate(self):
        def cyc(m, g, k):
            m.put(k['b'] + 8, k['b'])          # fd points to itself: a cycle outside the sentinel
            m.put(k['b'] + 12, k['bin'])
        self.assertTrue({'bin-cycle', 'bin-back-link-mismatch'} & self.mutate(cyc))
        m, g, k = synthetic_heap()
        _, findings = alloc.verify(alloc.Arena(m.read, AV, g), max_chunks=1)
        self.assertIn('heap-walk-bound', kinds(findings))

    def test_wrong_bin_and_adjacent_free(self):
        def wrong(m, g, k):
            hb = k['bin']
            other = bin_hdr(alloc.bin_index(0x30) + 1)
            m.put(hb + 8, hb, hb)
            m.put(other + 8, k['b'], k['b'])
            m.put(k['b'] + 8, other, other)
            m.put(AV + 4, 0xffffffff)
        self.assertIn('chunk-in-wrong-bin', self.mutate(wrong))

        def adjacent(m, g, k):                 # A marked free (B.prev_inuse cleared), not binned
            m.put(k['b'], 0x20, 0x30)
        found = self.mutate(adjacent)
        self.assertIn('adjacent-free-chunks', found)
        self.assertIn('free-chunk-bin-membership', found)

    def test_malformed_pointers_never_escape_the_view(self):
        m, g, k = synthetic_heap()
        m.put(k['bin'] + 8, 0xfffffff8)        # bin fd far outside synthetic memory
        state, findings = check(m, g)
        self.assertIn('bin-member-not-a-chunk', kinds(findings))


class Lifetimes(unittest.TestCase):
    def test_reuse_release_and_reconciliation(self):
        life = alloc.Lifetimes()
        a = life.allocate(HEAP + 8, 0x18, dict(sequence=0, operation='malloc'))
        life.release(HEAP + 8, dict(sequence=1, operation='free'))
        b = life.allocate(HEAP + 8, 0x10, dict(sequence=2, operation='malloc'))
        self.assertEqual((a['released_by'], b['reuses']), (1, a['id']))
        self.assertIsNone(life.release(0x1234, dict(sequence=3, operation='free')))
        m, g, k = synthetic_heap()
        state, _ = check(m, g)
        life = alloc.Lifetimes()
        life.allocate(k['a'] + 8, 0x18, dict(sequence=0, operation='malloc'))
        life.allocate(k['c'] + 8, 0x10, dict(sequence=1, operation='malloc'))
        self.assertEqual(alloc.reconcile(state, life), [])
        life.allocate(k['b'] + 8, 0x10, dict(sequence=2, operation='malloc'))     # observed but chunk is free
        found = kinds(alloc.reconcile(state, life))
        self.assertIn('live-object-not-in-use-chunk', found)
        life2 = alloc.Lifetimes()
        life2.allocate(k['a'] + 8, 0x18, dict(sequence=0, operation='malloc'))
        self.assertIn('in-use-chunk-without-live-object', kinds(alloc.reconcile(state, life2)))
        life3 = alloc.Lifetimes()
        life3.allocate(k['a'] + 8, 0x40, dict(sequence=0, operation='malloc'))
        life3.allocate(k['c'] + 8, 0x10, dict(sequence=1, operation='malloc'))
        self.assertIn('live-object-larger-than-chunk', kinds(alloc.reconcile(state, life3)))


class _Obs:
    """Minimal observer for ArenaWrites: no outstanding call, a lifetime table, a fixed PC."""
    def __init__(self, life):
        self.stack, self.lifetimes, self.sequence, self.slot, self.clock = [], life, 1, 7, 10
        self.rt = type('Rt', (), dict(linked=staticmethod(lambda a: a)))()
        self.h = type('H', (), dict(reg=staticmethod(lambda name: 0x1234)))()


class ArenaWriteClassification(unittest.TestCase):
    def setUp(self):
        life = alloc.Lifetimes()
        self.a = life.allocate(HEAP + 8, 0x18, dict(sequence=0, operation='malloc'), 0)    # chunk [HEAP, HEAP+0x20)
        self.b = life.allocate(HEAP + 0x28, 0x10, dict(sequence=1, operation='malloc'), 1)  # chunk [HEAP+0x20, +0x38)
        f = life.allocate(HEAP + 0x40, 0x10, dict(sequence=2, operation='malloc'), 2)
        life.release(HEAP + 0x40, dict(sequence=3, operation='free'), 3)
        self.w = alloc.ArenaWrites(_Obs(life), None, read_brk=lambda: HEAP + 0x1000)

    def test_the_complete_store_extent_is_classified(self):
        c = self.w.classify
        self.assertEqual(c(HEAP + 8, 4), 'user-live')
        self.assertEqual(c(HEAP + 0x1c, 4), 'user-live')                     # last word of the requested range
        self.assertEqual(c(HEAP + 0x1e, 4), 'crossing:user-live+header-live')  # runs into the next chunk header
        self.assertEqual(c(HEAP + 0x24, 8), 'crossing:header-live+user-live')
        self.assertEqual(c(HEAP + 0x34, 8), 'crossing:user-live+heap-untracked')    # b ends 0x38; f's header
        self.assertEqual(c(HEAP + 0x3c, 8), 'crossing:heap-untracked+freed')
        self.assertEqual(c(HEAP + 0xff8, 0x10), 'crossing:heap-untracked+unallocated')
        self.assertEqual(c(HEAP + 0x40, 4), 'freed')
        self.assertEqual(c(HEAP + 0x2000, 4), 'unallocated')

    def test_prev_size_word_belongs_to_the_previous_in_use_chunk(self):
        life = alloc.Lifetimes()
        life.allocate(HEAP + 8, 12, dict(sequence=0, operation='malloc'), 0)      # chunk 16: user [+8, +20)
        life.allocate(HEAP + 0x18, 8, dict(sequence=1, operation='malloc'), 1)    # next chunk at +0x10
        w = alloc.ArenaWrites(_Obs(life), None, read_brk=lambda: HEAP + 0x1000)
        self.assertEqual(w.classify(HEAP + 0x10, 4), 'user-live')                  # prev_size lent to the first
        self.assertEqual(w.classify(HEAP + 0x12, 4), 'crossing:user-live+header-live')
        self.assertEqual(w.classify(HEAP + 0x14, 4), 'header-live')                # the size field never is

    def test_span_aggregation_keeps_descending_interleaved_and_separated_stores(self):
        w = self.w
        for address in (HEAP + 0x1000 + 0x40 - 4 * k for k in range(16)):   # descending, contiguous
            w.on_write(None, 0, address, 4, 0, None)
        w.on_write(None, 0, HEAP + 0x3000, 4, 0, None)                      # separated
        w.on_write(None, 0, HEAP + 0x1002, 4, 0, None)                      # overlapping, out of order
        w.on_write(None, 0, HEAP + 0x2000, 4, 0, None)                      # lower than the last span
        spans = w.summary()['unallocated']['spans']
        self.assertEqual(spans, [[HEAP + 0x1002, HEAP + 0x1044], [HEAP + 0x2000, HEAP + 0x2004],
                                 [HEAP + 0x3000, HEAP + 0x3004]])
        self.assertEqual(w.summary()['unallocated']['stores'], 19)
        w.on_write(None, 0, HEAP + 0x1e, 4, 0, None)
        self.assertEqual(w.summary()['detail'][-1]['kind'], 'crossing:user-live+header-live')


    def test_verification_input_is_never_truncated(self):
        """A5 negative control: more spans than every display bound. The consumed coverage (``by_slot``) stays
        complete, the excerpt is bounded explicitly, and stores beyond the detail limit are counted, not lost."""
        w = self.w
        n = max(alloc.ArenaWrites.SHOWN_SPANS, 64) + 40                  # beyond the former 24 and 64 limits
        for k in range(n):
            w.on_write(None, 0, HEAP + 0x2000 + 0x10 * k, 4, 0, None)    # separated unallocated stores, one slot
        for k in range(alloc.ArenaWrites.DETAIL_LIMIT + 7):
            w.on_write(None, 0, HEAP + 0x40, 4, 0, None)                 # 'freed': recorded store by store
        out = w.summary()
        self.assertEqual(out['unallocated']['span_count'], n)
        self.assertEqual(len(out['unallocated']['spans']), alloc.ArenaWrites.SHOWN_SPANS)
        self.assertEqual(out['bounds']['spans_omitted']['unallocated'], n - alloc.ArenaWrites.SHOWN_SPANS)
        slot = [spans for kind, slot, spans in out['by_slot'] if kind == 'unallocated']
        self.assertEqual(len(slot), 1)
        self.assertEqual(len(slot[0]), n)                                # complete for the ownership map
        self.assertEqual(len(out['detail']), alloc.ArenaWrites.DETAIL_LIMIT)
        self.assertEqual(out['bounds']['detail_omitted'], 7)

    def test_old_freed_ranges_are_still_recognised(self):
        """The freed-range lookup has no lookback bound (format 1 searched only the last 256)."""
        life = alloc.Lifetimes()
        for k in range(300):
            life.allocate(HEAP + 8 + 0x20 * k, 0x10, dict(sequence=2 * k, operation='malloc'), 2 * k)
            life.release(HEAP + 8 + 0x20 * k, dict(sequence=2 * k + 1, operation='free'), 2 * k + 1)
        w = alloc.ArenaWrites(_Obs(life), None, read_brk=lambda: HEAP + 0x10000)
        self.assertEqual(w.classify(HEAP + 8, 4), 'freed')                # the oldest of 300 freed ranges

class VersionedLifetimes(unittest.TestCase):
    def test_in_place_resize_keeps_every_extent(self):
        life = alloc.Lifetimes()
        o = life.allocate(HEAP + 8, 0x10, dict(sequence=0, operation='malloc'), 1)
        life.resize(o, 0x100, dict(sequence=5, operation='realloc'), 9)
        self.assertEqual([(v['size'], v['clock']) for v in o['versions']], [(0x10, 1), (0x100, 9)])
        self.assertEqual((o['size'], o['acquired']), (0x100, 1))
        life.release(HEAP + 8, dict(sequence=6, operation='free'), 12)
        self.assertEqual((o['released'], o['released_by']), (12, 6))
        self.assertEqual(life.freed_ranges[-1], (HEAP + 8, HEAP + 8 + 0x100, o['id']))


class BinInitialisation(unittest.TestCase):
    def test_link_time_bins(self):
        words = [0, 0] + [w for i in range(alloc.NAV) for w in (AV + 8 * i, AV + 8 * i)]
        self.assertEqual(alloc.check_bins_initialisation(AV, words), [])
        words[10] += 4
        self.assertEqual(len(alloc.check_bins_initialisation(AV, words)), 1)


@unittest.skipUnless(FW, 'needs ATM_FIRMWARE_DIR with the five expanded images')
class FirmwareStatic(unittest.TestCase):
    def test_discovery_matches_committed_evidence_on_every_payload(self):
        import hypothesis_audit
        import uboot_memory as mem
        import uboot_relocation as reloc
        doc = json.loads(mem.ALLOCATOR_EVIDENCE.read_text())
        for release, row in doc['releases'].items():
            ub = hypothesis_audit.payload(FW, release)
            found = alloc.discover(ub, reloc.allocator_entries(ub))
            self.assertEqual({k: v['linked'] for k, v in found['functions'].items()},
                             {k: v['linked'] for k, v in row['functions'].items()}, release)
            self.assertEqual({k: v['fingerprint'] for k, v in found['functions'].items()},
                             doc['canonical_fingerprints'])
            self.assertEqual({k: v['linked'] for k, v in found['globals'].items()},
                             {k: v['linked'] for k, v in row['globals'].items()})


if __name__ == '__main__':
    unittest.main()
