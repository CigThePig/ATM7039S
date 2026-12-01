#!/usr/bin/env python3
"""Firmware-backed expected capture: original U-Boot -> diag-2 entry -> diag-2 under the declared models.

    python baremetal/diag/handoff.py --firmware-dir DIR [--profile full] [--write-expected]

Local only (needs the pinned Koriki v1.0 image; tools/acquire_firmware.py). Two parts, reported separately:

1. Acceptance (original firmware instructions, emulated): baremetal/uboot_accept.py's method with the diag-2
   image in place of /uImage: fresh verified replay to checkpoint I, standard ContinuationGuard, declared card
   overlay, the stock command loop runs bootm and jumps to 0x8000. Recorded: console, CPU at the boundary, image
   bytes in memory, MMIO written during the continuation.
2. Expected capture (our payload, isolated): the machine state at the boundary becomes an emulate.py scenario —
   entry registers and banked registers from the CPU, CP15 values the runtime model holds, the DTB / kinfo /
   SRAM bytes in emulated memory, every MMIO word the runtime model holds, and the PMIC register file the loader
   and U-Boot left in the model. Registers the model has no value for are reported as *unmodelled*, never
   invented. emulate.py then runs the payload against that scenario.

Committed result (--write-expected): baremetal/diag/expected-capture.json with the decoded expected records,
blob digests and parsed DTB fields. No firmware bytes are committed (the DTB is represented by its SHA-256 and
parsed properties only). Nothing here is a hardware observation.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import capture_format as cf  # noqa: E402
import emulate  # noqa: E402
import inventory  # noqa: E402
import uboot_accept as ua  # noqa: E402

EXPECTED = HERE / 'expected-capture.json'
FIRMWARE_CP15 = ('sctlr', 'ttbr0', 'dacr', 'vbar')     # written by the original U-Boot (mmu_setup, relocation)


def boundary_state(directory, image, budget=80_000_000):
    """Run the original U-Boot to the payload entry with `image` as /uImage; return (acceptance, scenario)."""
    import continuation_policy as cpolicy
    import uboot_memory as mem
    reloc = mem.reloc
    release, scenario = 'koriki-v1.0', 'sd2-reference'
    rec = mem.committed_record(release, scenario, mem.I)
    with reloc.replay(directory, release, scenario, mem.I, rec['sha256']) as (rt, record):
        mmio_before = rt.mmio_rows.copy()
        console_start = len(rt.console)
        policy = cpolicy.ContinuationPolicy(stop_at=(ua.ENTRY,), budget=budget, name='pr11-diag2-handoff')
        guard = rt.release_for_continuation(policy)
        card = rt.sd[rt.boot_slot].card
        overlay, layout = ua.overlay_for(card.disk, image)
        card.disk = overlay
        terminal = guard.run()
        h = rt.h
        reached = terminal['outcome'] == 'continuation-boundary' and h.reg('pc') == ua.ENTRY
        cpu = reloc.cpu_state(h, banked=True)
        in_memory = bytes(h.uc.mem_read(ua.UIMAGE_ADDRESS, len(image)))
        console = rt.console[console_start:].decode('latin-1')
        mmio_events = ua.continuation_mmio_writes(mmio_before, rt.mmio_rows)
        mmio_written = sorted({r['address'] for r in mmio_events})
        regs = dict(h.regs)
        pmic_regs = dict(h.pmic.regs)

        unmapped = []

        def mem_bytes(a, n, fill=False):
            """Bytes the model holds. With fill=True, pages the model never mapped (memory no firmware instruction
            touched, e.g. FDT free space after the fixups) read as zero and are listed in ``unmapped``."""
            try:
                return bytes(h.uc.mem_read(a, n))
            except Exception:              # noqa: BLE001 - unmapped in the model
                if not fill:
                    return None
            out = bytearray()
            p = a
            while p < a + n:
                step = min(0x1000 - (p & 0xfff), a + n - p)
                try:
                    out += h.uc.mem_read(p, step)
                except Exception:          # noqa: BLE001
                    out += bytes(step)
                    unmapped.append([p, step])
                p += step
            return bytes(out)
        r2 = cpu['r2']
        hdr = mem_bytes(r2, 40)
        total = struct.unpack('>I', hdr[4:8])[0] if hdr and hdr[:4] == b'\xd0\x0d\xfe\xed' else 0
        blobs = {'dtb': (r2, mem_bytes(r2, total, fill=True) if total else None), 'kinfo': (0x0fb00000, mem_bytes(0x0fb00000, 0x388)),
                 'afi': (0xb4060300, mem_bytes(0xb4060300, 0x10)), 'ini': (0xb4062400, mem_bytes(0xb4062400, 0x400)),
                 'bootcode': (0xb4064c00, mem_bytes(0xb4064c00, 0x80))}
        summary = rt.end_continuation()
    acceptance = dict(
        classification='emulated original-firmware acceptance of the diag-2 image (not a hardware observation)',
        start_checkpoint=dict(name=mem.I, sha256=rec['sha256'], fresh_replay=True),
        image_sha256=hashlib.sha256(image).hexdigest(), overlay=overlay.identity, layout=layout,
        terminal=dict(terminal), reached_payload_entry=reached, image_in_memory_matches=in_memory == image,
        mmio_written_during_continuation=mmio_written, mmio_write_events=mmio_events,
        unexpected_mmio_writes=[r for r in mmio_events if r['purpose'] == 'requires review'],
        guard=dict(violations=summary.get('violation_count')),
        cpu={k: v for k, v in cpu.items() if k != 'cp15'}, cp15=cpu['cp15'], console=console[-2500:])
    banked = cpu.get('banked', {})
    entry = {f'r{i}': cpu[f'r{i}'] for i in range(13)}
    entry.update(sp=cpu['sp'], lr=cpu['lr'], cpsr=cpu['cpsr'], spsr=cpu['spsr'])
    # Only CP15 registers the original firmware itself programs (U-Boot cache/MMU setup and cleanup). Every other
    # value in the PR #10 machine is the emulator's power-on default (e.g. its MIDR is Unicorn's Cortex-A15) and
    # is therefore *not* a prediction.
    cp15 = {k: v for k, v in (cpu['cp15'] or {}).items() if v is not None and k in FIRMWARE_CP15}
    ram = [dict(address=a, data=d.hex()) for a, d in blobs.values() if d]
    scenario = dict(name='firmware-backed koriki-v1.0 sd2-reference at the diag-2 entry',
                    classification='emulated: original U-Boot state under the PR #10 models; CP15/MMIO/PMIC values '
                                   'only where the model holds one (others reported as unmodelled)',
                    entry=entry, banked=banked, cp15=cp15,
                    mmio={a: v for a, v in regs.items() if 0xb0000000 <= a < 0xb4000000},
                    mmio_counters={0xb0168010: 24000 * 10},
                    ram=ram, pmic=dict(regs=pmic_regs, default=None, unmodelled_is_nack=False),
                    faults=dict(abort=[], undef=[], async_abort=False),
                    unmodelled_ram_zero_filled=unmapped)
    acceptance['unmodelled_ram_zero_filled'] = unmapped
    return acceptance, scenario, blobs


def expected_document(acceptance, result, parsed, blobs, profile):
    inv = inventory.document()
    ms = {m['id']: m for m in inv['measurements']}
    recs = []
    for r in parsed['records']:
        m = ms[r['id']]
        addr = m.get('address')
        provenance = 'payload-internal'
        if m['kind'] == 'entry':
            provenance = 'emulated CPU state at the boundary (original U-Boot instructions)'
        elif m['kind'] == 'cp15':
            provenance = ('runtime model CP15 value' if r['id'] not in result['unmodelled_cp15'] else
                          'UNMODELLED (emulator returned 0; no prediction)')
        elif m['kind'] == 'mmio':
            provenance = ('runtime model register word' if addr not in result['unmodelled_mmio'] else
                          'UNMODELLED (no prediction)')
        elif m['kind'] == 'pmic':
            # A register the PR #10 PMIC model does not hold reads as 0 here (unmodelled_is_nack=False): never a
            # prediction, so the comparison must not count a physical 0 as an exact match.
            provenance = ('runtime PMIC model (loader/U-Boot writes and declared hypotheses)'
                          if m['pmic_reg'] not in result.get('unmodelled_pmic', []) else
                          'UNMODELLED (PMIC model holds no value; emulator returned 0; no prediction)')
        elif m['kind'] == 'blob':
            provenance = 'emulated memory at the boundary'
        recs.append(dict(id=r['id'], sample=r['sample'], status=r['status'], value=f'{r["raw"]:#010x}',
                         provenance=provenance))
    fdt = None
    dtb = next((b for b in parsed['blobs'] if b['id'] == 'ram.dtb' and b['length']), None)
    if dtb:
        f = cf.parse_fdt(dtb['data'])
        chosen = f['nodes'].get('/chosen', {})
        mem = {k: v for k, v in f['nodes'].items() if k.startswith('/memory')}
        fdt = dict(sha256=dtb['sha256'], totalsize=f['totalsize'], version=f['version'], reservations=f['reservations'],
                   chosen={k: (cf.text_prop(v) if k == 'bootargs' else v) for k, v in chosen.items()},
                   memory=mem, compatible=cf.text_prop(f['nodes'].get('/', {}).get('compatible', '')),
                   nodes=len(f['nodes']))
    return dict(
        schema_version=1, classification='EXPECTED (emulated) capture - not a physical observation',
        profile=profile, method='baremetal/diag/handoff.py: original U-Boot under the PR #10 models to the diag-2 '
                                'entry, then the diag-2 payload in emulate.py against that state',
        build_id=parsed['build_id'], inventory_tag=parsed['inventory_tag'],
        acceptance={k: v for k, v in acceptance.items() if k not in ('console',)},
        acceptance_console_tail=acceptance['console'][-1200:],
        emulation=dict(outcome=result['outcome'], violations=result['violations'], error=result['error'],
                       unmodelled_cp15=result['unmodelled_cp15'],
                       unmodelled_mmio=[f'{a:#010x}' for a in result['unmodelled_mmio']],
                       unmodelled_pmic=[f'{r:#04x}' for r in result.get('unmodelled_pmic', [])],
                       pmic_writes=[x for x in result['pmic_log'] if x[0] == 'w'],
                       capture_sha256_note='differs between runs only through the capture id/timestamps'),
        flags=parsed['flags'], records=recs,
        blobs=[{k: v for k, v in b.items() if k not in ('data',)} for b in parsed['blobs']],
        boundary_blob_sha256={k: (hashlib.sha256(d).hexdigest() if d else None) for k, (a, d) in blobs.items()},
        dtb=fdt)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--firmware-dir', type=Path, required=True)
    p.add_argument('--profile', choices=('full', 'readonly'), default='full')
    p.add_argument('--write-expected', action='store_true')
    p.add_argument('--scenario-out', type=Path, help='write the (firmware-derived, not committable) scenario JSON')
    a = p.parse_args(argv)
    image = (HERE / 'out' / f'diag2-{a.profile}.uimg').read_bytes()
    acceptance, scenario, blobs = boundary_state(a.firmware_dir, image)
    print(json.dumps({k: acceptance[k] for k in ('reached_payload_entry', 'image_in_memory_matches',
                                                  'mmio_written_during_continuation')}, indent=1))
    if a.scenario_out:
        a.scenario_out.write_text(json.dumps(scenario, default=lambda x: hex(x)) + '\n')
    result, capture, _, _ = emulate.run(a.profile, scenario)
    parsed = cf.parse_capture(capture)
    doc = expected_document(acceptance, result, parsed, blobs, a.profile)
    ok = acceptance['reached_payload_entry'] and acceptance['image_in_memory_matches'] and \
        acceptance['guard']['violations'] == 0 and not acceptance['unexpected_mmio_writes'] and not result['violations'] and result['error'] is None and \
        result['outcome'] in ('halted', 'power-off')
    doc['result'] = 'PASS' if ok else 'FAIL'
    text = json.dumps(doc, indent=1, sort_keys=True, default=str) + '\n'
    if a.write_expected and ok:
        EXPECTED.write_text(text)
        print(f'wrote {EXPECTED}')
    print(json.dumps(dict(result=doc['result'], outcome=result['outcome'], violations=result['violations'],
                          unmodelled_cp15=len(result['unmodelled_cp15']), unmodelled_mmio=len(result['unmodelled_mmio']),
                          records=len(doc['records']), dtb=doc['dtb'] and doc['dtb']['chosen']), indent=1))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
