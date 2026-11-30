#!/usr/bin/env python3
"""Continue original RG35XX U-Boot from the live pre-relocation checkpoint.

The same Unicorn machine that ran Boot ROM services, the loader, app.bin and
U-Boot startup executes the original relocation branch, monitor copy,
relocation walk, relocated continuation, BSS clear, ``board_init_r`` and the
28-slot runtime schedule, stopping at the first entry into the command loop.

Execution starts from ``uboot_startup`` checkpoint B (``before-relocation-
branch``). A deliberate execution-policy transition replaces the startup
per-instruction observer with relocation-aware policies on the same loader
object. No relocated image, BSS contents or runtime pointer is produced by the
harness. ``relocation_reference`` independently predicts the copy, fixups and
BSS placement from static inputs; the observer compares its predictions with
the live state at each checkpoint.
"""
import argparse
from bisect import bisect_right
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, asdict
from functools import lru_cache
import gc
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import struct
import sys

from unicorn import (Uc, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_HOOK_INTR, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE,
                     UC_MEM_FETCH_UNMAPPED, UcError)
from unicorn import arm_const

import boot_chain as boot
import continuation_policy as cpolicy
import dram_backing
import experiment_cache as cache
import intervals as iv
import runtime_state_inventory as inventory
import relocation_reference as ref
import sd2_dram_analysis as sd2
import uboot_analysis as static
import uboot_runtime_models as models
import uboot_startup as startup
from unified_loader import BoundaryError

VERSION = 2   # format 1: revision 7e53319, evidence SHA-256 4a531df1… (see CHECKPOINT_HISTORY)
EVIDENCE = static.ROOT / 'evidence/firmware/uboot-relocation.json'
STARTUP_EVIDENCE = startup.EVIDENCE
U32 = 1 << 32
B = startup.CHECKPOINTS[1]
CHECKPOINTS = ('relocation-entry', 'monitor-copy-complete', 'relocation-fixups-complete',
               'relocated-continuation', 'relocated-bss-cleared', 'board-init-r-entry', 'command-loop-entry')
LETTERS = dict(zip(CHECKPOINTS, 'CDEFGHI'))
TERMINAL_FIELDS = ('outcome', 'pc', 'linked_pc', 'phase', 'blocks')
HEAP_TERMS = {
    'reserved_arena': 'the [heap, monitor) interval reserved by board_init_f arithmetic',
    'initialized_arena': 'the reserved arena after the original mem_malloc_init cleared it (slot init-runtime-heap)',
    'observed_request': 'a malloc/calloc entry with its arguments; calloc sizes are the 32-bit product',
    'observed_result': 'the value returned to that call site with the matching stack pointer',
    'requested_size': 'bytes asked for; chunk headers and alignment padding are not included',
    'observed_request_high_water': 'end of the highest requested interval returned inside the arena so far',
    'live_allocation': 'not established by this observer (no free/realloc/metadata tracking)',
    'allocator_metadata': 'not observed (dlmalloc chunk headers, bins, top chunk)',
    'independently_placed_data': 'CPU or DMA writes inside the arena by code that did not obtain the interval from '
                                 'an observed call (e.g. framebuffer and kinfo placement); ownership is unknown',
    'unknown_ownership': 'every arena byte not inside an observed result interval',
}
CHECKPOINT_FORMAT = 2         # format 1: revision 7e53319 (see CHECKPOINT_HISTORY)
TRACE_FORMAT = 2
CHECKPOINT_HISTORY = [
    dict(format=1, revision='7e53319a88f7ea672cf312f66ce7565ae7009d28',
         evidence_sha256='4a531df1127b33d44fb9f81022af424a93a6789dd019538c338e9fd9d992a437',
         omitted='pending DMA and allocator returns bound by count only; SD card app/rca/blocklen/size and command '
                 'history; PMIC known/hypothesis state; memory mappings; observer state; read/write and '
                 'known/unknown indistinguishable in the MMIO trace; values truncated to 32 bits in the write trace',
         scenario_identity='full scenario including the stopping boundary; replay rewrote it'),
    dict(format=2, change='complete identities for pending operations and card state, mapping and observer digests, '
                          'trace format 2, scenario identity without the stopping boundary, live-state verification '
                          'at replay, pre-injection checkpoint at the stopping boundary'),
]
CONTINUATION_REQUIREMENTS = ('execution-bounds', 'memory-read-bounds', 'memory-write-bounds', 'dma-commit',
                             'mmio-dispatch', 'exception-trap')
TRACE_ENCODINGS = {
    'block_trace': 'per executed block: <II address, size> (unchanged from format 1)',
    'cpu_write_trace': 'per CPU store observed by the write hook: <IBQ address, width, value (64-bit)>; DMA commits '
                       'and harness control writes are not CPU stores and are not in this trace',
    'dma_write_trace': 'per DMA commit: <II destination, length> + SHA-256 of the committed bytes',
    'mmio_trace': 'per modeled access: <BIIBBQ op (0 read, 1 write), runtime PC, address, width, value known, value> '
                  '+ first 8 bytes of SHA-256(rule)',
    'format_1': 'write trace <IIB address, value truncated to 32 bits, width>; MMIO <IIBI pc, address, width, value or 0> '
                'without the operation or a known flag',
}
CORRECTIONS = [
    dict(id='RELOC-CORR-001', component='relocation_reference', kind='verifier',
         summary='Bounds test "not 0 <= o and o + size <= n" accepted reads and writes past the modeled span; guard tests '
                 'flagged only targets below the monitor or copied image; SparseMemory.load did not mark bytes known; '
                 'contiguous host buffer spanning source and destination; unbounded Python copy-count loop.',
         effect='No committed format-1 prediction depended on an out-of-span access; control classifications for '
                'targets above the copied image are corrected. Replaced by a bounded sparse model (reference format 2).'),
    dict(id='RELOC-CORR-002', component='Runtime.stop', kind='failure-reporting',
         summary='The unexpected-relocation-write path passed pc= to stop(), which also sets pc: TypeError instead of a '
                 'terminal record. Reserved terminal fields are now protected and the store PC is store_pc.',
         effect='No committed run took that path.'),
    dict(id='RELOC-CORR-003', component='checkpoint identity', kind='checkpoint-format',
         summary='Pending DMA and allocator returns were bound by count; SD card app/rca/blocklen and history, PMIC '
                 'hypothesis state, mappings and observer state were unbound; the stopping boundary was part of the '
                 'scenario identity and replay rewrote it; replay did not verify the yielded live state.',
         effect='Checkpoint format 2; all runtime checkpoint identities change by declaration.'),
    dict(id='RELOC-CORR-004', component='experiment cache', kind='reproducibility',
         summary='Cache entries were keyed by release and scenario name only and check/build could read them.',
         effect='Content-addressed manifest cache (schema 2); check never reads the cache.'),
    dict(id='RELOC-CORR-005', component='allocator observer', kind='instrumentation',
         summary="calloc's internal malloc call was counted as a second allocation; malloc recorded r1 as an argument.",
         effect='calls counts outer requests only; nested calls are recorded with depth and nested_in.'),
    dict(id='RELOC-CORR-006', component='traces', kind='trace-format',
         summary='MMIO trace did not distinguish reads from writes or unknown from zero; write trace truncated values '
                 'to 32 bits; DMA commits were in no trace.',
         effect='Trace format 2 (TRACE_ENCODINGS).'),
    dict(id='RELOC-CORR-007', component='acceptance at G', kind='verification',
         summary='BSS store count, vector targets, extra-word clearing, relocation-table preservation and pointer tables '
                 'were recorded but not enforced.',
         effect='Enforced for reference runs (bss_result.reference_invariants), recorded for controls.'),
    dict(id='RELOC-CORR-008', component='region accounting', kind='instrumentation',
         summary='Writes and DMA were attributed to the region containing their start address only; execution was '
                 'accepted for a block that started inside the relocated text without checking its end.',
         effect='Accesses are split at region boundaries; block ends are checked.'),
]
BUDGET = 40_000_000            # basic blocks executed after checkpoint B
METHOD = ('same Unicorn machine from block 0 through U-Boot startup; deliberate policy transition at checkpoint B; '
          'original relocation and runtime instructions with declared peripheral models')
NOC_PAGE = 0xb0500000          # vendor owl_dss.c "set noc priority" store
LIMITS = [
    'Unicorn executes relocated code coherently. Physical I-cache, D-cache, TLB and branch-predictor visibility are not '
    'established by these runs.',
    'Peripheral responses are declared models: UART ready, synthetic timer, I2C commands complete immediately, a read-only '
    'SDHC card backed by the verified image in the boot slot and no card in the other slot, DMA completion committed at the '
    'next basic-block boundary, SPS power-gate acknowledgement and listed read-modify-write reset hypotheses.',
    'PMIC registers without an inherited or written value use listed hypotheses. ADC readings of zero make the firmware '
    'report no wall adapter and no battery voltage.',
    'The HYP-mode path remains statically identified and unexecuted.',
    'Execution stops at the first command-loop entry. No boot command, script or Linux payload executes.',
    'Reset hypotheses are register-global, not restricted to the sites where they were first traced.',
    'Allocator observation covers malloc/calloc entries and returns only; live heap ownership is not established.',
    'Unicorn commits a store before a write hook can stop it and partially commits a store that crosses unmapped '
    'memory; terminal records state committed, partially-committed or not-committed instead of "prevented".',
]

# Registers read before any firmware store, whose values only feed a
# read-modify-write or an explicitly identified consumer. Each carries the
# evidence used to admit it. The observer records the consuming sites.
RESET_HYPOTHESES = {
    0xb01b0000: ('GPIO_AOUTEN', 'gpio direction read-modify-write'),
    0xb01b0004: ('GPIO_AINEN', 'gpio direction read-modify-write'),
    0xb01b0008: ('GPIO_ADAT', 'gpio data read-modify-write'),
    0xb01b000c: ('GPIO_BOUTEN', 'gpio direction read-modify-write'),
    0xb01b0010: ('GPIO_BINEN', 'gpio direction read-modify-write'),
    0xb01b0014: ('GPIO_BDAT', 'gpio data read-modify-write'),
    0xb01b0024: ('GPIO_COUTEN', 'gpio direction read-modify-write'),
    0xb01b0028: ('GPIO_CINEN', 'gpio direction read-modify-write'),
    0xb01b002c: ('GPIO_CDAT', 'gpio data read-modify-write'),
    0xb01b0040: ('MFP_CTL0', 'pin-mux field read-modify-write'),
    0xb01b0044: ('MFP_CTL1', 'pin-mux field read-modify-write'),
    0xb01b006c: ('PAD_ST0', 'pad Schmitt-trigger read-modify-write'),
    0xb0160024: ('CMU_LCDCLK', 'clock divider read-modify-write'),
    0xb0160030: ('CMU_DECLK', 'clock divider read-modify-write'),
    0xb0160050: ('CMU_SD0CLK', 'clock divider read-modify-write'),
    0xb0160058: ('CMU_SD2CLK', 'clock divider read-modify-write'),
    0xb0160070: ('CMU_PWM0CLK', 'clock divider read-modify-write'),
    0xb02a0000: ('LCD_CTL', 'LCD control read-modify-write'),
    0xb02a0004: ('LCD_SIZE', 'LCD timing read-modify-write'),
    0xb02a000c: ('LCD_TIM1', 'LCD timing read-modify-write'),
    0xb02c0054: ('HDMI_CR', 'HDMI hot-plug control; bit 29 clear after the store means no cable'),
    0xb02e0100: ('PATH0_CTL', 'display path read-modify-write'),
    0xb02e0250: ('PATH0_DITHER', 'dither read-modify-write'),
    0xb02e0400: ('VIDEO0_CFG', 'layer configuration read-modify-write'),
    0xb02e0464: ('VIDEO0_CFG2', 'layer configuration read-modify-write'),
    0xb02e1000: ('OUTPUT_CTL', 'output selection read-modify-write'),
    0xb0021000: ('GICD_CTLR', 'GICv2 architectural reset value 0'),
    0xb0020100: ('GICC_CTLR', 'GICv2 architectural reset value 0'),
    **{0xb0021180 + 4 * i: (f'GICD_ICENABLER{i}', 'GICv2 SPI enable reset value 0; SGI bits read as zero here')
       for i in range(32)},
}
PMIC_HYPOTHESES = {
    0x01: ('ATC2603C_PMU_SYS_CTL1', 0, 'printed as PMU_CTL1 only'),
    0x2e: ('ATC2603C_PMU_OV_INT_EN', 0, 'read-modify-write'),
    0x3a: ('ATC2603C_PMU_CHARGER_CTL1', 0, 'read-modify-write'),
    0x40: ('ATC2603C_PMU_BATVADC', 0, 'battery ADC: zero voltage'),
    0x42: ('ATC2603C_PMU_WALLVADC', 0, 'wall adapter ADC: zero voltage'),
}
# Synthetic sensitivity experiments only (tools/hypothesis_audit.py): alternative values for declared hypotheses.
# Empty in every reference and control run. A non-empty override is recorded as an injection, so checkpoint
# identities of a sensitivity run can never equal reference identities.
HYPOTHESIS_OVERRIDES = {}
PMIC_OVERRIDES = {}
HYPOTHESIS_SCOPE = ('register-global: value 0 answers any read of this word before the firmware stores to it; '
                    'consuming sites are observed and listed, not enforced')


def hypothesis_provenance(results):
    """Per-register provenance, with the consuming linked PCs observed across every run in the matrix."""
    sites = {}
    for result in results.values():
        for address, row in ((result.get('peripherals') or {}).get('hypotheses') or {}).items():
            sites.setdefault(int(address, 16), set()).update(row['consuming_sites'])
    out = {}
    for address, (name, rationale) in RESET_HYPOTHESES.items():
        gic = name.startswith('GIC')
        out[hex(address)] = dict(
            name=name, value=0, evidence=rationale, scope=HYPOTHESIS_SCOPE,
            source='ARM GICv2 architecture reset value' if gic else
                   'vendor-uboot arch/arm/include/asm/arch-owl/actions_reg_atm7059.h (address and name; value not given)',
            effect=('initial interrupt-controller state' if gic else 'no-cable HDMI path' if name == 'HDMI_CR' else
                    'fields the firmware does not set keep 0 through a read-modify-write'),
            uncertainty='physical reset value not established; SoC integration of the GIC' if gic else
                        'physical reset value not established',
            consuming_sites=sorted(sites.get(address, ())), runs_consuming=sum(
                1 for r in results.values() if hex(address) in ((r.get('peripherals') or {}).get('hypotheses') or {})))
    return out


PMIC_BUS = 0xb0174000          # I2C1, selected by the firmware's own pmu_config.bus_id = 1


@dataclass(frozen=True)
class Scenario:
    name: str
    startup: str = 'sd2-reference'
    control: str | None = None
    budget: int = BUDGET
    through: str = CHECKPOINTS[-1]

    @property
    def classification(self):
        if self.control == 'instruction-budget':
            return 'restricted instruction budget control'
        if self.control:
            return 'fault-injected or synthetic control'
        base = startup.SCENARIOS[self.startup].classification
        if base == 'continuous reference under modeled hardware':
            return 'continuous reference under modeled hardware'
        return base


def _s(name, **kw):
    return Scenario(name, **kw)


RELOCATION_CONTROLS = ('relocation-unsupported-type', 'relocation-symbol-index', 'relocation-misaligned-target',
                       'relocation-outside-image', 'relocation-outside-memory', 'relocation-duplicate-record',
                       'relocation-table-bounds', 'relocation-overlap', 'incorrect-delta', 'invalid-destination',
                       'insufficient-memory', 'zero-delta', 'incorrect-continuation',
                       'invalid-bss-boundary', 'bss-nonzero-sensitivity')
# Controls added by the corrective review (not part of the historical 50-scenario matrix).
CORRECTIVE_CONTROLS = ('relocation-copy-bound',)
RUNTIME_CONTROLS = ('incorrect-relocated-pointer', 'runtime-out-of-bounds', 'unknown-peripheral', 'stalled-peripheral',
                    'runtime-initializer-nonzero', 'instruction-budget', 'invalid-startup-checkpoint',
                    'incorrect-predecessor')
SCENARIOS = {item.name: item for item in (
    _s('sd0-reference', startup='sd0-reference'), _s('sd2-reference'),
    _s('128m', startup='128m'), _s('512m', startup='512m'),
    _s('afi-fallback-496m', startup='afi-fallback-fits'),
    _s('padding-zero', startup='padding-zero'), _s('padding-nonzero', startup='padding-nonzero'),
    _s('padding-mixed', startup='padding-mixed'),
    *(_s(name, control=name, through=CHECKPOINTS[4]) for name in RELOCATION_CONTROLS),
    _s('incorrect-relocated-pointer', control='incorrect-relocated-pointer'),
    _s('runtime-out-of-bounds', control='runtime-out-of-bounds'),
    _s('unknown-peripheral', control='unknown-peripheral'),
    _s('stalled-peripheral', control='stalled-peripheral', budget=12_000_000),
    _s('runtime-initializer-nonzero', control='runtime-initializer-nonzero'),
    _s('instruction-budget', control='instruction-budget', budget=2_000),
    _s('invalid-startup-checkpoint', control='invalid-startup-checkpoint'),
    _s('incorrect-predecessor', control='incorrect-predecessor'),
    *(_s(name, control=name, through=CHECKPOINTS[4]) for name in CORRECTIVE_CONTROLS),
)}
REFERENCES = ('sd0-reference', 'sd2-reference')
CAPACITIES = ('128m', '512m')
PADDING = ('padding-zero', 'padding-nonzero', 'padding-mixed')
EXECUTABLE_RELEASES = startup.EXECUTABLE_RELEASES


def require(condition, outcome, message):
    if not condition:
        raise BoundaryError(outcome, message)


def h32(value):
    return value & (U32 - 1)


