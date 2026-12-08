# C. External research synthesis

Sources were fetched and read on 2026-12-08 (notes with verbatim figures: `kc-research/external/notes-0*.md`). Figures marked [summary] in the notes came from truncated pages and were not checked verbatim. One fetch failed: the FAIR paper redirected nature.com to a login page. FAIR is summarized from prior knowledge and marked unverified.

## C.1 What the evidence says, by question

### Should we put more knowledge into always-loaded agent context?
**No.** This is the best-supported external conclusion.
* Gloaguen et al., *Evaluating AGENTS.md* (arXiv 2602.11988, v3 Sep 2026): context files "do not generally improve task success rates, while increasing inference cost by over 20% on average". Steps increased in every setting. Developer-written files beat LLM-generated ones (p = 0.038), but developer files versus none was not significant (p = 0.21, n = 138). Repository overviews did not shorten the path to the relevant files [summary]. Limitation: Python repositories and task resolution only.
* Liu et al., *Lost in the Middle* (TACL 2023): accuracy is U-shaped in position. Mid-context accuracy can fall below closed-book. Retrieving 50 documents instead of 20 added only 1–1.5 points.
* OpenAI, *Harness engineering* (Feb 2026): "one big AGENTS.md" failed ("too much guidance becomes non-guidance", "rots instantly"). Their remedy is a ~100-line map into a structured `docs/` tree.
* Anthropic, *Effective context engineering* (Sep 2025): "the smallest possible set of high-signal tokens". Keep identifiers and load just in time.

**Applicability:** high. ATM7039S's AGENTS.md (≈3.3k tokens) is mostly non-inferable policy (evidence classes, hardware tiers, authorization). That is the content the AGENTS.md paper says is worth keeping. The recommendation is not to grow it, and to put retrieval behind a tool rather than a preloaded map. One line pointing to the tool is enough.

### Lexical, dense or graph retrieval?
* BEIR (NeurIPS 2021): "BM25 is a robust baseline" out of domain. Dense retrievers often underperform it; rerankers are best but costly.
* SWE-bench (ICLR 2024): with BM25, Claude 2 resolved 1.96% of issues versus 4.8% with oracle files. BM25 retrieved none of the oracle files in about half of instances. "Models are simply ineffective at localizing problematic code."
* GraphRAG (Edge et al. 2024/25): LLM-built entity graphs with community summaries win on global "sensemaking" questions over 1–1.7M-token corpora. Indexing took 281 minutes with GPT-4-turbo for one corpus [summary]. Results are LLM-dependent and non-deterministic.
* RAPTOR (Sarthi et al. 2024): recursive LLM summaries improved QuALITY by 20 points with GPT-4. About 4% of sampled summaries contained hallucinations.

**Applicability:** BM25 suits a vocabulary dominated by exact tokens (`0xb0238008`, `SYS_CTL3`, `OBS-012`, `p3-bench-8e9918a752607`). Dense retrieval must earn its place empirically (tested: Section F). GraphRAG and RAPTOR address corpora without explicit structure. This repository already has explicit IDs, links and a dependency graph, so the useful part (hierarchy and links) can be derived **deterministically** without LLM-written summaries. LLM summaries would add an unreviewed layer between agents and primary evidence. With a 4% hallucination rate, that conflicts with the project's evidence-integrity rule.

### Repository maps
* Aider repo map (2023): tree-sitter definitions/references, graph ranking, fitted to a token budget (default 1k).

**Applicability:** partial. Code is about 13% of the token mass. Most knowledge is JSON and Markdown, and the dependency spec already provides a curated file→component graph that is more trustworthy than inferred call edges. A symbol-level map for `tools/` is a reasonable later addition (Section I).

### Long-running and multi-session work
* Anthropic, *Effective harnesses for long-running agents* (Nov 2025): each session starts by reading the git log and a progress file and running a smoke test. Feature status is kept in JSON because models "are less likely to inappropriately change or overwrite JSON files". Work proceeds incrementally with clean commits.
* OpenAI harness post: in-repo exec plans with decision logs; recurring "doc-gardening" to fix stale docs; lint messages that carry remediation instructions.

