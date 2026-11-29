"""Relocation and runtime-initialization tests.

Firmware-free tests execute a hand-assembled copy of the original relocation
routine under Unicorn and compare it with the independent reference model,
and exercise each peripheral model. Evidence tests check the committed
structured evidence. Firmware-backed tests replay live checkpoints and tamper
with live state.
"""
import json
import os
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

import relocation_reference as ref
import uboot_runtime_models as models

FW = os.environ.get('ATM_FIRMWARE_DIR')
FULL = os.environ.get('ATM_RELOCATION_FULL')
EVIDENCE = Path(__file__).resolve().parents[1] / 'evidence/firmware/uboot-relocation.json'

# The firmware routine at relocate+0x00..+0x50 with its four literal words.
ROUTINE = [0xE59F104C, 0xE0504001, 0x0A000010, 0xE59F2044, 0xE8B10C00, 0xE8A00C00, 0xE1510002, 0x3AFFFFFB,
           0xE59F2034, 0xE59F3034, 0xE8B20003, 0xE20110FF, 0xE3510017, 0x1A000003, 0xE0800004, 0xE5901000,
           0xE0811004, 0xE5801000, 0xE1520003, 0x3AFFFFF5, 0xE12FFF1E]
CODE = 0x00100000


def image(base, words, records, tail=b''):
    """Synthetic linked image: data words, a Rel table immediately after, then tail bytes."""
    data = b''.join(struct.pack('<I', w) for w in words)
    rel_start = base + len(data)
    table = b''.join(struct.pack('<II', o, i) for o, i in records)
    return data + table + tail, base + len(data), rel_start, rel_start + len(table)


def run_routine(blob, base, copy_end, rel_start, rel_end, destination, extra=None):
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_MEM_WRITE
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_LR, UC_ARM_REG_PC
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(CODE, 0x1000)
    code = b''.join(struct.pack('<I', w) for w in ROUTINE) + struct.pack('<4I', base, copy_end, rel_start, rel_end)
    uc.mem_write(CODE, code)
    pages = set()
    for start in (base, destination):
        pages.update(range(start & ~0xfff, (start + len(blob) + 0x1fff) & ~0xfff, 0x1000))
    for page in sorted(pages):
        uc.mem_map(page, 0x1000)
    if extra:
        for address, data in extra:
            uc.mem_write(address, data)
    uc.mem_write(base, blob)
    writes = []
    uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, a, ad, s, v, x: writes.append((u.reg_read(UC_ARM_REG_PC), ad, v)))
    uc.reg_write(UC_ARM_REG_R0, destination)
    uc.reg_write(UC_ARM_REG_LR, CODE + 0x800)
    uc.emu_start(CODE, CODE + 0x800)
    return uc, writes


def inputs(blob, base, copy_end, rel_start, rel_end, destination, **kw):
    return ref.Inputs(base=base, copy_end=copy_end, rel_start=rel_start, rel_end=rel_end, bss_start=copy_end,
                      bss_end=rel_end + 0x40, destination=destination, image=blob, continuation=base + 0x10,
                      capacity=1 << 32, monitor_extent=rel_end + 0x40 - base, **kw)


class RoutineEncoding(unittest.TestCase):
    def test_hand_assembly_decodes_to_the_profiled_firmware_instructions(self):
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
        code = b''.join(struct.pack('<I', w) for w in ROUTINE)
        rows = [(i.mnemonic, i.op_str) for i in Cs(CS_ARCH_ARM, CS_MODE_ARM).disasm(code, 0)]
        self.assertEqual(rows[4], ('ldm', 'r1!, {sl, fp}'))
        self.assertEqual(rows[5], ('stm', 'r0!, {sl, fp}'))
        self.assertEqual(rows[11], ('and', 'r1, r1, #0xff'))
        self.assertEqual(rows[12], ('cmp', 'r1, #0x17'))
        self.assertEqual(rows[17], ('str', 'r1, [r0]'))
        self.assertEqual(rows[20], ('bx', 'lr'))


