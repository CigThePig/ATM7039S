#!/usr/bin/env python3
"""GENERIC ARM EMULATION of the PR #12 part 3 Linux profiles (QEMU vexpress-a9). NOT ATM7039S HARDWARE VALIDATION.

    python tools/part3_generic_emulation.py [--profiles build/part3] [--cases L0,L1,L2,L2-corrupt-record] [--json F]

Runs the real profile kernels and initramfs images with the separately identified device tree
linux/emulation/qemu-vexpress-a9-part3.dts (QEMU addresses; CPU0 only; boot-checkpoint node; diag-record
reservation at 0x6fd2c000). Reuses the Part 2 harness (tools/linux_generic_emulation.py): QMP pmemsave, kernel log
decoded from the printk ring buffer, screen text recovered by exact matching against the kernel's 8x16 font.

Part 3 additions:
* record injection: the A7DR record placed in guest RAM before boot (QEMU generic loader) is produced by an isolated
  execution of the REAL L2 recovery-stage image (baremetal/recovery/emulate.py, scripted confirmation), so the
  kernel checkpoint code and the L2 /init read a record written by the compiled recovery stage; negative control:
  the same record with a corrupted header byte;
* the /init termination runs against its SIMULATED backend (no ATM7039S PMIC exists here) and must end with
  "ATM7039S-SIMULATED-POWER-DOWN-REACHED" after exactly the three reviewed writes - never reported as a power-off;
* L2: the QR export frames are captured from the framebuffer and decoded by baremetal/diag/decode_capture.py; the
  A7DX export must verify (frame CRCs, manifest SHA-256, trailer) and contain the record;
* the record region is read back after the run: kernel checkpoint slots (CP4, CP5, CP6, CP7a, CP7, CP8) and
  userspace slots (CP9, CP10a, CP10, CP11) must follow the recovery slots R0-R3 in order, each with a valid CRC.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import linux_generic_emulation as lge  # noqa: E402
import linux_printk  # noqa: E402

DTS = ROOT / 'linux' / 'emulation' / 'qemu-vexpress-a9-part3.dts'
REC_ADDR, REC_SIZE = 0x6FD2C000, 0x10000
CLASSIFICATION = ('generic ARM emulation (QEMU vexpress-a9, separate device tree, ARM global timer, simulated PMIC '
                  'termination backend, injected record from the isolated recovery stage); NOT ATM7039S hardware '
                  'validation, NOT an ATM7039S boot and NOT a power-off')
DONE_MARK = 'ATM7039S-SIMULATED-POWER-DOWN-REACHED'
DEV_DONE_MARK = 'ATM7039S L0-DEV COMPLETE'
HEARTBEAT = re.compile(r'ATM7039S-HEARTBEAT (\d+) up (\d+\.\d+|\?) s timer-irqs (?:(\d+) (advancing|NOT-ADVANCING)|(unavailable))')


def parse_heartbeats(lines):
    """Heartbeats from framebuffer-derived screen lines.

    The screen is sampled while the guest may be drawing, so a capture can hold a partly drawn heartbeat line
    (e.g. 'ATM7039S-HEARTBEAT ' followed by an unmatched glyph). Such a line carries no beat number, uptime or
    interrupt count and is not evidence either way: it is reported as torn and ignored. Every complete line is
    parsed exactly. The beats must be numbered 1..N with no gap or conflicting repeat, every beat must say
    'advancing', and uptime and timer-interrupt counts must strictly increase. A missing, stalled, repeated or
    non-advancing heartbeat therefore still fails."""
    beats, torn, problems = {}, [], []
    for line in lines:
        if not line.startswith('ATM7039S-HEARTBEAT'):
            continue
        m = HEARTBEAT.fullmatch(line.strip())
        if not m:
            torn.append(line)
            continue
        n, up = int(m[1]), (-1.0 if m[2] == '?' else float(m[2]))
        irqs, state = (-1, m[5]) if m[5] else (int(m[3]), m[4])
        if n in beats and beats[n] != (up, irqs, state):
            problems.append(f'beat {n} reported twice with different values')
        beats[n] = (up, irqs, state)
    order = sorted(beats)
    if order != list(range(1, len(order) + 1)):
        problems.append(f'beat numbers {order} are not 1..{len(order)}')
    for a, b in zip(order, order[1:]):
        if not (beats[b][0] > beats[a][0] and beats[b][1] > beats[a][1]):
            problems.append(f'beat {b} does not advance on beat {a} (uptime/timer interrupts)')
    problems += [f'beat {n} reports {beats[n][2]}' for n in order if beats[n][2] != 'advancing']
    return dict(beats=[dict(beat=n, uptime=beats[n][0], timer_irqs=beats[n][1], state=beats[n][2]) for n in order],
                torn=torn, problems=problems)


def heartbeats_ok(parsed, minimum=2, exactly=None):
    n = len(parsed['beats'])
    return not parsed['problems'] and n >= minimum and (exactly is None or n == exactly)


def make_record(profiles, progress=print):
    """Run the real L2 composite through the isolated recovery emulator and return the record bytes it wrote."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('atm7039s_rcv_emulate_g', ROOT / 'baremetal/recovery/emulate.py')
    e = importlib.util.module_from_spec(spec)
    sys.modules['atm7039s_rcv_emulate_g'] = e
    spec.loader.exec_module(e)
    img = (profiles / 'L2' / 'boot' / 'uImage').read_bytes()
    progress('  producing the record: isolated execution of the L2 recovery stage (~90 s) ...')
    res, record, _ = e.run(img, profiles / 'stage' / 'rcv-L2.elf', e.scenario(profile='L2', keys=[(3000, 3300)]))
    if res['violations'] or res['outcome'] != 'linux-handoff':
        raise lge.EmulationError(f'recovery stage did not hand over: {res["outcome"]} {res["violations"]}')
    return record + bytes(REC_SIZE - len(record))


