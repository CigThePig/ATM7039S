"""Static U-Boot analyzer tests, with optional whole-image and isolated ARM controls."""
import json
import os
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

import boot_chain as boot
import uboot_analysis as uboot


def blob(words, base=0x1000):
    return boot.Blob(struct.pack('<' + 'I' * len(words), *words), base, 'test')


def legacy(payload, *, cpu=2, entry=0x5000040):
    header = bytearray(struct.pack('>7I4B32s', boot.UIMAGE_MAGIC, 0, 1, len(payload), 0x5000000,
                                   entry, zlib.crc32(payload), 17, cpu, 5, 0, b'fixture'))
    struct.pack_into('>I', header, 4, zlib.crc32(header))
    return bytes(header)


class BinaryReaders(unittest.TestCase):
    def test_decode_branch_and_indirect_call(self):
        code = blob([0xEA000001, 0xEBFFFFFE, 0xE12FFF33, 0xE12FFF1E])
        rows = uboot.decode(code, 0x1000, 4)
        self.assertEqual([(uboot.edge(code, row)['kind'], uboot.edge(code, row)['target']) for row in rows],
                         [('branch', 0x100c), ('call', 0x1004), ('call', None), ('return', None)])
        instructions, _ = uboot.cfg(code, 0x1000)
        self.assertEqual([row.address for row in instructions], [0x1000, 0x100c])

    def test_literal_pool_and_word_extent(self):
        code = blob([0xE59F0000, 0xE12FFF1E, 0xCAFE1234])
        self.assertEqual(uboot.literal(code, uboot.decode(code, 0x1000)[0]),
                         {'address': 0x1008, 'value': 0xCAFE1234})
        self.assertEqual(uboot.span(code, 0x1008, 0x100c), bytes.fromhex('3412feca'))
        for address in (0x0ffc, 0x1001, 0x100c):
            with self.subTest(address=address), self.assertRaises(ValueError):
                uboot.decode(code, address)

    def test_function_table_terminators(self):
        code = blob([0, 0, 0x1000, 0x1004, 0])
        record = uboot.array(code, 0x1008, 0x1008)
        self.assertEqual(record['terminator'], 0x1010)
        self.assertEqual(record['entries'][1], {'slot': 0x100c, 'target': 0x1004})
        for bad in (0x1001, 0x3000, 0x1008):
            with self.subTest(bad=bad):
                code = blob([0, 0, 0x1000, bad])
                with self.assertRaisesRegex(ValueError, 'not an aligned'):
                    uboot.array(code, 0x1008, 0x1008)
                self.assertEqual(uboot.array(code, 0x1008, 0x1008, allow_nonpointer=True)['adjacent_word'], bad)

    def test_gd_and_bd_use_widths(self):
        code = blob([0xE5993000, 0xE5832048, 0xE5D90011, 0xE1A04009, 0xE5941040])
        self.assertEqual(uboot.field_accesses(uboot.decode(code, 0x1000, 5)), [
            ('gd', 0, 4, 'read', 0x1000),
            ('bd', 0x48, 4, 'write', 0x1004),
            ('gd', 0x11, 1, 'read', 0x1008),
            ('gd', 0x40, 4, 'read', 0x1010),
        ])

    def test_header_validation(self):
        payload = b'\x00' * 64
        header = legacy(payload)
        self.assertEqual(uboot.image_identity(header, payload)['payload_disk_offset'], 0x300040)
        for bad_header, bad_payload, error in (
                (header[:-1], payload, 'truncated'),
                (header, payload[:-1], 'inconsistent'),
                (header, b'\x01' + payload[1:], 'CRC'),
                (legacy(payload, cpu=3), payload, 'unsupported'),
                (legacy(payload, entry=0x5000000), payload, 'coordinates')):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                uboot.image_identity(bad_header, bad_payload)

    def test_full_image_hash_precedes_extraction(self):
        with TemporaryDirectory() as folder:
            image = Path(folder) / 'sample.img'
            image.write_bytes(b'ABC')
            pin = dict(expanded_size=3, expanded_sha256='0' * 64)
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                uboot.verified_image(image, pin)
            with self.assertRaisesRegex(ValueError, 'truncated U-Boot image header'):
                uboot.verified_image(image, dict(pin, expanded_sha256=boot.sha(b'ABC')))

    def test_region_boundary_with_no_file_backing(self):
        code = blob([1, 2, 3])
        self.assertEqual(uboot.region(code, 'test', 0x1004, 0x1008, 'anchor')['payload_offset'], 4)
        bss = uboot.region(code, 'bss', 0x1008, 0x1020, 'overlay', file_backed=False)
        self.assertIsNone(bss['payload_offset'])
        self.assertEqual(bss['length'], 24)
        with self.assertRaisesRegex(ValueError, 'outside'):
            uboot.region(code, 'ambiguous', 0x1008, 0x1020, 'unknown')


