"""Shared-server bridge for governed Career read surfaces."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from templates.career_sim.api import API_CONTRACT_VERSION, surface_handler
from templates.career_sim.errors import CareerError, IntegrationUnavailable
from templates.career_sim.service import (
    READ_PERMISSION,
    PermissionContext,
    create_service,
)

from .core_receipt_issuer import CoreReceiptIssuer
from .permission_grants import TemplateCorePermissionGrantStore


_PUBLIC_SURFACE_PREFIX = "/api/v1/templates/career_sim/surfaces/"
_AGENT_EPISODE_SURFACE_PREFIX = (
    "/api/v1/templates/career_sim/agent-episode-surfaces/"
)
_WORKSPACE_READ_SURFACES = frozenset({"home", "episodes", "runtime-health"})
_EPISODE_READ_SURFACES = frozenset({
    "profiles", "timeline", "state", "events", "decisions", "energy",
    "relationships", "skills-health-wealth", "risks", "reviews",
    "promotions", "replay", "reports", "settings",
})
_HUMAN_READ_ROLES = frozenset({"owner", "operator", "approver", "viewer"})
_EPISODE_ID_RE = re.compile(r"(?:cep_[a-f0-9]{24}|bench_[a-z0-9_]{1,80})")


class _CareerReadCorePort:
    """C0-owned read policy; retains no signer or private-key path."""

    __slots__ = ("_conn", "_grant", "_identity_id")

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        grant: sqlite3.Row,
        identity_id: str,
    ) -> None:
        self._conn = conn
        self._conn.row_factory = sqlite3.Row
        self._grant = grant
        self._identity_id = identity_id

    def _active_grant(self, workspace_id: str) -> sqlite3.Row:
        if workspace_id != self._grant["workspace_id"]:
            raise PermissionError("Career grant workspace binding changed")
        current = TemplateCorePermissionGrantStore(self._conn).resolve(
            workspace_id=workspace_id,
            template_id="career_sim",
            subject_kind=self._grant["subject_kind"],
            subject_id=self._grant["subject_id"],
            action=READ_PERMISSION,
            scope_kind="workspace",
            scope_id=workspace_id,
        )
        if (
            current["grant_id"] != self._grant["grant_id"]
            or current["grant_hash"] != self._grant["grant_hash"]
            or current["state_hash"] != self._grant["state_hash"]
        ):
            raise PermissionError("Career grant lifecycle readback changed")
        return current

    def _account(self, identity_id: str, workspace_id: str) -> sqlite3.Row:
        if not identity_id.startswith("identity:"):
            raise PermissionError("Career identity reference is invalid")
        account_id = identity_id.removeprefix("identity:")
        account = self._conn.execute(
            """SELECT account_id,workspace_id,role,status,created_at
               FROM human_accounts WHERE account_id=?""",
            (account_id,),
        ).fetchone()
        if (
            account is None
            or account["workspace_id"] != workspace_id
            or account["status"] != "active"
            or account["role"] not in _HUMAN_READ_ROLES
        ):
            raise PermissionError("Career human identity is not active in this workspace")
        return account

    def _issue(
        self, payload: Mapping[str, Any], *, purpose: str, created_at: str,
    ) -> Mapping[str, Any]:
        issuer = CoreReceiptIssuer.from_environment(required=True)
        document = {**dict(payload), "issuer_key_id": issuer.key_id}
        envelope = issuer.issue_audited(
            self._conn, document, purpose=purpose, created_at=created_at,
        )
        return {"payload": envelope["payload"], "proof": envelope["proof"]}

    def read_authority(
        self, kind: str, reference: str, *, workspace_id: str,
    ) -> Mapping[str, Any]:
        grant = self._active_grant(workspace_id)
        if kind == "identity":
            if reference != self._identity_id:
                raise PermissionError("Career identity reference is not the granted subject")
            if self._grant["subject_kind"] == "human":
                self._account(reference, workspace_id)
        elif kind == "permission":
            if reference != grant["grant_id"]:
                raise PermissionError("Career permission reference is not an active grant")
        else:
            raise PermissionError("Career authority kind is not mounted for read surfaces")
        return self._issue(
            {
                "kind": kind,
                "id": reference,
                "workspace_id": workspace_id,
                "status": "active",
                "readback_ok": True,
                "grant_id": grant["grant_id"],
                "subject_kind": grant["subject_kind"],
                "subject_id": grant["subject_id"],
                "policy": "mis_core.namespaced_permission_grant/v1",
            },
            purpose="career.core.authority",
            created_at=grant["created_at"],
        )

    def authorize(
        self,
        *,
        identity_id: str,
        permission_id: str,
        action: str,
        workspace_id: str,
    ) -> Mapping[str, Any]:
        grant = self._active_grant(workspace_id)
        if (
            identity_id != self._identity_id
            or action != READ_PERMISSION
            or permission_id != grant["grant_id"]
        ):
            raise PermissionError("Career permission is not authorized by Core read policy")
        return self._issue(
            {
                "identity_id": identity_id,
                "permission_id": permission_id,
                "action": action,
                "workspace_id": workspace_id,
                "decision": "allow",
                "readback_ok": True,
                "grant_id": grant["grant_id"],
                "subject_kind": grant["subject_kind"],
                "subject_id": grant["subject_id"],
                "policy": "mis_core.namespaced_permission_grant/v1",
            },
            purpose="career.core.authorization",
            created_at=grant["created_at"],
        )


def _episode_id(query: Mapping[str, Any]) -> str:
    if set(map(str, query)) != {"episode_id"}:
        raise ValueError("Career episode read requires only episode_id")
    raw = query.get("episode_id")
    values = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    value = str(values[0] or "").strip() if len(values) == 1 else ""
    if _EPISODE_ID_RE.fullmatch(value) is None:
        raise ValueError("Career episode_id is invalid")
    return value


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
        if isinstance(scopes, list) and READ_PERMISSION in scopes and agent_id:
            return "agent", agent_id
    return None


def dispatch_career_http(
    conn: sqlite3.Connection,
    *,
    method: str,
    path: str,
    query: Mapping[str, Any],
    auth_context: Mapping[str, Any],
    career_database_path: Path,
) -> tuple[int, Mapping[str, Any]] | None:
    """Dispatch only the production-composed Career read surface subset."""

    if method != "GET":
        return None
    if path.startswith(_PUBLIC_SURFACE_PREFIX):
        surface = path.removeprefix(_PUBLIC_SURFACE_PREFIX)
        if surface in _EPISODE_READ_SURFACES:
            # The AppShell uses a human_session on this public route.  Until a
            # reviewed delegated-human Core read contract exists, leave the
            # route to the shared typed-unavailable dispatcher.
            return None
        if surface not in _WORKSPACE_READ_SURFACES:
            return None
        agent_episode_route = False
    elif path.startswith(_AGENT_EPISODE_SURFACE_PREFIX):
        surface = path.removeprefix(_AGENT_EPISODE_SURFACE_PREFIX)
        if surface not in _EPISODE_READ_SURFACES:
            return None
        agent_episode_route = True
    else:
        return None
    try:
        if not agent_episode_route:
            if query:
                raise ValueError("Career workspace read does not accept query fields")
        else:
            _episode_id(query)
    except ValueError as exc:
        return 400, {
            "api_version": API_CONTRACT_VERSION,
            "error_code": "career.query_invalid",
            "message": str(exc),
        }
    mode = str(auth_context.get("mode") or "")
    allowed_modes = (
        {"agent_token", "agent_session"}
        if agent_episode_route
        else {"human_session", "agent_token", "agent_session"}
    )
    if mode not in allowed_modes:
        status = 401 if not auth_context.get("mode") else 403
        return status, {
            "api_version": API_CONTRACT_VERSION,
            "error_code": (
                "template.authentication_required"
                if status == 401 else "template.permission_denied"
            ),
            "message": "Career read surface requires a bound Core permission",
        }
    workspace_id = str(auth_context.get("workspace_id") or "").strip()
    subject = _read_subject(auth_context)
    if not workspace_id:
        return 401, {
            "api_version": API_CONTRACT_VERSION,
            "error_code": "template.authentication_scope_missing",
            "message": "Career authentication lacks workspace binding",
        }
    if subject is None:
        return 403, {
            "api_version": API_CONTRACT_VERSION,
            "error_code": "template.permission_denied",
            "message": "Career authentication lacks a subject or namespaced scope",
        }
    try:
        grant = TemplateCorePermissionGrantStore(conn).resolve(
            workspace_id=workspace_id,
            template_id="career_sim",
            subject_kind=subject[0],
            subject_id=subject[1],
            action=READ_PERMISSION,
            scope_kind="workspace",
            scope_id=workspace_id,
        )
    except PermissionError:
        return 403, {
            "api_version": API_CONTRACT_VERSION,
            "error_code": "template.permission_denied",
            "message": "Career Core permission grant is missing, revoked, or ambiguous",
        }
    except sqlite3.Error:
        return 503, {
            "api_version": API_CONTRACT_VERSION,
            "error_code": "career.core_storage_unavailable",
            "message": "Career Core permission storage is unavailable",
            "false_success_omitted": True,
        }
    identity_id = f"identity:{subject[1]}"
    if agent_episode_route:
        # Production Core has no standard persisted project -> task -> plan ->
        # run relationship contract for Career.  Individual rows cannot prove
        # that relationship, so the adapter must not synthesize it or touch a
        # mutable domain snapshot before the missing authority is resolved.
        return 503, {
            "api_version": API_CONTRACT_VERSION,
            "error_code": "career.core_episode_relationship_unavailable",
            "message": "Career episode Core relationship authority is unavailable",
            "false_success_omitted": True,
        }
    permission = PermissionContext(
        workspace_id=workspace_id,
        core_identity_id=identity_id,
        core_permission_id=grant["grant_id"],
        actions=frozenset({READ_PERMISSION}),
    )
    try:
        service = create_service(
            str(career_database_path),
            core_port=_CareerReadCorePort(
                conn, grant=grant, identity_id=identity_id,
            ),
        )
        payload = surface_handler(service, permission, surface)
        if surface == "runtime-health" and payload["view"]["state"] == "degraded":
            return 503, {**payload, "false_success_omitted": True}
        return 200, payload
    except IntegrationUnavailable:
        return 503, {
            "api_version": API_CONTRACT_VERSION,
            "error_code": "career.core_receipt_authority_unavailable",
            "message": "Career Core receipt authority is unavailable",
            "false_success_omitted": True,
        }
    except (PermissionError, CareerError):
        return 403, {
            "api_version": API_CONTRACT_VERSION,
            "error_code": "template.permission_denied",
            "message": "Career Core read permission was denied",
        }
    except (KeyError, RuntimeError, TypeError, ValueError):
        return 503, {
            "api_version": API_CONTRACT_VERSION,
            "error_code": "career.core_receipt_authority_unavailable",
            "message": "Career Core receipt authority is unavailable",
            "false_success_omitted": True,
        }
    except sqlite3.Error:
        return 503, {
            "api_version": API_CONTRACT_VERSION,
            "error_code": "career.core_storage_unavailable",
            "message": "Career Core storage is unavailable",
            "false_success_omitted": True,
        }


__all__ = ["dispatch_career_http"]
