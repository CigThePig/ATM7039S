"""Relocation and runtime-initialization tests.

Firmware-free tests execute a hand-assembled copy of the original relocation
routine under Unicorn and compare it with the independent reference model,
and exercise each peripheral model. Evidence tests check the committed
structured evidence. Firmware-backed tests replay live checkpoints and tamper
with live state.
"""
import contextlib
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


def run_routine(blob, base, copy_end, rel_start, rel_end, destination, extra=None, pages=()):
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_MEM_WRITE
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_LR, UC_ARM_REG_PC
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(CODE, 0x1000)
    code = b''.join(struct.pack('<I', w) for w in ROUTINE) + struct.pack('<4I', base, copy_end, rel_start, rel_end)
    uc.mem_write(CODE, code)
    extra_pages, pages = pages, set()
    for start in (base, destination):
        pages.update(range(start & ~0xfff, (start + len(blob) + 0x1fff) & ~0xfff, 0x1000))
    for page in sorted(pages | set(extra_pages)):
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
    bss_end = max(rel_end, copy_end) + 0x40
    return ref.Inputs(base=base, copy_end=copy_end, rel_start=rel_start, rel_end=rel_end, bss_start=copy_end,
                      bss_end=bss_end, destination=destination, image=blob, continuation=base + 0x10,
                      capacity=1 << 32, monitor_extent=bss_end - base, **kw)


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
        # Format 1 called this in-RAM target "not-predictable" because it left the reference's own host buffer.
        # The firmware applies it; its input word is simply unknown to the static reference.
        self.assertEqual(p['records'][1]['classification'], 'applied-unknown-input')
        self.assertIn('outside-reserved-monitor', p['records'][1]['guards'])
        self.assertEqual(p['unpredictable_writes'], [0x20100000 + 0x30000000 - 0x20000040])

    def test_bss_store_count_and_iterations(self):
        self.assertEqual(ref.bss_stores(0x100, 0x100), 0)
        self.assertEqual(ref.bss_stores(0x100, 0x109), 3)
        self.assertEqual(ref.copy_iterations(0x40, 0x41), 1)
        self.assertEqual(ref.copy_iterations(0x40, 0x40), 1)   # do-while: one copy even when empty
        with self.assertRaises(ValueError):
            ref.bss_stores(0x101, 0x200)


class Intervals(unittest.TestCase):
    """Half-open interval semantics used by the reference verifier and the runtime observer."""

    def test_access_coverage_at_and_across_each_boundary(self):
        import intervals as iv
        lo, hi = 0x1000, 0x2000
        cases = [(0x1000, 4, True, 'inside'),            # first byte
                 (0x1ffc, 4, True, 'inside'),            # ends exactly at the exclusive end
                 (0x0ffe, 4, False, 'crosses-lower-boundary'),
                 (0x1ffe, 4, False, 'crosses-upper-boundary'),
                 (0x2000, 4, False, 'entirely-above'),
                 (0x0ff0, 4, False, 'entirely-below'),
                 (0x0ffc, 0x1008, False, 'spans-both-boundaries'),
                 (0x2000, 0, True, 'empty-inside'),      # zero length on the exclusive end touches no byte
                 (0x2001, 0, False, 'empty-outside')]
        for start, size, covered, kind in cases:
            with self.subTest(start=hex(start), size=size):
                self.assertEqual(iv.covers(lo, hi, start, size), covered)
                self.assertEqual(iv.classify_access(lo, hi, start, size), kind)
        self.assertTrue(iv.inside(lo, hi, 0x1fff))
        self.assertFalse(iv.inside(lo, hi, 0x2000))
        with self.assertRaises(iv.IntervalError):
            iv.covers(lo, hi, 0x1000, -1)
        with self.assertRaises(iv.IntervalError):
            iv.check_interval(0x2000, 0x1000)               # reversed is not empty
        self.assertEqual(iv.check_interval(0x10, 0x10), (0x10, 0x10))
        self.assertTrue(iv.wraps32(0xfffffffe, 4))
        self.assertFalse(iv.wraps32(0xfffffffc, 4))
        self.assertEqual(iv.split(0, 0x30, [0x10, 0x20, 0x40]), [(0, 0x10), (0x10, 0x20), (0x20, 0x30)])

    def test_format_1_bounds_expression_accepted_an_access_beyond_the_span(self):
        """Documents the defect: ``not 0 <= o and o + size <= n`` is ``(not 0 <= o) and ...``."""
        o, size, n = 12, 8, 16
        self.assertFalse(not 0 <= o and o + size <= n)           # format 1 test: accepted
        self.assertTrue(not (0 <= o and o + size <= n))          # intended test: rejected
        memory = bytearray(n)
        memory[20:28] = bytes(8)
        self.assertEqual(len(memory), 24)                       # slice assignment silently grew the buffer
        self.assertTrue(all(bytearray(n)[20:24]))               # and an empty "known" slice reads as known


class ReferenceMemory(unittest.TestCase):
    def test_loaded_and_written_bytes_are_known_and_unloaded_bytes_are_not(self):
        m = ref.SparseMemory()
        m.load(0x1ffe, b'abcd')                                 # crosses a page boundary
        self.assertEqual(m.read(0x1ffe, 4), (b'abcd', True))
        self.assertEqual(m.read(0x1ffc, 4), (b'\0\0ab', False))  # partial page: first two bytes unknown
        self.assertEqual(m.read(0x5000, 2), (b'\0\0', False))     # untouched page
        m.write(0x5000, b'\0\0')
        self.assertEqual(m.read(0x5000, 2), (b'\0\0', True))      # a stored zero is distinguishable from unknown
        m.write(0x5004, b'xy', known=False)
        self.assertFalse(m.is_known(0x5004, 2))

    def test_accesses_crossing_the_32_bit_boundary_are_rejected_not_wrapped(self):
        m = ref.SparseMemory()
        m.write(0xfffffffc, b'1234')
        with self.assertRaises(ValueError):
            m.read(0xfffffffe, 4)
        with self.assertRaises(ValueError):
            m.write(0xffffffff, b'12')
        with self.assertRaises(ValueError):
            m.read(-4, 4)

    def test_page_bound_limits_host_allocation(self):
        m = ref.SparseMemory(max_pages=2)
        m.write(0, b'x')
        m.write(0x1000, b'x')
        with self.assertRaises(ref.NotPredictable):
            m.write(0x2000, b'x')


