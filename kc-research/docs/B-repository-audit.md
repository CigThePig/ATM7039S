# B. Repository information audit

Baseline: PR #14 head `2bf7d079c763da2cb44d0fd1b0f126b3cebc24c6` (draft, branch `repository-maintenance`), 643 tracked files, 34.9 MB. Reproduce the inventory with `python kc-research/audit/audit.py --out audit.json` and the consistency findings with `python kc-research/prototypes/kq/cli.py lint`. Token figures are ≈ bytes/4 unless stated as cl100k counts.

## B.1 What the repository contains

| Class | Files | MB | ≈ tokens | Role |
|---|---:|---:|---:|---|
| Derived firmware evidence (`evidence/firmware/`) | 43 | 21.7 | 5.4 M | Emulation/static-analysis outputs, digest-pinned in the dependency spec |
| Implementation (`baremetal/`, `linux/`, `device/`, C/DTS/patches) | 140 | 2.5 | 0.6 M | Payloads, Linux profiles, bench, recovery |
| Python tooling (`tools/`, research scripts) | 97 | 2.1 | 0.5 M | Emulators, replays, validators, builders |
| Canonical register model + schema + curated | 3 | 1.5 | 0.4 M | 125 blocks, 1,858 registers, all `inferred`/`hardware_validated: false` |
| Generated register views (`registers/generated/`) | 3 | 1.0 | 0.26 M | CSV, header, reference.md — deterministic duplicates |
| Historical reports (`reports/`) | 71 | 1.1 | 0.27 M | Per-phase narratives; 13 carry a "Historical report" banner |
| Tests | 69 | 1.0 | 0.26 M | 57 modules, ~1,230 test functions |
| Hardware-derived evidence (`evidence/hardware/`) | 4 | 0.7 | 0.17 M | Physical-capture reconciliation |
| Findings + contradictions (+ generated findings.md) | 3 | 0.5 | 0.12 M | 147 findings, 26 contradictions |
| Specifications | 13 | 0.5 | 0.11 M | Dependency spec, boot contract, Linux layout/policy |
| Linux evidence (`evidence/linux/`, `evidence/build/`) | 25 | 0.4 | 0.10 M | Per-package build/verification summaries |
| Research narrative (`research/adb/`) | 14 | 0.3 | 0.07 M | Safety register (SR-001…), measurement register (MR-…) |
| Physical records (`baremetal/physical/`, `research/adb/evidence/`) | 33 | 0.26 | 0.07 M | OBS-001…012 narratives, captures, logs |
| Computational research (`research/adb/computational/`) | 31 | 0.26 | 0.06 M | Gamepad/TF1/D-pad oracles, predictive engine, retrospective |
| Reference docs (`docs/`) | 14 | 0.25 | 0.06 M | Boot chain, contract, workflow, technical reference |
| Physical test guides + approval requests | 22 | 0.11 | 0.03 M | Owner procedures |
| Observation ledger + OBS-001..003 JSON | 6 | 0.10 | 0.02 M | Only three machine-readable observations |
| Predictions ledger | 1 | 0.03 | 0.007 M | 16 pre-registered V3 predictions |
| Agent instructions (AGENTS.md, CLAUDE.md) | 2 | 0.01 | 0.003 M | Always-loaded policy (~3.3k tokens) |

Markdown alone is ≈ 620k tokens; everything is ≈ 8.7M. No agent can read the repository; every task depends on locating a small subset.

## B.2 Where authoritative knowledge lives

