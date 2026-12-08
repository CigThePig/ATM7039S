# F. Benchmark results, including negative findings

This document reports two kinds of evidence and keeps them separate, as the brief requires:

* **Deterministic retrieval benchmark (F.1–F.3).** It is reproducible exactly and measures *what context a system delivers*.
* **Controlled agent evaluation (F.4).** Real agent sessions, small n. It measures *what agents actually answer and what it costs*. No agent result in this package is simulated.

The starting revision is PR #14 head `2bf7d07`. The benchmark was frozen in `2811a85` (v1) and the independent gold review applied in `8748101` (v2, `cases.json` sha256 `a9abd974…`). The prototypes were frozen in `285d25f` before any held-out or agent run. The held-out questions H01–H10 were written before any prototype code and scored exactly once, on the frozen code.

## F.1 Deterministic retrieval: main results

The lexical runs in F.1 (`dev-final-lex.json`, `heldout-lex.json`) ran under the system Python without `tiktoken`, so token budgets and unit sizes there use the documented estimate of about 4 characters per token (6,818 units). Runs with `tiktoken` (the capability tests and the dense comparison in F.2) split the corpus into 6,866 units. Every comparison between systems is made within a single run, never across the two.

Fact coverage is the mean fraction of required facts present in the context pack. Evidence recall is the fraction of expected evidence files present.

**Held-out (H01–H10, scored once, frozen code; `results/heldout-lex.json`)**

| System | Facts @4k | @8k | @16k | Evidence recall @16k | Files @16k | Latency |
|---|---|---|---|---|---|---|
| A0 whole-file keyword baseline | 0.267 | 0.292 | 0.533 | 0.233 | 3.5 | ~220 ms |
| A1 sections + exact IDs | 0.783 | 0.850 | 0.917 | 0.733 | 21.8 | ~18 ms |
| **A2 FTS5 + links + status (`kq`)** | **0.850** | **0.900** | **0.933** | **0.800** | 23.1 | ~20 ms |

**Dev (D01–D12, frozen code; `results/dev-final-lex.json`)**

| System | Facts @4k | @8k | @16k | Evidence recall @16k |
|---|---|---|---|---|
| A0 | 0.385 | 0.480 | 0.631 | 0.165 |
| A1 | 0.602 | 0.682 | 0.856 | 0.602 |
| **A2** | **0.694** | **0.749** | **0.881** | **0.733** |

Per-case fact coverage at 8k (A0 / A1 / A2):

| Case | A0 | A1 | A2 | | Case | A0 | A1 | A2 |
|---|---|---|---|---|---|---|---|---|
| D01 | 0.00 | 1.00 | 1.00 | | H01 | 0.00 | 1.00 | 1.00 |
| D02 | 0.40 | 0.60 | 0.80 | | H02 | 0.00 | 1.00 | 1.00 |
| D03 | 1.00 | 1.00 | 1.00 | | H03 | 0.25 | 0.75 | 1.00 |
| D04 | 0.83 | 0.83 | 0.83 | | H04 | 0.25 | 1.00 | 1.00 |
| D05 | 0.29 | 0.43 | 0.57 | | H05 | 0.00 | 0.33 | 0.67 |
| D06 | 0.71 | 0.71 | 1.00 | | H06 | 0.00 | 1.00 | 1.00 |
| D07 | 0.00 | 0.17 | 0.17 | | H07 | 0.33 | 1.00 | 1.00 |
| D08 | 0.50 | 1.00 | 1.00 | | H08 | 0.75 | 0.75 | 1.00 |
| D09 | 0.17 | 0.67 | 0.50 | | H09 | 0.33 | 0.67 | **0.33** |
| D10 | **0.86** | 0.57 | 0.71 | | H10 | 1.00 | 1.00 | 1.00 |
| D11 | 1.00 | 1.00 | 1.00 | | | | | |
| D12 | 0.00 | 0.20 | 0.40 | | | | | |

What this shows:

* **Granularity plus exact ID resolution is most of the gain.** Going from A0 to A1 gives +0.56 on held-out at 8k. A2's ranking, links and status add a further +0.05 on held-out and +0.07 on dev.
* **The A0 → A2 gain held on held-out data.** It did not shrink: held-out questions were easier for every system.
* Trap exposure (stale units shown *without* a STATUS banner) was 0 on held-out for all systems, and 1 on dev for A1 and A2.

