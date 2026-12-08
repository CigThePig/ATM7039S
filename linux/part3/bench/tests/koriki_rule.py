#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Cross-check the bench's ARM Koriki rule against the pinned selecting_events model.

Builds tests/koriki_fixture.c (which includes the bench init.c unchanged) for ARM,
runs it under qemu-arm and feeds it the same pin levels as the pinned model:

  * all 1024 levels of the ten shared pads for one poll, then a release poll
  * the recorded wiring scenarios (primary/alternate wiring, unwired pads high, low
    or noisy, A pads stuck low, Menu/volume held at power-on)

Every frame's 17 effective control states must equal the model's key state.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "input"))
from build import build_init, require  # noqa: E402

SHARED_PADS = (14, 15, 16, 19, 20, 85, 84, 71, 72, 73)
CHOICES = ("undecided", "drop-A", "drop-C")


def expected_states(model, level, ticks):
    """Per tick, the 17 primary controls' key state after selecting_events."""
    rows = model.SPEC["rows"]
    codes = [rows[i]["code"] for i in range(17)]
    by_tick = {}
    for tick, code, value in model.selecting_events(level, ticks):
        by_tick.setdefault(tick, []).append((code, value))
    state, frames = {}, []
    for tick in range(ticks):
        for code, value in by_tick.get(tick, []):
            state[code] = value
        frames.append("".join(str(state.get(code, 0)) for code in codes))
    return frames


def frames_for(model, level, ticks):
    gpios = [row["gpio"] for row in model.SPEC["rows"]]
    return ["".join(str(level(g, tick) & 1) for g in gpios) for tick in range(ticks)]


def cases(model):
    for bits in range(1 << len(SHARED_PADS)):
        levels = {g: bits >> i & 1 for i, g in enumerate(SHARED_PADS)}
        a = all(levels[g] == 0 for g in (16, 20, 19))
        c = all(levels[g] == 0 for g in (71, 72, 73))
        decision = "drop-A" if a else "drop-C" if c else "undecided"
        yield (f"first-poll {bits:010b}", lambda g, t, levels=levels: levels.get(g, 1) if t < 2 else 1,
               3, decision)
    variants = [("primary", "high", "same", False), ("primary", "low", "same", False),
                ("primary", "noisy", "same", False), ("alternate", "high", "same", False),
                ("alternate", "low", "same", False), ("alternate", "noisy", "same", False),
                ("primary", "high", "a-bank-stuck-low", False), ("alternate", "low", "same", True)]
    for wiring, idle, environment, hold in variants:
        level, ticks, _ = model.scenario(wiring, idle, environment, boot_hold=hold)
        yield f"{wiring}/{idle}/{environment}{'/held-at-power-on' if hold else ''}", level, ticks, None


def run(args):
    sys.path.insert(0, str(args.oracle_dir))
    import gamepad_layouts as model
    fixture = args.build / "koriki-fixture"
    build_init(fixture, args.build / "linux-src", args.build / "kernel-bench", "fixture",
               source=HERE / "koriki_fixture.c", graphical=True, gamepad=True)
    plan, expected = [], []
    for name, level, ticks, decision in cases(model):
        plan.append("R")
        plan.extend(frames_for(model, level, ticks))
        expected.append((name, ticks, expected_states(model, level, ticks), decision))
    output = subprocess.run([args.qemu, fixture], input="\n".join(plan) + "\n", text=True,
                            capture_output=True, check=True).stdout
    frames = [line.split() for line in output.splitlines() if line.startswith("F ")]
    require(len(frames) == sum(ticks for _, ticks, _, _ in expected), "Fixture frame count differs")
    position, mismatches, decisions = 0, [], {}
    for name, ticks, states, decision in expected:
        got = frames[position:position + ticks]
        position += ticks
        if [f[2] for f in got] != states:
            mismatches.append(name)
        final = CHOICES[int(got[-1][1])]
        decisions[final] = decisions.get(final, 0) + 1
        if decision is not None and final != decision:
            mismatches.append(f"{name} decision {final} != {decision}")
    require(not mismatches, f"ARM rule differs from PR #13 selecting_events: {mismatches[:10]}")
    sd_fixture = args.build / "sd-menu-fixture"
    build_init(sd_fixture, args.build / "linux-src", args.build / "kernel-bench", "fixture",
               source=HERE / "sd_menu_fixture.c", graphical=True, gamepad=True)
    subprocess.run([args.qemu, sd_fixture], check=True, stdout=subprocess.DEVNULL)
    result = dict(kind="ARM init rule under qemu-arm vs PR #13 selecting_events (synthetic pin levels)",
                  cases=len(expected), frames=len(frames), mismatches=0, final_decisions=decisions,
                  sd_menu=dict(success_revisit="pass", failure_revisit="pass"))
    print(json.dumps(result))
    if args.out:
        args.out.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--build", type=Path, required=True, help="build_bench.py output directory")
    parser.add_argument("--oracle-dir", "--pr13", type=Path, required=True,
                        help="directory containing the pinned gamepad_layouts.py")
    parser.add_argument("--qemu", default="qemu-arm")
    parser.add_argument("--out", type=Path)
    run(parser.parse_args())
