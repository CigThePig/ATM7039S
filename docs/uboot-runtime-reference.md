# RG35XX U-Boot startup and relocation

This reference covers the five hash-pinned original RG35XX images at baseline `9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3`. Addresses below are linked A32 virtual addresses from stock 230309, whose complete U-Boot container is identical to Koriki v1.0. The evidence gives instruction locations for each distinct executable. Continuous startup through the two pre-relocation checkpoints is documented separately. [Live startup](../reports/uboot-pre-relocation-reconstruction.md) [Evidence](../evidence/firmware/uboot-static-analysis.json) · [Provenance and comparison](../reports/uboot-static-reconstruction.md)

## Startup and state

| Site or interval | Observed behavior |
|---|---|
| Disk `0x300000`, RAM `0x05000000` | 64-byte big-endian legacy image header with independent header and data CRC32. Payload starts at disk `0x300040` and is linked at `0x05000040`. |
| `0x05000040..0x05000060` | Reset branch followed by seven exception slots. Each exception loads its target from the adjacent vector literal words. |
| `0x05000300 → 0x05000350 → 0x05000304` | CPU reset path. Preserve HYP mode if selected, otherwise enter SVC, mask IRQ and FIQ, clear SCTLR.V and write VBAR. |
| `0x05000354` | CP15 TLB, I-cache and branch predictor invalidation and barriers. The SCTLR update clears bits 0 and 2, sets bits 1, 11 and 12, and clears bit 13. Reads MIDR and forms an ARM variant/revision value. |
| `0x050003b0` | Align SP from `0x050ffff0`, reserve `0xa8`, set r9 and run the early timer path. |
| `0x050036b4` | Rebuild and zero the complete startup GD frame. Its base is `0x050fff48` for the observed stack literal. Call candidate `board_init_f` at `0x050075d4`. |
| `0x050075d4 → 0x0503d2e0` | Store flags and clear console availability. Dispatch the pre-relocation array. A nonzero result takes the error path. |
| `0x050036e8..0x05003708` | Load SP from old GD+0x40 and clear its low three bits. Replace r9 with old GD's board-data pointer minus `0xa8`. Compute LR as `0x0500370c + gd.reloc_off` and branch to the copy routine with the GD destination in r0. |
| Relocated `0x0500370c` continuation | Update VBAR from GD+0x30, perform instruction-side maintenance, clear the relocated BSS one word at a time, run two startup hooks, and load the adjusted runtime entry from a literal with r0=GD and r1=destination. |
| `0x050078e0 → 0x0503d2e0` | Candidate `board_init_r`. Calls serial dispatch and runs the runtime init array. Its slots carry relocation records. |

The early table contains 35 entries and a zero word. Its major dependencies are monitor size and control FDT, timer and environment defaults, serial and console, AFI RAM size, usable RAM top, the reservation sequence, board DRAM-bank publication, control FDT copy, and final GD copy. The first low-level timer call precedes the CRT's zero-fill. The runtime table has 28 callable slots and ends in a function that repeatedly calls the command-loop body. The following word is non-pointer data in the inspected payloads. The common dispatcher tests for zero and stops on nonzero callback results. The late command-loop slot supplies the terminal behavior on success. No zero sentinel was found immediately after that table.

The structured call graph reports direct edges, PC-relative vector targets, unresolved indirect calls (including serial callbacks and the init dispatcher), and the separate linked continuation root. Register-indirect dispatch outside those recognized tables remains open. Initialization labels are analyst labels. Source names are candidates unless identified by the binary's own data or unambiguous effects.

## Global data and board data

The initial frame, the second allocation and the GD copy all use `0xa8` bytes. The maximum identified field in the startup frame is the 32-bit TLB size at +0xa4. This establishes the allocation and copy footprint. The internal meaning of gaps is unknown. During the transition the code derives r9 from `gd.bd − 0xa8` even though `gd.new_gd` exists. For the zero-initialized cold path the allocation order makes those addresses coincide. A preexisting GD board pointer takes a conditional allocation bypass. That input needs its own dependency validation.

