# Quant Research Template v1 architecture

Status: Candidate, `canonical=false`

MIS task: `tsk_tpl_v1_quant_20260810`

Historical contract base: `1bce8f9e0312df9a29635a6988b62cd297b1ab14`.
That commit is not an SDK implementation source.

Frozen C0 SDK dependency: `fc7882adad2fae96309df70b7db66c7384abaa53`.
Acceptance exports that exact Git object with `git archive`; runtime imports use
only the exported tree and never the mutable sibling working tree. The C0
repository gate requires that exact HEAD and a clean index. It permits only the
two pre-existing unstaged user sample-export changes named in the acceptance
test and rejects every other dirty path.

Implementation source commit: `484d9dd1145135a4fc7714d621566d6af6fb37e8`

## Authority boundary

The template owns only MarketUniverse, MarketDataSource, MarketDataSnapshot,
DataCutoff, ResearchThesis, SignalDefinition, CandidateAsset,
PortfolioProposal, Position, RiskLimit, BacktestProtocol, BacktestRun,
TradeRecord, PerformanceMetric, InvestmentClaim, QuantReport and QuantReceipt.

Workspace, Project, Agent, Task, Plan, Run, PreparedAction, Approval, Artifact,
Evaluation, Memory Review, Audit and Permission remain MIS Core objects. Domain
records carry opaque Core IDs; `MisEvidencePort` writes and reads back artifact
bodies through C0. Declared content hashes are recomputed before each write.
All Core authority paths accept only signed C0 receipt envelopes. Production
entrypoints retain no verifier, path, store, or duplicated trust implementation;
ordinary service and snapshot constructors accept no verifier argument. After
every external Core port callback and before consuming its receipt, Quant asks
C0's production factory for a fresh zero-field `TrustedCoreReceiptVerifier` and
calls its sealed `verify`. C0 owns operator configuration, descriptor-bound
store identity, revocation, executable selection, and class/instance tamper
defense. No verifier spans an external call, so arbitrary construction,
object-level state injection, store replacement and class monkeypatches fail
closed in C0. Each
budget, execution, runtime, official-data acceptance, evidence, memory, outbox,
permission, PreparedAction, migration and lifecycle operation has a distinct
receipt purpose and exact binding set. Official-data acceptance cannot install
or inject a Quant-owned trust store. After the authority callback returns,
Quant obtains a fresh exact C0 verifier for that receipt; no verifier instance
is retained across the callback.

```text
approved provider / immutable import
  -> schema + point-in-time + corporate-action validation
  -> content-addressed snapshot + cutoff + lineage
  -> thesis + signal + candidate ranking
  -> portfolio proposal
  -> Risk Officer evaluation (mandatory)
  -> immutable protocol + deterministic backtest + OOS
  -> body-backed metric artifacts + claim gate + report
  -> QuantReceipt linked to Core Run/Artifact/Evaluation/Audit
```

The nine-agent team uses only the shared `OpenJiuwenRuntimePort`; every receipt,
role-specific structured decision and output hash is read back through Core and
bound into the phase it governs, including after restart.
Missing or degraded runtime fails closed. A Backtest Reviewer cannot run before
Risk Officer completion. This package never creates a second runtime, approval,
memory or audit ledger.

## Data and backtest invariants

- Provider mode is `official`, `customer_import`, or `reference_fixture`.
- `official` requires a `quant.core.official_data.receipt` C0 envelope bound to
  the provider, dataset, request/data hash, source version, license, workspace,
  run and revocation decision; HTTPS hosts are allowlisted.
- Requests have a row cap; duplicate/missing/future rows fail closed.
- Snapshot content, request, response, lineage and quality report are hashed.
- Cache keys are content hashes and immutable; no silent refresh is allowed.
- The signal at decision `t-1` uses only rows available before trade date `t`.
- Universe membership is point-in-time, not reconstructed from survivors.
- The deterministic engine recomputes candidates at every decision date using
  only information available before the next trade, binds that complete
  per-decision allocation schedule into the Risk Officer-approved proposal, and
  then executes the exact approved symbols and weights. Future snapshot rows
  cannot change an earlier rebalance.
- Protocol includes snapshot/cutoff, costs, slippage, calendar cadence,
  benchmark, seed and out-of-sample start; its canonical hash is immutable.
- Every reported metric binds to an Artifact and an Evaluation.
- Fixture results always set real-data and real-backtest gates to false.

## Recovery and migration

The domain schema stores canonical JSON plus hash in workspace/project-scoped
rows and rehashes every record read. Snapshot reconstruction independently
rehashes the full market-data body rather than trusting its declared hash.
Workflow checkpoints are versioned and hash-verified. Every business record,
archive, and phase event is appended
through an injected MIS Core transactional-outbox port in the active domain
transaction; this template owns no outbox table, claim worker, retry state or
DLQ authority. Retry uses Core/evidence idempotency keys and immutable domain
IDs. The migration adapter implements the frozen `TemplateMigrationPort` and
persists backup/transaction bindings plus an fsync-backed external recovery
journal so receipt, restore, and the post-backup operation ledger survive a
process exit after database overwrite; Core issues and is authoritative for
LifecycleReceipt. Memory is
candidate-only with source refs and explicit stale/superseded transitions.
Risk approval is content-addressed rather than ID-only. `PortfolioProposal`
defines a canonical execution payload and `proposal_hash`; `RiskDecision`
binds that hash, proposal ID, workspace/project/run scope, Evaluation, runtime
receipt and runtime output. Restart must read both records from durable storage,
verify the Core proposal Artifact and risk Evaluation, and match governed
recomputation before backtest execution.

`RiskDecision` additionally defines a canonical `risk_decision_hash` over its
complete governed body; its ID is derived from that hash. The hash is carried by
the checkpoint, protocol, backtest computation/Artifact/Evaluation/record,
claims/report Artifact, completion Audit and final receipt. Restart re-declares
the exact proposal Artifact and risk Evaluation through their original fixed
Core idempotency keys. Core must return the originally created IDs, preventing a
locally synchronized replacement Evaluation or Artifact from rebinding approval.
The checkpoint also freezes the complete initially consumed Core authority tuple
and request action hash; resume requires exact equality before governance calls.