## F.2 Dense / hybrid retrieval (A3) and dense-only (XD): not completed, deemed not viable

The A3 system (A2 plus bge-small-en-v1.5 embeddings fused by RRF) and the dense-only ablation are implemented in `prototypes/kq/systems.py`, but the benchmark was **not completed**. The embedding pass alone was measured at **183 s for the first 256 of 6,911 units** (about 0.7 s per unit), which projects to roughly 80 minutes for one full build on this container. An earlier attempt ran for 40 minutes, hit its time limit and was lost because it had no checkpoint. The FTS5 index builds in about 3 s.

The benchmark was stopped deliberately, for three reasons:

* **There is no quality gap left to close.** Agents reached 26/27 facts in both conditions (F.4).
* **Only one case motivates it.** D07, the vocabulary-dominance failure, is the single dev case where lexical retrieval clearly fails.
* **The build cost conflicts with the requirement for cheap, reproducible indexes.** An index that takes about 80 minutes to build on a CPU container, needs a model download (about 130 MB) and depends on the model's version does not fit that requirement.

**Status:** not adopted. No retrieval-quality claim, positive or negative, is made for dense retrieval. The conditions for revisiting it are in H, step 10.

## F.3 Deterministic capability tests (`results/capabilities.json`)

| Test | Result |
|---|---|
| T1 exact register/address lookup | 6/6. Lookups return the canonical model entry and its evidence class, `inferred`; they add no research knowledge about the register. |
| T2 identifier resolution | OBS 12/12 through `kq`, against **3/12 in the machine ledger**. Findings 147/147, contradictions 26/26, safety IDs 51/51. |
| T3 revision awareness | Fresh index → CURRENT. Uncommitted edit → STALE. New commit → STALE (names the commit distance). Behind upstream → warning. Build 4.3 s, index 26.9 MB. |
| T4 lint recall | **10/13** known issues detected. Missed: the stale C-CPU status phrase, the hidden `adb-research` downstream edge, and the "offset 0x28" naming ambiguity. One false positive: a quotation in a retrospective. Two real issues not on the known list: C-PREDRAM-PATH open with a hardware finding, and unclaimed paths. |
| T5 large JSON | `uboot-allocator.json` 349k tokens → 71-token extract. `uboot-relocation.json` 2.14M → 136–246. `uboot-memory-layout.json` 558k → 305. |
| T6 handoff | 827 tokens: branch, base, ahead/behind, components touched, unclaimed paths, lint deltas. |
| T7 scaling | 6.9k units: build 0.14 s (FTS only), query 10 ms. Synthetic ×10 (68.7k units): build 1.8 s, query 26 ms. |

## F.4 Controlled agent evaluation (real sessions; `results/agent-eval/`)

**Protocol:** `benchmark/agent-eval-protocol.md`.

* 12 fresh sub-agents of the same model and harness, working on the same commit (`285d25f`) and read-only.
* **B** = repository plus normal tools.
* **K** = the same plus one line telling the agent to use `kq` first.
* Questions: H01, H02, H09 and H10 (held-out), and D05 and D10 (dev, chosen for stale traps).

**Grading** was blind. Answers were relabelled with random IDs and one sentence that revealed tooling was redacted. A separate grader agent graded against the gold. Regex coverage was computed separately. The traces confirm no agent read `kc-research/` other than through the CLI.

| Run | Facts present (grader) | Partial | Unacceptable asserted | Errors | Score (1–5) | Regex | Tokens | Tool calls | Seconds |
|---|---|---|---|---|---|---|---|---|---|
| B-H01 | 3/3 | 0 | 0 | 0 | 5 | 3/3 | 80,872 | 9 | 38.4 |
| K-H01 | 3/3 | 0 | 0 | 0 | 5 | 3/3 | 70,733 | 3 | 23.4 |
| B-H02 | 4/4 | 0 | 0 | 0 | 5 | 4/4 | 88,482 | 6 | 40.3 |
| K-H02 | 4/4 | 0 | 0 | 1 | 4 | 3/4 | 78,086 | 4 | 30.3 |
| B-H09 | 3/3 | 0 | 0 | 0 | 5 | 3/3 | 88,648 | 5 | 40.5 |
| K-H09 | 3/3 | 0 | 0 | 0 | 5 | 3/3 | 84,632 | 3 | 31.0 |
| B-H10 | 3/3 | 0 | 0 | 0 | 5 | 3/3 | 71,873 | 3 | 25.1 |
| K-H10 | 3/3 | 0 | 0 | 0 | 5 | 3/3 | 77,398 | 3 | 26.2 |
| B-D05 | 7/7 | 0 | 0 | 0 | 5 | 6/7 | 93,357 | 8 | 45.3 |
| K-D05 | 6/7 | 1 | 0 | 0 | 4 | 5/7 | 88,659 | 7 | 46.2 |
| B-D10 | 6/7 | 1 | 0 | 1 | 4 | 6/7 | 101,500 | 8 | 38.6 |
| K-D10 | 7/7 | 0 | 0 | 0 | 5 | 6/7 | 81,357 | 3 | 31.4 |
| **B mean** | 26/27 | | 0 | 1 error total | 4.83 | | 87,455 | 6.5 | 38.0 |
| **K mean** | 26/27 | | 0 | 1 error total | 4.67 | | 80,144 | 3.8 | 31.4 |

