# Quant API, CLI and AppShell registration

C0 owns the typed router, CLI dispatcher and shared AppShell. The Quant
manifest registers these stable surfaces under
`/api/v1/templates/quant_research`, `agentops template quant-research`, and
`/solutions/quant_research/*`.

## API resources

`universes`, `sources`, `snapshots`, `theses`, `signals`, `candidates`,
`portfolios`, `risk`, `protocols`, `backtests`, `trades`, `metrics`, `claims`,
`reports`, `receipts`, and `health`.

Responses must be typed by `template-platform-api/v1`, workspace-scoped, use
stable Template error codes, and return machine-readable Core evidence refs.
Create/execute/import actions require the manifest permission and Approval
policy. No route exposes or accepts a broker-order action.

`templates.quant_research.api:register_api_routes` returns concrete callable
handlers. Reads query the workspace-scoped domain repository. Mutations create
Core PreparedActions and require exact readback; the approved action is later
consumed once by `QuantResearchService`.

## CLI commands

`data-import`, `snapshot`, `research`, `portfolio`, `risk-check`, `backtest`,
`resume`, `report`, `receipt`, and `health`. Default output is machine-readable;
`--confirm-run` and Core approval are required by the shared dispatcher for
medium/high actions.

`templates.quant_research.cli:execute_cli` resolves the fixed command grammar
to the same API operations; it does not implement a parallel execution path.

## UI surfaces

Quant Home, Universes, Data Sources, Snapshots, Research Theses, Signals,
Candidates, Portfolio Builder, Risk Limits, Backtest Protocols, Backtest Runs,
Trades, Metrics, Evidence/Claims, Reports, Memory, Runtime Health and Settings.
Each declaration includes loading, empty, ready, degraded, error, recovery and
permission-denied states, deep links and an evidence panel. Numeric values link
to their Artifact; narrative text is never the only source of a number.
