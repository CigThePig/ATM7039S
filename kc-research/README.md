# ATM7039S: Knowledge and Context Architecture Research

This package is research into how AI agents discover, understand, retain and apply this repository's accumulated knowledge. It includes an audit, external research, competing architectures, working prototypes, a frozen benchmark with held-out questions, a controlled agent evaluation, and a recommendation.

* **Starting revision:** PR #14 head `2bf7d079c763da2cb44d0fd1b0f126b3cebc24c6` (branch `repository-maintenance`). `main` was at `7172ece`.
* **Work branch:** `ccr-bd9be457-1gq5wg`. All work is under `kc-research/`.
* **Not touched:** PR #14, `main`, existing history, any evidence file, and the repository layout. Nothing runs on hardware.

## Start here

| Read | For |
|---|---|
| `docs/A-executive-assessment.md` | Two-page answer: what works, what doesn't, what to do |
| `docs/G-recommended-architecture.md` | The recommendation; each element marked strongly supported, provisional or judgement |
| `docs/F-benchmark-results.md` | All numbers, including negative results |

## Deliverables

| | Document | Contents |
|---|---|---|
| A | `docs/A-executive-assessment.md` | Executive assessment |
| B | `docs/B-repository-audit.md` | Content types, authority, staleness mechanisms, the 12-versus-3 OBS root cause, duplication, hidden dependencies |
| C | `docs/C-external-research.md` (+ `external/notes-*.md`) | Sources, applicability, limitations |
| D | `docs/D-architectures.md` | A0–A3, rejected options, physical versus logical reorganisation, criteria matrix |
| E | `docs/E-prototypes.md` | Prototype code, usage, tests, benchmark tooling |
| F | `docs/F-benchmark-results.md` | Deterministic results (dev and held-out), capability tests, agent evaluation, negative findings |
| G | `docs/G-recommended-architecture.md` | Recommended architecture |
| H | `docs/H-migration-plan.md` | Additive, reversible, phased migration |
| I | `docs/I-remaining-uncertainties.md` | What is still uncertain |

## Layout

```
kc-research/
  README.md                this file
  docs/                    deliverables A-I
  external/                verified source notes
  audit/                   audit.py, audit.json, reorg-cost.txt (read-only inventory)
  benchmark/               cases.json (22 gold cases: D01-D12 dev, H01-H10 held-out),
                           gold-review-v1.md (independent review), agent-eval-protocol.md
  prototypes/kq/           units.py (chunker), systems.py (A0-A3), cli.py (`kq` tool)
  prototypes/bench.py      deterministic retrieval benchmark
  prototypes/capabilities.py  capability tests T1-T7
  results/                 *.json benchmark outputs, ITERATION-LOG.md (dev-only tuning history),
                           agent-eval/ (answers, traces, blind key, grader output, usage)
```

## Reproduce (from the repository root; Python 3 standard library)

```
python3 kc-research/prototypes/kq/cli.py build && python3 kc-research/prototypes/kq/cli.py status
python3 kc-research/prototypes/bench.py --split heldout --systems A0,A1,A2 --out /tmp/heldout.json
python3 kc-research/prototypes/bench.py --split dev     --systems A0,A1,A2 --out /tmp/dev.json
python3 kc-research/prototypes/capabilities.py --repo . --out /tmp/capabilities.json
python3 kc-research/audit/audit.py            # regenerates audit.json
```

Each result file records the revision and the SHA-256 of `cases.json`. Deterministic results reproduce exactly at the same revision; only latency varies. The dense A3 system needs `pip install fastembed numpy` and a model download. Its benchmark was not completed and it was deemed not viable because of build cost (F.2).

The agent evaluation cannot be replayed bit-for-bit. Its protocol, prompts, raw answers, tool traces, blinding key and grader output are all in `results/agent-eval/`, so it can be re-run and re-graded.

## Commit trail on the work branch

1. `2811a85`: benchmark frozen (v1), before any prototype code
2. `8748101`: independent gold review applied (v2)
3. `285d25f`: prototypes frozen, before the held-out and agent runs
4. later commits: results and documents
