"""Transactional Template Platform v1 registry and lifecycle service.

The service is dependency-free and deliberately stores only Template Platform
state.  MIS Core remains authoritative for Workspace, Project, Task, Run,
Approval, Artifact, Evaluation, Audit, Evidence, Identity and Permission.  Core
identifiers are therefore references on commands and receipts, never duplicated
domain ledgers.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

from agentops_mis_core.approval_wall import prepared_action_hash

from .contracts import (
    ContractViolation,
    canonical_json_sha256,
    validate_event_envelope,
    validate_product_profile,
    validate_template_manifest,
)
from .protocols import PermissionDecision, TemplateErrorCode
from .sdk import TemplateEntrypointRegistry, TemplateSDKRegistrationError


PLATFORM_SCHEMA_VERSION = "template-platform-sqlite/v1"


class TemplatePlatformError(RuntimeError):
    """Stable machine-readable Template Platform error."""

    def __init__(
        self,
        code: TemplateErrorCode,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.details = dict(details or {})
        super().__init__(message)

    def as_dict(self) -> dict[str, Any]:
        return {
            "error": self.code.value,
            "message": str(self),
            "details": self.details,
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _decode(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    return json.loads(value)


def _semver_tuple(value: str) -> tuple[int, int, int]:
    core = value.split("+", 1)[0].split("-", 1)[0]
    major, minor, patch = core.split(".")
    return int(major), int(minor), int(patch)


def _matches_version_constraint(version: str, constraint: str) -> bool:
    candidate = _semver_tuple(version)
    value = constraint.strip()
    if not value or value == "*":
        return True
    if value.startswith("^"):
        floor = _semver_tuple(value[1:])
        ceiling = (floor[0] + 1, 0, 0) if floor[0] else (0, floor[1] + 1, 0)
        return floor <= candidate < ceiling
    if value.startswith("~"):
        floor = _semver_tuple(value[1:])
        return floor <= candidate < (floor[0], floor[1] + 1, 0)
    if value.startswith(">="):
        return candidate >= _semver_tuple(value[2:])
    return candidate == _semver_tuple(value)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS template_platform_schema_versions (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS template_registry_packages_v1 (
    publisher TEXT NOT NULL,
    template_id TEXT NOT NULL,
    version TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,
    signature_status TEXT NOT NULL,
    compatibility_status TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('validated','incompatible','disabled','archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(publisher, template_id, version),
    UNIQUE(template_id, version, manifest_hash)
);
CREATE INDEX IF NOT EXISTS idx_template_registry_lookup_v1
    ON template_registry_packages_v1(template_id, status, version);

CREATE TABLE IF NOT EXISTS template_extension_mounts_v1 (
    publisher TEXT NOT NULL,
    template_id TEXT NOT NULL,
    version TEXT NOT NULL,
    mount_json TEXT NOT NULL,
    mount_hash TEXT NOT NULL,
    mounted_at TEXT NOT NULL,
    PRIMARY KEY(publisher, template_id, version)
);

CREATE TABLE IF NOT EXISTS template_profiles_v1 (
    profile_id TEXT PRIMARY KEY,
    template_id TEXT NOT NULL,
    version TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    profile_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('validated','disabled','archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(template_id, profile_id, version)
);

CREATE TABLE IF NOT EXISTS template_installations_v1 (
    workspace_id TEXT NOT NULL,
    template_id TEXT NOT NULL,
    publisher TEXT NOT NULL,
    version TEXT NOT NULL,
    profile_id TEXT,
    state TEXT NOT NULL CHECK(state IN ('installed','active','disabled','uninstalled')),
    previous_version TEXT,
    previous_state TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    installed_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(workspace_id, template_id)
);

CREATE TABLE IF NOT EXISTS template_lifecycle_operations_v1 (
    operation_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    template_id TEXT NOT NULL,
    operation TEXT NOT NULL CHECK(operation IN ('install','activate','disable','upgrade','rollback','uninstall')),
    publisher TEXT NOT NULL,
    target_version TEXT,
    profile_id TEXT,
    previous_state TEXT,
    previous_version TEXT,
    expected_revision INTEGER NOT NULL,
    action_hash TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    prepared_run_id TEXT NOT NULL,
    prepared_audit_id TEXT NOT NULL,
    approval_id TEXT,
    approval_status TEXT NOT NULL DEFAULT 'pending' CHECK(approval_status IN ('pending','approved','rejected','expired')),
    status TEXT NOT NULL CHECK(status IN ('pending_approval','approved','executing','completed','failed')),
    error_code TEXT,
    error_summary TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(workspace_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS template_migration_backups_v1 (
    backup_id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    template_id TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    restored_at TEXT,
    FOREIGN KEY(operation_id) REFERENCES template_lifecycle_operations_v1(operation_id)
);

CREATE TABLE IF NOT EXISTS template_migration_plans_v1 (
    operation_id TEXT PRIMARY KEY,
    migration_ids_json TEXT NOT NULL,
    checksums_json TEXT NOT NULL,
    reversible INTEGER NOT NULL CHECK(reversible IN (0,1)),
    plan_hash TEXT NOT NULL,
    applied_at TEXT,
    readback_hash TEXT,
    receipt_hash TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(operation_id) REFERENCES template_lifecycle_operations_v1(operation_id)
);

CREATE TABLE IF NOT EXISTS template_migration_execution_receipts_v1 (
    operation_id TEXT NOT NULL,
    migration_id TEXT NOT NULL,
    direction TEXT NOT NULL CHECK(direction IN ('forward','reverse')),
    checksum TEXT NOT NULL,
    readback_hash TEXT NOT NULL,
    execution_hash TEXT NOT NULL,
    executed_at TEXT NOT NULL,
    PRIMARY KEY(operation_id, migration_id),
    FOREIGN KEY(operation_id) REFERENCES template_lifecycle_operations_v1(operation_id)
);

CREATE TABLE IF NOT EXISTS template_lifecycle_receipts_v1 (
    receipt_id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE,
    operation TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    template_id TEXT NOT NULL,
    previous_state TEXT,
    final_state TEXT NOT NULL,
    previous_version TEXT,
    final_version TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    transaction_id TEXT NOT NULL,
    readback_hash TEXT NOT NULL,
    receipt_hash TEXT NOT NULL,
    approval_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    audit_id TEXT NOT NULL,
    artifact_ids_json TEXT NOT NULL DEFAULT '[]',
    backup_id TEXT,
    migration_ids_json TEXT NOT NULL DEFAULT '[]',
    occurred_at TEXT NOT NULL,
    FOREIGN KEY(operation_id) REFERENCES template_lifecycle_operations_v1(operation_id)
);

CREATE TABLE IF NOT EXISTS template_migration_restore_receipts_v1 (
    restore_receipt_id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE,
    backup_id TEXT NOT NULL UNIQUE,
    workspace_id TEXT NOT NULL,
    template_id TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    approval_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    audit_id TEXT NOT NULL,
    readback_hash TEXT NOT NULL,
    receipt_hash TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    FOREIGN KEY(operation_id) REFERENCES template_lifecycle_operations_v1(operation_id),
    FOREIGN KEY(backup_id) REFERENCES template_migration_backups_v1(backup_id)
);

CREATE TABLE IF NOT EXISTS template_outbox_v1 (
    outbox_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    template_id TEXT NOT NULL,
    event_id TEXT NOT NULL UNIQUE,
    event_type TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    correlation_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    event_json TEXT NOT NULL,
    run_sequence_key TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','claimed','delivered','retry','dead_letter')),
    attempts INTEGER NOT NULL DEFAULT 0,
    consumer_id TEXT,
    claimed_at TEXT,
    lease_until TEXT,
    next_attempt_at TEXT,
    delivery_receipt_hash TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(workspace_id, run_sequence_key, sequence)
);

CREATE INDEX IF NOT EXISTS idx_template_outbox_claim_v1
ON template_outbox_v1(status,next_attempt_at,created_at);

CREATE INDEX IF NOT EXISTS idx_template_outbox_workspace_correlation_v1
ON template_outbox_v1(workspace_id,correlation_id);

CREATE TABLE IF NOT EXISTS template_dead_letters_v1 (
    dead_letter_id TEXT PRIMARY KEY,
    outbox_id TEXT NOT NULL UNIQUE,
    reason TEXT NOT NULL,
    event_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    replayed_at TEXT,
    FOREIGN KEY(outbox_id) REFERENCES template_outbox_v1(outbox_id)
);
"""


