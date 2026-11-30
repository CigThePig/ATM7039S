# U-Boot runtime continuation corrections (Part 3B)

Starting revision `ab56c35cfb674d0078217f5d6ee259991ffb258e`; PR #9 merge baseline `9b5c34b3e2526c7729d6a2ee9cabced5e400f3a3`. The work is software emulation, public source and synthetic fixtures only, with no hardware interaction. Companion reports: [performance baseline](research-performance-baseline.md), [workflow optimization](research-workflow-optimization.md) and the [handoff](pr10-research-progress.md#part-3b-research-efficiency-validation-architecture-and-runtime-corrections).

## 1. Continuation-policy enforcement

**Defect (confirmed).** `release_for_continuation(policy)` checked only that `policy.provides` named the six capabilities, then called `policy.install()` and removed the seal. The positive test passed an object whose `install` returned the string `'policy-handle'`. A released runtime could therefore execute with no bounds, no DMA commit, no exception trap and stale MMIO routing.

**Correction.** The guard is in [`tools/continuation_policy.py`](../tools/continuation_policy.py); the runtime side is `Runtime.release_for_continuation`, `Runtime.end_continuation` and `Runtime.continuation_contract` in [`tools/uboot_relocation.py`](../tools/uboot_relocation.py).

- **The caller supplies configuration only.** A `ContinuationPolicy` gives executable ranges, stop addresses, a block budget, prohibited write ranges and optional observers. Enforcement always comes from the `ContinuationGuard` that the runtime constructs. Objects that are not `ContinuationPolicy` instances are refused, so declared capability names alone release nothing.
- **The guard creates every hook itself** with `Uc.hook_add` and keeps the handles. A caller cannot return or substitute handles.
  - **execution-bounds:** a block hook. Each block must start and end inside a permitted range. Returning to the original linked image stops as `stale-linked-execution`. Stop addresses end the run before the instruction executes, and the budget bounds it. **Review fix:** every check now runs before a block is accounted. A rejected block executes no instruction, is reported as `rejected_block`, and never enters `blocks`, `bytes` or the trace; the budget therefore admits exactly `budget` executed blocks.
  - **memory-read-bounds:** read hooks over every gap in the permitted read set, plus edge hooks for reads that cross a range end. The permitted set is modeled RAM, the mapped regions above the DRAM window, and declared extras.
  - **memory-write-bounds:** a write hook over `[0, 2^31)` that reports the committed, partially-committed or not-committed state.
  - **dma-commit:** pending model DMA is validated and committed in queue order at the next block start, before any instruction of that block. **Review fix:** a DMA destination must also lie outside every prohibited write range, the same rule as CPU stores (`dma-prohibited-write`, not committed). The behavioural probe checks this whenever prohibited ranges are declared.
  - **mmio-dispatch:** the guard verifies that `h.runtime` routes to this runtime, that the three inherited callbacks are the `RuntimeLoader` methods and are still registered, and it reinstalls the NoC page hooks to the live models. An inactive guard stops on any callback.
  - **exception-trap:** an interrupt hook that records CPSR, SPSR, LR, DFSR/DFAR and IFSR/IFAR.
- **Behavioural probe.** Before the seal is removed, every enforcing callback is called in probe mode with violating and permitted synthetic arguments. Probe mode only records; it never touches the emulator. The release is refused unless each callback behaves as specified, so a subclass that weakens a check fails here.
- **Transactional, fail-closed installation.**
  - The live machine must equal the final checkpoint record before installation and again after it.
  - Any exception deletes every handle the guard created, keeps the seal and records `failed_installations`.
  - A second release is refused because the runtime is no longer sealed.
  - `end_continuation()` removes the guard and reseals the runtime. A further release is then refused, because the machine no longer equals the checkpoint.
- **Delegated stops.** `Runtime.stop` delegates to an active guard. Unmapped-access and model failures raised through the inherited loader callbacks therefore become guard terminals, and the runtime's own boundary terminal is kept.
- **Trace continuity.** The guard extends the runtime's live trace hashes with the format 2 encodings. A continuation's cumulative digests are therefore directly comparable with committed checkpoint records.

