# Prototype iteration log (dev split only; held-out sealed until final run)

## iter1 (commit after 8748101) — first measurement
A0 facts 0.39/0.49/0.58 @4k/8k/16k; A1 0.60/0.76/0.84; A2 0.59/0.74/0.88. Misses analysed per case:
- D07 (USB): 1,858 register units, hundreds named USB3_*, depress the IDF of "usb"; generic words dominate. Generic fix: registers are a lookup table, rank them only for register-shaped questions (hex address, NAME_WITH_UNDERSCORE, "register"); always reachable via exact resolution.
- D02: physical record found, explanatory document reachable only through its links. Generic fix: follow relative Markdown links from the top 6 sections to the best-matching section of the cited document.
- D12 and D09 are not search problems: answered by `kq lint` and `kq context` (tested separately as deterministic capabilities).
- Trap metric counted D12's traps although finding them is that task; traps that are also expected evidence no longer count as exposure.
- Lint-derived status annotations (stale status snapshot, pre-test record, ledger coverage) are attached to units of the flagged files.

## iter2 — register routing, link following, lint annotations
A2 facts 0.67/0.70/0.88 (4k/8k/16k). D02 0.4->0.8 (link following reached the retrospective). D06, D10@4k improved. D10@8k fell 0.86->0.29: the "Current development baseline" section sat at the budget edge and was displaced. Budget-edge sensitivity is a real property of fixed-budget packs.

## iter3 — current-state intent
One generic rule: if the question contains current/currently/latest/now/status/today, section titles containing current/baseline/status/latest/next get x1.6.
iter3 result: A2 0.69/0.74/0.86. D07 still 0.00: OR-BM25 lets units matching several generic words outrank subject units.

## iter4 — rarest-term anchoring
Units containing neither of the two rarest content terms of the question (by FTS document frequency) are scored x0.35. A standard coordination heuristic; nothing case-specific.
iter4 result: no gain (A2 0.68/0.72/0.86), latency 25 ms -> 700 ms. Diagnosis: the "rarest" terms were the instruction verb "retrieve" (df 2) and "development"; the lexical system cannot know that "USB" is the subject. REVERTED (negative result). Kept: instruction verbs (retrieve, find, list, describe, ...) added to stopwords.

## Post-evaluation change (after held-out and agent runs; does not affect any reported number)
- `kq json --at` now addresses list elements by identifying field (`id`, `obs_id`, `name`), e.g. `kq json evidence/observations.json --at OBS-001`, and reports missing keys instead of a traceback. Motivated by agent K-H10's failed lookup (F.4). Retrieval systems unchanged.

## Dense retrieval (A3/XD): stopped
- The first full run (iter1 code) embedded for about 40 min without finishing. It hit its time limit and was lost, because it had no checkpoint.
- A checkpointed re-run measured 183 s for 256 of 6,911 units (about 0.7 s per unit), which projects to about 80 min per build.
- The benchmark was stopped by decision. With no quality gap (F.4) and only one lexical failure case (D07), the build cost conflicts with the reproducible, cheap-index requirement. A3 is not adopted; see F.2.
