# Historical Commercial Migration Clean-Room Component Catalog

> Status: **HISTORICAL_PROJECT_EVIDENCE**.
> This file preserves a point-in-time decomposition of PR #22 as a static
> component catalog. Its lane order, branch facts, and proposed next slice are
> not current priority or executable backlog. Current candidate state:
> **NOT_RELEASED**. Current release truth, defects, decisions, and executable
> backlog come only from:
>
> - `docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md`
> - `docs/templates/platform/DEFECT_LEDGER_V1.md`
> - `docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`

## Scope

PR #22 (`codex/commercial-migration-closed-loop`) was not safe to merge as a
single branch at the recorded review point. The historical GitHub readback was:

- merge state: `CONFLICTING`
- changed files: `254`
- additions: `55257`
- deletions: `1129`
- old green CI from 2026-06-24, before later mainline commercial and spatial
  slices landed

The old plan proposed rebuilding small product slices from the then-current
`origin/main`, using PR #22 as reference evidence only instead of rebasing and
merging the full branch. That proposal is retained as provenance, not as a
current instruction. PR #22 remains reference-only and must not be promoted by
this catalog.

## Retained Safety Doctrine

- Do not merge PR #22 directly.
- Do not copy generated docs, DB files, caches, `node_modules`, `dist`, `.env`,
  local SQLite files, or secret-bearing config.
- Do not introduce hosted, billing, Postgres, destructive cleanup, or remote
  worker claims without a dedicated acceptance gate.
- Any newly authorized extraction should remain reviewable: normally 2-8
  files, focused smoke, acceptance doc, and CI/release-evidence wiring.
- Preserve MIS authority boundaries: commercial config, workspace/RBAC,
  storage, worker fleet, external bases, approvals, audit, and evidence packets
  must stay first-party AgentOps MIS objects.

## Historical Component Lane Catalog

### Lane 1: Commercial Read Models

Recorded goal: expose read-only commercial status packets without billing or
cleanup.

Historical candidate artifacts:

- commercial status/readiness summaries
- current evidence status projections
- CLI readback commands

Gate:

- no billing provider call
- no cleanup execution
- no hosted-readiness claim
- `token_omitted=true`

### Lane 2: Workspace And RBAC Scope

Recorded goal: scope human/admin read APIs by workspace without breaking the
local demo.

Historical candidate artifacts:

- workspace-scoped task/run/tool/eval/audit reads
- memory/session/enrollment visibility rules
- fail-closed workspace spoofing smoke

Gate:

- cross-workspace reads fail closed
- local single-workspace demo remains usable
- no raw token/session hash exposure

### Lane 3: Storage Boundary

Recorded goal: centralize SQLite read/write helpers before any Postgres adapter
claim.

Historical candidate artifacts:

- `repo_*` helpers for task/run/memory/approval/evaluation/artifact/audit
- storage boundary map
- isolated SQLite parity smoke

Gate:

- no Postgres dependency required for local MVP
- helper parity proves old and new code paths return equivalent safe read models
- migrations remain reversible or previewable

### Lane 4: Commercial Evidence Packets

Recorded goal: produce operator evidence packets for promotion review.

Historical candidate artifacts:

- release/handoff/current-evidence packet generators
- exact-head CI readback
- rerun bundle previews

Gate:

- packets are generated from current source, not stale tracked snapshots
- no raw logs, prompts, responses, DBs or secrets
- exact current-head CI is required before promotion claims

### Lane 5: UI Route Retirement And Parity

Recorded goal: retire legacy/admin duplicate routes only after workspace
replacements were proven.

Historical candidate artifacts:

- route inventory
- UI/API parity matrix
- legacy route alias smoke

Gate:

- every retired route has a workspace replacement
- browser users still have a visible path to tasks/runs/approvals/evidence
- no iframe or generated UI dump is introduced

### Lane 6: Deployment And BYOC Readiness

Recorded goal: document local/customer deployment without making hosted service
readiness claims.

Historical candidate artifacts:

- local deployment runbook
- BYOC acceptance smoke
- production auth fail-closed smoke

Gate:

- production/shared mode fails closed without configured admin credentials
- customer-server mode is explicit and does not ingest secrets into repo
- billing remains disabled until a separate billing gate exists

## Historical Recorded Order — Not Current Priority

1. Lane 1 commercial read models
2. Lane 4 evidence packets
3. Lane 2 workspace/RBAC scope
4. Lane 3 storage boundary
5. Lane 5 UI route retirement
6. Lane 6 deployment/BYOC readiness

This was the recorded order. It cannot select current work, set lane status, or
override `docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`.

## Historical Proposed Next Slice — Not Executable

The old proposal said: “Start with Lane 1 or Lane 4.” It proposed rebuilding
from the then-current `origin/main`, bringing over only the smallest necessary
source ideas from PR #22, and verifying them before opening a PR. This is
historical evidence only; it must not be scheduled or executed as current work.

## Current Recommendation

Current recommendation source:
`docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md`.

Current commercial component recommendation: **none**. The current platform
decisions/backlog contains no explicit commercial component selection. This
catalog therefore emits no current lane, order, or next action.
