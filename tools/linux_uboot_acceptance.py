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
RAMDISK_ADDRESS = 0x01FFFFC0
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


def run(directory, image, dtb=None, uenv=None, ramdisk=None, budget=80_000_000, progress=print, linux=None):
    """Fresh verified replay to checkpoint I, then ``continue_to_entry``."""
    import uboot_memory as mem
    rec = mem.committed_record(RELEASE, SCENARIO, mem.I)
    progress(f'[1/3] replaying {RELEASE} {SCENARIO} to checkpoint I (fresh, verified; ~2 min) ...')
    with mem.reloc.replay(directory, RELEASE, SCENARIO, mem.I, rec['sha256']) as (rt, _record):
        return continue_to_entry(rt, image, dtb, uenv, ramdisk, budget, progress, linux)


def continue_to_entry(rt, image, dtb=None, uenv=None, ramdisk=None, budget=80_000_000, progress=print, linux=None):
    """From a sealed, verified checkpoint I: overlay the boot files and run the original U-Boot to the 0x8000 entry
    under one ContinuationGuard; with ``linux`` the same guard is then resumed through the planned Linux boundaries
    (tools/linux_offline_execution.py). Works on a fresh replay or inside a checkpoint_branch child."""
    import continuation_policy as cpolicy
    import uboot_accept as ua
    import uboot_memory as mem
    reloc = mem.reloc
    watched = watched_registers()
    rec = mem.committed_record(RELEASE, SCENARIO, mem.I)
    t0 = time.monotonic()
    progress('[2/3] checkpoint I verified; continuing to the 0x8000 entry ...')
    h = rt.h
    at_i = {watched[a]: (f'{h.regs[a]:#010x}' if a in h.regs else None) for a in watched}
    rows_i = rt.mmio_rows.copy()
    i2c_i = len(rt.i2c.transactions)
    i2c_tail = [dict(index=k, command=f'{t["command"]:#06x}', kind=t.get('kind'), register=t.get('register'),
                     datcnt=t.get('datcnt'), result=t.get('result'))
                for k, t in list(enumerate(rt.i2c.transactions))[-8:]]
    gpio_log_i = len(h.gpio.log)
    console_start = len(rt.console)
    extra = {}
    if linux is not None:
        text_end = rt.dest + (rt.r['text_end'] - rt.r['linked_base'])
        extra = dict(executable=((rt.dest, text_end), *linux.executable), observers=linux.observers())
    policy = cpolicy.ContinuationPolicy(stop_at=(ENTRY, *(linux.stops if linux else ())), budget=budget,
                                        name='pr12-linux-dtb-acceptance', **extra)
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
    ramdisk_in_memory = None if ramdisk is None else bytes(h.uc.mem_read(RAMDISK_ADDRESS, len(ramdisk))) == ramdisk
    entry_cpu = dict(pc=h.reg('pc'), r0=h.reg('r0'), r1=h.reg('r1'), r2=r2, cpsr=h.reg('cpsr'),
                     sctlr=(cpu.get('cp15') or {}).get('sctlr'))
    linux_result = None
    if linux is not None and reached:
        progress(f'        entry reached ({time.monotonic() - t0:.0f} s); continuing into the real zImage ...')
        linux_result = linux.run(rt, guard, len(final_dtb) if final_dtb else 0, progress)
    summary = rt.end_continuation()
    gpio_c = [e for e in gpio_after if str(e.get('reg', '')).startswith(('GPIO_C', 'PAD_PULL'))]
    return dict(
        classification='emulated original-firmware execution under the PR #10 models (not a hardware observation)',
        release=RELEASE, scenario=SCENARIO, start_checkpoint=dict(name=mem.I, sha256=rec['sha256'], fresh_replay=True),
        substitution=dict(files=layouts, overlay_identity=overlay.identity, patched_sector_reads=overlay.patched_reads),
        terminal={k: v for k, v in terminal.items()}, reached_entry=reached,
        cpu=entry_cpu, image_in_memory_matches=in_memory, ramdisk_in_memory_matches=ramdisk_in_memory,
        linux_execution=linux_result,
        guard=dict(violations=summary.get('violation_count'), state=summary.get('state'),
                   blocks=summary.get('blocks'), boundaries=len(getattr(guard, 'boundaries', []))),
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


VENDOR_TOKENS = ('androidboot.dvfslevel=0x705x', 'allenS500=1', 'androidboot.bootdev=sd', 'boot_dev=sd2')


def real_artifact_checks(result, final_dtb, candidate_dtb, image, ramdisk, uenv):
    """PR #12 part 2 checks that need the real boot files (kernel uImage, RAM-disk uImage, uEnv.txt)."""
    sys.path.insert(0, str(ROOT / 'tools'))
    import legacy_uimage
    import boot_chain
    rows = []

    def check(name, ok, observed):
        rows.append(dict(check=name, passed=bool(ok), observed=observed))
    console = result.get('console_tail', '')
    check('U-Boot verified the kernel and RAM-disk image checksums ("Verifying Checksum ... OK" twice)',
          console.count('Verifying Checksum ... OK') == 2, console.count('Verifying Checksum ... OK'))
    bad = [m for m in ('Bad Data CRC', 'Bad Header Checksum', 'Bad Magic', 'Wrong Image', 'ERROR', 'corrupt',
                       'Unsupported') if m in console]
    check('no U-Boot image or ramdisk error message', not bad, bad)
    check('"Starting kernel ..." printed by U-Boot', 'Starting kernel ...' in console, None)
    check('kernel uImage bytes intact in memory at 0x7fc0', result.get('image_in_memory_matches'), None)
    if ramdisk is not None:
        check('RAM-disk uImage bytes intact in memory at 0x1ffffc0', result.get('ramdisk_in_memory_matches'), None)
    cpu = result['cpu']
    check('entry PC = 0x8000 (uImage entry point)', cpu['pc'] == 0x8000, hex(cpu['pc']))
    check('entry r0 = 0', cpu['r0'] == 0, hex(cpu['r0']))
    check('entry CPSR: SVC mode, ARM state, IRQ and FIQ masked',
          cpu['cpsr'] & 0x1F == 0x13 and not cpu['cpsr'] & 0x20 and cpu['cpsr'] & 0xC0 == 0xC0, hex(cpu['cpsr']))
    check('entry SCTLR: MMU and D-cache off', cpu['sctlr'] is not None and cpu['sctlr'] & 0x5 == 0,
          None if cpu['sctlr'] is None else hex(cpu['sctlr']))
    if final_dtb is None:
        return rows
    fin = fdt_tool.parse(final_dtb)
    chosen = fin.node('/chosen') or {}
    if ramdisk is not None:
        payload = legacy_uimage.payload_of(ramdisk)
        end = chosen.get('linux,initrd-end')
        check('initrd end = 0x02000000 + ramdisk payload size', end is not None and
              int.from_bytes(end, 'big') == 0x02000000 + len(payload), None if end is None else end.hex())
        check('/memreserve/ covers the initrd payload', (0x02000000, len(payload)) in set(map(tuple, fin.reservations)),
              [[hex(x), hex(n)] for x, n in fin.reservations])
    args = fdt_tool.text(chosen.get('bootargs', b''))
    want = boot_chain.parse_uenv((uenv or b'').decode())['bootargs'] if uenv else None
    rest = args[len('console=ttyS3 ' + (want or '')):].split() if want else []
    check('final command line = "console=ttyS3 " + uEnv bootargs + vendor tokens only',
          want is not None and args.startswith('console=ttyS3 ' + want + ' ') and all(t in VENDOR_TOKENS for t in rest),
          args)
    growth = len(final_dtb) - len(candidate_dtb)
    check('U-Boot DTB growth within the 0x3000 window of the memory model', 0 <= growth <= 0x3000,
          f'{len(candidate_dtb)} -> {len(final_dtb)} bytes (+{growth:#x})')
    return rows


def suite(directory, image, dtb, uenv, ramdisk, kbuild=None, budget=4_000_000, progress=print, deep=False):
    """One verified replay to checkpoint I, then process-isolated branches (tools/checkpoint_branch.py): the real
    image set (optionally continuing into Linux) and negative controls that must be rejected."""
    import checkpoint_branch
    import uboot_memory as mem
    import legacy_uimage
    contract = json.loads((ROOT / 'specifications' / 'linux-bringup-contract.json').read_text())
    payload = legacy_uimage.payload_of(image)
    rd_payload = legacy_uimage.payload_of(ramdisk)

    def flip(b, i):
        b = bytearray(b)
        b[i] ^= 0xFF
        return bytes(b)

    def reheader(blob, kind, **fields):
        h = legacy_uimage.parse(blob)
        hdr = bytearray(blob[:64])
        for k, off in (('load', 16), ('entry', 20)):
            if k in fields:
                struct.pack_into('>I', hdr, off, fields[k])
        if 'arch' in fields:
            hdr[29] = fields['arch']
        struct.pack_into('>I', hdr, 4, 0)
        struct.pack_into('>I', hdr, 4, __import__('zlib').crc32(bytes(hdr)))
        return bytes(hdr) + blob[64:64 + h['size']]
    bad_dtb = b'\0\0\0\0' + dtb[4:]
    # (name, files, expected verdict, firmware console text that must appear: the original U-Boot's own reaction)
    cases = [
        ('real-image-set', dict(image=image, ramdisk=ramdisk, dtb=dtb), 'accept', 'Starting kernel ...'),
        ('kernel-payload-corrupted', dict(image=flip(image, 64 + len(payload) // 2), ramdisk=ramdisk, dtb=dtb), 'reject',
         'Bad Data CRC'),
        ('kernel-header-corrupted', dict(image=flip(image, 40), ramdisk=ramdisk, dtb=dtb), 'reject',
         'Bad Header Checksum'),
        ('kernel-wrong-architecture', dict(image=reheader(image, 'kernel', arch=3), ramdisk=ramdisk, dtb=dtb), 'reject',
         'Unsupported Architecture 0x3'),
        # U-Boot accepts and moves the image ("Loading Kernel Image"); our entry checks must reject it.
        ('kernel-wrong-load-entry', dict(image=reheader(image, 'kernel', load=0x10000, entry=0x10000), ramdisk=ramdisk,
                                         dtb=dtb), 'reject', 'Loading Kernel Image ... OK'),
        ('ramdisk-payload-corrupted', dict(image=image, ramdisk=flip(ramdisk, 64 + len(rd_payload) // 2), dtb=dtb),
         'reject', 'Ramdisk image is corrupt or invalid'),
        ('dtb-bad-magic', dict(image=image, ramdisk=ramdisk, dtb=bad_dtb), 'reject', 'Could not find a valid device tree'),
    ]
    rec = mem.committed_record(RELEASE, SCENARIO, mem.I)
    progress(f'[1/3] replaying {RELEASE} {SCENARIO} to checkpoint I once for {len(cases)} branches (~2 min) ...')
    out = []
    t0 = time.monotonic()
    with mem.reloc.replay(directory, RELEASE, SCENARIO, mem.I, rec['sha256']) as (rt, record):
        for name, files, expect, message in cases:
            progress(f'      branch {name} (expected: {expect}) ...')
            linux = None
            if kbuild is not None and name == 'real-image-set':
                import linux_offline_execution as loe
                linux = loe.LinuxContinuation(kbuild, len(rd_payload), deep=deep)
            res, status = checkpoint_branch.branch(rt, record, _branch_case, files, uenv, contract,
                                                   budget if name != 'real-image-set' else 400_000_000, linux)
            if not res.get('ok'):
                out.append(dict(case=name, expected=expect, outcome='harness-error', error=res.get('error'),
                                traceback=res.get('traceback'), as_expected=False))
                continue
            r = res['result']
            r.update(case=name, expected=expect, expected_firmware_message=message,
                     firmware_message_seen=message in r['console_tail'],
                     as_expected=(r['result'] == 'ACCEPTED') == (expect == 'accept') and message in r['console_tail'])
            out.append(r)
            progress(f'      branch {name}: {r["result"]} ({r["terminal"].get("outcome")}); '
                     f'{"as expected" if r["as_expected"] else "UNEXPECTED"} ({time.monotonic() - t0:.0f} s)')
    return out


def _branch_case(rt, record, files, uenv, contract, budget, linux):
    result, final = continue_to_entry(rt, files['image'], files['dtb'], uenv, files['ramdisk'], budget,
                                      progress=lambda *_: None, linux=linux)
    checks = acceptance_checks(result, final, files['dtb'], contract)
    checks += real_artifact_checks(result, final, files['dtb'], files['image'], files['ramdisk'], uenv)
    if linux is not None and result.get('linux_execution'):
        import linux_offline_execution as loe
        import legacy_uimage
        result['linux_execution_checks'] = loe.checks(result['linux_execution'],
                                                      len(legacy_uimage.payload_of(files['ramdisk'])))
    keep = ('terminal', 'reached_entry', 'cpu', 'guard', 'final_dtb', 'image_in_memory_matches',
            'ramdisk_in_memory_matches', 'substitution', 'linux_execution', 'linux_execution_checks')
    out = {k: result.get(k) for k in keep}
    out['console_tail'] = result['console_tail'][-1200:]
    out['checks'] = checks
    out['failed_checks'] = [c['check'] for c in checks if not c['passed']]
    out['result'] = 'ACCEPTED' if all(c['passed'] for c in checks) else 'REJECTED'
    out['image_sha256'] = hashlib.sha256(files['image']).hexdigest()
    out['ramdisk_sha256'] = hashlib.sha256(files['ramdisk']).hexdigest()
    out['dtb_sha256'] = hashlib.sha256(files['dtb']).hexdigest()
    if final is not None:
        out['final_dtb_semantic_changes'] = fdt_tool.semantic_diff(fdt_tool.parse(files['dtb']), fdt_tool.parse(final))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--firmware-dir', type=Path, required=True)
    ap.add_argument('mode', choices=('baseline', 'candidate', 'suite'))
    ap.add_argument('--image', type=Path, required=True, help='legacy kernel uImage to put at /uImage')
    ap.add_argument('--dtb', type=Path, help='candidate DTB to put at /kernel.dtb (candidate mode)')
    ap.add_argument('--uenv', type=Path, help='uEnv.txt to put at /uEnv.txt (candidate mode; default: original)')
    ap.add_argument('--ramdisk', type=Path, help='legacy RAM-disk uImage to put at /ramdisk.img (default: original)')
    ap.add_argument('--out', type=Path)
    ap.add_argument('--dtb-out', type=Path, help='write the emulated final DTB here (local analysis only; never commit)')
    ap.add_argument('--kbuild', type=Path, help='kernel build directory of the image (tools/linux_build.py <out>/kernel): '
                    'with --continue-into-linux, resume the same guarded execution into the real zImage')
    ap.add_argument('--continue-into-linux', action='store_true')
    ap.add_argument('--deep', action='store_true', help='with --continue-into-linux: also stop at start_kernel '
                    'milestones up to init_IRQ (bounded exploratory extension)')
    a = ap.parse_args(argv)
    if a.continue_into_linux and not a.kbuild:
        ap.error('--continue-into-linux needs --kbuild')
    if a.mode == 'suite':
        if not (a.dtb and a.uenv and a.ramdisk):
            ap.error('suite mode needs --dtb, --uenv and --ramdisk')
        rows = suite(a.firmware_dir, a.image.read_bytes(), a.dtb.read_bytes(), a.uenv.read_bytes(),
                     a.ramdisk.read_bytes(), a.kbuild if a.continue_into_linux else None, deep=a.deep)
        ok = all(r.get('as_expected') for r in rows)
        doc = dict(classification='emulated original-firmware execution under the PR #10 models; branches from one '
                                  'verified checkpoint-I replay (tools/checkpoint_branch.py); not a hardware observation; '
                                  'reaching the Linux entry (or a later boundary) is not a Linux boot',
                   release=RELEASE, scenario=SCENARIO, cases=rows, result='PASS' if ok else 'FAIL')
        text = json.dumps(doc, indent=1, sort_keys=True, default=lambda x: x.hex() if isinstance(x, bytes) else str(x))
        if a.out:
            a.out.write_text(text + '\n')
        for r in rows:
            print(f'{"PASS" if r.get("as_expected") else "FAIL"} {r["case"]}: expected {r["expected"]}, got '
                  f'{r.get("result", r.get("outcome"))}' + (f' (failed: {r["failed_checks"][:3]})' if r.get('failed_checks') else ''))
            for c in r.get('linux_execution_checks') or []:
                print(('      PASS ' if c['passed'] else '      FAIL ') + c['check'])
        print(doc['result'])
        return 0 if ok else 1
    image = a.image.read_bytes()
    dtb = a.dtb.read_bytes() if a.mode == 'candidate' else None
    if a.mode == 'candidate' and dtb is None:
        ap.error('candidate mode needs --dtb')
    uenv = a.uenv.read_bytes() if a.uenv else None
    ramdisk = a.ramdisk.read_bytes() if a.ramdisk else None
    linux = None
    if a.continue_into_linux:
        import linux_offline_execution as loe
        import legacy_uimage
        linux = loe.LinuxContinuation(a.kbuild, len(legacy_uimage.payload_of(ramdisk)) if ramdisk else 0, deep=a.deep)
    result, final = run(a.firmware_dir, image, dtb, uenv, ramdisk,
                        budget=400_000_000 if linux else 80_000_000, linux=linux)
    result['mode'] = a.mode
    result['image_sha256'] = hashlib.sha256(image).hexdigest()
    if a.mode == 'candidate':
        contract = json.loads((ROOT / 'specifications' / 'linux-bringup-contract.json').read_text())
        result['candidate_dtb_sha256'] = hashlib.sha256(dtb).hexdigest()
        result['checks'] = acceptance_checks(result, final, dtb, contract)
        if ramdisk is not None and uenv is not None:
            result['checks'] += real_artifact_checks(result, final, dtb, image, ramdisk, uenv)
        if linux is not None and result.get('linux_execution'):
            result['linux_execution_checks'] = loe.checks(result['linux_execution'], 0)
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
    for c in result.get('linux_execution_checks', []):
        print(('PASS ' if c['passed'] else 'FAIL ') + '[linux execution] ' + c['check'])
    return 0 if result['result'] in ('PASS', 'ACCEPTED') else 1


if __name__ == '__main__':
    sys.exit(main())