class ReferenceAgainstExecution(unittest.TestCase):
    """The reference never sees emulator output; both consume the same synthetic inputs."""

    def check(self, words, records, destination, *, base=0x20000040, tail=b'\0' * 16):
        blob, copy_end, rel_start, rel_end = image(base, words, records, tail)
        prediction = ref.predict(inputs(blob, base, copy_end, rel_start, rel_end, destination))
        uc, writes = run_routine(blob, base, copy_end, rel_start, rel_end, destination)
        transfer = prediction['transfer'][1] - base if not prediction['zero_delta'] else 0
        if transfer:
            self.assertEqual(ref.sha(bytes(uc.mem_read(destination, transfer))), prediction['relocated_sha256'])
        fix = [(a, v) for pc, a, v in writes if pc == CODE + 0x44]
        self.assertEqual(fix, prediction['writes'])
        return prediction, uc, writes

    def test_copy_rounding_transfers_one_extra_word(self):
        words = [0x20000040 + 4 * i for i in range(5)]          # 20 bytes: not a multiple of 8
        records = [(0x20000040 + 4 * i, 23) for i in range(5)]
        p, uc, writes = self.check(words, records, 0x30000000)
        self.assertEqual((p['iterations'], p['extra_bytes']), (3, 4))
        copy = [a for pc, a, _ in writes if pc == CODE + 0x14]
        self.assertEqual(max(copy) + 4, 0x30000000 + 24)
        # The extra word is the first record's r_offset field.
        self.assertEqual(bytes(uc.mem_read(0x30000014, 4)), struct.pack('<I', 0x20000040))

    def test_negative_delta_wraps_modulo_2_32(self):
        words = [0x20000040, 0xfffffff0, 0x20000050, 7]
        records = [(0x20000040, 23), (0x20000044, 23), (0x20000048, 23)]
        p, uc, _ = self.check(words, records, 0x00001000)
        delta = (0x1000 - 0x20000040) % (1 << 32)
        self.assertEqual(p['delta'], delta)
        self.assertEqual(struct.unpack('<I', bytes(uc.mem_read(0x1004, 4)))[0], (0xfffffff0 + delta) % (1 << 32))

    def test_unsupported_type_is_skipped_and_symbol_index_is_applied(self):
        words = [0x20000040, 0x20000044, 0x20000048]
        records = [(0x20000040, 23), (0x20000044, 2), (0x20000048, 5 << 8 | 23)]
        p, uc, _ = self.check(words, records, 0x30000000)
        kinds = [row['classification'] for row in p['records']]
        self.assertEqual(kinds, ['applied', 'skipped-by-firmware-type', 'applied-but-guarded'])
        self.assertIn('nonzero-symbol-index', p['records'][2]['guards'])
        self.assertEqual(struct.unpack('<I', bytes(uc.mem_read(0x30000004, 4)))[0], 0x20000044)

    def test_duplicate_record_double_applies_and_leaves_the_other_word_linked(self):
        words = [0x20000040, 0x20000044]
        records = [(0x20000040, 23), (0x20000040, 23)]
        p, uc, _ = self.check(words, records, 0x30000000)
        delta = 0x30000000 - 0x20000040
        self.assertEqual(p['duplicate_targets'], 1)
        self.assertEqual(struct.unpack('<2I', bytes(uc.mem_read(0x30000000, 8))), (0x20000040 + 2 * delta, 0x20000044))

    def test_zero_delta_returns_without_copy_or_fixup(self):
        words = [0x20000040]
        p, uc, writes = self.check(words, [(0x20000040, 23)], 0x20000040)
        self.assertTrue(p['zero_delta'])
        self.assertEqual(writes, [])

    def test_forward_overlap_is_not_memmove(self):
        words = list(range(1, 17))
        blob, copy_end, rel_start, rel_end = image(0x20000040, words, [(0x20000040, 0)])
        destination = 0x20000048
        prediction = ref.predict(inputs(blob, 0x20000040, copy_end, rel_start, rel_end, destination))
        uc, _ = run_routine(blob, 0x20000040, copy_end, rel_start, rel_end, destination)
        live = bytes(uc.mem_read(destination, 64))
        self.assertTrue(prediction['source_overwritten'])
        self.assertEqual(ref.sha(live), prediction['copied_sha256'])
        self.assertNotEqual(live, struct.pack('<16I', *words))      # memmove would preserve the sequence

    def test_misaligned_and_out_of_range_targets_are_guarded(self):
        words = [0x20000040, 0x20000044]
        blob, copy_end, rel_start, rel_end = image(0x20000040, words, [(0x20000042, 23), (0x20100000, 23)])
        p = ref.predict(inputs(blob, 0x20000040, copy_end, rel_start, rel_end, 0x30000000))
        self.assertIn('misaligned-target', p['records'][0]['guards'])
        self.assertEqual(p['records'][1]['classification'], 'not-predictable-outside-model')

    def test_bss_store_count_and_iterations(self):
        self.assertEqual(ref.bss_stores(0x100, 0x100), 0)
        self.assertEqual(ref.bss_stores(0x100, 0x109), 3)
        self.assertEqual(ref.copy_iterations(0x40, 0x41), 1)
        self.assertEqual(ref.copy_iterations(0x40, 0x40), 1)   # do-while: one copy even when empty
        with self.assertRaises(ValueError):
            ref.bss_stores(0x101, 0x200)


