#!/usr/bin/env python3
"""Audit of the declared peripheral reset and PMIC hypotheses, and bounded synthetic sensitivity experiments.

``audit``: for each of the 59 register-global reset hypotheses and 5 PMIC hypotheses, per executable family
(Koriki for the March family, stock-221203 for December), list the consuming linked instruction sites and runtime
slots recorded in committed evidence and classify each consuming load by a bounded static data-flow scan of the
following straight-line instructions (Capstone): whether the loaded value reaches a comparison or conditional
instruction (control flow), an address computation, a call argument, a store back to the same register
(read-modify-write) or another store. The scan stops at the first branch, call, or 24 instructions; it is a
static classification of the consuming site, not a proof of every downstream use.

``sensitivity``: re-executes a reference experiment with one alternative value for selected hypotheses
(``uboot_relocation.HYPOTHESIS_OVERRIDES``/``PMIC_OVERRIDES``) and compares control flow, runtime slots,
allocations, MMIO accesses and console output with the committed reference. These are synthetic sensitivity
experiments: they show what the firmware does *if* the register held that value, not what the hardware holds.

    python tools/hypothesis_audit.py audit --firmware-dir FW --output evidence/firmware/hypothesis-audit.json
    python tools/hypothesis_audit.py sensitivity --firmware-dir FW --jobs 4 --merge evidence/firmware/hypothesis-audit.json
"""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

FAMILY_RUNS = {'march': ('koriki-v1.0', 'sd2-reference'), 'december': ('stock-221203', 'sd2-reference')}

# Variants chosen from the audit: registers whose value reaches a comparison in a display, power or HDMI path, and
# the two PMIC ADC readings the firmware compares against thresholds. One value each, no Cartesian product.
SENSITIVITY = [
    dict(id='hdmi-hotplug-present', reset={0xb02c0054: 1 << 29},
         rationale='HDMI_CR bit 29 (hot-plug) set: the firmware compares it after its own store'),
    dict(id='pmic-wall-adapter', pmic={0x42: 0x0fff},
         rationale='ATC2603C WALLVADC full-scale: a wall adapter voltage instead of zero'),
    dict(id='pmic-battery-present', pmic={0x40: 0x0fff},
         rationale='ATC2603C BATVADC full-scale: a battery voltage instead of zero'),
    dict(id='gic-spi-enabled', reset={0xb0021180 + 4 * i: 0xffffffff for i in range(32)},
         rationale='GICD_ICENABLERn read as all-ones (enabled interrupts at entry): the only hypotheses whose value '
                   'reaches a comparison directly (slot 23, cmp r1, #0)'),
]


def payload(directory, release):
    import boot_chain as boot
    import uboot_analysis as static
    pin = next(row for row in json.loads((static.ROOT / 'evidence/firmware/acquisitions.json').read_text())
               if row.get('expanded_filename') == f'{release}.img')
    image, data = static.verified_image(Path(directory) / f'{release}.img', pin)
    return boot.Blob(data, int(image['entry'], 16), 'U-Boot payload')


