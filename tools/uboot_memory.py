#!/usr/bin/env python3
"""Part 4 runtime memory experiments: allocator lifetimes H->I, allocator state at I, display memory, stress calls.

Every firmware experiment here starts from a *verified* replay (``uboot_relocation.replay``) and executes original
instructions under a ``ContinuationGuard`` (``release_for_continuation``). Research observers are installed only
through ``ContinuationPolicy.observers`` and ``dma_observers``; the guard keeps every bound. Experiments are
classified:

``reference-observation``  H -> I continuation of a reference scenario with observers attached. Its end state is
                           compared with the committed checkpoint I (machine and all four trace digests): equality
                           shows the observers did not perturb execution and that the observed history is the
                           history of the committed run.
``synthetic-stress``       original allocator functions called from a process branch of the verified checkpoint I
                           through the documented call harness (``call``). Arguments, LR and PC are injected and
                           recorded. Never ordinary boot behaviour.
``synthetic-sensitivity``  a reference scenario under a declared hypothesis override (HDMI hot-plug present).
"""
import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import struct
import sys

from unicorn import UC_HOOK_BLOCK, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE

import continuation_policy as cpolicy
import uboot_allocator as alloc
import uboot_relocation as reloc
import uboot_startup as startup

ROOT = reloc.static.ROOT
FORMAT = 1
H, I = 'board-init-r-entry', 'command-loop-entry'
TRACE_KEYS = ('machine_sha256', 'block_trace_sha256', 'cpu_write_trace_sha256', 'dma_write_trace_sha256',
              'mmio_trace_sha256', 'blocks', 'executed_bytes')
REFERENCES = [(release, medium) for release in reloc.static.RELEASES for medium in reloc.REFERENCES]
_COMMITTED = {}


def committed():
    if 'doc' not in _COMMITTED:
        _COMMITTED['doc'] = json.loads(reloc.EVIDENCE.read_bytes())
    return _COMMITTED['doc']


def committed_record(release, scenario, checkpoint):
    return committed()['releases'][release]['scenarios'][scenario]['checkpoints'][checkpoint]


def h32(v):
    return v % (1 << 32)


# ------------------------------------------------------------------------------------------------- observers
class StackObserver:
    """SVC stack pointer per runtime slot and CPU stores inside a window below the initial SP."""

    def __init__(self, rt, observer, window=0x100000):
        self.rt, self.obs = rt, observer
        self.top = rt.h.reg('sp')
        self.window = (self.top - window, self.top)
        self.low = Counter()
        self.low_pc = {}
        self.coverage = []
        self.store_count = 0
        self.deepest = (self.top, None, None)

    def on_block(self, uc, address, size, user):
        sp = self.rt.h.reg('sp')
        if sp < self.deepest[0] and (self.rt.h.reg('cpsr') & 0x1f) == 0x13:
            self.deepest = (sp, self.rt.linked(address), self.obs.slot)

    def on_write(self, uc, access, address, size, value, user):
        self.store_count += 1
        cov = self.coverage
        if cov and cov[-1][0] <= address + size and address <= cov[-1][1]:
            cov[-1][0], cov[-1][1] = min(cov[-1][0], address), max(cov[-1][1], address + size)
        else:
            cov.append([address, address + size])
        slot = self.obs.slot
        if slot not in self.low_pc or address < self.low_pc[slot][0]:
            self.low_pc[slot] = (address, self.rt.linked(self.rt.h.reg('pc')))

    def summary(self):
        merged = _merge(self.coverage)
        return dict(initial_sp=self.top, window=list(self.window), deepest_sp=self.deepest[0],
                    deepest_sp_linked_pc=self.deepest[1], deepest_sp_slot=self.deepest[2],
                    stores=self.store_count, written=merged[:16], written_omitted=max(0, len(merged) - 16),
                    written_span=[merged[0][0], merged[-1][1]] if merged else None,
                    written_bytes=sum(b - a for a, b in merged),
                    lowest_store_per_slot={str(k): dict(address=v[0], linked_pc=v[1]) for k, v in sorted(
                        self.low_pc.items(), key=lambda kv: (kv[0] is None, kv[0] or 0))})


class ImageReads:
    """Reads of the original linked image after relocation: who reads which bytes, and when (slot)."""

    def __init__(self, rt, observer):
        self.rt, self.obs = rt, observer
        self.sites = Counter()
        self.coverage = []
        self.slots = Counter()
        self.last = None

    def on_read(self, uc, access, address, size, value, user):
        pc = self.rt.linked(self.rt.h.reg('pc'))
        self.sites[(pc, self.obs.slot)] += 1
        self.slots[self.obs.slot] += 1
        cov = self.coverage
        if cov and cov[-1][1] >= address and cov[-1][0] <= address + size:
            cov[-1][0], cov[-1][1] = min(cov[-1][0], address), max(cov[-1][1], address + size)
        else:
            cov.append([address, address + size])
        self.last = (self.obs.slot, pc)

    def summary(self):
        return dict(reads=sum(self.slots.values()), per_slot={str(k): v for k, v in sorted(
                        self.slots.items(), key=lambda kv: (kv[0] is None, kv[0] or 0))},
                    sites=[dict(linked_pc=pc, slot=slot, reads=n) for (pc, slot), n in sorted(
                        self.sites.items(), key=lambda kv: (-kv[1], kv[0][0]))[:16]],
                    sites_omitted=max(0, len(self.sites) - 16),
                    read_intervals=_merge(self.coverage), last_reader=self.last)     # complete: consumed by ownership_map


class DmaLog:
    def __init__(self, rt, observer):
        self.rt, self.obs = rt, observer
        self.rows = []

    def __call__(self, target, data, violation):
        self.rows.append(dict(order=len(self.rows), destination=target, length=len(data), end=target + len(data),
                              slot=self.obs.slot, region=self.rt.region(target),
                              sha256=hashlib.sha256(data).hexdigest(), violation=violation,
                              outstanding_allocator_call=self.obs.stack[-1]['operation'] if self.obs.stack else None,
                              after_event=self.obs.sequence - 1, clock=self.obs.clock, sp=self.rt.h.reg('sp'),
                              # Classified at commit time against the live object table: the transfer happens
                              # after every allocator event with a smaller clock and before the next one.
                              destination_object=self._object(target, target + len(data))))

    def _object(self, lo, hi):
        for o in self.obs.lifetimes.live.values():
            if o['pointer'] <= lo and hi <= o['pointer'] + o['size']:
                return o['id']
        return None


def _merge(spans):
    out = []
    for lo, hi in sorted(spans):
        if out and lo <= out[-1][1]:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return out


class FastArenaWrites(alloc.ArenaWrites):
    """``ArenaWrites`` with the break cached per allocator operation (the break changes only inside sbrk)."""

    def __init__(self, observer, brk_address):
        super().__init__(observer, brk_address)
        self._brk_seq = None
        self._brk_value = None

    def _brk(self):
        if self._brk_seq != self.obs.sequence or self.obs.stack:
            self._brk_value = super()._brk()
            self._brk_seq = self.obs.sequence
        return self._brk_value


# ------------------------------------------------------------------------------------------------- display memory
def display_sites(ub):
    """Static anchors of the display-memory calculations (structure-located, cross-checked by execution).

    ``fb_heap_size``: the function that reads the DMM register word at +0x28 of the 0xb0290000 literal, extracts
    bits 8..10 (``ubfx r3, r3, #8, #3``), forms ``(index + 1) << 28`` and selects /reserved/normal above 512 MiB,
    else /reserved/tiny, returning ``fdt fb_heap_size << 20``. ``reserved_size``: ``fb_heap_size + kinfo_heap_size``
    from the node chosen by ``gd->ram_size`` (GD+0x34). ``kinfo_init``: stores ``gd->ram_size - reserved_size`` to
    the kinfo global and prints it."""
    import boot_chain as boot
    fb = [f for f in boot.functions_using(ub, 'fb_heap_size')
          if any(i.mnemonic == 'ubfx' and i.op_str == 'r3, r3, #8, #3' for i in boot.disasm(ub, f, 12))]
    kinfo = boot.functions_using(ub, 'set kinfo addr = %p\n')
    if len(fb) != 1 or len(kinfo) != 1:
        raise ValueError('display memory functions not uniquely identified')
    kinfo, = kinfo
    calls = boot.call_log(ub, kinfo, boot.function_end(ub, kinfo))
    reserved = calls[0]['target']
    store = [i for i in boot.disasm(ub, kinfo, 12) if i.mnemonic == 'str' and i.op_str.startswith('r2, [r3]')]
    lit = None
    for i in boot.disasm(ub, kinfo, 12):
        if i.mnemonic == 'ldr' and i.op_str.startswith('r3, [pc, #'):
            lit = ub.word(i.address + 8 + int(i.op_str.split('#')[1].rstrip(']'), 0))
    return dict(fb_heap_size=fb[0], reserved_size=reserved, kinfo_init=kinfo, kinfo_global=lit,
                kinfo_store_found=bool(store))


class DisplayObserver:
    """Returns of the display-size functions, the kinfo global, and large memset/memcpy calls into RAM made
    outside allocator calls (the framebuffer clear passes its exact base and size to memset)."""

    def __init__(self, rt, observer, sites, helpers):
        self.rt, self.obs = rt, observer
        self.sites = sites
        self.entries = {rt.rt(sites['fb_heap_size']): 'fb_heap_size', rt.rt(sites['reserved_size']): 'reserved_size',
                        rt.rt(sites['kinfo_init']): 'kinfo_init'}
        self.helpers = {rt.rt(helpers['memset']): 'memset', rt.rt(helpers['memcpy']): 'memcpy'}
        self.pending = {}
        self.calls = []
        self.bulk = []

    def hooks(self):
        from unicorn import UC_HOOK_CODE
        return [(UC_HOOK_CODE, self.on_entry, a, a) for a in sorted(self.entries)] + \
               [(UC_HOOK_CODE, self.on_helper, a, a) for a in sorted(self.helpers)] + \
               [(UC_HOOK_BLOCK, self.on_block, 1, 0)]

    def on_entry(self, uc, address, size, user):
        h = self.rt.h
        self.pending[(h.reg('lr'), h.reg('sp'))] = dict(function=self.entries[address], slot=self.obs.slot,
                                                         caller=self.rt.linked(h.reg('lr') - 4))

    def on_block(self, uc, address, size, user):
        if self.pending:
            row = self.pending.pop((address, self.rt.h.reg('sp')), None)
            if row is not None:
                row['result'] = self.rt.h.reg('r0')
                if row['function'] == 'kinfo_init':
                    row['kinfo'] = struct.unpack('<I', bytes(uc.mem_read(self.rt.rt(self.sites['kinfo_global']), 4)))[0]
                self.calls.append(row)

    def on_helper(self, uc, address, size, user):
        h = self.rt.h
        dst, length = h.reg('r0'), h.reg('r2')
        if self.obs.stack or length < 0x1000:
            return
        row = dict(helper=self.helpers[address], destination=dst, length=length, end=dst + length,
                   caller=self.rt.linked(h.reg('lr') - 4), slot=self.obs.slot, region=self.rt.region(dst))
        if self.helpers[address] == 'memset':
            row['value'] = h.reg('r1') & 0xff
        else:
            row['source'] = h.reg('r1')
        if len(self.bulk) < 256:
            self.bulk.append(row)


# ------------------------------------------------------------------------------------------------- allocator state
def allocator_layout(rt):
    disc = alloc.discover(rt.ub, rt.allocator)
    g = {name: rt.rt(row['linked']) for name, row in disc['globals'].items()}
    return disc, g


def read_allocator(rt, g, *, max_chunks=200_000):
    uc = rt.h.uc

    def read(address, n):
        if not (0 <= address and address + n <= rt.capacity):
            raise reloc.BoundaryError('out-of-bounds-access', f'allocator view read {address:#x}+{n} outside RAM')
        return bytes(uc.mem_read(address, n))
    values = {name: struct.unpack('<I', read(a, 4))[0] for name, a in g.items() if name != 'av_'}
    arena = alloc.Arena(read, g['av_'], values)
    state, findings = alloc.verify(arena, max_chunks=max_chunks)
    return values, state, findings


