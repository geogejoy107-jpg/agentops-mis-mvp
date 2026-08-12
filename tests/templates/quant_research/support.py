from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any

from templates.quant_research.models import CoreRefs, MarketDataSource, MarketUniverse, RiskLimit
from templates.quant_research.ports import MisEvidencePort
from templates.quant_research.providers import DataRequest, DelimitedFileProvider
from templates.quant_research.repository import QuantRepository
from templates.quant_research.service import QuantResearchRequest


ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "templates/quant_research/fixtures/reference_market_bars.csv"
BASE_COMMIT = "1bce8f9e0312df9a29635a6988b62cd297b1ab14"


class FakeEvidence(MisEvidencePort):
    def __init__(self) -> None:
        self.calls: dict[str, dict[str, Any]] = {}

    def _write(self, prefix: str, **kwargs: Any) -> str:
        key = kwargs["idempotency_key"]
        previous = self.calls.get(key)
        if previous is not None and previous != kwargs:
            raise AssertionError("idempotency key reused with different evidence payload")
        self.calls[key] = dict(kwargs)
        return f"{prefix}_{key.encode().hex()[:24].ljust(24, '0')}"

    def create_artifact(self, **kwargs: Any) -> str:
        return self._write("art", **kwargs)

    def create_evaluation(self, **kwargs: Any) -> str:
        return self._write("eval", **kwargs)

    def create_audit(self, **kwargs: Any) -> str:
        return self._write("aud", **kwargs)


def make_repository() -> QuantRepository:
    return QuantRepository(sqlite3.connect(":memory:"))


def make_provider(path: Path = FIXTURE) -> DelimitedFileProvider:
    return DelimitedFileProvider(
        path,
        provider_id="reference_file",
        dataset_id="reference_market_bars_v1",
        source_mode="reference_fixture",
        license="CC0-1.0",
    )


def make_request(*, workflow_id: str = "qwf_reference", transaction_cost_bps: float = 10.0, slippage_bps: float = 5.0) -> QuantResearchRequest:
    core = CoreRefs(
        workspace_id="local-demo",
        project_id="proj_quant",
        task_id="tsk_tpl_v1_quant_20260810",
        plan_id="plan_10933c0f5db7c407",
        run_id="run_quant_reference",
    )
    universe = MarketUniverse(
        universe_id="qun_reference",
        workspace_id=core.workspace_id,
        project_id=core.project_id,
        name="Reference point-in-time universe",
        symbols=("AAA", "BBB", "CCC"),
        effective_at="2026-01-02T00:00:00Z",
    )
    source = MarketDataSource(
        source_id="qds_reference",
        workspace_id=core.workspace_id,
        provider_id="reference_file",
        dataset_id="reference_market_bars_v1",
        source_mode="reference_fixture",
        license="CC0-1.0",
        refresh_policy="immutable_manual",
    )
    limit = RiskLimit(
        limit_id="qrl_reference",
        workspace_id=core.workspace_id,
        project_id=core.project_id,
        max_position_weight=0.6,
        max_sector_weight=0.8,
        max_turnover=1.0,
        max_drawdown=0.9,
        max_volatility=3.0,
        min_cash_weight=0.0,
        max_risk_budget=0.25,
    )
    return QuantResearchRequest(
        workflow_id=workflow_id,
        core=core,
        code_commit=BASE_COMMIT,
        universe=universe,
        source=source,
        data_request=DataRequest(
            dataset_id=source.dataset_id,
            symbols=universe.symbols,
            start_date="2026-01-02",
            end_date="2026-01-15",
            cutoff="2026-01-16T23:59:59Z",
            trading_calendar=(
                "2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07",
                "2026-01-08", "2026-01-09", "2026-01-12", "2026-01-13",
                "2026-01-14", "2026-01-15",
            ),
        ),
        signal_lookback_sessions=3,
        portfolio_top_n=2,
        cash_weight=0.0,
        risk_budget=0.2,
        risk_limit=limit,
        backtest_start_date="2026-01-02",
        backtest_end_date="2026-01-15",
        out_of_sample_start="2026-01-12",
        rebalance_every=2,
        transaction_cost_bps=transaction_cost_bps,
        slippage_bps=slippage_bps,
        benchmark="equal_weight",
        seed=2026,
    )
