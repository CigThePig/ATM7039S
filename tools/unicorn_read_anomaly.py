#!/usr/bin/env python3
"""Bounded investigation of the unreported unbacked read under firmware-enabled SCTLR.M (Unicorn 2.1.4).

Part 3's corrective review found that, with the explicit read bounds removed,
the Koriki ``runtime-out-of-bounds`` control reads ``0x10000100`` (beyond the
256 MiB modeled RAM) after the firmware enables the MMU and continues without
Unicorn calling the unmapped-memory callback, while a synthetic
identity-mapped MMU fixture does call it.

This tool replays the reference checkpoint I (the MMU is enabled by runtime
slot 2), records the translation state the firmware created, and runs one-
instruction probes on that live machine. Each probe executes ``ldr r2, [r1]``
from a scratch page and records whether the unmapped callback ran, whether a
read hook ran, the value loaded, and how emulation ended. Probes vary the
target address, SCTLR.M, the section descriptor and Unicorn's TLB mode. A
second part rebuilds the firmware's translation state (registers and the
relevant descriptors) in a fresh Unicorn instance to look for a minimal
reproduction.

Investigation only: the probes modify the replayed machine and are never
reference evidence. The output contains translation-table descriptors and
register values the firmware computed (numbers, not firmware bytes).

    python tools/unicorn_read_anomaly.py --firmware-dir FW --output evidence/firmware/unicorn-read-anomaly.json
"""
import argparse
import json
import os
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_INTR, UC_HOOK_MEM_READ, UC_HOOK_MEM_UNMAPPED,
                     UC_PROT_ALL)
from unicorn import arm_const as A

LDR_R2_R1 = 0xE5912000
B_SELF = 0xEAFFFFFE
SCRATCH = 0x00200000          # an identity-mapped DRAM page the reference never touches before I (checked)


def l1_index(va):
    return va >> 20


def decode_section(desc):
    kind = desc & 3
    row = dict(raw=hex(desc), kind={0: 'fault', 1: 'page-table', 2: 'section', 3: 'reserved'}[kind])
    if kind == 2:
        row.update(base=hex(desc & 0xfff00000), supersection=bool(desc & (1 << 18)), b=(desc >> 2) & 1,
                   c=(desc >> 3) & 1, xn=(desc >> 4) & 1, domain=(desc >> 5) & 0xf, ap=((desc >> 15) & 1) << 2 |
                   ((desc >> 10) & 3), tex=(desc >> 12) & 7, s=(desc >> 16) & 1, ng=(desc >> 17) & 1,
                   ns=(desc >> 19) & 1)
    return row


def probe(uc, target, *, read_hook=True, label='', runtime=None):
    """Execute one ldr from SCRATCH with r1 = target. Returns what happened. With ``runtime``, also the change in
    the inherited loader's unmapped-handler count and whether the target page joined the lazily mapped set."""
    before = (runtime.unmapped_calls, target & ~0xfff in runtime.h.dram_pages) if runtime is not None else None
    seen = dict(unmapped=[], read=[], intr=[])
    hooks = [uc.hook_add(UC_HOOK_MEM_UNMAPPED, lambda u, acc, a, s, v, x: seen['unmapped'].append(hex(a)) or False)]
    if read_hook:
        hooks.append(uc.hook_add(UC_HOOK_MEM_READ, lambda u, acc, a, s, v, x: seen['read'].append(hex(a)),
                                 begin=target, end=target + 3))
    hooks.append(uc.hook_add(UC_HOOK_INTR, lambda u, n, x: (seen['intr'].append(n), u.emu_stop())))
    uc.reg_write(A.UC_ARM_REG_R1, target)
    uc.reg_write(A.UC_ARM_REG_R2, 0xdeadbeef)
    error = None
    try:
        uc.emu_start(SCRATCH, SCRATCH + 4, count=1)
    except UcError as e:
        error = str(e)
    for h in hooks:
        uc.hook_del(h)
    loader = None
    if runtime is not None:
        loader = dict(inherited_unmapped_handler_calls=runtime.unmapped_calls - before[0],
                      page_mapped_before=before[1], page_mapped_after=target & ~0xfff in runtime.h.dram_pages)
    return dict(label=label, target=hex(target), unmapped_callback=seen['unmapped'], read_hook=seen['read'],
                inherited_loader=loader,
                exception=seen['intr'], emulator_error=error, r2=hex(uc.reg_read(A.UC_ARM_REG_R2)),
                pc=hex(uc.reg_read(A.UC_ARM_REG_PC)),
                reported=bool(seen['unmapped'] or seen['intr'] or error))


def tlb_flush(uc):
    """TLBIALL (c8, c7, 0) then the translation-block cache, as firmware maintenance would."""
    try:
        uc.cpr_write(15, 0, 8, 7, 0, 0, 0, 0)
    except UcError:
        pass
    uc.ctl_flush_tb()


