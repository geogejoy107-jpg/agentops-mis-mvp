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
    SignalDefinition,
    TradeRecord,
)
from .service import QuantResearchRequest, QuantResearchService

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
    "SignalDefinition",
    "TradeRecord",
]