def run_case(name, zimage, initrd, sysmap, src, out, record=None, timeout=300, want_export=False, progress=print):
    out.mkdir(parents=True, exist_ok=True)
    qemu = shutil.which('qemu-system-arm')
    if qemu is None:
        raise lge.EmulationError('qemu-system-arm not installed')
    version = subprocess.run([qemu, '--version'], capture_output=True, text=True).stdout.splitlines()[0]
    dtb = out / 'qemu-vexpress-a9-part3.dtb'
    subprocess.run(['dtc', '-q', '-I', 'dts', '-O', 'dtb', '-o', str(dtb.resolve()), str(DTS)], check=True, cwd=DTS.parent)
    glyphs = lge.font_glyphs(src)
    syms = lge.system_map(sysmap)
    tmp = Path(tempfile.mkdtemp(prefix='atm7039s-p3-'))
    sock = tmp / 'qmp.sock'
    cmd = [qemu, '-M', 'vexpress-a9', '-cpu', f'cortex-a9,midr={lge.MIDR:#x}', '-m', '256M', '-nodefaults',
           '-display', 'none', '-audio', 'none', '-serial', 'none', '-monitor', 'none', '-kernel', str(zimage),
           '-initrd', str(initrd), '-dtb', str(dtb), '-qmp', f'unix:{sock},server,nowait']
    if name == 'L0-ctl3-fault':
        bootargs = subprocess.check_output(['fdtget', str(dtb), '/chosen', 'bootargs'], text=True).strip()
        cmd += ['-append', bootargs + ' atm7039s.sim_fault=drop-ctl3']
    if record is not None:
        rp = out / 'injected-record.bin'
        rp.write_bytes(record)
        cmd += ['-device', f'loader,file={rp},addr={REC_ADDR:#x},force-raw=on']
    progress(f'[{name}] starting {version} (timeout {timeout} s)')
    log = open(out / 'qemu.log', 'w')
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
    t0 = time.monotonic()
    seen, outcome, fb, snaps, last_hash = [], 'timeout', None, 0, None
    snapdir = out / 'export-screens'
    record_after = None
    try:
        q = lge.QMP(sock)
        last_report = 0
        while time.monotonic() - t0 < timeout:
            time.sleep(0.3)
            if proc.poll() is not None:
                outcome = f'qemu-exited-{proc.returncode}'
                break
            fb = q.read(lge.FB, lge.FB_SIZE, tmp)
            blue_bar = struct.unpack_from('<I', fb, 4 * 300)[0] == 0xFF2050D0
            if want_export and blue_bar:
                h = hashlib.sha256(fb).hexdigest()
                if h != last_hash:
                    snapdir.mkdir(exist_ok=True)
                    lge.png(fb, snapdir / f'frame-{snaps:04d}.png')
                    snaps += 1
                    last_hash = h
                continue
            text = lge.screen_text(fb, glyphs)
            for line in text:
                if line and line not in seen:
                    seen.append(line)
            if time.monotonic() - last_report > 10:
                last_report = time.monotonic()
                progress(f'[{name}]  {time.monotonic() - t0:5.1f} s: {len(seen)} distinct screen lines, '
                         f'{snaps} export screens')
            joined = '\n'.join(text)
            if 'Kernel panic' in joined:
                outcome = 'kernel-panic-on-screen'
                break
            if DONE_MARK in joined or any(DONE_MARK in s for s in seen):
                outcome = 'simulated-power-down-reached'
                time.sleep(0.5)
                break
            if name == 'L0-DEV' and DEV_DONE_MARK in joined and 'Leave recovery alone to power off.' in joined:
                outcome = 'development-complete'
                time.sleep(1)
                break
            if 'SHUTDOWN FAILED' in joined:
                outcome = 'termination-failed'
                break
        read = lambda a, n: q.read(a, n, tmp)  # noqa: E731
        recs, skipped = linux_printk.decode(read, syms, virt_to_phys=lambda v: v - lge.KERNEL_VIRT + lge.RAM_BASE)
        record_after = q.read(REC_ADDR, 0x4900, tmp)
        fb = q.read(lge.FB, lge.FB_SIZE, tmp)
        try:
            q.cmd('quit')
        except lge.EmulationError:
            pass
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        log.close()
        shutil.rmtree(tmp, ignore_errors=True)
    lge.png(fb, out / 'framebuffer-final.png')
    klog = linux_printk.format_records(recs)
    (out / 'kernel-log.txt').write_text('\n'.join(klog) + '\n')
    (out / 'screen-lines-seen.txt').write_text('\n'.join(seen) + '\n')
    (out / 'record-after.bin').write_bytes(record_after or b'')
    return dict(name=name, qemu=version, outcome=outcome, elapsed_seconds=round(time.monotonic() - t0, 1),
                kernel_log=klog, printk_skipped=skipped, screen_lines=seen, export_screens=snaps,
                record_after=record_after, snapdir=snapdir if snaps else None)


