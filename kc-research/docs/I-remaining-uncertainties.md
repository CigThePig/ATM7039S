# I. Remaining uncertainties

## I.1 About the measurements

1. **Agent evaluation is small-n and single-run.** The design was 6 questions × 2 conditions × 1 run. Both conditions reached the ceiling on fact coverage, so the tool's effect on *quality* is unresolved below that ceiling. Harder questions would be needed to see one: multi-hop, contradiction-heavy, or "what changed since X". The effort reductions (−41% tool calls, −17% wall time, −8% tokens) come from single runs, and run-to-run variance was not estimated.
2. **Sub-agent token totals include fixed harness overhead.** The system prompt and tool definitions are counted in every run. The share of the tokens that comes from retrieved context is therefore unknown, and the relative saving on retrieved context is probably larger than 8%.
3. **The agents and the grader are the same model family as the researcher.** The grader was blind to condition and saw only the gold. It can still share blind spots with the agents being graded, and it was not cross-checked by a human.
4. **The deterministic baseline model (A0) under-represents real agents.** The model scored 0.29 fact coverage on held-out questions, while real agents covered 13/13 held-out facts in both conditions. Deterministic gains over A0 therefore do not translate into agent gains. A2-versus-A1 comparisons are more meaningful than comparisons against A0.
5. **Gold answers were written by the researcher and reviewed by one independent agent.** The review found 1 error and about 24 qualifications, all applied (v2). There may be residual errors. Regex patterns can under-count paraphrased facts: K-H02's regex score was 3/4 while the grader scored it 4/4.
6. **Held-out questions are easier than dev questions** for every system. This holds both deterministically (A2@8k: 0.90 held-out against 0.75 dev) and for agents. The held-out set was written before any code, and the questions differ in kind, so the gap is not evidence of over-fitting, but it limits what the held-out set can reveal.
7. **Budget-edge sensitivity.** Fixed-budget packs can swing a case's score by more than 0.5 depending on one section near the boundary. Per-case deterministic scores are noisy, and the means across 10–12 cases are only somewhat less so.
8. **Leakage control relies on instruction.** Agents were told not to read `kc-research/`, and the traces show none did (`results/agent-eval/trace-summary.json`). Nothing enforced it technically.

## I.2 About the recommendation

9. **Adoption effects are not measured.** It is a judgement that lint warnings will be acted on, and that pointers and backfilled records will be maintained. The mechanism that produced the current staleness, writing a new record without updating older ones, is social as well as technical.
10. **Observation backfill requires owner judgement.** Each non-V3 record has to state what was directly observed and what was inferred. A wrong backfill would create exactly the integrity problem the fix is meant to prevent.
11. **`kq` heuristics are tuned to this repository's conventions.** These include artifact ID patterns, path-to-class mapping and status regexes. New conventions will need small updates, which is why `capabilities.py` should run in CI.
12. **Lint misses 3 of 13 known issues:** the stale C-CPU status phrase, the hidden `adb-research` downstream edge, and the two different "offset 0x28" registers. It also produces at least one false positive (a retrospective quotation). Semantic issues like the 0x28 naming clash probably need a declared alias or disambiguation record, not a heuristic.
13. **Dense retrieval.** Its retrieval quality was not measured; the benchmark was stopped on cost (F.2). It was rejected on cost and the lack of a quality gap, not on measured quality. Vocabulary-mismatch failures (D07) are real, and whether embeddings fix them on new held-out data is not established.
14. **Scaling.** Synthetic tenfold scaling (68k units) builds in 1.8 s with about 26 ms queries. Real growth may change the unit mix, for example more large JSON. That was not tested.

## I.3 About the repository (found during the audit, not resolved here)

15. PR #14's own provenance (which session or author produced which change) is not recorded in the repository.
16. PR bodies are 86–95% transcribed into the repository (measured by hex identifiers). The remainder may contain knowledge that exists only on GitHub.
17. Whether the 35 inferred register-model entries with physical relevance should link to observations, and how, is a modelling decision for the owner.
18. The FAIR principles source could not be fetched during the research (login redirect). The C document marks it unverified.
