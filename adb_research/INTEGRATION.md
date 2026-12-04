# ADB research integration and provenance

The independent audit was prepared December 3, 2026 (America/Toronto), using offline analysis and read-only repository access. PR #13 then incorporated the research after the direct ADB workflow landed at the head listed below. No new physical measurements were performed.

## Reference points

| Role | Revision or document |
| --- | --- |
| Original register | [adb_research/safety-register.md](https://github.com/CigThePig/ATM7039S/blob/8b0961041ffaa6e27cf62881f78d44ab209689df/adb_research/safety-register.md), `8b0961041ffaa6e27cf62881f78d44ab209689df` |
| Original executable workflow | `9cb05a3985bdf0c196a02ee791f97b4f917a10b0` |
| PR #13 observed read-only head | `9eba9130f734d7d5e3a1435e7dc62b99f7e12a0a`, `adb-research-toolkit`. [PR #13](https://github.com/CigThePig/ATM7039S/pull/13) |
| PR #12 observed read-only head | `5501593fc5f3cd8e7e2793e2ccf7fe4d7ee7c417`, `modern-linux-bringup`. [PR #12](https://github.com/CigThePig/ATM7039S/pull/12) |
| Main checked for comparison | `a902794654f769286959946e51f8a3188e64910b` |

## Research documents

The documents live alongside the direct workflow in `adb_research/`. The existing [session procedure](physical-validation.md) and [operational registry](measurements.md) govern the exact reviewed scope. The research documents preserve the evidence behind current exclusions and possible future measurements.

| File | Role |
| --- | --- |
| [safety-register.md](safety-register.md) | Revised safety register preserving SR-001–047 and adding SR-048–051. |
| [measurement-register.md](measurement-register.md) | Positive research catalogue with portable MR identifiers. Can coexist with the operational `measurements.md` at the observed PR #13 head. |
| [measurement-safety-research.md](measurement-safety-research.md) | Audit matrix, technical investigation, primary sources, shipped release and historical analysis. |
| [measurement-qualification-plan.md](measurement-qualification-plan.md) | Proposed stages, exact commands for the baseline candidates, controls and interpretation. Keep linked to the latest owner-approved operating procedure. |
| [RESEARCH-SUMMARY.md](RESEARCH-SUMMARY.md) | Owner summary of findings, limitations and first experiments. |
| INTEGRATION.md | This handoff. It can be retained alongside the research. |

## Reconciliation

The current branch retained the direct ADB workflow, all operational IDs, and the historical Identify records. The audit kept all 47 historical SR identifiers, incorporated the direct-command scope and retired boot UUID lease, and added four distinct findings as SR-048–051. The [audit matrix](measurement-safety-research.md#complete-audit-matrix) lists every original outcome. PR #12 evidence is scoped to the documented research snapshot and its separate physical qualification procedure.

## Measurement ID crosswalk

| Direct registry | Research catalogue |
| --- | --- |
| USB-01 | [MR-001](measurement-register.md#mr-001) |
| ID-01 | [MR-002](measurement-register.md#mr-002) |
| ID-02, ID-03 | [MR-003](measurement-register.md#mr-003) |
| CPU-01, CPU-02 | [MR-004](measurement-register.md#mr-004), [MR-005](measurement-register.md#mr-005) |
| MEM-01, MEM-02 | [MR-006](measurement-register.md#mr-006), [MR-007](measurement-register.md#mr-007) |
| LOG-01 | [MR-011](measurement-register.md#mr-011) |
| STO-01 | [MR-009](measurement-register.md#mr-009) |
| FB-01 | [MR-010](measurement-register.md#mr-010) |
| DEV-01 | [MR-014](measurement-register.md#mr-014) |

The crosswalk describes related measurements. Session authorization follows the exact command list and limits in the direct workflow.