class Coverage:
    """Half-open interval union with an O(1) path for sequential accesses."""

    def __init__(self):
        self.spans = []

    def add(self, lo, hi):
        s = self.spans
        if s and s[-1][0] <= lo <= s[-1][1]:
            if hi > s[-1][1]:
                s[-1][1] = hi
            return
        s.append([lo, hi])

    def merged(self):
        return startup.intersections(0, U32, self.spans)


# ------------------------------------------------------------- static landmarks
def relocation_profile(ub, p):
    """Verify and return the relocation and runtime landmarks for one executable."""
    r, crt = p['relocate'], p['crt']
    expected = (
        (r, 'ldr', None), (r + 4, 'subs', 'r4, r0, r1'), (r + 8, 'beq', f'#{r + 0x50:#x}'),
        (r + 0xc, 'ldr', None), (r + 0x10, 'ldm', 'r1!, {sl, fp}'), (r + 0x14, 'stm', 'r0!, {sl, fp}'),
        (r + 0x18, 'cmp', 'r1, r2'), (r + 0x1c, 'blo', f'#{r + 0x10:#x}'), (r + 0x20, 'ldr', None),
        (r + 0x24, 'ldr', None), (r + 0x28, 'ldm', 'r2!, {r0, r1}'), (r + 0x2c, 'and', 'r1, r1, #0xff'),
        (r + 0x30, 'cmp', 'r1, #0x17'), (r + 0x34, 'bne', f'#{r + 0x48:#x}'), (r + 0x38, 'add', 'r0, r0, r4'),
        (r + 0x3c, 'ldr', 'r1, [r0]'), (r + 0x40, 'add', 'r1, r1, r4'), (r + 0x44, 'str', 'r1, [r0]'),
        (r + 0x48, 'cmp', 'r2, r3'), (r + 0x4c, 'blo', f'#{r + 0x28:#x}'), (r + 0x50, 'bx', 'lr'),
        (crt + 0x54, 'b', f'#{r:#x}'), (crt + 0x5c, 'bl', None), (crt + 0x60, 'ldr', None),
        (crt + 0x64, 'ldr', None), (crt + 0x68, 'mov', 'r2, #0'), (crt + 0x6c, 'cmp', 'r0, r1'),
        (crt + 0x70, 'strlo', 'r2, [r0]'), (crt + 0x74, 'addlo', 'r0, r0, #4'),
        (crt + 0x78, 'blo', f'#{crt + 0x6c:#x}'), (crt + 0x84, 'mov', 'r0, sb'),
        (crt + 0x88, 'ldr', 'r1, [sb, #0x30]'), (crt + 0x8c, 'ldr', 'pc, [pc, #8]'),
    )
    for address, mnemonic, operands in expected:
        static.at(ub, address, mnemonic, operands)
    vectors = static.target(ub, crt + 0x58)
    static.at(ub, vectors, 'ldr', 'r0, [sb, #0x30]')
    static.at(ub, vectors + 4, 'mcr', 'p15, #0, r0, c12, c0, #0')
    static.at(ub, vectors + 8, 'bx', 'lr')
    late = p['late_board']
    static.at(ub, late, 'push', '{r3, lr}')
    serial = static.target(ub, late + 4)
    if static.pc_word(ub, late + 8) != p['late_table'] or static.target(ub, late + 0xc) != p['dispatcher']:
        raise ValueError('board_init_r table or dispatcher differs from the static profile')
    hang = static.target(ub, late + 0x10)
    table = static.array(ub, p['late_table'], p['first_table'], allow_nonpointer=True)
    entries = table['entries']
    static.annotate_table(table, static.RUNTIME_LABELS)
    command = entries[-1]['target']
    static.at(ub, command, 'push', '{r3, lr}')
    main_loop = static.target(ub, command + 4)
    static.at(ub, command + 8, 'b', f'#{command + 4:#x}')
    return dict(
        linked_base=static.pc_word(ub, r), copy_end=static.pc_word(ub, r + 0xc),
        rel_start=static.pc_word(ub, r + 0x20), rel_end=static.pc_word(ub, r + 0x24),
        bss_start=static.pc_word(ub, crt + 0x60), bss_end=static.pc_word(ub, crt + 0x64),
        board_init_r_literal=static.pc_word(ub, crt + 0x8c), branch=crt + 0x54, relocate=r,
        copy_load=r + 0x10, copy_store=r + 0x14, copy_done=r + 0x20, fix_load=r + 0x28, fix_read=r + 0x3c,
        fix_store=r + 0x44, fix_done=r + 0x50, zero_delta_branch=r + 8, continuation=crt + 0x58,
        relocate_vectors=vectors, vbar_write=vectors + 4, cpu_setup=static.target(ub, crt + 0x5c),
        bss_store=crt + 0x70, bss_done=crt + 0x7c, hooks=[static.target(ub, crt + 0x7c), static.target(ub, crt + 0x80)],
        board_init_r_jump=crt + 0x8c, board_init_r=late, serial_initialize=serial, runtime_table=p['late_table'],
        runtime_entries=[dict(index=i, slot=row['slot'], target=row['target'], label=row['analysis_label'])
                         for i, row in enumerate(entries)],
        table_adjacent_word=table.get('adjacent_word'), dispatcher=p['dispatcher'], hang=hang,
        command_loop=command, main_loop=main_loop, text_end=p['first_table'])


def allocator_entries(ub):
    """Static malloc/calloc entry points through the MMC driver's calls (as in boot_chain.mmc_registration)."""
    fns = boot.functions_using(ub, 'owl_sd_init')
    sd_init = next(a for a in (fns[0] - 4, fns[0]) if boot.direct_callers(ub, a))
    calls = boot.call_log(ub, sd_init, boot.function_end(ub, sd_init))
    idx = next(i for i, c in enumerate(calls) if boot.describe(ub, c['args'][0]) == 'slot:%d, error mmc_init\n')
    mmc_create = calls[idx - 2]['target']
    malloc = next(c['target'] for c in calls if c['args'][0] == 0x20)
    calloc = boot.call_log(ub, mmc_create, boot.function_end(ub, mmc_create))[0]['target']
    return dict(malloc=malloc, calloc=calloc)


# ------------------------------------------------------------- loader policy
class RuntimeLoader(startup.StartupLoader):
    """StartupLoader that remembers its hook handles so the policy can be replaced in place."""
    runtime = None

    def __init__(self, *args, **kwargs):
        recorded = []
        original = Uc.hook_add

        def recording(uc, htype, callback, *a, **k):
            handle = original(uc, htype, callback, *a, **k)
            recorded.append((getattr(callback, '__name__', ''), htype, handle))
            return handle
        Uc.hook_add = recording
        try:
            super().__init__(*args, **kwargs)
        finally:
            Uc.hook_add = original
        self.inherited_hooks = recorded

    # Core registers read through the C entry point (same values as Uc.reg_read; tests compare both).
    _FAST_REGS = frozenset(('r0', 'r1', 'r2', 'r3', 'r4', 'r5', 'r6', 'r7', 'r8', 'r9', 'r10', 'r11', 'r12', 'sp',
                            'lr', 'pc', 'cpsr', 'spsr', 'sb', 'sl', 'fp', 'ip'))

    def reg(self, name):
        reader = getattr(self.uc, '_atm_reg_reader', None)
        if reader is None:
            return super().reg(name)
        rid = reader[1].get(name)
        if rid is None:
            if name not in self._FAST_REGS:
                return super().reg(name)
            rid = reader[1][name] = getattr(self.A, 'UC_ARM_REG_' + name.upper())
        if reader[0](reader[2], rid, reader[4]):
            return super().reg(name)
        return reader[3].value

    def enable_fast_registers(self):
        """Bind a direct register reader to this loader's Uc (observation only; values are identical).

        The reader lives on the Uc object, not on the loader, so it is host-side machinery outside the
        checkpointed loader attributes (runtime_state_inventory)."""
        import ctypes
        try:
            from unicorn.unicorn_py3.unicorn import uclib
            handle = self.uc._uch
        except (ImportError, AttributeError):
            return False
        value = ctypes.c_uint32()
        self.uc._atm_reg_reader = (uclib.uc_reg_read, {}, handle, value, ctypes.byref(value))
        return True

    def _map_flat(self, start, length):
        before = len(self.dram_pages)
        super()._map_flat(start, length)
        backing = dram_backing.get(self.uc)
        if backing is not None:
            backing.note_mapped(len(self.dram_pages) - before)

    def _code(self, uc, address, size, user):
        if self.runtime is None:
            return super()._code(uc, address, size, user)

    def _unmapped(self, uc, access, address, size, value, user):
        if self.runtime is None:
            return super()._unmapped(uc, access, address, size, value, user)
        self.runtime.unmapped_calls += 1
        if access == UC_MEM_FETCH_UNMAPPED:
            self.runtime.stop('unexpected-execution-target', address=address, detail='fetch from unmapped memory')
            return False
        if address < 0x80000000 and address + size <= self.flat_limit:
            self._map_flat(address, size)
            return True
        self.runtime.stop('out-of-bounds-access', address=address, width=size)
        return False

    def _mmio_read(self, uc, access, address, size, value, user):
        if self.runtime is None:
            return super()._mmio_read(uc, access, address, size, value, user)
        self.runtime.mmio_read(address, size)

    def _mmio_write(self, uc, access, address, size, value, user):
        if self.runtime is None:
            return super()._mmio_write(uc, access, address, size, value, user)
        self.runtime.mmio_write(uc, access, address, size, value, user)


class HookContext:
    """Host-side helpers handed to the runtime block hook as Unicorn user data.

    Not machine or observer state: it holds the page-coalescing backing (``dram_backing``) and a batched C
    register reader for SP and CPSR (one call per block instead of two Python ``reg`` calls; the values are the
    same registers, compared with ``Uc.reg_read`` by tests)."""
    __slots__ = ('backing', 'batch', 'handle', 'ids', 'ptrs', 'vals')

    def __init__(self, uc, backing):
        import ctypes
        self.backing = backing
        self.batch = None
        try:
            from unicorn.unicorn_py3.unicorn import uclib
            self.handle = uc._uch
            self.ids = (ctypes.c_int * 2)(arm_const.UC_ARM_REG_SP, arm_const.UC_ARM_REG_CPSR)
            self.vals = (ctypes.c_uint32 * 2)()
            self.ptrs = (ctypes.c_void_p * 2)(*(ctypes.addressof(self.vals) + 4 * i for i in range(2)))
            self.batch = uclib.uc_reg_read_batch
        except (ImportError, AttributeError):
            pass

    def sp_cpsr(self, h):
        if self.batch is not None and not self.batch(self.handle, self.ids, self.ptrs, 2):
            return self.vals[0], self.vals[1]
        return h.reg('sp'), h.reg('cpsr')


class RuntimeExecution(startup.Execution):
    loader_type = RuntimeLoader


class Release(startup.Release):
    execution_type = RuntimeExecution

    def observe(self, scenario, *, detail=False, expected_b=None):
        result = dict(scenario=asdict(scenario), classification=scenario.classification)
        st, failure = self.execute(startup.SCENARIOS[scenario.startup], through=B)
        if st is None or B not in st.checkpoints:
            result.update(terminal=dict(outcome='startup-did-not-reach-B',
                                        startup_terminal=(failure or {}).get('terminal') or (st and st.terminal)))
            return result, None
        try:
            runtime = Runtime(st, scenario, self, expected_b=expected_b)
        except BoundaryError as error:
            result.update(terminal=dict(outcome=error.outcome, detail=str(error), stage='policy-transition'),
                          inherited_b=st.checkpoints[B]['sha256'])
            return result, None
        except Exception as error:  # a harness defect before the first runtime checkpoint
            result.update(terminal=dict(outcome='harness-internal-error', error_type=type(error).__name__,
                                        detail=str(error), stage='policy-transition'),
                          inherited_b=st.checkpoints[B]['sha256'])
            return result, None
        runtime.run()
        result.update(runtime.evidence(detail))
        return result, runtime


# ------------------------------------------------------------- CPU state
MODES = {'usr': 0x1f, 'irq': 0x12, 'fiq': 0x11, 'abt': 0x17, 'und': 0x1b, 'svc': 0x13}
CP15 = (('midr', 0, 0, 0, 0), ('sctlr', 0, 1, 0, 0), ('actlr', 0, 1, 0, 1), ('cpacr', 0, 1, 0, 2),
        ('ttbr0', 0, 2, 0, 0), ('ttbr1', 0, 2, 0, 1), ('ttbcr', 0, 2, 0, 2), ('dacr', 0, 3, 0, 0),
        ('dfsr', 0, 5, 0, 0), ('ifsr', 0, 5, 0, 1), ('dfar', 0, 6, 0, 0), ('ifar', 0, 6, 0, 2),
        ('prrr', 0, 10, 2, 0), ('nmrr', 0, 10, 2, 1), ('vbar', 0, 12, 0, 0), ('contextidr', 0, 13, 0, 1))


