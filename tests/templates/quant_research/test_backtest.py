from __future__ import annotations

from dataclasses import replace
import unittest

from templates.quant_research.backtest import DeterministicBacktester
from templates.quant_research.models import BacktestProtocol, QuantContractError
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
    return snapshot, protocol


class BacktestTests(unittest.TestCase):
    def test_deterministic_rerun_and_oos(self) -> None:
        snapshot, protocol = snapshot_and_protocol()
        first = DeterministicBacktester().compute(snapshot=snapshot, protocol=protocol)
        second = DeterministicBacktester().compute(snapshot=snapshot, protocol=protocol)
        self.assertEqual(first, second)
        self.assertTrue(first.out_of_sample_returns)
        self.assertEqual(first.deterministic_hash, second.deterministic_hash)
        self.assertLess(first.raw_trades[0].session_date, first.equity_curve[0][0])

    def test_cost_and_slippage_reduce_return(self) -> None:
        costly_snapshot, costly_protocol = snapshot_and_protocol(cost=10.0, slippage=5.0)
        free_snapshot, free_protocol = snapshot_and_protocol(cost=0.0, slippage=0.0)
        engine = DeterministicBacktester()
        costly = engine.compute(snapshot=costly_snapshot, protocol=costly_protocol)
        free = engine.compute(snapshot=free_snapshot, protocol=free_protocol)
        self.assertLess(costly.metrics["cumulative_return"], free.metrics["cumulative_return"])
        self.assertGreater(costly.metrics["transaction_and_slippage_cost"], 0.0)

    def test_future_signal_availability_fails_no_lookahead(self) -> None:
        snapshot, protocol = snapshot_and_protocol()
        future_bar = replace(snapshot.bars[0], available_at="2026-01-15T23:59:59Z")
        poisoned = replace(snapshot, bars=(future_bar, *snapshot.bars[1:]))
        with self.assertRaisesRegex(QuantContractError, "future leakage"):
            DeterministicBacktester().compute(snapshot=poisoned, protocol=protocol)

    def test_protocol_is_immutable_and_snapshot_bound(self) -> None:
        snapshot, protocol = snapshot_and_protocol()
        changed = replace(protocol, snapshot_id="qsn_other")
        self.assertNotEqual(protocol.protocol_hash, changed.protocol_hash)
        with self.assertRaisesRegex(QuantContractError, "bound"):
            DeterministicBacktester().compute(snapshot=snapshot, protocol=changed)

    def test_window_sensitivity_changes_protocol_and_result(self) -> None:
        snapshot, protocol = snapshot_and_protocol()
        changed = replace(protocol, lookback_sessions=2)
        first = DeterministicBacktester().compute(snapshot=snapshot, protocol=protocol)
        second = DeterministicBacktester().compute(snapshot=snapshot, protocol=changed)
        self.assertNotEqual(first.deterministic_hash, second.deterministic_hash)


if __name__ == "__main__":
    unittest.main()
