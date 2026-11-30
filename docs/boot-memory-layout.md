# RG35XX U-Boot runtime memory layout

Reference map of physical memory owned by the original U-Boot from `board_init_r` (checkpoint H) to the first `main_loop` entry (checkpoint I) and on to the `bootm` LMB set-up. Values are for the 256 MiB SD2 reference of Koriki v1.0 (payload shared with stock 230309) unless stated. They come from original instructions executed under the declared models (software emulation, not hardware). [Report](../reports/uboot-memory-ownership-reconstruction.md) · [Allocator evidence](../evidence/firmware/uboot-allocator.json) · [Layout evidence](../evidence/firmware/uboot-memory-layout.json) · [LMB evidence](../evidence/firmware/uboot-lmb.json)

Intervals are half-open `[start, end)`. *Lifetime* is the first boundary where the region exists and, if established, the boundary where it ends. "open" means the end is **not established**: the last observed access does not end a lifetime.

## Map at checkpoint I (256 MiB)

| Interval | Region | Owner | Lifetime | Evidence |
|---|---|---|---|---|
| `[0x00000000, 0x05000000)` | Unreserved DRAM below the loaded image | none | — | execution |
| `[0x05000000, 0x05000040)` | Original uImage header | original image | load, open | execution |
| `[0x05000040, 0x050a0790)` | Original linked copy span | original image | load, open | execution |
| `[0x0507901f, 0x05079650)` | Default environment text, read through the unrelocated `gd->env_addr` (GD+0x24 still `0x0507901f` at I) | original image | load, open | execution |
| `[0x050a0790, 0x050ad5e0)` | Original relocation table (6,602 records) | original image | load → F (no later access) | execution |
| `[0x050ad5e0, 0x050b1800)` | Original control FDT and loader padding | original image | load, open | execution |
| `[0x050ffb84, 0x050ffff0)` | Startup stack and startup GD | pre-relocation | load, superseded at G | execution |
| `[0x0de7e820, 0x0debeb40)` | SVC stack, deepest extent (slot 14) | SVC stack | H, open | execution |
| `[0x0de7ea80, 0x0debeac0)` | Two 128 KiB on-stack environment buffers, filled by SD DMA in slot 14 | environment init | slot 14 only | execution |
| `[0x0debeb40, 0x0debff50)` | Exception-stack reservation. IRQ SP `0x0debff4c`, FIQ SP `0x0debef4c` at I | exception stacks | B, open | execution |
| `[0x0debff68, 0x0dec4f08)` | Padded control FDT copy | U-Boot | B, open | execution |
| `[0x0dec4f08, 0x0dec5000)` | Replacement GD (`0xa8`) and BD (`0x50`) | U-Boot | B, open | execution |
| `[0x0dec5000, 0x0ff05000)` | dlmalloc arena (`0x02040000`), cleared in slot 5 | allocator | B, open | execution |
| `[0x0dec5000, 0x0e8c8000)` | Heap obtained through `sbrk` at I (104 live objects, 3 free chunks, top chunk `[0x0e8c7700, 0x0e8c8000)`) | allocator | slot 12, open | execution |
| `[0x0dec7700, 0x0e8c7700)` | Splash image buffer, `memalign(128, 10 MiB)`, live at I | splash | slot 18, open | execution |
| `[0x0e8c8000, 0x0ff05000)` | Arena above the break: unallocated, reachable by later `sbrk` | allocator | open | execution |
| `[0x0fb00000, 0x0fb00388)` | kinfo structure (`struct kernel_reserve_info`) | display | slot 8, open | address executed; extent from source |
| `[0x0fb00000, 0x0fc00000)` | kinfo carve-out (`kinfo_heap_size`, 1 MiB) | display | slot 8, open | execution |
| `[0x0fc00000, 0x0fd2c000)` | Active framebuffer, 640×480×4, cleared then filled in slot 19 | display | slot 19, open | execution |
| `[0x0fc00000, 0x10000000)` | Framebuffer carve-out (`fb_heap_size`, 4 MiB) | display | slot 19, open | execution |
| `[0x0ff05000, 0x0ffa5750)` | Relocated text and data | U-Boot | D, open | execution |
| `[0x0ffa5750, 0x0ffef344)` | Relocated BSS (includes the FAT 4 KiB DMA buffer at `0x0ffcb100` and the `bootm` LMB at `0x0ffa5dc4`) | U-Boot | G, open | execution |
| `[0x0fff0000, 0x0fff4000)` | Section page table (TTBR0) | MMU | slot 2, open | execution |
| `[0x10000000, 2^32)` | Not RAM under the 256 MiB model (page `0x10000000` is mapped by the DRAM probe; reads there are out of bounds) | none | — | model |

