"""Linux handoff continuation (PR #10 closeout, work package B): committed-evidence checks and regeneration."""
import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import uboot_handoff as ho  # noqa: E402

FW = os.environ.get('ATM_FIRMWARE_DIR')


def load():
    return json.loads(ho.EVIDENCE.read_text())


class CommittedHandoffEvidence(unittest.TestCase):
    def setUp(self):
        self.doc = load()

    def test_original_instructions_reach_the_linux_entry(self):
        d = self.doc
        self.assertEqual(d['classification'], 'reference-continuation')
        self.assertEqual((d['release'], d['scenario']), ('koriki-v1.0', 'sd2-reference'))
        self.assertEqual(d['terminal']['outcome'], 'continuation-boundary')
        self.assertTrue(d['boundary']['reached_linux_entry'])
        self.assertEqual(d['guard']['violation_count'], 0)
        cpu = d['cpu_at_terminal']
        self.assertEqual((cpu['pc'], cpu['registers']['r0'], cpu['registers']['r1'], cpu['registers']['r2']),
                         (0x8000, 0, 0, 0x03800000))
        self.assertEqual((cpu['mode'], cpu['thumb'], cpu['irq_masked'], cpu['fiq_masked']), (0x13, False, True, True))
        self.assertEqual((cpu['mmu'], cpu['dcache'], cpu['icache']), (False, False, False))
        for name in ('linux_cleanup', 'linux_jump', 'image_setup_linux'):
            self.assertEqual(d['call_counts'][name], 1, name)

    def test_payloads_and_heap_at_the_entry(self):
        b = self.doc['boundary']
        self.assertTrue(b['kernel_payload']['zimage_magic'])
        self.assertTrue(b['ramdisk_file_matches'])
        self.assertEqual((b['heap']['findings'], b['heap']['reconciliation']), ([], []))
        self.assertEqual(b['pending_dma'], 0)
        self.assertEqual(self.doc['access_check']['unexpected'], [])

    def test_fdt_reservation_discrepancy_is_padding_only(self):
        b, pl = self.doc['boundary'], self.doc['placement']
        fdt = b['fdt']
        self.assertEqual(fdt['totalsize'], 0x7080)
        self.assertEqual(fdt['memreserve'][0], [0x03800000, 0x7000])
        self.assertLess(fdt['data_end'], 0x7000)                       # every structure byte is reserved
        self.assertEqual(pl['fdt_reservation_gap'], [0x03807000, 0x03807080])
        self.assertFalse(pl['fdt_gap_written'])
        self.assertEqual(pl['fdt_gap_untouched_pages'], [[0x03807000, 0x03807080]])
        lmb = [r for r in pl['rows'] if r['item'] == 'U-Boot LMB reservation at handoff']
        self.assertIn([0x03800000, 0x03807080], [[r['start'], r['end']] for r in lmb])   # LMB covers the final size

    def test_placement_has_no_overlaps(self):
        self.assertEqual(self.doc['placement']['overlaps_between_kernel_workspace_initrd_and_fdt'], [])
        self.assertEqual(ho.placement(self.doc), self.doc['placement'])            # recomputation agrees

    def test_overlap_check_covers_the_kernel_workspace(self):
        """Review finding: the workspace row must take part in the check. An enlarged kernel payload makes the
        computed workspace cover the initrd and the FDT, and both overlaps must be reported."""
        import copy
        doc = copy.deepcopy(self.doc)
        doc['boundary']['kernel_payload']['size'] = 0x04000000
        overlaps = ho.placement(doc)['overlaps_between_kernel_workspace_initrd_and_fdt']
        workspace = ho.EXCLUSIVE_ROWS[0]
        self.assertIn([workspace, ho.EXCLUSIVE_ROWS[1]], overlaps)
        self.assertIn([workspace, ho.EXCLUSIVE_ROWS[2]], overlaps)
        with self.assertRaises(ValueError):
            ho.exclusive_overlaps([r for r in doc['placement']['rows'] if r['item'] != workspace])

    def test_reconciliation_with_the_pr9_reference(self):
        rows = {r['item']: r for r in self.doc['pr9_reconciliation']['rows']}
        differing = sorted(k for k, r in rows.items() if not r['equal'])
        # The only differences are the GPIOC6 strap token (the runtime models the strap low; PR #9 and OBS-001 have
        # allenS500=1) and the FDT digest that contains it.
        self.assertEqual(differing, ['/chosen bootargs', 'fdt sha256'])
        a, c = rows['/chosen bootargs']['pr9'], rows['/chosen bootargs']['continuous']
        self.assertEqual(a.replace(' allenS500=1', ''), c)


@unittest.skipUnless(FW, 'needs ATM_FIRMWARE_DIR with the five expanded images')
class FirmwareBacked(unittest.TestCase):
    def test_handoff_evidence_reproduces(self):
        """Fresh H->I lifetime run and I->Linux-entry continuation (about 4.5 minutes), byte for byte."""
        self.assertEqual(ho.evidence_bytes(ho.build_evidence(FW)), ho.EVIDENCE.read_bytes())


if __name__ == '__main__':
    unittest.main()
