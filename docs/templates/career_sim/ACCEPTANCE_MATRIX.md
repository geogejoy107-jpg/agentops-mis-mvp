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
| Candidate-only memory/source refs/month/status | PASS_INTERNAL | source authorities and exact `career.core.memory_review` Ed25519 envelope bind review/workspace/episode/month/candidate status/source refs/hash/Audit; unsigned, forged, tampered, wrong-purpose/binding and revoked negatives; no Career memory authority table |
| Workspace/template permission isolation | PASS_INTERNAL | permission/workspace negative tests and path-scope test |
| Domain step + shared Core outbox port | PASS_INTERNAL_RELIABLE_PROTOCOL / INTEGRATION_PENDING | no Career outbox authority table; durable step event intent plus Core idempotency/restart reconciliation covers cross-database crashes. C0 real-adapter fault injection remains required |
| Versioned migration/dry-run/backup/restore/rollback | PASS_INTERNAL | apply/readback/replay/backup/restore bind workspace/template/database/operation/actor/approval/action/idempotency/full command to purpose-separated C0-signed authorization and terminal receipts; forged structural callbacks and SQL failure both fail closed |
| Core identity/task/plan/run/action/approval/permission | PASS_INTERNAL | exact Task→Project→Plan→Run→Identity relationship graph, authority and authorization receipt purposes, full bindings, revocation checks, unsigned-forgery negatives, and production per-verification fresh exact C0 trust that is unaffected by post-factory/post-mount instance mutation or same-path fakes |
| Runtime cost/call budgets | PASS_INTERNAL | C0-signed RuntimeReceipt purpose plus exact receipt/run/workspace/month/request/provider/model/policy binding, revocation checks and budget denial tests |
| API/CLI/UI/report/export registration | PASS_INTERNAL | single hook mounts exact declarations and 14 API/12 CLI operations from exact archived hardened C0 object `fc7882adad2fae96309df70b7db66c7384abaa53`; authenticated profile resolution, report plus Admin/Core-terminal-bound submission handlers and UI actions are tested |
| Official composition trust boundary | PASS_INTERNAL / BLOCKED_EXTERNAL | concrete C0 public-key verifier, Ed25519 proofs, revocation and exact composition/monthly/terminal/export bindings are enforced; real official receipt remains unavailable |
| C0 AppShell/backend invocation and browser UI E2E | PARTIAL_PASS_INTERNAL | shared AppShell plus signed home/episodes/runtime-health reads are live; fresh-DB HTTP 200 and authenticated Playwright read UI pass on `a66d9a87...`; runtime health remains 503/degraded with false success omitted; episode-bound/mutation composition remains required |
| Live grant lifecycle | PASS_INTERNAL | existing Career grants fail closed on every resolve after disable, uninstall, registry drift or frozen-manifest drift on `a66d9a87...` |
| Shared openJiuwen real execution | BLOCKED_EXTERNAL | pinned upstream no-provider TeamRuntime smoke passed, but no governed Career runtime or MIS receipt exists |
| Official/target Career simulator exact pin | BLOCKED_EXTERNAL | distribution/protocol/version `NOT_AVAILABLE` |
| Official 48-month/restart/replay/multiseed/score/submission | BLOCKED_EXTERNAL | requires authorized official integration receipt |
| Draft PR/cross-template/final release gates | INTEGRATION_PENDING | C0 owns integration and PR |

Career participates in the exact combined 240-test dual-Python evidence, and
fresh-DB HTTP 200 plus authenticated Playwright read UI pass on `a66d9a87...`.
The combined object still requires independent re-review; mutations and real
shared runtime remain pending. `CAREER_LINE_COMPLETE=false` and
the line is `INTEGRATION_PENDING`, not canonical or complete.
