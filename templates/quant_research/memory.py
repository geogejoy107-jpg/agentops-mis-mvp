"""Candidate-only memory lifecycle delegated to MIS Core memory authority."""

from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence

from .models import QuantContractError, canonical_sha256


class MisMemoryPort(Protocol):
    def propose_candidate(self, **values: Any) -> str: ...
    def read_candidate(self, *, candidate_id: str, workspace_id: str) -> Mapping[str, Any]: ...
    def mark_stale_or_superseded(
        self, *, candidate_id: str, workspace_id: str, reason: str,
        superseded_by: str | None, idempotency_key: str,
    ) -> Mapping[str, Any]: ...


class QuantMemoryPolicy:
    """Never writes shared memory directly; only proposes evidence-bound candidates."""

    def __init__(self, core: MisMemoryPort) -> None:
        self.core = core

    def propose(
        self,
        *,
        workspace_id: str,
        project_id: str,
        run_id: str,
        statement: str,
        source_refs: Sequence[str],
        snapshot_hash: str,
        protocol_hash: str,
        idempotency_key: str,
    ) -> str:
        refs = tuple(dict.fromkeys(source_refs))
        if not refs or not all(isinstance(ref, str) and ref for ref in refs):
            raise QuantContractError("memory candidate requires governed source refs")
        if not statement.strip():
            raise QuantContractError("memory candidate statement is empty")
        candidate_hash = canonical_sha256({
            "workspace_id": workspace_id,
            "project_id": project_id,
            "run_id": run_id,
            "statement": statement,
            "source_refs": refs,
            "snapshot_hash": snapshot_hash,
            "protocol_hash": protocol_hash,
        })
        candidate_id = self.core.propose_candidate(
            workspace_id=workspace_id,
            project_id=project_id,
            run_id=run_id,
            template_id="quant_research",
            statement=statement,
            source_refs=refs,
            snapshot_hash=snapshot_hash,
            protocol_hash=protocol_hash,
            candidate_hash=candidate_hash,
            status="candidate",
            shared_memory_write=False,
            idempotency_key=idempotency_key,
        )
        readback = self.core.read_candidate(candidate_id=candidate_id, workspace_id=workspace_id)
        required = {
            "candidate_id": candidate_id,
            "workspace_id": workspace_id,
            "candidate_hash": candidate_hash,
            "status": "candidate",
            "source_refs": refs,
            "shared_memory_write": False,
        }
        if readback.get("verified") is not True or any(
            readback.get(key) != value for key, value in required.items()
        ):
            raise QuantContractError("memory candidate Core readback failed")
        return candidate_id

    def invalidate(
        self,
        *,
        candidate_id: str,
        workspace_id: str,
        reason: str,
        superseded_by: str | None = None,
        idempotency_key: str,
    ) -> Mapping[str, Any]:
        result = self.core.mark_stale_or_superseded(
            candidate_id=candidate_id,
            workspace_id=workspace_id,
            reason=reason,
            superseded_by=superseded_by,
            idempotency_key=idempotency_key,
        )
        expected_status = "superseded" if superseded_by else "stale"
        if (
            result.get("verified") is not True
            or result.get("candidate_id") != candidate_id
            or result.get("workspace_id") != workspace_id
            or result.get("status") != expected_status
        ):
            raise QuantContractError("memory invalidation readback failed")
        return result