class TemplatePlatformService:
    """SQLite-backed Registry, Profile, Lifecycle and transactional Outbox."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        mis_version: str = "1.6.0",
        signature_verifier: Callable[
            [Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]
        ]
        | None = None,
        allow_unsigned_candidates: bool = True,
        entrypoints: TemplateEntrypointRegistry | None = None,
    ) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.mis_version = mis_version
        self.signature_verifier = signature_verifier
        self.allow_unsigned_candidates = allow_unsigned_candidates
        self.entrypoints = entrypoints

    def initialize(self) -> None:
        with self.conn:
            self.conn.executescript(SCHEMA_SQL)
            columns = {
                row[1]
                for row in self.conn.execute(
                    "PRAGMA table_info(template_lifecycle_operations_v1)"
                ).fetchall()
            }
            if "prepared_run_id" not in columns:
                self.conn.execute(
                    "ALTER TABLE template_lifecycle_operations_v1 ADD COLUMN prepared_run_id TEXT NOT NULL DEFAULT ''"
                )
            if "prepared_audit_id" not in columns:
                self.conn.execute(
                    "ALTER TABLE template_lifecycle_operations_v1 ADD COLUMN prepared_audit_id TEXT NOT NULL DEFAULT ''"
                )
            receipt_columns = {
                row[1]
                for row in self.conn.execute(
                    "PRAGMA table_info(template_lifecycle_receipts_v1)"
                ).fetchall()
            }
            if "migration_ids_json" not in receipt_columns:
                self.conn.execute(
                    "ALTER TABLE template_lifecycle_receipts_v1 ADD COLUMN migration_ids_json TEXT NOT NULL DEFAULT '[]'"
                )
            outbox_columns = {
                row[1]
                for row in self.conn.execute(
                    "PRAGMA table_info(template_outbox_v1)"
                ).fetchall()
            }
            if "claimed_at" not in outbox_columns:
                self.conn.execute(
                    "ALTER TABLE template_outbox_v1 ADD COLUMN claimed_at TEXT"
                )
            if "lease_until" not in outbox_columns:
                self.conn.execute(
                    "ALTER TABLE template_outbox_v1 ADD COLUMN lease_until TEXT"
                )
            self.conn.execute(
                "INSERT OR IGNORE INTO template_platform_schema_versions(version,applied_at) VALUES(?,?)",
                (PLATFORM_SCHEMA_VERSION, _utc_now()),
            )

    def register_manifest(
        self,
        manifest: Mapping[str, Any],
        *,
        signature_verifier: Callable[
            [Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]
        ]
        | None = None,
    ) -> dict[str, Any]:
        try:
            data = validate_template_manifest(
                manifest,
                signature_verifier=signature_verifier or self.signature_verifier,
            )
        except ContractViolation as exc:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_MANIFEST,
                "Template manifest validation failed.",
                details={"violations": list(exc.errors)},
            ) from exc
        signature_status = data["integrity"]["signature"]["status"]
        if signature_status == "unsigned_candidate" and not self.allow_unsigned_candidates:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_MANIFEST,
                "Unsigned candidate manifests are disabled in this environment.",
            )
        mount: dict[str, Any] | None = None
        if signature_status == "verified" and not self.allow_unsigned_candidates:
            if self.entrypoints is None:
                raise TemplatePlatformError(
                    TemplateErrorCode.DEPENDENCY_UNAVAILABLE,
                    "Production template registration requires a startup entrypoint allowlist.",
                )
            try:
                mount = self.entrypoints.mount_manifest(data)
            except TemplateSDKRegistrationError as exc:
                raise TemplatePlatformError(
                    TemplateErrorCode.DEPENDENCY_UNAVAILABLE,
                    "A declared template extension is not mounted by trusted startup code.",
                    details={"violations": list(exc.errors)},
                ) from exc
        compatible = _semver_tuple(data["min_mis_version"]) <= _semver_tuple(
            self.mis_version
        )
        status = "validated" if compatible else "incompatible"
        compatibility = "compatible" if compatible else "mis_version_too_old"
        now = _utc_now()
        manifest_hash = data["integrity"]["content_sha256"]
        key = (data["publisher"], data["id"], data["version"])
        existing = self.conn.execute(
            "SELECT * FROM template_registry_packages_v1 WHERE publisher=? AND template_id=? AND version=?",
            key,
        ).fetchone()
        if existing and existing["manifest_hash"] != manifest_hash:
            raise TemplatePlatformError(
                TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                "Package identity already exists with different content.",
                details={"publisher": key[0], "template_id": key[1], "version": key[2]},
            )
        with self.conn:
            self.conn.execute(
                """INSERT INTO template_registry_packages_v1(
                    publisher,template_id,version,manifest_json,manifest_hash,
                    signature_status,compatibility_status,status,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(publisher,template_id,version) DO UPDATE SET
                    compatibility_status=excluded.compatibility_status,
                    updated_at=excluded.updated_at
                """,
                (
                    *key,
                    _json(data),
                    manifest_hash,
                    signature_status,
                    compatibility,
                    status,
                    now,
                    now,
                ),
            )
            if mount is not None:
                self.conn.execute(
                    """INSERT INTO template_extension_mounts_v1(
                       publisher,template_id,version,mount_json,mount_hash,mounted_at
                       ) VALUES(?,?,?,?,?,?)
                       ON CONFLICT(publisher,template_id,version) DO UPDATE SET
                         mount_json=excluded.mount_json,mount_hash=excluded.mount_hash,
                         mounted_at=excluded.mounted_at""",
                    (*key, _json(mount), mount["mount_hash"], now),
                )
        return self.get_package(data["id"], data["version"], data["publisher"])

    def get_package(
        self, template_id: str, version: str, publisher: str = "agentops-mis"
    ) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM template_registry_packages_v1 WHERE publisher=? AND template_id=? AND version=?",
            (publisher, template_id, version),
        ).fetchone()
        if not row:
            raise TemplatePlatformError(
                TemplateErrorCode.NOT_INSTALLED,
                "Template package was not found.",
                details={"template_id": template_id, "version": version},
            )
        return self._package_public(row)

    def list_packages(
        self, *, template_id: str | None = None, include_archived: bool = False
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if template_id:
            where.append("template_id=?")
            params.append(template_id)
        if not include_archived:
            where.append("status!='archived'")
        clause = " WHERE " + " AND ".join(where) if where else ""
        rows = self.conn.execute(
            "SELECT * FROM template_registry_packages_v1"
            + clause
            + " ORDER BY template_id, version",
            params,
        ).fetchall()
        return [self._package_public(row) for row in rows]

    def resolve_package(
        self,
        template_id: str,
        version_constraint: str = "*",
        *,
        publisher: str = "agentops-mis",
    ) -> dict[str, Any]:
        candidates = [
            package
            for package in self.list_packages(template_id=template_id)
            if package["publisher"] == publisher
            and package["status"] == "validated"
            and package["compatibility_status"] == "compatible"
            and _matches_version_constraint(package["version"], version_constraint)
        ]
        if not candidates:
            raise TemplatePlatformError(
                TemplateErrorCode.INCOMPATIBLE_VERSION,
                "No validated package satisfies the requested version constraint.",
                details={
                    "template_id": template_id,
                    "version_constraint": version_constraint,
                },
            )
        return max(candidates, key=lambda item: _semver_tuple(item["version"]))

    def set_package_status(
        self,
        template_id: str,
        version: str,
        status: str,
        *,
        publisher: str = "agentops-mis",
    ) -> dict[str, Any]:
        if status not in {"validated", "disabled", "archived"}:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE,
                "Registry package status transition is invalid.",
            )
        package = self.get_package(template_id, version, publisher)
        if status == "validated" and package["compatibility_status"] != "compatible":
            raise TemplatePlatformError(
                TemplateErrorCode.INCOMPATIBLE_VERSION,
                "An incompatible package cannot be enabled.",
            )
        if status == "archived":
            active = self.conn.execute(
                """SELECT COUNT(*) FROM template_installations_v1
                   WHERE template_id=? AND publisher=? AND version=? AND state!='uninstalled'""",
                (template_id, publisher, version),
            ).fetchone()[0]
            if active:
                raise TemplatePlatformError(
                    TemplateErrorCode.INVALID_STATE,
                    "An installed package version cannot be archived.",
                    details={"active_installations": int(active)},
                )
        with self.conn:
            self.conn.execute(
                """UPDATE template_registry_packages_v1 SET status=?,updated_at=?
                   WHERE publisher=? AND template_id=? AND version=?""",
                (status, _utc_now(), publisher, template_id, version),
            )
        return self.get_package(template_id, version, publisher)

    def register_profile(self, profile: Mapping[str, Any]) -> dict[str, Any]:
        try:
            data = validate_product_profile(profile)
        except ContractViolation as exc:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_MANIFEST,
                "Product profile validation failed.",
                details={"violations": list(exc.errors)},
            ) from exc
        encoded = _json(data)
        profile_hash = canonical_json_sha256(data)
        now = _utc_now()
        existing = self.conn.execute(
            "SELECT profile_hash FROM template_profiles_v1 WHERE profile_id=?",
            (data["id"],),
        ).fetchone()
        if existing and existing["profile_hash"] != profile_hash:
            raise TemplatePlatformError(
                TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                "Product profile id already exists with different content.",
                details={"profile_id": data["id"]},
            )
        with self.conn:
            self.conn.execute(
                """INSERT INTO template_profiles_v1(
                    profile_id,template_id,version,profile_json,profile_hash,status,created_at,updated_at
                ) VALUES(?,?,?,?,?,'validated',?,?)
                ON CONFLICT(profile_id) DO UPDATE SET updated_at=excluded.updated_at""",
                (
                    data["id"],
                    data["template_id"],
                    data["version"],
                    encoded,
                    profile_hash,
                    now,
                    now,
                ),
            )
        return self.get_profile(data["id"])

    def get_profile(self, profile_id: str) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM template_profiles_v1 WHERE profile_id=?", (profile_id,)
        ).fetchone()
        if not row:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_MANIFEST,
                "Product profile was not found.",
                details={"profile_id": profile_id},
            )
        data = dict(row)
        data["profile"] = _decode(data.pop("profile_json"), {})
        return data

    def list_profiles(self, *, template_id: str | None = None) -> list[dict[str, Any]]:
        params: tuple[Any, ...] = ()
        clause = " WHERE status!='archived'"
        if template_id:
            clause += " AND template_id=?"
            params = (template_id,)
        rows = self.conn.execute(
            "SELECT * FROM template_profiles_v1"
            + clause
            + " ORDER BY template_id, profile_id, version",
            params,
        ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            data["profile"] = _decode(data.pop("profile_json"), {})
            result.append(data)
        return result

    def prepare_lifecycle(
        self,
        *,
        workspace_id: str,
        template_id: str,
        operation: str,
        actor_id: str,
        idempotency_key: str,
        publisher: str = "agentops-mis",
        target_version: str | None = None,
        profile_id: str | None = None,
        run_id: str,
        audit_id: str,
    ) -> dict[str, Any]:
        if operation not in {
            "install",
            "activate",
            "disable",
            "upgrade",
            "rollback",
            "uninstall",
        }:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE, "Unknown lifecycle operation."
            )
        for name, value in {
            "workspace_id": workspace_id,
            "template_id": template_id,
            "actor_id": actor_id,
            "idempotency_key": idempotency_key,
            "run_id": run_id,
            "audit_id": audit_id,
        }.items():
            if not isinstance(value, str) or not value.strip():
                raise TemplatePlatformError(
                    TemplateErrorCode.INVALID_STATE, f"{name} is required."
                )
        existing = self.conn.execute(
            "SELECT * FROM template_lifecycle_operations_v1 WHERE workspace_id=? AND idempotency_key=?",
            (workspace_id, idempotency_key),
        ).fetchone()
        installation = self._installation_row(workspace_id, template_id)
        previous_state = installation["state"] if installation else None
        previous_version = installation["version"] if installation else None
        expected_revision = installation["revision"] if installation else 0
        self._validate_operation_source(operation, previous_state, installation)
        resolved_version = self._resolve_target_version(
            operation,
            template_id,
            publisher,
            target_version,
            installation,
        )
        if profile_id:
            profile = self.get_profile(profile_id)
            if profile["template_id"] != template_id or profile["status"] != "validated":
                raise TemplatePlatformError(
                    TemplateErrorCode.INVALID_MANIFEST,
                    "Profile does not belong to this template or is disabled.",
                )
        action = {
            "workspace_id": workspace_id,
            "template_id": template_id,
            "operation": operation,
            "publisher": publisher,
            "target_version": resolved_version,
            "profile_id": profile_id,
            "previous_state": previous_state,
            "previous_version": previous_version,
            "expected_revision": expected_revision,
            "actor_id": actor_id,
            "run_id": run_id,
            "audit_id": audit_id,
        }
        action_hash = canonical_json_sha256(action)
        if existing:
            if existing["action_hash"] != action_hash:
                raise TemplatePlatformError(
                    TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                    "Idempotency key is already bound to a different lifecycle action.",
                )
            return self._operation_public(existing)
        operation_id = _new_id("tplop")
        now = _utc_now()
        with self.conn:
            self.conn.execute(
                """INSERT INTO template_lifecycle_operations_v1(
                    operation_id,workspace_id,template_id,operation,publisher,target_version,
                    profile_id,previous_state,previous_version,expected_revision,action_hash,
                    idempotency_key,actor_id,prepared_run_id,prepared_audit_id,
                    status,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending_approval',?,?)""",
                (
                    operation_id,
                    workspace_id,
                    template_id,
                    operation,
                    publisher,
                    resolved_version,
                    profile_id,
                    previous_state,
                    previous_version,
                    expected_revision,
                    action_hash,
                    idempotency_key,
                    actor_id,
                    run_id,
                    audit_id,
                    now,
                    now,
                ),
            )
            self._append_event(
                workspace_id=workspace_id,
                template_id=template_id,
                event_type=f"{template_id}.lifecycle.{operation}.previewed",
                idempotency_key=f"{idempotency_key}:preview",
                correlation_id=operation_id,
                run_id=run_id,
                actor_id=actor_id,
                payload={"operation_id": operation_id, "action_hash": action_hash},
                evidence_refs=[f"run:{run_id}", f"audit:{audit_id}"],
            )
            if operation in {"upgrade", "rollback"}:
                plan = self._build_migration_plan(
                    workspace_id, template_id, resolved_version, operation=operation
                )
                self.conn.execute(
                    """INSERT INTO template_migration_plans_v1(
                        operation_id,migration_ids_json,checksums_json,reversible,
                        plan_hash,created_at,updated_at
                    ) VALUES(?,?,?,?,?,?,?)""",
                    (
                        operation_id,
                        _json(plan["migration_ids"]),
                        _json(plan["checksums"]),
                        int(plan["reversible"]),
                        plan["plan_hash"],
                        now,
                        now,
                    ),
                )
        return self.get_operation(operation_id)

    def dry_run_migration(
        self, workspace_id: str, template_id: str, target_version: str
    ) -> dict[str, Any]:
        """Return an immutable, checksum-bound migration plan without mutating state."""
        return self._build_migration_plan(
            workspace_id, template_id, target_version, operation="upgrade"
        )

    def get_migration_plan(self, operation_id: str) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM template_migration_plans_v1 WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
        if not row:
            raise TemplatePlatformError(
                TemplateErrorCode.MIGRATION_FAILED,
                "A checksum-bound migration plan was not found for this operation.",
            )
        data = dict(row)
        data["migration_ids"] = _decode(data.pop("migration_ids_json"), [])
        data["checksums"] = _decode(data.pop("checksums_json"), {})
        data["reversible"] = bool(data["reversible"])
        operation = self._operation_row(operation_id)
        canonical_plan = {
            "workspace_id": operation["workspace_id"],
            "template_id": operation["template_id"],
            "operation": operation["operation"],
            "from_version": operation["previous_version"],
            "to_version": operation["target_version"],
            "migration_ids": data["migration_ids"],
            "checksums": data["checksums"],
            "reversible": data["reversible"],
            "silent_data_loss": "deny",
            "historical_readability": True,
        }
        if canonical_json_sha256(canonical_plan) != data["plan_hash"]:
            raise TemplatePlatformError(
                TemplateErrorCode.MIGRATION_FAILED,
                "Persisted migration plan checksum verification failed.",
            )
        return data

    def get_migration_backup(self, backup_id: str) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM template_migration_backups_v1 WHERE backup_id=?",
            (backup_id,),
        ).fetchone()
        if not row:
            raise TemplatePlatformError(
                TemplateErrorCode.MIGRATION_FAILED, "Migration backup was not found."
            )
        data = dict(row)
        data["snapshot"] = _decode(data.pop("snapshot_json"), {})
        if canonical_json_sha256(data["snapshot"]) != data["snapshot_hash"]:
            raise TemplatePlatformError(
                TemplateErrorCode.MIGRATION_FAILED,
                "Migration backup checksum verification failed.",
            )
        return data

    def create_migration_backup(self, operation_id: str) -> dict[str, Any]:
        """Persist the unique pre-migration snapshot for an approved operation."""
        operation = self._operation_row(operation_id)
        if (
            operation["operation"] not in {"upgrade", "rollback"}
            or operation["status"] != "approved"
            or operation["approval_status"] != "approved"
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_REQUIRED,
                "Migration backup requires one exact approved upgrade or rollback.",
            )
        existing = self.conn.execute(
            "SELECT backup_id FROM template_migration_backups_v1 WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
        if existing:
            return self.get_migration_backup(existing["backup_id"])
        installation = self._installation_row(
            operation["workspace_id"], operation["template_id"]
        )
        if not installation:
            raise TemplatePlatformError(
                TemplateErrorCode.NOT_INSTALLED,
                "Migration backup requires an installed template.",
            )
        with self.conn:
            backup_id = self._backup_installation(operation_id, installation)
        return self.get_migration_backup(backup_id)

    def restore_migration_backup(
        self,
        operation_id: str,
        backup_id: str,
        *,
        action_hash: str,
        run_id: str,
        audit_id: str,
        core_prepared_action: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Restore an exact pre-migration snapshot after a failed approved operation."""
        operation = self._operation_row(operation_id)
        existing = self.conn.execute(
            "SELECT * FROM template_migration_restore_receipts_v1 WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
        if existing:
            if (
                existing["backup_id"] != backup_id
                or existing["action_hash"] != action_hash
                or existing["run_id"] != run_id
                or existing["audit_id"] != audit_id
            ):
                raise TemplatePlatformError(
                    TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                    "Restore replay differs from the persisted restore receipt.",
                )
            return self._restore_receipt_public(existing)
        self._require_core_authority_argument(core_prepared_action)
        if operation["status"] != "failed" or operation["approval_status"] != "approved":
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE,
                "Only a failed, approved migration operation may be restored.",
            )
        if (
            action_hash != operation["action_hash"]
            or run_id != operation["prepared_run_id"]
            or audit_id != operation["prepared_audit_id"]
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.ACTION_HASH_MISMATCH,
                "Restore is not bound to the approved migration action.",
            )
        backup = self.get_migration_backup(backup_id)
        if (
            backup["operation_id"] != operation_id
            or backup["workspace_id"] != operation["workspace_id"]
            or backup["template_id"] != operation["template_id"]
            or backup["restored_at"]
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.MIGRATION_FAILED,
                "Backup does not belong to this unrestored migration operation.",
            )
        snapshot = backup["snapshot"]
        now = _utc_now()
        restore_receipt_id = _new_id("tplrestore")
        with self.conn:
            self.conn.execute(
                """UPDATE template_installations_v1 SET publisher=?,version=?,profile_id=?,
                   state=?,previous_version=?,previous_state=?,revision=?,installed_at=?,updated_at=?
                   WHERE workspace_id=? AND template_id=?""",
                (
                    snapshot["publisher"], snapshot["version"], snapshot["profile_id"],
                    snapshot["state"], snapshot["previous_version"], snapshot["previous_state"],
                    snapshot["revision"], snapshot["installed_at"], now,
                    operation["workspace_id"], operation["template_id"],
                ),
            )
            self.conn.execute(
                "UPDATE template_migration_backups_v1 SET restored_at=? WHERE backup_id=?",
                (now, backup_id),
            )
            if core_prepared_action is not None:
                self._consume_core_prepared_action(
                    operation,
                    core_prepared_action,
                    receipt_id=restore_receipt_id,
                    consumed_at=now,
                )
            readback = self.get_installation(
                operation["workspace_id"], operation["template_id"]
            )
            readback_hash = canonical_json_sha256(readback)
            receipt_payload = {
                "restore_receipt_id": restore_receipt_id,
                "operation_id": operation_id,
                "backup_id": backup_id,
                "workspace_id": operation["workspace_id"],
                "template_id": operation["template_id"],
                "action_hash": operation["action_hash"],
                "approval_id": operation["approval_id"],
                "run_id": run_id,
                "audit_id": audit_id,
                "readback_hash": readback_hash,
                "occurred_at": now,
            }
            receipt_hash = canonical_json_sha256(receipt_payload)
            self.conn.execute(
                """INSERT INTO template_migration_restore_receipts_v1(
                    restore_receipt_id,operation_id,backup_id,workspace_id,template_id,
                    action_hash,approval_id,run_id,audit_id,readback_hash,receipt_hash,occurred_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    restore_receipt_id, operation_id, backup_id,
                    operation["workspace_id"], operation["template_id"],
                    operation["action_hash"], operation["approval_id"], run_id,
                    audit_id, readback_hash, receipt_hash, now,
                ),
            )
            self._append_event(
                workspace_id=operation["workspace_id"],
                template_id=operation["template_id"],
                event_type=f"{operation['template_id']}.migration.restored",
                idempotency_key=f"{operation['idempotency_key']}:restore",
                correlation_id=operation_id,
                run_id=run_id,
                actor_id=operation["actor_id"],
                payload={
                    "operation_id": operation_id,
                    "backup_id": backup_id,
                    "restore_receipt_id": restore_receipt_id,
                    "receipt_hash": receipt_hash,
                },
                evidence_refs=[f"run:{run_id}", f"audit:{audit_id}"],
            )
        receipt = self.conn.execute(
            "SELECT * FROM template_migration_restore_receipts_v1 WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
        if not receipt:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Migration restore receipt was not persisted.",
            )
        return self._restore_receipt_public(receipt)

    def _restore_receipt_public(self, row: sqlite3.Row) -> dict[str, Any]:
        payload = dict(row)
        receipt_hash = payload.pop("receipt_hash")
        if canonical_json_sha256(payload) != receipt_hash:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Migration restore receipt hash verification failed.",
            )
        readback = self.get_installation(payload["workspace_id"], payload["template_id"])
        current_readback_matches = (
            canonical_json_sha256(readback) == payload["readback_hash"]
        )
        return {
            **payload,
            "receipt_hash": receipt_hash,
            "restored": True,
            "readback": readback,
            "current_readback_matches": current_readback_matches,
        }

    def record_approval(
        self,
        operation_id: str,
        *,
        approval_id: str,
        approval_status: str,
        approved_action_hash: str,
    ) -> dict[str, Any]:
        if approval_status not in {"approved", "rejected", "expired"}:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID, "Approval status is invalid."
            )
        row = self._operation_row(operation_id)
        if approved_action_hash != row["action_hash"]:
            raise TemplatePlatformError(
                TemplateErrorCode.ACTION_HASH_MISMATCH,
                "Approval does not bind the prepared lifecycle action.",
            )
        if row["status"] == "completed":
            return self.get_operation(operation_id)
        next_status = "approved" if approval_status == "approved" else "failed"
        now = _utc_now()
        with self.conn:
            self.conn.execute(
                """UPDATE template_lifecycle_operations_v1
                   SET approval_id=?, approval_status=?, status=?,
                       error_code=?, error_summary=?, updated_at=?
                   WHERE operation_id=?""",
                (
                    approval_id,
                    approval_status,
                    next_status,
                    None
                    if approval_status == "approved"
                    else TemplateErrorCode.APPROVAL_INVALID.value,
                    None
                    if approval_status == "approved"
                    else f"approval {approval_status}",
                    now,
                    operation_id,
                ),
            )
        return self.get_operation(operation_id)

    def execute_lifecycle(
        self,
        operation_id: str,
        *,
        run_id: str,
        audit_id: str,
        artifact_ids: Sequence[str] = (),
        core_prepared_action: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        row = self._operation_row(operation_id)
        existing_receipt = self.conn.execute(
            "SELECT * FROM template_lifecycle_receipts_v1 WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
        if existing_receipt:
            public = self._receipt_public(existing_receipt)
            if (
                public["run_id"] != run_id
                or public["audit_id"] != audit_id
                or tuple(public["artifact_ids"]) != tuple(artifact_ids)
            ):
                raise TemplatePlatformError(
                    TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                    "Lifecycle replay differs from the persisted receipt.",
                )
            return public
        self._require_core_authority_argument(core_prepared_action)
        if row["status"] != "approved" or row["approval_status"] != "approved":
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_REQUIRED,
                "Lifecycle action requires a matching approved MIS Approval.",
            )
        if run_id != row["prepared_run_id"] or audit_id != row["prepared_audit_id"]:
            raise TemplatePlatformError(
                TemplateErrorCode.ACTION_HASH_MISMATCH,
                "Execution references do not match the approved lifecycle preview.",
                details={
                    "expected_run_id": row["prepared_run_id"],
                    "expected_audit_id": row["prepared_audit_id"],
                },
            )
        installation = self._installation_row(row["workspace_id"], row["template_id"])
        actual_revision = installation["revision"] if installation else 0
        if actual_revision != row["expected_revision"]:
            raise TemplatePlatformError(
                TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                "Installation changed after preview; prepare the action again.",
                details={"expected_revision": row["expected_revision"], "actual_revision": actual_revision},
            )
        self._validate_operation_source(
            row["operation"], installation["state"] if installation else None, installation
        )
        transaction_id = _new_id("tpltx")
        receipt_id = _new_id("tplrcp")
        now = _utc_now()
        backup_id: str | None = None
        migration_ids: list[str] = []
        migration_plan: dict[str, Any] | None = None
        if row["operation"] in {"upgrade", "rollback"}:
            migration_plan = self.get_migration_plan(operation_id)
            current_plan = self._build_migration_plan(
                row["workspace_id"], row["template_id"], row["target_version"],
                operation=row["operation"],
            )
            if current_plan["plan_hash"] != migration_plan["plan_hash"]:
                raise TemplatePlatformError(
                    TemplateErrorCode.MIGRATION_FAILED,
                    "Migration declarations changed after approval preview.",
                )
            migration_ids = list(migration_plan["migration_ids"])
        if row["operation"] in {"upgrade", "rollback", "uninstall"} and installation:
            # The backup commits independently so a failed migration cannot erase it.
            existing_backup = self.conn.execute(
                "SELECT backup_id FROM template_migration_backups_v1 WHERE operation_id=?",
                (operation_id,),
            ).fetchone()
            if existing_backup:
                backup_id = existing_backup["backup_id"]
            else:
                with self.conn:
                    backup_id = self._backup_installation(operation_id, installation)
        try:
            with self.conn:
                self.conn.execute(
                    "UPDATE template_lifecycle_operations_v1 SET status='executing',updated_at=? WHERE operation_id=?",
                    (now, operation_id),
                )
                if core_prepared_action is not None:
                    self._consume_core_prepared_action(
                        row,
                        core_prepared_action,
                        receipt_id=receipt_id,
                        consumed_at=now,
                    )
                if migration_plan:
                    self._execute_migration_entrypoints(row, migration_plan, now)
                final_state, final_version, previous_version = self._apply_operation(
                    row, installation, now
                )
                readback = self.get_installation(row["workspace_id"], row["template_id"])
                readback_hash = canonical_json_sha256(readback)
                receipt_payload = {
                    "receipt_id": receipt_id,
                    "operation_id": operation_id,
                    "operation": row["operation"],
                    "workspace_id": row["workspace_id"],
                    "template_id": row["template_id"],
                    "previous_state": row["previous_state"],
                    "final_state": final_state,
                    "previous_version": previous_version,
                    "final_version": final_version,
                    "action_hash": row["action_hash"],
                    "idempotency_key": row["idempotency_key"],
                    "transaction_id": transaction_id,
                    "readback_hash": readback_hash,
                    "approval_id": row["approval_id"],
                    "run_id": run_id,
                    "audit_id": audit_id,
                    "artifact_ids": list(artifact_ids),
                    "backup_id": backup_id,
                    "migration_ids": migration_ids,
                    "occurred_at": now,
                }
                receipt_hash = canonical_json_sha256(receipt_payload)
                self.conn.execute(
                    """INSERT INTO template_lifecycle_receipts_v1(
                        receipt_id,operation_id,operation,workspace_id,template_id,
                        previous_state,final_state,previous_version,final_version,
                        action_hash,idempotency_key,transaction_id,readback_hash,receipt_hash,
                        approval_id,run_id,audit_id,artifact_ids_json,backup_id,
                        migration_ids_json,occurred_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        receipt_id,
                        operation_id,
                        row["operation"],
                        row["workspace_id"],
                        row["template_id"],
                        row["previous_state"],
                        final_state,
                        previous_version,
                        final_version,
                        row["action_hash"],
                        row["idempotency_key"],
                        transaction_id,
                        readback_hash,
                        receipt_hash,
                        row["approval_id"],
                        run_id,
                        audit_id,
                        _json(list(artifact_ids)),
                        backup_id,
                        _json(migration_ids),
                        now,
                    ),
                )
                if migration_plan:
                    self.conn.execute(
                        """UPDATE template_migration_plans_v1
                           SET applied_at=?,readback_hash=?,receipt_hash=?,updated_at=?
                           WHERE operation_id=?""",
                        (now, readback_hash, receipt_hash, now, operation_id),
                    )
                self.conn.execute(
                    "UPDATE template_lifecycle_operations_v1 SET status='completed',updated_at=? WHERE operation_id=?",
                    (now, operation_id),
                )
                for phase, payload in (
                    ("executed", {"transaction_id": transaction_id}),
                    ("readback", {"readback_hash": readback_hash}),
                    (
                        "receipt",
                        {"receipt_id": receipt_id, "receipt_hash": receipt_hash},
                    ),
                ):
                    self._append_event(
                        workspace_id=row["workspace_id"],
                        template_id=row["template_id"],
                        event_type=(
                            f"{row['template_id']}.lifecycle.{row['operation']}.{phase}"
                        ),
                        idempotency_key=f"{row['idempotency_key']}:{phase}",
                        correlation_id=operation_id,
                        run_id=run_id,
                        actor_id=row["actor_id"],
                        payload={"operation_id": operation_id, **payload},
                        evidence_refs=[
                            f"run:{run_id}",
                            f"audit:{audit_id}",
                            *(f"artifact:{item}" for item in artifact_ids),
                        ],
                    )
        except TemplatePlatformError as exc:
            with self.conn:
                self.conn.execute(
                    """UPDATE template_lifecycle_operations_v1
                       SET status='failed',error_code=?,error_summary=?,updated_at=?
                       WHERE operation_id=?""",
                    (exc.code.value, type(exc).__name__, _utc_now(), operation_id),
                )
            raise
        except Exception as exc:
            with self.conn:
                self.conn.execute(
                    """UPDATE template_lifecycle_operations_v1
                       SET status='failed',error_code=?,error_summary=?,updated_at=?
                       WHERE operation_id=?""",
                    (
                        TemplateErrorCode.READBACK_FAILED.value,
                        type(exc).__name__,
                        _utc_now(),
                        operation_id,
                    ),
                )
            raise TemplatePlatformError(
                TemplateErrorCode.READBACK_FAILED,
                "Lifecycle transaction failed and was rolled back.",
            ) from exc
        receipt = self.conn.execute(
            "SELECT * FROM template_lifecycle_receipts_v1 WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
        if not receipt:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Lifecycle receipt was not persisted.",
            )
        return self._receipt_public(receipt)

    def _consume_core_prepared_action(
        self,
        operation: sqlite3.Row,
        prepared_action: Mapping[str, Any],
        *,
        receipt_id: str,
        consumed_at: str,
    ) -> None:
        """Consume the exact Core authority in the lifecycle transaction.

        The API performs the current authority readback.  This second read binds
        and consumes that same row atomically with installation state, outbox,
        readback, and receipt persistence so a crash cannot leave an approved
        action reusable after its side effect committed.
        """
        action_id = str(prepared_action.get("action_id") or "")
        current = self.conn.execute(
            "SELECT * FROM prepared_actions WHERE action_id=?", (action_id,)
        ).fetchone()
        if not current:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Core PreparedAction disappeared before lifecycle execution.",
            )
        expected = {
            "approval_id": operation["approval_id"],
            "workspace_id": operation["workspace_id"],
            "run_id": operation["prepared_run_id"],
            "action_type": f"template_lifecycle.{operation['operation']}",
            "target_resource": operation["operation_id"],
            "status": "approved",
        }
        try:
            run = self.conn.execute(
                "SELECT agent_id FROM runs WHERE run_id=?", (operation["prepared_run_id"],)
            ).fetchone()
        except sqlite3.OperationalError:
            run = None
        current_keys = set(current.keys())
        if not set(expected).issubset(current_keys) or any(
            current[key] != value for key, value in expected.items()
        ) or current["requested_by_agent_id"] not in {
            operation["actor_id"],
            run["agent_id"] if run else None,
        } or not self._prepared_action_template_hash(current, operation["action_hash"]):
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Core PreparedAction changed before lifecycle execution.",
            )
        columns = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(prepared_actions)")
        }
        assignments = ["status='consumed'"]
        values: list[Any] = []
        if "consumed_at" in columns:
            assignments.append("consumed_at=?")
            values.append(consumed_at)
        if "provider_side_effect_id" in columns:
            assignments.append("provider_side_effect_id=?")
            values.append(receipt_id)
        if "result_summary" in columns:
            assignments.append("result_summary=?")
            values.append("Template lifecycle receipt persisted atomically.")
        cursor = self.conn.execute(
            f"UPDATE prepared_actions SET {','.join(assignments)} "
            "WHERE action_id=? AND status='approved'",
            (*values, action_id),
        )
        if cursor.rowcount != 1:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Core PreparedAction was already consumed or revoked.",
            )

    @staticmethod
    def _prepared_action_template_hash(
        prepared: sqlite3.Row, action_hash: str
    ) -> bool:
        if prepared["action_hash"] == action_hash:
            return True
        try:
            args = _decode(prepared["normalized_args_json"], {})
        except (TypeError, ValueError, json.JSONDecodeError):
            return False
        return (
            isinstance(args, Mapping)
            and args.get("template_action_hash") == action_hash
            and prepared_action_hash(dict(prepared)) == prepared["action_hash"]
        )

    def _require_core_authority_argument(
        self, prepared_action: Mapping[str, Any] | None
    ) -> None:
        """Prevent bypassing governed adapters when Core tables are mounted."""
        core_tables = {
            row[0]
            for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('approvals','prepared_actions')"
            )
        }
        if core_tables and core_tables != {"approvals", "prepared_actions"}:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Core authority store is incomplete.",
            )
        if core_tables and prepared_action is None:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Governed lifecycle mutation requires current Core authority readback.",
            )

    def get_operation(self, operation_id: str) -> dict[str, Any]:
        return self._operation_public(self._operation_row(operation_id))

    def get_installation(self, workspace_id: str, template_id: str) -> dict[str, Any]:
        row = self._installation_row(workspace_id, template_id)
        if not row:
            raise TemplatePlatformError(
                TemplateErrorCode.NOT_INSTALLED,
                "Template is not installed in this workspace.",
                details={"workspace_id": workspace_id, "template_id": template_id},
            )
        return dict(row)

    def list_installations(self, workspace_id: str) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM template_installations_v1 WHERE workspace_id=? ORDER BY template_id",
                (workspace_id,),
            ).fetchall()
        ]

    def claim_outbox(
        self, consumer_id: str, limit: int = 100, *, lease_seconds: int = 60
    ) -> list[dict[str, Any]]:
        if (
            not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", consumer_id or "")
            or limit < 1
            or limit > 500
            or lease_seconds < 5
            or lease_seconds > 3600
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE, "Invalid outbox claim parameters."
            )
        now = _utc_now()
        lease_until = (
            datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)
        ).isoformat().replace("+00:00", "Z")
        claimed_ids: list[str] = []
        with self.conn:
            rows = self.conn.execute(
                """SELECT * FROM template_outbox_v1
                   WHERE status IN ('pending','retry')
                      OR (status='claimed' AND lease_until IS NOT NULL AND lease_until<=?)
                   ORDER BY created_at,outbox_id LIMIT ?""",
                (now, limit),
            ).fetchall()
            for row in rows:
                changed = self.conn.execute(
                    """UPDATE template_outbox_v1 SET status='claimed',consumer_id=?,
                       attempts=attempts+1,claimed_at=?,lease_until=?,updated_at=?
                       WHERE outbox_id=? AND (
                         status IN ('pending','retry') OR
                         (status='claimed' AND lease_until IS NOT NULL AND lease_until<=?)
                       )""",
                    (
                        consumer_id,
                        now,
                        lease_until,
                        now,
                        row["outbox_id"],
                        now,
                    ),
                ).rowcount
                if changed == 1:
                    claimed_ids.append(row["outbox_id"])
        return [self.get_outbox(outbox_id) for outbox_id in claimed_ids]

    def acknowledge_outbox(
        self, outbox_id: str, delivery_receipt_hash: str, *, consumer_id: str
    ) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", delivery_receipt_hash):
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID, "Delivery receipt hash is invalid."
            )
        with self.conn:
            changed = self.conn.execute(
                """UPDATE template_outbox_v1 SET status='delivered',delivery_receipt_hash=?,
                   consumer_id=NULL,claimed_at=NULL,lease_until=NULL,updated_at=?
                   WHERE outbox_id=? AND status='claimed' AND consumer_id=?
                     AND lease_until>?""",
                (delivery_receipt_hash, _utc_now(), outbox_id, consumer_id, _utc_now()),
            ).rowcount
        if not changed:
            raise TemplatePlatformError(
                TemplateErrorCode.OUTBOX_DELIVERY_FAILED,
                "Outbox record is not currently claimed.",
            )

    def fail_outbox(
        self,
        outbox_id: str,
        *,
        consumer_id: str,
        retryable: bool,
        reason: str,
    ) -> None:
        row = self._outbox_row(outbox_id)
        if (
            row["status"] != "claimed"
            or row["consumer_id"] != consumer_id
            or not row["lease_until"]
            or row["lease_until"] <= _utc_now()
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.OUTBOX_DELIVERY_FAILED,
                "Only the active outbox lease owner may fail delivery.",
            )
        if retryable:
            with self.conn:
                changed = self.conn.execute(
                    """UPDATE template_outbox_v1 SET status='retry',consumer_id=NULL,
                       claimed_at=NULL,lease_until=NULL,updated_at=?
                       WHERE outbox_id=? AND status='claimed' AND consumer_id=?""",
                    (_utc_now(), outbox_id, consumer_id),
                ).rowcount
                if changed != 1:
                    raise TemplatePlatformError(
                        TemplateErrorCode.OUTBOX_DELIVERY_FAILED,
                        "Outbox lease changed before retry was recorded.",
                    )
            return
        dead_letter_id = _new_id("tpldlq")
        now = _utc_now()
        with self.conn:
            self.conn.execute(
                """INSERT OR IGNORE INTO template_dead_letters_v1(
                    dead_letter_id,outbox_id,reason,event_json,created_at
                ) VALUES(?,?,?,?,?)""",
                (dead_letter_id, outbox_id, reason[:500], row["event_json"], now),
            )
            changed = self.conn.execute(
                """UPDATE template_outbox_v1 SET status='dead_letter',consumer_id=NULL,
                   claimed_at=NULL,lease_until=NULL,updated_at=?
                   WHERE outbox_id=? AND status='claimed' AND consumer_id=?
                     AND lease_until>?""",
                (now, outbox_id, consumer_id, now),
            ).rowcount
            if changed != 1:
                raise TemplatePlatformError(
                    TemplateErrorCode.OUTBOX_DELIVERY_FAILED,
                    "Outbox lease changed before dead-letter persistence.",
                )

    def replay_dead_letter(self, outbox_id: str, idempotency_key: str) -> dict[str, Any]:
        original = self._outbox_row(outbox_id)
        dead = self.conn.execute(
            "SELECT * FROM template_dead_letters_v1 WHERE outbox_id=?",
            (outbox_id,),
        ).fetchone()
        if not dead:
            raise TemplatePlatformError(
                TemplateErrorCode.OUTBOX_DELIVERY_FAILED,
                "Outbox record is not in the dead-letter queue.",
            )
        event = _decode(original["event_json"], {})
        event["event_id"] = _new_id("tplevt")
        event["idempotency_key"] = idempotency_key
        event["occurred_at"] = _utc_now()
        sequence = self.conn.execute(
            """SELECT COALESCE(MAX(sequence),-1)+1 AS next_sequence
               FROM template_outbox_v1 WHERE workspace_id=? AND run_sequence_key=?""",
            (original["workspace_id"], original["run_sequence_key"]),
        ).fetchone()
        event["sequence"] = int(sequence["next_sequence"])
        replayed = self._append_event_from_envelope(event)
        with self.conn:
            self.conn.execute(
                "UPDATE template_dead_letters_v1 SET replayed_at=? WHERE outbox_id=?",
                (_utc_now(), outbox_id),
            )
        return replayed

    def get_outbox(self, outbox_id: str) -> dict[str, Any]:
        row = dict(self._outbox_row(outbox_id))
        row["event"] = _decode(row.pop("event_json"), {})
        return row

    def health(self) -> dict[str, Any]:
        counts = {}
        for name, table in {
            "packages": "template_registry_packages_v1",
            "profiles": "template_profiles_v1",
            "installations": "template_installations_v1",
            "operations": "template_lifecycle_operations_v1",
            "pending_outbox": "template_outbox_v1",
            "dead_letters": "template_dead_letters_v1",
        }.items():
            if name == "pending_outbox":
                row = self.conn.execute(
                    f"SELECT COUNT(*) AS count FROM {table} WHERE status!='delivered'"
                ).fetchone()
            else:
                row = self.conn.execute(
                    f"SELECT COUNT(*) AS count FROM {table}"
                ).fetchone()
            counts[name] = int(row["count"])
        return {
            "status": "ready",
            "schema_version": PLATFORM_SCHEMA_VERSION,
            "mis_version": self.mis_version,
            "counts": counts,
            "canonical": False,
            "raw_secrets_or_prompts_stored": False,
            "alerts": {
                "dead_letters": {
                    "threshold": 1,
                    "triggered": counts["dead_letters"] >= 1,
                },
                "pending_outbox": {
                    "threshold": 100,
                    "triggered": counts["pending_outbox"] >= 100,
                },
            },
        }

    def metrics(self, *, workspace_id: str) -> dict[str, Any]:
        """Return bounded, workspace-scoped operational and usage metrics.

        Metrics contain counts and aggregates only. They deliberately omit event
        payloads, prompts, responses, secret material, and artifact contents.
        """
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            raise TemplatePlatformError(
                TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                "Metrics require an exact workspace scope.",
            )

        def scalar(sql: str, parameters: tuple[Any, ...] = ()) -> float:
            row = self.conn.execute(sql, parameters).fetchone()
            return float(row[0] or 0)

        lifecycle = {
            row["status"]: int(row["count"])
            for row in self.conn.execute(
                """SELECT status,COUNT(*) AS count
                   FROM template_lifecycle_operations_v1
                   WHERE workspace_id=? GROUP BY status""",
                (workspace_id,),
            ).fetchall()
        }
        outbox = {
            row["status"]: int(row["count"])
            for row in self.conn.execute(
                """SELECT status,COUNT(*) AS count FROM template_outbox_v1
                   WHERE workspace_id=? GROUP BY status""",
                (workspace_id,),
            ).fetchall()
        }
        runtime_table = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='template_runtime_receipts_v1'"
        ).fetchone()
        runtime = {
            "requests": 0,
            "receipts": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cost_usd": 0.0,
            "latency_ms": 0,
        }
        runtime_states: dict[str, int] = {}
        if runtime_table:
            runtime["requests"] = int(
                scalar(
                    "SELECT COUNT(*) FROM template_runtime_requests_v1 WHERE workspace_id=?",
                    (workspace_id,),
                )
            )
            aggregate = self.conn.execute(
                """SELECT COUNT(*) AS receipts,
                          COALESCE(SUM(r.input_tokens),0) AS input_tokens,
                          COALESCE(SUM(r.output_tokens),0) AS output_tokens,
                          COALESCE(SUM(r.reasoning_tokens),0) AS reasoning_tokens,
                          COALESCE(SUM(r.cost_usd),0) AS cost_usd,
                          COALESCE(SUM(r.latency_ms),0) AS latency_ms
                   FROM template_runtime_receipts_v1 r
                   JOIN template_runtime_requests_v1 q
                     ON q.runtime_request_id=r.runtime_request_id
                   WHERE q.workspace_id=?""",
                (workspace_id,),
            ).fetchone()
            runtime.update(
                {
                    "receipts": int(aggregate["receipts"]),
                    "input_tokens": int(aggregate["input_tokens"]),
                    "output_tokens": int(aggregate["output_tokens"]),
                    "reasoning_tokens": int(aggregate["reasoning_tokens"]),
                    "cost_usd": round(float(aggregate["cost_usd"]), 8),
                    "latency_ms": int(aggregate["latency_ms"]),
                }
            )
            runtime_states = {
                row["state"]: int(row["count"])
                for row in self.conn.execute(
                    """SELECT r.state,COUNT(*) AS count
                       FROM template_runtime_receipts_v1 r
                       JOIN template_runtime_requests_v1 q
                         ON q.runtime_request_id=r.runtime_request_id
                       WHERE q.workspace_id=? GROUP BY r.state""",
                    (workspace_id,),
                ).fetchall()
            }
        return {
            "contract_version": "template-platform-metrics/v1",
            "workspace_id": workspace_id,
            "lifecycle_operations": lifecycle,
            "outbox": outbox,
            "runtime": {**runtime, "states": runtime_states},
            "installations": int(
                scalar(
                    "SELECT COUNT(*) FROM template_installations_v1 WHERE workspace_id=?",
                    (workspace_id,),
                )
            ),
            "correlation_id_coverage": int(
                scalar(
                    """SELECT COUNT(*) FROM template_outbox_v1
                       WHERE workspace_id=? AND correlation_id IS NOT NULL
                         AND correlation_id!=''""",
                    (workspace_id,),
                )
            ),
            "sensitive_payloads_omitted": True,
            "canonical": False,
        }

    def audit_search(
        self,
        *,
        workspace_id: str,
        template_id: str | None = None,
        correlation_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Search redaction-safe event metadata without returning payload bodies."""
        if not workspace_id or limit < 1 or limit > 500:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE, "Invalid audit search scope."
            )
        clauses = ["workspace_id=?"]
        parameters: list[Any] = [workspace_id]
        if template_id:
            clauses.append("template_id=?")
            parameters.append(template_id)
        if correlation_id:
            clauses.append("correlation_id=?")
            parameters.append(correlation_id)
        parameters.append(limit)
        rows = self.conn.execute(
            f"""SELECT outbox_id,event_id,event_type,schema_version,workspace_id,
                       template_id,idempotency_key,correlation_id,sequence,payload_hash,
                       status,attempts,delivery_receipt_hash,created_at,updated_at
                FROM template_outbox_v1 WHERE {' AND '.join(clauses)}
                ORDER BY created_at DESC,sequence DESC LIMIT ?""",
            tuple(parameters),
        ).fetchall()
        return [dict(row) for row in rows]

    def evaluate_tool_permission(
        self,
        manifest: Mapping[str, Any],
        *,
        tool_id: str,
        granted_actions: Sequence[str],
        approval_id: str | None = None,
    ) -> PermissionDecision:
        data = validate_template_manifest(manifest)
        tool = next((item for item in data["tools"] if item["id"] == tool_id), None)
        if not tool:
            return PermissionDecision.DENY
        declared_permission = next(
            (
                item
                for item in data["permissions"]
                if item["action"] in set(granted_actions)
            ),
            None,
        )
        if not declared_permission or declared_permission["default"] == "deny":
            return PermissionDecision.DENY
        if tool["approval"] == "always" or tool["side_effect"] == "external_write":
            return PermissionDecision.ALLOW if approval_id else PermissionDecision.ASK
        if tool["approval"] == "policy" or declared_permission["default"] == "ask":
            return PermissionDecision.ALLOW if approval_id else PermissionDecision.ASK
        return PermissionDecision.ALLOW

    def _resolve_target_version(
        self,
        operation: str,
        template_id: str,
        publisher: str,
        target_version: str | None,
        installation: sqlite3.Row | None,
    ) -> str:
        if operation in {"activate", "disable", "uninstall"}:
            if not installation:
                raise TemplatePlatformError(
                    TemplateErrorCode.NOT_INSTALLED, "Template is not installed."
                )
            return installation["version"]
        if operation == "rollback":
            if not installation or not installation["previous_version"]:
                raise TemplatePlatformError(
                    TemplateErrorCode.MIGRATION_FAILED,
                    "No previous version is available for rollback.",
                )
            target_version = installation["previous_version"]
        if not target_version:
            raise TemplatePlatformError(
                TemplateErrorCode.INCOMPATIBLE_VERSION, "A target version is required."
            )
        package = self.get_package(template_id, target_version, publisher)
        if package["status"] != "validated":
            raise TemplatePlatformError(
                TemplateErrorCode.INCOMPATIBLE_VERSION,
                "Target package is not compatible and validated.",
            )
        if operation == "upgrade" and installation and target_version == installation["version"]:
            raise TemplatePlatformError(
                TemplateErrorCode.INCOMPATIBLE_VERSION,
                "Upgrade target must differ from installed version.",
            )
        return target_version

    def _build_migration_plan(
        self,
        workspace_id: str,
        template_id: str,
        target_version: str,
        *,
        operation: str,
    ) -> dict[str, Any]:
        installation = self._installation_row(workspace_id, template_id)
        if not installation or installation["state"] == "uninstalled":
            raise TemplatePlatformError(
                TemplateErrorCode.NOT_INSTALLED, "Template is not installed."
            )
        current_version = installation["version"]
        if current_version == target_version:
            raise TemplatePlatformError(
                TemplateErrorCode.MIGRATION_FAILED,
                "Migration target must differ from the installed version.",
            )
        source_version = target_version if operation == "rollback" else current_version
        declaration_version = current_version if operation == "rollback" else target_version
        destination_version = current_version if operation == "rollback" else target_version
        package = self.get_package(template_id, declaration_version, installation["publisher"])
        matches = [
            item
            for item in package["manifest"].get("migrations", [])
            if item.get("from_version") == source_version
            and item.get("to_version") == destination_version
        ]
        if len(matches) != 1:
            raise TemplatePlatformError(
                TemplateErrorCode.MIGRATION_FAILED,
                "Exactly one direct checksum-bound migration declaration is required.",
                details={
                    "from_version": source_version,
                    "to_version": destination_version,
                    "matches": len(matches),
                },
            )
        migration = matches[0]
        if operation == "rollback" and not migration.get("reversible"):
            raise TemplatePlatformError(
                TemplateErrorCode.MIGRATION_FAILED,
                "The selected migration is not reversible.",
            )
        plan = {
            "workspace_id": workspace_id,
            "template_id": template_id,
            "operation": operation,
            "from_version": current_version,
            "to_version": target_version,
            "migration_ids": [migration["id"]],
            "checksums": {migration["id"]: migration["checksum"]},
            "reversible": bool(migration["reversible"]),
            "silent_data_loss": "deny",
            "historical_readability": True,
        }
        return {**plan, "plan_hash": canonical_json_sha256(plan)}

    def _execute_migration_entrypoints(
        self, operation: sqlite3.Row, plan: Mapping[str, Any], executed_at: str
    ) -> None:
        if self.entrypoints is None:
            if not self.allow_unsigned_candidates:
                raise TemplatePlatformError(
                    TemplateErrorCode.DEPENDENCY_UNAVAILABLE,
                    "Production migration execution requires the startup entrypoint allowlist.",
                )
            return
        declaration_version = (
            operation["previous_version"]
            if operation["operation"] == "rollback"
            else operation["target_version"]
        )
        packages = self.conn.execute(
            """SELECT manifest_json FROM template_registry_packages_v1
               WHERE publisher=? AND template_id=? AND version=?""",
            (
                operation["publisher"],
                operation["template_id"],
                declaration_version,
            ),
        ).fetchall()
        declarations = [
            item
            for package in packages
            for item in _decode(package["manifest_json"], {}).get("migrations", [])
        ]
        direction = "reverse" if operation["operation"] == "rollback" else "forward"
        for migration_id in plan["migration_ids"]:
            checksum = plan["checksums"].get(migration_id)
            matches = [
                item
                for item in declarations
                if item.get("id") == migration_id and item.get("checksum") == checksum
            ]
            if len(matches) != 1:
                raise TemplatePlatformError(
                    TemplateErrorCode.MIGRATION_FAILED,
                    "The checksum-bound migration declaration is not unique.",
                )
            try:
                evidence = self.entrypoints.execute_migration(
                    matches[0],
                    direction=direction,
                    context={
                        "connection": self.conn,
                        "operation_id": operation["operation_id"],
                        "workspace_id": operation["workspace_id"],
                        "template_id": operation["template_id"],
                        "from_version": plan.get("from_version"),
                        "to_version": plan.get("to_version"),
                    },
                )
            except TemplateSDKRegistrationError as exc:
                raise TemplatePlatformError(
                    TemplateErrorCode.MIGRATION_FAILED,
                    "Allowlisted migration execution failed closed.",
                    details={"violations": list(exc.errors)},
                ) from exc
            self.conn.execute(
                """INSERT INTO template_migration_execution_receipts_v1(
                   operation_id,migration_id,direction,checksum,readback_hash,
                   execution_hash,executed_at) VALUES(?,?,?,?,?,?,?)""",
                (
                    operation["operation_id"],
                    migration_id,
                    direction,
                    checksum,
                    evidence["readback_hash"],
                    evidence["execution_hash"],
                    executed_at,
                ),
            )

    @staticmethod
    def _validate_operation_source(
        operation: str,
        state: str | None,
        installation: sqlite3.Row | None,
    ) -> None:
        allowed: dict[str, set[str | None]] = {
            "install": {None, "uninstalled"},
            "activate": {"installed", "disabled"},
            "disable": {"active"},
            "upgrade": {"installed", "active", "disabled"},
            "rollback": {"installed", "active", "disabled"},
            "uninstall": {"installed", "active", "disabled"},
        }
        if state not in allowed[operation]:
            code = (
                TemplateErrorCode.ALREADY_INSTALLED
                if operation == "install" and installation
                else TemplateErrorCode.INVALID_STATE
            )
            raise TemplatePlatformError(
                code,
                f"Cannot {operation} a template from state {state!r}.",
            )

    def _apply_operation(
        self, row: sqlite3.Row, installation: sqlite3.Row | None, now: str
    ) -> tuple[str, str, str | None]:
        operation = row["operation"]
        previous_version = installation["version"] if installation else None
        previous_state = installation["state"] if installation else None
        final_state = {
            "install": "installed",
            "activate": "active",
            "disable": "disabled",
            "upgrade": previous_state,
            "rollback": previous_state,
            "uninstall": "uninstalled",
        }[operation]
        if not final_state:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE, "Lifecycle final state is invalid."
            )
        final_version = row["target_version"]
        profile_id = row["profile_id"] or (installation["profile_id"] if installation else None)
        if installation:
            self.conn.execute(
                """UPDATE template_installations_v1 SET publisher=?,version=?,profile_id=?,
                   state=?,previous_version=?,previous_state=?,revision=revision+1,updated_at=?
                   WHERE workspace_id=? AND template_id=?""",
                (
                    row["publisher"],
                    final_version,
                    profile_id,
                    final_state,
                    previous_version if operation in {"upgrade", "rollback"} else installation["previous_version"],
                    previous_state,
                    now,
                    row["workspace_id"],
                    row["template_id"],
                ),
            )
        else:
            self.conn.execute(
                """INSERT INTO template_installations_v1(
                    workspace_id,template_id,publisher,version,profile_id,state,
                    previous_version,previous_state,revision,installed_at,updated_at
                ) VALUES(?,?,?,?,?,?,NULL,NULL,1,?,?)""",
                (
                    row["workspace_id"],
                    row["template_id"],
                    row["publisher"],
                    final_version,
                    profile_id,
                    final_state,
                    now,
                    now,
                ),
            )
        return final_state, final_version, previous_version

    def _backup_installation(self, operation_id: str, installation: sqlite3.Row) -> str:
        backup_id = _new_id("tplbak")
        snapshot = dict(installation)
        self.conn.execute(
            """INSERT INTO template_migration_backups_v1(
                backup_id,operation_id,workspace_id,template_id,snapshot_json,snapshot_hash,created_at
            ) VALUES(?,?,?,?,?,?,?)""",
            (
                backup_id,
                operation_id,
                installation["workspace_id"],
                installation["template_id"],
                _json(snapshot),
                canonical_json_sha256(snapshot),
                _utc_now(),
            ),
        )
        return backup_id

    def _append_event(
        self,
        *,
        workspace_id: str,
        template_id: str,
        event_type: str,
        idempotency_key: str,
        correlation_id: str,
        run_id: str,
        actor_id: str,
        payload: Mapping[str, Any],
        evidence_refs: Sequence[str],
    ) -> dict[str, Any]:
        sequence_row = self.conn.execute(
            "SELECT COALESCE(MAX(sequence),-1)+1 AS next_sequence FROM template_outbox_v1 WHERE workspace_id=? AND run_sequence_key=?",
            (workspace_id, run_id),
        ).fetchone()
        event = {
            "event_id": _new_id("tplevt"),
            "event_type": event_type,
            "schema_version": "template-event/v1",
            "workspace_id": workspace_id,
            "project_id": None,
            "template_id": template_id,
            "profile_id": None,
            "task_id": None,
            "run_id": run_id,
            "actor": {"type": "agent", "id": actor_id},
            "occurred_at": _utc_now(),
            "idempotency_key": idempotency_key,
            "correlation_id": correlation_id,
            "sequence": int(sequence_row["next_sequence"]),
            "payload": dict(payload),
            "evidence_refs": list(evidence_refs),
        }
        return self._append_event_from_envelope(event)

    def _append_event_from_envelope(self, event: Mapping[str, Any]) -> dict[str, Any]:
        data = validate_event_envelope(event)
        encoded = _json(data)
        outbox_id = _new_id("tplout")
        now = _utc_now()
        self.conn.execute(
            """INSERT INTO template_outbox_v1(
                outbox_id,workspace_id,template_id,event_id,event_type,schema_version,
                idempotency_key,correlation_id,sequence,event_json,run_sequence_key,
                payload_hash,status,created_at,updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'pending',?,?)""",
            (
                outbox_id,
                data["workspace_id"],
                data["template_id"],
                data["event_id"],
                data["event_type"],
                data["schema_version"],
                data["idempotency_key"],
                data["correlation_id"],
                data["sequence"],
                encoded,
                data.get("run_id") or data["correlation_id"],
                canonical_json_sha256(data["payload"]),
                now,
                now,
            ),
        )
        return self.get_outbox(outbox_id)

    @staticmethod
    def _package_public(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["manifest"] = _decode(data.pop("manifest_json"), {})
        return data

    @staticmethod
    def _operation_public(row: sqlite3.Row) -> dict[str, Any]:
        return dict(row)

    @staticmethod
    def _receipt_public(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["artifact_ids"] = _decode(data.pop("artifact_ids_json"), [])
        data["migration_ids"] = _decode(data.pop("migration_ids_json", "[]"), [])
        receipt_hash = data.pop("receipt_hash")
        if canonical_json_sha256(data) != receipt_hash:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Lifecycle receipt checksum verification failed.",
            )
        data["receipt_hash"] = receipt_hash
        return data

    def _operation_row(self, operation_id: str) -> sqlite3.Row:
        row = self.conn.execute(
            "SELECT * FROM template_lifecycle_operations_v1 WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
        if not row:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE,
                "Lifecycle operation was not found.",
                details={"operation_id": operation_id},
            )
        return row

    def _installation_row(
        self, workspace_id: str, template_id: str
    ) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM template_installations_v1 WHERE workspace_id=? AND template_id=?",
            (workspace_id, template_id),
        ).fetchone()

    def _outbox_row(self, outbox_id: str) -> sqlite3.Row:
        row = self.conn.execute(
            "SELECT * FROM template_outbox_v1 WHERE outbox_id=?", (outbox_id,)
        ).fetchone()
        if not row:
            raise TemplatePlatformError(
                TemplateErrorCode.OUTBOX_DELIVERY_FAILED,
                "Outbox record was not found.",
                details={"outbox_id": outbox_id},
            )
        return row


__all__ = [
    "PLATFORM_SCHEMA_VERSION",
    "SCHEMA_SQL",
    "TemplatePlatformError",
    "TemplatePlatformService",
]