class Arithmetic(unittest.TestCase):
    def test_rel_table_and_unsupported_entry(self):
        code = blob([0, 0x1010, 0x1000, 23, 0x1004, (3 << 8) | 2])
        table = uboot.relocations(code, 0x1008, 0x1018, 0x1008)
        self.assertEqual(table['types'], {2: 1, 23: 1})
        self.assertEqual(table['skipped_types'], [2])
        self.assertEqual(table['count'], 2)
        self.assertIsNone(uboot.relocation_word(0x2000, 0x1000, 0x1004, 0x1010, (3 << 8) | 2))

    def test_rel_rejects_malformed_records(self):
        for address, info in ((0x1001, 23), (0x1008, 23), (0x1000, 0x117)):
            with self.subTest(address=address, info=info), self.assertRaisesRegex(ValueError, 'malformed'):
                uboot.relocations(blob([0, 0, address, info]), 0x1008, 0x1010, 0x1008)
        with self.assertRaisesRegex(ValueError, 'boundaries'):
            uboot.relocations(blob([0, 0, 0x1000, 23]), 0x1008, 0x100f, 0x1008)
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            uboot.relocations(blob([0, 0, 0x1000, 23, 0x1000, 23]), 0x1008, 0x1018, 0x1008)

    def test_relocation_arithmetic(self):
        self.assertEqual(uboot.relocation_word(0x1000, 0x2000, 0x2010, 0x200, 23),
                         (0x1010, 0xfffff200))
        self.assertEqual(uboot.relocation_word(0x50000040, 0x5000040, 0x5000060, 0x50000a0, 23),
                         (0x50000060, 0x500000a0))
        self.assertIsNone(uboot.relocation_word(0x1000, 0x1000, 0x1004, 0x1008, 23))
        for invalid in (-1, 1 << 32, 0x1001):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                uboot.relocation_word(invalid, 0x1000, 0x1004, 0x1008, 23)

    def test_reserve_reference_round_down_and_overflow(self):
        expected = dict(tlb=0x0fff0000, code=0x0ff05000, heap=0x0dec5000, bd=0x0dec4fb0,
                        gd=0x0dec4f08, fdt=0x0debff68, fdt_size=0x4fa0,
                        irq_sp=0x0debff50, sp=0x0debeb40)
        self.assertEqual(uboot.reserve_reference(0x10000000, 0xea344, 0x3f9c), expected)
        self.assertIsNone(uboot.reserve_reference(0x10000000, 0xea344, None)['fdt'])
        with self.assertRaisesRegex(ValueError, 'underflow'):
            uboot.reserve_reference(0x100000, 0xea344, 0x3f9c)
        with self.assertRaises(ValueError):
            uboot.reserve_reference(0x10000000, 0xea344, 1 << 32)
        with self.assertRaises(ValueError):
            uboot.down(0x1234, 3)

    def test_byte_changes_and_deterministic_serialization(self):
        record = uboot.changes(b'abcdefg', b'aBCdEfg')
        self.assertEqual(record['first_ranges'], [[1, 3], [4, 5]])
        self.assertEqual(record['changed_bytes'], 3)
        self.assertEqual(uboot.serial({'y': record, 'x': 1}), uboot.serial({'x': 1, 'y': record}))
        self.assertFalse(uboot.changes(b'abc', b'abcdef')['equal_length'])


FIRMWARE = os.environ.get('ATM_FIRMWARE_DIR')
SOURCES = os.environ.get('ATM_SOURCES_DIR')


