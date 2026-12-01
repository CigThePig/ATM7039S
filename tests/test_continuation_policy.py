"""Continuation-policy enforcement on a small synthetic machine (no firmware).

The fixture is a real Unicorn ARM machine wrapped by the production
``RuntimeLoader`` and ``Runtime`` release/stop logic: modeled RAM of
``CAPACITY`` bytes, a "relocated text" range that executes hand-assembled
instructions, a stale "linked image" range, one MMIO page and a NoC page. The
inherited loader callbacks (unmapped access, MMIO read/write) are registered
the way the boot chain registers them, so routing, bounds, DMA, exceptions and
lifecycle are exercised with genuine hooks and genuine instruction execution.
Firmware-backed continuation from replayed checkpoints is tested in
``tests/test_uboot_relocation.py``.
"""
import hashlib
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

from unicorn import (Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_UNMAPPED,
                     UC_HOOK_MEM_WRITE)
from unicorn import arm_const

import continuation_policy as cp
import uboot_relocation as reloc

CAPACITY = 0x00200000
TEXT = 0x00100000           # "relocated text" [TEXT, TEXT + 0x1000)
LINKED = 0x00080000         # stale original image [LINKED, LINKED + 0x1000)
MMIO = 0xb0000000
KNOWN = MMIO + 0x10         # modeled register; every other MMIO word is unknown


def arm(*words):
    return b''.join(struct.pack('<I', w) for w in words)


# Hand-assembled A32 (verified by the round-trip test below with Capstone).
MOV_R0_1 = 0xE3A00001
ADD_R0_1 = 0xE2800001
LDR_R2_R1 = 0xE5912000      # ldr r2, [r1]
STR_R2_R1 = 0xE5812000      # str r2, [r1]
LDRD_R2_R1 = 0xE1C120D0     # ldrd r2, r3, [r1]
BX_R1 = 0xE12FFF11
SVC_0 = 0xEF000000
NOP = 0xE1A00000
B_SELF = 0xEAFFFFFE


class Loader(reloc.RuntimeLoader):
    """A RuntimeLoader built without the boot chain; only the attributes the continuation path reads."""

    def __init__(self):     # noqa: D401 - deliberately does not call the boot-chain constructor
        self.A = arm_const
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        self.flat_limit = CAPACITY
        self.dram_pages = set()
        self.runtime = None
        self.failure = None
        for page in range(0, CAPACITY, 0x1000):
            if LINKED <= page < LINKED + 0x1000 or TEXT <= page < TEXT + 0x2000 or page < 0x10000:
                self.uc.mem_map(page, 0x1000)
                self.dram_pages.add(page)
        self.uc.mem_map(MMIO, 0x1000)
        self.uc.mem_map(0xb0500000, 0x1000)
        recorded = []
        for name, htype, kw in (('_unmapped', UC_HOOK_MEM_UNMAPPED, {}),
                                ('_mmio_read', UC_HOOK_MEM_READ, dict(begin=MMIO, end=MMIO + 0xfff)),
                                ('_mmio_write', UC_HOOK_MEM_WRITE, dict(begin=MMIO, end=MMIO + 0xfff))):
            recorded.append((name, htype, self.uc.hook_add(htype, getattr(self, name), **kw)))
        self.inherited_hooks = recorded