def checks_for(case, r, profile_init_id, kernel_id, init_profile_name):
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    klog = '\n'.join(r['kernel_log'])
    seen = r['screen_lines']
    add('kernel log decoded from guest RAM', bool(r['kernel_log']))
    add(f'kernel version string carries the build identity #{kernel_id}', f'#{kernel_id}' in klog)
    add('kernel ran /init', 'Run /init as init process' in klog)
    add('no kernel panic, oops or BUG', not any(k in klog for k in ('Kernel panic', 'Oops', 'BUG:')))
    add('no CPU-count WARNING (CPU0-only device tree)', 'greater than max cores' not in klog,
        [x for x in r['kernel_log'] if 'WARNING' in x][:3])
    add(f'/init CP9 record with profile {init_profile_name} and build {profile_init_id}',
        f'ATM7039S-USERSPACE-OK (CP9) profile {init_profile_name} build {profile_init_id}' in klog)
    parsed = parse_heartbeats(seen)
    add('heartbeats with advancing timer interrupts', heartbeats_ok(parsed), parsed)
    if case == 'L0-DEV':
        add('development reaches the idle screen after three advancing heartbeats',
            r['outcome'] == 'development-complete' and heartbeats_ok(parsed, exactly=3) and
            any('Linux PMIC shutdown DISABLED' in line for line in seen) and
            any('Leave recovery alone to power off.' in line for line in seen), r['outcome'])
        add('framebuffer mmap and timer results are retained in the kernel log',
            'L0-DEV framebuffer mmap PASS' in klog and 'L0-DEV timer PASS' in klog)
        add('no termination, physical or simulated backend or early kernel instrumentation appears',
            not any(word in klog + '\n'.join(seen) for word in
                    ('CP11', 'SIMULATED backend', DONE_MARK, 'SHUTDOWN FAILED', 'atm7039s-cp:')))
        return rows
    add('SIMULATED backend selected on the generic machine', any('SIMULATED backend' in x for x in seen) or
        any('backend: SIMULATED' in x for x in seen))
    if case == 'L0-ctl3-fault':
        add('fault is terminal and classified on screen', r['outcome'] == 'termination-failed' and
            any('unchanged read-back' in x for x in seen) and any('EN_S1 controller command not issued' in x for x in seen),
            r['outcome'])
    else:
        add('termination ran to the simulated power-down after exactly three PMIC writes (not a power-off)',
            r['outcome'] == 'simulated-power-down-reached' and any('after exactly 3 PMIC writes' in x for x in seen),
            r['outcome'])
    if case.startswith('L0'):
        add('Linux /init retained early kernel messages',
            any('L0 early kernel log ' + state in klog for state in ('retained', 'truncated')))
    if case.startswith('L1') or case.startswith('L2'):
        add('instrumented kernel found the checkpoint node', 'atm7039s-cp: boot checkpoints: markers on' in klog,
            [x for x in r['kernel_log'] if 'atm7039s-cp' in x])
    else:
        add('reference kernel has no checkpoint code (unchanged Part 2 zImage)', 'atm7039s-cp' not in klog)
    return rows


