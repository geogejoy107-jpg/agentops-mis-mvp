# Quant Research Template v1 architecture

Status: Candidate, `canonical=false`

MIS task: `tsk_tpl_v1_quant_20260810`

Contract base: `1bce8f9e0312df9a29635a6988b62cd297b1ab14`

## Authority boundary

The template owns only MarketUniverse, MarketDataSource, MarketDataSnapshot,
DataCutoff, ResearchThesis, SignalDefinition, CandidateAsset,
PortfolioProposal, Position, RiskLimit, BacktestProtocol, BacktestRun,
TradeRecord, PerformanceMetric, InvestmentClaim, QuantReport and QuantReceipt.

Workspace, Project, Agent, Task, Plan, Run, PreparedAction, Approval, Artifact,
Evaluation, Memory Review, Audit and Permission remain MIS Core objects. Domain
records carry opaque Core IDs; `MisEvidencePort` writes evidence through C0.

```text
approved provider / immutable import
  -> schema + point-in-time + corporate-action validation
  -> content-addressed snapshot + cutoff + lineage
  -> thesis + signal + candidate ranking
  -> portfolio proposal
  -> Risk Officer evaluation (mandatory)
  -> immutable protocol + deterministic backtest + OOS
  -> metric artifacts + claim gate + report
  -> QuantReceipt linked to Core Run/Artifact/Evaluation/Audit
```

The nine-agent team uses only the shared `OpenJiuwenRuntimePort`. Missing or
degraded runtime fails closed. A Backtest Reviewer cannot run before Risk
Officer completion. This package never creates a second runtime, approval,
memory or audit ledger.

## Data and backtest invariants

- Provider mode is `official`, `customer_import`, or `reference_fixture`.
- `official` requires a governed integration receipt; HTTPS hosts are allowlisted.
- Requests have a row cap; duplicate/missing/future rows fail closed.
- Snapshot content, request, response, lineage and quality report are hashed.
- Cache keys are content hashes and immutable; no silent refresh is allowed.
- The signal at decision `t-1` uses only rows available before trade date `t`.
- Universe membership is point-in-time, not reconstructed from survivors.
- Protocol includes snapshot/cutoff, costs, slippage, calendar cadence,
  benchmark, seed and out-of-sample start; its canonical hash is immutable.
- Every reported metric binds to an Artifact and an Evaluation.
- Fixture results always set real-data and real-backtest gates to false.

## Recovery and migration

The domain schema stores canonical JSON plus hash in workspace-scoped rows.
Workflow checkpoints are versioned and hash-verified. Retry uses Core/evidence
idempotency keys and immutable domain IDs. The initial migration has preview,
checksum, SQLite backup/readback and empty-install rollback; non-empty history
must be archived or restored, never silently deleted.
