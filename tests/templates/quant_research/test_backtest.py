from __future__ import annotations

from dataclasses import replace
import unittest

from templates.quant_research.backtest import DeterministicBacktester
from templates.quant_research.models import BacktestProtocol, QuantContractError, SignalDefinition, canonical_sha256
from templates.quant_research.portfolio import (
    build_point_in_time_decision_weights, construct_portfolio, rank_candidates,
)
from templates.quant_research.providers import SnapshotBuilder

from tests.templates.quant_research.support import make_provider, make_request


def snapshot_and_protocol(*, cost: float = 10.0, slippage: float = 5.0):
    request = make_request(transaction_cost_bps=cost, slippage_bps=slippage)
    snapshot, _ = SnapshotBuilder().build(
        provider=make_provider(), request=request.data_request,
        source=request.source, universe=request.universe, artifact_id="art_snapshot",
    )
    protocol = BacktestProtocol(
        protocol_id="qbp_test", workspace_id=request.core.workspace_id,
        project_id=request.core.project_id, version="1.0.0",
        snapshot_id=snapshot.snapshot_id, cutoff=snapshot.cutoff,
        start_date=request.backtest_start_date, end_date=request.backtest_end_date,
        lookback_sessions=request.signal_lookback_sessions,
        rebalance_every=request.rebalance_every, top_n=request.portfolio_top_n,
        benchmark=request.benchmark, transaction_cost_bps=cost,
        slippage_bps=slippage, annualization=252, seed=2026,
        out_of_sample_start=request.out_of_sample_start,
    )
    signal = SignalDefinition(
        signal_id="qsg_test", workspace_id=request.core.workspace_id,
        project_id=request.core.project_id, name="momentum", formula="v1",
        lookback_sessions=request.signal_lookback_sessions, direction="higher_is_better",
        protocol_hash=canonical_sha256({"signal": "test"}),
    )
    candidates = rank_candidates(
        snapshot=snapshot, signal=signal, workspace_id=request.core.workspace_id,
        project_id=request.core.project_id, evidence_artifact_id="art_snapshot",
    )
    schedule = build_point_in_time_decision_weights(
        snapshot=snapshot, start_date=protocol.start_date,
        end_date=protocol.end_date, lookback_sessions=protocol.lookback_sessions,
        rebalance_every=protocol.rebalance_every, top_n=protocol.top_n,
        cash_weight=request.cash_weight, seed=protocol.seed,
    )
    proposal = construct_portfolio(
        proposal_id="qpp_test", workspace_id=request.core.workspace_id,
        project_id=request.core.project_id, run_id=request.core.run_id,
        candidates=candidates, snapshot=snapshot, top_n=request.portfolio_top_n,
        cash_weight=request.cash_weight, risk_budget=request.risk_budget,
        decision_weights=schedule,
    )
    risk_evaluation_id = "eval_risk_test"
    proposal = replace(proposal, risk_evaluation_id=risk_evaluation_id)
    return snapshot, protocol, proposal, request.risk_limit, risk_evaluation_id


def compute(engine, values):
    snapshot, protocol, proposal, risk_limit, risk_evaluation_id = values
    return engine.compute(
        snapshot=snapshot, protocol=protocol, approved_proposal=proposal,
        risk_limit=risk_limit, risk_evaluation_id=risk_evaluation_id,
    )


def replace_snapshot_bars(snapshot, bars):
    content_hash = canonical_sha256({
        "schema_version": "quant-market-snapshot/v1",
        "dataset_id": snapshot.dataset_id,
        "cutoff": snapshot.cutoff,
        "source_version": snapshot.source_version,
        "bars": bars,
        "runtime_output_hashes": dict(snapshot.runtime_output_hashes),
    })
    return replace(snapshot, bars=tuple(bars), content_hash=content_hash)


