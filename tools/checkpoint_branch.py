"""Process-isolated branching from a replayed, verified live checkpoint (POSIX ``fork``).

Why not a snapshot: Unicorn's context save/restore covers CPU registers only. A
runtime checkpoint also holds sparse DRAM, MMIO backing, mappings, Python
peripheral models (I2C/PMIC, SD host and card, DMA, power gate, GPIO), pending
DMA and allocation observations, observer state, hook registrations and the
open backing image. Restoring all of that piecewise would need its own proof of
completeness (``runtime_state_inventory`` lists what the emulator cannot even
expose: TLB, caches, predictor, exclusive monitor).

``fork`` copies the whole process: every one of those objects, byte for byte,
copy-on-write. A child continues the inherited machine; the parent is not
touched and stays at the checkpoint for the next branch. Nothing is omitted,
so no completeness argument about a snapshot format is needed; what must be
shown is only that a branch behaves like a fresh replay followed by the same
continuation, which ``tests/test_uboot_relocation.py`` checks against committed
checkpoint identities.

Rules: the parent must be sealed at the checkpoint and must verify against its
record before every fork (``branch`` does this) and is verified again after the
child exits. Children return JSON-serializable results through a pipe; live
objects never cross back. A child that crashes or is killed returns an error
record; the parent is unaffected. Not available where ``fork`` is not (Windows):
use a fresh replay there.
"""
import json
import os
import traceback


def available():
    return hasattr(os, 'fork')


def branch(runtime, record, function, *args):
    """Run ``function(runtime, record, *args)`` in a forked child; return (result, child_status).

    Before the fork the live machine must equal ``record``; after the child exits it must still equal it."""
    if not available():
        raise RuntimeError('process branching needs POSIX fork')
    runtime.verify_live_state(record)
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:                                    # child: never returns into the caller's frames
        os.close(read)
        try:
            payload = dict(ok=True, result=function(runtime, record, *args))
        except BaseException as error:
            payload = dict(ok=False, error=f'{type(error).__name__}: {error}',
                           traceback=traceback.format_exc()[-4000:])
        try:
            data = json.dumps(payload, default=str).encode()
        except (TypeError, ValueError) as error:
            data = json.dumps(dict(ok=False, error=f'unserializable result: {error}')).encode()
        with os.fdopen(write, 'wb') as out:
            out.write(data)
        os._exit(0)
    os.close(write)
    with os.fdopen(read, 'rb') as stream:
        data = stream.read()
    _, status = os.waitpid(pid, 0)
    runtime.verify_live_state(record)
    if not data:
        return dict(ok=False, error=f'child exited without a result (status {status})'), status
    return json.loads(data), status
