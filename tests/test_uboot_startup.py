"""Pre-relocation tests with independent checks against observed original writes."""
import hashlib
import os
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

import uboot_startup as startup


FW = os.environ.get('ATM_FIRMWARE_DIR')
A, B = startup.CHECKPOINTS
NORMAL_LAYOUT = {
    'tlb': 0x0fff0000, 'code': 0x0ff05000, 'heap': 0x0dec5000,
    'bd': 0x0dec4fb0, 'gd': 0x0dec4f08, 'fdt': 0x0debff68,
    'fdt_size': 0x4fa0, 'irq_sp': 0x0debff50, 'sp': 0x0debeb40,
}


class Validation(unittest.TestCase):
    def test_intervals_are_half_open(self):
        startup.validate_regions([('a', 4, 8, 4), ('b', 8, 16, 8)], 16)
        for invalid in ((0, 17, 1), (16, 16, 1), (8, 17, 4), (-1, 7, 1), (1, 4, 2), (4, 8, 0)):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(startup.BoundaryError, 'misaligned'):
                startup.validate_regions([('bad', *invalid)], 16)
        with self.assertRaisesRegex(startup.BoundaryError, 'overlaps a'):
            startup.validate_regions([('a', 4, 9, 4), ('b', 8, 16, 8)], 16)
        self.assertFalse(startup.valid_span(0, 1 << 33, 1 << 33))

    def test_provenance_coverage_union_and_gaps(self):
        spans = [(30, 40), (4, 13), (12, 20), (20, 25), (500, 600)]
        self.assertEqual(startup.intersections(10, 35, spans), [[10, 25], [30, 35]])
        self.assertEqual(startup.gaps(10, 45, spans), [[25, 30], [40, 45]])
        self.assertEqual(startup.intersections(30, 30, spans), [])

    def test_bad_entry_instruction_fails_profile_before_execution(self):
        with self.assertRaises(ValueError):
            startup.startup_profile(startup.boot.Blob(struct.pack("<I", 0xe12fff1e), 0x1000, "fixture"))

    def test_checkpoint_digest_covers_identity_and_memory(self):
        sample = dict(parent='abc', machine=dict(cpu=dict(r0=1), dram_sha256='123'))
        expected = startup.checkpoint_sha256(sample)
        sample['sha256'] = expected
        self.assertEqual(startup.checkpoint_sha256(sample), expected)
        sample['machine']['dram_sha256'] = '1234'
        self.assertNotEqual(startup.checkpoint_sha256(sample), expected)

    def test_budget_restricted_control_is_not_a_reference_and_correction_is_recorded(self):
        self.assertEqual(startup.SCENARIOS['instruction-budget'].classification,
                         'continuous control with a restricted instruction budget')
        self.assertEqual(startup.SCENARIOS['uart-stall'].classification,
                         'continuous with a fault-injected or synthetic control')
        import json
        doc = json.loads(startup.EVIDENCE.read_bytes())
        correction, = doc['corrections']
        self.assertEqual((correction['id'], correction['scenario'], correction['format_version_before']),
                         ('STARTUP-CLASS-001', 'instruction-budget', 1))
        run = doc['releases']['koriki-v1.0']['scenarios']['instruction-budget']
        self.assertEqual(run['classification'], correction['corrected'])
        self.assertEqual(run['terminal']['outcome'], 'instruction-budget')
        references = [run for data in doc['releases'].values() for name, run in data['scenarios'].items()
                      if run['classification'] == 'continuous reference under modeled hardware']
        self.assertEqual(len(references), 10)
        self.assertTrue(all(run['terminal']['outcome'] == B for run in references))

    def test_serialization_and_matrix_are_deterministic(self):
        self.assertEqual(startup.evidence_bytes({'b': 1, 'a': [2]}), b'{"a":[2],"b":1}\n')
        for release in startup.static.RELEASES:
            self.assertEqual(startup.scenario_matrix(release, 'reference'), ['sd0-reference', 'sd2-reference'])
        controls = [case for release in startup.static.RELEASES
                    for case in startup.scenario_matrix(release, 'controls')]
        self.assertEqual(controls.count('128m'), 4)
        self.assertEqual(controls.count('512m'), 4)
        self.assertEqual(controls.count('padding-mixed'), 2)