class SyntheticRuntime(reloc.Runtime):
    """Production release/stop/seal methods over a synthetic machine with a simple, complete state identity."""

    def __init__(self, code):
        self.h = Loader()
        self.h.runtime = self
        self.capacity, self.dest, self.delta = CAPACITY, TEXT, 0
        self.r = dict(text_end=0x1000, linked_base=0)
        self.st = type('St', (), dict(loaded=(LINKED, LINKED + 0x800, LINKED + 0x1000)))()
        self.removed_hooks = ['_code', '_dram_read', '_dram_write']
        self.pending_dma = []
        self.block_trace, self.write_trace = hashlib.sha256(), hashlib.sha256()
        self.dma_trace, self.mmio_trace = hashlib.sha256(), hashlib.sha256()
        self.terminal = dict(outcome='synthetic-checkpoint')
        self.mmio_log = []
        self.unmapped_calls = 0
        self.sealed = None
        self.h.uc.mem_write(TEXT, code)
        self.h.uc.reg_write(arm_const.UC_ARM_REG_PC, TEXT)
        self.h.uc.reg_write(arm_const.UC_ARM_REG_SP, 0x8000)
        self.checkpoints = {'command-loop-entry': dict(checkpoint='command-loop-entry')}
        self.checkpoints['command-loop-entry'].update(self.state_identity()[0])
        self._seal()

    def linked(self, runtime):
        return runtime

    def state_identity(self):
        uc = self.h.uc
        regs = [uc.reg_read(getattr(arm_const, f'UC_ARM_REG_R{i}')) for i in range(13)] + \
            [uc.reg_read(r) for r in (arm_const.UC_ARM_REG_SP, arm_const.UC_ARM_REG_LR, arm_const.UC_ARM_REG_PC,
                                      arm_const.UC_ARM_REG_CPSR)]
        memory = hashlib.sha256()
        for page in sorted(self.h.dram_pages):
            memory.update(bytes(uc.mem_read(page, 0x1000)))
        state = dict(machine_sha256=hashlib.sha256(repr(regs).encode()).hexdigest(),
                     extended_sha256=memory.hexdigest(),
                     models_sha256=hashlib.sha256(repr(self.pending_dma).encode()).hexdigest(),
                     observer_sha256=hashlib.sha256(repr(sorted(uc.mem_regions())).encode()).hexdigest(),
                     mappings_sha256='-')
        return state, None, None

    def mmio_read(self, address, size):
        if address == KNOWN and size == 4:
            self.h.uc.mem_write(address, struct.pack('<I', 0x1234))
            self.mmio_log.append(('read', address))
            return
        self.stop('unmodeled-mmio-read', address=address, width=size)

    def mmio_write(self, uc, access, address, size, value, user):
        self.mmio_log.append(('write', address, value))


def policy(**kw):
    kw.setdefault('budget', 1000)
    return cp.ContinuationPolicy(**kw)


def run(rt, count=200):
    guard = (rt.sealed or {}).get('guard')
    if guard is not None and guard.state == 'active':
        return guard.run(count)
    rt.h.uc.emu_start(rt.h.reg('pc'), 0xffffffff, count=count)


class Encoding(unittest.TestCase):
    def test_hand_assembly_decodes_as_documented(self):
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
        md = Cs(CS_ARCH_ARM, CS_MODE_ARM)
        words = [MOV_R0_1, ADD_R0_1, LDR_R2_R1, STR_R2_R1, LDRD_R2_R1, BX_R1, SVC_0, NOP, B_SELF]
        text = [f'{i.mnemonic} {i.op_str}'.strip() for i in md.disasm(arm(*words), 0)]
        self.assertEqual(text, ['mov r0, #1', 'add r0, r0, #1', 'ldr r2, [r1]', 'str r2, [r1]', 'ldrd r2, r3, [r1]',
                                'bx r1', 'svc #0', 'mov r0, r0', 'b #0x20'])


