"""PR #12 part 4: physical confirmation failure of experiment A (recovery build r3-072b7b9f1b82a) - correction
and diagnostics (rcv-diag-1). Isolated emulation with a scripted operator and DECLARED PMIC models; nothing here
is a physical observation (reports/pr12-physical-recovery-confirmation-investigation.md).

Models: `pending_model=None` is the Part 3 model (SYS_CTL2 bit 15 only). 'atc2603c' adds the write-1-to-clear
pending bits documented by the vendor and mainline drivers (bit 2 key-down pending latched at the press, bit 14 at
a short release, bit 13 after a long hold); 'atc2603c-kdwn-only' adds bit 2 only. Latch instants are not measured,
so several variants are tested. Needs clang 18/lld/llvm, unicorn, capstone, pyelftools; the tested-image tests also
need the Git history (ATM7039S_REQUIRE_HISTORY=1 turns a missing history into a failure)."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
REC = ROOT / 'baremetal' / 'recovery'
sys.path.insert(0, str(ROOT / 'tools'))

FC = dict(none=0, bus=1, identity=2, read=3, config=4, timer_stopped=5, timer_jump=6, deadline=7, short=8, long=9,
          accepted=10, cap=11)
IN_WAIT, IN_ARMED, IN_PRESSING = 0, 1, 2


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


class StaticCorrectionTests(unittest.TestCase):
    """Source-level checks (no toolchain)."""

    def setUp(self):
        self.src = (REC / 'main.c').read_text()

    def define(self, name):
        return int(re.search(rf'#define {name}\s+(0x[0-9a-fA-F]+)u', self.src).group(1), 16)

    def test_mask_excludes_only_documented_pending_bits(self):
        key, pend, cfg = self.define('CTL2_KEY'), self.define('CTL2_PENDING'), self.define('CTL2_CONFIG')
        self.assertEqual(key, 0x8000)
        self.assertEqual(pend, (1 << 14) | (1 << 13) | (1 << 2))     # vendor pnd_reg_w1c_bm for the ATC2603C
        self.assertEqual(cfg, 0x1ffb)
        self.assertEqual(cfg ^ self.define('CTL2_CONFIG_TESTED'), 0x0004)   # exactly one bit changed: bit 2
        self.assertEqual(key | pend | cfg, 0xffff)
        self.assertEqual(key & pend | key & cfg | pend & cfg, 0)

    def test_safety_constants_unchanged(self):
        for name, want in (('POLL_MS', 20), ('RELEASE_ARM_MS', 1000), ('PRESS_MIN_MS', 80), ('PRESS_MIN_SAMPLES', 3),
                           ('PRESS_MAX_MS', 2000), ('INVALID_LIMIT', 5), ('STALL_LIMIT', 1000)):
            self.assertEqual(int(re.search(rf'#define {name}\s+(\d+)u', self.src).group(1)), want, name)
        self.assertIn('RCV_TIMEOUT_MS', self.src)
        self.assertEqual(_load('t4_build', REC / 'build.py').TIMEOUT_MS, 15000)

    def test_no_write_to_sys_ctl2_and_decisions_do_not_read_the_diagnostics(self):
        self.assertNotIn('pmic_write_verified(0x02', self.src)
        loop = self.src[self.src.index('static int wait_for_confirmation'):self.src.index('/* -----', self.src.index(
            'static int wait_for_confirmation'))]
        for field in ('rcv_diag.final_class', 'key_ring[', 'rcv_diag.pending', 'rcv_diag.legacy'):
            for ln in loop.splitlines():
                if field in ln and ('if (' in ln or 'while' in ln):
                    self.fail(f'confirmation decision reads diagnostic state: {ln.strip()}')

    def test_ring_is_power_of_two_and_bounded_hold(self):
        n = int(re.search(r'#define RING_N\s+(\d+)u', self.src).group(1))
        self.assertEqual(n & (n - 1), 0)
        self.assertEqual(int(re.search(r'#define INPUT_FAIL_HOLD_MS (\d+)u', self.src).group(1)), 3000)
        self.assertIn('& (RING_N - 1u)', self.src)

    def test_approval_request_is_inactive_and_profile_r_only(self):
        req = json.loads((REC / 'approval-request-rq.json').read_text())
        self.assertFalse(req['active'])
        self.assertEqual(req['profile'], 'R')
        self.assertEqual(set(req['files']), {'uImage'})
        approvals = json.loads((REC / 'approvals.json').read_text())['approvals']
        self.assertFalse(any(a.get('uImage') == req['uImage'] for a in approvals), 'request must not be pre-approved')
        self.assertEqual(approvals, [])


@unittest.skipUnless(EMU, 'needs LLVM 18 toolchain, unicorn and capstone (ATM7039S_RECOVERY_EMULATION=0 skips)')
class ConfirmationEmulationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix='rcv4-test-'))
        cls.b = _load('t4_rbuild', REC / 'build.py')
        cls.e = _load('t4_remu', REC / 'emulate.py')
        cls.pk = _load('t4_pkg', REC / 'package.py')
        cls.rec, _ = cls.b.build_stage(cls.tmp, ('R', 'L0'))
        z = bytearray(os.urandom(0x30000))
        struct.pack_into('<III', z, 0x24, 0x016F2818, 0, len(z))
        cls.images = {}
        for p in ('R', 'L0'):
            img, _ = cls.b.compose(p, (cls.tmp / f'rcv-{p}.bin').read_bytes(), cls.rec[p],
                                   None if p == 'R' else bytes(z), None if p == 'R' else 'l4-test-payload')
            cls.images[p] = img
        cls.tested = None
        try:
            cls.tested = cls.pk.tested(cls.tmp / 'tested')
        except Exception as ex:          # noqa: BLE001 - reported by the tests that need it
            cls.tested_error = str(ex)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def emu(self, profile='R', image=None, elf=None, snapshots=None, **over):
        sc = self.e.scenario(profile=profile, **over)
        res, _, snaps = self.e.run(image or self.images[profile], elf or self.tmp / f'rcv-{profile}.elf', sc,
                                   snapshots=snapshots)
        self.assertEqual(res['violations'], [], res['violations'])
        self.assertIsNone(res['error'])
        if res['handoff'] is None:
            self.assertIn(res['outcome'], ('power-off', 'halted'))
        # side effects: only the three termination writes, in order, at most once
        self.assertIn([w[1] for w in res['pmic_writes']], ([], [0], [0, 3], [0, 3, 1]))
        self.assertNotIn(2, [w[1] for w in res['pmic_writes']])
        return res

    def diag(self, res):
        d = res['diagnostics']
        self.assertIsNotNone(d)
        return d['summary'], d['ring']

    def assertPowerOff(self, res):
        self.assertEqual(res['outcome'], 'power-off')
        self.assertIsNone(res['handoff'])
        self.assertEqual([w[1] for w in res['pmic_writes']], [0, 3, 1])

    def assertInert(self, res):
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual(res['pmic_writes'], [])
        self.assertIsNone(res['handoff'])
        self.assertEqual(self.diag(res)[0]['final_class'], FC['accepted'])

    def first_press_read(self, res, t_press):
        return min(t for t, v in res['key_reads'] if t >= t_press)

    # ------------------------------------------------------------- the physically tested image (r3-072b7b9f1b82a)
    def need_tested(self):
        if self.tested is None:
            if os.environ.get('ATM7039S_REQUIRE_HISTORY') == '1':
                self.fail(f'tested image could not be rebuilt: {self.tested_error}')
            self.skipTest(f'Git history unavailable: {self.tested_error}')
        self.assertTrue(self.tested['matches_physically_tested'], self.tested)

    def tested_run(self, **over):
        return self.emu('R', image=Path(self.tested['image']).read_bytes(), elf=Path(self.tested['elf']), **over)

    def test_tested_image_rebuilds_bit_for_bit(self):
        self.need_tested()
        self.assertEqual(self.tested['uimage_sha256'], self.pk.TESTED['uimage_sha256'])

    def test_tested_image_reproduces_the_physical_failure_under_the_documented_pending_bit(self):
        """Experiment A: ARMED, brief press, 'released - arming' with invalid 1, black within 2-3 video frames."""
        self.need_tested()
        for model in ('atc2603c', 'atc2603c-kdwn-only'):
            res = self.tested_run(keys=[(5000, 5250)], pending_model=model)
            self.assertPowerOff(res)
            t1 = self.first_press_read(res, 5000)
            reads = [(t, v) for t, v in res['key_reads'] if t1 <= t < t1 + 100]
            self.assertTrue(all(v & 0x0004 and v & 0x8000 for _, v in reads[:5]), reads)
            # the five invalid samples end the window ~80 ms after the press; power-off follows the key release
            # (bounded release wait), i.e. well under a second - "black almost immediately"
            self.assertLess(res['modelled_ms'] - 5000, 400)

    def test_tested_image_passes_under_the_part3_model(self):
        """Why Part 3 emulation missed the failure: without pending bits the tested image confirms correctly."""
        self.need_tested()
        res = self.tested_run(keys=[(5000, 5250)], pending_model=None)
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual(res['pmic_writes'], [])

    def test_tested_image_no_press_control_powers_off_at_deadline(self):
        self.need_tested()
        res = self.tested_run(pending_model='atc2603c')
        self.assertPowerOff(res)
        self.assertGreaterEqual(res['modelled_ms'], 15000)

    # ------------------------------------------------------------------- corrected image: confirmation
    def test_valid_press_confirms_under_every_pending_variant(self):
        for over in (dict(pending_model=None), dict(pending_model='atc2603c'), dict(pending_model='atc2603c-kdwn-only'),
                     dict(pending_model='atc2603c', kdwn_delay_ms=30), dict(pending_model='atc2603c', long_press_ms=150)):
            res = self.emu(keys=[(5000, 5250)], **over)
            self.assertInert(res)
            s, ring = self.diag(res)
            self.assertGreaterEqual(s['press_ms'], 80)
            self.assertGreaterEqual(s['press_samples'], 3)
            if over['pending_model']:
                self.assertTrue(s['pending_rose'] & 0x0004, over)
                self.assertGreater(s['legacy_mask_diffs'], 0)       # the tested mask would have rejected these
            self.assertEqual(s['diff_or'], 0)

    def test_l0_valid_press_launches_and_invalid_input_never_does(self):
        res = self.emu('L0', keys=[(3000, 3300)], pending_model='atc2603c')
        self.assertEqual(res['outcome'], 'linux-handoff')
        self.assertTrue(res['handoff_check']['ok'])
        res = self.emu('L0', keys=[(3000, 3300)], ctl2_invalid=[(2900, 15000)], pending_model='atc2603c')
        self.assertPowerOff(res)
        res = self.emu('L0', keys=[(3000, 3300)], ctl2_nack=[(3000, 3200)], pending_model='atc2603c')
        self.assertPowerOff(res)

    def test_observed_transition_armed_to_arming_with_one_invalid(self):
        """12.1: a single invalid sample at the press returns ARMED to arming; continuations tested separately."""
        res = self.emu(keys=[(12000, 12250)], ctl2_invalid=[(12000, 12020)], ctl2_invalid_bits=0x0080,
                       pending_model='atc2603c')
        s, ring = self.diag(res)
        bad = [x for x in ring if x['klass'] == FC['config']]
        self.assertEqual(len(bad), 1)
        self.assertEqual((bad[0]['state_before'], bad[0]['state_after'], bad[0]['invalid_run']), (IN_ARMED, IN_WAIT, 1))
        self.assertEqual(bad[0]['diff'], 0x0080)
        # continuation (a): key still held, then released before re-arming -> not a confirmation
        self.assertPowerOff(res)

    def test_observed_transition_continuations(self):
        # (b) recovered, re-armed, fresh press -> confirmation
        res = self.emu(keys=[(5000, 5100), (7000, 7250)], ctl2_nack=[(5000, 5020)], pending_model='atc2603c')
        self.assertInert(res)
        # (c) five consecutive read failures -> classified diagnostic screen, 3 s hold, single power-off
        res = self.emu(keys=[(5000, 5250)], ctl2_nack=[(5000, 5200)], pending_model='atc2603c')
        self.assertPowerOff(res)
        s, ring = self.diag(res)
        self.assertEqual(s['final_class'], FC['read'])
        self.assertEqual(s['final_status'], 6)                      # ST_NACK
        fail_t = ring[-1]['ms']
        self.assertEqual([x['klass'] for x in ring[-5:]], [FC['read']] * 5)
        self.assertGreaterEqual(res['modelled_ms'] - fail_t, 3000)
        self.assertLess(res['modelled_ms'] - fail_t, 3400)
        # (d) four failures then a good read: run resets, no failure, deadline power-off
        res = self.emu(ctl2_nack=[(12000, 12075)])
        s, ring = self.diag(res)
        self.assertEqual(s['final_class'], FC['deadline'])
        self.assertEqual(max(x['invalid_run'] for x in ring), 4)
        self.assertEqual(sum(1 for x in ring if x['klass'] == FC['read']), 4)

    # ------------------------------------------------------------------- required controls (12.2)
    def test_stable_release_through_expiry_and_ring_wraparound(self):
        res = self.emu(pending_model='atc2603c')
        self.assertPowerOff(res)
        d = res['diagnostics']
        self.assertEqual(d['summary']['final_class'], FC['deadline'])
        self.assertEqual(d['ring_count'], res['key_samples'] - 1)    # + one release-wait read in power_down()
        self.assertGreater(d['ring_count'], d['ring_capacity'])                    # wrapped
        seqs = [x['seq'] for x in d['ring']]
        self.assertEqual(seqs, list(range(d['ring_count'] - d['ring_capacity'], d['ring_count'])))
        self.assertTrue(all(x['raw'] == 0x2680 and x['ref'] == 0x0680 for x in d['ring']))
        self.assertGreaterEqual(res['modelled_ms'], 15000)
        self.assertLess(res['modelled_ms'], 15200)                     # default path: no added hold

    def test_key_held_during_startup(self):
        res = self.emu(keys=[(0, 1500)], pending_model='atc2603c')     # released, then nothing: never a start
        self.assertPowerOff(res)
        res = self.emu(keys=[(0, 30000)], pending_model='atc2603c')    # held throughout
        self.assertEqual(res['outcome'], 'power-off')
        self.assertIsNone(res['handoff'])

    def test_press_before_arming(self):
        res = self.emu(keys=[(0, 1000), (1500, 1700)], pending_model='atc2603c')
        self.assertPowerOff(res)

    def test_press_too_short_and_bounce(self):
        res = self.emu(keys=[(12000, 12030)], pending_model='atc2603c')
        self.assertPowerOff(res)
        self.assertIn(FC['short'], [x['klass'] for x in self.diag(res)[1]])
        res = self.emu(keys=[(3000 + 200 * k, 3030 + 200 * k) for k in range(10)], pending_model='atc2603c')
        self.assertPowerOff(res)

    def test_press_too_long(self):
        res = self.emu(keys=[(11000, 14000)], pending_model='atc2603c')
        self.assertPowerOff(res)
        self.assertTrue(any(x['klass'] == FC['long'] for x in self.diag(res)[1]))

    def test_single_unexpected_configuration_change_recovers(self):
        res = self.emu(keys=[(7000, 7250)], ctl2_invalid=[(5000, 5020)], pending_model='atc2603c')
        self.assertInert(res)
        s, _ = self.diag(res)
        self.assertEqual(s['diff_or'], 0x0080)

    def test_transient_configuration_change_then_restoration(self):
        res = self.emu(keys=[(7000, 7250)], ctl2_invalid=[(5000, 5060)], ctl2_invalid_bits=0x0200,
                       pending_model='atc2603c')
        self.assertInert(res)

    def test_persistent_configuration_change_fails_with_diagnostic(self):
        for bits in (0x0080, 0x0200, 0x1000, 0x0001):                 # unrelated configuration bits stay protected
            res = self.emu(ctl2_invalid=[(5000, 15000)], ctl2_invalid_bits=bits, pending_model='atc2603c')
            self.assertPowerOff(res)
            s, ring = self.diag(res)
            self.assertEqual(s['final_class'], FC['config'])
            self.assertEqual(s['last_diff'], bits)
            self.assertGreaterEqual(res['modelled_ms'] - ring[-1]['ms'], 3000)

    def test_pending_bit_changes_alone_are_not_failures(self):
        for bits in (0x0004, 0x4000, 0x2000, 0x6004):
            res = self.emu(ctl2_invalid=[(5000, 15000)], ctl2_invalid_bits=bits)
            self.assertPowerOff(res)
            self.assertEqual(self.diag(res)[0]['final_class'], FC['deadline'])

    def test_configuration_change_during_a_valid_press(self):
        res = self.emu(keys=[(5000, 5300)], ctl2_invalid=[(5100, 5120)], pending_model='atc2603c')
        self.assertPowerOff(res)                                       # the press was broken; nothing re-pressed
        res = self.emu(keys=[(5000, 5300), (7000, 7250)], ctl2_invalid=[(5100, 5120)], pending_model='atc2603c')
        self.assertInert(res)

    def test_invalid_input_immediately_before_the_deadline(self):
        res = self.emu(keys=[(14700, 14950)], ctl2_nack=[(14800, 14900)], pending_model='atc2603c')
        self.assertPowerOff(res)
        res = self.emu(ctl2_nack=[(14890, 16000)], pending_model='atc2603c')
        self.assertPowerOff(res)

    def test_release_at_the_deadline_boundary(self):
        res = self.emu(keys=[(14500, 14950)], pending_model='atc2603c')
        self.assertInert(res)
        res = self.emu(keys=[(14700, 15030)], pending_model='atc2603c')
        self.assertPowerOff(res)
        self.assertEqual(self.diag(res)[0]['final_class'], FC['deadline'])

    def test_stopped_timer(self):
        res = self.emu(keys=[(8000, 8300)], t0=dict(start=0x1000, step=2400, stop_at_ms=5000), pending_model='atc2603c')
        self.assertTrue(res['t0_stopped'])
        self.assertPowerOff(res)
        self.assertEqual(self.diag(res)[0]['final_class'], FC['timer_stopped'])

    def test_timer_jump(self):
        res = self.emu(keys=[(8000, 8300)], t0=dict(start=0x1000, step=2400, jump_at_ms=5000, jump_ticks=24000 * 5000),
                       pending_model='atc2603c')
        self.assertPowerOff(res)
        self.assertEqual(self.diag(res)[0]['final_class'], FC['timer_jump'])

    def test_timer_stops_during_the_diagnostic_hold(self):
        res = self.emu(ctl2_nack=[(5000, 5200)], t0=dict(start=0x1000, step=2400, stop_at_ms=6000))
        self.assertPowerOff(res)                                       # hold ends early, power-down still once
        self.assertLess(res['modelled_ms'], 8200)

    def test_diagnostic_screen_is_generated(self):
        res = self.emu(ctl2_nack=[(5000, 5200)], snapshots=[])
        self.assertPowerOff(res)
        self.assertGreater(res['screens'], 3)

    def test_corrupted_diagnostic_state(self):
        for poke in ([(6000, 'key_ring_count', 0, 0xfffffff3)],
                     [(6000, 'key_ring', 24, 0xffffffff), (6000, 'key_ring', 52, 0xeeeeeeee)],
                     [(6000, 'rcv_diag', 0, 0x7fffffff), (6000, 'rcv_diag', 12, 0xffffffff)]):
            res = self.emu(keys=[(7000, 7250)], pending_model='atc2603c', pokes=poke)
            self.assertInert(res)
            self.assertEqual(len(res['pokes']), len(poke))
            res = self.emu(ctl2_nack=[(7000, 7200)], pokes=poke)
            self.assertPowerOff(res)

    def test_reentry_after_modelled_pmic_reset(self):
        """A long-press reset restarts the stage with the key held and pending bits latched (bits 2/13/14 set)."""
        pmic = self.e.scenario()['pmic']
        regs = dict(pmic['regs'])
        regs[0x02] = 0x6684
        held = dict(pmic, regs=regs)
        res = self.emu(pmic=held, keys=[(0, 1200)], pending_model='atc2603c')
        self.assertPowerOff(res)                                       # releasing is never a confirmation
        s, _ = self.diag(res)
        self.assertEqual(s['pending_initial'], 0x6004)
        res = self.emu(pmic=held, keys=[(0, 1200), (4000, 4250)], pending_model='atc2603c')
        self.assertInert(res)                                          # only a fresh, armed press confirms

    def test_bus_and_identity_failures_classified(self):
        sc = self.e.scenario()
        mmio = dict(sc['mmio'])
        mmio[0xB0174000] = 0
        res = self.emu(keys=[(3000, 3300)], mmio=mmio)
        self.assertEqual(res['outcome'], 'halted')                     # power-down refused (no bus): halt
        self.assertEqual(self.diag(res)[0]['final_class'], FC['bus'])
        pm = dict(sc['pmic'])
        pm['regs'] = dict(pm['regs'])
        pm['regs'][0xff] = 0x00cb
        res = self.emu(keys=[(3000, 3300)], pmic=pm)
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual(self.diag(res)[0]['final_class'], FC['identity'])
        self.assertEqual(res['key_samples'], 0)

    def test_ring_placement_inside_stage_ram(self):
        syms, _ = self.e.d2.symbols(self.tmp / 'rcv-R.elf')
        for name in ('key_ring', 'key_ring_count', 'rcv_diag'):
            a, n = syms[name]
            self.assertTrue(0x00800000 <= a and a + n <= 0x00be0000, (name, hex(a), n))
        self.assertEqual(syms['key_ring'][1], 256 * 28)


if __name__ == '__main__':
    unittest.main()
