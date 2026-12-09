"""PR #12 part 3: recovery-stage build, composite image and isolated-execution tests (emulated payload, scripted
operator; not hardware validation). Needs clang 18/lld/llvm, unicorn, capstone, pyelftools; the Linux payload is
the Part 2 zImage from ATM7039S_LINUX_BUILD (default build/linux) or, if absent, a synthetic zImage-shaped blob
(only the stage's checks read it; the zImage is never executed here)."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parent.parent
REC = ROOT / 'baremetal' / 'recovery'
sys.path.insert(0, str(ROOT / 'tools'))


def load_recovery_module(name, path):
    """Pin the inventory used by in-process builds and emulators, as their standalone CLIs do."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    saved_path = sys.path[:]
    previous_inventory = sys.modules.get('inventory')
    needs_inventory = path.parent == REC and path.name in ('build.py', 'emulate.py')
    try:
        if needs_inventory:
            folder = REC if path.name == 'build.py' else ROOT / 'baremetal' / 'diag'
            sys.modules['inventory'] = load_recovery_module(f'test_{folder.name}_inventory', folder / 'inventory.py')
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = saved_path
        if needs_inventory:
            if previous_inventory is not None:
                sys.modules['inventory'] = previous_inventory
            else:
                sys.modules.pop('inventory', None)


def _toolchain():
    return all(shutil.which(t) or shutil.which(f'{t}-18') for t in ('clang', 'ld.lld', 'llvm-objcopy', 'llvm-objdump'))


try:
    import unicorn  # noqa: F401
    import capstone  # noqa: F401
    HAVE_EMU = True
except ImportError:
    HAVE_EMU = False


def synthetic_zimage(size=0x30000):
    z = bytearray(os.urandom(size))
    struct.pack_into('<III', z, 0x24, 0x016F2818, 0, size)
    return bytes(z)


class InventoryTests(unittest.TestCase):
    def test_every_row_is_an_unchanged_diag2_row(self):
        rinv = load_recovery_module('t_rinv', REC / 'inventory.py')
        self.assertEqual(rinv.main([]), 0, 'measurements.json is stale')
        doc = rinv.document()
        diag = {m['id']: m for m in rinv.diag_inventory.document()['measurements']}
        for m in doc['measurements']:
            if m['kind'] == 'entry':
                continue
            src = diag[m['id']]
            for k in ('address', 'cls', 'gate', 'width', 'kind', 'pmic_reg', 'access', 'semantics', 'evidence'):
                self.assertEqual(m.get(k), src.get(k), f'{m["id"]}.{k}')
            self.assertNotEqual(src['cls'], 'C6', m['id'])
            self.assertFalse(src.get('probe'), f'{m["id"]}: probe-class CP15 rows are not used')
        self.assertEqual(doc['termination'], rinv.diag_inventory.document()['termination'])
        self.assertEqual([w['address'] for w in doc['allowed_writes']['mmio']],
                         [w['address'] for w in rinv.diag_inventory.document()['allowed_writes']['mmio']])

    def test_reused_diag2_sources_pinned(self):
        from unittest.mock import patch
        diag = load_recovery_module('test_diag_inventory', ROOT / 'baremetal' / 'diag' / 'inventory.py')
        with patch.dict(sys.modules, {'inventory': diag}):
            b = load_recovery_module('t_rbuild', REC / 'build.py')
            self.assertIs(sys.modules['inventory'], diag)
        self.assertIn('roles', b.inventory.document()['measurements'][0])
        b.check_reuse()


@unittest.skipUnless(_toolchain() and HAVE_EMU and os.environ.get('ATM7039S_RECOVERY_EMULATION', '1') != '0',
                     'needs LLVM 18 toolchain, unicorn and capstone (ATM7039S_RECOVERY_EMULATION=0 skips)')
class RecoveryExecutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix='rcv-test-'))
        cls.b = load_recovery_module('t_rbuild2', REC / 'build.py')
        cls.e = load_recovery_module('t_remu', REC / 'emulate.py')
        cls.rec, _ = cls.b.build_stage(cls.tmp)
        kb = Path(os.environ.get('ATM7039S_LINUX_BUILD', ROOT / 'build' / 'linux'))
        zp = kb / 'kernel' / 'arch' / 'arm' / 'boot' / 'zImage'
        cls.zimage = zp.read_bytes() if zp.exists() else synthetic_zimage()
        cls.images = {}
        for p in ('R', 'L0', 'L2'):
            stage = (cls.tmp / f'rcv-{p}.bin').read_bytes()
            img, lay = cls.b.compose(p, stage, cls.rec[p], None if p == 'R' else cls.zimage,
                                     None if p == 'R' else 'l2-test-payload')
            cls.images[p] = (img, lay)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def emu(self, profile='L0', image=None, **over):
        sc = self.e.scenario(profile=profile, **over)
        img = image if image is not None else self.images[profile][0]
        res, record, _ = self.e.run(img, self.tmp / f'rcv-{profile}.elf', sc)
        self.assertEqual(res['violations'], [], res['violations'])
        self.assertIsNone(res['error'])
        return res, record

    def assertPowerOff(self, res):
        self.assertEqual(res['outcome'], 'power-off')
        self.assertIsNone(res['handoff'])
        self.assertEqual([w[1] for w in res['pmic_writes']], [0, 3, 1])

    def test_wall_clock_timeout_with_stationary_pc(self):
        import legacy_uimage

        body = legacy_uimage.payload_of(self.images['R'][0])
        # Replace the first instruction with an ARM branch to itself.
        image = legacy_uimage.build(struct.pack('<I', 0xeafffffe) + body[4:], 'kernel')
        for timeout_s in (0, 0.005):
            with self.subTest(timeout_s=timeout_s):
                res, _, _ = self.e.run(image, self.tmp / 'rcv-R.elf', self.e.scenario(profile='R'),
                                       timeout_s=timeout_s)
                self.assertIsNone(res['outcome'])
                self.assertEqual(res['violations'], [])
                self.assertEqual(res['error'], f'wall-clock timeout after {timeout_s} s')

    # ------------------------------------------------------------------ composite image
    def test_composite_layout(self):
        img, lay = self.images['L0']
        body = img[64:]
        off = int(lay['payload']['offset'], 16)
        self.assertEqual(off % 0x1000, 0)
        self.assertEqual(body[off:off + len(self.zimage)], self.zimage)
        self.assertEqual(len(body), off + len(self.zimage))
        self.assertTrue(all(b == 0 for b in body[lay['stage_size']:off]))
        hdr = struct.unpack('>7I4B', img[:32])
        self.assertEqual((hdr[4], hdr[5]), (0x8000, 0x8000))         # load, entry
        self.assertEqual(hdr[6], zlib.crc32(body))                     # data CRC
        h = bytearray(img[:64])
        struct.pack_into('>I', h, 4, 0)
        self.assertEqual(hdr[1], zlib.crc32(bytes(h)))                 # header CRC
        self.assertLess(0x8000 + off + len(self.zimage), 0x00800000)    # below the stage RAM
        img_r, lay_r = self.images['R']
        self.assertIsNone(lay_r['payload'])

    def test_compose_rejects_bad_inputs(self):
        stage = (self.tmp / 'rcv-L0.bin').read_bytes()
        with self.assertRaises(self.b.BuildError):
            self.b.compose('L0', stage, self.rec['L0'], b'\0' * 0x1000, 'x')        # not a zImage
        with self.assertRaises(self.b.BuildError):
            self.b.compose('R', (self.tmp / 'rcv-R.bin').read_bytes(), self.rec['R'], self.zimage, 'x')
        with self.assertRaises(self.b.BuildError):
            self.b.compose('L0', stage, self.rec['L0'], None, None)

    def test_static_checks_reject_extra_coprocessor_write(self):
        bad = bytearray((self.tmp / 'rcv-L0.bin').read_bytes())
        syms = {k: int(v, 16) for k, v in self.rec['L0']['key_symbols'].items()}
        info = self.b.elf_info(self.tmp / 'rcv-L0.elf', bytes(bad))
        # mcr p15, 0, r0, c1, c0, 0 (SCTLR write) planted at rcv_main
        struct.pack_into('<I', bad, syms['rcv_main'] - 0x8000, 0xEE010F10)
        with self.assertRaises(self.b.BuildError):
            self.b.check_instructions(bytes(bad), info['symbols'], 0 + len([m for m in json.loads(
                (REC / 'measurements.json').read_text())['measurements'] if m['kind'] == 'cp15']), 'L0')

    # ------------------------------------------------------------------ operator input
    def test_fresh_confirmation_launches_with_exact_handoff_state(self):
        res, _ = self.emu(keys=[(3000, 3300)])
        self.assertEqual(res['outcome'], 'linux-handoff')
        self.assertTrue(res['handoff_check']['ok'], [r for r in res['handoff_check']['rows'] if not r['ok']])
        self.assertTrue(res['payload_intact'])
        self.assertEqual(res['pmic_writes'], [])
        self.assertEqual(res['vbar_writes'][-1], 0x0FF05000)        # inherited VBAR restored last
        self.assertLess(res['modelled_ms'], 3500)

    def test_no_confirmation_powers_off_once_at_deadline(self):
        res, _ = self.emu()
        self.assertPowerOff(res)
        self.assertGreaterEqual(res['modelled_ms'], 15000)
        self.assertLess(res['modelled_ms'], 15200)

    def test_key_held_from_start_never_launches(self):
        res, _ = self.emu(keys=[(0, 30000)])        # held through the window (also models a reset while held)
        self.assertEqual(res['outcome'], 'power-off')       # power-down after the bounded release wait
        self.assertIsNone(res['handoff'])
        self.assertGreaterEqual(res['modelled_ms'], 25000)

    def test_held_at_start_then_fresh_press_launches(self):
        res, _ = self.emu(keys=[(0, 2000), (4000, 4200)])
        self.assertEqual(res['outcome'], 'linux-handoff')
        res, _ = self.emu(keys=[(0, 2000)])                 # release alone is not a confirmation
        self.assertPowerOff(res)

    def test_press_before_arming_is_ignored(self):
        res, _ = self.emu(keys=[(500, 700)])                # released only 0.5 s before: not armed
        self.assertPowerOff(res)

    def test_press_held_too_long_is_not_a_confirmation(self):
        res, _ = self.emu(keys=[(3000, 6000)])
        self.assertPowerOff(res)

    def test_contact_bounce_is_ignored(self):
        res, _ = self.emu(keys=[(3000 + 200 * k, 3030 + 200 * k) for k in range(10)])
        self.assertPowerOff(res)

    def test_press_spanning_the_deadline_is_ignored(self):
        res, _ = self.emu(keys=[(14800, 15300)])
        self.assertPowerOff(res)

    def test_unreadable_key_register_fails_safe(self):
        res, _ = self.emu(keys=[(3000, 3300)], ctl2_nack=[(2000, 2500)])
        self.assertPowerOff(res)
        res, _ = self.emu(keys=[(4000, 4200)], ctl2_nack=[(2000, 2050)])   # short glitch: needs re-arming
        self.assertEqual(res['outcome'], 'linux-handoff')
        res, _ = self.emu(keys=[(2600, 2800)], ctl2_nack=[(2000, 2050)])   # press inside the re-arm time
        self.assertPowerOff(res)

    def test_inconsistent_key_register_fails_safe(self):
        res, _ = self.emu(keys=[(3000, 3300)], ctl2_invalid=[(2000, 2500)])
        self.assertPowerOff(res)

    # ------------------------------------------------------------------ time base
    def test_timer_wraparound(self):
        res, _ = self.emu(keys=[(3000, 3300)], t0=dict(start=0xFFFF0000, step=2400))
        self.assertEqual(res['outcome'], 'linux-handoff')
        res, _ = self.emu(t0=dict(start=0xFFFF0000, step=2400))
        self.assertPowerOff(res)
        self.assertLess(res['modelled_ms'], 15200)

    def test_stopped_timer_fails_safe(self):
        res, _ = self.emu(keys=[(8000, 8300)], t0=dict(start=0x1000, step=2400, stop_at_ms=5000))
        self.assertTrue(res['t0_stopped'])
        self.assertPowerOff(res)

    def test_timer_jump_fails_safe(self):
        res, _ = self.emu(keys=[(8000, 8300)], t0=dict(start=0x1000, step=2400, jump_at_ms=5000,
                                                         jump_ticks=24000 * 5000))
        self.assertPowerOff(res)

    def test_timer_not_running_disables_launch(self):
        sc = self.e.scenario(profile='L0')
        mmio = dict(sc['mmio'])
        mmio[0xB0168008] = 0        # T0 EN clear
        res, _ = self.emu(keys=[(3000, 3300)], mmio=mmio)
        self.assertPowerOff(res)

    # ------------------------------------------------------------------ PMIC shutdown gates
    def _pmic(self, **regs):
        sc = self.e.scenario(profile='L0')
        p = dict(sc['pmic'])
        p['regs'] = dict(p['regs'])
        p['regs'].update({int(k[1:], 16): v for k, v in regs.items()})
        return p

    def test_pmic_identity_mismatch_no_write(self):
        res, _ = self.emu(pmic=self._pmic(rff=0x00cb), keys=[(3000, 3300)])
        self.assertEqual(res['outcome'], 'halted')          # key never trusted, power-down refused
        self.assertEqual(res['pmic_writes'], [])
        self.assertIsNone(res['handoff'])
        self.assertEqual(res['key_samples'], 0)

    def test_en_s1_clear_no_write(self):
        res, _ = self.emu(pmic=self._pmic(r01=0x004e))
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual(res['pmic_writes'], [])

    def test_onoff_long_wake_disabled_no_write(self):
        res, _ = self.emu(pmic=self._pmic(r00=0xc0df))
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual(res['pmic_writes'], [])

    def test_nack_on_second_step_stops_before_en_s1(self):
        p = self._pmic()
        p['nack'] = [3]
        res, _ = self.emu(pmic=p)
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual([w[1] for w in res['pmic_writes']], [0])

    def test_power_down_ignored_is_attempted_once(self):
        p = self._pmic()
        p['ignore_power_down'] = True
        res, _ = self.emu(pmic=p)
        self.assertEqual(res['outcome'], 'halted')
        self.assertEqual([w[1] for w in res['pmic_writes']], [0, 3, 1])

    def test_i2c_not_ready_no_transaction(self):
        sc = self.e.scenario(profile='L0')
        mmio = dict(sc['mmio'])
        mmio[0xB0174000] = 0          # I2C1 CTL.EN clear
        res, _ = self.emu(keys=[(3000, 3300)], mmio=mmio)
        self.assertEqual(res['outcome'], 'halted')        # input unreadable -> power-down refused -> halt
        self.assertEqual(res['pmic_transfers'], 0)
        self.assertIsNone(res['handoff'])

    # ------------------------------------------------------------------ payload / handoff refusal
    def _reimage(self, body_mutator):
        img, lay = self.images['L0']
        body = bytearray(img[64:])
        body_mutator(body, lay)
        import legacy_uimage
        return legacy_uimage.build(bytes(body), 'kernel', name=b'test')

    def test_corrupted_embedded_kernel_never_launches(self):
        def flip(body, lay):
            body[int(lay['payload']['offset'], 16) + 0x2000] ^= 0xFF
        res, _ = self.emu(image=self._reimage(flip), keys=[(3000, 3300)])
        self.assertPowerOff(res)

    def test_corrupted_descriptor_never_launches(self):
        def flip(body, lay):
            body[0x400 + 24] ^= 0x01       # payload size field
        res, _ = self.emu(image=self._reimage(flip), keys=[(3000, 3300)])
        self.assertPowerOff(res)

    def test_invalid_dtb_never_launches(self):
        sc = self.e.scenario(profile='L0')
        ram = [dict(address=0x03800000, data='00000000' + sc['ram'][0]['data'][8:])]
        res, _ = self.emu(keys=[(3000, 3300)], ram=ram)
        self.assertPowerOff(res)

    def test_unsafe_entry_state_refused(self):
        sc = self.e.scenario(profile='L0')
        for entry_over, cp15_over in ((dict(r0=1), {}), (dict(cpsr=0x60000113), {}), ({}, dict(sctlr=0x00c5087b))):
            res, _ = self.emu(keys=[(3000, 3300)], entry=dict(sc['entry'], **entry_over),
                              cp15=dict(sc['cp15'], **cp15_over))
            self.assertPowerOff(res)

    # ------------------------------------------------------------------ profile R
    def test_profile_r_inert_payload_and_default_shutdown(self):
        res, _ = self.emu('R', keys=[(3000, 3300)])
        self.assertEqual(res['outcome'], 'halted')            # explicitly identified inert halt
        self.assertEqual(res['pmic_writes'], [])
        self.assertIsNone(res['payload_address'])
        res, _ = self.emu('R')
        self.assertPowerOff(res)

    def test_profile_r_reentry_after_modelled_reset_does_not_launch(self):
        # A PMIC long-press reset re-runs the same image from 0x8000 with the key still held: modelled as a fresh run.
        res, _ = self.emu('R', keys=[(0, 1500)])
        self.assertPowerOff(res)

    # ------------------------------------------------------------------ profile L2 record (~90 s)
    @unittest.skipIf(os.environ.get('ATM7039S_SLOW_TESTS', '1') == '0', 'ATM7039S_SLOW_TESTS=0')
    def test_l2_record_and_optical_export(self):
        sc = self.e.scenario(profile='L2', keys=[(3000, 3300)])
        res, record, snaps = self.e.run(self.images['L2'][0], self.tmp / 'rcv-L2.elf', sc, snapshots=[])
        self.assertEqual(res['violations'], [])
        self.assertEqual(res['outcome'], 'linux-handoff')
        self.assertTrue(res['handoff_check']['ok'])
        import diag_record
        rec = diag_record.parse_record(record)
        self.assertEqual(rec['profile'], 'L2')
        self.assertTrue(rec['inventory_matches'])
        self.assertEqual(rec['sections']['s0']['state'], 'complete')
        self.assertEqual(rec['sections']['s1']['state'], 'complete')
        self.assertEqual([s['code'] for s in rec['sections']['checkpoints']['slots']], [0x100, 0x101, 0x102, 0x103])
        self.assertIn('pre-linux-export', rec['flags'])
        # partial-write detection: a section without its magic is incomplete, the others stay valid
        broken = bytearray(record)
        broken[0x3100:0x3104] = b'\0\0\0\0'
        r2 = diag_record.parse_record(bytes(broken))
        self.assertEqual(r2['sections']['s1']['state'], 'incomplete')
        self.assertEqual(r2['sections']['s0']['state'], 'complete')
        broken = bytearray(record)
        broken[0x4100 + 32 * 2 + 12] ^= 1             # corrupt the R2 slot: list ends there, S0/S1 unaffected
        r3 = diag_record.parse_record(bytes(broken))
        self.assertEqual(r3['sections']['checkpoints']['count'], 2)
        self.assertEqual(r3['sections']['s0']['state'], 'complete')
        broken = bytearray(record)
        broken[20] ^= 1
        with self.assertRaises(diag_record.FormatError):
            diag_record.parse_record(bytes(broken))
        # optical round trip through the unchanged diag-2 frame protocol and the extended decoder
        try:
            import cv2  # noqa: F401
            import zxingcpp  # noqa: F401
        except ImportError:
            return
        out = self.tmp / 'snaps'
        out.mkdir()
        for i, h, fb, t in snaps:
            (out / f's{i:03d}.png').write_bytes(self.e.d2.png(fb))
        dec = load_recovery_module('t_dec', ROOT / 'baremetal' / 'diag' / 'decode_capture.py')
        best, report = dec.decode([out])
        self.assertIsNotNone(best, report['attempts'])
        raw, entry = best
        self.assertEqual(entry['checkpoint'], 'pre-linux-record')
        self.assertEqual(raw[:0x4160], record[:0x4160])     # identical up to the R3 slot (written after export)


if __name__ == '__main__':
    unittest.main()