**Enforceable versus trusted.** The guard verifies its own callbacks behaviourally and owns its handles. It cannot inspect Unicorn's internal hook table, so a hook that other code adds to `h.uc` after release is outside the contract. This is documented, not detected.

### Tests

[`tests/test_continuation_policy.py`](../tests/test_continuation_policy.py) has 21 synthetic tests. They run on a real Unicorn machine under the production `RuntimeLoader`/`Runtime` release logic, executing hand-assembled A32 whose encodings are checked with Capstone. The 18 required cases map as follows:

| # | Case | Test |
|---|---|---|
| 1 | Missing capabilities | `test_01` |
| 2 | Falsely declared capabilities | `test_02` (duck-typed object refused) |
| 3 | Placeholder handles | `test_03` (string handles refused; weakened `on_write` fails the probe) |
| 4 | Partial installation failure | `test_04` (invalid hook type mid-install: all handles removed, still sealed, a later valid release works) |
| 5 | Modified live checkpoint | `test_05` |
| 6, 7 | Duplicate installation, repeated release | `test_06_07` |
| 8 | Stale callback routing | `test_08` (refused at install; detected while active; a removed guard's callback stops) |
| 9 | Unexpected execution target | `test_09` and `test_09b` (outside the text, stale linked image, block crossing the range end) |
| 10 | Read outside RAM | `test_10` (5 addresses) and `test_10b` (a page mapped beyond capacity) |
| 11 | Write outside RAM | `test_11` (beyond RAM: not committed; prohibited range: committed) |
| 12 | Crossing accesses | `test_12` (LDRD across the RAM top, STR across the top, unaligned in-range page crossing) |
| 13, 14 | Invalid DMA, DMA ordering | `test_13_14` (order, commit before the first instruction, out-of-bounds DMA not committed) |
| 15 | Unknown MMIO | `test_15` |
| 16 | CPU exception | `test_16` |
| 17, 18 | Bounded continuation, reseal | `test_17_18` |
| — | Budget, trace encodings, investigation-only read-bound removal | three further tests |

Firmware-backed tests in [`tests/test_uboot_relocation.py`](../tests/test_uboot_relocation.py):

- **Refusals on a live G.** Placeholder policy, missing capability, and a modified live register.
- **G→H equivalence, both families.** Koriki (March family) and stock-221203 (December family) are replayed to G, released under the guard and stopped at H's PC. The resulting machine digest and the cumulative block, CPU-write, DMA and MMIO trace digests equal the committed H record exactly. Block and byte counts also match. Original instructions under the guard therefore behave as in the continuous reference run.
- **Bounded continuation from I.** Koriki is replayed to the first `main_loop` entry with the MMU on, then continued under the guard for up to 20,000 blocks. The run must end in a structured guard terminal and never in `harness-internal-error` or `emulator-fault`. Observed: `continuation-budget` after 20,000 blocks inside `main_loop`, with no bounds violation, unmodeled access or exception.
- **Process branching.** Two forked branches from one replayed G each reproduce H's digests. A branch that corrupts memory is detected in the child, and the parent still equals G (see [checkpoint reuse](research-workflow-optimization.md#checkpoint-reuse)).

No boot script, command or Linux payload was executed.

## 2. Memory-boundary enforcement

All Part 3 bounds are unchanged in the reference observer:

- the write hook ends at capacity;
- writes and DMA are split at region boundaries;
- the beyond-capacity read hook and the edge read hook remain;
- DMA is validated at queue and commit time;
- block ends are checked against the relocated text.

The guard keeps an equal or stronger set after release. Its read bounds cover every unmapped gap up to `2^32`, not only `[capacity, 2^31)`.

| Audited case | Enforcement | Test |
|---|---|---|
| Read starting outside RAM | Unmapped handler for unmapped pages; gap hooks for mapped-but-forbidden pages | `test_10`, `test_10b` |
| Read starting inside RAM and crossing its end | Edge hook | `test_12` (LDRD) |
| Write outside, crossing capacity | Write hook before the store; state recorded | `test_11`, `test_12` |
| Unaligned and page-crossing accesses in range | Lazy mapping of the next page | `test_12` |
| Multiword loads/stores | Unicorn reports each word; every word passes the hooks | `test_12` |
| Top of the 32-bit space | Gap hooks extend to `2^32`; the relocation reference rejects wrap (`crosses-32-bit-boundary`) | `test_10`; `ReferenceMemory` |
| DMA destination intervals | `iv.covers(0, capacity, …)` at queue and at commit; under the guard also every prohibited write range | `test_13_14`, `test_13b`, `test_13c` |
| Sub-word or unaligned MMIO writes to word-register models | Refused as `unmodeled-peripheral` with `model_updated: false`, the same rule as reads (the containing word is matched, so a byte store inside a model register cannot bypass it) | `MmioWriteWidth` |
| Unexpected mapped regions | Identity binds the canonical mapping list; mutation test | `test_checkpoint_identity_binds_relevant_live_state` |
| Fetch outside executable ranges | Block hook; unmapped fetch handler | `test_09`, `test_09b` |
| Accesses after MMU enablement | Probes on the replayed I (§3) | `unicorn-read-anomaly.json` |

## 3. Unicorn read anomaly: explained

**Part 3 claim.** "Unicorn did not call the unmapped handler for an unbacked read with SCTLR.M set". The corrective review added: "the mechanism inside Unicorn is not isolated".

**Investigation.** [`tools/unicorn_read_anomaly.py`](../tools/unicorn_read_anomaly.py) wrote [`evidence/firmware/unicorn-read-anomaly.json`](../evidence/firmware/unicorn-read-anomaly.json). It replays Koriki SD2 to I and records the translation state:

| Register | Value |
|---|---|
| SCTLR | `0x00c5187f` |
| TTBR0 | `0x0fff0000` |
| TTBCR | 0 |
| DACR | `0xffffffff` |

The firmware's L1 table maps every 1 MiB section flat. DRAM sections use `0x...c1e` (C=1, B=1, AP=3, XN=1) and every other section uses `0x...c12` (C=0, B=0, AP=3, XN=1). One-instruction probes (`ldr r2, [r1]` from a scratch page) on that live machine gave:

| Target | Condition | Reported? | Mechanism |
|---|---|---|---|
| `0x10000100`, `0x10000000` | MMU on | No; reads 0 | **The page `[0x10000000, 0x10001000)` is mapped** |
| `0x10000100` | SCTLR.M cleared and TLB flushed | No; reads 0 | Same mapped page: the MMU is irrelevant |
| `0x10000100` | Section changed to normal write-back or strongly-ordered memory | No | Same |
| `0x10000100` | Section replaced by a fault descriptor | Yes: data abort (exception 4) | Translation fault |
| `0x1ff00000`, `0x7ffff000`, `0x90000000` | MMU on | Yes: the unmapped handler runs | Unmapped pages |
| Highest unmapped page below the RAM top | MMU on | Handled: the inherited handler maps it lazily | Normal lazy mapping |

**Provenance of the page.** Replaying the boot chain to startup checkpoint B with a `mem_map` recorder shows the source. While the loader probes DRAM capacity, before `flat_limit` exists, the early harness's lazy DRAM-window handler maps page `0x10000000` (`uboot_startup._unmapped` → `unified_loader._unmapped` → `dram_complete._unmapped` → `ddr_emulate._unmapped`). The page is in `dram_pages`, so it is already bound into every machine identity. It is the only DRAM-window page at or above the 256 MiB capacity.

**Minimal reproduction.** A fresh Unicorn instance with the recorded translation state reports the read. Mapping one page at the capacity boundary is enough to make it silent, with the MMU on or off. `test_10b` pins this, and shows that the guard's gap hook still reports it.

**Conclusion.**

- The read was never unbacked. It reads a page that the modeled early DRAM stage mapped above the capacity declared later.
- Unicorn 2.1.4 calls the unmapped handler correctly with SCTLR.M set.
- The explicit read bound remains **required**, because that inherited page exists, and it is retained.
- The Part 3 wording is superseded by declaration (correction `RELOC-CORR-009` below). The committed evidence does not contain the claim and is unchanged.

| ID | Component | Kind | Summary | Effect |
|---|---|---|---|---|
| `RELOC-CORR-009` | documentation | explanation | "Unbacked read not reported with SCTLR.M set" is superseded: the target page was mapped by the early DRAM probe stage, beyond the later capacity | No evidence change; explicit bounds unchanged and still required; reports annotated |

This is recorded in the reports rather than in the evidence `corrections` list. Adding it to that list would change the evidence bytes for a documentation-only correction.

## 4. Peripheral hypothesis quality

[`tools/hypothesis_audit.py`](../tools/hypothesis_audit.py) wrote [`evidence/firmware/hypothesis-audit.json`](../evidence/firmware/hypothesis-audit.json).

**Count correction.** `RESET_HYPOTHESES` declares **60** registers. Part 3 reports "59", which is the number consumed. Across the committed 51-run matrix, 59 are consumed by at least one run; `CMU_SD2CLK` (`0xb0160058`) is declared but consumed by none, since the SD2 clock is always written before it is read. The evidence lists all 60. This is a documentation correction only.

**Scope.** All 60 reset hypotheses are register-global, as before: value 0 answers any read before the firmware stores to that word. The audit does not claim site restriction, and none is enforced.

**Per-register record, for each family** (Koriki for March, stock-221203 for December):

- address, name, value and width;
- consuming linked sites and the runtime slots that read the register;
- a bounded static data-flow classification of each consuming load, using up to 24 straight-line instructions, stopping at branches and calls.

The value is classified by where it flows: a comparison or flag-setting instruction (control flow), an address, a call argument, a store back to the same register (read-modify-write), or another store.

**Static results (both families identical):**

- In each family's SD2 reference, 59 of the 60 declared reset hypotheses are consumed; `CMU_SD2CLK` is never read.
- Only the 32 `GICD_ICENABLERn` words feed a comparison directly (`cmp r1, #0`, slot 23 interrupt-init).
- None feeds an address computation.
- The others are read-modify-write or stored values in board-init, power-init, mmc-init, stdio-devices and the display path (slot 20, mislabeled "jump-table" in the static table; see Part 3).
- `HDMI_CR` is read-modify-write, but its stored bit 29 is read back later from the register file and compared. It therefore steers control flow **indirectly**, which the static window cannot see.
- The five PMIC hypotheses are read 1–3 times each through the modeled I2C bus.

**Sensitivity experiments.** These are synthetic: original instructions run with one alternative modeled value, two families each, and are never treated as physical evidence. Variants were chosen from the audit; there is no Cartesian product.

| Variant | Result (both families) |
|---|---|
| `GICD_ICENABLERn` all-ones | Same block count; only the slot 23 MMIO writes differ; reaches `main_loop`; identical slots and allocations |
| `HDMI_CR` bit 29 set (hot-plug) | Display path changes: LCD panel initialization disappears, allocations fall from 126 to 99 (Koriki) and 116 to 91 (December), and a new unmodeled dependency at `0xb0170020` stops slot 19 |
| PMIC `WALLVADC` full-scale | Charger path (`wall_mv=29995`): the normal-OS message and the MMC initialization disappear, and a new dependency appears (PMIC register `0x37`) in slot 11 |
| PMIC `BATVADC` full-scale | The "battery may not exist" warning disappears; reaches `main_loop` with about 8,200 fewer blocks |

**Interpretation.** The hypotheses that matter for later research are HDMI hot-plug (display ownership, allocation count and placement) and the wall-adapter ADC (boot path selection). Both decide which code runs before `main_loop`. The physical values remain unknown. A read-only capture of `HDMI_CR` and the ATC2603C ADC registers on the original device would retire the two most consequential hypotheses.

## 4b. Review findings after Part 3B (all confirmed and fixed)

| # | Finding | Verified | Fix | Regression test (fails on the previous code) |
|---|---|---|---|---|
| 1 | Guard DMA ignored prohibited write ranges | Yes: `dma_valid` checked only RAM bounds | DMA obeys the same prohibited ranges as CPU stores; probed at release | `test_13b`, `test_13c` |
| 2 | Resumed campaigns could keep verdicts compared against older committed evidence | Yes: identity bound code and inputs, not the expected evidence | Campaign identity includes the committed evidence SHA-256; each verdict records `compared_against`; mismatches are rejected and re-executed; a worker refuses evidence that changed after planning | `CampaignJournal` (3 tests) |
| 3 | `full` could report success with required checks outstanding | Yes | `executed_checks_passed`, `required_checks_complete`, `outstanding`; status `passed`/`incomplete`/`failed`, exit 0/3/1. Obligations name their discharging tests and are completed only when those executed and passed | `Completion` (3 tests) |
| 4 | Sub-word or unaligned writes reached word-register models | Yes. No committed run makes such a write (all 51 `accesses` lists checked), so evidence cannot change | Same width and alignment rule as reads, containing-word lookup | `MmioWriteWidth` |
| 5 | Guard counted and traced a block before rejecting it | Yes | Checks before accounting; `rejected_block` reported separately | `test_rejected_block_is_not_counted_or_traced`, `test_budget_terminates` |

**The reference observer's convention, unchanged.** Finding 5 concerned the new guard. The Part 3 reference observer (`Runtime._block`) has a fixed format 2 convention, which stays as committed:

- A block stopped by the instruction budget is counted in `blocks` but not in the block trace.
- A block stopped as an unexpected or stale execution target is counted and traced.

In both cases the block's instructions do not execute. For terminal-stopped controls, `blocks` therefore means blocks *dispatched*, not blocks executed. Changing that would change committed identities, so it is documented rather than altered.

**Reporting correction.** The firmware-backed discovery at `fe9f3d3` executed and passed the contract replay (`test_replay_is_byte_identical`, 16 cases) and the 240-run selector matrix (`test_selector_matrix_reproduces`). The handoff had listed both as not run. They are now mapped to their tests, so the runner computes their status.

## 5. Checkpoint identity

- **Optimizations.** None of them enters an identity. The host-backed page backing and the register readers live on the `Uc` object, not on checkpointed loader or runtime attributes. The mapping identity uses `dram_backing.canonical_regions`, which returns the region list Unicorn would report without coalescing. Timing and cache statistics are written only to reports.
- **Inventory.** `runtime_state_inventory.py` is unchanged, and every live attribute is still classified. The continuation guard is held inside `sealed`, which is classified as observational.
- **Sensitivity runs** record their overrides as an injection, so their identities can never equal reference identities.
- **Equivalence.** All 51 experiments were re-executed with the optimized code and compared with the committed evidence (§6).

## 6. Results

- **Equivalence.** The full campaign on the final implementation `84164c4` executed all 51 experiments afresh: all reproduced, and the reassembled relocation evidence is byte-identical.
- **Tests.** Every firmware-backed relocation test passes, including the two G→H equivalence tests, the I continuation and the process-branching test. That last test exposed a `MAP_SHARED` defect in the new page backing, now fixed and pinned by a firmware-free test.
- **Details.** See the [handoff](pr10-research-progress.md#part-3b-research-efficiency-validation-architecture-and-runtime-corrections) for the validation tables.

## 7. Remaining limitations

- The physical values of the 60 declared (59 consumed) reset and 5 PMIC hypotheses are unknown, and the sensitivity results are synthetic.
- Physical cache/TLB behaviour and the HYP path remain unverified.
- The PMIC error path at `0xb01600d4` is unmodeled.
- The guard cannot detect hooks added to `h.uc` after release by other code.
- Process branching requires POSIX `fork`.
