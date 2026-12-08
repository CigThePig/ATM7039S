#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Execute the original Koriki gamepad poll against competing board hypotheses.

The pinned Koriki v1.0 ``gpio_keys_polled.ko`` poll routine runs in Unicorn as
linked ARM instructions. Its only interfaces, ``__gpio_get_value`` and
``input_event``, are answered by a pin-level scenario and recorded. The
candidate is the PR #12 L0 gamepad behaviour: 17 primary GPIOs, active low, no
layout selection (the PR #12 linked-callback fixtures already establish that
the candidate driver reads exactly these DAT bits). Both run on the same
scenarios. Scenarios are generated from pre-test facts: the 22-row release
table (wiring alternatives) and generic idle levels of an unwired pad. The
physical December 6 result is evaluated afterwards, never fed into a model.

    python gamepad_layouts.py --module gpio_keys_polled.ko [--out FILE]
    python gamepad_layouts.py --image koriki-v1.0.img [--out FILE]

The module is read from the verified release image when ``--image`` is given.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import random
import struct
import sys

from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, Uc
from unicorn.arm_const import (UC_ARM_REG_CPSR, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0,
                               UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP)

import predictive

HERE = Path(__file__).resolve().parent
SPEC = json.loads((HERE / "gamepad-v1.json").read_text())
MODULE = "/lib/modules/3.10.37/kernel/drivers/input/keyboard/gpio_keys_polled.ko"
TEXT, DATA, BSS, STUBS, HEAP, STACK, END = (0x10000, 0x20000, 0x30000, 0x40000, 0x50000,
                                             0x60000, 0x7f000)
R_ARM_ABS32, R_ARM_CALL, R_ARM_JUMP24, R_ARM_MOVW, R_ARM_MOVT = 2, 28, 29, 43, 44
SHARED = ("start", "select", "menu", "volume-up", "volume-down")
PRIMARY_ROWS = list(range(17))
TICKS_PER_PRESS, IDLE_TICKS = 4, 6


