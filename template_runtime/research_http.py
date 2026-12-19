"""Shared-server bridge for authenticated Research API dispatch."""

from __future__ import annotations

import sqlite3
import os
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from templates.research_lab.api import API_VERSION, ROUTE_PREFIX, ResearchAPI
from templates.research_lab.contracts import ResearchError
from templates.research_lab.operations import ResearchOperationsAdapter
from templates.research_lab.repository import ResearchRepository
from templates.research_lab.service import ResearchService
from templates.research_lab.trust import require_core_receipt
from templates.research_lab.literature_crossref import (
    CrossrefConnector,
    GovernedCrossrefSearch,
)

from .core_receipt_issuer import CoreReceiptIssuer
from .openjiuwen_provider import OpenJiuwenGatewayProvider
from .openjiuwen_runtime import OpenJiuwenRuntimeService
from .research_auth import resolve_authenticated_research_refs
from .research_core import GovernedResearchOperationsCore, ResearchCoreAdapter
from .research_execution_gateway import GovernedResearchExecutionGateway
from .research_operations_mount import (
    build_research_read_handlers,
    build_research_write_handlers,
)
from .trust import _build_core_bound_receipt_verifier


_AUTHORITY_FIELDS = frozenset(
    {"workspace_id", "project_id", "task_id", "plan_id", "run_id", "actor_id"}
)
_ROUTE_REFERENCE_FIELDS = frozenset({"project_id", "task_id", "plan_id", "run_id"})


class ResearchQueryError(ValueError):
    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


class ResearchHTTPBridge:
    """Dispatch only after Core authentication and reference-graph validation."""

    __slots__ = ("_conn", "_core", "_api")

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        core: ResearchCoreAdapter,
        api: ResearchAPI,
    ) -> None:
        self._conn = conn
        self._core = core
        self._api = api

    def dispatch(
        self,
        *,
        method: str,
        path: str,
        body: Mapping[str, Any],
        auth_context: Mapping[str, Any],
        route_references: Mapping[str, Any],
    ) -> tuple[int, Mapping[str, Any]]:
        overridden = sorted(_AUTHORITY_FIELDS.intersection(body))
        if overridden:
            return 403, {
                "api_version": API_VERSION,
                "error": {
                    "code": "research.auth_scope_override",
                    "message": "Research request body cannot supply Core authority references",
                },
            }
        try:
            resume_recovery_id = None
            dispatch_recovery_id = None
            if (
                method == "POST"
                and path == f"{ROUTE_PREFIX}/runtime/resume"
                and isinstance(body.get("runtime_request_id"), str)
            ):
                candidate = str(body["runtime_request_id"])
                if self._conn.execute(
                    """SELECT 1
                       FROM template_core_research_runtime_resume_authorizations_v1
                       WHERE runtime_request_id=?""",
                    (candidate,),
                ).fetchone() is not None:
                    resume_recovery_id = candidate
            if (
                method == "POST"
                and path == f"{ROUTE_PREFIX}/runtime/dispatch"
                and isinstance(body.get("runtime_request_id"), str)
            ):
                candidate = str(body["runtime_request_id"])
                if self._conn.execute(
                    """SELECT 1
                       FROM template_core_research_runtime_dispatch_authorizations_v1
                       WHERE runtime_request_id=?""",
                    (candidate,),
                ).fetchone() is not None:
                    dispatch_recovery_id = candidate
            refs = resolve_authenticated_research_refs(
                self._conn,
                self._core,
                auth_context=auth_context,
                route_references=route_references,
                cancel_control=(
                    method == "POST"
                    and path == f"{ROUTE_PREFIX}/attempts/cancel"
                ),
                runtime_resume_recovery_id=resume_recovery_id,
                runtime_dispatch_recovery_id=dispatch_recovery_id,
            )
        except PermissionError as exc:
            return 401, {
                "api_version": API_VERSION,
                "error": {"code": "research.authentication_required", "message": str(exc)},
            }
        except (TypeError, ValueError) as exc:
            return 403, {
                "api_version": API_VERSION,
                "error": {"code": "research.core_scope_invalid", "message": str(exc)},
            }
        try:
            return self._api.dispatch(method=method, path=path, body=dict(body), refs=refs)
        except PermissionError as exc:
            return 403, {
                "api_version": API_VERSION,
                "error": {"code": "research.permission_denied", "message": str(exc)},
            }
        except ResearchError as exc:
            code = str(exc.code)
            status = 503 if "unavailable" in code or "degraded" in code else 422
            if "not_found" in code or code.endswith("_missing"):
                status = 404
            elif any(part in code for part in ("conflict", "immutable", "mismatch", "replay")):
                status = 409
            return status, {
                "api_version": API_VERSION,
                "error": {"code": code, "message": str(exc)},
            }
        except sqlite3.Error:
            return 503, {
                "api_version": API_VERSION,
                "error": {
                    "code": "research.core_storage_unavailable",
                    "message": "Research Core storage is unavailable",
                },
            }
        except (KeyError, TypeError, ValueError):
            return 422, {
                "api_version": API_VERSION,
                "error": {
                    "code": "research.invalid_request",
                    "message": "Research request validation failed",
                },
            }
        except RuntimeError:
            return 503, {
                "api_version": API_VERSION,
                "error": {
                    "code": "research.operation_unavailable",
                    "message": "Research operation is unavailable",
                },
            }
        except Exception:
            return 500, {
                "api_version": API_VERSION,
                "error": {
                    "code": "research.internal_error",
                    "message": "Research request failed unexpectedly",
                },
            }