class CorrectedReference(unittest.TestCase):
    """Issue 1 regressions: each case also executes the original instructions under Unicorn."""
    base = 0x20000040
    dest = 0x30000000

    def predict_and_run(self, words, records, *, bss=0x40, pages=(), preexisting=None, tail=b'\0' * 16):
        blob, copy_end, rel_start, rel_end = image(self.base, words, records, tail)
        kw = dict(preexisting=preexisting) if preexisting is not None else {}
        ins = ref.Inputs(base=self.base, copy_end=copy_end, rel_start=rel_start, rel_end=rel_end,
                         bss_start=copy_end, bss_end=copy_end + bss, destination=self.dest, image=blob,
                         continuation=self.base + 0x10, capacity=0x40000000,
                         monitor_extent=copy_end + bss - self.base, **kw)
        prediction = ref.predict(ins)
        extra = [(self.dest, preexisting)] if preexisting is not None else None
        uc, writes = run_routine(blob, self.base, copy_end, rel_start, rel_end, self.dest, extra=extra, pages=pages)
        fixes = [(a, v) for pc, a, v in writes if pc == CODE + 0x44]
        return prediction, uc, fixes, copy_end

    def test_target_in_runtime_bss_is_flagged_outside_the_copied_image(self):
        words = [0x20000040, 0x20000044]
        # r_offset into the linked BSS (copy_end + 0x10): inside the reserved monitor, outside initialized bytes.
        blob, copy_end, _, _ = image(self.base, words, [(0, 23)])
        p, uc, fixes, copy_end = self.predict_and_run(words, [(0x20000040, 23), (copy_end + 0x18, 23)])
        row = p['records'][1]
        self.assertEqual(row['guards'], ['outside-copied-image'])   # format 1 recorded no guard here
        self.assertEqual(row['target_region'], 'runtime-bss')
        target = row['runtime_patch_address']
        # The original routine still stores there; the reference predicts the store, not its unknown input.
        self.assertIn(target, [a for a, _ in fixes])
        self.assertEqual(row['classification'], 'applied-unknown-input')
        self.assertEqual(p['unpredictable_writes'], [target])
        self.assertEqual(p['writes'], fixes[:1])

    def test_target_above_the_monitor_is_flagged(self):
        words = [0x20000040]
        p, uc, fixes, _ = self.predict_and_run(words, [(0x20003000, 23)], pages=((0x30003000 - 0x40) & ~0xfff,))
        row = p['records'][0]
        self.assertEqual(row['guards'][0], 'outside-reserved-monitor')   # format 1 missed targets above the end
        self.assertEqual([a for a, _ in fixes], [row['runtime_patch_address']])

    def test_known_preexisting_destination_bytes_make_bss_targets_predictable(self):
        words = [0x20000040, 0x20000044]
        blob, copy_end, _, _ = image(self.base, words, [(0, 23)])
        tail_target = copy_end + 0x18
        before = bytes(range(0x40)) * 2
        p, uc, fixes, _ = self.predict_and_run(words, [(tail_target, 23)], preexisting=before)
        row = p['records'][0]
        self.assertEqual(row['classification'], 'applied-but-guarded')
        self.assertEqual(p['writes'], fixes)

    def test_misaligned_target_is_applied_and_guarded(self):
        words = [0x20000040, 0x20000044]
        p, uc, fixes, _ = self.predict_and_run(words, [(0x20000042, 23)])
        row = p['records'][0]
        self.assertIn('misaligned-target', row['guards'])
        self.assertEqual(row['classification'], 'applied-but-guarded')
        self.assertEqual(p['writes'], fixes)

    def test_target_beyond_modeled_ram_is_not_manufactured(self):
        words = [0x20000040]
        blob, copy_end, rel_start, rel_end = image(self.base, words, [(0x30000000, 23)])
        ins = inputs(blob, self.base, copy_end, rel_start, rel_end, self.dest)
        ins.capacity = 0x38000000
        p = ref.predict(ins)
        row = p['records'][0]
        self.assertEqual(row['runtime_patch_address'], 0x30000000 + self.dest - self.base)
        self.assertIn('outside-modeled-ram', row['guards'])
        self.assertEqual(row['classification'], 'not-predictable-outside-model')
        self.assertEqual(p['writes'], [])

    def test_target_crossing_the_32_bit_boundary(self):
        words = [0x20000040]
        r_offset = (0xfffffffe - (self.dest - self.base)) % (1 << 32)
        blob, copy_end, rel_start, rel_end = image(self.base, words, [(r_offset, 23)])
        p = ref.predict(inputs(blob, self.base, copy_end, rel_start, rel_end, self.dest))
        row = p['records'][0]
        self.assertEqual(row['runtime_patch_address'], 0xfffffffe)
        self.assertIn('crosses-32-bit-boundary', row['guards'])
        self.assertEqual(row['classification'], 'not-predictable-outside-model')

    def test_malformed_table_bounds_follow_the_do_while_walk(self):
        words = [0x20000040, 0x20000044]
        blob, copy_end, rel_start, rel_end = image(self.base, words, [(0x20000040, 23), (0x20000044, 23)])
        for end, walked in ((rel_end + 4, 3), (rel_start, 1), (rel_start - 0x100, 1), (rel_end - 4, 2)):
            with self.subTest(end=hex(end)):
                p = ref.predict(inputs(blob, self.base, copy_end, rel_start, end, self.dest))
                self.assertEqual(len(p['records']), walked)
                uc, writes = run_routine(blob, self.base, copy_end, rel_start, end, self.dest)
                self.assertEqual([(a, v) for pc, a, v in writes if pc == CODE + 0x44], p['writes'])

    def test_backward_overlap_copy_matches_execution(self):
        words = list(range(0x100, 0x110))
        blob, copy_end, rel_start, rel_end = image(self.base, words, [(self.base, 0)])
        destination = self.base - 8
        p = ref.predict(inputs(blob, self.base, copy_end, rel_start, rel_end, destination))
        uc, _ = run_routine(blob, self.base, copy_end, rel_start, rel_end, destination,
                            pages=((destination & ~0xfff),))
        self.assertTrue(p['source_overwritten'])
        self.assertEqual(ref.sha(bytes(uc.mem_read(destination, p['transfer'][1] - self.base))), p['copied_sha256'])

    def test_extreme_bounds_are_rejected_in_closed_form_without_host_work(self):
        import time
        start = time.monotonic()
        blob, copy_end, rel_start, rel_end = image(self.base, [0], [(self.base, 23)])
        with self.assertRaises(ref.NotPredictable) as error:      # 4 GiB transfer
            ref.predict(inputs(blob, self.base, 0xffffff00, rel_start, rel_end, self.dest))
        self.assertEqual(error.exception.classification, 'host-resource-bound')
        with self.assertRaises(ref.NotPredictable) as error:      # pointer wraps before reaching the bound
            ref.loop_count(0x10, 0xfffffffc, 8)
        self.assertEqual(error.exception.classification, 'non-terminating-loop')
        # A destination far from the source no longer allocates a span covering both.
        far = ref.predict(inputs(blob, 0x00000040, 0x44, 0x48, 0x50, 0xfff00000))
        self.assertEqual(far['destination_interval'][0], 0xfff00000)
        with self.assertRaises(ValueError):
            ref.predict(inputs(blob, self.base, copy_end, rel_start, rel_end, 1 << 32))
        self.assertLess(time.monotonic() - start, 5)

    def test_loop_counts_match_the_unsigned_do_while_loops(self):
        def brute(start, bound, stride):
            n, p = 0, start
            while True:
                n += 1
                p = (p + stride) % (1 << 32)
                if not p < bound:
                    return n
        for start, bound in ((0x40, 0x40), (0x40, 0x41), (0x40, 0x48), (0x40, 0x49), (0x40, 0x1000),
                             (0xfffffffc, 0x10), (0xfffffff8, 0x0), (0x1000, 0x40)):
            with self.subTest(start=hex(start), bound=hex(bound)):
                self.assertEqual(ref.loop_count(start, bound, 8), brute(start, bound, 8))
        self.assertEqual(ref.bss_stores(0xfffffff0, 0xfffffffc), 3)
        with self.assertRaises(ref.NotPredictable):
            ref.bss_stores(0xfffffff0, 0xfffffffd)                   # r0 reaches 2**32, wraps to 0, never ends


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


