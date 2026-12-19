# Architecture

```text
shared Template Runtime / authenticated AppShell
  -> Career API / CLI / UI registrations
  -> CareerSimService (MIS Core authority/permission readback)
  -> CareerSimulatorExecutor
       -> ReferenceCareerSimulator [offline_reference_only]
       -> OfficialCareerSimulatorAdapter [fail-closed, exact pin]
  -> CareerStore (episode/step plus transactional delivery/operation fences)
  -> MisCorePort (Core event authority, MemoryReview, identity/task/plan/run,
                  PreparedAction/Approval/Permission, evidence and audit)
```

## Domain and authority

The manifest declares all objects required by the C2 production specification:
profile/goal/snapshot, organization, episode/month/quarter, event/options/action,
allocation, relationship/skill/health/wealth, risk register, review/promotion,
outcome and receipt. Career tables store bounded references such as
`core_task_id`, `core_plan_id`, `core_run_id`; every reference is read back from
Core before use and the Task→Project→Plan→Run→Identity graph must match exactly.
There is no Career-owned outbox authority table. Since Career and Core SQLite
databases cannot share a transaction, `CareerStore.save_step` durably stores the
exact event intent with the domain step, submits a deterministic Core
idempotency key, and then binds the exact Core readback. A crash before or after
the Core append leaves a `pending` intent which restart reconciliation replays
without duplicating Core authority. This is a reliable dual-write protocol, not
a cross-database atomicity claim. C0 real-adapter crash injection remains
`INTEGRATION_PENDING`. Memory remains Core-only.

Migration backup receipts and transaction bindings live in a sidecar SQLite
lifecycle ledger, so restart cannot erase rollback or exact-once state. Each
backup is bound to workspace, template, database identity, actor, approval,
action hash and exact command. Apply/readback/replay, backup and restore/rollback
require C0 public-key-verified, purpose-separated, non-revoked Core terminal
authorization envelopes. The
frozen `backup(identity)` call consumes an injected Core lifecycle command
context rather than changing the port signature. The adapter cannot mint
Core identities: its lifecycle receipt must come from an
injected MIS Core issuer and pass the same concrete verifier with exact
transaction/readback/action/workspace/template/approval/idempotency/operation
binding checks. Caller truth booleans cannot authorize lifecycle mutation or
mint a terminal receipt.

## State and replay

Every state is canonical-JSON hashed. Every step binds expected previous state,
action hash, next state hash, deterministic seed, simulator version,
idempotency key and Core Run reference. The store uses `BEGIN IMMEDIATE`, WAL,
busy timeout and an optimistic `latest_state_hash` compare-and-set. A persisted
duplicate returns its immutable receipt; another payload using the same key
fails.

Replay restores the initial snapshot and applies the persisted ordered action
sequence. Official replay is delegated to the pinned official executor and is
read-only. Official acceptance additionally requires month 48, termination, a
contiguous official-target receipt chain, a non-reference exact distribution,
and a trusted Core verifier's non-revoked exact binding for 48 unique domain
receipt IDs and 48 unique official receipt IDs. Each receipt binds workspace,
episode, month, previous/next state, action, request, run and simulator.
Promotion/export also requires a fresh Core-issued terminal acceptance receipt;
direct Mapping flags and caller-provided verifiers fail closed. Official launches
have a durable month/idempotency/action/request fence; uncertain timeouts
reconcile only and never relaunch the side effect.

Governed authority reads, permission grants, PreparedAction creation, runtime
completion and MemoryReview readback also use distinct C0 receipt purposes.
MemoryReview uses an exact `payload + proof + receipt_hash` envelope binding
workspace, review, episode, month, candidate status, source references, their
hash and Core Audit identity. The other receipts bind their complete
workspace/identity/action/run/month/request/provider/model/policy context.
Reference fixtures remain informational/offline and cannot be mounted by the
production factory or promote official/authorized state.

Official composition is created only from the concrete verifier returned by
C0's `build_core_receipt_verifier` composition boundary, which verifies an
Ed25519 proof with the operator-configured, revocable public-key trust store.
The production Career service/workflow factory has no caller-verifier
parameter and does not expose or retain a verifier/provider on the service.
Each governed verification obtains a fresh exact C0-configured verifier through
module-private state, so instance attributes added after factory return or
mount cannot change production trust. Test injection uses an explicit
non-production factory that production mount rejects. Caller-provided official
compositions are likewise rejected if modified and rebuilt from their signed
payload/proof; each composition verification obtains fresh configured trust.
Adapter construction obtains a fresh configured verifier and rechecks the
proof. The signed payload binds the
distribution name, import module, exact version, bridge contract, entry-module
digest, complete executable-file manifest and aggregate distribution hash.
Adapter construction re-verifies the opaque proof and every declared executable
file; caller-provided profiles, booleans, factories and structural verifier test
doubles cannot establish production official identity.

## Future information isolation

The reference engine generates only the event for the currently observable
month. Its observation excludes event schedules, RNG state and hidden/future
state. The policy refuses observations without `future_fields_omitted=true`,
and an independent recursive evaluator rejects future/hidden keys and any
nested temporal field beyond `observed_through_month`. Encoded JSON is decoded
recursively with a depth bound and keys are Unicode NFKC/casefold normalized.
The `career-observation/v1` envelope is an allowlist: unknown or missing fields
fail closed, and every observable block has an explicit source month no later
than `observed_through_month`.

## Production mount

`templates.career_sim.integration:mount_career_template` is the single shared
SDK mount hook. It registers exact manifest-bound API/CLI/UI implementation
bundles without editing C0 paths. Tests require exact C0 commit
`fc7882adad2fae96309df70b7db66c7384abaa53` with an unchanged index, export that
index (excluding unrelated unstaged artifacts), then mount into its real
`TemplateSDK` and invoke the API/CLI/UI bundle. This is frozen cross-tree
compatibility evidence. INT-002 later mounted the shared AppShell plus signed
home/episodes/runtime-health reads; this does not cover episode-bound/mutation
composition or shipped CLI delegation, which remain integration-head gates.
Fresh-DB HTTP 200 and authenticated Playwright read-UI evidence pass on exact
`a66d9a87...`; runtime health remains 503/degraded with false success omitted.
Existing grants are revalidated and fail closed after disable, uninstall,
registry drift or frozen-manifest drift. Mutation-complete browser coverage
remains open.

## Agent team

The SDK registration contains Career Strategist, Event/Inbox Analyst, Risk
Officer, Resource Allocator, Relationship Planner, Performance Reviewer and
Memory Curator. Shared runtime owns provider/model routing, interruption and MIS
Approval. Domain policy produces structured, explained actions and never
self-promotes memory; the shared Core owns the candidate and review state.