@lru_cache(maxsize=4096)
def _decode(word, address):
    """Capstone text of one A32 word at ``address`` (pure function of its arguments, so it is memoized)."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
    ins = next(Cs(CS_ARCH_ARM, CS_MODE_ARM).disasm(struct.pack('<I', word), address))
    return f'{ins.mnemonic} {ins.op_str}'


def _cp15_reader(uc):
    """Prebuilt CP15 register structures read through the C entry point Uc.cpr_read uses (same arguments: cp 15,
    32-bit, security state 0); None when unavailable, so cp15() falls back to Uc.cpr_read."""
    reader = getattr(uc, '_atm_cp15_reader', False)
    if reader is False:
        reader = None
        try:
            import ctypes
            from unicorn.unicorn_py3.unicorn import uclib
            from unicorn.unicorn_py3.arch.arm import UcRegCP
            rows = []
            for name, opc1, crn, crm, opc2 in CP15:
                reg = UcRegCP(15, 0, 0, crn, crm, opc1, opc2, 0)
                rows.append((name, reg, ctypes.byref(reg)))
            reader = (uclib.uc_reg_read, uc._uch, arm_const.UC_ARM_REG_CP_REG, rows)
        except (ImportError, AttributeError, TypeError):
            reader = None
        uc._atm_cp15_reader = reader
    return reader


def cp15(h):
    reader = _cp15_reader(h.uc)
    values = {}
    if reader is not None:
        read, handle, rid, rows = reader
        for name, reg, ref in rows:
            reg.val = 0
            values[name] = None if read(handle, rid, ref) else reg.val
        return values
    for name, opc1, crn, crm, opc2 in CP15:
        try:
            values[name] = h.uc.cpr_read(15, opc1, crn, crm, opc2, 0, 0)
        except UcError:
            values[name] = None
    return values


def cpu_state(h, banked=False):
    values = {name: h.reg(name) for name in ('pc', *sd2.CPU_REGISTERS)}
    values['spsr'] = h.reg('spsr')
    values['cp15'] = cp15(h)
    if banked:
        values['banked'] = banked_registers(h)
    return values


def banked_registers(h):
    """Read banked SP/LR/SPSR (and FIQ r8-r12) by temporary mode switches, then restore and verify."""
    before = {name: h.reg(name) for name in ('pc', 'spsr', *sd2.CPU_REGISTERS)}
    out = {}
    try:
        for mode, bits in MODES.items():
            h.setreg('cpsr', (before['cpsr'] & ~0x1f) | bits)
            row = dict(sp=h.reg('sp'), lr=h.reg('lr'))
            if mode != 'usr':
                row['spsr'] = h.reg('spsr')
            if mode == 'fiq':
                row.update({f'r{i}': h.reg(f'r{i}') for i in range(8, 13)})
            out[mode] = row
    finally:
        h.setreg('cpsr', before['cpsr'])
    after = {name: h.reg(name) for name in ('pc', 'spsr', *sd2.CPU_REGISTERS)}
    require(after == before, 'checkpoint-state-error', 'banked register inspection changed the live CPU state')
    return out


def mapping_state(h):
    """Every Unicorn mapping with its permissions, and the contents of mappings no other digest covers."""
    rows, other = [], hashlib.sha256()
    for begin, end, perms in dram_backing.canonical_regions(h.uc):
        rows.append([begin, end, perms])
        covered = (begin < 0x80000000 and end < 0x80000000) or (0xb0000000 <= begin and end < 0xb0400000) or \
            (boot.SRAM_BASE <= begin and end < boot.SRAM_BASE + boot.SRAM_SIZE)
        if not covered:
            other.update(struct.pack('<II', begin, end))
            other.update(bytes(h.uc.mem_read(begin, end - begin + 1)))
    return dict(regions=rows, uncovered_contents_sha256=other.hexdigest())


def loader_state(h):
    """Inherited loader fields the runtime MMIO fallback (DDR/GPIO/timer oracles) can still consult."""
    g = h.gpio
    return dict(phase=h.phase, stat_prev=getattr(h, '_stat_prev', None), in_memtest=getattr(h, 'in_memtest', None),
                training=sd2.digest(getattr(h, 'training', None)), rom_failure=getattr(h, 'rom_failure', None),
                sfvd_missing=getattr(h, 'sfvd_missing', None), insns=getattr(h, 'insns', None),
                gpio_window=sd2.digest(getattr(g, 'window', None)), gpio_undriven=getattr(g, 'undriven', None))


EXTENDED_FORMAT = 2   # format 1 (7e53319) lacked mappings, loader timer/oracle state and complete model state


def extended_state(h, models_state=None):
    """Mutable emulator and model state not bound by the startup checkpoint format, as one digestible record."""
    g = h.gpio
    return dict(format=EXTENDED_FORMAT, mappings=mapping_state(h), loader_state=loader_state(h),
        cpu=cpu_state(h, banked=True),
        written_mmio=sorted(h.written_mmio), mmio_regs=sd2.word_map(h.regs),
        gpio=dict(regs=sd2.word_map(g.regs), other=sd2.word_map(g.other), now=g.now,
                  history=sd2.digest(g.history), samples=sd2.digest(g.samples), log=sd2.digest(g.log),
                  last_dat=g._last_dat, window=g.win, unexpected=sd2.digest(g.unexpected),
                  passthrough=sd2.digest(g.passthrough)),
        pmic=dict(regs=sd2.word_map(h.pmic.regs), log=sd2.digest(h.pmic.log)),
        controller=dict(sctl_state=h.sctl_state, pgsr=h.pgsr, dcu_writes=h.dcu_writes),
        loader=dict(window=h.window, flat_limit=h.flat_limit, boot_code=h.boot_code, failure=h.failure,
                    read_log=sd2.digest(h.read_log), write_requests=sd2.digest(h.write_requests),
                    dram_pages=len(h.dram_pages), inherited_stores=sd2.digest(h.inherited_stores)),
        models=models_state)


def state_digest(state):
    return sd2.digest(state)


def scenario_identity(scenario):
    """The scenario as bound into checkpoint identities: the stopping boundary is a request, not state."""
    row = asdict(scenario)
    row.pop('through')
    return row


# ------------------------------------------------------------- runtime observer
class Runtime:
    def __init__(self, st, scenario, release, expected_b=None):
        self.st, self.h, self.ub, self.p = st, st.h, st.ub, st.p
        self.scenario, self.release = scenario, release
        self.terminal = None
        self.checkpoints = {}
        self.injections = []
        self._validate_startup(expected_b)
        self._derive()
        self._install()

    # -------- transition
    def _validate_startup(self, expected_b):
        st = self.st
        record = st.checkpoints[B]
        require(record['sha256'] == startup.checkpoint_sha256(record), 'invalid-startup-checkpoint',
                'checkpoint B record does not match its own identity')
        if self.scenario.control == 'invalid-startup-checkpoint':
            expected_b = '0' * 64
            self.injections.append(dict(reason='expected startup checkpoint identity replaced by zeros'))
        if expected_b is not None:
            require(record['sha256'] == expected_b, 'invalid-startup-checkpoint',
                    'live checkpoint B differs from the expected startup identity')
        live = st.machine()
        require(live == record['machine'], 'invalid-startup-checkpoint',
                'live machine differs from the recorded checkpoint B state')
        self.b_record = record
        self.parent = record['sha256']
        if self.scenario.control == 'incorrect-predecessor':
            self.parent = hashlib.sha256(b'not-the-startup-checkpoint').hexdigest()
            self.injections.append(dict(reason='runtime predecessor identity replaced before validation'))
        require(self.parent == record['sha256'], 'incorrect-predecessor',
                'relocation predecessor does not identify the live startup checkpoint B')
        self.inherited_extended = extended_state(self.h)
        self.inherited_extended_sha256 = state_digest(self.inherited_extended)

    def _derive(self):
        ub, p, h, st = self.ub, self.p, self.h, self.st
        self.r = r = relocation_profile(ub, p)
        require(r['linked_base'] == ub.base and r['rel_start'] >= r['copy_end'] and
                r['bss_start'] == r['copy_end'] and r['bss_end'] == p['bss_end'], 'invalid-relocation-profile',
                'relocation literals disagree with the static profile')
        # Independent handoff derivation from the AFI, image extents and source FDT header.
        afi = st.afi if st.scenario.injection is None else bytes(h.uc.mem_read(boot.AFI_VA, 16))
        reported = struct.unpack_from('<I', afi, 12)[0] if afi[:3] == b'AFI' else 0
        ram = reported if reported >= 0x800000 else 0x1f000000
        extent = r['bss_end'] - r['linked_base']
        fdt_source = self.b_record['fdt']['source']
        totalsize = struct.unpack('>I', bytes(h.uc.mem_read(fdt_source + 4, 4)))[0]
        self.prediction = pred = static.reserve_reference(ram, extent, totalsize)
        delta = h32(pred['code'] - r['linked_base'])
        self.extent, self.capacity = extent, h.flat_limit
        cpu = startup.cpu(h)
        expected = dict(pc=r['branch'], sp=pred['sp'], r9=pred['gd'], r0=pred['code'],
                        lr=h32(r['continuation'] + delta))
        self.handoff = dict(expected=expected, observed={k: cpu[k] for k in expected}, ram_size=ram,
                            monitor_extent=extent, fdt_totalsize=totalsize, prediction=pred, delta=delta)
        if self.scenario.control not in ('incorrect-delta', 'invalid-destination', 'insufficient-memory',
                                         'zero-delta', 'incorrect-continuation', 'relocation-overlap'):
            require(self.handoff['observed'] == expected, 'invalid-relocation-handoff',
                    f'live handoff registers differ from the independent derivation: {self.handoff}')
        gd = bytes(h.uc.mem_read(pred['gd'], startup.GD_SIZE))
        require(gd == bytes.fromhex(self.b_record['replacement_gd']['hex']) and
                struct.unpack_from('<I', gd, 0)[0] == pred['bd'] and pred['bd'] - startup.GD_SIZE == pred['gd'] and
                struct.unpack_from('<I', gd, 0x44)[0] == delta and struct.unpack_from('<I', gd, 0x30)[0] == pred['code'],
                'invalid-relocation-handoff', 'replacement GD does not describe the reserved destination')
        require(pred['code'] + extent <= pred['tlb'] <= h.flat_limit - startup.TLB_SIZE and
                pred['heap'] + startup.HEAP_SIZE == pred['code'] and pred['sp'] < pred['fdt'] < pred['gd'],
                'invalid-relocation-handoff', 'reserved destination exceeds the inherited memory map')
        self.delta = delta
        self.dest = pred['code']
        self.hang_loop = h32(self.p['hang'] + delta)
        self.copy_len = r['copy_end'] - r['linked_base']
        iterations = ref.copy_iterations(r['linked_base'], r['copy_end'])
        self.transfer = iterations * ref.STRIDE
        self.records_expected = (r['rel_end'] - r['rel_start']) // 8
        try:
            self.allocator = allocator_entries(ub)
        except (ValueError, StopIteration, IndexError) as error:
            raise BoundaryError('invalid-relocation-profile', f'allocator entries not identified: {error}') from error
        self.reference = self._reference()

    def rt(self, linked):
        return h32(linked + self.delta)

    def linked(self, runtime):
        return h32(runtime - self.delta) if self.dest <= runtime < self.dest + self.extent else runtime

    def _reference(self, destination=None, preexisting=None, image=None, rel_end=None):
        r, ub = self.r, self.ub
        start, count = r['runtime_table'], len(r['runtime_entries'])
        image = ub.data if image is None else image
        need = max(rel_end or r['rel_end'], r['linked_base'] + self.transfer) - r['linked_base']
        if len(image) < need:
            image = image + bytes(need - len(image))
        inputs = ref.Inputs(base=r['linked_base'], copy_end=r['copy_end'], rel_start=r['rel_start'],
                            rel_end=rel_end or r['rel_end'], bss_start=r['bss_start'], bss_end=r['bss_end'],
                            destination=self.dest if destination is None else destination, image=image,
                            continuation=r['continuation'], capacity=self.capacity, monitor_extent=self.extent,
                            tables=dict(runtime=(start, count), vectors=(ub.base + 0x20, 7),
                                        early=(self.p['first_table'], 35)), preexisting=preexisting)
        return ref.predict(inputs)

    def _install(self):
        h = self.h
        for name, htype, handle in h.inherited_hooks:
            if name in ('_code', '_dram_read', '_dram_write'):
                h.uc.hook_del(handle)
        self.removed_hooks = sorted(name for name, _, _ in h.inherited_hooks
                                    if name in ('_code', '_dram_read', '_dram_write'))
        self.blocks = self.bytes = 0
        self.block_trace = hashlib.sha256()
        self.write_trace = hashlib.sha256()      # CPU stores only (trace format 2)
        self.dma_trace = hashlib.sha256()        # DMA commits (destination, length, content digest)
        self.mmio_trace = hashlib.sha256()
        self.phase = 'branch'
        self.cur_pc = None
        self.instructions = Counter()
        self.armed = {}
        self.pending_dma = []
        self.pending_returns = {}
        self.last_stall_block = None
        self.heap_ready = False
        self.heap_post, self.heap_foreign = Coverage(), Coverage()
        self.heap_foreign_sites = Counter()
        self.heap_dma = Coverage()
        self.alloc_high = 0
        self.alloc_sequence = 0
        self.alloc_entries = 0
        self.unmapped_calls = 0
        self.recent = []
        self.relocation = dict(iterations=0, copy_reads=Coverage(), copy_writes=Coverage(), writes=[],
                               consumed=[], skipped=[], unexpected_writes=[], guards=[])
        self.bss = dict(stores=0, coverage=Coverage(), nonzero=0, outside=[])
        self.cp15_trace, self.cp15_pending = [], None
        self.sealed = None
        self.slots, self.active = [], None
        self.allocations, self.mmio_rows = [], Counter()
        self.mmio_first = {}
        self.hypothesis_uses = {}
        self.console = bytearray()
        self.stale = dict(reads=Counter(), executes=Counter())
        self.fdt_reads = Coverage()
        self.sp_low = {self.h.reg('cpsr') & 0x1f: self.h.reg('sp')}
        self.sp_initial = self.h.reg('sp')
        self.slot_sp_low = None
        self._regions()
        self.region_stats = {name: dict(write=Coverage(), sites=set(), writes=0, nonzero=0)
                             for name in self.region_names}
        self.dma = models.OwlDma(self._queue_dma)
        # The card sits in the slot the loader actually read from (its boot code), independent of AFI edits.
        disk, slot = self.release.disk, self.h.boot_code
        require(slot in (0, 2), 'unsupported-configuration', f'AFI boot device slot {slot} is not SD0 or SD2')
        self.boot_slot = slot
        self.sd = {0: models.OwlSdHost(0, 0xb0230000, models.BackedSdCard(disk, disk.size) if slot == 0 else None),
                   2: models.OwlSdHost(2, 0xb0238000, models.BackedSdCard(disk, disk.size) if slot == 2 else None)}
        if self.scenario.control == 'stalled-peripheral':
            self.injections.append(dict(reason='I2C1 command-complete status withheld (stall control)'))
        self.pmic = models.Atc260xPmic(h.pmic, hypotheses={k: PMIC_OVERRIDES.get(k, v[1])
                                                           for k, v in PMIC_HYPOTHESES.items()})
        if HYPOTHESIS_OVERRIDES or PMIC_OVERRIDES:
            self.injections.append(dict(reason='synthetic sensitivity: alternative values for declared hypotheses',
                                        reset={hex(k): v for k, v in sorted(HYPOTHESIS_OVERRIDES.items())},
                                        pmic={hex(k): v for k, v in sorted(PMIC_OVERRIDES.items())}))
        self.i2c = models.OwlI2C(PMIC_BUS, {0x65: self.pmic})
        self.sps = models.SpsPowerGate()
        self.devices = [self.i2c, self.dma, self.sps, *self.sd.values()]
        uc = h.uc
        uc.mem_map(NOC_PAGE, 0x1000)
        # Host-backed page coalescing between emulation segments (dram_backing); the block hook receives it as
        # user data so it can request a maintenance stop at a block boundary.
        backing = dram_backing.attach(h)
        backing.coalesce()
        h.enable_fast_registers()
        self.hooks = [
            uc.hook_add(UC_HOOK_BLOCK, self._block, user_data=HookContext(uc, backing)),
            uc.hook_add(UC_HOOK_MEM_WRITE, self._write, begin=0, end=0x7fffffff),
            uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, a, ad, s, v, x: self.mmio_write(u, a, ad, s, v, x),
                        begin=NOC_PAGE, end=NOC_PAGE + 0xfff),
            uc.hook_add(UC_HOOK_MEM_READ, lambda u, a, ad, s, v, x: self.mmio_read(ad, s),
                        begin=NOC_PAGE, end=NOC_PAGE + 0xfff),
            uc.hook_add(UC_HOOK_INTR, lambda u, n, x: self.stop('unexpected-cpu-exception', number=n)),
            uc.hook_add(UC_HOOK_CODE, self._routine, begin=self.r['relocate'], end=self.r['fix_done']),
            uc.hook_add(UC_HOOK_MEM_READ, self._source_read, begin=self.st.loaded[0], end=self.st.loaded[2] - 1),
            # Explicit bound: the early DRAM probe leaves the page at capacity mapped, so reads there never reach
            # the unmapped callback (MMU on or off; RELOC-CORR-009, unicorn-read-anomaly.json).
            uc.hook_add(UC_HOOK_MEM_READ, self._beyond_read, begin=self.capacity, end=0x7fffffff),
            # Reads that start inside RAM but end beyond it (the start-address range test above misses them).
            uc.hook_add(UC_HOOK_MEM_READ, self._edge_read, begin=self.capacity - 8, end=self.capacity - 1),
        ]
        fdt = self.b_record['fdt']['destination_interval']
        self.hooks.append(uc.hook_add(UC_HOOK_MEM_READ, self._fdt_read, begin=fdt[0], end=fdt[1] - 1))
        for name in CHECKPOINTS:
            self.armed[self._checkpoint_pc(name)] = name
        for address in self.armed:
            self.hooks.append(uc.hook_add(UC_HOOK_CODE, self._checkpoint_hit, begin=address, end=address))
        d = self.rt
        for address, fn in ((d(self.r['bss_store']), self._bss_store),
                            (d(self.r['dispatcher']) + 0x20, self._dispatch_call),
                            (d(self.r['dispatcher']) + 0x24, self._dispatch_return),
                            (d(self.allocator['malloc']), self._alloc_entry),
                            (d(self.allocator['calloc']), self._alloc_entry)):
            self.hooks.append(uc.hook_add(UC_HOOK_CODE, fn, begin=address, end=address))
        self.transition = dict(
            inherited_checkpoint=self.b_record['sha256'], inherited_extended_sha256=self.inherited_extended_sha256,
            removed_startup_hooks=self.removed_hooks, startup_observer_detached=True,
            new_policy=['block policy over original and relocated ranges', 'global DRAM write accounting',
                        'per-instruction relocation-routine hook', 'source-image and copied-FDT read hooks',
                        'checkpoint, BSS-store, dispatcher and allocator site hooks', 'NoC priority page'],
            start_pc=self.h.reg('pc'))
        h.runtime = self
        h.window = 'uboot-runtime'

    def _checkpoint_pc(self, name):
        r, d = self.r, self.rt
        return {'relocation-entry': r['relocate'], 'monitor-copy-complete': r['copy_done'],
                'relocation-fixups-complete': r['fix_done'], 'relocated-continuation': d(r['continuation']),
                'relocated-bss-cleared': d(r['bss_done']), 'board-init-r-entry': d(r['board_init_r']),
                'command-loop-entry': d(r['main_loop'])}[name]

    def _regions(self):
        """A complete partition of modeled RAM into named half-open intervals."""
        p, r, pred, st = self.p, self.r, self.prediction, self.st
        load, crc_end, sector_end = st.loaded
        dest = self.dest
        fdt = self.b_record['fdt']
        rows = [
            ('original-container-header', load, load + 64),
            ('original-linked-copy-span', r['linked_base'], r['copy_end']),
            ('original-relocation-table', r['rel_start'], r['rel_end']),
            ('original-image-tail', r['rel_end'], sector_end),
            ('original-gd', st.gd, p['stack']),
            ('relocated-image', dest, dest + self.copy_len),
            ('relocated-bss', dest + self.copy_len, dest + self.extent),
            ('monitor-alignment-gap', dest + self.extent, pred['tlb']),
            ('page-table', pred['tlb'], pred['tlb'] + startup.TLB_SIZE),
            ('top-alignment-gap', pred['tlb'] + startup.TLB_SIZE, self.capacity),
            ('runtime-heap', pred['heap'], dest),
            ('board-data', pred['bd'], pred['bd'] + startup.BD_SIZE),
            ('replacement-gd', pred['gd'], pred['gd'] + startup.GD_SIZE),
            ('copied-control-fdt', fdt['destination_interval'][0], fdt['destination_interval'][1]),
            ('irq-cursor-gap', pred['irq_sp'], fdt['destination_interval'][0]),
            ('exception-stack-reservation', pred['sp'], pred['irq_sp']),
        ]
        if st.stack_low < st.gd:
            rows.append(('original-stack', st.stack_low, st.gd))
        rows.sort(key=lambda row: row[1])
        filled, cursor = [], 0
        for name, lo, hi in rows:
            require(lo >= cursor and hi > lo, 'memory-ownership-conflict', f'{name} overlaps the preceding region')
            if lo > cursor:
                filled.append(('unreserved-below-runtime-stack' if lo == pred['sp'] else 'unreserved', cursor, lo))
            filled.append((name, lo, hi))
            cursor = hi
        require(cursor == self.capacity, 'memory-ownership-conflict', 'regions do not end at the modeled capacity')
        names = Counter()
        self.regions = []
        for name, lo, hi in filled:
            names[name] += 1
            self.regions.append((name if names[name] == 1 else f'{name}-{names[name]}', lo, hi))
        self.region_starts = [lo for _, lo, _ in self.regions]
        self.region_names = [name for name, _, _ in self.regions]

    def region(self, address):
        i = bisect_right(self.region_starts, address) - 1
        if i < 0 or address >= self.regions[i][2]:
            return None
        return self.regions[i][0]

    def pieces(self, address, size):
        """Split an access into (region, start, length) pieces so a crossing access is attributed to every region."""
        i = bisect_right(self.region_starts, address) - 1
        if i >= 0 and address + size <= self.regions[i][2]:
            return ((self.regions[i][0], address, size),)
        out, cursor, end = [], address, address + size
        while cursor < end:
            i = bisect_right(self.region_starts, cursor) - 1
            if i < 0 or cursor >= self.regions[i][2]:
                nxt = self.region_starts[i + 1] if i + 1 < len(self.region_starts) else end
                out.append((None, cursor, min(nxt, end) - cursor))
            else:
                out.append((self.regions[i][0], cursor, min(self.regions[i][2], end) - cursor))
            cursor += out[-1][2]
        return tuple(out)

    # -------- hooks
    def stop(self, outcome, **detail):
        """Record the first terminal condition and stop the emulator.

        ``pc`` is the emulator PC when the stop is recorded (inside a memory hook this is the accessing
        instruction, which may already have committed its store). Callers name other addresses explicitly
        (``store_pc``, ``address``, ``target``). Reserved fields are never overwritten: a colliding detail key is
        kept as ``detail_<key>`` and listed in ``reserved_field_conflicts``. Later stops are summarized in
        ``subsequent_stops`` so the first meaningful failure is preserved.
        """
        guard = (self.__dict__.get('sealed') or {}).get('guard')
        if guard is not None and guard.state in ('active', 'terminated'):
            # After release, loader callbacks (unmapped access, MMIO models) report to the continuation guard.
            return guard.stop(outcome, **detail)
        conflicts = sorted(set(detail) & set(TERMINAL_FIELDS))
        for key in conflicts:
            detail['detail_' + key] = detail.pop(key)
        if conflicts:
            detail['reserved_field_conflicts'] = conflicts
        if self.terminal is None:
            pc = self.h.reg('pc')
            self.terminal = dict(outcome=outcome, pc=pc, linked_pc=self.linked(pc),
                                 phase=getattr(self, 'phase', 'policy-transition'),
                                 blocks=getattr(self, 'blocks', 0), **detail)
        elif self.terminal.get('outcome') != outcome or detail:
            later = self.terminal.setdefault('subsequent_stops', [])
            if len(later) < 4:
                later.append(dict(outcome=outcome, **{k: v for k, v in detail.items() if k != 'detail'}))
        self.h.uc.emu_stop()

    def _access_state(self, address, size):
        """Whether a store observed in a write hook is committed: Unicorn commits mapped bytes before faulting."""
        mapped = sum(1 for a in range(address & ~0xfff, address + size, 0x1000) if a in self.h.dram_pages)
        pages = len(range(address & ~0xfff, address + size, 0x1000))
        return 'committed' if mapped == pages else 'not-committed' if not mapped else 'partially-committed'

    def _block(self, uc, address, size, user):
        if self.terminal:
            uc.emu_stop()
            return
        if user is not None and user.backing.fresh >= dram_backing.THRESHOLD and not self.h.reg('cpsr') & 0x20:
            # Stop before this block executes (no side effect has happened in this invocation); _execute
            # coalesces the newly mapped pages and resumes at the same PC, where this hook runs again.
            user.backing.maintenance = True
            uc.emu_stop()
            return
        while self.pending_dma:
            target, data = self.pending_dma.pop(0)
            self.h._map_flat(target, len(data))
            uc.mem_write(target, data)
            self.dma_trace.update(struct.pack('<II', target, len(data)) + hashlib.sha256(data).digest())
            self._account_dma(target, data)
        self.blocks += 1
        self.bytes += size
        if len(self.recent) >= 24:
            del self.recent[0]
        self.recent.append(address)
        if address in self.pending_returns:
            self._alloc_return(address)
        if user is not None:
            sp, cpsr = user.sp_cpsr(self.h)
        else:
            sp, cpsr = self.h.reg('sp'), self.h.reg('cpsr')
        mode = cpsr & 0x1f
        if sp < self.sp_low.get(mode, U32):
            self.sp_low[mode] = sp
        if mode == 0x13 and self.slot_sp_low is not None and sp < self.slot_sp_low:
            self.slot_sp_low = sp
        if self.blocks > self.scenario.budget:
            stalled = self.scenario.control == 'stalled-peripheral' and self.last_stall_block is not None and \
                self.blocks - self.last_stall_block < 64
            self.stop('peripheral-stall' if stalled else 'instruction-budget', budget=self.scenario.budget,
                      last_stall_block=self.last_stall_block)
            return
        r = self.r
        if address in self.armed and (address != self.rt(r['continuation']) or self.fixups_done):
            # A checkpoint stops before this block executes; it is counted when execution resumes.
            self.blocks -= 1
            self.bytes -= size
            self.recent.pop()
            return
        self.block_trace.update(struct.pack('<II', address, size))
        if self.phase in ('branch', 'relocation'):
            if address == r['branch'] and self.phase == 'branch':
                return
            if r['relocate'] <= address <= r['fix_done']:
                return
            if address == self.rt(r['continuation']) and self.phase == 'relocation' and self.fixups_done:
                return
            self.stop('unexpected-execution-target', address=address,
                      detail='outside the relocation routine before the relocated return')
            return
        if address == self.hang_loop:
            self.stop('firmware-init-failure-loop', detail='board_init_r reached hang() after a failed initializer')
            return
        text_end = self.dest + (r['text_end'] - r['linked_base'])
        if self.dest <= address < text_end:
            if address + size > text_end:
                self.stop('unexpected-execution-target', address=address, block_size=size,
                          detail='basic block crosses the end of the relocated text')
            return
        if self.st.loaded[0] <= address < self.st.loaded[2]:
            self.stale['executes'][address] += 1
            self.stop('stale-linked-execution', address=address,
                      detail='execution returned to the original linked image after relocation')
            return
        self.stop('unexpected-execution-target', address=address)

    def _routine(self, uc, address, size, user):
        """Per-instruction observation of the original relocation routine."""
        self.cur_pc = address
        self.instructions['relocation-routine'] += 1
        r, rel = self.r, self.relocation
        h = self.h
        if address == r['relocate'] + 4:
            rel['entry_registers'] = dict(r0=h.reg('r0'), r1=h.reg('r1'), lr=h.reg('lr'))
        elif address == r['zero_delta_branch']:
            rel['delta_register'] = h.reg('r4')
            rel['zero_delta_taken'] = h.reg('r4') == 0
        elif address == r['copy_load']:
            rel['iterations'] += 1
            if rel['iterations'] == 1:
                rel['copy_start'] = dict(r0=h.reg('r0'), r1=h.reg('r1'), r2=h.reg('r2'), r4=h.reg('r4'))
        elif address == r['fix_load']:
            rel['consumed'].append(h.reg('r2'))
        elif address == r['fix_store']:
            target = h.reg('r0')
            index = (rel['consumed'][-1] - r['rel_start']) // 8
            guards = []
            if target % 4:
                guards.append('misaligned-target')
            if not (self.dest <= target and target + 4 <= self.dest + self.copy_len):
                guards.append('outside-copied-image')
            if target + 4 > self.capacity:
                guards.append('outside-modeled-ram')
            if guards:
                rel['guards'].append(dict(index=index, target=target, value=h.reg('r1'), guards=guards))
                self.stop('relocation-guard-rejected', index=index, target=target, guards=guards,
                          detail='store not executed: the guard stops before the original str instruction')
                return
            rel['pending_store'] = (index, target, int.from_bytes(uc.mem_read(target, 4), 'little'), h.reg('r1'))
        elif address == r['fix_load'] + 0xc and h.reg('r1') != ref.RELATIVE:
            rel['skipped'].append((rel['consumed'][-1] - r['rel_start']) // 8)

    def _write(self, uc, access, address, size, value, user):
        if address + size > self.capacity:
            self.stop('out-of-bounds-access', address=address, width=size, access='write',
                      access_state=self._access_state(address, size))
            return
        self.write_trace.update(struct.pack('<IBQ', address, size, value & 0xffffffffffffffff))
        pieces = self.pieces(address, size)
        name = pieces[0][0]
        if self.phase in ('branch', 'relocation'):
            rel = self.relocation
            if self.cur_pc == self.r['copy_store'] and self.copy_dest <= address < self.copy_dest + self.transfer:
                rel['copy_writes'].add(address, address + size)
            elif self.cur_pc == self.r['fix_store'] and rel.get('pending_store') and \
                    rel['pending_store'][1] == address and size == 4:
                index, target, old, new = rel.pop('pending_store')
                rel['writes'].append((index, target, old, h32(value)))
            else:
                rel['unexpected_writes'].append(dict(store_pc=self.cur_pc, address=address, size=size, region=name))
                self.stop('unexpected-relocation-write', address=address, width=size, store_pc=self.cur_pc,
                          region=name, access_state=self._access_state(address, size),
                          detail='observed in the write hook after the store was issued')
            self._account(name, address, size, value, self.cur_pc)
            return
        if self.phase == 'bss':
            # BSS stores were checked at their instruction hook. Any other write is recorded.
            if not (self.cur_pc == self.rt(self.r['bss_store'])):
                self.bss['outside'].append(dict(address=address, size=size, region=name))
        for name, lo, n in pieces:
            piece = (value >> (8 * (lo - address))) & ((1 << (8 * n)) - 1)
            stats = self.region_stats.get(name)
            if name == 'runtime-heap' and self.heap_ready:
                # After the arena is cleared: CPU stores, and those above the request high-water at store time.
                self.heap_post.add(lo, lo + n)
                if lo + n > self.alloc_high:
                    above = max(lo, self.alloc_high)
                    self.heap_foreign.add(above, lo + n)
                    if len(self.heap_foreign_sites) < 64 or self.blocks & 0xfff == 0:
                        self.heap_foreign_sites[self.linked(self.h.reg('pc'))] += 1
            if stats is not None:
                stats['writes'] += 1
                stats['write'].add(lo, lo + n)
                if piece:
                    stats['nonzero'] += 1
                if name != 'runtime-heap' or stats['writes'] <= 4096 or not stats['writes'] & 0xffff:
                    stats['sites'].add(self.linked(self.h.reg('pc')))
            if self.active is not None:
                self.active['writes'][name] += 1

    def _account(self, name, address, size, value, pc):
        stats = self.region_stats.get(name)
        if stats is not None:
            stats['writes'] += 1
            stats['write'].add(address, address + size)
            stats['nonzero'] += bool(value)
            stats['sites'].add(self.linked(pc) if pc is not None else None)

    def _queue_dma(self, target, data):
        """DMA model completion callback: validate the whole destination interval before queueing the commit."""
        if not iv.covers(0, self.capacity, target, len(data)):
            self.stop('dma-out-of-bounds', destination=target, length=len(data), access_state='not-committed',
                      detail='DMA destination interval leaves modeled RAM; the transfer is not written')
            return
        self.pending_dma.append((target, data))

    def _account_dma(self, target, data):
        name = self.region(target)
        for piece, lo, n in self.pieces(target, len(data)):
            stats = self.region_stats.get(piece)
            if stats is not None:
                stats.setdefault('dma', Coverage()).add(lo, lo + n)
            if piece == 'runtime-heap' and self.heap_ready:
                self.heap_dma.add(lo, lo + n)
        if self.active is not None:
            self.active['dma'].append(dict(destination=target, length=len(data), region=name,
                                           sha256=hashlib.sha256(data).hexdigest()))

    def _source_read(self, uc, access, address, size, value, user):
        if self.phase in ('branch', 'relocation'):
            if self.cur_pc == self.r['copy_load']:
                self.relocation['copy_reads'].add(address, address + size)
            return
        pc = self.linked(self.h.reg('pc'))
        self.stale['reads'][(pc, self.region(address))] += 1
        self.stale.setdefault('slots', Counter())[self.active['index'] if self.active else None] += 1
        self.stale['last_block'] = self.blocks
        self.stale.setdefault('first_block', self.blocks)
        span = self.stale.setdefault('span', Coverage())
        span.add(address, address + size)

    def _edge_read(self, uc, access, address, size, value, user):
        if address + size > self.capacity:
            self._beyond_read(uc, access, address, size, value, user)

    def _beyond_read(self, uc, access, address, size, value, user):
        self.stop('out-of-bounds-access', address=address, width=size, access='read',
                  sctlr_m=bool(cp15(self.h)['sctlr'] & 1), unmapped_callback=self.unmapped_calls)

    def _fdt_read(self, uc, access, address, size, value, user):
        if self.phase not in ('branch', 'relocation'):
            self.fdt_reads.add(address, address + size)

    def _bss_store(self, uc, address, size, user):
        self.cur_pc = address
        lo, hi = self.bss_interval
        target = self.h.reg('r0')
        if self.h.reg('cpsr') & 0x80000000 and not self.h.reg('cpsr') & 0x20000000:
            # strlo executes only when C is clear (r0 < r1).
            pass
        if target < self.h.reg('r1'):
            if not lo <= target < hi:
                self.stop('bss-guard-rejected', target=target, interval=[lo, hi],
                          detail='store not executed: the guard stops before the original strlo instruction')
                return
            self.bss['stores'] += 1
            self.bss['coverage'].add(target, target + 4)
            if self.h.reg('r2'):
                self.bss['nonzero'] += 1

    def _checkpoint_hit(self, uc, address, size, user):
        name = self.armed.get(address)
        if name is None or self.terminal:
            return
        if name == 'relocated-continuation' and not self.fixups_done:
            return
        del self.armed[address]
        self.stop_at = name
        uc.emu_stop()

    # -------- runtime init observation
    def _gd_bd(self):
        gd = bytes(self.h.uc.mem_read(self.prediction['gd'], startup.GD_SIZE))
        bd = bytes(self.h.uc.mem_read(self.prediction['bd'], startup.BD_SIZE))
        return gd, bd

    def _dispatch_call(self, uc, address, size, user):
        h, r = self.h, self.r
        index = len(self.slots)
        entries = r['runtime_entries']
        if index >= len(entries) or self.active is not None:
            self.stop('invalid-dispatch', detail='unexpected runtime initializer call')
            return
        row = entries[index]
        slot, target = self.rt(row['slot']), h.reg('r3')
        word = int.from_bytes(uc.mem_read(slot, 4), 'little')
        expected = self.rt(row['target'])
        if (h.reg('r7'), target, word) != (slot, expected, expected):
            self.stop('invalid-dispatch', index=index, slot=slot, target=target, word=word, expected=expected,
                      detail='runtime slot pointer differs from the independently relocated table')
            return
        gd, bd = self._gd_bd()
        self.active = dict(index=index, label=row['label'], linked_slot=row['slot'], runtime_slot=slot,
                           linked_target=row['target'], runtime_target=target,
                           relocation_record=self.slot_records.get(row['slot']),
                           call_cpu={k: h.reg(k) for k in ('pc', 'r0', 'r9', 'sp', 'lr', 'cpsr')},
                           call_block=self.blocks, gd_before=gd, bd_before=bd,
                           writes=Counter(), mmio=Counter(), dma=[], allocations=len(self.allocations),
                           console_start=len(self.console),
                           storage_start=sum(len(sd.card.reads) for sd in self.sd.values() if sd.card))
        self.slot_sp_low = h.reg('sp')

    def _dispatch_return(self, uc, address, size, user):
        h = self.h
        row = self.active
        if row is None:
            self.stop('invalid-dispatch', detail='initializer return without a call')
            return
        if self.scenario.control == 'runtime-initializer-nonzero' and row['index'] == 0:
            before = h.reg('r0')
            h.setreg('r0', 7)
            self.injections.append(dict(reason='slot 0 result replaced before the original dispatcher test',
                                        before=before, after=7))
        gd, bd = self._gd_bd()
        old_gd, old_bd = row.pop('gd_before'), row.pop('bd_before')
        row.update(returned=h.reg('r0'), return_block=self.blocks,
                   return_cpu={k: h.reg(k) for k in ('pc', 'r0', 'r9', 'sp', 'lr', 'cpsr')},
                   outcome='returned-zero' if h.reg('r0') == 0 else 'returned-nonzero',
                   gd_changes=sd2.differences(startup.words(old_gd, range(0, startup.GD_SIZE, 4)),
                                              startup.words(gd, range(0, startup.GD_SIZE, 4))),
                   bd_changes=sd2.differences(startup.words(old_bd, range(0, startup.BD_SIZE, 4)),
                                              startup.words(bd, range(0, startup.BD_SIZE, 4))),
                   stack_low=self.slot_sp_low, writes=dict(sorted(row['writes'].items())),
                   mmio=dict(sorted(row['mmio'].items())),
                   allocations=self.allocations[row['allocations']:][:16],
                   allocation_count=len(self.allocations) - row['allocations'],
                   allocation_requests=sum(1 for c in self.allocations[row['allocations']:] if not c['depth']),
                   console=self.console[row.pop('console_start'):].decode('latin-1'))
        reads = [read for sd in self.sd.values() if sd.card for read in sd.card.reads]
        row['storage_reads'] = reads[row.pop('storage_start'):]
        self.slots.append(row)
        if row['label'] == 'init-runtime-heap':
            self.heap_ready = True
            self.alloc_high = self.prediction['heap']
        self.active = None
        self.slot_sp_low = None

    def _alloc_entry(self, uc, address, size, user):
        """Observe one malloc/calloc entry. A call made while another allocator call is outstanding is nested
        (U-Boot's calloc calls malloc internally); nested calls are recorded but not counted as requests."""
        h = self.h
        kind = 'malloc' if address == self.rt(self.allocator['malloc']) else 'calloc'
        r0, r1 = h.reg('r0'), h.reg('r1')
        requested = r0 if kind == 'malloc' else r0 * r1
        outstanding = [c for calls in self.pending_returns.values() for c in calls]
        call = dict(sequence=self.alloc_sequence, kind=kind, size=h32(requested),
                    arguments=[r0] if kind == 'malloc' else [r0, r1], caller=self.linked(h.reg('lr') - 4),
                    return_address=h.reg('lr'), sp=h.reg('sp'), slot=self.active['index'] if self.active else None,
                    depth=len(outstanding), entry_block=self.blocks)
        if outstanding:
            call['nested_in'] = max(c['sequence'] for c in outstanding)
        if requested >= U32:
            call['size_overflow'] = requested       # the firmware's 32-bit product wraps
        self.alloc_sequence += 1
        self.pending_returns.setdefault(h.reg('lr'), []).append(call)

    def _alloc_return(self, address):
        sp = self.h.reg('sp')
        calls = self.pending_returns[address]
        for i, call in enumerate(calls):
            if call['sp'] == sp:
                calls.pop(i)
                if not calls:
                    del self.pending_returns[address]
                result = self.h.reg('r0')
                call['result'] = result
                call['return_block'] = self.blocks
                heap = (self.prediction['heap'], self.dest)
                call['result_class'] = 'null' if result == 0 else \
                    iv.classify_access(heap[0], heap[1], result, max(call['size'], 1))
                if call['result_class'] == 'inside':
                    self.alloc_high = max(self.alloc_high, result + call['size'])
                call['region'] = self.region(result) if result else None
                call.pop('sp')
                self.allocations.append(call)
                return

    # -------- MMIO
    def _mmio_log(self, op, address, size, value, rule):
        pc = self.h.reg('pc')
        key = (self.linked(pc), op, address, size, rule)
        self.mmio_rows[key] += 1
        self.mmio_first.setdefault(key, dict(block=self.blocks, value=value, runtime_pc=pc))
        # Trace format 2: operation, PC, address, width, known flag, full value and the answering rule.
        self.mmio_trace.update(struct.pack('<BIIBBQ', op == 'write', pc, address, size, value is not None,
                                           (value or 0) & 0xffffffffffffffff) + hashlib.sha256(rule.encode()).digest()[:8])
        if self.active is not None:
            self.active['mmio'][f'{op} {address:#x}'] += 1

    def mmio_read(self, address, size):
        h = self.h
        dev = next((d for d in self.devices if d.owns(address)), None)
        word = address & ~3
        injected = self.scenario.control
        try:
            if dev is self.i2c and injected == 'stalled-peripheral' and address == PMIC_BUS + models.FIFOSTAT:
                value, rule = 0, 'injected stall: I2C command-complete never reported'
                self.last_stall_block = self.blocks
            elif dev is self.sps and injected == 'unknown-peripheral':
                self._mmio_log('read', address, size, None, 'withheld SPS model')
                self.stop('unmodeled-mmio-read', address=address, width=size, detail='SPS power-gate model withheld')
                return
            elif dev is not None and (size != 4 or address & 3):
                self._mmio_log('read', address, size, None, 'sub-word access to a word-register model')
                self.stop('unmodeled-peripheral', address=address, width=size,
                          detail=f'{type(dev).__name__} models 32-bit register reads only')
                return
            elif dev is not None:
                value, rule = dev.read(address), f'{type(dev).__name__} model'
            elif address in startup.UART_STATUS and size == 4:
                value, rule = h._oracle(address)
            elif address == startup.TIMER_COUNT and size == 4:
                value, rule = h._oracle(address)
            elif size == 4 and (address in h.gpio.regs or address in h.gpio.other):
                value, rule = h.gpio.read(address), 'inherited GPIO/pin-mux model'
            elif size == 4 and word in h.written_mmio:
                value, rule = h.regs.get(word), 'firmware-written register file'
            elif size == 4 and word in RESET_HYPOTHESES:
                value, rule = HYPOTHESIS_OVERRIDES.get(word, 0), 'declared reset hypothesis ' + RESET_HYPOTHESES[word][0]
                self.hypothesis_uses.setdefault(word, set()).add(self.linked(h.reg('pc')))
            else:
                self._mmio_log('read', address, size, None, 'unmodeled register read')
                self.stop('unmodeled-mmio-read', address=address, width=size)
                return
        except models.Unmodeled as error:
            self._mmio_log('read', address, size, None, str(error))
            self.stop('unmodeled-peripheral', address=address, width=size, detail=str(error))
            return
        if value is None:
            self.stop('unmodeled-mmio-read', address=address, width=size)
            return
        h.uc.mem_write(word, struct.pack('<I', value & 0xffffffff))
        self._mmio_log('read', address, size, value, rule)

    def mmio_write(self, uc, access, address, size, value, user):
        h = self.h
        if address in startup.UART_TX:
            self.console.append(value & 0xff)
        # Look up the containing word too, so a sub-word store inside a model's register reaches the width check
        # instead of falling through to the generic register file.
        dev = next((d for d in self.devices if d.owns(address) or d.owns(address & ~3)), None)
        if dev is not None and (size != 4 or address & 3):
            # Same rule as mmio_read: the device models hold 32-bit registers, so a byte, halfword or unaligned
            # store is an unmodeled boundary, never reinterpreted as a full register write. Unicorn has already
            # committed the store to the MMIO backing; the model is not updated.
            self._mmio_log('write', address, size, value, 'sub-word access to a word-register model')
            self.stop('unmodeled-peripheral', address=address, width=size, access='write', model_updated=False,
                      detail=f'{type(dev).__name__} models 32-bit register writes only')
            return
        try:
            if isinstance(dev, models.OwlSdHost):
                dev.write(address, value, self.dma)
            elif dev is not None:
                dev.write(address, value)
            elif NOC_PAGE <= address < NOC_PAGE + 0x1000:
                h.regs[address] = value
            else:
                startup.Loader._mmio_write(h, uc, access, address, size, value, user)
        except models.Unmodeled as error:
            self._mmio_log('write', address, size, value, str(error))
            self.stop('unmodeled-peripheral', address=address, width=size, detail=str(error))
            return
        self._mmio_log('write', address, size, value, f'{type(dev).__name__} model' if dev else 'register file')

    # -------- execution
    @property
    def fixups_done(self):
        return 'relocation-fixups-complete' in self.checkpoints

    def _execute(self):
        self.stop_at = None
        backing = dram_backing.get(self.h.uc)
        while True:
            if backing is not None:
                backing.maintenance = False
            try:
                self.h.uc.emu_start(self.h.reg('pc'), 0xffffffff)
            except BoundaryError as error:
                self.stop(error.outcome, detail=str(error))
            except UcError as error:
                if self.terminal is None:
                    self.stop('emulator-fault', detail=str(error))
            except Exception as error:  # a harness defect inside a callback: record it, never mask a firmware stop
                self.stop('harness-internal-error', error_type=type(error).__name__, detail=str(error))
            if backing is not None and backing.maintenance and self.terminal is None and self.stop_at is None:
                backing.coalesce()
                continue
            break
        if self.h.failure and self.terminal is None:
            self.stop(self.h.failure[0], detail=self.h.failure[1])
        if self.terminal is None and self.stop_at is None:
            self.stop('unexpected-execution-stop')

    def run(self):
        try:
            for name in CHECKPOINTS:
                self._execute()
                if self.terminal:
                    break
                if (name == CHECKPOINTS[1] and self.stop_at == CHECKPOINTS[2] and
                        self.relocation.get('zero_delta_taken')):
                    lr = self.h.reg('lr')
                    page = lr & ~0xfff
                    self.stop('zero-delta-return-without-copy', return_target=lr,
                              return_page_mapped=page in self.h.dram_pages, iterations=self.relocation['iterations'],
                              detail='original beq took the zero-delta exit; bx lr would enter the uncopied relocated '
                                     'continuation, so execution stops before the return')
                    break
                require(self.stop_at == name and self.h.reg('pc') == self._checkpoint_pc(name),
                        'checkpoint-order-error', f'stopped at {self.stop_at}, expected {name}')
                getattr(self, '_at_' + name.replace('-', '_'))()
                self.checkpoint(name)
                if name == self.scenario.through:
                    # The stopping boundary yields exactly the checkpointed (pre-injection) machine.
                    self.terminal = dict(outcome=name, pc=self.h.reg('pc'), linked_pc=self.linked(self.h.reg('pc')),
                                         phase=self.phase, blocks=self.blocks)
                    break
                self._inject_after(name)
        except BoundaryError as error:
            self.stop(error.outcome, detail=str(error))
        except Exception as error:
            self.stop('harness-internal-error', error_type=type(error).__name__, detail=str(error))
        finally:
            for handle in self.hooks:
                self.h.uc.hook_del(handle)
            self.hooks = []
            self._seal()
        return self

    # -------- checkpoint handlers
    def _at_relocation_entry(self):
        h, r = self.h, self.r
        require(self.blocks == 1, 'invalid-relocation-entry', 'the branch block did not execute exactly once')
        self.entry = dict(branch_site=r['branch'], branch_target=h.reg('pc'), r0=h.reg('r0'), lr=h.reg('lr'),
                          linked_base_literal=self.r['linked_base'], copy_end_literal=r['copy_end'],
                          rel_literals=[r['rel_start'], r['rel_end']], sp=h.reg('sp'), r9=h.reg('r9'))
        self.phase = 'relocation'
        self._inject_at_entry()
        self.copy_dest = h.reg('r0')
        self.copy_source_at_c = boot.sha(bytes(h.uc.mem_read(r['linked_base'], self.transfer)))
        self.entry['after_controls'] = dict(r0=h.reg('r0'), lr=h.reg('lr'))
        self.reference_used = self.reference
        if self.injections:
            # Controls alter live inputs; predictions are rebuilt from the live, modified source bytes.
            span = max(self.rel_end_live, r['linked_base'] + self.transfer) - r['linked_base']
            live = bytes(h.uc.mem_read(r['linked_base'], span))
            try:
                self.reference_used = self._reference(destination=self.copy_dest, image=live, rel_end=self.rel_end_live)
            except ValueError as error:
                self.reference_used = dict(error=str(error), writes=[], records=[], relocated=b'', tables={},
                                           copied_sha256=None, relocated_sha256=None, iterations=None,
                                           source_overwritten=None, duplicate_targets=None)
        if self.scenario.control in ('incorrect-delta', 'invalid-destination', 'insufficient-memory'):
            observed = h.reg('r0')
            beyond = observed + self.transfer > self.capacity
            require(observed == self.dest, 'invalid-relocation-handoff',
                    f'r0 {observed:#x} differs from the reserved destination {self.dest:#x}'
                    f'{" and the transfer would end beyond modeled RAM" if beyond else ""}; rejected before the '
                    'original routine executes')
        if self.scenario.control == 'incorrect-continuation':
            require(h.reg('lr') == self.rt(r['continuation']), 'invalid-relocation-handoff',
                    f'LR {h.reg("lr"):#x} is not the adjusted continuation; rejected before the routine executes')

    def _at_monitor_copy_complete(self):
        h, r, rel = self.h, self.r, self.relocation
        dest = h.reg('r0') - self.transfer
        src_end, dst_end = h.reg('r1'), h.reg('r0')
        copied = bytes(h.uc.mem_read(dest, self.transfer))
        reads, writes = rel['copy_reads'].merged(), rel['copy_writes'].merged()
        src_now = bytes(h.uc.mem_read(r['linked_base'], self.transfer))
        reference = self.reference_used
        # Without controls the source must still equal checkpoint B; with controls, the live source at C.
        source_before = self.copy_source_at_c if self.injections else self.b_record['monitor_transfer_sha256']
        self.copy = dict(
            iterations=rel['iterations'], expected_iterations=reference['iterations'],
            nominal_source=[r['linked_base'], r['copy_end']], actual_source=[r['linked_base'], src_end],
            destination=[dest, dst_end], transferred_bytes=src_end - r['linked_base'],
            extra_bytes=src_end - r['copy_end'],
            extra_source_interval=[r['copy_end'], src_end], extra_destination_interval=[dest + self.copy_len, dst_end],
            extra_word_hex=copied[self.copy_len:].hex(),
            extra_in_rel_table=r['rel_start'] <= r['copy_end'] < src_end <= r['rel_end'] if src_end > r['copy_end'] else False,
            extra_in_runtime_bss=src_end == r['copy_end'] or dest + self.copy_len >= self.rt(r['bss_start']),
            source_read_coverage=reads, destination_write_coverage=writes,
            copied_sha256=boot.sha(copied), expected_sha256=reference['copied_sha256'],
            source_after_sha256=boot.sha(src_now), source_before_sha256=source_before,
            source_preserved=boot.sha(src_now) == source_before,
            overlap=reference['source_overwritten'],
            copy_matches_reference=boot.sha(copied) == reference['copied_sha256'],
            entry_registers=rel.get('entry_registers'), first_iteration=rel.get('copy_start'),
            zero_delta=rel.get('zero_delta_taken'))
        if self.scenario.control == 'relocation-overlap':
            require(False, 'relocation-overlap-observed',
                    f'destination {dest:#x} overlaps the source; copy {"matches" if self.copy["copy_matches_reference"] else "differs from"} '
                    'the sequential overlap reference; stopped before fixups')
        require(self.copy['copy_matches_reference'] and reads == [[r['linked_base'], src_end]] and
                writes == [[dest, dst_end]] and rel['iterations'] == reference['iterations'] and
                self.copy['source_preserved'], 'invalid-monitor-copy', f'copy disagrees with the reference: {self.copy}')

    def _at_relocation_fixups_complete(self):
        h, r, rel = self.h, self.r, self.relocation
        reference = self.reference_used
        actual = [(t, v) for _, t, _, v in rel['writes']]
        expected = reference['writes']
        consumed = [(addr - r['rel_start']) // 8 for addr in rel['consumed']]
        relocated = bytes(h.uc.mem_read(self.dest, self.transfer))
        table = bytes(h.uc.mem_read(r['rel_start'], r['rel_end'] - r['rel_start']))
        mismatches = []
        for i, (a, e) in enumerate(zip(actual, expected)):
            if a != e:
                mismatches.append(dict(order=i, actual=list(a), expected=list(e)))
        self.fixups = dict(
            records=self.records_expected, consumed=len(consumed), consumed_in_order=consumed == list(range(len(consumed))),
            writes=len(actual), expected_writes=len(expected), skipped=rel['skipped'],
            reference_classifications=ref.summary(reference)['classifications'],
            write_set_sha256=ref.sha(b''.join(struct.pack('<II', a, v) for a, v in actual)),
            expected_write_set_sha256=ref.summary(reference)['write_set_sha256'],
            mismatches=mismatches[:16], mismatch_count=len(mismatches) + abs(len(actual) - len(expected)),
            relocated_sha256=boot.sha(relocated), expected_relocated_sha256=reference['relocated_sha256'],
            relocation_table_sha256=boot.sha(table), relocation_table_before_sha256=self.b_record['relocation_table_sha256'],
            first_write=list(rel['writes'][0]) if rel['writes'] else None,
            last_write=list(rel['writes'][-1]) if rel['writes'] else None,
            duplicate_targets=reference['duplicate_targets'], unexpected_writes=rel['unexpected_writes'],
            return_target=h.reg('lr'), expected_return=self.rt(r['continuation']),
            store_site=r['fix_store'], instructions=self.instructions['relocation-routine'])
        self.reloc_writes = rel['writes']
        if self.scenario.control is None:
            require(self.fixups['mismatch_count'] == 0 and self.fixups['consumed'] == self.records_expected and
                    self.fixups['consumed_in_order'] and self.fixups['relocated_sha256'] == reference['relocated_sha256']
                    and self.fixups['relocation_table_sha256'] == self.b_record['relocation_table_sha256'] and
                    not rel['skipped'] and self.fixups['return_target'] == self.fixups['expected_return'],
                    'invalid-relocation', f'relocation walk disagrees with the reference: {self.fixups}')
        self.slot_records = {}
        writes_by_target = {t: i for i, t, _, _ in rel['writes']}
        for row in r['runtime_entries']:
            self.slot_records[row['slot']] = writes_by_target.get(self.rt(row['slot']))

    def _at_relocated_continuation(self):
        h, r = self.h, self.r
        pc = h.reg('pc')
        live = bytes(h.uc.mem_read(pc, 4))
        original = static.span(self.ub, r['continuation'], r['continuation'] + 4)
        self.phase = 'relocated'
        self.continuation = dict(runtime_pc=pc, linked_pc=r['continuation'], live_instruction_hex=live.hex(),
                                 original_instruction_hex=original.hex(), cpu=cpu_state(h),
                                 bss_interval=[self.rt(r['bss_start']), self.rt(r['bss_end'])])
        require(pc == self.rt(r['continuation']) and live == original, 'invalid-relocated-continuation',
                'relocated continuation bytes or address differ')
        self.bss_interval = (self.rt(r['bss_start']), self.rt(r['bss_end']))
        self._scan_relocated_code()
        self.phase = 'bss'

    def _scan_relocated_code(self):
        """Decode CP15 instructions from live relocated bytes and hook those sites."""
        h, r = self.h, self.r
        text = bytes(h.uc.mem_read(self.dest, r['text_end'] - r['linked_base']))
        original = static.span(self.ub, r['linked_base'], r['text_end'])
        patched = {t for _, t, _, _ in self.reloc_writes}
        differing = [self.dest + 4 * i for i, (a, b) in enumerate(zip(struct.iter_unpack('<I', text),
                                                                      struct.iter_unpack('<I', original))) if a != b]
        self.text_differences = dict(words=len(differing), unexplained=[a for a in differing if a not in patched][:16],
                                     unexplained_count=sum(1 for a in differing if a not in patched))
        sites = []
        for i, (word,) in enumerate(struct.iter_unpack('<I', text)):
            if word & 0x0f000f10 == 0x0e000f10 and word >> 28 != 0xf:
                sites.append(self.dest + 4 * i)
        self.cp15_sites = sites
        self.cp15_sites_set = set(sites)
        self.cp15_seen = {}
        for site in sites:
            self.hooks.append(h.uc.hook_add(UC_HOOK_CODE, self._cp15, begin=site, end=site + 4))

    def _cp15(self, uc, address, size, user):
        h = self.h
        if self.cp15_pending and address == self.cp15_pending['runtime_pc'] + 4:
            row, self.cp15_pending = self.cp15_pending, None
            after = cp15(h)
            row['changed'] = {k: [row['before'][k], v] for k, v in after.items() if row['before'][k] != v}
            row.pop('before')
            key = (row['linked_pc'], json.dumps(row['changed'], sort_keys=True))
            if key not in self.cp15_seen:
                self.cp15_seen[key] = row
                self.cp15_trace.append(row)
            else:
                self.cp15_seen[key]['count'] += 1
        if address in self.cp15_sites_set:
            word = int.from_bytes(uc.mem_read(address, 4), 'little')
            self.cp15_pending = dict(runtime_pc=address, linked_pc=self.linked(address), instruction=_decode(word, address),
                                     block=self.blocks, slot=self.active['index'] if self.active else None,
                                     before=cp15(h), count=1)

    def _at_relocated_bss_cleared(self):
        h, r = self.h, self.r
        lo, hi = self.bss_interval
        data = bytes(h.uc.mem_read(lo, hi - lo))
        coverage = self.bss['coverage'].merged()
        gd, bd = self._gd_bd()
        fdt_lo, fdt_hi = self.b_record['fdt']['destination_interval']
        fdt = bytes(h.uc.mem_read(fdt_lo, fdt_hi - fdt_lo))
        before_bss = bytes(h.uc.mem_read(self.dest, self.copy_len))
        expected_before = (self.reference_used.get('relocated') or b'')[:self.copy_len]
        vbar = cp15(h)['vbar']
        vectors = [int.from_bytes(h.uc.mem_read(self.dest + 0x20 + 4 * i, 4), 'little') for i in range(7)]
        self.bss_result = dict(
            interval=[lo, hi], linked_interval=[r['bss_start'], r['bss_end']], alignment=lo % 4,
            store_width=4, stores=self.bss['stores'], expected_stores=self.reference['bss']['stores'],
            coverage=coverage, zero=data == bytes(len(data)), nonzero_stores=self.bss['nonzero'],
            outside_writes=self.bss['outside'][:8], outside_write_count=len(self.bss['outside']),
            preceding_initialized_preserved=boot.sha(before_bss) == boot.sha(expected_before),
            extra_copied_word_cleared=(self.copy['extra_bytes'] == 0 or
                                       bytes(h.uc.mem_read(self.dest + self.copy_len, self.copy['extra_bytes'])) ==
                                       bytes(self.copy['extra_bytes'])),
            gd_preserved=gd.hex() == self.b_record['replacement_gd']['hex'],
            bd_preserved=bd.hex() == self.b_record['bd']['hex'],
            fdt_preserved=boot.sha(fdt) == self.b_record['fdt']['copied_sha256'],
            relocation_table_preserved=boot.sha(bytes(h.uc.mem_read(r['rel_start'], r['rel_end'] - r['rel_start'])))
            == self.b_record['relocation_table_sha256'],
            vbar=vbar, vbar_is_destination=vbar == self.dest, vector_targets=vectors,
            vector_targets_relocated=all(self.dest <= v < self.dest + self.copy_len for v in vectors),
            vector_linked_targets=[self.linked(v) for v in vectors], cpu=cpu_state(h))
        # Invariants for every experiment that reaches G (format 1 enforced exactly these).
        require(self.bss_result['zero'] and coverage == [[lo, hi]] and self.bss_result['gd_preserved'] and
                self.bss_result['bd_preserved'] and self.bss_result['fdt_preserved'] and
                self.bss_result['preceding_initialized_preserved'] and not self.bss['outside'] and
                self.bss_result['vbar_is_destination'], 'invalid-bss-initialization',
                f'BSS initialization disagrees with the reference: {self.bss_result}')
        self.phase = 'relocated'
        self.pointers = self._pointer_audit()
        # Format 2: invariants that format 1 recorded but did not enforce. They are the reference acceptance
        # policy; fault-injected controls record them without being forced to satisfy them.
        b = self.bss_result
        tables = self.pointers['tables']
        b['reference_invariants'] = invariants = dict(
            store_count=b['stores'] == b['expected_stores'], zero_valued_stores=b['nonzero_stores'] == 0,
            vector_targets_relocated=b['vector_targets_relocated'],
            extra_copied_word_cleared=b['extra_copied_word_cleared'],
            relocation_table_preserved=b['relocation_table_preserved'],
            pointer_tables_match=all(t['relocated_and_matching'] == t['entries'] for t in tables.values()))
        if self.scenario.control is None:
            require(all(invariants.values()), 'invalid-bss-initialization',
                    f'reference invariants not satisfied at G: {invariants}')

    def _pointer_audit(self):
        """Classify every relocated pointer by destination, and find unrelocated linked-looking words."""
        h, r = self.h, self.r
        dest, n = self.dest, self.copy_len
        image = bytes(h.uc.mem_read(dest, n))
        classes = Counter()
        outside = []
        for _, target, _, value in self.reloc_writes:
            if dest <= value < dest + (r['text_end'] - r['linked_base']):
                kind = 'relocated-code-and-read-only-span'
            elif dest <= value < dest + n:
                kind = 'relocated-initialized-data-span'
            elif dest + n <= value < dest + self.extent:
                kind = 'relocated-bss'
            elif value == dest + self.extent:
                kind = 'relocated-monitor-end'
            else:
                kind = 'outside-relocated-monitor'
                outside.append([target, value])
            classes[kind] += 1
        patched = {t for _, t, _, _ in self.reloc_writes}
        candidates = []
        for i, (word,) in enumerate(struct.iter_unpack('<I', image)):
            if r['linked_base'] <= word < r['bss_end'] and dest + 4 * i not in patched:
                candidates.append(dest + 4 * i)
        tables = {}
        for name, rows in self.reference['tables'].items():
            ok = []
            for row in rows:
                live = int.from_bytes(h.uc.mem_read(row['runtime_slot'], 4), 'little')
                ok.append(live == row['expected_runtime_target'] and row['relocated'])
            tables[name] = dict(entries=len(rows), relocated_and_matching=sum(ok),
                                runtime_start=rows[0]['runtime_slot'] if rows else None)
        return dict(classes=dict(sorted(classes.items())), outside=outside[:16], outside_count=len(outside),
                    unrelocated_linked_like_words=len(candidates), unrelocated_samples=candidates[:12],
                    note='Linked-address-like words without relocation records are candidates only; a word may be '
                         'data. Dynamic reads and execution in the original image are recorded separately.',
                    tables=tables)

    def _at_board_init_r_entry(self):
        h, r = self.h, self.r
        self.board_init_r = dict(runtime_entry=h.reg('pc'), linked_entry=r['board_init_r'],
                                 literal=r['board_init_r_literal'], r0=h.reg('r0'), r1=h.reg('r1'),
                                 r9=h.reg('r9'), sp=h.reg('sp'), lr=h.reg('lr'),
                                 previous_blocks=[self.linked(a) for a in self.recent[-4:]],
                                 gd_flags=startup.words(self._gd_bd()[0], [4])['0x4'], cpu=cpu_state(h))
        require(h.reg('r0') == h.reg('r9') == self.prediction['gd'] and h.reg('r1') == self.dest and
                h.reg('sp') == self.prediction['sp'], 'invalid-board-init-r-entry',
                'board_init_r arguments differ from the relocated GD and destination')
        if self.scenario.control == 'runtime-out-of-bounds':
            # GD+0x24 is the retained linked environment pointer dereferenced by env_get_char.
            target = self.prediction['gd'] + 0x24
            old = int.from_bytes(h.uc.mem_read(target, 4), 'little')
            h.uc.mem_write(target, struct.pack('<I', self.capacity + 0x100))
            self.injections.append(dict(reason='GD environment pointer moved beyond modeled RAM at board_init_r',
                                        address=target, before=old, after=self.capacity + 0x100))

    def _at_command_loop_entry(self):
        h, r = self.h, self.r
        require(self.active is not None and self.active['index'] == len(r['runtime_entries']) - 1,
                'invalid-dispatch', 'command loop entered outside the terminal runtime slot')
        self.command_loop = dict(runtime_entry=h.reg('pc'), linked_entry=r['main_loop'],
                                 terminal_slot=self.active['index'], runtime_command_slot=self.rt(r['command_loop']),
                                 cpu=cpu_state(h), lr=h.reg('lr'), expected_lr=self.rt(r['command_loop']) + 8)
        require(h.reg('lr') == self.rt(r['command_loop']) + 8, 'invalid-command-loop',
                'main_loop was not called from the terminal runtime initializer')

    # -------- injections
    def _write_control(self, address, data, reason):
        if address < 0x80000000:
            self.h._map_flat(address, len(data))
        before = bytes(self.h.uc.mem_read(address, len(data)))
        self.h.uc.mem_write(address, data)
        self.injections.append(dict(reason=reason, interval=[address, address + len(data)],
                                    before_hex=before.hex() if len(data) <= 16 else boot.sha(before),
                                    after_hex=data.hex() if len(data) <= 16 else boot.sha(data)))

    def _inject_at_entry(self):
        h, r, c = self.h, self.r, self.scenario.control
        self.rel_end_live = r['rel_end']
        k = 100
        rec = r['rel_start'] + 8 * k
        offset, info = struct.unpack('<II', bytes(h.uc.mem_read(rec, 8)))
        if c == 'relocation-unsupported-type':
            self._write_control(rec + 4, struct.pack('<I', (info & ~0xff) | 2), f'record {k} type 23 -> 2')
        elif c == 'relocation-symbol-index':
            self._write_control(rec + 4, struct.pack('<I', info | 5 << 8), f'record {k} symbol index 5')
        elif c == 'relocation-misaligned-target':
            self._write_control(rec, struct.pack('<I', offset + 2), f'record {k} r_offset +2')
        elif c == 'relocation-outside-image':
            target = r['bss_start'] + 0x100
            self._write_control(rec, struct.pack('<I', target), f'record {k} r_offset into the linked BSS overlay')
        elif c == 'relocation-outside-memory':
            target = h32(self.capacity + 0x1000 - self.delta)
            self._write_control(rec, struct.pack('<I', target), f'record {k} r_offset beyond modeled RAM after delta')
        elif c == 'relocation-duplicate-record':
            prev = bytes(h.uc.mem_read(rec - 8, 8))
            self._write_control(rec, prev, f'record {k} duplicates record {k - 1}')
        elif c == 'relocation-table-bounds':
            # The literal pool word that supplies the exclusive end of the walk (original linked copy).
            literal = static.literal(self.ub, static.decode(self.ub, r['relocate'] + 0x24)[0])['address']
            self.rel_end_live = r['rel_end'] + 8
            self._write_control(literal, struct.pack('<I', r['rel_end'] + 8), 'relocation end literal +8 bytes')
        elif c == 'relocation-copy-bound':
            # The literal pool word supplying the copy loop's exclusive bound: the copy then stores beyond the
            # transfer the reservation describes, which the policy reports as an unexpected relocation write.
            literal = static.literal(self.ub, static.decode(self.ub, r['relocate'] + 0xc)[0])['address']
            self._write_control(literal, struct.pack('<I', r['copy_end'] + 0x10), 'copy end literal +0x10 bytes')
        elif c == 'relocation-overlap':
            h.setreg('r0', r['linked_base'] + 0x1000)
            self.injections.append(dict(reason='r0 replaced by linked_base + 0x1000 (overlapping destination)'))
        elif c == 'incorrect-delta':
            h.setreg('r0', self.dest + 0x1000)
            self.injections.append(dict(reason='r0 replaced by destination + 0x1000 (delta off by one page)'))
        elif c == 'invalid-destination':
            h.setreg('r0', self.prediction['heap'] + 0x100)
            self.injections.append(dict(reason='r0 replaced by an address inside the reserved heap'))
        elif c == 'insufficient-memory':
            h.setreg('r0', self.capacity - 0x10000)
            self.injections.append(dict(reason='r0 replaced by an address 64 KiB below the RAM top'))
        elif c == 'zero-delta':
            h.setreg('r0', r['linked_base'])
            self.injections.append(dict(reason='r0 replaced by the linked base (zero delta)'))
        elif c == 'incorrect-continuation':
            h.setreg('lr', r['continuation'])
            self.injections.append(dict(reason='LR replaced by the unrelocated linked continuation'))

    def _inject_after(self, name):
        h, r, c = self.h, self.r, self.scenario.control
        if name == 'relocated-bss-cleared' and c == 'incorrect-relocated-pointer':
            slot = self.rt(r['runtime_entries'][5]['slot'])
            self._write_control(slot, struct.pack('<I', r['runtime_entries'][5]['target']),
                                'runtime slot 5 restored to its unrelocated linked target after fixups')
        elif name == 'relocated-continuation' and c == 'invalid-bss-boundary':
            literal = self.rt(static.literal(self.ub, static.decode(self.ub, r['bss_store'] - 0xc)[0])['address'])
            old = int.from_bytes(h.uc.mem_read(literal, 4), 'little')
            self._write_control(literal, struct.pack('<I', old + 0x2000), 'relocated BSS end literal +0x2000')
        elif name == 'relocated-continuation' and c == 'bss-nonzero-sensitivity':
            lo, hi = self.bss_interval
            self._write_control(lo, b'\xa5' * (hi - lo), 'relocated BSS seeded with 0xa5 before the clear loop')

    # -------- checkpoint records
    def models_state(self):
        """Peripheral-model and pending-operation state (checkpoint format 2 binds identities, not counts)."""
        return dict(i2c=self.i2c.state(), pmic=self.pmic.snapshot(), sd={k: v.snapshot() for k, v in self.sd.items()},
                    dma=self.dma.snapshot(), sps=self.sps.snapshot(),
                    pending_dma=[dict(order=i, destination=a, length=len(d), sha256=hashlib.sha256(d).hexdigest(),
                                      source='OwlDma channel 0 (SD FIFO to memory)')
                                 for i, (a, d) in enumerate(self.pending_dma)],
                    pending_allocations=[dict(return_address=lr, calls=[dict(c) for c in calls])
                                         for lr, calls in sorted(self.pending_returns.items())],
                    noc={hex(a): v for a, v in sorted(self.h.regs.items()) if NOC_PAGE <= a < NOC_PAGE + 0x1000},
                    boot_slot=self.boot_slot)

    def observer_state(self):
        """Observer fields that change how a continued observation would interpret execution."""
        rel = self.relocation
        return dict(phase=self.phase, armed=sorted(self.armed.values()), stop_at=getattr(self, 'stop_at', None),
                    active=None if self.active is None else dict(index=self.active['index'], label=self.active['label'],
                                                                   call_block=self.active['call_block']),
                    completed_slots=[[row['index'], row['returned']] for row in self.slots],
                    heap_ready=self.heap_ready, request_high_water=self.alloc_high,
                    allocations=len(self.allocations), allocation_sequence=self.alloc_sequence,
                    pending_store=rel.get('pending_store'), relocation_writes=len(rel['writes']),
                    consumed=len(rel['consumed']), bss_stores=self.bss['stores'],
                    cp15_pending=None if self.cp15_pending is None else self.cp15_pending['runtime_pc'],
                    injections=sd2.digest(self.injections), console=sd2.digest(self.console.decode('latin-1')),
                    last_stall_block=self.last_stall_block, sp_low=sorted(self.sp_low.items()))

    def state_identity(self):
        """Digests of the complete live state as checkpoint format 2 records it. Observation only: reading
        state performs temporary CPU mode switches that ``banked_registers`` restores and verifies."""
        machine = self.st.machine()
        models_state = self.models_state()
        extended = extended_state(self.h, models_state)
        return dict(machine_sha256=sd2.digest(machine), extended_sha256=state_digest(extended),
                    models_sha256=sd2.digest(models_state), observer_sha256=sd2.digest(self.observer_state()),
                    mappings_sha256=sd2.digest(extended['mappings'])), machine, extended

    def verify_live_state(self, record):
        """Raise unless the live machine is the one the checkpoint record describes."""
        identity, _, _ = self.state_identity()
        differing = sorted(k for k, v in identity.items() if record.get(k) != v)
        require(not differing, 'invalid-handoff-state',
                f'live machine differs from checkpoint {record["checkpoint"]} in {differing}')
        return identity

    # -------- continuation boundary
    def _seal(self):
        """After the stopping boundary, a block hook stops any execution until a complete policy is installed."""
        if getattr(self, 'sealed', None) is None:
            self.sealed = dict(attempts=0, handle=self.h.uc.hook_add(UC_HOOK_BLOCK, self._sealed_block))

    def _sealed_block(self, uc, address, size, user):
        self.sealed['attempts'] += 1
        self.sealed['last_attempt'] = address
        uc.emu_stop()

    def continuation_contract(self):
        """What a caller holds after ``run()`` or ``replay()``, and what it must install before executing."""
        removed = set(self.removed_hooks)
        guard = (self.sealed or {}).get('guard')
        return dict(
            boundary=(self.terminal or {}).get('outcome'), pc=self.h.reg('pc'),
            checkpoint=self.checkpoints[max(self.checkpoints, key=CHECKPOINTS.index)]['sha256'] if self.checkpoints else None,
            hooks_active=dict(
                inherited_loader=sorted({name for name, _, _ in self.h.inherited_hooks if name not in removed}),
                seal='block hook that stops before the first block and counts attempts'
                     if self.sealed and 'handle' in self.sealed else None,
                continuation_guard=guard.summary() if guard else None),
            hooks_removed=dict(startup=sorted(removed),
                               runtime=['block policy and DMA commit', 'DRAM write accounting and bounds',
                                        'read bounds beyond RAM', 'relocation routine, checkpoint, BSS, dispatcher and '
                                        'allocator site hooks', 'NoC page access hooks', 'CPU exception trap']),
            callbacks_referencing_observer=(['RuntimeLoader._unmapped', 'RuntimeLoader._mmio_read',
                                             'RuntimeLoader._mmio_write'] if self.h.runtime is self else []),
            bounds_active=dict(write_bounds=bool(guard and guard.state == 'active'),
                               read_bounds_beyond_capacity=bool(guard and guard.state == 'active' and
                                                                guard.policy.read_bounds),
                               unmapped_callback='inherited loader handler (maps below flat_limit, refuses above)'),
            pending_dma=len(self.pending_dma), pending_allocations=sum(map(len, self.pending_returns.values())),
            models_attached=['OwlI2C', 'Atc260xPmic', 'OwlSdHost x2', 'OwlDma', 'SpsPowerGate', 'NoC register file'],
            safe_to_inspect=True, safe_to_execute=bool(guard and guard.state == 'active'),
            required_policy=list(CONTINUATION_REQUIREMENTS),
            procedure=['verify the live state against the checkpoint record (verify_live_state)',
                       'pass a continuation_policy.ContinuationPolicy to release_for_continuation; the runtime '
                       'installs the enforcing ContinuationGuard itself, probes every callback and keeps the seal '
                       'on any failure',
                       'pending DMA is validated and committed by the guard before the first block',
                       'end_continuation() removes the guard and reseals the runtime'])

    def release_for_continuation(self, policy):
        """Install the enforcing continuation guard and remove the seal. Fail-closed and transactional.

        Refused (``BoundaryError``, runtime still sealed): an object that is not a ``ContinuationPolicy`` (declared
        capability names alone are not trusted), a policy lacking a declared requirement, a second release, a
        live machine that differs from the final checkpoint, a guard whose installation raises, whose behavioural
        probe fails, or whose installation changed the machine. Returns the active ``ContinuationGuard``.
        """
        sealed = self.sealed
        require(sealed is not None and 'handle' in sealed, 'continuation-not-sealed',
                'the runtime is not sealed at a checkpoint (already released, or never run)')
        require(isinstance(policy, cpolicy.ContinuationPolicy), 'incomplete-continuation-policy',
                f'{type(policy).__name__} is not a ContinuationPolicy; declared capabilities alone are not trusted')
        missing = sorted(set(CONTINUATION_REQUIREMENTS) - set(getattr(policy, 'provides', ())))
        require(not missing, 'incomplete-continuation-policy', f'continuation policy lacks {missing}')
        final = self.checkpoints[max(self.checkpoints, key=CHECKPOINTS.index)]
        self.verify_live_state(final)
        guard = None
        try:
            guard = cpolicy.ContinuationGuard(self, policy)
            guard.install()
            failed = guard.probe()
            if failed:
                raise cpolicy.ContinuationRefused('continuation-policy-probe-failed', f'probe failed: {failed}')
            self.verify_live_state(final)
        except (cpolicy.ContinuationRefused, BoundaryError, UcError, Exception) as error:
            if guard is not None:
                guard.remove()
                guard.state = 'install-failed'
            sealed.setdefault('failed_installations', []).append(
                dict(policy=getattr(policy, 'name', None), error=type(error).__name__, detail=str(error)))
            outcome = getattr(error, 'outcome', 'continuation-install-failed')
            raise BoundaryError(outcome, f'continuation not released: {error}') from error
        self.h.uc.hook_del(sealed.pop('handle'))
        sealed.update(released=True, guard=guard)
        guard.start_pc = self.h.reg('pc')
        guard.state = 'active'
        return guard

    def end_continuation(self):
        """Remove the continuation guard and reseal. Returns the guard summary (terminal record included)."""
        guard = (self.sealed or {}).get('guard')
        require(guard is not None, 'continuation-not-released', 'no continuation guard is installed')
        guard.remove()
        summary = guard.summary()
        self.sealed.setdefault('history', []).append(summary)
        self.sealed.pop('guard')
        self.sealed['released'] = False
        self.sealed['handle'] = self.h.uc.hook_add(UC_HOOK_BLOCK, self._sealed_block)
        return summary

    def checkpoint(self, name):
        identity, state, extended = self.state_identity()
        gd, bd = self._gd_bd()
        previous = self.checkpoints[CHECKPOINTS[CHECKPOINTS.index(name) - 1]]['sha256'] if name != CHECKPOINTS[0] \
            else self.b_record['sha256']
        record = dict(checkpoint=name, letter=LETTERS[name], format=CHECKPOINT_FORMAT, method=METHOD,
                      firmware=self.st.image['container_sha256'], expanded_image_sha256=self.st.handoff_image,
                      scenario=scenario_identity(self.scenario), parent=previous,
                      startup_checkpoint=self.b_record['sha256'], trace_format=TRACE_FORMAT,
                      machine_sha256=identity['machine_sha256'],
                      machine_summary=dict(capacity=state['capacity'], dram_page_count=state['dram_page_count'],
                                           dram_sha256=state['dram_sha256'], sram_sha256=state['sram_sha256'],
                                           mmio_backing_sha256=state['mmio_backing_sha256'], afi_hex=state['afi_hex']),
                      extended_sha256=identity['extended_sha256'], cpu=extended['cpu'],
                      blocks=self.blocks, executed_bytes=self.bytes, block_trace_sha256=self.block_trace.hexdigest(),
                      cpu_write_trace_sha256=self.write_trace.hexdigest(), dma_write_trace_sha256=self.dma_trace.hexdigest(),
                      mmio_trace_sha256=self.mmio_trace.hexdigest(),
                      gd=dict(address=self.prediction['gd'], hex=gd.hex()), bd=dict(address=self.prediction['bd'], hex=bd.hex()),
                      regions_sha256=sd2.digest(self.regions), injections=list(self.injections),
                      injection_timing='injections listed here were applied before this checkpoint was recorded',
                      models_sha256=identity['models_sha256'], observer_sha256=identity['observer_sha256'],
                      mappings_sha256=identity['mappings_sha256'],
                      pending=dict(dma=[[row['destination'], row['length'], row['sha256']]
                                        for row in extended['models']['pending_dma']],
                                   allocations=sum(len(row['calls']) for row in extended['models']['pending_allocations'])))
        record['sha256'] = startup.checkpoint_sha256(record)
        self.checkpoints[name] = record

    # -------- evidence
    def evidence(self, detail=False):
        out = dict(method=METHOD, transition=self.transition, handoff=self.handoff, landmarks=self._landmarks(),
                   inherited_checkpoint=self.b_record['sha256'], inherited_extended_sha256=self.inherited_extended_sha256,
                   terminal=self.terminal, injections=self.injections, checkpoints=self.checkpoints,
                   blocks=self.blocks, executed_bytes=self.bytes, block_trace_sha256=self.block_trace.hexdigest(),
                   cpu_write_trace_sha256=self.write_trace.hexdigest(), dma_write_trace_sha256=self.dma_trace.hexdigest(),
                   mmio_trace_sha256=self.mmio_trace.hexdigest(), trace_format=TRACE_FORMAT,
                   reference=ref.summary(self.reference), console=self.console.decode('latin-1'))
        for key in ('entry', 'copy', 'fixups', 'continuation', 'bss_result', 'pointers', 'board_init_r',
                    'command_loop', 'text_differences'):
            if hasattr(self, key):
                out[key] = getattr(self, key)
        if 'relocation-fixups-complete' not in self.checkpoints:
            rel = self.relocation
            out['partial_relocation'] = dict(iterations=rel['iterations'], consumed=len(rel['consumed']),
                                             writes=len(rel['writes']), skipped=rel['skipped'], guards=rel['guards'],
                                             unexpected_writes=rel['unexpected_writes'][:8])
        if self.slots or self.active:
            out['runtime_schedule'] = self.slots
            if self.active:
                active = {k: v for k, v in self.active.items() if k not in ('gd_before', 'bd_before')}
                active['writes'] = dict(sorted(active['writes'].items()))
                active['mmio'] = dict(sorted(active['mmio'].items()))
                active['console'] = self.console[active.pop('console_start', 0):].decode('latin-1')
                active.pop('storage_start', None)
                out['unfinished_slot'] = active
        out['cp15_transitions'] = self.cp15_trace
        columns = ['sequence', 'kind', 'size', 'arguments', 'result', 'result_class', 'region', 'caller',
                   'return_address', 'slot', 'depth', 'nested_in', 'entry_block', 'return_block', 'size_overflow']
        pending = [dict(c, sp=c['sp']) for calls in self.pending_returns.values() for c in calls]
        out['allocator'] = dict(
            entries={k: [v, self.rt(v)] for k, v in self.allocator.items()},
            calls=sum(1 for c in self.allocations if not c['depth']),
            nested_calls=sum(1 for c in self.allocations if c['depth']),
            observed_entries=self.alloc_sequence, columns=columns,
            rows=[[c.get(k) for k in columns] for c in sorted(self.allocations, key=lambda c: c['sequence'])],
            pending_returns=sorted(pending, key=lambda c: c['sequence']),
            heap=[self.prediction['heap'], self.dest],
            scope='malloc and calloc entries and returns only. free, realloc, memalign, chunk headers, alignment '
                  'padding, bins and the top chunk are not observed. A call made while another allocator call is '
                  'outstanding (calloc calls malloc internally) is nested: recorded, not counted in calls.')
        out['memory'] = self._memory()
        heap = [self.prediction['heap'], self.dest]
        foreign = self.heap_foreign.merged()
        post = self.heap_post.merged()
        dma = self.heap_dma.merged()
        out['heap_ownership'] = dict(
            terminology=HEAP_TERMS,
            reserved_arena=heap,
            initialized_arena=heap if self.heap_ready else None,
            observed_request_high_water=self.alloc_high,
            live_allocation_map=None,
            live_allocation_status='not established: frees, reallocations and allocator metadata are not observed',
            cpu_write_spans_after_initialization=dict(count=len(post), bytes=sum(b - a for a, b in post),
                                                      sha256=sd2.digest(post), spans=post),
            dma_write_spans_after_initialization=dict(count=len(dma), bytes=sum(b - a for a, b in dma),
                                                      sha256=sd2.digest(dma), spans=dma),
            cpu_writes_above_request_high_water_at_store_time=dict(
                count=len(foreign), bytes=sum(b - a for a, b in foreign), sha256=sd2.digest(foreign), spans=foreign),
            store_sites_above_high_water_sampled=dict(sorted(self.heap_foreign_sites.items())),
            note='The request high-water mark is the end of the highest requested interval returned inside the arena '
                 'by an observed malloc/calloc. Being below it does not make an address part of a live allocation; '
                 'being above it does not show the allocator cannot reach it. Spans are complete merged CPU-store '
                 'and DMA intervals inside the arena after mem_malloc_init; store sites are sampled.')
        svc = self.sp_low.get(0x13, self.sp_initial)
        out['stack'] = dict(initial_sp=self.sp_initial, svc_low_water=svc, svc_depth=self.sp_initial - svc,
                            low_water_by_mode={hex(m): v for m, v in sorted(self.sp_low.items())},
                            exception_reservation=[self.prediction['sp'], self.prediction['irq_sp']],
                            irq_stack_cursor=self.prediction['irq_sp'],
                            note='The runtime SVC stack grows below the reserved SP into memory that no startup '
                                 'reservation covers. Other modes show banked SP values seen at block starts.')
        out['stale_original_image'] = dict(
            reads=[[pc, region, n] for (pc, region), n in sorted(self.stale['reads'].items(), key=lambda kv: (kv[0][0], str(kv[0][1])))][:64],
            read_sites=len(self.stale['reads']), read_count=sum(self.stale['reads'].values()),
            executes=sum(self.stale['executes'].values()),
            by_slot={str(k): v for k, v in sorted(self.stale.get('slots', {}).items(), key=lambda kv: str(kv[0]))},
            first_block=self.stale.get('first_block'), last_block=self.stale.get('last_block'),
            read_intervals=self.stale['span'].merged()[:32] if 'span' in self.stale else [],
            gd_env_addr=startup.words(self._gd_bd()[0], [0x24])['0x24'])
        out['fdt'] = self._fdt()
        out['peripherals'] = self._peripherals()
        out['storage'] = self._storage()
        if self.terminal and self.terminal['outcome'] not in CHECKPOINTS:
            out['last_blocks'] = [[a, self.linked(a)] for a in self.recent]
            out['last_cpu'] = cpu_state(self.h)
        return out

    def _landmarks(self):
        r = {k: v for k, v in self.r.items() if k != 'runtime_entries'}
        r['runtime'] = {k: self.rt(v) for k, v in self.r.items() if isinstance(v, int) and
                        self.r['linked_base'] <= v < self.r['bss_end'] and k not in ('linked_base', 'copy_end', 'rel_start',
                                                                                     'rel_end', 'bss_start', 'bss_end')}
        r['runtime_entries'] = [dict(row, runtime_slot=self.rt(row['slot']), runtime_target=self.rt(row['target']))
                                for row in self.r['runtime_entries']]
        r['delta'], r['destination'], r['transfer_bytes'] = self.delta, self.dest, self.transfer
        r['address_conversion'] = dict(
            linked_to_loaded='linked - 0x40 is the container offset from 0x05000000',
            linked_to_file=f'disk offset = linked - {self.ub.base:#x} + {static.HEADER_SIZE + boot.UBOOT_DISK:#x}',
            linked_to_runtime=f'runtime = linked + {self.delta:#x} (mod 2^32) inside [{self.ub.base:#x}, {self.r["bss_end"]:#x})',
            relocation_source='r_offset values are linked addresses; patch address = r_offset + delta')
        return r

    def _memory(self):
        out = []
        for name, lo, hi in self.regions:
            stats = self.region_stats[name]
            row = dict(region=name, interval=[lo, hi], size=hi - lo, writes=stats['writes'],
                       write_coverage_bytes=sum(b - a for a, b in stats['write'].merged()),
                       write_spans=len(stats['write'].merged()), nonzero_writes=stats['nonzero'],
                       sites=sorted(s for s in stats['sites'] if s is not None)[:24],
                       site_count=len(stats['sites']))
            if 'dma' in stats:
                row['dma_coverage'] = stats['dma'].merged()[:16]
            cov = stats['write'].merged()
            row['fully_written'] = cov == [[lo, hi]]
            if name == 'runtime-heap':
                row['zero_cleared'] = cov == [[lo, hi]]
            out.append(row)
        return out

    def _fdt(self):
        fdt = self.b_record['fdt']
        lo, hi = fdt['destination_interval']
        total = fdt['totalsize']
        reads = self.fdt_reads.merged()
        header = startup.intersections(lo, lo + 40, reads)
        tree = startup.intersections(lo, lo + total, reads)
        padding = startup.intersections(lo + total, hi, reads)
        copied = bytes(self.h.uc.mem_read(lo, hi - lo))
        return dict(interval=[lo, hi], totalsize=total, header_reads=header,
                    tree_read_bytes=sum(b - a for a, b in tree), padding_reads=padding,
                    copied_sha256=boot.sha(copied), copied_padding_sha256=boot.sha(copied[total:]),
                    unchanged_since_b=boot.sha(copied) == fdt['copied_sha256'])

    def _peripherals(self):
        rows = []
        for key, count in sorted(self.mmio_rows.items(), key=lambda kv: (kv[0][2], kv[0][0], kv[0][1], kv[0][4])):
            pc, op, address, size, rule = key
            first = self.mmio_first[key]
            rows.append(dict(linked_pc=pc, runtime_pc=first['runtime_pc'], op=op, address=address, width=size,
                             rule=rule, count=count, first_block=first['block'], first_value=first['value']))
        return dict(accesses=rows, hypotheses={hex(a): dict(name=RESET_HYPOTHESES[a][0], evidence=RESET_HYPOTHESES[a][1],
                                                            consuming_sites=sorted(s))
                                               for a, s in sorted(self.hypothesis_uses.items())},
                    pmic=dict(hypotheses=[dict(register=r, name=PMIC_HYPOTHESES[r][0], value=PMIC_HYPOTHESES[r][1],
                                               consumer=PMIC_HYPOTHESES[r][2]) for r in self.pmic.hypothesis_reads],
                              transactions=self.i2c.transactions[:256], transaction_count=len(self.i2c.transactions)),
                    sps=self.sps.snapshot(), noc={hex(a): v for a, v in sorted(self.h.regs.items())
                                                  if NOC_PAGE <= a < NOC_PAGE + 0x1000},
                    sd_hypothesis_reads={k: sorted(set(v.hypothesis_reads)) for k, v in self.sd.items()},
                    dma_hypothesis_reads=sorted(set(self.dma.hypothesis_reads)))

    def _storage(self):
        out = dict(boot_slot=self.boot_slot, controllers={})
        for slot, host in self.sd.items():
            out['controllers'][slot] = dict(base=host.base, card='verified backing image (read-only)' if host.card else
                                            'none', commands=len(host.transfers),
                                            command_trace_sha256=sd2.digest(host.transfers),
                                            commands_first=host.transfers[:40],
                                            reads=host.card.reads if host.card else [],
                                            card_state=host.card.state if host.card else None,
                                            bus_width=host.card.width if host.card else None)
        out['dma_transfers'] = self.dma.transfers
        return out


# ------------------------------------------------------------- matrix and CLI
def scenario_matrix(release, group):
    names = list(REFERENCES) if group in ('all', 'reference') else []
    if group in ('all', 'controls'):
        if release in EXECUTABLE_RELEASES:
            names.extend(CAPACITIES)
        if release in ('stock-221203', 'koriki-v1.0'):
            names.extend(PADDING)
        if release == 'koriki-v1.0':
            names.append('afi-fallback-496m')
            names.extend((*RELOCATION_CONTROLS, *RUNTIME_CONTROLS))
        if release == 'stock-221203':
            names.extend(('relocation-duplicate-record', 'bss-nonzero-sensitivity'))
    if group in ('all', 'corrective') and release == 'koriki-v1.0':
        names.extend(CORRECTIVE_CONTROLS)
    return names


def historical_matrix():
    """The 50 (release, scenario) pairs of the format-1 evidence, kept distinguishable from added controls."""
    return [f'{release}/{name}' for release in static.RELEASES for name in scenario_matrix(release, 'all')
            if name not in CORRECTIVE_CONTROLS]


def startup_identities():
    doc = json.loads(STARTUP_EVIDENCE.read_bytes())
    out = {}
    for release, data in doc['releases'].items():
        for name, run in data['scenarios'].items():
            if B in run.get('checkpoints', {}):
                out[(release, name)] = run['checkpoints'][B]['sha256']
    return out


def observe(directory, release, name, detail=False, identity=None):
    scenario = SCENARIOS[name]
    expected = startup_identities().get((release, scenario.startup))
    with Release(directory, release) as firmware:
        if identity is not None:
            identity.update(verified_expanded_sha256=firmware.identity.get('actual_sha256'),
                            verified_size=firmware.identity.get('verified_size'))
        result, runtime = firmware.observe(scenario, detail=detail, expected_b=expected)
        if runtime is not None:
            runtime.h.runtime = None
        result['expected_startup_checkpoint'] = expected
        return result


ACQUISITIONS = static.ROOT / 'evidence/firmware/acquisitions.json'


def experiment_manifest(release, name):
    """Every input that determines one experiment's result (see experiment_cache for the scope)."""
    scenario = SCENARIOS[name]
    pinned = next(row for row in json.loads(ACQUISITIONS.read_text(encoding='utf-8'))
                  if row.get('expanded_filename') == f'{release}.img')
    return dict(cache_schema=cache.SCHEMA, evidence_format=VERSION, checkpoint_format=CHECKPOINT_FORMAT,
                trace_format=TRACE_FORMAT, extended_format=EXTENDED_FORMAT, reference_format=ref.FORMAT,
                release=release, expanded_sha256=pinned['expanded_sha256'], expanded_size=pinned['expanded_size'],
                scenario=asdict(scenario), startup_scenario=json.loads(static.serial(vars(startup.SCENARIOS[scenario.startup]))),
                startup_evidence_sha256=cache.file_sha256(STARTUP_EVIDENCE),
                source_pins={p.name: cache.file_sha256(p) for p in (RUNTIME_SOURCE_PINS, static.ROOT /
                             'specifications/uboot-static-source-references.json')},
                hypotheses=sd2.digest(dict(reset={hex(k): v for k, v in RESET_HYPOTHESES.items()},
                                           pmic={hex(k): v for k, v in PMIC_HYPOTHESES.items()})),
                dependencies=cache.dependencies(), implementation=_fingerprint())


_FINGERPRINT = {}


def _fingerprint():
    # Once per process: a build is one invocation, and workers fork from it.
    if 'sha256' not in _FINGERPRINT:
        _FINGERPRINT.update(cache.implementation_fingerprint())
    return _FINGERPRINT['sha256']


def _job(args):
    """Run (or admit from the cache) one experiment in this process. Returns the result and cache statistics."""
    directory, release, name, cache_dir, mode = args
    store = cache.Cache(cache_dir, mode)
    manifest = experiment_manifest(release, name) if mode != 'off' else None
    expected_scenario = json.loads(static.serial(asdict(SCENARIOS[name])))
    result = store.load(manifest, lambda r: r['scenario'] == expected_scenario) if mode == 'resume' else None
    if result is None:
        identity = {}
        result = json.loads(static.serial(observe(directory, release, name, identity=identity)))
        store.stats['executed'] += 1
        if mode != 'off':
            store.store(manifest, result, provenance=identity)
    gc.collect()
    return release, name, result, store.report()


def parallel_available():
    import multiprocessing
    return 'fork' in multiprocessing.get_all_start_methods()


def build(directory, group='all', jobs=None, *, cache_dir=None, cache_mode='off', report=None):
    """Execute the scenario matrix. ``cache_mode`` 'off' (default) never reads or writes the cache; 'write'
    executes every experiment and stores it; 'resume' admits only entries whose complete manifest matches.

    Parallel execution uses the POSIX 'fork' start method so workers inherit the loaded tool modules; where it
    is unavailable (Windows) the matrix runs serially with identical results.
    """
    tasks = [(str(directory), release, name, cache_dir, cache_mode)
             for release in static.RELEASES for name in scenario_matrix(release, group)]
    results, stats, rejections = {}, Counter(), []
    serial = not (jobs and jobs > 1 and parallel_available())

    def collect(item):
        release, name, result, rep = item
        results[(release, name)] = result
        stats.update(rep['stats'])
        rejections.extend(rep['rejections'])
    if not serial:
        import multiprocessing
        # One task per worker: each scenario gets a fresh process and Unicorn instance.
        with multiprocessing.get_context('fork').Pool(jobs, maxtasksperchild=1) as pool:
            for item in pool.imap_unordered(_job, tasks):
                collect(item)
    else:
        for task in tasks:
            collect(_job(task))
    failures = [f'{r}/{n}: {v["terminal"].get("detail")}' for (r, n), v in sorted(results.items())
                if v['terminal']['outcome'] == 'harness-internal-error']
    if failures:
        raise RuntimeError('harness defects; evidence not written: ' + '; '.join(failures))
    if report is not None:
        report.update(cache_mode=cache_mode, cache_dir=str(cache_dir) if cache_dir else None, jobs=jobs,
                      serial=serial, experiments=len(tasks), stats=dict(sorted(stats.items())), rejections=rejections)
    return assemble(results, group)


def assemble(results, group='all'):
    """The evidence document for ``results`` ({(release, scenario): result}). Pure: no firmware execution, so a
    campaign whose per-experiment results were executed afresh (possibly across resumed invocations) produces
    exactly the bytes ``build`` would."""
    releases = {}
    for release in static.RELEASES:
        rows = {name: results[(release, name)] for name in scenario_matrix(release, group)}
        releases[release] = dict(scenarios=rows)
    return dict(format_version=VERSION, checkpoint_format=CHECKPOINT_FORMAT, trace_format=TRACE_FORMAT,
                extended_format=EXTENDED_FORMAT, reference_format=ref.FORMAT, format_history=CHECKPOINT_HISTORY,
                corrections=CORRECTIONS, trace_encodings=TRACE_ENCODINGS,
                matrix=dict(historical=historical_matrix(), corrective=[f'koriki-v1.0/{n}' for n in CORRECTIVE_CONTROLS]), state_inventory=inventory.summary(),
                continuation_requirements=list(CONTINUATION_REQUIREMENTS), terminal_fields=list(TERMINAL_FIELDS),
                dependencies={name: version(name) for name in ('capstone', 'unicorn')},
                method=METHOD, checkpoints=[dict(name=n, letter=LETTERS[n]) for n in CHECKPOINTS],
                limits=LIMITS, reset_hypotheses=hypothesis_provenance(results),
                pmic_hypotheses={hex(r): dict(name=n, value=v, consumer=c) for r, (n, v, c) in PMIC_HYPOTHESES.items()},
                scenario_definitions={n: dict(asdict(s), classification=s.classification) for n, s in SCENARIOS.items()},
                releases=releases)


@contextmanager
def replay(directory, release, scenario, checkpoint, expected_sha256):
    """Deterministically rebuild the live machine at a relocation/runtime checkpoint.

    Format 2: the scenario identity excludes the stopping boundary, so the replayed identities are the
    full-run identities without rewriting any field. The record must equal ``expected_sha256`` *and* the live
    machine, models and observer must still equal the record (``verify_live_state``) when it is yielded.

    Yields the stopped Runtime and its checkpoint record. The runtime is sealed: its observation policy has
    been removed and a block hook stops execution until ``release_for_continuation`` installs a complete
    policy (see ``Runtime.continuation_contract``). The backing image stays open inside the context.
    """
    if checkpoint not in CHECKPOINTS:
        raise ValueError('unknown checkpoint')
    base = SCENARIOS[scenario]
    chosen = Scenario(base.name, startup=base.startup, control=base.control, budget=base.budget, through=checkpoint)
    expected_b = startup_identities().get((release, base.startup))
    with Release(directory, release) as firmware:
        result, runtime = firmware.observe(chosen, expected_b=expected_b)
        require(runtime is not None and checkpoint in runtime.checkpoints, 'invalid-handoff-state',
                f'replay did not reach {checkpoint}: {result.get("terminal")}')
        record = runtime.checkpoints[checkpoint]
        require(record['sha256'] == startup.checkpoint_sha256(record), 'invalid-handoff-state',
                'replayed checkpoint record does not match its own identity')
        require(record['sha256'] == expected_sha256, 'invalid-handoff-state', 'replayed checkpoint identity differs')
        runtime.verify_live_state(record)
        yield runtime, json.loads(static.serial(record))


def evidence_bytes(doc):
    return startup.evidence_bytes(doc)


def with_through(name, through=None):
    """The scenario ``name`` with an optional earlier stopping checkpoint (identities are unaffected: format 2
    scenario identities exclude the stopping boundary)."""
    base = SCENARIOS[name]
    if through is None or through == base.through:
        return base
    if through not in CHECKPOINTS:
        raise ValueError(f'unknown checkpoint {through}')
    if CHECKPOINTS.index(through) > CHECKPOINTS.index(base.through):
        raise ValueError(f'{name} stops at {base.through}; {through} is later')
    return Scenario(base.name, startup=base.startup, control=base.control, budget=base.budget, through=through)


def observe_scenario(directory, release, scenario, detail=False, identity=None):
    """``observe`` for an explicit Scenario object (used for early stopping checkpoints)."""
    expected = startup_identities().get((release, scenario.startup))
    with Release(directory, release) as firmware:
        if identity is not None:
            identity.update(verified_expanded_sha256=firmware.identity.get('actual_sha256'),
                            verified_size=firmware.identity.get('verified_size'))
        result, runtime = firmware.observe(scenario, detail=detail, expected_b=expected)
        if runtime is not None:
            runtime.h.runtime = None
        result['expected_startup_checkpoint'] = expected
        return result


def compare_with_committed(release, name, result, committed=None):
    """Classify a fresh result against the committed evidence for (release, scenario).

    ``reproduced``: the complete serialized result is identical. ``prefix-reproduced``: the experiment stopped at
    an earlier requested checkpoint and every checkpoint record it reached is identical to the committed one.
    ``mismatch``: anything else; ``differences`` names the differing checkpoints or top-level keys."""
    doc = committed if committed is not None else json.loads(EVIDENCE.read_bytes())
    expected = doc['releases'][release]['scenarios'][name]
    actual = json.loads(static.serial(result))
    if actual == expected:
        return dict(status='reproduced', differences=[])
    def without_through(row):
        return dict(row, scenario={k: v for k, v in row['scenario'].items() if k != 'through'})
    if without_through(actual) == without_through(expected):
        # Terminated (as committed) before the requested stopping checkpoint: the complete record is identical.
        return dict(status='reproduced', differences=[], note='terminated before the requested checkpoint')
    reached = actual.get('checkpoints') or {}
    differing = sorted(k for k, v in reached.items() if expected.get('checkpoints', {}).get(k) != v)
    through = actual['scenario']['through']
    stopped_early = through != expected['scenario']['through'] and (actual.get('terminal') or {}).get('outcome') == through
    if stopped_early and not differing and through in reached:
        return dict(status='prefix-reproduced', differences=[], through=through,
                    checkpoints=sorted(reached, key=CHECKPOINTS.index))
    top = sorted(k for k in set(actual) | set(expected) if actual.get(k) != expected.get(k))
    return dict(status='mismatch', differences=differing or top, through=through)


RUNTIME_SOURCE_PINS = static.ROOT / 'specifications/uboot-runtime-source-references.json'


def verify_runtime_sources(directory):
    """Verify the related-source files behind the declared peripheral models (SRC/<folder>/<path>)."""
    rows = json.loads(RUNTIME_SOURCE_PINS.read_text(encoding='utf-8'))
    for row in rows:
        data = (Path(directory) / row['folder'] / row['path']).read_bytes()
        if boot.sha(data) != row['sha256']:
            raise ValueError(f"pinned source mismatch: {row['folder']}/{row['path']}")
    return len(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--firmware-dir', type=Path, default=os.getenv('ATM_FIRMWARE_DIR'))
    parser.add_argument('--jobs', type=int, default=int(os.getenv('ATM_RELOCATION_JOBS', '1')))
    cmd = parser.add_subparsers(dest='command', required=True)
    cmd.add_parser('list')
    cmd.add_parser('checkpoints')
    run = cmd.add_parser('run')
    run.add_argument('release', choices=static.RELEASES)
    run.add_argument('scenario', choices=SCENARIOS)
    run.add_argument('--through', choices=CHECKPOINTS)
    inspect = cmd.add_parser('relocations')
    inspect.add_argument('release', choices=static.RELEASES)
    inspect.add_argument('--scenario', choices=SCENARIOS, default='sd2-reference')
    inspect.add_argument('--compare', action='store_true', help='execute and compare every record with the reference')
    memory = cmd.add_parser('memory')
    memory.add_argument('release', choices=static.RELEASES)
    memory.add_argument('--scenario', choices=SCENARIOS, default='sd2-reference')
    suite = cmd.add_parser('suite')
    suite.add_argument('--group', choices=('all', 'reference', 'controls', 'corrective'), default='all')
    generate = cmd.add_parser('evidence')
    generate.add_argument('--output', type=Path, default=EVIDENCE)
    generate.add_argument('--cache', type=Path, default=os.getenv('ATM_RELOCATION_CACHE'),
                          help='store each executed experiment here (default: ATM_RELOCATION_CACHE)')
    generate.add_argument('--resume', action='store_true',
                          help='admit cache entries whose complete input manifest matches (never used by check)')
    generate.add_argument('--report', type=Path, help='write execution and cache statistics as JSON')
    check = cmd.add_parser('check', help='execute every experiment afresh (no cache reads) and compare byte for byte')
    check.add_argument('--report', type=Path, help='write execution and cache statistics as JSON')
    sources = cmd.add_parser('sources', help='verify pinned vendor source files under SRC/<folder>/<path>')
    sources.add_argument('source_dir', type=Path)
    args = parser.parse_args()
    if args.command == 'sources':
        print(f'{verify_runtime_sources(args.source_dir)} runtime source pins verified')
        return
    if args.command == 'list':
        for name, scenario in SCENARIOS.items():
            print(name, '|', scenario.classification, '| through', scenario.through)
        return
    if args.command == 'checkpoints':
        for name in CHECKPOINTS:
            print(LETTERS[name], name)
        return
    if not args.firmware_dir:
        parser.error('set ATM_FIRMWARE_DIR or pass --firmware-dir before the command')
    if args.command == 'run':
        scenario = SCENARIOS[args.scenario]
        if args.through:
            SCENARIOS[args.scenario] = Scenario(scenario.name, startup=scenario.startup, control=scenario.control,
                                                budget=scenario.budget, through=args.through)
        print(static.serial(observe(args.firmware_dir, args.release, args.scenario)).decode(), end='')
        return
    if args.command in ('relocations', 'memory'):
        print(static.serial(inspect_run(args.firmware_dir, args.release, args.scenario, args.command,
                                        getattr(args, 'compare', False))).decode(), end='')
        return
    report = {}
    if args.command == 'evidence':
        mode = ('resume' if args.resume else 'write') if args.cache else 'off'
        if args.resume and not args.cache:
            parser.error('--resume needs --cache or ATM_RELOCATION_CACHE')
        data = evidence_bytes(build(args.firmware_dir, 'all', args.jobs, cache_dir=args.cache, cache_mode=mode,
                                    report=report))
    else:
        # check and suite always execute afresh: an independent verification never reads cached results.
        data = evidence_bytes(build(args.firmware_dir, getattr(args, 'group', 'all'), args.jobs, report=report))
    print(json.dumps(report, sort_keys=True), file=sys.stderr)
    if getattr(args, 'report', None):
        args.report.write_text(json.dumps(report, indent=1, sort_keys=True) + '\n')
    if args.command == 'evidence':
        args.output.write_bytes(data)
    elif args.command == 'check':
        if data != EVIDENCE.read_bytes():
            parser.exit(1, 'U-Boot relocation evidence differs\n')
        print('U-Boot relocation evidence reproduced byte for byte')
    else:
        print(data.decode(), end='')


def inspect_run(directory, release, name, what, compare=False):
    """Per-record relocation table or the memory ownership map, generated on demand."""
    base = SCENARIOS[name]
    through = CHECKPOINTS[2] if what == 'relocations' else CHECKPOINTS[-1]
    scenario = Scenario(base.name, startup=base.startup, control=base.control, through=through)
    with Release(directory, release) as firmware:
        result, runtime = firmware.observe(scenario, expected_b=startup_identities().get((release, base.startup)))
        require(runtime is not None and through in runtime.checkpoints, 'invalid-handoff-state', str(result.get('terminal')))
        if what == 'memory':
            return dict(regions=result['memory'], stack=result['stack'], stale=result['stale_original_image'])
        reference = runtime.reference_used
        actual = {i: (t, o, v) for i, t, o, v in runtime.reloc_writes}
        rows = []
        for row in reference['records']:
            a = actual.get(row['index'])
            item = [row['index'], row['record_address'], row['r_offset'], row['r_info'], row['type'], row['symbol'],
                    row['r_offset'], row.get('runtime_patch_address'), row.get('original_word'),
                    a[2] if a else None, row.get('expected_word'), runtime.r['fix_store'] if a else None,
                    'match' if a and a[0] == row.get('runtime_patch_address') and a[2] == row.get('expected_word')
                    else row['classification'] if not a else 'mismatch']
            rows.append(item)
        return dict(columns=['index', 'record_address', 'r_offset', 'r_info', 'type', 'symbol', 'linked_patch_address',
                             'runtime_patch_address', 'copied_word', 'actual_word', 'expected_word', 'store_pc',
                             'result'],
                    delta=runtime.delta, records=rows,
                    summary=Counter(row[-1] for row in rows))


if __name__ == '__main__':
    main()

