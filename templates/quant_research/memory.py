"""Candidate-only memory lifecycle delegated to MIS Core memory authority."""

from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence

from .models import QuantContractError, canonical_sha256
from .trust import CoreReceiptVerifier, require_c0_verifier, require_core_receipt


class MisMemoryPort(Protocol):
    def propose_candidate(self, **values: Any) -> Mapping[str, Any]: ...
    def read_candidate(self, *, candidate_id: str, workspace_id: str) -> Mapping[str, Any]: ...
    def mark_stale_or_superseded(
        self, *, candidate_id: str, workspace_id: str, reason: str,
        superseded_by: str | None, idempotency_key: str,
    ) -> Mapping[str, Any]: ...


class QuantMemoryPolicy:
    """Never writes shared memory directly; only proposes evidence-bound candidates."""

    def __init__(
        self, core: MisMemoryPort, *,
        core_receipt_verifier: CoreReceiptVerifier | None = None,
    ) -> None:
        self.core = core
        self.core_receipt_verifier = (
            require_c0_verifier(core_receipt_verifier)
            if core_receipt_verifier is not None else None
        )

    def _bind_authority_root(self, verifier: CoreReceiptVerifier) -> None:
        """Internal service-composition hook for the single authority root."""

        self.core_receipt_verifier = require_c0_verifier(verifier)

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
        if self.core_receipt_verifier is None:
            raise QuantContractError("memory authority requires production composition")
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
        created = self.core.propose_candidate(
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
        created_payload = created.get("payload") if isinstance(created, Mapping) else None
        candidate_id = str(created_payload.get("candidate_id")) if isinstance(created_payload, Mapping) else ""
        if not candidate_id:
            raise QuantContractError("memory candidate creation receipt lacks an id")
        create_required = {
            "candidate_id": candidate_id, "workspace_id": workspace_id,
            "project_id": project_id, "run_id": run_id,
            "template_id": "quant_research", "statement_hash": canonical_sha256(statement),
            "source_refs": refs, "snapshot_hash": snapshot_hash,
            "protocol_hash": protocol_hash, "candidate_hash": candidate_hash,
            "status": "candidate", "shared_memory_write": False,
            "idempotency_key": idempotency_key,
        }
        require_core_receipt(
            created, verifier=self.core_receipt_verifier,
            purpose="quant.core.memory.candidate.create", bindings=create_required,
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
        require_core_receipt(
            readback, verifier=self.core_receipt_verifier,
            purpose="quant.core.memory.candidate.read", bindings=required,
        )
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
        if self.core_receipt_verifier is None:
            raise QuantContractError("memory authority requires production composition")
        result = self.core.mark_stale_or_superseded(
            candidate_id=candidate_id,
            workspace_id=workspace_id,
            reason=reason,
            superseded_by=superseded_by,
            idempotency_key=idempotency_key,
        )
        expected_status = "superseded" if superseded_by else "stale"
        bindings = {
            "candidate_id": candidate_id, "workspace_id": workspace_id,
            "status": expected_status, "reason_hash": canonical_sha256(reason),
            "superseded_by": superseded_by, "idempotency_key": idempotency_key,
        }
        return require_core_receipt(
            result, verifier=self.core_receipt_verifier,
            purpose="quant.core.memory.candidate.invalidate", bindings=bindings,
        )
