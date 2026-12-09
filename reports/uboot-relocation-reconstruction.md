# Continuous U-Boot relocation and runtime initialization

The live machine that ran Boot ROM services, the loader, `app.bin` and U-Boot startup now continues from the pre-relocation checkpoint B. The original firmware performs the relocation branch, the monitor copy, the relocation walk, the relocated continuation, BSS initialization, `board_init_r` and the runtime initialization schedule. Execution stops at the first entry into the command loop. All ten SD0/SD2 reference runs across the five pinned releases reach that boundary under the declared models. [Structured evidence](../evidence/firmware/uboot-relocation.json) · [Tool](../tools/uboot_relocation.py) · [Reference model](../tools/relocation_reference.py) · [Peripheral models](../tools/uboot_runtime_models.py) · [Handoff](uboot-research-handoff.md)

## Method and execution policy

`uboot_relocation.Release` reuses the startup executor through two class hooks added to `uboot_startup.Release` (`execution_type`, `startup_type`). The loader subclass records the handles of the inherited Unicorn hooks while it is constructed. The startup path is unchanged until checkpoint B. Startup evidence regenerates byte for byte apart from the [classification correction](#corrections-and-checkpoint-identity).

At B the transition does the following, in order, without executing an instruction:

1. It checks that the live checkpoint record matches its own digest and the B identity committed in `uboot-startup.json`. It recomputes the full startup machine state and requires equality with the record.
2. It derives the expected handoff independently. The AFI size gives the RAM top. Static literals give the monitor extent, and the source FDT header gives the tree size. `static.reserve_reference` predicts the destination, GD, BD and SP. The live PC, SP, r9, r0 and LR must equal the predictions: `0x05003708`, `0x0debeb40`, `0x0dec4f08`, `0x0ff05000` and `0x0ff086cc` for Koriki 256 MiB. The replacement GD must equal the B copy and must name the destination, delta and BD.
3. It records the inherited extended state digest (see below).
4. It deletes the startup per-instruction and global DRAM read/write hooks by handle and installs the relocation policy:
   - A block hook for execution ranges and the trace.
   - A global DRAM write account.
   - Per-instruction hooks on the 21-instruction relocation routine, the BSS store, the dispatcher call and return, `malloc`/`calloc` and the CP15 sites.
   - Read hooks on the original image and the copied FDT.
   - Explicit beyond-capacity read and write bounds, and a fetch bound in the unmapped handler.
   - The NoC priority page at `0xb0500000`.

Before the relocated return, the policy allows execution only of the branch and the routine at its linked address. Afterwards it allows only the relocated text `[dest, dest + (0x05089274 − 0x05000040))`. Execution in the original image is a `stale-linked-execution` failure, and any other target is an `unexpected-execution-target` failure. No run executed in the original image after relocation.

Unicorn 2.1.4 did not invoke the unmapped-memory callback for a read of an unbacked address after the firmware set SCTLR.M. An earlier version of the out-of-range control therefore continued silently to the command loop. The explicit `[capacity, 0x80000000)` read hook now stops that access. The corrective review reproduced this on firmware: with the read bounds disabled, the control reads `0x10000100` and reaches the command loop. A minimal synthetic MMU fixture does reach the unmapped handler, so the trigger is specific to the firmware state and is not isolated. Since format 2 an edge hook also stops reads that start below capacity and end beyond it. [Corrective review](uboot-relocation-corrective-review.md#emulator-behaviour-established-with-synthetic-fixtures) **Superseded in Part 3B (`RELOC-CORR-009`):** the target page `[0x10000000, 0x10001000)` was mapped by the early DRAM-probe stage, beyond the later capacity, so the read was never unbacked and the MMU is irrelevant; Unicorn reports genuinely unmapped reads with SCTLR.M set. The explicit bound remains required. [Investigation](uboot-runtime-continuation-corrections.md#3-unicorn-read-anomaly-explained)

## Inputs

The five expanded images were acquired with the repository manifest and verified by size and SHA-256. Each run checks the uImage CRCs, the live transfer and the startup identity. The relocation literals are decoded from the routine at `relocate+0x4c..0x58`, the CRT literals at `crt+0x60/0x64` and the `board_init_r` literal at `crt+0x8c`. Nine vendor source files at the pinned `rg35xx-cfw/u-boot_s500` revision ground the peripheral models and the retained environment pointer. They are listed in [uboot-runtime-source-references.json](../specifications/uboot-runtime-source-references.json) and are verified with `uboot_relocation.py sources SRC`.

| Family | Releases | Payload prefix | Copy end | REL end | Linked BSS | Records |
|---|---|---|---|---|---|---:|
| December | stock-221203, stock-221223 | `64c1f45fe80f`, `abafdff1c280` | `0x050a05cc` | `0x050ad3ec` | `[0x050a05cc, 0x050ea1c4)` | 6,596 |
| March/October | stock-230309, stock-20231014, koriki-v1.0 | `e0fdd70d5e6f`, `f71fa81758d9` | `0x050a0790` | `0x050ad5e0` | `[0x050a0790, 0x050ea384)` | 6,602 |

Address conversions for every executable are recorded under `landmarks.address_conversion`. Linked addresses minus `0x40` give the offset in the container at `0x05000000`. The file offset is `linked − 0x05000040 + 0x300040`. The runtime address is `linked + delta (mod 2³²)` inside `[0x05000040, bss_end)`. Relocation `r_offset` values are linked addresses.

## Relocation results

| Release | Medium | Destination | Delta | Copy iterations | Transferred | Extra | Records consumed/written | Mismatches | BSS runtime | BSS stores |
|---|---|---|---|---:|---:|---:|---|---:|---|---:|
| stock-221203 | SD0, SD2 | `0x0ff05000` | `0x0af04fc0` | 82,098 | `0xa0590` | 4 | 6,596 / 6,596 | 0 | `[0x0ffa558c, 0x0ffef184)` | 75,518 |
| stock-221223 | SD0, SD2 | `0x0ff05000` | `0x0af04fc0` | 82,098 | `0xa0590` | 4 | 6,596 / 6,596 | 0 | `[0x0ffa558c, 0x0ffef184)` | 75,518 |
| stock-230309 | SD0, SD2 | `0x0ff05000` | `0x0af04fc0` | 82,154 | `0xa0750` | 0 | 6,602 / 6,602 | 0 | `[0x0ffa5750, 0x0ffef344)` | 75,517 |
| stock-20231014 | SD0, SD2 | `0x0ff05000` | `0x0af04fc0` | 82,154 | `0xa0750` | 0 | 6,602 / 6,602 | 0 | `[0x0ffa5750, 0x0ffef344)` | 75,517 |
| koriki-v1.0 | SD0, SD2 | `0x0ff05000` | `0x0af04fc0` | 82,154 | `0xa0750` | 0 | 6,602 / 6,602 | 0 | `[0x0ffa5750, 0x0ffef344)` | 75,517 |

Ten reference relocations executed 65,996 relocation records in total, and every write matched the independent reference.

**Branch and entry.** The first executed block is the single `b 0x05003760` at `0x05003708`. At C, r0 is the destination, LR is `0x0ff086cc` and r1 is about to receive the linked-base literal `0x05000040`. `subs r4, r0, r1` forms delta `0x0af04fc0`, and the zero-delta `beq` falls through.

**Copy.** The loop copies with `ldm r1!, {sl, fp}; stm r0!, {sl, fp}` and repeats while `r1 < copy_end`. The source read coverage is exactly `[0x05000040, src_end)` and the destination write coverage exactly `[dest, dst_end)`. The copied bytes equal the reference prediction. The source transfer span keeps the hash recorded at B. Destination and source do not overlap in any reference.

**December extra word.** The December nominal copy span is `0xa058c` bytes. The do-while loop transfers `0xa0590`. The four extra bytes are the `r_offset` word of the first relocation record, read from `0x050a05cc` and written to `0x0ffa558c`. That destination is the first word of the relocated BSS. The BSS loop clears it, and the evidence records `extra_copied_word_cleared: true`. The March family copy end is 8-byte aligned and transfers no extra bytes.

**Relocation walk.** Each record is read with `ldm r2!, {r0, r1}` from the source table, which remains intact. The type test uses `and r1, r1, #0xff; cmp r1, #0x17`. All records are type 23 with symbol 0. Each patch reads the copied word at `r_offset + delta`, adds delta and stores it. The observer records `(index, target, original word, written word)` for every store at `relocate+0x44`. The complete ordered write list equals the reference write list. The reference re-implements the routine independently from the static payload bytes and an independently derived destination. The relocated image hash equals the reference, and no write occurs from any other site. `uboot_relocation.py relocations RELEASE` regenerates the per-record table with copied, written and expected words.

**Continuation.** `bx lr` enters `0x0ff086cc`. The live instruction there (`bl relocate_vectors`) is byte-identical to the original at `0x0500370c`. In the relocated text, 5,759 words (March family) or 5,753 (December) differ from the original. Every difference is a relocation write.

## Relocated CPU state, vectors and BSS

| Event | Linked → runtime site | Observed |
|---|---|---|
| VBAR | `0x05003758` → `0x0ff08718` | `0x05000040 → 0x0ff05000` |
| `c_runtime_cpu_setup` | `0x05000340` → `0x0ff05300` | ICIALLU, CP15 DSB, CP15 ISB |
| Vector targets | literals `[0x05000060, 0x0500007c)` | All seven literals relocated into `[0x0ff05000, 0x0ffa5750)` |
| BSS clear | `0x05003720..0x0500372c` | `strlo r2, [r0]` word stores covering the interval exactly, all zero |
| Runtime-cache slot | runtime `0x0ff0c830` | Page table `0x0fff0000` written in full (`0x4000` bytes), TTBR0 `0x0fff0000`, DACR `0xffffffff`, SCTLR `0xc5187a → 0xc5187b → 0xc5187f` (M, then C) |

The 33 recorded CP15 transitions include the D-cache maintenance, TLB invalidation and barrier sequences. Unicorn treats these maintenance operations as coherent emulator behavior. They establish neither physical instruction visibility, cache coherency nor TLB behavior. IRQ and FIQ stay masked. The HYP branch at CPU entry remains unexecuted, and no new HYP evidence was found.

Checks at G:
- BSS bounds come from the relocated literals.
- Alignment is 4, with 75,517 stores (March) and 75,518 (December). The interval is zero and the coverage exact.
- No store falls outside the interval.
- The preceding relocated initialized data equals the reference.
- GD, BD, the copied control FDT and the source relocation table equal their B images.

A BSS seeded with `0xa5` is cleared to zero in both families (`bss-nonzero-sensitivity`).

## Runtime pointers

Every relocation write lands inside the relocated monitor. In Koriki, 5,035 adjusted values point into the code and read-only span below the init tables, 599 into the remaining initialized image, 966 into relocated BSS and 2 to the monitor end. None point outside the monitor. All 28 runtime slots, 35 early slots and 7 vector literals match the independent table prediction and carry relocation records.

The relocated image contains 17 words that look like linked addresses but carry no relocation record. These are candidates only. Dynamic observation found one real retained source-side reference: the environment pointer.

**Retained `gd->env_addr`.** `env_init` (vendor `common/env_mmc.c`) sets GD+0x24 to the linked `default_environment` at `0x0507901f` before relocation. `board_r.c` adjusts it only under `CONFIG_SYS_EXTRA_ENV_RELOC`, which the vendor configuration does not define. After relocation `env_get_addr()` returns `gd->env_addr + index` while `env_valid` is set. During slot 14 (environment init), the relocated `env_get_char_memory` (`0x05012674`) reads 3,322 bytes over `[0x0507901f, 0x05079650)` from the original image, on every reference run. No other original-image read or execution occurs after relocation.

Consequence: the original image interval holding the default environment must stay intact at least until slot 14 completes. The `runtime-out-of-bounds` control moves this pointer beyond RAM at `board_init_r` and stops exactly at the first such read. Memory below the relocated monitor that holds the original image is not free for reuse until then.

## `board_init_r` and the runtime schedule

The relocated continuation loads `board_init_r` through the relocated literal at `crt+0x9c` (`0x050078e0 → 0x0ff0c8a0` in March-family coordinates). It enters with r0 = r9 = new GD, r1 = destination and SP = `0x0debeb40`. Serial initialization sets GD flag `0x100`. The original dispatcher executes all slots. The observer checks every slot pointer, target and `r7` against the independent relocated table before `blx`.

| Slot | Linked target | Label (analyst) | Executed effect (Koriki SD2) |
|---:|---|---|---|
| 0, 3, 4, 6, 9, 10, 15, 24 | various | no-ops and small hooks | Return 0 within a few blocks |
| 1 | `0x05007880` | relocation flags | GD flags `0x100 → 0x301` |
| 2 | `0x05007870` | runtime cache | Page table, TTBR0, DACR, MMU and D-cache enable |
| 5 | `0x05007854` | runtime heap | `mem_malloc_init(0x0dec5000, 0x2040000)`. 8.45 M blocks clear the whole arena with original stores. |
| 7 | `0x05007844` | serial devices | Serial registration |
| 8 | `0x05003fb8` | board init | kinfo at `ram_size − reserve`, GPIO, PWM pin mux, PMIC init over I2C1, DS power gate |
| 11 | `0x050078a4` | power check | PMIC charger and ADC reads; "battery may not exist", normal OS path |
| 12 | `0x05007824` | MMC | SD0 and SD2 host init; SDHC enumeration on the boot slot; 8 allocations |
| 13 | `0x05007808` | NAND | Returns 0 |
| 14 | `0x050077b4` | environment | Reads both 128 KiB copies (LBA 40 and 296). CRC rejects them and the firmware selects "Using default environment". 79 allocations; deepest stack. |
| 16 | `0x050076c0` | boot flag | "bootmode = 0", "emmc boot" (SD2) or "sd boot" (SD0) |
| 17 | `0x050076b0` | hook | Re-probes the empty SD0 slot ("Failed to find mmc:0") |
| 18 | `0x050214b0` | splash | FAT reads of `boot_logo.bmp.gz` and gamma data ("Fail to load gamma") |
| 19 | `0x05016c8c` | stdio devices | Video hardware init: DS power gate, LCD parameters, PWM lookup, DSS init and framebuffer placement |
| 20 | `0x0501cc60` | display enable (static label "jump-table" superseded) | DE path and layer setup, NoC priority store, panel power/reset GPIO, nv3052c SPI init, PWM backlight |
| 21, 22 | `0x050076a0`, `0x05012ff4` | jump table, console | GD+0x58 set; console init, "In/Out/Err: serial" |
| 23 | `0x05003a9c` | interrupts | GIC distributor and CPU interface enable. IRQ stays masked. |
| 25, 26 | `0x05007670`, `0x05007650` | hooks, network | owl_mac and usb_ether registration messages |
| 27 | `0x05007644` | command loop | First call to `main_loop` at `0x05004aec` (runtime `0x0ff09aac`) = checkpoint I |

Slots 0–26 return zero in every reference run. Slot 27 does not return. The static label "jump-table" for slot 20 is superseded by the executed display work; the actual jump-table setup is slot 21. Both media and all five releases follow the same 28-slot order. Instruction volumes and console text differ:

- **Blocks to I:** December about 11.6–11.7 M, stock 230309 about 11.7–11.8 M, stock 20231014 about 15.2 M, Koriki about 15.9–16.0 M.
- **Network messages:** the December releases and stock 230309 report the illegal MAC `6d:64:69:73:6b:3b` ("mdisk;"). Koriki and stock 20231014 report "Update MAC: 70:61:72:74:20:24" ("part $"). In both cases the MAC bytes are ASCII text. Stock 230309 and Koriki share an identical U-Boot payload, so this difference comes from data read from the card, not from the executable.
- **Panel SPI init:** the line prints 480 (stock 230309 and Koriki), 507 (stock 20231014) and 473 (December).

## Heap, allocations and stack

The heap initializer clears `[0x0dec5000, 0x0ff05000)` completely. The memory record shows write coverage `0x2040000` = arena size. Allocations begin in slot 12. Koriki SD2 records 126 outer `malloc`/`calloc` requests before I, the first being `malloc(32) → 0x0dec5008`. Format 1 counted 136, because U-Boot's `calloc` calls `malloc` internally and each `calloc` was counted twice. Format 2 records those 10 nested calls separately. The evidence lists every call with caller, size, slot, result, result class and nesting. The `heap_ownership` record gives the observed request high-water mark and the complete merged CPU and DMA write spans inside the arena after initialization. It is not a live-allocation map: frees, reallocations and allocator metadata are not observed. A full allocator model, fragmentation and LMB reconstruction remain later work.

The display driver places structures inside the reserved arena:

- **kinfo:** `ram_size − reserve`, which is `0x0fb00000` at 256 MiB.
- **Framebuffer:** vendor `owl_dss.c` sizes memory from DDR controller register `0xb0290028` bits 8–10 as `(index + 1) × 256 MiB`, a floor of 256 MiB. It places the framebuffer at `memory − fb_heap_size`, which is `0x0fc00000` at 256 MiB.

Both addresses lie inside the reserved malloc arena `[0x0dec5000, 0x0ff05000)`. The modeled DMM word is the loader's own store (`0x202c`, index 0). This is an overlapping reservation: display data is placed independently inside memory reserved for the allocator. No collision with a live allocation has been demonstrated, because allocation lifetimes are not observed.

The `heap_ownership` record quantifies it. After arena initialization, `0x12c52c` bytes (Koriki SD2) are stored above the request high-water mark at the time of each store. Of these, `0x12c000` bytes (640 × 480 × 4) come from one site with 307,200 word stores, the framebuffer fill, now listed directly as `[0x0fc00000, 0x0fd2c000)`. The kinfo placement appears as one word store at `0x0fb00300`. The rest are a few hundred bytes of small stores near the arena start. The 128 MiB runs show the same framebuffer store at `0x0fc00000` going beyond RAM. Format 2 lists every merged span, which format 1 truncated to 32.

The highest allocation differs by card content. Koriki and stock 20231014 allocate two 10 MiB buffers: `0xa00098` bytes at `0x0dec7690` in slot 18 and `0xa00000` at `0x0e8c7708` in slot 19. Their high-water mark is therefore `0x0f2c9c40`, about 9 MiB below the framebuffer. The December releases and stock 230309 make no such allocation (high-water `0x0dec7687`). No observed allocation reached the display interval before I. A later allocation or `bootm` placement could.

The SVC stack starts at `0x0debeb40` and reaches `0x0de7e820` (depth `0x40320`, 262,944 bytes) on SD2 and depth `0x4044c` on SD0. The deepest frame belongs to slot 14, whose on-stack 128 KiB environment buffer receives two DMA reads. That memory lies below the reserved SP in RAM that no startup reservation covers. The `0x1410`-byte exception-stack reservation above SP is not used by the SVC stack. Banked IRQ/FIQ SP values are zero at the mode-switch blocks in slot 23.

## Peripheral dependencies

All runtime MMIO accesses are summarized by linked PC, address, width, rule, count and first value. The ordered stream is bound by a digest. No access returns a blanket success value.

| Dependency | Model | Evidence |
|---|---|---|
| UART3 status, timer counter, GPIO window | Inherited startup rules | Startup evidence |
| Firmware-written registers | Register file (last stored value) | Hardware status bits in those registers are not modeled |
| I2C1 `0xb0174000` and ATC2603C at `0x65` | FIFO and command model. Commands complete before the next status read; NACK for absent slaves. The PMIC register file is inherited from the loader. | Executed driver at `0x05021e40..0x050220fc`; vendor `owl_i2c.c` |
| PMIC registers without value | `SYS_CTL1`, `OV_INT_EN`, `CHARGER_CTL1`, `BATVADC` and `WALLVADC` set to 0 | Consumers: a print, read-modify-writes and the ADC readings (firmware then reports no adapter or battery) |
| SD0/SD2 hosts `0xb0230000`/`0xb0238000` | `CTL.TS` start/complete; TM modes 0–5 and 8; `STATE.CLNR` for no card; R1/R2/R3/R6/R7 packing; read-only SDHC card from the verified image in the boot slot (CSD capacity = image size); writes stop | Vendor `owl_mmc.c`, `owl_mmc.h` |
| DMA channel 0 `0xb0260100` | FIFO-to-DDR read only; mode, source and geometry must match the SD transfer; data committed at the next block boundary | Vendor `owl_dma.h` |
| `SPS_PG_CTL` `0xb01b0100` | DS acknowledge bit 13 follows power bit 9 | Vendor `owl_dss.c` |
| NoC priority `0xb0500108` | Write-only page | Vendor `owl_dss.c` "set noc priority" |
| 59 registers first read before any store | Declared reset hypothesis 0, register-global; the consuming sites are observed and recorded, not enforced | GPIO direction/data, MFP_CTL0/1, PAD_ST0, CMU dividers, LCD/HDMI/DE configuration, GIC enables (GICv2 reset values). The HDMI hot-plug bit then reads clear (no cable). |

Unicorn mapping inside an MMIO callback crashed the process when DMA targeted a page the firmware had not yet touched. DMA data is therefore committed at the next block boundary, before any CPU read of the buffer. The DMA also maps pages, so its writes do not appear in CPU write coverage; they are recorded separately under `dma_coverage`.

## Storage and environment

| Medium | Card | Commands | Reads (LBA × blocks) | Firmware decision |
|---|---|---|---|---|
| SD2 (Koriki) | SDC2 backed by the image, SDC0 empty | 48 on SDC2, 12 on SDC0 | 0×1 (twice), 40×256, 296×256, 0×1, 16384×1 (twice), 28688×8, 16434×6, 47104×288, 47392×1, 16384×1, 28688×8 | Default environment; "emmc boot"; boot logo from mmc 1 |
| SD0 (Koriki) | SDC0 backed by the image | 55 on SDC0 | 17 reads | Default environment; "sd boot"; boot logo from mmc 0 |

The two 128 KiB environment copies at LBA 40 and 296 are identical in the image. The firmware rejects them and imports the compiled default environment. No storage write is requested before I. The backing image is opened read-only. Bootloader configuration in the FAT partition (`uEnv.txt`, kernel files) is not read before I.

## Capacity variations

| Capacity | Executables | Destination / delta | Outcome |
|---|---|---|---|
| 128 MiB (single rank) | All four | `0x07f05000` / `0x02f04fc0` | Relocation, BSS and `board_init_r` verified (C–H). Slot 19 then writes the framebuffer at `0x0fc00000` with `memset` (`0x05043d1c` March, `0x05043bd8` December), which is beyond modeled RAM: `out-of-bounds-access`. |
| 512 MiB (two rank) | All four | `0x1ff05000` / `0x1af04fc0` | Command-loop entry |
| 496 MiB AFI fallback in the 512 MiB model | Koriki | `0x1ef05000` / `0x19f04fc0` | Command-loop entry. With the AFI zeroed, the firmware registers no MMC controller ("No MMC card found"), selects "bootmode = 1, produce boot" and skips the display path. |

The 128 MiB result is a conditional firmware defect under a synthetic configuration. The display driver's DMM-derived memory size has a 256 MiB floor and ignores `gd->ram_size`. These capacities are emulator configurations, not confirmed RG35XX parts. The relocation itself is capacity-correct in every case: destination, delta, BSS and pointers follow the AFI-selected top.

## Control FDT padding

Zero, nonzero and mixed patterns seed only the unknown-source bytes after the loader transfer: `0xd4c` bytes in December and `0xd80` in the March family. In both families, every pattern reaches the command loop with an identical block trace, CPU write trace and MMIO trace to the inherited run. Only the copied-padding digest differs.

The firmware reads the copied tree header and 9,826 tree bytes (Koriki), or 9,737 (December), during runtime initialization. It never reads the copied padding, and the copied FDT is unchanged at I. The scope is three deterministic patterns and the schedule through I. Later commands, Linux FDT fixups and physical power-on contents remain untested.

## Failure controls

Koriki unless noted. Classification categories: (1) rejected before original execution, (2) invalid behavior observed in firmware, (3) rejected by a research guard, (4) tolerated by firmware, (5) unresolved.

| Control | Injection | Outcome | Category |
|---|---|---|---|
| `invalid-startup-checkpoint` | Expected B identity replaced | Rejected at the policy transition | 1 |
| `incorrect-predecessor` | Runtime predecessor identity replaced | Rejected at the policy transition | 1 |
| `incorrect-delta`, `invalid-destination`, `insufficient-memory` | r0 at C = dest + 0x1000, inside the heap, or RAM top − 64 KiB | Rejected at C before the routine runs | 1 |
| `incorrect-continuation` | LR at C = unrelocated `0x0500370c` | Rejected at C | 1 |
| `zero-delta` | r0 = linked base | The original `beq` exits without copying. LR names an unmapped, uncopied page; stopped before the return. | 2 |
| `relocation-overlap` | r0 = linked base + 0x1000 | Forward copy over its own source. The result matches the sequential-overlap reference (not `memmove`). Stopped before fixups. | 2 |
| `relocation-unsupported-type` | Record 100 type 2 | Firmware skips it; the word stays linked (18 candidate unrelocated words) | 4 |
| `relocation-symbol-index` | Record 100 symbol 5 | Firmware applies it (low byte only); flagged by the reference guard | 4 |
| `relocation-duplicate-record` (Koriki, stock-221203) | Record 100 = record 99 | Firmware adds delta twice to one word and leaves the other linked. The write set equals the duplicate-aware reference. | 2/4 |
| `relocation-table-bounds` | End literal + 8 | Firmware reads the FDT header as record 6602, type 0, and skips it | 4 |
| `relocation-misaligned-target` | Record 100 `r_offset` + 2 | Guard stops before the original `str`; 100 writes done | 3 |
| `relocation-outside-image` | Target in linked BSS overlay | Guard stops before the store | 3 |
| `relocation-outside-memory` | Target beyond RAM | The original `ldr r1, [r0]` read reaches the RAM bound first; no store attempted | 3 |
| `invalid-bss-boundary` | Relocated BSS end literal + 0x2000 | Guard stops the first out-of-interval `strlo` before it executes | 3 |
| `bss-nonzero-sensitivity` (Koriki, stock-221203) | BSS seeded `0xa5` | Original loop clears every word | sensitivity |
| `incorrect-relocated-pointer` | Runtime slot 5 restored to its linked target after G | Dispatcher check stops before `blx` | 3 |
| `runtime-initializer-nonzero` | Slot 0 result 7 | Dispatcher fails, `board_init_r` reaches `hang()` | 2 |
| `runtime-out-of-bounds` | `gd->env_addr` beyond RAM at H | Stops at the first `env_get_char` read in slot 14 | 3 |
| `unknown-peripheral` | SPS model withheld | `unmodeled-mmio-read` at `0xb01b0100`, linked `0x05004030` | 3 |
| `stalled-peripheral` | I2C1 command-complete never set | The firmware's own timeout ends the transfer, then the PMIC error path reads unmodeled `0xb01600d4` | 5 |
| `instruction-budget` | 2,000 blocks | Stops inside the copy loop (1,998 iterations) | budget control |

No control is counted as a reference run, and none reaches the command-loop boundary except as a reference-equivalent sensitivity case.

## Corrections and checkpoint identity

- **Startup classification.** `uboot_startup` classified the 16-instruction-budget control as "continuous reference under modeled hardware". The classification now accounts for a modified budget. The startup evidence is format 2 with correction `STARTUP-CLASS-001`, which names the historical file digest (`a063f4ae…`) and revision. Only that field, the format version and the correction record changed.
- **Checkpoint state audit.** The historical startup identity binds the CPU core registers, CP15 MIDR/SCTLR/VBAR, SRAM, sparse DRAM pages, MMIO backing, the main register files, GPIO state and history digest, PMIC registers and DDR controller attributes. It did not bind:
  - banked SP/LR/SPSR (and the FIQ r8–r12);
  - the other CP15 registers;
  - the previously-written MMIO set (which changes later read semantics);
  - GPIO samples, log, timing state and window;
  - the PMIC transaction log;
  - loader bookkeeping;
  - pending model events.

  `uboot_relocation.extended_state` adds all of these as a versioned extension. Startup identities are unchanged. `replay_checkpoint(..., expected_extended_sha256)` optionally verifies the extension. A test shows that editing the written-MMIO set leaves the historical identity unchanged and changes the extended digest.

Checkpoints C–I in format 1 (revision `7e53319`) bound the items below. Format 2 adds complete pending-operation identities, the full SD card, PMIC and DMA model state, mappings, loader oracle state and an observer digest. It removes the stopping boundary from the scenario identity and verifies the live machine at replay. [Format 2](uboot-relocation-corrective-review.md#checkpoint-format-and-replay)
- the predecessor digest, the startup B identity, firmware and expanded image, scenario and method;
- the full startup machine digest plus a summary;
- the extended state digest with the CPU record;
- block, write and MMIO trace digests;
- GD/BD bytes, the region map digest, the model state digest and any injections.

Bulky state is bound by digest. No firmware bytes or portable Unicorn context are serialized.

## Reproduction and replay

Prepare `FW` and `SRC` as in the [static reconstruction](uboot-static-reconstruction.md#reproduction). For the runtime pins, place the vendor files under `SRC/vendor-uboot/`.

```sh
python tools/uboot_relocation.py list
python tools/uboot_relocation.py checkpoints
python tools/uboot_relocation.py --firmware-dir FW run koriki-v1.0 sd2-reference
python tools/uboot_relocation.py --firmware-dir FW run koriki-v1.0 sd2-reference --through relocated-bss-cleared
python tools/uboot_relocation.py --firmware-dir FW relocations stock-221203
python tools/uboot_relocation.py --firmware-dir FW memory koriki-v1.0
python tools/uboot_relocation.py --firmware-dir FW --jobs 3 evidence
python tools/uboot_relocation.py --firmware-dir FW --jobs 3 check
python tools/uboot_relocation.py sources SRC
ATM_FIRMWARE_DIR=FW python -m unittest tests.test_uboot_relocation -v
ATM_FIRMWARE_DIR=FW ATM_RELOCATION_FULL=1 python -m unittest tests.test_uboot_relocation -v
```

A full build executes the 50 historical scenarios plus the corrective control `relocation-copy-bound`. Long runs take about five minutes each and use about 430 MiB. `check` always executes afresh and never reads a cache. `evidence --cache DIR` stores content-addressed entries, and `evidence --cache DIR --resume` admits only entries whose complete input manifest (formats, pinned image hash, scenario, startup evidence, source pins, hypotheses, dependencies, implementation fingerprint) matches. Format-1 `RELEASE__SCENARIO.json` files are never read. [Cache identity](uboot-relocation-corrective-review.md#issue-resolution-ledger)

To resume a stopped machine:

```python
import uboot_relocation as reloc
with reloc.replay(FW, 'koriki-v1.0', 'sd2-reference', 'command-loop-entry', expected_sha256) as (rt, record):
    rt.h          # live loader: rt.h.uc, rt.h.reg(), memory, MMIO and GPIO models
    rt.sd, rt.dma, rt.i2c, rt.pmic, rt.sps   # live runtime peripheral models
    rt.regions, rt.allocations, rt.slots     # region map, observed allocator calls, executed schedule
```

Take `expected_sha256` from `releases.<release>.scenarios.<scenario>.checkpoints.<name>.sha256` in the evidence. The replay re-executes the verified full chain, rejects a different identity and verifies that the yielded live machine equals the record. The runtime hooks are removed after `run()` and the machine is sealed. A follow-up experiment calls `rt.continuation_contract()` and then `rt.release_for_continuation(policy)` with a policy that provides execution, read and write bounds, DMA commit, MMIO dispatch and an exception trap. It then continues from `rt.h.reg('pc')`.

## Limits

Successful emulation establishes software behavior under declared models. It does not establish physical CPU cache, TLB or branch-predictor behavior, interrupt behavior, PMIC rails, SD electrical behavior, display output or DRAM correctness. OBS-001 remains evidence of the running SD2 system and its kernel-visible memory. It does not validate these runtime models. The display, PMIC and reset hypotheses are documented choices. The HDMI hot-plug and ADC values steer firmware decisions (no cable, no adapter, no battery). The full allocator, LMB, command interpreter, boot scripts and Linux payload collision audit are outside this assignment.