| Knowledge type | Current home | Machine-readable? | Status |
|---|---|---|---|
| Canonical register definitions | `registers/canonical/hardware.json` | Yes (schema) | Source-derived only; every register `inferred`. Physical/computational knowledge about the same registers (e.g. SD2_STATE MEMRDY in OBS-012) is not linked back. `kq lint` finds 35 such inferred registers discussed in physical or computational records. |
| Structured findings | `evidence/findings.json` (+ generated `findings.md`) | Yes (schema) | **Frozen since 2026-11-30 (PR #10).** 147 findings, none from bare-metal, Linux, gamepad, TF1 or ADB work. 11 later observations (OBS-002…012) are cited by no finding. |
| Contradictions | `evidence/contradictions.json` | Partly | `status` is free text; 7 records do not start with a controlled term; open/resolved must be inferred from prose. C-CPU still reads "Unresolved physical topology" although CPU-003 settled the count from OBS-001. |
| Physical observations | `evidence/observations/README.md` (index) + per-session READMEs | **Only OBS-001…003** | See B.3. |
| Hypotheses and predictions | `evidence/predictions.json` (V3 only); `tf1-datapath.json` `predictions_for_next_trial`; `part3-bench-review.json`; retrospective prose | Fragmented | Pre-registered predictions exist and were honoured, but in three formats. |
| Computational results | `research/adb/computational/evidence/*.json` + Markdown | Yes, ad hoc | Evidence-class labels (physical/source/executed/synthetic/assumption/fitted) used consistently in prose, not in data. |
| Engineering decisions | Reports, READMEs, AGENTS.md | No | E.g. "use the Koriki selection rule", "no card writes", "drop SCR before CMD17" exist only as sentences. |
| Implementation status | `linux/README.md` "Current development baseline", PR descriptions | No | Hand-maintained; PR #14 refreshed it. |
| Validation dependencies | `specifications/research-validation-dependencies.json` | Yes | Strong: 32 components, path/symbol claims, downstream closure, tests, experiments, evidence digests. Knows nothing about documents or findings. |
| Unresolved questions | "Remaining evidence" columns, retrospective "Remaining physical uncertainties", contradictions | No | Scattered. |

## B.3 The OBS discrepancy (12 documented, 3 machine-readable)

Cause, established from the code: the observation schema and `tools/validate_observations.py` are coupled to the V3 ADB capture modality. A record must carry `procedure.tool_sha256` matching a registered `device/capture.sh` version, a `capture.manifest_sha256` matching an **authenticated** parser summary, and 10 attestation fields designed for that capture. OBS-004…012 came from optical QR export, screen photographs and owner reports; they **cannot** satisfy that schema. The gap is structural, not neglect. The observations README documents the gap honestly, but tools and agents that read the ledger see three observations. `evidence/validation-status.json` still says `"observation_records": 1` and `evidence/check-results.json` says `"hardware_tests": 0, "findings": 35` (dated 2026-11-22).

Consequence: 7 findings are `validation: hardware-observation`, all citing OBS-001; no finding can cite OBS-004…012 because `validate_observations.py` rejects citations of unknown observations. The schema therefore blocks the findings ledger from absorbing any post-V3 physical result. This is the main reason the ledger froze.

Fix direction (Section G): a modality-neutral observation record with a `capture.kind` discriminator (`v3-adb`, `optical-qr`, `photo-transcription`, `owner-report`, `host-log`) where the V3 authentication rules apply only to `v3-adb`. Extend, do not replace.

## B.4 How knowledge goes stale (observed mechanisms)

1. **Frozen pre-test records without forward pointers.** `evidence/linux/part3-gamepad.json` (`"physical_status": "Pending owner test..."`), `part3-tf1.json` (`"Pending owner trial..."`) and `part3-bench-review.json` (`"physical_execution": "not run"`) are deliberately immutable pre-registration. That is good practice, but nothing in them points to OBS-010/011/012. An agent reading only structured evidence concludes "untested". `kq lint` links each to its outcome automatically via the shared package identifier (`p3-gamepad-167b8321cd0ed`, etc.).
2. **Status snapshots that are never regenerated.** `check-results.json` (Nov 22) and `validation-status.json` (Nov 27) look current by name.
3. **Superseded sentences inside current documents.** `research/adb/computational/gamepad.md` line 30 still says "Which group this handheld actually uses remains unmeasured", although its own first paragraph reports OBS-012's verification. Found by `kq lint` (`possibly-superseded-statement`).
4. **Ledger freeze** (B.3).
5. **Path renames.** PR #14 moved `adb_research/` → `research/adb/`. CI and reproduction commands correctly pin older revisions where the old path exists. That is correct, but an agent copying `build/bench-oracles/adb_research/...` from `linux/part3/bench/README.md` must understand it refers to a pinned worktree.
6. **Identifier ambiguity.** "Offset 0x28" denotes SD2 `SD_DAT` (`0xb0238028`) in `sd2-cpu-fifo.md` and DMA0 `ACP_ATTRIBUTE` (`0xb0260128`, called PAUSE upstream) in the retrospective. Hypothesis labels H1…H7 (l0-sys-ctl3) and H1…H8 (intermittent-pmic) mean different things.

## B.5 Hidden dependencies

* The L0-BENCH build consumes `research/adb/computational/gamepad-v1.json` and `evidence/tf1-datapath.json` as oracles (CI job `l0-bench`, pinned to `ac13dfa`). The `adb-research` component declares `downstream: []`, so `validate_research.py` would not select bench or Linux tests after an oracle change. The CI pin masks this today.
* `research-ledgers` and `documentation` have `impact: presentation` and no knowledge dependencies. Changing a claim in a report never selects anything that checks consistency with ledgers.
* `kc-research/` is unclaimed by any component; `affected` would escalate to `full` if it were merged unchanged. Section H accounts for this.

## B.6 Knowledge only in PR discussions

PR #14 transcribed the PR #12/#13 physical results into the repository. Of the hexadecimal identifiers in PR #10–#13 descriptions, 86–95% now appear in-repo; the rest are CI run IDs and pinned commit links. Residual PR-only knowledge is mainly review threads: PR #10 has 39 review comments and 28 reviews. **PR #14's own provenance is not in the repository**: no in-repo text records that commit `2bf7d07` is PR #14 (the independent gold reviewer flagged this).

## B.7 Genuine duplication versus intentional redundancy

| Pair | Verdict |
|---|---|
| `registers/generated/*` vs canonical JSON | Generated view; regenerated and checked by `research.py generate --check`. Benign for humans; for retrieval it doubles hits (A0 reads both). Index canonical, mark generated. |
| `findings.md` vs `findings.json` | Generated view; same treatment. |
| OBS narrative READMEs vs `linux/README.md` status vs PR descriptions | Partly duplicated status. The README table is the current summary; the OBS records are primary. Acceptable if one is generated or cross-checked. |
| Independent re-implementations (Python rule vs ARM driver; relocation reference vs emulator) | **Intentional redundancy for verification.** Never deduplicate. |
| Pre-test predictions vs post-test results | Intentional, and essential for the predicted/fitted distinction. Keep both; add forward links. |
| Historical reports vs current docs | Intentional history. Keep it, flag it (13 already have banners) and rank it below current records. |

## B.8 Reuse opportunities (extend, don't replace)

1. `research.py generate` already regenerates ledger views and README counts deterministically. It can also generate the observation index, the current-status tables and forward links.
2. `research.py validate` and `validate_observations.py` already enforce cross-references. Extend them to modality-neutral observations and to the lint checks in Section G.
3. The dependency spec already computes "what is affected by this file". Adding an optional `knowledge` list per component (documents, finding prefixes, OBS records) turns the same closure into "what to read before changing this". `kq context` prototypes this without changing the spec, by reverse-resolving citations.
4. The evidence-class vocabulary (physical/source/executed/synthetic/assumption/fitted/predicted) exists in AGENTS.md, the retrospective and reports. It only needs a field.

## B.9 Problem frequency and consequences (evidence from this repository)

| Problem (assignment §3) | Evidence found | Consequence observed or risked |
|---|---|---|
| Context spent on discovery | Measured in F: the simulated grep-and-read workflow spends its budget on large files (findings.json alone is ≈67k tokens). | Expensive; the critical facts often fall outside the budget. |
| Findings spread across forms | B.2: post-Nov-30 knowledge exists only in Markdown and ad-hoc JSON. | Structured queries miss everything after PR #10. |
| Repeated or overlooked research | Retrospective §"Methodological weaknesses": "Recognized uncertainties were recorded as prose, not executed as scenarios". The gamepad "which group" uncertainty was written down and then not acted on. | One avoidable owner trial (by the project's own assessment). |
| Superseded conclusions competing | B.4 items 1–3, 6. | Agents can report "pending", "unmeasured" or "0 hardware tests" as current. |
| Stale revisions | No in-repo record of the incidents. The tool-level risk is real: no check compares the working branch to `origin/main` or the PR head before work starts. | `kq status` / `kq handoff` prototype the check. |
| Large evidence files | 9 files over 0.5 MB; the largest is 6.1 MB. | Whole-file reads are impossible; `kq json --at` gives 10–600-byte extractions. |
| Manual maintenance | Status tables, OBS index and README counts are hand-edited (counts are already generated). | Drift (B.4). |
| Cross-subsystem dependencies | B.5. | Incomplete validation selection. |
| Session-to-session knowledge loss | No handoff artifact type; handoffs are long reports (`uboot-research-handoff.md` is 69 KB). | High re-reading cost. |

Additional problems not listed in the brief: **identifier ambiguity** (B.4.6), **schema coupled to a single capture modality** (B.3), **status snapshots that look current** (B.4.2), and the **missing link between the register model and research results** (B.2).
