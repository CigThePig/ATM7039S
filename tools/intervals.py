"""Half-open interval validation shared by the relocation reference and runtime observer.

Every interval is ``[start, end)`` over host (unbounded) integers. Firmware
arithmetic that wraps modulo 2**32 is computed by the caller with ``wrap32``;
these helpers never wrap silently, so a 32-bit wraparound is visible as an
interval that leaves ``[0, 2**32)`` instead of turning into an unrelated
Python index.

Semantics, stated once:

* ``inside(lo, hi, address)``: the single address lies in ``[lo, hi)``.
* ``covers(lo, hi, start, size)``: the whole access ``[start, start + size)``
  lies in ``[lo, hi)``. ``size`` must be non-negative. A zero-length access
  is covered when ``lo <= start <= hi`` (it touches no byte; it may sit on the
  exclusive end, like an empty slice).
* An interval whose end precedes its start is *reversed* and is rejected by
  ``check_interval`` rather than being treated as empty.
"""

U32 = 1 << 32


class IntervalError(ValueError):
    """An interval or access is malformed or leaves the region it must stay in."""


def wrap32(value):
    return value % U32


def inside(lo, hi, address):
    return lo <= address < hi


def covers(lo, hi, start, size):
    if size < 0:
        raise IntervalError(f'negative access size {size}')
    return lo <= start and start + size <= hi


def overlaps(a_lo, a_hi, b_lo, b_hi):
    """Non-empty intersection of two half-open intervals (an empty interval overlaps nothing, even inside another)."""
    return a_lo < a_hi and b_lo < b_hi and a_lo < b_hi and b_lo < a_hi


def wraps32(start, size):
    """The byte interval [start, start + size) crosses the top of the 32-bit address space."""
    return start + size > U32


def check_interval(lo, hi, *, what='interval', space=U32):
    """Reject reversed intervals and intervals outside ``[0, space)``; empty intervals are allowed."""
    if hi < lo:
        raise IntervalError(f'{what} [{lo:#x}, {hi:#x}) is reversed')
    if lo < 0 or hi > space:
        raise IntervalError(f'{what} [{lo:#x}, {hi:#x}) leaves [0, {space:#x})')
    return lo, hi


def require_covers(lo, hi, start, size, what='access'):
    if not covers(lo, hi, start, size):
        raise IntervalError(f'{what} [{start:#x}, {start + size:#x}) is not inside [{lo:#x}, {hi:#x})')


def classify_access(lo, hi, start, size):
    """Name how an access relates to one region (for evidence, never for control flow alone)."""
    if size < 0:
        return 'invalid-negative-size'
    end = start + size
    if size == 0:
        return 'empty-inside' if lo <= start <= hi else 'empty-outside'
    if lo <= start and end <= hi:
        return 'inside'
    if end <= lo:
        return 'entirely-below'
    if start >= hi:
        return 'entirely-above'
    if start < lo and end > hi:
        return 'spans-both-boundaries'
    return 'crosses-lower-boundary' if start < lo else 'crosses-upper-boundary'


def split(start, end, boundaries):
    """Split [start, end) at sorted boundary addresses, returning the pieces in order."""
    out, cursor = [], start
    for b in boundaries:
        if cursor < b < end:
            out.append((cursor, b))
            cursor = b
    out.append((cursor, end))
    return out
