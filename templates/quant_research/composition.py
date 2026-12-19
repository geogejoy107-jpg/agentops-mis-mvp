"""Production composition using a fresh exact C0 trust root per receipt."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Callable, Mapping

from .api import register_api_routes
from .cache import ContentAddressedCache
from .memory import MisMemoryPort, QuantMemoryPolicy
from .ports import MisCoreOutboxPort, MisEvidencePort, MisGovernancePort
from .repository import QuantRepository, QuantTemplateMigrationAdapter
from .runtime import QuantRuntimeCoordinator
from .service import QuantResearchService


def build_quant_production_service(
    *,
    connection: sqlite3.Connection,
    core_outbox: MisCoreOutboxPort,
    evidence: MisEvidencePort,
    governance: MisGovernancePort,
    memory_core: MisMemoryPort,
    runtime: QuantRuntimeCoordinator,
    data_cache: ContentAddressedCache | None = None,
) -> QuantResearchService:
    """Build Core-authority consumers without retaining a verifier."""

    repository = QuantRepository(
        connection, core_outbox=core_outbox,
    )
    memory = QuantMemoryPolicy(memory_core)
    return QuantResearchService(
        repository=repository,
        evidence=evidence,
        runtime=runtime,
        governance=governance,
        memory=memory,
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
    """Mount API authority with fresh C0 verification after each callback."""

    return register_api_routes(
        repository,
        authorize=authorize,
        prepare_action=prepare_action,
        runtime_health=runtime_health,
        read_memory_candidates=read_memory_candidates,
        read_settings=read_settings,
    )


def build_quant_production_migration_adapter(
    repository: QuantRepository,
    *,
    backup_dir: Path,
    receipt_issuer: Callable[..., Mapping[str, Any]],
    authorize_command: Callable[..., Mapping[str, Any]],
) -> QuantTemplateMigrationAdapter:
    """Mount lifecycle authority with fresh C0 verification per receipt."""

    return QuantTemplateMigrationAdapter(
        repository,
        backup_dir=backup_dir,
        receipt_issuer=receipt_issuer,
        authorize_command=authorize_command,
    )


__all__ = [
    "build_quant_production_migration_adapter",
    "build_quant_production_service",
    "register_quant_production_api_routes",
]
