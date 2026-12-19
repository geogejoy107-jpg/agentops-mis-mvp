"""Core-owned, revocable permission grants shared by all templates."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Mapping
from typing import Any

from .contracts import (
    ContractViolation,
    canonical_json_sha256,
    manifest_content_sha256,
    validate_template_manifest,
)


PERMISSION_GRANT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS template_core_permission_grants_v1 (
    grant_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    template_id TEXT NOT NULL,
    subject_kind TEXT NOT NULL CHECK(subject_kind IN ('human','agent')),
    subject_id TEXT NOT NULL,
    action TEXT NOT NULL,
    scope_kind TEXT NOT NULL CHECK(scope_kind IN ('workspace','project')),
    scope_id TEXT NOT NULL,
    decision TEXT NOT NULL CHECK(decision IN ('allow','deny')),
    grant_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active','revoked')),
    created_at TEXT NOT NULL,
    revoked_at TEXT,
    state_hash TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_template_core_permission_grants_lookup_v1
ON template_core_permission_grants_v1(
    workspace_id,template_id,subject_kind,subject_id,action,scope_kind,scope_id,status
);
"""


class TemplateCorePermissionGrantStore:
    """Core administration plus integrity-checked permission readback."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row

    def register(self, **values: str) -> None:
        keys = (
            "grant_id", "workspace_id", "template_id", "subject_kind", "subject_id",
            "action", "scope_kind", "scope_id", "decision", "created_at",
        )
        document = {key: values.get(key, "") for key in keys}
        if (
            not all(isinstance(value, str) and value for value in document.values())
            or document["subject_kind"] not in {"human", "agent"}
            or document["scope_kind"] not in {"workspace", "project"}
            or document["decision"] not in {"allow", "deny"}
            or not document["action"].startswith(
                f"{document['template_id']}.permission."
            )
            or (
                document["scope_kind"] == "workspace"
                and document["scope_id"] != document["workspace_id"]
            )
        ):
            raise ValueError("Template Core permission grant is invalid")
        self._require_active_template(**document)
        grant_hash = canonical_json_sha256(document)
        existing = self.conn.execute(
            "SELECT * FROM template_core_permission_grants_v1 WHERE grant_id=?",
            (document["grant_id"],),
        ).fetchone()
        if existing is not None:
            self._verify_state(existing)
            if existing["grant_hash"] != grant_hash:
                raise ValueError("Template Core permission grant is immutable")
            if existing["status"] != "active":
                raise ValueError("Template Core permission grant cannot be reactivated")
        self._require_active_scope_and_subject(**document)
        state_hash = self._state_hash(grant_hash, "active", None)
        self.conn.execute(
            """INSERT INTO template_core_permission_grants_v1(
                   grant_id,workspace_id,template_id,subject_kind,subject_id,
                   action,scope_kind,scope_id,decision,grant_hash,status,created_at,
                   revoked_at,state_hash
               ) VALUES(?,?,?,?,?,?,?,?,?,?,'active',?,NULL,?)
               ON CONFLICT(grant_id) DO NOTHING""",
            tuple(document[key] for key in keys[:-1])
            + (grant_hash, document["created_at"], state_hash),
        )

    def materialize_once(self, **values: str) -> bool:
        """Create only when no grant/tombstone exists for the exact authority."""
        existing = self.conn.execute(
            """SELECT 1 FROM template_core_permission_grants_v1
               WHERE workspace_id=? AND template_id=? AND subject_kind=?
                 AND subject_id=? AND action=? AND scope_kind=? AND scope_id=?""",
            tuple(values[key] for key in (
                "workspace_id", "template_id", "subject_kind", "subject_id",
                "action", "scope_kind", "scope_id",
            )),
        ).fetchone()
        if existing is not None:
            return False
        self.register(**values)
        return True

    def revoke(self, *, grant_id: str, revoked_at: str) -> None:
        row = self.conn.execute(
            "SELECT * FROM template_core_permission_grants_v1 WHERE grant_id=?",
            (grant_id,),
        ).fetchone()
        if row is None or row["status"] != "active" or row["revoked_at"] is not None:
            raise ValueError("Template Core permission grant is missing or not active")
        self._verify_state(row)
        state_hash = self._state_hash(row["grant_hash"], "revoked", revoked_at)
        cursor = self.conn.execute(
            """UPDATE template_core_permission_grants_v1
               SET status='revoked',revoked_at=?,state_hash=?
               WHERE grant_id=? AND status='active'""",
            (revoked_at, state_hash, grant_id),
        )
        if cursor.rowcount != 1:
            raise ValueError("Template Core permission grant is missing or not active")

    def resolve(self, **authority: str) -> sqlite3.Row:
        keys = (
            "workspace_id", "template_id", "subject_kind", "subject_id",
            "action", "scope_kind", "scope_id",
        )
        rows = self.conn.execute(
            """SELECT * FROM template_core_permission_grants_v1
               WHERE workspace_id=? AND template_id=? AND subject_kind=?
                 AND subject_id=? AND action=? AND scope_kind=? AND scope_id=?
                 AND status='active'""",
            tuple(authority[key] for key in keys),
        ).fetchall()
        verified: list[sqlite3.Row] = []
        for row in rows:
            self._verify_state(row)
            document = {key: row[key] for key in (
                "grant_id", *keys, "decision", "created_at",
            )}
            if canonical_json_sha256(document) != row["grant_hash"]:
                raise PermissionError(
                    "Template Core permission grant failed integrity readback"
                )
            verified.append(row)
        try:
            self._require_active_template(**authority)
            self._require_active_scope_and_subject(**authority)
        except ValueError as exc:
            raise PermissionError(
                "Template Core grant template, subject, or scope is inactive"
            ) from exc
        if len(verified) != 1 or verified[0]["decision"] != "allow":
            raise PermissionError(
                "Template Core permission grant is missing, denied, revoked, or ambiguous"
            )
        return verified[0]

    @staticmethod
    def _state_hash(
        grant_hash: str, status: str, revoked_at: str | None,
    ) -> str:
        return canonical_json_sha256({
            "grant_hash": grant_hash, "status": status, "revoked_at": revoked_at,
        })

    def _verify_state(self, row: Mapping[str, Any]) -> None:
        if row["state_hash"] != self._state_hash(
            row["grant_hash"], row["status"], row["revoked_at"],
        ):
            raise PermissionError(
                "Template Core permission lifecycle failed integrity readback"
            )

    def _require_active_scope_and_subject(self, **value: str) -> None:
        workspace_id = value["workspace_id"]
        if value["scope_kind"] == "project" and self.conn.execute(
            """SELECT 1 FROM template_core_projects_v1
               WHERE workspace_id=? AND project_id=? AND status='active'""",
            (workspace_id, value["scope_id"]),
        ).fetchone() is None:
            raise ValueError("Template Core permission project scope is inactive")
        if value["subject_kind"] == "human":
            exists = self.conn.execute(
                """SELECT 1 FROM human_accounts
                   WHERE account_id=? AND workspace_id=? AND status='active'""",
                (value["subject_id"], workspace_id),
            ).fetchone()
        else:
            columns = {
                row["name"] for row in self.conn.execute(
                    "PRAGMA table_info(agents)"
                ).fetchall()
            }
            sql = "SELECT 1 FROM agents WHERE agent_id=?"
            parameters: tuple[str, ...] = (value["subject_id"],)
            if "workspace_id" in columns:
                sql += " AND workspace_id=?"
                parameters += (workspace_id,)
            if "status" in columns:
                sql += " AND status NOT IN ('disabled','revoked','deleted')"
            exists = self.conn.execute(sql, parameters).fetchone()
            memberships = self.conn.execute(
                """SELECT 1 FROM sqlite_master
                   WHERE type='table' AND name='workspace_agent_memberships'"""
            ).fetchone()
            if memberships and self.conn.execute(
                """SELECT 1 FROM workspace_agent_memberships
                   WHERE workspace_id=? AND agent_id=?""",
                (workspace_id, value["subject_id"]),
            ).fetchone() is None:
                exists = None
        if exists is None:
            raise ValueError("Template Core permission subject is missing or inactive")

    def _require_active_template(self, **value: str) -> None:
        """Fail closed unless the current installation still declares this grant."""

        installation = self.conn.execute(
            """SELECT publisher,version FROM template_installations_v1
               WHERE workspace_id=? AND template_id=? AND state='active'""",
            (value["workspace_id"], value["template_id"]),
        ).fetchone()
        if installation is None:
            raise ValueError("Template Core permission installation is inactive")
        package = self.conn.execute(
            """SELECT manifest_json,manifest_hash,signature_status,
                      compatibility_status,status
               FROM template_registry_packages_v1
               WHERE publisher=? AND template_id=? AND version=?""",
            (
                installation["publisher"], value["template_id"],
                installation["version"],
            ),
        ).fetchone()
        deployment_mode = str(
            os.environ.get("AGENTOPS_DEPLOYMENT_MODE") or "local"
        ).strip().lower()
        accepted_signatures = (
            {"verified", "unsigned_candidate"}
            if deployment_mode in {"local", "development", "test"}
            else {"verified"}
        )
        if (
            package is None
            or package["status"] != "validated"
            or package["compatibility_status"] != "compatible"
            or package["signature_status"] not in accepted_signatures
        ):
            raise ValueError("Template Core permission registry package is inactive")
        raw_manifest = package["manifest_json"]
        if not isinstance(raw_manifest, str) or len(raw_manifest.encode("utf-8")) > 262_144:
            raise ValueError("Template Core permission manifest is invalid")
        try:
            manifest = json.loads(raw_manifest)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Template Core permission manifest is invalid") from exc
        if not isinstance(manifest, Mapping):
            raise ValueError("Template Core permission manifest is invalid")
        integrity = manifest.get("integrity")
        if not isinstance(integrity, Mapping):
            raise ValueError("Template Core permission manifest integrity is invalid")
        signature = integrity.get("signature")
        if not isinstance(signature, Mapping):
            raise ValueError("Template Core permission manifest signature is invalid")
        frozen_hash = str(integrity.get("content_sha256") or "")
        if (
            manifest.get("publisher") != installation["publisher"]
            or manifest.get("id") != value["template_id"]
            or manifest.get("version") != installation["version"]
            or package["manifest_hash"] != frozen_hash
            or frozen_hash != manifest_content_sha256(manifest)
            or signature.get("status") != package["signature_status"]
        ):
            raise ValueError("Template Core permission manifest binding is invalid")
        if deployment_mode not in {"local", "development", "test"}:
            from .trust import TrustedManifestVerifier

            try:
                verifier = TrustedManifestVerifier.from_environment()
                if verifier is None:
                    raise ValueError(
                        "Template Core permission trust verifier is unavailable"
                    )
                validate_template_manifest(manifest, signature_verifier=verifier)
            except (ContractViolation, OSError, RuntimeError, ValueError) as exc:
                raise ValueError(
                    "Template Core permission manifest trust is invalid"
                ) from exc
        permissions = manifest.get("permissions")
        if not isinstance(permissions, list) or len(permissions) > 256:
            raise ValueError("Template Core permission declarations are invalid")
        declarations = [
            item for item in permissions
            if isinstance(item, dict) and item.get("action") == value["action"]
        ]
        if len(declarations) != 1:
            raise ValueError("Template Core permission declaration is missing")
        declaration = declarations[0]
        declared_scope = declaration.get("scope")
        scope_is_bounded = (
            declared_scope == value["scope_kind"]
            or (declared_scope == "workspace" and value["scope_kind"] == "project")
        )
        if (
            not scope_is_bounded
            or declaration.get("risk") != "low"
            or declaration.get("default") != "allow"
        ):
            raise ValueError("Template Core permission declaration is not grantable")


__all__ = ["PERMISSION_GRANT_SCHEMA_SQL", "TemplateCorePermissionGrantStore"]