class FakeUc:
    def __init__(self):
        self.stops = 0

    def emu_stop(self):
        self.stops += 1


class FakeLoader:
    def __init__(self, pc=0x0ff10000):
        self.uc, self.pc, self.regs = FakeUc(), pc, {}

    def reg(self, name):
        return self.pc


def bare_runtime(**attributes):
    """A Runtime with only the attributes a unit under test reads (no firmware, no emulator)."""
    import uboot_relocation as reloc
    rt = reloc.Runtime.__new__(reloc.Runtime)
    rt.h, rt.terminal, rt.delta, rt.dest, rt.extent = FakeLoader(), None, 0x0af05000 - 0x40, 0x0ff05000, 0x100000
    rt.phase, rt.blocks = 'relocation', 7
    for key, value in attributes.items():
        setattr(rt, key, value)
    return rt


class MmioWriteWidth(unittest.TestCase):
    """Review issue 4: writes to word-register models get the same width and alignment rule as reads."""

    def runtime(self):
        import hashlib
        from collections import Counter
        sps = models.SpsPowerGate()
        rt = bare_runtime(devices=[sps], sps=sps, mmio_rows=Counter(), mmio_first={}, mmio_trace=hashlib.sha256(),
                          active=None, console=bytearray(), phase='relocated')
        return rt, sps

    def test_sub_word_and_unaligned_writes_stop_without_updating_the_model(self):
        for address, size in ((0xb01b0100, 2), (0xb01b0100, 1), (0xb01b0101, 1), (0xb01b0102, 2)):
            with self.subTest(address=hex(address), size=size):
                rt, sps = self.runtime()
                rt.mmio_write(rt.h.uc, None, address, size, 0x200, None)
                self.assertEqual((rt.terminal['outcome'], rt.terminal['model_updated']), ('unmodeled-peripheral', False))
                self.assertEqual((sps.value, sps.writes), (0, []))
                self.assertEqual(rt.h.uc.stops, 1)

    def test_word_write_still_reaches_the_model(self):
        rt, sps = self.runtime()
        rt.mmio_write(rt.h.uc, None, 0xb01b0100, 4, 1 << 9, None)
        self.assertIsNone(rt.terminal)
        self.assertEqual(sps.value, (1 << 9) | (1 << 13))         # power bit set, acknowledge follows


class TerminalRecords(unittest.TestCase):
    def test_reserved_fields_cannot_be_overwritten_and_details_survive(self):
        rt = bare_runtime()
        rt.stop('unexpected-relocation-write', address=0x10, pc=0x1234, store_pc=0x5678, phase='x')
        t = rt.terminal
        self.assertEqual((t['outcome'], t['pc'], t['phase'], t['blocks']), ('unexpected-relocation-write', 0x0ff10000,
                                                                              'relocation', 7))
        self.assertEqual((t['detail_pc'], t['detail_phase'], t['store_pc']), (0x1234, 'x', 0x5678))
        self.assertEqual(t['reserved_field_conflicts'], ['pc', 'phase'])
        self.assertEqual(rt.h.uc.stops, 1)

    def test_first_failure_is_preserved(self):
        rt = bare_runtime()
        rt.stop('out-of-bounds-access', address=0x20000000)
        rt.stop('emulator-fault', detail='secondary')
        self.assertEqual(rt.terminal['outcome'], 'out-of-bounds-access')
        self.assertEqual(rt.terminal['subsequent_stops'], [dict(outcome='emulator-fault')])
        self.assertEqual(rt.h.uc.stops, 2)

    def test_stop_before_the_observer_is_installed(self):
        import uboot_relocation as reloc
        rt = reloc.Runtime.__new__(reloc.Runtime)
        rt.h, rt.terminal, rt.delta, rt.dest, rt.extent = FakeLoader(), None, 0, 0, 0
        rt.stop('invalid-relocation-profile', detail='before _install')
        self.assertEqual((rt.terminal['phase'], rt.terminal['blocks']), ('policy-transition', 0))

    def test_access_state_follows_mapped_pages(self):
        rt = bare_runtime()
        rt.h.dram_pages = {0x1000}
        self.assertEqual(rt._access_state(0x1ffc, 4), 'committed')
        self.assertEqual(rt._access_state(0x1ffe, 4), 'partially-committed')
        self.assertEqual(rt._access_state(0x3000, 4), 'not-committed')


