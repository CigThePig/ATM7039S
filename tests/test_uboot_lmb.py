"""Firmware-free tests of the analytical LMB interpretation (``tools/uboot_lmb.Model``)."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import uboot_lmb as lmb  # noqa: E402


def regions(m, which='reserved'):
    rgn = getattr(m, which)
    return [tuple(r) for r in rgn.region[:rgn.cnt]]


class Model(unittest.TestCase):
    def test_layout_matches_the_compiled_offsets(self):
        self.assertEqual((lmb.REGION_SIZE, lmb.LMB_SIZE, lmb.LAYOUT['reserved']), (0x50, 0xa0, 0x50))
        m = lmb.Model()
        data = m.to_bytes()
        self.assertEqual(len(data), 0xa0)
        self.assertEqual(lmb.decode(data)['memory'], dict(cnt=1, size=0, regions=[[0, 0]], cnt_exceeds_slots=False))
        self.assertEqual(lmb.Model.from_bytes(data).to_bytes(), data)

    def test_first_region_replaces_the_dummy(self):
        m = lmb.Model()
        self.assertEqual(m.add(0, 0x10000000), 0)
        self.assertEqual(regions(m, 'memory'), [(0, 0x10000000)])

    def test_disjoint_adjacent_duplicate_and_overlap(self):
        m = lmb.Model()
        self.assertEqual(m.reserve(0x1000, 0x1000), 0)
        self.assertEqual(m.reserve(0x8000, 0x1000), 0)                 # disjoint: sorted insert
        self.assertEqual(regions(m), [(0x1000, 0x1000), (0x8000, 0x1000)])
        self.assertEqual(m.reserve(0x2000, 0x1000), 1)                 # adjacent after region 0: coalesced
        self.assertEqual(regions(m), [(0x1000, 0x2000), (0x8000, 0x1000)])
        self.assertEqual(m.reserve(0x7000, 0x1000), 1)                 # adjacent before region 1
        self.assertEqual(regions(m), [(0x1000, 0x2000), (0x7000, 0x2000)])
        self.assertEqual(m.reserve(0x1000, 0x2000), 0)                 # exact duplicate: no change
        self.assertEqual(m.reserve(0x1800, 0x100), 0)                  # contained: inserted, not merged
        self.assertEqual(regions(m), [(0x1000, 0x2000), (0x1800, 0x100), (0x7000, 0x2000)])
        self.assertEqual(m.reserve(0x3000, 0x4000), 1)                 # bridges two regions: double coalesce?
        # adjacent to region 0's end: region 0 grows; then region 0 and region 1 (0x1800) are not adjacent.
        self.assertEqual(regions(m)[0], (0x1000, 0x6000))

    def test_table_exhaustion(self):
        m = lmb.Model()
        for k in range(lmb.MAX_LMB_REGIONS):
            self.assertEqual(m.reserve(0x10000 * (k + 1), 0x100), 0)
        self.assertEqual(m.reserved.cnt, lmb.MAX_LMB_REGIONS)
        self.assertEqual(m.reserve(0x900000, 0x100), -1)
        self.assertEqual(m.reserve(0x10100, 0x100), 1)                 # coalescing still works when full

    def test_free_whole_front_end_and_split(self):
        m = lmb.Model()
        m.reserve(0x1000, 0x4000)
        self.assertEqual(m.free(0x9000, 0x10), -1)
        self.assertEqual(m.free(0x1000, 0x1000), 0)
        self.assertEqual(regions(m), [(0x2000, 0x3000)])
        self.assertEqual(m.free(0x4000, 0x1000), 0)
        self.assertEqual(regions(m), [(0x2000, 0x2000)])
        self.assertEqual(m.free(0x2800, 0x800), 0)                     # split: head shrinks, tail inserted
        self.assertEqual(regions(m), [(0x2000, 0x800), (0x3000, 0x1000)])
        self.assertEqual(m.free(0x3000, 0x1000), 0)
        self.assertEqual(regions(m), [(0x2000, 0x800)])

    def test_alloc_below_reservations_alignment_and_failure(self):
        m = lmb.Model()
        m.add(0, 0x10000000)
        m.reserve(0x0de00000, 0x02200000)                              # [sp - 0x1000, top)
        a = m.alloc(0x100000, 0x1000)
        self.assertEqual(a, 0x0dd00000)
        self.assertEqual(regions(m), [(0x0dd00000, 0x02300000)])              # adjacent: coalesced
        b = m.alloc_base(0x1001, 0x1000, 0x08000000)
        self.assertEqual(b, 0x07ffe000)
        self.assertIn((0x07ffe000, 0x2000), regions(m))                # reserved length rounded up to the alignment
        self.assertEqual(m.alloc(0x20000000, 0x1000), 0)               # larger than every bank

    def test_32_bit_wrap_is_explicit(self):
        m = lmb.Model()
        m.reserve(0xfffff000, 0x2000)                                  # end wraps to 0x1000
        self.assertEqual(regions(m), [(0xfffff000, 0x2000)])
        self.assertEqual(m.reserve(0x1000, 0x1000), 1)                 # "adjacent" through the wrap
        self.assertEqual(regions(m), [(0xfffff000, 0x3000)])


if __name__ == '__main__':
    unittest.main()
