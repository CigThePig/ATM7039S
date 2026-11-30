# Research workflow optimization (Part 3B)

Baseline revision: `ab56c35cfb674d0078217f5d6ee259991ffb258e` ([baseline measurements](research-performance-baseline.md)). The optimized implementation was committed as `9ccfb209cced7581dfb96f1474409eb6f08c1db3`. The final implementation is `84164c4`. It changes the host memory of the page backing from the anonymous-`mmap` default `MAP_SHARED` to `MAP_PRIVATE`, after the process-branching test showed that a forked child wrote through to its parent. The full campaign was re-executed on `84164c4`: 461 s, 51 reproduced, byte-identical. All measurements were taken on the host described in the baseline report, are n = 1 unless stated, and are nondeterministic; none of them enters evidence.

## Implemented changes and measured effect

| # | Change | Why (measured) | Effect |
|---|---|---|---|
| 1 | **Host-backed page coalescing** ([`dram_backing.py`](../tools/dram_backing.py)). Pages are still mapped one at a time at first touch. At a basic-block boundary, every 64 newly mapped pages, contiguous mapped DRAM pages are re-registered as one region backed by host memory with the same bytes. The mapping identity uses the canonical (uncoalesced) region list | `mem_map` was 140 s of 459 s in the profile; its cost grows superlinearly with region count | December reference 228.9 → 64.9 s; Koriki 261.3 → 88.7 s; identical digests |
| 2 | **Batched SP/CPSR read** in the block hook (one `uc_reg_read_batch` call) and a direct core-register path in `RuntimeLoader.reg` | 34.8 M string-keyed register reads | December 64.9 → 60.4 s |
| 3 | **Direct CP15 reads** (prebuilt `UcRegCP` structures, same C entry point) and a **memoized Capstone decode** in the CP15 site hook | 178 k calls × 32 CP15 reads plus a new disassembler per call | December 60.4 → 53.3 s |
| 4 | **Maintenance stops**: the runtime stops before a block (proven to prevent the block from executing) and resumes at the same PC | Coalescing must happen outside memory callbacks | Coalescing adds no observable state |
| 5 | **Shared verified fixture**: `SharedCheckpoint` serves 4 firmware tests from one Koriki C replay, verified before and after each use | Four identical replays | 3 fewer replays per firmware test run |
| 6 | **Process branching** ([`checkpoint_branch.py`](../tools/checkpoint_branch.py)) | Repeated continuations from one expensive checkpoint | A branch costs a `fork` instead of a replay (G replay ≈ 5 s, I replay ≈ 55–90 s) |

The observer still executes every original instruction and sees every block and store, in the same order and with the same safety checks. Nothing is skipped, synthesized or pre-filled. Reads and writes still map only the pages the firmware touches.

### Equivalence

- **Short runs.** Every `benchmark_research` comparison reports `identical_result: true`: the checkpoint SHA-256s, block counts and block, CPU-write and MMIO trace digests are identical.
- **Synthetic tests.** [`tests/test_research_performance.py`](../tests/test_research_performance.py) runs the same store/load program on a machine with and without coalescing. Registers, memory, the mapped page set and the store sequence are identical, and the canonical regions equal the uncoalesced list. Direct register and CP15 reads equal `Uc.reg_read` and `Uc.cpr_read`.
- **Firmware matrix.** The `full` campaign executed all 51 experiments afresh with the optimized code. All 51 reproduced, and the reassembled relocation evidence is byte-for-byte identical: SHA-256 `05a085fcc73bf9f27c01a1aaa98d0108dafdaafc009c65a172cf81ba84f3036f`, unchanged.

## Before and after

### Single experiment (execution speedup; same workload, same host)

| Workload | Before s | After s | Speedup |
|---|---|---|---|
| December runtime reference (stock-221203 SD2) | 228.9 | 53.3 | **4.3×** |
| Koriki runtime reference (SD2), after change 1 | 261.3 | 88.7 | 2.9× |
| Koriki runtime reference, final (from the campaign, 4 parallel workers) | 261.3 (alone) | 75.1 | ≈3.5× (the after figure includes parallel contention) |
| Relocation to E / copy control | 5.24 / 5.13 | 5.25 / 5.16 | 1.0× (dominated by image verification and startup) |

### Full 51-experiment matrix (parallel throughput; identical workload)

| Run | Workers | Wall | Experiment CPU (sum) | Cache reads |
|---|---|---|---|---|
| Baseline `uboot_relocation.py check` at `ab56c35`, this host | 4 | **2,713 s** (45 min 13 s); reproduced byte for byte | 10,597 s (process user time) | 0 |
| Part 3B `validate_research.py full` campaign at `9ccfb20`, this host | 4 | **453 s** (7.6 min) for the experiments; 501 s including the startup check and ledger commands | 1,794 s | 0 |
| Corrective review (different host, for reference only) | 3 | ≈74 min | — | 0 |

**Equivalent-workload speedup on this host: 6.0× wall (2,713 → 453 s), 5.9× CPU (10,597 → 1,794 s).** Both runs execute the same 51 experiments afresh with 4 workers, and both reproduce the same evidence bytes. The gain comes from faster execution of each experiment, not from doing less work. Longest-first scheduling keeps the tail short. The 75 s Koriki references start first, and the 4 s controls fill the gaps.

### Reduced repeated work (workload reduction, not execution speed)

