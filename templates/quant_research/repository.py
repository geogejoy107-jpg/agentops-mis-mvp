"""SQLite domain repository; MIS Core identities remain referenced, never copied."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Any, Callable, Mapping, Sequence

from template_runtime.protocols import (
    InstallationIdentity,
    LifecycleCommand,
    LifecycleReceipt,
    OutboxRecord,
)

from .models import QuantContractError, as_record, canonical_json, canonical_sha256, utc_now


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
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=5000")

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
            self.connection.execute(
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
                   WHERE workspace_id=? AND domain_type=? AND record_id=?""",
                (workspace_id, domain_type, record_id),
            ).fetchone()
            if existing is None or existing["payload_hash"] != payload_hash:
                raise QuantContractError(
                    "immutable domain record id was reused with different content"
                )
        return payload_hash

    def get(self, domain_type: str, record_id: str, workspace_id: str) -> Mapping[str, Any] | None:
        row = self.connection.execute(
            """SELECT payload_json FROM quant_research_records
               WHERE domain_type=? AND record_id=? AND workspace_id=? AND archived_at IS NULL""",
            (domain_type, record_id, workspace_id),
        ).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def list(self, domain_type: str, workspace_id: str) -> tuple[Mapping[str, Any], ...]:
        rows = self.connection.execute(
            """SELECT payload_json FROM quant_research_records
               WHERE domain_type=? AND workspace_id=? AND archived_at IS NULL
               ORDER BY created_at, record_id""",
            (domain_type, workspace_id),
        ).fetchall()
        return tuple(json.loads(row["payload_json"]) for row in rows)

    def archive(self, domain_type: str, record_id: str, workspace_id: str) -> None:
        with self.connection:
            cursor = self.connection.execute(
                """UPDATE quant_research_records SET archived_at=?
                   WHERE domain_type=? AND record_id=? AND workspace_id=? AND archived_at IS NULL""",
                (utc_now(), domain_type, record_id, workspace_id),
            )
        if cursor.rowcount != 1:
            raise QuantContractError("domain record was not found or already archived")

    def load_checkpoint(self, workflow_id: str, workspace_id: str) -> Mapping[str, Any] | None:
        row = self.connection.execute(
            """SELECT * FROM quant_research_workflow_checkpoints
               WHERE workflow_id=? AND workspace_id=?""",
            (workflow_id, workspace_id),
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
                   WHERE workspace_id=? AND workflow_id=?""",
                (workspace_id, workflow_id),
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
                self._append_outbox_conn(
                    self.connection,
                    {
                        "workspace_id": workspace_id,
                        "event_type": "quant_research.workflow.phase_changed",
                        "idempotency_key": f"{run_id}:{workflow_id}:{version}",
                        "correlation_id": run_id,
                        "sequence": version,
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
                   WHERE workspace_id=? AND workflow_id=? AND version=?""",
                (
                    phase, state_json, state_hash, version, utc_now(), workspace_id,
                    workflow_id, expected_version,
                ),
            )
            self._append_outbox_conn(
                self.connection,
                {
                    "workspace_id": workspace_id,
                    "event_type": "quant_research.workflow.phase_changed",
                    "idempotency_key": f"{run_id}:{workflow_id}:{version}",
                    "correlation_id": run_id,
                    "sequence": version,
                    "payload_hash": canonical_sha256({"workflow_id": workflow_id, "phase": phase, "state_hash": state_hash}),
                },
            )
            return version

    @staticmethod
    def _row_to_outbox(row: sqlite3.Row) -> OutboxRecord:
        return OutboxRecord(
            outbox_id=row["outbox_id"], workspace_id=row["workspace_id"],
            template_id=row["template_id"], event_id=row["event_id"],
            event_type=row["event_type"], schema_version=row["schema_version"],
            idempotency_key=row["idempotency_key"], correlation_id=row["correlation_id"],
            sequence=row["sequence"], payload_hash=row["payload_hash"], status=row["status"],
            attempts=row["attempts"], next_attempt_at=row["next_attempt_at"],
        )

    def _append_outbox_conn(self, conn: sqlite3.Connection, event: Mapping[str, Any]) -> OutboxRecord:
        event_id = f"qevt_{canonical_sha256(event)[:24]}"
        outbox_id = f"qout_{canonical_sha256((event_id, event['idempotency_key']))[:24]}"
        conn.execute(
            """INSERT OR IGNORE INTO quant_research_outbox
               (outbox_id,workspace_id,template_id,event_id,event_type,schema_version,
                idempotency_key,correlation_id,sequence,payload_hash,status,attempts)
               VALUES(?,?,'quant_research',?,?,'template-event/v1',?,?,?,?, 'pending',0)""",
            (outbox_id,event["workspace_id"],event_id,event["event_type"],event["idempotency_key"],
             event["correlation_id"],int(event["sequence"]),event["payload_hash"]),
        )
        row = conn.execute("SELECT * FROM quant_research_outbox WHERE idempotency_key=?", (event["idempotency_key"],)).fetchone()
        if row is None or row["payload_hash"] != event["payload_hash"]:
            raise QuantContractError("outbox idempotency conflict")
        return self._row_to_outbox(row)

    def append_in_transaction(self, event: Mapping[str, Any]) -> OutboxRecord:
        if not self.connection.in_transaction:
            raise QuantContractError("outbox append requires an active domain transaction")
        return self._append_outbox_conn(self.connection, event)

    def claim(self, consumer_id: str, limit: int) -> Sequence[OutboxRecord]:
        if not consumer_id or limit < 1:
            raise QuantContractError("valid consumer and positive limit required")
        with self.connection:
            rows = self.connection.execute(
                "SELECT * FROM quant_research_outbox WHERE status IN ('pending','failed') ORDER BY correlation_id,sequence LIMIT ?",
                (min(limit, 1000),),
            ).fetchall()
            for row in rows:
                self.connection.execute("UPDATE quant_research_outbox SET status='claimed',attempts=attempts+1 WHERE outbox_id=?", (row["outbox_id"],))
        return tuple(self._row_to_outbox(self.connection.execute("SELECT * FROM quant_research_outbox WHERE outbox_id=?", (row["outbox_id"],)).fetchone()) for row in rows)

    def acknowledge(self, outbox_id: str, delivery_receipt_hash: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", delivery_receipt_hash):
            raise QuantContractError("delivery receipt must be sha256")
        with self.connection:
            changed = self.connection.execute("UPDATE quant_research_outbox SET status='delivered',delivery_receipt_hash=? WHERE outbox_id=? AND status='claimed'", (delivery_receipt_hash,outbox_id)).rowcount
        if changed != 1: raise QuantContractError("outbox acknowledge requires claimed record")

    def fail(self, outbox_id: str, error_code: str, retryable: bool) -> None:
        status = "failed" if retryable else "dead_letter"
        with self.connection:
            changed = self.connection.execute("UPDATE quant_research_outbox SET status=?,error_code=? WHERE outbox_id=? AND status='claimed'", (status,error_code,outbox_id)).rowcount
        if changed != 1: raise QuantContractError("outbox failure requires claimed record")

    def replay(self, outbox_id: str, idempotency_key: str) -> OutboxRecord:
        with self.connection:
            row = self.connection.execute("SELECT * FROM quant_research_outbox WHERE outbox_id=?", (outbox_id,)).fetchone()
            if row is None or row["status"] not in {"delivered","dead_letter"}: raise QuantContractError("only terminal outbox records can replay")
            event = dict(row); event["idempotency_key"] = idempotency_key; event["sequence"] = int(row["sequence"])+1_000_000
            return self._append_outbox_conn(self.connection,event)

    def dead_letter(self, outbox_id: str, reason: str) -> None:
        with self.connection:
            changed=self.connection.execute("UPDATE quant_research_outbox SET status='dead_letter',error_code=? WHERE outbox_id=? AND status!='delivered'",(reason,outbox_id)).rowcount
        if changed != 1: raise QuantContractError("outbox record cannot be dead-lettered")

    def row_counts(self) -> Mapping[str, int]:
        counts: dict[str, int] = {}
        for table in ("quant_research_records", "quant_research_workflow_checkpoints", "quant_research_outbox"):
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
        receipt_issuer: Callable[..., LifecycleReceipt],
    ) -> None:
        self.repository = repository
        self.backup_dir = backup_dir
        self.receipt_issuer = receipt_issuer
        self._backups: dict[str, tuple[Path, str]] = {}
        self._transactions: dict[str, tuple[LifecycleCommand, str]] = {}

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
        self._backups[backup_receipt_id] = (path, digest)
        return {
            "backup_receipt_id": backup_receipt_id,
            "backup_sha256": digest,
            **asdict(migration),
        }

    def apply_once(
        self, command: LifecycleCommand, migration_ids: Sequence[str]
    ) -> Mapping[str, Any]:
        self._validate_command(command)
        if tuple(migration_ids) != (self.MIGRATION_ID,):
            raise QuantContractError("unexpected Quant migration ids")
        transaction_id = f"quant-migration:{canonical_sha256((command.workspace_id, command.idempotency_key))[:24]}"
        prior = self._transactions.get(transaction_id)
        if prior is not None:
            if prior[0].action_hash != command.action_hash:
                raise QuantContractError("migration idempotency conflict")
            return {"transaction_id": transaction_id, "readback_hash": prior[1], "idempotent": True}
        migration = self.repository.migrate()
        readback = self.readback(
            InstallationIdentity(command.workspace_id, command.template_id), migration_ids
        )
        if readback["readback_ok"] is not True:
            raise QuantContractError("migration readback failed")
        self._transactions[transaction_id] = (command, str(readback["readback_hash"]))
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
        payload = {
            "workspace_id": identity.workspace_id,
            "template_id": identity.template_id,
            "migration_ids": requested,
            "schema_version": self.repository.current_schema_version(),
            "checksum": row["checksum"] if row else None,
            "row_counts": self.repository.row_counts(),
            "readback_ok": readback_ok,
        }
        return {**payload, "readback_hash": canonical_sha256(payload)}

    def rollback(self, command: LifecycleCommand, backup_receipt_id: str) -> Mapping[str, Any]:
        return self._restore(command, backup_receipt_id, "rollback")

    def restore(self, command: LifecycleCommand, backup_receipt_id: str) -> Mapping[str, Any]:
        return self._restore(command, backup_receipt_id, "restore")

    def _restore(
        self, command: LifecycleCommand, backup_receipt_id: str, operation: str
    ) -> Mapping[str, Any]:
        self._validate_command(command)
        backup = self._backups.get(backup_receipt_id)
        if backup is None:
            raise QuantContractError("unknown Quant backup receipt")
        migration = self.repository.restore_verified_backup(*backup)
        return {
            "operation": operation,
            "backup_receipt_id": backup_receipt_id,
            "readback_ok": self.repository.current_schema_version() == SCHEMA_VERSION,
            **asdict(migration),
        }

    def receipt(self, transaction_id: str, readback_hash: str) -> LifecycleReceipt:
        item = self._transactions.get(transaction_id)
        if item is None or item[1] != readback_hash:
            raise QuantContractError("migration transaction/readback binding failed")
        receipt = self.receipt_issuer(
            transaction_id=transaction_id,
            readback_hash=readback_hash,
            command=item[0],
        )
        if not isinstance(receipt, LifecycleReceipt):
            raise QuantContractError("Core lifecycle receipt issuer returned wrong type")
        if (
            receipt.transaction_id != transaction_id
            or receipt.readback_hash != readback_hash
            or receipt.action_hash != item[0].action_hash
            or receipt.workspace_id != item[0].workspace_id
            or receipt.template_id != "quant_research"
        ):
            raise QuantContractError("Core lifecycle receipt readback mismatch")
        return receipt

    @staticmethod
    def _validate_command(command: LifecycleCommand) -> None:
        if (
            command.template_id != "quant_research"
            or not re.fullmatch(r"[0-9a-f]{64}", command.action_hash)
            or not command.approval_id
        ):
            raise QuantContractError("invalid governed Quant migration command")