def classify_site(ub, site, limit=24):
    """Follow the register loaded at ``site`` through straight-line code."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
    from capstone import CS_GRP_CALL, CS_GRP_JUMP, CS_GRP_RET
    from capstone.arm import ARM_OP_MEM, ARM_CC_AL, ARM_REG_PC
    md = Cs(CS_ARCH_ARM, CS_MODE_ARM)
    md.detail = True
    code = ub.data[ub.off(site):ub.off(site) + 4 * (limit + 1)]
    ins = list(md.disasm(code, site))
    if not ins or not ins[0].mnemonic.startswith('ldr'):
        return dict(site=hex(site), load=None, uses=['not-a-load'])
    load = ins[0]
    dest = load.operands[0].reg
    base = load.operands[1].mem.base if len(load.operands) > 1 and load.operands[1].type == ARM_OP_MEM else None
    live, uses, trail = {dest}, set(), []
    flags_from_value = False
    for i in ins[1:]:
        regs_read, regs_write = i.regs_access()
        reads = set(regs_read)
        if i.cc != ARM_CC_AL and flags_from_value and not (i.group(CS_GRP_JUMP) or i.group(CS_GRP_CALL)):
            uses.add('control-flow')                            # conditional execution decided by the value
        text = f'{i.mnemonic} {i.op_str}'
        if live & reads:
            trail.append(text)
            m = i.mnemonic
            jump = i.group(CS_GRP_JUMP) or i.group(CS_GRP_RET) or ARM_REG_PC in regs_write
            call = i.group(CS_GRP_CALL)
            if m.startswith(('cmp', 'cmn', 'tst', 'teq')) or getattr(i, 'update_flags', False):
                flags_from_value = True
                uses.add('control-flow')
            if m.startswith('str'):
                stored = i.operands[0].reg
                mem = i.operands[1].mem if len(i.operands) > 1 and i.operands[1].type == ARM_OP_MEM else None
                if mem is not None and mem.base in live and stored not in live:
                    uses.add('address')
                elif stored in live:
                    uses.add('read-modify-write' if mem is not None and mem.base == base else 'stored')
            elif not (jump or call) and any(op.type == ARM_OP_MEM and op.mem.base in live for op in i.operands):
                uses.add('address')
            elif not (jump or call):
                live |= set(regs_write)
        else:
            jump = i.group(CS_GRP_JUMP) or i.group(CS_GRP_RET) or ARM_REG_PC in set(regs_write)
            call = i.group(CS_GRP_CALL)
            live -= set(regs_write)
        if call:
            if live & {66, 67, 68, 69}:                          # r0-r3 hold the value at a call (capstone ids)
                uses.add('call-argument')
            uses.add('call-follows')
            break
        if not (live & reads) and (m_flags := (i.mnemonic.startswith(('cmp', 'cmn', 'tst', 'teq')) or
                                               getattr(i, 'update_flags', False))):
            flags_from_value = False                            # flags now come from something else
        if jump:
            if i.cc != ARM_CC_AL and flags_from_value:
                uses.add('control-flow')
            break
        if not live:
            break
    return dict(site=hex(site), load=f'{load.mnemonic} {load.op_str}', uses=sorted(uses) or ['no-use-in-window'],
                trail=trail[:6])


def slot_attribution(run):
    rows = {}
    for slot in run.get('runtime_schedule') or []:
        for key in (slot.get('mmio') or {}):
            op, _, address = key.partition(' ')
            if op == 'read':
                rows.setdefault(address, []).append(f"{slot['index']}:{slot['label']}")
    return rows


def audit(directory):
    import uboot_relocation as reloc
    doc = json.loads(reloc.EVIDENCE.read_bytes())
    out = dict(kind='hypothesis-audit', method=__doc__.split('\n\n')[1].replace('\n', ' '), families={})
    for family, (release, scenario) in FAMILY_RUNS.items():
        run = doc['releases'][release]['scenarios'][scenario]
        ub = payload(directory, release)
        slots = slot_attribution(run)
        used = (run.get('peripherals') or {}).get('hypotheses') or {}
        regs = {}
        for address, (name, rationale) in sorted(reloc.RESET_HYPOTHESES.items()):
            key = hex(address)
            sites = (used.get(key) or {}).get('consuming_sites') or []
            classified = [classify_site(ub, s) for s in sites]
            effects = sorted({u for c in classified for u in c['uses']})
            regs[key] = dict(name=name, value=0, width=32, declared_rationale=rationale,
                             scope='register-global (any read before the firmware stores to it); not site-restricted',
                             consumed=bool(sites), consuming_sites=classified, slots=sorted(set(slots.get(key, []))),
                             affects_control_flow='control-flow' in effects, affects_addresses='address' in effects,
                             read_modify_write_only=bool(effects) and set(effects) <= {'read-modify-write', 'stored'})
        pmic = {}
        transactions = (run.get('peripherals') or {}).get('pmic', {}).get('transactions') or []
        for reg, (name, value, consumer) in sorted(reloc.PMIC_HYPOTHESES.items()):
            reads = [t for t in transactions if t.get('kind') == 'read' and t.get('register') == [reg]]
            pmic[hex(reg)] = dict(name=name, value=value, width=16, declared_consumer=consumer,
                                  reads=len(reads), source='vendor atc2603c PMU driver register map (name only)',
                                  scope='answered by the PMIC model when no inherited or written value exists')
        out['families'][family] = dict(release=release, scenario=scenario, reset=regs, pmic=pmic,
                                       summary=dict(consumed=sum(r['consumed'] for r in regs.values()),
                                                    control_flow=sorted(k for k, r in regs.items()
                                                                        if r['affects_control_flow']),
                                                    address=sorted(k for k, r in regs.items() if r['affects_addresses']),
                                                    rmw_only=sum(r['read_modify_write_only'] for r in regs.values()),
                                                    not_consumed=sorted(k for k, r in regs.items() if not r['consumed'])))
    return out


def _sensitivity_job(task):
    directory, release, scenario, variant = task
    import uboot_relocation as reloc
    reloc.HYPOTHESIS_OVERRIDES.clear()
    reloc.HYPOTHESIS_OVERRIDES.update(variant.get('reset', {}))
    reloc.PMIC_OVERRIDES.clear()
    reloc.PMIC_OVERRIDES.update(variant.get('pmic', {}))
    result = json.loads(reloc.static.serial(reloc.observe(directory, release, scenario)))
    return variant['id'], release, result


def compare(reference, result):
    def slots(run):
        return [(s['index'], s['label'], s.get('outcome'), s.get('returned')) for s in run.get('runtime_schedule') or []]

    def mmio(run):
        return sorted(set(a['address'] if isinstance(a, dict) else a
                          for a in (run.get('peripherals') or {}).get('accesses', [])))

    ref_cp, new_cp = reference.get('checkpoints', {}), result.get('checkpoints', {})
    first_div = next((n for n in ('relocation-entry', 'monitor-copy-complete', 'relocation-fixups-complete',
                                  'relocated-continuation', 'relocated-bss-cleared', 'board-init-r-entry',
                                  'command-loop-entry')
                      if n in ref_cp and (n not in new_cp or new_cp[n]['block_trace_sha256'] !=
                                          ref_cp[n]['block_trace_sha256'])), None)
    ref_alloc, new_alloc = reference.get('allocator') or {}, result.get('allocator') or {}
    ref_console, new_console = reference.get('console', ''), result.get('console', '')
    return dict(
        terminal=result['terminal']['outcome'], reference_terminal=reference['terminal']['outcome'],
        blocks=result.get('blocks'), reference_blocks=reference.get('blocks'),
        control_flow_changed=result.get('block_trace_sha256') != reference.get('block_trace_sha256'),
        first_checkpoint_with_different_block_trace=first_div,
        mmio_trace_changed=result.get('mmio_trace_sha256') != reference.get('mmio_trace_sha256'),
        cpu_writes_changed=result.get('cpu_write_trace_sha256') != reference.get('cpu_write_trace_sha256'),
        slots_changed=[a for a, b in zip(slots(result), slots(reference)) if a != b][:8],
        slot_count=[len(slots(result)), len(slots(reference))],
        allocation_requests=[new_alloc.get('calls'), ref_alloc.get('calls')],
        terminal_detail={k: result['terminal'].get(k) for k in ('address', 'width', 'detail', 'linked_pc')
                         if result['terminal'].get(k) is not None},
        unfinished_slot=(result.get('unfinished_slot') or {}).get('label'),
        slots_completed=[len(result.get('runtime_schedule') or []), len(reference.get('runtime_schedule') or [])],
        new_mmio_addresses=sorted(set(mmio(result)) - set(mmio(reference)))[:16],
        console_changed=new_console != ref_console,
        console_lines_added=[line for line in new_console.splitlines() if line not in ref_console.splitlines()][:12],
        console_lines_removed=[line for line in ref_console.splitlines() if line not in new_console.splitlines()][:12])


def sensitivity(directory, jobs):
    import multiprocessing
    import uboot_relocation as reloc
    doc = json.loads(reloc.EVIDENCE.read_bytes())
    tasks = [(str(directory), release, scenario, v) for v in SENSITIVITY for release, scenario in FAMILY_RUNS.values()]
    rows = []
    ctx = multiprocessing.get_context('fork')
    with ctx.Pool(jobs, maxtasksperchild=1) as pool:
        for vid, release, result in pool.imap_unordered(_sensitivity_job, tasks):
            reference = doc['releases'][release]['scenarios']['sd2-reference']
            variant = next(v for v in SENSITIVITY if v['id'] == vid)
            rows.append(dict(id=vid, release=release, rationale=variant['rationale'],
                             overrides=dict(reset={hex(k): hex(v) for k, v in variant.get('reset', {}).items()},
                                            pmic={hex(k): hex(v) for k, v in variant.get('pmic', {}).items()}),
                             classification='synthetic sensitivity experiment (original instructions, alternative '
                                            'modeled value); not physical evidence',
                             comparison=compare(reference, result)))
            print(vid, release, rows[-1]['comparison']['terminal'], file=sys.stderr, flush=True)
    return sorted(rows, key=lambda r: (r['id'], r['release']))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('command', choices=('audit', 'sensitivity'))
    parser.add_argument('--firmware-dir', type=Path, default=os.getenv('ATM_FIRMWARE_DIR'))
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--merge', type=Path, help='add the sensitivity rows to an existing audit document')
    args = parser.parse_args()
    if not args.firmware_dir:
        parser.error('set ATM_FIRMWARE_DIR or pass --firmware-dir')
    if args.command == 'audit':
        doc = audit(args.firmware_dir)
    else:
        doc = json.loads(args.merge.read_text()) if args.merge else {}
        doc['sensitivity'] = sensitivity(args.firmware_dir, args.jobs)
    text = json.dumps(doc, indent=1, sort_keys=True) + '\n'
    target = args.output or args.merge
    if target:
        target.write_text(text)
    else:
        print(text, end='')


if __name__ == '__main__':
    main()
