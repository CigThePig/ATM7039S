# A. Executive assessment

## The question

What is the best practical way for AI agents to discover, understand, retain and apply ATM7039S's accumulated knowledge? The baseline is PR #14 (`2bf7d07`): 643 tracked files, 34.9 MB, about 620k tokens of Markdown, and about 8.7M tokens in total.

## Answer in one paragraph

The repository's knowledge is **findable but not trustworthy by default**. Agents with ordinary tools already answer factual questions well. In a blind-graded controlled evaluation, both the baseline and the tool-assisted condition reached 26/27 required facts with no unacceptable conclusions. The real weaknesses are in the **record model**:

* 9 of 12 physical observations cannot enter the machine ledger, because its schema accepts only the V3 ADB capture modality.
* Pre-test records never point to their outcomes.
* Status snapshots and the findings ledger stopped updating in late November.
* Contradiction statuses are free text that outlives their resolution.

Agents spend their effort reconciling these: 10 of 12 answers had to flag stale statements, and 2 carried a stale claim forward.

The recommendation has two parts:

1. **Fix those records at the source.** Make observations modality-neutral, add forward outcome pointers, use a controlled status vocabulary, and generate the status snapshots.
2. **Add one small, reproducible, local logical layer (`kq`)** with these commands: section- and record-level search, exact ID lookup, large-JSON extraction, dependency-graph "read before modifying", lint and freshness checks.

Do **not** reorganise directories, grow AGENTS.md, or add generated summaries.

## Evidence in brief

| Claim | Evidence | Strength |
|---|---|---|
| A logical layer delivers much better context than whole-file reading | Held-out fact coverage at 8k tokens: A0 0.29 → A1 0.85 → A2 0.90. Evidence recall at 16k: 0.23 → 0.80. | Strong (held-out, frozen code) |
| Most of that gain is granularity plus exact ID resolution, not clever ranking | A0 → A1 +0.56; A1 → A2 +0.05 on held-out | Strong |
| A tool does not raise a capable agent's answer quality on these questions | B and K both 26/27 facts, 0 unacceptable conclusions (n=6×2) | Measured, small n |
| A tool reduces agent effort | Tool calls −41%, wall time −17%, tokens −8% | Measured, single runs |
| Ledger coverage is the largest integrity gap | 12 OBS documented, 3 machine-readable; root cause is the schema coupled to V3 ADB | Strong (audit) |
| Mechanical checks catch the staleness | `kq lint` found 10/13 known issues, including every stale trap in the benchmark | Strong (deterministic); 3 misses |
| Physical reorganisation is not needed and is risky | Every measured gain came from the logical layer. There are 1,098 inbound references to `evidence/firmware/` alone and 20 references inside digest-pinned evidence. | Strong |
| Dense embeddings are not worth adopting here | Agents are already at the ceiling. Only one failing case (D07) motivates them. A full embedding build is projected at about 80 min on CPU (measured 0.7 s per unit), against about 3 s for FTS5. The benchmark was stopped before completion. | Cost measured; retrieval gain not measured |

## What did not work (negative findings)

* The deterministic stand-in for the current workflow (A0) badly understated real agents, so deterministic gains do not translate one-to-one into agent gains.
* Lexical retrieval fails when generic vocabulary swamps the subject. D07 (USB) scored 0.17.
* A2 lost to simpler systems on some cases: D10 against A0, H09 and D09 against A1.
* Rarest-term anchoring gave no gain at 28× the latency, and was reverted.
* `kq json --at` could not address list records by ID; an agent hit this during the evaluation. It was fixed afterwards (logged as a post-evaluation change).

## What to do next

See H. In order:

1. Owner decision on the observation schema.
2. Backfill OBS-002 and OBS-004…012 into the ledger.
3. Outcome pointers, status vocabulary and generated snapshots.
4. Promote `kq` to `tools/`, add one AGENTS.md line, and run lint as warnings inside `research.py validate`.
5. Re-measure with new held-out questions and repeated agent runs before considering semantic retrieval or MCP.
