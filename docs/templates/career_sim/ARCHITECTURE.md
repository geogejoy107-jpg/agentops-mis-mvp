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
The domain outbox is only a transactional delivery fence, never a second Core
event authority. Step and outbox commit together and acknowledge only after
Core exact readback. Memory remains Core-only.

Migration backup receipts and transaction bindings live in a sidecar SQLite
lifecycle ledger, so restart cannot erase rollback or exact-once state. The
adapter cannot mint Core identities: its lifecycle receipt must come from an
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
and a trusted Core verifier's final, non-revoked binding hash. Official launches
have a durable month/idempotency/action/request fence; uncertain timeouts
reconcile only and never relaunch the side effect.

## Future information isolation

The reference engine generates only the event for the currently observable
month. Its observation excludes event schedules, RNG state and hidden/future
state. The policy refuses observations without `future_fields_omitted=true`,
and an independent recursive evaluator rejects future/hidden keys and any
nested temporal field beyond `observed_through_month`. Encoded JSON is decoded
recursively with a depth bound and keys are Unicode NFKC/casefold normalized.

## Agent team

The SDK registration contains Career Strategist, Event/Inbox Analyst, Risk
Officer, Resource Allocator, Relationship Planner, Performance Reviewer and
Memory Curator. Shared runtime owns provider/model routing, interruption and MIS
Approval. Domain policy produces structured, explained actions and never
self-promotes memory; the shared Core owns the candidate and review state.