| Situation | Before | Now |
|---|---|---|
| Ordinary development feedback | Full firmware-free discovery, 131 s | `quick`: 581 tests plus compile, evidence-digest and ledger checks in 31.8 s, no firmware |
| Changing one subsystem | Full 51-matrix `check` | `targeted`/`affected`, which selects only claimed components; an early `--through` stops after the property is shown |
| Integration check | No defined set | `smoke`: 4 experiments, 80 s wall |
| Resuming after an interrupted batch | Re-execute, or admit cache entries | Campaign `--resume` reuses only identically bound fresh results (smoke: 4 reused, 0 executed, 3.8 s) |
| Several continuations from checkpoint I | One replay each (≈ 55–90 s) | One replay plus a `fork` per branch |
| Opt-in `ATM_RELOCATION_FULL=1` repeat of `check` | A second identical 51-matrix run | Not repeated; covered by the campaign (same code, inputs and assertions) and recorded as such |

### Cache-assisted speedup

The content-addressed experiment cache is unchanged: schema 2, legacy entries never read, `check` never reads it. `evidence --cache DIR --resume` still reassembles the document in seconds when every entry matches. A finer-grained fingerprint was **rejected** (see below), so there is no new cache-assisted speedup to report.

## Validation architecture

- **Levels.** `quick`, `targeted`, `smoke`, `affected` and `full` ([workflow](../docs/research-validation-workflow.md)). Each prints a plan (`--dry-run`) with components, reasons, tests, experiments, estimates and workers.
- **Dependencies.** [`specifications/research-validation-dependencies.json`](../specifications/research-validation-dependencies.json) defines 25 components with their paths, symbols, impact, downstream components, tests and experiment sets.
  - Changes inside `uboot_relocation.py` and `uboot_runtime_models.py` are mapped per symbol by AST comparison, so comment-only edits select nothing.
  - An unclaimed file or symbol escalates to `full`.
  - A test requires every tool, specification and executor symbol to be claimed.
- **Experiment selection.** By release, family, medium, capacity, scenario, group and `RELEASE/SCENARIO@CHECKPOINT`, with `--through`. A checkpoint record is identical whether a run stops there or continues, because format 2 scenario identities exclude the stopping boundary. That makes early-stopping checks against committed records exact (`prefix-reproduced`).
- **Campaigns.**
  - Atomic per-experiment results and `.running` markers for interrupted work.
  - Plan identity = implementation fingerprint + per-experiment input-manifest keys; incompatible campaigns are refused.
  - Reports separate executions of this invocation from earlier ones.
  - Never read from the experiment cache.
- **Resources.** Workers are chosen automatically from the CPU count, the cgroup quota and available memory (450 MiB per worker; measured peak 336 MiB). Each experiment runs in its own forked process (`maxtasksperchild=1`), and results are ordered deterministically on assembly.
- **Reports.** Machine-readable JSON: plan, resources, tests, commands, per-experiment status, duration, peak RSS, provenance, and evidence-reassembly digest. Timing is listed as nondeterministic.

## Checkpoint reuse

**Adopted: process-isolated branching.** `fork` duplicates the complete machine copy-on-write, including state the emulator cannot expose (TLB, caches) and every Python model. There is therefore no snapshot completeness argument to make. Branches were validated against genuine continuous execution:

- Two branches from one replayed Koriki G each ran under the guard to H. Each reproduced H's committed machine digest and all four cumulative trace digests, the same as the committed continuous run.
- A corrupting branch was detected in its child, and the parent still verified as G afterwards.
- The parent is verified against the record before and after every branch.

**Rejected: portable or in-process snapshots.** Unicorn context save covers CPU registers only. Restoring DRAM, MMIO backing, mappings, peripheral models, pending DMA and allocation observations, observer state and hook ownership piecewise would need its own completeness proof. It would also yield no executable state beyond what a verified replay plus `fork` already provides. There is no proprietary snapshot file.

**Not supported:** restoring a failed or interrupted continuation. Replay again; the guard reseals the runtime and a moved machine cannot be released again.

## Rejected or deferred

| Approach | Decision | Reason |
|---|---|---|
| Session-scoped image verification (skip re-hashing) | Deferred | 0.7–3 s per experiment process, about 4% of a runtime experiment. The only safe insertion point is `predram_analysis.load_image`, a historical PR #9 dependency. Changing it would oblige re-execution of the 520-run DRAM and 35-scenario chain replays. Every process keeps full verification |
| Buffered trace hashing | Deferred | About 13 s of the profiled run; an estimated 2–4 s unprofiled. Diminishing return next to the hook-dispatch floor |
| Finer cache fingerprints (presentation code excluded) | Rejected for now | Document-level constants live in `uboot_relocation.py` beside execution code. Excluding them safely needs a module split, and `check`/`full` never use the cache anyway |
| Analytical heap-clear model | Rejected | It would replace original instructions in reference mode |
| Removing or sampling hooks during the heap clear | Rejected | It would weaken detection of nonzero stores, widths, destinations and exits. Only bookkeeping was optimized |

## Remaining opportunities

- Per-event hook dispatch is now the floor: about 4 µs per block plus store on this host.
- Buffered trace hashing.
- A finer cache identity after moving document text out of the executor module.
- Lighter `test_runtime_capture` (55 s) and `test_lab` (17 s); they are excluded from `quick` and still run in CI.