def record_checks(case, r, export):
    import diag_record
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    klog = '\n'.join(r['kernel_log'])
    if case == 'L2-corrupt-record':
        add('kernel refused the corrupted record (no slot written)', 'invalid; record slots disabled' in klog)
        add('/init reported the record invalid and continued', any('invalid or absent' in x for x in r['screen_lines']))
        add('export still produced and termination still attempted (optional diagnostics isolated)',
            export is not None and r['outcome'] == 'simulated-power-down-reached', r['outcome'])
        return rows
    rec = diag_record.parse_record(r['record_after'])
    slots = rec['sections']['checkpoints']['slots']
    codes = [s['code'] for s in slots]
    want = [0x100, 0x101, 0x102, 0x103, 4, 5, 6, 0x71, 7, 8, 9, 0xa1, 10, 11]
    add('record slots after the run: R0-R3 (recovery), CP4, CP5, CP6, CP7a, CP7, CP8 (kernel), CP9, CP10a, CP10, '
        'CP11 (userspace), in order, every CRC valid', codes == want, [hex(c) for c in codes])
    add('kernel slots carry the Linux time domain, userspace slots the monotonic domain',
        all(s['time_domain'] == ('linux-local-clock-ns' if s['writer'] == 'kernel' else
                                 'userspace-monotonic-ns' if s['writer'] == 'userspace' else 't0-ticks-nominal-24MHz')
            for s in slots))
    add('S0/S1 sections still complete after Linux ran (immutable bare-metal sections untouched)',
        rec['sections']['s0']['state'] == 'complete' and rec['sections']['s1']['state'] == 'complete')
    add('L2 export decoded from the framebuffer screens and verified', export is not None and export.get('ok'),
        export and export.get('detail'))
    if export and export.get('parsed'):
        p = export['parsed']
        add('export carries RECD, OBSV, LXMM, KLOG, IOMM and FDT_ sections with valid CRCs',
            all(k in p['sections'] and p['sections'][k]['crc_ok'] for k in ('RECD', 'OBSV', 'LXMM', 'KLOG', 'IOMM', 'FDT_')),
            p['sections'])
        add('exported record validated by userspace (CP9 and CP10a present, Linux build matches)',
            p['observations'].get('record.state') == 'valid' and p['observations'].get('record.linux_build_matches') == 'yes',
            {k: v for k, v in p['observations'].items() if k.startswith('record')})
        st = {x['status'] for x in p['linux_measurements']}
        add('Linux-stage register rows reported unsupported (generic machine) or unsafe (driver-owned), never '
            'substituted', st <= {'unsupported', 'unsafe-at-stage', 'ok', 'skipped-gate'}, sorted(st))
    return rows