def compact_state(state):
    chunks = state['chunks']
    rows = [[c['address'], c['size'], int(bool(c.get('inuse')))] for c in chunks]
    return dict(summary=state.get('summary'), binblocks=state.get('binblocks'),
                bins={str(k): v for k, v in sorted(state['bins'].items())},
                chunk_table_sha256=hashlib.sha256(json.dumps(rows).encode()).hexdigest(),
                free_chunks=[r[:2] for r in rows if not r[2]],
                largest_in_use=sorted((r[:2] for r in rows if r[2]), key=lambda r: -r[1])[:12],
                top_chunk=state.get('top_chunk'))


# ------------------------------------------------------------------------------------------------- H -> I run
SENSITIVITY = {'hdmi-hotplug-present': {0xb02c0054: 1 << 29}}     # hypothesis_audit.SENSITIVITY, HDMI_CR bit 29


def lifetime_run(directory, release, scenario, *, checkpoint_from=H, sensitivity=None):
    """Reference observation: verified replay of H, guarded original execution to I with allocator, arena-write,
    stack, original-image and DMA observers; compares the end state with the committed I record (or, for a scenario
    whose committed run ends before I, with its committed terminal).

    ``sensitivity`` names a declared hypothesis override (``SENSITIVITY``) applied after the verified replay of H,
    so H itself is the committed reference state; the run is then a synthetic sensitivity experiment and is not
    compared with the reference I."""
    start = committed_record(release, scenario, checkpoint_from)
    run = committed()['releases'][release]['scenarios'][scenario]
    end = run['checkpoints'].get(I)
    overrides = SENSITIVITY[sensitivity] if sensitivity else {}
    with reloc.replay(directory, release, scenario, checkpoint_from, start['sha256']) as (rt, record), \
            _overrides(overrides):
        disc, g = allocator_layout(rt)
        arena = (rt.prediction['heap'], rt.dest)
        r = rt.r
        dispatcher = rt.rt(r['dispatcher'])
        obs = alloc.Observer(rt, disc['functions'], arena=arena, slot_sites=(dispatcher + 0x20, dispatcher + 0x24))
        obs.slot_count = len(rt.slots)
        writes = FastArenaWrites(obs, g['mem_malloc_brk'])
        stack = StackObserver(rt, obs)
        image = ImageReads(rt, obs)
        dma = DmaLog(rt, obs)
        display = DisplayObserver(rt, obs, display_sites(rt.ub), disc['helpers'])
        lo, hi = rt.st.loaded[0], rt.st.loaded[2]
        observers = tuple(obs.hooks()) + tuple(display.hooks()) + (
            (UC_HOOK_MEM_WRITE, writes.on_write, arena[0], arena[1] - 1),
            (UC_HOOK_BLOCK, stack.on_block, 1, 0),
            (UC_HOOK_MEM_WRITE, stack.on_write, stack.window[0], stack.window[1] - 1),
            (UC_HOOK_MEM_READ, image.on_read, lo, hi - 1))
        budget = (end['blocks'] - start['blocks'] + 16) if end and not overrides else 40_000_000
        policy = cpolicy.ContinuationPolicy(stop_at=(rt._checkpoint_pc(I),), budget=budget, observers=observers,
                                            dma_observers=(dma,), name='part4-allocator-lifetimes')
        before = dict(blocks=rt.blocks, bytes=rt.bytes)
        guard = rt.release_for_continuation(policy)
        terminal = guard.run()
        identity = dict(machine_sha256=reloc.sd2.digest(rt.st.machine()),
                        block_trace_sha256=rt.block_trace.hexdigest(), cpu_write_trace_sha256=rt.write_trace.hexdigest(),
                        dma_write_trace_sha256=rt.dma_trace.hexdigest(), mmio_trace_sha256=rt.mmio_trace.hexdigest(),
                        blocks=before['blocks'] + guard.blocks, executed_bytes=before['bytes'] + guard.bytes)
        if end and not overrides:
            expected = {k: end[k] for k in TRACE_KEYS}
            matches = {k: identity[k] == expected[k] for k in TRACE_KEYS}
            reproduced = all(matches.values()) and terminal['outcome'] == 'continuation-boundary'
        elif not overrides:
            # The committed run stops before I; compare where it stopped.
            committed_terminal = run['terminal']
            matches = dict(outcome=terminal['outcome'] == committed_terminal['outcome'],
                           pc=terminal['pc'] == committed_terminal['pc'],
                           blocks=identity['blocks'] == committed_terminal['blocks'])
            reproduced = all(matches.values())
        else:
            matches, reproduced = None, None
        values, state, findings = read_allocator(rt, g)
        recon = alloc.reconcile(state, obs.lifetimes)
        retained = retained_pointers(rt, obs.lifetimes) if terminal['outcome'] == 'continuation-boundary' else None
        banked = reloc.banked_registers(rt.h)
        summary = rt.end_continuation()
        return dict(
            release=release, scenario=scenario,
            classification='synthetic-sensitivity' if overrides else 'reference-observation',
            sensitivity=dict(name=sensitivity, overrides={hex(k): v for k, v in overrides.items()},
                             applied='after the verified replay of H, before the first continued block')
            if overrides else None,
            start_checkpoint=dict(name=checkpoint_from, sha256=start['sha256']),
            end_checkpoint=dict(name=I if end else 'committed-terminal', sha256=end['sha256'] if end else None,
                                digests_match=matches, reproduced=reproduced),
            end_identity=identity, hypothesis_uses={hex(k): sorted(v) for k, v in rt.hypothesis_uses.items()
                                                    if k in overrides} if overrides else None,
            terminal={k: v for k, v in terminal.items() if k != 'subsequent_stops'},
            guard=dict(policy=summary['policy'], dma_commits=summary['dma_commits'], violations=summary['violations'],
                       violation_count=summary.get('violation_count')),
            layout=layout_rows(rt, disc, g), globals_at_I=values,
            operations=obs.summary(), events=[event_row(e) for e in obs.events],
            objects=[object_row(o) for o in obs.lifetimes.objects],
            live_at_I=sorted(obs.lifetimes.live), state_at_I=compact_state(state),
            integrity=dict(findings=findings, reconciliation=recon),
            display=dict(sites={k: v for k, v in display.sites.items()}, calls=display.calls, bulk=display.bulk),
            retained_original_image=retained, banked_at_end={m: dict(sp=v['sp'], lr=v['lr']) for m, v in banked.items()},
            arena_writes=writes.summary(), stack=stack.summary(), original_image=image.summary(), dma=dma.rows,
            regions=[[n, a, b] for n, a, b in rt.regions], capacity=rt.capacity,
            prediction={k: v for k, v in rt.prediction.items() if isinstance(v, int)})


# ------------------------------------------------------------------------------------------------- call harness
CALLEE_SAVED = ('r4', 'r5', 'r6', 'r7', 'r8', 'r9', 'r10', 'r11', 'sp')


class Harness:
    """Call original firmware functions from a sealed checkpoint under one guard (synthetic experiments only).

    Calling convention (AAPCS, A32): r0-r3 carry the arguments, LR is set to the checkpoint PC (the ``main_loop``
    entry at I), which is the guard's stop address and is therefore never executed; PC is set to the function. SP,
    r9 (GD) and every other register are the checkpoint's own, so the call runs on the live SVC stack with the live
    global data. SP at I is 8-byte aligned (checked). After each return the guard has stopped cleanly at LR, and the
    callee-saved registers and SP are compared with their values before the call. Every injected register is
    recorded in ``injections``. Between calls the same guard is resumed (``ContinuationGuard.resume``), which is
    allowed only after a clean boundary."""

    def __init__(self, rt, *, observers=(), prohibited=(), budget=60_000_000, name='part4-call-harness'):
        self.rt, self.h = rt, rt.h
        self.ret = self.h.reg('pc')
        if self.h.reg('sp') % 8:
            raise reloc.BoundaryError('invalid-call-harness', 'SP at the checkpoint is not 8-byte aligned')
        policy = cpolicy.ContinuationPolicy(stop_at=(self.ret,), budget=budget, observers=tuple(observers),
                                            prohibited_writes=tuple(prohibited), name=name)
        self.guard = rt.release_for_continuation(policy)
        self.calls, self.injections = [], []

    def call(self, name, address, *args):
        h = self.h
        if len(args) > 4:
            raise ValueError('register arguments only')
        saved = {r: h.reg(r) for r in CALLEE_SAVED}
        injected = dict(function=name, pc=address, lr=self.ret, **{f'r{i}': a for i, a in enumerate(args)})
        for i, a in enumerate(args):
            h.setreg(f'r{i}', a % (1 << 32))
        h.setreg('lr', self.ret)
        h.setreg('pc', address)
        self.injections.append(injected)
        if self.calls:
            self.guard.resume()
        start = self.guard.blocks
        terminal = self.guard.run()
        clean = terminal['outcome'] == 'continuation-boundary' and terminal['pc'] == self.ret
        row = dict(function=name, arguments=list(args), outcome=terminal['outcome'], blocks=self.guard.blocks - start)
        if clean:
            row['result'] = h.reg('r0')
            row['abi_preserved'] = all(h.reg(r) == v for r, v in saved.items())
        else:
            row['terminal'] = {k: v for k, v in terminal.items() if k != 'subsequent_stops'}
        self.calls.append(row)
        return row

    def finish(self):
        return self.rt.end_continuation()


class RangeWrites:
    """CPU stores into named ranges during a synthetic experiment, attributed to the allocator function active at
    the store (or to the calling harness level)."""

    def __init__(self, rt, ranges, functions):
        self.rt, self.ranges = rt, ranges
        self.functions = sorted((rt.rt(f['linked']), rt.rt(f['code_end']), n) for n, f in functions.items())
        self.rows = {}

    def hooks(self):
        lo = min(a for a, _ in self.ranges.values())
        hi = max(b for _, b in self.ranges.values())
        return [(UC_HOOK_MEM_WRITE, self.on_write, lo, hi - 1)]

    def on_write(self, uc, access, address, size, value, user):
        for name, (lo, hi) in self.ranges.items():
            if address < hi and address + size > lo:
                pc = self.rt.h.reg('pc')
                row = self.rows.setdefault(name, dict(stores=0, spans=[], sites=Counter()))
                row['stores'] += 1
                sp = row['spans']
                if sp and sp[-1][1] >= address and sp[-1][0] <= address + size:
                    sp[-1] = [min(sp[-1][0], address), max(sp[-1][1], address + size)]
                else:
                    sp.append([address, address + size])
                row['sites'][self.rt.linked(pc)] += 1

    def summary(self):
        return {name: dict(stores=r['stores'], spans=_merge(r['spans'])[:8],
                           bytes=sum(b - a for a, b in _merge(r['spans'])), sites=dict(r['sites'].most_common(6)))
                for name, r in sorted(self.rows.items())}


def _digest(rt, lo, hi):
    data = bytes(rt.h.uc.mem_read(lo, hi - lo))
    return dict(sha256=hashlib.sha256(data).hexdigest(), nonzero=len(data) - data.count(0))


# ------------------------------------------------------------------------------------------------- stress experiments
def _context(rt, display):
    disc, g = allocator_layout(rt)
    values, state, findings = read_allocator(rt, g)
    top = state['top_chunk']
    fns = {n: rt.rt(f['linked']) for n, f in disc['functions'].items()}
    kinfo = display['kinfo']
    return dict(disc=disc, g=g, fn=fns, top=top['address'], top_size=top['size'], brk=values['mem_malloc_brk'],
                end=values['mem_malloc_end'], start=values['mem_malloc_start'], kinfo=kinfo,
                kinfo_extent=display['kinfo_extent'], fb=display['fb'], fb_len=display['fb_len'],
                fb_reserved=display['fb_reserved'], findings_before=findings)


def _exp_zero(c, call, ctx):
    a = call('malloc', 0)
    return dict(pointer=a, chunk_size=_chunk(c, a))