class KorikiPoll:
    """The linked poll routine of the pinned module, with recorded interfaces."""

    def __init__(self, module_bytes):
        if hashlib.sha256(module_bytes).hexdigest() != SPEC["module_sha256"]:
            raise ValueError("module digest differs from gamepad-v1.json")
        elf = ELFFile(io.BytesIO(module_bytes))
        self.symbols = list(elf.get_section_by_name(".symtab").iter_symbols())
        bases = {".text": TEXT, ".bss": BSS, ".data": DATA}
        text = bytearray(elf.get_section_by_name(".text").data())
        stubs = {}
        for rel in elf.get_section_by_name(".rel.text").iter_relocations():
            sym = self.symbols[rel["r_info_sym"]]
            offset, kind = rel["r_offset"], rel["r_info_type"]
            insn = struct.unpack_from("<I", text, offset)[0]
            if sym["st_shndx"] == "SHN_UNDEF":
                target = stubs.setdefault(sym.name, STUBS + 4 * len(stubs))
            else:
                section = elf.get_section(sym["st_shndx"]).name
                # Probe-only strings and helpers are never reached by the poll routine.
                target = bases.get(section, STUBS + 0xf00) + sym["st_value"]
            if kind == R_ARM_ABS32:
                insn = (insn + target) & 0xffffffff
            elif kind in (R_ARM_CALL, R_ARM_JUMP24):
                delta = (target - (TEXT + offset) - 8) >> 2
                insn = (insn & 0xff000000) | (delta & 0x00ffffff)
            elif kind in (R_ARM_MOVW, R_ARM_MOVT):
                addend = ((insn >> 4) & 0xf000) | (insn & 0xfff)
                value = target + addend
                value = value & 0xffff if kind == R_ARM_MOVW else value >> 16
                insn = (insn & 0xfff0f000) | ((value & 0xf000) << 4) | (value & 0xfff)
            else:
                raise ValueError(f"unsupported relocation {kind}")
            struct.pack_into("<I", text, offset, insn)
        self.text, self.stubs = bytes(text), {v: k for k, v in stubs.items()}
        self.poll = next(s["st_value"] for s in self.symbols if s.name == "gpio_keys_polled_poll")
        self.bss = {s.name: BSS + s["st_value"] for s in self.symbols
                    if s.name in ("bad_button_mask", "switched")}
        data = elf.get_section_by_name(".data").data()
        table = next(s for s in self.symbols if s.name == "keypad_scancodes")
        self.table = list(struct.iter_unpack("<III", data[table["st_value"]:table["st_value"] + 264]))

    def run(self, level, ticks):
        """Call the poll routine ``ticks`` times. ``level(gpio, tick)`` returns 0 or 1."""
        cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        for base in (TEXT, DATA, BSS, STUBS, HEAP, STACK):
            cpu.mem_map(base, 0x10000)
        cpu.mem_write(TEXT, self.text)
        buttons = HEAP + 0x100
        for row, (gpio, code, flag) in enumerate(self.table):
            # Layout built by probe (.text+0x4e0..0x51c): code, gpio, active_low, 0, 1, 0.
            cpu.mem_write(buttons + 0x28 * row, struct.pack("<6I", code, gpio, flag & 1, 0, 1, 0))
        pdata, bdev, polled, inputdev = HEAP, HEAP + 0x40, HEAP + 0x80, HEAP + 0x1000
        cpu.mem_write(pdata, struct.pack("<3I", buttons, len(self.table), 20))
        cpu.mem_write(bdev, struct.pack("<4I", 0, 0, pdata, 0))
        cpu.mem_write(polled, struct.pack("<8I", bdev, 0, 0, 0, 0, 0, 0, inputdev))
        events, clock = [], {"tick": 0, "samples": 0}

        def stub(uc, address, size, user):
            name = self.stubs[address]
            if name == "__gpio_get_value":
                gpio = uc.reg_read(UC_ARM_REG_R0)
                uc.reg_write(UC_ARM_REG_R0, level(gpio, clock["tick"]) & 1)
                clock["samples"] += 1
            elif name == "input_event":
                kind, code, value = (uc.reg_read(r) for r in (UC_ARM_REG_R1, UC_ARM_REG_R2,
                                                              UC_ARM_REG_R3))
                if kind:
                    events.append((clock["tick"], code, value))
            else:
                raise RuntimeError(f"unexpected call to {name}")
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

        cpu.hook_add(UC_HOOK_CODE, stub, begin=STUBS, end=STUBS + 0xfff)
        for tick in range(ticks):
            clock["tick"] = tick
            cpu.reg_write(UC_ARM_REG_CPSR, 0x13)
            cpu.reg_write(UC_ARM_REG_SP, STACK + 0xf000)
            cpu.reg_write(UC_ARM_REG_LR, END)
            cpu.reg_write(UC_ARM_REG_R0, polled)
            cpu.emu_start(TEXT + self.poll, END, count=20000)
            if cpu.reg_read(UC_ARM_REG_PC) != END:
                raise RuntimeError("poll did not return")
        state = {name: struct.unpack("<I", cpu.mem_read(addr, 4))[0] for name, addr in self.bss.items()}
        return events, state, clock["samples"]


def rows_by_control():
    rows = {}
    for row in SPEC["rows"]:
        rows.setdefault(row["control"], []).append(row)
    return rows


def scenario(wiring, idle, environment="same", seed=7, boot_hold=False):
    """Pin-level model. wiring: which row each shared control is soldered to."""
    rows = rows_by_control()
    physical = {}
    for control, options in rows.items():
        chosen = options[1] if wiring == "alternate" and control in SHARED else options[0]
        physical[control] = chosen["gpio"]
    unwired = {r["gpio"] for r in SPEC["rows"]} - set(physical.values())
    order = [SPEC["rows"][i]["control"] for i in PRIMARY_ROWS]
    noise = random.Random(seed)
    noisy = {(g, t): noise.randint(0, 1) for g in unwired for t in range(400)}

    def pressed_at(tick):
        start = IDLE_TICKS
        index, phase = divmod(tick - start, 2 * TICKS_PER_PRESS)
        if tick < start or index >= len(order) or phase >= TICKS_PER_PRESS:
            return None
        return order[index]

    def level(gpio, tick):
        if environment == "a-bank-stuck-low" and gpio in (14, 15, 16, 19, 20):
            return 0
        if boot_hold and tick < IDLE_TICKS and gpio in (physical["menu"], physical["volume-up"],
                                                         physical["volume-down"]):
            return 0
        if gpio in unwired:
            return {"low": 0, "high": 1}.get(idle, noisy.get((gpio, tick), 1))
        control = pressed_at(tick)
        return 0 if control and physical[control] == gpio else 1

    ticks = IDLE_TICKS + 2 * TICKS_PER_PRESS * len(order) + IDLE_TICKS
    return level, ticks, physical