def decode_export(snapdir, out, checkpoint="linux-export"):
    import importlib.util
    spec = importlib.util.spec_from_file_location('atm7039s_dec_g', ROOT / 'baremetal/diag/decode_capture.py')
    dec = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dec)
    best, report = dec.decode([snapdir])
    report.pop('_verified', None)
    if not best:
        return dict(ok=False, detail=report['attempts'])
    raw, entry = best
    import diag_record
    parsed = diag_record.parse_export(raw)
    parsed.pop('_raw_sections', None)
    (out / 'export.bin').write_bytes(raw)
    (out / 'export.json').write_text(json.dumps(parsed, indent=1, default=str) + '\n')
    return dict(ok=entry['checkpoint'] == checkpoint, detail=dict(frames=entry['frames'],
                checkpoint=entry['checkpoint'], duplicates=entry.get('duplicate_symbols')), parsed=parsed)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--profiles', type=Path, default=ROOT / 'build' / 'part3')
    ap.add_argument('--reference', type=Path, default=ROOT / 'build' / 'linux')
    ap.add_argument('--src', type=Path, default=Path(os.environ.get('ATM7039S_LINUX_SRC', ROOT / 'build/cache/linux-src')))
    ap.add_argument('--cases', default='L0,L0-ctl3-fault,L0-DEV,L1,L2,L2-corrupt-record')
    ap.add_argument('--timeout', type=int, default=400)
    ap.add_argument('--json', type=Path)
    a = ap.parse_args(argv)
    a.profiles, a.reference, a.src = a.profiles.resolve(), a.reference.resolve(), a.src.resolve()
    print(CLASSIFICATION)
    man = json.loads((a.profiles / 'profiles.json').read_text())
    prof = {p['id']: p for p in man['profiles']}
    results, record = {}, None
    for case in a.cases.split(','):
        pid = case if case in prof else case.split('-', 1)[0]
        p = prof[pid]
        kdir = Path(p['kbuild_dir'])
        init_profile = {'L0': 'l0', 'L0-DEV': '1', 'L1': '0', 'L2': '2'}[pid]
        init_gz = a.profiles / 'init' / f'initramfs-p{init_profile}.cpio.gz'
        rec_bytes = None
        if pid == 'L2':
            if record is None:
                record = make_record(a.profiles)
            rec_bytes = record
            if case == 'L2-corrupt-record':
                rec_bytes = bytearray(record)
                rec_bytes[20] ^= 0x01                      # recovery build id byte: header CRC no longer matches
                rec_bytes = bytes(rec_bytes)
        out = a.profiles / 'generic-emulation' / case
        if out.exists():
            shutil.rmtree(out)
        r = run_case(case, kdir / 'arch/arm/boot/zImage', init_gz, kdir / 'System.map', a.src, out, rec_bytes,
                     a.timeout, want_export=pid == 'L2' or case == 'L0-ctl3-fault')
        rows = checks_for(case, r, p['init']['identity'], p['kernel']['build_identity'],
                          'L0/L1' if pid == 'L1' else pid)
        export = None
        if pid == 'L2':
            export = decode_export(r['snapdir'], out) if r['snapdir'] else dict(ok=False, detail='no export screens')
            rows += record_checks(case, r, export)
        if case == 'L0-ctl3-fault':
            export = decode_export(r['snapdir'], out, 'l0-shutdown') if r['snapdir'] else {}
            parsed = export.get('parsed', {})
            trace = parsed.get('l0_termination', {})
            ops = trace.get('operations', [])
            rows.append(dict(check='L0 optical trace verifies, identifies the running build, and preserves the failure',
                             passed=bool(export.get('ok') and trace.get('simulated') and
                                         not trace.get('en_s1_command_issued') and
                                         parsed['init_build'] == p['init']['identity'] and
                                         'Linux version' in parsed.get('kernel_log', '') and
                                         [x['classification'] for x in ops] == ['verified', 'unchanged', 'unattempted']),
                             detail=export.get('detail')))
        res = dict(case=case, classification=CLASSIFICATION, outcome=r['outcome'], elapsed_seconds=r['elapsed_seconds'],
                   qemu=r['qemu'], export_screens=r['export_screens'], checks=rows,
                   result='PASS' if all(x['passed'] for x in rows) else 'FAIL',
                   kernel_log_tail=r['kernel_log'][-12:], init_lines=[x for x in r['screen_lines'] if 'ATM7039S' in x
                                                                      or 'record' in x or 'export' in x][:40])
        (out / 'result.json').write_text(json.dumps(res, indent=1, default=str) + '\n')
        results[case] = res
        print(f'{res["result"]} {case} ({r["outcome"]}, {r["elapsed_seconds"]} s)')
        for x in rows:
            print(('    PASS ' if x['passed'] else '    FAIL ') + x['check'] +
                  ('' if x['passed'] else f'  [{str(x["detail"])[:300]}]'))
    if a.json:
        a.json.write_text(json.dumps(results, indent=1, default=str) + '\n')
    ok = all(r['result'] == 'PASS' for r in results.values())
    print(('PASS' if ok else 'FAIL') + ' - ' + CLASSIFICATION)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
