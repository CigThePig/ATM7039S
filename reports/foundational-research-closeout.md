# Foundational boot research closeout

Historical report from [PR #10](https://github.com/CigThePig/ATM7039S/pull/10).

Branch `uboot-runtime-reconstruction` → `main`. PR #9 merge baseline `9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3`; last reviewed head before the closeout `8386dc1b72dd60a89eefe8d256d67c02c2764ca1` (equal to the branch head when the closeout began). Software emulation of original instructions, static analysis, pinned public source and synthetic fixtures only. No hardware was touched and no firmware is committed.

## 1. Original objectives

PR #10 set out to reconstruct the RG35XX U-Boot runtime from the PR #9 boot-chain foundation:

* continuous startup and relocation;
* runtime initialization to the command loop;
* a validation architecture that keeps that research affordable;
* memory ownership and reservation safety.

Parts 5–7 (Linux payload placement, implementation contract, closeout) were planned as separate steps.

## 2. Revised scope

The closeout assignment replaced Parts 5–7 with a functional-first scope:

* correct the remaining Part 4 review findings;
* run one bounded continuation toward the Linux entry on the representative scenario (Koriki v1.0 SD2, 256 MiB);
* extract an implementation-ready contract;
* start an optimization register;
* update agent guidance;
* prepare the PR #11 handoff;
* discharge every validation obligation in one cumulative campaign.

Exhaustive reconstruction of the original firmware is explicitly not an objective ([AGENTS.md](../AGENTS.md)).

## 3. What Parts 1–4 and 3B accomplished

| Part | Result | Detail |
|---|---|---|
| 1–2 | Continuous original execution from app.bin through pre-relocation startup (41 scenarios, five releases) and the original relocation copy, every relocation record, BSS clear and runtime slots to the command loop (51-experiment matrix, checkpoints B–I) | [pre-relocation](uboot-pre-relocation-reconstruction.md), [relocation](uboot-relocation-reconstruction.md) |
| 3 / 3B | Corrective review, fail-closed continuation guard, checkpoint identity, tiered validation (`quick`/`targeted`/`smoke`/`affected`/`full`), identity-bound campaigns and page coalescing | [corrections](uboot-runtime-continuation-corrections.md), [workflow](../docs/research-validation-workflow.md), [optimization](research-workflow-optimization.md) |
| 4 | dlmalloc reconstruction, temporal ownership verifier, display-memory reachability, LMB model and live LMB at `bootm` | [report](uboot-memory-ownership-reconstruction.md), [layout](../docs/boot-memory-layout.md) |

## 4. Final corrective findings (A1–A6)

All six findings were independently confirmed against the code at `8386dc1`. They were corrected with focused regression tests ([report §12](uboot-memory-ownership-reconstruction.md#12-closeout-review-corrections-after-8386dc1)).

| # | Verdict | Correction | Effect on conclusions |
|---|---|---|---|
| A1 DMA containment vs. ownership | Confirmed | Verifier format 2: `authorization_basis`; DMA is `contained-requester-unresolved`, never `owned` | "Every transfer lands in a buffer its requester owns" is revised to "contained in a buffer live at the commit; requester unresolved" |
| A2 Command-loop acceptance | Confirmed | Independent load declaration (PR #9 model plus card files); full-extent coverage and content checks; CPU stores below the arena observed; no default acceptance; guard violations explicit | Koriki: four loads complete, three byte-identical to the files, no unexpected access |
| A3 Campaign result integrity | Confirmed | Campaign format 3: per-record result digest; dependents bound to the consumed result's digest; strict record validation; atomic writes kept | None |
| A4 Verifier consistency | Confirmed | Lifetime nesting, operation-as-parent, writer/owner mismatch, delegation and cross-reference checks; unknown ends kept as uncertainties | None (no finding on any reference) |
| A5 Truncated verification input | Confirmed (latent: no consumed field was actually truncated) | Complete consumed coverage; bounds declared; complete freed-range lookup; guard `violation_count` | None |
| A6 Exception-stack text | Confirmed | Description generated from `banked_at_end` (IRQ SP `0x0debff4c`, FIQ SP `0x0debef4c`; reservation `0x1410`) | Documentation only |

The verification also found two more instances of the A5 class, both corrected: a guard summary that kept only 8 violations, and a call log with a silent 512-row limit. It found and fixed a pre-existing CLI bug: `uboot_memory.py main-loop` passed the block budget as the lifetime history.

**Evidence regeneration.** One fresh format-3 campaign (22 experiments: 18 stage 1 + 4 stage 2, 0 reused, 0 failed, 11 min 52 s with 4 workers) reassembled the three Part 4 documents. A structural comparison with the committed versions shows only:

* added bound fields;
* the A1 access classes (132 DMA accesses);
* the A6 descriptions (10);
* the verifier format and digests;
* the main-loop `access_check`/`writes_below_arena` sections;
* 3 renamed DMA destination classes.

Every executed observation is unchanged: events, objects, heap states, terminals, block counts and trace digests. Previous digests (`8386dc1`): allocator `4e11ec5c…`, layout `87b5b2a2…`, LMB `7fc29e70…`. The new digests are in `specifications/research-validation-dependencies.json`.

## 5. Representative Linux handoff investigation (B)

`tools/uboot_handoff.py` replays the verified checkpoint I and continues the original instructions under the continuation guard. The run goes through the command loop, `bootm`, `image_setup_linux`, `cleanup_before_linux` and `boot_jump_linux`, and stops before the first kernel instruction. Nothing is intercepted, injected or replaced. The only inputs are the declared runtime models.

* **Terminal.** `continuation-boundary` at `0x8000` after 3,642,606 blocks; 0 guard violations; no pending DMA.
* **Entry state.** r0 = 0, r1 = 0, r2 = `0x03800000`. A32 SVC; IRQ, FIQ and asynchronous aborts masked; SCTLR `0x00c5087a` (MMU, D-cache and I-cache off; branch prediction on).
* **Payloads.** The kernel payload and initrd bytes equal the card files. The heap reconciles with the carried-forward allocator history.
* **LMB at the entry.** Kernel `[0x8000, +0x548e20)`, initrd `[0x2000000, +0x3a43b1)`, FDT `[0x3800000, +0x7080)` and `[SP − 0x1000, 256 MiB)`.
* **FDT.** Totalsize `0x7080`, `/memreserve/` entries `[0x3800000, 0x7000]` and `[0x2000000, 0x3a43b1]`, and `/memory = <0 0x10000000>`. Bootargs: `console=ttyS3 earlyprintk clk_ignore_unused selinux=0 init=/init androidboot.dvfslevel=0x705x androidboot.bootdev=sd boot_dev=sd2`.
* **Reconciliation with the PR #9 bounded reference.** Every compared property is equal except the `allenS500=1` token, and therefore the FDT digest. The runtime models the GPIOC6 strap low, while PR #9's model and the physical OBS-001 read it high. This is a model input, not a firmware difference.
* **FDT discrepancy (B3).** This is an undersized reservation of padding only. The blob's data ends at `+0x6e8f`, the uncovered `[0x03807000, 0x03807080)` is never written (its page is never touched), U-Boot's LMB reserves the full size, and no overlapping allocation or corrupting write occurs. A replacement must reserve the final size, rounded to 4 KiB (BOOT-048).
* **New reliability finding.** The stock U-Boot invalidates the cache over an unaligned DMA buffer in the serial-number read path (BOOT-049). Coherent emulation cannot show the consequence. Replacements must align DMA buffers.

Kernel decompression is not executed. Its extent (`0xaffd14` bytes) and the self-relocating decompressor's workspace (up to ≈ `0x01060b34`) are analytical. They leave 15.6 MiB of margin below the initrd.

## 6. Implementation contract

[Contract §0](../docs/bootloader-initialization-contract.md#0-implementation-summary-pr-10-closeout) gives the following, each with its evidence class:

* the requirement classification (mandatory hardware / Linux, original-only, conditional, policy, diagnostic, optimization, physical);
* the inherited hardware state;
* the Linux entry contract, comparing upstream `booting.rst` at the pinned `adc21867` (locally verified) with the observed handoff;
* safe placement for 256 MiB;
* the two development paths (modern Linux on the existing bootloader; independent bootloader).

## 7. Remaining physical uncertainties

* ROM entry state and acceptance checks.
* PMIC electrical effects.
* Real DRAM training outcomes and retention.
* SD electrical/clock state.
* UART pad access (unverified).
* Display scanout persistence.
* Cache behaviour around DMA.
* The GPIOC6 strap level as read by U-Boot (only its bootargs consequence is observed).
* Secondary-core reset state.

None blocks the start of PR #11 ([readiness](modern-linux-bringup-readiness.md) §6).

## 8. Optimization opportunities preserved

[docs/optimization-opportunities.md](../docs/optimization-opportunities.md) holds 20 entries. The ones ready for investigation are:

* OPT-001: FDT reservation;
* OPT-002: carve-outs vs. allocator;
* OPT-008: DMA alignment;
* OPT-014: SMP.

The DRAM clock and bus width, CPU and voltage policy, vendor reservations, splash and boot time are recorded as deferred, with their risks and measurement methods.

## 9. Validation

### 9a. Final cumulative `full` campaign

One invocation of `validate_research.py full --campaign DIR --report full.json`, with every input: `ATM_FIRMWARE_DIR` (five verified images), `ATM_SOURCES_DIR` (all pins), `ATM7039S_STOCK_LOADERS` (four loaders) and `ATM_MEMORY_FULL=1`. It ran on revision `05aaaf1e77cb4d5ce4a1980d6c96d496073e2c4c` with a clean tree (`dirty: false`). 4 workers, Python 3.13.18, Unicorn 2.1.4; 3,293 s wall.

| Check | Result |
|---|---|
| **Status** | **`passed`**: `executed_checks_passed: true`, `required_checks_complete: true`, `outstanding: []` |
| Compile check | 100 files, 0 errors |
| Committed-evidence integrity | All digests match, including the four regenerated or new documents |
| Tests (`unittest discover`, all inputs) | **872 run, 0 failures, 0 errors, 1 skipped**. The skip is `test_uboot_relocation.FirmwareBacked.test_regenerate_evidence` (`ATM_RELOCATION_FULL`), recorded as *covered* by the 51 fresh relocation experiments of the same implementation |
| Ledger and generated products | `research.py validate`, `bootloader_contract.py validate` and `research.py generate --check` all returned rc 0 |
| U-Boot startup (41 scenarios) | Reproduced byte for byte |
| Relocation campaign | **51 executed afresh, 51 reproduced**, 0 reused, 0 cache reads; reassembled evidence identical (`05a085fc…`) |

Historical obligations, each completed by its tests executing and passing in this invocation:

| Obligation | Status |
|---|---|
| `pr9-sd2-dram-520` (520-run SD0/SD2 DRAM comparison) | completed |
| `pr9-unified-chain-35` (35-scenario unified chain) | completed |
| `contract-replay-16` (16 contract traces) | completed |
| `dram-selector-240` (240-case selector matrix) | completed |
| `ddr-timing` (DDR timing regeneration from the stock loaders) | completed |
| `dram-complete-loaders` | completed |
| `uboot-static-evidence` | completed |
| `source-pins` (27 static, 5 contract, ADFU) | completed |
| `uboot-startup-41` | completed |
| `runtime-source-pins` (9; now discharged by a source-gated test) | completed |
| `part4-memory-campaign` (a second fresh 22-experiment campaign, byte-identical reassembly of all three corrected Part 4 documents) | completed: **independent reproduction of the corrected Part 4 evidence** |
| `pr10-linux-handoff` (fresh H→I run + I→Linux entry, byte-identical) | completed |

Host BusyBox, qemu-user and shellcheck were installed in this environment, so the tests gated on them ran inside the 872 (no skip other than the covered one). The obligations deferred from Part 4 (one `full` with `ATM_MEMORY_FULL=1`, the host BusyBox and qemu-user tests, and the cumulative `affected --base origin/main`, which escalates to `full`) are therefore discharged.

### 9b. Development validation (before the campaign)

* Focused firmware-free modules after each correction: 119 passed, 7 input-gated skips.
* `quick`: 669 run, 0 failures, 57 input-gated skips.
* Development firmware runs on Koriki SD2: H→I lifetimes (row equal to committed, apart from the added bound fields), the corrected `main_loop_run`, and three `uboot_handoff.py` iterations of about 2 min each.
* The fresh Part 4 evidence campaign (§4) and the handoff evidence generation.
* GitHub Actions on `05aaaf1` (offline, Windows operator, browser): passed.

### 9c. Evidence integrity

* Historical evidence was not replaced: relocation, startup, static, unified-chain, DRAM and contract evidence are byte-identical and were re-verified fresh.
* The three Part 4 documents changed only by the corrections in §4, and their previous digests are listed there.
* The handoff document is new.
* All firmware identities were verified by every experiment process.
* Synthetic stress, sensitivity and model-dependent results keep their labels.
* No firmware, image, memory snapshot or extracted loader is committed.

### 9d. Resource use

| Workload | Executions |
|---|---|
| Part 4 evidence campaign | 22 |
| Handoff evidence | 2 (H→I + I→Linux) |
| Final `full` | 51 relocation + 41 startup + 22 Part 4 + 2 handoff + firmware-backed tests |

Development runs: about 6 single-scenario runs.

Not done, by design:

* no new scenario matrix;
* no other release, medium or capacity for the handoff;
* no driver call-chain reconstruction;
* no HDMI, PMIC or interrupt emulation;
* no repeated full campaign.

### 9e. Review of the ready-for-review head (`2f1f8ef`)

An automated review raised four P2 findings. Each was verified against the code, confirmed and corrected in `d8a2abe`:

* **Placement overlap check.** It skipped the kernel decompression workspace because of a row-name prefix mismatch. Rows are now selected by exact name, and a synthetic overlap test covers it. The committed result is still "no overlap".
* **Allocator bin check.** The verifier did not check the backward link of empty bins. It now reports `empty-bin-back-link-mismatch`, with a negative control.
* **Emulator pins.** `requirements-firmware.txt` (Unicorn, Capstone and z3 pins) was classified as documentation. Through `escalate_to_full` it now escalates `affected` to `full`.
* **Escalated completion.** An escalated `affected` plan now applies full-level skip accounting.

A second automated pass on `bd8de13` raised two more P2 findings in the validation tooling. Both were confirmed and corrected:

* **Executed tests.** A class-level skip in `setUpClass` was counted as execution of the class's tests. The child runner now records only tests that actually started.
* **Shared fixtures.** Shared test helpers and fixtures were claimed only by `test-code`, which selects no tests. They now select the `capture-and-lab` suites that consume them, and any unmapped helper escalates.

The full campaign in §9a had exactly one skip, at test level, so its obligation results are unaffected.

`affected --base 2f1f8ef` with all inputs and `ATM_MEMORY_FULL=1` passed: 112 tests, 0 failures, 0 skips. A fresh Part 4 campaign and the handoff reproduction reassembled byte for byte, so the stricter bin check finds nothing on the real heaps. CI passed on `d8a2abe`.

Further automated passes on `bb8e8b4`, `03c39d7` and `80034d5` raised seven more P2 findings, all confirmed and corrected with regression tests that fail on the previous code:

* Part 4 records with a failed process branch nested in a suite are now failure records, so they are re-executed.
* `request2size` uses the firmware's signed comparison for requests `0x7ffffff5`–`0x7fffffff`.
* Firmware-free levels drop `ATM7039S_STOCK_LOADERS`.
* Benchmark comparisons use every repeat and every result digest, and startup results include checkpoint identities.
* Storage/DMA and peripheral model changes select the Part 4 and handoff reproductions.
* `relocation_compare.py` compares the CPU and DMA write traces.

`affected --base bb8e8b4` with all inputs and `ATM_MEMORY_FULL=1` on the clean head `c0cc80e` passed: 206 tests, 0 failures, 1 opt-in skip (`ATM_RELOCATION_FULL`). The Part 4 campaign and the handoff reproduction reassembled byte for byte, so none of these corrections changes committed evidence. CI passed on `c0cc80e`.

## 10. Deferred work

| Item | Reason |
|---|---|
| Continuation to the Linux entry on other releases, media and capacities | One representative scenario answers the implementation question; the others repeat the same code |
| Requester identification for DMA (driver call chains) | Not needed for implementation; recorded as unresolved |
| HDMI/DDC, full PMIC emulation, interrupt paths | Explicitly excluded; no implementation blocker |
| Kernel decompression and kernel execution under emulation | Excluded; analytical bounds suffice |
| `Runtime.verify_live_state` does not compare the block/byte counters or the cumulative trace digests with the checkpoint record (automated review on `eaaed9f`, confirmed) | Fixing it changes checkpoint admission in the core executor and requires a full 51-experiment campaign; proposed to the project owner as a separate change. No committed evidence in this PR depends on it: every Part 4 and handoff experiment starts from a fresh `replay()` whose rebuilt checkpoint record, including its block and trace digests, must equal the committed record's SHA-256. The gap affects reuse of an already replayed runtime (`SharedCheckpoint`, a second `release_for_continuation`) |
| Stock 221203 SD2 partition errors | Input property (truncated 1 GiB image vs. GPT), documented in Part 4 |

## 11. Readiness for PR #11

**Ready to begin implementation, with explicitly identified preliminary requirements:**

* a diagnostic channel;
* a reproducible kernel build;
* the spare-media procedure.

See the [readiness handoff](modern-linux-bringup-readiness.md).

## 12. Merge readiness

Every acceptance criterion of the closeout assignment is met:

* the six findings were evaluated and corrected, with regression coverage;
* the representative continuation reached the Linux entry, with its terminal state recorded;
* the placement and entry requirements are documented;
* the contract, the optimization register, the agent guidance and the readiness handoff exist;
* the single cumulative `full` campaign passed with no outstanding obligation;
* CI passed.

The PR is ready for review. The final merge is left to the project owner.