def press_window(control):
    index = [SPEC["rows"][i]["control"] for i in PRIMARY_ROWS].index(control)
    start = IDLE_TICKS + 2 * TICKS_PER_PRESS * index
    return start, start + TICKS_PER_PRESS


def classify(events, controls, codes):
    """Operator-visible result per control, from the key state in and around its press window."""
    result = {}
    for control in controls:
        timeline, value = {}, 0
        changes = {}
        for tick, code, v in events:
            if code == codes[control]:
                changes.setdefault(tick, []).append(v)
        horizon = IDLE_TICKS + 2 * TICKS_PER_PRESS * (len(PRIMARY_ROWS) + 1)
        for tick in range(horizon):
            for v in changes.get(tick, []):
                value = v
            timeline[tick] = value
        start, end = press_window(control)
        inside = any(timeline[t] for t in range(start, end))
        before, after = timeline[start - 1], timeline[end + 1]
        if inside and not before and not after:
            result[control] = "responsive"
        elif before and after:
            result[control] = "stuck-asserted"
        else:
            result[control] = "never-asserted"
    return result


def candidate_events(level, ticks):
    """PR #12 L0 behaviour: gpio-keys-polled on the 17 primary rows, active low."""
    events, state = [], {}
    for tick in range(ticks):
        for row in PRIMARY_ROWS:
            r = SPEC["rows"][row]
            asserted = int(level(r["gpio"], tick) == 0)
            if state.get(row, 0) != asserted or (tick == 0 and asserted):
                events.append((tick, r["code"], asserted))
            state[row] = asserted
    return events


def selecting_events(level, ticks, quantifier=all, trigger=0, order=("a", "c")):
    """Independent re-implementation of the Koriki rule, as a next-candidate design.

    Request all 22 rows input-only. Until decided, if Menu/Vol+/Vol- on the A group
    all read asserted, drop the A group; else if they all read asserted on the C group,
    drop the C group. Written from the disassembly notes, not from the emulator output.
    """
    rows = SPEC["rows"]
    group_a = {r["row"] for r in rows if r["gpio"] in (14, 15, 16, 19, 20)}
    group_c = {r["row"] for r in rows if r["gpio"] in (84, 85, 71, 72, 73)}
    trigger_a, trigger_c = (16, 20, 19), (71, 72, 73)
    dropped, decided, state, events = set(), False, {}, []
    for tick in range(ticks):
        asserted = {r["row"]: int(level(r["gpio"], tick) == 0) for r in rows}
        live = {}
        for r in rows:
            if r["row"] in dropped:
                continue
            live[r["code"]] = live.get(r["code"], 0) | asserted[r["row"]]
        for code, value in live.items():
            if state.get(code, 0) != value:
                events.append((tick, code, value))
                state[code] = value
        if not decided:
            for name in order:
                pins, group = (trigger_a, group_a) if name == "a" else (trigger_c, group_c)
                if quantifier(level(g, tick) == trigger for g in pins):
                    dropped, decided = group, True
                    break
            if decided:
                for code in (315, 314, 316, 317, 318):
                    if state.get(code):
                        events.append((tick, code, 0))
                        state[code] = 0
    return events


MUTANTS = {
    "any-of-three": dict(quantifier=any),
    "trigger-on-high": dict(trigger=1),
    "C-group-first": dict(order=("c", "a")),
    "never-decide": dict(order=()),
}


