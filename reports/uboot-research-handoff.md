# U-Boot execution and memory research handoff

Historical report from [PR #10](https://github.com/CigThePig/ATM7039S/pull/10).

> **Closed.** The PR #10 closeout (review corrections A1–A6, the continuation to the Linux entry, the implementation contract and the final validation) is reported in [foundational-research-closeout.md](foundational-research-closeout.md). The planned Parts 5–7 below were superseded by that assignment. The sections below are the historical record.

## Part 4: runtime memory ownership, allocator reconstruction and reservation safety

Starting revision `c20de2c57e19c7a8d95f3d74687f620c77629a2a` (equal to the last reviewed head); PR #9 merge baseline `9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3`. Implementation and evidence commit `98333d2`; the final revision is the PR head (`git rev-parse HEAD`). Software emulation of original instructions, static analysis, pinned public source and synthetic fixtures only; no hardware interaction. [Report](uboot-memory-ownership-reconstruction.md) · [Memory layout](../docs/boot-memory-layout.md)

### Part 4 handoff

**Repository state**

1. **New tools.**
   * `tools/uboot_allocator.py`: discovery, analytical verifier, observer.
   * `tools/uboot_memory.py`: experiments, ownership map, campaign, evidence.
   * `tools/boot_memory_validation.py`: independent temporal ownership verifier.
   * `tools/uboot_lmb.py`: LMB discovery and model.
2. **Modified.**
   * `tools/continuation_policy.py`: `dma_observers`, `resume()`, maintenance coalescing stops, stopped blocks hidden from observers.
   * `tools/intervals.py`: `overlaps` is false for an empty interval. Only the Part 4 verifier calls it.
3. **Evidence and specifications.**
   * `evidence/firmware/uboot-allocator.json`, `uboot-memory-layout.json`, `uboot-lmb.json` (digests in `specifications/research-validation-dependencies.json`).
   * `specifications/uboot-memory-source-references.json` (11 vendor pins, verified).
   * Findings BOOT-041–046.
   * Component `memory-ownership` and obligation `part4-memory-campaign`.
4. **Unchanged.** Relocation evidence (`05a085fc…`), startup, static, DRAM and chain evidence were not regenerated: Part 4 reads them and adds no reference scenario.

**Allocator contract**

5. **Implementation.** dlmalloc 2.6.6 (U-Boot 2015.04). The same instructions run in all four payloads (canonical fingerprints in the evidence).
   * March family: `sbrk 0x05013180`, `mem_malloc_init 0x050131f0`, `malloc_trim 0x05013224`, `free 0x050132f0`, `malloc 0x05013528`, `calloc 0x05013b2c`, `memalign 0x05013c04`, `realloc 0x05013d10`.
   * December family: each 0x28 lower.
   * Runtime address = linked + `0x0af04fc0` at 256 MiB.
6. **Globals.** `av_` (258 words; bin *i* at `av_ + 8i`, top `av_[2]`, binblocks `av_[1]`), `sbrk_base` (`−1` until the first extension), `trim_threshold` `0x20000`, `top_pad` 0, `mem_malloc_start/end/brk`. Addresses for each family are in `uboot-allocator.json`.
7. **Chunk format.**
   * `{prev_size, size | PREV_INUSE | IS_MMAPPED}`; user memory at chunk + 8.
   * 8-byte alignment, `MINSIZE` 16, `request2size(n) = max(16, (n + 11) & ~7)`.
   * Requests with bit 31 set fail.
   * The top chunk always ends at the break. The break moves in 4 KiB steps after the first extension.
8. **Lifetime semantics.**
   * Outer operations are depth 0. Nested calls (`calloc→malloc`, `memalign→malloc/free`, `realloc→malloc/free`, `malloc→sbrk/free`, `free→malloc_trim→sbrk`) are internal.
   * Tail calls share `(LR, SP)` and return together.
   * Objects are keyed by user pointer. Reuse of a released range is recorded.
9. **Integrity constraints checked.** 28 classes in `uboot_allocator.verify`. At I there are zero findings and exact reconciliation on all ten references.

**Runtime memory contract (256 MiB; other capacities in the layout reference)**

10. **Occupied at I.** Relocated image `[0x0ff05000, 0x0ffa5750)`, BSS `[0x0ffa5750, 0x0ffef344)`, page table `[0x0fff0000, 0x0fff4000)`, GD/BD `[0x0dec4f08, 0x0dec5000)`, control FDT copy `[0x0debff68, 0x0dec4f08)`. Heap `[0x0dec5000, break)` holds:
    * 104 (March SD2) or 96–101 live objects;
    * the 10 MiB splash buffer (March family cards only);
    * 3–4 binned free chunks.
11. **Reserved, potentially unused.**
    * Arena above the break, up to `0x0ff05000`.
    * Exception stacks (IRQ SP `0x0debff4c`, FIQ SP `0x0debef4c`).
    * kinfo carve-out `[0x0fb00000, 0x0fc00000)` (structure `0x388`).
    * Framebuffer carve-out `[0x0fc00000, 0x10000000)`, of which `[0x0fc00000, 0x0fd2c000)` is the active framebuffer. The carve-out also covers the monitor and page table.
12. **Stack.** SVC from `0x0debeb40` down to `0x0de7e820` in slot 14. Two 128 KiB DMA-filled environment buffers sit there, and the frame is dead after slot 14.
13. **DMA.** Every transfer lands inside a buffer its requester owns: stack, heap objects, the 4 KiB FAT buffer at `0x0ffcb100`. Model timing is immediate.
14. **Original image.**
    * `gd->env_addr = 0x0507901f` is retained and the default environment `[0x0507901f, 0x05079650)` was read in slot 14.
    * 31–36 candidate original-image words exist at I (every live heap object scanned in full); two BSS candidates have unknown writers.
    * The original image's lifetime end is open.
15. **Known reusable.** Memory freed by the allocator (temporal reuse recorded), the slot-14 stack frame after slot 14, and the relocation table after F (no later access). The rest of the original image is not classified reusable.
16. **Unknown ownership.** DRAM below `0x05000000` and between the original image and the deepest stack. No observed owner before Linux loads.
17. **Observed conflicts in ordinary execution.** None.
    * At I the break is 18.2 MiB (March family) or 28.2 MiB (December family) below kinfo.
    * Synthetic stress demonstrates overlapping allocations and conflicting writes (kinfo header, `calloc` clear, `malloc_trim` framebuffer wipe) and two request defects (`sbrk` negative increment, `calloc` overflow).

**LMB contract**

18. **Functions** (March family): `lmb_init 0x0503d514`, `lmb_add 0x0503d53c`, `lmb_add_region 0x0503d344`, `lmb_free 0x0503d540`, `lmb_reserve 0x0503d64c`, `__lmb_alloc_base 0x0503d654`, `lmb_alloc_base 0x0503d7cc`, `lmb_alloc 0x0503d800`, `board_lmb_reserve` (weak, `bx lr`) `0x0503d808`, `arch_lmb_reserve 0x050038fc`. `lmb_is_reserved` was not located.
19. **Layout and semantics.**
    * `struct lmb` is `0xa0` bytes: memory at +0, reserved at +0x50, `{cnt, size, property[9]}`.
    * Insertion fails at 8 entries. Overlapping reservations are inserted without merging, and adjacency coalescing wraps modulo 2³².
    * The analytical model agrees with every recorded step of the 9 isolated cases (59 per family).
20. **Initial state from the live runtime.** `bootm_start` calls `lmb_init(images + 0xc4 = 0x0ffa5dc4)`, then `lmb_add(0, 0x10000000)`, `arch_lmb_reserve`, `board_lmb_reserve`.
    * Result: `memory [0, 0x10000000)`, `reserved [0x0debd4b8, 0x10000000)` = `[SP − 0x1000, bank-0 end)`.
    * Reached by continuous original execution from I on Koriki SD2 (629,591 blocks, after loading `uEnv.txt`, `uImage`, `ramdisk.img` and `kernel.dtb`) and stock 221203 SD2 (269,191 blocks).
    * The LMB does not know about heap objects, kinfo or the framebuffer. It covers them only because they lie above SP.
21. **Continuation starting point for Part 5.** `uboot_memory.main_loop_run` (replay of I, guard, boundary at `arch_lmb_reserve_call + 0xc`). Extend `stop_at` to the next `bootm` stage.

**Part 5 preparation (not investigated here)**

22. **Kernel.** Koriki loads `uImage` with its 64-byte header to `0x7fc0`, so the payload is at `0x8000`, length `0x548e00`. Decompression and relocation ranges are open.
23. **Initrd.** `ramdisk.img` is read to `0x01ffffc0` (`0x3a4200` bytes); final placement through `boot_ramdisk_high` is open.
24. **Linux FDT.** `kernel.dtb` (28,111 bytes) is loaded; its destination, the in-place `+0x3000` growth and the earlier `0x7000`/`0x7080` reservation discrepancy are to be measured against the LMB above.
25. **LMB allocation policies.** `lmb_alloc_base` allocates top-down below `bootm_mapsize`/`fdt_high`; `fdt_high = 0xffffffff` places in-place.
26. **Collision risks.** Anything placed above SP − 4 KiB is refused by the LMB. Below it, U-Boot's live structures are the stack (deeper calls after `arch_lmb_reserve`), DMA buffers and nothing else observed.
27. **Capacity.** 128 MiB already fails in slot 19. 512 MiB has the same relationships shifted by 256 MiB. The 496 MiB fallback places no framebuffer.
28. **Safe source-buffer lifetimes.** The `uImage`/ramdisk/DTB buffers are live from their FAT load until `bootm` consumes them. Cleanup and handoff requirements: see contract §15.

**Experiments**

29. **Fresh campaign used for the evidence.** 22 original-instruction experiments, 9 min 54 s wall with 4 workers:
    * 10 H→I reference lifetime runs (all reproduce committed I);
    * 4 capacity runs (128 MiB reproduces its committed terminal; 512 MiB ×2 and the 496 MiB fallback reproduce committed I);
    * 2 HDMI-present synthetic runs (terminal at `0xb0178020`);
    * 2 stress suites (36 branches, 16 completed + 2 guard-stopped per family, by design);
    * 2 LMB suites (18 cases, 118 original calls);
    * 2 main-loop continuations.
30. **Development runs.** Earlier versions of these experiments, about 40 runs, were superseded and are not counted as evidence.
31. **Performance.** H→I with the guard went from 15 min 56 s to 1 min 48 s once the guard coalesces DRAM pages. Results were identical (n = 1 each, 4 CPUs, Python 3.13.18, Unicorn 2.1.4). The reference executor and its 51-scenario timings are unchanged.

**Corrections**

32. Part 3B and the continuation-corrections report say the HDMI-present dependency is at `0xb0170020`. The committed hypothesis-audit evidence and the Part 4 runs record `0xb0178020` (I2C2 FIFO status). The address in that historical text is a documentation error.
33. The Part 3 "126 outer requests" for Koriki SD2 include 5 `memalign`-internal and 3 `realloc`-internal `malloc` calls. The high-water mark is a transient slot-19 buffer (report §4).

### Part 4 review corrections

Seven review findings were verified against the code at `3945601` and all were real. The details are in the [report §10](uboot-memory-ownership-reconstruction.md#10-review-corrections-after-3945601).

1. **Verifier.** It now requires authorization over the complete interval and a live writer, and never accepts containers or operations as authority.
2. **DMA.** The transfer no longer authorizes itself. It must fit inside an independently established live buffer.
3. **Arena-write classifier.** It checks complete store extents, and span merging now keeps descending writes.
4. **Lifetimes.** Extents are versioned, and an entry/return clock orders events.
5. **Command-loop continuation.** It is seeded with the H→I history and is now fully observed, verified and reconciled.
6. **Campaign.** It runs in two stages, results are identity-bound and written atomically, and failure records are rejected.
7. **Retained-pointer scan.** It now covers every live object.

The corrected checks first produced two artifacts of the corrections themselves, both confirmed and fixed with tests: an off-by-one-tick DMA clock bound, and dlmalloc's `prev_size` word lent to the preceding chunk. With the corrected checks, every Part 4 conclusion holds on all ten references, and the ownership checks now extend through the continuation to `bootm`.

The evidence was regenerated by a fresh, identity-bound campaign, after which these ran:

| Check | Result |
|---|---|
| Fresh campaign (format 2, two stages) | 22 experiments executed, 0 reused, 0 failed; 9 min 59 s |
| Firmware-free Part 4 tests and `test_continuation_policy` | 80 run, 0 failures, 6 skipped |
| Representative firmware-backed tests (`test_uboot_memory`, `test_uboot_allocator` with FW and SRC) | 34 run, 0 failures, 1 skip (the full-campaign test). The Koriki SD2 H→I row and the stock 221203 LMB suite re-executed and equal the regenerated evidence |
| `quick` | 651 run, 0 failures, 55 skipped (input gates) |

**Deferred to Part 7.** A second, byte-identical fresh campaign (`part4-memory-campaign`) was not repeated after these corrections; determinism was shown by that obligation at `16a0500` with the previous code. No reference executor, startup, model, input or relocation evidence changed, so no relocation experiment was re-run.

### Part 4 validation

| Configuration | Revision | Run | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|---|
| `validate_research.py quick` (no firmware): compile, evidence digests, ledger and generated-product checks | `98333d2` working tree | 641 | 587 | 0 | 0 | 54 (input gates) |
| Part 4 modules, firmware-free (`test_uboot_allocator`, `test_uboot_lmb`, `test_boot_memory_validation`, `test_uboot_memory`, `test_continuation_policy`) | `98333d2` | 70 | 65 | 0 | 0 | 5 (firmware and source gates) |
| **`validate_research.py affected --base c20de2c`** with FW, SRC, LOADERS and `ATM_MEMORY_FULL=1`: 11 test modules, 51 relocation experiments executed afresh, ledger commands, obligation `part4-memory-campaign` | `16a0500` (clean) | 261 tests; 51 experiments | 260; **51 reproduced** | 0 | 0 | 1 (`ATM_RELOCATION_FULL` regeneration; equivalent to the 51 fresh experiments) |
| Status of that run | | `passed`: every executed and required check completed; `outstanding: []`; 0 cache reads, 0 reused | | | | |
| Part 4 campaign used for the evidence (22 experiments, 4 workers, 9 min 54 s) | `98333d2` implementation | 22 | 22 completed | 0 | 0 | — |
| Second fresh Part 4 campaign inside `test_full_campaign_reproduces_all_three_documents` (byte-identical reassembly of all three documents) | `16a0500` | 22 | 22 | 0 | 0 | — |
| Outstanding Part 3B obligations discharged as a targeted run with all inputs (`test_ddr_timing`, `test_dram_complete`, `test_uboot_analysis`, `test_contract_semantics`, `test_adfu_analysis`, `test_capture_shells`), plus `uboot_relocation.py sources` (9 pins), `uboot_analysis.py sources` (27 pins), Part 4 pins (11) and the 5 contract pins | `16a0500` | 158 | 155 | 0 | 0 | 3 (host BusyBox, qemu-user; shellcheck then installed and its 2 tests passed separately) |
| GitHub Actions (Linux offline, Windows operator, browser) | `98333d2` | — | passed | — | — | — |
| Derived reassembly after the DMA-lifetime fix (layout document only; allocator and LMB documents reassembled byte-identical) from the fresh 22-experiment campaign, no re-execution | `ownership_map` change | — | — | — | — | — |
| Targeted after the fix: Part 4 firmware-free modules + `test_continuation_policy` | final head | 71 | 65 | 0 | 0 | 6 (input gates) |
| Representative firmware-backed after the fix (`test_uboot_memory`, `test_uboot_allocator` with FW and SRC): static discovery on all five releases, Koriki SD2 H→I lifetimes reproducing its committed row, stock 221203 LMB suite, Part 4 source pins | final head | 28 | 27 | 0 | 0 | 1 (`ATM_MEMORY_FULL` campaign; already completed at `16a0500`, the changed code is derived only) |
| `quick` after the fix | final head | — | passed | 0 | 0 | — |
| `full` with all inputs at `6ff873e` | `6ff873e` | **stopped after 15 min during its test phase by decision (see below); no result is claimed** | — | — | — | — |

### Milestone completion versus merge readiness

* **Part 4 development milestone: complete.** Every Part 4 objective has evidence: the allocator, live state, display reachability, temporal ownership and LMB. All new and modified components have passed targeted verification:
  * `affected --base c20de2c` passed with `outstanding: []`, including 51 fresh relocation experiments, because `intervals.py` is a verifier dependency;
  * the Part 4 evidence was reproduced by a second fresh campaign, byte for byte;
  * the derived layout fix was reassembled and re-verified;
  * the representative firmware-backed regression tests passed.
* **PR #10 merge readiness: not established.**
  * The cumulative `full` verification was started at `6ff873e` and deliberately stopped during its test phase. No result is claimed.
  * Under the revised workflow, redundant historical full verification between milestones is deferred to **Part 7 (PR #10 closeout)**.
  * Part 4 changed no foundational component that would demand it now. The reference executor, startup, models, inputs, checkpoint identity and relocation evidence are unchanged. The guard change affects only post-checkpoint continuation. The `intervals.overlaps` change is exercised by the 51 fresh relocation experiments of the `affected` run.
* **Deferred to Part 7 (required before merge):**
  * one `full` invocation with FW, SRC, LOADERS and `ATM_MEMORY_FULL=1`, which also stands for the cumulative `affected --base origin/main`, since that escalates to `full`;
  * the host BusyBox and qemu-user tests.

**Obligation reconciliation.**
* *Discharged in this part, in the targeted run above:* DDR timing regeneration, DRAM-complete loader tests, static/contract/ADFU source pins, runtime source pins, shellcheck.
* *Recorded as completed earlier:* the 16-case contract replay and the 240-run selector matrix. The older "not run" entries in the Part 3B handoff item 24 are superseded by its *Review fixes* section.
* *Deferred to Part 7 (PR #10 closeout):*
  * the host BusyBox and qemu-user tests (neither tool is installable in this environment);
  * a single `full` invocation, which records these obligations as completed within one run;
  * the cumulative `affected --base origin/main`, which escalates to `full` because Parts 1–3B changed foundational components.
* *Covered rather than repeated:* the `ATM_RELOCATION_FULL=1` regeneration, covered by the 51 fresh relocation experiments of the same implementation.

### Reproduction

```sh
FW=/path/to/expanded-images SRC=/path/to/sources LOADERS=/path/to/loader-windows
python tools/uboot_memory.py --firmware-dir $FW campaign CAMPAIGN --jobs 4      # two stages; reuses only identity-bound, successful results
python tools/uboot_memory.py --firmware-dir $FW evidence CAMPAIGN               # writes the three documents
git diff --exit-code evidence/firmware/uboot-allocator.json evidence/firmware/uboot-memory-layout.json evidence/firmware/uboot-lmb.json
python tools/uboot_memory.py --firmware-dir $FW lifetimes koriki-v1.0 sd2-reference --output k.json
python tools/uboot_memory.py --firmware-dir $FW stress koriki-v1.0 sd2-reference --lifetimes k.json --only memalign-into-kinfo
python tools/uboot_memory.py --firmware-dir $FW main-loop koriki-v1.0 sd2-reference
ATM_FIRMWARE_DIR=$FW ATM_MEMORY_FULL=1 python -m unittest tests.test_uboot_memory -v     # full Part 4 reproduction
python tools/validate_research.py affected --base c20de2c --dry-run
```

```python
import continuation_policy as cp, uboot_memory as mem, uboot_relocation as reloc
rec = mem.committed_record('koriki-v1.0', 'sd2-reference', mem.I)
with reloc.replay(FW, 'koriki-v1.0', 'sd2-reference', mem.I, rec['sha256']) as (rt, record):
    disc, g = mem.allocator_layout(rt)
    values, state, findings = mem.read_allocator(rt, g)              # decoded heap at I
    harness = mem.Harness(rt)                                         # synthetic: original functions, recorded injections
    harness.call('malloc', rt.rt(disc['functions']['malloc']['linked']), 64)
    harness.finish()
```

## Part 3B: research efficiency, validation architecture and runtime corrections

Starting revision `ab56c35cfb674d0078217f5d6ee259991ffb258e`; PR #9 merge baseline `9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3`. The optimized implementation was first verified at `9ccfb209cced7581dfb96f1474409eb6f08c1db3`. The final implementation is `84164c4`, which fixes a fork-isolation defect in the page backing (item 9), and was verified again. The final revision is the PR head (`git rev-parse HEAD`); commits after `84164c4` change only documentation. Software emulation, public source and synthetic fixtures only; no hardware interaction.

[Performance baseline](research-performance-baseline.md) · [Workflow optimization](research-workflow-optimization.md) · [Continuation corrections](uboot-runtime-continuation-corrections.md) · [Validation workflow](../docs/research-validation-workflow.md) · [Agent instructions](../AGENTS.md)

### Review fixes after the Part 3B handoff

An independent review raised five issues. Each was verified as real, fixed, and pinned by a test that fails on the previous code ([details](uboot-runtime-continuation-corrections.md#4b-review-findings-after-part-3b-all-confirmed-and-fixed)):

1. **Guard DMA ignored prohibited write ranges.** DMA now obeys the same ranges as CPU stores, and the release probe checks this.
2. **Campaigns did not bind the committed evidence they compared against.** The evidence digest is now part of the campaign identity, each verdict records `compared_against`, and stale verdicts are rejected and re-executed.
3. **`full` could report success with checks outstanding.** Results are now `passed`/`incomplete`/`failed` (exit 0/3/1), with `outstanding` itemized. Each obligation names the tests that discharge it.
4. **Sub-word or unaligned writes reached word-register models.** They are now refused, the same rule as reads. No committed run makes such a write, which the re-executed matrix confirms.
5. **The guard counted and traced a block before rejecting it.** Only executed blocks are now counted; a rejected block is reported separately. The reference observer's own format 2 convention is documented, not changed.

Two runner defects found while doing this, both now covered by tests:
- Discovery failed to load because `tests/` is not a package.
- Test IDs were collected after unittest had released the tests.

**Reporting correction.** The contract replay (16 cases) and the 240-run selector matrix had in fact executed and passed in the firmware discovery. They are now computed as completed.

**Final validation, `full` at `d5e5655`.**
- Campaign `full-5f8321b`: 51 fresh executions on implementation `5f8321b`. The later commits change only the runner and tests, which are outside the executor's import closure, so the implementation fingerprint is unchanged.
- Reassembled evidence byte-identical. Startup check passed.
- 798 tests: 0 failures, 0 errors, 12 skipped.
- **Status `incomplete` (exit 3).**
  - Completed: 520-run DRAM, 35-scenario chain, 16-case contract replay, 240-run selector, static U-Boot evidence, 41-scenario startup regeneration.
  - Covered by the campaign: `ATM_RELOCATION_FULL=1`.
  - Outstanding: DDR timing and DRAM-complete loader checks (need `LOADERS`), source pins (need `SRC`), runtime source pins (command), and 4 skipped tests (3 host tools, 1 loader-gated).

### Handoff

1. **Revisions.** Start `ab56c35`; first optimized implementation `9ccfb20`; final implementation `84164c4`; final head as above. The relocation evidence is unchanged: SHA-256 `05a085fcc73bf9f27c01a1aaa98d0108dafdaafc009c65a172cf81ba84f3036f`.
2. **Baseline (this host).** 4 CPUs, 15.7 GiB, Python 3.13.18, Unicorn 2.1.4, Capstone 5.0.6.
   - December reference 228.9 s; Koriki reference 261.3 s; peak RSS 315–327 MiB.
   - Relocation to E 5.2 s.
   - Image verification 0.7–3.0 s; startup to B 0.85 s.
   - Firmware-free discovery 131 s.
3. **Ranked bottlenecks.**
   1. Unicorn `mem_map` region bookkeeping during the heap clear: 140 s of a 459 s profile. Per-page cost grows superlinearly with region count; 8,256 new pages.
   2. Per-event hook dispatch.
   3. String-keyed register reads (34.8 M).
   4. CP15 site hook (32 reads and a new Capstone instance per call).
   5. Image hashing.
   6. Startup replay.
   7. Identity hashing and serialization (under 1 s).
4. **Validation architecture.** `tools/validate_research.py` with levels `quick`/`targeted`/`smoke`/`affected`/`full`, `--dry-run` plans, machine-readable reports, and automatic workers (CPUs, quota, memory).
5. **Experiment selection.** By release, family, medium, capacity, scenario, group and `RELEASE/SCENARIO@CHECKPOINT`, with `--through`. Results are compared with committed records (`reproduced`/`prefix-reproduced`/`mismatch`). Longest-first, one process per experiment.
6. **Firmware inputs.** Full verification is kept in every process (deliberately, see §Rejected). Tests share verified replays.
7. **Fixtures.** `SharedCheckpoint` serves four tests from one Koriki C replay, verified before and after each use; contamination fails the offending test and forces a fresh replay.
8. **Cache.** Unchanged (schema 2; `check`/`full` never read it). Campaigns are a separate, resumable store of fresh results bound to the implementation fingerprint and the input manifests.
9. **Instrumentation optimizations.** Host-backed page coalescing with a canonical mapping identity (`dram_backing.py`); batched SP/CPSR read; direct core-register and CP15 reads; memoized decode.
   - **Defect found and fixed in my own change:** the host memory was an anonymous `mmap` with the default `MAP_SHARED`, so a forked branch wrote through to its parent. The branching test caught this when the parent failed its live-state check.
   - Campaign and benchmark workers were unaffected: they fork before any backing exists.
   - The fix uses `MAP_PRIVATE`. A firmware-free regression test fails without it. The full campaign was re-executed on `84164c4`.
10. **Benchmarks.** December 228.9 → 53.3 s (4.3×). Koriki 261.3 → 75.1 s inside a 4-worker campaign (≈3.5×). Relocation-only runs unchanged (≈5.2 s).
11. **Parallel matrix (same 51 experiments, 4 workers, this host).** Baseline `check` at `ab56c35`: 2,713 s (45 min 13 s) wall, 10,597 CPU-s. Part 3B `full`: 453 s at `9ccfb20` and 461 s at `84164c4`, 1,794 CPU-s. That is **6.0× wall and 5.9× CPU on an identical workload**; both runs execute all 51 afresh and reproduce the same bytes.
12. **Parallel execution.** Fork pool with `maxtasksperchild=1`, longest-first, memory-aware worker count; output order is deterministic.
13. **Checkpoint reuse.** Process branching (`checkpoint_branch.py`) adopted and validated: two branches from one G replay reproduce H's committed digests, and the parent still verifies. Snapshots rejected (Unicorn context covers CPU registers only).
14. **Adopted / rejected.** Adopted: changes 1–6 of the optimization report. Rejected or deferred: session-scoped image verification (historical dependency), buffered trace hashing, finer cache fingerprints, any analytical heap model, hook sampling.
15. **Continuation policy.** `ContinuationPolicy` (configuration) and `ContinuationGuard` (runtime-built enforcement): guard-owned hooks, a behavioural probe of every callback, transactional fail-closed installation, live-state verification before and after, refusal of repeated release, `end_continuation()` reseal, and delegated stops. Duck-typed or placeholder policies are refused.
16. **Memory bounds.** Reference bounds are unchanged. Guard read bounds cover every unmapped gap up to 2^32, plus edge hooks and write, DMA and fetch bounds (audit table in the corrections report).
17. **Unicorn anomaly: explained.** The early DRAM probe stage maps page `0x10000000` (beyond the later 256 MiB capacity), so the firmware's read at `0x10000100` reads a mapped zero page, with the MMU on or off. Unicorn reports genuinely unmapped reads with SCTLR.M set. A one-page synthetic reproduction exists. The explicit bound is still required and kept. `RELOC-CORR-009` (documentation; no evidence change).
18. **Hypotheses.** 60 reset hypotheses are declared (Part 3 said 59, which is the consumed count); `CMU_SD2CLK` is never consumed. Static data flow: only the 32 `GICD_ICENABLERn` feed comparisons directly; `HDMI_CR` acts indirectly through read-back; none forms an address. Four synthetic sensitivity variants on both families:
    - **HDMI hot-plug present:** display path changes, allocations fall 126→99 / 116→91, a new dependency at `0xb0170020`.
    - **Wall-adapter voltage present:** charger path, new PMIC register `0x37` dependency.
    - **Battery voltage present:** warning removed; still reaches `main_loop`.
    - **GIC enables all-ones:** only MMIO writes change.
19. **Checkpoint identity.** Unchanged definitions. The optimization state lives on the `Uc` object; the mapping identity uses canonical rows; sensitivity overrides are recorded as injections; every attribute is still classified.
20. **Evidence compatibility.** All 51 experiments reproduced and the reassembly is byte-identical; no format change.
21. **Fresh experiments.**
    - 51 + 51: the full campaigns at `9ccfb20` and `84164c4`, 0 cache reads each.
    - 51: the baseline `check` at `ab56c35`.
    - 41 startup scenarios, twice (startup check and startup regeneration test).
    - 4 + 4 smoke runs.
    - 8 synthetic sensitivity runs.
    - Investigation replays: anomaly, I continuation, guarded G→H continuations, and process branches.
22. **Reused experiments.** None in the final verification. The smoke resume demonstration reused 4 results of an earlier invocation and was reported as such.
23. **Automated tests.** See the table below.
24. **Historical regression.**
    - Executed and passed in the firmware discovery: the 520-run SD0/SD2 DRAM byte-exact regeneration, the 35-scenario unified boot-chain byte-exact reproduction, and the 41-scenario startup regeneration.
    - `uboot_analysis.py check FW` matches.
    - Not run (needs `LOADERS`/`SRC`): contract replay (16), selector and capacity check (240), DDR timing regeneration, and source pins.
25. **Outstanding full-verification obligations (PR #10 closeout).** These are the `outstanding` list of the final `full` report:
    - DDR timing regeneration and the DRAM-complete loader tests (`LOADERS`);
    - the static, contract and ADFU source pins (`SRC`);
    - the 9 runtime source pins (`uboot_relocation.py sources SRC`);
    - the BusyBox, qemu-user and shellcheck host-tool tests.

    Their dependencies are unchanged in Part 3B. The contract replay and selector matrix are completed; see *Review fixes*.
    - The opt-in `ATM_RELOCATION_FULL=1` test, recorded as covered by the `full` campaign: same code, inputs and assertions. It was not separately executed.
26. **Development commands.**
    ```sh
    python tools/validate_research.py quick
    python tools/validate_research.py targeted --component continuation-policy --firmware-dir FW
    python tools/validate_research.py targeted --family december --through relocated-bss-cleared --firmware-dir FW
    python tools/validate_research.py smoke --firmware-dir FW
    python tools/validate_research.py affected --base origin/main --dry-run
    python tools/benchmark_research.py run runtime-december --firmware-dir FW --output after.json
    ```
27. **Final-verification commands.**
    ```sh
    python tools/validate_research.py full --firmware-dir FW --campaign ~/campaigns/closeout --report full.json   # --resume after interruption
    ATM_FIRMWARE_DIR=FW ATM_SOURCES_DIR=SRC ATM7039S_STOCK_LOADERS=LOADERS python -m unittest discover -s tests
    # historical obligations: the commands listed by `validate_research.py full --dry-run`
    ```
28. **Runtime continuation for Part 4.**
    ```python
    with uboot_relocation.replay(FW, release, scenario, checkpoint, sha256) as (rt, rec):
        guard = rt.release_for_continuation(continuation_policy.ContinuationPolicy(stop_at=(...,), budget=N))
        guard.run()
        ...
        rt.end_continuation()
    ```
    Use `checkpoint_branch.branch(rt, rec, fn)` for several trials from one replay. Research observers go in `ContinuationPolicy.observers`.
29. **Remaining limitations.**
    - Physical values of the 60 reset and 5 PMIC hypotheses.
    - Physical cache and TLB behaviour; the HYP path.
    - The PMIC error path at `0xb01600d4`.
    - Hooks added to `h.uc` outside the guard are not detected.
    - Branching is POSIX-only.
    - Hook dispatch (~4 µs per block plus store) is the remaining performance floor.
30. **Part 4 starting conditions.**
    - The replay to I is now about 55–90 s.
    - The guard is validated against continuous execution (G→H on both families).
    - The bounded continuation from I ends in a structured terminal (`continuation-budget` after 20,000 blocks inside `main_loop`, with no bounds violation).
    - Display ownership of the arena depends on the HDMI hot-plug hypothesis (see 18), so allocator and framebuffer collision work should report results for both values.

### Part 3B validation

| Configuration | Revision | Run | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|---|
| `validate_research.py quick` (no firmware): 581 tests plus compile, evidence-digest and ledger checks, 31.8 s | `fe9f3d3` | 581 | 532 | 0 | 0 | 49 (input gates) |
| Firmware-free discovery (local, Python 3.13.18), 135 s | `fe9f3d3` | 784 | 725 | 0 | 0 | 59 (input and host-tool gates) |
| Discovery with the five images (no `SRC`/`LOADERS`), 15 min 20 s | `fe9f3d3` | 784 | 771 | 0 | 1 (process-branching test: found the `MAP_SHARED` defect) | 12 |
| Affected modules after the fix, with images (`test_uboot_relocation`, `test_continuation_policy`, `test_research_performance`, `test_research_validation`, `test_experiment_cache`) | `84164c4` | 135 | 134 | 0 | 0 | 1 (opt-in full regeneration; covered by the campaign) |
| `test_uboot_startup` with images | `84164c4` | 16 | 16 | 0 | 0 | 0 |
| `validate_research.py full` campaign (51 fresh, byte-identical reassembly, startup check, ledger commands) | `84164c4` | 51 experiments | 51 reproduced | 0 | 0 | — |
| GitHub Actions (Linux offline, Windows operator, browser) | `5d6a1de` | — | passed | — | — | — |

The 12 image-gated skips: 5 need `LOADERS`, 3 need `SRC`, 2 need host tools (BusyBox, shellcheck), 1 needs qemu-user, and 1 is the opt-in full regeneration. CI on the final head is linked from the [PR checks](https://github.com/CigThePig/ATM7039S/pull/10/checks).

Historical sections below are preserved unchanged.


## Corrective review of part 3

Starting revision `7e53319a88f7ea672cf312f66ce7565ae7009d28` (reviewed head); PR #9 merge baseline `9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3`. Implementation revision `26e3e67`, evidence revision `4afc7dd`; the final revision is the PR head (`git rev-parse HEAD`). Software emulation, public source and synthetic fixtures only; no hardware interaction. [Corrective report](uboot-relocation-corrective-review.md) · [Relocation report](uboot-relocation-reconstruction.md) · [Evidence](../evidence/firmware/uboot-relocation.json)

This section supersedes items 3, 9 and the validation table of part 3 below where they differ. The established execution results are unchanged.

### Corrective handoff

1. **Issue ledger.** All six reported issues were confirmed and resolved, alongside three further corrections (`RELOC-CORR-006`–`008`) and six smaller defects found during the audit. [Ledger](uboot-relocation-corrective-review.md#issue-resolution-ledger)
2. **Verifier (issue 1).** Interval logic lives in `tools/intervals.py` (half-open intervals, with wrap, reversal and negative-size rejection). Reference format 2 uses a bounded sparse paged memory with per-byte knowledge, closed-form loop counts and pre-allocation limits (`NotPredictable`: `host-resource-bound`, `non-terminating-loop`, `address-space-wrap`). Guards are corrected for both sides and `crosses-32-bit-boundary` and `target_region` are added. Predictions for every reference run are unchanged.
3. **Allocator (issue 2).** `calloc`→`malloc` nested calls now carry `depth`/`nested_in` and are excluded from `calls`. Reference runs make 113–127 outer requests (Koriki SD2: 126, of which 10 are nested). All rows and pending returns are recorded. The heap request high-water marks are unchanged. `heap_ownership` reports an overlapping reservation, not a live-allocation collision. The framebuffer `[0x0fc00000, 0x0fd2c000)` and the kinfo store at `0x0fb00300` are listed inside the arena.
4. **Checkpoint identity (issue 3).** Checkpoint format 2 binds:
   - full pending DMA and allocator identities;
   - the SD card, SD host, PMIC and DMA snapshots;
   - mappings, loader oracle state and observer state;
   - trace format 2 digests.

   The scenario identity no longer includes the stopping boundary. A stopping boundary yields the machine before any post-checkpoint injection. A 17-mutation firmware test shows that every bound field changes the identity.
5. **Replay.** `replay()` never rewrites a field. It checks the record digest, the expected identity and `verify_live_state` (a recomputation from the live machine).
6. **Continuation.** After a run the runtime is sealed. `continuation_contract()` lists the inactive guards, and `release_for_continuation(policy)` requires all six `continuation_requirements` before it unseals.
7. **State inventory.** `tools/runtime_state_inventory.py` classifies every live attribute, and tests fail on any unclassified attribute. TLB, cache, predictor, exclusive monitor and HYP banks cannot be captured and are listed in `UNAVAILABLE`.
8. **Cache (issue 4).** `tools/experiment_cache.py` uses schema 2, content addressing and a full manifest:
   - The manifest covers the release image SHA-256, the scenario definition, the formats, the startup evidence, the source pins, the hypotheses, the dependencies and the import-closure implementation fingerprint.
   - Admission is staged. Legacy `RELEASE__SCENARIO.json` files are never read.
   - `check` never reads a cache. Cache statistics go only to `--report`, never into evidence.
   - `build()` refuses to write evidence containing `harness-internal-error`.
9. **Terminal records (issue 5).**
   - Reserved terminal fields are protected, and the unexpected-write site reports `store_pc`, the width and `access_state` (committed, partially-committed or not-committed).
   - The first stop is kept and later stops go to `subsequent_stops`.
   - Exceptions raised in hooks become `harness-internal-error`.
   - The new control `relocation-copy-bound` exercises the path: `unexpected-relocation-write`, committed.
10. **Test counts (issue 6).** Counts are reported per configuration and revision (below), never merged across configurations.
11. **Memory bounds audit.**
    - Writes and DMA are split at region boundaries.
    - Block ends are checked against relocated text.
    - An edge read hook catches reads that cross capacity.
    - DMA is validated at completion (`dma-out-of-bounds`, not committed).
    - The firmware-only silent unbacked read with SCTLR.M set reproduces and stays guarded by explicit bounds.
12. **Trace integrity.** Trace format 2 records separate CPU and DMA write traces with 64-bit values. The MMIO trace records the operation, a known flag, the value and a rule digest.
13. **Reference invariants at G.** These are enforced for reference runs: BSS store count, vector targets, extra-word clearing, relocation-table preservation and pointer tables.
14. **Peripheral provenance.** Sub-word MMIO reads of word models and unmodeled SD application commands are explicit unmodeled boundaries. `reset_hypotheses` records the register-global scope, value, source, effect, uncertainty and consuming sites.
15. **Preserved results.** The following are identical in both regenerations:
    - all 10 references reach `main_loop`;
    - 65,996 records with 0 mismatches;
    - December: copy 82,098 iterations, 4 extra bytes, 75,518 BSS stores;
    - March family: copy 82,154 iterations, 0 extra bytes, 75,517 BSS stores;
    - the 28-slot schedule;
    - control outcomes, capacity outcomes and request high-water marks.
16. **Format 1 vs format 2 comparison.** `tools/relocation_compare.py` finds identical execution evidence on all 50 historical scenarios: outcome, PC, blocks, executed bytes and block traces at every checkpoint. Every difference is declared:
    - 74 checkpoint-identity differences;
    - 48 corrected reference classifications or formats;
    - 26 corrected allocator counts.

    There is one added scenario (`relocation-copy-bound`).
17. **Evidence.** Evidence format 2, checkpoint format 2, trace format 2 and reference format 2; 51 experiments; SHA-256 `05a085fcc73bf9f27c01a1aaa98d0108dafdaafc009c65a172cf81ba84f3036f`. Format 1 identities are kept in `format_history`.
18. **Generation 1.** All 51 results were executed by the final implementation (identical fingerprint). 47 were executed into a write-mode cache and 4 more on resume (cache report: 47 hit, 4 executed). These hits are not counted as a fresh run.
19. **Generation 2 (fresh).** `check` with `--jobs 3`, no cache: 51 executed, 0 cache reads, 74 min. It reproduced the committed file byte for byte.
20. **Generation 3 (deferred).** The opt-in `ATM_RELOCATION_FULL=1` test repeats generation 2's fresh, cache-free `build()` on the same implementation and inputs. It was started once inside a combined discovery, reached the test after 620 passing tests and was stopped by the session's 2-hour background limit before finishing. It is **not counted as passed** and is deferred to the PR #10 closeout (see *Deferred verification*).
21. **Historical regression.** All passed on the corrective tree:
    - static U-Boot check;
    - 27 static, 9 runtime and 5 contract source pins;
    - contract replay `--check` (16 cases, 1,350 checks) and validate;
    - contract semantics (240 runs);
    - research validate and `generate --check`;
    - 311 historical-module tests (startup, DRAM, boot chain, ADFU, DDR timing, contract, capture).
22. **CI.** Revision `26e3e67` (code before evidence) failed `offline-validation` as expected: the format-2 committed-evidence tests ran against the format-1 file. Revision `4afc7dd` passed all three jobs.
23. **Unicorn semantics pinned by tests.**
    - A code-hook stop prevents the instruction.
    - A write-hook stop still commits the store.
    - A crossing store partially commits before faulting.
    - Hook exceptions propagate out of `emu_start`.
24. **Not established (allocator).** Lifetimes and `free`/`realloc`/`memalign`; chunk headers and `mem_malloc_brk`; bins; other entry points; collision with later allocations or LMB; metadata state at I. [List](uboot-relocation-corrective-review.md#allocator-evidence-established-and-not-established)
25. **Unchanged limitations.**
    - 59 reset-value and 5 PMIC hypotheses.
    - Immediate model timing.
    - The PMIC error path at `0xb01600d4`.
    - HYP path.
    - Physical cache/TLB behavior.
    - The cause of the silent unbacked read inside Unicorn.
26. **Scope kept.** There is no dlmalloc reconstruction, LMB, `main_loop` execution or Linux. No firmware binary is committed.
27. **Next experiment entry point.** Call `replay(FW, release, scenario, 'I', sha256)`, then `release_for_continuation(policy)` with the six requirements, then install a policy on `rt.h`.
28. **Readiness.** The corrective work is complete for review in draft PR #10. The verifications listed under *Deferred verification* remain for the closeout. Merge readiness is the reviewer's decision.

### Corrective validation

| Configuration | Revision | Run | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|---|
| Firmware-free discovery at the start | `7e53319` | 675 | 627 | 0 | 0 | 48 |
| Firmware-free discovery (local, Python 3.13.18) | `4afc7dd` + documentation | 729 | 675 | 0 | 0 | 54 |
| GitHub Actions `offline-validation` (Python 3.11, no firmware) | `4afc7dd` | 729 | 675 | 0 | 0 | 54 |
| Full discovery: five images, sources, loader windows, host tools (31 min) | `4afc7dd` + documentation | 729 | 728 | 0 | 0 | 1 (opt-in full regeneration, deferred) |
| Earlier combined attempt with `ATM_RELOCATION_FULL=1` | `4afc7dd` | stopped at the 2-hour limit inside the regeneration test | 620 before the stop | 0 | 0 | — (incomplete; not counted) |
| Firmware-backed `tests.test_uboot_relocation` alone | `4afc7dd` | 67 | 66 | 0 | 0 | 1 (opt-in full regeneration) |
| Historical modules (12 modules, all inputs) | `4afc7dd` | 311 | 311 | 0 | 0 | 0 |

The 54 firmware-free skips are optional-input gates: firmware, sources, loader windows, host tools and the opt-in regeneration. Documentation-only commits after `4afc7dd` change no tool, test or evidence file, so these results apply to the final head. GitHub Actions passed on `4afc7dd` and `ec64b7b`.

### Deferred verification

These are deferred to the PR #10 closeout. Each repeats a completed verification on the same implementation fingerprint and inputs, and none has been claimed as passed:

1. `ATM_RELOCATION_FULL=1 python -m unittest tests.test_uboot_relocation.FirmwareBacked.test_regenerate_evidence`, about 75 minutes with 3 workers. Equivalent coverage was completed by generation 2: a fresh `check`, 51 executed with 0 cache reads, byte for byte. The test additionally asserts `stats == {executed: 51}`, which is the same report `check` printed.
2. A further comprehensive regeneration, and the PR #9 520-run DRAM matrix and 35-scenario unified chain replays. These were not rerun on the corrective tree, because the corrections do not touch `tools/uboot_startup.py`, the DRAM or boot-chain tools, or their evidence. Their tests passed within the 729-test all-inputs discovery and the 311-test historical-module run.

### Commands

```sh
FW=/path/to/firmware SRC=/path/to/sources LOADERS=/path/to/loader-windows
python tools/uboot_relocation.py --firmware-dir $FW --jobs 3 check --report report.json   # fresh, no cache reads
python tools/uboot_relocation.py --firmware-dir $FW --jobs 3 evidence --cache DIR          # fresh, store results
python tools/uboot_relocation.py --firmware-dir $FW --jobs 3 evidence --cache DIR --resume --report r.json
python tools/relocation_compare.py OLD.json evidence/firmware/uboot-relocation.json
env -u ATM_FIRMWARE_DIR python -m unittest discover -s tests
ATM_FIRMWARE_DIR=$FW ATM_SOURCES_DIR=$SRC ATM7039S_STOCK_LOADERS=$LOADERS ATM_RELOCATION_FULL=1 \
  ATM_RELOCATION_JOBS=3 python -m unittest discover -s tests -v
```

A resumed build is a convenience. Only `check` or the full-regeneration test demonstrates fresh reproduction.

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
3. **Checkpoint identity.** The historical startup identity omits banked registers and SPSRs, most CP15 registers, the written-MMIO set, GPIO timing/sample state, the PMIC log, loader bookkeeping and pending model events. `extended_state` binds them as a versioned extension, and `replay_checkpoint` verifies it optionally. Checkpoints C–I (format 1; superseded by format 2 in the [corrective review](#corrective-review-of-part-3)) bind predecessor, startup B, firmware, scenario, machine and extended digests, trace digests, GD/BD, region map, model state and injections. [Details](uboot-relocation-reconstruction.md#corrections-and-checkpoint-identity)
4. **Policy transition.** At B the tool validates the identity and the independently derived handoff. It deletes the startup code and DRAM hooks by recorded handle and installs relocation-aware execution, write, read and bound policies on the same loader.
5. **Relocation.**
   - Copy: 82,098 iterations (December, `0xa0590` bytes, 4 extra) or 82,154 (March family, `0xa0750`, 0 extra).
   - Records: 65,996 executed across ten runs, with zero mismatches against the reference. The source table and source span are preserved.
   - Relocated text differs from the original only at relocation writes.
   - December extra word: the first record's `r_offset`, written to the first relocated BSS word and cleared by the BSS loop.
6. **Continuation and CPU state.** `bx lr` enters `0x0ff086cc`. VBAR becomes `0x0ff05000`, followed by ICIALLU/DSB/ISB. The BSS clear makes 75,517 or 75,518 zero stores with exact coverage. Slot 2 writes the page table at `0x0fff0000`, sets TTBR0 and DACR, and enables the MMU and D-cache. The HYP limitation is unchanged.
7. **Pointers.** All relocated values point inside the monitor. All 28 runtime, 35 early and 7 vector table entries match. 17 unrelocated linked-like words are candidates only. One real retained source reference was found: `gd->env_addr` (`0x0507901f`), read 3,322 times in slot 14. The original image must stay live through slot 14.
8. **Runtime schedule.** Slots 0–26 return zero and slot 27 enters `main_loop`, identically ordered on every release and medium. The [per-slot table](uboot-relocation-reconstruction.md#board_init_r-and-the-runtime-schedule) gives the effects.
9. **Heap and allocations.** The original `mem_malloc_init` clears all `0x2040000` bytes. 122–137 `malloc`/`calloc` entries are observed before I (format 1 counted each `calloc`'s nested `malloc` as a call; corrected to 113–127 outer requests, all rows recorded, in the [corrective review](#corrective-review-of-part-3)). The display framebuffer (`0x0fc00000`) and kinfo (`0x0fb00000`) lie inside the reserved arena (`heap_ownership`).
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

The [reproduction section](uboot-pre-relocation-reconstruction.md#checkpoints-and-replay) covers both checkpoints, raw trace output, the reference and control suites, exact evidence regeneration and reconstruction of the stopped live machine for the next experiment. The [PR #9 replay commands](sd2-boot-research-handoff.md#reproduce-the-closeout) still apply. Continuous U-Boot startup is opt-in and leaves the earlier execution code and committed evidence in place.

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

Use the [reproduction commands](uboot-static-reconstruction.md#reproduction) to prepare the five firmware images and 27 source files. For the historical replay, set `ATM_FIRMWARE_DIR`, `ATM_SOURCES_DIR` and `ATM7039S_STOCK_LOADERS` after preparing the loader windows and additional sources as described in the [PR #9 handoff](sd2-boot-research-handoff.md#reproduce-the-closeout). The test suite has firmware-free cases, firmware and source opt-in cases, and optional host-tool cases.

| Validation | Result |
|---|---|
| Firmware-free discovery | 598 passed, 36 skipped by optional input and host-tool gates, 0 failures |
| Targeted U-Boot tests with all inputs | 12 synthetic, 3 firmware-backed and 1 source-backed passed, 0 skips or failures. The formula control called the reservation routines independently on all four payloads. |
| Static evidence | Regenerated byte for byte from the five expanded images |
| Source verification | 27 new source pins and 5 historical contract references verified |
| Repository validation | Research schema and generated reference checks, bootloader contract validation, catalogue and HTML rendering passed |
| Capture-shell portability | Six checks passed separately, including host BusyBox and the firmware-backed Koriki BusyBox check under QEMU ARM user-mode |
