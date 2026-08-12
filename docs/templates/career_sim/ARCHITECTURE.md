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
There is no Career-owned outbox table. `CareerStore.save_step` calls the frozen
shared `TransactionalOutboxPort.append_in_transaction` while its step
transaction is open and validates the returned event/workspace/template/
idempotency/correlation/sequence binding. A missing or malformed shared port
rolls the domain step back. C0 must supply the integration adapter that joins
the Core event transaction to this call; until that adapter is mounted and
fault-injected at the integration head, cross-database atomicity is
`INTEGRATION_PENDING`. Memory remains Core-only.

Migration backup receipts and transaction bindings live in a sidecar SQLite
lifecycle ledger, so restart cannot erase rollback or exact-once state. Each
backup is bound to workspace, template, database identity, actor, approval,
action hash and exact command. Backup and restore/rollback require Core
authorization readback before touching the database. The adapter cannot mint
Core identities: its lifecycle receipt must come from an
injected MIS Core issuer and pass exact transaction/readback/action/workspace/
template/approval binding checks.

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
and a trusted Core verifier's non-revoked exact binding for each of the 48
unique receipt IDs. Each receipt binds month, previous/next state, action,
request, run, simulator and terminal status. Official launches
have a durable month/idempotency/action/request fence; uncertain timeouts
reconcile only and never relaunch the side effect.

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
SDK mount hook. It registers bound API handlers, CLI operations and 20 AppShell
route descriptors without editing C0 paths. Domain tests prove it is executable
and handler-bound; the actual C0 router/AppShell call and browser E2E remain
integration-head gates.

## Agent team

The SDK registration contains Career Strategist, Event/Inbox Analyst, Risk
Officer, Resource Allocator, Relationship Planner, Performance Reviewer and
Memory Curator. Shared runtime owns provider/model routing, interruption and MIS
Approval. Domain policy produces structured, explained actions and never
self-promotes memory; the shared Core owns the candidate and review state.