def research_route_references(query: Mapping[str, Any]) -> dict[str, str]:
    """Read the four required Core references from a parsed query exactly once."""

    supplied = set(map(str, query))
    overrides = sorted((supplied & _AUTHORITY_FIELDS) - _ROUTE_REFERENCE_FIELDS)
    if overrides:
        raise ResearchQueryError(
            "research.auth_scope_override",
            "Research query cannot override authenticated authority",
            403,
        )
    unknown = sorted(supplied - _ROUTE_REFERENCE_FIELDS)
    if unknown:
        raise ResearchQueryError(
            "research.query_invalid",
            "Research query contains unsupported fields",
            400,
        )
    references: dict[str, str] = {}
    for field in ("project_id", "task_id", "plan_id", "run_id"):
        raw = query.get(field)
        values = list(raw) if isinstance(raw, (list, tuple)) else [raw]
        if len(values) != 1 or not str(values[0] or "").strip():
            raise ResearchQueryError(
                "research.core_references_invalid",
                f"Research route requires exactly one {field}",
                400,
            )
        references[field] = str(values[0]).strip()
    return references


def build_research_http_bridge(
    conn: sqlite3.Connection, *, auth_context: Mapping[str, Any]
) -> ResearchHTTPBridge:
    """Build the production Research composition over the request's Core session."""

    issuer = CoreReceiptIssuer.from_environment(required=True)
    required_runtime_purposes = {
        "research.runtime-receipt.v1",
        "research.runtime-output-attestation.v1",
        "research.runtime-resume-receipt.v1",
        "research.runtime-resume-authorization.v1",
        "research.domain-record-commit.v1",
        "research.outbox-event-commit.v1",
        "research.runtime-output-commit.v1",
    }
    if not required_runtime_purposes.issubset(issuer.allowed_purposes):
        raise RuntimeError(
            "Core receipt key lacks required Research runtime purposes"
        )
    verifier = _build_core_bound_receipt_verifier(conn)
    core = ResearchCoreAdapter(
        conn, issuer=issuer, receipt_verifier=verifier,
    )
    repository = ResearchRepository(core, verifier)
    service = ResearchService(
        repository,
        now=lambda: datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    )
    runtime_dispatch_available = (
        "research.runtime-dispatch-authorization.v1" in issuer.allowed_purposes
    )
    runtime_options: dict[str, Any] = {
        "provider": OpenJiuwenGatewayProvider.from_environment(),
        "resume_authority_validator": core.validate_runtime_resume_authority_locked,
    }
    if runtime_dispatch_available:
        runtime_options["start_authority_validator"] = (
            core.validate_runtime_dispatch_authority_locked
        )
    runtime = OpenJiuwenRuntimeService(conn, **runtime_options)
    from templates.research_lab.runtime_team import (
        CoreResearchRuntimeGovernance,
        ResearchRuntimeCoordinator,
    )
    runtime_resume_coordinator = ResearchRuntimeCoordinator(
        runtime, CoreResearchRuntimeGovernance(core, verifier),
    )
    literature_search = None
    if "research.literature-search-artifacts.v1" in issuer.allowed_purposes:
        literature_search = GovernedCrossrefSearch.for_core_staging(
            connector=CrossrefConnector(
                mailto=os.environ.get("AGENTOPS_CROSSREF_MAILTO") or None,
            ),
            artifact_authority=core,
            trust=verifier,
        )
    migration_purposes = {
        "research.domain-record-commit.v1",
        "research.outbox-event-commit.v1",
        "research.execution-authorization.v1",
        "research.migration-backup-once.v1",
        "research.migration-apply.v1",
        "research.migration-restore.v1",
    }
    migration_authority = (
        core if migration_purposes.issubset(issuer.allowed_purposes) else None
    )
    attempt_execution_purposes = {
        "research.domain-record-commit.v1",
        "research.outbox-event-commit.v1",
        "research.execution-authorization.v1",
        "research.attempt-dispatch-authorization.v1",
        "research.execution-receipt.v1",
    }
    attempt_execution_gateway = (
        GovernedResearchExecutionGateway.from_environment(core=core)
        if attempt_execution_purposes.issubset(issuer.allowed_purposes)
        else None
    )
    write_handlers = build_research_write_handlers(
        service=service, legacy_source=core.load_legacy_research_records,
        memory_candidate_creator=core.create_research_memory_candidate,
        artifact_content_reader=core.read_verified_artifact_text,
        bdci_package_materializer=core.materialize_bdci_package,
        literature_search=literature_search,
        local_recovery_authority=core,
        local_cancel_authority=core,
        attempt_execution_gateway=attempt_execution_gateway,
        migration_authority=migration_authority,
        runtime_dispatch_coordinator=(
            runtime_resume_coordinator if runtime_dispatch_available else None
        ),
        runtime_resume_coordinator=runtime_resume_coordinator,
    )
    operations_core = GovernedResearchOperationsCore(
        conn,
        issuer=issuer,
        receipt_verifier=verifier,
        write_handlers=write_handlers,
        read_handlers=build_research_read_handlers(
            conn, runtime_health=runtime.health, receipt_verifier=verifier,
            mounted_write_operations=tuple(sorted(write_handlers)),
        ),
    )
    operations = ResearchOperationsAdapter(operations_core, verifier)

    def authorize(action: str, refs: Any) -> None:
        receipt = core.authorize_research_action(action=action, refs=refs)
        require_core_receipt(
            receipt,
            trust=verifier,
            purpose="research.permission-decision.v1",
            bindings={
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
                "template_id": "research_lab",
                "action": action,
                "decision": "allow",
            },
        )

    def health() -> Mapping[str, Any]:
        return {
            "state": "degraded",
            "core_persistence": "ready",
            "receipt_authority": "ready",
            "runtime": runtime.health(),
            "governed_read_handlers": "ready",
            "governed_operation_handlers": {
                "state": "degraded",
                "mounted": sorted(write_handlers),
                "unmounted_count": 15 - len(write_handlers),
            },
            "local_execution_supervisor": {
                "state": "unavailable",
                "durable_supervisor_available": False,
                "terminal_envelope_consumer": "contract_only",
                "durable_cancel_intent": "ready",
                "cancel_signal_dispatch": "unavailable",
                "supervisor_producer": "unavailable",
                "supervisor_identity_prebound": False,
                "protected_key_custody_verified": False,
                "same_uid_sidecar_trusted": False,
                "worker_restart_terminal_supervision_verified": False,
            },
            "false_success_omitted": True,
        }

    def authorize_runtime_resume_recovery(
        body: Mapping[str, Any], refs: Any,
    ) -> bool:
        runtime_request_id = str(body.get("runtime_request_id") or "")
        if not runtime_request_id:
            return False
        try:
            core.assert_runtime_resume_recovery_references(
                runtime_request_id=runtime_request_id, refs=refs,
            )
        except (ResearchError, TypeError, ValueError):
            return False
        return True

    def authorize_runtime_dispatch_recovery(
        body: Mapping[str, Any], refs: Any,
    ) -> bool:
        runtime_request_id = str(body.get("runtime_request_id") or "")
        if not runtime_request_id:
            return False
        try:
            core.assert_runtime_dispatch_recovery_references(
                runtime_request_id=runtime_request_id, refs=refs,
            )
        except (ResearchError, TypeError, ValueError):
            return False
        return True

    api = ResearchAPI(
        service,
        authorize,
        health,
        operations=operations,
        authorize_runtime_resume_recovery=authorize_runtime_resume_recovery,
        authorize_runtime_dispatch_recovery=authorize_runtime_dispatch_recovery,
    )
    return ResearchHTTPBridge(conn, core=core, api=api)


