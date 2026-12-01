"""Equivalence of the Part 3B observation optimizations (no firmware).

Each optimization must leave guest-visible behaviour and every identity input
unchanged: page coalescing (``dram_backing``) keeps the mapped set, contents,
permissions and the canonical region list; direct register and CP15 reads
return what ``Uc.reg_read``/``Uc.cpr_read`` return; a maintenance stop in a
block hook prevents that block from executing so resumption is exact.
Firmware-level equivalence (every checkpoint identity and trace digest of every
scenario) is established by the evidence comparison, not here.
"""
import random
import struct
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

from unicorn import (Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED,
                     UC_HOOK_MEM_WRITE, UC_PROT_ALL)
from unicorn import arm_const as A

import dram_backing
import uboot_relocation as reloc

LIMIT = 0x00400000


def program():
    """A store loop over 160 pages (r0 -> r1 step 64) followed by a read-back sum; ends in b ."""
    words = [
        0xE3A02000,   # mov r2, #0
        0xE5802000,   # loop: str r2, [r0]
        0xE2822003,   # add r2, r2, #3
        0xE2800040,   # add r0, r0, #64
        0xE1500001,   # cmp r0, r1
        0x3AFFFFFA,   # blo loop
        0xE3A03000,   # mov r3, #0
        0xE59F4010,   # ldr r4, [pc, #16]   (literal: start)
        0xE5945000,   # sum: ldr r5, [r4]
        0xE0833005,   # add r3, r3, r5
        0xE2844040,   # add r4, r4, #64
        0xE1540001,   # cmp r4, r1
        0x3AFFFFFA,   # blo sum
        0xEAFFFFFE,   # b .
        0x00100000,   # literal
    ]
    return b''.join(struct.pack('<I', w) for w in words)


def machine(coalesce):
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    code = 0x00010000
    uc.mem_map(code, 0x1000)
    uc.mem_write(code, program())
    pages = {code}

    class Loader:
        pass
    loader = Loader()
    loader.uc, loader.flat_limit = uc, LIMIT
    backing = dram_backing.attach(loader) if coalesce else None
    if backing:
        backing.coalesce()
    writes = []

    def unmapped(u, access, address, size, value, user):
        page = address & ~0xfff
        u.mem_map(page, 0x1000)
        pages.add(page)
        if backing:
            backing.note_mapped(1)
        return True

    def block(u, address, size, user):
        if backing and backing.fresh >= 16:
            backing.maintenance = True
            u.emu_stop()

    uc.hook_add(UC_HOOK_MEM_UNMAPPED, unmapped)
    uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, a, ad, s, v, x: writes.append((ad, s, v)))
    uc.hook_add(UC_HOOK_BLOCK, block)
    uc.reg_write(A.UC_ARM_REG_R0, 0x00100000)
    uc.reg_write(A.UC_ARM_REG_R1, 0x00100000 + 160 * 0x1000)
    pc, stops = code, 0
    while True:
        if backing:
            backing.maintenance = False
        uc.emu_start(pc, code + 0x34, count=2_000_000)
        pc = uc.reg_read(A.UC_ARM_REG_PC)
        if backing and backing.maintenance:
            backing.coalesce()
            stops += 1
            continue
        break
    regs = [uc.reg_read(getattr(A, f'UC_ARM_REG_R{i}')) for i in range(8)] + [pc]
    memory = b''.join(bytes(uc.mem_read(p, 0x1000)) for p in sorted(pages))
    regions = dram_backing.canonical_regions(uc)
    return dict(regs=regs, memory=memory, pages=sorted(pages), regions=regions, writes=writes, stops=stops,
                raw_regions=sorted(uc.mem_regions()), backing=backing)


