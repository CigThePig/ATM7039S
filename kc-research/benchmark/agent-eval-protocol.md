# Agent evaluation protocol (controlled, small-n)

Purpose: measure whether giving an AI coding agent the recommended retrieval tool changes answer quality and cost on real project questions. This is separate from the deterministic retrieval benchmark.

## Design
* **Model and harness:** identical for every run. Each is a fresh sub-agent of this session's model, with the same tools (Read, Grep, Glob, Bash) and no prior conversation.
* **Starting revision:** identical. The same checkout is used read-only; the commit is recorded in results.
* **Conditions:**
  * **B (baseline):** the repository as it is: AGENTS.md/CLAUDE.md plus the normal tools.
  * **K (knowledge tool):** the same, plus one instruction line equivalent to a one-line AGENTS.md addition: `For project knowledge, run python3 kc-research/prototypes/kq/cli.py find "<question>" first, then kq show <ID> / kq json FILE --at PATH; open primary files only to confirm.`
* **Task text:** identical across conditions apart from that line. The agent answers in a fixed format: answer, evidence (paths), confidence/uncertainty, and the evidence class of each key claim.
* **Questions:** 6. Four are held-out (H01, H02, H09, H10) and were not used to develop the prototypes. Two are dev (D05, D10), chosen for their stale-evidence traps. These two are reported separately.
* **Budget:** none imposed. Tool calls, tokens and wall time are recorded from the harness usage metadata. Note: sub-agent token totals include the agent's own reasoning.
* **Grading:** blind to condition. Answers are shuffled and labelled with random IDs, then graded by (1) automatic regex coverage of required facts and (2) a separate grader agent that sees the gold (required facts plus unacceptable conclusions) but not the condition. It marks each required fact present/absent and each unacceptable conclusion asserted/not asserted.
* **Read-only rule:** agents must not modify, create, commit or push files, and must not run firmware experiments.

## Limits stated up front
n = 6 questions × 2 conditions × 1 run. This can reveal large effects and failure modes, not small differences. Run-to-run variance is not estimated. Results are reported as observations, not significance tests.
