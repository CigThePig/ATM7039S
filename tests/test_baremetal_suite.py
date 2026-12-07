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
    out, _ = built()
    sc = e.scenario()
    if prepare:
        prepare(e, sc)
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


class ResultFormatTests(unittest.TestCase):
    def test_rejects_corruption(self):
        with self.assertRaises(rf.FormatError):
            rf.parse(b'A7CP' + bytes(200))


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
            state.update(e.menu_operator(sc, menu, ['next', 'next', 'select', 'next', 'next', 'next', 'select']))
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
        self.assertEqual((first[0x0], first[0x9], first[0xa]), (0, 1, 0))
        seed = (1 * 0x6b43a9b5 ^ 0x7039) & 0xffffffff
        words = [pattern(seed, i) for i in range(512)]
        words[3] ^= 0x10
        data = struct.pack('<4I', 0x54523741, 1, 512, seed) + struct.pack('<512I', *words)

        def prep(e, sc):
            sc['ram'].append(dict(address=registry.RETENTION_BASE,
                                  data=data.ljust(registry.RETENTION_SIZE, b'\0').hex()))
        res, _, p2, _ = run(plan, prepare=prep)
        self.assertClean(res, 'power-off')
        second = {r['key']: r['value'] for r in p2['sections'][0]['records']}
        self.assertEqual((second[0x0], second[0x1], second[0x3], second[0x6], second[0x9]), (1, 1, 1, 1, 2))
        self.assertEqual(p2['sections'][0]['interpretation']['words_intact'], 511)

    def test_invalid_plan_runs_no_test(self):
        e = emu()
        out, _ = built()
        payload, _ = e.composed_payload(dict(end='halt', entries=['handoff']), 'readonly', out)
        payload = bytearray(payload)
        off = len(payload) - planmod.PLAN_SLOT_SIZE
        payload[off + 64] = 99                                    # unknown test number, CRC now wrong too
        res, cap, _, _ = e.emu.run('readonly', e.scenario(), out=out, elf=out / 'suite-readonly.elf',
                                   payload=bytes(payload))
        self.assertClean(res, 'halted')
        parsed = rf.parse(cap)
        self.assertIn('plan-invalid', parsed['flags'])
        self.assertEqual([s['test'] for s in parsed['sections']], ['runner'])
        self.assertEqual({r['key']: r['value'] for r in parsed['sections'][0]['records']}[0x1], 3)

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


@unittest.skipUnless(HAVE_TOOLCHAIN and HAVE_EMU, 'needs the suite build')
class OperatorToolTests(unittest.TestCase):
    """card.py with a suite payload against a simulated card (no hardware, no raw disk access)."""

    def setUp(self):
        out, records = built()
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
        idents = {k: v['identity'] for k, v in records.items()}
        import image as imagemod
        self.reviewed = out / 'suite-full.uimg'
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
