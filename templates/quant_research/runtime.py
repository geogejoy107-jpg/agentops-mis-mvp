"""Structured nine-role orchestration over the shared openJiuwen port."""

from __future__ import annotations

from dataclasses import replace
from typing import Mapping

from template_runtime.protocols import OpenJiuwenRuntimePort, RuntimeReceipt, RuntimeRequest, RuntimeState

from .models import QuantContractError


AGENT_ROLES = (
    "quant_research_lead",
    "market_data_analyst",
    "fundamental_thematic_analyst",
    "signal_engineer",
    "portfolio_constructor",
    "risk_officer",
    "backtest_reviewer",
    "report_writer",
    "memory_curator",
)


class QuantRuntimeCoordinator:
    def __init__(self, runtime: OpenJiuwenRuntimePort) -> None:
        self.runtime = runtime

    def health(self) -> Mapping[str, object]:
        health = self.runtime.health()
        if health.get("status") not in {"ready", "healthy"}:
            raise QuantContractError("shared openJiuwen runtime is unavailable or degraded")
        return health

    def run_team(self, base_request: RuntimeRequest) -> tuple[RuntimeReceipt, ...]:
        self.health()
        receipts: list[RuntimeReceipt] = []
        risk_officer_completed = False
        for role in AGENT_ROLES:
            if role == "backtest_reviewer" and not risk_officer_completed:
                raise QuantContractError("Backtest Reviewer cannot bypass Risk Officer")
            request = replace(
                base_request,
                runtime_request_id=f"{base_request.runtime_request_id}:{role}",
                agent_id=f"quant_research.{role}",
                team_id="quant_research.production_team",
                idempotency_key=f"{base_request.idempotency_key}:{role}",
            )
            receipt = self.runtime.start(request)
            if receipt.state is not RuntimeState.COMPLETED or not receipt.output_ref:
                raise QuantContractError(f"runtime role {role} did not complete with structured output")
            if receipt.error_code is not None:
                raise QuantContractError(f"runtime role {role} returned {receipt.error_code.value}")
            receipts.append(receipt)
            if role == "risk_officer":
                risk_officer_completed = True
        return tuple(receipts)
