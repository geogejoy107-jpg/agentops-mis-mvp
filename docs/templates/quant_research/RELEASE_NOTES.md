# Quant Research Template 1.0.0 Candidate

Implemented internally: versioned manifest/profile; 17 Quant domain models;
truthful provider abstraction; immutable snapshot/cutoff/lineage/cache; data
quality; research/signal/ranking; portfolio and risk policy; deterministic
cost/slippage backtest; point-in-time/no-lookahead/OOS guards; trades/metrics;
100% evidence-bound claims/report; QuantReceipt; hashed restart checkpoints;
migration/backup/rollback; shared runtime/evidence ports; API/CLI/UI declarations;
security/operations docs and reference E2E.

This is not a production-complete line release. External gates remain:

- approved official BDCI/target stock pool and market data;
- governed official provider receipt and real snapshot;
- real backtest on that exact snapshot plus independent reviewer receipt;
- shared openJiuwen/JiuwenSwarm real team run;
- C0 shared router/AppShell integration, cross-template tests, PR and release gates.

Therefore `QUANT_LINE_COMPLETE=false`, `canonical=false`; the committed fixture
cannot satisfy any real-data claim.