def _chunk(c, pointer):
    if not pointer:
        return None
    return struct.unpack('<I', bytes(c.h.uc.mem_read(pointer - 4, 4)))[0] & ~7


def _exp_small_reuse(c, call, ctx):
    a = call('malloc', 24)
    call('free', a)
    b = call('malloc', 24)
    return dict(first=a, second=b, reused=a == b, chunk_size=_chunk(c, b))


def _exp_coalesce(c, call, ctx):
    a, b, d = call('malloc', 0x100), call('malloc', 0x100), call('malloc', 0x100)
    call('free', b)
    call('free', a)
    e = call('malloc', 0x200)
    return dict(a=a, b=b, c=d, coalesced_reuse=e, reused_first=e == a, chunk_size=_chunk(c, e))


def _exp_request_sign(c, call, ctx):
    return dict(malloc_all_ones=call('malloc', 0xffffffff), malloc_2g=call('malloc', 0x80000000))


def _exp_request_sbrk_positive_limit(c, call, ctx):
    n = 0x7fffefe0          # nb + MINSIZE rounds up to 0x7ffff000: largest increment sbrk still treats as positive
    return dict(request=n, pointer=call('malloc', n), brk_after=_word(c, ctx['g']['mem_malloc_brk']))


def _exp_request_sbrk_negative(c, call, ctx):
    n = 0x7ffffff0          # nb + MINSIZE rounds up to 0x80001000: a negative ptrdiff_t increment for sbrk
    return dict(request=n, sbrk_increment=alloc.extend_top_size(alloc.request2size(n), 0, 0),
                pointer=call('malloc', n))


def _exp_memalign_huge(c, call, ctx):
    return dict(memalign_huge=call('memalign', 8, 0xfffffff0), memalign_large_alignment=call('memalign', 0x80000000, 16))


def _exp_calloc_wrap(c, call, ctx):
    p = call('calloc', 0x10000, 0x10001)
    return dict(pointer=p, product_after_wrap=0x10000, chunk_size=_chunk(c, p))


def _n_max(ctx):
    nb_max = ctx['end'] - ctx['brk'] - alloc.MINSIZE         # largest chunk extend_top can still obtain
    return nb_max - 4


def _exp_exhaustion_fits(c, call, ctx):
    n = _n_max(ctx)
    a = call('malloc', n)
    return dict(request=n, pointer=a, requested_end=a + n if a else None, predicted_pointer=ctx['top'] + 8,
                brk_after=_word(c, ctx['g']['mem_malloc_brk']))


def _exp_exhaustion_fails(c, call, ctx):
    n = _n_max(ctx) + 1
    return dict(request=n, pointer=call('malloc', n), brk_after=_word(c, ctx['g']['mem_malloc_brk']))


def _word(c, address):
    return struct.unpack('<I', bytes(c.h.uc.mem_read(address, 4)))[0]


def _exp_kinfo_contact(c, call, ctx):
    n = ctx['kinfo'] - (ctx['top'] + 8)
    a = call('malloc', n)
    b = call('malloc', 32)
    return dict(first_request=n, first=a, first_requested_end=a + n, second=b, second_range=[b, b + 32])


def _exp_kinfo_calloc(c, call, ctx):
    n = ctx['kinfo'] - (ctx['top'] + 8)
    a = call('malloc', n)
    before = _digest(c.rt, ctx['kinfo'], ctx['kinfo'] + ctx['kinfo_extent'])
    b = call('calloc', 1, ctx['kinfo_extent'])
    after = _digest(c.rt, ctx['kinfo'], ctx['kinfo'] + ctx['kinfo_extent'])
    return dict(first=a, calloc=b, calloc_range=[b, b + ctx['kinfo_extent']], kinfo_before=before, kinfo_after=after)


def _fb_request(ctx):
    return ctx['fb'] + ctx['fb_len'] - (ctx['top'] + 8)


def _exp_fb_allocation_then_free(c, call, ctx):
    n = _fb_request(ctx)
    fb = (ctx['fb'], ctx['fb'] + ctx['fb_len'])
    before = _digest(c.rt, *fb)
    a = call('malloc', n)
    held = _digest(c.rt, *fb)
    call('free', a)
    after = _digest(c.rt, *fb)
    return dict(request=n, pointer=a, requested_range=[a, a + n], framebuffer_before=before,
                framebuffer_while_allocated=held, framebuffer_after_free=after,
                brk_after_free=_word(c, ctx['g']['mem_malloc_brk']))


def _exp_fb_calloc(c, call, ctx):
    n = _fb_request(ctx)
    a = call('calloc', 1, n)
    data = bytes(c.h.uc.mem_read(a, n)) if a else b''
    nonzero = len(data) - data.count(0)
    first = next((i for i, x in enumerate(data) if x), None)
    return dict(request=n, pointer=a, nonzero_bytes_returned=nonzero,
                first_nonzero=None if first is None else a + first,
                framebuffer=_digest(c.rt, ctx['fb'], ctx['fb'] + ctx['fb_len']))


def _exp_memalign_kinfo(c, call, ctx):
    n = (ctx['kinfo'] - 0x80000) - (ctx['top'] + 8)
    a = call('malloc', n)
    m = call('memalign', 0x100000, 0x1000)
    return dict(first=a, memalign=m, aligned_to_kinfo=m == ctx['kinfo'])


def _exp_realloc_across(c, call, ctx):
    n = ctx['kinfo'] - (ctx['top'] + 8) - 0x100
    a = call('malloc', n)
    b = call('realloc', a, n + 0x1000)
    return dict(first=a, first_end=a + n, realloc=b, in_place=a == b, realloc_end=b + n + 0x1000 if b else None)


def _exp_fragmentation(c, call, ctx):
    blocks = [call('malloc', 0x1000) for _ in range(4)]
    call('free', blocks[0])
    call('free', blocks[2])
    big = call('malloc', 0x1800)
    small = call('malloc', 0x800)
    return dict(blocks=blocks, large_after_holes=big, large_reused_hole=big in (blocks[0], blocks[2]),
                small_after_holes=small, small_reused_hole=small in (blocks[0], blocks[2]))


STRESS = [
    ('zero-size-request', _exp_zero, ()),
    ('small-free-reuse', _exp_small_reuse, ()),
    ('coalescing-reuse', _exp_coalesce, ()),
    ('request-sign-bit', _exp_request_sign, ()),
    ('request-sbrk-positive-limit', _exp_request_sbrk_positive_limit, ()),
    ('request-sbrk-negative-increment', _exp_request_sbrk_negative, ()),
    ('memalign-huge', _exp_memalign_huge, ()),
    ('calloc-product-wrap', _exp_calloc_wrap, ()),
    ('fragmentation', _exp_fragmentation, ()),
    ('arena-exhaustion-largest-fit', _exp_exhaustion_fits, ()),
    ('arena-exhaustion-one-byte-more', _exp_exhaustion_fails, ()),
    ('kinfo-boundary-contact-then-overlap', _exp_kinfo_contact, ()),
    ('kinfo-calloc-overlap', _exp_kinfo_calloc, ()),
    ('memalign-into-kinfo', _exp_memalign_kinfo, ()),
    ('realloc-across-kinfo', _exp_realloc_across, ()),
    ('framebuffer-allocation-then-free', _exp_fb_allocation_then_free, ()),
    ('framebuffer-calloc', _exp_fb_calloc, ()),
    ('framebuffer-trim-guarded', _exp_fb_allocation_then_free, ('guard-framebuffer',)),
]


class _Caller:
    def __init__(self, rt, harness, ctx):
        self.rt, self.h, self.harness, self.ctx = rt, rt.h, harness, ctx

    def __call__(self, name, *args):
        row = self.harness.call(name, self.ctx['fn'][name], *args)
        if 'result' not in row:
            raise _Stopped(row)
        return row['result']


class _Stopped(Exception):
    def __init__(self, row):
        super().__init__(row['outcome'])
        self.row = row


def _run_stress(rt, record, name, fn, flags, display):
    ctx = _context(rt, display)
    ranges = dict(kinfo=(ctx['kinfo'], ctx['kinfo'] + 0x100000),
                  framebuffer_active=(ctx['fb'], ctx['fb'] + ctx['fb_len']),
                  framebuffer_reservation_rest=(ctx['fb'] + ctx['fb_len'], ctx['end']))
    writes = RangeWrites(rt, ranges, ctx['disc']['functions'])
    prohibited = ((ctx['fb'], ctx['fb'] + ctx['fb_len']),) if 'guard-framebuffer' in flags else ()
    harness = Harness(rt, observers=writes.hooks(), prohibited=prohibited)
    caller = _Caller(rt, harness, ctx)
    out = dict(experiment=name, classification='synthetic-stress', guard_prohibited=[list(p) for p in prohibited],
               context={k: ctx[k] for k in ('top', 'top_size', 'brk', 'end', 'kinfo', 'fb', 'fb_len')})
    try:
        out['result'] = fn(caller, caller, ctx)
        out['completed'] = True
    except _Stopped as stop:
        out['completed'] = False
        out['stopped'] = stop.row
    values, state, findings = read_allocator(rt, ctx['g'])
    out.update(calls=harness.calls, injections=harness.injections, display_writes=writes.summary(),
               allocator_after=dict(globals=values, summary=state.get('summary'), findings=findings))
    out['guard'] = harness.finish()
    return out


def stress_suite(directory, release, scenario, display, only=None):
    """Synthetic allocator stress: every experiment in its own process branch of one verified replay of I."""
    import checkpoint_branch as cb
    rec = committed_record(release, scenario, I)
    rows = []
    with reloc.replay(directory, release, scenario, I, rec['sha256']) as (rt, record):
        for name, fn, flags in STRESS:
            if only and name not in only:
                continue
            result, status = cb.branch(rt, record, _run_stress, name, fn, flags, display)
            rows.append(result.get('result') if result.get('ok') else dict(experiment=name, error=result.get('error')))
        rt.verify_live_state(record)
    return dict(release=release, scenario=scenario, start_checkpoint=dict(name=I, sha256=rec['sha256']),
                parent_verified_after_branches=True, experiments=rows)


@contextmanager
def _overrides(values):
    saved = dict(reloc.HYPOTHESIS_OVERRIDES)
    reloc.HYPOTHESIS_OVERRIDES.update(values)
    try:
        yield
    finally:
        reloc.HYPOTHESIS_OVERRIDES.clear()
        reloc.HYPOTHESIS_OVERRIDES.update(saved)


IMPLEMENTATION_FILES = ('tools/uboot_memory.py', 'tools/uboot_allocator.py', 'tools/uboot_lmb.py',
                        'tools/boot_memory_validation.py', 'tools/continuation_policy.py', 'tools/checkpoint_branch.py',
                        'tools/dram_backing.py', 'tools/intervals.py')
CAMPAIGN_FORMAT = 3
# format 1 (98333d2..3945601): bare result files, existence-only resume, unstaged jobs.
# format 2 (8386dc1): identity-bound records; stage-2 identities bound to the stage-1 *identity* only.
# format 3 (PR #10 closeout): every record carries the SHA-256 of its canonical result, verified on load, and stage-2
# identities bind the digest of the stage-1 result actually consumed, so a modified, re-executed or corrupted
# dependency invalidates its dependents instead of being silently mixed with them.


def implementation_identity():
    """What a stored result depends on: the Part 4 code, the executor's own fingerprint (its import closure), the
    committed relocation, startup and static evidence that replays are verified against, the acquisition manifest
    (image hashes; each replay also verifies the image itself) and the emulator versions."""
    from importlib.metadata import version
    h = hashlib.sha256(f'part4-campaign-{CAMPAIGN_FORMAT}'.encode())
    for name in IMPLEMENTATION_FILES:
        h.update(name.encode() + hashlib.sha256((ROOT / name).read_bytes()).digest())
    for path in (reloc.EVIDENCE, reloc.STARTUP_EVIDENCE, reloc.static.EVIDENCE, reloc.ACQUISITIONS, UNIFIED_EVIDENCE):
        h.update(hashlib.sha256(path.read_bytes()).digest())
    h.update(reloc._fingerprint().encode() + version('unicorn').encode() + version('capstone').encode())
    return h.hexdigest()