def exhaustive_decision(poll):
    """All 2^10 levels of the ten shared pads for one poll: ARM decision vs re-implementation."""
    shared = [14, 15, 16, 19, 20, 85, 84, 71, 72, 73]
    group_a = [r["row"] for r in SPEC["rows"] if r["gpio"] in shared[:5]]
    group_c = [r["row"] for r in SPEC["rows"] if r["gpio"] in shared[5:]]
    mismatches = 0
    for bits in range(1 << len(shared)):
        levels = {g: bits >> i & 1 for i, g in enumerate(shared)}
        _, state, _ = poll.run(lambda gpio, tick: levels.get(gpio, 1), 1)
        arm = set(_mask_rows(poll, state["bad_button_mask"]))
        if all(levels[g] == 0 for g in (16, 20, 19)):
            expected = set(group_a)
        elif all(levels[g] == 0 for g in (71, 72, 73)):
            expected = set(group_c)
        else:
            expected = set()
        mismatches += arm != expected
    return {"states": 1 << len(shared), "mismatches": mismatches}


def summarize(per_control):
    counts = {}
    for value in per_control.values():
        counts[value] = counts.get(value, 0) + 1
    failed = sorted(c for c, v in per_control.items() if v != "responsive")
    return {"counts": counts, "failed": failed}


def run_case(poll):
    codes = {SPEC["rows"][i]["control"]: SPEC["rows"][i]["code"] for i in PRIMARY_ROWS}
    controls = list(codes)
    case = predictive.Case("gamepad-layout")
    table = []
    # (wiring, idle level of unwired pads, A-pad environment under L0, under Koriki, stage)
    variants = [
        ("primary", "high", "same", "same", "pre-test"),
        ("primary", "low", "same", "same", "pre-test"),
        ("primary", "noisy", "same", "same", "pre-test"),
        ("alternate", "high", "same", "same", "pre-test"),
        ("alternate", "low", "same", "same", "pre-test"),
        ("alternate", "noisy", "same", "same", "pre-test"),
        # Generic bias fault (for example a missing pull-up) present in every environment.
        ("primary", "high", "a-bank-stuck-low", "a-bank-stuck-low", "pre-test"),
        # Added after model mutation testing: both trigger groups asserted at once.
        ("alternate", "low", "same", "same", "pre-test", True),
        # Written after the result: only the L0 inherited state holds the five A pads low.
        ("primary", "high", "a-bank-stuck-low", "same", "post-observation"),
    ]
    for wiring, idle, env_l0, env_koriki, stage, *hold in variants:
        hold = bool(hold and hold[0])
        hid = f"{wiring}-wired/unwired-{idle}"
        if hold:
            hid += "/menu-volume-held-at-power-on"
        if env_l0 != "same":
            hid += "/A-pads-stuck-low-" + ("everywhere" if env_koriki != "same" else "L0-only")
        basis = ["gamepad-v1.json rows 0-21", "Koriki poll .text+0x580..0xad0 executed"]
        l0_level, ticks, _ = scenario(wiring, idle, env_l0, boot_hold=hold)
        koriki_level, _, _ = scenario(wiring, idle, env_koriki, boot_hold=hold)
        original_events, state, samples = poll.run(koriki_level, ticks)
        original = classify(original_events, controls, codes)
        candidate = classify(candidate_events(l0_level, ticks), controls, codes)
        selecting = classify(selecting_events(l0_level, ticks), controls, codes)
        reimplementation = classify(selecting_events(koriki_level, ticks), controls, codes)
        mutants = {name: classify(selecting_events(koriki_level, ticks, **kw), controls, codes) == original
                   for name, kw in MUTANTS.items()}
        cand, orig = summarize(candidate), summarize(original)
        observable = {"responsive": cand["counts"].get("responsive", 0),
                      "stuck_asserted": sorted(c for c, v in candidate.items() if v == "stuck-asserted"),
                      "koriki_all_17_work": not orig["failed"]}
        start_tick = IDLE_TICKS + 2 * TICKS_PER_PRESS * PRIMARY_ROWS.index(8)
        case.add(predictive.Hypothesis(hid, f"{wiring} wiring, unwired pads {idle}, A pads {env_l0} "
                                       f"under L0 and {env_koriki} under Koriki", stage, basis),
                 candidate=not cand["failed"], original=not orig["failed"], fixture=False,
                 next_candidate=not summarize(selecting)["failed"],
                 observable=observable,
                 koriki_debugfs_idle={str(g): koriki_level(g, 0) for g in sorted(_gpios())},
                 c21_follows_start=koriki_level(85, start_tick) == 0 and koriki_level(85, 0) == 1)
        table.append({"hypothesis": hid, "stage": stage, "candidate": cand, "original_koriki": orig,
                      "next_candidate_selecting": summarize(selecting),
                      "reimplementation_agrees_with_arm": reimplementation == original,
                      "mutant_agrees_with_arm": mutants,
                      "koriki_bad_button_mask": hex(state["bad_button_mask"]),
                      "koriki_suppressed_rows": _mask_rows(poll, state["bad_button_mask"]),
                      "koriki_switched": state["switched"], "gpio_samples": samples})
    return case, table


