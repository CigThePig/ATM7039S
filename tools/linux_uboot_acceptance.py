#!/usr/bin/env python3
"""Firmware-backed U-Boot acceptance of a candidate Linux device tree, and attribution of physical discrepancies.

    python tools/linux_uboot_acceptance.py --firmware-dir DIR baseline  --image UIMG [--out JSON] [--dtb-out FILE]
    python tools/linux_uboot_acceptance.py --firmware-dir DIR candidate --image UIMG --dtb DTB [--out JSON]

Local only: needs the pinned Koriki v1.0 image (tools/acquire_firmware.py). Method (PR #12 part 1):

1. Fresh verified replay of Koriki v1.0 SD2 (256 MiB) to checkpoint I (``uboot_relocation.replay``).
2. Standard ``ContinuationGuard`` with a stop at the legacy Linux entry 0x8000 (the method of
   baremetal/uboot_accept.py and baremetal/diag/handoff.py). The card is overlaid read-only: ``/uImage`` is
   replaced by ``--image`` and, in ``candidate`` mode, ``/kernel.dtb`` by ``--dtb`` (optionally ``/uEnv.txt`` by
   ``--uenv`` and ``/ramdisk.img`` by ``--ramdisk``). Every other byte, the rest of the environment and all
   firmware instructions are the original ones. Nothing is replaced in the
   firmware and no loop is skipped.
3. At the entry the final DTB at R2 is read from emulated memory and decoded by ``tools/fdt_tool.py`` (an
   implementation independent of the diag-2 host code). Candidate mode checks the acceptance properties of
   specifications/linux-bringup-contract.json (DT accepted, /memory, /chosen, initrd bounds, reservations,
   framebuffer node preserved, unexpected vendor properties).
4. Attribution (baseline mode): the model register words, the I2C1 transaction log and the runtime's
   per-PC MMIO access counters for every register of the 26 PR #11 unexpected differences, at checkpoint I
   and at the entry. This identifies *which original instruction* produced the modelled value.

Everything here is emulated original firmware under the PR #10 models. It is never a hardware observation and a
successful acceptance is not a Linux boot. No firmware bytes are written to the repository: the emulated DTB is
reported by digest and decoded properties (``--dtb-out`` writes it to a local path for analysis only).
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'baremetal'))
import fdt_tool  # noqa: E402

ENTRY = 0x8000
UIMAGE_ADDRESS = 0x7FC0
DTB_ADDRESS = 0x03800000
RELEASE, SCENARIO = 'koriki-v1.0', 'sd2-reference'
UIMAGE_NAME, DTB_NAME, UENV_NAME, RAMDISK_NAME = b'UIMAGE     ', b'KERNEL  DTB', b'UENV    TXT', b'RAMDISK IMG'


def watched_registers():
    """Addresses of the 26 PR #11 unexpected discrepancies (from the committed physical analysis inventory)."""
    import physical_evidence as pe
    inv = {m['id']: m for m in pe.load_inventory()['measurements']}
    return {inv[i]['address']: i for i in pe.PR11_UNEXPECTED}


