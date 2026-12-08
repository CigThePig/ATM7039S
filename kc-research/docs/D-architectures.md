# D. Competing architectures

Four materially different architectures were built and measured, and a fifth (physical reorganisation) was costed but not built, as section 12 of the brief requires. All of them keep **Git as the only authority**. They differ in what is derived from Git, how an agent reaches knowledge, and how much the repository itself has to change.

Three of them (A0, A1, A2) are complete working systems in `prototypes/kq/systems.py`. The fourth, A3, is A2 plus a dense-embedding component, built to test whether semantic retrieval adds anything. Numbers are fact coverage from the deterministic benchmark at the 8k-token budget (dev / held-out); see document F for the full tables.

## D.0 Minimal-change baseline: the current workflow (A0)

**What it is:** the repository as it is on PR #14. An agent reads AGENTS.md, then greps and opens files.

* The benchmark models this as an IDF-weighted keyword file ranker that returns whole files (first 2,000 lines), with a partial read at the budget edge.
* The agent evaluation measures the real thing: an agent with Read, Grep, Glob and Bash.

**Measured:**
* Deterministic model: dev 0.48, held-out 0.29.
* Real agents in condition B (blind grader): 13/13 required facts on the four held-out questions and 13/14 on the two dev questions, with 0 unacceptable conclusions.

**Strengths:**
* No new machinery to maintain.
* The repository already has strong navigation: path-scoped READMEs, a dependency graph, and stable IDs that grep resolves exactly.

**Weaknesses:**
* Whole-file reads are expensive. For example, the three largest JSON files are 0.35M–2.1M tokens.
* Stale material is indistinguishable from current material.
* There is no way to ask which records are pre-test records.
* 9 of 12 OBS records are invisible to every machine-readable consumer.

**Important negative finding:** the deterministic A0 model *badly underestimates* a real agent. Real agents choose search terms iteratively, follow citations and stop when satisfied. The static ranker does none of these. Section F.5 quantifies this, and it limits how far the deterministic results transfer.

## D.1 Repository-native, section-granular, no database (A1)

**What it is:**
* Split Markdown and JSON into sections and records, as A2 does.
* Rank them with a simple in-memory TF-IDF.
* Resolve stable IDs exactly (OBS-, BOOT-, C-, SR-, register names and addresses).
* Nothing is persisted.

The production equivalent would be a generated catalogue, `knowledge/CATALOG.md` or JSON, listing every ID → path#section, plus a resolver script.

**Measured:** dev 0.68, held-out 0.85. Latency is about 16 ms, once the corpus has been split into units (about 2.5 s).

**Strengths:**
* Very simple, with nothing persistent to keep fresh.
* Most of the gain over A0 comes from *section granularity plus exact ID resolution*, not from the ranking function.

**Weaknesses:**
* No link following.
* No status banners, so a pre-test record looks like any other.
* No incremental index.
* Weaker on questions whose answer sits behind a citation (D02) or that ask for current state (D10).

## D.2 Local derived index plus link graph plus status annotations (A2, `kq`)

**What it is:**
* SQLite FTS5 (BM25) over the same units, with column weights (title, IDs, body).
* A small class prior and a recency boost.
* An intent boost for "current/status" questions.
* Deterministic link expansion: pre-test record → later physical record through shared artifact IDs; markdown links from top sections; OBS index rows.
* Status banners from `kq lint`.
* Commands for exact lookup, JSON extraction, dependency-graph context and a generated handoff.

The index is disposable (`.kq/`, gitignored), rebuilt in about 3 s, and stamped with HEAD and the tree digest.

**Measured:**
* Dev 0.75, held-out 0.90; at 16k, dev 0.88 and held-out 0.93.
* Evidence recall at 16k: 0.73 dev, 0.80 held-out.
* About 12–25 ms per query.

In the agent evaluation (condition K), tool calls fell from 6.5 to 3.8 per question and wall time from 38 s to 31 s. Answer quality was unchanged (F.4).

**Strengths:**
* Best deterministic scores at every budget on both splits.
* Unique capabilities that ranking scores do not capture:
  * 12/12 OBS records resolvable, against 3/12 in the ledger.
  * Pre-test records flagged.
  * A large JSON file answered in 71–305 tokens instead of 0.35M–2.1M.
  * `context` derived from the dependency graph.
  * Lint found 10 of 13 known integrity issues.
* Reproducible, local, provider-neutral (plain CLI), and zero-cost when not used.

**Weaknesses:**
* The heuristics are tuned to this repository's conventions.
* Lexical retrieval fails when the subject word is drowned by generic words (D07 USB, 0.0 on dev).
* Budget-edge sensitivity: one section crossing the budget boundary moved D10 between 0.29 and 0.86.
* About 1,100 lines of prototype code.

## D.3 Hybrid lexical plus dense embeddings (A3)

**What it is:** A2 plus BAAI/bge-small-en-v1.5 embeddings (384-d, local ONNX through fastembed), fused by reciprocal rank fusion (k=60). It also includes deterministic directory roll-up units, a cheap non-LLM analogue of RAPTOR-style summaries. A dense-only ablation (XD) isolates the embedding component.

