# Research validation workflow

This is the standing method for validating ATM7039S research changes. It is meant for every engineer and agent working on the repository. It aims for fast feedback during development and proportionate verification of the change before a pull request closes. Rigor is never traded for speed. The tools are [`tools/validate_research.py`](../tools/validate_research.py) (levels, selection, campaigns), [`tools/benchmark_research.py`](../tools/benchmark_research.py) (performance) and the component map [`specifications/research-validation-dependencies.json`](../specifications/research-validation-dependencies.json).

## 1. Look at the plan before running anything

Every level prints its plan. `--dry-run` stops after the plan. The plan lists:

- the components a change touches, and why;
- every test module;
- every firmware experiment, with its stopping checkpoint and the reason it was selected;
- an estimated CPU time;
- the worker count.

```sh
python tools/validate_research.py affected --base origin/main --dry-run
python tools/validate_research.py list                      # components and experiment sets
```

## 2. Choose the level

| Level | Use it when | Runs | Firmware |
|---|---|---|---|
| `quick` | After every edit | Compile check, committed-evidence digests, firmware-free unit tests (slow capture/lab modules excluded), ledger and generated-product checks | Never |
| `targeted --component C` or explicit selection | Working on one subsystem | That component's tests and experiments, plus its downstream components | When experiments are selected |
| `smoke` | Before pushing a change that touches execution | `quick` plus 4 experiments compared with committed evidence: Koriki SD2 and stock-221203 SD0 to `main_loop`, the relocation-copy control and the unknown-peripheral control | Yes |
| `affected --base REV` | Before asking for review | Everything the changed files and symbols select. Any change that no component claims, and any path in the specification's `escalate_to_full` list (the emulator pins in `requirements-firmware.txt`), escalates to `full`. An escalated plan applies the same completion rules as an explicit `full` | When selected |
| `full` | For an affected plan that escalates, a foundational execution change, or closeout where the full matrix answers a remaining question | All tests with all inputs, startup check, all 51 relocation experiments executed afresh into a campaign, byte-for-byte reassembly of the evidence, and the listed historical obligations | Yes |

`smoke` covers both executable families and both boot media. It is not cross-release validation. Never describe a smoke pass as comprehensive.

## 3. Run targeted experiments

Selections combine: every criterion given must match. `--through` stops each experiment at an earlier checkpoint (C–I). An experiment that stops early is compared checkpoint by checkpoint with the committed records (`prefix-reproduced`).

```sh
python tools/validate_research.py targeted --component relocation-verifier          # tests + all 51 to G
python tools/validate_research.py targeted --family december --medium sd0 --through relocated-bss-cleared
python tools/validate_research.py targeted --release koriki-v1.0 --group relocation-controls
python tools/validate_research.py targeted --experiment koriki-v1.0/sd2-reference@board-init-r-entry
python tools/validate_research.py targeted --capacity 128m
```

Use the earliest checkpoint that shows the property you changed. A relocation-copy change needs E, not `main_loop`. A BSS change needs G. A documentation change needs no firmware.

## 4. Benchmark a change

Measure the same workload before and after, with the same host and worker count. Benchmarks run each workload in a fresh child process and record wall time, CPU time, peak RSS, phase timing and the result digests.

```sh
git stash; python tools/benchmark_research.py run runtime-december relocation-short --output before.json; git stash pop
python tools/benchmark_research.py run runtime-december relocation-short --output after.json
python tools/benchmark_research.py compare before.json after.json      # speedup and identical_result
```

`--profile` adds cProfile. That slows execution several times, so compare profiled runs only with other profiled runs. A speedup claim needs `identical_result: true`. Report repeated measurements, or state that n = 1.

## 5. Reuse verified inputs safely