class Models(unittest.TestCase):
    def test_crc7_matches_the_sd_specification_vector(self):
        self.assertEqual(models.crc7(bytes([0x40, 0, 0, 0, 0])), 0x4a)      # CMD0
        self.assertEqual(models.crc7(bytes([0x51, 0, 0, 0, 0])), 0x2a)      # CMD17, argument 0

    def test_i2c_pmic_framing_and_explicit_unknown_registers(self):
        class Pmic:
            regs, log = {0x32: 0x1bc0}, []

            def read(self, r):
                return self.regs[r]

            def write(self, r, v):
                self.regs[r] = v
        pmic = models.Atc260xPmic(Pmic(), hypotheses={0x40: 0})
        bus = models.OwlI2C(0xb0174000, {0x65: pmic})
        bus.write(0xb0174024, 2)
        for byte in (0xca, 0x32, 0xcb):
            bus.write(0xb0174010, byte)
        bus.write(0xb0174018, 0x8f31 | 2 << 1)
        self.assertEqual(bus.read(0xb0174020) & 1, 1)
        self.assertEqual([bus.read(0xb0174014), bus.read(0xb0174014)], [0x1b, 0xc0])
        for byte in (0xca, 0x11, 0xe8, 0x4e):
            bus.write(0xb0174010, byte)
        bus.write(0xb0174018, 0x8d01 | 2 << 1)
        self.assertEqual(pmic.pmic.regs[0x11], 0xe84e)
        for byte in (0xca, 0x40, 0xcb):
            bus.write(0xb0174010, byte)
        bus.write(0xb0174018, 0x8f31 | 2 << 1)
        self.assertEqual(pmic.hypothesis_reads, [0x40])
        for byte in (0xca, 0x55, 0xcb):
            bus.write(0xb0174010, byte)
        with self.assertRaises(models.Unmodeled):
            bus.write(0xb0174018, 0x8f31 | 2 << 1)
        bus.write(0xb0174010, 0x20 << 1)
        bus.write(0xb0174018, 0x8c03)
        self.assertEqual(bus.read(0xb0174020) & 2, 2)       # unknown slave NACK

    def test_sd_card_enumeration_capacity_and_dma_read(self):
        class Disk:
            size = 1 << 30

            def sectors(self, lba, count):
                return bytes([lba & 0xff]) * (512 * count)
        written = []
        dma = models.OwlDma(lambda a, d: written.append((a, d)))
        host = models.OwlSdHost(2, 0xb0238000, models.BackedSdCard(Disk(), Disk.size))
        empty = models.OwlSdHost(0, 0xb0230000, None)

        def command(h, index, arg, mode):
            h.write(h.base + models.SD_CMD, index, dma)
            h.write(h.base + models.SD_ARG, arg, dma)
            h.write(h.base + models.SD_CTL, models.SD_CTL_TS | mode, dma)
            self.assertFalse(h.read(h.base + models.SD_CTL) & models.SD_CTL_TS)
            if h.card is None or mode == 0:
                return None
            # The driver reads RSPBUF0/1 for short responses and RSPBUF0..3 for R2.
            return [h.read(h.base + off) for off in models.SD_RSPBUF[:4 if mode == 2 else 2]]
        command(empty, 8, 0x1aa, 1)
        self.assertTrue(empty.read(empty.base + models.SD_STATE) & models.SD_STATE_CLNR)
        command(host, 0, 0, 0)
        r = command(host, 8, 0x1aa, 1)
        self.assertEqual((r[1] << 24 | r[0] >> 8) & 0xfff, 0x1aa)
        command(host, 55, 0, 1)
        r = command(host, 41, 0x40ff8000, 1)
        self.assertEqual((r[1] << 24 | r[0] >> 8) & 0xffffffff, 0xc0ff8000)   # u32 response[0]
        command(host, 2, 0, 2)
        command(host, 3, 0, 1)
        csd = command(host, 9, 0x12340000, 2)
        response = [csd[3], csd[2], csd[1], csd[0]]
        c_size = (response[1] & 0x3f) << 16 | (response[2] & 0xffff0000) >> 16
        self.assertEqual((c_size + 1) * 512 * 1024, 1 << 30)       # U-Boot 2015.04 high-capacity formula
        dma.write(models.DMA_BASE + models.DMA_MODE, models.READ_DMA_MODES[2])
        dma.write(models.DMA_BASE + models.DMA_SRC, 0xb0238000 + models.SD_DAT)
        dma.write(models.DMA_BASE + models.DMA_DST, 0x1000)
        dma.write(models.DMA_BASE + models.DMA_FRAME_LEN, 2)
        dma.write(models.DMA_BASE + models.DMA_FRAME_CNT, 512)
        dma.write(models.DMA_BASE + models.DMA_START, 1)
        host.write(host.base + models.SD_BLK_NUM, 2, dma)
        host.write(host.base + models.SD_BLK_SIZE, 512, dma)
        command(host, 18, 7, 4)
        self.assertEqual(written[0][0], 0x1000)
        self.assertEqual(written[0][1], bytes([7]) * 1024)
        self.assertEqual(dma.read(models.DMA_BASE + models.DMA_START) & 1, 0)
        with self.assertRaises(models.Unmodeled):
            command(host, 24, 7, 5)                                    # writes are a boundary

    def test_dma_rejects_unrelated_configuration(self):
        dma = models.OwlDma(lambda a, d: None)
        host = models.OwlSdHost(2, 0xb0238000, None)
        dma.write(models.DMA_BASE + models.DMA_START, 1)
        dma.write(models.DMA_BASE + models.DMA_MODE, models.READ_DMA_MODES[0])
        dma.write(models.DMA_BASE + models.DMA_SRC, 0xb0230000 + models.SD_DAT)
        with self.assertRaises(models.Unmodeled):
            dma.complete(host, bytes(512), dict(cmd=17, arg=0))
        with self.assertRaises(models.Unmodeled):
            dma.read(models.DMA_BASE + models.DMA_FRAME_CNT + 0x40)

    def test_power_gate_acknowledge_follows_power_bits(self):
        gate = models.SpsPowerGate()
        gate.write(gate.address, 1 << 9)
        self.assertEqual(gate.read(gate.address), 1 << 9 | 1 << 13)
        gate.write(gate.address, 0)
        self.assertEqual(gate.read(gate.address), 0)