def _gpios():
    return {r["gpio"] for r in SPEC["rows"]}


def _mask_rows(poll, mask):
    return [row for row in range(len(poll.table)) if mask >> row & 1]


def read_module(image):
    from dissect.extfs import ExtFS
    tools = str(Path(__file__).resolve().parents[2] / "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    from image_inventory import Window
    with image.open("rb") as source:
        ext = ExtFS(Window(source, 24276992, 2411724800))
        with ext.get(MODULE).open() as stream:
            return stream.read()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--module", type=Path)
    source.add_argument("--image", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    data = args.module.read_bytes() if args.module else read_module(args.image)
    poll = KorikiPoll(data)
    case, table = run_case(poll)
    # December 6 photograph: 12 responsive, five held with 0/0. "koriki_all_17_work" assumes the
    # owner's normal Koriki use includes Start, Select, Menu and volume; it is checked separately.
    observed = sorted(SHARED)
    observation = {"responsive": 12, "stuck_asserted": observed, "koriki_all_17_work": True}
    discriminators = {
        "idle GPIO A/C DAT words under Koriki (two 32-bit reads, SR-030 review)":
            ("read-only-session", "koriki_debugfs_idle"),
        "GPIO C DAT bit 21 while Start is held under Koriki (SR-030 review)":
            ("read-only-session", "c21_follows_start"),
        "candidate trial outcome": ("new-physical-trial", "observable"),
    }
    summary = case.summary(observation)
    summary["without_koriki_assumption"] = case.consistent(
        {"responsive": 12, "stuck_asserted": observed})
    consistent = [r["hypothesis"] for r in summary["after_observation"]["consistent"]]
    pre = [h for h, x in case.hypotheses.items() if x.stage == "pre-test"]
    killed = {name: any(not row["mutant_agrees_with_arm"][name] for row in table) for name in MUTANTS}
    report = {
        "kind": "original-ARM-poll-executed / candidate-behaviour-model / synthetic pin levels",
        "module_sha256": SPEC["module_sha256"],
        "koriki_selection_rule": (
            "Each poll before the decision: if A16, A20 and A19 (Menu, Vol+, Vol-) all read 0, "
            "suppress rows 8,9,14,15,16 (A group); else if C7, C8 and C9 all read 0, suppress rows "
            "17-21 (alternate group); else decide nothing and keep both groups live. On decision, "
            "emit release events for codes 315,314,316,317,318 and latch 'switched'."),
        "scenarios": table,
        "exhaustive_first_poll_decision": exhaustive_decision(poll),
        "model_mutation": {"killed_by_scenarios": killed,
                           "reimplementation_agrees_everywhere":
                               all(row["reimplementation_agrees_with_arm"] for row in table)},
        "summary": summary,
        "pre_test_discriminators": case.discriminators(discriminators, pre),
        "post_test_discriminators": case.discriminators(discriminators, consistent),
    }
    print(predictive.write_json(args.out, report))


if __name__ == "__main__":
    main()
