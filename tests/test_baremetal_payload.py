"""Bare-metal framebuffer diagnostic payload (PR #11 part 1): build identity, static checks, isolated execution,
memory bounds, legacy image and the spare-card operator tool (simulated card; no hardware, no firmware)."""
import hashlib
import json
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'baremetal'))
sys.path.insert(0, str(ROOT / 'tools'))
import build  # noqa: E402
import card  # noqa: E402
import emulate  # noqa: E402
import pattern  # noqa: E402

REAL_IDENTIFY = card.identify

MANIFEST = json.loads((ROOT / 'baremetal/manifest.json').read_text())
HAVE_TOOLCHAIN = all(shutil.which(n) or any(shutil.which(f'{n}-{v}') for v in range(14, 31))
                     for n in ('llvm-mc', 'ld.lld', 'llvm-objcopy', 'llvm-objdump'))
_BUILT = {}


def built():
    """Build once per test run into a temporary directory (never the committed tree)."""
    if 'record' not in _BUILT:
        out = Path(tempfile.mkdtemp(prefix='fbdiag-'))
        _BUILT.update(record=build.build('llvm', out), out=out)
    return _BUILT['record'], _BUILT['out']


class PatternSpecification(unittest.TestCase):
    """Hand-picked probes of the written specification, independent of both the assembly and pattern.py logic."""

    def test_probes(self):
        probes = {(0, 0): 'white', (639, 479): 'white', (7, 100): 'white', (8, 100): 'red', (632, 100): 'white',
                  (631, 100): 'blue', (100, 7): 'white', (100, 472): 'white', (16, 16): 'white', (63, 63): 'white',
                  (64, 63): 'red', (63, 64): 'red', (212, 100): 'red', (213, 100): 'green', (427, 100): 'green',
                  (428, 100): 'blue', (224, 144): 'black', (255, 175): 'black', (256, 144): 'white',
                  (224, 176): 'white', (256, 176): 'black', (415, 335): 'black', (416, 335): 'green',
                  (415, 336): 'green', (223, 200): 'green', (300, 143): 'green'}
        names = {pattern.WHITE: 'white', pattern.BLACK: 'black', pattern.RED: 'red', pattern.GREEN: 'green',
                 pattern.BLUE: 'blue'}
        for (x, y), want in probes.items():
            self.assertEqual(names[pattern.pixel(x, y)], want, (x, y))

    def test_geometry_and_extent(self):
        self.assertEqual((pattern.FB_BASE, pattern.FB_END), (0x0FC00000, 0x0FD2C000))
        self.assertEqual(pattern.FB_END - pattern.FB_BASE, 0x12C000)          # 640 * 480 * 4
        self.assertEqual(pattern.STRIDE, 2560)
        self.assertEqual(pattern.FB_BASE % 4096, 0)
        self.assertLessEqual(pattern.FB_END, 0x10000000)                      # inside the 256 MiB model
        self.assertLess(pattern.FB_BASE, pattern.FB_END)                      # no 32-bit wrap
        self.assertEqual(len(pattern.framebuffer_bytes()), 0x12C000)

    def test_committed_reference_picture(self):
        png = build.expected_png()
        self.assertEqual((ROOT / 'baremetal/expected-pattern.png').read_bytes(), png)
        self.assertEqual(hashlib.sha256(png).hexdigest(), MANIFEST['identity']['expected_pattern_png_sha256'])

    def test_framebuffer_clear_of_live_handoff_data(self):
        """The written extent avoids the payload, the DT, the initrd and the kinfo carve-out, and lies in the
        region U-Boot itself reserves at the handoff (evidence/firmware/uboot-linux-handoff.json)."""
        doc = json.loads((ROOT / 'evidence/firmware/uboot-linux-handoff.json').read_text())
        fb = (pattern.FB_BASE, pattern.FB_END)
        payload = (0x8000, 0x8000 + MANIFEST['identity']['payload']['size'])
        fdt = doc['boundary']['fdt']
        initrd = (int(doc['boundary']['initrd_from_chosen']['start'][0], 16),
                  int(doc['boundary']['initrd_from_chosen']['end'][0], 16))
        others = dict(payload=payload, uimage=(0x7FC0, payload[1]), fdt=(fdt['address'], fdt['address'] + 0x8000),
                      initrd=(initrd[0] - 64, initrd[1]), kinfo=(0x0FB00000, 0x0FC00000),
                      uboot_text=(0x0FF05000, 0x0FFEF344), page_table=(0x0FFF0000, 0x0FFF4000))
        for name, (lo, hi) in others.items():
            self.assertFalse(lo < fb[1] and fb[0] < hi, name)
        reserved = doc['boundary']['lmb']['table']['reserved']['regions']
        self.assertTrue(any(a <= fb[0] and fb[1] <= a + n for a, n in reserved))


