"""Deterministic signal, portfolio and pre-backtest risk policy."""

from __future__ import annotations

from dataclasses import dataclass, replace
from collections import defaultdict
from datetime import date, datetime, timezone
import hashlib
from typing import Mapping, Sequence

from .models import (
    CandidateAsset,
    MarketDataSnapshot,
    PortfolioProposal,
    Position,
    QuantContractError,
    RiskDecision,
    RiskLimit,
    SignalDefinition,
    canonical_sha256,
)


def rank_candidates(
    *,
    snapshot: MarketDataSnapshot,
    signal: SignalDefinition,
    workspace_id: str,
    project_id: str,
    evidence_artifact_id: str,
) -> tuple[CandidateAsset, ...]:
    by_symbol: dict[str, list] = defaultdict(list)
    for bar in snapshot.bars:
        by_symbol[bar.symbol].append(bar)
    scored: list[tuple[str, float]] = []
    for symbol, bars in by_symbol.items():
        ordered = sorted(bars, key=lambda item: item.session_date)
        if len(ordered) <= signal.lookback_sessions:
            raise QuantContractError(f"insufficient lookback for {symbol}")
        last = ordered[-1].adjusted_close
        previous = ordered[-1 - signal.lookback_sessions].adjusted_close
        score = last / previous - 1.0
        scored.append((symbol, score))
    reverse = signal.direction == "higher_is_better"
    ordered_scores = sorted(scored, key=lambda item: (item[1], item[0]), reverse=reverse)
    return tuple(
        CandidateAsset(
            candidate_id=f"qca_{canonical_sha256((snapshot.snapshot_id, signal.signal_id, symbol))[:24]}",
            workspace_id=workspace_id,
            project_id=project_id,
            symbol=symbol,
            score=score,
            rank=index,
            signal_id=signal.signal_id,
            snapshot_id=snapshot.snapshot_id,
            cutoff=snapshot.cutoff,
            evidence_artifact_id=evidence_artifact_id,
        )
        for index, (symbol, score) in enumerate(ordered_scores, start=1)
    )


def construct_portfolio(
    *,
    proposal_id: str,
    workspace_id: str,
    project_id: str,
    run_id: str,
    candidates: Sequence[CandidateAsset],
    snapshot: MarketDataSnapshot,
    top_n: int,
    cash_weight: float,
    risk_budget: float,
    runtime_output_hash: str | None = None,
    prior_weights: Mapping[str, float] | None = None,
    decision_weights: Mapping[str, Mapping[str, float]] | None = None,
) -> PortfolioProposal:
    if top_n <= 0 or len(candidates) < top_n:
        raise QuantContractError("top_n exceeds candidate count")
    if not 0 <= cash_weight < 1:
        raise QuantContractError("cash_weight must be in [0,1)")
    sectors = {bar.symbol: bar.sector for bar in snapshot.bars}
    selected = tuple(sorted(candidates, key=lambda item: item.rank)[:top_n])
    weight = (1.0 - cash_weight) / top_n
    positions = tuple(
        Position(
            position_id=f"qpo_{canonical_sha256((proposal_id, item.symbol))[:24]}",
            workspace_id=workspace_id,
            project_id=project_id,
            symbol=item.symbol,
            target_weight=weight,
            sector=sectors[item.symbol],
            score=item.score,
        )
        for item in selected
    )
    previous = dict(prior_weights or {})
    symbols = set(previous) | {item.symbol for item in positions}
    expected_turnover = 0.5 * sum(
        abs(next((item.target_weight for item in positions if item.symbol == symbol), 0.0) - previous.get(symbol, 0.0))
        for symbol in symbols
    )
    policy = {
        "schema_version": "quant-portfolio-policy/v1",
        "method": "equal_weight_top_n",
        "top_n": top_n,
        "cash_weight": cash_weight,
        "risk_budget": risk_budget,
        "decision_weights": decision_weights or {},
        "portfolio_constructor_output_hash": runtime_output_hash,
    }
    return PortfolioProposal(
        proposal_id=proposal_id,
        workspace_id=workspace_id,
        project_id=project_id,
        run_id=run_id,
        snapshot_id=snapshot.snapshot_id,
        snapshot_hash=snapshot.content_hash,
        cutoff=snapshot.cutoff,
        positions=positions,
        cash_weight=cash_weight,
        expected_turnover=expected_turnover,
        risk_budget=risk_budget,
        policy_hash=canonical_sha256(policy),
        decision_weights={
            key: dict(value) for key, value in (decision_weights or {}).items()
        },
    )


