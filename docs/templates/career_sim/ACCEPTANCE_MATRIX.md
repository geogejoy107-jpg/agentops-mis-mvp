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
| No future-state access | PASS_INTERNAL | recursively typed allowlist, source-month provenance and scalar-shape/unknown-nested/encoded negative tests |
| Invalid action/duplicate event/idempotency | PASS_INTERNAL | fail-before-mutation and conflict tests |
| Month-24 restart from persistent state | PASS_INTERNAL | `test_restart_restores_and_continues` |
| 48-month replay hash equality | PASS_INTERNAL | persisted replay test |
| Multiseed and load/cost | PASS_INTERNAL | deterministic 3-seed and 10-seed/480-step tests, cost denial test |
| Independent score evaluation | PASS_INTERNAL_REFERENCE_ONLY | evaluator matches reference formula; not official score |
| Candidate-only memory/source refs/month/status | PASS_INTERNAL | shared-Core proposal/readback tests; no Career memory authority table |
| Workspace/template permission isolation | PASS_INTERNAL | permission/workspace negative tests and path-scope test |
| Domain step + shared Core outbox port | PASS_INTERNAL_RELIABLE_PROTOCOL / INTEGRATION_PENDING | no Career outbox authority table; durable step event intent plus Core idempotency/restart reconciliation covers cross-database crashes. C0 real-adapter fault injection remains required |
| Versioned migration/dry-run/backup/restore/rollback | PASS_INTERNAL | apply/readback/replay/backup/restore bind workspace/template/database/operation/actor/approval/action/full command to trusted Core terminal readback; SQL-failure fault injection proves no partial ALTER/version drift and verified backup restoration |
| Core identity/task/plan/run/action/approval/permission | PASS_INTERNAL | exact Task→Project→Plan→Run→Identity relationship graph and action/approval binding negative tests |
| Runtime cost/call budgets | PASS_INTERNAL | RuntimeReceipt trust/revocation/hash/request/provider/model/policy binding plus budget denial tests |
| API/CLI/UI/report/export registration | PASS_INTERNAL | single hook mounts exact declarations and 13 API/12 CLI operations into the frozen staged C0 TemplateSDK; authenticated report plus Admin/Core-terminal-bound submission handlers and UI actions are tested |
| Official composition trust boundary | PASS_INTERNAL / BLOCKED_EXTERNAL | concrete C0 public-key verifier, Ed25519 proof, exact distribution/version/module/bridge/file-manifest hashes are enforced; real official receipt remains unavailable |
| C0 AppShell/backend invocation and browser UI E2E | INTEGRATION_PENDING | hook is ready; C0-owned router/AppShell call and browser evidence remain required |
| Shared openJiuwen real execution | BLOCKED_EXTERNAL | frozen handoff reports dependency `NOT_INSTALLED` |
| Official/target Career simulator exact pin | BLOCKED_EXTERNAL | distribution/protocol/version `NOT_AVAILABLE` |
| Official 48-month/restart/replay/multiseed/score/submission | BLOCKED_EXTERNAL | requires authorized official integration receipt |
| Draft PR/cross-template/final release gates | INTEGRATION_PENDING | C0 owns integration and PR |

Career-owned corrective tests pass locally; independent C0 re-review and real
shared-runtime/UI integration remain pending. `CAREER_LINE_COMPLETE=false` and
the line is `INTEGRATION_PENDING`, not canonical or complete.