class BacktestTests(unittest.TestCase):
    def test_deterministic_rerun_and_oos(self) -> None:
        values = snapshot_and_protocol()
        first = compute(DeterministicBacktester(), values)
        second = compute(DeterministicBacktester(), values)
        self.assertEqual(first, second)
        self.assertTrue(first.out_of_sample_returns)
        self.assertEqual(first.deterministic_hash, second.deterministic_hash)
        self.assertLess(first.raw_trades[0].session_date, first.equity_curve[0][0])

    def test_cost_and_slippage_reduce_return(self) -> None:
        costly_values = snapshot_and_protocol(cost=10.0, slippage=5.0)
        free_values = snapshot_and_protocol(cost=0.0, slippage=0.0)
        engine = DeterministicBacktester()
        costly = compute(engine, costly_values)
        free = compute(engine, free_values)
        self.assertLess(costly.metrics["cumulative_return"], free.metrics["cumulative_return"])
        self.assertGreater(costly.metrics["transaction_and_slippage_cost"], 0.0)

    def test_future_signal_availability_fails_no_lookahead(self) -> None:
        snapshot, protocol, proposal, risk_limit, risk_evaluation_id = snapshot_and_protocol()
        future_bar = replace(snapshot.bars[0], available_at="2026-01-15T23:59:59Z")
        poisoned = replace_snapshot_bars(snapshot, (future_bar, *snapshot.bars[1:]))
        with self.assertRaisesRegex(QuantContractError, "future leakage"):
            DeterministicBacktester().compute(
                snapshot=poisoned, protocol=protocol, approved_proposal=proposal,
                risk_limit=risk_limit, risk_evaluation_id=risk_evaluation_id,
            )

    def test_protocol_is_immutable_and_snapshot_bound(self) -> None:
        snapshot, protocol, proposal, risk_limit, risk_evaluation_id = snapshot_and_protocol()
        changed = replace(protocol, snapshot_id="qsn_other")
        self.assertNotEqual(protocol.protocol_hash, changed.protocol_hash)
        with self.assertRaisesRegex(QuantContractError, "bound"):
            DeterministicBacktester().compute(
                snapshot=snapshot, protocol=changed, approved_proposal=proposal,
                risk_limit=risk_limit, risk_evaluation_id=risk_evaluation_id,
            )

    def test_window_sensitivity_changes_protocol_and_result(self) -> None:
        snapshot, protocol, proposal, risk_limit, risk_evaluation_id = snapshot_and_protocol()
        changed = replace(protocol, lookback_sessions=2)
        changed_schedule = build_point_in_time_decision_weights(
            snapshot=snapshot, start_date=changed.start_date,
            end_date=changed.end_date, lookback_sessions=changed.lookback_sessions,
            rebalance_every=changed.rebalance_every, top_n=changed.top_n,
            cash_weight=proposal.cash_weight, seed=changed.seed,
        )
        first = DeterministicBacktester().compute(
            snapshot=snapshot, protocol=protocol, approved_proposal=proposal,
            risk_limit=risk_limit, risk_evaluation_id=risk_evaluation_id,
        )
        second = DeterministicBacktester().compute(
            snapshot=snapshot, protocol=changed,
            approved_proposal=replace(proposal, decision_weights=changed_schedule),
            risk_limit=risk_limit, risk_evaluation_id=risk_evaluation_id,
        )
        self.assertNotEqual(first.deterministic_hash, second.deterministic_hash)

        changed_seed = replace(protocol, seed=protocol.seed + 1)
        seeded = DeterministicBacktester().compute(
            snapshot=snapshot, protocol=changed_seed, approved_proposal=proposal,
            risk_limit=risk_limit, risk_evaluation_id=risk_evaluation_id,
        )
        self.assertNotEqual(first.deterministic_hash, seeded.deterministic_hash)

    def test_backtest_consumes_exact_approved_weights_and_cost_ledger_reconciles(self) -> None:
        snapshot, protocol, proposal, risk_limit, risk_evaluation_id = snapshot_and_protocol()
        first, second = proposal.positions
        asymmetric_schedule = {
            decision_date: {
                symbol: weight for symbol, weight in zip(
                    sorted(weights), (0.1, 0.4), strict=True
                )
            }
            for decision_date, weights in proposal.decision_weights.items()
        }
        approved = replace(
            proposal,
            positions=(replace(first, target_weight=0.1), replace(second, target_weight=0.4)),
            cash_weight=0.5,
            expected_turnover=0.5,
            decision_weights=asymmetric_schedule,
        )
        result = DeterministicBacktester().compute(
            snapshot=snapshot, protocol=protocol, approved_proposal=approved,
            risk_limit=risk_limit, risk_evaluation_id=risk_evaluation_id,
        )
        opening = [trade for trade in result.raw_trades if trade.session_date == result.raw_trades[0].session_date]
        first_decision = sorted(asymmetric_schedule)[0]
        self.assertEqual(
            {(trade.symbol, round(trade.post_weight, 8)) for trade in opening},
            set(asymmetric_schedule[first_decision].items()),
        )
        ledger_cost = sum(trade.transaction_cost + trade.slippage_cost for trade in result.raw_trades)
        self.assertAlmostEqual(result.metrics["transaction_and_slippage_cost"], ledger_cost)

    def test_future_prices_cannot_change_earlier_decision_weights(self) -> None:
        values = snapshot_and_protocol()
        snapshot, protocol, proposal, risk_limit, risk_evaluation_id = values
        poisoned_bars = tuple(
            replace(bar, close=bar.close * 50, adjusted_close=bar.adjusted_close * 50)
            if bar.session_date >= "2026-01-13" and bar.symbol == "BBB" else bar
            for bar in snapshot.bars
        )
        poisoned_snapshot = replace_snapshot_bars(snapshot, poisoned_bars)
        poisoned_schedule = build_point_in_time_decision_weights(
            snapshot=poisoned_snapshot, start_date=protocol.start_date,
            end_date=protocol.end_date, lookback_sessions=protocol.lookback_sessions,
            rebalance_every=protocol.rebalance_every, top_n=protocol.top_n,
            cash_weight=proposal.cash_weight, seed=protocol.seed,
        )
        baseline_schedule = proposal.decision_weights
        self.assertEqual(
            {key: value for key, value in baseline_schedule.items() if key < "2026-01-13"},
            {key: value for key, value in poisoned_schedule.items() if key < "2026-01-13"},
        )
        poisoned = DeterministicBacktester().compute(
            snapshot=poisoned_snapshot, protocol=protocol,
            approved_proposal=replace(
                proposal, decision_weights=poisoned_schedule
            ),
            risk_limit=risk_limit, risk_evaluation_id=risk_evaluation_id,
        )
        baseline = compute(DeterministicBacktester(), values)
        before_poison = lambda result: tuple(
            (trade.decision_date, trade.symbol, trade.post_weight)
            for trade in result.raw_trades if trade.decision_date < "2026-01-13"
        )
        self.assertEqual(before_poison(baseline), before_poison(poisoned))


if __name__ == "__main__":
    unittest.main()