def build_point_in_time_decision_weights(
    *, snapshot: MarketDataSnapshot, start_date: str, end_date: str,
    lookback_sessions: int, rebalance_every: int, top_n: int,
    cash_weight: float, seed: int,
) -> Mapping[str, Mapping[str, float]]:
    """Build the exact per-decision allocation using only pre-trade inputs."""

    by_date: dict[str, dict[str, object]] = defaultdict(dict)
    for bar in snapshot.bars:
        if start_date <= bar.session_date <= end_date and bar.in_universe:
            by_date[bar.session_date][bar.symbol] = bar
    dates = sorted(by_date)
    schedule: dict[str, Mapping[str, float]] = {}
    for index in range(lookback_sessions + 1, len(dates) - 1):
        if index != lookback_sessions + 1 and (
            index - lookback_sessions - 1
        ) % rebalance_every:
            continue
        trade_date = dates[index]
        decision_date = dates[index - 1]
        lookback_date = dates[index - 1 - lookback_sessions]
        scored: list[tuple[float, str, str]] = []
        eligible = sorted(
            set(by_date[decision_date])
            & set(by_date[lookback_date])
            & set(by_date[trade_date])
        )
        trade_open = datetime.combine(
            date.fromisoformat(trade_date), datetime.min.time(), tzinfo=timezone.utc
        )
        for symbol in eligible:
            decision_bar = by_date[decision_date][symbol]
            lookback_bar = by_date[lookback_date][symbol]
            available = tuple(
                datetime.fromisoformat(bar.available_at.replace("Z", "+00:00"))
                for bar in (decision_bar, lookback_bar)
            )
            if any(value.tzinfo is None or value.astimezone(timezone.utc) >= trade_open for value in available):
                raise QuantContractError("future leakage: signal input was unavailable before trade")
            score = decision_bar.adjusted_close / lookback_bar.adjusted_close - 1.0
            tie_break = hashlib.sha256(
                f"{seed}:{decision_date}:{symbol}".encode("utf-8")
            ).hexdigest()
            scored.append((score, tie_break, symbol))
        selected = tuple(
            item[2] for item in sorted(scored, reverse=True)[:top_n]
        )
        if len(selected) != top_n:
            raise QuantContractError("decision date has insufficient eligible assets")
        weight = (1.0 - cash_weight) / top_n
        schedule[decision_date] = {symbol: weight for symbol in selected}
    if not schedule:
        raise QuantContractError("portfolio requires a non-empty decision schedule")
    return schedule


@dataclass(frozen=True, slots=True)
class RiskAssessment:
    passed: bool
    violations: tuple[str, ...]
    stress_losses: Mapping[str, float]
    policy_hash: str


def assess_portfolio_risk(
    proposal: PortfolioProposal,
    limit: RiskLimit,
    snapshot: MarketDataSnapshot | None = None,
) -> RiskAssessment:
    violations: list[str] = []
    for position in proposal.positions:
        if position.target_weight > limit.max_position_weight + 1e-12:
            violations.append(f"max_position_weight:{position.symbol}")
    sectors: dict[str, float] = defaultdict(float)
    for position in proposal.positions:
        sectors[position.sector] += position.target_weight
    for sector, weight in sorted(sectors.items()):
        if weight > limit.max_sector_weight + 1e-12:
            violations.append(f"max_sector_weight:{sector}")
    if proposal.expected_turnover > limit.max_turnover + 1e-12:
        violations.append("max_turnover")
    if proposal.cash_weight + 1e-12 < limit.min_cash_weight:
        violations.append("min_cash_weight")
    if proposal.risk_budget > limit.max_risk_budget + 1e-12:
        violations.append("max_risk_budget")
    previous: Mapping[str, float] = {}
    for decision_date, weights in sorted(proposal.decision_weights.items()):
        if any(weight > limit.max_position_weight + 1e-12 for weight in weights.values()):
            violations.append(f"decision_max_position_weight:{decision_date}")
        decision_sectors: dict[str, float] = defaultdict(float)
        sector_by_symbol = (
            {
                bar.symbol: bar.sector for bar in snapshot.bars
                if bar.session_date == decision_date and bar.in_universe
            }
            if snapshot is not None else
            {position.symbol: position.sector for position in proposal.positions}
        )
        for symbol, weight in weights.items():
            if symbol not in sector_by_symbol:
                violations.append(f"decision_missing_sector:{decision_date}:{symbol}")
                continue
            decision_sectors[sector_by_symbol[symbol]] += weight
        if any(value > limit.max_sector_weight + 1e-12 for value in decision_sectors.values()):
            violations.append(f"decision_max_sector_weight:{decision_date}")
        symbols = set(previous) | set(weights)
        turnover = 0.5 * sum(
            abs(weights.get(symbol, 0.0) - previous.get(symbol, 0.0))
            for symbol in symbols
        )
        if turnover > limit.max_turnover + 1e-12:
            violations.append(f"decision_max_turnover:{decision_date}")
        previous = weights
    stress_losses = {
        "market_down_10pct": -0.10 * (1.0 - proposal.cash_weight),
        "largest_position_down_30pct": -0.30 * max(
            (item.target_weight for item in proposal.positions), default=0.0
        ),
        "largest_sector_down_20pct": -0.20 * max(sectors.values(), default=0.0),
    }
    policy_hash = canonical_sha256({
        "proposal_policy_hash": proposal.policy_hash,
        "limit": limit,
        "stress_losses": stress_losses,
    })
    return RiskAssessment(
        passed=not violations,
        violations=tuple(violations),
        stress_losses=stress_losses,
        policy_hash=policy_hash,
    )


def materialize_risk_decision(
    *,
    proposal: PortfolioProposal,
    assessment: RiskAssessment,
    evaluation_id: str,
    risk_officer_agent_id: str,
    runtime_receipt_id: str,
    runtime_output_hash: str,
) -> RiskDecision:
    decision = RiskDecision(
        decision_id="qrd_pending_hash_derivation",
        workspace_id=proposal.workspace_id,
        project_id=proposal.project_id,
        run_id=proposal.run_id,
        proposal_id=proposal.proposal_id,
        proposal_hash=proposal.proposal_hash,
        passed=assessment.passed,
        violations=assessment.violations,
        stress_losses=assessment.stress_losses,
        evaluation_id=evaluation_id,
        risk_officer_agent_id=risk_officer_agent_id,
        runtime_receipt_id=runtime_receipt_id,
        runtime_output_hash=runtime_output_hash,
        policy_hash=assessment.policy_hash,
    )
    return replace(decision, decision_id=decision.deterministic_id)
