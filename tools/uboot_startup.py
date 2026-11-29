#!/usr/bin/env python3
"""Execute original U-Boot startup on the live ATM7039S loader machine."""
import argparse
from collections import Counter, deque
from contextlib import contextmanager
from dataclasses import dataclass
import gc
import hashlib
import json
from importlib.metadata import version
import os
from pathlib import Path
import struct

from unicorn import UC_HOOK_INTR, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ, UcError

import boot_chain as boot
import sd2_dram_analysis as sd2
import uboot_analysis as static
import unified_boot_chain as chain
from unified_loader import BoundaryError, Loader
from unified_uboot import fdt_layout

VERSION = 2
EVIDENCE = static.ROOT / 'evidence/firmware/uboot-startup.json'
GD_SIZE, BD_SIZE, HEAP_SIZE, TLB_SIZE = 0xa8, 0x50, 0x2040000, 0x4000
UART_STATUS = (0xb012600c, 0xb012a00c)
UART_TX = (0xb0126008, 0xb012a008)
AFI_FALLBACK_MFP_CTL0 = 0xb01b0040
TIMER_COUNT = 0xb0168010
BUDGET = 100_000
OVERRIDE_FDT = 0x06000000
EXISTING_BD = 0x060100a8
METHOD = 'same Unicorn machine from block 0, with modeled ROM and peripherals'
GD_OFFSETS = tuple(offset for area, offset in static.FIELDS if area == 'gd')
CHECKPOINTS = ('board-init-f-return', 'before-relocation-branch')


@dataclass(frozen=True)
class Scenario:
    name: str
    loader: str = 'sd2-reference'
    padding: str = 'inherited'
    injection: str | None = None
    budget: int = BUDGET

    @property
    def classification(self):
        if self.injection:
            return 'continuous with a fault-injected or synthetic control'
        if self.budget != BUDGET:
            return 'continuous control with a restricted instruction budget'
        if self.loader not in ('sd0-reference', 'sd2-reference') or self.padding != 'inherited':
            return 'continuous with synthetic input variation'
        return 'continuous reference under modeled hardware'


SCENARIOS = {
    item.name: item for item in (
        Scenario('sd0-reference', loader='sd0-reference'), Scenario('sd2-reference'),
        Scenario('128m', loader='sd2-128m'), Scenario('512m', loader='sd2-512m'),
        Scenario('64m-loader-rejection', loader='sd2-64m-storage-limit'),
        Scenario('padding-zero', padding='zero'), Scenario('padding-nonzero', padding='nonzero'),
        Scenario('padding-mixed', padding='mixed'),
        Scenario('afi-missing', injection='afi-missing'),
        Scenario('afi-invalid-magic', injection='afi-invalid-magic'),
        Scenario('afi-below-threshold', injection='afi-below-threshold'),
        Scenario('afi-at-threshold', injection='afi-at-threshold'),
        Scenario('afi-over-capacity', injection='afi-over-capacity'),
        Scenario('afi-live-overlap', injection='afi-live-overlap'),
        Scenario('afi-fallback-fits', loader='sd2-512m', injection='afi-missing'),
        Scenario('fdt-malformed', injection='fdt-malformed'),
        Scenario('fdt-small', injection='fdt-small'),
        Scenario('fdt-excessive', injection='fdt-excessive'),
        Scenario('fdt-override', injection='fdt-override'),
        Scenario('callback-error', injection='callback-error'),
        Scenario('uart-unmodeled', injection='uart-unmodeled'),
        Scenario('uart-stall', injection='uart-stall', budget=36_000),
        Scenario('instruction-budget', budget=16),
        Scenario('preexisting-bd', injection='preexisting-bd'),
    )
}
REFERENCES = ('sd0-reference', 'sd2-reference')
# Versioned corrections to earlier committed evidence. The historical file stays
# retrievable from git at the named revision and is identified by its digest.
CORRECTIONS = [dict(
    id='STARTUP-CLASS-001', format_version_before=1, format_version_after=2, scenario='instruction-budget',
    field='classification', previous='continuous reference under modeled hardware',
    corrected='continuous control with a restricted instruction budget',
    reason='The 16-instruction budget prevents successful execution; classification now accounts for a modified budget.',
    historical_revision='0471fef2da61e6e4606fcafd7b95c8d2f4396bca', historical_path='evidence/firmware/uboot-startup.json',
    historical_sha256='a063f4aeb66ea2062fbe1be5fe03e20c08fb0a369a72afd0db719235fab7a4a7',
    unchanged='All scenario outcomes, traces and checkpoint identities.')]
CAPACITIES = ('128m', '512m')
PADDING = ('padding-zero', 'padding-nonzero', 'padding-mixed')
EXECUTABLE_RELEASES = ('stock-221203', 'stock-221223', 'stock-230309', 'stock-20231014')


def require(condition, outcome, message):
    if not condition:
        raise BoundaryError(outcome, message)


def valid_span(start, end, capacity):
    return 0 <= start < end <= capacity <= static.U32


def intersections(start, end, spans):
    """Union the covered bytes within one half-open interval."""
    result = []
    for lo, hi in sorted((max(lo, start), min(hi, end)) for lo, hi in spans if lo < end and start < hi):
        if lo >= hi:
            continue
        if result and lo <= result[-1][1]:
            result[-1][1] = max(hi, result[-1][1])
        else:
            result.append([lo, hi])
    return result


def gaps(start, end, spans):
    result = []
    for lo, hi in intersections(start, end, spans):
        if start < lo:
            result.append([start, lo])
        start = hi
    if start < end:
        result.append([start, end])
    return result


def validate_regions(regions, capacity):
    """Validate disjoint peer allocations. Nested ownership is recorded separately."""
    previous = None
    for name, start, end, alignment in sorted(regions, key=lambda row: row[1]):
        require(valid_span(start, end, capacity) and alignment > 0 and alignment & (alignment - 1) == 0 and start % alignment == 0,
                'invalid-memory-layout', f'{name} [{start:#x}, {end:#x}) outside RAM or misaligned')
        require(previous is None or previous[2] <= start, 'memory-ownership-conflict',
                f'{name} overlaps {previous[0] if previous else ""}')
        previous = name, start, end


def checkpoint_sha256(record):
    return sd2.digest({key: value for key, value in record.items() if key != 'sha256'})


def words(raw, offsets):
    return {hex(offset): struct.unpack_from('<I', raw, offset)[0] for offset in offsets}


def cpu(h):
    values = {name: h.reg(name) for name in ('pc', *sd2.CPU_REGISTERS)}
    values['cp15'] = {name: h.uc.cpr_read(15, 0, crn, 0, 0, 0, 0)
                      for name, crn in (('midr', 0), ('sctlr', 1), ('vbar', 12))}
    return values


