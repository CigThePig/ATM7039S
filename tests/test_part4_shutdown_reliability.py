"""PR #12 part 4 corrective phase 2: intermittent PMIC shutdown failure (SYS_CTL3 write/verify, recovery build
r3-4fab1e8c876d1) - the rcv-diag-2 diagnostic revision.

Isolated emulation of the stage's own instructions with DECLARED fault models (baremetal/recovery/emulate.py
KeyPmic/TermI2c1 `term_faults`). Every fault scenario is a synthetic hypothesis for software verification, not a
reproduction of the physical mechanism (reports/pr12-intermittent-pmic-shutdown-investigation.md). Needs clang
18/lld/llvm, unicorn, capstone, pyelftools; the tested-image tests also need the Git history
(ATM7039S_REQUIRE_HISTORY=1 turns a missing history into a failure)."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
REC = ROOT / 'baremetal' / 'recovery'
DIAG = ROOT / 'baremetal' / 'diag'
sys.path.insert(0, str(ROOT / 'tools'))
TESTED_REV = '307899b066012ea128cfb23228b8626bef868dd8'


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _toolchain():
    return all(shutil.which(t) or shutil.which(f'{t}-18') for t in ('clang', 'ld.lld', 'llvm-objcopy', 'llvm-objdump'))


try:
    import unicorn  # noqa: F401
    import capstone  # noqa: F401
    import elftools  # noqa: F401
    HAVE_EMU = True
except ImportError:
    HAVE_EMU = False

EMU = _toolchain() and HAVE_EMU and os.environ.get('ATM7039S_RECOVERY_EMULATION', '1') != '0'


def _git_show(rev, path):
    r = subprocess.run(['git', '-C', str(ROOT), 'show', f'{rev}:{path}'], capture_output=True)
    return r.stdout if r.returncode == 0 else None


class StaticTerminationTests(unittest.TestCase):
    """Source-level invariants of the diagnostic revision (no toolchain)."""

    def setUp(self):
        self.src = (REC / 'main.c').read_text()
        self.pd = self.src[self.src.index('static NORETURN void power_down'):]
        self.pd = self.pd[:self.pd.index('\n}\n')]

    def test_pinned_transport_source_is_unchanged(self):
        pinned = json.loads((REC / 'diag2-reuse.json').read_text())['sources']
        self.assertEqual(hashlib.sha256((DIAG / 'pmic.c').read_bytes()).hexdigest(), pinned['pmic.c'])
        self.assertEqual(pinned['pmic.c'], 'd403fe6fb5a169a4372799b0c17547d563dacbce6743c259688e0ab7fc185a91')
        old = _git_show(TESTED_REV, 'baremetal/diag/pmic.c')
        if old is not None:
            self.assertEqual(old, (DIAG / 'pmic.c').read_bytes(), 'pmic.c differs from the physically tested revision')

    def test_observation_header_only_renames_the_two_primitives(self):
        code = [ln for ln in (REC / 'pmic_obs.h').read_text().splitlines()
                if ln.strip() and not ln.lstrip().startswith(('/*', '*'))]
        self.assertEqual(code, ['#ifndef ATM7039S_PMIC_OBS_H', '#define ATM7039S_PMIC_OBS_H',
                                '#define i2c_write32  rcv_obs_i2c_write32', '#define probe_read32 rcv_obs_probe_read32',
                                '#endif'])
        build = (REC / 'build.py').read_text()
        self.assertIn("if src.name == 'pmic.c' else []", build)

    def test_termination_rows_unchanged(self):
        now = json.loads((REC / 'measurements.json').read_text())['termination']
        old = _git_show(TESTED_REV, 'baremetal/recovery/measurements.json')
        if old is not None:
            self.assertEqual(json.loads(old)['termination'], now)
        self.assertEqual([(t['pmic_reg'], t['mask'], t['value']) for t in now],
                         [(0x00, 0xffe0, 0xe040), (0x03, 0xc000, 0x0000), (0x01, 0x0001, 0x0000)])

    def test_power_down_keeps_order_gates_and_single_attempt(self):
        pd = self.pd
        calls = [m.group(1) for m in re.finditer(r'run_op\((\d),', pd)]
        self.assertEqual(calls, ['0', '1', '2'])
        for gate in ('pmic_bus_ready()', 'pmic_read(0xff', '!= 0x00ca', 'pmic_read(0x01', '& 1u',
                     'pmic_read(0x00', '(1u << 13)'):
            self.assertIn(gate, pd)
        # each later step only when nothing failed before it; the window runs only after a failure of step 1 or 2
        self.assertRegex(pd, r'if \(!why && run_op\(1,')
        self.assertRegex(pd, r'if \(!why && run_op\(2,')
        self.assertIn('if (term_rec.failed_op == 1 || term_rec.failed_op == 2)', pd)
        self.assertNotRegex(pd, r'\b(for|while)\b[^\n]*run_op')        # no retry loop around an operation
        run_op = self.src[self.src.index('static int run_op'):]
        run_op = run_op[:run_op.index('\n}\n')]
        self.assertEqual(run_op.count('pmic_write_verified('), 1)
        code = re.sub(r'/\*.*?\*/', '', self.src, flags=re.S)
        self.assertEqual(code.count('pmic_write_verified('), 1)          # the only call site in the stage

    def test_observation_window_is_read_only_and_bounded(self):
        win = self.src[self.src.index('static void observe_after_failure'):]
        win = win[:win.index('\n}\n')]
        self.assertNotIn('pmic_write_verified', win)
        self.assertNotIn('i2c_write32', win)
        self.assertIn('for (; n < WIN_N; n++)', win)
        self.assertIn('tb_fault != TB_OK', win)
        self.assertEqual(int(re.search(r'#define WIN_N (\d+)u', self.src).group(1)), 8)
        ms = [int(x) for x in re.search(r'WIN_MS\[WIN_N\] = \{([^}]*)\}', self.src).group(1).split(',')]
        self.assertEqual(ms, sorted(ms))
        self.assertLessEqual(max(ms), 200)

    def test_diag_format_and_records(self):
        self.assertIn('#define DIAG_FORMAT      "rcv-diag-2"', self.src)
        self.assertEqual(_load('t5_pkg_s', REC / 'package.py').DIAG_FORMAT, 'rcv-diag-2')
        self.assertIn('NOT ATTEMPTED', self.src)

    def test_previous_ctl2_correction_preserved(self):
        self.assertRegex(self.src, r'#define CTL2_CONFIG\s+0x1ffbu')
        self.assertRegex(self.src, r'#define CTL2_PENDING\s+0x6004u')


@unittest.skipUnless(EMU, 'needs LLVM 18 toolchain, unicorn and capstone (ATM7039S_RECOVERY_EMULATION=0 skips)')
class TerminationEmulationTests(unittest.TestCase):
    """Synthetic scenarios under declared fault models. Default starting state: the new physical values
    (SYS_CTL2 0x0A80, SYS_CTL3 0x42A0), other registers from the Part 3 synthetic scenario."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix='rcv5-test-'))
        cls.b = _load('t5_rbuild', REC / 'build.py')
        cls.e = _load('t5_remu', REC / 'emulate.py')
        cls.pk = _load('t5_pkg', REC / 'package.py')
        cls.rec, _ = cls.b.build_stage(cls.tmp, ('R',))
        cls.image, _ = cls.b.compose('R', (cls.tmp / 'rcv-R.bin').read_bytes(), cls.rec['R'], None, None)
        cls.elf = cls.tmp / 'rcv-R.elf'
        cls.cache = {}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def regs(self, **kw):
        r = dict(self.e.scenario()['pmic']['regs'])
        r[0x02], r[0x03] = 0x0a80, 0x42a0
        for k, v in kw.items():
            r[int(k[3:], 16) if k.startswith('reg') else k] = v
        return r

    def emu(self, key=None, image=None, elf=None, regs=None, nack=(), **over):
        if key and key in self.cache:
            return self.cache[key]
        pm = dict(regs=regs or self.regs(), default=0x0000)
        if nack:
            pm['nack'] = list(nack)
        sc = self.e.scenario(profile='R', pmic=pm, **over)
        res, _, _ = self.e.run(image or self.image, elf or self.elf, sc)
        self.assertEqual(res['violations'], [])
        self.assertIsNone(res['error'])
        writes = [w[1] for w in res['pmic_writes']]
        self.assertIn(writes, ([], [0], [0, 3], [0, 3, 1], [0, 1], [3, 1], [1]))
        self.assertNotIn(2, writes)
        if key:
            self.cache[key] = res
        return res

    def t(self, res):
        return res['termination']

    def assertFailClosed(self, res, op, result, writes):
        t = self.t(res)
        self.assertEqual(res['outcome'], 'halted')
        self.assertFalse(res['powered_off'])
        self.assertEqual([w[1] for w in res['pmic_writes']], writes)
        self.assertNotIn(1, [w[1] for w in res['pmic_writes']], 'EN_S1 must not be written after a failed step')
        self.assertEqual(t['failed_op'], op)
        self.assertEqual(t['ops'][op - 1]['result_name'], result)
        for later in range(op, 3):
            self.assertEqual(t['ops'][later]['result_name'], 'not-reached')
            self.assertEqual(t['ops'][later]['x_count'], 0)
        self.assertEqual(res['screen']['status'], 'SHUTDOWN FAILED - NOT RETRIED')
        self.assertIn('The CPU is halted. No further PMIC command will be sent.', res['screen']['rows'][23])
        self.assertIn('NOT ATTEMPTED', res['screen']['rows'][11])
        return t

    def headline(self, res):
        return res['screen']['rows'][2]

    # ---------------------------------------------------------------------------------------------- success
    def test_success_from_previous_tested_state(self):
        res = self.emu(regs=self.regs(reg02=0x2680, reg03=0x4080, reg00=0xe0cb))
        self.assertEqual(res['outcome'], 'power-off')
        self.assertEqual([w[1] for w in res['pmic_writes']], [0, 3, 1])
        t = self.t(res)
        # the EN_S1 write removes power during its own transfer: step 3 is never classified in RAM
        self.assertEqual([o['result_name'] for o in t['ops']], ['verified', 'verified', 'not-reached'])
        self.assertEqual(t['ops'][1]['before'], 0x4080)
        self.assertEqual(t['ops'][1]['after'], 0x0080)

    def test_success_from_new_physical_state_and_start_state_is_shown(self):
        res = self.emu('ok')
        self.assertEqual(res['outcome'], 'power-off')
        self.assertEqual([w for w in res['pmic_writes']], [('w', 0, 0xe05f), ('w', 3, 0x02a0), ('w', 1, 0x004e)])
        t = self.t(res)
        self.assertEqual(t['ops'][1]['before'], 0x42a0)
        self.assertEqual(t['ops'][1]['want'], 0x02a0)
        self.assertEqual(t['ops'][1]['after'], 0x02a0)
        self.assertEqual((t['start']['done'], t['start']['ctl3']), (1, 0x42a0))
        self.assertEqual(t['window']['klass'], 'none')
        self.assertEqual(t['ops'][2]['have_after'], 0, 'EN_S1 is never read back: no value may be shown as read')
        self.assertEqual(t['ops'][2]['x_count'], 0)       # its write transfer is cut off by the power removal
        self.assertIn('SYS_CTL3 42A0', res['screen']['rows'][15])
        # transfers: 3 prerequisite reads + R/W/R + R/W/R + R (the EN_S1 write itself removes power mid-transfer)
        kinds = ''.join(x['kind'] for x in t['xfers'])
        self.assertEqual(kinds, 'RRRRWRRWRR')
        self.assertTrue(all(x['outcome_name'] == 'ok' and not x['recovered'] for x in t['xfers']))

    def test_register_already_at_target_is_not_written(self):
        res = self.emu(regs=self.regs(reg03=0x02a0, reg00=0xe04b))
        self.assertEqual(res['outcome'], 'power-off')
        self.assertEqual([w[1] for w in res['pmic_writes']], [1])
        t = self.t(res)
        self.assertEqual([o['result_name'] for o in t['ops']], ['already-set', 'already-set', 'not-reached'])
        self.assertEqual([o['write_needed'] for o in t['ops'][:2]], [0, 0])

    def test_reentry_with_legitimate_alternative_states(self):
        for ctl0, ctl3, ctl2 in ((0xe0cb, 0xc2a0, 0x2680), (0xe04b, 0x4000, 0x0a80), (0xe0df, 0x0220, 0x0a80)):
            with self.subTest(ctl0=hex(ctl0), ctl3=hex(ctl3)):
                res = self.emu(regs=self.regs(reg00=ctl0, reg02=ctl2, reg03=ctl3))
                self.assertEqual(res['outcome'], 'power-off')
                t = self.t(res)
                self.assertEqual(t['ops'][1]['after'] if t['ops'][1]['have_after'] else ctl3 & 0x3fff,
                                 ctl3 & 0x3fff)

    # ---------------------------------------------------------------------------- the observed failure class
    def test_write_reported_complete_but_register_unchanged(self):
        res = self.emu('ignored', term_faults=dict(write_ignored=[3]))
        t = self.assertFailClosed(res, 2, 'unchanged', [0, 3])
        w = [x for x in t['xfers'] if x['kind'] == 'W' and x['reg'] == 3][0]
        self.assertEqual((w['outcome_name'], w['recovered'], w['data']), ('ok', 0, 0x02a0))
        self.assertEqual(w['cmd_done'] & 0x8000, 0)              # no controller anomaly in this model
        self.assertEqual(t['window']['klass'], 'persistent')
        self.assertEqual(t['window']['values'], [0x42a0] * 8)
        self.assertEqual(t['window']['n'], 8)
        self.assertEqual((t['post']['done'], t['post']['ctl1']), (1, 0x004f))
        self.assertEqual(self.headline(res), 'FAILURE: step 2 SYS_CTL3 - MISMATCH: UNCHANGED')
        self.assertIn('UNCHANGED throughout', res['screen']['rows'][20])
        self.assertRegex(res['screen']['rows'][10], r'^2 CTL3 C000 0000 42A0 02A0 42A0 OK   OK   OK   MISMATCH')

    def test_delayed_visibility_is_distinguished_and_still_fails_closed(self):
        res = self.emu('delay', term_faults=dict(write_delay_ms={3: 30}))
        t = self.assertFailClosed(res, 2, 'unchanged', [0, 3])
        self.assertEqual(t['window']['klass'], 'became-target')
        vals = t['window']['values']
        self.assertEqual(vals[0], 0x42a0)
        self.assertEqual(vals[-1], 0x02a0)
        self.assertIn('BECAME TARGET LATER', res['screen']['rows'][20])

    def test_stale_completion_is_flagged_as_controller_anomaly(self):
        res = self.emu('stale', term_faults=dict(stale_cecb=[3]))
        t = self.assertFailClosed(res, 2, 'unchanged', [0, 3])
        self.assertEqual(res['stale_cecb_hits'], 1)
        self.assertEqual(res['i2c_aborted'], [(3, 0x02a0)])
        w = [x for x in t['xfers'] if x['kind'] == 'W' and x['reg'] == 3][0]
        self.assertEqual(w['outcome_name'], 'ok')
        self.assertEqual(w['polls'], 1)
        self.assertTrue(w['cmd_done'] & 0x8000, 'CMD.EXEC still set when CECB was accepted')
        self.assertTrue(w['stat_done'] & 0x40, 'STAT.BBB still set when CECB was accepted')
        self.assertEqual(t['window']['klass'], 'persistent')
        self.assertEqual(self.headline(res), 'FAILURE: step 2 SYS_CTL3 - MISMATCH: UNCHANGED + CONTROLLER ANOMALY')
        self.assertIn(' EXEC BUSY', res['screen']['rows'][15])

    def test_stale_completion_with_fine_time_base_is_flagged_early(self):
        res = self.emu(term_faults=dict(stale_cecb=[3]), t0=dict(start=0x10000000, step=2400, stop_at_ms=None,
                                                                 jump_at_ms=None, jump_ticks=0,
                                                                 schedule=[(14980, 24)]))
        t = self.assertFailClosed(res, 2, 'unchanged', [0, 3])
        w = [x for x in t['xfers'] if x['kind'] == 'W' and x['reg'] == 3][0]
        self.assertLess(w['t_done'] - w['t_cmd'], 36 * 24)
        self.assertIn(' EARLY', res['screen']['rows'][15])

    def test_stale_read_back_value(self):
        res = self.emu('stale-read', term_faults=dict(stale_reads={3: 1}))
        t = self.assertFailClosed(res, 2, 'unchanged', [0, 3])
        self.assertEqual(t['window']['klass'], 'target-at-first')
        self.assertEqual(t['window']['values'], [0x02a0] * 8)

    def test_old_screen_cannot_distinguish_the_hypotheses_new_screen_can(self):
        """The four models above all produce the same rcv-diag-1 line '42A0>42A0'; rcv-diag-2 separates them."""
        models = {'ignored': dict(write_ignored=[3]), 'delay': dict(write_delay_ms={3: 30}),
                  'stale': dict(stale_cecb=[3]), 'stale-read': dict(stale_reads={3: 1})}
        got = {k: self.emu(k, term_faults=f) for k, f in models.items()}
        lines = {k: (self.headline(r), self.t(r)['window']['klass']) for k, r in got.items()}
        self.assertEqual(len(set(lines.values())), 4, lines)

    # ------------------------------------------------------------------------------ other failure classes
    def test_write_nack(self):
        res = self.emu(term_faults=dict(write_nack=[3]))
        t = self.assertFailClosed(res, 2, 'write-fail', [0, 3])
        w = [x for x in t['xfers'] if x['kind'] == 'W' and x['reg'] == 3][0]
        self.assertEqual((w['outcome_name'], w['recovered']), ('nack', 1))
        self.assertEqual(t['ops'][1]['have_after'], 0)
        self.assertEqual(self.headline(res), 'FAILURE: step 2 SYS_CTL3 - WRITE FAILED')
        self.assertEqual(t['window']['klass'], 'persistent')

    def test_write_timeout(self):
        res = self.emu(term_faults=dict(write_timeout=[3]))
        t = self.assertFailClosed(res, 2, 'write-fail', [0])
        w = [x for x in t['xfers'] if x['kind'] == 'W' and x['reg'] == 3][0]
        self.assertEqual((w['outcome_name'], w['recovered']), ('timeout', 1))
        self.assertGreater(w['polls'], 1)

    def test_read_back_transaction_failure(self):
        res = self.emu(term_faults=dict(readback_nack={3: 1}))
        t = self.assertFailClosed(res, 2, 'readback-fail', [0, 3])
        self.assertEqual(t['ops'][1]['have_after'], 0)
        self.assertEqual(t['window']['klass'], 'target-at-first')     # the write did land in this model
        self.assertIn('----', res['screen']['rows'][10])

    def test_unexpected_change_of_other_bits(self):
        res = self.emu(term_faults=dict(other_bits={3: 0x0010}))
        t = self.assertFailClosed(res, 2, 'other-bits', [0, 3])
        self.assertEqual(t['ops'][1]['after'], 0x02b0)

    def test_failure_of_the_first_operation(self):
        res = self.emu(term_faults=dict(write_ignored=[0]))
        t = self.assertFailClosed(res, 1, 'unchanged', [0])
        self.assertEqual(t['window']['reg'], 0)
        self.assertEqual(self.headline(res), 'FAILURE: step 1 SYS_CTL0 - MISMATCH: UNCHANGED')
        self.assertIn('NOT ATTEMPTED', res['screen']['rows'][10])

    def test_timer_fault_during_the_observation_window(self):
        probe = self.emu('ignored', term_faults=dict(write_ignored=[3]))
        reads3 = [t for t, r, v in probe['term_reads'] if r == 3]
        self.assertGreaterEqual(len(reads3), 11)           # start + initial + read-back + 8 window re-reads
        stop = reads3[2] + 0.3                               # just after the read-back
        res = self.emu(term_faults=dict(write_ignored=[3]),
                       t0=dict(start=0x10000000, step=2400, stop_at_ms=stop, jump_at_ms=None, jump_ticks=0))
        t = self.assertFailClosed(res, 2, 'unchanged', [0, 3])
        self.assertEqual(t['window']['klass'], 'timer')
        self.assertLess(t['window']['n'], 8)
        self.assertEqual(t['post']['done'], 0)

    def test_invalid_prerequisite_makes_no_write(self):
        res = self.emu(regs=self.regs(reg01=0x004e))
        t = self.t(res)
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual(res['pmic_writes'], [])
        self.assertEqual((t['prereq'], t['failed_op']), ('en_s1', 0))
        self.assertEqual([o['result_name'] for o in t['ops']], ['not-reached'] * 3)
        self.assertEqual(self.headline(res), 'FAILURE: INVALID PREREQUISITE - EN_S1 not set')

    def test_initial_read_failure_of_a_prerequisite(self):
        res = self.emu(nack=[0x01])
        t = self.t(res)
        self.assertEqual(res['pmic_writes'], [])
        self.assertEqual(t['prereq'], 'en_s1')
        self.assertEqual(self.headline(res), 'FAILURE: INITIAL READ FAILED (prerequisite) - NACK')

    def test_initial_read_failure_of_an_operation(self):
        """A read NACK of SYS_CTL3 itself: the start-state read, the step's initial read and the window all fail."""
        res = self.emu(nack=[0x03])
        t = self.assertFailClosed(res, 2, 'read-fail', [0])
        self.assertEqual(t['ops'][1]['have_before'], 0)
        self.assertEqual(t['window']['klass'], 'read-errors')
        self.assertEqual(t['start']['st'][2], 6)                  # ST_NACK recorded, not a value
        self.assertIn('CTL3 NACK', res['screen']['rows'][5])

    def test_power_remains_on_after_en_s1(self):
        sc_regs = self.regs()
        pm = dict(regs=sc_regs, default=0x0000, ignore_power_down=True)
        sc = self.e.scenario(profile='R', pmic=pm)
        res, _, _ = self.e.run(self.image, self.elf, sc)
        t = self.t(res)
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual([w[1] for w in res['pmic_writes']], [0, 3, 1])
        self.assertEqual(t['ops'][2]['result_name'], 'still-running')
        self.assertEqual(self.headline(res), 'FAILURE: step 3 SYS_CTL1 - ISSUED, POWER STAYED ON')

    def test_record_is_bounded_and_ram_only(self):
        res = self.emu('ignored', term_faults=dict(write_ignored=[3]))
        t = self.t(res)
        self.assertLessEqual(t['xfer_count'], 40)
        self.assertEqual(t['xfer_dropped'], 0)
        syms, _ = self.e.d2.symbols(self.elf)
        for name in ('term_xfer', 'term_rec', 'term_xfer_count', 'term_xfer_dropped'):
            a, n = syms[name]
            self.assertTrue(0x00800000 <= a and a + n <= 0x00c00000, name)

    # ------------------------------------------------------------------------- the physically tested image
    def test_tested_rq_image_shows_one_line_for_every_hypothesis(self):
        try:
            tested = self.pk.tested(self.tmp / 'tested-rq', which='rq')
        except RuntimeError as ex:
            if os.environ.get('ATM7039S_REQUIRE_HISTORY') == '1':
                raise
            self.skipTest(f'Git history not available: {ex}')
        self.assertTrue(tested['matches_physically_tested'])
        img, elf = Path(tested['image']).read_bytes(), Path(tested['elf'])
        self.assertEqual(hashlib.sha256(img).hexdigest(),
                         '49f113eb15018fb1c965122c51e6677ad493d544f5e4b2e562e05df11c7afeda')
        lines = set()
        for f in (dict(write_ignored=[3]), dict(write_delay_ms={3: 30}), dict(stale_cecb=[3]), dict(stale_reads={3: 1})):
            res = self.emu(image=img, elf=elf, term_faults=f)
            self.assertEqual(res['outcome'], 'halted')
            self.assertNotIn(1, [w[1] for w in res['pmic_writes']])
            self.assertEqual(res['screen']['rows'][2], 'SYS_CTL3 write/verify failed: stopped before EN_S1')
            lines.add(res['screen']['rows'][3])
        # the physically photographed signature; SYS_CTL1 "0000>0000" is the never-attempted step
        self.assertEqual(len(lines), 1)
        self.assertIn('SYS_CTL3 42A0>42A0  SYS_CTL1 0000>0000', lines.pop())
        ok = self.emu(image=img, elf=elf)
        self.assertEqual(ok['outcome'], 'power-off')


if __name__ == '__main__':
    unittest.main()