def mapping_provenance(directory):
    """Replay the boot chain to startup checkpoint B and record every Unicorn map of a DRAM-window page at or above
    0x0ffff000, with the Python call chain that requested it (function names only)."""
    import traceback
    import uboot_startup as startup
    calls, original = [], Uc.mem_map

    def recording(self, address, size, perms=UC_PROT_ALL):
        if 0x0ffff000 <= address < 0x80000000:
            chain = [f'{Path(f.filename).stem}.{f.name}' for f in traceback.extract_stack(limit=12)[:-1]
                     if 'unicorn' not in f.filename]
            calls.append(dict(page=hex(address), size=hex(size), requested_by=chain[-4:]))
        return original(self, address, size, perms)
    Uc.mem_map = recording
    try:
        with startup.Release(directory, 'koriki-v1.0') as firmware:
            st, _ = firmware.execute(startup.SCENARIOS['sd2-reference'], through=startup.CHECKPOINTS[1])
            phase = getattr(st.h, 'phase', None)
            return dict(flat_limit=hex(st.h.flat_limit), maps=calls, loader_phase_at_B=phase,
                        page_0x10000000_in_dram_pages_at_B=0x10000000 in st.h.dram_pages)
    finally:
        Uc.mem_map = original


def firmware_part(directory):
    import uboot_relocation as reloc
    doc = json.loads(reloc.EVIDENCE.read_bytes())
    run = doc['releases']['koriki-v1.0']['scenarios']['sd2-reference']
    out = dict(scenario='koriki-v1.0/sd2-reference', checkpoint='command-loop-entry')
    with reloc.replay(directory, 'koriki-v1.0', 'sd2-reference', 'command-loop-entry',
                      run['checkpoints']['command-loop-entry']['sha256']) as (rt, record):
        h, uc = rt.h, rt.h.uc
        uc.hook_del(rt.sealed.pop('handle'))           # investigation: the runtime is not continued afterwards
        regs = reloc.cp15(h)
        out['cp15'] = {k: (hex(v) if v is not None else None) for k, v in regs.items()}
        out['capacity'] = hex(rt.capacity)
        out['regions_above_capacity'] = [[hex(b), hex(e), p] for b, e, p in sorted(uc.mem_regions())
                                         if b >= rt.capacity]
        out['dram_pages_at_or_above_capacity'] = [hex(p) for p in sorted(h.dram_pages) if p >= rt.capacity]
        ttbcr = regs['ttbcr'] or 0
        base = (regs['ttbr0'] or 0) & ~((1 << (14 - (ttbcr & 7))) - 1)
        out['translation_table'] = hex(base)
        descriptors = {}
        for va in (0x00000000, SCRATCH, 0x0ff00000, 0x0fffffff, 0x10000000, 0x10000100, 0x1ff00000, 0x7ff00000,
                   0x80000000, 0x90000000, 0xb0000000, 0xb4000000, 0xc0000000, 0xfff00000):
            addr = base + 4 * l1_index(va)
            desc = struct.unpack('<I', bytes(uc.mem_read(addr, 4)))[0]
            descriptors[hex(va)] = dict(descriptor_address=hex(addr), **decode_section(desc))
        out['descriptors'] = descriptors
        out['scratch_page_previously_mapped'] = SCRATCH in h.dram_pages
        h._map_flat(SCRATCH, 0x1000)
        saved = bytes(uc.mem_read(SCRATCH, 8))
        uc.mem_write(SCRATCH, struct.pack('<2I', LDR_R2_R1, B_SELF))
        probes = []
        for target, label in ((0x10000100, 'beyond RAM, MMU on (firmware control address)'),
                              (0x10000000, 'first byte beyond RAM, MMU on'),
                              (0x1ff00000, 'far beyond RAM, MMU on'),
                              (0x7ffff000, 'top of the DRAM window, MMU on'),
                              (0x90000000, 'unmapped high address, MMU on'),
                              (next(a for a in range(rt.capacity - 0x1000, 0, -0x1000) if a not in h.dram_pages),
                               'highest unmapped page below the RAM top, MMU on (lazy mapping path)')):
            probes.append(probe(uc, target, label=label, runtime=rt))
        probes.append(probe(uc, 0x10000100, read_hook=False, label='beyond RAM, MMU on, no read hook installed', runtime=rt))
        # The same load with the MMU disabled (flush so no stale translation is used).
        sctlr = regs['sctlr']
        uc.cpr_write(15, 0, 1, 0, 0, 0, 0, sctlr & ~1)
        tlb_flush(uc)
        probes.append(probe(uc, 0x10000100, label='beyond RAM, SCTLR.M cleared', runtime=rt))
        uc.cpr_write(15, 0, 1, 0, 0, 0, 0, sctlr)
        tlb_flush(uc)
        probes.append(probe(uc, 0x10000100, label='beyond RAM, MMU re-enabled after flush'))
        # Make the 0x100 section a translation fault.
        daddr = base + 4 * l1_index(0x10000100)
        old = bytes(uc.mem_read(daddr, 4))
        uc.mem_write(daddr, b'\0\0\0\0')
        tlb_flush(uc)
        probes.append(probe(uc, 0x10000100, label='section descriptor replaced by a fault descriptor'))
        # Normal memory attributes instead of the firmware's.
        desc = struct.unpack('<I', old)[0]
        normal = (desc & ~((7 << 12) | (1 << 3) | (1 << 2))) | (1 << 12) | (1 << 3) | (1 << 2)   # TEX=1 C=1 B=1
        strongly = desc & ~((7 << 12) | (1 << 3) | (1 << 2))                                     # TEX=0 C=0 B=0
        for value, label in ((normal, 'section as normal write-back memory'),
                             (strongly, 'section as strongly-ordered memory')):
            uc.mem_write(daddr, struct.pack('<I', value))
            tlb_flush(uc)
            probes.append(probe(uc, 0x10000100, label=label))
        uc.mem_write(daddr, old)
        tlb_flush(uc)
        out['probes'] = probes
        uc.mem_write(SCRATCH, saved)
    return out


