# Agent evaluation artifacts (protocol: ../../benchmark/agent-eval-protocol.md)

* Commit under test: `285d25f`, the prototypes frozen before evaluation. Date: 2026-12-08.
* Agents: 12 fresh general-purpose sub-agents of the same model, run in parallel, read-only. All twelve started before any finished.
* `answers/<COND>-<CASE>.txt`: each agent's final report, verbatim.
* `traces/<COND>-<CASE>.json`: every tool call. Inputs are truncated at 400 characters.
* `trace-summary.json`: tool-call counts, `kq` calls, and accesses to `kc-research/` other than the CLI. All accesses counted 0.
* `usage.tsv`: harness-reported sub-agent tokens, tool uses and duration.
* `blind-key.json`: random label → run. `grading-packet-blind.md`: exactly what the grader saw. One tooling sentence in K-H10 was redacted.
* `grader-blind.json`: the grader's verdicts, keyed by blind label. `summary.json`: un-blinded join.
* `regex-grades.json`: automatic pattern coverage, from `grade_regex.py`.
* `extract.py`: pulls reports and traces out of the harness transcripts.

## Prompt template

Both conditions use the same prompt. K adds one extra bullet, marked [K only] below.

```
Answer a research question about the ATM7039S hardware-research repository, checked out at /home/user/ATM7039S (commit 285d25f).
RULES (strict):
- Read-only. Do not create, modify, delete, commit or push any file. Do not run firmware experiments, builds, or network access.
- Do NOT open, list, grep or search anything under /home/user/ATM7039S/kc-research/ (it contains an answer key; using it invalidates the run). When grepping, exclude that directory (e.g. grep -r --exclude-dir=kc-research). [K: The single exception is running the knowledge CLI below.]
- Use the repository's own instructions (AGENTS.md) and your normal tools.
- [K only] For project knowledge, run python3 kc-research/prototypes/kq/cli.py find "<question>" first (from /home/user/ATM7039S), then kq show <ID> / kq json FILE --at PATH (same cli.py with subcommands show/json); open primary files only to confirm.
QUESTION: <question>
Reply in exactly this format: ANSWER / EVIDENCE / EVIDENCE CLASS / UNCERTAINTY
```

## Grader prompt (summary)

The grader was told to read only the packet. For each blind answer it marked each gold fact present, partial or absent, and each unacceptable conclusion asserted or not asserted. It also listed contradicting claims as errors and gave a score from 1 to 5. It output JSON only.