def file_patches(disk, name83, data):
    """Sector patches replacing one root-directory FAT32 file's size and leading data (cluster chain kept)."""
    import uboot_accept as ua
    f = ua.FatFile(disk.sectors, ua.PART1_LBA, name83)
    cluster_bytes = f.spc * ua.SECTOR
    if -(-len(data) // cluster_bytes) > len(f.clusters):
        raise ValueError(f'{name83!r}: replacement larger than the existing cluster chain')
    patches = {}
    entry_sector = bytearray(disk.sectors(f.entry['lba'], 1))
    struct.pack_into('<I', entry_sector, f.entry['offset'] + 28, len(data))
    patches[f.entry['lba']] = bytes(entry_sector)
    for i in range(-(-len(data) // ua.SECTOR)):
        cluster, within = f.clusters[i * ua.SECTOR // cluster_bytes], (i * ua.SECTOR) % cluster_bytes
        lba = f.cluster_lba(cluster) + within // ua.SECTOR
        chunk = data[i * ua.SECTOR:(i + 1) * ua.SECTOR]
        patches[lba] = chunk + disk.sectors(lba, 1)[len(chunk):]
    return patches, dict(file=name83.decode().strip(), dir_lba=f.entry['lba'], original_size=f.entry['size'],
                         replaced_size=len(data),
                         chain_clusters=len(f.clusters), sha256=hashlib.sha256(data).hexdigest())


def _rows(counter, watched):
    out = {}
    for (pc, op, address, size, rule), count in counter.items():
        if address in watched:
            out.setdefault(watched[address], []).append(dict(linked_pc=pc if isinstance(pc, str) else f'{pc:#x}',
                                                             op=op, width=size, rule=rule, count=count))
    for v in out.values():
        v.sort(key=lambda r: (r['op'], r['linked_pc']))
    return out


def run(directory, image, dtb=None, uenv=None, ramdisk=None, budget=80_000_000, progress=print):
    import continuation_policy as cpolicy
    import uboot_accept as ua
    import uboot_memory as mem
    reloc = mem.reloc
    watched = watched_registers()
    rec = mem.committed_record(RELEASE, SCENARIO, mem.I)
    t0 = time.monotonic()
    progress(f'[1/3] replaying {RELEASE} {SCENARIO} to checkpoint I (fresh, verified; ~2 min) ...')
    with reloc.replay(directory, RELEASE, SCENARIO, mem.I, rec['sha256']) as (rt, record):
        progress(f'[2/3] checkpoint I verified ({time.monotonic() - t0:.0f} s); continuing to the 0x8000 entry ...')
        h = rt.h
        at_i = {watched[a]: (f'{h.regs[a]:#010x}' if a in h.regs else None) for a in watched}
        rows_i = rt.mmio_rows.copy()
        i2c_i = len(rt.i2c.transactions)
        i2c_tail = [dict(index=k, command=f'{t["command"]:#06x}', kind=t.get('kind'), register=t.get('register'),
                         datcnt=t.get('datcnt'), result=t.get('result'))
                    for k, t in list(enumerate(rt.i2c.transactions))[-8:]]
        gpio_log_i = len(h.gpio.log)
        console_start = len(rt.console)
        policy = cpolicy.ContinuationPolicy(stop_at=(ENTRY,), budget=budget, name='pr12-linux-dtb-acceptance')
        guard = rt.release_for_continuation(policy)
        card = rt.sd[rt.boot_slot].card
        # Files are overlaid cumulatively: each one is located through the previous overlays, so a shared
        # root-directory sector carries every size change. Data sectors of different files never coincide.
        patches, layouts = {}, []
        for name, data in ((UIMAGE_NAME, image), (DTB_NAME, dtb), (UENV_NAME, uenv), (RAMDISK_NAME, ramdisk)):
            if data is None:
                continue
            view = ua.Overlay(card.disk, dict(patches))
            p, lay = file_patches(view, name, data)
            data_overlap = (set(p) & set(patches)) - {lba for lba in p if lba in patches and lba == lay['dir_lba']}
            if data_overlap:
                raise ValueError(f'{name!r} overlay overwrites sectors of another file: {sorted(data_overlap)[:4]}')
            patches.update(p)
            layouts.append(lay)
        overlay = ua.Overlay(card.disk, patches)
        card.disk = overlay
        terminal = guard.run()
        progress(f'[3/3] continuation ended ({time.monotonic() - t0:.0f} s): {terminal.get("outcome")}')
        reached = terminal['outcome'] == 'continuation-boundary' and h.reg('pc') == ENTRY
        cpu = reloc.cpu_state(h, banked=False)
        r2 = h.reg('r2')
        final_dtb = None
        try:
            hdr = bytes(h.uc.mem_read(r2, 8))
            if hdr[:4] == b'\xd0\x0d\xfe\xed':
                total = struct.unpack('>I', hdr[4:8])[0]
                final_dtb = bytearray()
                p = r2
                while p < r2 + total:       # pages never touched read as zero (reported, never invented)
                    step = min(0x1000 - (p & 0xfff), r2 + total - p)
                    try:
                        final_dtb += h.uc.mem_read(p, step)
                    except Exception:   # noqa: BLE001 - unmapped in the model
                        final_dtb += bytes(step)
                    p += step
                final_dtb = bytes(final_dtb)
        except Exception:  # noqa: BLE001
            final_dtb = None
        at_entry = {watched[a]: (f'{h.regs[a]:#010x}' if a in h.regs else None) for a in watched}
        rows_all = rt.mmio_rows.copy()
        rows_after = rows_all.copy()
        rows_after.subtract(rows_i)
        rows_after = +rows_after
        i2c_after = rt.i2c.transactions[i2c_i:]
        gpio_after = h.gpio.log[gpio_log_i:]
        console = rt.console[console_start:].decode('latin-1')
        in_memory = bytes(h.uc.mem_read(UIMAGE_ADDRESS, len(image))) == image
        summary = rt.end_continuation()
    gpio_c = [e for e in gpio_after if str(e.get('reg', '')).startswith(('GPIO_C', 'PAD_PULL'))]
    return dict(
        classification='emulated original-firmware execution under the PR #10 models (not a hardware observation)',
        release=RELEASE, scenario=SCENARIO, start_checkpoint=dict(name=mem.I, sha256=rec['sha256'], fresh_replay=True),
        substitution=dict(files=layouts, overlay_identity=overlay.identity, patched_sector_reads=overlay.patched_reads),
        terminal={k: v for k, v in terminal.items()}, reached_entry=reached,
        cpu=dict(pc=h.reg('pc'), r0=h.reg('r0'), r1=h.reg('r1'), r2=r2, cpsr=h.reg('cpsr'),
                 sctlr=(cpu.get('cp15') or {}).get('sctlr')),
        image_in_memory_matches=in_memory,
        guard=dict(violations=summary.get('violation_count'), state=summary.get('state')),
        final_dtb=None if final_dtb is None else dict(sha256=hashlib.sha256(final_dtb).hexdigest(), size=len(final_dtb)),
        attribution=dict(
            note='Model register words and per-linked-PC access counts for the 26 PR #11 unexpected registers. '
                 'Counters cover the U-Boot runtime phase only (from relocation); loader and pre-relocation accesses '
                 'are not in mmio_rows.',
            model_value_at_I=at_i, model_value_at_entry=at_entry,
            accesses_up_to_I=_rows(rows_i, watched), accesses_I_to_entry=_rows(rows_after, watched),
            i2c1_transactions_up_to_I=i2c_i, i2c1_transactions_I_to_entry=i2c_after,
            i2c1_last_transactions_before_I=i2c_tail,
            gpio_c_log_I_to_entry=gpio_c[:200]),
        console_tail=console[-2500:], elapsed_seconds=round(time.monotonic() - t0, 1)), final_dtb


def acceptance_checks(result, final_dtb, candidate_dtb, contract):
    """Candidate-mode acceptance properties; each is a named boolean with the observed value."""
    checks = []

    def check(name, ok, observed):
        checks.append(dict(check=name, passed=bool(ok), observed=observed))
    check('reached legacy Linux entry 0x8000 with no guard violation',
          result['reached_entry'] and result['guard']['violations'] == 0, result['terminal'].get('outcome'))
    check('R2 is the DTB load address', result['cpu']['r2'] == DTB_ADDRESS, f'{result["cpu"]["r2"]:#x}')
    if final_dtb is None:
        check('final DTB present at R2', False, None)
        return checks
    fin = fdt_tool.parse(final_dtb)
    cand = fdt_tool.parse(candidate_dtb)
    acc = contract['uboot_acceptance']
    mem = fin.node('/memory') or fin.node('/memory@0')
    check('/memory reg equals the 256 MiB bank', mem is not None and mem.get('reg') == bytes.fromhex(acc['memory_reg_hex']),
          None if mem is None else (mem.get('reg') or b'').hex())
    chosen = fin.node('/chosen') or {}
    args = fdt_tool.text(chosen.get('bootargs', b''))
    check('/chosen/bootargs contains every required kernel argument', all(t in args.split() for t in acc['required_bootargs']),
          args)
    check('/chosen/bootargs ends with the console the kernel must use (last console= wins)',
          [t for t in args.split() if t.startswith('console=')][-1:] == [acc['final_console']], args)
    s, e = chosen.get('linux,initrd-start'), chosen.get('linux,initrd-end')
    check('initrd bounds published', s is not None and e is not None,
          None if s is None else [s.hex(), (e or b'').hex()])
    if s is not None:
        check('initrd start equals the ramdisk payload address', int.from_bytes(s, 'big') == int(acc['initrd_start'], 16),
              s.hex())
    fb_paths = [p for p, n in fin.nodes.items() if n.get('compatible', b'').startswith(b'simple-framebuffer')]
    cfb = [p for p, n in cand.nodes.items() if n.get('compatible', b'').startswith(b'simple-framebuffer')]
    check('simple-framebuffer node preserved byte for byte', bool(cfb) and all(fin.node(p) == cand.node(p) for p in cfb),
          fb_paths)
    rm = [p for p in cand.nodes if p.startswith('/reserved-memory/')]
    check('/reserved-memory children preserved', all(fin.node(p) == cand.node(p) for p in rm), rm)
    cand_rsv = set(map(tuple, cand.reservations))
    check('candidate /memreserve/ entries preserved', cand_rsv <= set(map(tuple, fin.reservations)),
          [[hex(a), hex(n)] for a, n in fin.reservations])
    diff = fdt_tool.semantic_diff(cand, fin)
    allowed = set(acc['allowed_uboot_changes'])
    unexpected = [d for d in diff if d['path'] not in allowed]
    check('U-Boot changed only the declared properties', not unexpected, unexpected[:40])
    check('final blob passes structural validation', not fdt_tool.validate(final_dtb), fdt_tool.validate(final_dtb))
    return checks


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--firmware-dir', type=Path, required=True)
    ap.add_argument('mode', choices=('baseline', 'candidate'))
    ap.add_argument('--image', type=Path, required=True, help='legacy kernel uImage to put at /uImage')
    ap.add_argument('--dtb', type=Path, help='candidate DTB to put at /kernel.dtb (candidate mode)')
    ap.add_argument('--uenv', type=Path, help='uEnv.txt to put at /uEnv.txt (candidate mode; default: original)')
    ap.add_argument('--ramdisk', type=Path, help='legacy RAM-disk uImage to put at /ramdisk.img (default: original)')
    ap.add_argument('--out', type=Path)
    ap.add_argument('--dtb-out', type=Path, help='write the emulated final DTB here (local analysis only; never commit)')
    a = ap.parse_args(argv)
    image = a.image.read_bytes()
    dtb = a.dtb.read_bytes() if a.mode == 'candidate' else None
    if a.mode == 'candidate' and dtb is None:
        ap.error('candidate mode needs --dtb')
    uenv = a.uenv.read_bytes() if a.uenv else None
    ramdisk = a.ramdisk.read_bytes() if a.ramdisk else None
    result, final = run(a.firmware_dir, image, dtb, uenv, ramdisk)
    result['mode'] = a.mode
    result['image_sha256'] = hashlib.sha256(image).hexdigest()
    if a.mode == 'candidate':
        contract = json.loads((ROOT / 'specifications' / 'linux-bringup-contract.json').read_text())
        result['candidate_dtb_sha256'] = hashlib.sha256(dtb).hexdigest()
        result['checks'] = acceptance_checks(result, final, dtb, contract)
        result['result'] = 'ACCEPTED' if all(c['passed'] for c in result['checks']) else 'REJECTED'
        if final is not None:
            result['final_dtb_semantic_changes'] = fdt_tool.semantic_diff(fdt_tool.parse(dtb), fdt_tool.parse(final))
    else:
        result['result'] = 'PASS' if result['reached_entry'] and result['guard']['violations'] == 0 else 'FAIL'
    if a.dtb_out and final is not None:
        a.dtb_out.write_bytes(final)
    text = json.dumps(result, indent=1, sort_keys=True, default=lambda x: x.hex() if isinstance(x, bytes) else str(x)) + '\n'
    if a.out:
        a.out.write_text(text)
    print(json.dumps({k: result[k] for k in ('mode', 'result', 'reached_entry', 'final_dtb', 'elapsed_seconds')}, indent=1))
    for c in result.get('checks', []):
        print(('PASS ' if c['passed'] else 'FAIL ') + c['check'])
    return 0 if result['result'] in ('PASS', 'ACCEPTED') else 1


if __name__ == '__main__':
    sys.exit(main())