def startup_profile(ub):
    profile = static.address_profile(ub)
    rows = static.array(ub, profile['first_table'], profile['first_table'])
    labels = static.annotate_table(rows, static.EARLY_LABELS)
    dispatcher, board = profile['dispatcher'], profile['first_board']
    static.at(ub, profile['cpu'] + 8, 'teq', 'r1, #0x1a')
    static.at(ub, profile['cpu'] + 0x0c, 'bicne', 'r0, r0, #0x1f')
    static.at(ub, profile['cpu'] + 0x10, 'orrne', 'r0, r0, #0x13')
    for delta, mnemonic, operands in (
        (0x20, 'blx', 'r3'), (0x24, 'subs', 'r3, r0, #0'),
        (0x40, 'mvn', 'r0, #0'), (0x48, 'mov', 'r7, r4'),
        (0x4c, 'ldr', 'r3, [r4], #4'), (0x50, 'cmp', 'r3, #0')
    ):
        static.at(ub, dispatcher + delta, mnemonic, operands)
    hang = static.target(ub, board + 0x20)
    static.at(ub, hang + 0x14, 'b', f'#{hang + 0x14:#x}')
    for label, checks in static.RESERVATION_CHECKS.items():
        if label in labels:
            for delta, mnemonic, operands in checks:
                static.at(ub, labels[label] + delta, mnemonic, operands)
    return dict(profile, table=rows, labels=labels, hang=hang + 0x14,
                fdt=static.pc_word(ub, labels['control-fdt']),
                **dict(zip(CHECKPOINTS, (profile['crt'] + 0x34, profile['crt'] + 0x54))))


class StartupLoader(Loader):
    """Keep the historical hooks through app.bin, then observe original U-Boot."""
    startup = None

    def __init__(self, *args, **kwargs):
        self.inherited_stores = []
        super().__init__(*args, **kwargs)

    def _code(self, uc, address, size, user):
        if self.startup is None:
            return super()._code(uc, address, size, user)
        self.startup.code(address, size)

    def _unmapped(self, uc, access, address, size, value, user):
        if self.startup is not None and address < 0x80000000 and address + size > self.flat_limit:
            self.startup.stop('out-of-bounds-access', address=address, width=size, access=access)
            return False
        return super()._unmapped(uc, access, address, size, value, user)

    def _check_flat_access(self, uc, address, size):
        if self.startup is None:
            return super()._check_flat_access(uc, address, size)
        if address + size > self.flat_limit:
            self.startup.stop('out-of-bounds-access', address=address, width=size)

    def _dram_write(self, uc, access, address, size, value, user):
        super()._dram_write(uc, access, address, size, value, user)
        if self.startup is None:
            self.inherited_stores.append((address, address + size))
        else:
            self.startup.memory('write', address, size, value)

    def _dram_read(self, uc, access, address, size, value, user):
        super()._dram_read(uc, access, address, size, value, user)
        if self.startup is not None:
            self.startup.memory('read', address, size)

    def _mmio_read(self, uc, access, address, size, value, user):
        if self.startup is None:
            return super()._mmio_read(uc, access, address, size, value, user)
        previous = self.gpio.regs.get(address, self.gpio.other.get(address, self.regs.get(address & ~3)))
        injection = self.startup.scenario.injection
        if address in UART_STATUS and size == 4 and injection == 'uart-stall':
            observed, rule = 0, 'injected UART3 TX-completion bit remains clear'
        elif address in UART_STATUS and size == 4 and injection != 'uart-unmodeled':
            observed, rule = self._oracle(address)
        elif address == TIMER_COUNT and size == 4:
            observed, rule = self._oracle(address)
        elif size == 4 and (address in self.gpio.regs or address in self.gpio.other):
            observed = self.gpio.read(address)
            rule = 'inherited GPIO/pin-mux model'
        elif size == 4 and address == AFI_FALLBACK_MFP_CTL0 and injection in ('afi-missing', 'afi-invalid-magic'):
            observed, rule = 0, 'explicit synthetic MFP_CTL0 reset word in absent/invalid AFI control'
            self.gpio.other[address] = observed
        elif size == 4 and address in self.written_mmio:
            observed, rule = previous, 'inherited or firmware-written MMIO register file'
        else:
            self.startup.mmio('read', address, size, None, previous, 'unmodeled register read')
            self.startup.stop('unmodeled-mmio-read', address=address, width=size)
            return
        if observed is None:
            self.startup.stop('unmodeled-mmio-read', address=address, width=size)
            return
        uc.mem_write(address, struct.pack('<I', observed))
        self.startup.mmio('read', address, size, observed, previous, rule)

    def _mmio_write(self, uc, access, address, size, value, user):
        previous = self.gpio.regs.get(address, self.gpio.other.get(address, self.regs.get(address & ~3)))
        super()._mmio_write(uc, access, address, size, value, user)
        if self.startup is not None:
            self.startup.mmio('write', address, size, value, previous, 'executed store to register file')


class Execution(chain.Execution):
    loader_type = StartupLoader

    def handoff(self):
        for stage in chain.STAGES:
            self.graph.step(stage, getattr(self, stage.replace('-', '_')))
            if stage == 'uboot-entry' or self.graph.terminal:
                break
        if self.graph.terminal:
            return None
        graph = self.graph
        inherited = graph.states['uboot-entry'].validate('uboot-entry', graph.image, graph.scenario,
                                                         graph.states['app-bin'].sha256)
        self._inherit_loader(inherited)
        return inherited


