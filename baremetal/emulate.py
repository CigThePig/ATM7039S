#!/usr/bin/env python3
"""Isolated A32 execution of the payload (Unicorn), with every memory access accounted for.

Only two regions are mapped: the payload's own bytes at 0x8000 (executable, its page) and the exact framebuffer
[0x0fc00000, 0x0fd2c000) (read/write). Any other access faults and is reported. Every fetch, read and write is
hooked: fetches must stay inside the payload, reads must not occur at all, writes must be aligned 4-byte stores
inside the framebuffer. The CPU starts in the observed handoff state (SVC, IRQ/FIQ/A masked, r0 = 0, r1 = 0,
r2 = 0x03800000; MMU/caches are not modelled by Unicorn and the payload does not touch them).

Execution stops when the terminal branch-to-self has executed twice in a row (a proven tight loop), or at the
instruction budget. This shows what the instructions do; it says nothing about the physical display engine.

    python baremetal/emulate.py [baremetal/out/fb_diag.bin]
"""
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pattern  # noqa: E402

LOAD = 0x8000
HANDOFF = dict(r0=0, r1=0, r2=0x03800000, cpsr=0x1D3)   # SVC, A/I/F masked, A32 (uboot-linux-handoff.json)
BUDGET = 10_000_000


def run(payload, budget=BUDGET):
    from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ,
                         UC_HOOK_MEM_WRITE, UC_HOOK_MEM_INVALID, UC_PROT_READ, UC_PROT_EXEC, UC_PROT_WRITE)
    from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_CPSR, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(LOAD, 0x1000, UC_PROT_READ | UC_PROT_EXEC)
    uc.mem_write(LOAD, payload)
    uc.mem_map(pattern.FB_BASE, pattern.FB_END - pattern.FB_BASE, UC_PROT_READ | UC_PROT_WRITE)
    sentinel = b'\xa5' * (pattern.FB_END - pattern.FB_BASE)   # not a pattern colour: unwritten pixels show up
    uc.mem_write(pattern.FB_BASE, sentinel)
    uc.reg_write(UC_ARM_REG_CPSR, HANDOFF['cpsr'])
    for reg, name in ((UC_ARM_REG_R0, 'r0'), (UC_ARM_REG_R1, 'r1'), (UC_ARM_REG_R2, 'r2')):
        uc.reg_write(reg, HANDOFF[name])

    end = LOAD + len(payload)
    st = dict(instructions=0, fetch_outside=[], reads=[], bad_writes=[], writes=0, first_write=None, last_write=None,
              written=bytearray((pattern.FB_END - pattern.FB_BASE) // 4), previous_pc=None, terminal_pc=None,
              invalid=[])

    def on_code(uc, address, size, _):
        st['instructions'] += 1
        if not (LOAD <= address and address + size <= end) or size != 4:
            st['fetch_outside'].append(address)
            uc.emu_stop()
        if address == st['previous_pc']:
            st['terminal_pc'] = address          # a branch-to-self executed twice: the terminal loop
            uc.emu_stop()
        st['previous_pc'] = address

    def on_read(uc, access, address, size, value, _):
        st['reads'].append([address, size])

    def on_write(uc, access, address, size, value, _):
        st['writes'] += 1
        ok = size == 4 and address % 4 == 0 and pattern.FB_BASE <= address and address + 4 <= pattern.FB_END
        if not ok:
            st['bad_writes'].append([address, size])
            return
        index = (address - pattern.FB_BASE) // 4
        st['written'][index] = min(255, st['written'][index] + 1)
        st['first_write'] = address if st['first_write'] is None else st['first_write']
        st['last_write'] = address

    def on_invalid(uc, access, address, size, value, _):
        st['invalid'].append([access, address, size])
        return False

    uc.hook_add(UC_HOOK_CODE, on_code)
    uc.hook_add(UC_HOOK_MEM_READ, on_read)
    uc.hook_add(UC_HOOK_MEM_WRITE, on_write)
    uc.hook_add(UC_HOOK_MEM_INVALID, on_invalid)
    error = None
    try:
        uc.emu_start(LOAD, 0xFFFFFFFF, count=budget)
    except UcError as e:
        error = str(e)
    fb = bytes(uc.mem_read(pattern.FB_BASE, pattern.FB_END - pattern.FB_BASE))
    counts = st['written']
    cpsr = uc.reg_read(UC_ARM_REG_CPSR)
    return dict(
        error=error, instructions=st['instructions'], terminal_pc=st['terminal_pc'],
        final_pc=uc.reg_read(UC_ARM_REG_PC), final_cpsr=cpsr, fetch_outside=st['fetch_outside'],
        data_reads=st['reads'], bad_writes=st['bad_writes'], invalid_accesses=st['invalid'], writes=st['writes'],
        first_write=st['first_write'], last_write=st['last_write'],
        pixels_written_once=sum(1 for c in counts if c == 1), pixels_unwritten=sum(1 for c in counts if c == 0),
        pixels_rewritten=sum(1 for c in counts if c > 1), framebuffer_sha256=hashlib.sha256(fb).hexdigest(),
        framebuffer=fb)


def summary(result):
    expected = pattern.framebuffer_bytes()
    out = {k: v for k, v in result.items() if k != 'framebuffer'}
    out['matches_expected_pattern'] = result['framebuffer'] == expected
    out['expected_framebuffer_sha256'] = hashlib.sha256(expected).hexdigest()
    for k in ('terminal_pc', 'final_pc', 'final_cpsr', 'first_write', 'last_write'):
        if isinstance(out.get(k), int):
            out[k] = f'{out[k]:#x}'
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    path = Path(argv[0]) if argv else HERE / 'out' / 'fb_diag.bin'
    s = summary(run(path.read_bytes()))
    print(json.dumps(s, indent=1))
    ok = (s['error'] is None and s['terminal_pc'] and not s['fetch_outside'] and not s['data_reads'] and
          not s['bad_writes'] and not s['invalid_accesses'] and s['matches_expected_pattern'] and
          s['pixels_written_once'] == pattern.WIDTH * pattern.HEIGHT)
    print('PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