| GD offset | Startup use |
|---|---|
| `0x00`, `0x04`, `0x08` | Board-data pointer, flags, baud rate. Relocated flag bit 0 changes init-dispatch diagnostics. |
| `0x20`, `0x24`, `0x28` | Console availability and compiled environment address/validity candidates. |
| `0x2c`, `0x30`, `0x34`, `0x38` | Usable RAM top, relocation cursor/destination, AFI-derived RAM size, monitor extent including BSS. |
| `0x3c`, `0x40`, `0x44`, `0x48` | Pre-exception-stack cursor, startup SP, relocation delta, new GD pointer. |
| `0x4c`, `0x50`, `0x54`, `0x58` | Current control FDT, replacement control FDT, its padded byte count, runtime exported jump-table pointer candidate. |
| `0xa0`, `0xa4` | TLB base and size. |

Board data is allocated and zeroed for `0x50` bytes if the startup pointer is zero. The bank writer stores zero to BD+0x48 and the effective RAM size to BD+0x4c. The LMB architecture hook reads those same fields. The Linux jump uses +0x40 for its legacy machine-number path and +0x44 for the boot-parameter fallback. Names for the uncharacterized fields, framebuffer state and any separate early-arena metadata remain open. The evidence retains widths, load/store sites and simple aliases for the selected routines.

## Reservation math

Let `align_down` floor to the stated alignment and `align_up` ceil to it. The firmware arithmetic uses 32-bit words. The reference helper rejects invalid sizes and underflow to make hypothetical maps safe to consume in tooling. A returned result is a synthetic calculation.

| Order | Koriki site | Instruction-derived operation |
|---|---|---|
| RAM | `0x05003f84`, `0x05007578` | Accept AFI RAM bytes from `0xb4060300` through getter `0x050042dc` if at least `0x800000`, else use `0x1f000000`. Usable top is zero plus the effective size; the observed board-top hook reads it back unchanged. |
| Align / page tables | `0x050072ac`, `0x050072c4` | `top = align_down(top, 0x1000)`. `tlb = align_down(top − 0x4000, 0x10000)`. The TLB length is `0x4000`. |
| Monitor | `0x05007304` | `dest = align_down(tlb − (bss_end − linked_base), 0x1000)`. Start the lower reservation cursor at `dest`. |
| Allocator | `0x05007334` | `heap = dest − 0x2040000`. |
| BD and GD | `0x050074c0`, `0x05007350` | Reserve and zero `0x50` bytes for BD if absent, then reserve `0xa8` for new GD. |
| Control FDT | `0x0500736c` | If present, subtract `align_up(be32(fdt + 4) + 0x1000, 32)` and save the result as the new FDT pointer. |
| Stacks | `0x050075b8 → 0x05003a68` | `irq_cursor = align_down(cursor − 16, 16)`. Save it to GD+0x3c. `sp = align_down(irq_cursor − 0x1400, 8) − 16`. |
| State copies | `0x05007404`, `0x050073d8` | Copy the padded control FDT and publish its pointer. Set `reloc_off = dest − 0x05000040` and copy GD to the new allocation. |

The inspected reserve hooks between these steps are no-ops. This list establishes the checked initializer sequence. Additional runtime allocations, framebuffer use and DMA objects still require tracing individual drivers. The runtime malloc initializer at `0x05007854` passes the same arena start and size to `0x050131f0`, which stores begin/end/break and zeros the interval. In the bounded MMC harness a separate bump allocator supplies malloc/calloc.

For explicit illustrative inputs `top=0x10000000`, `bss_end=0x050ea384`, default `fdt_totalsize=0x3f9c` and no preexisting BD, the reference gives `dest=0x0ff05000`, heap start `0x0dec5000`, BD `0x0dec4fb0`, GD `0x0dec4f08`, control FDT `0x0debff68` and startup SP `0x0debeb40`. These values depend on reaching these instructions with those inputs. The isolated instruction controls use a separate synthetic top below the loaded monitor and exercise arithmetic helpers only.

