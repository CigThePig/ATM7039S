"""PR #12 part 3 Linux-side checks: profile manifest invariants (needs a tools/part3_build.py output; set
ATM7039S_PART3_BUILD or use build/part3), inventories, DT deltas and host-side reconciliation on a SYNTHETIC fixture
derived from the OBS-003 physical capture (a fixture, never a new observation)."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'baremetal' / 'diag'))
import diag_record  # noqa: E402

BUILD = Path(os.environ.get('ATM7039S_PART3_BUILD', ROOT / 'build' / 'part3'))
HAVE_BUILD = (BUILD / 'profiles.json').exists()


@unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('cc'), 'needs a Linux host C compiler')
class TerminationTests(unittest.TestCase):
    def test_compiled_shutdown_path_and_mapping_failure(self):
        from part3_build import gen_init_headers

        fixture = ROOT / 'tests' / 'fixtures' / 'part3-termination'
        diag = ROOT / 'baremetal' / 'diag'
        cases = {
            0: 'still running 3 s after EN_S1', 1: 'I2C1 not ready',
            2: 'PMIC identity not confirmed', 3: 'PMIC identity not confirmed',
            4: 'still running 3 s after EN_S1', 5: 'POWER release not verified',
            6: 'SYS_CTL2 read failed', 7: 'SYS_CTL2 read failed', 8: 'I2C1 became unavailable',
            9: 'POWER release not verified', 10: 'SYS_CTL1.EN_S1 not read as 1', 11: 'ONOFF_LONG wake not enabled',
            12: 'SYS_CTL0 write/verify failed', 13: 'SYS_CTL0 write/verify failed',
            14: 'SYS_CTL3 write/verify failed', 15: 'SYS_CTL3 write/verify failed',
            16: 'SYS_CTL1 write failed', 17: 'I2C1 unavailable before SYS_CTL1',
            18: 'still running 3 s after EN_S1', 19: 'POWER release not verified',
            20: None, 100: None, 101: None,
        }
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gen_init_headers(tmp)
            exe = tmp / 'termination'
            build = subprocess.run(
                ['cc', '-O2', '-ffunction-sections', '-fdata-sections', '-DDIAG_PROFILE=1',
                 '-I', fixture, '-I', tmp, '-iquote', diag / 'include', '-iquote', diag, '-I', diag / 'third_party/font8x8',
                 fixture / 'test.c', diag / 'pmic.c', '-Wl,--gc-sections,--wrap=pmic_read,--wrap=pmic_write_verified',
                 '-o', exe], cwd=tmp, capture_output=True, text=True,
            )
            self.assertEqual(build.returncode, 0, build.stderr)
            for number, failure in cases.items():
                with self.subTest(case=number):
                    result = subprocess.run([exe, str(number)], cwd=tmp, capture_output=True, text=True, timeout=3)
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    if failure:
                        self.assertIn('SHUTDOWN FAILED - NOT RETRIED: ' + failure, result.stdout)


@unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('cc'), 'needs a Linux host C compiler')
class L0TraceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from part3_build import gen_init_headers

        cls.work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.work.cleanup)
        tmp = Path(cls.work.name)
        gen_init_headers(tmp)
        cls.exe = tmp / 'trace'
        fixture = ROOT / 'tests' / 'fixtures' / 'part3-termination'
        diag = ROOT / 'baremetal' / 'diag'
        result = subprocess.run(
            ['cc', '-O2', '-fno-builtin', '-ffunction-sections', '-fdata-sections', '-DDIAG_PROFILE=1',
             '-I', fixture, '-I', tmp, '-iquote', diag, '-I', diag / 'third_party/font8x8',
             fixture / 'trace.c', diag / 'pmic.c', diag / 'lib.c', diag / 'export.c',
             diag / 'third_party/qrcodegen/qrcodegen.c', '-Wl,--gc-sections', '-o', cls.exe],
            cwd=tmp, capture_output=True)
        if result.returncode:
            raise RuntimeError(result.stderr.decode())

    def run_fixture(self, fault, before='4080'):
        result = subprocess.run([self.exe, str(fault), before], capture_output=True, timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr[:400])
        parsed = diag_record.parse_export(result.stderr)
        self.assertEqual(parsed['init_build'], 'host-trace')
        self.assertIn('synthetic fixture', parsed['kernel_log'])
        self.assertEqual(parsed['l0_termination']['simulated'], fault != 100)
        return parsed['l0_termination']

    def test_same_observed_screen_under_independent_assumptions(self):
        for before in ('4080', '42a0'):
            for fault in (1, 2, 3, 4, 5, 12):
                with self.subTest(before=before, fault=fault):
                    t = self.run_fixture(fault, before)
                    ctl0, ctl3, final = t['operations']
                    self.assertEqual((ctl0['before'], ctl0['observed']), (0xe0cb, 0xe04b))
                    self.assertEqual(ctl3['classification'], 'unchanged')
                    self.assertEqual(ctl3['observed'], int(before, 16))
                    self.assertEqual(final['classification'], 'unattempted')
                    self.assertIsNone(final['before'])
                    self.assertFalse(t['en_s1_command_issued'])
                    writes = [x for x in t['transfers'] if x['command'] == 0x8d05]
                    self.assertEqual([x['register'] for x in writes], [0, 3])
                    flags = {flag for x in t['transfers'] for flag in x['anomalies']}
                    self.assertEqual('completion-with-exec-or-busy' in flags, fault in (4, 5))
                    self.assertEqual('read-completion-without-two-reported-rx-bytes' in flags, fault == 12)
                    if fault == 4:
                        self.assertIn('cecb-already-set-before-first-poll', writes[-1]['anomalies'])
                    if fault == 5:
                        self.assertNotIn('cecb-already-set-before-first-poll', writes[-1]['anomalies'])

    def test_failure_stages_gate_final_command(self):
        for fault, classification, result in (
                (6, 'write-failed', 'timeout'), (7, 'write-failed', 'timeout'),
                (8, 'write-failed', 'nack'), (9, 'write-failed', 'nack'),
                (10, 'readback-failed', 'nack'), (11, 'initial-read-failed', 'nack'),
                (13, 'preserved-bits-changed', 'completed'), (101, 'write-failed', 'poll-cap')):
            with self.subTest(fault=fault):
                t = self.run_fixture(fault)
                self.assertFalse(t['en_s1_command_issued'])
                self.assertEqual(t['operations'][1]['classification'], classification)
                self.assertEqual(t['transfers'][-1]['result'], result)
                if fault == 9:
                    self.assertEqual(t['transfers'][-1]['fifo_last'] & 3, 3)
                if fault == 101:
                    self.assertEqual(t['transfers'][-1]['polls'], 4000000)

    def test_l0_payload_rejects_corruption_even_with_a_new_container_digest(self):
        data = subprocess.run([self.exe, '1', '4080'], capture_output=True, check=True, timeout=3).stderr
        corrupted = bytearray(data)
        corrupted[52] ^= 1
        with self.assertRaisesRegex(diag_record.FormatError, 'trailer'):
            diag_record.parse_export(corrupted)
        corrupted[-32:] = hashlib.sha256(corrupted[:-32]).digest()
        with self.assertRaisesRegex(diag_record.FormatError, 'CRC|experiment'):
            diag_record.parse_export(corrupted)

    def test_success_final_remains_on_and_prechecks(self):
        for fault in (0, 14):
            t = self.run_fixture(fault)
            self.assertTrue(t['en_s1_command_issued'])
            self.assertEqual([x['register'] for x in t['transfers'] if x['command'] == 0x8d05], [0, 3, 1])
            self.assertIsNone(t['operations'][2]['observed'])
            self.assertIsNone(t['transfers'][-1]['command_after'])
        for fault in (100, 102, 103):
            t = self.run_fixture(fault)
            self.assertFalse(t['en_s1_command_issued'])
            self.assertFalse(any(x['command'] == 0x8d05 for x in t['transfers']))
        subprocess.run([self.exe, '104', '4080'], check=True, timeout=3)


class L0DecoderTests(unittest.TestCase):
    @staticmethod
    def parse_fifo(status, simulated=False, extra=None):
        row = struct.pack('<18I', 6, 1 | 64 | 128 | 256, 3, 2, 0xca03cb, 0x4080, 0x8f35, 0,
                          0, 0, status, status, 0, 0, 1, 0xfffffffe, 1, 0)
        observations = dict(experiment=diag_record.L0_EXPERIMENT, format='l0-cp11-1', profile='L0',
                            backend='SIMULATED' if simulated else 'atm7039s')
        payloads = dict(OBSV=b'', CTHD=struct.pack('<10I', 1, 1, 0, 0, 0, simulated, 72, 40, 24, 7),
                        CTOP=bytes(120), CTXF=row, CTGT=bytes(168))
        payloads.update(extra or {})
        sections = {name: dict(data=data, length=len(data), crc_ok=True) for name, data in payloads.items()}
        return diag_record.parse_l0_termination(sections, observations)['transfers'][0]

    def test_rx_level_and_not_empty_flag_are_distinct(self):
        for status, level, ready, anomalies in (
            (0x0205, 2, True, []),
            (0x0201, 2, False, ['rx-not-empty-flag-disagrees-with-level']),
            (0x0105, 1, True, ['read-completion-without-two-reported-rx-bytes']),
            (0x0005, 0, True, ['read-completion-without-two-reported-rx-bytes',
                               'rx-not-empty-flag-disagrees-with-level']),
        ):
            with self.subTest(status=hex(status)):
                row = self.parse_fifo(status)
                self.assertEqual(row['fifo_last'], status)
                self.assertEqual(row['fifo_rx_level'], level)
                self.assertIs(row['fifo_rx_not_empty'], ready)
                self.assertEqual(row['anomalies'], anomalies)
                self.assertEqual(row['elapsed_us'], 3)

    def test_legacy_simulator_leaves_fifo_flag_unmodelled(self):
        row = self.parse_fifo(0x0201, simulated=True)
        self.assertIsNone(row['fifo_rx_not_empty'])
        self.assertEqual(row['anomalies'], [])
        self.assertEqual(self.parse_fifo(0x0005, simulated=True)['anomalies'],
                         ['read-completion-without-two-reported-rx-bytes'])

    def test_optional_sections_stay_within_producer_limits(self):
        for name, size in (('OBSV', 513), ('USRP', 2049), ('KEND', 2049)):
            with self.subTest(section=name), self.assertRaisesRegex(diag_record.FormatError, name):
                self.parse_fifo(0x0205, extra={name: bytes(size)})

    @staticmethod
    def export_for_selection(init='fixture-init', kernel='fixture-kernel',
                             experiment=diag_record.L0_EXPERIMENT, simulated=False,
                             phases=(), dropped=0, operations=bytes(120)):
        backend = 'SIMULATED' if simulated else 'atm7039s'
        observations = (f'experiment={experiment}\nformat=l0-cp11-1\nprofile=L0\n'
                        f'backend={backend}\nkernel.build={kernel}\n').encode()
        transfers = b''.join(struct.pack('<I68x', phase) for phase in phases)
        sections = [(b'OBSV', observations),
                    (b'CTHD', struct.pack('<10I', 1, len(phases), dropped, 0, 0, simulated, 72, 40, 24, 7)),
                    (b'CTOP', operations), (b'CTXF', transfers), (b'CTGT', bytes(168))]
        payload = b''.join(struct.pack('<4sII', name, len(data), zlib.crc32(data))
                           + data + bytes(-len(data) % 4) for name, data in sections)
        body = struct.pack('<4sHHI16sI', b'A7DX', 1, 32, 32 + len(payload), init.encode(), len(sections)) + payload
        return body + hashlib.sha256(body).digest()

    def test_physical_selection_requires_complete_identity_and_physical_backend(self):
        import decode_capture

        request = dict(userspace_build='fixture-init', kernel_build='fixture-kernel',
                       experiment=diag_record.L0_EXPERIMENT, diagnostic_format='l0-cp11-1')
        entry = dict(checkpoint='l0-shutdown', build_id=request['userspace_build'])
        valid = self.export_for_selection()
        self.assertEqual(decode_capture.select_l0([(valid, entry)], request), (valid, entry))
        for changes in (dict(init='wrong-init'), dict(kernel='wrong-kernel'), dict(experiment='wrong'),
                        dict(simulated=True)):
            with self.subTest(changes=changes):
                self.assertIsNone(decode_capture.select_l0([(self.export_for_selection(**changes), entry)], request))
        self.assertIsNone(decode_capture.select_l0([(valid[:-1], entry)], request))
        self.assertIsNone(decode_capture.select_l0([(valid, dict(entry, checkpoint='linux-export'))], request))

    def test_drop_count_and_operation_ranges_do_not_overstate_incomplete_evidence(self):
        valid = self.export_for_selection(phases=(1,) * 112, dropped=1)
        self.assertIsNone(diag_record.parse_export(valid)['l0_termination']['en_s1_command_issued'])
        with self.assertRaisesRegex(diag_record.FormatError, 'full trace'):
            diag_record.parse_export(self.export_for_selection(phases=(1,), dropped=1))
        with self.assertRaisesRegex(diag_record.FormatError, 'out of order'):
            diag_record.parse_export(self.export_for_selection(phases=(6, 5)))
        op = struct.pack('<10I', 0, 0xffe0, 0xe040, 0, 1, 0, 7, 0xe0cb, 0xe04b, 0xe04b)
        with self.assertRaisesRegex(diag_record.FormatError, 'another transfer phase'):
            diag_record.parse_export(self.export_for_selection(phases=(6,), operations=op + bytes(80)))


class StaticTests(unittest.TestCase):
    def test_linux_inventory_current_and_safe(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('t_linv', ROOT / 'linux/initramfs/part3/inventory.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.assertEqual(m.main([]), 0)
        doc = json.loads((ROOT / 'linux/initramfs/part3/linux-measurements.json').read_text())
        for r in doc['measurements']:
            if r['id'].startswith(('gicd.', 'gicc.', 'timer.')):
                self.assertEqual(r['linux_access'], 'driver-owned', r['id'])
            if r['linux_access'] == 'passive-read':
                self.assertEqual(r['kind'], 'mmio')
                self.assertFalse(r['id'].startswith(('gicc.iar', 'uart3.', 'i2c1.rxdat', 'i2c1.txdat')), r['id'])

    def test_patch_pinned_and_lock_consistent(self):
        lock = json.loads((ROOT / 'linux/part3/lock.json').read_text())
        for p in lock['kernel_l1']['patches']:
            self.assertEqual(hashlib.sha256((ROOT / p['file']).read_bytes()).hexdigest(), p['sha256'])
        self.assertEqual(json.loads((ROOT / 'linux/build-lock.json').read_text())['sources']['patches']['applied'], [],
                         'the Part 2 reference lock must stay patch-free')

    @unittest.skipUnless(shutil.which('dtc'), 'needs dtc')
    def test_dt_deltas_are_exactly_the_declared_ones(self):
        def tree(path):
            out = subprocess.run(['dtc', '-q', '-I', 'dts', '-O', 'dts', str(path)], capture_output=True, text=True,
                                 check=True).stdout
            return [x.strip() for x in out.splitlines() if x.strip()]
        base = tree(ROOT / 'linux/dts/atm7039s-rg35xx.dts')
        l0 = tree(ROOT / 'linux/part3/dts/atm7039s-rg35xx-l0.dts')
        removed = [x for x in base if x not in l0]
        self.assertTrue(all('cpu@' in x or 'reg = <0x0' in x or 'model' in x or 'phandle' in x or 'device_type' in x
                            or 'compatible = "arm,cortex-a9"' in x or x in ('};',) for x in removed), removed)
        self.assertIn('cpu0: cpu@0 {', l0)
        self.assertFalse(any('cpu@1' in x or 'cpu@2' in x or 'cpu@3' in x for x in l0))
        l2 = '\n'.join(tree(ROOT / 'linux/part3/dts/atm7039s-rg35xx-l2.dts'))
        self.assertIn('diag-record@fd2c000', l2)
        self.assertIn('reg = <0xfd2c000 0x10000>;', l2)
        self.assertIn('atm7039s,boot-checkpoints', l2)

    def test_record_parser_rejects_bad_headers(self):
        with self.assertRaises(diag_record.FormatError):
            diag_record.parse_record(b'XXXX' + bytes(200))
        with self.assertRaises(diag_record.FormatError):
            diag_record.parse_export(b'A7DX' + bytes(100))


def synthetic_record(values_s0, values_s1, slots=()):
    """A7DR bytes built on the host from given (index, status, raw) rows: a TEST FIXTURE."""
    inv = json.loads((ROOT / 'baremetal/recovery/measurements.json').read_text())
    tag = int(hashlib.sha256((ROOT / 'baremetal/recovery/measurements.json').read_text().encode()).hexdigest()[:8], 16)
    rec = bytearray(0x4900)
    dirs = [(b'S0MS', 0x100, 0x3000, 0x101), (b'S1MS', 0x3100, 0x1000, 0x101), (b'CKPT', 0x4100, 0x800, 0),
            (b'RSVD', 0x4900, 0x10000 - 0x4900, 0)]
    hdr = bytearray(64)
    hdr[:4] = b'A7DR'
    struct.pack_into('<HHI', hdr, 4, 1, 64, 0x10000)
    hdr[12:14] = b'L2'
    hdr[16:32] = b'r3-FIXTURE'.ljust(16, b'\0')
    hdr[32:48] = b'l3-FIXTURE'.ljust(16, b'\0')
    struct.pack_into('<IIHH', hdr, 48, tag, 64, 4, 3)
    d = b''.join(struct.pack('<4sIII', *x) for x in dirs)
    struct.pack_into('<I', hdr, 60, zlib.crc32(d, zlib.crc32(bytes(hdr[:60]))))
    rec[:64] = hdr
    rec[64:128] = d
    for off, vals in ((0x100, values_s0), (0x3100, values_s1)):
        body = b''.join(struct.pack('<HBBII', i, st, 0, v, 0) for i, st, v in vals)
        rec[off + 16:off + 16 + len(body)] = body
        rec[off:off + 16] = b'MSEC' + struct.pack('<III', len(vals), 0, zlib.crc32(body))
    for k, (code, writer, dom) in enumerate(slots):
        s = bytearray(32)
        s[0], s[1] = 0xC5, writer
        struct.pack_into('<HIII', s, 2, code, 0, dom, 1000 * k)
        struct.pack_into('<I', s, 28, zlib.crc32(bytes(s[:28])))
        rec[0x4100 + 32 * k:0x4100 + 32 * (k + 1)] = s
    return bytes(rec), {m['id']: m['index'] for m in inv['measurements']}


class ReconciliationFixtureTests(unittest.TestCase):
    """S0 = OBS-003 physical values for the same rows (a fixture derived from a past observation); S1 = S0 with
    declared transitions plus ONE planted unexpected PLL change; the tool must classify each correctly."""

    def test_fixture_classification(self):
        import capture_format as cf
        import part3_reconcile
        prev = cf.parse_capture((ROOT / 'baremetal/physical/2026-12-01/raw/capture.bin').read_bytes())
        pv = {r['id']: r['raw'] for r in prev['records'] if r['sample'] == 0 and r['status'] == 'ok'}
        inv = json.loads((ROOT / 'baremetal/recovery/measurements.json').read_text())['measurements']
        s0, s1 = [], []
        for m in inv:
            if m['kind'] in ('mmio', 'pmic') and m['id'] in pv and 's0' in m['roles']:
                s0.append((m['index'], 0, pv[m['id']]))
                if 's1' in m['roles']:
                    v = pv[m['id']]
                    if m['id'] == 'cmu.corepll':
                        v ^= 0x1                                # planted: unreviewed PLL change
                    elif m['id'] == 'timer.t0_val':
                        v = (v + 24_000_000) & 0xFFFFFFFF       # natural progression
                    elif m['id'] == 'i2c1.datcnt':
                        v ^= 0x2                                # declared transition (recovery I2C reads)
                    s1.append((m['index'], 0, v))
        rec, idx = synthetic_record(s0, s1, slots=[(0x100, 1, 1), (0x101, 1, 1)])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'atm7039s-fixture-record.bin'
            path.write_bytes(rec)
            res = part3_reconcile.reconcile(path)
        by = {r['id']: r for r in res['rows']}
        self.assertEqual(by['cmu.corepll']['recovery_S0_S1']['cls'], 'unexpected-change')
        self.assertEqual(by['cmu.corepll']['recovery_S0_S1']['implication'], 'critical')
        self.assertEqual(by['timer.t0_val']['recovery_S0_S1']['cls'], 'naturally-changing')
        if 'i2c1.datcnt' in by and 'recovery_S0_S1' in by['i2c1.datcnt']:
            self.assertEqual(by['i2c1.datcnt']['recovery_S0_S1']['cls'], 'expected-transition')
        self.assertEqual(by['cmu.devpll']['recovery_S0_S1']['cls'], 'expected-preserved')
        self.assertEqual(by['cmu.devpll']['vs_previous_physical']['cls'], 'expected-preserved')
        unexpected = {(u['id'], u['comparison']) for u in res['unexpected_changes']}
        self.assertIn(('cmu.corepll', 'recovery_S0_S1'), unexpected)
        self.assertFalse(any(c == 'vs_previous_physical' for _, c in unexpected),
                         'S0 equals the OBS-003 values it was derived from')
        self.assertIn('t0-ticks-nominal-24MHz', res['timing'])


@unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('cc') and shutil.which('nm'),
                     'needs host C compiler and nm')
class DevelopmentInitTests(unittest.TestCase):
    def test_development_translation_unit_excludes_termination_even_without_optimization(self):
        fixture = ROOT / 'tests' / 'fixtures' / 'part3-termination'
        source = ROOT / 'linux/initramfs/part3/init.c'
        font = ROOT / 'baremetal/diag/third_party/font8x8'
        with tempfile.TemporaryDirectory() as td:
            obj = Path(td) / 'init.o'
            args = ['cc', '-O0', '-DATM_PROFILE=1', '-DATM_BUILD_ID="dev-test"', '-I', fixture, '-I', font,
                    '-c', source, '-o', obj]
            subprocess.run(args, check=True, capture_output=True)
            symbols = subprocess.check_output(['nm', obj], text=True)
            for forbidden in ('pmic', 'i2c', 'termination', 'phys_map', 'reg_ptr', 'sim_init'):
                self.assertNotIn(forbidden, symbols.lower())
            self.assertNotIn(b'/dev/mem', obj.read_bytes())
            self.assertIn(b'ATM7039S L0-DEV COMPLETE', obj.read_bytes())
            result = subprocess.run(args + ['-DATM_L0_DIAG'], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'L0-DEV cannot include shutdown diagnostics', result.stderr)


@unittest.skipUnless(HAVE_BUILD, 'needs a tools/part3_build.py output (ATM7039S_PART3_BUILD)')
class ProfileManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.man = json.loads((BUILD / 'profiles.json').read_text())
        cls.p = {x['id']: x for x in cls.man['profiles']}
        cls.ref = json.loads((ROOT / 'evidence/linux/part2-build-manifest.json').read_text())

    def test_reference_is_the_part2_build(self):
        self.assertEqual(self.man['reference']['build_identity'], 'l2-2fcc3f8ea0bac')
        self.assertEqual(self.man['reference']['boot_files']['uImage']['sha256'],
                         self.ref['boot_files']['uImage']['sha256'])

    def test_l0_embeds_the_unchanged_part2_zimage(self):
        l0 = self.p['L0']
        self.assertTrue(l0['kernel']['unchanged_part2_zimage'])
        self.assertEqual(l0['kernel']['patches'], [])
        img = (BUILD / 'L0/boot/uImage').read_bytes()[64:]
        off = int(l0['composite']['payload']['offset'], 16)
        z = img[off:off + l0['composite']['payload']['size']]
        self.assertEqual(hashlib.sha256(z).hexdigest(), self.ref['kernel']['zimage']['sha256'])

    def test_l0_dev_boot_files_and_actual_init(self):
        import initramfs
        import legacy_uimage

        l0, dev = self.p['L0'], self.p['L0-DEV']
        for key in ('stage_profile', 'stage_sha256', 'recovery_build', 'kernel', 'device_tree'):
            self.assertEqual(dev[key], l0[key], key)
        for name in ('uImage', 'kernel.dtb', 'uEnv.txt'):
            self.assertEqual((BUILD / 'L0' / 'boot' / name).read_bytes(),
                             (BUILD / 'L0-DEV' / 'boot' / name).read_bytes(), name)
        self.assertEqual(dev['memory_plan']['result'], 'PASS')
        self.assertEqual(dev['init']['objects'], {})
        self.assertNotEqual(dev['init']['identity'], l0['init']['identity'])
        ramdisk = legacy_uimage.payload_of((BUILD / 'L0-DEV/boot/ramdisk.img').read_bytes())
        cpio, _ = initramfs.gunzip_strict(ramdisk)
        exe = next(e['data'] for e in initramfs.parse_cpio(cpio) if e['name'].lstrip('/') == 'init')
        self.assertEqual(exe, (BUILD / 'init/init-p1').read_bytes())
        self.assertTrue(all(row['passed'] for row in initramfs.elf_static_arm(exe)))
        self.assertIn(dev['init']['identity'].encode(), exe)
        self.assertIn(b'ATM7039S L0-DEV COMPLETE', exe)
        for string in (b'/dev/mem', b'CP11', b'ATC2603C', b'SIMULATED backend'):
            self.assertNotIn(string, exe)
        nm = shutil.which('llvm-nm-18') or shutil.which('llvm-nm') or shutil.which('nm')
        self.assertIsNotNone(nm, 'needs nm to inspect the built ARM executable')
        symbols = subprocess.check_output([nm, BUILD / 'init/init-p1'], text=True)
        for forbidden in ('pmic', 'i2c', 'termination', 'phys_map', 'reg_ptr', 'sim_init'):
            self.assertNotIn(forbidden, symbols.lower())

    def test_l1_l2_kernel_is_the_patched_variant(self):
        for pid in ('L1', 'L2'):
            k = self.p[pid]['kernel']
            self.assertFalse(k['unchanged_part2_zimage'])
            self.assertEqual(len(k['patches']), 1)
        self.assertEqual(self.p['L1']['kernel']['zimage_sha256'], self.p['L2']['kernel']['zimage_sha256'])

    def test_profiles_share_uenv_and_differ_only_where_declared(self):
        uenv = (ROOT / 'linux/boot/uEnv.txt').read_bytes()
        for pid in ('L0', 'L1', 'L2'):
            self.assertEqual((BUILD / pid / 'boot/uEnv.txt').read_bytes(), uenv)
        self.assertNotEqual((BUILD / 'L0/boot/ramdisk.img').read_bytes(), (BUILD / 'L1/boot/ramdisk.img').read_bytes())
        self.assertEqual(self.p['L0']['init']['diagnostic_format'], 'l0-cp11-1')
        for pid in ('L1', 'L2'):
            self.assertNotIn('diagnostic_format', self.p[pid]['init'])
        self.assertNotEqual((BUILD / 'L0/boot/ramdisk.img').read_bytes(), (BUILD / 'L2/boot/ramdisk.img').read_bytes())
        self.assertEqual(self.p['L0']['stage_sha256'] != self.p['L1']['stage_sha256'], True)  # descriptor differs

    def test_memory_plans_pass_and_relocation_matches_part2(self):
        for pid in ('R', 'L0', 'L1', 'L2', 'L0-equivalence'):
            self.assertEqual(self.p[pid]['memory_plan']['result'], 'PASS', pid)
        self.assertEqual(self.p['L0']['memory_plan']['relocation']['relocated_restart'], '0x265c1c')

    def test_nothing_is_approved(self):
        for x in self.man['profiles']:
            self.assertEqual(x['physical_execution'], 'NOT APPROVED')
        for pid in ('R', 'L0', 'L0-DEV', 'L1', 'L2'):
            self.assertTrue((BUILD / pid / 'boot/NOT-APPROVED-FOR-PHYSICAL-EXECUTION.txt').exists())


if __name__ == '__main__':
    unittest.main()
