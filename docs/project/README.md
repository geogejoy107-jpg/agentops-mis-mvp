# AgentOps MIS Project Governance

This directory contains current authority pointers plus retained project history.
Current candidate state is **NOT_RELEASED**. Historical project files must never
override the platform current-truth documents below.
Repository-root authorities are
`docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`,
`docs/templates/platform/DEFECT_LEDGER_V1.md`, and
`docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`.

## Required Reading Order

1. [`../templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`](../templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md) — current exact-object release truth and `NOT_RELEASED` state.
2. [`../templates/platform/DEFECT_LEDGER_V1.md`](../templates/platform/DEFECT_LEDGER_V1.md) — current blocker and severity authority.
3. [`../templates/platform/DECISIONS_AND_BACKLOG_V1.md`](../templates/platform/DECISIONS_AND_BACKLOG_V1.md) — current decisions and executable backlog authority.
4. [`DECISIONS.md`](./DECISIONS.md) — retained cross-cutting decision history; subordinate to item 3 when they differ.
5. [`PROJECT_STATE.md`](./PROJECT_STATE.md) — superseded 2026-06-22 project-state history.
6. [`BACKLOG.md`](./BACKLOG.md) — superseded 2026-06-22 backlog history.
7. [`HANDOFF.md`](./HANDOFF.md) — superseded 2026-06-22 handoff history.
8. [`CURRENT_CONTEXT_SNAPSHOT.md`](./CURRENT_CONTEXT_SNAPSHOT.md) — superseded 2026-07-23 context history.
9. [`PROJECT_OPERATING_RULES.md`](./PROJECT_OPERATING_RULES.md) — authority, state machine, Project Delta, preflight, and review rules.
10. [`CODEX_SESSION_RETENTION_ACCEPTANCE.md`](./CODEX_SESSION_RETENTION_ACCEPTANCE.md) — summarize-then-expire safety boundary for local Codex history.
11. [`CHATGPT_PROJECT_INSTRUCTIONS.md`](./CHATGPT_PROJECT_INSTRUCTIONS.md) — ready-to-paste Project Instructions for ChatGPT.
12. [`../../AGENTS.md`](../../AGENTS.md) — repository-wide instructions.
13. [`../../.agents/skills/project-ledger/SKILL.md`](../../.agents/skills/project-ledger/SKILL.md) — reusable project-ledger workflow.

Then read:

- [`../../PROJECT_SPEC.md`](../../PROJECT_SPEC.md)
- [`../../AGENT_WORKFLOW.md`](../../AGENT_WORKFLOW.md)
- [`../../BASE_INDEX.md`](../../BASE_INDEX.md)
- task-specific specs, code, tests, and current GitHub evidence

## External Project Ledger

- [MIS Project Control Center](https://app.notion.com/p/3866adfdd920816096a0ef9bd4a58801)
- [MIS Project Ledger](https://app.notion.com/p/24467ea0d1764e40957cdcc1ca55db53)

Notion stores reviewed project decisions, risks, candidate deltas, and handoffs. GitHub remains authoritative for code and version-control facts; AgentOps MIS remains authoritative for runtime and audit facts.

## Fast Preflight

```text
Repository:
Branch:
Commit:
Current milestone:
Current objective:
Relevant approved decisions:
Open P0/P1 items:
Risks / unknowns:
```

Do not infer missing Git context from conversation memory.

## Fast End-of-Work Check

```text
Branch:
Commit:
Changed:
Not changed:
Verification:
Open risks:
Next action:
Project Delta:
```

Only update canonical state when reviewed decisions or implementation evidence changed.