class Classification(unittest.TestCase):
    def test_controls_are_not_reference_runs(self):
        import uboot_relocation as reloc
        import uboot_startup as startup
        self.assertEqual(startup.SCENARIOS['instruction-budget'].classification,
                         'continuous control with a restricted instruction budget')
        self.assertEqual(startup.SCENARIOS['sd2-reference'].classification,
                         'continuous reference under modeled hardware')
        for name, scenario in reloc.SCENARIOS.items():
            with self.subTest(name=name):
                if scenario.control:
                    self.assertNotEqual(scenario.classification, 'continuous reference under modeled hardware')
                elif name in reloc.REFERENCES:
                    self.assertEqual(scenario.classification, 'continuous reference under modeled hardware')
                else:
                    self.assertTrue(scenario.classification.startswith('continuous with'))
        self.assertEqual(reloc.SCENARIOS['instruction-budget'].classification, 'restricted instruction budget control')

    def test_coverage_merges_sequential_and_disjoint_spans(self):
        import uboot_relocation as reloc
        c = reloc.Coverage()
        for lo in range(0, 64, 4):
            c.add(lo, lo + 4)
        c.add(100, 104)
        c.add(96, 100)
        self.assertEqual(c.merged(), [[0, 64], [96, 104]])


@unittest.skipUnless(EVIDENCE.exists(), 'relocation evidence not generated')
class CommittedEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = json.loads(EVIDENCE.read_bytes())
        cls.releases = cls.doc['releases']

    def runs(self, names):
        for release, data in self.releases.items():
            for name in names:
                if name in data['scenarios']:
                    yield release, name, data['scenarios'][name]

    def test_every_reference_reaches_the_command_loop_with_verified_relocation(self):
        seen = 0
        for release, name, run in self.runs(('sd0-reference', 'sd2-reference')):
            with self.subTest(release=release, name=name):
                seen += 1
                self.assertEqual(run['classification'], 'continuous reference under modeled hardware')
                self.assertEqual(run['terminal']['outcome'], 'command-loop-entry')
                order = [row['name'] for row in self.doc['checkpoints']]
                self.assertEqual(sorted(run['checkpoints']), sorted(order))
                self.assertTrue(run['copy']['copy_matches_reference'] and run['copy']['source_preserved'])
                self.assertEqual(run['fixups']['mismatch_count'], 0)
                self.assertEqual(run['fixups']['consumed'], run['fixups']['records'])
                self.assertEqual(run['fixups']['write_set_sha256'], run['fixups']['expected_write_set_sha256'])
                self.assertTrue(run['bss_result']['zero'] and run['bss_result']['extra_copied_word_cleared'])
                self.assertEqual(run['text_differences']['unexplained_count'], 0)
                schedule = run['runtime_schedule']
                self.assertEqual([row['index'] for row in schedule], list(range(27)))
                self.assertTrue(all(row['returned'] == 0 for row in schedule))
                self.assertEqual(run['unfinished_slot']['index'], 27)
                heap = next(row for row in run['memory'] if row['region'] == 'runtime-heap')
                self.assertTrue(heap['zero_cleared'])
                parent = run['inherited_checkpoint']
                for record in (run['checkpoints'][name] for name in order):
                    self.assertEqual(record['parent'], parent)
                    parent = record['sha256']
        self.assertEqual(seen, 10)

    def test_record_counts_and_family_copy_bounds(self):
        families = {}
        for release, name, run in self.runs(('sd2-reference',)):
            families[release] = (run['fixups']['records'], run['copy']['extra_bytes'], run['copy']['transferred_bytes'])
        self.assertEqual(families['stock-221203'][:2], (6596, 4))
        self.assertEqual(families['stock-221223'][:2], (6596, 4))
        for release in ('stock-230309', 'stock-20231014', 'koriki-v1.0'):
            self.assertEqual(families[release][:2], (6602, 0))

    def test_controls_are_classified_and_never_reach_the_reference_boundary_by_accident(self):
        for release, name, run in self.runs(self.doc['scenario_definitions']):
            definition = self.doc['scenario_definitions'][name]
            if definition['control']:
                with self.subTest(release=release, name=name):
                    self.assertNotEqual(run['classification'], 'continuous reference under modeled hardware')
                    self.assertNotEqual(run['terminal']['outcome'], 'command-loop-entry')

    def test_128m_display_framebuffer_leaves_modeled_ram(self):
        # The display driver sizes memory from DMM 0xb0290028 with a 256 MiB floor.
        for release, name, run in self.runs(('128m',)):
            with self.subTest(release=release):
                self.assertEqual(run['terminal']['outcome'], 'out-of-bounds-access')
                self.assertEqual(run['terminal']['address'], 0x0fc00000)
                self.assertIn('relocated-bss-cleared', run['checkpoints'])
                self.assertEqual(run['unfinished_slot']['label'], 'stdio-devices')
        for release, name, run in self.runs(('512m',)):
            self.assertEqual(run['terminal']['outcome'], 'command-loop-entry')

    def test_reserved_and_initialized_memory_are_distinguished(self):
        for release, name, run in self.runs(('sd2-reference',)):
            regions = {row['region']: row for row in run['memory']}
            self.assertEqual(regions['page-table']['write_coverage_bytes'], 0x4000)
            self.assertFalse(regions['monitor-alignment-gap']['writes'])
            self.assertTrue(regions['relocated-bss']['fully_written'])


