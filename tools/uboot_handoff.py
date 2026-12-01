#!/usr/bin/env python3
"""Guarded continuation of original U-Boot instructions from the verified checkpoint I to the legacy Linux entry
(PR #10 closeout, work package B).

The representative scenario is Koriki v1.0, SD2 reference, modeled 256 MiB. ``handoff_run`` replays the verified
checkpoint I (``uboot_relocation.replay``), releases it through the ``ContinuationGuard`` and executes the original
command loop and ``bootm`` with no intercepted function, injected state or replacement routine. The only inputs are
the declared emulation models of the replayed runtime (DRAM, MMC/SD with immediate DMA, UART, timers and the
modeled peripheral responses listed in the relocation evidence ``LIMITS``).

The continuation stops cleanly *before* the first instruction at the kernel entry address taken from the legacy
image header (``stop_at``); a guard stop anywhere else (an unmodeled MMIO read, an exception, a write outside RAM,
execution outside the relocated text, the block budget) is the terminal and is recorded as such. No Linux
instruction is executed.

Observers (all through the guard): allocator operations seeded with the H->I history, every CPU store inside the
heap arena (``ArenaWrites``) and below it (``OutsideArenaWrites`` against the declared loads plus the FDT in-place
growth area), DMA destinations, entries of the LMB, FDT and Linux-jump landmarks (``uboot-static-analysis.json``).

At the boundary it records the observed handoff state: the core registers, CPSR (mode, Thumb, IRQ/FIQ masks), CP15
(SCTLR M/C/I, VBAR, TTBR0), banked registers, the device tree at r2 (header, reservation map, /chosen, /memory),
the kernel and initrd bytes in memory against the card files, the final LMB table, the heap state, the MMIO
registers written during the continuation and the pending DMA queue. ``compare_with_pr9`` reconciles the result
with the bounded PR #9 handoff reference (``unified-boot-chain.json``).
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

from unicorn import UC_HOOK_MEM_WRITE

sys.path.insert(0, str(Path(__file__).resolve().parent))
import continuation_policy as cpolicy  # noqa: E402
import uboot_allocator as alloc  # noqa: E402
import uboot_memory as mem  # noqa: E402

reloc = mem.reloc
FORMAT = 1
FDT_PAD = 0x3000             # U-Boot in-place FDT growth (fdt_pad, PR #9 ramdisk_fdt_policy) declared for observation
LANDMARKS = ('image_setup_linux', 'ramdisk_placement', 'fdt_placement', 'shrink', 'fdt_fixups', 'vendor_fixup',
             'reserve_input_fdt', 'linux_cleanup', 'linux_jump', 'arch_lmb_reserve')


def _uimage(blob):
    magic, hcrc, ts, size, load, ep, dcrc, os_, arch, typ, comp = struct.unpack('>7I4B', blob[:32])
    return dict(magic=magic, size=size, load=load, entry=ep, os=os_, arch=arch, type=typ, compression=comp,
                name=blob[32:64].rstrip(b'\0').decode('latin-1'))


def _fdt(read, address):
    """Header, reservation map and the /chosen and /memory nodes of the blob at ``address``."""
    import boot_chain
    head = read(address, 40)
    magic, total, off_struct, off_strings, off_rsv, version, _, _, size_strings, size_struct = struct.unpack('>10I',
                                                                                                         head)
    if magic != boot_chain.FDT_MAGIC or not 40 <= total <= 0x100000:
        return dict(address=address, valid=False, magic=magic)
    blob = read(address, total)
    rsv, cursor = [], off_rsv
    while cursor + 16 <= total:
        a, n = struct.unpack_from('>QQ', blob, cursor)
        if not (a or n):
            break
        rsv.append([a, n])
        cursor += 16
    nodes = dict(boot_chain._fdt_nodes(blob))
    return dict(address=address, valid=True, totalsize=total, version=version, sha256=hashlib.sha256(blob).hexdigest(),
                memreserve=rsv, chosen=nodes.get('/chosen', {}), memory=nodes.get('/memory', {}),
                struct_block=[off_struct, off_struct + size_struct], strings_block=[off_strings, off_strings + size_strings],
                data_end=max(off_struct + size_struct, off_strings + size_strings, off_rsv + 16 * (len(rsv) + 1)),
                aligned_extent_4k=(total + 0xfff) & ~0xfff)


def handoff_run(directory, release='koriki-v1.0', scenario='sd2-reference', lifetimes=None, budget=80_000_000):
    """Continue the original instructions from checkpoint I to the Linux entry (see the module docstring)."""
    import uboot_lmb as L
    rec = mem.committed_record(release, scenario, mem.I)
    static_doc = json.loads(reloc.static.EVIDENCE.read_text())
    landmarks = static_doc['executables'][static_doc['releases'][release]['payload_sha256']]['linux']
    loads = mem.expected_loads(release, scenario)
    by_file = {l['file'].lower(): l for l in loads if l['present']}
    kernel_load, dtb_load = by_file['uimage'], by_file['kernel.dtb']
    # The DTB is edited in place by the FDT fixups (mutable) and may grow by FDT_PAD (a declared write window).
    observe = [dict(l, mutable=True) if l is dtb_load else l for l in loads] + [
        dict(file='kernel.dtb (in-place growth)', address=dtb_load['address'] + dtb_load['size'], size=FDT_PAD,
             sha256=None, present=True, window=True)]
    with reloc.replay(directory, release, scenario, mem.I, rec['sha256']) as (rt, record):
        untouched = []

        def read(a, n):
            # Page by page: modeled DRAM is mapped on first access, so an unmapped page was never touched by the
            # firmware or DMA. It reads as zero (the loader's zero-filled page) and is recorded, not hidden.
            from unicorn import UcError
            out, cursor = bytearray(), a
            while cursor < a + n:
                step = min(a + n, (cursor | 0xfff) + 1) - cursor
                try:
                    out += rt.h.uc.mem_read(cursor, step)
                except UcError:
                    untouched.append([cursor, cursor + step])
                    out += bytes(step)
                cursor += step
            return bytes(out)
        disc, g = mem.allocator_layout(rt)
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
            seeded = dict(objects=len(obs.lifetimes.objects), live=len(obs.lifetimes.live))
        writes = mem.FastArenaWrites(obs, g['mem_malloc_brk'])
        outside = mem.OutsideArenaWrites(rt, observe)
        named = {rt.rt(a): n for n, a in lmb.items()}
        for name in LANDMARKS:
            if isinstance(landmarks.get(name), int):
                named[rt.rt(landmarks[name])] = name
        calls = mem.CallLog(rt, named, limit=4096)
        dma = mem.DmaLog(rt, obs)
        mmio_before = set(rt.h.written_mmio)
        console_start = len(rt.console)
        # The kernel entry is the legacy header's entry field of the file the configuration loads. It is read from
        # the card file declared by the PR #9 model, never from the emulated memory, so the stop does not depend on
        # the continuation it bounds.
        entry = int(json.loads(mem.UNIFIED_EVIDENCE.read_text())['scenarios'][release][scenario]['stages']
                    ['boot-files']['state']['kernel']['entry'], 16)
        policy = cpolicy.ContinuationPolicy(stop_at=(entry,), budget=budget,
                                            observers=tuple(obs.hooks()) + tuple(calls.hooks()) +
                                            ((UC_HOOK_MEM_WRITE, writes.on_write, arena[0], arena[1] - 1),
                                             (UC_HOOK_MEM_WRITE, outside.on_write, 0, arena[0] - 1)),
                                            dma_observers=(dma,), name='pr10-linux-handoff')
        guard = rt.release_for_continuation(policy)
        terminal = guard.run()
        h = rt.h
        cpu = reloc.cpu_state(h, banked=True)
        cpsr = cpu['cpsr']
        sctlr = cpu['cp15']['sctlr'] or 0
        state = dict(pc=h.reg('pc'), registers={f'r{i}': h.reg(f'r{i}') for i in range(13)},
                     sp=h.reg('sp'), lr=h.reg('lr'), cpsr=cpsr, mode=cpsr & 0x1f, thumb=bool(cpsr & 0x20),
                     irq_masked=bool(cpsr & 0x80), fiq_masked=bool(cpsr & 0x40), abort_masked=bool(cpsr & 0x100),
                     sctlr=sctlr, mmu=bool(sctlr & 1), dcache=bool(sctlr & 4), icache=bool(sctlr & 0x1000),
                     branch_prediction=bool(sctlr & 0x800), high_vectors=bool(sctlr & 0x2000),
                     cp15=cpu['cp15'], banked=cpu['banked'])
        reached = terminal['outcome'] == 'continuation-boundary' and h.reg('pc') == entry
        boundary = dict(reached_linux_entry=reached, entry=entry)
        if reached:
            r2 = state['registers']['r2']
            boundary['fdt'] = _fdt(read, r2)
            kh = _uimage(read(kernel_load['address'], 64))
            boundary['kernel_header'] = kh
            payload = read(kernel_load['address'] + 64, kh['size'])
            boundary['kernel_payload'] = dict(address=kernel_load['address'] + 64, size=kh['size'],
                                              sha256=hashlib.sha256(payload).hexdigest(),
                                              zimage_magic=struct.unpack_from('<I', payload, 0x24)[0] == 0x016F2818,
                                              zimage_start_end=list(struct.unpack_from('<II', payload, 0x28)))
            initrd = boundary['fdt'].get('chosen', {}) if boundary['fdt'].get('valid') else {}
            boundary['initrd_from_chosen'] = dict(start=initrd.get('linux,initrd-start'),
                                                  end=initrd.get('linux,initrd-end'))
            rd = by_file.get('ramdisk.img')
            if rd:
                data = read(rd['address'], rd['size'])
                boundary['ramdisk_file_in_memory_sha256'] = hashlib.sha256(data).hexdigest()
                boundary['ramdisk_file_matches'] = boundary['ramdisk_file_in_memory_sha256'] == rd['sha256']
        init = next((c for c in calls.rows if c['function'] == 'lmb_init'), None)
        if init is not None:
            table = read(init['args'][0], L.LMB_SIZE)
            boundary['lmb'] = dict(address=init['args'][0], table=L.decode(table))
        values, hstate, findings = mem.read_allocator(rt, g)
        boundary['heap'] = dict(findings=findings, reconciliation=alloc.reconcile(hstate, obs.lifetimes)
                                if seeded else None, live_objects=len(obs.lifetimes.live), brk=hstate['summary']['brk'])
        boundary['untouched_pages_read'] = mem._merge(untouched)
        boundary['pending_dma'] = len(getattr(rt, 'pending_dma', []) or [])
        boundary['mmio_written_during_continuation'] = sorted(set(h.written_mmio) - mmio_before)
        boundary['mmio_written_ever'] = sorted(h.written_mmio)      # every MMIO word written since cold boot
        sp_top = rt.prediction['sp']
        declared = [(l['address'], l['address'] + l['size'], l['file']) for l in observe if l['present']]
        for row in dma.rows:
            lo, hi = row['destination'], row['end']
            name = next((n for a, b, n in declared if a <= lo and hi <= b), None)
            row['destination_class'] = ('live-heap-object' if row['destination_object'] is not None else
                                        'svc-stack-at-or-above-sp' if row['sp'] <= lo and hi <= sp_top else
                                        'relocated-bss' if rt.dest + rt.copy_len <= lo and hi <= rt.dest + rt.extent else
                                        'inside-arena-not-a-live-object' if arena[0] <= lo < arena[1] else
                                        f'expected-payload:{name}' if name else 'unexpected-dma')
        arena_summary = writes.summary()
        outside_summary = outside.summary()
        display = mem.display_summary(lifetimes) if lifetimes is not None else None
        check = mem.check_command_loop_accesses(read_range(read), observe, dma.rows, outside_summary, arena_summary,
                                                display, {})
        summary = rt.end_continuation()
        check['guard_violation_count'] = summary.get('violation_count', 0)
        return dict(format=FORMAT, release=release, scenario=scenario, classification='reference-continuation',
                    start_checkpoint=dict(name=mem.I, sha256=rec['sha256']), seeded_history=seeded,
                    model_inputs='declared runtime models of the replayed checkpoint (uboot-relocation.json LIMITS); '
                                 'no intercepted function, injected state or replacement routine',
                    terminal=dict(terminal), guard=summary, cpu_at_terminal=state, boundary=boundary,
                    arena_writes=arena_summary, writes_below_arena=outside_summary, access_check=check,
                    console=rt.console[console_start:].decode('latin-1')[-6000:],
                    calls=calls.rows, call_counts=dict(calls.counts), call_rows_omitted=calls.omitted,
                    allocator=obs.summary(), dma=dma.rows)


def read_range(read):
    return lambda lo, hi: read(lo, hi - lo)


def compare_with_pr9(result):
    """Reconcile the continuous result with the bounded PR #9 reference (transferred-state image_setup_linux and
    boot_jump_linux with modeled environment, LMB and board data)."""
    doc = json.loads(mem.UNIFIED_EVIDENCE.read_text())
    stages = doc['scenarios'][result['release']][result['scenario']]['stages']
    dt, le = stages['device-tree']['state'], stages['linux-entry']['state']
    b, cpu = result['boundary'], result['cpu_at_terminal']
    if not b.get('reached_linux_entry'):
        return dict(comparable=False)
    fdt = b['fdt']
    rows = [
        ('entry pc', int(le['pc'], 16), cpu['pc']),
        ('r0', le['r0'], cpu['registers']['r0']),
        ('r1', le['r1'], cpu['registers']['r1']),
        ('r2 (FDT)', int(le['r2'], 16), cpu['registers']['r2']),
        ('mode', int(le['mode'], 16), cpu['mode']),
        ('thumb', le['thumb'], cpu['thumb']),
        ('irq/fiq masked', le['irq_fiq_masked'], cpu['irq_masked'] and cpu['fiq_masked']),
        ('mmu', le['mmu'], cpu['mmu']),
        ('dcache', le['dcache'], cpu['dcache']),
        ('icache', le['icache'], cpu['icache']),
        ('fdt totalsize', dt['fdt_totalsize_after'], fdt.get('totalsize')),
        ('fdt sha256', dt['fdt_sha256_after'], fdt.get('sha256')),
        ('memreserve', [[int(a, 16), int(n, 16)] for a, n in dt['dt_memreserve']], fdt.get('memreserve')),
        ('/chosen bootargs', dt['dt_chosen'].get('bootargs'), fdt.get('chosen', {}).get('bootargs')),
        ('initrd start', dt['initrd_start'], (fdt.get('chosen', {}).get('linux,initrd-start') or [None])[0]),
        ('initrd end', dt['initrd_end'], (fdt.get('chosen', {}).get('linux,initrd-end') or [None])[0]),
        ('/memory reg', dt['dt_memory_reg'], fdt.get('memory', {}).get('reg')),
    ]
    out = [dict(item=name, pr9=a, continuous=c, equal=a == c) for name, a, c in rows]
    return dict(comparable=True, rows=out, all_equal=all(r['equal'] for r in out))


EVIDENCE = mem.ROOT / 'evidence/firmware/uboot-linux-handoff.json'
ZIMAGE_HEADROOM = 0x10000      # zImage decompressor stack + malloc area appended after its relocated copy (analytical)
LINUX_PGDIR = (0x4000, 0x8000)  # ARM swapper_pg_dir = PAGE_OFFSET + TEXT_OFFSET - 16 KiB (non-LPAE), physical


# Regions that must not overlap at the Linux entry, selected by their exact row names.
EXCLUSIVE_ROWS = ('zImage decompression workspace (self-relocated decompressor + stack/malloc)',
                  'initrd payload (/chosen linux,initrd-start/end)', 'device tree (final totalsize)')


def exclusive_overlaps(rows):
    """Pairs of ``EXCLUSIVE_ROWS`` whose half-open intervals overlap. Every exclusive row must be present."""
    exclusive = [r for r in rows if r['item'] in EXCLUSIVE_ROWS]
    if sorted(r['item'] for r in exclusive) != sorted(EXCLUSIVE_ROWS):
        raise ValueError('placement table lacks an exclusive row')
    overlaps = []
    for i, a in enumerate(exclusive):
        for c in exclusive[i + 1:]:
            if a['start'] < c['end'] and c['start'] < a['end']:
                overlaps.append([a['item'], c['item']])
    return overlaps


def placement(result):
    """Implementation-oriented placement table derived from the observed boundary. Each row states its evidence
    class: ``firmware-execution`` (observed at the boundary), ``analytical`` (derived from observed values and the
    upstream ARM boot protocol) or ``model-dependent``."""
    b, cpu = result['boundary'], result['cpu_at_terminal']
    unified = json.loads(mem.UNIFIED_EVIDENCE.read_text())['scenarios'][result['release']][result['scenario']]
    files = unified['stages']['boot-files']['state']
    decompressed = files['intervals']['zimage_decompressed_size']
    kh, kp, fdt = b['kernel_header'], b['kernel_payload'], b['fdt']
    rd = next(f for f in files['images'] if f['filename'].lower() == 'ramdisk.img')
    rd_start = int(b['initrd_from_chosen']['start'][0], 16)
    rd_end = int(b['initrd_from_chosen']['end'][0], 16)
    reserved = b['lmb']['table']['reserved']['regions']
    relocated_copy_end = kp['address'] + decompressed + kp['size'] + ZIMAGE_HEADROOM
    rows = [
        dict(item='legacy kernel container (uImage, 64-byte header)', start=kp['address'] - 64,
             end=kp['address'] + kp['size'], evidence='firmware-execution',
             note=f"loaded by fatload to {kp['address'] - 64:#x}; used in place (XIP: load = entry = {kh['entry']:#x})"),
        dict(item='kernel payload (zImage) and entry', start=kp['address'], end=kp['address'] + kp['size'],
             evidence='firmware-execution', note=f"pc = {cpu['pc']:#x}; A32; zImage magic present"),
        dict(item='decompressed kernel extent', start=kp['address'], end=kp['address'] + decompressed,
             evidence='analytical', note=f'bounded gunzip of the payload (PR #9): {decompressed:#x} bytes'),
        dict(item='zImage decompression workspace (self-relocated decompressor + stack/malloc)',
             start=kp['address'], end=relocated_copy_end, evidence='analytical',
             note='zImage at its own decompression address relocates past the decompressed end before '
                  'decompressing (arch/arm/boot/compressed/head.S); headroom is an upper-bound allowance'),
        dict(item='Linux initial page table (swapper_pg_dir)', start=LINUX_PGDIR[0], end=LINUX_PGDIR[1],
             evidence='analytical', note='TEXT_OFFSET 0x8000 places it 16 KiB below the kernel'),
        dict(item='initrd container (legacy RAM disk image)', start=rd_start - 64, end=rd_start + rd['size'] - 64,
             evidence='firmware-execution', note='used in place (initrd_high = 0xffffffff)'),
        dict(item='initrd payload (/chosen linux,initrd-start/end)', start=rd_start, end=rd_end,
             evidence='firmware-execution', note='also an FDT /memreserve/ entry and an LMB reservation'),
        dict(item='device tree (final totalsize)', start=fdt['address'], end=fdt['address'] + fdt['totalsize'],
             evidence='firmware-execution', note=f"r2 = {cpu['registers']['r2']:#x}; written data ends at +{fdt['data_end']:#x}"),
        dict(item='device tree self-reservation (/memreserve/)', start=fdt['memreserve'][0][0],
             end=fdt['memreserve'][0][0] + fdt['memreserve'][0][1], evidence='firmware-execution',
             note='shrink-helper size; does not cover the final +0x80 bytes'),
        dict(item='device tree in-place growth allowance (U-Boot LMB)', start=fdt['address'],
             end=fdt['address'] + 0x6dcf + FDT_PAD, evidence='firmware-execution',
             note='"Using Device Tree in place ... end" from the console'),
    ]
    rows += [dict(item='U-Boot LMB reservation at handoff', start=lo, end=lo + n, evidence='firmware-execution',
                  note='bootm LMB table at the Linux entry') for lo, n in reserved]
    for r in rows:
        r['size'] = r['end'] - r['start']
    return dict(rows=rows, overlaps_between_kernel_workspace_initrd_and_fdt=exclusive_overlaps(rows),
                fdt_reservation_gap=[fdt['memreserve'][0][0] + fdt['memreserve'][0][1],
                                     fdt['address'] + fdt['totalsize']],
                fdt_gap_written=any(lo < fdt['address'] + fdt['totalsize'] and fdt['address'] + 0x7000 < hi
                                    for lo, hi in result['writes_below_arena'].get('payload:kernel.dtb (in-place growth)',
                                                                                   {}).get('spans', [])),
                fdt_gap_untouched_pages=b['untouched_pages_read'])


def build_evidence(directory, release='koriki-v1.0', scenario='sd2-reference'):
    """Fresh H->I lifetime run, then the handoff continuation seeded with it; one deterministic document."""
    lifetimes = json.loads(json.dumps(mem.lifetime_run(directory, release, scenario), default=str))
    result = json.loads(json.dumps(handoff_run(directory, release, scenario, lifetimes=lifetimes), default=str))
    result['pr9_reconciliation'] = compare_with_pr9(result)
    result['placement'] = placement(result) if result['boundary'].get('reached_linux_entry') else None
    result['h_to_i_lifetimes_sha256'] = mem.result_digest(lifetimes)
    return result


def evidence_bytes(doc):
    return (json.dumps(doc, sort_keys=True, indent=1, default=str) + '\n').encode()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--firmware-dir', type=Path, required=True)
    p.add_argument('--release', default='koriki-v1.0')
    p.add_argument('--scenario', default='sd2-reference')
    p.add_argument('--lifetimes', type=Path, help='H->I lifetimes JSON (uboot_memory.py lifetimes) to seed history')
    p.add_argument('--budget', type=int, default=80_000_000)
    p.add_argument('--output', type=Path)
    p.add_argument('--evidence', action='store_true', help=f'fresh H->I + handoff; write {EVIDENCE.name}')
    a = p.parse_args(argv)
    if a.evidence:
        EVIDENCE.write_bytes(evidence_bytes(build_evidence(a.firmware_dir, a.release, a.scenario)))
        return
    lt = json.loads(a.lifetimes.read_text()) if a.lifetimes else None
    out = handoff_run(a.firmware_dir, a.release, a.scenario, lifetimes=lt, budget=a.budget)
    out = json.loads(json.dumps(out, default=str))
    out['pr9_reconciliation'] = compare_with_pr9(out)
    out['placement'] = placement(out) if out['boundary'].get('reached_linux_entry') else None
    text = json.dumps(out, sort_keys=True, indent=1, default=str)
    (a.output.write_text(text) if a.output else print(text))


if __name__ == '__main__':
    main()
