from __future__ import annotations

from dataclasses import replace
import unittest

from template_runtime.protocols import (
    RuntimeReceipt,
    RuntimeRequest,
    RuntimeState,
)
from templates.quant_research.models import QuantContractError, canonical_sha256
from templates.quant_research.runtime import AGENT_ROLES, QuantRuntimeCoordinator


class FakeRuntime:
    def __init__(self, *, status: str = "ready", fail_role: str | None = None) -> None:
        self.status = status
        self.fail_role = fail_role
        self.roles: list[str] = []

    def health(self):
        return {"status": self.status, "runtime_contract": "openjiuwen-runtime/v1"}

    def start(self, request: RuntimeRequest) -> RuntimeReceipt:
        role = request.runtime_request_id.rsplit(":", 1)[-1]
        self.roles.append(role)
        failed = role == self.fail_role
        return RuntimeReceipt(
            runtime_receipt_id=f"rr_{role}", runtime_request_id=request.runtime_request_id,
            request_hash=canonical_sha256(request), revision=1,
            previous_receipt_hash=None,
            state=RuntimeState.FAILED if failed else RuntimeState.COMPLETED,
            provider=request.provider, model=request.model, upstream_version="test-double",
            output_schema_version="quant-agent-output/v1",
            output_ref=None if failed else f"artifact:{role}", checkpoint_ref=None,
            event_ids=(f"evt_{role}",), tool_call_ids=(), approval_ids=(),
            input_tokens=0, output_tokens=0, reasoning_tokens=0, cost_usd=0.0,
            latency_ms=1, receipt_hash=canonical_sha256({"role": role}),
            created_at="2026-08-12T00:00:00Z", error_code=None,
        )

    def interrupt(self, *args): raise AssertionError("not used")
    def resume(self, *args): raise AssertionError("not used")
    def cancel(self, *args): raise AssertionError("not used")
    def reconcile(self, *args): raise AssertionError("not used")


def request() -> RuntimeRequest:
    return RuntimeRequest(
        runtime_request_id="qrr_team", workspace_id="local-demo",
        project_id="proj_quant", template_id="quant_research",
        profile_id="bdci_2026_quant", run_id="run_quant_reference",
        agent_id="quant_research.quant_research_lead", team_id="quant_research.production_team",
        provider="configured_provider", model="configured_model",
        policy_hash=canonical_sha256({"policy": "quant-runtime/v1"}),
        idempotency_key="quant-team-reference", checkpoint_ref=None,
        input_ref="artifact:quant-team-input",
    )


class RuntimeTests(unittest.TestCase):
    def test_all_nine_roles_run_in_order_with_risk_before_backtest(self) -> None:
        runtime = FakeRuntime()
        receipts = QuantRuntimeCoordinator(runtime).run_team(request())
        self.assertEqual(tuple(runtime.roles), AGENT_ROLES)
        self.assertEqual(len(receipts), 9)
        self.assertLess(runtime.roles.index("risk_officer"), runtime.roles.index("backtest_reviewer"))

    def test_degraded_runtime_never_falls_back_to_false_success(self) -> None:
        with self.assertRaisesRegex(QuantContractError, "unavailable or degraded"):
            QuantRuntimeCoordinator(FakeRuntime(status="degraded")).run_team(request())

    def test_failed_role_stops_downstream_team(self) -> None:
        runtime = FakeRuntime(fail_role="risk_officer")
        with self.assertRaisesRegex(QuantContractError, "risk_officer"):
            QuantRuntimeCoordinator(runtime).run_team(request())
        self.assertNotIn("backtest_reviewer", runtime.roles)

    def test_runtime_receipt_must_exactly_bind_request_provider_model_schema_and_hash(self) -> None:
        class WrongBinding(FakeRuntime):
            def start(self, runtime_request):
                receipt = super().start(runtime_request)
                return replace(receipt, provider="unexpected_provider")

        with self.assertRaisesRegex(QuantContractError, "receipt binding"):
            QuantRuntimeCoordinator(WrongBinding()).run_team(request())

        class WrongRequestHash(FakeRuntime):
            def start(self, runtime_request):
                return replace(super().start(runtime_request), request_hash="0" * 64)

        with self.assertRaisesRegex(QuantContractError, "receipt binding"):
            QuantRuntimeCoordinator(WrongRequestHash()).run_team(request())

    def test_runtime_cost_budget_stops_before_next_role(self) -> None:
        class CostlyRuntime(FakeRuntime):
            def start(self, runtime_request):
                return replace(super().start(runtime_request), cost_usd=0.6)

        runtime = CostlyRuntime()
        with self.assertRaisesRegex(QuantContractError, "cost budget"):
            QuantRuntimeCoordinator(runtime).run_team(request(), max_cost_usd=1.0)
        self.assertEqual(len(runtime.roles), 2)


if __name__ == "__main__":
    unittest.main()