@unittest.skipUnless(FW, 'set ATM_FIRMWARE_DIR to the five pinned images')
class FirmwareBacked(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = startup.build(FW)
        cls.releases = cls.doc['releases']
        cls.koriki = cls.releases['koriki-v1.0']['scenarios']
        cls.reference = cls.koriki['sd2-reference']

    def test_regenerate_evidence(self):
        self.assertEqual(startup.evidence_bytes(self.doc), startup.EVIDENCE.read_bytes())

    def test_identity_and_live_dispatch_for_every_medium(self):
        known = ('64c1f45fe80f', 'abafdff1c280', 'e0fdd70d5e6f', 'f71fa81758d9', 'e0fdd70d5e6f')
        for release, digest in zip(startup.static.RELEASES, known):
            data = self.releases[release]
            self.assertTrue(data['image']['header_crc_ok'] and data['image']['data_crc_ok'])
            self.assertEqual(data['image']['payload_sha256'][:12], digest)
            for name in startup.REFERENCES:
                with self.subTest(release=release, name=name):
                    run = data['scenarios'][name]
                    self.assertEqual(run['terminal']['outcome'], B)
                    self.assertEqual(run['inherited']['cpu']['pc'], 0x05000040)
                    payload_sectors = (data['image']['size'] + 511) // 512
                    self.assertEqual(sum(row['sectors'] for row in run['storage']), payload_sectors + 1)
                    self.assertEqual(run['loaded_bounds'][2], 0x05000000 + (payload_sectors + 1) * 512)
                    observed = run['callbacks']
                    self.assertEqual(len(observed), 35)
                    self.assertEqual([row['index'] for row in observed], list(range(35)))
                    self.assertEqual([row['slot'] for row in observed],
                                     list(range(run['landmarks']['first_table'], observed[-1]['slot'] + 4, 4)))
                    self.assertTrue(all(row['target'] == row['entry_cpu']['pc'] and row['returned'] == 0
                                        and row['entry_cpu']['lr'] == row['return_cpu']['pc'] for row in observed))

    def test_cp15_gd_zero_fill_and_debugged_inherited_state(self):
        run = self.reference
        entry = run['inherited']['cpu']
        point = run['checkpoints'][A]['machine']['cpu']
        self.assertEqual(entry['cpsr'] & 0x1f, 0x13)
        self.assertEqual(point['cpsr'] & 0xdf, 0xd3)
        self.assertEqual(point['cp15']['vbar'], 0x05000040)
        self.assertEqual(point['cp15']['sctlr'] & 0x3807, 0x1802)
        self.assertEqual(entry['cp15']['midr'], point['cp15']['midr'])
        record = run['original_gd_zero_fill']
        self.assertEqual((record['interval'], record['stores']), ([0x050fff48, 0x050ffff0], 42))
        self.assertEqual(record['sha256'], hashlib.sha256(bytes(168)).hexdigest())
        self.assertEqual(run['inherited']['afi_hex'], run['checkpoints'][B]['machine']['afi_hex'])
        self.assertEqual(run['memory']['future-heap']['write'], [])
        self.assertEqual(run['memory']['replacement-gd']['write'], [run['memory']['replacement-gd']['interval']])
        self.assertTrue(any(row['observed_next_pc'] is not None and row['site'] == 0x05026458
                            for row in run['indirect_calls']))

    def test_checkpoint_address_and_copy_relationships(self):
        run = self.reference
        first, second = (run['checkpoints'][name] for name in (A, B))
        self.assertEqual(first['machine']['cpu']['pc'], 0x050036e8)
        self.assertEqual(second['machine']['cpu']['pc'], 0x05003708)
        self.assertEqual(first['parent'], run['predecessor'])
        self.assertEqual(second['parent'], first['sha256'])
        self.assertEqual(first['sha256'], startup.checkpoint_sha256(first))
        self.assertEqual(second['sha256'], startup.checkpoint_sha256(second))
        self.assertEqual(run['arithmetic']['prediction'], NORMAL_LAYOUT)
        self.assertEqual(run['arithmetic']['alignment_gaps']['above-irq-cursor'], [0x0debff50, 0x0debff68])
        before, after = first['machine']['cpu'], second['machine']['cpu']
        gd, bd = bytes.fromhex(first['replacement_gd']['hex']), bytes.fromhex(first['bd']['hex'])
        self.assertEqual(first['original_gd']['hex'], gd.hex())
        self.assertEqual(struct.unpack_from('<II', bd, 0x48), (0, 256 << 20))
        self.assertEqual(after['r9'], struct.unpack_from('<I', gd, 0)[0] - 168)
        self.assertEqual(after['r0'], NORMAL_LAYOUT['code'])
        self.assertEqual(after['lr'], 0x0ff086cc)
        self.assertEqual(before['sp'], 0x050fff48)
        self.assertEqual(after['sp'], NORMAL_LAYOUT['sp'])
        self.assertEqual(second['instruction_count'] - first['instruction_count'], 8)
        self.assertEqual(first['machine']['dram_sha256'], second['machine']['dram_sha256'])
        self.assertEqual(second['relocation_table'], [0x050a0790, 0x050ad5e0])

    def test_capacities_and_bounded_fallback(self):
        for release in startup.EXECUTABLE_RELEASES:
            for scenario, mib in zip(startup.CAPACITIES, (128, 512)):
                with self.subTest(release=release, mib=mib):
                    run = self.releases[release]['scenarios'][scenario]
                    self.assertEqual(run['terminal']['outcome'], B)
                    self.assertEqual(run['afi']['selected'], mib << 20)
                    self.assertEqual(run['afi']['inherited'], mib << 20)
                    self.assertEqual(run['arithmetic']['prediction']['tlb'], (mib << 20) - 0x10000)
        for scenario, value, outcome in (
            ('afi-missing', 0x1f000000, 'ram-capacity-rejection'),
            ('afi-invalid-magic', 0x1f000000, 'ram-capacity-rejection'),
            ('afi-below-threshold', 0x1f000000, 'ram-capacity-rejection'),
            ('afi-at-threshold', 0x800000, 'reservation-underflow'),
            ('afi-over-capacity', 0x10100000, 'ram-capacity-rejection'),
            ('afi-live-overlap', 0x06000000, 'memory-ownership-conflict'),
            ('afi-fallback-fits', 0x1f000000, B),
        ):
            with self.subTest(scenario=scenario):
                run = self.koriki[scenario]
                self.assertEqual(run['afi']['selected'], value)
                self.assertEqual(run['terminal']['outcome'], outcome)
        self.assertEqual(self.koriki['64m-loader-rejection']['terminal']['stage'], 'load-app-and-uboot')

    def test_fdt_padding_variations_are_observable_only_in_copied_padding(self):
        for release, excess in (('stock-221203', 0xd4c), ('koriki-v1.0', 0xd80)):
            family = self.releases[release]['scenarios']
            ref = family['sd2-reference']
            fdt = ref['fdt']
            self.assertEqual(fdt['beyond_loaded_sectors_bytes'], excess)
            self.assertEqual(fdt['beyond_minimum_sector_rounding_bytes'], excess + 512)
            self.assertEqual(fdt['provenance'][-1]['source'], 'unknown DRAM (current emulator bytes)')
            self.assertEqual(fdt['other_padding_reads'], [])
            self.assertEqual(ref['loaded_bounds'][2] - ref['minimum_sector_end'], 512)
            self.assertEqual(ref['memory']['fdt-destination']['write'], [fdt['destination_interval']])
            hashes = set()
            for scenario in startup.PADDING:
                run = family[scenario]
                self.assertEqual(run['terminal']['outcome'], B)
                self.assertEqual(run['instruction_sha256'], ref['instruction_sha256'])
                self.assertEqual(run['arithmetic'], ref['arithmetic'])
                self.assertEqual(run['fdt']['copied_tree_sha256'], fdt['copied_tree_sha256'])
                self.assertEqual(run['fdt']['provenance'][-1]['source'], 'synthetic control')
                hashes.add(run['fdt']['copied_padding_sha256'])
            self.assertEqual(len(hashes), 3)

    def test_error_paths_are_classified_at_the_executed_boundary(self):
        for scenario, outcome in (
            ('fdt-malformed', 'firmware-init-failure-loop'), ('fdt-small', 'invalid-fdt-source'),
            ('fdt-excessive', 'reservation-overflow'), ('callback-error', 'firmware-init-failure-loop'),
            ('uart-unmodeled', 'unmodeled-mmio-read'), ('uart-stall', 'peripheral-stall'),
            ('instruction-budget', 'instruction-budget'), ('preexisting-bd', 'replacement-gd-mismatch'),
        ):
            with self.subTest(scenario=scenario):
                run = self.koriki[scenario]
                self.assertEqual(run['terminal']['outcome'], outcome)
                self.assertNotIn(B, run['checkpoints'])
        fail = self.koriki['callback-error']
        self.assertEqual(fail['dispatch_result'], 0xffffffff)
        self.assertEqual([row['returned'] for row in fail['callbacks']], [0, 0, 7])
        self.assertEqual(fail['callbacks'][-1]['original_return'], 0)
        self.assertEqual(self.koriki['uart-unmodeled']['terminal']['address'], 0xb012600c)
        self.assertEqual(self.koriki['uart-stall']['terminal']['last_mmio']['address'], 0xb012600c)
        self.assertEqual(self.koriki['fdt-override']['fdt']['source'], 0x06000000)
        self.assertEqual(self.koriki['preexisting-bd']['terminal']['derived'], startup.EXISTING_BD - 168)

    def test_replay_returns_the_same_live_boundary_and_rejects_wrong_identity(self):
        expected = self.reference['checkpoints'][B]['sha256']
        with startup.replay_checkpoint(FW, 'koriki-v1.0', 'sd2-reference', B, expected) as (machine, record):
            self.assertEqual(machine.reg('pc'), 0x05003708)
            self.assertEqual(machine.reg('r9'), NORMAL_LAYOUT['gd'])
            self.assertEqual(bytes(machine.uc.mem_read(machine.reg('r9'), 168)).hex(), record['replacement_gd']['hex'])
        with self.assertRaisesRegex(startup.BoundaryError, 'replayed checkpoint identity'):
            with startup.replay_checkpoint(FW, 'koriki-v1.0', 'sd2-reference', B, '0' * 64):
                self.fail('tampered identity accepted')

    def test_actual_handoff_tampering_and_live_dispatch_tampering_are_rejected(self):
        with startup.Release(FW, 'koriki-v1.0') as release:
            original = startup.Execution.handoff

            def corrupt_handoff(execution):
                payload = original(execution)
                execution.loader.uc.mem_write(0x050b1610, b'\xa7')
                return payload

            with patch.object(startup.Execution, 'handoff', corrupt_handoff):
                run = release.observe(startup.SCENARIOS['sd2-reference'])
            self.assertEqual(run['terminal']['outcome'], 'invalid-handoff-state')
            prepare = startup.Startup.prepare

            def corrupt_dispatch(execution):
                prepare(execution)
                execution.h.uc.mem_write(execution.p['first_table'], struct.pack('<I', 0x050075d4))

            with patch.object(startup.Startup, 'prepare', corrupt_dispatch):
                run = release.observe(startup.SCENARIOS['sd2-reference'])
            self.assertEqual(run['terminal']['outcome'], 'invalid-dispatch')
            self.assertEqual(run['callbacks'], [])

    def test_detailed_instruction_trace_proves_pre_relocation_only(self):
        with startup.Release(FW, 'koriki-v1.0') as release:
            run = release.observe(startup.SCENARIOS['sd2-reference'], detail=True)
        trace = run['instruction_trace']
        instructions = {pc for pc, _ in trace}
        self.assertTrue({0x05000040, 0x0500031c, 0x0500038c, 0x050036e8, 0x05003704} <= instructions)
        self.assertFalse({0x05003708, 0x05003760} & instructions)
        self.assertEqual(hashlib.sha256(b''.join(struct.pack('<IB', *row) for row in trace)).hexdigest(),
                         run['instruction_sha256'])


if __name__ == '__main__':
    unittest.main()
