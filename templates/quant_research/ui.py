"""Declarative UI surfaces consumed by the shared AppShell."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


REQUIRED_STATES = (
    "loading",
    "empty",
    "ready",
    "degraded",
    "error",
    "recovery",
    "permission_denied",
)


@dataclass(frozen=True, slots=True)
class QuantSurface:
    surface_id: str
    title: str
    route: str
    permission: str
    object_type: str
    actions: tuple[str, ...]
    states: tuple[str, ...] = REQUIRED_STATES
    deep_link: bool = True
    evidence_panel: bool = True


_SURFACE_DEFS = (
    ("home", "Quant Home", "QuantReceipt", ("resume_workflow",)),
    ("universes", "Universes", "MarketUniverse", ("create", "detail")),
    ("data_sources", "Data Sources", "MarketDataSource", ("configure", "health")),
    ("snapshots", "Snapshots", "MarketDataSnapshot", ("import", "validate", "detail")),
    ("research_theses", "Research Theses", "ResearchThesis", ("create", "review")),
    ("signals", "Signals", "SignalDefinition", ("create", "evaluate")),
    ("candidates", "Candidates", "CandidateAsset", ("rank", "detail")),
    ("portfolio_builder", "Portfolio Builder", "PortfolioProposal", ("construct", "submit_risk_review")),
    ("risk_limits", "Risk Limits", "RiskLimit", ("configure", "evaluate")),
    ("backtest_protocols", "Backtest Protocols", "BacktestProtocol", ("create", "compare")),
    ("backtest_runs", "Backtest Runs", "BacktestRun", ("run", "resume", "rerun")),
    ("trades", "Trades", "TradeRecord", ("detail",)),
    ("metrics", "Metrics", "PerformanceMetric", ("compare", "open_artifact")),
    ("evidence_claims", "Evidence / Claims", "InvestmentClaim", ("review", "open_artifact")),
    ("reports", "Reports", "QuantReport", ("generate", "export")),
    ("memory", "Memory", "mis_core.memory_review", ("propose_candidate", "review_status")),
    ("runtime_health", "Runtime Health", "openjiuwen-runtime/v1", ("refresh", "reconcile")),
    ("settings", "Settings", "QuantSettings", ("configure",)),
)


QUANT_SURFACES = tuple(
    QuantSurface(
        surface_id=f"quant_research.ui.{slug}",
        title=title,
        route=f"/solutions/quant_research/{slug}",
        permission="quant_research.permission.read",
        object_type=object_type,
        actions=actions,
    )
    for slug, title, object_type, actions in _SURFACE_DEFS
)


def surface_payloads() -> tuple[Mapping[str, object], ...]:
    return tuple(
        {
            "id": surface.surface_id,
            "title": surface.title,
            "route": surface.route,
            "permission": surface.permission,
            "object_type": surface.object_type,
            "actions": list(surface.actions),
            "states": list(surface.states),
            "deep_link": surface.deep_link,
            "evidence_panel": surface.evidence_panel,
        }
        for surface in QUANT_SURFACES
    )
