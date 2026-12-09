# Optimization opportunity register

This register lists the opportunities to make better use of the original RG35XX (ATM7039S) hardware that the research has found so far. It is a planning aid. **No entry is an established improvement.** Each entry records the current behaviour, the evidence and how a future change could be measured against a working baseline. Correctness and hardware safety come before any performance gain. Clock, voltage and DRAM-timing changes are never applied without separately authorized physical validation (see [AGENTS.md](../AGENTS.md)).

Assembled in the PR #10 closeout from existing evidence only (PRs #1–10). No new experiment was run for this register.

Field values:

* **Confidence:** *established* (the existing behaviour is directly evidenced), *plausible* (the benefit follows from evidence but has not been measured) or *speculative*.
* **Priority:** relative to the first modern-Linux milestone ([readiness](../reports/modern-linux-bringup-readiness.md)).
* **Status:** *deferred*, *ready for investigation* or *resolved*.

## Summary

| ID | Component | Proposed improvement | Benefit | Confidence | Priority | Status |
|---|---|---|---|---|---|---|
| OPT-001 | FDT placement and reservation | Reserve the final FDT extent; pack or place the DT deliberately | Reliability | established | High | ready for investigation |
| OPT-002 | Display memory vs. U-Boot allocator | Keep kinfo and framebuffer out of any allocator | Reliability | established | High | ready for investigation |
| OPT-003 | kinfo / framebuffer placement | Derive both from validated RAM size; drop them when unused | RAM, reliability | established | Medium | deferred |
| OPT-004 | Vendor memory reservations in Linux | Re-justify the 32 MB vendor reservation and 48 MiB CMA | RAM | plausible | Medium | deferred |
| OPT-005 | Vendor boot software (app.bin, AFI, vendor bootargs) | Remove dependencies that a modern stack does not need | Startup, maintainability | plausible | Medium | deferred |
| OPT-006 | U-Boot splash and heap use | Skip the 10 MiB splash decode path | Startup, RAM during boot | established | Low | deferred |
| OPT-007 | Boot payload verification | Choose integrity checks deliberately (CRC vs. hash; avoid double reads) | Startup | plausible | Low | deferred |
| OPT-008 | DMA buffer alignment in U-Boot | Cache-line-align DMA buffers | Reliability | established (defect) | Medium | ready for investigation |
| OPT-009 | Kernel placement | Load the zImage so it need not relocate itself | Startup | plausible | Low | deferred |
| OPT-010 | DRAM clock and timing | Evaluate clocks above the stock 468 MHz | Memory bandwidth, performance | speculative | Low | deferred |
| OPT-011 | DRAM bus configuration | Confirm whether the board uses a 16-bit or wider DRAM interface | Bandwidth | speculative | Low | deferred |
| OPT-012 | CPU frequency policy | Governor and OPP policy (stock runs 1008 MHz under the performance governor) | Power, thermal, performance | plausible | Medium | deferred |
| OPT-013 | Voltage and regulators | Conservative, measured DVFS tables | Power, thermal | speculative | Low | deferred |
| OPT-014 | SMP and core count | Use all four cores reliably under a modern kernel | Performance | established (4 cores online) | Medium | ready for investigation |
| OPT-015 | SD controller performance | Bus width, clock and DMA mode | Load time, I/O | plausible | Medium | deferred |
| OPT-016 | Display scanout path | Direct scanout; low-latency, integer-scaled modes | Latency, power | speculative | Low | deferred |
| OPT-017 | GPU clock and integration | Stable SGX544 integration before any clock policy | Performance | speculative | Low | deferred |
| OPT-018 | Idle and power domains | Gate unused blocks; idle states | Battery life | speculative | Low | deferred |
| OPT-019 | Boot time | Minimal boot chain and early kernel | Startup | plausible | Medium | deferred |
| OPT-020 | Low-overhead gaming mode | Dedicated minimal userspace and memory profile | RAM, latency | speculative | Low | deferred |

## Entries

### OPT-001 FDT reservation covers less than the final blob

