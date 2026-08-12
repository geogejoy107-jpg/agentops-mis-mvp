"""Restart-safe implementation of the frozen TemplateMigrationPort."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .api import _require_lifecycle_authority
from .platform import TemplatePlatformError, TemplatePlatformService
from .protocols import (
    InstallationIdentity,
    LifecycleCommand,
    LifecycleReceipt,
    TemplateErrorCode,
)


class TemplateMigrationAdapter:
    """Bind migration port calls to persisted Platform operations and receipts.

    No process-local transaction or backup registry is used. A reconstructed
    adapter resolves every authority record from SQLite and therefore supports
    restart/readback/recovery.
    """

    def __init__(self, service: TemplatePlatformService, *, workspace_id: str) -> None:
        self.service = service
        self.workspace_id = workspace_id

    def dry_run(
        self, identity: InstallationIdentity, target_version: str
    ) -> Mapping[str, Any]:
        self._require_workspace(identity.workspace_id)
        return self.service.dry_run_migration(
            identity.workspace_id, identity.template_id, target_version
        )

    def backup(self, identity: InstallationIdentity) -> Mapping[str, Any]:
        self._require_workspace(identity.workspace_id)
        rows = self.service.conn.execute(
            """SELECT operation_id FROM template_lifecycle_operations_v1
               WHERE workspace_id=? AND template_id=?
                 AND operation IN ('upgrade','rollback')
                 AND status='approved' AND approval_status='approved'
               ORDER BY created_at DESC""",
            (identity.workspace_id, identity.template_id),
        ).fetchall()
        if len(rows) != 1:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE,
                "Migration backup requires exactly one approved pending operation.",
            )
        operation = self.service.get_operation(rows[0]["operation_id"])
        _require_lifecycle_authority(
            self.service.conn,
            operation=operation,
            workspace_id=identity.workspace_id,
        )
        return self.service.create_migration_backup(rows[0]["operation_id"])

    def apply_once(
        self, command: LifecycleCommand, migration_ids: Sequence[str]
    ) -> Mapping[str, Any]:
        operation = self._bound_operation(command)
        prepared_action = _require_lifecycle_authority(
            self.service.conn,
            operation=operation,
            workspace_id=command.workspace_id,
        )
        plan = self.service.get_migration_plan(operation["operation_id"])
        if tuple(migration_ids) != tuple(plan["migration_ids"]):
            raise TemplatePlatformError(
                TemplateErrorCode.MIGRATION_FAILED,
                "Migration IDs differ from the approved checksum-bound plan.",
            )
        return self.service.execute_lifecycle(
            operation["operation_id"],
            run_id=operation["prepared_run_id"],
            audit_id=operation["prepared_audit_id"],
            core_prepared_action=prepared_action,
        )

    def readback(
        self, identity: InstallationIdentity, migration_ids: Sequence[str]
    ) -> Mapping[str, Any]:
        self._require_workspace(identity.workspace_id)
        installation = self.service.get_installation(
            identity.workspace_id, identity.template_id
        )
        row = self.service.conn.execute(
            """SELECT * FROM template_lifecycle_receipts_v1
               WHERE workspace_id=? AND template_id=?
                 AND operation IN ('upgrade','rollback')
               ORDER BY occurred_at DESC LIMIT 1""",
            (identity.workspace_id, identity.template_id),
        ).fetchone()
        if not row:
            raise TemplatePlatformError(
                TemplateErrorCode.READBACK_FAILED,
                "No persisted migration receipt exists for this installation.",
            )
        receipt = self.service._receipt_public(row)
        if tuple(receipt["migration_ids"]) != tuple(migration_ids):
            raise TemplatePlatformError(
                TemplateErrorCode.READBACK_FAILED,
                "Persisted migration IDs do not match requested readback.",
            )
        return {
            "installation": installation,
            "migration_ids": list(receipt["migration_ids"]),
            "transaction_id": receipt["transaction_id"],
            "readback_hash": receipt["readback_hash"],
            "receipt_hash": receipt["receipt_hash"],
        }

    def rollback(
        self, command: LifecycleCommand, backup_receipt_id: str
    ) -> Mapping[str, Any]:
        return self._restore(command, backup_receipt_id)

    def restore(
        self, command: LifecycleCommand, backup_receipt_id: str
    ) -> Mapping[str, Any]:
        return self._restore(command, backup_receipt_id)

    def receipt(self, transaction_id: str, readback_hash: str) -> LifecycleReceipt:
        row = self.service.conn.execute(
            """SELECT * FROM template_lifecycle_receipts_v1
               WHERE transaction_id=? AND readback_hash=? AND workspace_id=?""",
            (transaction_id, readback_hash, self.workspace_id),
        ).fetchone()
        if not row:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Migration transaction/readback receipt binding was not found.",
            )
        value = self.service._receipt_public(row)
        return LifecycleReceipt(
            receipt_id=value["receipt_id"],
            operation=value["operation"],
            workspace_id=value["workspace_id"],
            template_id=value["template_id"],
            previous_state=value["previous_state"],
            final_state=value["final_state"],
            action_hash=value["action_hash"],
            idempotency_key=value["idempotency_key"],
            transaction_id=value["transaction_id"],
            readback_hash=value["readback_hash"],
            receipt_hash=value["receipt_hash"],
            approval_id=value["approval_id"],
            run_id=value["run_id"],
            audit_id=value["audit_id"],
            artifact_ids=tuple(value["artifact_ids"]),
            occurred_at=value["occurred_at"],
        )

    def _restore(
        self, command: LifecycleCommand, backup_receipt_id: str
    ) -> Mapping[str, Any]:
        operation = self._bound_operation(command, allow_failed=True)
        prepared_action = _require_lifecycle_authority(
            self.service.conn,
            operation=operation,
            workspace_id=command.workspace_id,
        )
        return self.service.restore_migration_backup(
            operation["operation_id"],
            backup_receipt_id,
            action_hash=command.action_hash,
            run_id=operation["prepared_run_id"],
            audit_id=operation["prepared_audit_id"],
            core_prepared_action=prepared_action,
        )

    def _bound_operation(
        self, command: LifecycleCommand, *, allow_failed: bool = False
    ) -> dict[str, Any]:
        self._require_workspace(command.workspace_id)
        operation = self.service.get_operation(command.correlation_id)
        expected = {
            "workspace_id": command.workspace_id,
            "template_id": command.template_id,
            "operation": command.operation,
            "target_version": command.target_version,
            "idempotency_key": command.idempotency_key,
            "action_hash": command.action_hash,
            "actor_id": command.actor_id,
            "approval_id": command.approval_id,
        }
        if any(operation.get(key) != value for key, value in expected.items()):
            raise TemplatePlatformError(
                TemplateErrorCode.ACTION_HASH_MISMATCH,
                "Migration command is not exactly bound to the persisted operation.",
            )
        allowed = {"approved"}
        if allow_failed:
            allowed.add("failed")
        if operation["status"] not in allowed:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE,
                "Migration operation is not in an executable recovery state.",
            )
        return operation

    def _require_workspace(self, workspace_id: str) -> None:
        if workspace_id != self.workspace_id:
            raise TemplatePlatformError(
                TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                "Migration adapter is scoped to another workspace.",
            )


__all__ = ["TemplateMigrationAdapter"]
