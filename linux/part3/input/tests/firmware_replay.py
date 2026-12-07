#!/usr/bin/env python3
# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
"""Replay original Koriki SD2 through the packaged L0 stage to Linux init_IRQ."""
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build import GAMEPAD_PROFILE, GRAPHICAL_PROFILE, PROFILE, load, require
import checkpoint_branch
import linux_uboot_acceptance as lua
import part3_build
import part3_validate as part3
import uboot_memory as mem


def replay(firmware, out):
    out = out.resolve()
    require(not (out / "BUILD-INCOMPLETE").exists(), "Input build is incomplete")
    manifest = load(out / "profiles.json")
    entry, = manifest["profiles"]
    # L0-BENCH (linux/part3/bench) is the gamepad build with its own kernel directory.
    require(entry["id"] in (PROFILE, GRAPHICAL_PROFILE, GAMEPAD_PROFILE, "L0-BENCH"), "Expected an input profile")
    boot = out / entry["id"] / "boot"
    files = {}
    for key, name in (("image", "uImage"), ("dtb", "kernel.dtb"),
                      ("ramdisk", "ramdisk.img"), ("uenv", "uEnv.txt")):
        files[key] = (boot / name).read_bytes()
        require(part3_build.sha256(files[key]) == entry["boot_files"][name]["sha256"],
                f"Boot file changed: {name}")
    contract = load(part3.ROOT / "specifications/linux-bringup-contract.json")
    kbuild = out / ("kernel-bench" if entry["id"] == "L0-BENCH" else "kernel-input")
    spec = dict(mode="composite", kbuild=str(kbuild),
                payload_address=int(entry["composite"]["payload"]["address"], 16),
                stage_elf=str(out / "stage/rcv-L0.elf"), keys=[(3000, 3300)])
    record = mem.committed_record(lua.RELEASE, lua.SCENARIO, mem.I)
    start = time.monotonic()
    print("Fresh Koriki SD2 firmware replay to committed checkpoint I", flush=True)
    with mem.reloc.replay(firmware.resolve(), lua.RELEASE, lua.SCENARIO, mem.I, record["sha256"]) as (rt, observed):
        print(f"Checkpoint I verified after {time.monotonic()-start:.1f}s. Running to early Linux.", flush=True)
        res, _ = checkpoint_branch.branch(rt, observed, part3._branch, files, files["uenv"],
                                          contract, 900_000_000, spec)
    require(res.get("ok"), str(res))
    result = res["result"]
    execution = result.get("linux_execution") or {}
    checks = part3.composite_checks(execution) if execution else []
    result.update(checkpoint_i_sha256=record["sha256"], package=manifest["build_identity"],
                  source_revision=manifest["repository"]["revision"], boot_files=entry["boot_files"],
                  scope="Fresh original firmware replay with scripted POWER, stopping at init_IRQ before GPIO probe",
                  scripted_power_press_ms=spec["keys"], composite_checks=checks)
    (out / "firmware-replay.json").write_text(json.dumps(result, indent=2, default=lambda value: value.hex()) + "\n")
    require(result["accepted"] and execution.get("deepest_boundary") == "init-irq"
            and checks and all(row["passed"] for row in checks), "Early firmware replay did not reach or verify init_IRQ")
    print(f"PASS: U-Boot accepted, reached init_IRQ, {len(checks)} composite checks", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path, help="Directory containing the pinned koriki-v1.0.img")
    parser.add_argument("build", type=Path)
    args = parser.parse_args()
    replay(args.firmware, args.build)
