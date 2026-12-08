#!/usr/bin/env python3
"""Isolated execution of a test-suite image with a plan (Unicorn), using diag-2's emulator and its enforcement.

    python baremetal/suite/emulate.py --plan quick-check [--profile full] [--snapshots DIR] [--json FILE]
    python baremetal/suite/emulate.py --plan PLAN.json --press-survey   # simulated operator for input-survey

The image is the reviewed suite payload with the plan composed into its slot exactly as card.py does. Everything
diag-2's emulator enforces applies (fetches only from the image; RAM reads/writes only in owned regions, the
framebuffer and, here, the RAM regions the plan's tests declare in tests.json; device reads only at inventory
addresses; device writes only the I2C1 transfer registers in profile full; PMIC writes only the termination
sequence). The scenario is diag-2's *synthetic* one (invented values for software verification) plus idle GPIO
inputs. A simulated operator can hold the button the survey asks for, or press menu keys. None of this is a
hardware observation.
"""
import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / 'diag'))
import image as imagemod  # noqa: E402
import plan as planmod  # noqa: E402
import result_format as rf  # noqa: E402
import registry  # noqa: E402

OUT = HERE / 'out'
GPIO_DAT = {0: 0xb01b0008, 1: 0xb01b0014, 2: 0xb01b0020, 3: 0xb01b002c, 4: 0xb01b0038}
GPIO_INEN = {0: 0xb01b0004, 1: 0xb01b0010, 2: 0xb01b001c, 3: 0xb01b0028, 4: 0xb01b0034}
IDLE = 0xffffffff                     # synthetic: every input reads high at idle (active-low buttons)
# Synthetic button wiring for the simulated operator (invented, not a hardware claim).
SYNTHETIC_BUTTONS = {name: (2 + i // 16, i % 16) for i, name in enumerate(registry.BUTTONS)}


def _diag_emulate():
    import importlib.util
    spec = importlib.util.spec_from_file_location('diag2_emulate_for_suite', HERE.parent / 'diag' / 'emulate.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


emu = _diag_emulate()


def scenario():
    sc = emu.synthetic_scenario()
    sc['name'] = 'synthetic-suite'
    for bank in range(5):
        sc['mmio'][GPIO_DAT[bank]] = IDLE
        sc['mmio'][GPIO_INEN[bank]] = 0xffffffff
    sc['mmio'][0xb0020208] = 0x1                 # global timer enabled (synthetic)
    sc['mmio_counters'][0xb0020604] = (-500) & 0xffffffff   # TWD counter counts down (synthetic)
    sc['mmio'][0xb0020608] = 0x3                 # TWD enabled, auto-reload (synthetic)
    sc['mmio'][0xb0020604] = 0x80000000
    return sc


def survey_operator(sc, wiring=None, skip=()):
    """Hold exactly the button the survey screen asks for (pulls its synthetic GPIO bit low)."""
    wiring = wiring or SYNTHETIC_BUTTONS

    def make(bank):
        def value(peek):
            p = peek('survey_prompt')
            if p:
                name = registry.BUTTONS[p - 1]
                if name not in skip and wiring[name][0] == bank:
                    return IDLE & ~(1 << wiring[name][1])
            return IDLE
        return value
    sc.setdefault('mmio_func', {}).update({GPIO_DAT[b]: make(b) for b in range(5)})


def menu_operator(sc, menu, actions):
    """Press menu keys while the menu is shown: ``actions`` is a list of 'next'/'select'. Each press follows 8 idle
    key reads and lasts 24 key reads (about 12 polls, above the 3-poll debounce); an action is consumed when its
    press starts, so a test started by SELECT does not see the key again when the menu returns."""
    keys = {'next': planmod._key(menu['next'], 'next'), 'select': planmod._key(menu['select'], 'select')}
    state = dict(todo=list(actions), reads=0, cur=None)

    def make(bank):
        def value(peek):
            if peek('suite_state') != 1:
                state['reads'], state['cur'] = 0, None
                return IDLE
            state['reads'] += 1
            r = state['reads']
            if r == 16 and state['todo']:
                state['cur'] = state['todo'].pop(0)
            if r >= 40:
                state['reads'], state['cur'] = 0, None
            if state['cur'] and keys[state['cur']][0] == bank:
                return IDLE & ~(1 << keys[state['cur']][1])
            return IDLE
        return value
    sc.setdefault('mmio_func', {}).update({GPIO_DAT[b]: make(b) for b in range(5)})
    return state


def composed_payload(plan, profile, out=OUT):
    reviewed = (out / f'suite-{profile}.uimg').read_bytes()
    image, normalized = imagemod.compose(reviewed, plan, profile)
    return image[64:], normalized


def run(plan, profile='full', sc=None, out=OUT, snapshots=None, timeout_us=emu.TIMEOUT_US):
    payload, normalized = composed_payload(plan, profile, out)
    sc = sc or scenario()
    regions = set()
    by_id = registry.by_id()
    for e in normalized['entries']:
        for a, n in by_id[e['test']]['ram_writes'] + by_id[e['test']]['ram_reads']:
            if e['test'] == 'dram-retention':
                n = min(n, 16 + 4 * e['params']['words'])
            regions.add((a, n))
    result, capture, _, snaps = emu.run(profile, sc, out=out, snapshots=snapshots, timeout_us=timeout_us,
                                        elf=out / f'suite-{profile}.elf', payload=payload,
                                        extra_ram=sorted(regions))
    parsed = None
    if capture and rf.is_suite(capture):
        parsed = rf.parse(capture)
    return result, capture, parsed, snaps


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--plan', required=True, help='committed plan name or a plan JSON file')
    p.add_argument('--profile', choices=('full', 'readonly'), default='full')
    p.add_argument('--press-survey', action='store_true', help='simulated operator holds each prompted button')
    p.add_argument('--snapshots', type=Path)
    p.add_argument('--capture-out', type=Path)
    p.add_argument('--json', type=Path)
    a = p.parse_args(argv)
    plan, _ = planmod.load(a.plan)
    sc = scenario()
    if a.press_survey:
        survey_operator(sc)
    res, capture, parsed, snaps = run(plan, a.profile, sc, snapshots=[] if a.snapshots else None)
    if a.snapshots:
        a.snapshots.mkdir(parents=True, exist_ok=True)
        for i, h, fb in snaps:
            (a.snapshots / f'screen-{i:03d}.png').write_bytes(emu.png(fb))
    if a.capture_out:
        a.capture_out.write_bytes(capture)
    if a.json:
        a.json.write_text(json.dumps(dict(emulation=res, result=rf.to_json(parsed) if parsed else None), indent=1,
                                     default=lambda x: hex(x) if isinstance(x, int) else str(x)) + '\n')
    print(json.dumps({k: v for k, v in res.items() if k not in ('pmic_log', 'i2c_transfers', 'i2c_writes',
                                                                  'mmio_read_addresses')}, indent=1, default=str))
    if parsed:
        print(rf.summary(parsed))
    ok = not res['violations'] and res['error'] is None and res['outcome'] in ('power-off', 'halted') and parsed
    print('PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
