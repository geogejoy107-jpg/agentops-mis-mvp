"""Shared-server bridge for governed Quant read models."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from typing import Any

from templates.quant_research.api import API_PREFIX
from templates.quant_research.composition import register_quant_production_api_routes
from templates.quant_research.models import QuantContractError
from templates.quant_research.repository import QuantRepository

from .core_receipt_issuer import CoreReceiptIssuer
from .openjiuwen_provider import OpenJiuwenGatewayProvider
from .openjiuwen_runtime import OpenJiuwenRuntimeService
from .permission_grants import TemplateCorePermissionGrantStore


_PROJECT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
_HUMAN_READ_ROLES = frozenset({"owner", "operator", "approver", "viewer"})
_READ_ACTION = "quant_research.permission.read"


def _one_project(query: Mapping[str, Any]) -> str:
    if set(map(str, query)) != {"project_id"}:
        raise ValueError("Quant read route requires only project_id")
    raw = query.get("project_id")
    values = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    project_id = str(values[0] or "").strip() if len(values) == 1 else ""
    if _PROJECT_RE.fullmatch(project_id) is None:
        raise ValueError("Quant project_id is invalid")
    return project_id


def _read_subject(auth_context: Mapping[str, Any]) -> tuple[str, str] | None:
    mode = str(auth_context.get("mode") or "")
    if mode == "human_session":
        account_id = str(auth_context.get("account_id") or "").strip()
        if account_id and str(auth_context.get("role") or "") in _HUMAN_READ_ROLES:
            return "human", account_id
        return None
    if mode in {"agent_token", "agent_session"}:
        scopes = auth_context.get("scopes")
        agent_id = str(auth_context.get("agent_id") or "").strip()
        if isinstance(scopes, list) and _READ_ACTION in scopes and agent_id:
            return "agent", agent_id
    return None


def dispatch_quant_http(
    conn: sqlite3.Connection,
    *,
    method: str,
    path: str,
    query: Mapping[str, Any],
    auth_context: Mapping[str, Any],
) -> tuple[int, Mapping[str, Any]] | None:
    """Dispatch authenticated Quant GET routes; mutations remain unavailable."""

    if not path.startswith(f"{API_PREFIX}/") or method != "GET":
        return None
    if str(auth_context.get("mode") or "") not in {
        "human_session", "agent_token", "agent_session",
    }:
        return 401, {
            "status": "error",
            "items": (),
            "error_code": "template.authentication_required",
        }
    workspace_id = str(auth_context.get("workspace_id") or "").strip()
    if not workspace_id:
        return 401, {
            "status": "error", "items": (),
            "error_code": "template.authentication_scope_missing",
        }
    try:
        project_id = _one_project(query)
    except ValueError as exc:
        return 400, {
            "status": "error", "items": (),
            "error_code": "quant.query_invalid", "message": str(exc),
        }
    subject = _read_subject(auth_context)
    if subject is None:
        return 403, {
            "status": "error", "items": (), "permission_denied": True,
            "error_code": "template.permission_denied",
        }
    try:
        issuer = CoreReceiptIssuer.from_environment(required=True)
        repository = QuantRepository(conn, owns_connection=False)

        def authorize(**values: Any) -> Mapping[str, Any]:
            if (
                values.get("workspace_id") != workspace_id
                or values.get("project_id") != project_id
                or values.get("permission") != _READ_ACTION
            ):
                raise PermissionError("Quant read authority binding mismatch")
            project = conn.execute(
                """SELECT status FROM template_core_projects_v1
                   WHERE workspace_id=? AND project_id=?""",
                (workspace_id, project_id),
            ).fetchone()
            if project is None or project["status"] != "active":
                raise PermissionError("Quant project is not active in MIS Core")
            grant = TemplateCorePermissionGrantStore(conn).resolve(
                workspace_id=workspace_id,
                template_id="quant_research",
                subject_kind=subject[0],
                subject_id=subject[1],
                action=_READ_ACTION,
                scope_kind="workspace",
                scope_id=workspace_id,
            )
            return issuer.issue_audited(
                conn,
                {
                    "workspace_id": workspace_id,
                    "project_id": project_id,
                    "permission": _READ_ACTION,
                    "decision": "allow",
                    "grant_id": grant["grant_id"],
                    "subject_kind": subject[0],
                    "subject_id": subject[1],
                    "policy": "mis_core.namespaced_permission_grant/v1",
                    "issuer_key_id": issuer.key_id,
                },
                purpose="quant.core.permission.read",
                created_at=grant["created_at"],
            )

        runtime = OpenJiuwenRuntimeService(
            conn, provider=OpenJiuwenGatewayProvider.from_environment(),
        )
        routes = register_quant_production_api_routes(
            repository,
            authorize=authorize,
            prepare_action=lambda **_: (_ for _ in ()).throw(
                RuntimeError("Quant mutations are not mounted")
            ),
            runtime_health=runtime.health,
        )
        route = next(
            (item for item in routes if item["method"] == method and item["path"] == path),
            None,
        )
        if route is None:
            return 404, {
                "status": "error", "items": (),
                "error_code": "quant.route_not_found",
            }
        payload = route["handler"](workspace_id=workspace_id, project_id=project_id)
        if payload.get("permission_denied"):
            status = 403
        elif path == f"{API_PREFIX}/health" and payload.get("status") == "degraded":
            payload = {**payload, "false_success_omitted": True}
            status = 503
        else:
            status = 200
        return status, payload
    except (RuntimeError, ValueError):
        return 503, {
            "status": "error", "items": (),
            "error_code": "quant.core_receipt_authority_unavailable",
            "next_action": "Configure the operator-owned Core signing key and trust store.",
            "false_success_omitted": True,
        }
    except (PermissionError, QuantContractError):
        return 403, {
            "status": "error", "items": (), "permission_denied": True,
            "error_code": "template.permission_denied",
        }
    except sqlite3.Error:
        return 503, {
            "status": "error", "items": (),
            "error_code": "quant.core_storage_unavailable",
            "false_success_omitted": True,
        }


__all__ = ["dispatch_quant_http"]
