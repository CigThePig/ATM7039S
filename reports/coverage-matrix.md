# Research coverage

`S` = inspected software declaration; `R` = related-chip source candidate; `M` = manufacturer claim; `?` = insufficient evidence. **No row has target hardware validation.** A named block is not a documented peripheral. Counts below refer to artifacts, not chip completeness.

| Subsystem | Identified | Address range | IRQs | Offsets | Meanings / fields | Implementation inspected | Main gap |
|---|---|---|---|---|---|---|---|
| CPU | S/M | SCU/GIC R/S | S | ARM standard leads | Partial software startup | Vendor SMP | MIDR/topology/final masks |
| Cache / MMU | S | PL310 S | S | Related/standard | Capacity/coherency ? | Memory/SMP source | Exact cache geometry/attributes |
| RAM / DDR | M/S | Physical usable layout ? | ? | UPCTL/PUB R | ? | AFI + reservation paths | Pre-Linux training and handoff |
| Boot ROM / SRAM | ? / R labels | ? | ? | ? | ? | No ROM image | Reset/media rules/internal memory |
| CMU / reset | R | R; auxiliary S | N/A | R + upstream match | S500 definitions | Mainline CMU | Target rates/fields/gates |
| IRQ / SIRQ | S | S | S | Standard/R | Binding-level | GIC + tree | Wake/routing confirmation |
| DMA | S/R | S | S | R | Partial upstream | Mainline | Descriptor/request/coherency proof |
| GPIO/pinmux | S/R | S partial | S | R | Related code | Tables sampled | Target mux/pads/package |
| UART | S/R | S | S | R + upstream | S500 masks | Mainline | Physical exposure/clock |
| I2C | S/R | S | S | R + upstream | Partial | Mainline | Target transactions/PMIC |
| SPI | S/R | S | S | R | Partial | Vendor/U-Boot leads | No upstream driver found |
| SD/MMC | S/R | S | S | R + upstream | S500 masks | Mainline/U-Boot | Slots, DMA, timing |
| USB | S/R | Conflicting S/R | S | R | Incomplete | Wrapper leads | PHY/role/VBUS/layout |
| Display / DE | S/R | S | LCD S | R | Partial vendor leads | Vendor files | Scanout/panel/format/KMS |
| GPU | M/S/R | S | S | R/DDK | Commands ? | Kernel/glue/config | ABI/userspace/revision |
| Audio | S | S / I2C | Partial | R | Routing ? | DT + source leads | Codec/PCM/DMA/rates |
| Video / ISP | M/S/R | S | S | R | ? | Driver discovery | Commands/microcode/ABI |
| PMIC / battery | S | I2C address S | S parent chain | Not recovered here | Board settings S | DT children | Exact chip/rail/charge behavior |
| Timer / watchdog | R/S | Mismatched S | S | R | Partial upstream | Source compared | Timer/watchdog split |
| Thermal / DVFS | S/R | R/S | ? | R | Safe transitions ? | Discovery only | Silicon limits/sensors |
| Security / OTP | Source leads | ? | ? | Candidate chip-ID only | ? | Not reconstructed | ROM security/fuses/TRNG/crypto scope |

## Measured work products

The canonical map contains **51 DT resource tuples and 72 related-header base groups**, with **1,760 explicit register symbols**. The 123 total records are not 123 distinct peripherals: several are sub-blocks, auxiliary or overlapping resources. The complete inspected header yields 1,841 resolvable constants; not every constant becomes a register.

There are 35 claim records, nine contradiction records, two statically analyzed public binary components, and a 26-pair numeric resource comparison with mainline S500. These counts describe the research database, not how much of the physical chip has been reverse engineered.

## Adequacy for developers

The foundation is adequate for finding source-observed resource addresses, locating candidate register offsets and existing drivers, tracing dependencies, and repeating the extraction. It is not yet adequate for a safe full driver rewrite, DDR initialization, PMIC programming or full mainline bring-up without further evidence. No subsystem is claimed to have a complete ATM7039S programmer's reference.

## Edition 0.2 continuation coverage

| Area | Added evidence | Still incomplete |
|---|---|---|
| Firmware | Full Koriki v1.0 image, primary MBR, selected boot/rootfs catalogue, V6C comparison | Stock/Garlic acquisition, all filesystem content, encrypted/other formats |
| Early boot | AFI writer, consumer offsets, size encoding and source comparison | Reset/ROM mapping, DDR training, parameter-block producer, final memory fixups |
| CPU | Release cmdline/DT context added to competing-explanation report | Final runtime masks, SCU count and successful secondary startup |
| Registers | Ten S500 gate/reset fields; UART divisor discrepancy | Target semantics/reset/access; complete CMU/PLL/power dependencies |
| Graphics | Hash-identified module/library set and source bridge map | Actual loaded pair, complete commands/sync/ISA/compiler/display ownership |
| Builds | Pinned toolchain, configuration attempts and actual failure logs | Completed kernel/U-Boot outputs and exact historical reproduction |
| Automation | Streaming acquisition/catalogues, nested ext4/ELF metadata, A32 references, bounded gzip, binary-evidence links | Full Ghidra workflow and source-history automation |

Counts describe evidence products only: 46 findings, ten contradictions, 20 sources, 76 hashed files and 270 related-chip field observations. No percentage of silicon documentation or complete-subsystem status is implied.

## U-Boot startup coverage

| Area | Added evidence | Still incomplete |
|---|---|---|
| Release identity | Five whole expanded images, four distinct linked payloads, two FDT and relocation-table families | Exact shipped source and linker map |
| Startup and allocation | Direct A32 edges, both init arrays, and same-machine app.bin-to-pre-relocation execution. The 35 early initializers create GD, BD and the measured reservation layout for both modeled SD paths across five releases. | Physical startup state and addresses |
| Relocation and runtime | Same-machine original copy, every relocation record verified against an independent model, BSS clear, relocated vectors and MMU enable, `board_init_r` and 27 returning runtime slots to the command-loop entry on all ten SD0/SD2 references, with capacity, padding and failure controls. Corrective review: bounded reference verifier (format 2), checkpoint format 2 with live-state replay verification and a sealed continuation boundary, content-addressed experiment cache, outer allocator requests distinguished from nested calls | Physical cache/TLB visibility, display/PMIC/SD electrical behavior; allocator and LMB now covered by the next row |
| Linux preparation | FDT self-reservation and LMB request sites, ARM stack-based LMB hook, handoff dependencies. PR #10 closeout: continuous original execution from I to the first Linux instruction on Koriki SD2 (256 MiB). It covers the complete payload loads, the final LMB, FDT and entry registers, and a placement table | Other releases, media and capacities at the Linux entry (not needed for implementation); physical cache behaviour |
| Memory ownership (Part 4) | dlmalloc functions, globals and chunk format on all four payloads; every allocator operation H→I on all ten references, reproducing committed I, with the heap at I independently verified and reconciled; display placement executed (kinfo, framebuffer, 128/256/512 MiB, fallback, HDMI-present); synthetic allocator reachability of kinfo and the framebuffer; temporal ownership verifier; continuous command-loop execution to `bootm` LMB set-up on both families; LMB model agreeing with original routines | Physical behaviour, interrupt paths, HDMI DDC model, writers of retained original-image candidates, kernel/initrd/FDT placement (Part 5) |

[Static U-Boot reconstruction](uboot-static-reconstruction.md) · [Continuous execution](uboot-pre-relocation-reconstruction.md) · [Relocation and runtime](uboot-relocation-reconstruction.md) · [Corrective review](uboot-relocation-corrective-review.md) · [Handoff](uboot-research-handoff.md)