**Applicability:** high. It motivates `kq status` (revision check), `kq handoff` (generated progress note) and `kq lint` (doc gardening as a check that does not edit). Physical trial status belongs in JSON records, not only prose.

### Provenance, evidence and decisions
* W3C PROV-DM (2013): Entity/Activity/Agent; `wasGeneratedBy`, `used`, `wasDerivedFrom`, `wasAttributedTo`, `wasInvalidatedBy`; revision is a kind of derivation.
* Nygard ADRs (2011): Title, Context, Decision, Status, Consequences. Numbered, never reused. Reversed decisions are kept and marked superseded.
* FAIR (Wilkinson et al. 2016; **unverified this session**): persistent identifiers, rich metadata, qualified references, provenance.
* Diátaxis: tutorials, how-to, reference, explanation.

**Applicability:** the vocabulary fits directly, but implementing PROV as RDF would be bureaucracy here. A small set of typed relations in JSON (`derived_from`, `supersedes`, `tests_prediction`, `observed_in`, `decided_by`) captures what agents need. Decision records with `supersedes` fit the scattered decisions found in the audit. Diátaxis is useful for separating generated reference from narrative explanation. It does not address evidence status, which is the project's main need.

### Tooling
* SQLite FTS5: bundled with Python's `sqlite3`, BM25 with column weights, `tokenchars` for identifiers, external-content tables, deterministic. Verified locally (SQLite 3.53.1).
* DuckDB 2.x: in-process OLAP, MIT, reads JSON directly. Its FTS extension was not verified from the fetched page.
* Model Context Protocol (2025-06-18): JSON-RPC tools/resources/prompts. It is an optional adapter layer; a CLI is the lowest common denominator across Claude Code, Codex, ChatGPT agents, local models and CI.
* AGENTS.md convention: the nearest AGENTS.md wins; supported by Codex, Copilot, Cursor, Gemini CLI, Aider, Jules and others. Nested AGENTS.md files give per-subtree guidance with zero infrastructure.

## C.2 Quality and limits of the evidence base

| Source | Type | Strength | Main limitation for ATM7039S |
|---|---|---|---|
| Evaluating AGENTS.md | Controlled study | Best direct evidence on context files | Python only; n = 138; measures task success, not research correctness |
| Lost in the Middle | Controlled study | Robust, replicated phenomenon | 2023 models; QA rather than agentic work |
| BEIR, SWE-bench | Benchmarks | Large, peer-reviewed | Older models; SWE-bench retrieval is code-only |
| RAPTOR, GraphRAG | Method papers | Peer-reviewed or preprint with ablations | LLM-generated layers; narrative corpora |
| OpenAI and Anthropic posts | Practitioner reports | Grounded in real large deployments | No controlled comparisons; the authors warn about generalization |
| PROV, ADR, Diátaxis, FAIR | Standards and conventions | Stable vocabulary | Prescribe structure, not retrieval effectiveness |

No source evaluates knowledge retrieval for hardware reverse-engineering repositories with physical, emulated and fitted evidence classes. The local benchmark (Section F) is therefore the deciding evidence. External sources only shape the hypotheses.

## C.3 Approaches considered and rejected before prototyping

| Approach | Reason not prototyped |
|---|---|
| LLM-written knowledge graph (GraphRAG) | Non-deterministic, costly to rebuild per commit, and adds unreviewed claims. The explicit-ID graph covers the need. |
| LLM recursive summaries (RAPTOR) | Hallucination risk against evidence-integrity rules. Tested a deterministic roll-up instead (A3). |
| External vector database or service | Violates local/reproducible/provider-neutral constraints, and was not needed at this scale. |
| Physical directory reorganization | Breaks 1,399 relative links and many pinned CI paths. PR #14's single move (`adb_research` → `research/adb`) already required updating callers and keeping old pins. Tested logically instead (Section D). |
| Larger AGENTS.md / auto-generated overview | Contradicted by Gloaguen et al. and the harness-engineering report. |
