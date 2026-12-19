"""Ports into MIS Core; implementations live in the shared C0 platform."""

from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence

from template_runtime.protocols import RuntimeReceipt, TransactionalOutboxPort


class MisEvidencePort(Protocol):
    """Creates Core records and returns signed payload+proof envelopes."""

    def create_artifact(
        self,
        *,
        run_id: str,
        kind: str,
        content_hash: str,
        content: Mapping[str, Any],
        summary: str,
        metadata: Mapping[str, Any],
        idempotency_key: str,
    ) -> Mapping[str, Any]: ...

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
    ) -> Mapping[str, Any]: ...

    def create_audit(
        self,
        *,
        run_id: str,
        event_type: str,
        summary: str,
        refs: Sequence[str],
        metadata: Mapping[str, Any],
        idempotency_key: str,
    ) -> Mapping[str, Any]: ...

    def read_artifact(
        self, *, artifact_id: str, run_id: str, content_hash: str
    ) -> Mapping[str, Any]: ...

    def read_evaluation(
        self, *, evaluation_id: str, run_id: str, artifact_ids: Sequence[str]
    ) -> Mapping[str, Any]: ...

    def read_audit(
        self, *, audit_id: str, run_id: str, refs: Sequence[str]
    ) -> Mapping[str, Any]: ...


class MisGovernancePort(Protocol):
    """Fail-closed Core authority and official-integration readbacks."""

    def reserve_budget(
        self, *, workspace_id: str, project_id: str, run_id: str,
        max_cost_usd: float, max_runtime_minutes: int, max_rows: int,
        max_bytes: int, action_hash: str,
    ) -> Mapping[str, Any]: ...

    def verify_execution_context(
        self,
        *,
        workspace_id: str,
        project_id: str,
        identity_id: str,
        permission_id: str,
        task_id: str,
        plan_id: str,
        run_id: str,
        prepared_action_id: str,
        approval_id: str,
        action_hash: str,
        code_commit: str,
        required_permission: str,
        consume: bool,
    ) -> Mapping[str, Any]: ...

    def verify_official_data_receipt(
        self,
        *,
        receipt_id: str,
        provider_id: str,
        dataset_id: str,
        request_hash: str,
        response_sha256: str,
        source_version: str,
        license: str,
        workspace_id: str,
        run_id: str,
    ) -> Mapping[str, Any]: ...

    def verify_runtime_receipt(
        self, *, receipt: RuntimeReceipt, workspace_id: str, run_id: str,
        expected_role: str, expected_request_id: str, provider: str, model: str,
        policy_hash: str
    ) -> Mapping[str, Any]: ...

    def verify_runtime_reference(
        self,
        *,
        runtime_receipt_id: str,
        request_hash: str,
        revision: int,
        previous_receipt_hash: str | None,
        state: str,
        workspace_id: str,
        run_id: str,
        output_hash: str,
        expected_role: str,
        expected_request_id: str,
        provider: str,
        model: str,
        policy_hash: str,
        upstream_version: str,
        output_schema_version: str,
        receipt_hash: str,
        cost_usd: float,
        input_tokens: int,
        output_tokens: int,
        reasoning_tokens: int,
        trust_store_hash: str,
        output_ref: str,
        checkpoint_ref: str | None,
        event_ids: Sequence[str],
        tool_call_ids: Sequence[str],
        approval_ids: Sequence[str],
        latency_ms: int,
        created_at: str,
        error_code: str | None,
    ) -> Mapping[str, Any]: ...


class MisCoreOutboxPort(TransactionalOutboxPort, Protocol):
    """Core-owned outbox used from the repository's active domain transaction."""

    def append_domain_event_in_transaction(
        self, *, connection: Any, event: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...


class BrokerOrderExecutionDenied(PermissionError):
    """Raised for every attempted broker-order operation."""


def deny_broker_order_execution(*_: Any, **__: Any) -> None:
    """Hard product boundary: this template never emits broker orders."""

    raise BrokerOrderExecutionDenied(
        "quant_research is research_only; broker_order_execution=deny"
    )
