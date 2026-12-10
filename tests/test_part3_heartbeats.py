"""Heartbeat extraction for the Part 3 generic emulation (CI run 48441291236 flake), with negative controls."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import part3_generic_emulation as emu  # noqa: E402


def beat(n, up, irqs, state='advancing'):
    return f'ATM7039S-HEARTBEAT {n} up {up:.2f} s timer-irqs {irqs} {state}'


GOOD = [beat(1, 10.24, 122), beat(2, 20.26, 219), beat(3, 30.27, 315)]


class Heartbeats(unittest.TestCase):
    def check(self, lines, **kw):
        parsed = emu.parse_heartbeats(lines)
        return emu.heartbeats_ok(parsed, **kw), parsed

    def test_ci_48441291236_torn_capture_is_ignored_not_counted(self):
        ok, parsed = self.check(['ATM7039S-HEARTBEAT �', *GOOD], exactly=3)
        self.assertTrue(ok, parsed)
        self.assertEqual(parsed['torn'], ['ATM7039S-HEARTBEAT �'])
        self.assertEqual([b['beat'] for b in parsed['beats']], [1, 2, 3])

    def test_torn_capture_cannot_stand_in_for_a_beat(self):
        ok, parsed = self.check(['ATM7039S-HEARTBEAT �', 'ATM7039S-HEARTBEAT 2 up 2', GOOD[0], GOOD[1]], exactly=3)
        self.assertFalse(ok)
        self.assertEqual(len(parsed['torn']), 2)

    def test_missing_beat_fails(self):
        self.assertFalse(self.check([GOOD[0], GOOD[2]])[0])
        self.assertFalse(self.check([GOOD[1], GOOD[2]])[0])
        self.assertFalse(self.check([GOOD[0]])[0])
        self.assertFalse(self.check([])[0])

    def test_stalled_or_non_advancing_beats_fail(self):
        self.assertFalse(self.check([GOOD[0], beat(2, 20.3, 122)])[0])
        self.assertFalse(self.check([GOOD[0], beat(2, 10.24, 219)])[0])
        self.assertFalse(self.check([GOOD[0], beat(2, 20.3, 219, 'NOT-ADVANCING')])[0])
        self.assertFalse(self.check([GOOD[0], 'ATM7039S-HEARTBEAT 2 up 20.30 s timer-irqs unavailable'])[0])

    def test_conflicting_repeat_fails_and_identical_repeat_is_one_beat(self):
        self.assertFalse(self.check([*GOOD, beat(2, 21.0, 230)])[0])
        ok, parsed = self.check([*GOOD, GOOD[1]], exactly=3)
        self.assertTrue(ok)
        self.assertEqual(len(parsed['beats']), 3)


if __name__ == '__main__':
    unittest.main()
