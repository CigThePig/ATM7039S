# PR #10 research progress

## Continuous pre-relocation execution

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
