# Architecture

```text
shared Template Runtime / authenticated AppShell
  -> Career API / CLI / UI registrations
  -> CareerSimService (MIS Core authority/permission readback)
  -> CareerSimulatorExecutor
       -> ReferenceCareerSimulator [offline_reference_only]
       -> OfficialCareerSimulatorAdapter [fail-closed, exact pin]
  -> CareerStore (Career episode/step SQLite only)
  -> MisCorePort (Core outbox, MemoryReview, identity/task/plan/run,
                  PreparedAction/Approval/Permission, evidence and audit)
```

## Domain and authority

The manifest declares all objects required by the C2 production specification:
profile/goal/snapshot, organization, episode/month/quarter, event/options/action,
allocation, relationship/skill/health/wealth, risk register, review/promotion,
outcome and receipt. Career tables store bounded references such as
`core_task_id`, `core_plan_id`, `core_run_id`; every reference is read back from
Core before use. The domain schema contains no outbox or memory tables. Domain
events and memory candidates are written through `MisCorePort` and accepted
only after exact idempotency/month/status readback.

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
contiguous receipt chain, and a trusted Core verifier's exact binding hash.

## Future information isolation

The reference engine generates only the event for the currently observable
month. Its observation excludes event schedules, RNG state and hidden/future
state. The policy refuses observations without `future_fields_omitted=true`,
and an independent recursive evaluator rejects future/hidden keys and any
nested temporal field beyond `observed_through_month`.

## Agent team

The SDK registration contains Career Strategist, Event/Inbox Analyst, Risk
Officer, Resource Allocator, Relationship Planner, Performance Reviewer and
Memory Curator. Shared runtime owns provider/model routing, interruption and MIS
Approval. Domain policy produces structured, explained actions and never
self-promotes memory; the shared Core owns the candidate and review state.
