"""Dependency-free deterministic point-in-time backtest engine."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
import math
import statistics
from collections import defaultdict
from typing import Mapping, Sequence

from .models import (
    BacktestProtocol,
    BacktestRun,
    MarketBar,
    MarketDataSnapshot,
    PerformanceMetric,
    QuantContractError,
    TradeRecord,
    canonical_sha256,
)


@dataclass(frozen=True, slots=True)
class RawTrade:
    session_date: str
    decision_date: str
    symbol: str
    delta_weight: float
    execution_price: float
    transaction_cost: float
    slippage_cost: float
    pre_weight: float
    post_weight: float


@dataclass(frozen=True, slots=True)
class BacktestComputation:
    equity_curve: tuple[tuple[str, float], ...]
    benchmark_curve: tuple[tuple[str, float], ...]
    raw_trades: tuple[RawTrade, ...]
    metrics: Mapping[str, float]
    daily_returns: tuple[float, ...]
    out_of_sample_returns: tuple[float, ...]
    deterministic_hash: str


def _available_before_trade(bar: MarketBar, trade_date: str) -> bool:
    available = datetime.fromisoformat(bar.available_at.replace("Z", "+00:00"))
    if available.tzinfo is None:
        raise QuantContractError("market bar available_at requires timezone")
    trade_open = datetime.combine(date.fromisoformat(trade_date), datetime.min.time(), tzinfo=timezone.utc)
    return available.astimezone(timezone.utc) < trade_open


def _max_drawdown(curve: Sequence[tuple[str, float]]) -> float:
    peak = 1.0
    drawdown = 0.0
    for _, value in curve:
        peak = max(peak, value)
        drawdown = min(drawdown, value / peak - 1.0)
    return drawdown


class DeterministicBacktester:
    def compute(
        self,
        *,
        snapshot: MarketDataSnapshot,
        protocol: BacktestProtocol,
    ) -> BacktestComputation:
        if snapshot.snapshot_id != protocol.snapshot_id or snapshot.cutoff != protocol.cutoff:
            raise QuantContractError("protocol is not bound to the supplied snapshot and cutoff")
        by_date: dict[str, dict[str, MarketBar]] = defaultdict(dict)
        for bar in snapshot.bars:
            if protocol.start_date <= bar.session_date <= protocol.end_date and bar.in_universe:
                by_date[bar.session_date][bar.symbol] = bar
        dates = sorted(by_date)
        if len(dates) <= protocol.lookback_sessions + 2:
            raise QuantContractError("backtest window is shorter than lookback")
        symbols = sorted({bar.symbol for bar in snapshot.bars if bar.in_universe})
        for session in dates:
            if set(by_date[session]) != set(symbols):
                raise QuantContractError("point-in-time panel has missing symbol sessions")
        current_weights = {symbol: 0.0 for symbol in symbols}
        equity = 1.0
        benchmark = 1.0
        equity_curve: list[tuple[str, float]] = []
        benchmark_curve: list[tuple[str, float]] = []
        daily_returns: list[float] = []
        oos_returns: list[float] = []
        trades: list[RawTrade] = []
        total_turnover = 0.0
        total_cost = 0.0
        # Daily-close convention: a signal observed after decision-date close is
        # executed at the next session close. Performance starts only after that
        # execution close, over trade_date -> return_date; the strategy never
        # captures the decision_date -> trade_date return.
        for index in range(protocol.lookback_sessions + 1, len(dates) - 1):
            trade_date = dates[index]
            return_date = dates[index + 1]
            decision_date = dates[index - 1]
            if index == protocol.lookback_sessions + 1 or (index - protocol.lookback_sessions - 1) % protocol.rebalance_every == 0:
                scores: list[tuple[float, str]] = []
                for symbol in symbols:
                    decision_bar = by_date[decision_date][symbol]
                    lookback_bar = by_date[dates[index - 1 - protocol.lookback_sessions]][symbol]
                    if not _available_before_trade(decision_bar, trade_date) or not _available_before_trade(lookback_bar, trade_date):
                        raise QuantContractError("future leakage: signal input was unavailable before trade")
                    score = decision_bar.adjusted_close / lookback_bar.adjusted_close - 1.0
                    scores.append((score, symbol))
                selected = [symbol for _, symbol in sorted(scores, key=lambda item: (-item[0], item[1]))[: protocol.top_n]]
                target = {symbol: (1.0 / protocol.top_n if symbol in selected else 0.0) for symbol in symbols}
                turnover = 0.5 * sum(abs(target[symbol] - current_weights[symbol]) for symbol in symbols)
                total_turnover += turnover
                cost_rate = (protocol.transaction_cost_bps + protocol.slippage_bps) / 10000.0
                rebalance_cost = turnover * cost_rate
                total_cost += rebalance_cost
                for symbol in symbols:
                    delta = target[symbol] - current_weights[symbol]
                    if abs(delta) <= 1e-15:
                        continue
                    price = by_date[trade_date][symbol].adjusted_close
                    trades.append(
                        RawTrade(
                            session_date=trade_date,
                            decision_date=decision_date,
                            symbol=symbol,
                            delta_weight=delta,
                            execution_price=price,
                            transaction_cost=abs(delta) * protocol.transaction_cost_bps / 10000.0,
                            slippage_cost=abs(delta) * protocol.slippage_bps / 10000.0,
                            pre_weight=current_weights[symbol],
                            post_weight=target[symbol],
                        )
                    )
                current_weights = target
            else:
                rebalance_cost = 0.0
            asset_returns = {
                symbol: by_date[return_date][symbol].adjusted_close / by_date[trade_date][symbol].adjusted_close - 1.0
                for symbol in symbols
            }
            gross_return = sum(current_weights[symbol] * asset_returns[symbol] for symbol in symbols)
            net_return = gross_return - rebalance_cost
            benchmark_return = sum(asset_returns.values()) / len(asset_returns)
            equity *= 1.0 + net_return
            benchmark *= 1.0 + benchmark_return
            equity_curve.append((return_date, equity))
            benchmark_curve.append((return_date, benchmark))
            daily_returns.append(net_return)
            if return_date >= protocol.out_of_sample_start:
                oos_returns.append(net_return)
            denominator = 1.0 + gross_return
            if denominator <= 0:
                raise QuantContractError("portfolio lost all capital during backtest")
            current_weights = {
                symbol: current_weights[symbol] * (1.0 + asset_returns[symbol]) / denominator
                for symbol in symbols
            }
        if not daily_returns or not oos_returns:
            raise QuantContractError("backtest requires non-empty full and out-of-sample windows")
        volatility = statistics.pstdev(daily_returns) * math.sqrt(protocol.annualization)
        mean_return = statistics.fmean(daily_returns) * protocol.annualization
        metrics = {
            "cumulative_return": equity - 1.0,
            "benchmark_cumulative_return": benchmark - 1.0,
            "annualized_volatility": volatility,
            "annualized_sharpe": mean_return / volatility if volatility > 0 else 0.0,
            "max_drawdown": _max_drawdown(equity_curve),
            "turnover": total_turnover,
            "transaction_and_slippage_cost": total_cost,
            "trade_count": float(len(trades)),
            "out_of_sample_return": math.prod(1.0 + value for value in oos_returns) - 1.0,
        }
        payload = {
            "schema_version": "quant-backtest-computation/v1",
            "snapshot_hash": snapshot.content_hash,
            "protocol_hash": protocol.protocol_hash,
            "equity_curve": equity_curve,
            "benchmark_curve": benchmark_curve,
            "trades": trades,
            "metrics": metrics,
        }
        return BacktestComputation(
            equity_curve=tuple(equity_curve),
            benchmark_curve=tuple(benchmark_curve),
            raw_trades=tuple(trades),
            metrics=metrics,
            daily_returns=tuple(daily_returns),
            out_of_sample_returns=tuple(oos_returns),
            deterministic_hash=canonical_sha256(payload),
        )

    def materialize(
        self,
        *,
        computation: BacktestComputation,
        protocol: BacktestProtocol,
        workspace_id: str,
        project_id: str,
        run_id: str,
        code_commit: str,
        source_mode: str,
        risk_evaluation_id: str,
        artifact_id: str,
    ) -> BacktestRun:
        backtest_run_id = f"qbt_{canonical_sha256((run_id, protocol.protocol_hash, computation.deterministic_hash))[:24]}"
        trades = tuple(
            TradeRecord(
                trade_id=f"qtr_{canonical_sha256((backtest_run_id, index, raw.symbol, raw.session_date))[:24]}",
                workspace_id=workspace_id,
                project_id=project_id,
                backtest_run_id=backtest_run_id,
                session_date=raw.session_date,
                decision_date=raw.decision_date,
                symbol=raw.symbol,
                side="buy" if raw.delta_weight > 0 else "sell",
                quantity_weight=abs(raw.delta_weight),
                execution_price=raw.execution_price,
                transaction_cost=raw.transaction_cost,
                slippage_cost=raw.slippage_cost,
                pre_weight=raw.pre_weight,
                post_weight=raw.post_weight,
            )
            for index, raw in enumerate(computation.raw_trades)
        )
        metrics = tuple(
            PerformanceMetric(
                metric_id=f"qme_{canonical_sha256((backtest_run_id, name))[:24]}",
                workspace_id=workspace_id,
                project_id=project_id,
                backtest_run_id=backtest_run_id,
                name=name,
                value=value,
                unit="count" if name == "trade_count" else "ratio",
                window="out_of_sample" if name == "out_of_sample_return" else "full",
                artifact_id=artifact_id,
            )
            for name, value in sorted(computation.metrics.items())
        )
        receipt_hash = canonical_sha256({
            "backtest_run_id": backtest_run_id,
            "snapshot_id": protocol.snapshot_id,
            "protocol_hash": protocol.protocol_hash,
            "computation_hash": computation.deterministic_hash,
            "artifact_id": artifact_id,
        })
        return BacktestRun(
            backtest_run_id=backtest_run_id,
            workspace_id=workspace_id,
            project_id=project_id,
            run_id=run_id,
            snapshot_id=protocol.snapshot_id,
            cutoff=protocol.cutoff,
            code_commit=code_commit,
            protocol_hash=protocol.protocol_hash,
            status="completed",
            source_mode=source_mode,
            risk_evaluation_id=risk_evaluation_id,
            equity_curve=computation.equity_curve,
            benchmark_curve=computation.benchmark_curve,
            trades=trades,
            metrics=metrics,
            receipt_hash=receipt_hash,
        )


def check_risk_limits(backtest: BacktestRun, max_drawdown: float, max_volatility: float) -> tuple[str, ...]:
    values = {metric.name: metric.value for metric in backtest.metrics}
    violations: list[str] = []
    if values["max_drawdown"] < -abs(max_drawdown):
        violations.append("realized_max_drawdown")
    if values["annualized_volatility"] > max_volatility:
        violations.append("realized_annualized_volatility")
    return tuple(violations)