class LegacyImage(unittest.TestCase):
    def test_header_fields_and_crcs(self):
        payload = bytes(range(256)) * 3
        blob = build.uimage(payload)
        h = build.check_uimage(blob, payload)
        self.assertEqual((h['magic'], h['load'], h['entry'], h['os'], h['arch'], h['type'], h['compression']),
                         (0x27051956, 0x8000, 0x8000, 5, 2, 2, 0))
        self.assertEqual(blob, build.uimage(payload))                          # deterministic
        broken = bytearray(blob)
        broken[100] ^= 1
        with self.assertRaises(build.BuildError):
            build.check_uimage(bytes(broken), payload)

    def test_matches_the_stock_kernel_header_class(self):
        """Same os/arch/type/compression/load/entry as the stock kernel bootm accepted (PR #10 handoff)."""
        stock = json.loads((ROOT / 'evidence/firmware/uboot-linux-handoff.json').read_text())['boundary']['kernel_header']
        h = MANIFEST['identity']['image']['header']
        self.assertEqual((stock['os'], stock['arch'], stock['type'], stock['compression'], stock['load'], stock['entry']),
                         (5, 2, 2, 0, int(h['load'], 16), int(h['entry'], 16)))


@unittest.skipUnless(HAVE_TOOLCHAIN, 'LLVM assembler/linker not installed (CI installs llvm and lld)')
class BuiltPayload(unittest.TestCase):
    def test_build_reproduces_the_committed_identity(self):
        record, out = built()
        self.assertEqual(record['identity'], MANIFEST['identity'])
        self.assertEqual(record['disassembly'], MANIFEST['disassembly'])
        image = (out / 'fb_diag.uimg').read_bytes()
        self.assertEqual(hashlib.sha256(image).hexdigest(), MANIFEST['identity']['image']['sha256'])

    def test_static_checks_reject_a_load_instruction(self):
        _, out = built()
        payload = (out / 'fb_diag.bin').read_bytes()
        ldr = struct.pack('<I', 0xE5943000)                                   # ldr r3, [r4]
        with self.assertRaises(build.BuildError):
            build.check_instructions(payload[:-4] + ldr + payload[-4:])

    def test_isolated_execution(self):
        _, out = built()
        r = emulate.run((out / 'fb_diag.bin').read_bytes())
        self.assertIsNone(r['error'])
        self.assertEqual(r['terminal_pc'], int(MANIFEST['identity']['terminal_address'], 16))
        self.assertEqual((r['fetch_outside'], r['data_reads'], r['bad_writes'], r['invalid_accesses']), ([], [], [], []))
        self.assertEqual(r['writes'], 640 * 480)
        self.assertEqual((r['pixels_written_once'], r['pixels_unwritten'], r['pixels_rewritten']), (640 * 480, 0, 0))
        self.assertEqual((r['first_write'], r['last_write']), (pattern.FB_BASE, pattern.FB_END - 4))
        self.assertEqual(r['framebuffer'], pattern.framebuffer_bytes())
        self.assertEqual(r['final_cpsr'] & 0x1FF, 0x1D3)                      # SVC, A/I/F still masked

    def test_harness_detects_an_out_of_bounds_write(self):
        """Negative control: one more row (cmp r1, #481 is not encodable; patch the row limit to 484) runs past
        the framebuffer end, and the harness reports it instead of passing."""
        _, out = built()
        payload = bytearray((out / 'fb_diag.bin').read_bytes())
        i = payload.find(struct.pack('<I', 0xE3510E1E))                       # cmp r1, #480
        self.assertGreater(i, 0)
        payload[i:i + 4] = struct.pack('<I', 0xE3510F79)                       # cmp r1, #484
        r = emulate.run(bytes(payload))
        self.assertTrue(r['invalid_accesses'] or r['bad_writes'] or r['error'])
        self.assertIsNone(r['terminal_pc'])