## Relocation

At `0x05003760`, compute `delta = r0 − 0x05000040`. If zero, the routine returns immediately. Otherwise it copies 8 bytes per iteration until the incremented source pointer reaches or exceeds the copy bound. The Koriki copy span is `[0x05000040, 0x050a0790)`. The December copy span ends at `0x050a05cc`, four bytes shy of the final transfer boundary. The extra word is the first relocation record's location field. Its destination lies in the BSS overlay, which is covered by the later clear loop on the continuing path.

The relocation walk reads pairs `{r_offset, r_info}` up to an exclusive end literal. It tests the low byte of `r_info`. For type 23 (`R_ARM_RELATIVE`) it adds the delta to the patch address and to the copied word there, both modulo 2³². Other types would be skipped by the routine. All records present have type 23 with zero symbol index. For Koriki the table occupies `[0x050a0790, 0x050ad5e0)`. The BSS clear uses relocated border literals for `[0x050a0790, 0x050ea384)`, and an adjusted literal supplies the runtime entry. The table serves as source-side metadata and its linked interval overlays the destination BSS.

At link time the embedded control tree starts exactly where the table ends. Its separate padded pre-relocation copy is how the runtime can keep using it while the destination BSS overlays that coordinate. `fdtcontroladdr` can override the source pointer. The padded copy extends `0xf80` bytes past minimum sector rounding in Koriki and `0xf4c` in the December images. The live loader transfers an extra sector in both families, leaving `0xd80` and `0xd4c` bytes from unknown DRAM. The continuous evidence distinguishes these bytes from media padding and verifies the pre-relocation copy and its sensitivity to unknown source bytes. Relocation copy and cache visibility remain open. [Transfer and padding measurements](../reports/uboot-pre-relocation-reconstruction.md#control-fdt-and-the-extra-loaded-sector)

## Linux FDT and LMB

The startup control FDT and the Linux boot FDT are separate objects. For Koriki the Linux sequence first adds input FDT reservations and processes the initrd. `image_setup_linux` passes its `images+0xc4` LMB to a placement helper at `0x05014fcc`. With `fdt_high=0xffffffff`, the in-place branch requests the old input length plus `0x3000` at `0x0501503c` and updates the header.

At `0x050155a4` the fixup helper frees that earlier LMB entry. The shrink call at `0x050155ac → 0x0500bb94` computes `align_up(off_dt_strings + size_dt_strings + 5*16 + (base & 0xfff), 0x1000) − (base & 0xfff)`. It updates the totalsize and writes the self-reservation at `0x0500bc4c`. The later branch at `0x050155cc` adds `0x80` when both relocated initrd bounds are present. It updates totalsize, requests an LMB reservation of the expanded length at `0x050155e8`, and calls the initrd property/reservation helper at `0x050155f8`. The examined code does not use the LMB return at that last reserve call to qualify the final FDT update.

The Koriki SD2 trace's `0x7000` entry in the FDT's own reservation map follows from the shrink helper. The final `0x7080` header follows from the +0x80 path. This establishes the origin of the observed difference. Actual LMB occupancy, success of the larger reservation under the real layout, Linux consumption of the resulting map and physical consequences remain open. **PR #10 closeout:** the continuous run from checkpoint I settles the first two. The live LMB reserves the full `[0x03800000, +0x7080)`, and the blob's data ends at `+0x6e8f`, so the 0x80 bytes outside the self-reservation are untouched padding (BOOT-048, [handoff evidence](../evidence/firmware/uboot-linux-handoff.json)). Linux consumption and physical consequences remain open.

`bootm` initializes an LMB, adds the environment-selected memory interval, calls the architecture reservation at `0x050038fc`, then calls the board hook. The architecture hook reserves from current SP minus `0x1000` to the end of BD's DRAM bank 0. The existing harness passes a synthetic LMB and bounded scratch interval to Linux fixups. It follows the transfer through cleanup to the kernel entry boundary. It supplies neither the live SP nor the full `bootm` reservation history generated by original startup. [PR #9 replay boundaries](boot-chain-emulation.md) · [Execution handoff](../reports/pr10-research-progress.md)

## Relocated runtime (executed)

The continuous relocation stage executes the routine above on the live startup machine. Koriki SD2 values follow. Other releases and capacities are in the [relocation evidence](../evidence/firmware/uboot-relocation.json) and [report](../reports/uboot-relocation-reconstruction.md).

| Step | Linked site | Runtime site (256 MiB) | Executed behavior |
|---|---|---|---|
| Branch | `0x05003708` | same | `b 0x05003760` with r0 `0x0ff05000`, LR `0x0ff086cc`, SP `0x0debeb40`, r9 `0x0dec4f08` |
| Copy | `0x05003770..0x0500377c` | original image | 82,154 `ldm/stm` pairs move `[0x05000040, 0x050a0790)` to `[0x0ff05000, 0x0ffa5750)` |
| Relocation walk | `0x05003788..0x050037ac` | original image | 6,602 records, read from the source table, each patching `r_offset + delta` with `word + delta` |
| Return | `0x050037b0` | `0x0ff086cc` | `bx lr` enters the relocated continuation |
| Vectors | `0x05003754/58` | `0x0ff08714/18` | VBAR becomes `0x0ff05000`. The seven vector literals were relocated. |
| CPU maintenance | `0x05000340` | `0x0ff05300` | CP15 I-cache invalidate (c7,c5,0), DSB (c7,c10,4) and ISB (c7,c5,4) |
| BSS clear | `0x05003720..0x0500372c` | `0x0ff086e0..0x0ff086ec` | 75,517 zero words over `[0x0ffa5750, 0x0ffef344)` |
| `board_init_r` | `0x050078e0` | `0x0ff0c8a0` | Entered through the relocated `ldr pc` literal with r0 = new GD and r1 = destination |
| Command loop | `0x05004aec` | `0x0ff09aac` | First call from the terminal slot `0x05007644` (runtime `0x0ff0c604`) |

The runtime-cache slot (index 2) writes the 16 KiB page table at `0x0fff0000`, sets TTBR0 to it, sets DACR to `0xffffffff` and enables SCTLR.M and SCTLR.C. Unicorn then translates through the firmware's identity mapping. Physical cache and TLB behavior is not established by that execution. The page table maps every 1 MiB section flat (DRAM sections `0x…c1e`, others `0x…c12`; recorded in [unicorn-read-anomaly.json](../evidence/firmware/unicorn-read-anomaly.json)). The page just beyond 256 MiB is mapped by the early DRAM probe, so reads there are caught only by the explicit read bound.

`gd->env_addr` (GD+0x24) is set before relocation to the linked `default_environment` at `0x0507901f` and is not adjusted, because the vendor configuration does not define `CONFIG_SYS_EXTRA_ENV_RELOC`. During the environment-init slot, `env_get_char` therefore reads the default environment text from the original image. The original image must remain intact until that slot completes. The relocation itself leaves no other observed read or execution in the original image.

The runtime heap initializer clears all `0x2040000` bytes of the arena with original stores before the first allocation. The SVC stack grows into memory below the reserved SP. The largest observed depth comes from the environment-init slot's 128 KiB on-stack read buffer.

### Allocator observations and memory ownership (corrective review)

The runtime executor observes `malloc` and `calloc` entries and returns only. Its evidence distinguishes the *reserved arena* (`[heap, monitor)` from the `board_init_f` arithmetic), the *initialized arena* (after the original `mem_malloc_init` clear), *observed requests* and *observed results*, the *requested size* (without chunk headers or alignment), and the *observed request high-water mark*. U-Boot's `calloc` calls `malloc` internally; that nested call is recorded with `depth` and `nested_in` and is not counted as a second request. No live-allocation map exists: `free`, `realloc`, `memalign`, dlmalloc chunk headers, bins and the top chunk are not observed. An address below the high-water mark is not thereby part of a live allocation, and an address above it is not thereby out of the allocator's reach. The framebuffer (`0x0fc00000`) and kinfo (`0x0fb00000`) lie inside the reserved arena at 256 MiB. That is an overlapping reservation. A destructive collision with a live allocation has not been demonstrated. The complete merged CPU-store and DMA spans written inside the arena after initialization are in `heap_ownership` for the allocator reconstruction.

### Allocator, display memory and LMB (Part 4)

This supersedes the "not observed" statements of the corrective-review paragraph above; that paragraph is kept as the Part 3 record. [Report](../reports/uboot-memory-ownership-reconstruction.md) · [Layout](boot-memory-layout.md)

* **Allocator.** The allocator is dlmalloc 2.6.6, identical code in all four payloads. The March family has `sbrk 0x05013180`, `mem_malloc_init 0x050131f0`, `malloc_trim 0x05013224`, `free 0x050132f0`, `malloc 0x05013528`, `calloc 0x05013b2c`, `memalign 0x05013c04` and `realloc 0x05013d10`. December is 0x28 lower. The bin array `av_` is at `0x0508a780` and the break at `0x050b4868`. Chunk headers are `{prev_size, size|PREV_INUSE}`, with 8-byte alignment and a 16-byte minimum.
* **Live state at I.** Live allocations, free chunks, bins, the top chunk and the break are decoded and reconcile exactly with the observed operation history on all ten references.
* **Correction to the Part 3 count.** The 126 Koriki SD2 "outer requests" include 5 `memalign`-internal and 3 `realloc`-internal `malloc` calls. The high-water mark `0x0f2c9c40` belongs to a 10 MiB buffer freed and trimmed in slot 19; the break at I is `0x0e8c8000`.
* **Display.** kinfo `= ram_size − 5 MiB` (slot 8). The framebuffer is `DMM size (floor 256 MiB) − 4 MiB`, cleared by `memset(0x0fc00000, 0, 0x12c000)` in slot 19. Both are inside the arena above the break, and no allocator mechanism excludes them. Synthetic calls of the original allocator from I can return, clear (`calloc`) and zero (`malloc_trim`) them.
* **LMB.** Continuing from I, Koriki loads `uImage`, ramdisk and DTB and reaches `bootm`. The LMB there is `memory [0, 0x10000000)`, `reserved [SP − 0x1000, 0x10000000)`; `board_lmb_reserve` is empty.
* **Linux entry (PR #10 closeout).** `tools/uboot_handoff.py` continues the same machine through `bootm`, `image_setup_linux`, `cleanup_before_linux` and `boot_jump_linux` to the first kernel instruction (BOOT-047; [layout](boot-memory-layout.md#continuation-to-the-linux-entry-pr-10-closeout)).

### Continuation boundary

After `run()` or `replay()` the runtime observation hooks are removed and a sealing block hook stops any execution before its first block. The inherited loader hooks (`_unmapped`, `_mmio_read`, `_mmio_write` and the others recorded in `inherited_hooks`) stay installed and still route MMIO to the attached models while `rt.h.runtime` is set. Write bounds, beyond-capacity read bounds, DMA commit and the exception trap are *not* active. `Runtime.continuation_contract()` lists this state. `Runtime.release_for_continuation(policy)` first checks the live machine against the final checkpoint record. It then requires a policy that provides `execution-bounds`, `memory-read-bounds`, `memory-write-bounds`, `dma-commit`, `mmio-dispatch` and `exception-trap`, installs it and removes the seal. **Part 3B:** the policy must be a `continuation_policy.ContinuationPolicy`. Declared capability names alone are refused. The runtime builds the enforcing `ContinuationGuard` itself, probes every callback behaviourally, and reverts on any failure (fail-closed). It returns the guard: call `guard.run()`, then `rt.end_continuation()`, which reseals. A guarded continuation from G stopped at H reproduces H's committed machine and trace digests on both families ([corrections](../reports/uboot-runtime-continuation-corrections.md)). For several continuations from one replay, use `checkpoint_branch.branch`.
