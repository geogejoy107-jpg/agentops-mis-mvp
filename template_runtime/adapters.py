"""Concrete, restart-safe adapters for frozen registry and lifecycle ports."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote, urlparse

from .api import _require_lifecycle_authority
from .contracts import canonical_json_sha256
from .platform import TemplatePlatformError, TemplatePlatformService
from .protocols import (
    InstallationIdentity,
    LifecycleCommand,
    LifecycleReadback,
    LifecycleReceipt,
    RegistryIdentity,
    TemplateErrorCode,
)


class TemplateRegistryAdapter:
    """Resolve validated registry identities without reading arbitrary paths."""

    def __init__(self, service: TemplatePlatformService, *, workspace_id: str) -> None:
        self.service = service
        self.workspace_id = workspace_id

    def discover(self, package_uri: str) -> RegistryIdentity:
        parsed = urlparse(package_uri)
        parts = [unquote(item) for item in parsed.path.split("/") if item]
        if parsed.scheme != "registry" or not parsed.netloc or len(parts) != 2:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_MANIFEST,
                "Package URI must be registry://publisher/template_id/version.",
            )
        publisher, template_id, version = parsed.netloc, parts[0], parts[1]
        if not all(
            re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", item)
            for item in (publisher, template_id, version)
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_MANIFEST,
                "Package URI contains an invalid registry identity.",
            )
        package = self.service.get_package(template_id, version, publisher)
        if package["status"] != "validated":
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_MANIFEST,
                "Discovered package is not validated and active.",
            )
        return RegistryIdentity(publisher, template_id, version)

    def validate(self, identity: RegistryIdentity) -> Mapping[str, Any]:
        package = self.service.get_package(
            identity.template_id, identity.version, identity.publisher
        )
        if package["status"] != "validated":
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_MANIFEST, "Registry package is unavailable."
            )
        return package

    def resolve(
        self, template_id: str, version_constraint: str, mis_version: str
    ) -> RegistryIdentity:
        if mis_version != self.service.mis_version:
            raise TemplatePlatformError(
                TemplateErrorCode.INCOMPATIBLE_VERSION,
                "Registry resolution must use the active MIS version.",
            )
        value = self.service.resolve_package(template_id, version_constraint)
        return RegistryIdentity(value["publisher"], value["template_id"], value["version"])

    def get_installation(self, identity: InstallationIdentity) -> Mapping[str, Any]:
        self._require_workspace(identity.workspace_id)
        return self.service.get_installation(identity.workspace_id, identity.template_id)

    def _require_workspace(self, workspace_id: str) -> None:
        if workspace_id != self.workspace_id:
            raise TemplatePlatformError(
                TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                "Registry adapter is scoped to another workspace.",
            )


class TemplateLifecycleAdapter:
    """Execute only exact lifecycle commands already prepared and approved in Core."""

    def __init__(self, service: TemplatePlatformService, *, workspace_id: str) -> None:
        self.service = service
        self.workspace_id = workspace_id

    def preview(self, command: LifecycleCommand) -> Mapping[str, Any]:
        return self._bound_operation(command)

    def execute_once(self, command: LifecycleCommand) -> LifecycleReceipt:
        operation = self._bound_operation(command)
        prepared_action = _require_lifecycle_authority(
            self.service.conn,
            operation=operation,
            workspace_id=operation["workspace_id"],
        )
        value = self.service.execute_lifecycle(
            operation["operation_id"],
            run_id=operation["prepared_run_id"],
            audit_id=operation["prepared_audit_id"],
            core_prepared_action=prepared_action,
        )
        return self._receipt(value)

    def readback(self, identity: InstallationIdentity) -> LifecycleReadback:
        self._require_workspace(identity.workspace_id)
        installation = self.service.get_installation(
            identity.workspace_id, identity.template_id
        )
        latest = self.service.conn.execute(
            """SELECT migration_ids_json FROM template_lifecycle_receipts_v1
               WHERE workspace_id=? AND template_id=?
               ORDER BY occurred_at DESC LIMIT 1""",
            (identity.workspace_id, identity.template_id),
        ).fetchone()
        migration_ids = ()
        if latest:
            import json

            migration_ids = tuple(json.loads(latest["migration_ids_json"] or "[]"))
        return LifecycleReadback(
            workspace_id=identity.workspace_id,
            template_id=identity.template_id,
            state=installation["state"],
            active_version=installation["version"],
            readback_hash=canonical_json_sha256(installation),
            migration_ids=migration_ids,
            observed_at=installation["updated_at"],
        )

    def reconcile(self, identity: InstallationIdentity) -> LifecycleReadback:
        return self.readback(identity)

    def _bound_operation(self, command: LifecycleCommand) -> dict[str, Any]:
        self._require_workspace(command.workspace_id)
        operation = self.service.get_operation(command.correlation_id)
        expected = {
            "operation": command.operation,
            "workspace_id": command.workspace_id,
            "template_id": command.template_id,
            "target_version": command.target_version,
            "idempotency_key": command.idempotency_key,
            "action_hash": command.action_hash,
            "actor_id": command.actor_id,
            "approval_id": command.approval_id,
        }
        if any(operation.get(key) != value for key, value in expected.items()):
            raise TemplatePlatformError(
                TemplateErrorCode.ACTION_HASH_MISMATCH,
                "Lifecycle command differs from the persisted approved preview.",
            )
        return operation

    def _require_workspace(self, workspace_id: str) -> None:
        if workspace_id != self.workspace_id:
            raise TemplatePlatformError(
                TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                "Lifecycle adapter is scoped to another workspace.",
            )

    @staticmethod
    def _receipt(value: Mapping[str, Any]) -> LifecycleReceipt:
        return LifecycleReceipt(
            receipt_id=str(value["receipt_id"]),
            operation=str(value["operation"]),
            workspace_id=str(value["workspace_id"]),
            template_id=str(value["template_id"]),
            previous_state=value.get("previous_state"),
            final_state=str(value["final_state"]),
            action_hash=str(value["action_hash"]),
            idempotency_key=str(value["idempotency_key"]),
            transaction_id=str(value["transaction_id"]),
            readback_hash=str(value["readback_hash"]),
            receipt_hash=str(value["receipt_hash"]),
            approval_id=value.get("approval_id"),
            run_id=str(value["run_id"]),
            audit_id=str(value["audit_id"]),
            artifact_ids=tuple(value.get("artifact_ids") or ()),
            occurred_at=str(value["occurred_at"]),
        )


__all__ = ["TemplateLifecycleAdapter", "TemplateRegistryAdapter"]
