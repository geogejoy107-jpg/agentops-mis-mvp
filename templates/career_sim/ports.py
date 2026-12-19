"""Ports into MIS Core; Career Sim never persists Core authority records."""

from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence, runtime_checkable


@runtime_checkable
class MisCorePort(Protocol):
    """Narrow, readback-first gateway implemented by the shared MIS Core."""

    def read_authority(
        self, kind: str, reference: str, *, workspace_id: str
    ) -> Mapping[str, Any]: ...

    def authorize(
        self,
        *,
        identity_id: str,
        permission_id: str,
        action: str,
        workspace_id: str,
    ) -> Mapping[str, Any]: ...

    def read_runtime_receipt(
        self, receipt_id: str, *, run_id: str, workspace_id: str, month: int,
        request_hash: str, provider: str, model: str, policy_hash: str,
    ) -> Mapping[str, Any]: ...

    def propose_memory(
        self, candidate: Mapping[str, Any], *, idempotency_key: str
    ) -> Mapping[str, Any]: ...

    def read_memory_review(
        self, review_id: str, *, expected: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...

    def read_official_receipt(
        self, receipt_id: str, *, expected: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...

    def read_official_acceptance_terminal(
        self, receipt_id: str, *, expected: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...

    def prepare_action(
        self, action: Mapping[str, Any], *, idempotency_key: str
    ) -> Mapping[str, Any]: ...


@runtime_checkable
class CoreReceiptVerifierPort(Protocol):
    """Opaque C0 public-key-only verifier; domains never receive signing keys."""

    def verify(
        self,
        payload: Mapping[str, Any],
        proof: Mapping[str, Any],
        *,
        purpose: str,
        expected_bindings: Mapping[str, Any],
    ) -> Mapping[str, Any]: ...


def require_readback(
    value: Mapping[str, Any], *, kind: str, reference: str, workspace_id: str,
    expected: Mapping[str, Any] | None = None,
) -> Mapping[str, Any]:
    if (
        value.get("kind") != kind
        or value.get("id") != reference
        or value.get("workspace_id") != workspace_id
        or value.get("readback_ok") is not True
        or value.get("status") in {"deleted", "revoked", "failed", "cancelled"}
    ):
        raise ValueError(f"MIS Core {kind} readback failed for {reference}")
    if expected and any(value.get(key) != bound for key, bound in expected.items()):
        raise ValueError(f"MIS Core {kind} relationship binding failed for {reference}")
    return value


def validate_memory_review(
    value: Mapping[str, Any], *, review_id: str, episode_id: str, month: int,
    workspace_id: str, source_refs: Sequence[str], source_refs_hash: str,
) -> Mapping[str, Any]:
    if (
        value.get("id") != review_id
        or value.get("kind") != "memory_review"
        or value.get("episode_id") != episode_id
        or int(value.get("month", -1)) != int(month)
        or value.get("workspace_id") != workspace_id
        or value.get("source_refs") != list(source_refs)
        or value.get("source_refs_hash") != source_refs_hash
        or value.get("status") not in {"candidate", "approved", "rejected", "stale", "superseded"}
        or value.get("readback_ok") is not True
        or value.get("authority") != "mis_core"
        or not isinstance(value.get("audit_id"), str)
        or not value.get("audit_id")
        or value.get("verification", {}).get("verified") is not True
    ):
        raise ValueError("MIS Core memory review month/status readback failed")
    return value


CORE_EPISODE_AUTHORITIES: Sequence[str] = (
    "workspace",
    "project",
    "identity",
    "task",
    "plan",
    "run",
)