class OperatorTool(unittest.TestCase):
    """prepare/restore against a simulated card folder. Catalogue hashes are replaced by those of fake files."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fbcard-'))
        self.boot = self.tmp / 'card'
        self.boot.mkdir()
        self.files = {'uImage': b'original kernel', 'RAMDISK.IMG': b'ramdisk', 'KERNEL.DTB': b'dtb', 'uEnv.txt': b'env'}
        for n, d in self.files.items():
            (self.boot / n).write_bytes(d)
        self.image = build.uimage(b'\x00' * 228)
        cat = {'uImage': dict(sha256=hashlib.sha256(b'original kernel').hexdigest()),
               'ramdisk.img': dict(sha256=hashlib.sha256(b'ramdisk').hexdigest()),
               'kernel.dtb': dict(sha256=hashlib.sha256(b'dtb').hexdigest()),
               'uEnv.txt': dict(sha256=hashlib.sha256(b'env').hexdigest())}
        ident = dict(image=dict(sha256=hashlib.sha256(self.image).hexdigest(), size=len(self.image)))
        self.found = dict(status='found', card=dict(id='windows-disk-3', number=3, model='Reader', bus='USB',
                                                    size=32 * 10 ** 9, partitions=[], is_system=False),
                          stage='booted', boot_mount=str(self.boot), share_mount=None, others=[], problems=[])
        (self.tmp / 'fb_diag.uimg').write_bytes(self.image)
        patches = [mock.patch.object(card, 'catalogue', lambda: cat), mock.patch.object(card, 'manifest', lambda: ident),
                   mock.patch.object(card, 'DATA', self.tmp / 'data'),
                   mock.patch.object(card, 'identify', lambda inventory=None: self.found),
                   mock.patch.object(card, 'check_raw', lambda data: [dict(file='sfvd', status='PASS', detail='ok')]),
                   mock.patch.object(card, 'base_record', lambda kind, found: dict(kind=kind))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp)

    def args(self, **kw):
        return mock.Mock(**dict(dict(image=str(self.tmp / 'fb_diag.uimg'), skip_raw_check=False, original=None), **kw))

    def test_prepare_then_restore(self):
        letter = str(self.boot)
        card.prepare(self.args(), ask=lambda prompt: letter, raw=b'')
        self.assertEqual((self.boot / 'uImage').read_bytes(), self.image)
        self.assertFalse((self.boot / 'uImage.new').exists())
        self.assertEqual((self.tmp / 'data/backup/uImage.koriki-v1.0').read_bytes(), b'original kernel')
        for n in ('RAMDISK.IMG', 'KERNEL.DTB', 'uEnv.txt'):
            self.assertEqual((self.boot / n).read_bytes(), self.files[n])
        card.restore(self.args(), ask=lambda prompt: letter)
        self.assertEqual((self.boot / 'uImage').read_bytes(), b'original kernel')
        logs = sorted(p.name.split('-')[0] for p in (self.tmp / 'data').glob('*.json'))
        self.assertEqual(logs, ['prepare', 'restore'])

    def test_wrong_confirmation_changes_nothing(self):
        with self.assertRaises(card.Stop):
            card.prepare(self.args(), ask=lambda prompt: 'Z', raw=b'')
        self.assertEqual((self.boot / 'uImage').read_bytes(), b'original kernel')
        self.assertFalse((self.tmp / 'data').exists())

    def test_baseline_mismatch_changes_nothing(self):
        (self.boot / 'KERNEL.DTB').write_bytes(b'edited dtb')
        with self.assertRaises(card.Stop):
            card.prepare(self.args(), ask=lambda prompt: str(self.boot), raw=b'')
        self.assertEqual((self.boot / 'uImage').read_bytes(), b'original kernel')

    def test_boot_scr_or_failed_raw_check_stops(self):
        (self.boot / 'boot.scr').write_bytes(b'x')
        with self.assertRaises(card.Stop):
            card.prepare(self.args(), ask=lambda prompt: str(self.boot), raw=b'')
        (self.boot / 'boot.scr').unlink()
        with mock.patch.object(card, 'check_raw', lambda d: [dict(file='sfvd', status='FAIL', detail='missing')]):
            with self.assertRaises(card.Stop):
                card.prepare(self.args(), ask=lambda prompt: str(self.boot), raw=b'')
        self.assertEqual((self.boot / 'uImage').read_bytes(), b'original kernel')

    def test_unreviewed_image_is_refused(self):
        bad = self.tmp / 'other.uimg'
        bad.write_bytes(self.image[:-1] + b'\x01')
        with self.assertRaises(card.Stop):
            card.load_image(str(bad))

    def test_image_from_ci_artifact_zip(self):
        z = self.tmp / 'bare-metal-payload.zip'
        with zipfile.ZipFile(z, 'w') as f:
            f.writestr('fb_diag.uimg', self.image)
        self.assertEqual(card.load_image(str(z))[1], self.image)

    def test_ambiguous_or_missing_card_stops(self):
        with self.assertRaises(card.Stop):
            REAL_IDENTIFY(inventory=[])


if __name__ == '__main__':
    unittest.main()
