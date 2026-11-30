"""Firmware-free tests of the temporal ownership verifier (``tools/boot_memory_validation.py``)."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import boot_memory_validation as bmv  # noqa: E402

CAP = 0x10000000


def R(id, start, end, kind='occupancy', owner='a', parent=None, life=('slot-0', None), evidence='analytical', **kw):
    return dict(id=id, start=start, end=end, kind=kind, owner=owner, parent=parent, lifetime=list(life),
                evidence=evidence, **kw)


def rel(report, a, b):
    for r in report['relations']:
        if {r['a'], r['b']} == {a, b}:
            return r['relation']
    return 'disjoint'


class Relations(unittest.TestCase):
    def test_relationship_classes(self):
        regions = [
            R('ram', 0, CAP, kind='ram', owner='dram'),
            R('heap', 0x1000, 0x9000, kind='reservation', owner='allocator'),
            R('obj', 0x2000, 0x2100, kind='allocation', owner='driver', parent='heap'),
            R('old', 0x3000, 0x3100, kind='allocation', owner='env', parent='heap', life=('slot-5', 'slot-6')),
            R('new', 0x3000, 0x3200, kind='allocation', owner='fb', parent='heap', life=('slot-7', None)),
            R('fbres', 0x8000, 0xa000, kind='reservation', owner='display'),
            R('image', 0x9000, 0xb000, kind='occupancy', owner='u-boot'),
            R('touch', 0xb000, 0xc000, kind='occupancy', owner='other'),
            R('mystery', 0xb800, 0xb900, kind='occupancy', owner='unknown'),
            R('x', 0xc000, 0xd000, kind='occupancy', owner='p'),
            R('y', 0xc800, 0xd800, kind='occupancy', owner='q'),
            R('z', 0xc800, 0xc900, kind='occupancy', owner='q', life=('slot-9', 'slot-9-end'), protects=()),
            R('guarded', 0xe000, 0xf000, kind='reservation', owner='display', protects=('dma',)),
            R('dma', 0xe800, 0xe900, kind='dma', owner='mmc'),
            R('empty', 0x4000, 0x4000, kind='occupancy', owner='e'),
        ]
        rep = bmv.verify(regions, CAP)
        self.assertEqual(rep['findings'], [])
        self.assertEqual(rel(rep, 'heap', 'obj'), 'intentional-containment')
        self.assertEqual(rel(rep, 'old', 'new'), 'temporally-valid-reuse')
        self.assertEqual(rel(rep, 'heap', 'fbres'), 'overlapping-reservation')
        self.assertEqual(rel(rep, 'fbres', 'image'), 'overlapping-reservation')
        self.assertEqual(rel(rep, 'image', 'touch'), 'boundary-contact')
        self.assertEqual(rel(rep, 'touch', 'mystery'), 'unknown-ownership')
        self.assertEqual(rel(rep, 'x', 'y'), 'concurrent-overlap')
        self.assertEqual(rel(rep, 'y', 'z'), 'same-owner-overlap')
        self.assertEqual(rel(rep, 'guarded', 'dma'), 'protected-reservation')
        self.assertEqual(rel(rep, 'empty', 'heap'), 'disjoint')        # zero-length never overlaps
        self.assertEqual(bmv.verify(regions, CAP)['sha256'], rep['sha256'])    # deterministic

    def test_unknown_lifetime_end_is_concurrent(self):
        a = R('a', 0x100, 0x200, owner='p', life=('slot-1', None))
        b = R('b', 0x100, 0x200, owner='q', life=('slot-20', None))
        self.assertEqual(rel(bmv.verify([a, b], CAP), 'a', 'b'), 'concurrent-overlap')
        a['lifetime'] = ['slot-1', 'slot-2']
        self.assertEqual(rel(bmv.verify([a, b], CAP), 'a', 'b'), 'temporally-valid-reuse')

    def test_malformed_regions(self):
        rep = bmv.verify([R('rev', 0x200, 0x100), R('wrap', 0xfffff000, 0x100001000),
                          R('big', 0xff00000, 0x10100000), R('child', 0x10, 0x20, parent='nobody'),
                          R('esc', 0x50, 0x300, parent='p'), R('p', 0x100, 0x200)], CAP)
        kinds = {f['kind'] for f in rep['findings']}
        self.assertTrue({'invalid-interval', 'out-of-bounds', 'missing-parent', 'escapes-parent'} <= kinds, kinds)
        with self.assertRaises(bmv.OwnershipError):
            bmv.verify([R('a', 0, 1), R('a', 2, 3)], CAP)
        with self.assertRaises(bmv.OwnershipError):
            bmv.verify([R('a', 0, 1, kind='bogus')], CAP)
        with self.assertRaises(bmv.OwnershipError):
            bmv.point('no-such-boundary')

    def test_parent_cycle_is_rejected(self):
        a, b = R('a', 0, 0x10, parent='b'), R('b', 0, 0x10, parent='a')
        with self.assertRaises(bmv.OwnershipError):
            bmv.verify([a, b], CAP)


class Accesses(unittest.TestCase):
    def setUp(self):
        self.regions = [
            R('heap', 0x1000, 0x9000, kind='reservation', owner='allocator'),
            R('obj', 0x2000, 0x2100, kind='allocation', owner='driver', parent='heap'),
            R('top', 0x2100, 0x9000, kind='unallocated', owner='allocator', parent='heap'),
            R('fb', 0x8000, 0x9000, kind='occupancy', owner='display', life=('slot-19', None)),
            R('freed', 0x3000, 0x3100, kind='allocation', owner='env', parent='heap', life=('slot-5', 'slot-6')),
        ]

    def access(self, start, size, owner, when='main-loop-I', writer=None, **kw):
        return dict(id=f'{start:#x}', start=start, size=size, owner=owner, when=when, writer_region=writer, **kw)

    def classes(self, *xs):
        return [r['class'] for r in bmv.verify(self.regions, CAP, xs)['accesses']]

    def test_access_classes(self):
        self.assertEqual(self.classes(
            self.access(0x2000, 4, 'driver', writer='obj'),                       # inside own allocation
            self.access(0x8100, 4, 'allocator', writer='top'),                     # trim memset into live fb
            self.access(0x8100, 4, 'allocator', writer='top', state='prevented'),
            self.access(0x8100, 4, 'allocator', writer='top', state='attempted-committed'),
            self.access(0x8100, 4, 'display', when='slot-20'),                    # display writes its own fb
            self.access(CAP, 4, 'x'), self.access(CAP - 2, 4, 'x'),                # beyond / crossing capacity
            self.access(CAP + 8, 4, 'x', state='not-committed'),
            self.access(0x3000, 4, 'env', when='slot-8'),                         # after release: unowned memory
            self.access(0x50, 4, 'x'),                                            # outside every region
            self.access(0xfffffffe, 4, 'x'), self.access(0x10, -1, 'x'),          # 32-bit wrap, negative size
        ), ['owned', 'conflicting', 'attempted-prevented', 'attempted-committed', 'owned', 'out-of-bounds',
            'crosses-boundary', 'out-of-bounds-prevented', 'unauthorized', 'unowned', 'invalid-interval',
            'invalid-interval'])

    def test_authorization_covers_the_complete_interval(self):
        """Negative controls: an access is owned only if every byte lies in a live authorizing region."""
        rows = bmv.verify(self.regions + [R('obj2', 0x2200, 0x2300, kind='allocation', owner='driver', parent='heap')],
                          CAP, [
            self.access(0x20f8, 0x10, 'driver', writer='obj'),          # starts inside obj, runs into top
            self.access(0x2000, 0x300, 'driver', writer='obj'),         # spans obj, a gap and obj2 (same owner)
            self.access(0x2000, 0x100, 'driver', writer='obj'),         # exactly obj
            self.access(0x20fe, 0x4, 'driver', writer='obj'),           # 2 bytes in obj, 2 bytes beyond it
            self.access(0x2400, 0x4, 'driver', writer='obj'),           # entirely outside the writer
            self.access(0x50, 0x4, 'x', writer=None),                   # outside every region
        ])['accesses']
        self.assertEqual([r['class'] for r in rows], ['partially-authorized', 'partially-authorized', 'owned',
                                                       'partially-authorized', 'unauthorized', 'unowned'])
        self.assertEqual(rows[0]['unauthorized'], [[0x2100, 0x2108]])
        self.assertEqual(rows[1]['unauthorized'], [[0x2100, 0x2200]])        # the gap between the two objects
        self.assertEqual(rows[3]['unauthorized'], [[0x2100, 0x2102]])
        self.assertIn('top', rows[0]['claimed_by'])

    def test_containers_inactive_and_unknown_writers_do_not_authorize(self):
        rows = bmv.verify(self.regions, CAP, [
            self.access(0x3000, 4, 'env', when='slot-8', writer='freed'),     # writer region released at slot-6
            self.access(0x3000, 4, 'env', when='slot-5', writer='freed'),     # while it is live
            self.access(0x2000, 4, 'driver', writer='nobody'),
            self.access(0x5000, 4, 'driver', writer='obj'),                   # heap (obj's container) is no authority
        ])['accesses']
        self.assertEqual([r['class'] for r in rows], ['writer-not-live', 'owned', 'unknown-writer', 'unauthorized'])

    def test_an_operation_region_never_authorizes_itself(self):
        regions = self.regions + [R('dma-0', 0x6000, 0x6100, kind='dma', owner='mmc-dma')]
        rows = bmv.verify(regions, CAP, [self.access(0x6000, 0x100, 'mmc-dma', writer='dma-0'),
                                          self.access(0x2000, 0x100, 'driver', writer='obj')])['accesses']
        self.assertEqual(rows[0]['class'], 'unauthorized')            # only the heap and top claim that memory
        self.assertEqual(rows[1]['class'], 'owned')

    def test_conflict_names_regions_and_crossing(self):
        row = bmv.verify(self.regions, CAP, [self.access(0x7ff0, 0x20, 'allocator', writer='top')])['accesses'][0]
        self.assertEqual((row['class'], row['with'], row['crosses']), ('conflicting', ['fb'], ['fb']))

    def test_concurrency_boundaries(self):
        self.assertTrue(bmv.live_at(self.regions[4], 'slot-5'))
        self.assertFalse(bmv.live_at(self.regions[4], 'slot-6'))       # end is exclusive
        self.assertFalse(bmv.live_at(self.regions[3], 'slot-18'))

    def test_containment_alone_is_not_requester_authorization(self):
        """A1 negative controls: a transfer that lands inside another component's live buffer satisfies containment
        and liveness, so containment-only attribution must never be reported as ownership."""
        regions = self.regions + [R('env-buf', 0x4000, 0x4200, kind='allocation', owner='env', parent='heap'),
                                  R('dma-0', 0x4000, 0x4200, kind='dma', owner='mmc-dma', parent='env-buf')]
        rows = bmv.verify(regions, CAP, [
            # misdirected: the driver's own buffer is obj, but the destination is env's live buffer
            self.access(0x4000, 0x200, 'env', writer='env-buf', authorization_basis='containment-only'),
            # the same transfer with the requester established independently (the driver): a conflict
            self.access(0x4000, 0x200, 'driver', writer='obj', authorization_basis='writer'),
            # requester established and it is the buffer's owner: owned
            self.access(0x4000, 0x200, 'env', writer='env-buf'),
            # containment-only but outside any live buffer: still not authorized
            self.access(0x5000, 0x10, 'env', writer='env-buf', authorization_basis='containment-only'),
        ])['accesses']
        self.assertEqual([r['class'] for r in rows], ['contained-requester-unresolved', 'conflicting',
                                                       'owned', 'unauthorized'])
        self.assertEqual(rows[0]['authorization_basis'], 'containment-only')
        rows = bmv.verify(regions, CAP, [self.access(0x4000, 0x200, 'driver', authorization_basis='writer')])['accesses']
        self.assertEqual(rows[0]['class'], 'conflicting')              # requester known, buffer belongs to env
        with self.assertRaises(bmv.OwnershipError):
            bmv.verify(regions, CAP, [self.access(0x4000, 4, 'env', authorization_basis='guess')])

    def test_writer_owner_consistency_and_delegation(self):
        regions = self.regions + [R('shared', 0x6000, 0x6100, kind='allocation', owner='env', parent='heap',
                                    delegates=('driver',))]
        rows = bmv.verify(regions, CAP, [
            self.access(0x2000, 4, 'env', writer='obj'),               # claims obj (driver's) for env
            self.access(0x6000, 4, 'driver', writer='shared'),         # declared delegate of env's buffer
            self.access(0x6000, 4, 'driver'),                          # delegation also authorizes without writer
            self.access(0x6000, 4, 'display', writer='shared'),        # not a delegate
        ])['accesses']
        self.assertEqual([r['class'] for r in rows], ['writer-owner-mismatch', 'owned', 'owned',
                                                       'writer-owner-mismatch'])
        self.assertEqual((rows[0]['writer_owner'], rows[0]['declared_owner']), ('driver', 'env'))


class DeclarationConsistency(unittest.TestCase):
    """A4: parent/child lifetimes, parent kinds and cross-references are checked; unknown ends stay unknown."""

    def test_lifetime_nesting(self):
        rep = bmv.verify([
            R('p', 0x100, 0x200, life=('slot-5', 'slot-9')),
            R('early', 0x100, 0x110, parent='p', life=('slot-4', 'slot-6')),
            R('late', 0x110, 0x120, parent='p', life=('slot-6', 'slot-10')),
            R('open', 0x120, 0x130, parent='p', life=('slot-6', None)),
            R('ok', 0x130, 0x140, parent='p', life=('slot-5', 'slot-9')),
            R('q', 0x300, 0x400, life=('slot-5', None)),
            R('under-open', 0x300, 0x310, parent='q', life=('slot-6', 'slot-20')),
        ], CAP)
        found = sorted((f['kind'], f['region']) for f in rep['findings'])
        self.assertEqual(found, [('child-outlives-parent', 'late'), ('child-starts-before-parent', 'early')])
        self.assertEqual([(u['kind'], u['region']) for u in rep['lifetime_uncertainties']],
                         [('child-end-unknown-under-known-parent-end', 'open')])

    def test_contradictory_declarations(self):
        rep = bmv.verify([
            R('d', 0x100, 0x200, kind='dma', owner='mmc'),
            R('c', 0x100, 0x110, parent='d'),
            R('g', 0x300, 0x400, kind='reservation', protects=('nothing',)),
            R('s', 0x500, 0x600, delegates='driver'),
        ], CAP)
        self.assertEqual(sorted(f['kind'] for f in rep['findings']),
                         ['malformed-delegation', 'operation-as-parent', 'unknown-protected-region'])


if __name__ == '__main__':
    unittest.main()


class SharedIntervals(unittest.TestCase):
    def test_overlap_semantics(self):
        import intervals as iv
        self.assertFalse(iv.overlaps(0, 10, 5, 5))          # empty interval inside another
        self.assertFalse(iv.overlaps(5, 5, 0, 10))
        self.assertFalse(iv.overlaps(0, 10, 10, 20))        # exact contact
        self.assertTrue(iv.overlaps(0, 10, 9, 20))          # partial
        self.assertTrue(iv.overlaps(0, 10, 2, 3))           # containment
        self.assertTrue(iv.overlaps(0, 1 << 32, (1 << 32) - 1, 1 << 32))   # last byte of the address space
