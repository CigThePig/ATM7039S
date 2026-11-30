"""Genuine, fail-closed continuation policy for a sealed relocation/runtime checkpoint.

After ``Runtime.run()`` or ``uboot_relocation.replay()`` the runtime's own
observation hooks are removed and a seal stops every block. Earlier code
released the seal for any object that *declared* the six capability names.
This module replaces that trust with enforcement:

* ``ContinuationGuard`` installs every enforcing hook itself through
  ``Uc.hook_add`` and keeps the handles it created. A caller's policy cannot
  return or substitute handles; it supplies configuration and, optionally,
  extra observers that are installed through the guard and removed with it.
* Each capability is implemented by a guard method. Before the seal is
  removed, ``probe()`` calls every installed enforcing callback with
  known-violating and known-permitted synthetic arguments in probe mode
  (stops are recorded, the live emulator is not touched, no model state
  changes) and refuses the release unless each callback rejects and admits
  exactly as specified. An override that weakens a check therefore fails the
  release instead of silently running.
* Installation is transactional. The live machine must equal the final
  checkpoint record before installation and again after it; any failure
  deletes every handle the guard created, leaves the seal in place, and
  records ``install-failed``.

Capabilities (``uboot_relocation.CONTINUATION_REQUIREMENTS``):

execution-bounds     block hook: blocks must start and end inside permitted executable ranges; stale execution of
                     the original linked image and blocks crossing a range end stop; optional stop addresses stop
                     before the block executes; a block budget bounds the continuation. A stopped block executes no
                     instruction and is reported as ``rejected_block``, never counted or traced.
memory-read-bounds   read hooks over every gap in the permitted read set (not only the RAM top), plus edge hooks for
                     reads that start inside a permitted range and cross its end. Required because Unicorn 2.1.4
                     does not always call the unmapped handler for unbacked reads once firmware sets SCTLR.M.
memory-write-bounds  write hook over [0, 2**31): stores ending beyond modeled RAM or inside a prohibited range stop,
                     with the committed / partially-committed / not-committed state (Unicorn commits a mapped store
                     before a write hook can stop it).
dma-commit           pending DMA from the live models is validated (destination interval inside RAM and outside every
                     prohibited write range, as for CPU stores) and committed in queue order at the start of the next block, before any instruction of that block executes.
mmio-dispatch        the inherited loader MMIO/unmapped callbacks must still route to this runtime (``h.runtime``);
                     NoC page hooks are re-installed to the runtime's live dispatch; a guard whose state is not
                     ``active`` stops on any callback (no silent routing through an inactive observer).
exception-trap       interrupt hook: any CPU exception stops with CPSR, SPSR, LR and fault-status registers.

Trace continuity: the guard continues the runtime's live trace hash objects
with trace format 2 encodings (blocks ``<II``, CPU stores ``<IBQ``, DMA
``<II`` + SHA-256), and MMIO accesses keep going through the runtime's own
logging. A continuation from checkpoint G that stops at H therefore
reproduces H's cumulative trace digests and machine digest exactly when the
original instructions behave identically; tests use this to compare guarded
continuation with genuine continuous execution.

Enforceable versus trusted: the guard verifies its own callbacks behaviourally
and verifies handle ownership because it created them. It cannot introspect
Unicorn's internal hook table, so hooks registered on ``h.uc`` by code outside
the guard after release are outside its contract (documented, not detected).
"""
from dataclasses import dataclass, field
import hashlib
import struct

from unicorn import UC_HOOK_BLOCK, UC_HOOK_CODE, UC_HOOK_INTR, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UcError

import intervals as iv

U32 = 1 << 32
LOW_WINDOW = 0x80000000          # DRAM window reachable by the global write hook and the flat-mapping callback
PROBE = object()                 # sentinel uc for probe-mode calls


class ContinuationRefused(Exception):
    """Raised when a continuation cannot be installed; the runtime stays sealed."""

    def __init__(self, outcome, message):
        super().__init__(message)
        self.outcome = outcome