class Release(unittest.TestCase):
    def setUp(self):
        self.rt = SyntheticRuntime(arm(MOV_R0_1, ADD_R0_1, ADD_R0_1, B_SELF))

    def assert_still_sealed(self):
        rt = self.rt
        pc = rt.h.reg('pc')
        attempts = rt.sealed['attempts']
        run(rt, 10)
        self.assertEqual((rt.h.reg('pc'), rt.sealed['attempts']), (pc, attempts + 1))
        self.assertIn('handle', rt.sealed)

    def test_01_missing_required_capabilities_are_refused(self):
        with self.assertRaisesRegex(reloc.BoundaryError, 'lacks'):
            self.rt.release_for_continuation(policy(provides=('execution-bounds',)))
        self.assert_still_sealed()

    def test_02_falsely_declared_capabilities_are_not_trusted(self):
        class Declares:
            provides = reloc.CONTINUATION_REQUIREMENTS

            def install(self, runtime):
                return []
        with self.assertRaisesRegex(reloc.BoundaryError, 'not a ContinuationPolicy'):
            self.rt.release_for_continuation(Declares())
        self.assert_still_sealed()

    def test_03_placeholder_handles_cannot_stand_in_for_hooks(self):
        """The format-2 test's placeholder (install returning a string) is now refused; a guard whose callback
        is weakened by a subclass fails its behavioural probe."""
        class Placeholder:
            provides = reloc.CONTINUATION_REQUIREMENTS

            def install(self, runtime):
                return ['policy-handle']
        with self.assertRaises(reloc.BoundaryError):
            self.rt.release_for_continuation(Placeholder())
        original = cp.ContinuationGuard.on_write
        cp.ContinuationGuard.on_write = lambda self, uc, access, address, size, value, user: None
        try:
            with self.assertRaisesRegex(reloc.BoundaryError, 'probe failed'):
                self.rt.release_for_continuation(policy())
        finally:
            cp.ContinuationGuard.on_write = original
        self.assertEqual(self.rt.sealed['failed_installations'][-1]['error'], 'ContinuationRefused')
        self.assert_still_sealed()

    def test_04_partial_installation_failure_removes_every_created_hook(self):
        def broken(uc, *a):
            return None
        bad = policy(observers=((UC_HOOK_CODE, broken, TEXT, TEXT),
                                (0xdead, broken, 1, 0)))       # invalid hook type: hook_add raises mid-install
        before = len(list(self.rt.h.uc.mem_regions()))
        with self.assertRaisesRegex(reloc.BoundaryError, 'not released'):
            self.rt.release_for_continuation(bad)
        self.assertEqual(len(list(self.rt.h.uc.mem_regions())), before)
        self.assert_still_sealed()
        # No guard hook survives: a subsequent valid release runs exactly its own hooks.
        guard = self.rt.release_for_continuation(policy(stop_at=(TEXT + 0xc,)))
        run(self.rt)
        self.assertEqual(guard.terminal['outcome'], 'continuation-boundary')

    def test_05_modified_live_checkpoint_state_is_refused(self):
        uc = self.rt.h.uc
        uc.reg_write(arm_const.UC_ARM_REG_R5, 99)
        with self.assertRaisesRegex(reloc.BoundaryError, 'differs from checkpoint'):
            self.rt.release_for_continuation(policy())
        uc.reg_write(arm_const.UC_ARM_REG_R5, 0)
        self.assert_still_sealed()

    def test_06_07_duplicate_installation_and_repeated_release_are_refused(self):
        guard = self.rt.release_for_continuation(policy(stop_at=(TEXT + 0xc,)))
        with self.assertRaisesRegex(reloc.BoundaryError, 'not sealed'):
            self.rt.release_for_continuation(policy())
        self.assertEqual(guard.state, 'active')
        self.assertEqual(sum(1 for c, _ in guard.handles if c == 'execution-bounds+dma-commit'), 1)

    def test_08_stale_callback_routing_is_refused_and_detected(self):
        self.rt.h.runtime = None
        with self.assertRaisesRegex(reloc.BoundaryError, 'route'):
            self.rt.release_for_continuation(policy())
        self.rt.h.runtime = self.rt
        guard = self.rt.release_for_continuation(policy())
        self.rt.h.runtime = None
        guard.run(50)
        self.assertEqual(guard.terminal['outcome'], 'stale-callback-routing')
        # A removed guard's callback never lets execution continue.
        self.rt.h.runtime = self.rt
        guard.state = 'removed'
        pc = self.rt.h.reg('pc')
        guard.on_block(self.rt.h.uc, pc, 4, None)
        self.assertEqual(guard.violations[-1]['kind'], 'callback-while-removed')


