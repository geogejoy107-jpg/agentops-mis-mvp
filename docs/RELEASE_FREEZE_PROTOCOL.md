# Historical v1.5 Release Freeze Protocol

> Status: **SUPERSEDED_PROJECT_HISTORY**.
> This is a static record of the v1.5 hardening freeze, retained for regression
> and provenance only. Its declared status, branch, baseline, merge vocabulary,
> and command examples do not describe or advance the current release candidate.
> Current candidate state: **NOT_RELEASED**. Current release truth:
> `docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`; current
> defects: `docs/templates/platform/DEFECT_LEDGER_V1.md`; current decisions and
> backlog: `docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`.

This document records the v1.5 hardening freeze that applied to AgentOps MIS at
the named historical branch and baseline. The accompanying smoke remains useful
as a read-only regression and generic clean/CI/remote-check gate, but it cannot
promote current platform release state.

## Historical Freeze Declaration

- Historical declared freeze status: `ACTIVE_HARDENING_FREEZE`
- Historical branch: `codex/agent-gateway-kb-demo`
- Started on: `2026-06-22`
- Baseline reviewed SHA: `6e7a0a74afe9ea6dcec4928eaad100310d202638`
- Runtime-derived checkout SHA source used by the regression smoke:
  `git rev-parse HEAD`
- Runtime-derived CI source used by the regression smoke: GitHub Actions or
  `gh run list` for the checkout head SHA.

The baseline SHA records where the hardening freeze began. The exact candidate
SHA observed by `scripts/release_evidence_packet_smoke.py` is runtime-derived,
so this historical record does not become a current release packet when a later
fix lands. The platform exact matrix alone owns current candidate truth.

## Allowed During Freeze

- Security, correctness, release-readiness and evidence-gate fixes.
- CI, smoke-test, runbook, checklist, rollback and recovery improvements.
- Documentation that narrows claims, records limitations or improves operator
  verification.
- Dependency or build changes only when required to keep deterministic gates
  passing.

## Forbidden During Freeze

- New product features unrelated to the v1.5 hardening objective.
- New live provider behavior or broader Hermes/OpenClaw execution defaults.
- Raw credentials or raw credentials-like material, private prompts, customer
  document bodies, transcripts, local databases, unsafe logs or runtime state in
  tracked files.
- Public/commercial readiness claims that are not proven by current gates.

## Historical Merge Checks And Retained Regression Commands

Under the historical v1.5 vocabulary, the branch was not `READY_TO_MERGE` until
remote repository protection or an equivalent ruleset required successful
checks before merge. Local CI existence was not enough for that historical
claim. Neither `READY_TO_MERGE` nor an `ACTIVE_HARDENING_FREEZE` declaration can
advance the current platform state from **NOT_RELEASED**.

Strict final checks:

```bash
python3 scripts/release_freeze_protocol_smoke.py --require-clean --require-green-ci --require-remote-checks
python3 scripts/release_evidence_packet_smoke.py --require-clean --require-green-ci
python3 scripts/merge_readiness_status_smoke.py --require-ready-to-merge
```

Default CI checks may pass while remote protection is unavailable to the local
checker. Strict mode still proves the named generic clean/CI/remote-check
conditions, but its success is regression evidence only and never assigns a
current Final Pack state.