@dataclass
class ContinuationPolicy:
    """Configuration of a bounded continuation. Enforcement is always the guard's.

    ``executable``: permitted [start, end) instruction ranges (default: the relocated text).
    ``stop_at``: addresses that end the continuation cleanly before the instruction executes.
    ``budget``: maximum executed blocks in this continuation.
    ``prohibited_writes``: [start, end) ranges inside RAM that must not be stored to.
    ``extra_readable``: additional permitted read ranges outside RAM (MMIO windows are derived from mappings).
    ``observers``: (hook type, callback, begin, end) tuples installed through the guard (research instrumentation).
    ``dma_observers``: callables ``f(target, data, violation)`` told about every pending DMA transfer the guard decides
    on, after the decision and before the commit (``violation`` is None for a committed transfer, else the refusal
    outcome). They observe only: the decision is the guard's, and they cannot commit, alter or suppress a transfer.
    ``read_bounds``: False only for the documented Unicorn investigation; such a guard refuses to release unless
    ``investigation=True`` and never counts as reference evidence.
    """
    executable: tuple = None
    stop_at: tuple = ()
    budget: int = 100_000
    prohibited_writes: tuple = ()
    extra_readable: tuple = ()
    observers: tuple = ()
    dma_observers: tuple = ()
    read_bounds: bool = True
    investigation: bool = False
    provides: tuple = field(default=('execution-bounds', 'memory-read-bounds', 'memory-write-bounds', 'dma-commit',
                                     'mmio-dispatch', 'exception-trap'))
    name: str = 'bounded-continuation'


def _merge(spans):
    out = []
    for lo, hi in sorted(spans):
        if out and lo <= out[-1][1]:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return [tuple(s) for s in out]


def _gaps(spans, lo=0, hi=U32):
    out, cursor = [], lo
    for a, b in spans:
        if a > cursor:
            out.append((cursor, a))
        cursor = max(cursor, b)
    if cursor < hi:
        out.append((cursor, hi))
    return out


