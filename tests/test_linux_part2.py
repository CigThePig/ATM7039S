"""PR #12 part 2: reproducible Linux image construction, artifact validation and execution evidence.

Fast tests need no kernel build, firmware or emulator; every group has negative controls (corrupted, incompatible or
unsafe artifacts must be rejected, not only good ones accepted). Tests that inspect a real build run when
ATM7039S_LINUX_BUILD names a tools/linux_build.py output directory and are reported as skipped otherwise. Committed
evidence (evidence/linux/part2-*.json) is checked for internal consistency.
"""
import copy
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import initramfs  # noqa: E402
import legacy_uimage as lu  # noqa: E402
import linux_build as lb  # noqa: E402
import linux_generic_emulation as ge  # noqa: E402
import linux_memory_layout as ml  # noqa: E402
import linux_offline_execution as loe  # noqa: E402
import linux_printk  # noqa: E402
import linux_uboot_acceptance as acc  # noqa: E402

BUILD = Path(os.environ['ATM7039S_LINUX_BUILD']).resolve() if os.environ.get('ATM7039S_LINUX_BUILD') else None
EVIDENCE = ROOT / 'evidence' / 'linux'
CONTENTS = json.loads((ROOT / 'linux' / 'initramfs' / 'contents.json').read_text())
# Decompressor symbol offsets of the reference build (arch/arm/boot/compressed/vmlinux), used as a fixture for the
# head.S arithmetic; the real-build tests re-derive them from the ELF.
DECOMP = dict(restart=0xDC, reloc_code_end=0x930, edata=0x102750, bss_start=0x102750, end=0x102768,
              stack_start=0x102768, stack_end=0x103768, link_address=0)


def arm_elf(machine=40, flags=0x05000400, interp=False, dynamic=False, entry=0x10074, extra=b''):
    """Minimal ELF32 executable: one PT_LOAD (R+X) containing the entry, optional PT_INTERP / PT_DYNAMIC."""
    phdrs = [(1, 0, 0x10000, 0x10000, 0x200, 0x200, 5, 0x1000)]
    if interp:
        phdrs.append((3, 0x100, 0x10100, 0x10100, 0x13, 0x13, 4, 1))
    if dynamic:
        phdrs.append((2, 0x120, 0x10120, 0x10120, 0x10, 0x10, 6, 4))
    ident = b'\x7fELF' + bytes([1, 1, 1, 0]) + bytes(8)
    hdr = ident + struct.pack('<HHIIIIIHHHHHH', 2, machine, 1, entry, 52, 0, flags, 52, 32, len(phdrs), 40, 0, 0)
    body = hdr + b''.join(struct.pack('<8I', *p) for p in phdrs)
    return body + bytes(0x200 - len(body)) + extra + b'ATM7039S-USERSPACE-OK NOT approved for physical execution'


def spec_files(init=None):
    return {'/init': init if init is not None else arm_elf()}


class LegacyUImageTests(unittest.TestCase):
    def test_round_trip_and_profiles(self):
        payload = bytes(range(256)) * 41
        for kind in ('kernel', 'ramdisk'):
            blob = lu.build(payload, kind)
            rows, h = lu.check(blob, kind)
            self.assertTrue(all(r['passed'] for r in rows), rows)
            self.assertEqual(lu.payload_of(blob), payload)
            self.assertEqual(h['time'], 0)
        self.assertEqual(lu.parse(lu.build(payload, 'kernel'))['load'], 0x8000)
        self.assertEqual(lu.parse(lu.build(payload, 'ramdisk'))['type'], lu.TYPE_RAMDISK)

    def test_corruption_and_wrong_profile_detected(self):
        blob = bytearray(lu.build(b'\x11' * 4096, 'kernel'))
        bad_data = bytearray(blob)
        bad_data[100] ^= 1
        self.assertFalse(lu.parse(bytes(bad_data))['data_crc_ok'])
        bad_hdr = bytearray(blob)
        bad_hdr[40] ^= 1
        self.assertFalse(lu.parse(bytes(bad_hdr))['header_crc_ok'])
        failed = [r['check'] for r in lu.check(bytes(blob), 'ramdisk')[0] if not r['passed']]
        self.assertIn('type = 0x3', failed)
        self.assertIn('load = 0x0', failed)
        self.assertFalse(lu.parse(bytes(blob) + b'x')['total_length_ok'])
        with self.assertRaises(lu.ImageError):
            lu.parse(b'short')
        with self.assertRaises(lu.ImageError):
            lu.build(b'', 'kernel', name=b'x' * 33)

    @unittest.skipUnless(shutil.which('mkimage'), 'mkimage (u-boot-tools) not installed')
    def test_identical_to_mkimage(self):
        payload = os.urandom(5000)
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'p'
            src.write_bytes(payload)
            env = dict(os.environ, SOURCE_DATE_EPOCH='0')
            for kind, args in (('kernel', ['-T', 'kernel', '-a', '0x8000', '-e', '0x8000', '-n', lu.NAMES['kernel']]),
                               ('ramdisk', ['-T', 'ramdisk', '-a', '0', '-e', '0', '-n', ''])):
                out = Path(td) / kind
                subprocess.run(['mkimage', '-A', 'arm', '-O', 'linux', '-C', 'none', *[a if isinstance(a, str) else
                                                                                         a.decode() for a in args],
                                '-d', str(src), str(out)], check=True, capture_output=True, env=env)
                self.assertEqual(out.read_bytes(), lu.build(payload, kind), kind)