@unittest.skipUnless(FIRMWARE, 'set ATM_FIRMWARE_DIR to the five pinned images')
class FirmwareBacked(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.paths = {name: Path(FIRMWARE) / (name + '.img') for name in uboot.RELEASES}
        cls.doc = uboot.build(cls.paths)

    def test_exact_evidence_and_identities(self):
        self.assertEqual(uboot.serial(self.doc), uboot.EVIDENCE.read_bytes())
        releases = self.doc['releases']
        expected = {
            'stock-221203': '64c1f45fe80f',
            'stock-221223': 'abafdff1c280',
            'stock-230309': 'e0fdd70d5e6f',
            'stock-20231014': 'f71fa81758d9',
            'koriki-v1.0': 'e0fdd70d5e6f',
        }
        self.assertEqual({name: row['payload_sha256'][:12] for name, row in releases.items()}, expected)
        self.assertEqual(releases['stock-230309']['container_sha256'], releases['koriki-v1.0']['container_sha256'])
        self.assertEqual(len(self.doc['executables']), 4)

    def test_startup_and_relocation_observations(self):
        digest = self.doc['releases']['koriki-v1.0']['payload_sha256']
        record = self.doc['executables'][digest]
        self.assertEqual(record['bounds']['crt'], 0x050036b4)
        self.assertEqual(record['bounds']['rel_end'], 0x050ad5e0)
        self.assertEqual(record['bounds']['bss_end'], 0x050ea384)
        self.assertEqual(record['relocations']['types'], {23: 6602})
        self.assertEqual(record['linux']['fdt_self_reserve_call'], 0x0500bc4c)
        self.assertEqual(record['linux']['final_lmb_reserve_call'], 0x050155e8)
        self.assertIsNone(record['relocations']['runtime_destination'])
        self.assertTrue(any(row['address'] == 0x05003f94 and row['access'] == 'write'
                            for row in record['fields']['gd']['0x34']['accesses']))
        early = self.doc['executables'][self.doc['releases']['stock-221203']['payload_sha256']]
        self.assertEqual(early['relocations']['count'], 6596)
        self.assertEqual(early['relocations']['extra_copied_bytes'], 4)

    def test_formula_against_independent_isolated_instruction_calls(self):
        # ROM, board startup, relocation and peripherals are outside these calls.
        # Synthetic 64 MiB top lets boot_chain's existing low RAM map hold all
        # destination writes. The measured interval is not a firmware boot.
        checked = set()
        for name in uboot.RELEASES:
            release = self.doc['releases'][name]
            digest = release['payload_sha256']
            if digest in checked:
                continue
            checked.add(digest)
            record = self.doc['executables'][digest]
            with self.paths[name].open('rb') as image:
                image.seek(release['payload_disk_offset'])
                ub = boot.Blob(image.read(release['size']), record['linked_base'], name)
            machine = boot.Emulator(boot._uboot_emu(ub))
            gd = 0x3e80000
            write = lambda offset, value: machine.uc.mem_write(gd + offset, struct.pack('<I', value))
            top = 0x04000000
            monitor = record['bounds']['bss_end'] - ub.base
            fdt = record['control_fdt']
            write(0x30, top)
            write(0x38, monitor)
            write(0x4c, fdt['address'])
            for label in ('round-top', 'reserve-tlb', 'reserve-monitor', 'reserve-heap',
                          'reserve-board-data', 'reserve-global-data', 'reserve-control-fdt', 'reserve-stacks'):
                fn = record['function_landmarks'][label]['address']
                self.assertTrue(machine.call(fn, extra_regs={9: gd}), (name, label, machine.error))
            with self.subTest(name=name):
                expected = uboot.reserve_reference(top, monitor, fdt['size'])
                self.assertEqual({key: machine.u32(gd + offset) for key, offset in
                                  [('tlb', 0xa0), ('code', 0x30), ('bd', 0),
                                   ('gd', 0x48), ('fdt', 0x50), ('fdt_size', 0x54),
                                   ('irq_sp', 0x3c), ('sp', 0x40)]},
                                 {key: value for key, value in expected.items() if key != 'heap'})


@unittest.skipUnless(SOURCES, 'set ATM_SOURCES_DIR to the pinned source snapshots')
class PinnedSources(unittest.TestCase):
    def test_all_source_files_reproduce(self):
        self.assertEqual(uboot.verify_sources(Path(SOURCES)), 27)
