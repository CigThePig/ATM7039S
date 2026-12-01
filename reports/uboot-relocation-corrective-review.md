# U-Boot relocation: corrective review and revalidation

This review independently checked the defects reported against the PR #10 relocation and runtime work at revision `7e53319a88f7ea672cf312f66ce7565ae7009d28`, corrected those that were confirmed and regenerated the evidence. No commits had been added after the reviewed revision. All work used the five pinned images, public source files, Unicorn/Capstone and synthetic fixtures; no hardware was involved. [Evidence](../evidence/firmware/uboot-relocation.json) · [Relocation report](uboot-relocation-reconstruction.md) · [Handoff](pr10-research-progress.md#corrective-review-of-part-3)

## Baseline

| Item | Value |
|---|---|
| Starting revision | `7e53319a88f7ea672cf312f66ce7565ae7009d28` (PR #10 head, draft) |
| PR #9 merge baseline | `9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3` |
| Relocation evidence | format 1, checkpoint format 1, SHA-256 `4a531df1127b33d44fb9f81022af424a93a6789dd019538c338e9fd9d992a437` |
| Startup evidence | format 2 with correction `STARTUP-CLASS-001`, SHA-256 `1a7ea16a9ad223181115d125f20a6f5bee029e5c2a1f4dea6cd090a0df3141ab` |
| Static U-Boot evidence | SHA-256 `ec692d1aef3f81acf854c9084800c9d34a1c11097d318c16626f273452e98a12` |
| Dependencies | Python 3.13.18 (local), Capstone 5.0.6, Unicorn 2.1.4 |
| Firmware | The five manifest images, verified by size and full SHA-256 on every open |
| Firmware-free discovery at the start | 675 run, 627 passed, 48 skipped, 0 failed |

## Issue resolution ledger

| # | Reported issue | Status | Root cause | Severity | Correction | Regression tests | Evidence impact | Resolution |
|---|---|---|---|---|---|---|---|---|
| 1 | Verifier bounds checks | Confirmed, plus three related defects | `not a and b` parses as `(not a) and b`. The span test accepted any non-negative offset regardless of the upper bound. The guard tests flagged only targets *below* the monitor or copied image. `SparseMemory.load` never marked bytes known. The contiguous host span and the Python copy-count loop were unbounded. | High | `intervals.py` half-open helpers. Reference format 2 with a bounded sparse paged memory, closed-form loop counts and pre-allocation validation. Guards are corrected and `crosses-32-bit-boundary` and `target_region` are added. | `Intervals`, `ReferenceMemory`, `CorrectedReference` (17 assertions fail on format 1, recorded) | Reference predictions for all reference runs unchanged; classification of in-RAM targets outside the old host span corrected | Resolved |
| 2 | Allocator observations and ownership wording | Confirmed, plus an observer defect | U-Boot `calloc` calls `malloc` internally, so every `calloc` was counted twice. `malloc` recorded r1 as an argument. "Ownership" wording overstated a high-water mark. | High for next work | Nested calls carry `depth`/`nested_in` and are excluded from `calls`. Calloc 32-bit overflow and the result class are recorded. All rows are kept, as are pending returns. `heap_ownership` gives explicit terminology, complete CPU/DMA arena spans and no live-allocation map. | `SnapshotIdentity` (pending allocation identity), committed-evidence allocator tests | Calls fall from 122–137 to the outer request count, with high-water marks unchanged | Resolved within scope |
| 3 | Checkpoint identity coverage | Confirmed | Pending DMA and allocator returns were bound by count. SD card `app/rca/blocklen/size` and its histories, PMIC hypothesis state, mappings and observer state were not bound. The stopping boundary was part of the identity and replay rewrote it. Replay did not compare the yielded machine. A post-checkpoint injection ran before a stopping boundary was yielded. | High | Checkpoint format 2: full identities of pending operations, card snapshot, PMIC, mappings and the digest of uncovered mapped contents, loader oracle state, observer digest, and a scenario identity without `through`. Replay checks `verify_live_state`. The stopping boundary yields the pre-injection machine. Executable inventory `runtime_state_inventory.py`. | `SnapshotIdentity`, `FirmwareBacked.test_checkpoint_identity_binds_relevant_live_state` (17 mutations) and further replay, seal and inventory tests | All runtime checkpoint identities change by declaration | Resolved |
| 4 | Cache identity | Confirmed | `RELEASE__SCENARIO.json` was read whenever `ATM_RELOCATION_CACHE` was set, including by `check` and the full-regeneration test | High | `experiment_cache.py`: a content-addressed manifest (schema 2) and staged admission. Legacy files are never read. `check` never reads the cache. `evidence --cache [--resume]` is explicit. Statistics are kept out of the evidence. | `tests/test_experiment_cache.py` (12) | None; final evidence was generated with fresh executions | Resolved |
| 5 | Duplicate `pc` keyword in `stop()` | Confirmed on firmware | The unexpected-write call site passed `pc=`, and `stop()` also sets `pc` | Medium | Reserved terminal fields are protected (`detail_<key>`, `reserved_field_conflicts`). The site reports `store_pc`, `access_state` and width. The first failure is preserved and later ones go to `subsequent_stops`. Exceptions raised in callbacks or the transition become `harness-internal-error`, and `build()` refuses to write evidence containing one. | `TerminalRecords`, `UnicornSemantics`, `FirmwareBacked.test_unexpected_relocation_write_is_a_structured_terminal`, new control `relocation-copy-bound` | No committed run took the path | Resolved |
| 6 | Test-count reconciliation | Confirmed | The handoff mixed configurations and revisions (675 vs 674 vs "674 passed, 54 skipped") | Medium | Separate, revision-identified counts per configuration (below) | — | Documentation | Resolved |

## Additional defects found during the audit

| Id | Defect | Correction |
|---|---|---|
| RELOC-CORR-006 | The MMIO trace encoded reads and writes identically, and an unknown value identically to zero. The write trace truncated values to 32 bits. DMA commits appeared in no trace. | Trace format 2 (`TRACE_ENCODINGS` in the evidence): `cpu_write_trace_sha256`, `dma_write_trace_sha256` and a format-2 MMIO trace with the operation, a known flag, the 64-bit value and a rule digest |
| RELOC-CORR-007 | At G, the BSS store count, relocated vector targets, extra-word clearing, relocation-table preservation and pointer tables were recorded but not enforced | Enforced for reference runs (`bss_result.reference_invariants`) and recorded for controls |
| RELOC-CORR-008 | Writes and DMA were attributed only to the region containing the start address. Block execution was accepted on its start address only. | Accesses are split at region boundaries (`Runtime.pieces`) and block ends are checked against the relocated text |
| — | A read beginning below RAM capacity and ending beyond it was not matched by the `[capacity, …)` read hook | Edge read hook on the last 8 bytes below capacity |
| — | DMA destinations were validated only when the commit mapped pages, one block later | `_queue_dma` validates the whole interval at completion (`dma-out-of-bounds`, not committed) |
| — | A sub-word MMIO read of a word-register model stored a full word at `address & ~3` | Explicit `unmodeled-peripheral` boundary |
| — | An unmodeled SD application command fell through to the ordinary command with the same index | `Unmodeled('unmodeled SD application command')` |
| — | The `Rule` class and the report said hypotheses applied "at recorded consuming sites", but the implementation is register-global | Wording corrected. `reset_hypotheses` records `scope`, value, source, effect, uncertainty and the union of consuming sites. |
| — | The replay test of format 1 passed even though the yielded machine was never compared with the record | `verify_live_state` at every replay and before continuation |

## Emulator behaviour established with synthetic fixtures

`UnicornSemantics` pins four Unicorn 2.1.4 behaviours that the terminal records depend on:

- `emu_stop()` in a code hook prevents the instruction. The relocation and BSS guards' "store not executed" is therefore correct.
- `emu_stop()` in a write hook does **not** prevent the store, and PC still names it. Terminal records from write hooks state `access_state`: `committed`, `partially-committed` or `not-committed`.
- A store crossing into unmapped memory commits its in-range bytes and then faults. A crossing read reaches the unmapped handler.
- An exception raised in a hook propagates out of `emu_start`.

The format 1 report states that Unicorn did not call the unmapped handler for an unbacked read with SCTLR.M set. A minimal synthetic MMU fixture (identity sections, SCTLR.M=1) does reach the unmapped handler for beyond-RAM and crossing reads. On firmware the claim reproduces: with the explicit read bounds disabled, the Koriki `runtime-out-of-bounds` control reads `0x10000100` twice and continues silently to the command loop (15,964,050 blocks). The mechanism inside Unicorn is not isolated. The explicit bound is required, and observations of unbacked reads rely on it rather than on the unmapped callback. The 128 MiB failure is a store, and with the read bound disabled it is still stopped at `0x0fc00000` by the write bound, with the same block count as before. **Superseded in Part 3B (`RELOC-CORR-009`):** the target page `[0x10000000, 0x10001000)` was mapped by the early DRAM-probe stage, beyond the later capacity, so the read was never unbacked and the MMU is irrelevant; Unicorn reports genuinely unmapped reads with SCTLR.M set. The explicit bound remains required. [Investigation](uboot-runtime-continuation-corrections.md#3-unicorn-read-anomaly-explained)

## State-coverage inventory

`runtime_state_inventory.py` classifies every attribute of the loader, GPIO and loader PMIC, the runtime observer and every peripheral model as historical, extended, models, observer, immutable, derived, observational, inactive or unavailable. Firmware-free and firmware-backed tests fail if any live attribute is unclassified. The format 1 omissions that affect later execution are now bound:

| State | Format 1 | Format 2 |
|---|---|---|
| Pending DMA | count | ordered destination, length, SHA-256, source |
| Pending allocator returns | count | every field of every outstanding call |
| SD card | state, width, read count | state, app, rca, blocklen, width, size, backing identity, command and read histories (digest) |
| SD host | registers, transfer digest | plus hypothesis reads and pending field |
| PMIC model | known set and hypothesis reads (unordered) | known, hypotheses, hypothesis reads, access log digest |
| DMA model | registers, transfers | plus hypothesis reads |
| Mappings | not bound | every Unicorn region with permissions, and contents of regions no other digest covers (NoC page, ROM) |
| Loader oracle state | partial | phase, STAT stuck state, memtest flag, training digest, ROM/SFVD flags, instruction count, GPIO window |
| Observer | not bound | phase, armed checkpoints, active slot, completed slots and results, heap state, request high-water, pending relocation store, BSS count, CP15 pending site, injections, console, stack low marks |

Not capturable through the emulator API: TLB, cache and predictor contents, exclusive monitor, CP15 registers outside the recorded set, and HYP/monitor banks. No asynchronous interrupt sources are modeled.

## Checkpoint format and replay

Format 2 records carry `trace_format`, `machine_sha256`, `extended_sha256` (extended format 2), `models_sha256`, `observer_sha256`, `mappings_sha256`, `pending` (DMA rows and the allocation count) and `injection_timing`. The scenario identity excludes the stopping boundary. A replay to any checkpoint therefore produces the full-run identity without rewriting a field. `replay()` requires the record to match its digest and the expected identity. It then calls `verify_live_state`, which recomputes every digest from the live machine. A stopping boundary yields the state recorded *before* any post-checkpoint injection. Injections listed in a record were applied before that record. Format 1 identities are listed in `format_history` with revision and evidence hash.

## Continuation contract

After `run()`/`replay()` the observation hooks are removed and a sealing block hook stops execution before its first block. `continuation_contract()` reports which inherited loader hooks remain and which callbacks still reference the observer. It also reports that write bounds, read bounds, DMA commit and the exception trap are inactive, along with the pending counts. The runtime is safe to inspect but not to execute. `release_for_continuation(policy)` re-verifies the live state and requires `execution-bounds`, `memory-read-bounds`, `memory-write-bounds`, `dma-commit`, `mmio-dispatch` and `exception-trap` before it removes the seal.

## Allocator evidence: established and not established

Established for each run: the arena reservation, its full clear by `mem_malloc_init`, every outer `malloc`/`calloc` request with arguments, caller, slot, result, result class and block numbers, nested calls, the request high-water mark at each store, and complete merged CPU and DMA write spans inside the arena after initialization. The framebuffer fill `[0x0fc00000, 0x0fd2c000)` and the kinfo store at `0x0fb00300` are now listed directly. Both lie inside the reserved arena. This is an overlapping reservation. A collision with a live allocation is not demonstrated.

Not established, and needed by the allocator reconstruction:

1. `free`, `realloc`, `memalign` and `valloc` entries and results, and the lifetime of every chunk.
2. dlmalloc chunk headers, size/flag words, alignment padding and the boundary between the top chunk and `sbrk` (`mem_malloc_brk`).
3. Bin and free-list membership, coalescing and address reuse.
4. Allocator calls made through entry points other than the two observed symbols.
5. Whether later allocations, `bootm` LMB reservations or the kernel/initrd/FDT placement reach the framebuffer or kinfo interval.
6. How the arena's metadata state at checkpoint I maps onto the observed result list.

## Results

| Result | Format 1 (`7e53319`) | Format 2 (corrected) |
|---|---|---|
| Reference runs reaching `main_loop` (checkpoint I) | 10 | 10 |
| Relocation records executed / mismatches | 65,996 / 0 | 65,996 / 0 |
| December copy: iterations, extra bytes, BSS stores | 82,098, 4, 75,518 | unchanged |
| March family copy: iterations, extra bytes, BSS stores | 82,154, 0, 75,517 | unchanged |
| Runtime schedule | 28 slots, slot 27 enters `main_loop` | unchanged |
| Allocator calls per reference run | 122–137 (nested `malloc` counted) | 113–127 outer requests plus 9–10 nested |
| Request high-water marks | e.g. Koriki SD2 `0x0f2c9c40` | unchanged |
| Control outcomes | 25 runs | unchanged; plus `relocation-copy-bound` → `unexpected-relocation-write` (committed) |
| Scenarios | 50 | 51 |
| Evidence SHA-256 | `4a531df1…` | `05a085fcc73bf9f27c01a1aaa98d0108dafdaafc009c65a172cf81ba84f3036f` |

`tools/relocation_compare.py` compared the format 1 and format 2 documents. Execution evidence is identical on all 50 historical scenarios: outcome, PC, address, blocks, executed bytes and the block trace at every checkpoint. Every difference is a declared kind: 74 `checkpoint-identity`, 48 `corrected-classification` (reference format 2) and 26 `corrected-instrumentation` (allocator call counts). None are `execution-behavior` or `unexpected`.

Reproduction runs:

- **Generation 1.** 51 results were executed by the final implementation, assembled through a resumed cache: 47 cache hits from a fresh write-mode run with the same fingerprint, plus 4 freshly executed. This run is not counted as a fresh reproduction.
- **Generation 2.** `check --jobs 3` with no cache reads. All 51 were executed afresh and reproduced the committed file byte for byte (74 minutes).
- **Generation 3 (deferred).** The opt-in full-regeneration test was stopped by a 2-hour session limit before it completed. It is deferred to the PR #10 closeout and not counted ([deferred verification](pr10-research-progress.md#deferred-verification)).

Commands and per-configuration test totals are in [the handoff](pr10-research-progress.md#corrective-review-of-part-3).

## Remaining limitations

The 59 consumed (60 declared; Part 3B count correction) reset-value hypotheses and five PMIC hypotheses are unchanged and unqualified physically. Model timing is immediate. The PMIC error path at `0xb01600d4` (stall control) is unresolved. The HYP path is not executed. Physical cache/TLB behaviour is not established. Unicorn's silent unbacked read with SCTLR.M on firmware is guarded but not explained. The implementation fingerprint is the static import closure of `uboot_relocation.py` under `tools/` and is computed once per process. It does not cover the Python interpreter's own behaviour beyond its version, or data files outside the manifest.