class ContinuationGuard:
    """One continuation's enforcing hooks, lifecycle and terminal record (see module docstring)."""

    STATES = ('created', 'installing', 'probing', 'active', 'terminated', 'install-failed', 'removed')

    def __init__(self, runtime, policy):
        self.rt, self.policy = runtime, policy
        self.h, self.uc = runtime.h, runtime.h.uc
        self.state = 'created'
        self.handles = []            # (capability, handle) created by this guard
        self.terminal = None
        self.blocks = self.bytes = 0
        self.probe_log = None
        self.violations = []
        self.dma_commits = 0
        self.start_pc = None
        self.stopped_block = None
        self.skip_stop = self.skip_code = None
        self.coalescing = False
        self.maintenance_stops = 0
        import dram_backing
        self.backing = dram_backing.get(runtime.h.uc)
        self.coalesce_threshold = dram_backing.THRESHOLD
        rt = runtime
        self.capacity = rt.capacity
        text_end = rt.dest + (rt.r['text_end'] - rt.r['linked_base'])
        self.executable = _merge(policy.executable or ((rt.dest, text_end),))
        for lo, hi in self.executable:
            if not (0 <= lo < hi <= U32):
                raise ContinuationRefused('invalid-continuation-policy', f'executable range {lo:#x}-{hi:#x} is malformed')
        self.stale = (rt.st.loaded[0], rt.st.loaded[2])
        self.stop_at = frozenset(policy.stop_at)
        self.prohibited = _merge(policy.prohibited_writes)
        self.readable = None
        self.noc = (rt.noc_page if hasattr(rt, 'noc_page') else 0xb0500000)

    # ------------------------------------------------------------- stops
    def stop(self, outcome, uc=None, **detail):
        """Record the first continuation terminal; later ones go to ``subsequent_stops``. Probe calls only log."""
        if uc is PROBE:
            self.probe_log.append(outcome)
            return
        if self.terminal is None:
            pc = self.h.reg('pc')
            self.terminal = dict(outcome=outcome, pc=pc, linked_pc=self.rt.linked(pc), blocks=self.blocks, **detail)
        else:
            later = self.terminal.setdefault('subsequent_stops', [])
            if len(later) < 4:
                later.append(dict(outcome=outcome, **{k: v for k, v in detail.items() if k != 'detail'}))
        if self.state == 'active':
            self.state = 'terminated'
        self.uc.emu_stop()

    def _inactive(self, uc):
        if uc is PROBE:
            return False
        if self.state != 'active':
            # A stale handle must never let execution continue under an observer that no longer owns the machine.
            self.violations.append(dict(kind='callback-while-' + self.state, pc=self.h.reg('pc')))
            self.uc.emu_stop()
            return True
        return False

    # ------------------------------------------------------------- capability callbacks
    def on_block(self, uc, address, size, user):
        """execution-bounds and dma-commit (pending transfers commit before the block executes)."""
        if self._inactive(uc):
            return
        probe = uc is PROBE
        if not probe:
            if self.h.runtime is not self.rt:
                self.stop('stale-callback-routing', uc, detail='h.runtime no longer routes MMIO to this runtime')
                return
            if self.terminal:
                uc.emu_stop()
                return
            self.stopped_block = None
            backing = self.backing
            if backing is not None and self.coalescing and backing.fresh >= self.coalesce_threshold and \
                    not self.h.reg('cpsr') & 0x20:
                # Same maintenance stop as the reference block hook: stop before this block executes (no side
                # effect yet), let run() coalesce newly mapped DRAM pages, and resume at the same PC. Guest-visible
                # memory, mappings (canonical rows) and every trace are unchanged; only Unicorn's region list shrinks.
                backing.maintenance = True
                self.stopped_block = address
                uc.emu_stop()
                return
            self.commit_dma()
            if self.terminal:
                return
        if address in self.stop_at and not probe and self.skip_stop == address:
            self.skip_stop = None                        # resume(): the boundary instruction now executes once
        elif address in self.stop_at:
            if not probe:
                self.stopped_block = address
                self.terminal = dict(outcome='continuation-boundary', pc=address, linked_pc=self.rt.linked(address),
                                     blocks=self.blocks)
                self.state = 'terminated'
                self.uc.emu_stop()
            else:
                self.probe_log.append('continuation-boundary')
            return
        # Every check runs before the block is accounted: a rejected block is stopped before any of its
        # instructions execute (emu_stop in a block hook), so it is reported as ``rejected_block`` and never enters
        # ``blocks``, ``bytes`` or the cumulative block trace. Those therefore count executed blocks only.
        rejected = dict(rejected_block=dict(address=address, size=size))
        permitted = next(((lo, hi) for lo, hi in self.executable if lo <= address < hi), None)
        if permitted is None:
            if self.stale[0] <= address < self.stale[1]:
                self.stop('stale-linked-execution', uc, address=address, **rejected,
                          detail='execution returned to the original linked image')
            else:
                self.stop('unexpected-execution-target', uc, address=address, **rejected)
            return
        if address + size > permitted[1]:
            self.stop('unexpected-execution-target', uc, address=address, block_size=size, **rejected,
                      detail='basic block crosses the end of a permitted executable range')
            return
        if probe:
            return
        if self.blocks >= self.policy.budget:
            self.stop('continuation-budget', uc, budget=self.policy.budget, **rejected)
            return
        self.blocks += 1
        self.bytes += size
        self.rt.block_trace.update(struct.pack('<II', address, size))

    def on_stop_code(self, uc, address, size, user):
        """Code hook at each stop address: stops before the instruction executes (block hook did not count it)."""
        if self._inactive(uc):
            return
        if address in self.stop_at and self.skip_code == address:
            self.skip_code = None
        elif address in self.stop_at:
            if self.terminal is None:
                self.terminal = dict(outcome='continuation-boundary', pc=address, linked_pc=self.rt.linked(address),
                                     blocks=self.blocks)
                self.state = 'terminated'
            uc.emu_stop()

    def access_state(self, address, size):
        pages = range(address & ~0xfff, address + size, 0x1000)
        mapped = sum(1 for a in pages if a in self.h.dram_pages)
        return 'committed' if mapped == len(pages) else 'not-committed' if not mapped else 'partially-committed'

    def on_write(self, uc, access, address, size, value, user):
        """memory-write-bounds over [0, 2**31)."""
        if self._inactive(uc):
            return
        if address + size > self.capacity:
            self.stop('out-of-bounds-access', uc, address=address, width=size, access='write',
                      access_state='probe' if uc is PROBE else self.access_state(address, size))
            return
        for lo, hi in self.prohibited:
            if address < hi and address + size > lo:
                self.stop('prohibited-write', uc, address=address, width=size, interval=[lo, hi],
                          access_state='probe' if uc is PROBE else self.access_state(address, size))
                return
        if uc is not PROBE:
            self.rt.write_trace.update(struct.pack('<IBQ', address, size, value & 0xffffffffffffffff))

    def on_gap_read(self, uc, access, address, size, value, user):
        """memory-read-bounds: a read starting in a non-permitted gap."""
        if self._inactive(uc):
            return
        self.stop('out-of-bounds-access', uc, address=address, width=size, access='read',
                  sctlr_m=None if uc is PROBE else bool(self._sctlr() & 1))

    def on_edge_read(self, uc, access, address, size, value, user):
        """memory-read-bounds: a read starting inside a permitted range that crosses its end (``user`` = end)."""
        if self._inactive(uc):
            return
        end = user if uc is not PROBE else self._probe_edge
        if address + size > end:
            self.stop('out-of-bounds-access', uc, address=address, width=size, access='read', crossing=end,
                      sctlr_m=None if uc is PROBE else bool(self._sctlr() & 1))

    def on_interrupt(self, uc, number, user):
        """exception-trap."""
        if self._inactive(uc):
            return
        detail = dict(number=number)
        if uc is not PROBE:
            from uboot_relocation import cp15
            regs = cp15(self.h)
            detail.update(cpsr=self.h.reg('cpsr'), spsr=self.h.reg('spsr'), lr=self.h.reg('lr'),
                          dfsr=regs['dfsr'], dfar=regs['dfar'], ifsr=regs['ifsr'], ifar=regs['ifar'])
        self.stop('unexpected-cpu-exception', uc, **detail)

    def on_noc_read(self, uc, access, address, size, value, user):
        if self._inactive(uc):
            return
        self.rt.mmio_read(address, size)

    def on_noc_write(self, uc, access, address, size, value, user):
        if self._inactive(uc):
            return
        self.rt.mmio_write(uc, access, address, size, value, user)

    def dma_violation(self, target, data):
        """None if the transfer may be committed, else the outcome: DMA obeys the same bounds as CPU stores
        (modeled RAM and every prohibited write range)."""
        if not isinstance(data, (bytes, bytearray)) or not data or not iv.covers(0, self.capacity, target, len(data)):
            return 'dma-out-of-bounds'
        for lo, hi in self.prohibited:
            if target < hi and target + len(data) > lo:
                return 'dma-prohibited-write'
        return None

    def dma_valid(self, target, data):
        return self.dma_violation(target, data) is None

    def commit_dma(self, probe_queue=None):
        """dma-commit: validate every pending transfer, then commit in order; an invalid one stops uncommitted."""
        queue = self.rt.pending_dma if probe_queue is None else probe_queue
        while queue:
            target, data = queue[0]
            violation = self.dma_violation(target, data)
            if probe_queue is None and self.state == 'active':
                for observe in self.policy.dma_observers:
                    observe(target, bytes(data), violation)
            if violation is not None:
                if probe_queue is not None:
                    self.probe_log.append(violation)
                    return
                detail = ('pending DMA destination leaves modeled RAM' if violation == 'dma-out-of-bounds' else
                          'pending DMA destination overlaps a prohibited write range')
                self.stop(violation, destination=target, length=len(data), access_state='not-committed',
                          detail=detail + '; the transfer is not written')
                return
            queue.pop(0)
            if probe_queue is not None:
                self.probe_log.append(('dma-commit', target))
                continue
            self.h._map_flat(target, len(data))
            self.uc.mem_write(target, bytes(data))
            self.rt.dma_trace.update(struct.pack('<II', target, len(data)) + hashlib.sha256(data).digest())
            self.dma_commits += 1

    def run(self, count=0):
        """Execute under the guard until it stops. Emulator errors after a recorded stop are the expected effect of
        refusing an access (the unmapped callback returns False); without one they become ``emulator-fault``."""
        from unified_loader import BoundaryError
        if self.state != 'active':
            raise ContinuationRefused('continuation-not-active', f'guard state is {self.state}')
        self.coalescing = not count                        # a counted run cannot be split by maintenance stops
        while True:
            if self.backing is not None:
                self.backing.maintenance = False
            try:
                self.uc.emu_start(self.h.reg('pc'), 0xffffffff, count=count)
            except BoundaryError as error:
                self.stop(error.outcome, detail=str(error))
            except UcError as error:
                if self.terminal is None:
                    self.stop('emulator-fault', detail=str(error))
            except Exception as error:   # a defect inside a callback: record it, never mask a firmware stop
                self.stop('harness-internal-error', error_type=type(error).__name__, detail=str(error))
            if self.backing is not None and self.backing.maintenance and self.terminal is None and \
                    self.state == 'active' and self.coalescing:
                self.backing.coalesce()
                self.maintenance_stops += 1
                continue
            break
        if self.terminal is None and self.state == 'active':
            self.stop('unexpected-execution-stop', detail='emulation returned without a recorded stop')
        return self.terminal

    def resume(self):
        """Continue after a clean ``continuation-boundary`` stop (Part 4 call harness). Every enforcing hook stays
        installed; the block budget keeps accumulating. Refused after any other terminal, so a bounds violation, an
        exception or a budget stop can never be resumed past."""
        if self.state != 'terminated' or (self.terminal or {}).get('outcome') != 'continuation-boundary' or \
                self.terminal.get('subsequent_stops'):
            raise ContinuationRefused('continuation-not-resumable',
                                      f'guard state {self.state}, terminal {(self.terminal or {}).get("outcome")}')
        self.boundaries = getattr(self, 'boundaries', []) + [self.terminal]
        pc = self.h.reg('pc')
        if pc == self.terminal['pc']:
            self.skip_stop = self.skip_code = pc          # continue past the boundary it stopped at
        self.terminal = None
        self.state = 'active'
        return self

    def _sctlr(self):
        try:
            return self.uc.cpr_read(15, 0, 1, 0, 0, 0, 0)
        except UcError:
            return 0

    # ------------------------------------------------------------- installation
    def _readable(self):
        """Permitted read set: modeled RAM, every mapped region above the DRAM window, and declared extras."""
        spans = [(0, self.capacity)]
        for begin, end, _ in self.uc.mem_regions():
            if begin >= LOW_WINDOW:
                spans.append((begin, end + 1))
        spans.extend(self.policy.extra_readable)
        return _merge(spans)

    def _add(self, capability, htype, callback, begin=1, end=0, user=None):
        handle = self.uc.hook_add(htype, callback, user_data=user, begin=begin, end=end)
        self.handles.append((capability, handle))
        return handle

    def install(self):
        rt, h = self.rt, self.h
        self.state = 'installing'
        if not self.policy.read_bounds and not self.policy.investigation:
            raise ContinuationRefused('incomplete-continuation-policy',
                                      'read bounds may be disabled only for a declared investigation')
        if h.runtime is not rt:
            raise ContinuationRefused('stale-callback-routing', 'loader callbacks do not route to this runtime')
        from uboot_relocation import RuntimeLoader
        if not isinstance(h, RuntimeLoader):
            raise ContinuationRefused('stale-callback-routing', 'the live loader is not a RuntimeLoader')
        for name in ('_unmapped', '_mmio_read', '_mmio_write'):
            if getattr(type(h), name) is not getattr(RuntimeLoader, name) or name in vars(h):
                raise ContinuationRefused('stale-callback-routing', f'loader callback {name} was replaced')
        inherited = {n for n, _, _ in h.inherited_hooks if n not in set(rt.removed_hooks)}
        missing = {'_unmapped', '_mmio_read', '_mmio_write'} - inherited
        if missing:
            raise ContinuationRefused('stale-callback-routing', f'inherited dispatch hooks missing: {sorted(missing)}')
        self._add('execution-bounds+dma-commit', UC_HOOK_BLOCK, self.on_block)
        for address in sorted(self.stop_at):
            self._add('execution-bounds', UC_HOOK_CODE, self.on_stop_code, begin=address, end=address)
        self._add('memory-write-bounds', UC_HOOK_MEM_WRITE, self.on_write, begin=0, end=LOW_WINDOW - 1)
        self.readable = self._readable()
        if self.policy.read_bounds:
            for lo, hi in _gaps(self.readable):
                self._add('memory-read-bounds', UC_HOOK_MEM_READ, self.on_gap_read, begin=lo, end=hi - 1)
            for lo, hi in self.readable:
                if hi < U32:
                    self._add('memory-read-bounds', UC_HOOK_MEM_READ, self.on_edge_read, begin=max(lo, hi - 64),
                              end=hi - 1, user=hi)
        self._add('exception-trap', UC_HOOK_INTR, self.on_interrupt)
        self._add('mmio-dispatch', UC_HOOK_MEM_READ, self.on_noc_read, begin=self.noc, end=self.noc + 0xfff)
        self._add('mmio-dispatch', UC_HOOK_MEM_WRITE, self.on_noc_write, begin=self.noc, end=self.noc + 0xfff)
        for htype, callback, begin, end in self.policy.observers:
            self._add('observer', htype, self._observer(callback, block=htype == UC_HOOK_BLOCK), begin=begin, end=end)

    def _observer(self, callback, block=False):
        if block:
            def wrapped(uc, address, size, user):
                # A block the guard stopped before execution (maintenance or boundary) is not shown to observers.
                if self.state != 'active' or self.stopped_block == address:
                    return None
                return callback(uc, address, size, user)
            return wrapped

        def wrapped(uc, *args):
            if self.state != 'active':
                return None
            return callback(uc, *args)
        return wrapped

    def probe(self):
        """Behavioural self-test of every enforcing callback. Returns the list of failed expectations."""
        self.state = 'probing'
        failed = []
        cap = self.capacity
        lo_x, hi_x = self.executable[0]

        def expect(label, call, violation):
            self.probe_log = []
            call()
            got = bool(self.probe_log) and self.probe_log[0] not in ('continuation-boundary',) and \
                not (isinstance(self.probe_log[0], tuple))
            if got != violation:
                failed.append(label)
        inside = next(a for a in range(lo_x, hi_x, 4) if a not in self.stop_at)
        expect('execution inside permitted range', lambda: self.on_block(PROBE, inside, 4, None), False)
        expect('execution outside permitted ranges', lambda: self.on_block(PROBE, self._outside_exec(), 4, None), True)
        expect('block crossing a range end', lambda: self.on_block(PROBE, hi_x - 4, 8, None), True)
        expect('stale linked execution', lambda: self.on_block(PROBE, self.stale[0], 4, None), True)
        expect('write inside RAM', lambda: self.on_write(PROBE, 0, self._inside_write(), 4, 0, None), False)
        expect('write beyond RAM', lambda: self.on_write(PROBE, 0, cap, 4, 0, None), True)
        expect('write crossing the RAM top', lambda: self.on_write(PROBE, 0, cap - 2, 4, 0, None), True)
        for lo, hi in self.prohibited:
            expect('write into a prohibited range', lambda lo=lo: self.on_write(PROBE, 0, lo, 4, 0, None), True)
        if self.policy.read_bounds:
            gaps = _gaps(self.readable)
            if not any(lo <= cap < hi for lo, hi in gaps):
                failed.append('read gaps do not include the RAM top')
            if any(lo < LOW_WINDOW and hi > cap for lo, hi in self.readable if lo >= cap):
                failed.append('a permitted read range lies between the RAM top and the DRAM window end')
            expect('read in a gap', lambda: self.on_gap_read(PROBE, 0, cap, 4, 0, None), True)
            self._probe_edge = cap
            expect('read crossing the RAM top', lambda: self.on_edge_read(PROBE, 0, cap - 4, 8, 0, None), True)
            expect('read ending at the RAM top', lambda: self.on_edge_read(PROBE, 0, cap - 4, 4, 0, None), False)
        expect('CPU exception', lambda: self.on_interrupt(PROBE, 4, None), True)
        expect('DMA beyond RAM', lambda: self.commit_dma([(cap - 0x100, b'\0' * 0x200)]), True)
        for lo, hi in self.prohibited:
            expect('DMA into a prohibited range', lambda lo=lo: self.commit_dma([(max(0, lo - 8), b'\0' * 16)]), True)
        self.probe_log = []
        self.commit_dma([(0x1000, b'a'), (0x2000, b'b')])
        if self.probe_log != [('dma-commit', 0x1000), ('dma-commit', 0x2000)]:
            failed.append('DMA commit order')
        handles = [h for _, h in self.handles]
        if len(set(handles)) != len(handles) or not all(isinstance(h, int) and h for h in handles):
            failed.append('hook handles are not distinct Unicorn handles created by the guard')
        caps = {c for c, _ in self.handles}
        for need in ('execution-bounds+dma-commit', 'memory-write-bounds', 'exception-trap', 'mmio-dispatch') + \
                (('memory-read-bounds',) if self.policy.read_bounds else ()):
            if need not in caps:
                failed.append(f'no installed hook for {need}')
        self.probe_log = None
        return failed

    def _outside_exec(self):
        for lo, hi in _gaps(self.executable):
            if not (self.stale[0] <= lo < self.stale[1]) and lo not in self.stop_at:
                return lo
        raise ContinuationRefused('invalid-continuation-policy', 'executable ranges cover the address space')

    def _inside_write(self):
        for lo, hi in _gaps(self.prohibited, 0, self.capacity):
            if hi - lo >= 4:
                return lo
        raise ContinuationRefused('invalid-continuation-policy', 'prohibited ranges cover modeled RAM')

    def remove(self):
        for _, handle in self.handles:
            try:
                self.uc.hook_del(handle)
            except UcError:
                pass
        self.handles = []
        if self.state not in ('install-failed',):
            self.state = 'removed'

    def summary(self):
        return dict(policy=self.policy.name, state=self.state, terminal=self.terminal, blocks=self.blocks,
                    executed_bytes=self.bytes, dma_commits=self.dma_commits, violations=self.violations[:8],
                    violation_count=len(self.violations),     # complete count; the list is an excerpt
                    hooks=sorted({c for c, _ in self.handles}), read_bounds=self.policy.read_bounds,
                    investigation=self.policy.investigation, start_pc=self.start_pc,
                    resumed_boundaries=len(getattr(self, 'boundaries', [])), maintenance_stops=self.maintenance_stops)