class InitramfsTests(unittest.TestCase):
    def build(self, spec=CONTENTS, files=None):
        return initramfs.build(spec, files or spec_files())

    def failed(self, blob, spec=CONTENTS):
        rows, _ = initramfs.check(blob, spec)
        return [r['check'] for r in rows if not r['passed']]

    def test_deterministic_and_valid(self):
        c1, g1 = self.build()
        c2, g2 = self.build()
        self.assertEqual((c1, g1), (c2, g2))
        self.assertEqual(self.failed(g1), [])
        self.assertEqual(self.failed(lu.build(g1, 'ramdisk')), [])
        names = [e['name'] for e in initramfs.parse_cpio(c1)[:-1]]
        self.assertEqual(names, sorted(names))
        self.assertEqual(gzip.decompress(g1), c1)

    def test_gzip_is_stored_and_implementation_independent(self):
        for n in (0, 1, 0xFFFF, 0x10000, 0x2FFFF):
            data = bytes(range(256)) * (n // 256) + bytes(n % 256)
            g = initramfs.gzip_deterministic(data)
            self.assertEqual(gzip.decompress(g), data)
            self.assertEqual(g[:10], b'\x1f\x8b\x08\x00\0\0\0\0\x00\xff')
            blocks = max(1, -(-n // 0xFFFF))
            self.assertEqual(len(g), 10 + 5 * blocks + n + 8)        # stored: 5-byte block headers, no compression
        _, gz = self.build()
        recompressed = gzip.compress(gzip.decompress(gz), 9, mtime=0)   # a zlib-compressed member of the same cpio
        self.assertIn('gzip member uses stored deflate blocks (implementation-independent bytes)',
                      self.failed(recompressed))

    @unittest.skipUnless(shutil.which('cpio'), 'GNU cpio not installed')
    def test_gnu_cpio_reads_the_archive(self):
        cpio, _ = self.build()
        out = subprocess.run(['cpio', '-it', '--quiet'], input=cpio, capture_output=True, check=True).stdout.decode()
        self.assertEqual(out.split(), sorted(e['path'].lstrip('/') for e in CONTENTS['entries']))

    def test_structural_corruption_rejected(self):
        cpio, gz = self.build()
        self.assertIn('gzip member intact (CRC, length, no trailing data)', self.failed(gz + b'\0'))
        bad = bytearray(gz)
        bad[-6] ^= 0xFF                      # CRC32 trailer
        self.assertIn('gzip member intact (CRC, length, no trailing data)', self.failed(bytes(bad)))
        self.assertIn('gzip member intact (CRC, length, no trailing data)', self.failed(gz[:len(gz) // 2]))
        broken = cpio.replace(b'070701', b'070707', 2)
        self.assertTrue(any('newc' in f for f in self.failed(initramfs.gzip_deterministic(broken))))
        no_trailer = cpio[:cpio.rindex(b'070701')]
        self.assertTrue(any('newc' in f for f in self.failed(initramfs.gzip_deterministic(no_trailer))))

    def test_content_policy_violations_rejected(self):
        spec = copy.deepcopy(CONTENTS)
        spec['entries'].append({'path': '/root/.ssh/id_rsa', 'type': 'file', 'mode': '0600'})
        _, gz = initramfs.build(spec, {'/init': arm_elf(), '/root/.ssh/id_rsa': b'-----BEGIN PRIVATE KEY-----'})
        self.assertIn('exactly the specified entries (no host files)', self.failed(gz))
        # wrong owner and timestamp
        cpio, _ = self.build()
        ents = initramfs.parse_cpio(cpio)
        hacked = bytearray(cpio)
        off = cpio.index(b'init\0') - 110
        hacked[off + 6 + 16:off + 6 + 24] = b'000003E8'        # uid 1000
        self.assertIn('ownership root:root and mtime 0 for every entry',
                      self.failed(initramfs.gzip_deterministic(bytes(hacked))))
        self.assertEqual(len(ents), len(CONTENTS['entries']) + 1)
        # wrong permissions on /init
        spec = copy.deepcopy(CONTENTS)
        for e in spec['entries']:
            if e['path'] == '/init':
                e['mode'] = '0644'
        _, gz = initramfs.build(spec, spec_files())
        self.assertIn('/init: type, permissions', self.failed(gz))
        # wrong device number for /dev/console
        spec = copy.deepcopy(CONTENTS)
        for e in spec['entries']:
            if e['path'] == '/dev/console':
                e['minor'] = 2
        _, gz = initramfs.build(spec, spec_files())
        self.assertIn('/dev/console: type, permissions and device number', self.failed(gz))

    def test_unsorted_archive_rejected(self):
        ents = initramfs.entries_from_spec(CONTENTS, spec_files())
        cpio = initramfs.build_cpio(list(reversed(ents)))
        failed = self.failed(initramfs.gzip_deterministic(cpio))
        self.assertIn('entries in sorted path order', failed)
        self.assertIn('every parent directory precedes its children', failed)

    def test_init_must_be_static_arm_eabi5_hard_float(self):
        cases = {'EM_ARM (40)': arm_elf(machine=62), 'no PT_INTERP (static)': arm_elf(interp=True),
                 'no PT_DYNAMIC (no shared libraries)': arm_elf(dynamic=True),
                 'EABI version 5': arm_elf(flags=0x04000400),
                 'hard-float ABI flag (EF_ARM_ABI_FLOAT_HARD)': arm_elf(flags=0x05000200),
                 'entry point inside an executable PT_LOAD': arm_elf(entry=0x90000),
                 'no unexpected host paths or secrets in the file': arm_elf(extra=b'/home/builder/linux')}
        for check, elf in cases.items():
            _, gz = initramfs.build(CONTENTS, spec_files(elf))
            self.assertIn(f'/init ELF: {check}', self.failed(gz), check)
        _, gz = initramfs.build(CONTENTS, spec_files(b'#!/bin/sh\n'))
        self.assertIn('/init ELF: ELF magic', self.failed(gz))

    def test_required_strings_in_init(self):
        _, gz = initramfs.build(CONTENTS, spec_files(arm_elf()[:0x200]))
        self.assertIn("/init contains 'ATM7039S-USERSPACE-OK'", self.failed(gz))


class MemoryLayoutPart2Tests(unittest.TestCase):
    def setUp(self):
        self.spec = ml.load_spec()

    def zimage(self, inflated=0x25B2A0, bss=0x2C6C0, size=DECOMP['edata']):
        z = bytearray(size)
        table = 0x30C
        struct.pack_into('<6I', z, 0x24, ml.ZIMAGE_MAGIC, 0, size, 0x04030201, 0x45454545, table)
        struct.pack_into('<7I', z, table, 6, ml.ZIMAGE_TABLE_MAGIC, size - 4, bss, 0x8000, 0x10000, 0)
        struct.pack_into('<I', z, size - 4, inflated)
        return bytes(z)

    def test_head_s_relocation_arithmetic(self):
        r = ml.relocation_from(DECOMP)
        self.assertEqual(r['reloc_code_size'], 0x900)       # (0x930 - 0xdc + 256) & ~255
        self.assertEqual(r['copy_start'], 0xC0)             # restart & ~31
        res = ml.run(self.spec, zimage=self.zimage(), initrd=b'\0' * 0x1549, dtb=None, decompressor=DECOMP)
        regions = {x['id']: x for x in res['regions']}
        dest = (0x8000 + 0x25B2A0 + 0x900) & ~255
        self.assertEqual(regions['decompressor-workspace']['start'], hex(dest))
        # end = stack_end + (dest - copy_start) + MALLOC_SIZE
        self.assertEqual(int(regions['decompressor-workspace']['end'], 16), 0x103768 + dest - 0xC0 + 0x10000)
        self.assertEqual(regions['decompressor-inplace-stack']['start'], hex(0x8000 + 0x102750))
        self.assertEqual(res['allowances_used'], [])
        self.assertIn('kernel_end_to_initrd', res['margins'])
        self.assertEqual(res['result'], 'PASS')

    def test_unsafe_relocation_rejected(self):
        res = ml.run(self.spec, zimage=self.zimage(inflated=0x01F00000), initrd=b'\0' * 0x1000, decompressor=DECOMP)
        failed = [c['check'] for c in res['checks'] if not c['passed']]
        self.assertIn('C2-workspace-below-initrd', failed)       # kernel + BSS still fit: only the relocation fails
        self.assertNotIn('C1-kernel-below-initrd', failed)
        with self.assertRaises(ml.LayoutError):        # ELF from a different build than the zImage
            ml.run(self.spec, zimage=self.zimage(size=0x200000), decompressor=DECOMP)

    def test_initrd_overlapping_dtb_rejected(self):
        res = ml.run(self.spec, zimage=self.zimage(), initrd=b'\0' * 0x01900000, decompressor=DECOMP)
        self.assertIn('C3-initrd-below-dtb', [c['check'] for c in res['checks'] if not c['passed']])


def ring(records, count=4096, size=1 << 17):
    """Synthetic 32-bit printk ring buffer: list of (index, seq, state, text)."""
    descs, infos, data = bytearray(count * 12), bytearray(count * 88), bytearray(size)
    pos = 0
    for idx, seq, state, text in records:
        t = text.encode()
        struct.pack_into('<3I', descs, idx * 12, state << 30, pos, pos + 4 + len(t))
        struct.pack_into('<QQHBB', infos, idx * 88, seq, seq * 1000, len(t), 0, 6 << 5)
        struct.pack_into('<I', data, pos, seq)
        data[pos + 4:pos + 4 + len(t)] = t
        pos += (4 + len(t) + 3) & ~3
    mem = {0x1000: bytes(descs), 0x100000: bytes(infos), 0x200000: bytes(data)}
    syms = {'_printk_rb_static_descs': 0x1000, '_printk_rb_static_infos': 0x100000, '__log_buf': 0x200000}
    return (lambda a, n: mem[a][:n]), syms


class PrintkDecoderTests(unittest.TestCase):
    def test_committed_records_in_sequence_order(self):
        read, syms = ring([(1, 1, 2, 'second'), (0, 0, 2, 'first'), (2, 2, 1, 'third (committed)'),
                           (3, 3, 0, 'reserved, not yet committed'), (5, 4102, 2, 'stale index (seq mismatch)')])
        recs, skipped = linux_printk.decode(read, syms)
        self.assertEqual([r['text'] for r in recs], ['first', 'second', 'third (committed)'])
        self.assertEqual(skipped, 2)
        self.assertEqual(recs[0]['level'], 6)
        self.assertTrue(linux_printk.format_records(recs)[1].endswith('second'))


class ScreenAndMarkerTests(unittest.TestCase):
    def framebuffer(self, text_rows, glyphs, marker=True):
        fb = bytearray(ge.FB_SIZE)
        inv = {v: k for k, v in glyphs.items()}
        for r, line in enumerate(text_rows):
            for c, ch in enumerate(line):
                g = inv[ch]
                for y in range(16):
                    for x in range(8):
                        if g[y] & (0x80 >> x):
                            struct.pack_into('<I', fb, (r * 16 + y) * ge.STRIDE + (c * 8 + x) * 4, 0xFFAAAAAA)
        if marker:
            for y in range(16):
                for i in range(16):
                    struct.pack_into('<I', fb, y * ge.STRIDE + 4 * (ge.CP9['x'] + i), ge.CP9['colour'])
            for y in range(16, 20):
                for b in range(32):
                    v = 0xFFFFFFFF if (ge.CP9['word'] >> (31 - b)) & 1 else 0xFF000000
                    struct.pack_into('<I', fb, y * ge.STRIDE + 4 * (ge.CP9['x'] + b), v)
        return bytes(fb)

    def glyphs(self):
        table = {bytes(16): ' '}
        for i, ch in enumerate('ATM7039S-HEARTBEAT12 bu'):
            g = hashlib.sha256(ch.encode()).digest()[:16]
            table[g] = ch
        return table

    def test_glyph_matching_recovers_text(self):
        g = self.glyphs()
        rows = ['', 'ATM7039S-HEARTBEAT 12']
        fb = self.framebuffer(rows, g, marker=False)
        text = ge.screen_text(fb, g)
        self.assertEqual(text[1], 'ATM7039S-HEARTBEAT 12')
        self.assertEqual(text[2], '')

    def test_marker_detection(self):
        fb = self.framebuffer([], self.glyphs())
        self.assertEqual(ge.marker_check(fb), dict(tile=True, word=True))
        bad = bytearray(fb)
        struct.pack_into('<I', bad, 17 * ge.STRIDE + 4 * (ge.CP9['x'] + 31), 0xFF000000)   # last word bit (1)
        self.assertEqual(ge.marker_check(bytes(bad)), dict(tile=True, word=False))
        self.assertEqual(ge.marker_check(bytes(ge.FB_SIZE)), dict(tile=False, word=False))


def boundary(name, pc, sctlr=0x00C5087A, regs=None, extra=None, mmio=0):
    r = dict(r0='0x0', r1='0x0', r2='0x3800000')
    r.update(regs or {})
    rec = dict(boundary=name, reached_pc=hex(pc), at_expected_address=True, registers=r,
               cp15=dict(sctlr=hex(sctlr)), region_sha256=dict(dtb='a', initrd='b', framebuffer='c', kinfo='d'),
               mmio_accesses_since_entry=mmio, i2c_transactions_since_entry=0, gpio_log_entries_since_entry=0)
    rec.update(extra or {})
    return rec


class OfflineExecutionCheckTests(unittest.TestCase):
    def result(self):
        recs = [boundary('linux-entry', 0x8000), boundary('decompressor-relocated', 0x265C1C),
                boundary('decompression-complete', 0x266460,
                         extra=dict(decompressed_image=dict(identical_to_Image=True, sha256='x'))),
                boundary('kernel-entry', 0x8000, sctlr=0x00C55878),
                boundary('kernel-virtual', 0xC01CE2D0, sctlr=0x10C53C7D)]
        return dict(boundaries=recs, reached=[r['boundary'] for r in recs], completed_all_boundaries=True,
                    protected_region_writes_after_entry=[])

    def failed(self, result):
        return [c['check'] for c in loe.checks(result, 0x1549) if not c['passed']]

    def test_complete_run_passes(self):
        self.assertEqual(self.failed(self.result()), [])

    def test_each_failure_mode_detected(self):
        r = self.result()
        r['boundaries'][2]['decompressed_image']['identical_to_Image'] = False
        self.assertIn('decompressed kernel is byte-identical to arch/arm/boot/Image', self.failed(r))
        r = self.result()
        r['boundaries'][1]['at_expected_address'] = False
        self.assertIn('decompressor relocated itself to the address predicted by the memory model', self.failed(r))
        r = self.result()
        r['boundaries'][3]['registers']['r2'] = '0x0'
        self.assertIn('decompressed kernel entered at 0x8000 with r0 = 0 and r2 = DTB (0x3800000)', self.failed(r))
        r = self.result()
        r['boundaries'][3]['cp15']['sctlr'] = hex(0x00C5587D)
        self.assertIn('MMU and caches off at kernel entry (SCTLR.M = SCTLR.C = 0)', self.failed(r))
        r = self.result()
        r['boundaries'][4]['region_sha256']['initrd'] = 'changed'
        self.assertIn('DTB, initrd, framebuffer and kinfo bytes unchanged at every boundary', self.failed(r))
        r = self.result()
        r['protected_region_writes_after_entry'] = [dict(region='framebuffer', address='0xfc00000')]
        self.assertIn('no store into a protected region after the Linux entry', self.failed(r))
        r = self.result()
        r['boundaries'][-1]['mmio_accesses_since_entry'] = 3
        self.assertIn('no MMIO, I2C or GPIO access by Linux code up to the deepest boundary', self.failed(r))
        r = self.result()
        r['boundaries'] = r['boundaries'][:3]
        r['completed_all_boundaries'] = False
        self.assertIn('every planned boundary reached in order', self.failed(r))


class AcceptanceRealArtifactTests(unittest.TestCase):
    UENV = (ROOT / 'linux' / 'boot' / 'uEnv.txt').read_bytes()

    def fixture(self):
        """A final DTB as the original U-Boot leaves it (built with dtc from the candidate source plus the fixups)."""
        dts_dir = ROOT / 'linux' / 'dts'
        src = (dts_dir / 'atm7039s-rg35xx.dts').read_text()
        cand = subprocess.run(['dtc', '-q', '-I', 'dts', '-O', 'dtb', '-i', str(dts_dir), '-'], input=src.encode(),
                              capture_output=True, check=True).stdout
        rd = lu.build(b'\x1f\x8b' + b'\0' * 0x1547, 'ramdisk')
        args = ('console=ttyS3 console=tty0 clk_ignore_unused rdinit=/init loglevel=8 panic=0 '
                'androidboot.dvfslevel=0x705x androidboot.bootdev=sd boot_dev=sd2')
        fixed = src.replace('/dts-v1/;', '/dts-v1/;\n/memreserve/ 0x03800000 0x1000;\n/memreserve/ 0x02000000 0x1549;')
        fixed = fixed.replace('bootargs = "console=tty0 clk_ignore_unused rdinit=/init";',
                              f'bootargs = "{args}";\n\t\tlinux,initrd-start = <0x02000000>;\n'
                              '\t\tlinux,initrd-end = <0x02001549>;')
        self.assertNotEqual(fixed, src)
        final = subprocess.run(['dtc', '-q', '-I', 'dts', '-O', 'dtb', '-p', '0x800', '-i', str(dts_dir), '-'],
                               input=fixed.encode(), capture_output=True, check=True).stdout
        console = ('Verifying Checksum ... OK\n' * 2) + 'Starting kernel ...\n'
        result = dict(console_tail=console, image_in_memory_matches=True, ramdisk_in_memory_matches=True,
                      cpu=dict(pc=0x8000, r0=0, r1=0, r2=0x03800000, cpsr=0x600001D3, sctlr=0x00C5087A))
        return result, final, cand, rd

    def failed(self, result, final, cand, rd, uenv=None):
        rows = acc.real_artifact_checks(result, final, cand, b'', rd, uenv or self.UENV)
        return [r['check'] for r in rows if not r['passed']]

    @unittest.skipUnless(shutil.which('dtc'), 'dtc not installed')
    def test_good_and_bad_handoffs(self):
        result, final, cand, rd = self.fixture()
        self.assertEqual(self.failed(result, final, cand, rd), [])
        r = copy.deepcopy(result)
        r['console_tail'] += 'Bad Data CRC\n'
        self.assertIn('no U-Boot image or ramdisk error message', self.failed(r, final, cand, rd))
        r = copy.deepcopy(result)
        r['cpu']['cpsr'] = 0x60000153          # IRQ unmasked
        self.assertIn('entry CPSR: SVC mode, ARM state, IRQ and FIQ masked', self.failed(r, final, cand, rd))
        r = copy.deepcopy(result)
        r['cpu']['sctlr'] |= 1
        self.assertIn('entry SCTLR: MMU and D-cache off', self.failed(r, final, cand, rd))
        big = copy.deepcopy(result)
        big['console_tail'] = big['console_tail'].replace('Verifying Checksum ... OK\n', '', 1)
        self.assertIn('U-Boot verified the kernel and RAM-disk image checksums ("Verifying Checksum ... OK" twice)',
                      self.failed(big, final, cand, rd))
        bigger = lu.build(b'\0' * 0x2000, 'ramdisk')
        self.assertIn('initrd end = 0x02000000 + ramdisk payload size', self.failed(result, final, cand, bigger))
        other_uenv = self.UENV.replace(b'panic=0', b'panic=5')
        self.assertIn('final command line = "console=ttyS3 " + uEnv bootargs + vendor tokens only',
                      self.failed(result, final, cand, rd, other_uenv))


class BuildDefinitionTests(unittest.TestCase):
    def setUp(self):
        self.lock = lb.load_lock()

    def test_pinned_revision_is_consistent_everywhere(self):
        commit = self.lock['sources']['linux']['commit']
        contract = json.loads((ROOT / 'specifications' / 'linux-bringup-contract.json').read_text())
        policy = json.loads((ROOT / 'linux' / 'config' / 'kconfig-policy.json').read_text())
        self.assertEqual(commit, contract['sources']['linux']['revision'])
        self.assertEqual(commit, policy['linux_revision'])
        self.assertRegex(self.lock['sources']['linux']['tree'], r'^[0-9a-f]{40}$')
        self.assertEqual(self.lock['sources']['patches']['applied'], [])

    def test_reproducibility_environment_is_fixed(self):
        cmd = lb.make_cmd('/src', '/out', 'zImage')
        for k in ('RUSTC', 'PAHOLE', 'BINDGEN'):        # host rustc/pahole must not reach .config (IKCONFIG embeds it)
            self.assertIn(f'{k}={self.lock["reproducibility"]["make_variables"][k]}', cmd)
            self.assertIsNone(shutil.which(self.lock['reproducibility']['make_variables'][k]))
        probes = self.lock['reproducibility']['expected_toolchain_probes']
        self.assertEqual((probes['RUSTC_VERSION'], probes['PAHOLE_VERSION']), ('0', '0'))
        env = lb.make_env(self.lock, 'l2-test')
        self.assertEqual(env['KBUILD_BUILD_VERSION'], 'l2-test')
        for k in ('KBUILD_BUILD_TIMESTAMP', 'KBUILD_BUILD_USER', 'KBUILD_BUILD_HOST', 'LOCALVERSION', 'SOURCE_DATE_EPOCH'):
            self.assertIn(k, env)
        self.assertIn('-static', self.lock['init_cflags'])
        self.assertIn('-nostdlib', self.lock['init_cflags'])
        self.assertIn('-Werror', self.lock['init_cflags'])

    def test_build_identity_depends_on_every_input(self):
        d = lb.input_digests()
        ident = lb.build_identity(self.lock, d)
        self.assertRegex(ident, r'^l2-[0-9a-f]{13}$')
        self.assertEqual(ident, lb.build_identity(self.lock, dict(d)))
        for k in d:
            changed = dict(d, **{k: '0' * 64})
            self.assertNotEqual(lb.build_identity(self.lock, changed), ident, k)
        self.assertIn('linux/initramfs/init.c', d)
        self.assertIn('linux/config/atm7039s-bringup.config', d)

    def test_source_verification_rejects_wrong_or_dirty_checkout(self):
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(['git', 'init', '-q', td], check=True)
            Path(td, 'Makefile').write_text('VERSION = 6\n')
            subprocess.run(['git', '-C', td, 'add', '.'], check=True)
            subprocess.run(['git', '-C', td, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'x'],
                           check=True)
            with self.assertRaisesRegex(lb.BuildError, 'not the pinned'):
                lb.verify_source(td, self.lock)

    def test_verify_refuses_an_interrupted_build(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, 'BUILD-INCOMPLETE').write_text('x')
            with self.assertRaisesRegex(lb.BuildError, 'BUILD-INCOMPLETE'):
                lb.verify(td)

    def test_boot_label_and_contents(self):
        self.assertIn('NOT APPROVED FOR PHYSICAL EXECUTION', lb.WARNING)
        init_c = (ROOT / 'linux' / 'initramfs' / 'init.c').read_text()
        self.assertIn('NOT APPROVED FOR PHYSICAL EXECUTION', init_c)
        for forbidden in ('/dev/mem', 'reboot(', 'LINUX_REBOOT', 'i2c'):
            self.assertNotIn(forbidden, init_c.split('*/', 1)[1], forbidden)   # code after the header comment
        self.assertEqual({e['path'] for e in CONTENTS['entries'] if e['type'] == 'file'}, {'/init'})


@unittest.skipUnless(BUILD, 'set ATM7039S_LINUX_BUILD to a tools/linux_build.py output directory')
class RealBuildTests(unittest.TestCase):
    def test_verify_passes(self):
        rows = lb.verify(BUILD)
        self.assertEqual([r['check'] for r in rows if not r['passed']], [])

    def test_resolved_config_is_the_compiled_one(self):
        m = json.loads((BUILD / 'manifest.json').read_text())
        self.assertEqual(m['kernel']['config']['sha256'], lb.file_sha(BUILD / 'kernel' / '.config'))
        self.assertEqual(m['validation']['kconfig'], 'PASS')
        self.assertEqual(m['kernel']['compiler_warnings'], [])
        self.assertTrue(m['kernel']['release'].endswith('-atm7039s-exp'))

    def test_tampered_boot_file_detected(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            for d in ('kernel',):
                os.symlink(BUILD / d, t / d)
            for d in ('boot', 'initramfs', 'dts'):
                shutil.copytree(BUILD / d, t / d)
            shutil.copy(BUILD / 'manifest.json', t / 'manifest.json')
            b = bytearray((t / 'boot' / 'ramdisk.img').read_bytes())
            b[-1] ^= 1
            (t / 'boot' / 'ramdisk.img').write_bytes(bytes(b))
            failed = [r['check'] for r in lb.verify(t) if not r['passed']]
            self.assertIn('boot/ramdisk.img matches the manifest', failed)
            self.assertIn('validation: ramdisk', failed)

    def test_memory_layout_uses_only_measurements(self):
        m = json.loads((BUILD / 'manifest.json').read_text())
        srcs = m['memory_layout']['size_sources']
        for k in ('zimage_size', 'inflated_size', 'kernel_bss_size', 'initrd_size', 'dtb_size', 'reloc_code_allowance',
                  'decompressor_bss_stack_allowance'):
            self.assertEqual(srcs[k], 'artifact', k)
        self.assertTrue(all(int(v, 16) > 0 for v in m['memory_layout']['margins'].values()))


class CommittedEvidenceTests(unittest.TestCase):
    def load(self, name):
        p = EVIDENCE / name
        if not p.exists():
            self.skipTest(f'{name} not committed')
        return json.loads(p.read_text())

    def test_evidence_refers_to_one_build(self):
        man = self.load('part2-build-manifest.json')
        ident = man['build_identity']
        boot = {k: v['sha256'] for k, v in man['boot_files'].items()}
        rep = self.load('part2-reproducibility.json')
        self.assertTrue(rep['comparison']['identical'])
        self.assertEqual({f['file']: f['sha256_a'] for f in rep['comparison']['files']}['boot/uImage'], boot['uImage'])
        accp = self.load('part2-firmware-acceptance.json')
        real = [c for c in accp['cases'] if c['case'] == 'real-image-set'][0]
        self.assertEqual(real['image_sha256'], boot['uImage'])
        self.assertEqual(real['ramdisk_sha256'], boot['ramdisk.img'])
        self.assertEqual(real['dtb_sha256'], boot['kernel.dtb'])
        self.assertEqual(real['result'], 'ACCEPTED')
        self.assertTrue(all(c['as_expected'] for c in accp['cases']))
        self.assertEqual({c['expected'] for c in accp['cases'] if c['case'] != 'real-image-set'}, {'reject'})
        gen = self.load('part2-generic-emulation.json')
        self.assertEqual(gen['build_identity'], ident)
        self.assertIn('NOT ATM7039S hardware validation', gen['classification'])
        self.assertIn('not a Linux boot', accp['classification'])

    def test_reference_build_matches_the_current_inputs(self):
        """The committed reference manifest must describe the committed build inputs (regenerate it otherwise)."""
        man = self.load('part2-build-manifest.json')
        self.assertEqual(man['inputs'], lb.input_digests())
        self.assertEqual(man['build_identity'], lb.build_identity(lb.load_lock(), lb.input_digests()))
        self.assertEqual(man['sources']['linux']['commit'], lb.load_lock()['sources']['linux']['commit'])
        self.assertEqual(man['validation'], {k: 'PASS' for k in man['validation']})

    def test_execution_evidence_is_labelled_and_bounded(self):
        accp = self.load('part2-firmware-acceptance.json')
        real = [c for c in accp['cases'] if c['case'] == 'real-image-set'][0]
        lx = real['linux_execution']
        self.assertIn('not a Linux boot', lx['classification'])
        self.assertTrue(all(c['passed'] for c in real['linux_execution_checks']))
        self.assertEqual(lx['reached'][:5], list(loe.BOUNDARIES))


if __name__ == '__main__':
    unittest.main()