- Every experiment process verifies the full SHA-256 and size of the image it opens. This costs 0.7–3 s per process and is deliberately kept (see the [optimization report](../reports/research-workflow-optimization.md#rejected-or-deferred)).
- Within one process, tests share replayed checkpoints through `SharedCheckpoint`. It verifies the live machine against the committed record before and after each use, and a test that leaves it modified fails and forces a fresh replay.
- A new or changed image always gets full verification. A file is never trusted because of its name, path or mtime.

## 6. Resume interrupted batches

A campaign directory holds the plan identity and atomically written results. The identity is the implementation fingerprint plus each experiment's input-manifest key. `--resume` reuses only results bound to the same identity, and re-executes interrupted (`.running`) or unstarted experiments.

```sh
python tools/validate_research.py full --campaign ~/campaigns/pr10 --report full.json
# session ended part way:
python tools/validate_research.py full --campaign ~/campaigns/pr10 --resume --report full.json
```

The report separates `executed_this_invocation` from `reused_from_earlier_invocations`. A campaign with a different identity is refused. Results are never mixed across implementations.

The Part 4 memory campaign (`uboot_memory.py campaign`, format 3) follows the same rule per record. Each record stores the SHA-256 of its canonical result and is verified on load. Stage-2 records (stress, main loop) bind the digest of the stage-1 result they consumed, so a re-executed, edited or corrupted dependency invalidates its dependents. Malformed, incomplete, mismatched or failure records are executed again.

## 7. Read cache and campaign provenance

| Label | Meaning |
|---|---|
| fresh execution in this invocation | Original instructions executed now |
| fresh execution in campaign invocation N (reused) | Executed by an earlier invocation of the same campaign, with an identical implementation and inputs; not re-executed |
| cache hit (`evidence --cache --resume`) | Admitted from the content-addressed experiment cache. A convenience, never a verification |
| `prefix-reproduced` | Stopped at an earlier checkpoint; every reached checkpoint record is identical |
| restored checkpoint | Not used. Replay rebuilds checkpoints, and process branches (`checkpoint_branch`) start from a verified replay |

`uboot_relocation.py check` and the `full` campaign never read the experiment cache.

## 8. Development checkpoints

- **`replay(...)`** rebuilds a checkpoint from a cold boot and verifies it. Measured replay times are about 5 s to G and 55–90 s to I.
- **`checkpoint_branch.branch(rt, record, fn)`** forks the verified process. Each child continues the complete machine copy-on-write while the parent stays at the checkpoint. Use it to try several continuations from one expensive replay.
- **Guarded continuation:** `rt.release_for_continuation(ContinuationPolicy(...))` returns a `ContinuationGuard`. Call `guard.run()`, then `rt.end_continuation()`, which reseals the runtime.
- **Snapshots:** there are no snapshot files. Unicorn context save covers CPU registers only.

## 9. When original firmware execution is mandatory

Run original instructions for any claim about firmware behaviour, and for any change to:

- execution, observation, checkpoint identity, models, inputs or the Unicorn/Capstone versions;
- a component whose `impact` is `execution` or `observation`.

Analytical or synthetic results, such as the relocation reference, sensitivity overrides and synthetic fixtures, are labelled as such and never replace reference evidence.

## 10. When historical evidence can be reused

Committed evidence stays valid when the change selects none of its components, for example documentation, validation tooling or the continuation policy after the boundary. Report that it was not re-executed. An integrity check (`quick` verifies committed digests) is not a reproduction.

## 11. When evidence must be regenerated

Regenerate when a deliberate change alters results: a correction, a new scenario or a format change. Version the change and keep the previous identity in `format_history`. Classify every difference with `tools/relocation_compare.py OLD NEW`, and update `evidence_digests` in the specification in the same commit. Never regenerate evidence to make a test pass.

## 12. When a full campaign is required

- PR closeout.
- Any `affected` plan that escalates to `full`.
- Changes to inputs, Unicorn/Capstone versions, startup or early boot.
- Any optimization of observation code. Equivalence is shown by byte-identical reassembly.

Run it once, after the implementation is stable. Do not repeat an identical full run through a second command, such as `ATM_RELOCATION_FULL=1`, that executes the same code, inputs and assertions. Record it as covered, citing the campaign report.

## 13. Report incomplete validation

Every run states one of three results, in the report and the exit status:

| Status | Exit | Meaning |
|---|---|---|
| `passed` | 0 | Every executed check passed and every required check completed |
| `incomplete` | 3 | Every executed check passed, but required checks are outstanding (`outstanding` lists each with its reason and how to discharge it) |
| `failed` | 1 | An executed check failed |

Required checks:

- **Historical obligations.** Each names the tests that discharge it, and counts as completed only when those tests executed and passed in the same invocation. Command-only obligations are never assumed complete.
- **Skipped tests at the `full` level.** These are outstanding unless `skips_covered_by` names a check that completed, such as the relocation campaign covering `ATM_RELOCATION_FULL=1`.

Read `required_checks_complete`, not only `executed_checks_passed`.


- State what ran, at which level, on which revision, with counts from the report.
- List everything selected but not run as an obligation, with its command.
- A skipped or deferred test is reported as skipped or deferred, never as passed.
- Keep host timing out of evidence. It goes in reports only.

## 14. Physical versus model-dependent evidence

Emulated results depend on declared models, as listed in `LIMITS`, the reset and PMIC hypotheses, and Unicorn's coherent memory. A passing synthetic or emulated test is not physical evidence. Physical facts come only from authenticated captures (`OBS-*`). The [hypothesis audit](../evidence/firmware/hypothesis-audit.json) lists which modeled values steer control flow, so a physical capture can be prioritised.
