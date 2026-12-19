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

QUANT_OUTPUT_SCHEMA_VERSION = "quant-agent-output/v1"


def _closed_role_schema(role: str, properties: Mapping[str, object]) -> dict[str, object]:
    """Build the canonical, closed output contract sent to openJiuwen."""

    all_properties = {
        "schema_version": {"const": QUANT_OUTPUT_SCHEMA_VERSION},
        "role": {"const": role},
        **properties,
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"urn:agentops:quant-research:{role}:output:v1",
        "type": "object",
        "properties": all_properties,
        "required": list(all_properties),
        "additionalProperties": False,
    }


# These are executable provider contracts, not descriptive metadata. Every role
# receives a closed schema so a generic ``{"type": "object"}`` can never be
# mistaken for a governed Quant result.
ROLE_OUTPUT_SCHEMAS: Mapping[str, Mapping[str, object]] = {
    "quant_research_lead": _closed_role_schema(
        "quant_research_lead",
        {
            "workflow_mode": {"const": "governed_research"},
            "seed": {"type": "integer", "const": 2026},
        },
    ),
    "market_data_analyst": _closed_role_schema(
        "market_data_analyst",
        {
            "snapshot_policy": {"const": "point_in_time"},
            "silent_update": {"type": "boolean", "const": False},
        },
    ),
    "fundamental_thematic_analyst": _closed_role_schema(
        "fundamental_thematic_analyst",
        {
            "thesis_status": {"const": "candidate"},
            "title": {"const": "Cross-sectional point-in-time momentum thesis"},
            "hypothesis": {
                "const": "Assets with stronger trailing adjusted returns may persist over the next rebalance window."
            },
        },
    ),
    "signal_engineer": _closed_role_schema(
        "signal_engineer",
        {
            "signal_direction": {"const": "higher_is_better"},
            "formula": {
                "const": "adjusted_close[t-1] / adjusted_close[t-1-lookback] - 1"
            },
            "lookback_sessions": {"type": "integer", "const": 3},
        },
    ),
    "portfolio_constructor": _closed_role_schema(
        "portfolio_constructor",
        {
            "weighting_method": {"const": "equal_weight_top_n"},
            "top_n": {"type": "integer", "const": 2},
            "cash_weight": {"type": "number", "const": 0.0},
            "risk_budget": {"type": "number", "const": 0.2},
        },
    ),
    "risk_officer": _closed_role_schema(
        "risk_officer",
        {
            "enforcement": {"const": "fail_closed"},
            "decision": {"type": "string", "enum": ["approve", "reject"]},
            "violations": {
                "type": "array",
                "items": {"type": "string"},
                "uniqueItems": True,
            },
        },
    ),
    "backtest_reviewer": _closed_role_schema(
        "backtest_reviewer",
        {
            "review_policy": {"const": "deterministic_oos"},
            "decision": {"type": "string", "enum": ["approve", "reject"]},
            "rebalance_every": {"type": "integer", "const": 2},
            "transaction_cost_bps": {"type": "number", "const": 10.0},
            "slippage_bps": {"type": "number", "const": 5.0},
        },
    ),
    "report_writer": _closed_role_schema(
        "report_writer",
        {
            "report_policy": {"const": "evidence_bound"},
            "title": {"const": "Quant Research Evidence Report"},
        },
    ),
    "memory_curator": _closed_role_schema(
        "memory_curator",
        {
            "memory_action": {"const": "candidate_only"},
            "statement": {
                "const": "Evidence-bound Quant report completed for the governed snapshot."
            },
        },
    ),
}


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
                expected_output_schema=ROLE_OUTPUT_SCHEMAS[role],
                expected_output_schema_version=QUANT_OUTPUT_SCHEMA_VERSION,
            )
            receipt = self.runtime.start(request)
            if receipt.state is not RuntimeState.COMPLETED or not receipt.output_ref:
                raise QuantContractError(f"runtime role {role} did not complete with structured output")
            if receipt.error_code is not None:
                raise QuantContractError(f"runtime role {role} returned {receipt.error_code.value}")
            if (
                receipt.runtime_request_id != request.runtime_request_id
                or receipt.request_hash != canonical_sha256(request)
                or receipt.revision < 1
                or (
                    receipt.revision == 1
                    and receipt.previous_receipt_hash is not None
                )
                or (
                    receipt.revision > 1
                    and not re.fullmatch(
                        r"[0-9a-f]{64}", receipt.previous_receipt_hash or ""
                    )
                )
                or not receipt.runtime_receipt_id
                or not receipt.created_at
                or receipt.provider != request.provider
                or receipt.model != request.model
                or receipt.output_schema_version != QUANT_OUTPUT_SCHEMA_VERSION
                or dict(receipt.expected_output_schema)
                != dict(ROLE_OUTPUT_SCHEMAS[role])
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
