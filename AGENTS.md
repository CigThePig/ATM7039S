# Instructions for agents working on ATM7039S

## Purpose: functional-first development

The goal of the project is a modern, open Linux-based system on the original ATM7039S-based Anbernic RG35XX, eventually replacing unnecessary proprietary boot components and improving on the manufacturer's implementation. Reverse engineering exists to enable independent, reliable and improved software. **Comprehensive reconstruction of proprietary firmware is not an objective in itself.** The foundational research phase closed with PR #10; start from [reports/modern-linux-bringup-readiness.md](reports/modern-linux-bringup-readiness.md), the implementation summary in [docs/bootloader-initialization-contract.md](docs/bootloader-initialization-contract.md#0-implementation-summary-pr-10-closeout) and the [optimization register](docs/optimization-opportunities.md).

**Prioritize work.** Classify each proposed investigation before starting it:

* **Essential:** removes an implementation blocker or addresses a material safety or reliability concern. Do it.
* **Useful:** reduces a meaningful engineering risk or enables a plausible optimization. Do it selectively, when the cost is proportionate.
* **Optional:** improves completeness without advancing implementation. Record it as a deferred item; do not perform it automatically.

**Scope discipline.** New discoveries do not expand the current assignment. If an unknown is not needed for the current functional milestone, identify the exact blocking operation, decide whether it matters for the modern Linux or independent-bootloader path, try one narrowly scoped resolution with existing evidence, and otherwise document and defer it. Do not turn a corrective review into unrelated research, and do not build new infrastructure for one nonessential unknown.

**Experimental discipline.** Use representative experiments during development (for boot-chain work: Koriki v1.0 SD2 at the modeled 256 MiB); widen coverage only for a concrete question. Use existing tooling before designing new tooling. Prefer a physical observation when it is safe, authorized and more informative than emulation. Keep observations, assumptions and conclusions distinguishable; never report synthetic or emulated behaviour as physical validation; preserve historical evidence; do not weaken evidence standards to go faster.

**Operator tooling:** long-running scripts must show current stage, measurable progress/percentage, elapsed time, and periodic activity when total work is unknown; report clear success, warning and failure states. Optical decoders report unique QR frames recovered versus expected. Do not invent ETA or progress.

**Optimization discipline.** Record opportunities in [docs/optimization-opportunities.md](docs/optimization-opportunities.md). Claim an improvement only against a measured working baseline. Correctness and hardware safety come before speculative performance; clock, voltage and DRAM-timing changes need separately authorized physical validation.

## Validation and evidence method

Read [docs/research-validation-workflow.md](docs/research-validation-workflow.md) once. It is the standing validation method. In short:

1. **Plan first.** Run `python tools/validate_research.py <level> --dry-run` before anything expensive. Do not run the full 51-scenario matrix during development.
2. **Iterate with `quick`** (no firmware, under a minute). Use `targeted --component C` or an explicit selection (`--release/--family/--medium/--scenario/--group/--through`) for the subsystem you change, and stop at the earliest checkpoint that shows the property.
3. **Before review:** run `affected --base origin/main`. If it escalates to `full`, run `full --campaign DIR` once, after the code is stable. Use `--resume` with the same directory after an interruption. Never restart compatible completed work.
4. **Evidence integrity.** Reference evidence comes only from original firmware instructions under declared models. Never replace firmware routines, skip loops, pre-fill memory or fabricate results to save time. Cache hits, campaign reuse, prefix checks, synthetic sensitivity runs and committed-evidence checks are reported as what they are, never as fresh reproductions.
5. **Regenerating evidence.** Only for a deliberate, versioned change. Classify differences with `tools/relocation_compare.py`, keep the old identity in `format_history`, and update `evidence_digests` in `specifications/research-validation-dependencies.json`.
6. **Continuing past a checkpoint.** Call `replay(...)`, then `rt.release_for_continuation(continuation_policy.ContinuationPolicy(...))`, then `guard.run()`, then `rt.end_continuation()`. Use `checkpoint_branch.branch` to try several continuations from one replay.
7. **New code must be claimed.** Every new tool file or executor symbol must belong to a component in the dependency specification (a test enforces this for `tools/` and the executor modules).
8. **Performance claims.** Measure with `tools/benchmark_research.py` on the same workload before and after, and require `identical_result: true`. Keep timing out of evidence and identities.
9. **Scope and safety.** Physical tests are performed by the project owner under an approved plan on a spare microSD card, never on the known-good card and never with intentional internal-storage writes. For direct ADB metadata collection only, a local agent may operate on the owner’s Windows host under the exact reviewed plan and with explicit session authorization. The owner connects the handheld and observes it. All other agent work is offline. See the [direct ADB session plan](adb_research/physical-validation.md) and [spare-card risk assessment](reports/spare-card-risk.md). Preserve original, narrowly scoped physical research captures when the owner approves publication and the evidence review in [CONTRIBUTING.md](CONTRIBUTING.md) is satisfied. Do not publish unrestricted memory dumps, secrets, personal identifiers, or complete proprietary firmware images; keep uncertain third-party material clearly identified. Report skipped or deferred validation as skipped or deferred.

Closed research phase: [reports/pr10-closeout.md](reports/pr10-closeout.md) (PR #10) · next implementation handoff: [reports/modern-linux-bringup-readiness.md](reports/modern-linux-bringup-readiness.md) · historical handoff: [reports/pr10-research-progress.md](reports/pr10-research-progress.md).