class Startup:
    def __init__(self, execution, inherited, scenario, image):
        self.h, self.ub = execution.loader, execution.ub
        self.p = startup_profile(self.ub)
        self.scenario, self.image = scenario, image
        self.capacity = self.h.flat_limit
        self.afi = bytes.fromhex(inherited['afi_exact_hex'])
        self.gd = (self.p['stack'] & ~7) - GD_SIZE
        self.checkpoints, self.initializers, self.cpu_trace, self.mmio_trace = {}, [], [], []
        self.mem_trace, self.indirect_calls, self.injections = [], [], []
        self.branch_reads = []
        self.dependency_returns = []
        self.recent = deque(maxlen=16)
        self.ordered = hashlib.sha256()
        self.instructions = 0
        self.active = self.pending_call = self.pending_cpu = self.terminal = None
        self.phase_stop = self.p[CHECKPOINTS[0]]
        self.fdt = self.prediction = self.regions = self.ram_selection = self.zero_fill = None
        self.last_access = None
        self.before = None
        self.early_state = {}
        self.stack_low = self.gd
        self.active_dependency = None
        self.instruction_trace = None
        self.predecessor = execution.graph.states['uboot-entry'].sha256
        self.loader_scenario = execution.graph.scenario
        self.loader_trace = self.h.ordered.summary()
        self.handoff_image = execution.identity['actual_sha256']
        self._image_handoff()
        self._landmarks()

    def read(self, address, size):
        return bytes(self.h.uc.mem_read(address, size))

    def ram_bytes(self, start, end):
        # Mirror the inherited sparse mapping without allocating pages during inspection.
        data = bytearray()
        for page in range(start & ~0xfff, end, 0x1000):
            lo, hi = max(start, page), min(end, page + 0x1000)
            data.extend(self.read(lo, hi - lo) if page in self.h.dram_pages else bytes(hi - lo))
        return bytes(data)

    def _image_handoff(self):
        load = int(self.image['load'], 16)
        container_end = load + len(self.ub.data) + static.HEADER_SIZE
        minimum_sector_end = (container_end + 511) & ~511
        # The executed loader rounds the payload length, then adds a sector.
        loader = boot.Blob(self.h.loader, boot.SRAM_BASE, 'original loader')
        count_sites = ((0xb4065c60, 'add', 'r7, ip, #0x1fc'),
                       (0xb4065c64, 'add', 'r1, r7, #3'),
                       (0xb4065c6c, 'lsr', 'r8, r1, #9'),
                       (0xb4065cb0, 'add', 'r8, r8, #1'))
        for pc, mnemonic, operands in count_sites:
            static.at(loader, pc, mnemonic, operands)
        expected_sector_end = load + (((len(self.ub.data) + 511) >> 9) + 1) * 512
        rows = [row for row in self.h.read_log if row['status'] == 'ok'
                and load <= int(row['destination'], 16) < expected_sector_end]
        cursor = load
        for row in rows:
            size = row['sectors'] * 512
            require((int(row['destination'], 16), row['lba'] * 512, row['bytes']) ==
                    (cursor, boot.UBOOT_DISK + cursor - load, size) and cursor + size <= expected_sector_end,
                    'invalid-handoff-state', 'non-contiguous U-Boot sector transfer')
            require(boot.sha(self.read(cursor, size)) == row['source_sha256'] == row['loaded_sha256'],
                    'invalid-handoff-state', 'live sector bytes differ from verified media')
            cursor += size
        require(cursor == expected_sector_end and cursor >= minimum_sector_end and self.h.reg('pc') == self.ub.base,
                'invalid-handoff-state', 'live image extent or entry PC mismatch')
        observed = static.image_identity(self.read(load, 64), self.read(self.ub.base, len(self.ub.data)))
        require(observed == self.image, 'invalid-handoff-state', 'legacy container differs from pinned disk')
        self.loaded = (load, container_end, cursor)
        self.minimum_sector_end = minimum_sector_end
        self.loader_sector_count_sites = [row[0] for row in count_sites]
        self.storage = rows
        self.prior_spans = [(int(row['destination'], 16), int(row['destination'], 16) + row['bytes'])
                            for row in self.h.read_log if row['status'] == 'ok'
                            and int(row['destination'], 16) < self.capacity]

    def _landmarks(self):
        self.cpu_sites = {self.ub.base: 'entry', self.p['reset']: 'reset-vector target',
                          self.p['cpu']: 'CPU mode selection', self.p['cpu_low']: 'CP15 maintenance entry',
                          self.p['early_stack']: 'initial stack', self.p['early_stack'] + 0x18: 'early timer call',
                          self.p['early_stack'] + 0x1c: 'early timer return', self.p['crt']: 'CRT entry',
                          self.p['first_board']: 'board_init_f entry'}
        self.cpu_sites.update({self.p[name]: name for name in CHECKPOINTS})
        self.cpu_control_sites = {self.p['cpu'] + offset for offset in (0, 8, 0x18)}
        self.fdt_checker = static.target(self.ub, self.p['labels']['display-init'] + 0x30)
        self.ram_getter = static.target(self.ub, self.p['labels']['afi-dram-size'] + 4)

    def stop(self, outcome, **detail):
        if self.terminal is None:
            self.terminal = dict(outcome=outcome, pc=self.h.reg('pc'), **detail)
        self.h.uc.emu_stop()

    def mmio(self, operation, address, width, value, previous, rule):
        row = dict(step=self.instructions, pc=self.h.reg('pc'), operation=operation, address=address,
                   width=width, value=value, previous=previous, rule=rule)
        self.mmio_trace.append(row)
        self.last_access = row

    def memory(self, operation, address, width, value=None):
        if address + width > self.capacity:
            return
        # Record actual guest writes and reads, including unknown backing bytes.
        # The read hook can precede the first sparse page mapping.
        if operation == 'read' and (self.gd <= address < self.gd + GD_SIZE or
                self.active and self.active['label'] in ('reserve-board-data', 'publish-dram-bank')):
            try:
                value = int.from_bytes(self.read(address, width), 'little')
            except UcError:
                pass
        self.mem_trace.append((self.instructions, self.h.reg('pc'), operation, address, width, value))
        if self.active and self.active['label'] == 'copy-control-fdt':
            return
        if operation == 'read':
            self.branch_reads.append((address, address + width))

    def _sram(self, uc, access, address, width, value, user):
        if access == UC_MEM_READ:
            value = int.from_bytes(self.read(address, width), 'little')
        self.mem_trace.append((self.instructions, self.h.reg('pc'),
                               'read' if access == UC_MEM_READ else 'write', address, width, value))

    def _write_control(self, address, data, reason):
        if address < 0x80000000:
            self.h._map_flat(address, len(data))
        before = self.read(address, len(data))
        self.h.uc.mem_write(address, data)
        self.injections.append(dict(reason=reason, pc=self.h.reg('pc'), interval=[address, address + len(data)],
                                    before_sha256=boot.sha(before), after_sha256=boot.sha(data)))

    def prepare(self):
        """Apply only explicitly named controls after validating the predecessor."""
        self.before = self.machine()
        injection = self.scenario.injection
        if self.scenario.padding != 'inherited':
            start = self.loaded[2]
            total = struct.unpack('>I', self.read(self.p['fdt'] + 4, 4))[0]
            end = self.p['fdt'] + ((total + 0x101f) & ~31)
            for lo, hi in gaps(start, end, self.prior_spans + self.h.inherited_stores):
                if self.scenario.padding == 'zero':
                    data = bytes(hi - lo)
                elif self.scenario.padding == 'nonzero':
                    data = b'\xa5' * (hi - lo)
                else:
                    data = bytes(((addr * 37) ^ (addr >> 3)) & 255 for addr in range(lo, hi))
                self._write_control(lo, data, 'unknown DRAM padding pattern ' + self.scenario.padding)
        if injection in ('afi-missing', 'afi-invalid-magic', 'afi-below-threshold', 'afi-at-threshold', 'afi-over-capacity', 'afi-live-overlap'):
            raw = bytearray(self.afi)
            if injection == 'afi-missing':
                raw[:] = bytes(len(raw))
            elif injection == 'afi-invalid-magic':
                raw[:4] = b'BAD\0'
            else:
                size = {'afi-below-threshold': 0x7fffff, 'afi-at-threshold': 0x800000,
                        'afi-over-capacity': self.capacity + 0x100000, 'afi-live-overlap': 96 << 20}[injection]
                struct.pack_into('<I', raw, 12, size)
            self._write_control(boot.AFI_VA, bytes(raw), injection)
        elif injection in ('fdt-malformed', 'fdt-small', 'fdt-excessive'):
            offset, value = {'fdt-malformed': (0, 0), 'fdt-small': (4, 32),
                             'fdt-excessive': (4, 0xfffffff0)}[injection]
            self._write_control(self.p['fdt'] + offset, struct.pack('>I', value), injection)
        elif injection == 'fdt-override':
            total = struct.unpack('>I', self.read(self.p['fdt'] + 4, 4))[0]
            data = self.read(self.p['fdt'], total).ljust((total + 0x101f) & ~31, b'\0')
            self._write_control(OVERRIDE_FDT, data, 'synthetic alternate control tree and padding')
            env = boot.default_env(self.ub)
            address = self.ub.base + int(env['payload_offset'], 16)
            self._write_control(address, b'fdtcontroladdr=06000000\0', 'synthetic compiled environment override')
        self.h.startup = self
        self.h.window = 'uboot-startup'
        self.hooks = [
            self.h.uc.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, self._sram,
                               begin=boot.AFI_VA, end=boot.AFI_VA + 15),
            self.h.uc.hook_add(UC_HOOK_INTR, self._interrupt),
        ]

    def _interrupt(self, uc, number, user):
        self.stop('unexpected-cpu-exception', number=number)

    def code(self, pc, size):
        self.recent.append(pc)
        if self.terminal:
            self.h.uc.emu_stop()
            return
        if self.pending_cpu:
            self.pending_cpu['after'] = cpu(self.h)
            self.pending_cpu = None
        if self.pending_call:
            self.pending_call['observed_next_pc'] = pc
            self.pending_call['taken'] = pc == self.pending_call['target'] & ~1
            self.pending_call = None
        if pc in self.cpu_sites:
            mark = dict(step=self.instructions, label=self.cpu_sites[pc], before=cpu(self.h))
            if not self.cpu_trace or self.cpu_trace[-1] != mark:
                self.cpu_trace.append(mark)
        if pc == self.phase_stop:
            self.h.uc.emu_stop()
            return
        if pc == self.p['hang']:
            self.stop('firmware-init-failure-loop')
            return
        if pc == self.p['relocate'] or not self.ub.base <= pc < self.p['first_table']:
            self.stop('unexpected-execution-target')
            return
        if self.instructions >= self.scenario.budget:
            stalled = (self.last_access and self.last_access['rule'].startswith('injected UART')
                       and self.instructions - self.last_access['step'] <= 4)
            self.stop('peripheral-stall' if stalled else 'instruction-budget',
                      budget=self.scenario.budget, last_mmio=self.last_access)
            return

        if self.active and self.active['entry_cpu'] is None and pc == self.active['target']:
            self.active['entry_cpu'] = cpu(self.h)
        dispatcher = self.p['dispatcher']
        if pc == self.p['first_board']:
            self._verify_zero_fill()
        elif pc == dispatcher + 0x20:
            self._start_callback()
        elif pc == dispatcher + 0x24:
            self._finish_callback()
        elif pc == self.p['first_board'] + 0x18:
            self.dispatch_result = self.h.reg('r0')
        elif pc in (self.fdt_checker, self.ram_getter):
            self.active_dependency = (pc, self.h.reg('lr'), self.instructions, self.h.reg('r0'))
        elif self.active_dependency and pc == self.active_dependency[1]:
            fn, ret, step, arg = self.active_dependency
            self.dependency_returns.append(dict(function=fn, return_site=ret, step=step,
                                                argument_r0=arg, result=self.h.reg('r0')))
            self.active_dependency = None
        elif pc == self.p['crt'] + 0x48 and self.h.reg('r9') != self.prediction['gd']:
            self.stop('replacement-gd-mismatch', derived=self.h.reg('r9'), copied=self.prediction['gd'])
            return

        offset = pc - self.ub.base
        if size == 4:
            word = struct.unpack_from('<I', self.ub.data, offset)[0]
            if pc in self.cpu_control_sites or (word & 0x0f000f10 == 0x0e000f10 and not self.h.reg('cpsr') & 0x20):
                ins = static.decode(self.ub, pc)[0]
                row = dict(step=self.instructions, label=ins.mnemonic, operands=ins.op_str,
                           before=cpu(self.h), after=None)
                self.cpu_trace.append(row)
                self.pending_cpu = row
            elif word & 0x0ffffff0 == 0x012fff30:
                register = word & 15
                name = ('sp', 'lr', 'pc')[register - 13] if register >= 13 else f'r{register}'
                row = dict(step=self.instructions, site=pc, target=self.h.reg(name), register=name,
                           lr_before=self.h.reg('lr'))
                self.indirect_calls.append(row)
                self.pending_call = row
        sp = self.h.reg('sp')
        if self.phase_stop == self.p[CHECKPOINTS[0]] and 0 <= sp <= self.p['stack']:
            self.stack_low = min(self.stack_low, sp)
        if self.instruction_trace is not None:
            self.instruction_trace.append((pc, size))
        self.ordered.update(struct.pack('<IB', pc, size))
        self.instructions += 1

    def _gd(self):
        return self.read(self.gd, GD_SIZE)

    def _verify_zero_fill(self):
        current = cpu(self.h)
        previous = self.before['cpu']
        mode = 0x1a if previous['cpsr'] & 0x1f == 0x1a else 0x13
        expected_sctlr = (previous['cp15']['sctlr'] & ~0x2007) | 0x1802
        require(current['cpsr'] & 0xdf == 0xc0 | mode and current['cp15']['vbar'] == self.ub.base and
                current['cp15']['sctlr'] == expected_sctlr and current['cp15']['midr'] == previous['cp15']['midr'],
                'invalid-cpu-startup', 'observed CPSR, VBAR, SCTLR or MIDR differs from executed startup contract')
        require(self.h.reg('r9') == self.gd and self.h.reg('sp') == self.gd,
                'invalid-global-data', 'CRT r9/SP do not identify the original GD')
        stores = [row for row in self.mem_trace if row[1] == self.p['crt'] + 0x24 and row[2] == 'write']
        expected = [(address, 4, 0) for address in range(self.gd, self.gd + GD_SIZE, 4)]
        require([row[3:] for row in stores] == expected and self._gd() == bytes(GD_SIZE),
                'invalid-global-data', 'CRT did not write every byte of GD to zero')
        self.zero_fill = dict(interval=[self.gd, self.gd + GD_SIZE], stores=len(stores),
                              site=stores[0][1], sha256=boot.sha(self._gd()))

    def _start_callback(self):
        index = len(self.initializers)
        rows = self.p['table']['entries']
        require(index < len(rows) and self.active is None, 'invalid-dispatch', 'unexpected initializer call')
        row = rows[index]
        require((self.h.reg('r7'), self.h.reg('r3'), self.h.u32(row['slot'])) ==
                (row['slot'], row['target'], row['target']), 'invalid-dispatch',
                'actual dispatcher slot or target differs from the verified array')
        label = row['analysis_label']
        if label == 'reserve-board-data' and self.scenario.injection == 'preexisting-bd':
            self._write_control(EXISTING_BD, b'\x6b' * BD_SIZE, 'preexisting board-data contents')
            self._write_control(self.gd, struct.pack('<I', EXISTING_BD), 'preexisting board-data pointer')
        if label == 'reserve-control-fdt':
            self._predict_layout()
        if label == 'copy-control-fdt':
            self._before_fdt_copy()
        self.active = dict(index=index, slot=row['slot'], target=row['target'], label=label,
                           call_step=self.instructions, call_cpu=cpu(self.h), entry_cpu=None,
                           memory_start=len(self.mem_trace), mmio_start=len(self.mmio_trace),
                           indirect_start=len(self.indirect_calls), gd_before=self._gd())

    def _finish_callback(self):
        row = self.active
        require(row is not None, 'invalid-dispatch', 'initializer return without call')
        require(row['entry_cpu'] is not None, 'invalid-dispatch', 'initializer never entered')
        actual = self.h.reg('r0')
        if row['label'] == 'early-noop-2' and self.scenario.injection == 'callback-error':
            self.h.setreg('r0', 7)
            self.injections.append(dict(reason='override callback result before original dispatcher test',
                                        pc=self.h.reg('pc'), register='r0', before=actual, after=7))
        after = self._gd()
        old = words(row.pop('gd_before'), range(0, GD_SIZE, 4))
        new = words(after, range(0, GD_SIZE, 4))
        returned = self.h.reg('r0')
        row.update(return_cpu=cpu(self.h), returned=returned, original_return=actual,
                   return_step=self.instructions, outcome='returned-zero' if returned == 0 else 'returned-nonzero',
                   gd_changes=sd2.differences(old, new), memory_end=len(self.mem_trace),
                   mmio_end=len(self.mmio_trace), indirect_end=len(self.indirect_calls))
        self.initializers.append(row)
        self.active = None
        self._check_callback(row['label'], new)

    def _check_callback(self, label, gd):
        if label == 'afi-dram-size':
            raw = self.read(boot.AFI_VA, 16)
            reported = struct.unpack_from('<I', raw, 12)[0] if raw[:3] == b'AFI' else 0
            expected = reported if reported >= 0x800000 else 0x1f000000
            self.ram_selection = dict(afi_hex=raw.hex(), parsed_candidate=reported, selected=gd['0x34'],
                                      expected=expected, fallback=reported < 0x800000, inherited=self.capacity)
            require(gd['0x34'] == expected, 'reservation-disagreement', 'executed AFI selection differs')
            require(expected <= self.capacity, 'ram-capacity-rejection',
                    f'firmware selected {expected:#x} bytes, inherited DRAM is {self.capacity:#x}')
        if label == 'reserve-heap':
            expected = gd['0x30'] - HEAP_SIZE
            self.early_state['heap_checked'] = expected
            self.early_state['heap_firmware'] = gd['0x40']
            require(expected >= 0, 'reservation-underflow',
                    f'firmware heap cursor wrapped to {gd["0x40"]:#x} from {gd["0x30"]:#x}')
            require(gd['0x40'] == expected, 'reservation-disagreement', 'executed heap cursor differs')
            validate_regions([('loaded-uboot', self.loaded[0], self.loaded[2], 512),
                              ('startup-stack-and-gd', self.stack_low, self.p['stack'], 4),
                              ('future-heap', expected, gd['0x30'], 4096),
                              ('future-monitor', gd['0x30'], gd['0x30'] + gd['0x38'], 4096)],
                             self.capacity)
        if label == 'reserve-control-fdt':
            self._match(gd, {0x40: self.prediction['fdt'], 0x50: self.prediction['fdt'],
                             0x54: self.prediction['fdt_size']}, label)
        if label == 'reserve-stacks':
            self._match(gd, {0x3c: self.prediction['irq_sp'], 0x40: self.prediction['sp']}, label)

    @staticmethod
    def _match(fields, expected, label):
        for offset, value in expected.items():
            require(fields[hex(offset)] == value, 'reservation-disagreement',
                    f'{label}: GD+{offset:#x} expected {value:#x}, found {fields[hex(offset)]:#x}')

    def _predict_layout(self):
        gd = words(self._gd(), GD_OFFSETS)
        source = gd['0x4c']
        require(valid_span(source, source + 40, self.capacity), 'invalid-fdt-source', 'FDT header outside RAM')
        header = self.read(source, 40)
        total = struct.unpack_from('>I', header, 4)[0]
        self.fdt = dict(source=source, totalsize=total, firmware_header_checks=[
                            row for row in self.dependency_returns if row['function'] == self.fdt_checker])
        if header[:4] != b'\xd0\x0d\xfe\xed' or total < 40:
            raise BoundaryError('invalid-fdt-source', 'invalid bounded FDT header after original validation calls')
        padded = (total + 0x101f) & ~31
        require(padded < static.U32, 'reservation-overflow', 'padded control FDT length wraps A32 arithmetic')
        require(valid_span(source, source + padded, self.capacity), 'invalid-fdt-source', 'padded FDT exceeds RAM')
        try:
            fdt_layout(self.read(source, total))
            top, extent = gd['0x2c'], gd['0x38']
            existing = EXISTING_BD if self.scenario.injection == 'preexisting-bd' else None
            self.prediction = static.reserve_reference(top, extent, total, existing_bd=existing)
        except ValueError as error:
            raise BoundaryError('invalid-memory-layout', str(error)) from error
        p = self.prediction
        require(top == gd['0x34'] and extent == self.p['bss_end'] - self.ub.base,
                'reservation-disagreement', 'observed top or monitor extent diverges from inputs')
        self._match(gd, {0x30: p['code'], 0x40: p['gd'], 0x48: p['gd'], 0: p['bd'],
                         0xa0: p['tlb'], 0xa4: TLB_SIZE}, 'before control FDT reserve')
        after = {row['label']: row['gd_changes'] for row in self.initializers}
        for name, offset, wanted in (
                ('usable-ram-top', '0x30', top), ('round-top', '0x30', top & ~0xfff),
                ('reserve-tlb', '0x30', p['tlb']), ('reserve-monitor', '0x30', p['code']),
                ('reserve-heap', '0x40', p['heap']), ('reserve-global-data', '0x40', p['gd'])):
            if name == 'round-top' and wanted == top and offset not in after[name]:
                continue
            require(after[name].get(offset, [None, None])[-1] == wanted,
                    'reservation-disagreement', f'intermediate cursor differs at {name}')
        load, _, sector_end = self.loaded
        peers = [('loaded-uboot', load, sector_end, 512),
                 ('original-gd', self.gd, self.gd + GD_SIZE, 8),
                 ('future-monitor', p['code'], p['code'] + extent, 4096),
                 ('future-heap', p['heap'], p['code'], 4096),
                 ('tlb', p['tlb'], p['tlb'] + TLB_SIZE, 0x10000),
                 ('board-data', p['bd'], p['bd'] + BD_SIZE, 4),
                 ('replacement-gd', p['gd'], p['gd'] + GD_SIZE, 8),
                 ('fdt-destination', p['fdt'], p['fdt'] + padded, 8),
                 ('future-stack', p['sp'], p['fdt'], 8)]
        if source >= sector_end or source < load:
            peers.append(('external-fdt-source', source, source + padded, 4))
        else:
            require(source + padded < self.gd, 'memory-ownership-conflict', 'padded tree touches startup stack/GD')
        if self.stack_low < self.gd:
            peers.append(('initial-stack', self.stack_low, self.gd, 4))
        if source < sector_end < source + padded:
            peers.append(('fdt-source-beyond-load', sector_end, source + padded, 4))
        validate_regions(peers, self.capacity)
        self.regions = peers
        self.early_state.update(
            usable_ram_top=top, monitor_extent=extent, aligned_top=top & ~0xfff, prediction=p,
            alignment_gaps={
                'usable-top-floor': [top & ~0xfff, top],
                'above-tlb': [p['tlb'] + TLB_SIZE, top & ~0xfff],
                'above-monitor': [p['code'] + extent, p['tlb']],
                'above-irq-cursor': [p['irq_sp'], p['fdt']],
            },
        )

    def _before_fdt_copy(self):
        gd = words(self._gd(), GD_OFFSETS)
        source, size = gd['0x4c'], gd['0x54']
        end = source + size
        require(source == self.fdt['source'] and size == self.prediction['fdt_size'],
                'reservation-disagreement', 'actual FDT copy arguments changed')
        self.fdt.update(source_interval=[source, end], destination_interval=[gd['0x50'], gd['0x50'] + size],
                        source_sha256=boot.sha(self.ram_bytes(source, end)), provenance=self.source_provenance(source, end),
                        header_and_tree_sha256=boot.sha(self.read(source, self.fdt['totalsize'])))

    def source_provenance(self, start, end):
        load, crc_end, sector_end = self.loaded
        classes = [
            ('synthetic control', [row['interval'] for row in self.injections if 'interval' in row]),
            ('executed U-Boot store', [(address, address + width) for _, _, op, address, width, _ in self.mem_trace
                                       if op == 'write']),
            ('CRC-checked payload', [(load + 64, crc_end)]),
            ('sector-rounded media padding', [(crc_end, sector_end)]),
            ('earlier loader store', self.h.inherited_stores),
            ('other inherited sector data', self.prior_spans),
        ]
        used, result = [], []
        for label, spans in classes:
            for lo, hi in intersections(start, end, spans):
                for a, b in gaps(lo, hi, used):
                    used.append((a, b))
                    result.append(dict(interval=[a, b], source=label, sha256=boot.sha(self.ram_bytes(a, b))))
        for a, b in gaps(start, end, used):
            result.append(dict(interval=[a, b], source='unknown DRAM (current emulator bytes)',
                               sha256=boot.sha(self.ram_bytes(a, b))))
        return sorted(result, key=lambda row: row['interval'])

    def machine(self):
        h = self.h
        pages = hashlib.sha256()
        for page in sorted(h.dram_pages):
            pages.update(struct.pack('<I', page))
            pages.update(self.read(page, 0x1000))
        return dict(cpu=cpu(h), capacity=self.capacity, dram_page_count=len(h.dram_pages), dram_sha256=pages.hexdigest(),
                    sram_sha256=boot.sha(self.read(boot.SRAM_BASE, boot.SRAM_SIZE)),
                    afi_hex=self.read(boot.AFI_VA, 16).hex(), ini=h.ini_records(),
                    mmio=sd2.word_map(h.regs), mmio_backing_sha256=boot.sha(self.read(0xb0000000, 0x400000)),
                    pmic=sd2.word_map(h.pmic.regs), gpio=sd2.word_map(h.gpio.regs), gpio_other=sd2.word_map(h.gpio.other),
                    gpio_time_us=h.gpio.now, gpio_history_sha256=sd2.digest(h.gpio.history),
                    controller=dict(sctl_state=h.sctl_state, pgsr=h.pgsr, dcu_writes=h.dcu_writes))

    def checkpoint(self, name):
        layout = self.prediction
        gd = self._gd()
        bd = self.read(layout['bd'], BD_SIZE)
        replacement = self.read(layout['gd'], GD_SIZE)
        state = self.machine()
        current = state['cpu']
        fields = words(gd, GD_OFFSETS)
        if name == CHECKPOINTS[0]:
            require(current['r9'] == self.gd and current['sp'] == self.gd and
                    len(self.initializers) == 35 and all(row['returned'] == 0 for row in self.initializers)
                    and self.dispatch_result == 0 and current['r0'] == 0,
                    'invalid-dispatch', 'board_init_f returned without a verified successful init sequence')
            require(gd == replacement and struct.unpack_from('<II', bd, 0x48) == (0, self.ram_selection['selected']),
                    'invalid-global-data', 'copied GD or BD bank differs from executed inputs')
            delta = (layout['code'] - self.ub.base) & 0xffffffff
            self._match(fields, {0x4c: layout['fdt'], 0x44: delta}, 'board_init_f return')
            peers = [row for row in self.regions if row[0] != 'initial-stack']
            if self.stack_low < self.gd:
                peers.append(('initial-stack', self.stack_low, self.gd, 4))
            validate_regions(peers, self.capacity)
            self.regions = peers
            self._check_copies(gd, bd, layout)
        else:
            first = self.checkpoints[CHECKPOINTS[0]]
            require(current['sp'] == layout['sp'] and current['sp'] % 8 == 0 and
                    current['r9'] == layout['bd'] - GD_SIZE == layout['gd'] and current['r0'] == layout['code'] and
                    current['lr'] == (self.p['crt'] + 0x58 + fields['0x44']) & 0xffffffff and
                    current['cp15'] == first['machine']['cpu']['cp15'] and current['cpsr'] == first['machine']['cpu']['cpsr']
                    and state['dram_sha256'] == first['machine']['dram_sha256']
                    and state['sram_sha256'] == first['machine']['sram_sha256']
                    and state['afi_hex'] == first['machine']['afi_hex'],
                    'invalid-relocation-handoff', 'live registers or preserved memory disagree with board_init_f return')
        copy_size = (self.p['copy_end'] - self.ub.base + 7) & ~7
        record = dict(checkpoint=name, method=METHOD, firmware=self.image['container_sha256'],
                      expanded_image_sha256=self.handoff_image, scenario=self.scenario.__dict__,
                      parent=self.predecessor if name == CHECKPOINTS[0] else self.checkpoints[CHECKPOINTS[0]]['sha256'],
                      loader_scenario_sha256=self.loader_scenario, machine=state, instruction_count=self.instructions,
                      original_gd=dict(address=self.gd, hex=gd.hex(), fields=fields),
                      replacement_gd=dict(address=layout['gd'], hex=replacement.hex()),
                      bd=dict(address=layout['bd'], hex=bd.hex(), fields=words(bd, range(0, BD_SIZE, 4))),
                      fdt=self.fdt.copy(), reservations=self.early_state, trace_sha256=self.ordered.hexdigest(),
                      completed_callbacks=len(self.initializers), memory_trace_sha256=sd2.digest(self.mem_trace),
                      mmio_trace_sha256=sd2.digest(self.mmio_trace),
                      monitor_copy_source=[self.ub.base, self.p['copy_end']],
                      monitor_transfer_source=[self.ub.base, self.ub.base + copy_size],
                      future_monitor=[layout['code'], layout['code'] + fields['0x38']],
                      relocation_table=[self.p['rel_start'], self.p['rel_end']],
                      relocation_table_sha256=boot.sha(self.read(self.p['rel_start'], self.p['rel_end'] - self.p['rel_start'])),
                      monitor_transfer_sha256=boot.sha(self.read(self.ub.base, copy_size)),
                      relocation_entry=self.p['relocate'])
        record['sha256'] = checkpoint_sha256(record)
        self.checkpoints[name] = record

    def _check_copies(self, gd, bd, layout):
        fdt = self.fdt
        source, end = fdt['source_interval']
        dest, dest_end = fdt['destination_interval']
        copied = self.read(dest, dest_end - dest)
        require(boot.sha(copied) == fdt['source_sha256'], 'invalid-fdt-copy', 'copied bytes differ from source')
        for label, lo, hi, operation in (
            ('copy-control-fdt', source, end, 'read'), ('copy-control-fdt', dest, dest_end, 'write'),
            ('prepare-relocation', layout['gd'], layout['gd'] + len(gd), 'write'),
            ('prepare-relocation', self.gd, self.gd + len(gd), 'read'),
        ):
            require(self._coverage(label, lo, hi, operation) == [[lo, hi]],
                    'invalid-copy-coverage', f'{label} did not {operation} the full interval')
        if self.scenario.injection != 'preexisting-bd':
            lo, hi = layout['bd'], layout['bd'] + len(bd)
            row = next(row for row in self.initializers if row['label'] == 'reserve-board-data')
            zero = [(addr, addr + width) for _, _, op, addr, width, value in
                    self.mem_trace[row['memory_start']:row['memory_end']] if op == 'write' and value == 0]
            require(intersections(lo, hi, zero) == [[lo, hi]], 'invalid-board-data', 'BD zero-fill is incomplete')
        fdt['copied_sha256'] = boot.sha(copied)
        fdt['copied_tree_sha256'] = boot.sha(copied[:fdt['totalsize']])
        padding_start = source + fdt['totalsize']
        fdt['other_padding_reads'] = intersections(padding_start, end, self.branch_reads)
        fdt['copied_padding_sha256'] = boot.sha(copied[fdt['totalsize']:])
        fdt['beyond_loaded_sectors_bytes'] = max(0, end - self.loaded[2]) if source < self.loaded[2] else None
        fdt['beyond_minimum_sector_rounding_bytes'] = (
            max(0, end - self.minimum_sector_end) if source < self.minimum_sector_end else None)


    def _coverage(self, label, lo, hi, operation):
        row = next(row for row in self.initializers if row['label'] == label)
        return intersections(lo, hi, [(addr, addr + n) for _, _, op, addr, n, _ in
                             self.mem_trace[row['memory_start']:row['memory_end']] if op == operation])

    def _execute(self):
        try:
            self.h.uc.emu_start(self.h.reg('pc'), 0xffffffff, count=self.scenario.budget + 1)
        except BoundaryError as error:
            self.stop(error.outcome, detail=str(error))
        except UcError as error:
            self.stop('emulator-fault', detail=str(error))
        require(self.terminal or self.h.reg('pc') == self.phase_stop,
                'unexpected-execution-stop', 'execution stopped outside its requested boundary')

    def run(self, *, through=CHECKPOINTS[1], detail=False):
        if through not in CHECKPOINTS:
            raise ValueError('unknown execution boundary')
        if detail:
            self.instruction_trace = []
        try:
            self.prepare()
            for name in CHECKPOINTS:
                self.phase_stop = self.p[name]
                self._execute()
                if self.terminal:
                    break
                self.checkpoint(name)
                if name == through:
                    self.terminal = dict(outcome=name, pc=self.phase_stop)
                    break
        except BoundaryError as error:
            self.stop(error.outcome, detail=str(error))
        finally:
            for handle in getattr(self, 'hooks', ()):
                self.h.uc.hook_del(handle)
        return self

    def evidence(self, detail=False):
        result = dict(scenario=self.scenario.__dict__, classification=self.scenario.classification,
                      predecessor=self.predecessor, method=METHOD, image=self.image, storage=self.storage,
                      inherited_trace=self.loader_trace, loaded_bounds=self.loaded,
                      minimum_sector_end=self.minimum_sector_end,
                      loader_sector_count_sites=self.loader_sector_count_sites,
                      inherited=self.before, landmarks={k: v for k, v in self.p.items() if k != 'table'},
                      checkpoints=self.checkpoints, terminal=self.terminal, dispatch_result=getattr(self, 'dispatch_result', None),
                      original_gd_zero_fill=self.zero_fill, cpu_transitions=self.cpu_trace,
                      callbacks=self.initializers, indirect_calls=self._indirect_summary(),
                      afi=self.ram_selection, dependency_returns=self.dependency_returns,
                      fdt=self.fdt, arithmetic=self.early_state, injections=self.injections,
                      instructions=self.instructions, instruction_sha256=self.ordered.hexdigest(),
                      memory_trace_sha256=sd2.digest(self.mem_trace), mmio_trace_sha256=sd2.digest(self.mmio_trace),
                      mmio=self._mmio_summary(), memory=self._memory_summary(),
                      console_bytes=bytes(row['value'] & 255 for row in self.mmio_trace
                                          if row['operation'] == 'write' and row['address'] in UART_TX).decode('latin-1'))
        if self.active:
            result['unfinished_callback'] = {k: v for k, v in self.active.items() if k != 'gd_before'}
        if self.terminal['outcome'] not in CHECKPOINTS:
            result['last_machine'] = self.machine()
            result['last_pcs'] = list(self.recent)
        if detail:
            result.update(instruction_trace=self.instruction_trace, memory_trace=self.mem_trace,
                          mmio_trace=self.mmio_trace, indirect_trace=self.indirect_calls)
        return result

    def _indirect_summary(self):
        calls = Counter((row['site'], row['target'], row.get('observed_next_pc')) for row in self.indirect_calls)
        return [dict(site=site, target=target, observed_next_pc=actual, count=count)
                for (site, target, actual), count in calls.items()]

    def _mmio_summary(self):
        counts = Counter((row['pc'], row['operation'], row['address'], row['width'], row['rule'])
                         for row in self.mmio_trace)
        first_and_last = {}
        for row in self.mmio_trace:
            key = row['pc'], row['operation'], row['address'], row['width'], row['rule']
            first_and_last.setdefault(key, [row, row])[1] = row
        return [dict(count=counts[key], first=first, last=last) for key, (first, last) in first_and_last.items()]

    def _memory_summary(self):
        pools = list(self.regions or [('loaded-uboot', self.loaded[0], self.loaded[2], 512),
                                      ('original-gd', self.gd, self.gd + GD_SIZE, 8)])
        if self.fdt and 'source_interval' in self.fdt:
            start, end = self.fdt['source_interval']
            pools.append(('fdt-source', start, end, 4))
        pools.append(('afi', boot.AFI_VA, boot.AFI_VA + 16, 4))
        result = {}
        region_use = {
            'loaded-uboot': ('loader → U-Boot', 'linked container and media padding', 'through relocation'),
            'original-gd': ('CRT', 'temporary global data', 'until r9 switches'),
            'initial-stack': ('CRT', 'observed stack frame footprint', 'until SP switches'),
            'future-monitor': ('U-Boot', 'relocation destination with BSS extent', 'reserved for later use'),
            'future-heap': ('U-Boot', 'runtime allocator arena', 'reserved for later use'),
            'tlb': ('U-Boot', 'page table arena', 'reserved for later use'),
            'board-data': ('U-Boot', 'board data and DRAM bank', 'through runtime'),
            'replacement-gd': ('U-Boot', 'copied global data', 'through runtime'),
            'future-stack': ('U-Boot', 'stack reservation and alignment gaps', 'through runtime'),
            'fdt-source': ('image or control', 'control tree and padded read span', 'through copy'),
            'fdt-source-beyond-load': ('unknown or control', 'remainder of padded source', 'through copy'),
            'external-fdt-source': ('synthetic control', 'alternate tree storage', 'through copy'),
            'fdt-destination': ('U-Boot', 'copied control tree and padding', 'through runtime'),
            'afi': ('earlier loader', 'application firmware information', 'inherited SRAM'),
        }
        for name, start, end, alignment in pools:
            accesses = [row for row in self.mem_trace if row[3] < end and row[3] + row[4] > start]
            coverage = {op: intersections(start, end, [(addr, addr + width)
                        for _, _, kind, addr, width, _ in accesses if kind == op]) for op in ('read', 'write')}
            owner, purpose, lifetime = region_use[name]
            result[name] = dict(interval=[start, end], size=end - start, alignment=alignment, **coverage,
                                owner=owner, purpose=purpose, lifetime=lifetime,
                                reserved=name in {'future-monitor', 'future-heap', 'tlb', 'board-data',
                                                  'replacement-gd', 'future-stack', 'fdt-destination'},
                                read_sites=sorted({row[1] for row in accesses if row[2] == 'read'}),
                                write_sites=sorted({row[1] for row in accesses if row[2] == 'write'}),
                                state=('written by executed firmware' if coverage['write'] else
                                       'inherited sector data' if name == 'loaded-uboot' else
                                       'inherited loader output' if name == 'afi' else 'no observed startup stores'))
            if name in ('original-gd', 'replacement-gd', 'board-data', 'afi'):
                result[name]['accesses'] = accesses if name != 'original-gd' else [
                    row for row in accesses if row[1] != self.p['crt'] + 0x24]
        return result