@unittest.skipUnless(FW, 'set ATM_FIRMWARE_DIR to the five pinned images')
class FirmwareBacked(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import uboot_relocation as reloc
        cls.reloc = reloc
        cls.doc = json.loads(EVIDENCE.read_bytes()) if EVIDENCE.exists() else None

    def test_relocation_milestone_replays_to_the_committed_identities(self):
        reloc = self.reloc
        for release in ('stock-221203', 'koriki-v1.0'):
            run = self.doc['releases'][release]['scenarios']['sd2-reference']
            expected = run['checkpoints']['relocated-bss-cleared']['sha256']
            with self.subTest(release=release):
                with reloc.replay(FW, release, 'sd2-reference', 'relocated-bss-cleared', expected) as (rt, record):
                    self.assertEqual(rt.h.reg('pc'), rt.rt(rt.r['bss_done']))
                    lo, hi = rt.bss_interval
                    self.assertEqual(bytes(rt.h.uc.mem_read(lo, hi - lo)), bytes(hi - lo))
                    if release == 'stock-221203':
                        # The extra copied word is the first record's r_offset and is cleared by BSS init.
                        self.assertEqual(rt.copy['extra_bytes'], 4)
                        first = struct.unpack('<I', bytes(rt.h.uc.mem_read(rt.r['rel_start'], 4)))[0]
                        self.assertEqual(rt.copy['extra_word_hex'], struct.pack('<I', first).hex())

    def test_tampered_identities_predecessors_and_state_are_rejected(self):
        reloc = self.reloc
        run = self.doc['releases']['koriki-v1.0']['scenarios']['sd2-reference']
        with self.assertRaisesRegex(reloc.BoundaryError, 'identity differs'):
            with reloc.replay(FW, 'koriki-v1.0', 'sd2-reference', 'relocation-entry', '0' * 64):
                self.fail('tampered identity accepted')
        for name, outcome in (('invalid-startup-checkpoint', 'invalid-startup-checkpoint'),
                              ('incorrect-predecessor', 'incorrect-predecessor')):
            result = reloc.observe(FW, 'koriki-v1.0', name)
            self.assertEqual(result['terminal']['outcome'], outcome)
        expected = run['checkpoints']['relocation-entry']['sha256']
        with reloc.replay(FW, 'koriki-v1.0', 'sd2-reference', 'relocation-entry', expected) as (rt, record):
            base = record['extended_sha256']
            self.assertEqual(reloc.state_digest(reloc.extended_state(rt.h, rt.models_state())), base)
            machine = rt.st.machine()
            rt.h.written_mmio.add(0xb0000ffc)
            self.assertEqual(rt.st.machine(), machine, 'startup identity does not bind the written-MMIO set')
            self.assertNotEqual(reloc.state_digest(reloc.extended_state(rt.h, rt.models_state())), base)
            rt.h.written_mmio.discard(0xb0000ffc)
            rt.i2c.regs[0x24] = 9
            self.assertNotEqual(reloc.state_digest(reloc.extended_state(rt.h, rt.models_state())), base)
            del rt.i2c.regs[0x24]
            rt.h.gpio.win += 1
            self.assertNotEqual(reloc.state_digest(reloc.extended_state(rt.h, rt.models_state())), base)
            rt.h.gpio.win -= 1
            rt.h.uc.mem_write(rt.r['rel_start'] + 4, b'\x02')
            self.assertNotEqual(rt.st.machine()['dram_sha256'], record['machine_summary']['dram_sha256'])

    def test_startup_extended_replay_matches_the_relocation_inheritance(self):
        import uboot_startup as startup
        reloc = self.reloc
        run = self.doc['releases']['koriki-v1.0']['scenarios']['sd2-reference']
        startup_doc = json.loads(startup.EVIDENCE.read_bytes())
        b = startup_doc['releases']['koriki-v1.0']['scenarios']['sd2-reference']['checkpoints'][startup.CHECKPOINTS[1]]
        self.assertEqual(run['inherited_checkpoint'], b['sha256'])
        with startup.replay_checkpoint(FW, 'koriki-v1.0', 'sd2-reference', startup.CHECKPOINTS[1], b['sha256'],
                                       run['inherited_extended_sha256']) as (machine, record):
            self.assertEqual(machine.reg('pc'), 0x05003708)
        with self.assertRaisesRegex(reloc.BoundaryError, 'extended'):
            with startup.replay_checkpoint(FW, 'koriki-v1.0', 'sd2-reference', startup.CHECKPOINTS[1], b['sha256'],
                                           '0' * 64):
                self.fail('tampered extended identity accepted')

    @unittest.skipUnless(FULL, 'set ATM_RELOCATION_FULL=1 to regenerate the complete relocation evidence')
    def test_regenerate_evidence(self):
        reloc = self.reloc
        data = reloc.evidence_bytes(reloc.build(FW, jobs=int(os.environ.get('ATM_RELOCATION_JOBS', '4'))))
        self.assertEqual(data, EVIDENCE.read_bytes())


if __name__ == '__main__':
    unittest.main()