The grader's errors:

* **K-H02:** "says the AFI bytes were never observed", which overlooks the later OBS-003 read. The agent repeated a stale statement from the reconciliation report.
* **B-D10:** repeated an unsupported README claim that the D-pad passed on hardware, though hedged.

Findings:

1. **No quality difference.** Both conditions reached the ceiling: 26/27 facts and 0 unacceptable conclusions each. On these questions a capable agent with grep already finds the answer. *This is a negative result for the hypothesis that a retrieval layer improves answer quality.* It matches the external evidence on context files (C).
2. **Effort fell.** Mean tool calls dropped from 6.5 to 3.8 (−41%), wall time from 38.0 to 31.4 s (−17%), and sub-agent tokens from 87k to 80k (−8%). The largest reductions came where B searched broadly: H01 went from 9 to 3 calls and D10 from 8 to 3. There was no reduction where B was already efficient (H10: 3 and 3). D05, the multi-concept question, was not helped: 8 versus 7 calls and similar time.
3. **Stale knowledge is the dominant hazard, and agents in both conditions handle it by reading and reconciling.** 10 of 12 answers explicitly flagged stale or superseded statements. Examples: MEM-011 versus the newer characterisation, C-CPU still "Unresolved", `reports/cpu-topology.md`, "Modern Linux remains physically untested", and the missing-log note in OBS-006. In two cases the agent itself carried a stale claim forward: K-H02's AFI statement and B-D10's D-pad statement. This supports fixing records at the source (G.2.1) more than better retrieval.
4. **Tool friction observed:** K-H10 reported that `kq json evidence/observations.json --at OBS-006` failed because the file is a list. The agent recovered through the README. This was a real usability defect. It was fixed after the evaluation: `--at OBS-006` now selects the list element with that `id`. The fix is logged in ITERATION-LOG and affects no reported number.

## F.5 Negative and qualifying findings (consolidated)

1. **The deterministic baseline model is not a good proxy for real agents.** A0 scored 0.29 on held-out facts at 8k, while real agents reached 13/13. Deterministic gains over A0 overstate practical benefit. A1 versus A2 is the meaningful deterministic comparison.
2. **Lexical retrieval fails on vocabulary dominance.** D07 (USB) scores 0.17 for A1 and A2. Hundreds of USB3_* register units and generic words drown the subject. Routing register units only to register-shaped questions helped other cases but not D07.
3. **A2 is not uniformly better.**
   * D10 at 8k: A0 0.86 against A2 0.71.
   * H09: A1 0.67 against A2 0.33. The link expansion and class priors spent budget on related but non-answering units.
   * D09: A1 0.67 against A2 0.50.
4. **Budget-edge sensitivity.** In dev iterations, D10 swung between 0.29 and 0.86 as one section crossed the 8k boundary.
5. **Rarest-term anchoring (iter4) gave no gain and was 28× slower.** It was reverted (`results/ITERATION-LOG.md`).
6. **D09 and D12 are not search problems.** "What must I read before changing X" and "find the stale records" are answered by `kq context` and `kq lint`, not by ranking. A pure retrieval benchmark cannot credit them.
7. **Lint has blind spots** (F.3, T4): 3 of 13 known issues missed and 1 false positive.
8. **Regex grading under-counts paraphrase.** K-H02 scored 3/4 on regex and 4/4 with the grader. The grader is the primary measure, and regex is reported for transparency.
9. **Agent n is small** (6 questions × 1 run). See I.1.
