# E. Prototypes: code, instructions, tests and benchmark tooling

The prototypes are small, functional and run on real repository content. All of them treat the repository as read-only. The only thing they write is a disposable index in `.kq/`, which `kq build` creates with its own `.gitignore`. Nothing here changes how the production repository is laid out.

## E.1 Layout

| Path | What it is | Size |
|---|---|---|
| `prototypes/kq/units.py` | Splits the repository into **knowledge units**: Markdown sections, ledger records, specification components, register entries, Python and C definitions, outlines of large JSON files, and virtual OBS index rows. Each unit records its evidence class, date, extracted IDs, status flags and the identifiers it defines. | 296 lines |
| `prototypes/kq/systems.py` | The retrieval systems compared in the benchmark: A0, A1, A2, A3 and a dense-only ablation. | 312 lines |
| `prototypes/kq/cli.py` | The `kq` command-line tool: build, status, find, show, json, context, lint and handoff. | 305 lines |
| `prototypes/kq.sh` | Wrapper: `kc-research/prototypes/kq.sh <cmd>`. | |
| `prototypes/bench.py` | Deterministic retrieval benchmark: cases × systems × token budgets. | 97 lines |
| `prototypes/capabilities.py` | Deterministic capability tests T1–T7, which cover things ranking cannot: exact lookup, OBS coverage, revision awareness, lint recall, large JSON, handoff and scaling. | 121 lines |
| `benchmark/cases.json` | 22 gold cases (12 dev, 10 held-out) with required facts, expected evidence, unacceptable conclusions and stale traps. Schema `kc-benchmark/2`. | |
| `benchmark/agent-eval-protocol.md` | Protocol for the controlled agent evaluation. | |
| `audit/audit.py` | Read-only inventory used for document B. | |

The only dependency is the Python 3 standard library: `sqlite3` with FTS5, `ast`, `re` and `json`. Exact token counts use `tiktoken` if it is installed; otherwise the code estimates about 4 characters per token. The A3 hybrid system also needs `fastembed` and `numpy`, and it downloads the BAAI/bge-small-en-v1.5 ONNX model (about 130 MB) the first time it runs. A3 is an experiment, not part of the recommendation.

## E.2 Using `kq` (run from the repository root)

```
python3 kc-research/prototypes/kq/cli.py build          # ~3-4 s, 6.8k units, ~27 MB index in .kq/
python3 kc-research/prototypes/kq/cli.py status         # index vs HEAD, working tree, upstream: CURRENT / STALE / MISSING
python3 kc-research/prototypes/kq/cli.py find "what is physically verified about TF1 reads?" --budget 8000
python3 kc-research/prototypes/kq/cli.py show OBS-012          # also: BOOT-022, C-USB, SR-005, 0xb0238008, SD2_STATE, component:storage-dma-models
python3 kc-research/prototypes/kq/cli.py json evidence/firmware/uboot-relocation.json --depth 2
python3 kc-research/prototypes/kq/cli.py json evidence/firmware/uboot-relocation.json --at relocations.0
python3 kc-research/prototypes/kq/cli.py context linux/part3/bench/tf1-bench.c   # what to read/run before modifying it
python3 kc-research/prototypes/kq/cli.py lint           # knowledge consistency report (read-only)
python3 kc-research/prototypes/kq/cli.py handoff        # ~800-token generated session handoff
```

How the commands behave:

* **Output carries its provenance.** Every `find`, `show` and `context` result begins with a header like `<!-- kq find | HEAD <sha> | index CURRENT|STALE|MISSING | N tokens | M units -->`. Every unit carries its path, its location (section, line or JSON path) and its evidence class. Units with a known problem also carry a `STATUS:` banner, for example "pre-test record: a later physical record exists (see …)", "status snapshot dated 2026-11-22 predates 9 later observations" or "historical".
* **The index is never the authority.** `kq` rebuilds it from Git content, and `status` compares the index's recorded HEAD and tree digest with the checkout. A stale index is reported, not silently used.
* **`context PATH`** reads `specifications/research-validation-dependencies.json`. It returns the components that claim the path, together with their transitive downstream components, tests, experiments, impact notes and evidence digests. It also returns a **read-first list**: units citing the path, documents linked from those units, and the directory README.
* **`lint`** runs these checks:
  * observation-ledger coverage
  * pre-test records with no outcome pointer
  * stale status snapshots
  * ledger freshness
  * statements possibly superseded by later OBS records
  * contradiction-status vocabulary
  * open contradictions that already have a hardware finding
  * register-model entries with no link to observations
  * paths no dependency-graph component claims

  It reports problems and never edits a file.

## E.3 How to reproduce the measurements

```
# deterministic retrieval benchmark (lexical systems; seconds)
python3 kc-research/prototypes/bench.py --split dev     --systems A0,A1,A2 --out kc-research/results/dev-final-lex.json
python3 kc-research/prototypes/bench.py --split heldout --systems A0,A1,A2 --out kc-research/results/heldout-lex.json
# dense hybrid (needs fastembed+numpy). NOT completed in this research: projected ~80 min embedding on CPU (see F.2)
python3 kc-research/prototypes/bench.py --split all --systems A2,A3,XD --cache <dir> --out kc-research/results/all-dense.json
# capability tests T1-T7
python3 kc-research/prototypes/capabilities.py --repo . --out kc-research/results/capabilities.json
```

The benchmark records the starting revision and the SHA-256 of `cases.json` in every result file. Any number can therefore be tied to the exact content and gold version it was measured against. Retrieval is deterministic for a given revision; latency is the only thing that varies between runs.

## E.4 What the benchmark measures (deterministic part)

Each system answers a case by returning a **context pack** within a token budget: 4k, 8k or 16k tokens. The pack is what an agent would read. The benchmark does not generate answers; it measures whether the pack *contains* the knowledge needed:

* **fact_coverage**: the fraction of required facts whose patterns match the pack. Patterns are regular expressions reviewed independently (see `benchmark/gold-review-v1.md`).
* **evidence_recall**: the fraction of expected evidence files that appear in the pack.
* **evidence_token_precision**: the fraction of pack tokens that come from expected evidence files. This is a strict lower bound, because useful context from files outside the expected list counts as noise.
* **trap_exposure**: stale or superseded units in the pack that carry no `STATUS:` banner. A stale unit counts only when it is not itself expected evidence.
* **tokens, files, latency_ms**.

What it does **not** measure: whether an agent would reason correctly from the pack. That is measured separately and only by the agent evaluation (F.4), never by simulation.

## E.5 Tests

`capabilities.py` is the prototype's test suite. It has seven deterministic checks with pass/fail criteria, and each check states its own expected values. The results are in `results/capabilities.json` and summarised in F.3. The benchmark runner checks the schema and pattern compilation of `cases.json` before it runs.

## E.6 Known limitations of the prototype code

* The chunkers rely on heuristics: Markdown headings, a 1,400-token cap, and a line-level fallback for long tables. A few very long JSON records are outlined instead of indexed in full.
* Evidence class is assigned from path patterns (`PATH_CLASSES`) and record fields. It is a coarse label, not a substitute for the class that each record states.
* The link expansion targets this repository's conventions: relative Markdown links, OBS/finding/contradiction IDs and artifact identifiers such as `p3-…` and `rq-…`.
* `lint` checks are written for the specific failure mechanisms found in the audit. They are not a general consistency checker, and three known issues are still missed (F.3).