* **Existing behaviour.** U-Boot places the DT in place at `0x03800000`. The final totalsize is `0x7080`, but the DT's own `/memreserve/` entry is `0x7000`. The continuous Koriki SD2 run shows that the last `0x80` bytes are padding: the written data ends at `+0x6e8f`, the page `[0x03807000, 0x03807080)` is never touched, and U-Boot's own LMB reserves the full `0x7080`.
* **Proposed improvement.** A replacement bootloader reserves the whole final totalsize, rounded up to 4 KiB (`0x8000`), or packs the blob. It places the DT deliberately, following the ARM boot protocol: 64-bit aligned, outside the decompressor workspace and inside low memory.
* **Benefit.** Removes a latent mismatch between the declared blob and its reservation.
* **Evidence.** [uboot-linux-handoff.json](../evidence/firmware/uboot-linux-handoff.json) `placement`; BOOT-017; [contract §15](bootloader-initialization-contract.md#15-arm-linux-handoff).
* **Risk.** Low.
* **Dependencies.** None.
* **Measurement.** Inspect the reservation map in the emitted DTB; check `/sys/firmware/fdt` and `memblock` on the device.
* **Priority / status.** High / ready for investigation (implementation requirement for path 2).

### OPT-002 The U-Boot allocator can reach the display carve-outs

* **Existing behaviour.** kinfo (`ram_size − 5 MiB`) and the framebuffer (`DMM size − 4 MiB`) lie inside the dlmalloc arena above the break. Synthetic calls show `memalign` reaching kinfo, `calloc` clearing it and `malloc_trim` wiping the framebuffer. No ordinary boot collides: at I the break is 18–28 MiB below kinfo.
* **Proposed improvement.** Any replacement keeps platform carve-outs out of every allocator by construction.
* **Benefit.** Reliability.
* **Evidence.** BOOT-041–046; [layout](boot-memory-layout.md); [report](../reports/uboot-memory-ownership-reconstruction.md).
* **Risk.** None for a replacement; do not patch the stock binary.
* **Dependencies.** None.
* **Measurement.** Ownership verifier (`tools/boot_memory_validation.py`) on the new layout.
* **Priority / status.** High / ready for investigation.

### OPT-003 kinfo and framebuffer placement

* **Existing behaviour.** The framebuffer address uses a 256 MiB floor; on 128 MiB boards it lies outside RAM. The 1 MiB kinfo and 4 MiB framebuffer are needed only by the vendor kernel and splash.
* **Proposed improvement.** Derive both from the validated RAM size. Omit them, or replace them with a `simple-framebuffer`/`reserved-memory` node, when the kernel does not consume them.
* **Benefit.** Up to 5 MiB of RAM; correctness on other capacities.
* **Evidence.** Part 4 capacity runs.
* **Risk.** Losing an early display if the kernel expects the carve-out.
* **Dependencies.** Kernel display driver choice.
* **Measurement.** `/proc/meminfo`, `memblock` debug, and a visible early console.
* **Priority / status.** Medium / deferred.

### OPT-004 Vendor reservations in the running system

* **Existing behaviour.** OBS-001 reports `Reserved memory 32MB` (vendor) and 48 MiB CMA; MemTotal is 237,548 KiB of 256 MiB.
* **Proposed improvement.** Size reservations from the drivers actually used (display, GPU, codec).
* **Benefit.** Potentially tens of MiB of RAM.
* **Evidence.** [v3-additional-analysis](../reports/v3-additional-analysis.md).
* **Risk.** GPU or codec failures if a consumer still needs contiguous memory.
* **Dependencies.** Driver inventory of the modern kernel.
* **Measurement.** MemTotal/MemAvailable at a fixed workload.
* **Priority / status.** Medium / deferred. Do not assume these reservations are unnecessary.

### OPT-005 Vendor-specific boot software

* **Existing behaviour.** app.bin (CHIPID exchange, SFVD write-back policy), the AFI block, the vendor U-Boot's `owl_boot_fdt_setup` bootargs rewriting, the serial-number read from a misc partition (`read SN failed` on Koriki), the GPIOC6 `allenS500` strap token and `androidboot.*` arguments.
* **Proposed improvement.** Path 1 keeps these temporarily. Path 2 omits each after its duty is either reproduced or shown unnecessary.
* **Benefit.** Simpler and auditable boot; no writes to `bootloader.ini` (BOOT-014).
* **Evidence.** [contract §12](bootloader-initialization-contract.md#12-post-dram-loading-and-appbin); [uboot-linux-handoff.json](../evidence/firmware/uboot-linux-handoff.json) console.
* **Risk.** A hidden duty, for example pad or clock state set by app.bin.
* **Dependencies.** Inherited-state table in the contract summary.
* **Measurement.** Boots with and without each component, on a spare card only.
* **Priority / status.** Medium / deferred.

### OPT-006 Splash path cost during boot

* **Existing behaviour.** On Koriki and 20231014 cards U-Boot runs `memalign(128, 10 MiB)` and a transient 10 MiB gzip decode buffer in slot 19. The three 1 GiB stock cards do not.
* **Proposed improvement.** A replacement does not decode a full-size splash, or uses a small, uncompressed one.
* **Benefit.** Boot time; heap high-water mark.
* **Evidence.** Part 4 allocator evidence.
* **Risk.** None.
* **Dependencies.** None.
* **Measurement.** Wall-clock boot to kernel entry on hardware (UART timestamps).
* **Priority / status.** Low / deferred.

### OPT-007 Payload integrity checking

* **Existing behaviour.** `bootm` verifies the legacy-image CRC32 of the 5.3 MiB kernel and the 3.6 MiB initrd (`Verifying Checksum ... OK`).
* **Proposed improvement.** Keep integrity checking. Use a FIT with SHA-256 if authenticity matters, and avoid redundant reads.
* **Benefit.** Startup; robustness against card corruption.
* **Evidence.** Handoff console.
* **Risk.** Weakening integrity checks.
* **Dependencies.** Image format decision.
* **Measurement.** Boot timing.
* **Priority / status.** Low / deferred.

### OPT-008 Unaligned cache maintenance around DMA in stock U-Boot

* **Existing behaviour.** On the way to the Linux entry, the stock U-Boot prints `v7_dcache_inval_range - start/stop address is not aligned` for a heap DMA buffer (`0x0e8c9760..0x0e8c9960`) in the serial-number read path. On real hardware, invalidating a partial cache line can discard neighbouring dirty data. Unicorn models coherent memory, so emulation cannot show the effect.
* **Proposed improvement.** A replacement aligns every DMA buffer to the cache line (`ARCH_DMA_MINALIGN`).
* **Benefit.** Reliability.
* **Evidence.** [uboot-linux-handoff.json](../evidence/firmware/uboot-linux-handoff.json) console (firmware-execution; consequence analytical).
* **Risk.** None.
* **Dependencies.** None.
* **Measurement.** Code review; DMA buffer audit.
* **Priority / status.** Medium / ready for investigation.

### OPT-009 Kernel load address

* **Existing behaviour.** The zImage is used in place at `0x8000`, inside its own decompression area, so the decompressor relocates itself past the decompressed end (about 16.3 MiB in total) before decompressing.
* **Proposed improvement.** Load the zImage above 32 MiB, as the ARM boot protocol recommends, or boot an uncompressed `Image`.
* **Benefit.** Small startup gain.
* **Evidence.** Handoff placement (analytical).
* **Risk.** Overlap with initrd/FDT if placed carelessly.
* **Dependencies.** Final memory map.
* **Measurement.** Kernel timestamps.
* **Priority / status.** Low / deferred.

### OPT-010 DRAM clock

* **Existing behaviour.** All stock loaders program DDR3 at 468 MHz. The manufacturer product table says up to 533 MHz for ATM7039S; that is not a validated board limit.
* **Proposed improvement.** Characterize stability and thermal behaviour before any change.
* **Benefit.** Memory bandwidth.
* **Evidence.** [ddr-timing-reconstruction](../reports/ddr-timing-reconstruction.md); ID-001.
* **Risk.** Data corruption, instability. **Requires authorized physical validation.**
* **Dependencies.** Independent DRAM init (path 2) and a memory test.
* **Measurement.** Memory bandwidth benchmark; extended memtest.
* **Priority / status.** Low / deferred.

### OPT-011 DRAM interface width

* **Existing behaviour.** The stock loader banner reports `1cs, x16bus` for the reference record. The product table lists a 32-bit DDR interface for the chip. The board wiring is unknown.
* **Proposed improvement.** Establish whether wider operation is physically possible before considering it.
* **Benefit.** Bandwidth (speculative).
* **Evidence.** DDR timing report.
* **Risk.** High if attempted without a wiring proof.
* **Dependencies.** Board schematic or physical inspection.
* **Measurement.** —
* **Priority / status.** Low / deferred. Do not assume unused capability exists.

### OPT-012 CPU frequency policy

* **Existing behaviour.** OBS-001 shows OPPs from 240 to 1488 MHz exposed and the performance governor at 1008 MHz.
* **Proposed improvement.** A schedutil/ondemand policy capped at the validated maximum.
* **Benefit.** Battery life and thermals at equal performance.
* **Evidence.** OBS-001; [cpu-topology](../reports/cpu-topology.md).
* **Risk.** Exposed OPPs are not validated safe limits. No overclocking.
* **Dependencies.** cpufreq driver and PMIC regulator support.
* **Measurement.** Power draw and frame times at fixed workloads.
* **Priority / status.** Medium / deferred.

### OPT-013 Voltage and regulators

* **Existing behaviour.** The PMIC (ATC2603C) settings during the loader are known under synthetic responses only.
* **Proposed improvement.** Measured DVFS tables.
* **Benefit.** Power.
* **Evidence.** DRAM-complete PMIC evidence.
* **Risk.** Hardware damage. **Requires physical validation.**
* **Dependencies.** Rail measurements.
* **Measurement.** Rail voltage and current.
* **Priority / status.** Low / deferred.

### OPT-014 SMP

* **Existing behaviour.** Four Cortex-A9 r4p1 cores are online in the vendor kernel, although its DT lists two CPU nodes; the core count comes from the SCU.
* **Proposed improvement.** A four-CPU DT and the ATM7039S enable method derived from Koriki and upstream S500. The ATM7051 mailbox layout differs. The candidate reuses the early SPS helper and standard ARM SMP. [Source comparison](../reports/linux-compatibility.md#related-owl-ports)
* **Benefit.** Performance.
* **Evidence.** OBS-001; v3-additional-analysis.
* **Risk.** Secondary-core start addresses and the power sequence must match the ATM7039S.
* **Dependencies.** Modern kernel boot on one core first.
* **Measurement.** `/proc/cpuinfo`; benchmarks.
* **Priority / status.** Medium / offline candidate cross-built. CPU startup, local timers and cache coherency await physical confirmation.

### OPT-015 SD controller performance

* **Existing behaviour.** OBS-012 verified one low-rate DMA sector before SCR. The storage bench now exercises consecutive and multi-block reads with the original U-Boot transfer geometry. Higher-speed operation awaits a qualified read path.
* **Proposed improvement.** Upstream `owl-mmc` with a verified clock and bus width.
* **Benefit.** Load times.
* **Evidence.** [linux-compatibility](../reports/linux-compatibility.md).
* **Risk.** Data corruption on a misconfigured controller (spare cards only).
* **Dependencies.** Verify the CPU0 read path, DMA descriptor and IRQ behavior, then qualify native clock and pinctrl ownership.
* **Measurement.** Sequential and random read throughput.
* **Priority / status.** Medium / deferred.

### OPT-016 – OPT-020

These are deferred until a modern kernel boots. They cover display scanout and scaling latency (vendor `owl` display path vs. a DRM driver), GPU clock policy (SGX544 rev 115; integration first), idle and power-domain gating (`owl-sps`), boot time (measure the chain end to end once UART timestamps exist) and a dedicated low-overhead gaming profile (minimal init, no CMA beyond the GPU's needs). Each needs a working baseline before any claim. Confidence is speculative except where a row above says otherwise.

## Maintenance

Add an entry when evidence reveals a new opportunity. Change *Status* to *resolved* only with a measured result against a recorded baseline, and link the evidence. Never record a speculative gain as established.