class UnicornSemantics(unittest.TestCase):
    """Pins the emulator behaviour the runtime observer's terminal records depend on."""

    def machine(self, words, size=0x10000):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM
        from unicorn.arm_const import UC_CPU_ARM_CORTEX_A15
        uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        uc.mem_map(0, size)
        uc.mem_write(0x100, b''.join(struct.pack('<I', w) for w in words))
        return uc

    def store(self, address, insn=0xE5801000):
        # ldr r0, =address ; <insn> ; b .
        return self.machine([0xE59F0008, insn, 0xEAFFFFFE, 0, address])

    def test_stop_in_code_hook_prevents_the_instruction(self):
        from unicorn import UC_HOOK_CODE
        from unicorn.arm_const import UC_ARM_REG_R1
        uc = self.store(0x2000)
        uc.reg_write(UC_ARM_REG_R1, 0x55)
        uc.hook_add(UC_HOOK_CODE, lambda u, a, s, x: u.emu_stop(), begin=0x104, end=0x104)
        uc.emu_start(0x100, 0x108)
        self.assertEqual(bytes(uc.mem_read(0x2000, 4)), bytes(4))

    def test_stop_in_write_hook_does_not_prevent_the_store(self):
        from unicorn import UC_HOOK_MEM_WRITE
        from unicorn.arm_const import UC_ARM_REG_R1, UC_ARM_REG_PC
        uc = self.store(0x2000)
        uc.reg_write(UC_ARM_REG_R1, 0x55)
        uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, ac, a, s, v, x: u.emu_stop())
        uc.emu_start(0x100, 0x108)
        self.assertEqual(bytes(uc.mem_read(0x2000, 4)), b'\x55\0\0\0')        # committed
        self.assertEqual(uc.reg_read(UC_ARM_REG_PC), 0x104)                 # PC still names the store

    def test_crossing_store_partially_commits_and_crossing_read_reaches_the_unmapped_handler(self):
        from unicorn import UC_HOOK_MEM_UNMAPPED, UcError
        from unicorn.arm_const import UC_ARM_REG_R1
        uc = self.store(0xfffe)
        uc.reg_write(UC_ARM_REG_R1, 0x11223344)
        seen = []
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, lambda u, ac, a, s, v, x: seen.append(a) or False)
        with self.assertRaises(UcError):
            uc.emu_start(0x100, 0x108)
        self.assertEqual(bytes(uc.mem_read(0xfffe, 2)), b'\x44\x33')         # in-range bytes committed
        self.assertEqual(seen[0], 0x10000)
        uc = self.store(0xfffe, insn=0xE5901000)                           # ldr r1, [r0] crossing the end
        seen = []
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, lambda u, ac, a, s, v, x: seen.append(a) or False)
        with self.assertRaises(UcError):
            uc.emu_start(0x100, 0x108)
        self.assertEqual(seen, [0x10000])

    def test_exceptions_in_hooks_propagate_out_of_emu_start(self):
        from unicorn import UC_HOOK_CODE

        def broken(u, a, s, x):
            raise TypeError('defect')
        uc = self.store(0x2000)
        uc.hook_add(UC_HOOK_CODE, broken, begin=0x104, end=0x104)
        with self.assertRaises(TypeError):
            uc.emu_start(0x100, 0x108)


class SnapshotIdentity(unittest.TestCase):
    """Checkpoint format 2 distinguishes states format 1 bound only by counts or not at all."""

    class Disk:
        size = 1 << 30
        identity = 'synthetic'

        def sectors(self, lba, count):
            return bytes(512 * count)

    def card(self):
        return models.BackedSdCard(self.Disk(), self.Disk.size)

    def runtime(self):
        import uboot_relocation as reloc

        class Pmic:
            regs, log = {0x32: 1}, []
        pmic = models.Atc260xPmic(Pmic(), hypotheses={0x40: 0})
        rt = bare_runtime(i2c=models.OwlI2C(0xb0174000, {0x65: pmic}), pmic=pmic, sps=models.SpsPowerGate(),
                          dma=models.OwlDma(lambda a, d: None), pending_dma=[], pending_returns={}, boot_slot=2,
                          sd={0: models.OwlSdHost(0, 0xb0230000), 2: models.OwlSdHost(2, 0xb0238000, self.card())})
        return rt, reloc

    def digest(self, rt):
        import sd2_dram_analysis as sd2
        return sd2.digest(rt.models_state())

    def test_card_states_with_equal_history_length_but_different_next_answers_differ(self):
        a, b = self.card(), self.card()
        a.command(55, 0, False)               # next command is an application command
        b.command(13, 0, False)               # same history length, ordinary next command
        self.assertEqual(len(a.commands), len(b.commands))
        self.assertNotEqual(a.snapshot(), b.snapshot())
        self.assertNotEqual(a.command(6, 2, False), b.command(6, 2, False))   # ACMD6 vs CMD6 answer differently
        for field, value in (('rca', 0x4321), ('blocklen', 1024), ('width', 4), ('state', 'tran')):
            c = self.card()
            base = c.snapshot()
            setattr(c, field, value)
            with self.subTest(field=field):
                self.assertNotEqual(c.snapshot(), base)

    def test_unmodeled_application_command_is_a_dependency_boundary(self):
        c = self.card()
        c.command(55, 0, False)
        with self.assertRaises(models.Unmodeled):
            c.command(16, 512, False)          # ACMD16 is not CMD16

    def test_pending_dma_identity_binds_destination_content_and_order(self):
        rt, _ = self.runtime()
        rt.pending_dma = [(0x1000, b'a' * 512)]
        base = self.digest(rt)
        rt.pending_dma = [(0x1000, b'b' * 512)]                 # equal length, different contents
        content = self.digest(rt)
        rt.pending_dma = [(0x2000, b'a' * 512)]
        destination = self.digest(rt)
        rt.pending_dma = [(0x1000, b'a' * 512), (0x2000, b'b' * 512)]
        ordered = self.digest(rt)
        rt.pending_dma = [(0x2000, b'b' * 512), (0x1000, b'a' * 512)]
        reordered = self.digest(rt)
        self.assertEqual(len({base, content, destination, ordered, reordered}), 5)

    def test_pending_allocation_identity_binds_its_fields(self):
        rt, _ = self.runtime()
        call = dict(sequence=0, kind='malloc', size=32, arguments=[32], caller=0x1000, return_address=0x2000,
                    sp=0x3000, slot=12, depth=0, entry_block=5)
        rt.pending_returns = {0x2000: [dict(call)]}
        base = self.digest(rt)
        rt.pending_returns = {0x2000: [dict(call, size=64)]}
        self.assertNotEqual(self.digest(rt), base)
        rt.pending_returns = {0x2000: [dict(call, sp=0x3008)]}
        self.assertNotEqual(self.digest(rt), base)

    def test_i2c_fifo_sd_host_and_pmic_state_are_bound(self):
        rt, _ = self.runtime()
        base = self.digest(rt)
        for mutate in (lambda: rt.i2c.rx.append(1), lambda: rt.sd[2].regs.__setitem__(0x2c, 512),
                       lambda: rt.pmic.known.add(0x40), lambda: rt.pmic.hypothesis_reads.append(0x40),
                       lambda: rt.sd[2].card.reads.append(dict(lba=1))):
            mutate()
            with self.subTest(mutate=mutate):
                self.assertNotEqual(self.digest(rt), base)
            base = self.digest(rt)

    def test_every_model_attribute_is_classified(self):
        import runtime_state_inventory as inv
        rt, _ = self.runtime()
        for obj, table in ((rt.i2c, inv.I2C), (rt.pmic, inv.PMIC), (rt.sps, inv.SPS), (rt.dma, inv.DMA),
                           (rt.sd[2], inv.SD_HOST), (rt.sd[2].card, inv.SD_CARD)):
            with self.subTest(model=type(obj).__name__):
                self.assertEqual(inv.unclassified(obj, table), [])

    def test_scenario_identity_excludes_only_the_stopping_boundary(self):
        import uboot_relocation as reloc
        a = reloc.Scenario('x', through=reloc.CHECKPOINTS[0])
        b = reloc.Scenario('x', through=reloc.CHECKPOINTS[-1])
        self.assertEqual(reloc.scenario_identity(a), reloc.scenario_identity(b))
        self.assertNotEqual(reloc.scenario_identity(a), reloc.scenario_identity(reloc.Scenario('x', budget=5)))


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