class Enforcement(unittest.TestCase):
    def guarded(self, words, setup=None, **kw):
        rt = SyntheticRuntime(arm(*words))
        if setup:
            setup(rt)
            rt.checkpoints['command-loop-entry'].update(rt.state_identity()[0])
        guard = rt.release_for_continuation(policy(**kw))
        run(rt)
        return rt, guard

    def test_09_unexpected_execution_target(self):
        rt, guard = self.guarded([BX_R1], lambda rt: rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, 0x4000))
        self.assertEqual((guard.terminal['outcome'], guard.terminal['address']), ('unexpected-execution-target', 0x4000))
        rt, guard = self.guarded([BX_R1], lambda rt: rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, LINKED))
        self.assertEqual(guard.terminal['outcome'], 'stale-linked-execution')

    def test_09b_block_crossing_the_permitted_end(self):
        rt, guard = self.guarded([NOP, NOP, NOP, NOP], executable=((TEXT, TEXT + 8),))
        self.assertEqual(guard.terminal['outcome'], 'unexpected-execution-target')
        self.assertIn('crosses', guard.terminal['detail'])

    def test_10_read_outside_modeled_ram(self):
        for address in (CAPACITY, CAPACITY + 0x100, 0x7ffff000, 0x90000000, 0xc0000000):
            with self.subTest(address=hex(address)):
                rt, guard = self.guarded([LDR_R2_R1, B_SELF],
                                         lambda rt: rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, address))
                # With the MMU off the unmapped callback reports the access (through the runtime's stop, delegated
                # to the guard); the guard's gap hooks cover the MMU-on case where that callback is not reached.
                self.assertEqual(guard.terminal['outcome'], 'out-of-bounds-access')
                self.assertEqual(guard.terminal['address'], address)

    def test_10b_read_of_a_page_mapped_beyond_capacity_is_still_out_of_bounds(self):
        """Minimal reproduction of Part 3's 'silent unbacked read' (reports/uboot-runtime-continuation-corrections.md):
        the early DRAM stage leaves one page mapped just beyond the declared capacity, so a read there succeeds
        without any unmapped callback, with or without the MMU. Only an explicit read bound reports it."""
        def setup(rt):
            rt.h.uc.mem_map(CAPACITY, 0x1000)
            rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, CAPACITY + 0x100)
        rt, guard = self.guarded([LDR_R2_R1, B_SELF], setup)
        self.assertEqual((guard.terminal['outcome'], guard.terminal['access'], rt.unmapped_calls),
                         ('out-of-bounds-access', 'read', 0))
        rt = SyntheticRuntime(arm(LDR_R2_R1, B_SELF))
        setup(rt)
        rt.checkpoints['command-loop-entry'].update(rt.state_identity()[0])
        guard = rt.release_for_continuation(policy(read_bounds=False, investigation=True, stop_at=(TEXT + 4,)))
        guard.run(10)
        self.assertEqual((guard.terminal['outcome'], rt.unmapped_calls), ('continuation-boundary', 0))   # silent

    def test_11_write_outside_modeled_ram(self):
        rt, guard = self.guarded([STR_R2_R1, B_SELF], lambda rt: rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, CAPACITY + 8))
        self.assertEqual((guard.terminal['outcome'], guard.terminal['access']), ('out-of-bounds-access', 'write'))
        self.assertEqual(guard.terminal['access_state'], 'not-committed')
        # The guard's write hook runs before the store is attempted, so its terminal is the first stop even though
        # Unicorn then also calls the unmapped handler for the refused store.
        self.assertEqual(rt.unmapped_calls, 1)
        rt, guard = self.guarded([STR_R2_R1, B_SELF], lambda rt: rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, 0x3000),
                                 prohibited_writes=((0x3000, 0x3100),))
        self.assertEqual((guard.terminal['outcome'], guard.terminal['access_state']), ('prohibited-write', 'committed'))

    def test_12_crossing_accesses(self):
        def at(address):
            return lambda rt: rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, address)
        # ldrd starting 4 bytes below the RAM top reads 8 bytes: Unicorn reports it as two 4-byte reads,
        # and the second starts in the gap.
        rt, guard = self.guarded([LDRD_R2_R1, B_SELF], at(CAPACITY - 4))
        self.assertEqual(guard.terminal['outcome'], 'out-of-bounds-access')
        # A store crossing the RAM top.
        rt, guard = self.guarded([STR_R2_R1, B_SELF], at(CAPACITY - 2))
        self.assertEqual((guard.terminal['outcome'], guard.terminal['access']), ('out-of-bounds-access', 'write'))
        self.assertEqual(guard.terminal['access_state'], 'partially-committed' if (CAPACITY - 0x1000) in rt.h.dram_pages
                         else 'not-committed')
        # An unaligned in-range read crossing a page boundary maps the next page and continues.
        rt, guard = self.guarded([LDR_R2_R1, NOP, B_SELF], at(0x10ffe), stop_at=(TEXT + 8,))
        self.assertEqual(guard.terminal['outcome'], 'continuation-boundary')
        self.assertIn(0x11000, rt.h.dram_pages)

    def test_13_14_invalid_dma_and_pending_dma_ordering(self):
        def pending(items):
            return lambda rt: rt.pending_dma.extend(items)
        rt, guard = self.guarded([NOP, B_SELF], pending([(0x5000, b'A' * 16), (0x5008, b'B' * 16)]),
                                 stop_at=(TEXT + 4,))
        self.assertEqual(guard.terminal['outcome'], 'continuation-boundary')
        # Queue order: the second transfer overwrites the overlap.
        self.assertEqual(bytes(rt.h.uc.mem_read(0x5000, 24)), b'A' * 8 + b'B' * 16)
        self.assertEqual((guard.dma_commits, rt.pending_dma), (2, []))
        # Committed before the first instruction executes: a load in the first block sees DMA data.
        rt, guard = self.guarded([LDR_R2_R1, B_SELF], lambda rt: (rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, 0x6000),
                                                                  rt.pending_dma.append((0x6000, b'\x78\x56\x34\x12'))))
        self.assertEqual(rt.h.reg('r2'), 0x12345678)
        rt, guard = self.guarded([NOP, B_SELF], pending([(CAPACITY - 8, b'C' * 16)]))
        self.assertEqual((guard.terminal['outcome'], guard.terminal['access_state']), ('dma-out-of-bounds', 'not-committed'))
        self.assertEqual(len(rt.pending_dma), 1)

    def test_13b_dma_into_a_prohibited_range_is_refused_like_a_cpu_store(self):
        """Review issue 1: DMA obeys prohibited write ranges, not only the RAM bounds."""
        def pending(rt):
            rt.h.uc.mem_write(0x3000, b'\x11' * 32)
            rt.pending_dma.append((0x2ff8, b'D' * 16))           # overlaps [0x3000, 0x3100) by 8 bytes
        rt, guard = self.guarded([NOP, B_SELF], pending, prohibited_writes=((0x3000, 0x3100),))
        self.assertEqual((guard.terminal['outcome'], guard.terminal['access_state']),
                         ('dma-prohibited-write', 'not-committed'))
        self.assertEqual(bytes(rt.h.uc.mem_read(0x2ff8, 40)), b'\0' * 8 + b'\x11' * 32)   # nothing written
        self.assertEqual((guard.dma_commits, len(rt.pending_dma)), (0, 1))
        # Adjacent but non-overlapping DMA is still committed.
        rt, guard = self.guarded([NOP, B_SELF], lambda rt: rt.pending_dma.append((0x2ff0, b'E' * 16)),
                                 prohibited_writes=((0x3000, 0x3100),), stop_at=(TEXT + 4,))
        self.assertEqual((guard.terminal['outcome'], guard.dma_commits), ('continuation-boundary', 1))

    def test_13c_a_guard_whose_dma_check_ignores_prohibited_ranges_fails_its_probe(self):
        original = cp.ContinuationGuard.dma_violation

        def weakened(self, target, data):
            return None if cp.iv.covers(0, self.capacity, target, len(data)) else 'dma-out-of-bounds'
        cp.ContinuationGuard.dma_violation = weakened
        try:
            rt = SyntheticRuntime(arm(NOP))
            with self.assertRaisesRegex(reloc.BoundaryError, 'probe failed'):
                rt.release_for_continuation(policy(prohibited_writes=((0x3000, 0x3100),)))
        finally:
            cp.ContinuationGuard.dma_violation = original

    def test_rejected_block_is_not_counted_or_traced(self):
        """Review issue 5: blocks and the cumulative trace count executed blocks only."""
        rt = SyntheticRuntime(arm(BX_R1))
        rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, 0x4000)
        rt.checkpoints['command-loop-entry'].update(rt.state_identity()[0])
        expected = rt.block_trace.copy()
        guard = rt.release_for_continuation(policy())
        guard.run()
        expected.update(struct.pack('<II', TEXT, 4))             # only the executed bx block
        self.assertEqual((guard.terminal['outcome'], guard.blocks, guard.bytes),
                         ('unexpected-execution-target', 1, 4))
        self.assertEqual(guard.terminal['rejected_block']['address'], 0x4000)
        self.assertEqual(rt.block_trace.hexdigest(), expected.hexdigest())

    def test_15_unknown_mmio_access(self):
        rt, guard = self.guarded([LDR_R2_R1, B_SELF], lambda rt: rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, MMIO + 0x40))
        self.assertEqual(guard.terminal['outcome'], 'unmodeled-mmio-read')
        rt, guard = self.guarded([LDR_R2_R1, NOP, B_SELF], lambda rt: rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, KNOWN),
                                 stop_at=(TEXT + 4,))
        self.assertEqual((guard.terminal['outcome'], rt.h.reg('r2'), rt.mmio_log), ('continuation-boundary', 0x1234,
                                                                                  [('read', KNOWN)]))

    def test_16_unexpected_cpu_exception(self):
        rt, guard = self.guarded([SVC_0, B_SELF])
        t = guard.terminal
        self.assertEqual((t['outcome'], t['number']), ('unexpected-cpu-exception', 2))
        self.assertIn('dfsr', t)

    def test_17_18_successful_bounded_continuation_then_reseal(self):
        rt, guard = self.guarded([MOV_R0_1, ADD_R0_1, ADD_R0_1, B_SELF], stop_at=(TEXT + 0xc,))
        self.assertEqual((guard.terminal['outcome'], rt.h.reg('r0'), rt.h.reg('pc')), ('continuation-boundary', 3,
                                                                                    TEXT + 0xc))
        summary = rt.end_continuation()
        self.assertEqual(summary['state'], 'removed')
        pc = rt.h.reg('pc')
        run(rt, 10)
        self.assertEqual(rt.h.reg('pc'), pc)          # resealed
        # The machine moved, so it no longer equals the final checkpoint: a second release is refused.
        with self.assertRaisesRegex(reloc.BoundaryError, 'differs from checkpoint'):
            rt.release_for_continuation(policy())

    def test_budget_terminates(self):
        rt, guard = self.guarded([B_SELF], budget=50)
        # Exactly ``budget`` blocks execute; the next one is stopped before executing and is not counted.
        self.assertEqual((guard.terminal['outcome'], guard.blocks), ('continuation-budget', 50))
        self.assertEqual(guard.terminal['rejected_block'], dict(address=TEXT, size=4))

    def test_trace_continuity_uses_format_2_encodings(self):
        rt = SyntheticRuntime(arm(STR_R2_R1, NOP, B_SELF))
        rt.h.uc.reg_write(arm_const.UC_ARM_REG_R1, 0x7000)
        rt.h.uc.reg_write(arm_const.UC_ARM_REG_R2, 0xabcd)
        rt.checkpoints['command-loop-entry'].update(rt.state_identity()[0])
        expected_blocks, expected_writes = rt.block_trace.copy(), rt.write_trace.copy()
        guard = rt.release_for_continuation(policy(stop_at=(TEXT + 8,)))
        run(rt)
        self.assertEqual(guard.terminal['outcome'], 'continuation-boundary')
        expected_blocks.update(struct.pack('<II', TEXT, 12))   # one block: str, nop, b
        expected_writes.update(struct.pack('<IBQ', 0x7000, 4, 0xabcd))
        self.assertEqual(rt.block_trace.hexdigest(), expected_blocks.hexdigest())
        self.assertEqual(rt.write_trace.hexdigest(), expected_writes.hexdigest())

    def test_part4_dma_observers_see_every_decision_and_cannot_bypass_it(self):
        seen = []
        rt, guard = self.guarded([NOP, B_SELF], lambda rt: rt.pending_dma.extend([(0x5000, b'A' * 16)]),
                                 stop_at=(TEXT + 4,), dma_observers=(lambda t, d, v: seen.append((t, len(d), v)),))
        self.assertEqual(seen, [(0x5000, 16, None)])
        self.assertEqual(guard.dma_commits, 1)
        seen.clear()

        def tamper(t, d, v):            # an observer that tries to change the queue must not change the decision
            seen.append((t, v))
            rt2.pending_dma.clear()
        rt2 = SyntheticRuntime(arm(NOP, B_SELF))
        rt2.pending_dma.append((0x5000, b'B' * 8))
        rt2.checkpoints['command-loop-entry'].update(rt2.state_identity()[0])
        g2 = rt2.release_for_continuation(policy(stop_at=(TEXT + 4,), prohibited_writes=((0x5000, 0x5004),),
                                                 dma_observers=(tamper,)))
        run(rt2)
        self.assertEqual(seen, [(0x5000, 'dma-prohibited-write')])
        self.assertEqual((g2.terminal['outcome'], g2.dma_commits), ('dma-prohibited-write', 0))
        self.assertEqual(bytes(rt2.h.uc.mem_read(0x5000, 8)), b'\0' * 8)

    def test_part4_resume_only_after_a_clean_boundary(self):
        rt, guard = self.guarded([MOV_R0_1, ADD_R0_1, ADD_R0_1, B_SELF], stop_at=(TEXT + 4, TEXT + 0xc))
        self.assertEqual((guard.terminal['pc'], rt.h.reg('r0')), (TEXT + 4, 1))
        guard.resume()
        run(rt)
        self.assertEqual((guard.terminal['outcome'], guard.terminal['pc'], rt.h.reg('r0')),
                         ('continuation-boundary', TEXT + 0xc, 3))
        self.assertEqual(guard.summary()['resumed_boundaries'], 1)
        rt, guard = self.guarded([B_SELF], budget=5)
        with self.assertRaises(cp.ContinuationRefused):
            guard.resume()                                 # a budget stop is never resumable
        rt, guard = self.guarded([SVC_0, B_SELF])
        with self.assertRaises(cp.ContinuationRefused):
            guard.resume()

    def test_part4_maintenance_stop_coalesces_and_resumes_without_changing_execution(self):
        import dram_backing

        class Backing:                  # stands in for the page backing: counts coalesce calls
            def __init__(self):
                self.fresh, self.maintenance, self.calls = dram_backing.THRESHOLD, False, 0

            def coalesce(self):
                self.calls += 1
                self.fresh = 0
        words = [MOV_R0_1, ADD_R0_1, ADD_R0_1, B_SELF]
        plain, g1 = self.guarded(words, stop_at=(TEXT + 0xc,))
        rt = SyntheticRuntime(arm(*words))
        guard = rt.release_for_continuation(policy(stop_at=(TEXT + 0xc,)))
        guard.backing = Backing()
        guard.run()                                         # uncounted run: maintenance stops are allowed
        self.assertEqual(guard.backing.calls, 1)
        self.assertEqual(guard.maintenance_stops, 1)
        self.assertEqual((guard.terminal['outcome'], guard.blocks, rt.h.reg('r0')),
                         (g1.terminal['outcome'], g1.blocks, plain.h.reg('r0')))
        self.assertEqual(rt.block_trace.hexdigest(), plain.block_trace.hexdigest())

    def test_part4_block_observers_do_not_see_a_block_the_guard_stopped(self):
        seen = []
        rt, guard = self.guarded([MOV_R0_1, B_SELF], stop_at=(TEXT,),
                                 observers=((UC_HOOK_BLOCK, lambda uc, a, s, u: seen.append(a), 1, 0),))
        self.assertEqual((guard.terminal['outcome'], seen), ('continuation-boundary', []))

    def test_read_bounds_can_be_disabled_only_for_a_declared_investigation(self):
        rt = SyntheticRuntime(arm(NOP))
        with self.assertRaisesRegex(reloc.BoundaryError, 'investigation'):
            rt.release_for_continuation(policy(read_bounds=False))
        guard = rt.release_for_continuation(policy(read_bounds=False, investigation=True))
        self.assertNotIn('memory-read-bounds', guard.summary()['hooks'])


if __name__ == '__main__':
    unittest.main()
