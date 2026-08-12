"""Production composition owned by the Quant template and exact C0 trust root."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Callable, Mapping

from .api import register_api_routes
from .cache import ContentAddressedCache
from .memory import MisMemoryPort, QuantMemoryPolicy
from .ports import MisCoreOutboxPort, MisEvidencePort, MisGovernancePort
from .providers import OfficialReceiptTrustStore
from .repository import QuantRepository, QuantTemplateMigrationAdapter
from .runtime import QuantRuntimeCoordinator
from .service import QuantResearchService
from .trust import build_production_core_receipt_verifier


def build_quant_production_service(
    *,
    connection: sqlite3.Connection,
    core_outbox: MisCoreOutboxPort,
    evidence: MisEvidencePort,
    governance: MisGovernancePort,
    memory_core: MisMemoryPort,
    runtime: QuantRuntimeCoordinator,
    official_trust_store: OfficialReceiptTrustStore | None = None,
    data_cache: ContentAddressedCache | None = None,
) -> QuantResearchService:
    """Build all Core-authority consumers around one operator verifier."""

    verifier = build_production_core_receipt_verifier()
    repository = QuantRepository(
        connection, core_outbox=core_outbox, core_receipt_verifier=verifier,
    )
    memory = QuantMemoryPolicy(memory_core, core_receipt_verifier=verifier)
    return QuantResearchService(
        repository=repository,
        evidence=evidence,
        runtime=runtime,
        governance=governance,
        memory=memory,
        core_receipt_verifier=verifier,
        official_trust_store=official_trust_store,
        data_cache=data_cache,
    )


def register_quant_production_api_routes(
    repository: QuantRepository,
    *,
    authorize: Callable[..., Mapping[str, Any]],
    prepare_action: Callable[..., Mapping[str, Any]],
    runtime_health: Callable[[], Mapping[str, Any]],
    read_memory_candidates: Callable[[str, str], tuple[Mapping[str, Any], ...]] | None = None,
    read_settings: Callable[[str, str], Mapping[str, Any]] | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Mount API authority using only the operator-configured C0 verifier."""

    return register_api_routes(
        repository,
        authorize=authorize,
        prepare_action=prepare_action,
        runtime_health=runtime_health,
        read_memory_candidates=read_memory_candidates,
        read_settings=read_settings,
        core_receipt_verifier=build_production_core_receipt_verifier(),
    )


def build_quant_production_migration_adapter(
    repository: QuantRepository,
    *,
    backup_dir: Path,
    receipt_issuer: Callable[..., Mapping[str, Any]],
    authorize_command: Callable[..., Mapping[str, Any]],
) -> QuantTemplateMigrationAdapter:
    """Mount lifecycle authority using only the operator-configured C0 verifier."""

    return QuantTemplateMigrationAdapter(
        repository,
        backup_dir=backup_dir,
        receipt_issuer=receipt_issuer,
        authorize_command=authorize_command,
        core_receipt_verifier=build_production_core_receipt_verifier(),
    )


__all__ = [
    "build_quant_production_migration_adapter",
    "build_quant_production_service",
    "register_quant_production_api_routes",
]
