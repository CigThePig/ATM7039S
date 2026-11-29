# PR #10 research progress

## Part 3: continuous relocation and runtime initialization

Starting revision `dd47d1ecbf66f10821584e362d10cdb90573f7ef`; PR #9 merge baseline `9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3`. The final implementation revision is the PR head; run `git rev-parse HEAD` on the checked-out branch. Validation and workflow results are recorded below. Offline only: firmware images, public source and software models; no hardware interaction.

**Achieved boundary.** All ten SD0/SD2 reference runs (five releases) reach checkpoint I, the first call into `main_loop` from runtime slot 27, under the declared models. The primary relocation milestone and the runtime-initialization milestone are both met for the reference matrix. The 128 MiB capacity runs stop in slot 19 at a real firmware defect (framebuffer beyond RAM); the 512 MiB runs and the 496 MiB fallback reach I.

| Product | Location |
|---|---|
| Policy transition, checkpoints C–I, observers, controls, evidence CLI and replay | [tools/uboot_relocation.py](../tools/uboot_relocation.py) |
| Independent relocation reference (no emulator) | [tools/relocation_reference.py](../tools/relocation_reference.py) |
| I2C/PMIC, SD host and card, DMA and power-gate models | [tools/uboot_runtime_models.py](../tools/uboot_runtime_models.py) |
| Tests: hand-assembled routine vs reference, models, committed-evidence quality, live replay and tamper tests | [tests/test_uboot_relocation.py](../tests/test_uboot_relocation.py) |
| 50 scenarios, checkpoint records, address maps, schedules, memory, peripherals, storage, controls | [uboot-relocation.json](../evidence/firmware/uboot-relocation.json) |
| Vendor source pins for the models and the retained pointer | [uboot-runtime-source-references.json](../specifications/uboot-runtime-source-references.json) |
| Report | [Relocation and runtime reconstruction](uboot-relocation-reconstruction.md) |
| Modified | `tools/uboot_startup.py` (Release class hooks, classification and correction, extended replay check), `tests/test_uboot_startup.py`, startup evidence (format 2), runtime reference, boot-chain emulation, bootloader contract, coverage matrix, tool guide, README, findings BOOT-035–040 |

### Handoff summary

