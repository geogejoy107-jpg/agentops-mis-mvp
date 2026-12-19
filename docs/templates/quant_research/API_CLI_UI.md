# Quant API, CLI and AppShell registration

Current candidate state: **NOT_RELEASED**; `canonical=false`.

C0 owns the typed router, CLI dispatcher and shared AppShell. The Quant
manifest declares these stable domain surfaces under
`/api/v1/templates/quant_research`, `agentops template quant-research`, and
`/solutions/quant_research/*`; a manifest declaration is not evidence that the
shared router, CLI or AppShell mount is enabled.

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

Shared POST mount: `NOT_MOUNTED`. Shared Quant mutation paths remain
fail-closed with HTTP 503 until the reviewed domain-intent, C0 resume authority,
identifier and least-privilege prerequisites are closed.

## CLI commands

`data-import`, `snapshot`, `research`, `portfolio`, `risk-check`, `backtest`,
`resume`, `report`, `receipt`, and `health`. Default output is machine-readable;
`--confirm-run` and Core approval must be required by a future host-composed
shared dispatcher for medium/high actions.

`templates.quant_research.cli:execute_cli` resolves the fixed command grammar
to the same API operations inside the domain package; it does not implement a
parallel execution path or install itself into the shared AgentOps parser.

Shared CLI mount: `NOT_MOUNTED`.

The exact C0 registry/SDK mount test is an internal compatibility gate. It does
not establish the missing shared POST, CLI or AppShell product mounts.

## UI surfaces

Quant Home, Universes, Data Sources, Snapshots, Research Theses, Signals,
Candidates, Portfolio Builder, Risk Limits, Backtest Protocols, Backtest Runs,
Trades, Metrics, Evidence/Claims, Reports, Memory, Runtime Health and Settings.
Each declaration includes loading, empty, ready, degraded, error, recovery and
permission-denied states, deep links and an evidence panel. Numeric values link
to their Artifact; narrative text is never the only source of a number.
