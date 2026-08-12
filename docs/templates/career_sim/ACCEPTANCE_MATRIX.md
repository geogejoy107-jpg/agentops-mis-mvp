# C2 Career acceptance matrix

Status vocabulary: `PASS_INTERNAL`, `BLOCKED_EXTERNAL`, `INTEGRATION_PENDING`.
Reference evidence never satisfies official acceptance.

| C2 requirement | Status | Exact evidence |
|---|---|---|
| Versioned full domain model | PASS_INTERNAL | `models.py`, manifest domain declarations, manifest contract test |
| Seven-role Agent Team | PASS_INTERNAL | `policy.py`, exact-role test |
| 48-month hierarchy/event/action/allocation/reviews | PASS_INTERNAL | simulator/policy/store plus full-episode tests |
| Deterministic seed/state/action hashes/receipts | PASS_INTERNAL | canonical hash models and replay/idempotency tests |
| Initialize/observe/legal_actions/step/score/snapshot/restore/replay/terminate | PASS_INTERNAL | Protocol, reference executor and official adapter contract |
| No future-state access | PASS_INTERNAL | observation projection, refusing policy, recursive evaluator and negative tests |
| Invalid action/duplicate event/idempotency | PASS_INTERNAL | fail-before-mutation and conflict tests |
| Month-24 restart from persistent state | PASS_INTERNAL | `test_restart_restores_and_continues` |
| 48-month replay hash equality | PASS_INTERNAL | persisted replay test |
| Multiseed and load/cost | PASS_INTERNAL | deterministic 3-seed and 10-seed/480-step tests, cost denial test |
| Independent score evaluation | PASS_INTERNAL_REFERENCE_ONLY | evaluator matches reference formula; not official score |
| Candidate-only memory/source refs/stale schema | PASS_INTERNAL | memory table/constraints and source-ref tests; MIS Memory Review remains Core |
| Workspace/template permission isolation | PASS_INTERNAL | permission/workspace negative tests and path-scope test |
| Transactional outbox/replay/DLQ | PASS_INTERNAL | same transaction step/outbox and dead-letter test |
| Versioned migration/dry-run/backup/restore/rollback | PASS_INTERNAL | checksum-pinned SQL, preview/receipt/readback and backup/restore tests |
| API/CLI/UI/report/export registration | PASS_INTERNAL | importable entrypoints, typed handlers, 20-surface React extension, esbuild |
| AppShell/backend route mounting and browser UI E2E | INTEGRATION_PENDING | C0-owned shared paths and integration worktree |
| Shared openJiuwen real execution | BLOCKED_EXTERNAL | frozen handoff reports dependency `NOT_INSTALLED` |
| Official/target Career simulator exact pin | BLOCKED_EXTERNAL | distribution/protocol/version `NOT_AVAILABLE` |
| Official 48-month/restart/replay/multiseed/score/submission | BLOCKED_EXTERNAL | requires authorized official integration receipt |
| Draft PR/cross-template/final release gates | INTEGRATION_PENDING | C0 owns integration and PR |

Internal review found no open P0/P1/P2 in Career-owned code. Because the
official and shared-runtime gates are unproven, `CAREER_LINE_COMPLETE=false`
and overall status is `BLOCKED_EXTERNALLY`, not `COMPLETE`.
