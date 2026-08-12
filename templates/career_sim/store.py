"""SQLite persistence for Career domain state and reversible migration."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import uuid
from datetime import datetime, timezone
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator, Sequence

from template_runtime.protocols import (
    InstallationIdentity,
    LifecycleCommand,
    LifecycleReceipt,
)

from .errors import CareerError, ErrorCode
from .models import (
    CareerAction,
    CareerProfile,
    CareerReceipt,
    EnergyAllocation,
    StateSnapshot,
    canonical_json,
)

SCHEMA_VERSION = 1
MIGRATION_ID = "career_sim.migration_initial_v1"
MIGRATION_PATH = Path(__file__).with_name("migrations") / "0001_initial.sql"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class BackupReceipt:
    schema_version: str
    backup_path: str
    sha256: str
    size_bytes: int
    sqlite_user_version: int
    integrity_check: str


@dataclass(frozen=True)
class MigrationReceipt:
    schema_version: str
    migration_id: str
    phase: str
    from_version: int
    to_version: int
    dry_run: bool
    backup_sha256: str | None
    database_sha256: str
    readback_ok: bool
    rollback_available: bool


class CareerStore:
    """Domain repository; it references MIS Core IDs and never owns them."""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def migration_preview(self) -> dict[str, Any]:
        current = 0
        if self.path.exists():
            conn = sqlite3.connect(self.path)
            try:
                current = int(conn.execute("PRAGMA user_version").fetchone()[0])
            finally:
                conn.close()
        return {
            "schema_version": "career-migration-preview/v1",
            "migration_id": MIGRATION_ID,
            "from_version": current,
            "to_version": SCHEMA_VERSION,
            "dry_run": True,
            "backup_required": self.path.exists() and self.path.stat().st_size > 0,
            "reversible": True,
            "silent_data_loss": False,
        }

    def migrate(self) -> MigrationReceipt:
        preview = self.migration_preview()
        if preview["from_version"] > SCHEMA_VERSION:
            raise CareerError(ErrorCode.MIGRATION_FAILED, "database schema is newer than this package")
        if preview["from_version"] == SCHEMA_VERSION:
            readback = self.verify()
            if not readback["ok"]:
                raise CareerError(ErrorCode.MIGRATION_FAILED, "current schema failed readback")
            return MigrationReceipt(
                schema_version="career-migration-receipt/v1",
                migration_id=MIGRATION_ID,
                phase="receipt",
                from_version=SCHEMA_VERSION,
                to_version=SCHEMA_VERSION,
                dry_run=False,
                backup_sha256=None,
                database_sha256=_sha256_file(self.path),
                readback_ok=True,
                rollback_available=False,
            )
        backup = self.backup(self.path.with_suffix(self.path.suffix + ".pre-v1.bak")) if preview["backup_required"] else None
        with self.transaction(immediate=True) as conn:
            migration_sql = MIGRATION_PATH.read_text(encoding="utf-8")
            conn.executescript(migration_sql)
            migration_hash = hashlib.sha256(migration_sql.encode("utf-8")).hexdigest()
            conn.execute(
                "INSERT OR REPLACE INTO career_schema_receipts VALUES(?,?,?,1)",
                (MIGRATION_ID, SCHEMA_VERSION, migration_hash),
            )
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        readback = self.verify()
        if not readback["ok"]:
            if backup is not None:
                self.restore_backup(
                    backup_path=backup.backup_path,
                    target_path=self.path,
                    expected_sha256=backup.sha256,
                    expected_user_version=int(preview["from_version"]),
                )
            raise CareerError(ErrorCode.MIGRATION_FAILED, "migration readback failed")
        conn = self._connect()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
        return MigrationReceipt(
            schema_version="career-migration-receipt/v1",
            migration_id=MIGRATION_ID,
            phase="receipt",
            from_version=int(preview["from_version"]),
            to_version=SCHEMA_VERSION,
            dry_run=False,
            backup_sha256=backup.sha256 if backup else None,
            database_sha256=_sha256_file(self.path),
            readback_ok=readback["ok"],
            rollback_available=backup is not None,
        )

    def verify(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
            foreign = conn.execute("PRAGMA foreign_key_check").fetchall()
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            required = {
                "career_episodes",
                "career_steps",
                "career_schema_receipts",
            }
            return {
                "ok": integrity == "ok" and not foreign and version == SCHEMA_VERSION and required <= tables,
                "integrity_check": integrity,
                "foreign_key_errors": len(foreign),
                "user_version": version,
                "required_tables_present": required <= tables,
            }
        finally:
            conn.close()

    def create_episode(
        self,
        *,
        profile: CareerProfile,
        snapshot: StateSnapshot,
        acceptance_kind: str,
        core_project_id: str,
        core_task_id: str,
        core_plan_id: str,
        core_run_id: str,
    ) -> None:
        profile_json = canonical_json(asdict(profile))
        snapshot_json = canonical_json(asdict(snapshot))
        with self.transaction(immediate=True) as conn:
            conn.execute(
                """INSERT INTO career_episodes(
                    episode_id,workspace_id,profile_id,profile_version,profile_json,seed,
                    episode_version,simulator_version,simulator_acceptance_kind,status,
                    initial_snapshot_json,latest_snapshot_json,latest_state_hash,latest_month,
                    core_project_id,core_task_id,core_plan_id,core_run_id
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    snapshot.episode_id,
                    snapshot.state["workspace_id"],
                    profile.profile_id,
                    profile.version,
                    profile_json,
                    snapshot.state["seed"],
                    snapshot.state["episode_version"],
                    snapshot.simulator_version,
                    acceptance_kind,
                    "running",
                    snapshot_json,
                    snapshot_json,
                    snapshot.state_hash,
                    snapshot.month,
                    core_project_id,
                    core_task_id,
                    core_plan_id,
                    core_run_id,
                ),
            )

    def episode(self, episode_id: str, *, workspace_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM career_episodes WHERE episode_id=?", (episode_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise CareerError(ErrorCode.EPISODE_NOT_FOUND, "episode not found")
        if row["workspace_id"] != workspace_id:
            raise CareerError(ErrorCode.WORKSPACE_MISMATCH, "episode belongs to another workspace")
        value = dict(row)
        for field in ("profile_json", "initial_snapshot_json", "latest_snapshot_json"):
            value[field.removesuffix("_json")] = json.loads(value.pop(field))
        return value

    def step_by_idempotency(
        self, episode_id: str, *, workspace_id: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        self.episode(episode_id, workspace_id=workspace_id)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM career_steps WHERE episode_id=? AND idempotency_key=?",
                (episode_id, idempotency_key),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return {
            **dict(row),
            "action": json.loads(row["action_json"]),
            "snapshot": json.loads(row["snapshot_json"]),
            "receipt": json.loads(row["receipt_json"]),
        }

    def save_step(
        self,
        *,
        action: CareerAction,
        snapshot: StateSnapshot,
        receipt: CareerReceipt,
        runtime_receipt: Mapping[str, Any],
        model_budget_usd: float,
        max_model_calls_per_month: int,
    ) -> CareerReceipt:
        action_json = canonical_json(
            {
                "action_id": action.action_id,
                "allocation": asdict(action.allocation),
                "reason": action.reason,
                "expected_state_hash": action.expected_state_hash,
                "policy_version": action.policy_version,
            }
        )
        snapshot_json = canonical_json(asdict(snapshot))
        receipt_json = canonical_json(receipt.as_dict())
        with self.transaction(immediate=True) as conn:
            episode = conn.execute(
                "SELECT * FROM career_episodes WHERE episode_id=?", (receipt.episode_id,)
            ).fetchone()
            if episode is None:
                raise CareerError(ErrorCode.EPISODE_NOT_FOUND, "episode not found")
            existing = conn.execute(
                "SELECT action_hash,receipt_json FROM career_steps WHERE episode_id=? AND idempotency_key=?",
                (receipt.episode_id, receipt.idempotency_key),
            ).fetchone()
            if existing:
                if existing["action_hash"] != receipt.action_hash:
                    raise CareerError(ErrorCode.DUPLICATE_CONFLICT, "stored idempotency key has another action")
                return CareerReceipt.from_dict(json.loads(existing["receipt_json"]))
            if episode["latest_state_hash"] != receipt.previous_state_hash:
                raise CareerError(ErrorCode.STATE_CONFLICT, "persistent state advanced concurrently")
            model_cost_usd = float(runtime_receipt["cost_usd"])
            model_calls = int(runtime_receipt["model_calls"])
            new_cost = float(episode["model_cost_usd"]) + model_cost_usd
            if new_cost > float(model_budget_usd) + 1e-9:
                raise CareerError(ErrorCode.COST_BUDGET_EXCEEDED, "episode model budget exceeded")
            if model_calls > int(max_model_calls_per_month):
                raise CareerError(ErrorCode.COST_BUDGET_EXCEEDED, "monthly model call budget exceeded")
            conn.execute(
                """INSERT INTO career_steps(
                    episode_id,month,idempotency_key,action_hash,previous_state_hash,state_hash,
                    action_json,snapshot_json,receipt_json,model_cost_usd,model_calls,runtime_receipt_id
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    receipt.episode_id,
                    receipt.month,
                    receipt.idempotency_key,
                    receipt.action_hash,
                    receipt.previous_state_hash,
                    receipt.state_hash,
                    action_json,
                    snapshot_json,
                    receipt_json,
                    model_cost_usd,
                    model_calls,
                    runtime_receipt["receipt_id"],
                ),
            )
            status = "terminated" if snapshot.state.get("terminated") else "running"
            updated = conn.execute(
                """UPDATE career_episodes SET latest_snapshot_json=?,latest_state_hash=?,
                    latest_month=?,status=?,model_cost_usd=?,model_calls=model_calls+?,row_version=row_version+1
                   WHERE episode_id=? AND latest_state_hash=?""",
                (
                    snapshot_json,
                    snapshot.state_hash,
                    snapshot.month,
                    status,
                    new_cost,
                    model_calls,
                    receipt.episode_id,
                    receipt.previous_state_hash,
                ),
            ).rowcount
            if updated != 1:
                raise CareerError(ErrorCode.STATE_CONFLICT, "optimistic update failed")
        return receipt

    def bind_core_event(
        self, *, episode_id: str, workspace_id: str, month: int, event_id: str
    ) -> None:
        self.episode(episode_id, workspace_id=workspace_id)
        with self.transaction(immediate=True) as conn:
            updated = conn.execute(
                "UPDATE career_steps SET core_event_id=? WHERE episode_id=? AND month=? AND (core_event_id IS NULL OR core_event_id=?)",
                (event_id, episode_id, int(month), event_id),
            ).rowcount
            if updated != 1:
                raise CareerError(ErrorCode.STATE_CONFLICT, "Core event binding conflicts or step is missing")

    def steps(self, episode_id: str, *, workspace_id: str) -> tuple[dict[str, Any], ...]:
        self.episode(episode_id, workspace_id=workspace_id)
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM career_steps WHERE episode_id=? ORDER BY month", (episode_id,)
            ).fetchall()
        finally:
            conn.close()
        return tuple(
            {
                **dict(row),
                "action": json.loads(row["action_json"]),
                "snapshot": json.loads(row["snapshot_json"]),
                "receipt": json.loads(row["receipt_json"]),
            }
            for row in rows
        )

    def actions(self, episode_id: str, *, workspace_id: str) -> tuple[CareerAction, ...]:
        actions = []
        for row in self.steps(episode_id, workspace_id=workspace_id):
            item = row["action"]
            actions.append(
                CareerAction(
                    action_id=item["action_id"],
                    allocation=EnergyAllocation(**item["allocation"]),
                    reason=item["reason"],
                    expected_state_hash=item["expected_state_hash"],
                    policy_version=item["policy_version"],
                )
            )
        return tuple(actions)

    def backup(self, destination: str | os.PathLike[str]) -> BackupReceipt:
        if not self.path.exists():
            raise CareerError(ErrorCode.BACKUP_INVALID, "database does not exist")
        destination_path = Path(destination).expanduser().resolve()
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        if destination_path == self.path:
            raise CareerError(ErrorCode.BACKUP_INVALID, "backup target must differ from database")
        if destination_path.exists():
            raise CareerError(ErrorCode.BACKUP_INVALID, "backup target already exists")
        source = self._connect()
        target = sqlite3.connect(destination_path)
        try:
            source.backup(target)
            target.commit()
            integrity = str(target.execute("PRAGMA integrity_check").fetchone()[0])
            version = int(target.execute("PRAGMA user_version").fetchone()[0])
        finally:
            target.close()
            source.close()
        if integrity != "ok" or version > SCHEMA_VERSION:
            destination_path.unlink(missing_ok=True)
            raise CareerError(ErrorCode.BACKUP_INVALID, "backup verification failed")
        return BackupReceipt(
            schema_version="career-backup-receipt/v1",
            backup_path=str(destination_path),
            sha256=_sha256_file(destination_path),
            size_bytes=destination_path.stat().st_size,
            sqlite_user_version=version,
            integrity_check=integrity,
        )

    @classmethod
    def restore_backup(
        cls,
        *,
        backup_path: str | os.PathLike[str],
        target_path: str | os.PathLike[str],
        expected_sha256: str,
        expected_user_version: int = SCHEMA_VERSION,
    ) -> "CareerStore":
        backup = Path(backup_path).expanduser().resolve()
        target = Path(target_path).expanduser().resolve()
        if not backup.is_file() or _sha256_file(backup) != expected_sha256:
            raise CareerError(ErrorCode.BACKUP_INVALID, "backup hash mismatch")
        check = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
        try:
            integrity = str(check.execute("PRAGMA integrity_check").fetchone()[0])
            version = int(check.execute("PRAGMA user_version").fetchone()[0])
        finally:
            check.close()
        if integrity != "ok" or version != int(expected_user_version):
            raise CareerError(ErrorCode.BACKUP_INVALID, "backup integrity or version mismatch")
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.restore-", dir=target.parent)
        os.close(fd)
        temp = Path(temp_name)
        try:
            source = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
            destination = sqlite3.connect(temp)
            try:
                source.backup(destination)
                destination.commit()
            finally:
                destination.close()
                source.close()
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        restored = cls(target)
        if expected_user_version == SCHEMA_VERSION and not restored.verify()["ok"]:
            raise CareerError(ErrorCode.BACKUP_INVALID, "restored database failed readback")
        return restored


def create_store(database_path: str) -> CareerStore:
    return CareerStore(database_path)


def register_domain_repository():
    return CareerStore


class CareerTemplateMigrationAdapter:
    """Complete frozen TemplateMigrationPort adapter with fail-closed readback."""

    def __init__(self, database_path: str):
        self.store = CareerStore(database_path)
        self._backups: dict[str, BackupReceipt] = {}
        self._transactions: dict[str, tuple[LifecycleCommand, MigrationReceipt, str]] = {}

    def dry_run(self, identity: InstallationIdentity, target_version: str) -> Mapping[str, Any]:
        if identity.template_id != "career_sim" or target_version != "1.0.0":
            raise CareerError(ErrorCode.MIGRATION_FAILED, "migration identity/version mismatch")
        return {**self.store.migration_preview(), "workspace_id": identity.workspace_id, "target_version": target_version}

    def backup(self, identity: InstallationIdentity) -> Mapping[str, Any]:
        if identity.template_id != "career_sim":
            raise CareerError(ErrorCode.MIGRATION_FAILED, "migration identity mismatch")
        backup_id = f"backup:{uuid.uuid4().hex}"
        path = self.store.path.with_name(f".{self.store.path.name}.{uuid.uuid4().hex}.bak")
        receipt = self.store.backup(path)
        self._backups[backup_id] = receipt
        return {"backup_receipt_id": backup_id, **asdict(receipt)}

    def apply_once(self, command: LifecycleCommand, migration_ids: Sequence[str]) -> Mapping[str, Any]:
        if command.template_id != "career_sim" or tuple(migration_ids) != (MIGRATION_ID,):
            raise CareerError(ErrorCode.MIGRATION_FAILED, "unrecognized migration command")
        transaction_id = f"career-migration:{command.idempotency_key}"
        existing = self._transactions.get(transaction_id)
        if existing is not None:
            if existing[0].action_hash != command.action_hash:
                raise CareerError(ErrorCode.MIGRATION_FAILED, "migration idempotency conflict")
            return {"transaction_id": transaction_id, **asdict(existing[1])}
        migrated = self.store.migrate()
        readback = self.readback(
            InstallationIdentity(command.workspace_id, command.template_id), migration_ids
        )
        if readback.get("readback_ok") is not True:
            raise CareerError(ErrorCode.MIGRATION_FAILED, "migration readback failed")
        self._transactions[transaction_id] = (command, migrated, str(readback["readback_hash"]))
        return {"transaction_id": transaction_id, **asdict(migrated)}

    def readback(self, identity: InstallationIdentity, migration_ids: Sequence[str]) -> Mapping[str, Any]:
        verified = self.store.verify()
        migration_hash = hashlib.sha256(MIGRATION_PATH.read_bytes()).hexdigest()
        conn = self.store._connect()
        try:
            row = conn.execute(
                "SELECT migration_hash FROM career_schema_receipts WHERE migration_id=?", (MIGRATION_ID,)
            ).fetchone()
        finally:
            conn.close()
        ok = (
            identity.template_id == "career_sim"
            and tuple(migration_ids) == (MIGRATION_ID,)
            and verified["ok"]
            and row is not None
            and row["migration_hash"] == migration_hash
        )
        payload = {
            "workspace_id": identity.workspace_id,
            "template_id": identity.template_id,
            "migration_ids": list(migration_ids),
            "readback_ok": ok,
            "schema": verified,
            "migration_hash": migration_hash,
        }
        return {**payload, "readback_hash": hashlib.sha256(canonical_json(payload).encode()).hexdigest()}

    def rollback(self, command: LifecycleCommand, backup_receipt_id: str) -> Mapping[str, Any]:
        return self._restore(command, backup_receipt_id, operation="rollback")

    def restore(self, command: LifecycleCommand, backup_receipt_id: str) -> Mapping[str, Any]:
        return self._restore(command, backup_receipt_id, operation="restore")

    def _restore(self, command: LifecycleCommand, backup_receipt_id: str, *, operation: str) -> Mapping[str, Any]:
        backup = self._backups.get(backup_receipt_id)
        if backup is None or command.template_id != "career_sim":
            raise CareerError(ErrorCode.BACKUP_INVALID, "unknown migration backup receipt")
        self.store = CareerStore.restore_backup(
            backup_path=backup.backup_path,
            target_path=self.store.path,
            expected_sha256=backup.sha256,
            expected_user_version=backup.sqlite_user_version,
        )
        verified = self.store.verify() if backup.sqlite_user_version == SCHEMA_VERSION else {"ok": True}
        if not verified["ok"]:
            raise CareerError(ErrorCode.MIGRATION_FAILED, f"{operation} readback failed")
        return {"operation": operation, "backup_receipt_id": backup_receipt_id, "readback_ok": True}

    def receipt(self, transaction_id: str, readback_hash: str) -> LifecycleReceipt:
        item = self._transactions.get(transaction_id)
        if item is None or item[2] != readback_hash:
            raise CareerError(ErrorCode.MIGRATION_FAILED, "transaction/readback receipt binding failed")
        command, _migration, _stored_hash = item
        occurred_at = datetime.now(timezone.utc).isoformat()
        receipt_hash = hashlib.sha256(
            canonical_json([transaction_id, command.action_hash, readback_hash]).encode()
        ).hexdigest()
        return LifecycleReceipt(
            receipt_id=f"receipt:{receipt_hash[:24]}",
            operation=command.operation,
            workspace_id=command.workspace_id,
            template_id=command.template_id,
            previous_state="installing",
            final_state="installed",
            action_hash=command.action_hash,
            idempotency_key=command.idempotency_key,
            transaction_id=transaction_id,
            readback_hash=readback_hash,
            receipt_hash=receipt_hash,
            approval_id=command.approval_id,
            run_id=f"run:{command.correlation_id}",
            audit_id=f"audit:{receipt_hash[:24]}",
            artifact_ids=(f"artifact:{receipt_hash[:24]}",),
            occurred_at=occurred_at,
        )


def register_migration_adapter():
    return CareerTemplateMigrationAdapter