class Release(chain.Release):
    # Later experiments substitute compatible subclasses without changing startup.
    execution_type = Execution
    startup_type = Startup

    def __enter__(self):
        super().__enter__()
        try:
            self.f.seek(boot.UBOOT_DISK)
            header = self.f.read(static.HEADER_SIZE)
            size = struct.unpack_from('>I', header, 12)[0]
            if not 0 < size <= 1 << 20:
                raise ValueError('unsupported U-Boot container size')
            self.image = static.image_identity(header, self.f.read(size))
        except BaseException:
            self.f.close()
            raise
        return self

    def execute(self, scenario, *, through=CHECKPOINTS[1], detail=False):
        predecessor = chain.SCENARIO_BY_NAME[scenario.loader]
        execution = self.execution_type(self.disk, self.loader, self.identity, predecessor, False)
        inherited = execution.handoff()
        if inherited is None:
            return None, dict(terminal=execution.graph.terminal, storage=execution.loader.read_log,
                              loader_capacity=execution.loader.flat_limit,
                              predecessor_trace=execution.loader.ordered.summary())
        try:
            startup = self.startup_type(execution, inherited, scenario, self.image)
        except BoundaryError as error:
            return None, dict(terminal=dict(outcome=error.outcome, detail=str(error)))
        return startup.run(through=through, detail=detail), None

    def observe(self, scenario, detail=False, through=CHECKPOINTS[1]):
        startup, failure = self.execute(scenario, through=through, detail=detail)
        if startup is None:
            return dict(scenario=scenario.__dict__, classification=scenario.classification, **failure)
        return startup.evidence(detail)