@unittest.skipUnless(EVIDENCE.exists(), 'relocation evidence not generated')
class CommittedFormat2(unittest.TestCase):
    """Claims of the corrective review that the committed evidence must carry."""

    @classmethod
    def setUpClass(cls):
        cls.doc = json.loads(EVIDENCE.read_bytes())
        cls.runs = [(r, n, run) for r, d in cls.doc['releases'].items() for n, run in d['scenarios'].items()]

    def test_formats_history_and_matrix(self):
        d = self.doc
        self.assertEqual((d['format_version'], d['checkpoint_format'], d['trace_format'], d['reference_format']),
                         (2, 2, 2, 2))
        self.assertEqual(d['format_history'][0]['revision'], '7e53319a88f7ea672cf312f66ce7565ae7009d28')
        self.assertEqual(len(d['matrix']['historical']), 50)
        self.assertEqual(d['matrix']['corrective'], ['koriki-v1.0/relocation-copy-bound'])
        self.assertEqual(len(self.runs), 51)
        self.assertEqual({c['id'] for c in d['corrections']}, {f'RELOC-CORR-00{i}' for i in range(1, 9)})

    def test_every_terminal_is_structured_and_no_harness_error_is_recorded(self):
        for release, name, run in self.runs:
            with self.subTest(release=release, name=name):
                t = run['terminal']
                self.assertNotEqual(t['outcome'], 'harness-internal-error')
                self.assertNotIn('reserved_field_conflicts', t)
                if 'access_state' in t:
                    self.assertIn(t['access_state'], ('committed', 'partially-committed', 'not-committed'))

    def test_reference_invariants_are_enforced_and_identities_bind_pending_state(self):
        for release, name, run in self.runs:
            if name not in ('sd0-reference', 'sd2-reference'):
                continue
            with self.subTest(release=release, name=name):
                self.assertTrue(all(run['bss_result']['reference_invariants'].values()))
                for record in run['checkpoints'].values():
                    self.assertEqual(record['format'], 2)
                    self.assertNotIn('through', record['scenario'])
                    for key in ('observer_sha256', 'mappings_sha256', 'models_sha256', 'cpu_write_trace_sha256',
                                'dma_write_trace_sha256'):
                        self.assertRegex(record[key], '^[0-9a-f]{64}$')
                self.assertEqual(run['checkpoints']['command-loop-entry']['pending']['dma'], [])

    def test_allocator_counts_outer_requests_and_makes_no_live_ownership_claim(self):
        for release, name, run in self.runs:
            alloc = run.get('allocator')
            if not alloc or not alloc['rows']:
                continue
            with self.subTest(release=release, name=name):
                rows = [dict(zip(alloc['columns'], row)) for row in alloc['rows']]
                self.assertEqual(alloc['calls'], sum(1 for r in rows if not r['depth']))
                self.assertEqual(alloc['nested_calls'], sum(1 for r in rows if r['depth']))
                calloc = alloc['entries']['calloc'][0]
                for r in rows:
                    if r['depth']:
                        self.assertTrue(calloc <= r['caller'] < calloc + 0x40)   # calloc's internal malloc
                heap = run['heap_ownership']
                self.assertIsNone(heap['live_allocation_map'])
                spans = heap['cpu_write_spans_after_initialization']
                self.assertEqual(spans['count'], len(spans['spans']))

    def test_framebuffer_fill_is_listed_inside_the_reserved_arena_at_256_mib(self):
        run = self.doc['releases']['koriki-v1.0']['scenarios']['sd2-reference']
        heap = run['heap_ownership']
        lo, hi = heap['reserved_arena']
        spans = heap['cpu_writes_above_request_high_water_at_store_time']['spans']
        self.assertIn([0x0fc00000, 0x0fd2c000], spans)
        self.assertTrue(lo <= 0x0fc00000 < 0x0fd2c000 <= hi)

    def test_hypotheses_are_documented_as_register_global(self):
        for address, row in self.doc['reset_hypotheses'].items():
            with self.subTest(address=address):
                self.assertTrue(row['scope'].startswith('register-global'))
                self.assertEqual(row['value'], 0)
                for key in ('source', 'effect', 'uncertainty', 'consuming_sites'):
                    self.assertIn(key, row)


class SharedCheckpoint:
    """One replayed live checkpoint shared by tests that only inspect it or mutate and revert it.

    Replay already verifies the record digest, the committed identity and the live state. Every use verifies the
    live machine against the record again afterwards; a use that leaves it different discards the fixture (the
    next use replays afresh) and fails that test with the name of the contaminating test, so one failure cannot
    silently change what later tests inspect. Tests that continue execution use their own replay."""

    def __init__(self, reloc, release, scenario, checkpoint, sha256):
        self.reloc, self.args = reloc, (FW, release, scenario, checkpoint, sha256)
        self.stack = self.value = None
        self.replays = 0

    @contextlib.contextmanager
    def __call__(self, test):
        if self.value is None:
            self.stack = contextlib.ExitStack()
            self.value = self.stack.enter_context(self.reloc.replay(*self.args))
            self.replays += 1
        rt, record = self.value
        rt.verify_live_state(record)
        try:
            yield self.value
        finally:
            try:
                rt.verify_live_state(record)
            except self.reloc.BoundaryError as error:
                self.close()
                raise AssertionError(f'{test.id()} left the shared checkpoint modified: {error}') from error

    def close(self):
        if self.stack is not None:
            self.stack.close()
        self.stack = self.value = None


