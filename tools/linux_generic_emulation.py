#!/usr/bin/env python3
"""GENERIC ARM EMULATION of the ATM7039S experimental image set under QEMU (PR #12 part 2, section 12.3).

    python tools/linux_generic_emulation.py run [--out DIR] [--build DIR] [--src DIR] [--timeout S] [--json FILE]

THIS IS NOT ATM7039S HARDWARE VALIDATION AND NOT AN ATM7039S BOOT. It runs the *unchanged* zImage and initramfs
of a tools/linux_build.py output on QEMU's ``vexpress-a9`` machine (Cortex-A9 MPCore, MIDR set to the physically
observed 0x414fc091) with a separately identified device tree, linux/emulation/qemu-vexpress-a9.dts. Differences
from the target, all deliberate and reported: RAM at 0x60000000; GIC at QEMU's addresses; the clock is the ARM
global timer (built into the kernel by ARCH_ACTIONS, unused on the handheld) because QEMU has no Actions Owl timer;
the framebuffer is plain RAM; no original firmware runs (QEMU's own loader enters the zImage).

What it exercises: the generic ARMv7 path of the real kernel binary through decompression, start_kernel, GIC and
timer interrupts, simplefb + fbcon, initramfs unpacking and the real /init. Observation needs no console driver:

* the kernel log is decoded from the printk ring buffer in guest RAM (tools/linux_printk.py) via QMP ``pmemsave``;
* the screen text is recovered from the framebuffer by exact matching of each 8x16 cell against the kernel's own
  font (lib/fonts/font_8x16.c of the pinned source);
* the /init CP9 marker tile and word are checked pixel by pixel against specifications/linux-boot-checkpoints.json.

The run is bounded (``--timeout``), polls with progress lines, and stops QEMU in every outcome.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import zlib

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import linux_printk  # noqa: E402

DTS = ROOT / 'linux' / 'emulation' / 'qemu-vexpress-a9.dts'
RAM_BASE, RAM_SIZE = 0x60000000, 0x10000000
FB, FB_SIZE, WIDTH, HEIGHT, STRIDE = 0x6FC00000, 0x12C000, 640, 480, 2560
KERNEL_VIRT = 0xC0000000
MIDR = 0x414FC091
CP9 = dict(x=16 * 9, colour=0xFF00C000, word=0x41540009)
CLASSIFICATION = ('generic ARM emulation (QEMU vexpress-a9, separate device tree, ARM global timer instead of the '
                  'Owl timer, no original firmware); NOT ATM7039S hardware validation and NOT an ATM7039S boot')


class EmulationError(RuntimeError):
    pass


def font_glyphs(src):
    text = (Path(src) / 'lib' / 'fonts' / 'font_8x16.c').read_text()
    data = bytes(int(h, 16) for h in re.findall(r'\b0x([0-9a-f]{2}),', text))
    if len(data) != 4096:
        raise EmulationError(f'font_8x16.c: expected 4096 bytes, found {len(data)}')
    table = {}
    for code in range(256):
        g = data[code * 16:(code + 1) * 16]
        if g not in table or (32 <= code < 127 and not 32 <= ord(table[g]) < 127):
            table[g] = chr(code)
    return table


def screen_text(fb, glyphs):
    """80x30 cells of 8x16 pixels; a pixel is 'ink' when its RGB is brighter than the darkest colour fbcon uses."""
    rows = []
    for r in range(HEIGHT // 16):
        line = []
        for c in range(WIDTH // 8):
            g = bytearray(16)
            for y in range(16):
                base = (r * 16 + y) * STRIDE + c * 32
                bits = 0
                for x in range(8):
                    b, gr, rd = fb[base + 4 * x], fb[base + 4 * x + 1], fb[base + 4 * x + 2]
                    if rd + gr + b > 0x60:
                        bits |= 0x80 >> x
                g[y] = bits
            ch = glyphs.get(bytes(g), '�')
            line.append(ch if ch.isprintable() else ' ')
        rows.append(''.join(line).rstrip())
    return rows


def marker_check(fb):
    px = lambda x, y: struct.unpack_from('<I', fb, y * STRIDE + 4 * x)[0]  # noqa: E731
    tile = all(px(CP9['x'] + i, y) == CP9['colour'] for y in range(16) for i in range(16))
    word = all(px(CP9['x'] + b, y) == (0xFFFFFFFF if (CP9['word'] >> (31 - b)) & 1 else 0xFF000000)
               for y in range(16, 20) for b in range(32))
    return dict(tile=tile, word=word)


def png(fb, path):
    raw = b''.join(b'\0' + bytes(v for i in range(WIDTH) for v in (fb[y * STRIDE + 4 * i + 2], fb[y * STRIDE + 4 * i + 1],
                                                                    fb[y * STRIDE + 4 * i])) for y in range(HEIGHT))

    def chunk(t, b):
        return struct.pack('>I', len(b)) + t + b + struct.pack('>I', zlib.crc32(t + b))
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', WIDTH, HEIGHT, 8, 2, 0, 0, 0))
                           + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))


class QMP:
    def __init__(self, path, timeout=30):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.s = socket.socket(socket.AF_UNIX)
                self.s.connect(str(path))
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise EmulationError('QMP socket did not appear')
                time.sleep(0.2)
        self.f = self.s.makefile('rw')
        self.f.readline()
        self.cmd('qmp_capabilities')

    def cmd(self, name, **args):
        self.f.write(json.dumps(dict(execute=name, arguments=args) if args else dict(execute=name)) + '\n')
        self.f.flush()
        while True:
            line = self.f.readline()
            if not line:
                raise EmulationError('QMP connection closed')
            r = json.loads(line)
            if 'return' in r:
                return r['return']
            if 'error' in r:
                raise EmulationError(f'QMP {name}: {r["error"]}')

    def read(self, address, length, tmp):
        p = Path(tmp) / f'mem-{address:x}.bin'
        self.cmd('pmemsave', val=address, size=length, filename=str(p))
        data = p.read_bytes()
        p.unlink()
        return data


def system_map(path):
    out = {}
    for line in Path(path).read_text().splitlines():
        parts = line.split()
        if len(parts) == 3:
            out.setdefault(parts[2], int(parts[0], 16))
    return out


def run(build, src, out, timeout=120, progress=print):
    build, out = Path(build), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((build / 'manifest.json').read_text())
    build_id = manifest['build_identity']
    zimage = build / 'kernel' / 'arch/arm/boot/zImage'
    initrd = build / 'initramfs' / 'initramfs.cpio.gz'
    syms = system_map(build / 'kernel' / 'System.map')
    qemu = shutil.which('qemu-system-arm')
    if qemu is None:
        raise EmulationError('qemu-system-arm not installed (apt install qemu-system-arm)')
    version = subprocess.run([qemu, '--version'], capture_output=True, text=True).stdout.splitlines()[0]
    dtb = out / 'qemu-vexpress-a9.dtb'
    subprocess.run(['dtc', '-q', '-I', 'dts', '-O', 'dtb', '-o', str(dtb), str(DTS)], check=True)
    glyphs = font_glyphs(src)
    tmp = Path(tempfile.mkdtemp(prefix='atm7039s-qemu-'))
    sock = tmp / 'qmp.sock'
    cmd = [qemu, '-M', 'vexpress-a9', '-cpu', f'cortex-a9,midr={MIDR:#x}', '-m', '256M', '-nodefaults',
           '-display', 'none', '-audio', 'none', '-serial', 'none', '-monitor', 'none', '-kernel', str(zimage), '-initrd', str(initrd),
           '-dtb', str(dtb), '-qmp', f'unix:{sock},server,nowait']
    progress(f'starting {version}: {" ".join(cmd[1:12])} ... (timeout {timeout} s)')
    log = open(out / 'qemu.log', 'w')
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=dict(os.environ, QEMU_AUDIO_DRV='none'))
    t0 = time.monotonic()
    screens, outcome, fb = [], 'timeout', None
    try:
        q = QMP(sock)
        while time.monotonic() - t0 < timeout:
            time.sleep(2)
            if proc.poll() is not None:
                outcome = f'qemu-exited-{proc.returncode}'
                break
            fb = q.read(FB, FB_SIZE, tmp)
            text = screen_text(fb, glyphs)
            screens.append(text)
            beats = [int(m.group(1)) for t in text for m in [re.match(r'ATM7039S-HEARTBEAT (\d+)', t)] if m]
            progress(f'  {time.monotonic() - t0:5.1f} s: screen lines {sum(1 for t in text if t)}, '
                     f'heartbeats seen {max(beats) if beats else 0}')
            if 'Kernel panic' in '\n'.join(text):
                outcome = 'kernel-panic-on-screen'
                break
            if beats and max(beats) >= 2:
                outcome = 'two-heartbeats'
                break
        read = lambda a, length: q.read(a, length, tmp)  # noqa: E731
        recs, skipped = linux_printk.decode(read, syms, virt_to_phys=lambda v: v - KERNEL_VIRT + RAM_BASE)
        if fb is None:
            fb = q.read(FB, FB_SIZE, tmp)
        try:
            q.cmd('quit')
        except EmulationError:
            pass
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        log.close()
        shutil.rmtree(tmp, ignore_errors=True)
    png(fb, out / 'framebuffer-final.png')
    final = screen_text(fb, glyphs)
    klog = linux_printk.format_records(recs)
    (out / 'kernel-log.txt').write_text('\n'.join(klog) + '\n')
    (out / 'screen-final.txt').write_text('\n'.join(final) + '\n')
    seen = []
    for s in screens:
        for line in s:
            if line and line not in seen:
                seen.append(line)
    (out / 'screen-lines-seen.txt').write_text('\n'.join(seen) + '\n')
    beats = []
    for line in seen:
        m = re.match(r'ATM7039S-HEARTBEAT (\d+) build (\S+) uptime ([\d.]+) s timer-irqs (\d+)', line)
        if m:
            beats.append(dict(n=int(m.group(1)), build=m.group(2), uptime=float(m.group(3)), irqs=int(m.group(4))))
    rows = []

    def add(name, ok, detail=''):
        rows.append(dict(check=name, passed=bool(ok), detail=detail))
    joined = '\n'.join(klog)
    add('kernel log decoded from guest RAM', bool(klog), f'{len(klog)} records, {skipped} skipped')
    add(f'kernel version string carries the build identity #{build_id}', f'#{build_id}' in joined)
    add('kernel ran /init from the initramfs', 'Run /init as init process' in joined)
    add('simplefb registered fb0 and fbcon took over', 'simplefb registered' in joined and
        'switching to colour frame buffer device' in joined)
    add('no kernel panic, oops or BUG in the log', not any(k in joined for k in ('Kernel panic', 'Oops', 'BUG:')))
    warnings = [r for r in klog if 'WARNING' in r]
    add('kernel WARNINGs recorded (reported, not failed)', True, warnings)
    add('/init recorded userspace entry in the kernel log with this build identity',
        f'atm7039s-init: ATM7039S-USERSPACE-OK (CP9) build {build_id}' in joined)
    add('/init build identity on screen equals the manifest', any(f'init build identity: {build_id}' in t
                                                                for t in seen) or any(b['build'] == build_id
                                                                                      for b in beats))
    add('two or more heartbeats with advancing uptime and timer interrupts',
        len(beats) >= 2 and all(b2['uptime'] > b1['uptime'] and b2['irqs'] > b1['irqs']
                                for b1, b2 in zip(beats, beats[1:])), beats)
    mk = marker_check(fb)
    add('CP9 marker tile and checkpoint word drawn through /dev/fb0 exactly as specified', mk['tile'] and mk['word'], mk)
    result = dict(classification=CLASSIFICATION, qemu=version, command=cmd[:-2], build_identity=build_id,
                  zimage_sha256=manifest['kernel']['zimage']['sha256'],
                  initramfs_sha256=manifest['userspace']['cpio_gz']['sha256'],
                  emulation_dtb=dict(source=str(DTS.relative_to(ROOT)),
                                     sha256=__import__('hashlib').sha256(dtb.read_bytes()).hexdigest()),
                  outcome=outcome, elapsed_seconds=round(time.monotonic() - t0, 1), heartbeats=beats,
                  kernel_warnings=warnings, checks=rows, kernel_log_head=klog[:12], kernel_log_tail=klog[-25:],
                  final_screen=final, result='PASS' if all(r['passed'] for r in rows) else 'FAIL')
    (out / 'result.json').write_text(json.dumps(result, indent=1) + '\n')
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run')
    r.add_argument('--build', type=Path, default=ROOT / 'build' / 'linux')
    r.add_argument('--src', type=Path, default=Path(os.environ.get('ATM7039S_LINUX_SRC',
                                                                   ROOT / 'build' / 'cache' / 'linux-src')))
    r.add_argument('--out', type=Path)
    r.add_argument('--timeout', type=int, default=120)
    r.add_argument('--json', type=Path)
    a = ap.parse_args(argv)
    print(CLASSIFICATION)
    try:
        res = run(a.build, a.src, a.out or a.build / 'generic-emulation', a.timeout)
    except EmulationError as e:
        print(f'FAIL {e}')
        return 2
    if a.json:
        a.json.write_text(json.dumps(res, indent=1) + '\n')
    for x in res['checks']:
        print(('PASS ' if x['passed'] else 'FAIL ') + x['check'])
    print(f'{res["result"]} ({res["outcome"]}, {res["elapsed_seconds"]} s) - {CLASSIFICATION}')
    return 0 if res['result'] == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
