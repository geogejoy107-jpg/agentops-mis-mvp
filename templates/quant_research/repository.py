"""SQLite domain repository; MIS Core identities remain referenced, never copied."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping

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
            return version

    def row_counts(self) -> Mapping[str, int]:
        counts: dict[str, int] = {}
        for table in ("quant_research_records", "quant_research_workflow_checkpoints"):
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