1. **Identities.** The five expanded images were acquired with the manifest and verified by size and SHA-256. The four U-Boot payloads have prefixes `64c1f45fe80f`, `abafdff1c280`, `e0fdd70d5e6f` (stock 230309 and Koriki) and `f71fa81758d9`. Related source: 27 static pins plus nine new vendor runtime pins at `rg35xx-cfw/u-boot_s500@0a557e37`.
2. **Corrections.** The startup budget control's classification is fixed by versioned correction `STARTUP-CLASS-001`. The static label "jump-table" for runtime slot 20 is superseded: that slot performs display enable, and slot 21 sets the jump table.
3. **Checkpoint identity.** The historical startup identity omits banked registers and SPSRs, most CP15 registers, the written-MMIO set, GPIO timing/sample state, the PMIC log, loader bookkeeping and pending model events. `extended_state` binds them as a versioned extension, and `replay_checkpoint` verifies it optionally. Checkpoints C–I (format 1) bind predecessor, startup B, firmware, scenario, machine and extended digests, trace digests, GD/BD, region map, model state and injections. [Details](uboot-relocation-reconstruction.md#corrections-and-checkpoint-identity)
4. **Policy transition.** At B the tool validates the identity and the independently derived handoff. It deletes the startup code and DRAM hooks by recorded handle and installs relocation-aware execution, write, read and bound policies on the same loader.
5. **Relocation.**
   - Copy: 82,098 iterations (December, `0xa0590` bytes, 4 extra) or 82,154 (March family, `0xa0750`, 0 extra).
   - Records: 65,996 executed across ten runs, with zero mismatches against the reference. The source table and source span are preserved.
   - Relocated text differs from the original only at relocation writes.
   - December extra word: the first record's `r_offset`, written to the first relocated BSS word and cleared by the BSS loop.
6. **Continuation and CPU state.** `bx lr` enters `0x0ff086cc`. VBAR becomes `0x0ff05000`, followed by ICIALLU/DSB/ISB. The BSS clear makes 75,517 or 75,518 zero stores with exact coverage. Slot 2 writes the page table at `0x0fff0000`, sets TTBR0 and DACR, and enables the MMU and D-cache. The HYP limitation is unchanged.
7. **Pointers.** All relocated values point inside the monitor. All 28 runtime, 35 early and 7 vector table entries match. 17 unrelocated linked-like words are candidates only. One real retained source reference was found: `gd->env_addr` (`0x0507901f`), read 3,322 times in slot 14. The original image must stay live through slot 14.
8. **Runtime schedule.** Slots 0–26 return zero and slot 27 enters `main_loop`, identically ordered on every release and medium. The [per-slot table](uboot-relocation-reconstruction.md#board_init_r-and-the-runtime-schedule) gives the effects.
9. **Heap and allocations.** The original `mem_malloc_init` clears all `0x2040000` bytes. 122–137 `malloc`/`calloc` calls are observed before I, with the first 24 recorded. The display framebuffer (`0x0fc00000`) and kinfo (`0x0fb00000`) lie inside the reserved arena (`heap_ownership`).
10. **Stack.** The SVC stack reaches 262,944 bytes (SD2) or 263,244 bytes (SD0) below SP in slot 14, into unreserved RAM.
11. **Hardware dependencies.** Inherited UART, timer and GPIO rules; register file; I2C1+ATC2603C; SDHC card in the boot slot and no card in the other; DMA channel 0; SPS DS ack; NoC page; 59 reset hypotheses at recorded sites; five PMIC hypotheses. [Table](uboot-relocation-reconstruction.md#peripheral-dependencies)
12. **Storage and environment.** Card enumeration and reads from the verified image only, with no write requested. Both environment copies are rejected and the default environment is used. Boot mode is 0, "emmc boot" (SD2) or "sd boot" (SD0). The logo is read from FAT.
13. **Cross-release differences.** Record counts, copy and BSS bounds, block volume (11.6 M–16.0 M), MAC messages (card-data dependent even with identical payloads) and the panel init counter.
14. **Capacity.** Destinations: `0x07f05000` (128 MiB), `0x1ff05000` (512 MiB), `0x1ef05000` (496 MiB fallback). At 128 MiB the DMM-derived 256 MiB floor puts the framebuffer beyond RAM. With the AFI missing, no MMC is registered and boot mode 1 is selected.
15. **FDT padding.** Three patterns × two families reach I with identical block, write and MMIO traces. Copied padding is never read through I.
16. **Controls.** 23 distinct controls (25 runs, two repeated on stock-221203) with categorized outcomes. [Table](uboot-relocation-reconstruction.md#failure-controls)
17. **Emulator findings.** Unicorn did not call the unmapped handler for an unbacked read with SCTLR.M set (explicit bounds added). Mapping inside an MMIO callback crashes (DMA commit deferred to the next block).
18. **Remaining unknowns.**
    - Physical cache/TLB/predictor visibility, the HYP path, PMIC/ADC values, HDMI and display behavior, real reset values of the 59 hypothesis registers, SD card register contents, and timing.
    - The stall control's PMIC error path dependency (`0xb01600d4`).
    - The meaning of the 17 candidate words.
    - Allocator internals, LMB, framebuffer/heap collision consequences, and kernel/initrd placement.

### Reproduce and resume

```sh
export ATM_FIRMWARE_DIR=FW ATM_SOURCES_DIR=SRC ATM7039S_STOCK_LOADERS=LOADERS
python tools/uboot_relocation.py --firmware-dir FW run koriki-v1.0 sd2-reference
python tools/uboot_relocation.py --firmware-dir FW relocations stock-221203
python tools/uboot_relocation.py --firmware-dir FW --jobs 3 check     # about 75 minutes with 3 workers
python tools/uboot_relocation.py sources SRC
python tools/uboot_startup.py --firmware-dir FW check
python -m unittest tests.test_uboot_relocation tests.test_uboot_startup -v
```

`uboot_relocation.replay(FW, release, scenario, checkpoint, sha256)` yields the stopped `Runtime`: the live loader `rt.h`, the peripheral models, region map, allocations and executed schedule. Use the checkpoint SHA-256 from the evidence. The next experiment (allocator, LMB, `main_loop`) installs its own policy on `rt.h` and continues from the stopped PC. [Replay details](uboot-relocation-reconstruction.md#reproduction-and-replay)

### Recommended next research

1. Reconstruct dlmalloc state from the recorded arena and allocations, and audit the framebuffer and kinfo placement inside the arena against later allocations and `bootm` LMB.
2. Continue from I into `main_loop`, `bootdelay` and the environment's `bootcmd` with an explicit command boundary. Replace the bounded PR #9 consumers with this live state.
3. Qualify the hypothesis registers and PMIC ADC values against a physical read-only capture when an approved session exists.
4. Model the `0xb01600d4` PMIC error path to complete the stall control.

### Validation for part 3

| Validation | Result |
|---|---|
| Full discovery with all five images, sources and loader windows | 675 tests: 674 passed and 0 failed. The skips were 3 host-tool tests and the opt-in full relocation regeneration. Rerun with BusyBox, dash, shellcheck and qemu-user installed, all 6 capture/host-tool tests passed, including the pinned Koriki BusyBox under QEMU. |
| Firmware-free discovery | 674 tests passed, 54 skipped by optional input gates, 0 failed (before the relocation evidence was committed) |
| New relocation tests | 16 firmware-free (hand-assembled routine vs reference, models, classification), 5 committed-evidence and 3 firmware-backed (committed-identity replay to G, tamper/predecessor/extended state, startup extended replay) passed. The full regeneration test is opt-in (`ATM_RELOCATION_FULL=1`). |
| Relocation evidence | Generated from 50 scenarios, then independently regenerated into a fresh cache: reproduced byte for byte (SHA-256 `4a531df1127b33d4…`) |
| Startup evidence | Regenerated byte for byte (format 2, correction `STARTUP-CLASS-001`) |
| Static U-Boot evidence and 27 source pins | Matches; verified |
| Runtime source pins | 9 vendor files verified |
| Bootloader contract | Replay `--check` (16 cases, 1,350 checks), semantics (240 runs) and 5 sources verified |
| PR #9 SD0/SD2 DRAM matrix and unified boot chain | 520 runs and 35 scenarios reproduced byte for byte |
| Research validation, generated references, catalogue and HTML | Passed (same 7 warnings as the baseline) |
| GitHub Actions | Linux offline, Windows operator and browser regression jobs passed on the implementation revision `1268a17`; the [PR checks](https://github.com/CigThePig/ATM7039S/pull/10/checks) show the run for the head revision |

## Part 2: continuous pre-relocation execution

Part 2 started at `e0f6fedaf87020f3562ef11a469971404552f321`. The PR #9 merge baseline is `9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3`. This handoff is tracked on [the draft PR head](https://github.com/CigThePig/ATM7039S/pull/10/commits). Use `git rev-parse HEAD` on the checked-out implementation to identify its exact revision. The draft PR checks identify the workflow run for each revision. [PR checks](https://github.com/CigThePig/ATM7039S/pull/10/checks)

| Product | Location |
|---|---|
| Live continuation, bounded hardware responses, tracing, memory accounting and replay | [tools/uboot_startup.py](../tools/uboot_startup.py) |
| Synthetic and real-instruction tests | [tests/test_uboot_startup.py](../tests/test_uboot_startup.py) |
| Five expanded identities, 41 scenario outcomes and two checkpoint formats | [uboot-startup.json](../evidence/firmware/uboot-startup.json) |
| Execution, allocation, cross-release measurements, exact commands and resume API | [Pre-relocation reconstruction](uboot-pre-relocation-reconstruction.md) |
| Integration and catalogue | Runtime reference, boot-chain emulation, bootloader contract, tool guide, coverage matrix and BOOT-033/034 |

The same machine follows original instructions from the SFVD-present `app.bin` handoff through both checkpoints on all ten reference paths. The four distinct payloads also reach both checkpoints at each of 128 and 512 MiB using the modeled earlier loader. Capacity guards, AFI and FDT variations, UART unknown and stall paths, the nonzero init callback and the mismatched-BD control have separate outcomes. In total 26 scenarios reach checkpoint B. The old GD, copied GD, BD, source and copied tree, TLB/heap/monitor/stack reservations and relocation registers are recorded. Original relocation remains the next execution step.

Pinned inputs are the five expanded images in the acquisition manifest, with independent image, header, payload and live-transfer verification. Related-source comparisons use the existing 27 U-Boot source-file pins, five historical contract-file pins and historical source catalogue. The Cortex-A15 emulator's CP15 state and timer/UART responses are modeled. The invalid-AFI UART5 control also supplies a named synthetic `MFP_CTL0` reset word. Reference runs keep all earlier-stage writes and state. The CPU setup's HYP path is statically identified and remains unverified under continuous emulation. [CPU and peripheral coverage](uboot-pre-relocation-reconstruction.md#cpu-timer-and-serial)

The loader's actual transferred span exceeds the previous minimum-rounding calculation by one sector. The unknown-source portions of the December and March-family FDT copies are `0xd4c` and `0xd80` bytes, respectively. The earlier static artifact is preserved. The three deterministic padding patterns change the copied-padding digest without changing the observed header, tree, reservation or scheduled instruction evidence through B. [Correction and provenance](uboot-pre-relocation-reconstruction.md#control-fdt-and-the-extra-loaded-sector)

The [reproduction section](uboot-pre-relocation-reconstruction.md#checkpoints-and-replay) covers both checkpoints, raw trace output, the reference and control suites, exact evidence regeneration and reconstruction of the stopped live machine for the next experiment. The [PR #9 replay commands](pr9-research-progress.md#reproduce-the-closeout) still apply. Continuous U-Boot startup is opt-in and leaves the earlier execution code and committed evidence in place.

### Validation for part 2

| Validation | Result |
|---|---|
| Local discovery without firmware | 649 discovered, 605 passed, 44 optional input skips |
| New startup tests with all five firmware inputs | All 15 passed. The suite checks and regenerates the 41 scenarios, verifies live replay and rejects a changed checkpoint identity, modified transfer bytes and a corrupted dispatcher slot. |
| New evidence | Independently reproduced byte for byte on `0471fef2da61e6e4606fcafd7b95c8d2f4396bca` |
| Historical static U-Boot evidence and source pins | Byte-for-byte replay and 27 source-file pins verified |
| Ordered initialization trace, DRAM selector and capacity trace | Byte-for-byte replay of 16 ordered cases and 240 selector cases |
| Historical contract sources | Five exact files verified |
| Historical SD0/SD2 DRAM matrix and unified boot chain | All 520 DRAM runs and 35 unified scenarios reproduced byte for byte |
| Research and bootloader contract validation | Passed |
| Generated files, catalogue and HTML | Passed |
| Separate capture and host-tool tests | Seven passed, including the pinned Koriki shell under QEMU and the ext4 inventory test |
| GitHub Actions for the implementation revision `0471fef2da61e6e4606fcafd7b95c8d2f4396bca` | Linux offline, Windows operator and browser regression all passed. [Workflow](https://github.com/CigThePig/ATM7039S/actions/runs/46187260432) |

The historical notes below preserve the state of part 1 when it was handed off at `e0f6feda`.

# Historical static reconstruction handoff

Base revision `9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3` (PR #9 merge). Working branch `uboot-runtime-reconstruction`. Five expanded images match the acquisition manifest. The approved research uses files, source and synthetic software models. Existing observations such as OBS-001 remain useful for the SD2 and kernel-side reference. [Input identities and results](uboot-static-reconstruction.md) · [Machine-readable evidence](../evidence/firmware/uboot-static-analysis.json)

## New and updated files

| Product | Location |
|---|---|
| Hash-checked extraction, static CFG, tables, field search, REL parser, reference calculations and evidence CLI | [tools/uboot_analysis.py](../tools/uboot_analysis.py) |
| Four payload analyses, five release records and six pairwise comparisons | [uboot-static-analysis.json](../evidence/firmware/uboot-static-analysis.json) |
| Related-source inventory | [uboot-static-source-references.json](../specifications/uboot-static-source-references.json) |
| Synthetic, firmware-backed and source-backed controls | [tests/test_uboot_analysis.py](../tests/test_uboot_analysis.py) |
| Technical reference | [U-Boot startup and relocation](../docs/uboot-runtime-reference.md) |
| Provenance, comparison and steps | [Static reconstruction](uboot-static-reconstruction.md) |
| Integration notes | README, tool guide, boot-chain emulation and initialization contract cross-references, BOOT-030–032 in the findings ledger |

## From the existing app.bin handoff to relocation preparation

Use the live machine at the current `Run.uboot_entry` boundary as the starting point. The existing reference already verifies the loaded container and AFI bytes and captures its PC, SP, CPSR, CP15 and pin-mux state. Record and preserve the loaded SRAM/DRAM pages, writes and timer/interrupt state alongside that CPU snapshot. The entry branch at `0x05000040` follows normal SFVD-present app.bin. Supply the complete loaded sector range from `0x05000000`, the AFI at `0xb4060300`, the SRAM working area used by the earlier chain, and bounded RAM covering the initial stack `0x050ffff0`. Maintain the live RAM capacity rather than deriving a second contradictory size. The default control FDT copy reads beyond the loaded sectors by up to `0xf80` bytes in the March family. Record the actual emulated bytes there and distinguish loader data from initialized and unknown RAM in the model.

Run first to the early timer call (`0x050003c8` in the reference). Record CPSR, VBAR and SCTLR transitions, validate CP15 access and inherited privilege, and watch for changes in the clock gate and timer register block at `0xb0168000`. Reuse the loader's timer/CMU oracle with explicit coverage for any new accesses. Record hardware-visible state changes and stop on unknown peripheral reads. Treat Unicorn cache and TLB effects as modeled behavior. The earlier harness timer and UART responses were synthetic.

At `0x050036b4`, observe the GD zero-fill and enter `board_init_f` from the current stack and r9. Run initializer slots in their original order. Early default FDT handling may depend on the compiled environment and `fdtcontroladdr`. Keep the environment data, FDT bytes and any mapped device registers accessible. Identify the first serial method chosen by the indirect call, then account for its UART clock/reset, ready status and AFI getters. Early FDT/serial validation, output, CPU-info/reset-status probes and their MMIO dependencies are likely first blockers. Record driver vtable and selected targets at the call site rather than assigning all indirect targets in advance. Keep the fail-to-hang path visible for nonzero init callbacks.

Watch GD+0x34 at the AFI consumer, compare the selected RAM top with the bounded RAM map, and instrument initialized memory spans and the fields listed in the runtime reference. The full 35-slot table is available per payload. At each reservation, compare the observed arithmetic with the checked reference and preserve alignment slop and gaps. Assert the usable stack and future monitor regions fit bounded RAM. Record the 0x50-byte BD zero-fill, the control-tree copy and 0xa8-byte GD copy as distinct stores. Check BD bank writes at +0x48/+0x4c and the flags and environment pointers before publication. Quarantine inputs that depart from original SD0/SD2 reference behavior.

The practical stop for this experiment is the return from candidate `board_init_f` at `0x050036e8`. A second useful boundary is `0x05003708` immediately before the branch into relocation. Between them startup changes SP, replaces r9 with `bd−0xa8`, forms its adjusted LR and loads the relocation destination. Capture old and new GD, BD, source and copied control FDT, SP/IRQ cursor, heap interval, TLB interval, source and destination monitor bounds and relocation delta. Check that assembly's `bd−0xa8` equals the copied GD address. These snapshots are the input contract for a distinct relocation experiment.

## Dependencies still supplied by the unified harness

| Bounded execution | Existing reconstructed input | Firmware state required for continuity |
|---|---|---|
| AFI getters and DRAM routine | Raw loader AFI, synthetic GD at `0x03e80000`, SP at `0x03f00000` | Reset path, early r9 allocation and zero-fill, actual initcall dispatch |
| MMC and boot flags | Embedded control FDT, raw AFI, transferred pin mux, bump allocator, card-init outcomes, console stubs | Relocated GD/FDT, heap metadata, post-relocation flags, live clock/pin state, serial and device list state |
| Selected environment and FAT reads | Verified backing media with modeled unavailable copies, bounded command interpreter | Original MMC registration, environment validity and redundancy selection, live memory allocator and command state |
| `image_setup_linux` | GD/BD/images at `0x03e80000/0x03e81000/0x03e82000`, one synthetic RAM bank, helper scratch LMB reservation and modeled environment/MI/SN | Actual BD bank, live SP, `bootm` LMB init/add/reserve calls, initrd/FDT inputs and original relocation/configuration flags |
| Linux cleanup and branch | Previous helper's same machine, synthetic console/bootstage calls, intercepted Linux entry | Runtime-prepared image records and cache/peripheral state |

The target relocations are ELF32 Rel records of eight bytes, exclusively type 23 in these releases. BSS clears only after the adjusted continuation. Exported runtime heap size is `0x2040000` and the late schedule contains the candidate MMC, NAND, environment, bootflag, console, interrupts, networking and terminal command-loop entries. Runtime validity still depends on original pointer fixups, cache visibility, real allocator use and driver outcomes. Relocation execution and a boot image collision audit remain subsequent work.

Exact broad section boundaries, unknown GD and BD fields, unresolved indirect callbacks, dependence on initial peripheral state and the allocator/stack high-water marks remain explicit gaps. The DTB self-reservation discrepancy has a static explanation. Whether the live LMB accepts the expanded reserve, and whether any kernel, initrd or DTB interval conflicts with firmware allocations, require runtime state.

## Validate

Use the [reproduction commands](uboot-static-reconstruction.md#reproduction) to prepare the five firmware images and 27 source files. For the historical replay, set `ATM_FIRMWARE_DIR`, `ATM_SOURCES_DIR` and `ATM7039S_STOCK_LOADERS` after preparing the loader windows and additional sources as described in the [PR #9 handoff](pr9-research-progress.md#reproduce-the-closeout). The test suite has firmware-free cases, firmware and source opt-in cases, and optional host-tool cases.

| Validation | Result |
|---|---|
| Firmware-free discovery | 598 passed, 36 skipped by optional input and host-tool gates, 0 failures |
| Targeted U-Boot tests with all inputs | 12 synthetic, 3 firmware-backed and 1 source-backed passed, 0 skips or failures. The formula control called the reservation routines independently on all four payloads. |
| Static evidence | Regenerated byte for byte from the five expanded images |
| Source verification | 27 new source pins and 5 historical contract references verified |
| Repository validation | Research schema and generated reference checks, bootloader contract validation, catalogue and HTML rendering passed |
| Capture-shell portability | Six checks passed separately, including host BusyBox and the firmware-backed Koriki BusyBox check under QEMU ARM user-mode |
