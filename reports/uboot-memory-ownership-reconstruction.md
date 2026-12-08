# U-Boot runtime memory ownership, allocator reconstruction and reservation safety (PR #10 Part 4)

Starting revision `c20de2c57e19c7a8d95f3d74687f620c77629a2a` (PR #10 head after Part 3B; unchanged when Part 4 began). PR #9 merge baseline `9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3`. Software emulation of original firmware instructions, static binary analysis, public source and synthetic fixtures only. No hardware interaction.

[Memory layout reference](../docs/boot-memory-layout.md) · [Allocator evidence](../evidence/firmware/uboot-allocator.json) · [Layout evidence](../evidence/firmware/uboot-memory-layout.json) · [LMB evidence](../evidence/firmware/uboot-lmb.json) · [Source pins](../specifications/uboot-memory-source-references.json) · [Handoff](uboot-research-handoff.md)

## 1. Summary

* **Allocator.** All four distinct U-Boot payloads contain the same compiled dlmalloc 2.6.6 (the U-Boot 2015.04 `common/dlmalloc.c`). Eight functions are present, with identical address-normalized instruction fingerprints. Only the literal-pool global addresses differ between the December and March families. `valloc`, `pvalloc`, `mallinfo`, the early `malloc_simple` path and `malloc_bin_reloc` are not linked.
* **Live state.** For all ten release/medium references, every allocator operation between checkpoints H and I was observed through the continuation guard. The guarded run reproduces the committed checkpoint I exactly (machine digest and all four trace digests). The heap decoded at I passes an independent bounded chunk and bin verifier with **zero findings**. It also **reconciles exactly** with the operation history: 104 (March family SD2) or 96–101 live objects. No non-allocator store touched a chunk header, freed memory or chunk padding.
* **Display memory.** kinfo (`ram_size − 5 MiB`) and the framebuffer (`DMM-derived size − 4 MiB`, floor 256 MiB) are placed by display code independently of the allocator, inside the arena above the break. No exclusion mechanism exists in the allocator. In ordinary boots the break at I is 18.2 MiB (March family) or 28.2 MiB (December family) below kinfo, and the March family's transient peak in slot 19 comes within 8.2 MiB of it. **No conflicting allocation or write occurs before `main_loop`**, and the continuation to `bootm`'s LMB set-up adds none either (§8).
* **Reachability (synthetic stress).** Calling the original allocator from a branch of checkpoint I demonstrates the conflict.
  * An allocation can return memory overlapping kinfo and the framebuffer.
  * `calloc` returns 564,402 non-zero framebuffer bytes as "zeroed" memory.
  * `free` lets `malloc_trim` zero the whole active framebuffer.
  * A guard that prohibits the framebuffer stops that write at its first store.
* **Allocator defects (synthetic inputs).** `sbrk` runs `memset` before its range check, and a request of `0x7ffffff0` bytes becomes a negative `sbrk` increment that writes far beyond RAM. `calloc` does not check its product for overflow.
* **Temporal ownership.** A reusable region/lifetime model and an independent interval verifier (`tools/boot_memory_validation.py`) classify every relationship. These classes are temporal reuse, containment, overlapping reservation, allocator reachability, concurrent overlap, unknown ownership and out-of-bounds. The verifier also classifies every observed CPU store and DMA write.
* **LMB.** Original instructions continued from I reach `bootm`'s LMB set-up on both families, under the declared storage models. Koriki loads `uEnv.txt`, `uImage`, `ramdisk.img` and `kernel.dtb` first. The initial LMB is `memory [0, 0x10000000)` with one reservation `[SP − 0x1000, 0x10000000)`. An analytical `lib/lmb.c` model agrees with it and with 18 isolated original-instruction LMB cases.

## 2. Method and evidence classes

| Class | Used for | Never used for |
|---|---|---|
| Original firmware execution under declared models | Every allocation, display, stack, DMA and LMB result in the evidence | — |
| Static binary analysis | Function discovery, fingerprints, global roles, display anchors | Claims about executed paths |
| Source correspondence (pinned vendor tree `rg35xx-cfw/u-boot_s500@0a557e37`) | Names, struct extents (kinfo `0x388`), intent | Replacing an instruction-backed fact |
| Analytical verifiers | Independent checks: chunk/bin verifier, LMB model, interval verifier | Reference execution (never substituted) |
| Synthetic stress | Allocator reachability of display memory, request-size defects | Statements about ordinary boot |
| Synthetic sensitivity | HDMI hot-plug present | Physical HDMI behaviour |

All experiments start from a **verified replay** (`uboot_relocation.replay`) of a committed checkpoint and run original instructions under a `ContinuationGuard`, with every bound active: execution, read, write, DMA, MMIO dispatch, exceptions and budget. Research observers are installed only through `ContinuationPolicy.observers` and the new `dma_observers`. No hook is added to the emulator outside the guard. The relocation evidence (`05a085fc…`) is unchanged and was not regenerated.

## 3. Static allocator reconstruction (WP 4.1)

`tools/uboot_allocator.discover` anchors on the `malloc`/`calloc` entries that `uboot_relocation.allocator_entries` derives from the MMC driver. Each step is checked, never guessed:

1. **`sbrk` and `free`.** `malloc` calls exactly two functions. `sbrk` is the short one that returns `mvn r0, #0`, and `free` is the other.
2. **`mem_malloc_init`.** It is the unique sequence of three bound stores followed by `b memset`.
3. **`malloc_trim`.** It is `free`'s unique tail branch.
4. **`memalign` and `realloc`.** These are the two functions that tail-branch to `malloc`. `memalign` divides through the AEABI helper (`blx`), and `realloc` copies (`memcpy`).

Linked addresses (March family `e0fdd70d…`/`f71fa817…`; December family `64c1f45f…`/`abafdff1…`). Relocated address = linked + `gd->reloc_off` (`0x0af04fc0` at 256 MiB for both families):

| Function | March family | December family | Instructions | Role (source correspondence) |
|---|---|---|---|---|
| `sbrk` | `0x05013180` | `0x05013158` | 25 | memset first if increment < 0, then `new < start \|\| new > end` → `-1` |
| `mem_malloc_init` | `0x050131f0` | `0x050131c8` | 10 | store start, end, brk; tail `memset(start, 0, size)` (`CONFIG_SYS_MALLOC_CLEAR_ON_INIT`) |
| `malloc_trim` | `0x05013224` | `0x050131fc` | 48 | page-granular release of the top chunk through `sbrk(−extra)` |
| `free` | `0x050132f0` | `0x050132c8` | 139 | coalesce backward/forward, top merge, `trim_threshold` test, bin insertion |
| `malloc` | `0x05013528` | `0x05013500` | 377 | exact/small bins, last remainder, binblocks scan, inlined `malloc_extend_top` |
| `calloc` | `0x05013b2c` | `0x05013b04` | 53 | `malloc(n * size)` (no overflow check), clears only up to the old top size (`MORECORE_CLEARS`) |
| `memalign` | `0x05013c04` | `0x05013bdc` | 67 | `alignment <= 8` → `malloc`; else over-allocate, split leading and trailing parts and `free` them |
| `realloc` | `0x05013d10` | `0x05013ce8` | 302 | `NULL` → `malloc`; in-place growth into the next or top chunk; else malloc+memcpy+free |

Globals (March family; December family in the evidence). `av_` and `sbrk_base`/`trim_threshold` are initialized data relocated by `R_ARM_RELATIVE` records; the others are BSS cleared at G.

| Global | Linked | Role |
|---|---|---|
| `av_[258]` | `0x0508a780` | `av_[1]` binblocks bitmap, `av_[2]` top, bin *i* header at `av_ + 8i` (fd `+8`, bk `+12`). At link time every bin is self-linked (verified). |
| `sbrk_base` | `0x0508ab88` | `0xffffffff` until the first extension |
| `trim_threshold` | `0x0508ab8c` | `0x20000` |
| `top_pad` | `0x050b489c` | 0 |
| `sbrked_mem`, `max_sbrked_mem`, `max_total_mem` | `0x050b4870`, `0x050b486c`, `0x050b4864` | statistics (`mmapped_mem` folded away: `HAVE_MMAP 0`) |
| `mem_malloc_start`, `_end`, `_brk` | `0x050b48a0`, `0x050b4898`, `0x050b4868` | arena bounds and break |

Chunk format (binary-supported): `prev_size` at +0, size at +4 with bit 0 `PREV_INUSE` and bit 1 `IS_MMAPPED`, user memory at +8, `fd`/`bk` at +8/+12 when free. `SIZE_SZ = 4`, alignment 8, `MINSIZE = 16`. `request2size(n) = max(16, (n + 11) & ~7)`, and requests with bit 31 set are refused (`cmp r0, #0; blt`). Small bins are exact below `0x1f8`, and `bin_index` uses the six-range formula at `0x050135c4`. An in-use chunk's usable size extends 4 bytes into the next chunk's `prev_size`. `malloc_extend_top` asks `sbrk` for `nb + top_pad + 16`, rounded to 4 KiB once `sbrk_base` is set.

Not identified because they are not present: `valloc`, `pvalloc`, `malloc_usable_size`, `malloc_stats`, `mallinfo`, `mallopt`, `malloc_simple`, `malloc_bin_reloc`. Unresolved: none of the allocator entry points; callers that reach the allocator only through function pointers were not enumerated statically (the live observer covers every executed call).

The analytical side (`request2size`, `bin_index`, `extend_top_size`, `trim_extra`, `Arena`, `verify`, `reconcile`) is written from the layout, not from the observer. It walks chunks and bins with explicit step bounds and never dereferences an unchecked size or pointer. It reports 28 kinds of inconsistency. Firmware-free negative controls show detection of: invalid size, footer mismatch, back-link, foreign node, top/break, `sbrked_mem`, wrong bin, duplicate membership, cycle, adjacent free chunks, missing binblock bit, in-use chunk in a bin, and walk bounds.

## 4. Live allocator reconstruction (WP 4.2)

**Observation.** `uboot_memory.lifetime_run` replays committed H, then continues to I under the guard with these observers:

* code hooks on all eight allocator entries;
* a block hook that matches returns by `(LR, SP)`, with tail-call chains returned together;
* runtime-slot hooks;
* a write hook over the arena that classifies every store against the allocator state at that moment;
* SVC-stack, original-image-read, display and DMA observers.

The end state is compared with the committed I record. **All ten references: `reproduced: true`**, so the observers did not perturb execution, and the history is the history of the committed run.

| Release / medium | Outer malloc/calloc/memalign/realloc/free | Live objects at I | In-use bytes | Free chunks | Break at I | Peak `sbrked_mem` |
|---|---|---|---|---|---|---|
| Koriki SD0 | 106/9/7/3/24 | 101 | `0xa022d0` | 4 | `0x0e8c8000` | `0x1406000` |
| Koriki SD2 | 108/10/5/3/22 | 104 | `0xa02460` | 3 | `0x0e8c8000` | `0x1405000` |
| 20231014 SD0 | 106/9/9/3/26 | 101 | `0xa022d0` | 4 | `0x0e8c8000` | `0x140a000` |
| 20231014 SD2 | 108/10/6/3/23 | 104 | `0xa02460` | 3 | `0x0e8c8000` | `0x140a000` |
| 221203, 221223 SD0 | 101/9/0/3/17 | 96 | `0x2280` | 4 | `0x0dec8000` | `0x3000` |
| 221203, 221223 SD2 | 103/10/0/3/17 | 99 | `0x2410` | 4 | `0x0dec8000` | `0x3000` |
| 230309 SD0 / SD2 | 101/9/0/3/17 · 103/10/0/3/17 | 96 · 99 | `0x2280` · `0x2410` | 4 | `0x0dec8000` | `0x3000` |

**Correction to the Part 3 count.** The earlier observer counted 113–127 "outer" `malloc`/`calloc` requests (Koriki SD2: 126). With `memalign`, `realloc` and `free` observed, Koriki SD2 has 108 outer `malloc`, 10 `calloc`, 5 `memalign`, 3 `realloc` and 22 `free`. The 126 earlier "outer" entries are the 108 + 10 plus 5 `memalign`-internal and 3 `realloc`-internal `malloc` calls, which the old observer could not attribute. The high-water mark `0x0f2c9c40` is reproduced, but it is a transient peak: it belongs to a 10 MiB temporary `malloc` in slot 19 (the gzip splash decode buffer at linked `0x0501b2a0`), freed in the same slot. `malloc_trim` then released `0xa02000` bytes through `sbrk(−0xa02000)`, whose `memset` zeroed them.

**Card content, not payload, decides the heap size.** Stock 230309 shares the Koriki payload but uses only 12 KiB of heap. On the Koriki and 20231014 cards the splash path runs `memalign(128, 10 MiB)` (slot 18, live at I) and the 10 MiB decode buffer. On the three 1 GiB stock images it does not.

**Arena writes.** Every non-allocator store inside the arena lands in one of two places. It is either inside the requested range of a live object (511,488 stores on Koriki SD2), or above the break at store time: the display's kinfo `is_valid` store at `0x0fb00300` and the framebuffer clear and fill. No store hit a chunk header, freed memory, padding or untracked heap.

**Return matching.** Tail calls (`memalign`/`realloc` → `b malloc`, `free` → `b malloc_trim`) share `(LR, SP)`. A first implementation popped only the innermost call and left the caller pending, which made every later call look nested. The fix returns the whole chain at once. Every reference now ends with 0 pending calls and an exact reconciliation.

## 5. Framebuffer and kinfo (WP 4.3)

**Placement, executed.**

| Item | Instructions | Value at 256 MiB |
|---|---|---|
| `reserved_size` | linked `0x0501d2cc`: `/reserved/tiny` (gd->ram_size ≤ 512 MiB) `fb_heap_size + kinfo_heap_size` from the control FDT, `<< 20` | `0x500000` (slot 8) |
| `kinfo_init` | `0x0501d334`: `kinfo = GD+0x34 − reserved_size`, stored to `0x050b4dec` | `0x0fb00000` (slot 8) |
| `fb_heap_size` | `0x0501cbbc`: `(((DMM[0xb0290028] >> 8) & 7) + 1) << 28`; node normal above 512 MiB else tiny; `fb_heap_size << 20` | `0x400000` (slot 19) |
| Framebuffer clear | `memset(base, 0, size)` called from `0x0501d0ec` (December `0x0501d0c4`) | `memset(0x0fc00000, 0, 0x12c000)` |
| Active framebuffer | 640 × 480 × 4 bytes (console "img_w = 640, img_h = 480, bpp 4") | `[0x0fc00000, 0x0fd2c000)` |

The control FDT in every payload carries `/reserved/tiny` `fb_heap_size = 4`, `kinfo_heap_size = 1` (MiB) and `/reserved/normal` 8 and 1. kinfo uses the AFI RAM size, but the framebuffer uses the DMM register through a 256 MiB floor. The two calculations therefore disagree below 256 MiB. That is the 128 MiB failure: kinfo `0x07b00000` is inside RAM and inside that run's arena, while the framebuffer clear goes to `0x0fc00000`, beyond RAM.

The kinfo **structure** extent `0x388` (`gamma_info` `0x304` + `cpu_pwm_volt_info` `0x84`, packed) is from source. The only kinfo store observed in boot is `is_valid` at +0x300, consistent with it. The **carve-outs** are 1 MiB (kinfo) and 4 MiB (framebuffer). The 4 MiB framebuffer carve-out `[0x0fc00000, 0x10000000)` also covers the relocated monitor, BSS and page table. U-Boot never writes past the active `0x12c000` bytes. The carve-out is a reservation for the kernel, not a U-Boot buffer.

**Protection.** No protection mechanism was found in the allocator. The arena is `[heap, monitor)` and the break and bins never exclude display memory. No preallocated chunk covers it, and nothing in the allocator refers to kinfo or the framebuffer. In observed boots the break stays below kinfo. That is an observed property of the executed paths, not a guarantee.

**Controlled stress experiments.** 18 experiments per family run in process branches of one verified replay of I. Each calls the original allocator through a documented harness: AAPCS arguments in r0–r3, LR set to the I PC (a guard stop address, never executed), live SP and r9. Callee-saved registers are checked after each call (all preserved), and every injected register is recorded. The parent verified against I before and after every branch.

| Experiment | Koriki SD2 result | Classification |
|---|---|---|
| `malloc(0)`; small free/reuse; coalescing | 24-byte exact-fit chunk (no split below `MINSIZE`); same address reused; two freed 0x108 chunks coalesce and serve `malloc(0x200)` | allocator controls |
| Largest fit `n = end − brk − 20` | returns `top + 8` as predicted, break reaches exactly `0x0ff05000`; `n + 1` → NULL, break unchanged | boundary contact with the relocated monitor; disjoint |
| `malloc(K − top − 8)` | requested range ends exactly at kinfo; malloc writes the new top header at `0x0fb00004` | **demonstrated allocator metadata write into kinfo** (synthetic) |
| then `calloc(1, 0x388)` | returns `0x0fb00008`; 230 stores clear kinfo (contents changed) | **demonstrated conflicting write** (synthetic) |
| then `memalign(1 MiB, 4 KiB)` | returns `0x0fb00000` exactly | demonstrated overlapping allocation |
| `realloc` across kinfo | grows in place to `0x0fb00f00` | demonstrated overlapping allocation |
| `malloc(fb_end − top − 8)` then `free` | range covers kinfo and the framebuffer; `free` → `malloc_trim` → `sbrk(−extra)` → `memset` zeroes kinfo's 1 MiB and all 1,228,800 framebuffer bytes (564,402 non-zero → 0) | **demonstrated conflicting write** (synthetic) |
| `calloc(1, same size)` | returns 564,402 non-zero bytes: the extension beyond the old top is assumed zero (`MORECORE_CLEARS`) | demonstrated contract violation |
| same as two rows up, framebuffer prohibited | guard stops `prohibited-write` at `0x0fc00000`, store committed by Unicorn semantics; kinfo already cleared | attempted conflicting write, stopped |
| `malloc(0xffffffff)`, `malloc(0x80000000)`, `memalign` huge | NULL | controls |
| `malloc(0x7fffefe0)` | NULL (positive increment fails the range check) | control |
| `malloc(0x7ffffff0)` | `sbrk(0x80001000)` is negative: `memset` from far above RAM; guard stops `out-of-bounds-access` (not committed) | **firmware defect, attempted out-of-bounds write** (synthetic) |
| `calloc(0x10000, 0x10001)` | product wraps to `0x10000`; a `0x10008` chunk is returned | demonstrated missing overflow check |
| Fragmentation | freed 4 KiB holes serve a 2 KiB request but not a 6 KiB one | allocator control |

The December family gives the same classes, at its own addresses. Its framebuffer content differs: calloc returns `0xb400` non-zero bytes.

**These conflicts are synthetic.** They show what the allocator will do if code asks for enough memory. They do not show that the retail device does this. During ordinary boot through `bootm`'s LMB set-up no allocation reaches kinfo (§8).

**Capacity and HDMI.** See the [layout reference](../docs/boot-memory-layout.md#capacity-and-display-sensitivity).

* At 512 MiB the relationship is the same at `0x1fb00000`/`0x1fc00000`.
* At 128 MiB the framebuffer clear goes out of bounds.
* The 496 MiB fallback reaches I without placing a framebuffer. The reason it skips the display path is not established.
* With HDMI hot-plug present (a synthetic override applied after the verified replay of H), both families end in slot 19 at an unmodeled read of `0xb0178020` before any framebuffer is placed. Allocator state up to that boundary is consistent.
* **Correction:** earlier Part 3B text gives this address as `0xb0170020`. The committed hypothesis-audit evidence and this run both record `0xb0178020` (I2C2 FIFO status). Modeling the HDMI DDC transaction is outside Part 4.

## 6. Temporal ownership (WP 4.4)

`uboot_memory.ownership_map` turns each lifetime run into regions with these fields:

* identity, interval, kind and owner;
* parent;
* lifetime as boundary points (`TIMELINE`), with allocator sequence numbers for ordering inside a slot;
* evidence class and purpose.

Observed accesses come with it. `boot_memory_validation.verify` is independent of the observer. It recomputes every overlap with half-open arithmetic and an empty-interval rule. It also handles containment chains, concurrency (an unknown end is open, never "ended"), capacity and the 32-bit boundary.

* **Regions.** 153–184 per reference: static U-Boot regions, every heap object with its lifetime, free chunks, top and above-break space, display carve-outs and structures, the SVC stack, and every DMA destination.
* **Findings.** None (no malformed region, no parent escape). Every observed access is `owned`, with authorization established over its complete interval (§10).
* **Relations.** Heap objects show `temporally-valid-reuse`. Arena versus display gives `overlapping-reservation`. Above-break space versus kinfo and the active framebuffer gives `potential-allocator-reachability`. The framebuffer carve-out versus the monitor, BSS and page table gives `overlapping-reservation`. No `concurrent-overlap` remains. A DMA transfer's lifetime ends at the next allocator event, because model completion is immediate. A first version ended it at the slot's end, which made 2–4 transfers per March-family reference appear concurrent with later reuse of their buffer. Fixing this was a derived-document change, reassembled from the same campaign results.

**Stack.**

* The SVC stack starts at `0x0debeb40` and reaches `0x0de7e820` (Koriki SD2) in slot 14. Its two deepest frames are two 128 KiB on-stack environment buffers, filled by SD DMA at `[0x0de7ea80, 0x0de9ea80)` and `[0x0de9eac0, 0x0debeac0)` (primary and redundant copies).
* That memory is owned by no other component during the slot. It is below every reservation, and its lifetime ends with slot 14's return.
* At I, `interrupt_init` has set the banked stacks: IRQ SP `0x0debff4c` and FIQ SP `0x0debef4c`, both inside the `0x1410`-byte exception reservation. The FIQ stack has `0x40c` bytes before it would meet the SVC stack's start.
* No interrupt was taken in any run. This says nothing about the safety of interrupt paths, which were not executed.

**Original image.**

* `gd->env_addr` is still `0x0507901f` at I.
* After relocation, only `[0x0507901f, 0x05079650)` is read (3,322 reads, slot 14). From H to I nothing executes in, and nothing else reads, the original image.
* At I a scan of GD, BD, relocated data, relocated BSS and every live heap object finds 31–36 words that hold original-image addresses. Large objects, including the 10 MiB splash buffer, are scanned in full in 1 MiB pieces. Relocated text, the stack, display memory and the unallocated arena are not scanned. That includes the `gd->env_addr` word. Two BSS words written at run time (`0x0507b447`, `0x0502c858` on Koriki) are the strongest candidates. Their writers are not established.
* The original image is therefore **not** classified as reusable. Its lifetime end is open.

**DMA.**

* The guard's new `dma_observers` see every pending transfer after the guard has decided on it. They cannot alter or suppress it. Prohibited ranges apply to DMA as before.
* Koriki SD2 commits 16 DMA transfers between H and I:
  * stack buffers (environment, MMC probe);
  * heap buffers (FAT cluster `memalign(64, 3072)`, the splash file into the splash buffer);
  * a 4 KiB static FAT buffer at `0x0ffcb100` in BSS.
* Each transfer is checked against a buffer established independently of the transfer: an allocator object live at the commit clock, the SVC stack at or above the SP recorded at commit, or the relocated BSS. The BSS case is a static driver buffer whose identity is not itself established. All fit entirely inside such a buffer. Completion is immediate in the model (declared timing limitation).

## 7. Guard extensions and performance

Part 4 adds four guard extensions, all firmware-free tested:

1. **`dma_observers`.** These observe DMA decisions and cannot bypass them.
2. **`ContinuationGuard.resume()`.** It continues only after a clean `continuation-boundary` and never after a violation, exception or budget stop. It is used by the call harness.
3. **Maintenance stops.** The block hook makes the same stop as the reference block hook and coalesces newly mapped DRAM pages (`dram_backing`). This only applies to uncounted runs.
4. **Hidden stopped blocks.** Block observers do not see a block the guard stopped.

The coalescing stop matters for cost. The H→I continuation maps the 8,256 heap pages one by one. Without coalescing, Koriki SD2 took 15 min 56 s; with it, 1 min 48 s (n = 1 each, same host, 4 CPUs). Both produced byte-identical results, and both reproduce committed I. The relocation reference path is unchanged.

## 8. LMB (WP 4.5)

**Static.** `tools/uboot_lmb.discover` finds `lmb_init` by its unique store sequence and checks its results against the PR #9 landmarks (no mismatch):

* The routines `lmb_add`, `lmb_free`, `lmb_reserve`, `__lmb_alloc_base`, `lmb_alloc_base`, `lmb_alloc` follow it, with the static `lmb_add_region`.
* `board_lmb_reserve` is the weak default `bx lr` in every payload.
* `lmb_is_reserved` was not located (no caller on the examined paths).

Layout: `struct lmb { lmb_region memory @0, reserved @0x50 }`, region `{cnt, size, property[9] {base, size}}`, 32-bit `phys_addr_t`, `MAX_LMB_REGIONS = 8`.

**Analytical model.** `uboot_lmb.Model` implements the pinned `lib/lmb.c` with 32-bit arithmetic:

* No overlap merging: a contained or partial reservation is inserted as a separate entry.
* Adjacency coalescing only with the first adjacent region, plus one neighbour merge.
* An exact duplicate returns 0.
* Insertion fails with −1 at 8 entries, even though the array has 9 slots.
* `lmb_free` splits.
* Allocation is top-down below `max_addr`, stepping below each overlapping reservation.
* Adjacency is computed modulo 2³².

**Isolated original-instruction experiments (synthetic inputs).** There are 9 cases per family: disjoint, adjacent, duplicate, contained, bridging and partial overlaps, outside banks, wrap, exhaustion, free cases, allocation with alignment, failure and `max_addr`, two banks, and a bootm-equivalent sequence on the live SP and BD.

Each runs on LMB storage obtained from the firmware's own `malloc`. After every step the table and return value are compared with the model. Every step agrees on both families.

**Live continuation from I.** `uboot_memory.main_loop_run` continues original instructions from the verified I under the guard. It stops after `bootm_start` has called `lmb_init`, `lmb_add`, `arch_lmb_reserve` and `board_lmb_reserve` (static landmark `arch_lmb_reserve_call + 0xc`).

* **Koriki SD2** (629,591 blocks):
  * `boot from emmc card`; `uEnv.txt` (121 bytes) loaded and `uenvcmd` run; `boot.scr` absent.
  * `uImage` (5,541,472 bytes, DMA to `0x7fc0`), `ramdisk.img` (3,818,481 bytes, to `0x01ffffc0`) and `kernel.dtb` (28,111 bytes) read through the verified SD backing.
  * Then `bootm`.
* **Stock 221203 SD2** (269,191 blocks): reaches the same boundary after GPT errors, without loading files. The acquired 1 GiB image is shorter than the card its GPT describes (`last_usable_lba 0x7347fde`). That is an input property, not a hardware observation.
* **Ownership through the continuation.** The observer is seeded with the H→I object history (126 objects, 104 live on Koriki), which reconciles with the heap decoded at I.
  * Every arena store is classified over its full extent; all are `allocator` or `user-live`.
  * At the boundary the heap has no integrity finding and reconciles exactly with the carried-forward history: 300 live objects on Koriki, 287 on stock 221203.
  * DMA destinations are classified at commit time:
    * Koriki: 11 into live heap objects, 14 into the stack at or above SP, 5 into the relocated BSS.
    * Koriki: 3 outside every U-Boot structure, namely `uImage`, ramdisk and DTB at their environment-selected load addresses. Since the PR #10 closeout (§12) they are accepted only inside the extents declared by the independent PR #9 environment model (`expected-payload:<file>`), and every other destination is `unexpected-dma`.
    * Stock 221203: 10, all into the stack.
* **LMB at the boundary.** It is `images + 0xc4` (`0x0ffa5dc4`, relocated BSS). `memory = [0, 0x10000000)`, `reserved = [0x0debd4b8, 0x10000000)` = `[SP − 0x1000, bank-0 end)`. The analytical replay of the observed `lmb_add`/`lmb_reserve` arguments gives the identical table.

**Contract for Part 5.**

* The LMB reserves everything above the `bootm` stack minus 4 KiB: monitor, heap, display, page table and control FDT. It reserves nothing below it.
* Allocator ownership and LMB ownership are not equivalent. The LMB has no record of individual heap objects, the splash buffer, kinfo or the framebuffer. It covers them only because they lie above SP.
* Stack growth below `SP − 0x1000` after `arch_lmb_reserve` is not covered. Part 4 observed 257 KiB of stack depth in slot 14, which is dead by then.

## 9. Validation and evidence

| Evidence | SHA-256 |
|---|---|
| `evidence/firmware/uboot-allocator.json` | in `specifications/research-validation-dependencies.json` (`evidence_digests`) |
| `evidence/firmware/uboot-memory-layout.json` | same |
| `evidence/firmware/uboot-lmb.json` | same |

The three documents are assembled by `uboot_memory.py evidence CAMPAIGN` from one fresh, identity-bound campaign (format 2, two stages) of 22 experiments:

* 10 reference lifetime runs;
* 4 capacity runs;
* 2 HDMI sensitivity runs;
* 2 stress suites (18 branches each);
* 2 LMB suites;
* 2 main-loop continuations.

The `part4-memory-campaign` obligation (`ATM_MEMORY_FULL=1`) re-executes all of them and requires byte-identical reassembly. Results of each validation run are recorded in the [handoff](uboot-research-handoff.md#part-4-validation).

## 10. Review corrections (after `3945601`)

A review raised seven issues. Each was checked against the code before any change; all seven were real. The corrected checks then surfaced two artifacts of the corrections themselves, which were confirmed and fixed. The Part 4 evidence was regenerated by a fresh, identity-bound campaign (22 experiments, 9 min 59 s).

| # | Issue | Confirmed defect | Correction | Effect on findings |
|---|---|---|---|---|
| 1 | Verifier approved partially unauthorized accesses | `classify_access` returned `owned` when nothing foreign overlapped; it never required coverage and never checked that the writer was live | Authorization is the union of the live writer region and the live regions of the access's owner over the complete interval. Containers (the heap around an object) and operation regions never authorize. New classes: `partially-authorized`, `unauthorized`, `writer-not-live`, `unknown-writer`. Negative tests: partial, gap, crossing, inactive writer, unknown writer, container, self-authorizing operation. | All references: every access still `owned` under the stricter rule |
| 2 | DMA authorized itself | The DMA access named its own `dma-N` region as writer; the parent was chosen from the start address | The DMA region is an operation. The access is attributed to a buffer established independently and checked over the full extent: object live at the commit clock, stack at or above the SP recorded at commit, or relocated BSS. Otherwise it has no writer. | All H→I transfers authorized; 3 main-loop payload loads are outside U-Boot structures (Part 5) |
| 3 | Arena-write classifier saw only the start address; spans lost descending writes | Confirmed: `classify(address, size)` ignored `size`; the merge `span[-1][1] >= address` dropped a lower, non-adjacent store | The complete store extent is split at every class boundary (`crossing:a+b` when classes differ). Spans merge in both directions and are re-merged after sorting. Tests cover descending, interleaved, separated, overlapping and crossing stores. | H→I unchanged: no store outside the ordinary classes |
| 4 | In-place `realloc` rewrote history; events had entry order only | Confirmed | Objects keep versioned extents. An entry/return clock orders acquisition (return), resize (return), release (`free` entry, moving-`realloc` return) and DMA/stores (between ticks). Each version is its own temporal region. | No change in classifications |
| 5 | Main-loop continuation had no ownership checking | Confirmed: fresh `Lifetimes`, no write observer | Seeded from the H→I history, full arena-write classification, heap verification and reconciliation at the boundary, commit-time DMA classification | Clean (§8) |
| 6 | Campaign omitted stress on a fresh directory; resume trusted any file | Confirmed | Two stages (stage 2 consumes verified stage-1 results). Each result is bound to an identity: Part 4 sources, executor fingerprint, committed evidence, acquisition manifest, Unicorn/Capstone, and the stage-1 identity for stage 2. Results are written atomically; failure, stale and older-format records are re-executed. | Campaign format 2 |
| 7 | Retained-pointer scan skipped objects over 1 MiB | Confirmed (`size <= 0x100000`) | Every live object is scanned in full, in 1 MiB pieces; unscanned areas are listed in the evidence | March family: 36 candidates (was 33; 3 inside the splash buffer) |

**Artifacts found by the corrected checks.**
* **DMA clock bound.** The corrected DMA check first marked 3–6 March-family transfers `unauthorized`. A row's `clock` is the next clock value, and the containment test used `released <= clock`. A transfer committed before the buffer's `free` was entered therefore failed to match a live buffer. Transfers are now timed at `clock − ½`.
* **`prev_size` overlap.** The corrected classifier first reported 204 (Koriki) and 187 (stock) main-loop stores as `header-live`. Every one lies in the 4-byte `prev_size` word that dlmalloc lends to the preceding in-use chunk's user range. A regression test pins this: the size field is still `header-live`.

**Earlier claims and their status.** The statements "no non-allocator store touched metadata, freed memory or padding" and "all DMA lands in buffers its requester owns" were made with the start-address classifier and the self-authorizing DMA check. The first was re-established with the corrected checks on all ten references and extended to the command-loop continuation. The second is **revised** in §12: every transfer is contained in a buffer live at the commit, but the requester is not identified, so ownership by the requester is unresolved.

## 11. Limitations

* Emulated behaviour under declared models: reset/PMIC hypotheses, immediate DMA and SD timing, Unicorn coherent memory, no cache or TLB behaviour, no interrupts taken.
* Card contents steer the splash and boot paths. The stock 1 GiB images are shorter than the cards their GPT describes.
* The kinfo structure extent comes from source. The framebuffer carve-out beyond `0x12c000` is never touched by U-Boot.
* HDMI-present ends at an unmodeled I2C2 read (`0xb0178020`) before framebuffer placement. The 496 MiB fallback's missing framebuffer path is unexplained.
* Retained original-image candidates other than `gd->env_addr` are not resolved, and the stack, relocated text, display memory and unallocated arena were not scanned. The original image's lifetime end stays open.
* DMA into the relocated BSS is authorized by the static region, not by an identified driver buffer. Stack DMA is checked against the SP at commit, not against the frame that owns the buffer.
* Stress and sbrk/calloc defects are synthetic. No observed caller makes such requests.
* `lmb_is_reserved` is not located. Kernel loading, initrd and FDT placement were measured in the PR #10 closeout continuation to the Linux entry ([evidence](../evidence/firmware/uboot-linux-handoff.json)); decompression is analytical.

## 12. Closeout review corrections (after `8386dc1`)

An independent review of `8386dc1` raised six findings. Each was checked against the code before any change.

| # | Finding | Verdict and source evidence | Correction | Regression coverage | Effect on conclusions |
|---|---|---|---|---|---|
| A1 | DMA containment treated as ownership | **Confirmed.** `ownership_map` made the containing live object the DMA access's writer and owner, so the verifier returned `owned` from containment alone | Verifier format 2 adds `authorization_basis`. DMA accesses are `containment-only` with `requester: unresolved` and are classified `contained-requester-unresolved`, never `owned`. Containment, liveness and requester authorization are reported separately | `test_containment_alone_is_not_requester_authorization`: a misdirected transfer into another component's live buffer, the same transfer with an established requester (`conflicting`), the owner's own transfer (`owned`), and containment outside any buffer | "Every transfer lands in a buffer its requester owns" is revised to "contained in a buffer live at the commit; requester unresolved". No transfer outside a live buffer was found |
| A2 | Command-loop continuation accepted unexplained accesses | **Confirmed.** Any DMA outside known structures was labelled `outside-u-boot-structures (payload …)` by default. CPU stores below the arena were not observed at all, and `unallocated` arena stores were accepted without a placement check | Expected loads come from the independent PR #9 environment model (address) and the card files (size, digest). DMA is accepted outside live buffers only inside a declared extent. CPU stores below the arena are observed and classified (stack, U-Boot structure, payload, unexplained). Each load is checked for complete coverage and file equality. Stores above the break must lie in the display placement, and guard violations are listed. Everything else goes into `access_check.unexpected` | `CommandLoopAccessCheck`: unexpected DMA, DMA into the arena outside objects, incomplete load, content mismatch, unexplained store, store above the break outside the display placement, write for an absent file, guard violation, bounded observation | Koriki SD2: all four loads complete, three byte-identical to the files (`uEnv.txt` has no pinned digest), `unexpected = []`. Stock 221203 SD2 loads nothing (input property, see §8) |
| A3 | Dependent results bound to identity, not result | **Confirmed.** Stage-2 identities included only the stage-1 *identity*, so a re-executed or edited stage-1 result left stage-2 records valid. Records were not self-verifying | Campaign format 3: each record stores `result_sha256`, verified on load, and stage-2 identities bind the digest of the consumed stage-1 result. Records must have exactly the declared keys and the matching job. Writes stay atomic | `test_identity_binding_failures_and_staging` (malformed JSON, invalid UTF-8, incomplete record, non-dict result, job mismatch, digest mismatch, edited result) and `test_dependents_are_invalidated_by_a_changed_dependency` | None; the evidence was regenerated by a fresh format-3 campaign |
| A4 | Temporal verifier did not check declaration consistency | **Confirmed.** Only spatial parent containment was checked. Parent/child lifetimes, writer-owner consistency, delegation and cross-references were not | Findings `child-starts-before-parent`, `child-outlives-parent`, `operation-as-parent`, `unknown-protected-region` and `malformed-delegation`; access class `writer-owner-mismatch`; explicit `delegates`. An unknown child end under a known parent end is recorded in `lifetime_uncertainties` and never invented | `DeclarationConsistency`, `test_writer_owner_consistency_and_delegation` | None: all ten references have no finding |
| A5 | Truncated observations fed the verifier | **Confirmed (latent).** `by_slot` (64 spans), `read_intervals` (32), the freed-range lookup (last 256) and the guard's violation list (8) were cut silently. In the committed evidence no consumed field was actually truncated | Consumed coverage is complete. Human-readable excerpts are bounded and declared in `arena_writes.bounds`, `written_omitted`, `sites_omitted`, `violation_count` and `call_rows_omitted`. A bounded detail list is itself an `unexpected` entry in the access check | `test_verification_input_is_never_truncated` (more spans than every former bound), `test_old_freed_ranges_are_still_recognised` (300 freed ranges) | None (the H→I rows are unchanged apart from the added bound fields) |
| A6 | Exception-stack metadata said the banked SPs are 0 at I | **Confirmed.** The static purpose text was a constant, while `banked_at_end` records IRQ SP `0x0debff4c` and FIQ SP `0x0debef4c` | The purpose is generated from each run's `banked_at_end`, with the real reservation size `0x1410` | The layout evidence test rejects the old text | Documentation only |

The Part 4 evidence was regenerated from one fresh format-3 campaign. The results are in the [closeout report](foundational-research-closeout.md).