**Measured:** cost only. The embedding pass alone was measured at **183 s for the first 256 of 6,911 units** (about 0.7 s per unit), which projects to roughly 80 minutes for one full build on this container. An earlier attempt ran for 40 minutes, hit its time limit and was lost because it had no checkpoint. The FTS5 index builds in about 3 s. The retrieval benchmark was stopped and A3 is deemed not viable (F.2).

**Expected trade-off (from the literature):** dense retrieval helps paraphrase and vocabulary mismatch, but it adds a model dependency, a large derived artifact, a non-trivial rebuild cost, and less explainable rankings (BEIR; see C).

## D.4 Rejected and not built

* **LLM-generated summaries or knowledge graph (RAPTOR / GraphRAG-style).** In this repository, a fabricated summary is an *evidence-integrity hazard*: it would create a new, unreviewed class of claim. RAPTOR reports about 4% hallucinated summaries, and GraphRAG's indexing cost is high. Deterministic roll-ups (A3) test the structural idea without generation.
* **Hosted vector database or retrieval service.** It violates "Git stays authoritative and indexes are reproducible", and adds an availability dependency for no measured gain.
* **Growing AGENTS.md into a knowledge encyclopedia.** Evidence (2602.11988; OpenAI harness notes) shows that context files raise cost without raising success. AGENTS.md should point to tools, not hold knowledge. The measured K condition added exactly one line.
* **MCP server first.** MCP is a transport, not an architecture. Wrapping `kq` in MCP is trivial (each command becomes a tool), but it is not needed for any measured benefit, and the CLI works in every harness.

## D.5 Physical reorganisation versus a logical layer

The brief asks whether physical directory reorganisation is necessary. It was costed with `audit/reorg-cost.txt` (a simulated move that counts inbound path references) instead of performed.

| Directory moved | Files | Referencing files | Reference occurrences | Inside digest-pinned evidence |
|---|---|---|---|---|
| evidence/firmware/ | 43 | 98 | 1,098 | 4 |
| tools/ | 103 | 153 | 827 | 15 |
| baremetal/physical/ | 25 | 42 | 799 (672 in JSON) | 0 |
| reports/ | 71 | 77 | 438 | 1 |
| docs/ | 14 | 40 | 198 | 0 |

The cost concentrates in three places:

* **JSON evidence and generated artifacts.** Physical records and firmware analyses embed paths; 672 references are in physical JSON alone.
* **Digest-pinned files.** `research-validation-dependencies.json` pins 9 evidence files by SHA-256. Rewriting a path inside any of them changes its digest and invalidates the pin, so evidence would have to be altered to move the files that reference it. Section 12 of the brief forbids exactly that.
* **Historical records.** These cite paths that are correct for their date.

**What a logical layer achieves without moving anything:** every measured retrieval and integrity gain (A1→A2: section granularity, ID resolution, link following, status banners, lint) came from a logical layer. *No measurement identified a problem whose fix requires moving files.* The audit found 0 broken links among 1,399. The navigation failure modes are staleness, ledger coverage and missing forward links, not location.

**Conclusion (strongly supported):** do not physically reorganise. If a directory becomes unworkable in the future, use the dependency graph's `paths` plus `kq context` to plan the move, and leave a redirect README. Never rewrite pinned evidence.

## D.6 Criteria matrix

Legend: ++ strong, + adequate, 0 neutral, − weak. Measured quantities are cited; the rest are judgements, labelled as such in G.

| Criterion | A0 current | A1 sections+IDs | A2 FTS5+links+lint | A3 hybrid dense | Physical reorg |
|---|---|---|---|---|---|
| Retrieval quality (deterministic) | − (0.48/0.29) | + (0.68/0.85) | ++ (0.75/0.90) | not completed | not measurable |
| Real-agent answer quality | ++ (ceiling) | n/m | ++ (ceiling, no change) | n/m | n/m |
| Agent effort (tool calls, time) | baseline | n/m | + (−41% calls, −17% time) | n/m | 0 |
| Stale-evidence handling | − | − | ++ (banners, forward links, lint) | ++ (inherits A2) | 0 |
| Evidence-class preservation | + (in files) | + | ++ (class on every unit) | ++ | − (path churn) |
| Large-file handling | − | + | ++ (`kq json`) | ++ | 0 |
| Reproducibility | ++ | ++ | ++ (deterministic, stamped) | − (model and version dependency) | ++ |
| Maintenance burden | ++ | + | + (about 1.1k lines, tests) | − (model, cache) | −− (thousands of references) |
| Migration risk | ++ | ++ | ++ (additive, deletable) | + | −− |
| Provider neutrality | ++ | ++ | ++ (CLI) | + (local ONNX) | ++ |
| Index / build cost | none | ~2.5 s in-memory | ~3 s, 27 MB | −− (~80 min CPU projected, plus a model download) | n/a |

n/m = not measured.
