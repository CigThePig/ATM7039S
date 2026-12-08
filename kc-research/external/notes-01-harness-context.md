# Verified source notes (fetched 2026-12-08 via web fetch)

## OpenAI — "Harness engineering: leveraging Codex in an agent-first world" (R. Lopopolo, 2026-02-11)
- One large AGENTS.md failed: "too much guidance becomes non-guidance", "rots instantly". ~100-line AGENTS.md as a *map* into a structured docs/ tree.
- Progressive disclosure: small stable entry point, taught where to look next. Exec plans with decision logs checked in.
- "What Codex can't see doesn't exist" — decisions in Slack/Docs must be encoded in the repo.
- Mechanical enforcement (linters, structural tests) whose error messages carry remediation instructions.
- Recurring "doc-gardening" agent opens fix-up PRs for stale docs.
- Numbers: ~1M LOC, ~1,500 PRs, 3.5 PRs/engineer/day. No controlled comparison; authors say it "should not be assumed to generalize".
- Applicability: HIGH for map-not-encyclopedia + mechanical checks + in-repo record; LOW for throughput/automerge (single owner, physical hardware gates).

## Anthropic — "Effective context engineering for AI agents" (Applied AI team, 2025-09-29)
- Context is finite with diminishing returns; aim for "smallest possible set of high-signal tokens".
- Just-in-time retrieval: keep identifiers (paths, queries) and load at runtime; hybrid = small upfront file + grep/glob.
- Long-horizon: compaction, structured note-taking, sub-agents (sub-agent summaries often 1,000-2,000 tokens).
- Minimal, unambiguous tool sets. No controlled evaluations; conceptual.
- Applicability: HIGH — directly supports identifier-based, on-demand retrieval rather than preloading.

## Anthropic — "Effective harnesses for long-running agents" (J. Young, 2025-11-26)
- Sessions have no memory; initializer creates init.sh, progress log, feature list JSON with `passes` flags.
- JSON chosen because the model "is less likely to inappropriately change or overwrite JSON files compared to Markdown".
- Each session: read git log + progress file, run smoke test before new work.
- Single web-app demo, no pass rates. Applicability: MEDIUM-HIGH for handoff + revision check at session start.
