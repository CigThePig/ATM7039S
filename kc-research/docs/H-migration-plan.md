# H. Migration plan

Every step below is additive and reversible. Each one is a separate, reviewable change against `main`, made after PR #14 is settled. **Nothing in this research package makes these changes.** Section 12 of the brief forbids modifying main or PR #14 and forbids premature reorganisation. Steps are ordered by value per unit of risk.

## Phase 0: Decide (no code)

* The owner reviews documents B, F and G. Decide whether to accept the observation-model change (step 1), which is the only step that touches an evidence schema.
* Record the decision as an ADR-style entry. A one-page note in `docs/` with status, context, decision and consequences is enough (see C, Nygard ADRs).

## Phase 1: Record-model fixes (highest value; schema review needed)

1. **Modality-neutral observation records.**
   * Add `capture.kind` to the observation schema.
   * Keep the V3 rules only for `kind: adb-v3`.
   * Define minimal required fields for `optical-screen`, `owner-report`, `host-log` and `photo-digest`: source digests, operator, observed versus inferred, and a link to the physical README.
   * Backfill OBS-002 and OBS-004…OBS-012 from their READMEs. *Do not edit the READMEs.*
   * Validation: `tools/validate_observations.py` passes; `kq lint` reports "observation-ledger-coverage" as 12/12.
   * Rollback: revert one commit. Nothing else depends on the new records until step 3.
2. **Forward outcome pointers.**
   * Add `outcome` / `superseded_by` to the three part3 pre-test records: gamepad, tf1 and bench-review.
   * Add a validator rule: a pending record must carry a pointer once a later OBS record cites the same artifact ID.
   * Validation: `kq lint` reports no "pretest-without-outcome-pointer".
3. **Ledger freshness.**
   * Allow findings to cite the backfilled OBS records.
   * Review whether MEM-011, CPU-002 and C-CPU should be updated. These are the stale ledger statements that agents reported in F.4.
   * Validation: `kq lint` "findings-ledger-freshness" and "open-contradiction-with-hardware-finding" are clean, or each remaining item is explicitly accepted.
4. **Controlled contradiction status and generated status snapshots.**
   * Replace free-text contradiction statuses with `open / narrowed / resolved / superseded` plus `resolved_by` and `date`.
   * Generate `check-results.json` and `validation-status.json` from `research.py`, or add an `as_of` field and a lint rule.

## Phase 2: The logical layer (low risk; nothing depends on it)

5. **Promote `kq` to `tools/kq/`.**
   * Same code; standard library only; `.kq/` added to `.gitignore`.
   * Add `capabilities.py` as its test, wired into the existing test runner.
   * Drop the A0, A1 and A3 benchmark systems from the production copy; keep them in this research package.
6. **One line in AGENTS.md:** "For project knowledge, run `python3 tools/kq/cli.py find "<question>"`, `kq show <ID>`, `kq json FILE --at PATH`; confirm in primary files." Nothing else.
7. **Lint as warnings.**
   * `tools/research.py validate` runs `kq lint --json` and prints its items as warnings.
   * After a period with no false positives, promote specific checks to errors: ledger coverage and pending-without-pointer first.
8. **Dependency graph `knowledge` field (optional).**
   * Add per-component `knowledge: [paths/IDs]` to `research-validation-dependencies.json`.
   * Fix the `adb-research` downstream edge.
   * `kq context` then prefers declared data.

## Phase 3: Measure, then decide on extensions

9. **Re-run the benchmark** after phases 1–2. Use `bench.py` with the frozen `cases.json`, and add new held-out cases written by someone who has not seen the tool. Run the agent protocol with more questions and at least 3 runs per condition to estimate variance.
10. **Only if** measurement shows lexical misses that matter (D07-type vocabulary mismatch) **and** A3 shows a gain on new held-out data: consider dense retrieval as an optional `kq find --semantic`, with a local model and a cache keyed by unit content. Otherwise do not adopt it.
11. **Optional MCP adapter**, if a harness benefits from typed tools: a thin wrapper that maps each `kq` command to a tool. Never put knowledge in the adapter.

## What is never part of the migration

* Moving directories or renaming evidence files.
* Rewriting digest-pinned files.
* Generated prose summaries committed as knowledge.
* Growing AGENTS.md into documentation.

## Effort and risk (estimates, [J])

| Step | Effort | Risk | Reversible |
|---|---|---|---|
| 1 Observation model and backfill | 1–2 days, including owner review of each record | Medium: schema change, evidence-adjacent | Yes (revert) |
| 2–4 Pointers, freshness, status vocabulary | About 1 day | Low | Yes |
| 5–7 `kq` plus AGENTS line plus lint warnings | Half a day | Low: derived and optional | Yes (delete) |
| 8 Graph `knowledge` field | Half a day | Low | Yes |
| 9 Re-measurement | Half a day plus agent runs | None | n/a |
