"""PR #11 part 2: the second-generation diagnostic payload (baremetal/diag/).

Software verification only. The emulated runs execute the payload's own instructions against declared scenarios
(synthetic, invented values); they are not hardware observations. Toolchain-dependent tests skip when clang/lld
are missing (the Windows operator job); the host tools (decoder, format, comparison) always run.
"""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
DIAG = ROOT / 'baremetal' / 'diag'
sys.path.insert(0, str(DIAG))

import capture_format as cf  # noqa: E402
import inventory  # noqa: E402

HAVE_TOOLCHAIN = all(shutil.which(t) or any(shutil.which(f'{t}-{v}') for v in range(14, 31))
                     for t in ('clang', 'ld.lld', 'llvm-objcopy', 'llvm-objdump'))
try:
    import unicorn  # noqa: F401
    import capstone  # noqa: F401
    HAVE_EMU = True
except ImportError:
    HAVE_EMU = False
try:
    import cv2  # noqa: F401
    import zxingcpp  # noqa: F401
    HAVE_OPTICAL = True
except ImportError:
    HAVE_OPTICAL = False

_BUILT = {}


def diag_build_module():
    import importlib.util
    if 'module' not in _BUILT:
        spec = importlib.util.spec_from_file_location('diag2_build', DIAG / 'build.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _BUILT['module'] = mod
    return _BUILT['module']


def uboot_accept_module():
    import importlib.util
    if 'uboot_accept' not in _BUILT:
        spec = importlib.util.spec_from_file_location('review_uboot_accept', ROOT / 'baremetal' / 'uboot_accept.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _BUILT['uboot_accept'] = mod
    return _BUILT['uboot_accept']


def diag_handoff():
    import importlib.util
    if 'handoff' not in _BUILT:
        spec = importlib.util.spec_from_file_location('diag2_handoff', DIAG / 'handoff.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _BUILT['handoff'] = mod
    return _BUILT['handoff']


def built():
    if 'records' not in _BUILT:
        diag_build = diag_build_module()
        out = Path(tempfile.mkdtemp(prefix='diag2-'))
        _BUILT['records'] = diag_build.build(out)
        _BUILT['out'] = out
    return _BUILT['out'], _BUILT['records']


_RUNS = {}


def diag_emulate():
    """baremetal/diag/emulate.py under a unique module name (baremetal/emulate.py is the first payload's)."""
    import importlib.util
    if 'emulate' not in _BUILT:
        spec = importlib.util.spec_from_file_location('diag2_emulate', DIAG / 'emulate.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _BUILT['emulate'] = mod
    return _BUILT['emulate']


def emulate(name, mutate=None, profile='full', snapshots=False):
    """Run the payload once per named scenario (cached for the test session)."""
    emu = diag_emulate()
    if name not in _RUNS:
        out, _ = built()
        sc = emu.synthetic_scenario()
        if mutate:
            mutate(sc)
        _RUNS[name] = emu.run(profile, sc, out=out, snapshots=[] if snapshots else None)
    return _RUNS[name]


def pmic_writes(result):
    return [(x[1], x[2]) for x in result['pmic_log'] if x[0] == 'w']


class InventoryTests(unittest.TestCase):
    def test_committed_json_matches_generator(self):
        self.assertEqual((DIAG / 'measurements.json').read_text(), inventory.serial(inventory.document()))

    def test_rows_are_complete_and_unique(self):
        doc = inventory.document()
        ids = [m['id'] for m in doc['measurements']]
        self.assertEqual(len(ids), len(set(ids)))
        for m in doc['measurements']:
            for key in ('purpose', 'evidence', 'cls', 'semantics', 'side_effects', 'priority', 'status', 'safety'):
                self.assertIn(key, m, m['id'])
            for e in m['evidence']:
                self.assertIn(e, doc['sources'], m['id'])
            if m['kind'] == 'mmio':
                self.assertEqual(m['address'] % 4, 0)
                self.assertTrue(0xb0000000 <= m['address'] < 0xb4000000)

    def test_excluded_registers_are_never_measured(self):
        addrs = {m.get('address') for m in inventory.document()['measurements']}
        for forbidden in (0xb002010c, 0xb002000c, 0xb0020634, 0xb0238028, 0xb0126004, 0xb0126008, 0xb0174014,
                          0xb0150000, 0xb0150004):
            self.assertNotIn(forbidden, addrs)
        regs = {m.get('pmic_reg') for m in inventory.document()['measurements'] if m['kind'] == 'pmic'}
        for forbidden in (0x5a, 0x5b, 0x5c, 0x10, 0xc8):
            self.assertNotIn(forbidden, regs)

    def test_termination_is_exactly_the_reviewed_sequence(self):
        t = inventory.document()['termination']
        self.assertEqual([(x['pmic_reg'], x['mask'], x['value']) for x in t],
                         [(0x00, 0xffe0, 0xe040), (0x03, 0xc000, 0x0000), (0x01, 0x0001, 0x0000)])
        self.assertEqual(inventory.document()['measurements'][[m['id'] for m in inventory.document()['measurements']]
                         .index('pmic.saddr')]['pmic_reg'], 0xff)
        pm = [m for m in inventory.document()['measurements'] if m['kind'] == 'pmic']
        self.assertEqual(pm[0]['id'], 'pmic.saddr', 'identity must be read before any other PMIC register')


class FormatTests(unittest.TestCase):
    def frames(self, raw, cid=0x1234, chunk=100, checkpoint=1):
        sha = hashlib.sha256(raw[:-32]).digest()
        stream = raw
        n = (len(stream) + chunk - 1) // chunk
        man = struct.pack('<IIBBH', len(raw), len(stream), 0, 1, 0) + sha + b'd2-test000000000' + struct.pack('<I', 0)
        out = []
        for i, payload in enumerate([man] + [stream[k * chunk:(k + 1) * chunk] for k in range(n)]):
            h = b'A7' + bytes([1, 0 if i == 0 else 1]) + struct.pack('<IHHHH', cid, i, n + 1, len(payload), checkpoint)
            f = h + payload
            out.append(f + struct.pack('<I', zlib.crc32(f)))
        return out

    def raw(self):
        body = b'x' * 500
        return body + hashlib.sha256(body).digest()

    def test_assemble_duplicates_and_order(self):
        fr = [cf.parse_frame(f) for f in self.frames(self.raw())]
        got, rep = cf.assemble(list(reversed(fr)) + fr[:3])
        self.assertEqual(got, self.raw())
        self.assertEqual(rep['duplicates'], 3)

    def test_missing_frame_is_named(self):
        fr = [cf.parse_frame(f) for f in self.frames(self.raw())]
        with self.assertRaisesRegex(cf.FormatError, r'missing frames \[3\]'):
            cf.assemble(fr[:3] + fr[4:])

    def test_corrupted_frame_rejected(self):
        f = bytearray(self.frames(self.raw())[2])
        f[20] ^= 1
        with self.assertRaisesRegex(cf.FormatError, 'CRC'):
            cf.parse_frame(bytes(f))

    def test_wrong_integrity_rejected(self):
        raw = bytearray(self.raw())
        raw[0] ^= 1                      # trailer no longer matches; frames themselves are CRC-valid
        fr = [cf.parse_frame(f) for f in self.frames(bytes(raw))]
        man = fr[0]['payload']
        fr[0]['payload'] = man[:12] + hashlib.sha256(self.raw()[:-32]).digest() + man[44:]
        with self.assertRaisesRegex(cf.FormatError, 'SHA-256'):
            cf.assemble(fr)

    def test_mixed_captures_rejected(self):
        a = [cf.parse_frame(f) for f in self.frames(self.raw(), cid=1)]
        b = [cf.parse_frame(f) for f in self.frames(self.raw(), cid=2)]
        with self.assertRaisesRegex(cf.FormatError, 'different captures'):
            cf.assemble(a + b[1:2])

    def test_lz_decoder_rejects_bad_distance(self):
        self.assertEqual(cf.lz_decompress(bytes([2]) + b'abc' + bytes([0x80, 3, 0]), 6), b'abcabc')
        with self.assertRaises(cf.FormatError):
            cf.lz_decompress(bytes([0x80, 5, 0]), 3)
        with self.assertRaises(cf.FormatError):
            cf.lz_decompress(bytes([2]) + b'abc', 4)


@unittest.skipUnless(HAVE_TOOLCHAIN and HAVE_EMU, 'clang/lld/llvm and unicorn/capstone required')
class BuildTests(unittest.TestCase):
    def test_static_checks_and_identity(self):
        diag_build = diag_build_module()
        out, records = built()
        for profile, rec in records.items():
            self.assertEqual(rec['build']['static_checks']['mcr'][0].split()[1], 'vbar_write:')
            self.assertEqual(len(rec['build']['static_checks']['mcr']), 1)
            img = (out / f'diag2-{profile}.uimg').read_bytes()
            magic, hcrc, _, size, load, entry, dcrc = struct.unpack('>7I', img[:28])
            self.assertEqual((magic, size, load, entry), (0x27051956, len(img) - 64, 0x8000, 0x8000))
            self.assertEqual(zlib.crc32(img[64:]), dcrc)
            self.assertEqual(zlib.crc32(img[:4] + b'\0' * 4 + img[8:64]), hcrc)
        self.assertEqual(records['readonly']['build']['static_checks']['i2c_write_call_sites'], 0)
        self.assertGreater(records['full']['build']['static_checks']['i2c_write_call_sites'], 0)
        if records['full']['build']['clang_major'] == diag_build.REFERENCE_CLANG_MAJOR:
            committed = json.loads((DIAG / 'manifest.json').read_text())['identities']
            self.assertEqual(committed, {k: v['identity'] for k, v in records.items()},
                             'build differs from baremetal/diag/manifest.json (reviewed rebuild needed)')

    def test_entry_stub_saves_r0_before_anything(self):
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
        out, _ = built()
        payload = (out / 'diag2-full.bin').read_bytes()
        first = list(Cs(CS_ARCH_ARM, CS_MODE_ARM).disasm(payload[:12], 0x8000))
        self.assertEqual(first[0].mnemonic, 'str')
        self.assertTrue(first[0].op_str.startswith('r0, [pc'))
        self.assertEqual(first[2].mnemonic, 'stmib')

    def test_negative_control_static_checker(self):
        """An injected coprocessor write and an MRC outside the stubs must fail the static check."""
        diag_build = diag_build_module()
        out, records = built()
        payload = bytearray((out / 'diag2-full.bin').read_bytes())
        from elftools.elf.elffile import ELFFile
        with open(out / 'diag2-full.elf', 'rb') as f:
            syms = {s.name: s['st_value'] for s in ELFFile(f).get_section_by_name('.symtab').iter_symbols() if s.name}
        gen = {'cp15': [None] * sum(1 for k in syms if k.startswith('cp15_read_'))}
        at = syms['diag_main'] - 0x8000
        bad = bytearray(payload)
        bad[at:at + 4] = struct.pack('<I', 0xee010f10)          # mcr p15, 0, r0, c1, c0, 0  (SCTLR write)
        with self.assertRaisesRegex(diag_build.BuildError, 'coprocessor writes'):
            diag_build.check_instructions(bytes(bad), syms, gen, 'full')
        bad = bytearray(payload)
        bad[at:at + 4] = struct.pack('<I', 0xee110f10)          # mrc p15, 0, r0, c1, c0, 0  outside the stubs
        with self.assertRaisesRegex(diag_build.BuildError, 'MRC outside'):
            diag_build.check_instructions(bytes(bad), syms, gen, 'full')
        bad = bytearray(payload)
        bad[at:at + 4] = struct.pack('<I', 0xee300a00)          # vadd.f32 s0, s0, s0
        with self.assertRaisesRegex(diag_build.BuildError, 'FP/SIMD'):
            diag_build.check_instructions(bytes(bad), syms, gen, 'full')
        with self.assertRaisesRegex(diag_build.BuildError, 'readonly profile calls i2c_write32'):
            diag_build.check_instructions(bytes(payload), syms, gen, 'readonly')


@unittest.skipUnless(HAVE_TOOLCHAIN and HAVE_EMU, 'clang/lld/llvm and unicorn/capstone required')
class EmulationTests(unittest.TestCase):
    def test_full_profile_reference_run(self):
        res, capture, entry, _ = emulate('clean', snapshots=True)
        self.assertEqual(res['violations'], [])
        self.assertIsNone(res['error'])
        self.assertEqual(res['outcome'], 'power-off')
        parsed = cf.parse_capture(capture)
        self.assertTrue(parsed['inventory_matches'])
        self.assertIn('complete', parsed['flags'])
        self.assertIn('pmic-identity-ok', parsed['flags'])
        ids = {r['id'] for r in parsed['records']}
        self.assertEqual(ids, {m['id'] for m in inventory.document()['measurements']}, 'every row recorded')
        v = cf.values(parsed)
        # entry state preserved exactly as the scenario handed it over
        self.assertEqual(v['entry.r2'][0]['raw'], 0x03800000)
        self.assertEqual(v['entry.cpsr'][0]['raw'], 0x600001d3)
        self.assertEqual(v['entry.sp'][0]['raw'], 0x0debd4b8)
        self.assertEqual(v['entry.pc'][0]['raw'], 0x8000)
        self.assertEqual(v['cp15.vbar'][0]['raw'], 0x0ff05000, 'VBAR captured before the runtime replaced it')
        self.assertEqual(len(v['timer.t0_val']), 3, 'repeated samples')
        self.assertGreater(v['timer.t0_val'][1]['raw'], v['timer.t0_val'][0]['raw'])
        dtb = next(b for b in parsed['blobs'] if b['id'] == 'ram.dtb')
        self.assertTrue(dtb['crc32_ok'])
        chosen = cf.parse_fdt(dtb['data'])['nodes']['/chosen']
        self.assertIn('boot_dev=sd2', cf.text_prop(chosen['bootargs']))

    def test_shutdown_sequence_is_exactly_the_allowlist(self):
        res, _, _, _ = emulate('clean', snapshots=True)
        self.assertEqual(pmic_writes(res), [(0x00, 0xe0df & 0x1f | 0xe040), (0x03, 0x4080 & ~0xc000),
                                            (0x01, 0x2001 & ~1)])
        reads_before_first_write = []
        for op, reg, val in res['pmic_log']:
            if op == 'w':
                break
            reads_before_first_write.append(reg)
        self.assertEqual(reads_before_first_write[0], 0xff, 'identity read first')
        allowed = {w['address'] for w in inventory.document()['allowed_writes']['mmio']}
        self.assertTrue(all(a in allowed for a, _ in res['i2c_writes']))

    def test_readonly_profile_never_touches_i2c(self):
        res, capture, _, _ = emulate('readonly', profile='readonly')
        self.assertEqual(res['violations'], [])
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual(res['i2c_writes'], [])
        self.assertEqual(res['pmic_log'], [])
        parsed = cf.parse_capture(capture)
        self.assertEqual({r['status'] for r in parsed['records'] if r['kind'] == 'pmic'}, {'skipped-profile'})

    def test_faults_are_recorded_and_capture_continues(self):
        def m(sc):
            sc['faults']['abort'] = [0xb0022000, 0xb01c8000]       # PL310 cache id, PUBL +0
            sc['faults']['undef'] = ['cp15.scr', 'cp15.mvbar']
        res, capture, _, _ = emulate('faults', m)
        self.assertEqual(res['violations'], [])
        self.assertEqual(res['outcome'], 'power-off')
        v = cf.values(cf.parse_capture(capture))
        self.assertEqual(v['l2c.cache_id'][0]['status'], 'fault-data-abort')
        self.assertEqual(v['ddr.publ_000'][0]['status'], 'fault-data-abort')
        self.assertEqual(v['cp15.scr'][0]['status'], 'fault-undefined')
        self.assertEqual(v['l2c.cache_type'][0]['status'], 'ok', 'the next read after a fault still works')
        self.assertEqual(len(res['faults_injected']), 4)

    def test_closed_or_faulting_i2c_gate_blocks_all_controller_access(self):
        gate = next(m['address'] for m in inventory.document()['measurements'] if m['id'] == 'cmu.devclken1')
        for fault in (False, True):
            def m(sc):
                sc['mmio'][gate] = sc['mmio'].get(gate, 0) & ~(1 << 15)
                if fault:
                    sc['faults']['abort'].append(gate)
            res, capture, _, _ = emulate(f'i2c-gate-{fault}', m)
            self.assertEqual(res['violations'], [])
            self.assertIsNone(res['error'])
            self.assertEqual(res['outcome'], 'halted')
            self.assertFalse(any(0xb0174000 <= a < 0xb0174030 for a in res['mmio_read_addresses']))
            self.assertEqual(res['i2c_writes'], [])
            self.assertEqual(res['pmic_log'], [])
            v = cf.values(cf.parse_capture(capture))
            self.assertEqual(v['pmic.saddr'][0]['status'], 'skipped-gate')

    def test_pmic_identity_mismatch_blocks_every_write(self):
        def m(sc):
            sc['pmic']['regs'][0xff] = 0x00cb
        res, capture, _, _ = emulate('bad-identity', m)
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual(pmic_writes(res), [])
        v = cf.values(cf.parse_capture(capture))
        self.assertEqual(v['pmic.sys_ctl0'][0]['status'], 'skipped-dependency')

    def test_no_power_down_without_onoff_wake(self):
        def m(sc):
            sc['pmic']['regs'][0x00] = 0xc0df          # ONOFF_LONG_WK_EN (bit 13) clear
        res, _, _, _ = emulate('no-onoff-wake', m)
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual(pmic_writes(res), [])

    def test_failed_power_down_is_not_retried(self):
        def m(sc):
            sc['pmic']['ignore_power_down'] = True
        res, _, _, snaps = emulate('ignored', m, snapshots=True)
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual([r for r, _ in pmic_writes(res)], [0x00, 0x03, 0x01], 'one attempt, no retry')

    def test_nack_stops_the_sequence_before_en_s1(self):
        def m(sc):
            sc['pmic']['nack'] = [0x03]
        res, capture, _, _ = emulate('nack', m)
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual([r for r, _ in pmic_writes(res)], [0x00])
        v = cf.values(cf.parse_capture(capture))
        self.assertEqual(v['pmic.sys_ctl3'][0]['status'], 'nack')

    def test_invalid_device_tree_pointer(self):
        def m(sc):
            sc['entry']['r2'] = 0x03800002            # misaligned
        res, capture, _, _ = emulate('bad-dtb', m)
        self.assertEqual(res['violations'], [])
        p = cf.parse_capture(capture)
        v = cf.values(p)
        self.assertEqual(v['ram.dtb'][0]['status'], 'invalid')
        self.assertEqual(v['ram.kinfo'][0]['status'], 'skipped-dependency')
        self.assertNotIn('fdt-valid', p['flags'])

    def test_negative_control_emulator_detects_unlisted_access(self):
        """Removing one row from the scenario's allowlist must turn its read into a violation."""
        emu = diag_emulate()
        out, _ = built()
        doc = inventory.document()
        real = inventory.document
        trimmed = copy.deepcopy(doc)
        trimmed['measurements'] = [m for m in trimmed['measurements'] if m['id'] != 'scu.ctrl']
        try:
            inventory.document = lambda: trimmed
            res, _, _, _ = emu.run('full', emu.synthetic_scenario(), out=out)
        finally:
            inventory.document = real
        self.assertTrue(any('0xb0020000' in v for v in res['violations']), res['violations'])

    def test_font_rendering_matches_the_font_table(self):
        res, _, _, snaps = emulate('clean', snapshots=True)
        fb = snaps[0][2]
        font = {}
        text = (DIAG / 'third_party/font8x8/font8x8_basic.h').read_text()
        import re
        rows = re.findall(r'\{\s*((?:0x[0-9A-Fa-f]{2},?\s*){8})\}', text)
        for i, r in enumerate(rows[:128]):
            font[i] = [int(x, 16) for x in r.replace(',', ' ').split()]
        label = 'CAPTURE IN PROGRESS - stage A'
        yellow, white = 0xffe0c000, 0xffffffff
        for k, ch in enumerate(label):
            for gy in range(8):
                for gx in range(8):
                    want = white if font[ord(ch)][gy] >> gx & 1 else yellow
                    for yy in range(2):
                        x, y = 8 + 8 * k + gx, 4 + 2 * gy + yy
                        got = struct.unpack_from('<I', fb, y * 2560 + x * 4)[0]
                        self.assertEqual(got, want, (ch, gx, gy))


@unittest.skipUnless(HAVE_TOOLCHAIN and HAVE_EMU and HAVE_OPTICAL, 'toolchain, emulator and zxing-cpp/OpenCV')
class OpticalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import numpy as np
        res, capture, _, snaps = emulate('clean', snapshots=True)
        cls.capture = capture
        cls.qr = [np.frombuffer(fb, dtype=np.uint8).reshape(480, 640, 4)[:, :, :3].copy() for _, _, fb in snaps]

    def decode(self, images):
        import decode_capture as dc
        tmp = Path(tempfile.mkdtemp())
        import cv2
        for i, img in enumerate(images):
            cv2.imwrite(str(tmp / f'{i:03d}.jpg'), img, [cv2.IMWRITE_JPEG_QUALITY, 70])
        return dc.decode([tmp])

    def test_clean_screens_round_trip(self):
        best, rep = self.decode(self.qr)
        self.assertIsNotNone(best, rep)
        self.assertEqual(best[0], self.capture)
        self.assertEqual(best[1]['checkpoint'], 'final')

    def test_phone_like_distortions(self):
        import cv2
        import numpy as np
        out = []
        rng = np.random.default_rng(7)
        for img in self.qr:
            big = cv2.resize(img, (1280, 960), interpolation=cv2.INTER_NEAREST)
            h, w = big.shape[:2]
            src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
            dst = np.float32([[60, 40], [w - 20, 80], [w - 70, h - 30], [30, h - 60]])
            warped = cv2.warpPerspective(big, cv2.getPerspectiveTransform(src, dst), (w, h),
                                         borderValue=(40, 40, 40))
            warped = cv2.GaussianBlur(warped, (3, 3), 0.9)
            glare = np.zeros_like(warped, dtype=np.float32)
            cv2.circle(glare, (w // 3, h // 3), 160, (70, 70, 70), -1)
            warped = np.clip(warped.astype(np.float32) * 0.85 + cv2.GaussianBlur(glare, (0, 0), 60) +
                             rng.normal(0, 6, warped.shape), 0, 255).astype(np.uint8)
            out.append(warped)
        best, rep = self.decode(out)
        self.assertIsNotNone(best, rep)
        self.assertEqual(best[0], self.capture)

    def test_incomplete_recording_names_missing_frames(self):
        import decode_capture as dc  # noqa: F401
        best, rep = self.decode(self.qr[:12])
        finals = [a for a in rep['attempts'] if a['checkpoint'] == 'final']
        if finals:
            self.assertTrue(finals[0]['missing'])
        if best:
            self.assertEqual(best[1]['checkpoint'], 'A', 'only the complete checkpoint A may verify')

    def test_operator_collect_builds_a_sanitized_zip(self):
        import cv2
        import zipfile
        from unittest import mock
        sys.path.insert(0, str(ROOT / 'baremetal'))
        sys.path.insert(0, str(ROOT / 'tools'))
        import card
        tmp = Path(tempfile.mkdtemp())
        media, data, zdir = tmp / 'media', tmp / 'data', tmp / 'zips'
        media.mkdir()
        data.mkdir()
        for i, img in enumerate(self.qr):
            cv2.imwrite(str(media / f'IMG_{i:04d}.jpg'), img)
        (media / 'observation.txt').write_text(f'screen went dark; notes kept in {Path.home()}\n')
        (data / 'prepare-20261202-000000.json').write_text(json.dumps({'image_source': str(ROOT / 'x.zip')}))
        args = mock.Mock(media=str(media), zip_dir=str(zdir), include_media=False)
        with mock.patch.object(card, 'DATA', data):
            zpath = card.collect(args)
        with zipfile.ZipFile(zpath) as z:
            names = z.namelist()
            self.assertIn('decoded/capture.bin', names)
            self.assertEqual(z.read('decoded/capture.bin'), self.capture)
            self.assertIn('comparison.json', names)
            self.assertFalse(any(n.startswith('media/') for n in names))
            for n in names:
                if n.endswith(('.json', '.txt')):
                    text = z.read(n).decode()
                    self.assertNotIn(str(Path.home()), text, n)
                    self.assertNotIn(str(ROOT), text, n)

    def test_video_input(self):
        import cv2
        import decode_capture as dc
        tmp = Path(tempfile.mkdtemp())
        path = tmp / 'run.avi'
        vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 10, (640, 480))
        for img in self.qr:
            for _ in range(3):
                vw.write(img)
        vw.release()
        best, rep = dc.decode([path], video_step=2)
        self.assertIsNotNone(best, rep)
        self.assertEqual(best[0], self.capture)


@unittest.skipUnless(HAVE_TOOLCHAIN and HAVE_EMU, 'toolchain and emulator')
class ComparisonTests(unittest.TestCase):
    def test_classes(self):
        import compare
        res, capture, _, _ = emulate('clean', snapshots=True)
        parsed = cf.parse_capture(capture)
        expected = dict(build_id=parsed['build_id'], records=[
            dict(id=r['id'], status=r['status'], value=f'{r["raw"]:#010x}', provenance='runtime model register word')
            for r in parsed['records']], blobs=[], dtb=None)
        # change one static row in the expectation, mark one unmodelled
        for r in expected['records']:
            if r['id'] == 'cmu.corepll':
                r['value'] = '0x00000001'
            if r['id'] == 'cmu.devpll':
                r['provenance'] = 'UNMODELLED (no prediction)'
        out = compare.compare(parsed, expected)
        rows = {r['id']: r for r in out['rows']}
        self.assertEqual(rows['cmu.corepll']['cls'], 'unexpected-discrepancy')
        self.assertIn('Clock configuration', rows['cmu.corepll']['impact'])
        self.assertEqual(rows['cmu.devpll']['cls'], 'model-limitation')
        self.assertEqual(rows['gtimer.cnt_lo']['cls'], 'expected-dynamic')
        self.assertEqual(rows['cmu.ddrpll']['cls'], 'exact-match')
        self.assertTrue(out['build_matches'])



class ReviewRegressionTests(unittest.TestCase):
    def test_decoder_refuses_nonempty_output_before_scanning(self):
        import decode_capture as dc
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            old = out / 'capture.bin'
            old.write_bytes(b'old session')
            with mock.patch.object(dc, 'decode') as decode:
                with self.assertRaises(SystemExit) as exc:
                    dc.main(['new.mp4', '--out', str(out)])
                self.assertEqual(exc.exception.code, 2)
                decode.assert_not_called()
            self.assertEqual(old.read_bytes(), b'old session')

    def test_continuation_counts_repeated_and_model_dispatched_writes(self):
        from collections import Counter
        mod = uboot_accept_module()
        uart = (0x100, 'write', 0xb0126008, 4, 'register file')
        sd = (0x200, 'write', 0xb0238000, 4, 'OwlSdHost model')
        other = (0x300, 'write', 0xb0174000, 4, 'OwlI2C model')
        read = (0x300, 'read', 0xb0238000, 4, 'OwlSdHost model')
        before = Counter({uart: 11, read: 2})
        after = Counter({uart: 15, sd: 3, read: 6, other: 1})
        events = mod.continuation_mmio_writes(before, after)
        self.assertEqual([(e['address'], e['count']) for e in events],
                         [(0xb0126008, 4), (0xb0174000, 1), (0xb0238000, 3)])
        self.assertEqual([e['purpose'] for e in events],
                         ['console TX', 'requires review', 'SD2 read-only backing model'])

    def test_compare_refuses_explicit_failed_decode_report(self):
        import compare
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / 'capture.bin').write_bytes(b'old session')
            (out / 'decode-report.json').write_text('{"result":"NOT RECOVERED"}')
            with self.assertRaisesRegex(ValueError, 'does not establish a verified capture'):
                compare.load_capture(out)

    def test_emulated_pmic_accepts_only_the_termination_sequence(self):
        em = diag_emulate()
        regs = {0x00: 0xe0df, 0x01: 0x0001, 0x03: 0x4080, 0x40: 0x1234}
        p = em.Pmic(dict(regs))
        self.assertTrue(p.write(0x00, 0xe0df & 0x1f | 0xe040))
        self.assertTrue(p.write(0x03, 0x4080 & ~0xc000))
        self.assertTrue(p.write(0x01, 0x0000))
        self.assertTrue(p.powered_off)
        with self.assertRaisesRegex(em.Violation, 'outside the remaining termination sequence'):
            p.write(0x01, 0x0000)
        bad = [(0x40, 0xffff, 'where termination step 1'),            # a regulator register
               (0x00, 0xe040, 'not 0xe0df with mask'),                 # bits outside the mask changed
               (0x00, 0xe0df & 0x1f | 0xe0c0, 'not 0xe0df with mask')]  # wrong value inside the mask
        for reg, value, msg in bad:
            with self.subTest(reg=reg, value=value):
                with self.assertRaisesRegex(em.Violation, msg):
                    em.Pmic(dict(regs)).write(reg, value)
        p = em.Pmic(dict(regs))
        p.write(0x00, 0xe0df & 0x1f | 0xe040)
        with self.assertRaisesRegex(em.Violation, 'termination step 2 is 0x03'):
            p.write(0x01, 0x0000)                                       # out of order
        # Steps whose register already holds the requested bits are skipped by the payload (no write).
        p = em.Pmic({0x00: 0xe05f, 0x01: 0x2001, 0x03: 0x0080})
        self.assertTrue(p.write(0x01, 0x2000))
        self.assertTrue(p.powered_off)
        p = em.Pmic({0x00: 0xe05f, 0x01: 0x2001, 0x03: 0x4080})
        with self.assertRaisesRegex(em.Violation, 'termination step 2 is 0x03'):
            p.write(0x01, 0x2000)                                       # an unsatisfied step cannot be skipped
        p = em.Pmic(dict(regs), nack=(0x03,))
        p.write(0x00, 0xe0df & 0x1f | 0xe040)
        self.assertFalse(p.write(0x03, 0x0080))
        with self.assertRaisesRegex(em.Violation, 'termination step 3'):
            p.write(0x03, 0x0080)                                       # a retry after a NACK is not reviewed

    @unittest.skipUnless(HAVE_TOOLCHAIN and HAVE_EMU, 'clang/lld and Unicorn required')
    def test_wall_clock_bound_covers_the_whole_run(self):
        em = diag_emulate()
        out, _ = built()
        # 50 us can expire before the first instruction runs, leaving the PC unchanged: still a timeout.
        for timeout_us in (50, 200_000):
            with self.subTest(timeout_us=timeout_us):
                res, _, _, _ = em.run('full', em.synthetic_scenario(), out=out, timeout_us=timeout_us)
                self.assertIsNone(res['outcome'])
                self.assertRegex(res['error'] or '', 'wall-clock timeout')

    def test_unmodelled_pmic_registers_are_not_predictions(self):
        import compare
        handoff = diag_handoff()
        ms = {m['id']: m for m in inventory.document()['measurements']}
        parsed = dict(records=[dict(id='pmic.sys_ctl4', sample=0, status='ok', raw=0),
                               dict(id='pmic.dc1_ctl0', sample=0, status='ok', raw=0xe84e)],
                      blobs=[], build_id='test', inventory_tag='0x0', flags=0)
        result = dict(outcome='halted', violations=[], error=None, unmodelled_cp15=[], unmodelled_mmio=[],
                      unmodelled_pmic=[ms['pmic.sys_ctl4']['pmic_reg']], pmic_log=[])
        doc = handoff.expected_document(dict(console=''), result, parsed, {}, 'full')
        prov = {r['id']: r['provenance'] for r in doc['records']}
        self.assertIn('UNMODELLED', prov['pmic.sys_ctl4'])
        self.assertNotIn('UNMODELLED', prov['pmic.dc1_ctl0'])
        self.assertEqual(doc['emulation']['unmodelled_pmic'], [f"{ms['pmic.sys_ctl4']['pmic_reg']:#04x}"])
        exp = next(r for r in doc['records'] if r['id'] == 'pmic.sys_ctl4')
        phys = dict(status='ok', raw=0)
        self.assertEqual(compare.classify('pmic.sys_ctl4', phys, exp, 'pmic')[0], 'model-limitation',
                         'a physical 0 must not match an invented 0')

    @unittest.skipUnless(HAVE_EMU, 'Unicorn required')
    def test_acceptance_console_addresses_match_the_runtime(self):
        sys.path.insert(0, str(ROOT / 'tools'))
        import uboot_startup
        self.assertEqual(tuple(uboot_accept_module().UART_TX), tuple(uboot_startup.UART_TX))

    @unittest.skipUnless(HAVE_EMU, 'Unicorn required')
    def test_restore_supplied_banks_and_entry_registers(self):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, arm_const as A
        uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        sc = dict(entry=dict(cpsr=0x600001d3, r8=0x8888, sp=0x12340, lr=0x12344, spsr=0x1d3),
                  banked={'fiq': dict(r8=0xf8, r12=0xfc, sp=0x20000, lr=0x20004, spsr=0x1d3),
                          'irq': dict(sp=0x30000, lr=0x30004, spsr=0x1d3)})
        diag_emulate().restore_entry_registers(uc, A, sc)
        self.assertEqual(uc.reg_read(A.UC_ARM_REG_CPSR), 0x600001d3)
        self.assertEqual(uc.reg_read(A.UC_ARM_REG_R8), 0x8888)
        self.assertEqual(uc.reg_read(A.UC_ARM_REG_SP), 0x12340)
        for mode, sp, lr in ((0x11, 0x20000, 0x20004), (0x12, 0x30000, 0x30004)):
            uc.reg_write(A.UC_ARM_REG_CPSR, 0x1c0 | mode)
            self.assertEqual(uc.reg_read(A.UC_ARM_REG_SP), sp)
            self.assertEqual(uc.reg_read(A.UC_ARM_REG_LR), lr)
            self.assertEqual(uc.reg_read(A.UC_ARM_REG_SPSR), 0x1d3)
            if mode == 0x11:
                self.assertEqual(uc.reg_read(A.UC_ARM_REG_R8), 0xf8)
                self.assertEqual(uc.reg_read(A.UC_ARM_REG_R12), 0xfc)


class DecoderProgressTests(unittest.TestCase):
    def test_progress_known_and_unknown_frame_count(self):
        import decode_capture as dc
        line = dc.progress_line(dict(file='test.mp4', current=50, total=100),
                                17, {(0x55db8f55, 1, 40): {0, 1, 2}}, 12)
        self.assertIn('[##########----------]', line)
        self.assertIn('50.0%', line)
        self.assertIn('55db8f55 final 3/40', line)
        self.assertIn('12s elapsed', line)
        line = dc.progress_line(dict(file='test.mp4', current=50, total=0), 17, {}, 12)
        self.assertIn('frame 50', line)
        self.assertIn('searching', line)

if __name__ == '__main__':
    unittest.main()