def dispatch_research_http(
    conn: sqlite3.Connection,
    *,
    method: str,
    path: str,
    body: Mapping[str, Any],
    query: Mapping[str, Any],
    auth_context: Mapping[str, Any],
) -> tuple[int, Mapping[str, Any]] | None:
    """Production server entrypoint; non-Research paths remain untouched."""

    if not path.startswith(ROUTE_PREFIX + "/"):
        return None
    if str(auth_context.get("mode") or "") not in {
        "human_session",
        "agent_token",
        "agent_session",
    }:
        return 401, {
            "api_version": API_VERSION,
            "error": {
                "code": "research.authentication_required",
                "message": "Research template requires bound human or Agent authentication",
            },
        }
    try:
        route_references = research_route_references(query)
    except ResearchQueryError as exc:
        return exc.status, {
            "api_version": API_VERSION,
            "error": {"code": exc.code, "message": str(exc)},
        }
    try:
        bridge = build_research_http_bridge(conn, auth_context=auth_context)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return 503, {
            "api_version": API_VERSION,
            "error": {
                "code": "research.production_composition_unavailable",
                "message": "Research production Core receipt authority is unavailable",
            },
            "false_success_omitted": True,
        }
    return bridge.dispatch(
        method=method,
        path=path,
        body=body,
        auth_context=auth_context,
        route_references=route_references,
    )


__all__ = [
    "ResearchHTTPBridge",
    "build_research_http_bridge",
    "dispatch_research_http",
    "research_route_references",
]
