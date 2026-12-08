# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Operator activity for long offline runs: stage, elapsed time and periodic heartbeat on stderr.

The total work of a firmware replay is not known in advance, so no percentage or ETA is shown. Timing goes to
stderr only and never into evidence JSON."""
from contextlib import contextmanager
import sys
import threading
import time


@contextmanager
def activity(stage, interval=10.0, stream=None, detail=None):
    """Print `stage`, then a heartbeat with elapsed seconds every `interval`, then a clear end state.

    `detail` is an optional zero-argument callable whose short text is added to each heartbeat (for example a
    count of observed events)."""
    out = stream or sys.stderr
    start = time.monotonic()
    done = threading.Event()

    def say(text):
        print(text, file=out, flush=True)

    def beat():
        while not done.wait(interval):
            try:
                extra = f'; {detail()}' if detail else ''
            except RuntimeError:  # the observed collection changed while it was being read; skip the detail
                extra = ''
            say(f'  ... still running: {stage} ({time.monotonic() - start:.0f}s elapsed{extra})')

    say(f'{stage} ...')
    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    try:
        yield
    except BaseException:
        done.set()
        thread.join()
        say(f'FAILED: {stage} after {time.monotonic() - start:.0f}s')
        raise
    done.set()
    thread.join()
    say(f'DONE: {stage} in {time.monotonic() - start:.0f}s')