def synthetic_part(firmware):
    """Rebuild the recorded translation state in a fresh Unicorn: RAM up to the recorded capacity (sparse), the
    recorded L1 descriptors for the probed sections, and the recorded TTBR0/TTBCR/DACR/SCTLR."""
    capacity = int(firmware['capacity'], 16)
    cp = {k: int(v, 16) if v else 0 for k, v in firmware['cp15'].items()}
    table = int(firmware['translation_table'], 16)
    results = []
    for variant in ('recorded descriptors', 'every section identity, recorded attributes',
                    'recorded state with the CPU model the loader uses',
                    'recorded descriptors plus the page mapped beyond capacity',
                    'MMU off, page mapped beyond capacity'):
        uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        if variant.endswith('loader uses'):
            try:
                uc.ctl_set_cpu_model(A.UC_CPU_ARM_CORTEX_A15)
            except (AttributeError, UcError):
                pass
        for page in sorted({table & ~0xfff, (table + 0x3fff) & ~0xfff, SCRATCH} |
                           set(range(table & ~0xfff, (table + 0x4000), 0x1000))):
            if page < capacity:
                try:
                    uc.mem_map(page, 0x1000, UC_PROT_ALL)
                except UcError:
                    pass
        ram_desc = int(firmware['descriptors'][hex(SCRATCH)]['raw'], 16)
        beyond = int(firmware['descriptors']['0x10000100']['raw'], 16)
        for i in range(4096):
            if variant.startswith('every'):
                d = (ram_desc if (i << 20) < capacity else beyond) & 0x000fffff | (i << 20)
            else:
                d = 0
                for va, row in firmware['descriptors'].items():
                    if int(va, 16) >> 20 == i:
                        d = int(row['raw'], 16)
                if (i << 20) == SCRATCH & 0xfff00000:
                    d = ram_desc
            uc.mem_write(table + 4 * i, struct.pack('<I', d))
        if 'page mapped beyond capacity' in variant:
            uc.mem_map(capacity, 0x1000, UC_PROT_ALL)
        uc.mem_write(SCRATCH, struct.pack('<2I', LDR_R2_R1, B_SELF))
        uc.reg_write(A.UC_ARM_REG_CPSR, 0x600001d3)
        for (crn, crm, opc2), key in (((2, 0, 0), 'ttbr0'), ((2, 0, 2), 'ttbcr'), ((3, 0, 0), 'dacr'),
                                      ((10, 2, 0), 'prrr'), ((10, 2, 1), 'nmrr'), ((1, 0, 0), 'sctlr')):
            value = cp[key] & ~1 if key == 'sctlr' and variant.startswith('MMU off') else cp[key]
            uc.cpr_write(15, 0, crn, crm, opc2, 0, 0, value)
        tlb_flush(uc)
        results.append(dict(variant=variant, sctlr=hex(uc.cpr_read(15, 0, 1, 0, 0, 0, 0)),
                            probe=probe(uc, 0x10000100, label=variant)))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--firmware-dir', type=Path, default=os.getenv('ATM_FIRMWARE_DIR'))
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not args.firmware_dir:
        parser.error('set ATM_FIRMWARE_DIR or pass --firmware-dir')
    from importlib.metadata import version
    fw = firmware_part(args.firmware_dir)
    fw['mapping_provenance'] = mapping_provenance(args.firmware_dir)
    doc = dict(kind='investigation', classification='emulator-behaviour investigation on a replayed machine '
                                                     '(modified by probes; not reference evidence)',
               unicorn=version('unicorn'), firmware=fw, synthetic=synthetic_part(fw))
    text = json.dumps(doc, indent=1, sort_keys=True) + '\n'
    if args.output:
        args.output.write_text(text)
    print(text, end='')


if __name__ == '__main__':
    main()