@contextmanager
def replay_checkpoint(directory, release, scenario, checkpoint, expected_sha256, expected_extended_sha256=None):
    """Return the live machine reached by deterministic replay of the named checkpoint.

    The historical identity covers CPU registers, CP15 MIDR/SCTLR/VBAR, SRAM, sparse DRAM, MMIO backing and
    the main model register files. ``expected_extended_sha256`` optionally also binds the versioned extension
    from ``uboot_relocation.extended_state``: banked registers and SPSRs, more CP15 registers, the
    previously-written MMIO set, GPIO timing, history and sample state, the PMIC transaction log and loader
    bookkeeping. Historical identities are unchanged.
    """
    with Release(directory, release) as firmware:
        startup, failure = firmware.execute(SCENARIOS[scenario], through=checkpoint)
        require(startup is not None and checkpoint in startup.checkpoints, 'invalid-handoff-state',
                f'replay did not reach {checkpoint}: {failure or (startup and startup.terminal)}')
        record = startup.checkpoints[checkpoint]
        require(record['sha256'] == expected_sha256, 'invalid-handoff-state', 'replayed checkpoint identity differs')
        if expected_extended_sha256 is not None:
            from uboot_relocation import extended_state, state_digest
            require(state_digest(extended_state(startup.h)) == expected_extended_sha256, 'invalid-handoff-state',
                    'replayed extended checkpoint state differs')
        yield startup.h, record


