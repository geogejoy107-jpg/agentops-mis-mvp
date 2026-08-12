"""Deterministic signal, portfolio and pre-backtest risk policy."""

from __future__ import annotations

from dataclasses import dataclass
from collections import defaultdict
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
        "portfolio_constructor_output_hash": runtime_output_hash,
    }
    return PortfolioProposal(
        proposal_id=proposal_id,
        workspace_id=workspace_id,
        project_id=project_id,
        run_id=run_id,
        snapshot_id=snapshot.snapshot_id,
        cutoff=snapshot.cutoff,
        positions=positions,
        cash_weight=cash_weight,
        expected_turnover=expected_turnover,
        risk_budget=risk_budget,
        policy_hash=canonical_sha256(policy),
    )


@dataclass(frozen=True, slots=True)
class RiskAssessment:
    passed: bool
    violations: tuple[str, ...]
    stress_losses: Mapping[str, float]
    policy_hash: str


def assess_portfolio_risk(
    proposal: PortfolioProposal,
    limit: RiskLimit,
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
    return RiskDecision(
        decision_id=f"qrd_{canonical_sha256((proposal.proposal_id, assessment.policy_hash))[:24]}",
        passed=assessment.passed,
        violations=assessment.violations,
        stress_losses=assessment.stress_losses,
        evaluation_id=evaluation_id,
        risk_officer_agent_id=risk_officer_agent_id,
        runtime_receipt_id=runtime_receipt_id,
        runtime_output_hash=runtime_output_hash,
        policy_hash=assessment.policy_hash,
    )