## Relationships the verifier reports

`tools/boot_memory_validation.py` classifies every overlapping pair and every observed access. For all ten references it finds no malformed region, and every observed display store and DMA write it is given is `owned`. Authorization is established over the complete interval, by a live writer region or by live regions of the same owner. A DMA transfer never authorizes itself: it must fit inside a buffer established independently (live object, stack at or above SP, relocated BSS).

| Relationship | Class | Meaning |
|---|---|---|
| Arena ⊃ kinfo and framebuffer | `overlapping-reservation` | Both are claimed by the allocator's arena and by the display carve-outs |
| Arena above the break ∩ kinfo structure, active framebuffer | `potential-allocator-reachability` | The allocator can hand this memory out (demonstrated synthetically) |
| Framebuffer carve-out ∩ relocated image, BSS, page table | `overlapping-reservation` | The kernel-facing 4 MiB carve-out covers U-Boot itself; U-Boot writes only the first `0x12c000` bytes |
| Heap objects reusing freed addresses | `temporally-valid-reuse` | Lifetimes are ordered by allocator event sequence |
| SD DMA into heap objects, stack buffers and BSS | `intentional-containment` or `owned` | Destination inside a live buffer that the requesting code owns |

## Capacity and display sensitivity

| Scenario | kinfo | Framebuffer | Arena | Outcome |
|---|---|---|---|---|
| 256 MiB (references) | `0x0fb00000` | `0x0fc00000` | `[0x0dec5000, 0x0ff05000)` | reaches I |
| 512 MiB (stock 221203, 230309) | `0x1fb00000` | `0x1fc00000` | `[0x1dec5000, 0x1ff05000)` | reaches I, same relationship |
| 496 MiB AFI fallback (Koriki) | `0x1eb00000` | not placed before I | `[0x1cec5000, 0x1ef05000)` | reaches I; no framebuffer clear or splash allocation observed (cause not established) |
| 128 MiB (stock 221203) | `0x07b00000` (inside the arena) | `0x0fc00000`: the DMM-derived size has a 256 MiB floor | `[0x05ec5000, 0x07f05000)` | `memset(0x0fc00000, 0, 0x12c000)` leaves RAM: `out-of-bounds-access` in slot 19 |
| HDMI hot-plug present (synthetic, both families) | `0x0fb00000` | not placed | 256 MiB | ends in slot 19 at an unmodeled read of `0xb0178020` (I2C2 FIFO status) before the framebuffer is placed |

## LMB at `bootm` (continued from I)

`bootm_start` calls `lmb_init(&images.lmb)` (`images + 0xc4`, relocated BSS), `lmb_add(lmb, bootm_low, bootm_size)`, `arch_lmb_reserve` and the empty weak `board_lmb_reserve`. On Koriki SD2 the table is then `memory = {[0, 0x10000000)}` and `reserved = {[0x0debd4b8, 0x10000000)}`, i.e. `[SP − 0x1000, end of DRAM bank 0)`. Everything below the `bootm` stack pointer, including the loaded `uImage` at `0x7fc0` and ramdisk at `0x01ffffc0`, is unreserved. Heap, kinfo, framebuffer, monitor and page table are reserved only because they lie above SP.