def scenario_matrix(release, group):
    names = list(REFERENCES) if group in ('all', 'reference') else []
    if group in ('all', 'controls'):
        if release in EXECUTABLE_RELEASES:
            names.extend(CAPACITIES)
        if release in ('stock-221203', 'koriki-v1.0'):
            names.extend(PADDING)
        if release == 'koriki-v1.0':
            names.extend(name for name in SCENARIOS if name not in (*REFERENCES, *PADDING, *CAPACITIES))
    return names


def compact(result):
    """Keep the causal evidence with repetitive byte accesses collapsed by instruction site."""
    short_cpu = ('pc', 'r0', 'r3', 'r9', 'sp', 'lr', 'cpsr')
    for row in result.get('callbacks', []):
        row.pop('call_cpu')
        for key in ('entry_cpu', 'return_cpu'):
            row[key] = {name: row[key][name] for name in short_cpu}
    for row in result.get('memory', {}).values():
        if 'accesses' in row:
            sites = {}
            for step, pc, operation, address, width, value in row.pop('accesses'):
                site = sites.setdefault((pc, operation), [pc, operation, 0, None, None])
                observed = [step, address, width, value]
                site[2] += 1
                if site[3] is None:
                    site[3] = observed
                site[4] = observed
            row['sites'] = list(sites.values())
    return result