def job_identity(kind, release, scenario, extra, dependency=None):
    key = dict(kind=kind, release=release, scenario=scenario, extra=extra, implementation=implementation_identity(),
               dependency=dependency)
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()


def result_digest(result):
    """SHA-256 of the canonical JSON of a result (the same serialisation the record is written with)."""
    return hashlib.sha256(json.dumps(result, sort_keys=True, default=str).encode()).hexdigest()


RECORD_KEYS = {'campaign_format', 'identity', 'job', 'result', 'result_sha256'}


def nested_failure(result):
    """True when a suite result contains a failed process branch: ``stress_suite`` records a failed experiment as
    an ``experiments[]`` row with ``error``; ``lmb_suite`` records it as ``result.error``."""
    rows = result.get('experiments')
    if isinstance(rows, list) and any(not isinstance(r, dict) or 'error' in r for r in rows):
        return True
    inner = result.get('result')
    return isinstance(inner, dict) and 'error' in inner


def load_record(path, identity, job=None):
    """``(result, reason)``: the stored result if the record is complete, bound to ``identity``, describes ``job``
    (kind, release, scenario, extra) when given, is not a failure record and its result matches its own digest.
    Otherwise ``(None, reason)``; a rejected record is never used and its job is executed again."""
    path = Path(path)
    if not path.exists():
        return None, 'missing'
    try:
        doc = json.loads(path.read_text())
    except (ValueError, UnicodeDecodeError):
        return None, 'malformed-json'
    if not isinstance(doc, dict) or set(doc) != RECORD_KEYS:
        return None, 'incomplete-record'
    if doc['campaign_format'] != CAMPAIGN_FORMAT:
        return None, 'other-format'
    if doc['identity'] != identity:
        return None, 'other-identity'
    if job is not None and doc['job'] != job:
        return None, 'job-mismatch'
    if not isinstance(doc['result'], dict):
        return None, 'malformed-result'
    if 'error' in doc['result'] or nested_failure(doc['result']):
        return None, 'failure-record'
    if doc['result_sha256'] != result_digest(doc['result']):
        return None, 'result-digest-mismatch'
    return doc['result'], 'accepted'


def load_result(path, identity, job=None):
    """The stored result if ``load_record`` accepts it; otherwise None."""
    return load_record(path, identity, job)[0]


def _write_atomic(path, text):
    import os
    tmp = Path(str(path) + '.tmp')
    tmp.write_text(text)
    os.replace(tmp, path)


def _job(kind, release, scenario, extra):
    return dict(kind=kind, release=release, scenario=scenario, extra=extra)


def _batch_job(job):
    kind, directory, release, scenario, extra, out, identity, dependency = job
    try:
        if kind == 'lifetimes':
            row = lifetime_run(directory, release, scenario, sensitivity=extra)
        elif kind == 'lmb':
            row = lmb_suite(directory, release, scenario)
        elif kind == 'main-loop':
            row = main_loop_run(directory, release, scenario, lifetimes=dependency)
        else:
            row = stress_suite(directory, release, scenario, display_summary(dependency))
    except Exception as error:     # recorded, never masked; never accepted on resume
        import traceback
        row = dict(release=release, scenario=scenario, error=f'{type(error).__name__}: {error}',
                   traceback=traceback.format_exc()[-3000:])
    row = json.loads(json.dumps(row, default=str))         # the canonical form that is stored and digested
    doc = dict(campaign_format=CAMPAIGN_FORMAT, identity=identity, job=_job(kind, release, scenario, extra),
               result=row, result_sha256=result_digest(row))
    _write_atomic(out, json.dumps(doc, sort_keys=True, indent=1, default=str))
    return out


def batch(jobs, workers):
    """Run jobs one process each (fork pool, one task per child). A job whose output is already bound to its
    identity and is not a failure is reused (reported); anything else is executed again and overwritten."""
    import multiprocessing
    todo = [j for j in jobs if load_result(j[5], j[6], _job(j[0], *j[2:5])) is None]
    reused = len(jobs) - len(todo)
    if workers <= 1 or len(todo) <= 1:
        [_batch_job(j) for j in todo]
    else:
        with multiprocessing.get_context('fork').Pool(workers, maxtasksperchild=1) as pool:
            pool.map(_batch_job, todo, chunksize=1)
    failed = [j[5].name for j in todo if load_result(j[5], j[6], _job(j[0], *j[2:5])) is None]
    return dict(executed=len(todo), reused=reused, failed=failed)