class Coalescing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plain, cls.fast = machine(False), machine(True)

    def test_execution_memory_and_store_sequence_are_identical(self):
        for key in ('regs', 'memory', 'pages', 'writes'):
            with self.subTest(key=key):
                self.assertEqual(self.fast[key], self.plain[key])
        self.assertGreater(self.fast['stops'], 5)

    def test_canonical_regions_equal_the_uncoalesced_region_list(self):
        self.assertEqual(self.fast['regions'], self.plain['regions'])
        self.assertEqual(self.plain['regions'], self.plain['raw_regions'])
        self.assertLess(len(self.fast['raw_regions']), len(self.plain['raw_regions']) // 10)

    def test_unmapped_pages_stay_unmapped_and_permissions_are_kept(self):
        uc = self.fast['backing'].uc
        mapped = set(self.fast['pages'])
        for page in (0x0, 0x00100000 - 0x1000, 0x00100000 + 160 * 0x1000, LIMIT - 0x1000):
            self.assertNotIn(page, mapped)
            with self.assertRaises(Exception):
                uc.mem_read(page, 4)
        self.assertTrue(all(perms == UC_PROT_ALL for _, _, perms in self.fast['raw_regions']))

    def test_host_backing_lives_as_long_as_its_uc(self):
        fast = machine(True)
        uc = fast.pop('backing').uc
        before = bytes(uc.mem_read(0x00100000, 64))
        import gc
        gc.collect()
        self.assertIs(dram_backing.get(uc).uc, uc)
        self.assertEqual(bytes(uc.mem_read(0x00100000, 64)), before)

    def test_mapping_identity_uses_canonical_rows(self):
        class H:
            pass
        h = H()
        h.uc = self.fast['backing'].uc if self.fast['backing'] else None
        rows = reloc.mapping_state(h)['regions']
        self.assertEqual([tuple(r) for r in rows], [tuple(r) for r in self.plain['regions']])


class ForkIsolation(unittest.TestCase):
    @unittest.skipUnless(hasattr(__import__('os'), 'fork'), 'needs fork')
    def test_a_forked_child_cannot_write_into_the_parents_host_backed_memory(self):
        import os
        fast = machine(True)
        uc = fast['backing'].uc
        before = bytes(uc.mem_read(0x00100000, 64))
        pid = os.fork()
        if pid == 0:
            uc.mem_write(0x00100000, b'\xa5' * 64)
            os._exit(0 if bytes(uc.mem_read(0x00100000, 64)) == b'\xa5' * 64 else 1)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        self.assertEqual(bytes(uc.mem_read(0x00100000, 64)), before)


class Registers(unittest.TestCase):
    def loader(self):
        h = reloc.RuntimeLoader.__new__(reloc.RuntimeLoader)
        h.A = A
        h.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        return h

    def test_direct_register_reads_equal_uc_reg_read(self):
        h = self.loader()
        rng = random.Random(7)
        for i in range(13):
            h.uc.reg_write(getattr(A, f'UC_ARM_REG_R{i}'), rng.getrandbits(32))
        h.uc.reg_write(A.UC_ARM_REG_SP, 0x8000fff0)
        h.uc.reg_write(A.UC_ARM_REG_LR, 0x12345679)
        slow = {n: h.reg(n) for n in h._FAST_REGS}
        self.assertTrue(h.enable_fast_registers())
        self.assertEqual({n: h.reg(n) for n in h._FAST_REGS}, slow)
        self.assertEqual(h.reg('r13'), h.uc.reg_read(A.UC_ARM_REG_R13))     # not in the fast set: public path

    def test_batched_sp_cpsr_equal_uc_reg_read(self):
        uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.reg_write(A.UC_ARM_REG_SP, 0x0ff00010)
        ctx = reloc.HookContext(uc, None)
        self.assertEqual(ctx.sp_cpsr(None), (uc.reg_read(A.UC_ARM_REG_SP), uc.reg_read(A.UC_ARM_REG_CPSR)))

    def test_direct_cp15_reads_equal_cpr_read(self):
        class H:
            pass
        h = H()
        h.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        h.uc.cpr_write(15, 0, 12, 0, 0, 0, 0, 0x0ff05000)    # VBAR
        h.uc.cpr_write(15, 0, 3, 0, 0, 0, 0, 0x55555555)     # DACR
        fast = reloc.cp15(h)
        h.uc._atm_cp15_reader = None
        self.assertEqual(fast, reloc.cp15(h))
        self.assertEqual((fast['vbar'], fast['dacr']), (0x0ff05000, 0x55555555))

    def test_decode_memoization_is_pure(self):
        self.assertEqual(reloc._decode(0xEE010F10, 0x1000), 'mcr p15, #0, r0, c1, c0, #0')
        self.assertEqual(reloc._decode(0xEE010F10, 0x1000), reloc._decode.__wrapped__(0xEE010F10, 0x1000))


class MaintenanceStop(unittest.TestCase):
    def test_emu_stop_in_a_block_hook_prevents_that_block(self):
        uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.mem_map(0x1000, 0x1000)
        uc.mem_write(0x1000, struct.pack('<5I', 0xE3A00001, 0xEA000000, 0xE1A00000, 0xE2800010, 0xEAFFFFFE))
        log, state = [], dict(done=False)

        def block(u, address, size, user):
            log.append(('block', address))
            if address == 0x100c and not state['done']:
                state['done'] = True
                u.emu_stop()
        uc.hook_add(UC_HOOK_BLOCK, block)
        uc.hook_add(UC_HOOK_CODE, lambda u, a, s, x: log.append(('code', a)))
        uc.emu_start(0x1000, 0xffffffff, count=10)
        self.assertEqual((uc.reg_read(A.UC_ARM_REG_PC), uc.reg_read(A.UC_ARM_REG_R0)), (0x100c, 1))
        self.assertNotIn(('code', 0x100c), log)
        uc.emu_start(0x100c, 0xffffffff, count=1)
        self.assertEqual(uc.reg_read(A.UC_ARM_REG_R0), 0x11)


if __name__ == '__main__':
    unittest.main()


class BenchmarkComparison(unittest.TestCase):
    """Review finding: repeated samples are all used; a single baseline sample never stands for the workload."""

    @staticmethod
    def report(*samples):
        return dict(host={}, measurements=[dict(workload='w', wall_seconds=w, cpu_seconds=w, peak_rss_mib=100,
                                                result=dict(digest=d)) for w, d in samples])

    def test_repeats_compared_with_themselves_show_no_change(self):
        import benchmark_research as br
        r = self.report((10.0, 'a'), (20.0, 'a'))
        row = br.compare(r, r)['rows']
        self.assertEqual(len(row), 1)
        self.assertEqual((row[0]['wall_speedup'], row[0]['before_samples'], row[0]['after_samples']), (1.0, 2, 2))
        self.assertTrue(row[0]['identical_result'])

    def test_any_differing_digest_among_samples_is_not_identical(self):
        import benchmark_research as br
        before, after = self.report((10.0, 'a'), (10.0, 'b')), self.report((5.0, 'a'))
        row = br.compare(before, after)['rows'][0]
        self.assertFalse(row['identical_result'])           # an earlier baseline digest differs
        self.assertEqual(row['wall_speedup'], 2.0)

    def test_startup_results_carry_checkpoint_identities(self):
        """Review finding: two startups that reach the same outcome with different state must not compare identical."""
        from unittest import mock
        import contextlib
        import benchmark_research as br
        import uboot_startup as startup

        def release(sha):
            st = mock.Mock(terminal=dict(outcome='startup-boundary'), checkpoints={'B': dict(sha256=sha)})
            fw = mock.Mock()
            fw.execute.return_value = (st, None)
            return contextlib.nullcontext(fw)
        results = []
        for sha in ('a' * 64, 'b' * 64):
            with mock.patch.object(startup, 'Release', lambda d, r, sha=sha: release(sha)):
                results.append(br._execute('startup-to-b', 'FW'))
        self.assertEqual(results[0]['checkpoints'], {'B': 'a' * 64})
        self.assertNotEqual(results[0], results[1])
        rows = br.compare(dict(measurements=[dict(workload='startup-to-b', wall_seconds=1, cpu_seconds=1,
                                                  peak_rss_mib=1, result=results[0])]),
                          dict(measurements=[dict(workload='startup-to-b', wall_seconds=1, cpu_seconds=1,
                                                  peak_rss_mib=1, result=results[1])]))['rows']
        self.assertFalse(rows[0]['identical_result'])
