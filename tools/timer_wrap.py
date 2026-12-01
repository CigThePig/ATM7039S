#!/usr/bin/env python3
"""Wrap-safe elapsed time for a free-running N-bit up-counter (PR #12 part 1, reference algorithm).

The PR #11 diag-2 runtime subtracts 32-bit Actions T0 values; at the *nominal* 24 MHz the counter wraps every
2^32 / 24e6 = 178.96 s, so a single 32-bit difference cannot express a longer run. This module is the reference for
any future bare-metal or pre-console reuse (the Linux kernel itself owns T0 as its clocksource; userspace uses
CLOCK_MONOTONIC). It is pure arithmetic with no hardware access.

Rules:
* ``Extender`` turns successive raw samples into a monotonic 64-bit tick count. Correct only if consecutive samples
  are less than one wrap period apart (sampling requirement); a delta of exactly 0 is "no progress", which counts
  toward stopped-counter detection.
* ``interval`` is a bounded interval between two raw samples (< one wrap), distinct from total elapsed time.
* Frequencies are labelled: a nominal rate yields an *estimate*; only a measured rate yields a measurement.
"""


class CounterError(ValueError):
    pass


class Extender:
    def __init__(self, bits=32, stopped_after=3):
        if not 1 <= bits <= 64:
            raise CounterError('counter width must be 1..64 bits')
        self.bits, self.mask, self.period = bits, (1 << bits) - 1, 1 << bits
        self.stopped_after = stopped_after
        self.last = None
        self.total = 0
        self.unchanged = 0
        self.samples = 0

    def sample(self, raw):
        """Feed one raw counter value; returns the extended tick count since the first sample."""
        if not 0 <= raw <= self.mask:
            raise CounterError(f'raw value {raw:#x} does not fit in {self.bits} bits')
        self.samples += 1
        if self.last is None:
            self.last = raw
            return 0
        delta = (raw - self.last) & self.mask
        self.unchanged = self.unchanged + 1 if delta == 0 else 0
        self.total += delta
        self.last = raw
        return self.total

    @property
    def stopped(self):
        """True after ``stopped_after`` consecutive samples without progress (counter stopped or clock gated)."""
        return self.unchanged >= self.stopped_after

    def seconds(self, hz, measured=False):
        if hz <= 0:
            raise CounterError('frequency must be positive')
        return dict(seconds=self.total / hz, basis='measured frequency' if measured else 'nominal frequency (estimate)')


def interval(start, end, bits=32):
    """Ticks from ``start`` to ``end`` for an interval known to be shorter than one wrap period."""
    mask = (1 << bits) - 1
    if not (0 <= start <= mask and 0 <= end <= mask):
        raise CounterError('sample outside the counter width')
    return (end - start) & mask


def wrap_period_seconds(hz, bits=32):
    return (1 << bits) / hz


def max_sampling_gap_seconds(hz, bits=32, margin=0.5):
    """Longest safe gap between samples: a fraction (margin) of the wrap period."""
    if not 0 < margin < 1:
        raise CounterError('margin must be in (0, 1)')
    return wrap_period_seconds(hz, bits) * margin