def run_campaign(directory, outdir, workers=4, which='all'):
    """Two stages: independent experiments, then the ones that consume a stage-1 lifetime result (stress needs the
    display placement, main-loop needs the object history). Stage-2 identities include the stage-1 identity."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    first = campaign_jobs(directory, outdir, which, stage=1)
    report = dict(stage1=batch(first, workers))
    second = campaign_jobs(directory, outdir, which, stage=2)
    report['stage2'] = batch(second, workers)
    missing = sorted({(j[2], j[3]) for j in campaign_jobs(directory, outdir, which, stage=2, strict=False)} -
                     {(j[2], j[3]) for j in second}) if which in ('all', 'stress', 'main-loop') else []
    report['stage2_blocked_by_missing_lifetimes'] = missing
    return report


def retained_pointers(rt, lifetimes, limit=256):
    """Words at I that hold an address inside the original loaded image (candidate retained references).

    Scanned: the replacement GD and BD, the relocated data and BSS (text excluded: instruction words that happen to
    look like addresses are not references), and every live heap object in full (read in 1 MiB pieces). A hit is a *candidate*; ``gd_env_addr``
    is the one established by execution (read 3,322 times in slot 14)."""
    lo, hi = rt.st.loaded[0], rt.st.loaded[2]
    uc = rt.h.uc
    text_end = rt.dest + (rt.r['text_end'] - rt.r['linked_base'])
    spans = [('replacement-gd', rt.prediction['gd'], rt.prediction['gd'] + startup.GD_SIZE),
             ('board-data', rt.prediction['bd'], rt.prediction['bd'] + startup.BD_SIZE),
             ('relocated-data', text_end, rt.dest + rt.copy_len), ('relocated-bss', rt.dest + rt.copy_len, rt.dest + rt.extent)]
    spans += [(f"heap-object-{o['id']}", o['pointer'] & ~3, (o['pointer'] + o['size'] + 3) & ~3)
              for o in sorted(lifetimes.live.values(), key=lambda o: o['pointer'])]
    hits, total, scanned = [], 0, 0
    for name, a, b in spans:
        for chunk in range(a, b, 0x100000):           # bounded reads: every live object, however large
            data = bytes(uc.mem_read(chunk, min(b, chunk + 0x100000) - chunk))
            scanned += len(data)
            for off in range(0, len(data) - 3, 4):
                v = struct.unpack_from('<I', data, off)[0]
                if lo <= v < hi:
                    total += 1
                    if len(hits) < limit:
                        hits.append(dict(region=name, address=chunk + off, value=v, linked_region=rt.region(v)))
    gd_env = struct.unpack('<I', bytes(uc.mem_read(rt.prediction['gd'] + 0x24, 4)))[0]
    return dict(gd_env_addr=gd_env, gd_env_addr_in_original_image=lo <= gd_env < hi, candidates=total,
                rows=hits, scanned=[[n, a, b] for n, a, b in spans[:4]] + [['live heap objects', len(spans) - 4]],
                scanned_bytes=scanned, not_scanned='relocated text (instruction words), stack, display memory, '
                                                  'unallocated arena and DRAM outside U-Boot structures',
                original_image=[lo, hi])


# ------------------------------------------------------------------------------------------------- LMB experiments
def lmb_cases(cap, sp, bd_start, bd_size):
    """Isolated LMB operation sequences (synthetic inputs, original instructions). ``arch`` uses the live SP and BD."""
    M = 0x100000
    return {
        'init-and-single-bank': [('init',), ('add', 0, cap)],
        'disjoint-adjacent-duplicate-contained': [('init',), ('add', 0, cap), ('reserve', 0x1000000, M),
                                                  ('reserve', 0x3000000, M), ('reserve', 0x1100000, M),
                                                  ('reserve', 0x2f00000, M), ('reserve', 0x1000000, 2 * M),
                                                  ('reserve', 0x1080000, 0x1000), ('reserve', 0x1180000, M)],
        'bridging-and-partial-overlap': [('init',), ('add', 0, cap), ('reserve', 0x1000000, M),
                                         ('reserve', 0x1200000, M), ('reserve', 0x1100000, M),
                                         ('reserve', 0x1280000, M)],
        'outside-banks-and-wrap': [('init',), ('add', 0, cap), ('reserve', cap + M, M),
                                   ('reserve', 0xfffff000, 0x2000), ('reserve', 0x1000, 0x1000)],
        'table-exhaustion': [('init',), ('add', 0, cap)] + [('reserve', (k + 1) * 0x1000000, 0x1000) for k in range(9)] +
                            [('reserve', 0x1001000, 0x1000)],
        'free-cases': [('init',), ('add', 0, cap), ('reserve', 0x1000000, 4 * M), ('free', 0x9000000, 0x10),
                       ('free', 0x1000000, M), ('free', 0x1300000, M), ('free', 0x1180000, 0x40000),
                       ('free', 0x11c0000, 0x40000)],
        'alloc-top-down-alignment-failure': [('init',), ('add', 0, cap), ('reserve', cap - 0x2000000, 0x2000000),
                                             ('alloc', M, 0x1000), ('alloc_base', 0x1001, 0x1000, 0x8000000),
                                             ('alloc', cap * 2, 0x1000), ('alloc_base', M, M, 0x10)],
        'two-banks': [('init',), ('add', 0, 0x4000000), ('add', 0x8000000, 0x4000000), ('add', 0x4000000, 0x4000000),
                      ('alloc', M, M)],
        'bootm-equivalent-with-live-sp': [('init',), ('add', bd_start, bd_size), ('arch',), ('board',)],
    }


def _run_lmb(rt, record, cases, lmb_fns):
    import uboot_lmb as L
    ctx = _context(rt, dict(kinfo=0, kinfo_extent=0, fb=0, fb_len=0, fb_reserved=0))
    fn = {k: rt.rt(v) for k, v in lmb_fns.items()}
    harness = Harness(rt, name='part4-lmb-harness')
    caller = _Caller(rt, harness, ctx)
    out = {}
    storage = caller('malloc', L.LMB_SIZE)            # LMB storage from the original allocator
    for name, steps in cases.items():
        model, rows = L.Model(), []
        for step in steps:
            op, args = step[0], step[1:]
            if op == 'init':
                caller.harness.call('lmb_init', fn['lmb_init'], storage)
                model = L.Model()
                got, want = None, None
            elif op == 'arch':
                sp = rt.h.reg('sp')
                r = caller.harness.call('arch_lmb_reserve', rt.rt(0x050038fc), storage)
                bd = rt.prediction['bd']
                b0s, b0z = struct.unpack('<II', bytes(rt.h.uc.mem_read(bd + 0x48, 8)))
                base = sp - 0x1000
                got, want = r.get('result'), model.reserve(base, (b0s + b0z - base) % (1 << 32))
                rows.append(dict(op='arch_lmb_reserve', sp_at_call=sp, interval=[base, b0s + b0z]))
            elif op == 'board':
                r = caller.harness.call('board_lmb_reserve', fn['board_lmb_reserve_weak_default'], storage)
                got, want = None, None
            else:
                name_fw = {'add': 'lmb_add', 'reserve': 'lmb_reserve', 'free': 'lmb_free', 'alloc': 'lmb_alloc',
                           'alloc_base': 'lmb_alloc_base'}[op]
                r = caller.harness.call(name_fw, fn[name_fw], storage, *args)
                got = r.get('result')
                want = getattr(model, {'alloc_base': 'alloc_base'}.get(op, op))(*args)
                got = got if got is None or got < (1 << 31) or op in ('alloc', 'alloc_base') else got - (1 << 32)
            data = bytes(rt.h.uc.mem_read(storage, L.LMB_SIZE))
            # Entries beyond cnt are not part of the table (lmb_init leaves the allocator's bytes there).
            same_table = L.decode(data) == L.decode(model.to_bytes())
            rows.append(dict(op=op, args=list(args), firmware_result=got, model_result=want,
                             result_agrees=got == want, table_agrees=same_table, table=L.decode(data)))
        out[name] = dict(steps=rows, agrees=all(r.get('result_agrees', True) and r.get('table_agrees', True)
                                                for r in rows if 'op' in r and r['op'] != 'arch_lmb_reserve'))
    harness.finish()
    return dict(storage=storage, cases=out, calls=len(harness.calls), injections=len(harness.injections),
                console=None)


def lmb_suite(directory, release, scenario):
    import checkpoint_branch as cb
    import uboot_lmb as L
    rec = committed_record(release, scenario, I)
    with reloc.replay(directory, release, scenario, I, rec['sha256']) as (rt, record):
        found = L.discover(rt.ub)
        bd = rt.prediction['bd']
        b0s, b0z = struct.unpack('<II', bytes(rt.h.uc.mem_read(bd + 0x48, 8)))
        cases = lmb_cases(rt.capacity, rt.h.reg('sp'), b0s, b0z)
        result, _ = cb.branch(rt, record, _run_lmb, cases, found['functions'])
        rt.verify_live_state(record)
    return dict(release=release, scenario=scenario, classification='synthetic-isolated-original-instructions',
                start_checkpoint=dict(name=I, sha256=rec['sha256']), functions=found, bd_bank0=[b0s, b0z],
                result=result.get('result') if result.get('ok') else dict(error=result.get('error'),
                                                                            traceback=result.get('traceback')))


# ------------------------------------------------------------------------------------------------- main_loop
class CallLog:
    """Entries of named functions with r0-r3 (code hooks at their first instruction)."""

    def __init__(self, rt, functions, limit=512):
        self.rt, self.functions, self.limit = rt, functions, limit
        self.rows = []
        self.counts = Counter()
        self.omitted = 0          # entries beyond ``limit`` (counted; ``counts`` stays complete)

    def hooks(self):
        from unicorn import UC_HOOK_CODE
        return [(UC_HOOK_CODE, self.on_entry, a, a) for a in sorted(self.functions)]

    def on_entry(self, uc, address, size, user):
        h = self.rt.h
        name = self.functions[address]
        self.counts[name] += 1
        if len(self.rows) >= self.limit:
            self.omitted += 1
        else:
            self.rows.append(dict(function=name, args=[h.reg(f'r{i}') for i in range(4)], sp=h.reg('sp'),
                                  caller=self.rt.linked(h.reg('lr') - 4), block=None))


UNIFIED_EVIDENCE = ROOT / 'evidence/firmware/unified-boot-chain.json'
STACK_MARGIN = 0x200          # a store at most this far below the SP at store time belongs to the frame being pushed
UBOOT_BELOW_ARENA = ('board-data', 'replacement-gd', 'copied-control-fdt', 'irq-cursor-gap',
                     'exception-stack-reservation')


def expected_loads(release, scenario):
    """The file loads the boot configuration requests, from the committed PR #9 unified boot chain (an independent
    model of the environment and the FAT files: addresses from the executed command list, sizes and digests from the
    card's files). This is the declaration command-loop writes are checked against; it is never derived from the
    observed writes themselves."""
    doc = json.loads(UNIFIED_EVIDENCE.read_text())
    row = doc['scenarios'][release][scenario]
    state = row['stages']['boot-files']['state']
    files = {f['filename'].lower(): f for f in state['images']}
    ranges = {r['name']: r for r in state['intervals']['ranges']}
    out = []
    for c in row['environment']['commands']:
        args = c['arguments']
        if args[0] != 'fatload':
            continue
        address, name = int(args[3], 16), args[4]
        f = files.get(name.lower())
        buf = ranges.get(f'active environment/script buffer for {name}')
        if f is not None:
            out.append(dict(file=name, address=address, size=f['size'], sha256=f['sha256'], present=True))
        elif buf is not None:
            out.append(dict(file=name, address=address, size=buf['end'] - buf['start'], sha256=None, present=True))
        else:
            out.append(dict(file=name, address=address, size=None, sha256=None, present=False))
    return out


class OutsideArenaWrites:
    """CPU stores in modeled DRAM below the heap arena (A2). Each store is classified when it happens: ``svc-stack``
    (at or above SP - STACK_MARGIN and below the initial SP), ``u-boot:<region>`` (GD, BD, control FDT copy,
    exception stacks), ``payload:<file>`` (inside a declared ``expected_loads`` extent) or ``unexplained``. Coverage
    is merged per class and kept complete."""

    def __init__(self, rt, loads):
        self.rt = rt
        self.sp_top = rt.prediction['sp']
        self.loads = [(l['address'], l['address'] + l['size'], l['file']) for l in loads if l['present']]
        self.uboot = [(lo, hi, name) for name, lo, hi in rt.regions if name in UBOOT_BELOW_ARENA]
        self.spans = {}
        self.counts = Counter()
        self.sites = {}

    def classify(self, lo, hi, sp):
        if sp - STACK_MARGIN <= lo and hi <= self.sp_top:
            return 'svc-stack'
        for a, b, name in self.uboot:
            if a <= lo and hi <= b:
                return f'u-boot:{name}'
        for a, b, name in self.loads:
            if a <= lo and hi <= b:
                return f'payload:{name}'
        return 'unexplained'

    def on_write(self, uc, access, address, size, value, user):
        kind = self.classify(address, address + size, self.rt.h.reg('sp'))
        self.counts[kind] += 1
        alloc.ArenaWrites.add_span(self.spans.setdefault(kind, []), address, address + size)
        if kind == 'unexplained':
            sites = self.sites.setdefault(kind, Counter())
            sites[self.rt.linked(self.rt.h.reg('pc'))] += 1

    def summary(self):
        return {k: dict(stores=self.counts[k], spans=_merge(v), bytes=sum(b - a for a, b in _merge(v)),
                        **({'sites': dict(self.sites[k].most_common(16))} if k in self.sites else {}))
                for k, v in sorted(self.spans.items())}


def check_command_loop_accesses(rt_memory, loads, dma_rows, outside, arena_summary, display, guard):
    """A2: every command-loop access is accounted for, nothing is accepted by default.

    * Each declared load must be covered completely by DMA and CPU payload writes, and the bytes at the boundary
      must equal the file (unless the load is declared ``mutable``: edited in place later); a declared ``window``
      admits writes without requiring any (``rt_memory(lo, hi)`` reads the live machine). A declared load that is never written is
      ``not-loaded`` (reported, not an error by itself; a run whose console shows the load succeeded must cover it).
    * DMA destinations outside every live buffer must lie inside a declared load extent (``expected-payload``).
    * CPU stores below the arena must be stack, U-Boot structure or payload; arena stores must be ordinary, and
      stores above the break must lie inside the executed display placement.
    * Guard violations are listed. Anything else is in ``unexpected``."""
    unexpected = []
    payload_cover = {}
    for row in dma_rows:
        cls = row['destination_class']
        if cls.startswith('expected-payload:'):
            payload_cover.setdefault(cls.split(':', 1)[1], []).append([row['destination'], row['end']])
        elif cls not in ('live-heap-object', 'svc-stack-at-or-above-sp', 'relocated-bss'):
            unexpected.append(dict(kind='dma', order=row['order'], destination_class=cls,
                                   interval=[row['destination'], row['end']]))
    for kind, info in outside.items():
        if kind.startswith('payload:'):
            payload_cover.setdefault(kind.split(':', 1)[1], []).extend(info['spans'])
        elif kind == 'unexplained':
            unexpected.append(dict(kind='cpu-store-below-arena', spans=info['spans'], sites=info.get('sites')))
    for kind in set(arena_summary) - set(alloc.SUMMARY_KEYS):
        if kind not in alloc.ArenaWrites.ORDINARY:
            unexpected.append(dict(kind='arena-store', store_class=kind, spans=arena_summary[kind]['spans']))
    for kind, slot, spans in arena_summary.get('by_slot', []):
        if kind != 'unallocated':
            continue
        for lo, hi in spans:
            inside = display is not None and (
                display['fb'] <= lo and hi <= display['fb'] + display['fb_len'] or
                display['kinfo'] <= lo and hi <= display['kinfo'] + display['kinfo_extent'])
            if not inside:
                unexpected.append(dict(kind='store-above-break-outside-display', slot=slot, interval=[lo, hi]))
    if arena_summary.get('bounds', {}).get('detail_omitted'):
        unexpected.append(dict(kind='bounded-observation', detail_omitted=arena_summary['bounds']['detail_omitted']))
    for v in guard.get('violations', []):
        unexpected.append(dict(kind='guard-violation', violation=v))
    rows = []
    for l in loads:
        row = dict(l)
        if not l['present']:
            row['coverage'] = 'absent-on-card'
            written = payload_cover.get(l['file'])
            if written:
                unexpected.append(dict(kind='write-for-absent-file', file=l['file']))
            rows.append(row)
            continue
        lo, hi = l['address'], l['address'] + l['size']
        merged = _merge(payload_cover.get(l['file'], []))
        if l.get('window'):
            # A declared write window (e.g. in-place FDT growth): writes inside it are expected, none are required.
            row['coverage'] = 'window'
            row['written'] = merged
            rows.append(row)
            continue
        missing = []
        cursor = lo
        for a, b in merged:
            if a > cursor:
                missing.append([cursor, a])
            cursor = max(cursor, b)
        if cursor < hi:
            missing.append([cursor, hi])
        row['written'] = merged
        if not merged:
            row['coverage'] = 'not-loaded'
        elif missing:
            row['coverage'] = 'partial'
            row['missing'] = missing
            unexpected.append(dict(kind='incomplete-payload-load', file=l['file'], missing=missing))
        else:
            row['coverage'] = 'complete'
            digest = hashlib.sha256(rt_memory(lo, hi)).hexdigest()
            row['content_sha256_at_boundary'] = digest
            if l['sha256'] is not None and l.get('mutable'):
                # Declared as edited in place after loading (the DTB under the FDT fixups): the bytes are recorded,
                # equality with the file is reported but is not required.
                row['content_matches_file'] = digest == l['sha256']
            elif l['sha256'] is not None:
                row['content_matches_file'] = digest == l['sha256']
                if digest != l['sha256']:
                    unexpected.append(dict(kind='payload-content-mismatch', file=l['file']))
        rows.append(row)
    return dict(declared_loads=rows, unexpected=unexpected,
                guard_violations=list(guard.get('violations', [])),
                declaration=('evidence/firmware/unified-boot-chain.json boot-files and environment (PR #9 model); '
                             'stores inside the relocated image and BSS are not classified here (DMA into them is)'))


def main_loop_run(directory, release, scenario, lifetimes=None, budget=40_000_000):
    """Reference continuation from the verified checkpoint I into the original command loop, under the guard.

    ``lifetimes`` is the H->I lifetime result of the same scenario: its object table seeds the allocator observer, so
    objects already live at I keep their identities and extents and later frees, reallocations and stores are judged
    against the whole history. Observers: allocator operations, entries of the LMB routines, every CPU store inside the
    arena (``ArenaWrites``, complete store extents), DMA destinations and the SP at each commit. The continuation
    stops at the first ``bootm`` LMB set-up boundary (the instruction after ``bootm_start`` calls
    ``board_lmb_reserve``: the static landmark ``arch_lmb_reserve_call`` + 0xc). There the heap is decoded, verified
    and reconciled with the carried-forward history and the LMB table is decoded. An unresolved model dependency or
    the budget ends the run first and is reported as the terminal."""
    import uboot_lmb as L
    rec = committed_record(release, scenario, I)
    static_doc = json.loads(reloc.static.EVIDENCE.read_text())
    landmarks = static_doc['executables'][static_doc['releases'][release]['payload_sha256']]['linux']
    with reloc.replay(directory, release, scenario, I, rec['sha256']) as (rt, record):
        disc, g = allocator_layout(rt)
        lmb = L.discover(rt.ub, landmarks)['functions']
        arena = (rt.prediction['heap'], rt.dest)
        obs = alloc.Observer(rt, disc['functions'], arena=arena)
        seeded = None
        if lifetimes is not None:
            if lifetimes['end_checkpoint']['sha256'] != rec['sha256'] or not lifetimes['end_checkpoint']['reproduced']:
                raise reloc.BoundaryError('invalid-handoff-state', 'lifetime history does not end at this checkpoint I')
            obs.lifetimes = alloc.Lifetimes.seed(lifetimes['objects'])
            obs.sequence = 1 + max(e['sequence'] for e in lifetimes['events'])
            obs.clock = 1 + max(max(e['entry_clock'], e.get('return_clock', -1)) for e in lifetimes['events'])
            seeded = dict(objects=len(obs.lifetimes.objects), live=len(obs.lifetimes.live),
                          next_sequence=obs.sequence, next_clock=obs.clock)
            values, state, findings = read_allocator(rt, g)
            seeded['reconciled_at_I'] = alloc.reconcile(state, obs.lifetimes) == [] and findings == []
        writes = FastArenaWrites(obs, g['mem_malloc_brk'])
        named = {rt.rt(a): n for n, a in lmb.items()}
        named[rt.rt(landmarks['arch_lmb_reserve'])] = 'arch_lmb_reserve'
        calls = CallLog(rt, named)
        dma = DmaLog(rt, obs)
        loads = expected_loads(release, scenario)
        outside = OutsideArenaWrites(rt, loads)
        console_start = len(rt.console)
        reads_start = sum(len(sd.card.reads) for sd in rt.sd.values() if sd.card)
        boundary = rt.rt(landmarks['arch_lmb_reserve_call'] + 0xc)
        policy = cpolicy.ContinuationPolicy(stop_at=(boundary,), budget=budget,
                                            observers=tuple(obs.hooks()) + tuple(calls.hooks()) +
                                            ((UC_HOOK_MEM_WRITE, writes.on_write, arena[0], arena[1] - 1),
                                             (UC_HOOK_MEM_WRITE, outside.on_write, 0, arena[0] - 1)),
                                            dma_observers=(dma,), name='part4-main-loop')
        guard = rt.release_for_continuation(policy)
        terminal = guard.run()
        reads = [r for sd in rt.sd.values() if sd.card for r in sd.card.reads][reads_start:]
        state = heap = None
        if terminal['outcome'] == 'continuation-boundary':
            init = next(c for c in calls.rows if c['function'] == 'lmb_init')
            table = bytes(rt.h.uc.mem_read(init['args'][0], L.LMB_SIZE))
            arch = next((c for c in calls.rows if c['function'] == 'arch_lmb_reserve'), None)
            state = dict(lmb_address=init['args'][0], lmb_region=rt.region(init['args'][0]), table=L.decode(table),
                         table_hex=table.hex(), boundary_pc=boundary, boundary_linked=rt.linked(boundary),
                         arch_sp=arch and arch['sp'], sp=rt.h.reg('sp'))
            model = L.Model()
            for c in calls.rows:
                if c['function'] == 'lmb_init':
                    model = L.Model()
                elif c['function'] == 'lmb_add':
                    model.add(c['args'][1], c['args'][2])
                elif c['function'] == 'lmb_reserve':
                    model.reserve(c['args'][1], c['args'][2])
            state['analytical_replay_agrees'] = L.decode(model.to_bytes()) == state['table']
            values, hstate, findings = read_allocator(rt, g)
            heap = dict(globals=values, state=compact_state(hstate), findings=findings,
                        reconciliation=alloc.reconcile(hstate, obs.lifetimes) if seeded else None,
                        live_objects=len(obs.lifetimes.live))
        sp_top = rt.prediction['sp']
        declared = [(l['address'], l['address'] + l['size'], l['file']) for l in loads if l['present']]

        def payload(lo, hi):
            return next((name for a, b, name in declared if a <= lo and hi <= b), None)
        for row in dma.rows:
            lo, hi = row['destination'], row['end']
            # A2: there is no default acceptance. A destination outside every live U-Boot buffer is accepted only
            # inside a declared load extent; anything else is 'unexpected-dma' and fails the access check.
            row['destination_class'] = ('live-heap-object' if row['destination_object'] is not None else
                                        'svc-stack-at-or-above-sp' if row['sp'] <= lo and hi <= sp_top else
                                        'relocated-bss' if rt.dest + rt.copy_len <= lo and hi <= rt.dest + rt.extent else
                                        'inside-arena-not-a-live-object' if arena[0] <= lo < arena[1] else
                                        f'expected-payload:{payload(lo, hi)}' if payload(lo, hi) else
                                        'unexpected-dma')
        arena_summary = writes.summary()
        outside_summary = outside.summary()
        display = None
        if lifetimes is not None:
            display = display_summary(lifetimes)
        access_check = check_command_loop_accesses(lambda lo, hi: bytes(rt.h.uc.mem_read(lo, hi - lo)), loads,
                                                   dma.rows, outside_summary, arena_summary, display, {})
        call_log_omitted = calls.omitted
        summary = rt.end_continuation()
        access_check['guard_violations'] = list(summary.get('violations', []))
        access_check['guard_violation_count'] = summary.get('violation_count', len(summary.get('violations', [])))
        if access_check['guard_violation_count'] > len(access_check['guard_violations']):
            access_check['unexpected'].append(dict(kind='bounded-observation',
                                                   guard_violations_omitted=access_check['guard_violation_count'] -
                                                   len(access_check['guard_violations'])))
        if summary.get('violations'):
            access_check['unexpected'] += [dict(kind='guard-violation', violation=v) for v in summary['violations']]
        return dict(release=release, scenario=scenario, classification='reference-continuation',
                    start_checkpoint=dict(name=I, sha256=rec['sha256']), seeded_history=seeded,
                    terminal=dict(terminal), guard=summary, lmb_state=state, heap_at_boundary=heap,
                    arena_writes=arena_summary, writes_below_arena=outside_summary, access_check=access_check,
                    lmb_call_rows_omitted=call_log_omitted,
                    console=rt.console[console_start:].decode('latin-1')[-4000:],
                    storage_reads=reads[:96], storage_read_count=len(reads),
                    allocator=obs.summary(), live_objects_at_end=len(obs.lifetimes.live),
                    events=_columns([event_row(e) for e in obs.events], EVENT_COLUMNS),
                    lmb_calls=calls.rows, dma=dma.rows)


def layout_rows(rt, disc, g):
    return dict(functions={name: dict(linked=row['linked'], runtime=rt.rt(row['linked']),
                                      code_end_linked=row['code_end'], instructions=row['instructions'],
                                      fingerprint=row['fingerprint'])
                           for name, row in disc['functions'].items()},
                globals={name: dict(linked=row['linked'], runtime=g[name], size=row['size'])
                         for name, row in disc['globals'].items()},
                helpers=disc['helpers'], delta=rt.delta)


EVENT_KEYS = ('sequence', 'operation', 'arguments', 'requested', 'result', 'result_class', 'release_class',
              'realloc_class', 'object', 'reuses_object', 'caller', 'slot', 'depth', 'parent', 'product_overflow',
              'unbalanced_return', 'tail_call_chain', 'entry_clock', 'return_clock')


def event_row(e):
    return {k: e[k] for k in EVENT_KEYS if k in e}


def object_row(o):
    return {k: o[k] for k in ('id', 'pointer', 'size', 'chunk_size', 'allocated_by', 'released_by', 'reuses',
                              'operation', 'resized_by', 'acquired', 'released', 'versions')
            if k in o and o[k] is not None}


CAPACITY_RUNS = [('stock-221203', '128m'), ('stock-221203', '512m'), ('stock-230309', '512m'),
                 ('koriki-v1.0', 'afi-fallback-496m')]
SENSITIVITY_RUNS = [('koriki-v1.0', 'sd2-reference', 'hdmi-hotplug-present'),
                    ('stock-221203', 'sd2-reference', 'hdmi-hotplug-present')]
STRESS_RUNS = [('koriki-v1.0', 'sd2-reference'), ('stock-221203', 'sd2-reference')]


def campaign_jobs(directory, outdir, which='all', stage=1, strict=True):
    """Job tuples (kind, firmware, release, scenario, extra, output, identity, dependency) of one stage."""
    outdir = Path(outdir)

    def job(kind, r, s, extra, name, dependency=None, dep_identity=None):
        return (kind, directory, r, s, extra, outdir / name, job_identity(kind, r, s, extra, dep_identity), dependency)
    jobs = []
    if stage == 1:
        if which in ('references', 'all'):
            jobs += [job('lifetimes', r, s, None, f'lifetimes--{r}--{s}.json') for r, s in REFERENCES]
        if which in ('capacity', 'all'):
            jobs += [job('lifetimes', r, s, None, f'lifetimes--{r}--{s}.json') for r, s in CAPACITY_RUNS]
        if which in ('sensitivity', 'all'):
            jobs += [job('lifetimes', r, s, v, f'sensitivity--{r}--{s}--{v}.json') for r, s, v in SENSITIVITY_RUNS]
        if which in ('lmb', 'all'):
            jobs += [job('lmb', r, s, None, f'lmb--{r}--{s}.json') for r, s in STRESS_RUNS]
        return jobs
    for r, s in STRESS_RUNS:
        lt_identity = job_identity('lifetimes', r, s, None)
        lt = load_result(outdir / f'lifetimes--{r}--{s}.json', lt_identity, _job('lifetimes', r, s, None))
        if lt is None and strict:
            continue
        # Bound to the stage-1 identity *and* the digest of the result consumed (format 3).
        dep = dict(identity=lt_identity, result_sha256=None if lt is None else result_digest(lt))
        if which in ('stress', 'all'):
            jobs.append(job('stress', r, s, None, f'stress--{r}--{s}.json', lt, dep))
        if which in ('main-loop', 'all'):
            jobs.append(job('main-loop', r, s, None, f'main-loop--{r}--{s}.json', lt, dep))
    return jobs


# ------------------------------------------------------------------------------------------------- ownership map
FB_RESERVED_NODE = 'fdt /reserved/tiny fb_heap_size (MiB), selected for DMM-derived memory <= 512 MiB'
KINFO_RESERVED = 0x100000      # /reserved/tiny kinfo_heap_size = 1 MiB (reserved_size - fb_heap_size, both executed)
STATIC_REGIONS = {
    # name in Runtime.regions -> (kind, owner, lifetime, evidence, purpose)
    'original-container-header': ('occupancy', 'original-image', ['load', None], 'firmware-execution', 'uImage header'),
    'original-linked-copy-span': ('occupancy', 'original-image', ['load', None], 'firmware-execution',
                                  'linked U-Boot image; gd->env_addr still points into it at I'),
    'original-relocation-table': ('occupancy', 'original-image', ['load', 'continuation-F'], 'firmware-execution',
                                  'R_ARM_RELATIVE records, consumed by the walk (no later access observed)'),
    'original-image-tail': ('occupancy', 'original-image', ['load', None], 'firmware-execution',
                            'linked control FDT and loader padding (source of the copied control FDT)'),
    'original-gd': ('occupancy', 'pre-relocation-gd', ['load', None], 'firmware-execution',
                    'startup GD, superseded by the replacement GD at G (no retained pointer established)'),
    'original-stack': ('stack', 'pre-relocation-stack', ['load', 'bss-G'], 'firmware-execution', 'startup stack'),
    'relocated-image': ('occupancy', 'u-boot', ['copy-D', None], 'firmware-execution', 'relocated text and data'),
    'relocated-bss': ('occupancy', 'u-boot', ['bss-G', None], 'firmware-execution', 'relocated BSS'),
    'monitor-alignment-gap': ('reservation', 'u-boot', ['startup-B', None], 'firmware-execution',
                              'page-alignment slack between monitor end and page table'),
    'page-table': ('occupancy', 'mmu', ['slot-2', None], 'firmware-execution', 'TTBR0 section table (16 KiB)'),
    'top-alignment-gap': ('reservation', 'u-boot', ['startup-B', None], 'firmware-execution', 'top alignment slack'),
    'runtime-heap': ('reservation', 'allocator', ['startup-B', None], 'firmware-execution',
                     'dlmalloc arena [heap, monitor) from board_init_f; initialised in slot 5'),
    'board-data': ('occupancy', 'u-boot', ['startup-B', None], 'firmware-execution', 'bd_t'),
    'replacement-gd': ('occupancy', 'u-boot', ['startup-B', None], 'firmware-execution', 'relocated gd_t'),
    'copied-control-fdt': ('occupancy', 'u-boot', ['startup-B', None], 'firmware-execution', 'padded control FDT copy'),
    'irq-cursor-gap': ('reservation', 'exception-stacks', ['startup-B', None], 'firmware-execution', 'IRQ cursor slack'),
    'exception-stack-reservation': ('reservation', 'exception-stacks', ['startup-B', None], 'firmware-execution',
                                    'IRQ/FIQ exception-stack reservation below the copied control FDT (banked '
                                    'SPs at I are appended from banked_at_end)'),
}


def _slot_point(slot, end=False, seq=None):
    if slot is None:
        return 'board-init-r-H'
    name = f'slot-{slot}' + ('-end' if end else '')
    return [name, seq] if seq is not None else name


def ownership_map(d):
    """Temporal regions and observed accesses for one lifetime run (pure: reads the evidence row only)."""
    cap = d['capacity']
    regions = [dict(id='dram', start=0, end=cap, kind='ram', owner='dram', lifetime=['load', None],
                    evidence='model-dependent', purpose='modeled DRAM capacity (AFI-derived)'),
               dict(id='beyond-capacity', start=cap, end=1 << 32, kind='not-ram', owner='none',
                    lifetime=['load', None], evidence='model-dependent', purpose='not RAM under the declared model')]
    names = {}
    for name, lo, hi in d['regions']:
        base = name.rsplit('-', 1)[0] if name[-1].isdigit() and name.rsplit('-', 1)[0] in STATIC_REGIONS else name
        if base not in STATIC_REGIONS or hi <= lo:
            continue
        kind, owner, life, ev, purpose = STATIC_REGIONS[base]
        names[base] = (lo, hi)
        if base == 'exception-stack-reservation' and d.get('banked_at_end'):
            # A6: interrupt_init sets the banked stacks before I; describe the observed values, never a constant.
            b = d['banked_at_end']
            purpose = (f"{hi - lo:#x}-byte IRQ/FIQ exception-stack reservation; at I the banked IRQ SP is "
                       f"{b['irq']['sp']:#010x} and the FIQ SP is {b['fiq']['sp']:#010x} (interrupt_init)")
        regions.append(dict(id=name, start=lo, end=hi, kind=kind, owner=owner, lifetime=list(life), evidence=ev,
                            purpose=purpose, parent='dram'))
    heap = names['runtime-heap']
    reads = d['original_image']['read_intervals']
    for k, (lo, hi) in enumerate(reads):
        regions.append(dict(id=f'default-environment-read-{k}', start=lo, end=hi, kind='occupancy',
                            owner='original-image', parent='original-linked-copy-span', lifetime=['load', None],
                            evidence='firmware-execution',
                            purpose='bytes read through the unrelocated gd->env_addr after relocation'))
    events = {e['sequence']: e for e in d['events']}

    def at(sequence, clock):
        return _slot_point(events[sequence]['slot'], seq=clock)
    for o in d['objects']:
        ev = events[o['allocated_by']]
        versions = o['versions']
        end = at(o['released_by'], o['released']) if o.get('released_by') is not None else None
        # One region per extent version: an in-place realloc starts a new extent and ends the previous one, so an
        # earlier, smaller extent is never treated as having owned the later bytes (or the reverse).
        for k, v in enumerate(versions):
            stop = at(versions[k + 1]['event'], versions[k + 1]['clock']) if k + 1 < len(versions) else end
            regions.append(dict(id=f"object-{o['id']}" + (f'-v{k}' if len(versions) > 1 else ''),
                                start=o['pointer'], end=o['pointer'] + max(v['size'], 1), kind='allocation',
                                owner=f"heap-object-{o['id']}", parent='runtime-heap',
                                lifetime=[at(v['event'], v['clock']), stop], evidence='firmware-execution',
                                caller=ev.get('caller'), operation=o['operation'], version=k,
                                purpose=f"{o['operation']} from linked {ev.get('caller', 0):#x}"))
    st = d['state_at_I']
    brk = st['summary']['brk']
    top = st['top_chunk']
    regions.append(dict(id='top-chunk-at-I', start=top['address'], end=top['end'], kind='unallocated',
                        owner='allocator', parent='runtime-heap', lifetime=['main-loop-I', None],
                        evidence='firmware-execution', purpose='dlmalloc top chunk (header + space below break)'))
    regions.append(dict(id='beyond-break-at-I', start=brk, end=heap[1], kind='unallocated', owner='allocator',
                        parent='runtime-heap', lifetime=['main-loop-I', None], evidence='firmware-execution',
                        purpose='arena not yet obtained through sbrk; the allocator extends into it on demand'))
    for k, (addr, size) in enumerate(st['free_chunks']):
        # A free chunk's own bytes are [addr + 4, addr + size + 4): its prev_size word belongs to the preceding
        # in-use chunk's usable space, and its footer is the next chunk's prev_size.
        regions.append(dict(id=f'free-chunk-{k}', start=addr + 4, end=addr + size + 4, kind='free', owner='allocator',
                            parent='runtime-heap', lifetime=['main-loop-I', None], evidence='firmware-execution',
                            purpose='binned free chunk at I'))
    disp = display_summary(d)
    fb_res = disp['fb_reserved']
    calls = {c['function']: c for c in d['display']['calls']}
    clear = next(b for b in d['display']['bulk'] if b['helper'] == 'memset' and b['slot'] == 19)
    regions += [
        dict(id='kinfo-reservation', start=disp['kinfo'], end=disp['kinfo'] + KINFO_RESERVED, kind='reservation',
             owner='display', lifetime=['slot-8', None], evidence='firmware-execution',
             purpose='kinfo_heap_size carve-out: kinfo = ram_size - (fb + kinfo heap sizes) (kinfo_init, slot 8)'),
        dict(id='kinfo-structure', start=disp['kinfo'], end=disp['kinfo'] + KINFO_EXTENT, kind='occupancy',
             owner='display', parent='kinfo-reservation', lifetime=['slot-8', None],
             evidence='source-correspondence',
             purpose='struct kernel_reserve_info (gamma table, is_valid at +0x300, PWM table); extent from source'),
        dict(id='framebuffer-reservation', start=disp['fb'], end=disp['fb'] + fb_res, kind='reservation',
             owner='display', lifetime=['slot-19', None], evidence='firmware-execution',
             purpose=f'fb_heap_size {fb_res:#x} below DMM-derived memory size; ' + FB_RESERVED_NODE),
        dict(id='framebuffer-active', start=disp['fb'], end=disp['fb'] + disp['fb_len'], kind='occupancy',
             owner='display', parent='framebuffer-reservation', lifetime=['slot-19', None],
             evidence='firmware-execution', purpose=f"memset({disp['fb']:#x}, 0, {disp['fb_len']:#x}) then pixel fill",
             clear_caller=clear['caller'])]
    accesses = []
    stk = d['stack']
    regions.append(dict(id='svc-stack-observed', start=stk['deepest_sp'], end=stk['initial_sp'], kind='stack',
                        owner='svc-stack', lifetime=['board-init-r-H', None], evidence='firmware-execution',
                        purpose=f"deepest SP {stk['deepest_sp']:#x} in slot {stk['deepest_sp_slot']} "
                                f"(linked {stk['deepest_sp_linked_pc']:#x})"))
    # DMA. The transfer is an operation, never an owner: its destination must lie entirely inside a buffer whose
    # existence and liveness are established independently of the transfer (an allocator object live at the commit
    # clock, the SVC stack at or above the SP at commit, or the relocated BSS for a static driver buffer). That
    # establishes spatial containment and temporal liveness only. The requesting driver call is not identified, so
    # the access carries authorization_basis 'containment-only' and the verifier reports it as
    # 'contained-requester-unresolved', never as 'owned' (A1): a misdirected transfer that landed inside another
    # component's live buffer would pass containment and liveness as well. With no such buffer it has no writer.
    # A DMA row's ``clock`` is the next clock value: the commit happened after every event below it and before
    # the event that takes it, i.e. at clock - 1/2.
    def live_extent(lo, hi, clock):
        for o in d['objects']:
            if o.get('acquired') is None or o['acquired'] >= clock or (o.get('released') is not None and
                                                                        o['released'] < clock):
                continue
            version = [v for v in o['versions'] if v['clock'] < clock][-1]
            if o['pointer'] <= lo and hi <= o['pointer'] + version['size']:
                return f"object-{o['id']}" + (f"-v{o['versions'].index(version)}" if len(o['versions']) > 1 else ''), \
                    f"heap-object-{o['id']}"
        return None, None
    bss = next(r for r in regions if r['id'] == 'relocated-bss')
    for k, row in enumerate(d['dma']):
        lo, hi, clock = row['destination'], row['end'], row['clock']
        writer, owner, basis = None, 'unattributed-dma', 'no independently established live buffer contains it'
        if row['sp'] <= lo and hi <= stk['initial_sp']:
            writer, owner, basis = 'svc-stack-observed', 'svc-stack', 'inside the live SVC stack (at or above SP)'
        else:
            writer, owner = live_extent(lo, hi, clock)
            if writer:
                basis = 'inside an allocator object live at the commit clock'
            elif bss['start'] <= lo and hi <= bss['end']:
                writer, owner, basis = 'relocated-bss', 'u-boot', ('inside the relocated BSS (a static driver buffer; '
                                                                   'the buffer identity itself is not established)')
            else:
                writer, owner = None, 'unattributed-dma'
        point = _slot_point(row['slot'], seq=clock - 0.5)
        if writer and writer.startswith('object-') and row.get('destination_object') is not None and \
                not writer.split('-v')[0] == f"object-{row['destination_object']}":
            basis += f"; disagrees with the observer's commit-time object {row['destination_object']}"
        rid = f'dma-{k}'
        regions.append(dict(id=rid, start=lo, end=hi, kind='dma', owner='mmc-dma', parent=writer,
                            lifetime=[point, _slot_point(row['slot'], seq=clock)],
                            evidence='model-dependent', purpose='SD FIFO to memory (operation; immediate completion)',
                            authorization=basis))
        accesses.append(dict(id=rid, start=lo, size=hi - lo, owner=owner, writer_region=writer, when=point,
                             kind='dma-write', evidence='firmware-execution', authorization=basis,
                             authorization_basis='containment-only', requester='unresolved'))
    # Display stores above the break: attributed only when the whole span lies inside the executed placement.
    k = 0
    for kind, slot, spans in d['arena_writes'].get('by_slot', []):
        if kind != 'unallocated':
            continue
        for lo, hi in spans:
            writer = 'framebuffer-active' if disp['fb'] <= lo and hi <= disp['fb'] + disp['fb_len'] else \
                'kinfo-structure' if disp['kinfo'] <= lo and hi <= disp['kinfo'] + KINFO_EXTENT else None
            accesses.append(dict(id=f'display-store-{k}', start=lo, size=hi - lo,
                                 owner='display' if writer else 'unknown', writer_region=writer,
                                 when=_slot_point(slot, end=True), kind='cpu-write', evidence='firmware-execution'))
            k += 1
    return regions, accesses


def memory_report(d):
    import boot_memory_validation as bmv
    regions, accesses = ownership_map(d)
    report = bmv.verify(regions, d['capacity'], accesses)
    return regions, report


KINFO_EXTENT = 0x388      # sizeof(struct kernel_reserve_info), packed: gamma 0x300 + is_valid + 16*8 + count


def display_summary(lifetimes):
    calls = {c['function']: c for c in lifetimes['display']['calls']}
    clear = next(b for b in lifetimes['display']['bulk'] if b['helper'] == 'memset' and b['slot'] == 19)
    return dict(kinfo=calls['kinfo_init']['kinfo'], kinfo_extent=KINFO_EXTENT, fb=clear['destination'],
                fb_len=clear['length'], fb_reserved=calls['fb_heap_size']['result'])


# ------------------------------------------------------------------------------------------------- evidence
ALLOCATOR_EVIDENCE = ROOT / 'evidence/firmware/uboot-allocator.json'
LAYOUT_EVIDENCE = ROOT / 'evidence/firmware/uboot-memory-layout.json'
LMB_EVIDENCE = ROOT / 'evidence/firmware/uboot-lmb.json'
EVENT_COLUMNS = ('sequence', 'operation', 'arguments', 'requested', 'result', 'result_class', 'object', 'reuses_object',
                 'release_class', 'realloc_class', 'caller', 'slot', 'depth', 'parent', 'tail_call_chain',
                 'entry_clock', 'return_clock')
OBJECT_COLUMNS = ('id', 'pointer', 'size', 'chunk_size', 'operation', 'allocated_by', 'released_by', 'reuses',
                  'acquired', 'released', 'versions')


def _columns(rows, columns):
    return dict(columns=list(columns), rows=[[r.get(c) for c in columns] for r in rows])


def static_allocator(directory):
    """Static discovery on every release (needs the five verified images; no execution)."""
    import hypothesis_audit
    import uboot_lmb as L
    out = {}
    static_doc = json.loads(reloc.static.EVIDENCE.read_text())
    for release in reloc.static.RELEASES:
        ub = hypothesis_audit.payload(directory, release)
        disc = alloc.discover(ub, reloc.allocator_entries(ub))
        landmarks = static_doc['executables'][static_doc['releases'][release]['payload_sha256']]['linux']
        lmb = L.discover(ub, landmarks)
        out[release] = dict(payload_sha256=static_doc['releases'][release]['payload_sha256'],
                            functions={k: dict(linked=v['linked'], code_end=v['code_end'],
                                               instructions=v['instructions'], fingerprint=v['fingerprint'],
                                               direct_callers=v['direct_callers'],
                                               calls=[[c['site'], c['kind'], c['target']] for c in v['calls']],
                                               literals=v['literals'])
                                       for k, v in disc['functions'].items()},
                            globals=disc['globals'], helpers=disc['helpers'],
                            initial_values=_initial(ub, disc), display=display_sites(ub), lmb=lmb)
    return out


def _initial(ub, disc):
    """Link-time contents of the allocator globals that live in initialised data (BSS globals are zero)."""
    av = disc['globals']['av_']['linked']
    words = [ub.word(av + 4 * i) for i in range(alloc.AV_WORDS)]
    return dict(av_bins_self_linked=alloc.check_bins_initialisation(av, words) == [],
                av_link_time_sha256=hashlib.sha256(struct.pack(f'<{len(words)}I', *words)).hexdigest(),
                sbrk_base=ub.word(disc['globals']['sbrk_base']['linked']),
                trim_threshold=ub.word(disc['globals']['trim_threshold']['linked']))


def _reference_row(d):
    keep = ('release', 'scenario', 'classification', 'sensitivity', 'start_checkpoint', 'end_checkpoint', 'terminal',
            'guard', 'globals_at_I', 'operations', 'live_at_I', 'state_at_I', 'integrity', 'arena_writes',
            'retained_original_image', 'banked_at_end', 'stack', 'original_image', 'display', 'capacity',
            'prediction', 'hypothesis_uses', 'error')
    row = {k: d.get(k) for k in keep if k in d}
    if 'events' in d:
        row['events'] = _columns(d['events'], EVENT_COLUMNS)
        row['objects'] = _columns(d['objects'], OBJECT_COLUMNS)
        row['dma'] = d['dma']
    return row


def build_evidence(campaign, directory):
    campaign = Path(campaign)

    jobs = {j[5].name: j for stage in (1, 2) for j in campaign_jobs(directory, campaign, 'all', stage=stage)}

    def load(name):
        # Only results bound to the current implementation and inputs, never failure records.
        j = jobs.get(name)
        return load_result(campaign / name, j[6], _job(j[0], *j[2:5])) if j else None
    refs = {f'{r}/{s}': load(f'lifetimes--{r}--{s}.json') for r, s in REFERENCES}
    capacity = {f'{r}/{s}': load(f'lifetimes--{r}--{s}.json') for r, s in CAPACITY_RUNS}
    sens = {f'{r}/{s}/{v}': load(f'sensitivity--{r}--{s}--{v}.json') for r, s, v in SENSITIVITY_RUNS}
    stress = {f'{r}/{s}': load(f'stress--{r}--{s}.json') for r, s in STRESS_RUNS}
    lmb = {f'{r}/{s}': load(f'lmb--{r}--{s}.json') for r, s in STRESS_RUNS}
    main_loop = {f'{r}/{s}': load(f'main-loop--{r}--{s}.json') for r, s in STRESS_RUNS}
    missing = sorted(k for group in (refs, capacity, sens, stress, lmb, main_loop) for k, v in group.items() if v is None)
    if missing:
        raise SystemExit(f'campaign {campaign} lacks results: {missing}')
    static_rows = static_allocator(directory)
    fingerprints = {}
    for release, row in static_rows.items():
        for name, f in row['functions'].items():
            fingerprints.setdefault(name, set()).add(f['fingerprint'])
    canonical = {k: sorted(v)[0] for k, v in fingerprints.items() if len(v) == 1}
    inputs = dict(relocation_evidence_sha256=hashlib.sha256(reloc.EVIDENCE.read_bytes()).hexdigest(),
                  method=('verified replay (uboot_relocation.replay) of committed checkpoints H or I, original '
                          'instructions under ContinuationGuard; observers installed through ContinuationPolicy'))
    allocator_doc = dict(
        format=FORMAT, inputs=inputs, implementation='dlmalloc 2.6.6 as carried by U-Boot 2015.04 (common/dlmalloc.c)',
        canonical_fingerprints=dict(sorted(canonical.items())),
        equivalent_across_payloads=len(canonical) == len(alloc.FUNCTIONS),
        absent=alloc.ABSENT, layout=dict(SIZE_SZ=alloc.SIZE_SZ, MALLOC_ALIGNMENT=alloc.MALLOC_ALIGNMENT,
                                         MINSIZE=alloc.MINSIZE, PREV_INUSE=alloc.PREV_INUSE, IS_MMAPPED=alloc.IS_MMAPPED,
                                         NAV=alloc.NAV, av_words=alloc.AV_WORDS, page=alloc.PAGE,
                                         max_smallbin_size=alloc.MAX_SMALLBIN_SIZE),
        releases={k: {kk: vv for kk, vv in v.items() if kk not in ('display', 'lmb')} for k, v in static_rows.items()},
        references={k: _reference_row(v) for k, v in refs.items()},
        stress={k: v for k, v in stress.items()})
    layout_doc = dict(format=FORMAT, inputs=inputs, verifier='tools/boot_memory_validation.py',
                      display_static={k: v['display'] for k, v in static_rows.items()},
                      references={}, capacity={k: _reference_row(v) for k, v in capacity.items()},
                      sensitivity={k: _reference_row(v) for k, v in sens.items()})
    for k, d in refs.items():
        regions, accesses = ownership_map(d)
        import boot_memory_validation as bmv
        report = bmv.verify(regions, d['capacity'], accesses)
        layout_doc['references'][k] = dict(regions=regions, accesses=accesses, verification=report,
                                           display=display_summary(d))
    lmb_doc = dict(format=FORMAT, inputs=inputs, layout=__import__('uboot_lmb').LAYOUT,
                   static={k: v['lmb'] for k, v in static_rows.items()}, isolated=lmb, main_loop=main_loop)
    return allocator_doc, layout_doc, lmb_doc


def write_evidence(docs):
    for path, doc in zip((ALLOCATOR_EVIDENCE, LAYOUT_EVIDENCE, LMB_EVIDENCE), docs):
        path.write_bytes(evidence_bytes(doc))


def evidence_bytes(doc):
    return (json.dumps(doc, sort_keys=True, indent=1, default=str) + '\n').encode()


MEMORY_SOURCE_PINS = ROOT / 'specifications/uboot-memory-source-references.json'


def verify_sources(directory):
    """Verify the Part 4 related-source pins (SRC/<folder>/<path>); returns the number verified."""
    rows = json.loads(MEMORY_SOURCE_PINS.read_text(encoding='utf-8'))
    for row in rows:
        data = (Path(directory) / row['folder'] / row['path']).read_bytes()
        if hashlib.sha256(data).hexdigest() != row['sha256']:
            raise ValueError(f"pinned source mismatch: {row['folder']}/{row['path']}")
    return len(rows)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--firmware-dir', type=Path, required=True)
    sub = p.add_subparsers(dest='command', required=True)
    s = sub.add_parser('lifetimes')
    s.add_argument('release')
    s.add_argument('scenario')
    s.add_argument('--output', type=Path)
    s = sub.add_parser('campaign', help='lifetime runs of every reference plus the declared sensitivity runs')
    s.add_argument('outdir', type=Path)
    s.add_argument('--jobs', type=int, default=4)
    s.add_argument('--set', choices=('references', 'capacity', 'sensitivity', 'stress', 'lmb', 'main-loop', 'all'),
                   default='all')
    s = sub.add_parser('evidence', help='assemble the three Part 4 evidence files from a completed campaign')
    s.add_argument('campaign', type=Path)
    s = sub.add_parser('main-loop')
    s.add_argument('release')
    s.add_argument('scenario')
    s.add_argument('--budget', type=int, default=40_000_000)
    s.add_argument('--lifetimes', type=Path, help='H->I lifetimes JSON of the same scenario (seeds the object history)')
    s.add_argument('--output', type=Path)
    s = sub.add_parser('lmb')
    s.add_argument('release')
    s.add_argument('scenario')
    s.add_argument('--output', type=Path)
    s = sub.add_parser('stress')
    s.add_argument('release')
    s.add_argument('scenario')
    s.add_argument('--lifetimes', type=Path, required=True, help='lifetimes JSON of the same scenario (display sizes)')
    s.add_argument('--only', nargs='*')
    s.add_argument('--output', type=Path)
    a = p.parse_args(argv)
    if a.command == 'evidence':
        write_evidence(build_evidence(a.campaign, a.firmware_dir))
        return
    if a.command == 'main-loop':
        lt = json.loads(a.lifetimes.read_text()) if a.lifetimes else None
        out = main_loop_run(a.firmware_dir, a.release, a.scenario, lifetimes=lt, budget=a.budget)
        text = json.dumps(out, sort_keys=True, indent=1, default=str)
        (a.output.write_text(text) if a.output else print(text))
        return
    if a.command == 'lmb':
        out = lmb_suite(a.firmware_dir, a.release, a.scenario)
        text = json.dumps(out, sort_keys=True, indent=1, default=str)
        (a.output.write_text(text) if a.output else print(text))
        return
    if a.command == 'campaign':
        print(json.dumps(run_campaign(a.firmware_dir, a.outdir, a.jobs, a.set), indent=1))
        return
    if a.command == 'stress':
        lt = json.loads(a.lifetimes.read_text())
        out = stress_suite(a.firmware_dir, a.release, a.scenario, display_summary(lt), a.only)
        text = json.dumps(out, sort_keys=True, indent=1, default=str)
        (a.output.write_text(text) if a.output else print(text))
    if a.command == 'lifetimes':
        out = lifetime_run(a.firmware_dir, a.release, a.scenario)
        text = json.dumps(out, sort_keys=True, indent=1, default=str)
        (a.output.write_text(text) if a.output else print(text))


if __name__ == '__main__':
    main()
