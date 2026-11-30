# Instructions for agents working on ATM7039S

Read [docs/research-validation-workflow.md](docs/research-validation-workflow.md) once. It is the standing validation method. In short:

1. **Plan first.** Run `python tools/validate_research.py <level> --dry-run` before anything expensive. Do not run the full 51-scenario matrix during development.
2. **Iterate with `quick`** (no firmware, under a minute). Use `targeted --component C` or an explicit selection (`--release/--family/--medium/--scenario/--group/--through`) for the subsystem you change, and stop at the earliest checkpoint that shows the property.
3. **Before review:** run `affected --base origin/main`. If it escalates to `full`, run `full --campaign DIR` once, after the code is stable. Use `--resume` with the same directory after an interruption. Never restart compatible completed work.
4. **Evidence integrity.** Reference evidence comes only from original firmware instructions under declared models. Never replace firmware routines, skip loops, pre-fill memory or fabricate results to save time. Cache hits, campaign reuse, prefix checks, synthetic sensitivity runs and committed-evidence checks are reported as what they are, never as fresh reproductions.
5. **Regenerating evidence.** Only for a deliberate, versioned change. Classify differences with `tools/relocation_compare.py`, keep the old identity in `format_history`, and update `evidence_digests` in `specifications/research-validation-dependencies.json`.
6. **Continuing past a checkpoint.** Call `replay(...)`, then `rt.release_for_continuation(continuation_policy.ContinuationPolicy(...))`, then `guard.run()`, then `rt.end_continuation()`. Use `checkpoint_branch.branch` to try several continuations from one replay.
7. **New code must be claimed.** Every new tool file or executor symbol must belong to a component in the dependency specification (a test enforces this for `tools/` and the executor modules).
8. **Performance claims.** Measure with `tools/benchmark_research.py` on the same workload before and after, and require `identical_result: true`. Keep timing out of evidence and identities.
9. **Scope and safety.** Do not interact with hardware, and do not commit firmware, memory snapshots or restricted material (see [CONTRIBUTING.md](CONTRIBUTING.md)). Report skipped or deferred validation as skipped or deferred.

Current handoff: [reports/pr10-research-progress.md](reports/pr10-research-progress.md).
