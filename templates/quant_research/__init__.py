"""Quant Research Template v1.0 domain package.

The package owns Quant domain records only.  MIS Core remains authoritative for
identity, task, plan, run, approval, artifact, evaluation, memory and audit.
"""

from .models import (
    BacktestProtocol,
    BacktestRun,
    CandidateAsset,
    DataCutoff,
    InvestmentClaim,
    MarketDataSnapshot,
    MarketDataSource,
    MarketUniverse,
    PerformanceMetric,
    PortfolioProposal,
    Position,
    QuantReceipt,
    QuantReport,
    ResearchThesis,
    RiskLimit,
    RiskDecision,
    SignalDefinition,
    TradeRecord,
)
from .service import QuantResearchRequest, QuantResearchService
from .integration import mount_quant_template, mount_quant_template_exact
from .composition import (
    build_quant_production_migration_adapter,
    build_quant_production_service,
    register_quant_production_api_routes,
)

__all__ = [
    "BacktestProtocol",
    "BacktestRun",
    "CandidateAsset",
    "DataCutoff",
    "InvestmentClaim",
    "MarketDataSnapshot",
    "MarketDataSource",
    "MarketUniverse",
    "PerformanceMetric",
    "PortfolioProposal",
    "Position",
    "QuantReceipt",
    "QuantReport",
    "QuantResearchRequest",
    "QuantResearchService",
    "ResearchThesis",
    "RiskLimit",
    "RiskDecision",
    "SignalDefinition",
    "TradeRecord",
    "mount_quant_template",
    "mount_quant_template_exact",
    "build_quant_production_service",
    "build_quant_production_migration_adapter",
    "register_quant_production_api_routes",
]
