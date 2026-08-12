"""SQLite domain repository; MIS Core identities remain referenced, never copied."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Any, Callable, Mapping, Sequence

from template_runtime.protocols import (
    InstallationIdentity,
    LifecycleCommand,
    LifecycleReceipt,
)

from .models import QuantContractError, as_record, canonical_json, canonical_sha256, utc_now
from .ports import MisCoreOutboxPort
from .trust import CoreReceiptVerifier, require_c0_verifier, require_core_receipt


SCHEMA_VERSION = 1

_MIGRATION_DIR = Path(__file__).with_name("migrations")
_SCHEMA_PATH = _MIGRATION_DIR / "001_quant_research_v1.sql"
_DOWN_PATH = _MIGRATION_DIR / "001_quant_research_v1.down.sql"
SCHEMA_SQL = _SCHEMA_PATH.read_text(encoding="utf-8")
DOWN_SQL = _DOWN_PATH.read_text(encoding="utf-8")
SCHEMA_CHECKSUM = hashlib.sha256(_SCHEMA_PATH.read_bytes()).hexdigest()


@dataclass(frozen=True, slots=True)
class MigrationReceipt:
    operation: str
    from_version: int
    to_version: int
    checksum: str
    row_counts: Mapping[str, int]
    backup_path: str | None
    readback_hash: str


class QuantRepository:
    def __init__(
        self, connection: sqlite3.Connection, *, core_outbox: MisCoreOutboxPort | None = None,
        core_receipt_verifier: CoreReceiptVerifier | None = None,
    ) -> None:
        self.connection = connection
        self.core_outbox = core_outbox
        self.core_receipt_verifier = (
            require_c0_verifier(core_receipt_verifier)
            if core_receipt_verifier is not None else None
        )
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=5000")

    def close(self) -> None:
        self.connection.close()

    def __del__(self) -> None:
        try:
            self.connection.close()
        except Exception:
            return None

    def migration_preview(self) -> Mapping[str, Any]:
        current = self.current_schema_version()
        return {
            "operation": "quant_research.migration.preview",
            "from_version": current,
            "to_version": SCHEMA_VERSION,
            "checksum": SCHEMA_CHECKSUM,
            "destructive": False,
            "backup_required": current > 0,
            "rollback_available": True,
        }

    def dry_run(self, identity: Any = None, target_version: str = "1.0.0") -> Mapping[str, Any]:
        return {**self.migration_preview(), "target_version": target_version}

    def migrate(self) -> MigrationReceipt:
        previous = self.current_schema_version()
        if previous not in {0, SCHEMA_VERSION}:
            raise QuantContractError(f"unsupported Quant schema version {previous}")
        with self.connection:
            self.connection.executescript(SCHEMA_SQL)
            existing = self.connection.execute(
                "SELECT checksum FROM quant_research_schema_migrations WHERE version=?",
                (SCHEMA_VERSION,),
            ).fetchone()
            if existing and existing["checksum"] != SCHEMA_CHECKSUM:
                raise QuantContractError("installed Quant migration checksum mismatch")
            self.connection.execute(
                "INSERT OR IGNORE INTO quant_research_schema_migrations(version, checksum, applied_at) VALUES (?, ?, ?)",
                (SCHEMA_VERSION, SCHEMA_CHECKSUM, utc_now()),
            )
        return self._migration_receipt("apply", previous, SCHEMA_VERSION, None)

    def apply_once(self, command: Any = None, migration_ids: Sequence[str] = ()) -> Mapping[str, Any]:
        if migration_ids and tuple(migration_ids) != ("quant_research.migration.domain_v1",):
            raise QuantContractError("unexpected Quant migration ids")
        return asdict(self.migrate())

    def readback(self, identity: Any = None, migration_ids: Sequence[str] = ()) -> Mapping[str, Any]:
        return {
            "schema_version": self.current_schema_version(),
            "migration_ids": tuple(migration_ids),
            "row_counts": self.row_counts(),
            "readback_hash": self._migration_receipt("readback", SCHEMA_VERSION, SCHEMA_VERSION, None).readback_hash,
        }

    def backup(self, path: Path) -> MigrationReceipt:
        if path.exists():
            raise QuantContractError("backup path already exists")
        destination = sqlite3.connect(path)
        try:
            self.connection.backup(destination)
        finally:
            destination.close()
        return self._migration_receipt("backup", self.current_schema_version(), self.current_schema_version(), str(path))

    def restore_verified_backup(self, path: Path, expected_sha256: str) -> MigrationReceipt:
        """Restore only an explicitly selected, hash-verified SQLite backup."""

        if not path.is_file() or path.is_symlink():
            raise QuantContractError("backup must be a regular non-symlink file")
        actual_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual_sha256 != expected_sha256:
            raise QuantContractError("backup sha256 does not match the approved restore input")
        source = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            integrity = source.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise QuantContractError("backup SQLite integrity check failed")
            migration = source.execute(
                "SELECT checksum FROM quant_research_schema_migrations WHERE version=?",
                (SCHEMA_VERSION,),
            ).fetchone()
            if not migration or migration[0] != SCHEMA_CHECKSUM:
                raise QuantContractError("backup Quant schema checksum mismatch")
            with self.connection:
                source.backup(self.connection)
        finally:
            source.close()
        return self._migration_receipt(
            "restore_verified_backup", SCHEMA_VERSION, self.current_schema_version(), str(path)
        )

    def restore(self, command: Any, backup_receipt_id: str) -> Mapping[str, Any]:
        raise QuantContractError(
            "domain restore requires a C0-resolved verified backup path and sha256; opaque receipt resolution stays Core-owned"
        )

    def rollback(self, command: Any = None, backup_receipt_id: str = "") -> Mapping[str, Any]:
        return asdict(self.rollback_empty_install())

    def receipt(self, transaction_id: str, readback_hash: str) -> Any:
        raise QuantContractError("Core LifecycleReceipt is issued only by the shared lifecycle authority")

    def current_schema_version(self) -> int:
        exists = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='quant_research_schema_migrations'"
        ).fetchone()
        if not exists:
            return 0
        row = self.connection.execute(
            "SELECT COALESCE(MAX(version), 0) AS version FROM quant_research_schema_migrations"
        ).fetchone()
        return int(row["version"])

    def rollback_empty_install(self) -> MigrationReceipt:
        counts = self.row_counts()
        if any(counts.values()):
            raise QuantContractError("rollback refuses to delete non-empty Quant history; restore backup instead")
        previous = self.current_schema_version()
        with self.connection:
            self.connection.executescript(DOWN_SQL)
        return MigrationReceipt(
            operation="rollback_empty_install",
            from_version=previous,
            to_version=0,
            checksum=SCHEMA_CHECKSUM,
            row_counts={},
            backup_path=None,
            readback_hash=canonical_sha256({"schema_version": 0, "row_counts": {}}),
        )

    def put_immutable(self, value: Any) -> str:
        payload = as_record(value)
        domain_type = payload["domain_type"]
        record_id = _record_id(payload)
        workspace_id = payload.get("workspace_id")
        if not isinstance(workspace_id, str) or not workspace_id:
            raise QuantContractError(f"{domain_type} must carry workspace_id")
        payload_json = canonical_json(payload)
        payload_hash = canonical_sha256(payload)
        with self.connection:
            inserted = self.connection.execute(
                """INSERT OR IGNORE INTO quant_research_records
                   (domain_type, record_id, workspace_id, project_id, run_id, payload_json, payload_hash, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    domain_type,
                    record_id,
                    workspace_id,
                    payload.get("project_id"),
                    payload.get("run_id"),
                    payload_json,
                    payload_hash,
                    utc_now(),
                ),
            )
            existing = self.connection.execute(
                """SELECT payload_hash FROM quant_research_records
                   WHERE workspace_id=? AND project_id=? AND domain_type=? AND record_id=?""",
                (workspace_id, payload.get("project_id"), domain_type, record_id),
            ).fetchone()
            if existing is None or existing["payload_hash"] != payload_hash:
                raise QuantContractError(
                    "immutable domain record id was reused with different content"
                )
            if inserted.rowcount == 1:
                correlation_id = str(
                    payload.get("run_id") or payload.get("project_id") or workspace_id
                )
                sequence = self._next_event_sequence(workspace_id, correlation_id)
                self._append_core_event({
                    "workspace_id": workspace_id,
                    "event_type": "quant_research.domain_record.created",
                    "idempotency_key": f"{workspace_id}:{domain_type}:{record_id}:{payload_hash}",
                    "correlation_id": correlation_id,
                    "sequence": sequence,
                    "payload_hash": payload_hash,
                })
        return payload_hash

    def get(
        self, domain_type: str, record_id: str, workspace_id: str, project_id: str
    ) -> Mapping[str, Any] | None:
        row = self.connection.execute(
            """SELECT payload_json,payload_hash FROM quant_research_records
               WHERE domain_type=? AND record_id=? AND workspace_id=? AND project_id=?
                 AND archived_at IS NULL""",
            (domain_type, record_id, workspace_id, project_id),
        ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload_json"])
        if canonical_sha256(payload) != row["payload_hash"]:
            raise QuantContractError("immutable domain record payload hash mismatch")
        return payload

    def list(
        self, domain_type: str, workspace_id: str, project_id: str
    ) -> tuple[Mapping[str, Any], ...]:
        rows = self.connection.execute(
            """SELECT payload_json,payload_hash FROM quant_research_records
               WHERE domain_type=? AND workspace_id=? AND project_id=? AND archived_at IS NULL
               ORDER BY created_at, record_id""",
            (domain_type, workspace_id, project_id),
        ).fetchall()
        records = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            if canonical_sha256(payload) != row["payload_hash"]:
                raise QuantContractError("immutable domain record payload hash mismatch")
            records.append(payload)
        return tuple(records)

    def archive(
        self, domain_type: str, record_id: str, workspace_id: str, project_id: str
    ) -> None:
        with self.connection:
            cursor = self.connection.execute(
                """UPDATE quant_research_records SET archived_at=?
                   WHERE domain_type=? AND record_id=? AND workspace_id=? AND project_id=?
                     AND archived_at IS NULL""",
                (utc_now(), domain_type, record_id, workspace_id, project_id),
            )
            if cursor.rowcount == 1:
                sequence = self._next_event_sequence(workspace_id, project_id)
                self._append_core_event({
                    "workspace_id": workspace_id,
                    "event_type": "quant_research.domain_record.archived",
                    "idempotency_key": f"{workspace_id}:{project_id}:{domain_type}:{record_id}:archive",
                    "correlation_id": project_id,
                    "sequence": sequence,
                    "payload_hash": canonical_sha256({
                        "domain_type": domain_type, "record_id": record_id,
                        "workspace_id": workspace_id, "project_id": project_id,
                    }),
                })
        if cursor.rowcount != 1:
            raise QuantContractError("domain record was not found or already archived")

    def load_checkpoint(
        self, workflow_id: str, workspace_id: str, project_id: str
    ) -> Mapping[str, Any] | None:
        row = self.connection.execute(
            """SELECT * FROM quant_research_workflow_checkpoints
               WHERE workflow_id=? AND workspace_id=? AND project_id=?""",
            (workflow_id, workspace_id, project_id),
        ).fetchone()
        if not row:
            return None
        state = json.loads(row["state_json"])
        if canonical_sha256(state) != row["state_hash"]:
            raise QuantContractError("workflow checkpoint hash mismatch")
        return {
            "phase": row["phase"],
            "state": state,
            "version": row["version"],
            "project_id": row["project_id"],
            "run_id": row["run_id"],
            "updated_at": row["updated_at"],
        }

    def save_checkpoint(
        self,
        *,
        workflow_id: str,
        workspace_id: str,
        project_id: str,
        run_id: str,
        phase: str,
        state: Mapping[str, Any],
        expected_version: int | None,
    ) -> int:
        state_json = canonical_json(state)
        state_hash = canonical_sha256(state)
        with self.connection:
            row = self.connection.execute(
                """SELECT version FROM quant_research_workflow_checkpoints
                   WHERE workspace_id=? AND project_id=? AND workflow_id=?""",
                (workspace_id, project_id, workflow_id),
            ).fetchone()
            if row is None:
                if expected_version not in {None, 0}:
                    raise QuantContractError("checkpoint optimistic version mismatch")
                version = 1
                self.connection.execute(
                    """INSERT INTO quant_research_workflow_checkpoints
                       (workflow_id, workspace_id, project_id, run_id, phase, state_json, state_hash, version, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (workflow_id, workspace_id, project_id, run_id, phase, state_json, state_hash, version, utc_now()),
                )
                self._append_core_event(
                    {
                        "workspace_id": workspace_id,
                        "event_type": "quant_research.workflow.phase_changed",
                        "idempotency_key": f"{run_id}:{workflow_id}:{version}",
                        "correlation_id": run_id,
                        "sequence": self._next_event_sequence(workspace_id, run_id),
                        "payload_hash": canonical_sha256({"workflow_id": workflow_id, "phase": phase, "state_hash": state_hash}),
                    },
                )
                return version
            if expected_version != row["version"]:
                raise QuantContractError("checkpoint optimistic version mismatch")
            version = int(row["version"]) + 1
            self.connection.execute(
                """UPDATE quant_research_workflow_checkpoints
                   SET phase=?, state_json=?, state_hash=?, version=?, updated_at=?
                   WHERE workspace_id=? AND project_id=? AND workflow_id=? AND version=?""",
                (
                    phase, state_json, state_hash, version, utc_now(), workspace_id,
                    project_id,
                    workflow_id, expected_version,
                ),
            )
            self._append_core_event(
                {
                    "workspace_id": workspace_id,
                    "event_type": "quant_research.workflow.phase_changed",
                    "idempotency_key": f"{run_id}:{workflow_id}:{version}",
                    "correlation_id": run_id,
                    "sequence": self._next_event_sequence(workspace_id, run_id),
                    "payload_hash": canonical_sha256({"workflow_id": workflow_id, "phase": phase, "state_hash": state_hash}),
                },
            )
            return version

    def _append_core_event(self, event: Mapping[str, Any]) -> Mapping[str, Any]:
        if self.core_outbox is None:
            raise QuantContractError("MIS Core transactional outbox is required")
        if self.core_receipt_verifier is None:
            raise QuantContractError("C0 Core receipt verifier is required for outbox authority")
        if not self.connection.in_transaction:
            raise QuantContractError("Core outbox append requires the active domain transaction")
        readback = self.core_outbox.append_domain_event_in_transaction(
            connection=self.connection,
            event={"template_id": "quant_research", "schema_version": "template-event/v1", **event},
        )
        expected = {
            "owner": "mis_core",
            "workspace_id": event["workspace_id"],
            "idempotency_key": event["idempotency_key"],
            "correlation_id": event["correlation_id"],
            "sequence": int(event["sequence"]),
            "payload_hash": event["payload_hash"],
        }
        return require_core_receipt(
            readback, verifier=self.core_receipt_verifier,
            purpose="quant.core.outbox.append", bindings=expected,
        )

    def _next_event_sequence(self, workspace_id: str, correlation_id: str) -> int:
        row = self.connection.execute(
            """SELECT next_sequence FROM quant_research_event_sequences
               WHERE workspace_id=? AND correlation_id=?""",
            (workspace_id, correlation_id),
        ).fetchone()
        sequence = int(row["next_sequence"]) if row else 1
        self.connection.execute(
            """INSERT INTO quant_research_event_sequences(workspace_id,correlation_id,next_sequence)
               VALUES(?,?,?) ON CONFLICT(workspace_id,correlation_id)
               DO UPDATE SET next_sequence=excluded.next_sequence""",
            (workspace_id, correlation_id, sequence + 1),
        )
        return sequence

    def row_counts(self) -> Mapping[str, int]:
        counts: dict[str, int] = {}
        for table in (
            "quant_research_records", "quant_research_workflow_checkpoints",
            "quant_research_migration_operations",
            "quant_research_event_sequences",
        ):
            exists = self.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            counts[table] = int(self.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]) if exists else 0
        return counts

    def _migration_receipt(self, operation: str, previous: int, current: int, backup_path: str | None) -> MigrationReceipt:
        counts = self.row_counts()
        return MigrationReceipt(
            operation=operation,
            from_version=previous,
            to_version=current,
            checksum=SCHEMA_CHECKSUM,
            row_counts=counts,
            backup_path=backup_path,
            readback_hash=canonical_sha256({"schema_version": current, "row_counts": counts}),
        )


def _record_id(payload: Mapping[str, Any]) -> str:
    candidates = [value for key, value in payload.items() if key.endswith("_id") and key not in {"workspace_id", "project_id", "task_id", "plan_id", "run_id", "artifact_id", "evaluation_id"}]
    if not candidates or not isinstance(candidates[0], str):
        raise QuantContractError("domain record has no primary *_id")
    return candidates[0]


class QuantTemplateMigrationAdapter:
    """Frozen TemplateMigrationPort adapter; Core remains receipt authority."""

    MIGRATION_ID = "quant_research.migration.domain_v1"

    def __init__(
        self,
        repository: QuantRepository,
        *,
        backup_dir: Path,
        receipt_issuer: Callable[..., Mapping[str, Any]],
        authorize_command: Callable[..., Mapping[str, Any]],
        core_receipt_verifier: CoreReceiptVerifier | None = None,
    ) -> None:
        self.repository = repository
        self.backup_dir = backup_dir
        self.receipt_issuer = receipt_issuer
        self.authorize_command = authorize_command
        self.core_receipt_verifier = require_c0_verifier(
            core_receipt_verifier or repository.core_receipt_verifier
        )
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self._recover_pending_restores()

    def _put_operation(
        self, operation_id: str, workspace_id: str, kind: str, payload: Mapping[str, Any]
    ) -> None:
        payload_json = canonical_json(payload)
        payload_hash = canonical_sha256(payload)
        with self.repository.connection:
            self.repository.connection.execute(
                """INSERT OR IGNORE INTO quant_research_migration_operations
                   (operation_id,workspace_id,kind,payload_json,payload_hash,created_at)
                   VALUES(?,?,?,?,?,?)""",
                (operation_id, workspace_id, kind, payload_json, payload_hash, utc_now()),
            )
            row = self.repository.connection.execute(
                "SELECT kind,payload_hash FROM quant_research_migration_operations WHERE operation_id=? AND workspace_id=?",
                (operation_id, workspace_id),
            ).fetchone()
            if row is None or row["kind"] != kind or row["payload_hash"] != payload_hash:
                raise QuantContractError("migration operation idempotency conflict")

    def _get_operation(
        self, operation_id: str, workspace_id: str, kind: str
    ) -> Mapping[str, Any] | None:
        exists = self.repository.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='quant_research_migration_operations'"
        ).fetchone()
        if exists is None:
            return None
        row = self.repository.connection.execute(
            """SELECT payload_json,payload_hash FROM quant_research_migration_operations
               WHERE operation_id=? AND workspace_id=? AND kind=?""",
            (operation_id, workspace_id, kind),
        ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload_json"])
        if canonical_sha256(payload) != row["payload_hash"]:
            raise QuantContractError("migration operation hash mismatch")
        return payload

    @staticmethod
    def _validate_identity(identity: InstallationIdentity) -> None:
        if identity.template_id != "quant_research" or not identity.workspace_id:
            raise QuantContractError("Quant migration identity mismatch")

    def dry_run(self, identity: InstallationIdentity, target_version: str) -> Mapping[str, Any]:
        self._validate_identity(identity)
        if target_version != "1.0.0":
            raise QuantContractError("unsupported Quant migration target")
        return {
            **self.repository.migration_preview(),
            "workspace_id": identity.workspace_id,
            "template_id": identity.template_id,
            "target_version": target_version,
            "migration_ids": (self.MIGRATION_ID,),
            "dry_run": True,
        }

    def backup(self, identity: InstallationIdentity) -> Mapping[str, Any]:
        self._validate_identity(identity)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            prefix="quant-research-", suffix=".sqlite3", dir=self.backup_dir, delete=False
        )
        handle.close()
        path = Path(handle.name)
        path.unlink()
        migration = self.repository.backup(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        backup_receipt_id = f"qmb_{canonical_sha256((identity.workspace_id, digest))[:24]}"
        self._put_operation(
            backup_receipt_id,
            identity.workspace_id,
            "backup",
            {"path": str(path.resolve()), "sha256": digest},
        )
        return {
            "backup_receipt_id": backup_receipt_id,
            "backup_sha256": digest,
            **asdict(migration),
        }

    def apply_once(
        self, command: LifecycleCommand, migration_ids: Sequence[str]
    ) -> Mapping[str, Any]:
        self._validate_command(command, {"install", "upgrade"})
        if tuple(migration_ids) != (self.MIGRATION_ID,):
            raise QuantContractError("unexpected Quant migration ids")
        transaction_id = f"quant-migration:{canonical_sha256((command.workspace_id, command.idempotency_key))[:24]}"
        prior = self._get_operation(transaction_id, command.workspace_id, "transaction")
        if prior is not None:
            if prior["command"] != asdict(command):
                raise QuantContractError("migration idempotency conflict")
            return {"transaction_id": transaction_id, "readback_hash": prior["readback_hash"], "idempotent": True}
        self._authorize(
            command, consume=True, migration_ids=tuple(migration_ids)
        )
        migration = self.repository.migrate()
        readback = self.readback(
            InstallationIdentity(command.workspace_id, command.template_id), migration_ids
        )
        if readback["readback_ok"] is not True:
            raise QuantContractError("migration readback failed")
        self._put_operation(
            transaction_id,
            command.workspace_id,
            "transaction",
            {"command": asdict(command), "readback_hash": str(readback["readback_hash"])},
        )
        return {"transaction_id": transaction_id, **asdict(migration)}

    def readback(
        self, identity: InstallationIdentity, migration_ids: Sequence[str]
    ) -> Mapping[str, Any]:
        self._validate_identity(identity)
        requested = tuple(migration_ids)
        row = self.repository.connection.execute(
            "SELECT checksum FROM quant_research_schema_migrations WHERE version=?",
            (SCHEMA_VERSION,),
        ).fetchone() if self.repository.current_schema_version() == SCHEMA_VERSION else None
        readback_ok = (
            requested == (self.MIGRATION_ID,)
            and row is not None
            and row["checksum"] == SCHEMA_CHECKSUM
        )
        domain_counts = {
            key: value for key, value in self.repository.row_counts().items()
            if key != "quant_research_migration_operations"
        }
        payload = {
            "workspace_id": identity.workspace_id,
            "template_id": identity.template_id,
            "migration_ids": requested,
            "schema_version": self.repository.current_schema_version(),
            "checksum": row["checksum"] if row else None,
            "row_counts": domain_counts,
            "readback_ok": readback_ok,
        }
        return {**payload, "readback_hash": canonical_sha256(payload)}

    def rollback(self, command: LifecycleCommand, backup_receipt_id: str) -> Mapping[str, Any]:
        self._validate_command(command, {"rollback"})
        return self._restore(command, backup_receipt_id, "rollback")

    def restore(self, command: LifecycleCommand, backup_receipt_id: str) -> Mapping[str, Any]:
        self._validate_command(command, {"restore"})
        return self._restore(command, backup_receipt_id, "restore")

    def _restore(
        self, command: LifecycleCommand, backup_receipt_id: str, operation: str
    ) -> Mapping[str, Any]:
        operation_id = f"quant-{operation}:{canonical_sha256((command.workspace_id, command.idempotency_key, backup_receipt_id))[:24]}"
        prior = self._get_operation(operation_id, command.workspace_id, "transaction")
        if prior is not None:
            if (
                prior.get("command") != asdict(command)
                or prior.get("backup_receipt_id") != backup_receipt_id
            ):
                raise QuantContractError("migration restore idempotency conflict")
            return {
                "operation": operation, "backup_receipt_id": backup_receipt_id,
                "readback_ok": True, "idempotent": True,
                "readback_hash": prior["readback_hash"],
            }
        self._authorize(
            command, consume=True, backup_receipt_id=backup_receipt_id
        )
        backup = self._get_operation(backup_receipt_id, command.workspace_id, "backup")
        if backup is None:
            raise QuantContractError("unknown Quant backup receipt")
        path = Path(str(backup["path"])).resolve()
        if self.backup_dir.resolve() not in path.parents:
            raise QuantContractError("backup receipt escaped the approved backup directory")
        preserved_operations = tuple(
            dict(row) for row in self.repository.connection.execute(
                "SELECT * FROM quant_research_migration_operations"
            ).fetchall()
        )
        journal = {
            "schema_version": "quant-restore-journal/v1",
            "operation_id": operation_id,
            "operation": operation,
            "command": asdict(command),
            "backup_receipt_id": backup_receipt_id,
            "backup_path": str(path),
            "backup_sha256": str(backup["sha256"]),
            "preserved_operations": preserved_operations,
        }
        self._write_restore_journal(journal)
        return self._finish_restore_from_journal(journal, recovering=False)

    def _finish_restore_from_journal(
        self, journal: Mapping[str, Any], *, recovering: bool
    ) -> Mapping[str, Any]:
        command = LifecycleCommand(**dict(journal["command"]))
        operation = str(journal["operation"])
        self._validate_command(command, {operation})
        path = Path(str(journal["backup_path"])).resolve()
        if self.backup_dir.resolve() not in path.parents:
            raise QuantContractError("restore journal escaped the approved backup directory")
        if recovering:
            self._authorize(
                command, consume=False,
                backup_receipt_id=str(journal["backup_receipt_id"]),
            )
        migration = self.repository.restore_verified_backup(
            path, str(journal["backup_sha256"])
        )
        with self.repository.connection:
            for row in journal["preserved_operations"]:
                self.repository.connection.execute(
                    """INSERT OR IGNORE INTO quant_research_migration_operations
                       (operation_id,workspace_id,kind,payload_json,payload_hash,created_at)
                       VALUES(?,?,?,?,?,?)""",
                    tuple(row[key] for key in (
                        "operation_id", "workspace_id", "kind", "payload_json",
                        "payload_hash", "created_at",
                    )),
                )
            readback = self.readback(
                InstallationIdentity(command.workspace_id, command.template_id),
                (self.MIGRATION_ID,),
            )
            payload = {
                "command": asdict(command),
                "backup_receipt_id": journal["backup_receipt_id"],
                "backup_sha256": journal["backup_sha256"],
                "operation": operation,
                "readback_hash": readback["readback_hash"],
            }
            self.repository.connection.execute(
                """INSERT OR IGNORE INTO quant_research_migration_operations
                   (operation_id,workspace_id,kind,payload_json,payload_hash,created_at)
                   VALUES(?,?,?,?,?,?)""",
                (journal["operation_id"], command.workspace_id, "transaction", canonical_json(payload),
                 canonical_sha256(payload), utc_now()),
            )
            stored = self.repository.connection.execute(
                """SELECT payload_hash FROM quant_research_migration_operations
                   WHERE operation_id=? AND workspace_id=? AND kind='transaction'""",
                (journal["operation_id"], command.workspace_id),
            ).fetchone()
            if stored is None or stored["payload_hash"] != canonical_sha256(payload):
                raise QuantContractError("restore transaction idempotency conflict")
        self._delete_restore_journal(str(journal["operation_id"]))
        return {
            "operation": operation,
            "backup_receipt_id": journal["backup_receipt_id"],
            "readback_ok": self.repository.current_schema_version() == SCHEMA_VERSION,
            **asdict(migration),
            "readback_hash": readback["readback_hash"],
        }

    def _journal_path(self, operation_id: str) -> Path:
        return self.backup_dir / f".quant-restore-{canonical_sha256(operation_id)}.json"

    def _write_restore_journal(self, journal: Mapping[str, Any]) -> None:
        path = self._journal_path(str(journal["operation_id"]))
        if path.exists():
            if dict(self._read_restore_journal(path)) != dict(journal):
                raise QuantContractError("restore journal idempotency conflict")
            return
        envelope = {"journal": dict(journal), "journal_hash": canonical_sha256(journal)}
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(canonical_json(envelope))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            directory = os.open(self.backup_dir, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if temporary.exists():
                temporary.unlink()

    def _read_restore_journal(self, path: Path) -> Mapping[str, Any]:
        if path.is_symlink() or not path.is_file():
            raise QuantContractError("restore journal must be a regular non-symlink file")
        envelope = json.loads(path.read_text(encoding="utf-8"))
        journal = envelope.get("journal")
        if not isinstance(journal, Mapping) or envelope.get("journal_hash") != canonical_sha256(journal):
            raise QuantContractError("restore journal hash mismatch")
        if path != self._journal_path(str(journal.get("operation_id"))):
            raise QuantContractError("restore journal identity mismatch")
        return journal

    def _recover_pending_restores(self) -> None:
        for path in sorted(self.backup_dir.glob(".quant-restore-*.json")):
            self._finish_restore_from_journal(
                self._read_restore_journal(path), recovering=True
            )

    def _delete_restore_journal(self, operation_id: str) -> None:
        path = self._journal_path(operation_id)
        path.unlink(missing_ok=True)
        directory = os.open(self.backup_dir, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def _authorize(
        self, command: LifecycleCommand, *, consume: bool, **exact_binding: Any
    ) -> None:
        result = self.authorize_command(
            workspace_id=command.workspace_id, template_id=command.template_id,
            operation=command.operation, actor_id=command.actor_id,
            target_version=command.target_version,
            prepared_action_id=command.correlation_id,
            approval_id=command.approval_id, action_hash=command.action_hash,
            idempotency_key=command.idempotency_key, consume=consume,
            **exact_binding,
        )
        expected = {
            "workspace_id": command.workspace_id,
            "template_id": command.template_id, "operation": command.operation,
            "actor_id": command.actor_id,
            "target_version": command.target_version,
            "prepared_action_id": command.correlation_id,
            "approval_id": command.approval_id, "action_hash": command.action_hash,
            "prepared_action_status": "approved", "approval_status": "approved",
            "consume_once": consume,
            **exact_binding,
        }
        verified = require_core_receipt(
            result,
            verifier=self.core_receipt_verifier,
            purpose="quant.core.migration.authorize",
            bindings=expected,
        )
        if any(verified.get(k) != v for k, v in expected.items()):
            raise QuantContractError("Core migration PreparedAction/Approval readback failed")

    def receipt(self, transaction_id: str, readback_hash: str) -> LifecycleReceipt:
        row = self.repository.connection.execute(
            """SELECT workspace_id,payload_json,payload_hash FROM quant_research_migration_operations
               WHERE operation_id=? AND kind='transaction'""",
            (transaction_id,),
        ).fetchone()
        if row is None:
            raise QuantContractError("migration transaction/readback binding failed")
        item = json.loads(row["payload_json"])
        if canonical_sha256(item) != row["payload_hash"] or item["readback_hash"] != readback_hash:
            raise QuantContractError("migration transaction/readback binding failed")
        command = LifecycleCommand(**item["command"])
        envelope = self.receipt_issuer(
            transaction_id=transaction_id,
            readback_hash=readback_hash,
            command=command,
        )
        payload = require_core_receipt(
            envelope,
            verifier=self.core_receipt_verifier,
            purpose="quant.core.lifecycle.receipt",
            bindings={
                "transaction_id": transaction_id,
                "operation": command.operation,
                "readback_hash": readback_hash,
                "action_hash": command.action_hash,
                "idempotency_key": command.idempotency_key,
                "workspace_id": command.workspace_id,
                "template_id": "quant_research",
                "approval_id": command.approval_id,
            },
        )
        try:
            receipt_fields = {
                field: payload[field] for field in LifecycleReceipt.__dataclass_fields__
            }
            receipt_fields["artifact_ids"] = tuple(receipt_fields["artifact_ids"])
            receipt = LifecycleReceipt(**receipt_fields)
        except (KeyError, TypeError, ValueError) as exc:
            raise QuantContractError("Core lifecycle receipt payload is incomplete") from exc
        if (
            receipt.transaction_id != transaction_id
            or receipt.operation != command.operation
            or receipt.readback_hash != readback_hash
            or receipt.action_hash != command.action_hash
            or receipt.idempotency_key != command.idempotency_key
            or receipt.workspace_id != command.workspace_id
            or receipt.template_id != "quant_research"
            or receipt.approval_id != command.approval_id
            or not receipt.receipt_hash
            or not receipt.audit_id
            or not receipt.artifact_ids
        ):
            raise QuantContractError("Core lifecycle receipt readback mismatch")
        return receipt

    @staticmethod
    def _validate_command(
        command: LifecycleCommand, expected_operations: set[str]
    ) -> None:
        if (
            command.template_id != "quant_research"
            or command.operation not in expected_operations
            or not re.fullmatch(r"[0-9a-f]{64}", command.action_hash)
            or not command.approval_id
            or not command.correlation_id.startswith("prepared_action:")
        ):
            raise QuantContractError("invalid governed Quant migration command")
