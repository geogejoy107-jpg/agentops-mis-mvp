# Quant Research Template 1.0.0 Candidate

Implemented internally: versioned manifest/profile; 17 Quant domain models;
truthful provider abstraction; immutable snapshot/cutoff/lineage/cache; data
quality; research/signal/ranking; portfolio and risk policy; deterministic
cost/slippage backtest; point-in-time/no-lookahead/OOS guards; trades/metrics;
100% evidence-bound claims/report; QuantReceipt; hashed restart checkpoints;
migration/backup/rollback with restart-safe bindings; injected MIS Core
transactional outbox with no template-owned worker/state; shared runtime/evidence
readback ports; callable API handlers and CLI-to-API dispatch; UI declarations;
security/operations docs and reference E2E.

The final corrective slice closes prior review findings for decision-date
selection, Risk Officer rejection, pinned-key official receipts, project scope,
business/outbox atomicity, lifecycle authorization, restore ledger durability,
complete runtime restart bindings, pre-side-effect budgets, explicit cache/
refresh, and nine-role parameter consumption.

The subsequent strict-review remediation replaces static historical portfolio
replay with a Risk Officer-bound allocation schedule for every decision date.
Each schedule is recomputed and checked from data available before the next
trade, and the backtester executes the exact approved symbols and asymmetric
weights. Immutable repository reads now rehash stored JSON and reconstructed
snapshots rehash their full market-data body. Migration apply/restore/rollback
methods are bound to their exact approved operation and inputs. Restore uses a
hash-bound, fsync-persisted recovery journal outside the overwritten database;
fault injection after database overwrite proves that a restarted adapter
restores both the domain database and its migration ledger without consuming a
second approval.

This is not a production-complete line release. External gates remain:

- approved official BDCI/target stock pool and market data;
- governed official provider receipt and real snapshot;
- real backtest on that exact snapshot plus independent reviewer receipt;
- shared openJiuwen/JiuwenSwarm real team run;
- C0 mounting of the callable router/AppShell registrations, cross-template
  tests, PR and release gates.

Therefore `QUANT_LINE_COMPLETE=false`, `canonical=false`; the committed fixture
cannot satisfy any real-data claim.

The exact shared mounting work is recorded in `CHANGE_REQUEST_C0_MOUNT.md`.