def evidence_bytes(doc):
    return (json.dumps(doc, sort_keys=True, separators=(',', ':'), ensure_ascii=True) + '\n').encode()


def build(directory, group='all'):
    releases = {}
    for name in static.RELEASES:
        with Release(directory, name) as release:
            rows = {}
            for scenario in scenario_matrix(name, group):
                rows[scenario] = compact(release.observe(SCENARIOS[scenario]))
                gc.collect()
            releases[name] = dict(image=release.image, expanded_sha256=release.identity['actual_sha256'],
                                  expanded_size=release.identity['verified_size'], scenarios=rows)
    return dict(format_version=VERSION, corrections=CORRECTIONS, dependencies={name: version(name) for name in ('capstone', 'unicorn')},
                method=METHOD, memory_site_columns=['pc', 'operation', 'count', 'first', 'last'],
                memory_access_columns=['step', 'address', 'width', 'value'],
                inherited_assumptions={
                    label: chain.ASSUMPTIONS[label] for label in ('ROM', 'peripherals', 'DRAM', 'app.bin')},
                limits=['Physical CPU/cache/TLB behavior and electrical UART/timer responses remain unverified.',
                        'Execution stops before the relocation branch. Guard failures are research boundaries.',
                        'A missing AFI is modeled as a readable, empty SRAM record; SRAM remains mapped.'],
                releases=releases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--firmware-dir', type=Path, default=os.getenv('ATM_FIRMWARE_DIR'))
    cmd = parser.add_subparsers(dest='command', required=True)
    cmd.add_parser('list')
    run = cmd.add_parser('run')
    run.add_argument('release', choices=static.RELEASES)
    run.add_argument('scenario', choices=SCENARIOS)
    run.add_argument('--detail', action='store_true')
    run.add_argument('--through', choices=CHECKPOINTS, default=CHECKPOINTS[1])
    suite = cmd.add_parser('suite')
    suite.add_argument('--group', choices=('all', 'reference', 'controls'), default='all')
    generate = cmd.add_parser('evidence')
    generate.add_argument('--output', type=Path, default=EVIDENCE)
    cmd.add_parser('check')
    args = parser.parse_args()
    if args.command == 'list':
        for name, scenario in SCENARIOS.items():
            print(name, scenario.classification)
        return
    if not args.firmware_dir:
        parser.error('set ATM_FIRMWARE_DIR or pass --firmware-dir before the command')
    if args.command == 'run':
        with Release(args.firmware_dir, args.release) as release:
            print(static.serial(release.observe(SCENARIOS[args.scenario], args.detail, args.through)).decode(), end='')
        return
    data = evidence_bytes(build(args.firmware_dir, getattr(args, 'group', 'all')))
    if args.command == 'evidence':
        args.output.write_bytes(data)
    elif args.command == 'check':
        if data != EVIDENCE.read_bytes():
            parser.exit(1, 'U-Boot startup evidence differs\n')
        print('U-Boot startup evidence reproduced byte for byte')
    else:
        print(data.decode(), end='')


if __name__ == '__main__':
    main()
