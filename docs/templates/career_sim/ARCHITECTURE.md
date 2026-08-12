# Architecture

```text
shared Template Runtime / authenticated AppShell
  -> Career API / CLI / UI registrations
  -> CareerSimService (permission + workspace + Core-reference checks)
  -> CareerSimulatorExecutor
       -> ReferenceCareerSimulator [offline_reference_only]
       -> OfficialCareerSimulatorAdapter [fail-closed, exact pin]
  -> CareerStore (domain SQLite + transactional outbox)
  -> MIS Core IDs (references, never duplicated)
```

## Domain and authority

The manifest declares all objects required by the C2 production specification:
profile/goal/snapshot, organization, episode/month/quarter, event/options/action,
allocation, relationship/skill/health/wealth, risk register, review/promotion,
outcome and receipt. Career tables store bounded references such as
`core_task_id`, `core_plan_id`, `core_run_id`; they do not create another Task,
Plan, Run, Approval, Evidence, Memory or Audit ledger.

## State and replay

Every state is canonical-JSON hashed. Every step binds expected previous state,
action hash, next state hash, deterministic seed, simulator version,
idempotency key and Core Run reference. The store uses `BEGIN IMMEDIATE`, WAL,
busy timeout and an optimistic `latest_state_hash` compare-and-set. A persisted
duplicate returns its immutable receipt; another payload using the same key
fails.

Replay restores the initial snapshot and applies the persisted ordered action
sequence. Acceptance requires the terminal hash to equal the persisted hash.

## Future information isolation

The reference engine generates only the event for the currently observable
month. Its observation excludes event schedules, RNG state and hidden/future
state. The policy refuses observations without `future_fields_omitted=true`,
and an independent recursive evaluator rejects future-state keys or events
beyond `observed_through_month`.

## Agent team

The SDK registration contains Career Strategist, Event/Inbox Analyst, Risk
Officer, Resource Allocator, Relationship Planner, Performance Reviewer and
Memory Curator. Shared runtime owns provider/model routing, interruption and MIS
Approval. Domain policy produces structured, explained actions and never
self-promotes memory; Career stores only candidate metadata with MIS Evidence
source refs.
