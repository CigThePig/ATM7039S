"""Bare-metal test suite (baremetal/suite/): registry, plans, card images, build, isolated execution, operator tool.

Software verification only. Emulated runs execute the suite's own instructions against diag-2's synthetic scenario
(invented values) with a simulated operator where a test is interactive; they are not hardware observations.
Toolchain/emulator-dependent tests skip when clang/lld or unicorn are missing (the Windows operator job).
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / 'baremetal' / 'suite'
sys.path.insert(0, str(SUITE))
sys.path.insert(0, str(ROOT / 'baremetal'))
sys.path.insert(0, str(ROOT / 'baremetal' / 'diag'))

import plan as planmod  # noqa: E402
import result_format as rf  # noqa: E402
import registry  # noqa: E402
import card  # noqa: E402

HAVE_TOOLCHAIN = all(shutil.which(t) or any(shutil.which(f'{t}-{v}') for v in range(14, 31))
                     for t in ('clang', 'ld.lld', 'llvm-objcopy', 'llvm-objdump'))
try:
    import unicorn  # noqa: F401
    import capstone  # noqa: F401
    import elftools  # noqa: F401
    HAVE_EMU = True
except ImportError:
    HAVE_EMU = False
try:
    import cv2  # noqa: F401
    import zxingcpp  # noqa: F401
    HAVE_OPTICAL = True
except ImportError:
    HAVE_OPTICAL = False

_CACHE = {}


def load(name, path):
    if name not in _CACHE:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _CACHE[name] = mod
    return _CACHE[name]


def built():
    """Build both profiles once into a temporary directory (the committed identity is compared in BuildTests)."""
    if 'out' not in _CACHE:
        build = load('suite_build_t', SUITE / 'build.py')
        out = Path(tempfile.mkdtemp(prefix='suite-'))
        _CACHE['records'] = build.build(out)
        _CACHE['out'] = out
    return _CACHE['out'], _CACHE['records']


def emu():
    return load('suite_emulate_t', SUITE / 'emulate.py')


def run(plan, profile='full', prepare=None, snapshots=None):
    e = emu()
    out, records = built()
    sc = e.scenario()
    if prepare:
        prepare(e, sc)
    # This is an isolated software run of the binaries built by this test.
    # The card operator and emulator CLI still require the committed release manifest.
    with mock.patch.object(e.imagemod, 'identities', lambda: {k: v['identity'] for k, v in records.items()}):
        return e.run(plan, profile, sc, out=out, snapshots=snapshots)


def pmic_writes(result):
    return [(x[1], x[2]) for x in result['pmic_log'] if x[0] == 'w']


def pattern(seed, i):
    m = 0xffffffff
    x = (seed ^ (i * 0x9e3779b9)) & m
    x ^= (x << 13) & m
    x ^= x >> 17
    x ^= (x << 5) & m
    return x


class RegistryTests(unittest.TestCase):
    def test_committed_json_matches_generator(self):
        self.assertEqual((SUITE / 'tests.json').read_text(), registry.serial(registry.document()))

    def test_numbers_ids_and_classes(self):
        ts = registry.document()['tests']
        self.assertEqual([t['number'] for t in ts], list(range(1, len(ts) + 1)))
        for t in ts:
            self.assertTrue(t['records'], t['id'])
            if t['ram_writes']:
                self.assertIn('R1', t['classes'])

    def test_retention_region_is_clear_of_everything_live(self):
        lo, hi = registry.RETENTION_BASE, registry.RETENTION_BASE + registry.RETENTION_SIZE
        live = [(0x8000, 0x80000), (0x00100000, 0x00300000),             # runtime image, .bss and stacks
                (0x01ffffc0, 0x02400000), (0x03800000, 0x03810000),       # initrd, DTB
                (0x04400000, 0x04410000), (0x0debd4b8, 0x10000000)]       # uEnv.txt, U-Boot LMB/kinfo/framebuffer
        for a, b in live:
            self.assertTrue(hi <= a or lo >= b, (hex(a), hex(b)))

    def test_power_button_is_never_prompted(self):
        self.assertNotIn('POWER', registry.BUTTONS)


class PlanTests(unittest.TestCase):
    def test_committed_plans_are_valid_for_their_profile(self):
        names = planmod.committed()
        self.assertIn('quick-check', names)
        for n in names:
            plan, _ = planmod.load(n)
            planmod.normalize(plan, 'full')

    def test_round_trip(self):
        plan = dict(name='rt', end='halt', checkpoint_each=True,
                    menu=dict(next='C5', select='E31', active='high', idle_timeout_s=60, next_label='DOWN',
                              select_label='A'),
                    entries=['handoff', dict(test='capture', params=dict(sections=['gpio', 'pmic'])),
                             dict(test='timer-rate', params=dict(seconds=7), checkpoint=True)])
        blob = planmod.encode(plan)
        self.assertEqual(len(blob), planmod.PLAN_SLOT_SIZE)
        d = planmod.decode(blob)
        self.assertTrue(d['registry_tag_matches'])
        self.assertEqual(d['menu'], dict(next='C5', select='E31', active='high', idle_timeout_s=60,
                                         next_label='DOWN', select_label='A'))
        self.assertEqual([e['test'] for e in d['entries']], ['handoff', 'capture', 'timer-rate'])
        nums = registry.section_numbers()
        self.assertEqual(d['entries'][1]['params']['sections'], 1 << nums['gpio'] | 1 << nums['pmic'])
        self.assertEqual(d['entries'][2]['params']['seconds'], 7)
        self.assertTrue(d['entries'][2]['checkpoint'])
        self.assertTrue(planmod.decode(bytes(planmod.PLAN_SLOT_SIZE))['empty'])

    def test_invalid_plans_are_refused(self):
        bad = [dict(entries=[]), dict(entries=['nope']), dict(entries=[dict(test='timer-rate', params=dict(seconds=1))]),
               dict(entries=[dict(test='timer-rate', params=dict(minutes=1))]),
               dict(entries=[dict(test='capture', params=dict(sections=['flux']))]),
               dict(entries=['handoff'], end='reboot'), dict(entries=['handoff'] * 33),
               dict(entries=['handoff'], menu=dict(next='C5', select='C5')),
               dict(entries=['handoff'], menu=dict(next='F1', select='C5')),
               dict(entries=['handoff'], name='x' * 30), dict(entries=['handoff'], extra=1)]
        for p in bad:
            with self.assertRaises(planmod.PlanError, msg=p):
                planmod.normalize(p)
        with self.assertRaises(planmod.PlanError):
            planmod.normalize(dict(entries=['handoff'], end='poweroff'), 'readonly')

    def test_readonly_drops_pmic_from_capture(self):
        n = planmod.normalize(dict(end='halt', entries=['capture']), 'readonly')
        self.assertFalse(n['entries'][0]['params']['sections'] >> registry.section_numbers()['pmic'] & 1)

    def test_tampered_block_is_rejected(self):
        blob = bytearray(planmod.encode(dict(entries=['handoff'])))
        blob[64] ^= 1
        with self.assertRaises(planmod.PlanError):
            planmod.decode(bytes(blob))

    def test_strict_input_and_dedicated_retention(self):
        for invalid in (dict(end=[]), dict(name=2), dict(entries=[dict(test=[])]),
                        dict(entries=[dict(test='capture', params=[])]),
                        dict(entries=[dict(test='capture', params=dict(sections=[{}]))]),
                        dict(entries=[dict(test='handoff', checkpoint='false')]),
                        dict(entries=['handoff', 'dram-retention']),
                        dict(menu=dict(next='C²', select='C7'))):
            with self.subTest(invalid=invalid), self.assertRaises(planmod.PlanError):
                planmod.normalize(dict(dict(entries=['handoff']), **invalid))
        with self.assertRaises(planmod.PlanError):
            planmod.normalize(dict(entries=['dram-retention']), 'readonly')
        with self.assertRaises(planmod.PlanError):
            planmod.decode(bytes(8))
        plan = dict(entries=[dict(test='capture', params=dict(sections=['gpio', 'gpio']))])
        self.assertEqual(planmod.normalize(plan)['entries'][0]['params']['sections'],
                         1 << registry.section_numbers()['gpio'])



class ResultFormatTests(unittest.TestCase):
    def test_rejects_corruption(self):
        with self.assertRaises(rf.FormatError):
            rf.parse(b'A7CP' + bytes(200))

    def result(self, cid, *entries, flags=0, blob=b''):
        sections = b''
        for i, entry in enumerate(entries):
            tail = blob if i == len(entries) - 1 else b''
            sections += struct.pack('<4H14I', 1, 1, entry, 0, 0, 0, 0, len(tail), *([0] * 10)) + tail
        header = struct.pack('<4sHH16s10I', b'A7S1', 1, 2, b's1-test000000000', cid, len(entries), flags,
                             registry.tests_tag(), 0x1234, 0, 0, 0, 64, 64 + len(sections))
        raw = header + sections
        return raw + hashlib.sha256(raw).digest()

    def test_transport_checks_identity_and_actual_checkpoint_entry(self):
        raw = self.result(1, 2, 0)
        transport = dict(build_id='s1-test000000000', profile='readonly', flags=0,
                         inventory_tag=registry.tests_tag())
        self.assertEqual(rf.verify_transport(raw, 1, 0x101, transport)['sections'][-1]['entry'], 1)
        for cid, checkpoint in ((2, 0x101), (1, 0x103), (1, 0xffff)):
            with self.subTest(cid=cid, checkpoint=checkpoint), self.assertRaises(rf.FormatError):
                rf.verify_transport(raw, cid, checkpoint, transport)

    def test_bad_blob_cannot_cross_section_and_entries_cannot_repeat(self):
        for raw in (self.result(1, 0, blob=b'x'), self.result(1, 0, 0)):
            with self.assertRaises(rf.FormatError):
                rf.parse(raw)

    def test_decoder_keeps_both_boots_and_uses_checkpoint_coverage(self):
        decode = load('suite_decode_t', SUITE / 'decode.py')
        complete = self.result(1, 2, 0)
        other_boot = self.result(2, 2)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            results = decode.write_verified([(self.result(1, 2), {'checkpoint': 'after-test-3'}),
                                             (complete, {'checkpoint': 'after-test-1'}),
                                             (other_boot, {'checkpoint': 'after-test-3'})], out)
            self.assertEqual(len(results), 2)
            self.assertEqual({p.read_bytes() for p in out.glob('*/results.bin')}, {complete, other_boot})

    def test_diag2_decoder_writes_a_selected_suite_capture(self):
        """The standalone diag-2 decoder hands a verified A7S1 capture to the suite writer, not the Part 3 parser."""
        dc = load('decode_capture_suite_t', ROOT / 'baremetal' / 'diag' / 'decode_capture.py')
        raw = self.result(1, 2, 0)
        entry = dict(capture_id='00000001', checkpoint='final')
        report = dict(attempts=[], verified_captures=1, _verified=[(raw, entry)])
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'out'
            with mock.patch.object(dc, 'decode', return_value=((raw, entry), report)), \
                    mock.patch('builtins.print'):
                dc.main(['unused.png', '--out', str(out)])
            self.assertEqual((out / 'results.bin').read_bytes(), raw)
            written = json.loads((out / 'decode-report.json').read_text())
            self.assertEqual((written['result'], written['payload']), ('VERIFIED', 'suite-results'))


@unittest.skipUnless(HAVE_TOOLCHAIN and HAVE_EMU, 'needs clang/lld and capstone/pyelftools')
class BuildTests(unittest.TestCase):
    def test_static_checks_identity_and_empty_slot(self):
        out, records = built()
        build = load('suite_build_t', SUITE / 'build.py')
        committed = json.loads((SUITE / 'manifest.json').read_text())['identities']
        for profile, rec in records.items():
            ident = rec['identity']
            payload = (out / f'suite-{profile}.bin').read_bytes()
            off = ident['plan_slot']['offset']
            self.assertEqual(off + planmod.PLAN_SLOT_SIZE, len(payload))
            self.assertFalse(any(payload[off:]))
            self.assertEqual(rec['build']['static_checks']['mcr'][0].split()[1], 'vbar_write:')
            if rec['build']['clang_major'] == build.d2.REFERENCE_CLANG_MAJOR:
                self.assertEqual(ident, committed[profile])
        self.assertEqual(records['readonly']['build']['static_checks']['i2c_write_call_sites'], 0)

    def test_diag2_sources_are_reused_unchanged(self):
        """The suite compiles diag-2's files as they are; diag-2's committed identity must still reproduce."""
        diag_build = load('diag2_build_t', ROOT / 'baremetal' / 'diag' / 'build.py')
        committed = json.loads((ROOT / 'baremetal/diag/manifest.json').read_text())
        if diag_build.clang_major() == diag_build.REFERENCE_CLANG_MAJOR:
            self.assertEqual(committed['identities']['full']['build_id'], diag_build.build_id())

    def test_composed_image_differs_only_in_the_slot(self):
        out, records = built()
        import image as imagemod
        reviewed = (out / 'suite-full.uimg').read_bytes()
        with mock.patch.object(imagemod, 'identities', lambda: {k: v['identity'] for k, v in records.items()}):
            img, _ = imagemod.compose(reviewed, dict(entries=['handoff']))
            off = records['full']['identity']['plan_slot']['offset'] + 64
            self.assertEqual(img[64:off], reviewed[64:off])
            self.assertNotEqual(img[off:], reviewed[off:])
            info = imagemod.inspect(img)
            self.assertEqual(info['profile'], 'full')
            self.assertEqual(info['plan']['entries'][0]['test'], 'handoff')
            tampered = bytearray(img)
            tampered[200] ^= 1
            fixed = load('gen1_build_t', ROOT / 'baremetal' / 'build.py').uimage(bytes(tampered[64:]))
            self.assertIsNone(imagemod.inspect(fixed), 'a code change outside the slot must not be recognised')


@unittest.skipUnless(HAVE_TOOLCHAIN and HAVE_EMU, 'needs clang/lld and unicorn')
class EmulationTests(unittest.TestCase):
    def assertClean(self, res, outcome):
        self.assertEqual(res['violations'], [])
        self.assertIsNone(res['error'])
        self.assertEqual(res['outcome'], outcome)

    def test_auto_plan_full_profile_ends_with_the_reviewed_power_down(self):
        plan = dict(name='auto', end='poweroff', entries=[
            'handoff', dict(test='timer-rate', params=dict(seconds=5)),
            dict(test='capture', params=dict(sections=['gpio', 'pmic']))])
        res, cap, parsed, _ = run(plan)
        self.assertClean(res, 'power-off')
        term = json.loads((ROOT / 'baremetal/diag/measurements.json').read_text())['termination']
        self.assertEqual([w[0] for w in pmic_writes(res)], [t['pmic_reg'] for t in term])
        secs = parsed['sections']
        self.assertEqual([(s['test'], s['verdict']) for s in secs],
                         [('handoff', 'pass'), ('timer-rate', 'pass'), ('capture', 'pass'), ('runner', 'pass')])
        self.assertTrue(parsed['registry_matches'])
        self.assertIn('complete', parsed['flags'])
        handoff = {r['name']: r['value'] for r in secs[0]['records']}
        self.assertEqual(handoff['entry.r2'], 0x03800000)
        self.assertEqual([b['name'] for b in secs[0]['blobs']][:1], ['ram.dtb'])
        timer = secs[1]['interpretation']
        self.assertGreater(timer['global_timer_ticks'], 0)
        self.assertAlmostEqual(timer['t0_seconds_at_24mhz'], 5, delta=0.5)
        names = {r['name'] for r in secs[2]['records']}
        self.assertIn('gpio.a_dat', names)
        self.assertIn('pmic.sys_ctl2', names)

    def test_readonly_profile_never_touches_i2c_and_halts(self):
        res, _, parsed, _ = run(dict(end='halt', entries=[dict(test='capture', params=dict(sections=['gpio']))]),
                                'readonly')
        self.assertClean(res, 'halted')
        self.assertEqual(res['i2c_writes'], [])
        self.assertEqual(parsed['profile'], 'readonly')

    def test_crash_in_one_test_is_contained(self):
        def prep(e, sc):
            sc['faults']['undef_at'] = ['test_timer_rate']
        res, _, parsed, _ = run(dict(end='halt', entries=['handoff', 'timer-rate',
                                                          dict(test='capture', params=dict(sections=['gpio']))]),
                                prepare=prep)
        self.assertClean(res, 'halted')
        v = [(s['test'], s['verdict']) for s in parsed['sections']]
        self.assertEqual(v[:3], [('handoff', 'pass'), ('timer-rate', 'crashed'), ('capture', 'pass')])
        self.assertEqual(parsed['sections'][1]['crash']['kind'], 'undefined instruction')

    def test_input_survey_maps_each_held_button(self):
        def prep(e, sc):
            e.survey_operator(sc, skip=('START',))
        res, _, parsed, _ = run(dict(end='poweroff', entries=[dict(test='input-survey', params=dict(
            hold_ms=1500, buttons=['UP', 'A', 'START', 'VOL-']))]), prepare=prep)
        self.assertClean(res, 'power-off')
        e = emu()
        m = parsed['sections'][0]['interpretation']['button_map']
        for b in ('UP', 'A', 'VOL-'):
            bank, bit = e.SYNTHETIC_BUTTONS[b]
            self.assertEqual(m[b], f'{"ABCDE"[bank]}{bit}')
        self.assertIsNone(m['START'])
        self.assertEqual(parsed['sections'][0]['verdict'], 'inconclusive')

    def test_menu_runs_the_chosen_tests_then_finishes_on_idle(self):
        menu = dict(next='C3', select='C4', active='low', idle_timeout_s=30)
        plan = dict(end='halt', menu=menu, entries=['handoff', dict(test='timer-rate', params=dict(seconds=5)),
                                                     dict(test='capture', params=dict(sections=['gpio']))])
        state = {}

        def prep(e, sc):
            state.update(e.menu_operator(sc, menu, [
                'next', 'next', 'select', 'select', 'next', 'next', 'next', 'select']))
        res, _, parsed, _ = run(plan, 'readonly', prepare=prep)
        self.assertClean(res, 'halted')
        self.assertEqual([s['test'] for s in parsed['sections']], ['capture', 'handoff', 'runner'])
        runner = {r['key']: r['value'] for r in parsed['sections'][-1]['records']}
        self.assertEqual(runner[0x3], 1)                         # menu selection, not the fallback

    def test_dram_retention_over_two_boots(self):
        plan = dict(end='poweroff', entries=[dict(test='dram-retention', params=dict(words=512))])
        res, _, p1, _ = run(plan)
        self.assertClean(res, 'power-off')
        first = {r['key']: r['value'] for r in p1['sections'][0]['records']}
        self.assertEqual((first[0x0], first[0x9], first[0xa], first[0xb]), (0, 1, 0, 1))
        seed = 1 ^ 0x6b43d98c
        words = [pattern(seed, i) for i in range(512)]
        words[3] ^= 0x10
        data = struct.pack('<4I', 0x54523741, 1, 512, seed) + struct.pack('<512I', *words)

        def prep(e, sc):
            sc['ram'].append(dict(address=registry.RETENTION_BASE,
                                  data=data.hex()))
        res, _, p2, _ = run(plan, prepare=prep)
        self.assertClean(res, 'power-off')
        second = {r['key']: r['value'] for r in p2['sections'][0]['records']}
        self.assertEqual((second[0x0], second[0x1], second[0x3], second[0x6]), (1, 1, 1, 1))
        self.assertNotIn(0x9, second)
        self.assertEqual(p2['sections'][0]['interpretation']['words_intact'], 511)
        self.assertNotEqual(p1['capture_id'], p2['capture_id'])

    def test_retention_skips_unreviewed_handoff(self):
        def prep(e, sc):
            sc['cp15']['sctlr'] |= 4
        res, _, parsed, _ = run(dict(end='halt', entries=['dram-retention']), prepare=prep)
        self.assertClean(res, 'halted')
        section = parsed['sections'][0]
        self.assertEqual(section['verdict'], 'skipped')
        self.assertEqual([(r['key'], r['value']) for r in section['records']], [(0xb, 0)])

    def test_crashed_pmic_capture_blocks_following_pmic_access(self):
        def prep(e, sc):
            sc['faults']['undef_at'] = ['pmic_read']
        capture = dict(test='capture', params=dict(sections=['pmic']))
        res, _, parsed, _ = run(dict(entries=[capture, capture, 'handoff']), prepare=prep)
        self.assertClean(res, 'halted')
        self.assertEqual([s['verdict'] for s in parsed['sections'][:3]], ['crashed', 'inconclusive', 'pass'])
        self.assertEqual(pmic_writes(res), [])

    def test_failed_pmic_register_read_makes_capture_inconclusive(self):
        """Identity confirmed but a later PMIC register read NACKs: the capture must not pass."""
        def prep(e, sc):
            sc['pmic']['nack'] = [0x02]                                # SYS_CTL2, read after SADDR
        capture = dict(test='capture', params=dict(sections=['pmic']))
        res, _, parsed, _ = run(dict(end='halt', entries=[capture]), prepare=prep)
        self.assertClean(res, 'halted')
        section = parsed['sections'][0]
        self.assertEqual(section['verdict'], 'inconclusive')
        statuses = {r['name']: r['status'] for r in section['records']}
        self.assertEqual(statuses['pmic.saddr'], 'ok')
        self.assertNotEqual(statuses['pmic.sys_ctl2'], 'ok')
        res, _, parsed, _ = run(dict(end='halt', entries=[capture]))
        self.assertEqual(parsed['sections'][0]['verdict'], 'pass')

    def test_invalid_plan_runs_no_test(self):
        e = emu()
        out, _ = built()
        binary = (out / 'suite-full.bin').read_bytes()
        valid = planmod.encode(dict(entries=['handoff']))
        offset = len(binary) - planmod.PLAN_SLOT_SIZE
        for at, new, reason in ((64, 99, 3), (66, 2, 11), (13, 5, 7), (25, 255, 11)):
            with self.subTest(at=at):
                block = bytearray(valid)
                block[at] = new
                if reason != 3:
                    struct.pack_into('<I', block, 96, zlib.crc32(block[:96]))
                res, cap, _, _ = e.emu.run('full', e.scenario(), out=out, elf=out / 'suite-full.elf',
                                           payload=binary[:offset] + bytes(block))
                self.assertClean(res, 'halted')
                self.assertEqual(pmic_writes(res), [])
                parsed = rf.parse(cap)
                self.assertIn('plan-invalid', parsed['flags'])
                self.assertEqual([s['test'] for s in parsed['sections']], ['runner'])
                self.assertEqual({r['key']: r['value'] for r in parsed['sections'][0]['records']}[0x1], reason)

    @unittest.skipUnless(HAVE_OPTICAL, 'needs opencv and zxing-cpp')
    def test_optical_round_trip_with_per_test_checkpoints(self):
        plan = dict(end='halt', checkpoint_each=True, entries=[
            'handoff', dict(test='capture', params=dict(sections=['gpio']))])
        snaps = []
        res, cap, parsed, shots = run(plan, 'readonly', snapshots=snaps)
        self.assertClean(res, 'halted')
        tmp = Path(tempfile.mkdtemp(prefix='suite-optical-'))
        self.addCleanup(shutil.rmtree, tmp)
        for i, _, fb in shots:
            (tmp / f'screen-{i:03d}.png').write_bytes(emu().emu.png(fb))
        decode = load('suite_decode_t', SUITE / 'decode.py')
        rc = decode.main([str(tmp), '--out', str(tmp / 'decoded')])
        self.assertEqual(rc, 0)
        self.assertEqual((tmp / 'decoded' / 'results.bin').read_bytes(), cap)
        report = json.loads((tmp / 'decoded' / 'decode-report.json').read_text())
        labels = {a['checkpoint'] for a in report['attempts']}
        self.assertEqual(labels, {'final', 'after-test-1', 'after-test-2'})


class OperatorToolTests(unittest.TestCase):
    """card.py with a suite payload against a simulated card (no hardware, no raw disk access)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='suitecard-'))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.boot = self.tmp / 'card'
        self.boot.mkdir()
        files = {'uImage': b'original kernel', 'ramdisk.img': b'ramdisk', 'kernel.dtb': b'dtb', 'uEnv.txt': b'env'}
        for n, d in files.items():
            (self.boot / n).write_bytes(d)
        cat = {n: dict(sha256=hashlib.sha256(d).hexdigest()) for n, d in files.items()}
        found = dict(status='found', card=dict(id='disk', number=3, size=32 * 10 ** 9), stage='booted',
                     boot_mount=str(self.boot), problems=[])
        import image as imagemod
        payload = b'test-only fixture' + bytes(planmod.PLAN_SLOT_SIZE)
        image = load('gen1_build_t', ROOT / 'baremetal' / 'build.py').uimage(payload)
        self.reviewed = self.tmp / 'bare-metal-suite with spaces.zip'
        with zipfile.ZipFile(self.reviewed, 'w') as z:
            z.writestr('out/suite-full.uimg', image)
        idents = {'full': dict(build_id='test-only',
                              image=dict(file='suite-full.uimg', sha256=hashlib.sha256(image).hexdigest(),
                                         size=len(image)),
                              payload=dict(size=len(payload), sha256=hashlib.sha256(payload).hexdigest()),
                              plan_slot=dict(size=planmod.PLAN_SLOT_SIZE, offset=len(payload) - planmod.PLAN_SLOT_SIZE))}
        patches = [mock.patch.object(card, 'catalogue', lambda: cat), mock.patch.object(card, 'DATA', self.tmp / 'data'),
                   mock.patch.object(card, 'identify', lambda inventory=None: found),
                   mock.patch.object(card, 'check_raw', lambda data: [dict(file='sfvd', status='PASS')]),
                   mock.patch.object(card, 'base_record', lambda kind, f: dict(kind=kind)),
                   mock.patch.object(imagemod, 'identities', lambda: idents)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def args(self, plan):
        return mock.Mock(image=str(self.reviewed), payload='suite-full', plan=plan, skip_raw_check=False,
                         original=None)

    def test_prepare_switch_plan_then_restore(self):
        ok = lambda prompt: str(self.boot)  # noqa: E731
        r1 = card.prepare(self.args('quick-check'), ask=ok, raw=b'')
        self.assertEqual(r1['plan']['name'], 'quick-check')
        rows = card.check_boot_files(self.boot, 'either')
        u = next(r for r in rows if r['file'] == 'uImage')
        self.assertEqual((u['state'], u['payload'], u['plan']), ('diagnostic', 'suite-full', 'quick-check'))
        # Next session: a different plan straight away, no restore in between.
        r2 = card.prepare(self.args('input-survey'), ask=ok, raw=b'')
        self.assertEqual(r2['card_uimage_before']['plan'], 'quick-check')
        u = next(r for r in card.check_boot_files(self.boot, 'either') if r['file'] == 'uImage')
        self.assertEqual(u['plan'], 'input-survey')
        card.restore(mock.Mock(original=None, skip_raw_check=False), ask=ok, raw=b'')
        self.assertEqual((self.boot / 'uImage').read_bytes(), b'original kernel')

    def test_invalid_plan_writes_nothing(self):
        bad = self.tmp / 'bad.json'
        bad.write_text(json.dumps(dict(entries=['timer-rate'], end='explode')))
        with self.assertRaises(card.Stop):
            card.prepare(self.args(str(bad)), ask=lambda prompt: str(self.boot), raw=b'')
        self.assertEqual((self.boot / 'uImage').read_bytes(), b'original kernel')

    def test_menu_command_prepares_and_restore_reports_raw_check_failure(self):
        original_confirm = card.confirm
        def confirm(found, ask=None, action='use this card'):
            return original_confirm(found, lambda prompt: str(self.boot), action)
        with mock.patch.object(card, 'confirm', side_effect=confirm), mock.patch.object(card, 'raw_head') as raw:
            command = card.menu(lambda prompt: '8', lambda message: None)
            self.assertEqual(card.main([command, '--image', str(self.reviewed), '--plan', 'quick-check']), 0)
            raw.side_effect = OSError('simulated Windows read declined')
            self.assertEqual(card.main(['restore']), 1)
            self.assertEqual((self.boot / 'uImage').read_bytes(), b'original kernel')

    def test_prepare_declined_raw_check_does_not_write(self):
        with mock.patch.object(card, 'raw_head', side_effect=OSError('simulated Windows read declined')):
            with self.assertRaisesRegex(card.Stop, 'read-only boot-region check'):
                card.prepare(self.args('quick-check'), ask=lambda prompt: str(self.boot))
        self.assertEqual((self.boot / 'uImage').read_bytes(), b'original kernel')

    def test_unknown_uimage_still_blocks_prepare(self):
        (self.boot / 'uImage').write_bytes(b'something else')
        with self.assertRaises(card.Stop):
            card.prepare(self.args('quick-check'), ask=lambda prompt: str(self.boot), raw=b'')
        self.assertEqual((self.boot / 'uImage').read_bytes(), b'something else')

    def test_part3_image_is_not_switched(self):
        # A recognised PR #12 part 3 uImage (approval-gated recovery stage) must be restored, not replaced.
        ok = lambda prompt: str(self.boot)  # noqa: E731
        card.prepare(self.args('quick-check'), ask=ok, raw=b'')     # leaves a verified backup on this computer
        (self.boot / 'uImage').write_bytes(b'recovery stage')
        recovery = hashlib.sha256(b'recovery stage').hexdigest()
        known = card.known_diagnostics
        with mock.patch.object(card, 'known_diagnostics', lambda: {**known(), recovery: 'part3-R'}):
            self.assertEqual(next(r for r in card.check_boot_files(self.boot, 'either')
                                  if r['file'] == 'uImage')['payload'], 'part3-R')
            with self.assertRaises(card.Stop):
                card.prepare(self.args('input-survey'), ask=ok, raw=b'')
        self.assertEqual((self.boot / 'uImage').read_bytes(), b'recovery stage')


class ImportIsolationTests(unittest.TestCase):
    def test_card_suite_import_leaves_other_modules_alone(self):
        # baremetal/recovery has its own inventory.py: loading the suite through card.py must neither replace a
        # same-named module another tool already uses nor leave its own generic names or sys.path entries behind.
        import types
        foreign = types.ModuleType('inventory')
        foreign.__file__ = str(ROOT / 'baremetal' / 'recovery' / 'inventory.py')
        path = list(sys.path)
        with mock.patch.dict(sys.modules, {'inventory': foreign}):
            image, plan = card.suite_modules()
            self.assertIs(sys.modules['inventory'], foreign)
            self.assertEqual(Path(plan.registry.inventory.__file__).resolve(),
                             (ROOT / 'baremetal' / 'diag' / 'inventory.py').resolve())
        self.assertEqual(sys.path, path)
        self.assertIn('quick-check', plan.committed())

if __name__ == '__main__':
    unittest.main()
