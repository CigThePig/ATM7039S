# Verified source notes — papers and conventions (fetched 2026-12-08)
Figures tagged [summary] came from a model-extracted portion of truncated HTML, not checked verbatim.

## Liu et al., "Lost in the Middle" (TACL 2023; arXiv 2307.03172 v3)
- U-shaped accuracy vs position; GPT-3.5-Turbo drops >20 points mid-context; at 20-30 docs worst position < closed-book (56.1%).
- 20→50 retrieved docs: only ~1-1.5 point gain. Longer windows do not give positional robustness.
- Limits: 2023 models, short-passage QA, not agentic coding.
- Implication: keep always-loaded context small; put the decisive status/caveats at the top of any generated context pack; don't bulk-load evidence.

## Gloaguen et al., "Evaluating AGENTS.md" (arXiv 2602.11988, v3 2026-09-29)
- Settings: SWE-bench Lite (300), CTXbench (138 instances, 12 Python repos with committed AGENTS.md/CLAUDE.md). Agents: Claude Code/Sonnet-4.5, Codex/GPT-5.2 & 5.1-mini, Qwen Code.
- Context files "do not generally improve task success rates, while increasing inference cost by over 20% on average". Steps increase in every setting.
- None vs Dev on CTXbench p=0.21 (n.s.); LLM vs Dev p=0.038 — developer-written beat LLM-generated (~7%).
- [summary] Repo overviews did not reduce steps before touching a patch-relevant file; removing testing section cut cost (p=0.023) with no accuracy change; agents follow instructions literally (tool mentions drive usage).
- Limits: Python only, well-known repos, task resolution not knowledge correctness.
- Implication for ATM7039S: AGENTS.md (13 KB, mostly policy) is mostly non-inferable domain policy (evidence classes, hardware tiers) — the kind of content the paper says to keep. Generated repo overviews / long maps should NOT be added to always-loaded context. Any change must be measured.

## Sarthi et al., RAPTOR (arXiv 2401.18059)
- Recursive cluster+summarize tree; collapsed-tree retrieval at 2000 tokens. QuALITY +20 pts abs with GPT-4; QASPER F1 55.7 vs DPR 53.0 vs BM25 50.2 (GPT-4 reader).
- ~4% of sampled summaries had hallucinations.
- Implication: hierarchical summaries help thematic questions, but LLM-written summaries drifting from evidence is exactly the risk this project must avoid. Deterministic hierarchical summaries (generated from ledger fields, not LLM prose) capture the useful part without the hallucination risk.

## Edge et al., GraphRAG (arXiv 2404.16130 v2)
- LLM-extracted entity graph + Leiden communities + community summaries; wins 72-83% comprehensiveness vs vector RAG on 1-1.7M-token corpora [summary]; indexing Podcast took 281 min with gpt-4-turbo [summary].
- Implication: designed for global "sensemaking" over unstructured corpora. ATM7039S already has explicit IDs and links — a deterministic graph from existing references gives the useful structure without LLM extraction cost or nondeterminism.

## Thakur et al., BEIR (NeurIPS 2021 D&B)
- "BM25 is a robust baseline" out of domain; dense retrievers often underperform; rerankers best but costly.
- Implication: lexical BM25 is a sound default for a highly technical vocabulary (register names, hex addresses, IDs). Dense embeddings must earn their place empirically.

## Jimenez et al., SWE-bench (ICLR 2024)
- BM25 retrieval: Claude 2 1.96% resolved vs 4.8% with oracle files; BM25 retrieves none of the oracle files in ~half the instances at 27k.
- "models are simply ineffective at localizing problematic code".
- Implication: localization is the bottleneck; pure text retrieval of code is weak — structured links (finding→file, component→tests) matter.

## Nygard, "Documenting Architecture Decisions" (2011)
- Title/Context/Decision/Status/Consequences; numbered, never reused; reversed decisions kept and marked superseded.
- Implication: ATM7039S decisions (e.g. "Koriki rule for gamepad", "no card writes", "TF1 no SCR before CMD17") are currently scattered in reports; a minimal decision record type with `supersedes` fits.

## Model Context Protocol (spec 2025-06-18)
- JSON-RPC open protocol: Resources, Prompts, Tools. Consent required for tool invocation.
- Implication: an MCP wrapper is an OPTIONAL adapter; a plain CLI is the provider-neutral core (works in Claude Code, Codex, local models, CI).

## AGENTS.md (agents.md)
- Plain markdown convention, "closest AGENTS.md to the edited file wins", supported by Codex, Copilot, Cursor, Gemini CLI, Aider, etc.; Linux Foundation (Agentic AI Foundation).
- Implication: nested AGENTS.md for subtrees (linux/, baremetal/, research/adb/) is a zero-infrastructure portability mechanism.
