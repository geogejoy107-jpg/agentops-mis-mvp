"""Ports into MIS Core; implementations live in the shared C0 platform."""

from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence


class MisEvidencePort(Protocol):
    """Creates Core-owned evidence records and returns their opaque ids."""

    def create_artifact(
        self,
        *,
        run_id: str,
        kind: str,
        content_hash: str,
        summary: str,
        metadata: Mapping[str, Any],
        idempotency_key: str,
    ) -> str: ...

    def create_evaluation(
        self,
        *,
        run_id: str,
        evaluator: str,
        passed: bool,
        summary: str,
        artifact_ids: Sequence[str],
        metadata: Mapping[str, Any],
        idempotency_key: str,
    ) -> str: ...

    def create_audit(
        self,
        *,
        run_id: str,
        event_type: str,
        summary: str,
        refs: Sequence[str],
        metadata: Mapping[str, Any],
        idempotency_key: str,
    ) -> str: ...


class BrokerOrderExecutionDenied(PermissionError):
    """Raised for every attempted broker-order operation."""


def deny_broker_order_execution(*_: Any, **__: Any) -> None:
    """Hard product boundary: this template never emits broker orders."""

    raise BrokerOrderExecutionDenied(
        "quant_research is research_only; broker_order_execution=deny"
    )
