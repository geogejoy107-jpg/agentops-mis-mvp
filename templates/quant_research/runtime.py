"""Structured nine-role orchestration over the shared openJiuwen port."""

from __future__ import annotations

from dataclasses import replace
import re
from typing import Callable, Mapping
import time

from template_runtime.protocols import OpenJiuwenRuntimePort, RuntimeReceipt, RuntimeRequest, RuntimeState

from .models import QuantContractError, canonical_sha256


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

    def run_team(
        self, base_request: RuntimeRequest, *, max_cost_usd: float = float("inf"),
        deadline_monotonic: float = float("inf"),
        verify_receipt: Callable[[str, RuntimeRequest, RuntimeReceipt], None] | None = None,
    ) -> tuple[RuntimeReceipt, ...]:
        self.health()
        receipts: list[RuntimeReceipt] = []
        risk_officer_completed = False
        accumulated_cost = 0.0
        for role in AGENT_ROLES:
            if time.monotonic() >= deadline_monotonic:
                raise QuantContractError("runtime time budget exhausted before next role")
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
            if (
                receipt.runtime_request_id != request.runtime_request_id
                or receipt.request_hash != canonical_sha256(request)
                or receipt.revision != 1
                or receipt.previous_receipt_hash is not None
                or not receipt.runtime_receipt_id
                or not receipt.created_at
                or receipt.provider != request.provider
                or receipt.model != request.model
                or receipt.output_schema_version != "quant-agent-output/v1"
                or not re.fullmatch(r"[0-9a-f]{64}", receipt.receipt_hash)
                or receipt.cost_usd < 0
                or min(receipt.input_tokens, receipt.output_tokens, receipt.reasoning_tokens) < 0
            ):
                raise QuantContractError(f"runtime role {role} receipt binding is invalid")
            if verify_receipt is not None:
                verify_receipt(role, request, receipt)
            receipts.append(receipt)
            accumulated_cost += receipt.cost_usd
            if accumulated_cost > max_cost_usd:
                raise QuantContractError("runtime cost budget exceeded")
            if role == "risk_officer":
                risk_officer_completed = True
        return tuple(receipts)