@unittest.skipUnless(FW, 'set ATM_FIRMWARE_DIR to the five pinned images')
class FirmwareBacked(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import uboot_relocation as reloc
        cls.reloc = reloc
        cls.doc = json.loads(EVIDENCE.read_bytes()) if EVIDENCE.exists() else None
        sha = cls.doc['releases']['koriki-v1.0']['scenarios']['sd2-reference']['checkpoints']['relocation-entry']['sha256']
        cls.shared_c = SharedCheckpoint(reloc, 'koriki-v1.0', 'sd2-reference', 'relocation-entry', sha)

    @classmethod
    def tearDownClass(cls):
        cls.shared_c.close()

    def identity(self, release, checkpoint, scenario='sd2-reference'):
        return self.doc['releases'][release]['scenarios'][scenario]['checkpoints'][checkpoint]['sha256']

    def test_relocation_milestone_replays_to_the_committed_identities(self):
        reloc = self.reloc
        for release in ('stock-221203', 'koriki-v1.0'):
            expected = self.identity(release, 'relocated-bss-cleared')
            with self.subTest(release=release):
                with reloc.replay(FW, release, 'sd2-reference', 'relocated-bss-cleared', expected) as (rt, record):
                    self.assertEqual(rt.h.reg('pc'), rt.rt(rt.r['bss_done']))
                    lo, hi = rt.bss_interval
                    self.assertEqual(bytes(rt.h.uc.mem_read(lo, hi - lo)), bytes(hi - lo))
                    self.assertTrue(all(rt.bss_result['reference_invariants'].values()))
                    if release == 'stock-221203':
                        # The extra copied word is the first record's r_offset and is cleared by BSS init.
                        self.assertEqual(rt.copy['extra_bytes'], 4)
                        first = struct.unpack('<I', bytes(rt.h.uc.mem_read(rt.r['rel_start'], 4)))[0]
                        self.assertEqual(rt.copy['extra_word_hex'], struct.pack('<I', first).hex())

    def test_tampered_identities_and_predecessors_are_rejected(self):
        reloc = self.reloc
        with self.assertRaisesRegex(reloc.BoundaryError, 'identity differs'):
            with reloc.replay(FW, 'koriki-v1.0', 'sd2-reference', 'relocation-entry', '0' * 64):
                self.fail('tampered identity accepted')
        for name, outcome in (('invalid-startup-checkpoint', 'invalid-startup-checkpoint'),
                              ('incorrect-predecessor', 'incorrect-predecessor')):
            result = reloc.observe(FW, 'koriki-v1.0', name)
            self.assertEqual(result['terminal']['outcome'], outcome)
            self.assertEqual(result['terminal']['stage'], 'policy-transition')
        with self.shared_c(self) as (rt, record):
            import uboot_startup as startup
            forged = dict(record, parent='0' * 64)
            self.assertNotEqual(startup.checkpoint_sha256(forged), record['sha256'])
            self.assertEqual(record['parent'], rt.b_record['sha256'])

    def test_checkpoint_identity_binds_relevant_live_state(self):
        """Each mutation changes the format 2 identity and is rejected by live verification; reverting restores it."""
        reloc = self.reloc
        import boot_chain as boot
        import uboot_startup as startup
        with self.shared_c(self) as (rt, record):
            h, uc = rt.h, rt.h.uc
            cpsr = h.reg('cpsr')

            def banked(value):
                h.setreg('cpsr', (cpsr & ~0x1f) | 0x12)
                old = h.reg('sp')
                h.setreg('sp', value if value is not None else old)
                h.setreg('cpsr', cpsr)
                return old
            r5, dram = h.reg('r5'), rt.r['rel_start'] + 0x40
            dram_before, sram_before = bytes(uc.mem_read(dram, 4)), bytes(uc.mem_read(boot.SRAM_BASE + 0x80, 4))
            ctx = uc.cpr_read(15, 0, 13, 0, 1, 0, False)
            card, host = rt.sd[2].card, rt.sd[2]
            mutations = [
                ('cpu register', lambda: h.setreg('r5', r5 + 1), lambda: h.setreg('r5', r5)),
                ('banked irq sp', lambda: setattr(self, '_sp', banked(0x1234)), lambda: banked(self._sp)),
                ('cp15 contextidr', lambda: uc.cpr_write(15, 0, 13, 0, 1, 0, False, ctx + 1),
                 lambda: uc.cpr_write(15, 0, 13, 0, 1, 0, False, ctx)),
                ('sram', lambda: uc.mem_write(boot.SRAM_BASE + 0x80, b'\xa5' * 4),
                 lambda: uc.mem_write(boot.SRAM_BASE + 0x80, sram_before)),
                ('dram', lambda: uc.mem_write(dram, b'\xa5' * 4), lambda: uc.mem_write(dram, dram_before)),
                ('mapping', lambda: uc.mem_map(0xc0000000, 0x1000), lambda: uc.mem_unmap(0xc0000000, 0x1000)),
                ('written mmio set', lambda: h.written_mmio.add(0xb0000ffc), lambda: h.written_mmio.discard(0xb0000ffc)),
                ('timer', lambda: h.regs.__setitem__(startup.TIMER_COUNT, h.regs.get(startup.TIMER_COUNT, 0) + 1),
                 lambda: h.regs.__setitem__(startup.TIMER_COUNT, h.regs[startup.TIMER_COUNT] - 1)),
                ('gpio time', lambda: setattr(h.gpio, 'now', h.gpio.now + 1), lambda: setattr(h.gpio, 'now', h.gpio.now - 1)),
                ('pmic register', lambda: h.pmic.regs.__setitem__(0x55, 1), lambda: h.pmic.regs.pop(0x55)),
                ('i2c fifo', lambda: rt.i2c.rx.append(7), lambda: rt.i2c.rx.pop()),
                ('sd application command', lambda: setattr(card, 'app', True), lambda: setattr(card, 'app', False)),
                ('sd rca', lambda: setattr(card, 'rca', 0x4321), lambda: setattr(card, 'rca', 0x1234)),
                ('sd block length', lambda: setattr(card, 'blocklen', 1024), lambda: setattr(card, 'blocklen', 512)),
                ('sd host register', lambda: host.regs.__setitem__(0x2c, 512), lambda: host.regs.pop(0x2c)),
                ('pending dma', lambda: rt.pending_dma.append((0x1000, b'a' * 512)), lambda: rt.pending_dma.clear()),
                ('pending allocation', lambda: rt.pending_returns.__setitem__(0x10, [dict(sequence=0, size=4, sp=1)]),
                 lambda: rt.pending_returns.clear()),
            ]
            base = rt.verify_live_state(record)
            for name, mutate, revert in mutations:
                with self.subTest(state=name):
                    mutate()
                    try:
                        self.assertNotEqual(rt.state_identity()[0], base)
                        with self.assertRaises(reloc.BoundaryError):
                            rt.verify_live_state(record)
                    finally:
                        revert()
                    self.assertEqual(rt.verify_live_state(record), base)
            # Equal-length pending DMA transfers with different contents or order have different identities.
            digests = set()
            for pending in ([(0x1000, b'a' * 512)], [(0x1000, b'b' * 512)], [(0x2000, b'a' * 512)],
                            [(0x1000, b'a' * 512), (0x2000, b'b' * 512)], [(0x2000, b'b' * 512), (0x1000, b'a' * 512)]):
                rt.pending_dma[:] = pending
                digests.add(rt.state_identity()[0]['models_sha256'])
            rt.pending_dma.clear()
            self.assertEqual(len(digests), 5)

    def test_observation_does_not_modify_the_machine(self):
        reloc = self.reloc
        with self.shared_c(self) as (rt, record):
            cpu = reloc.cpu_state(rt.h, banked=True)
            first = rt.state_identity()[0]
            rt.continuation_contract()
            rt.evidence()
            self.assertEqual(rt.state_identity()[0], first)
            self.assertEqual(reloc.cpu_state(rt.h, banked=True), cpu)

    def test_every_live_attribute_is_classified(self):
        import runtime_state_inventory as inv
        reloc = self.reloc
        with self.shared_c(self) as (rt, record):
            for obj, table in ((rt.h, inv.LOADER), (rt.h.gpio, inv.GPIO), (rt.h.pmic, inv.LOADER_PMIC),
                               (rt, inv.RUNTIME), (rt.sd[2], inv.SD_HOST), (rt.sd[2].card, inv.SD_CARD)):
                with self.subTest(table=type(obj).__name__):
                    self.assertEqual(inv.unclassified(obj, table), [])

    def test_sealed_runtime_refuses_execution_until_a_complete_policy_is_installed(self):
        import continuation_policy as cp
        reloc = self.reloc
        with reloc.replay(FW, 'koriki-v1.0', 'sd2-reference', 'relocated-bss-cleared',
                          self.identity('koriki-v1.0', 'relocated-bss-cleared')) as (rt, record):
            contract = rt.continuation_contract()
            self.assertFalse(contract['safe_to_execute'])
            self.assertIn('_unmapped', contract['hooks_active']['inherited_loader'])
            pc = rt.h.reg('pc')
            rt.h.uc.emu_start(pc, 0xffffffff, count=100)
            self.assertEqual((rt.h.reg('pc'), rt.sealed['attempts']), (pc, 1))
            rt.verify_live_state(record)

            class Declares:      # the format-2 test's placeholder: declared names, no enforcement
                provides = reloc.CONTINUATION_REQUIREMENTS

                def install(self, runtime):
                    return ['policy-handle']
            with self.assertRaisesRegex(reloc.BoundaryError, 'not a ContinuationPolicy'):
                rt.release_for_continuation(Declares())
            with self.assertRaisesRegex(reloc.BoundaryError, 'lacks'):
                rt.release_for_continuation(cp.ContinuationPolicy(provides=('execution-bounds',)))
            r7 = rt.h.reg('r7')
            rt.h.setreg('r7', r7 ^ 1)
            with self.assertRaisesRegex(reloc.BoundaryError, 'differs from checkpoint'):
                rt.release_for_continuation(cp.ContinuationPolicy())
            rt.h.setreg('r7', r7)
            self.assertIn('handle', rt.sealed)
            rt.verify_live_state(record)

    def guarded_g_to_h(self, release):
        """Continue a replayed checkpoint G under the guard until H; compare with the committed H record."""
        import continuation_policy as cp
        reloc = self.reloc
        run = self.doc['releases'][release]['scenarios']['sd2-reference']['checkpoints']
        h_record = run['board-init-r-entry']
        with reloc.replay(FW, release, 'sd2-reference', 'relocated-bss-cleared',
                          run['relocated-bss-cleared']['sha256']) as (rt, record):
            stop = rt._checkpoint_pc('board-init-r-entry')
            guard = rt.release_for_continuation(cp.ContinuationPolicy(stop_at=(stop,), budget=1000))
            self.assertEqual(guard.state, 'active')
            self.assertTrue(rt.continuation_contract()['safe_to_execute'])
            terminal = guard.run()
            self.assertEqual((terminal['outcome'], terminal['pc']), ('continuation-boundary', stop))
            machine = rt.st.machine()
            observed = dict(blocks=rt.blocks + guard.blocks, executed_bytes=rt.bytes + guard.bytes,
                            block_trace_sha256=rt.block_trace.hexdigest(),
                            cpu_write_trace_sha256=rt.write_trace.hexdigest(),
                            dma_write_trace_sha256=rt.dma_trace.hexdigest(),
                            mmio_trace_sha256=rt.mmio_trace.hexdigest(),
                            machine_sha256=reloc.sd2.digest(machine))
            self.assertEqual(observed, {k: h_record[k] for k in observed})
            summary = rt.end_continuation()
            self.assertEqual(summary['state'], 'removed')
            self.assertFalse(rt.continuation_contract()['safe_to_execute'])
            pc = rt.h.reg('pc')
            rt.h.uc.emu_start(pc, 0xffffffff, count=10)
            self.assertEqual(rt.h.reg('pc'), pc)           # resealed

    def test_forked_branches_from_one_replay_equal_fresh_continuation(self):
        """Checkpoint reuse: two process branches from one replayed G each continue to H and reproduce H's committed
        digests; a branch that corrupts memory leaves the parent untouched; the parent still equals G."""
        import checkpoint_branch as cb
        import continuation_policy as cp
        if not cb.available():
            self.skipTest('process branching needs fork')
        reloc = self.reloc
        run = self.doc['releases']['koriki-v1.0']['scenarios']['sd2-reference']['checkpoints']

        def to_h(rt, record):
            guard = rt.release_for_continuation(cp.ContinuationPolicy(stop_at=(rt._checkpoint_pc('board-init-r-entry'),),
                                                                      budget=1000))
            guard.run()
            return dict(outcome=guard.terminal['outcome'], blocks=rt.blocks + guard.blocks,
                        block_trace_sha256=rt.block_trace.hexdigest(), cpu_write_trace_sha256=rt.write_trace.hexdigest(),
                        mmio_trace_sha256=rt.mmio_trace.hexdigest(), machine_sha256=reloc.sd2.digest(rt.st.machine()))

        def corrupt(rt, record):
            rt.h.uc.mem_write(rt.dest, b'\xff' * 64)
            rt.h.setreg('r4', 0x1234)
            return rt.verify_live_state(record)          # raises in the child: the corruption is visible there
        expected = {k: run['board-init-r-entry'][k] for k in ('blocks', 'block_trace_sha256', 'cpu_write_trace_sha256',
                                                               'mmio_trace_sha256', 'machine_sha256')}
        with reloc.replay(FW, 'koriki-v1.0', 'sd2-reference', 'relocated-bss-cleared',
                          run['relocated-bss-cleared']['sha256']) as (rt, record):
            first, _ = cb.branch(rt, record, to_h)
            bad, _ = cb.branch(rt, record, corrupt)
            second, _ = cb.branch(rt, record, to_h)
            self.assertTrue(first['ok'] and second['ok'], (first, second))
            self.assertFalse(bad['ok'])
            self.assertIn('differs from checkpoint', bad['error'])
            for result in (first['result'], second['result']):
                self.assertEqual(result.pop('outcome'), 'continuation-boundary')
                self.assertEqual(result, expected)
            rt.verify_live_state(record)
            self.assertIn('handle', rt.sealed)

    def test_guarded_continuation_from_G_reproduces_checkpoint_H_march_family(self):
        """Original instructions under the guard reach H with H's committed machine and trace digests."""
        self.guarded_g_to_h('koriki-v1.0')

    def test_guarded_continuation_from_G_reproduces_checkpoint_H_december_family(self):
        self.guarded_g_to_h('stock-221203')

    def test_command_loop_checkpoint_replays_and_matches_the_live_machine(self):
        """Replay I, then a bounded original-instruction continuation into main_loop under the guard."""
        import continuation_policy as cp
        reloc = self.reloc
        with reloc.replay(FW, 'koriki-v1.0', 'sd2-reference', 'command-loop-entry',
                          self.identity('koriki-v1.0', 'command-loop-entry')) as (rt, record):
            self.assertEqual(rt.h.reg('pc'), rt.rt(rt.r['main_loop']))
            self.assertEqual(record['pending']['dma'], [])
            self.assertEqual(rt.active['index'], 27)
            self.assertEqual(reloc.cp15(rt.h)['sctlr'] & 1, 1)        # MMU on: the read-bound case matters here
            guard = rt.release_for_continuation(cp.ContinuationPolicy(budget=20_000))
            terminal = guard.run()
            # main_loop polls the console: the first unmodeled dependency or the budget ends it, never silently.
            self.assertIn(terminal['outcome'], ('continuation-budget', 'unmodeled-mmio-read', 'unmodeled-peripheral',
                                                'unexpected-execution-target', 'out-of-bounds-access'))
            self.assertGreater(guard.blocks, 0)
            self.assertNotIn(terminal['outcome'], ('harness-internal-error', 'emulator-fault'))
            self.last_command_loop_terminal = terminal
            rt.end_continuation()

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

    def test_unexpected_relocation_write_is_a_structured_terminal(self):
        result = self.reloc.observe(FW, 'koriki-v1.0', 'relocation-copy-bound')
        t = result['terminal']
        self.assertEqual(t['outcome'], 'unexpected-relocation-write')
        self.assertEqual((t['store_pc'], t['access_state']), (t['pc'], 'committed'))
        self.assertNotIn('reserved_field_conflicts', t)

    @unittest.skipUnless(FULL, 'set ATM_RELOCATION_FULL=1 to regenerate the complete relocation evidence')
    def test_regenerate_evidence(self):
        """Fresh execution of every experiment: build() with the default cache mode never reads a cache."""
        reloc = self.reloc
        report = {}
        data = reloc.evidence_bytes(reloc.build(FW, jobs=int(os.environ.get('ATM_RELOCATION_JOBS', '4')),
                                                report=report))
        self.assertEqual(report['stats'].get('executed'), report['experiments'])
        self.assertNotIn('hit', report['stats'])
        self.assertEqual(data, EVIDENCE.read_bytes())


if __name__ == '__main__':
    unittest.main()


@unittest.skipUnless(os.environ.get('ATM_SOURCES_DIR'), 'set ATM_SOURCES_DIR to verify the runtime-model source pins')
class RuntimeSourcePins(unittest.TestCase):
    """Discharges the runtime-source-pins obligation inside a validation run (same check as
    ``uboot_relocation.py sources SRC``)."""

    def test_runtime_source_pins(self):
        import uboot_relocation
        self.assertEqual(uboot_relocation.verify_runtime_sources(os.environ["ATM_SOURCES_DIR"]), 9)


class EvidenceComparison(unittest.TestCase):
    """Review finding: write-trace changes are classified, never silently accepted as identical execution."""

    def test_write_trace_changes_are_execution_differences(self):
        import copy
        import relocation_compare as rc
        old = json.loads(EVIDENCE.read_text())
        key = 'koriki-v1.0/sd2-reference'
        self.assertIn(key, rc.compare(old, old)['execution_identical'])
        for field in ('cpu_write_trace_sha256', 'dma_write_trace_sha256'):
            new = copy.deepcopy(old)
            run = new['releases']['koriki-v1.0']['scenarios']['sd2-reference']
            run[field] = '0' * 64
            next(iter(run['checkpoints'].values()))[field] = '0' * 64
            result = rc.compare(old, new)
            self.assertNotIn(key, result['execution_identical'], field)
            kinds = {d['field']: d['kind'] for d in result['differences'][key]}
            self.assertEqual((kinds[field], kinds[f'checkpoints.{field}']), ('execution-behavior',) * 2)
            run['trace_format'] = (run.get('trace_format') or 0) + 1                     # declared re-encoding
            kinds = {d['field']: d['kind'] for d in rc.compare(old, new)['differences'][key]}
            self.assertEqual(kinds[field], 'checkpoint-identity')
