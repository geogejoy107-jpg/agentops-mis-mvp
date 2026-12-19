"""SQLite persistence for Career domain state and reversible migration."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import uuid
from weakref import WeakKeyDictionary
from datetime import datetime, timezone
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from template_runtime.protocols import (
    InstallationIdentity,
    LifecycleCommand,
    LifecycleReceipt,
    OutboxRecord,
    TransactionalOutboxPort,
)

from .errors import CareerError, ErrorCode, IntegrationUnavailable
from .models import (
    CareerAction,
    CareerProfile,
    CareerReceipt,
    EnergyAllocation,
    StateSnapshot,
    canonical_json,
)
from .ports import CoreReceiptVerifierPort
from .trust import (
    LIFECYCLE_AUTHORIZATION_PURPOSE, LIFECYCLE_RECEIPT_PURPOSE,
    build_production_core_receipt_verifier, verify_core_envelope,
)

SCHEMA_VERSION = 1
MIGRATION_ID = "career_sim.migration_initial_v1"
MIGRATION_PATH = Path(__file__).with_name("migrations") / "0001_initial.sql"

_PRODUCTION_MIGRATION_TRUST = object()
_MIGRATION_TRUST: WeakKeyDictionary["CareerTemplateMigrationAdapter", object] = WeakKeyDictionary()


def _migration_trust(adapter: "CareerTemplateMigrationAdapter") -> CoreReceiptVerifierPort:
    trust = _MIGRATION_TRUST.get(adapter)
    if trust is _PRODUCTION_MIGRATION_TRUST:
        return build_production_core_receipt_verifier()
    if trust is None:
        raise IntegrationUnavailable("Career migration trust is unavailable")
    return trust  # type: ignore[return-value]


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
            if readback["ok"]:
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
            # The reviewed 1.0.0 candidate used sqlite user_version=1 before
            # the corrective outbox/fence tables were added. The candidate was
            # never canonical, so rerun its idempotent initial migration under
            # a verified backup instead of silently accepting the incomplete
            # schema or requiring process-local repair state.
        backup = (
            self.backup(
                self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.pre-v1.bak")
            )
            if preview["backup_required"] else None
        )
        try:
            with self.transaction(immediate=True) as conn:
                existing_tables = {
                    row[0] for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                compatibility_sql: list[str] = []
                if "career_steps" in existing_tables:
                    step_columns = {
                        row[1] for row in conn.execute("PRAGMA table_info(career_steps)")
                    }
                    if "event_json" not in step_columns:
                        compatibility_sql.append(
                            "ALTER TABLE career_steps ADD COLUMN event_json TEXT NOT NULL DEFAULT '{}';"
                        )
                    if "delivery_status" not in step_columns:
                        compatibility_sql.append(
                            "ALTER TABLE career_steps ADD COLUMN delivery_status TEXT NOT NULL DEFAULT 'pending';"
                        )
                    if "core_outbox_json" not in step_columns:
                        compatibility_sql.append(
                            "ALTER TABLE career_steps ADD COLUMN core_outbox_json TEXT;"
                        )
                migration_sql = MIGRATION_PATH.read_text(encoding="utf-8")
                prefix = "BEGIN IMMEDIATE;"
                if migration_sql.count(prefix) != 1:
                    raise CareerError(
                        ErrorCode.MIGRATION_FAILED,
                        "migration must own an explicit immediate transaction",
                    )
                # sqlite3.executescript commits a transaction that precedes the
                # script. Inject compatibility DDL after the script's own BEGIN
                # so every ALTER, schema statement, receipt and version change
                # shares one rollback boundary.
                atomic_sql = migration_sql.replace(
                    prefix,
                    prefix + "\n" + "\n".join(compatibility_sql),
                    1,
                )
                conn.executescript(atomic_sql)
                migration_hash = hashlib.sha256(migration_sql.encode("utf-8")).hexdigest()
                conn.execute(
                    "INSERT OR REPLACE INTO career_schema_receipts VALUES(?,?,?,1)",
                    (MIGRATION_ID, SCHEMA_VERSION, migration_hash),
                )
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except Exception as exc:
            if backup is not None:
                self.restore_backup(
                    backup_path=backup.backup_path,
                    target_path=self.path,
                    expected_sha256=backup.sha256,
                    expected_user_version=int(preview["from_version"]),
                    require_current_schema=False,
                )
            if isinstance(exc, CareerError):
                raise
            raise CareerError(ErrorCode.MIGRATION_FAILED, "migration SQL execution failed") from exc
        readback = self.verify()
        if not readback["ok"]:
            if backup is not None:
                self.restore_backup(
                    backup_path=backup.backup_path,
                    target_path=self.path,
                    expected_sha256=backup.sha256,
                    expected_user_version=int(preview["from_version"]),
                    require_current_schema=False,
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
                "career_official_operations",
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

    def list_episodes(self, *, workspace_id: str) -> tuple[dict[str, Any], ...]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """SELECT episode_id,workspace_id,profile_id,profile_version,status,
                   latest_month,latest_state_hash,simulator_version,
                   simulator_acceptance_kind,model_cost_usd,model_calls,
                   core_project_id,core_task_id,core_plan_id,core_run_id
                   FROM career_episodes WHERE workspace_id=? ORDER BY episode_id""",
                (workspace_id,),
            ).fetchall()
        finally:
            conn.close()
        return tuple(dict(row) for row in rows)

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
        event: Mapping[str, Any],
        outbox_port: TransactionalOutboxPort,
    ) -> tuple[CareerReceipt, OutboxRecord]:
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
        event_json = canonical_json(event)
        persisted_receipt = receipt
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
                persisted_receipt = CareerReceipt.from_dict(json.loads(existing["receipt_json"]))
            else:
                if (
                    episode["workspace_id"] != receipt.workspace_id
                    or receipt.episode_id != snapshot.episode_id
                    or receipt.month != snapshot.month
                    or receipt.month != int(episode["latest_month"]) + 1
                    or receipt.action_hash != action.action_hash(
                        episode_id=receipt.episode_id, month=receipt.month
                    )
                    or receipt.state_hash != snapshot.state_hash
                    or receipt.simulator_version != snapshot.simulator_version
                    or receipt.simulator_version != episode["simulator_version"]
                    or f"run:{receipt.core_run_id}" != episode["core_run_id"]
                ):
                    raise CareerError(ErrorCode.STATE_CONFLICT, "step receipt/snapshot/episode binding failed")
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
                        action_json,snapshot_json,receipt_json,model_cost_usd,model_calls,
                        runtime_receipt_id,event_json,delivery_status
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'pending')""",
                    (
                        receipt.episode_id, receipt.month, receipt.idempotency_key,
                        receipt.action_hash, receipt.previous_state_hash, receipt.state_hash,
                        action_json, snapshot_json, receipt_json, model_cost_usd, model_calls,
                        runtime_receipt["receipt_id"], event_json,
                    ),
                )
                status = "terminated" if snapshot.state.get("terminated") else "running"
                updated = conn.execute(
                    """UPDATE career_episodes SET latest_snapshot_json=?,latest_state_hash=?,
                        latest_month=?,status=?,model_cost_usd=?,model_calls=model_calls+?,row_version=row_version+1
                       WHERE episode_id=? AND latest_state_hash=?""",
                    (
                        snapshot_json, snapshot.state_hash, snapshot.month, status, new_cost,
                        model_calls, receipt.episode_id, receipt.previous_state_hash,
                    ),
                ).rowcount
                if updated != 1:
                    raise CareerError(ErrorCode.STATE_CONFLICT, "optimistic update failed")
        outbox_record = self.ensure_step_event(
            episode_id=receipt.episode_id, workspace_id=receipt.workspace_id,
            idempotency_key=receipt.idempotency_key, outbox_port=outbox_port,
        )
        return persisted_receipt, outbox_record

    def ensure_step_event(
        self, *, episode_id: str, workspace_id: str, idempotency_key: str,
        outbox_port: TransactionalOutboxPort,
    ) -> OutboxRecord:
        """Idempotently reconcile a committed domain step to the Core outbox.

        The two databases cannot share a SQLite transaction. The domain commit
        therefore durably stores the exact event intent first; retries and
        restart reconciliation submit the same Core idempotency key and bind the
        returned authority record. This is a reliable dual-write protocol, not
        a claim of cross-database atomicity and not a domain outbox authority.
        """
        row = self.step_by_idempotency(
            episode_id, workspace_id=workspace_id, idempotency_key=idempotency_key,
        )
        if row is None:
            raise CareerError(ErrorCode.STATE_CONFLICT, "step event intent is missing")
        event = json.loads(row["event_json"])
        if row.get("delivery_status") == "bound" and row.get("core_outbox_json"):
            record = OutboxRecord(**json.loads(row["core_outbox_json"]))
        else:
            record = outbox_port.append_in_transaction(event)
        receipt = CareerReceipt.from_dict(row["receipt"])
        if (
                not isinstance(record, OutboxRecord)
                or record.workspace_id != receipt.workspace_id
                or record.template_id != "career_sim"
                or record.event_id != event["event_id"]
                or record.event_type != event["event_type"]
                or record.schema_version != event["schema_version"]
                or record.idempotency_key != event["idempotency_key"]
                or record.correlation_id != event["correlation_id"]
                or record.sequence != receipt.month
                or record.payload_hash != hashlib.sha256(
                    canonical_json(event["payload"]).encode()
                ).hexdigest()
            ):
                raise CareerError(ErrorCode.STATE_CONFLICT, "shared outbox receipt binding failed")
        with self.transaction(immediate=True) as conn:
            existing = conn.execute(
                "SELECT core_event_id FROM career_steps WHERE episode_id=? AND idempotency_key=?",
                (episode_id, idempotency_key),
            ).fetchone()
            if existing is None or (
                existing["core_event_id"] is not None
                and existing["core_event_id"] != record.event_id
            ):
                raise CareerError(ErrorCode.STATE_CONFLICT, "Core event readback conflicts")
            if (
                conn.execute(
                    """UPDATE career_steps SET core_event_id=?,core_outbox_json=?,delivery_status='bound'
                       WHERE episode_id=? AND idempotency_key=?""",
                    (
                        record.event_id, canonical_json(asdict(record)),
                        episode_id, idempotency_key,
                    ),
                ).rowcount != 1
            ):
                raise CareerError(ErrorCode.STATE_CONFLICT, "Core event binding update failed")
        return record

    def reserve_official_operation(
        self,
        *,
        episode_id: str,
        workspace_id: str,
        month: int,
        idempotency_key: str,
        action_hash: str,
        request_hash: str,
    ) -> tuple[dict[str, Any], bool]:
        self.episode(episode_id, workspace_id=workspace_id)
        now = datetime.now(timezone.utc).isoformat()
        with self.transaction(immediate=True) as conn:
            row = conn.execute(
                """SELECT * FROM career_official_operations
                   WHERE episode_id=? AND idempotency_key=?""",
                (episode_id, idempotency_key),
            ).fetchone()
            if row is not None:
                if (
                    row["month"] != int(month)
                    or row["action_hash"] != action_hash
                    or row["request_hash"] != request_hash
                ):
                    raise CareerError(
                        ErrorCode.DUPLICATE_CONFLICT,
                        "official operation idempotency/request binding conflicts",
                    )
                return dict(row), False
            try:
                conn.execute(
                    """INSERT INTO career_official_operations(
                        episode_id,month,idempotency_key,action_hash,request_hash,status,
                        attempts,created_at,updated_at
                    ) VALUES(?,?,?,?,?,'launching',1,?,?)""",
                    (
                        episode_id, int(month), idempotency_key, action_hash,
                        request_hash, now, now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise CareerError(
                    ErrorCode.DUPLICATE_CONFLICT,
                    "official month already has a durable launch fence",
                ) from exc
            row = conn.execute(
                """SELECT * FROM career_official_operations
                   WHERE episode_id=? AND idempotency_key=?""",
                (episode_id, idempotency_key),
            ).fetchone()
            return dict(row), True

    def update_official_operation(
        self,
        *,
        episode_id: str,
        idempotency_key: str,
        status: str,
        receipt_id: str | None = None,
        error_code: str | None = None,
    ) -> None:
        if status not in {"uncertain", "completed", "failed"}:
            raise ValueError("invalid official operation status")
        with self.transaction(immediate=True) as conn:
            updated = conn.execute(
                """UPDATE career_official_operations SET status=?,receipt_id=?,
                   last_error_code=?,updated_at=?
                   WHERE episode_id=? AND idempotency_key=?""",
                (
                    status, receipt_id, error_code,
                    datetime.now(timezone.utc).isoformat(), episode_id, idempotency_key,
                ),
            ).rowcount
            if updated != 1:
                raise CareerError(ErrorCode.STATE_CONFLICT, "official operation fence is missing")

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

    def pending_step_events(self, *, workspace_id: str) -> tuple[dict[str, Any], ...]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """SELECT s.episode_id,s.idempotency_key,s.event_json
                   FROM career_steps s JOIN career_episodes e ON e.episode_id=s.episode_id
                   WHERE e.workspace_id=? AND s.delivery_status='pending'
                   ORDER BY s.episode_id,s.month""",
                (workspace_id,),
            ).fetchall()
        finally:
            conn.close()
        return tuple(dict(row) for row in rows)

    def reconcile_pending_events(
        self, *, workspace_id: str, outbox_port: TransactionalOutboxPort,
    ) -> tuple[OutboxRecord, ...]:
        return tuple(
            self.ensure_step_event(
                episode_id=str(item["episode_id"]), workspace_id=workspace_id,
                idempotency_key=str(item["idempotency_key"]),
                outbox_port=outbox_port,
            )
            for item in self.pending_step_events(workspace_id=workspace_id)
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
        require_current_schema: bool = True,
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
        if require_current_schema and expected_user_version == SCHEMA_VERSION and not restored.verify()["ok"]:
            raise CareerError(ErrorCode.BACKUP_INVALID, "restored database failed readback")
        return restored


def create_store(database_path: str) -> CareerStore:
    return CareerStore(database_path)


def register_domain_repository():
    return CareerStore


class CareerTemplateMigrationAdapter:
    """Complete frozen TemplateMigrationPort adapter with fail-closed readback."""

    def __init__(
        self,
        database_path: str,
        *,
        receipt_issuer: Callable[..., Mapping[str, Any]],
        lifecycle_authorizer: Callable[..., Mapping[str, Any]],
        core_receipt_verifier: CoreReceiptVerifierPort,
        command_context: LifecycleCommand | None = None,
    ):
        self.store = CareerStore(database_path)
        self.receipt_issuer = receipt_issuer
        self.lifecycle_authorizer = lifecycle_authorizer
        _MIGRATION_TRUST[self] = core_receipt_verifier
        self.command_context = command_context
        self.database_identity_hash = hashlib.sha256(
            canonical_json({
                "template_id": "career_sim",
                "database_path": str(self.store.path),
            }).encode()
        ).hexdigest()
        self.ledger_path = self.store.path.with_suffix(self.store.path.suffix + ".lifecycle.sqlite3")
        self._init_ledger()

    def _ledger(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.ledger_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_ledger(self) -> None:
        conn = self._ledger()
        try:
            existing = {
                row[1]
                for row in conn.execute("PRAGMA table_info(migration_backups)").fetchall()
            }
            required = {
                "backup_receipt_id", "receipt_json", "workspace_id", "template_id",
                "database_identity_hash", "actor_id", "approval_id", "action_hash",
                "command_json",
            }
            if existing and existing != required:
                # Earlier candidate backups lacked authority bindings and are
                # intentionally invalidated rather than silently promoted.
                conn.execute("DROP TABLE migration_backups")
            conn.executescript(
                """CREATE TABLE IF NOT EXISTS migration_backups(
                       backup_receipt_id TEXT PRIMARY KEY,
                       receipt_json TEXT NOT NULL,
                       workspace_id TEXT NOT NULL,
                       template_id TEXT NOT NULL,
                       database_identity_hash TEXT NOT NULL,
                       actor_id TEXT NOT NULL,
                       approval_id TEXT NOT NULL,
                       action_hash TEXT NOT NULL,
                       command_json TEXT NOT NULL);
                   CREATE TABLE IF NOT EXISTS migration_transactions(
                       transaction_id TEXT PRIMARY KEY, action_hash TEXT NOT NULL,
                       command_json TEXT NOT NULL, migration_json TEXT NOT NULL,
                       readback_hash TEXT NOT NULL);"""
            )
            conn.commit()
        finally:
            conn.close()

    def dry_run(self, identity: InstallationIdentity, target_version: str) -> Mapping[str, Any]:
        if identity.template_id != "career_sim" or target_version != "1.0.0":
            raise CareerError(ErrorCode.MIGRATION_FAILED, "migration identity/version mismatch")
        return {**self.store.migration_preview(), "workspace_id": identity.workspace_id, "target_version": target_version}

    def _authorize_lifecycle(
        self,
        command: LifecycleCommand,
        *,
        operation: str,
        backup_receipt_id: str | None = None,
    ) -> Mapping[str, Any]:
        if (
            command.template_id != "career_sim"
            or not command.actor_id
            or not command.approval_id
            or re.fullmatch(r"[0-9a-f]{64}", command.action_hash) is None
        ):
            raise CareerError(ErrorCode.PERMISSION_DENIED, "lifecycle command binding is incomplete")
        envelope = self.lifecycle_authorizer(
            command=command,
            operation=operation,
            backup_receipt_id=backup_receipt_id,
            database_identity_hash=self.database_identity_hash,
        )
        expected = {
            "workspace_id": command.workspace_id,
            "template_id": command.template_id,
            "actor_id": command.actor_id,
            "approval_id": command.approval_id,
            "action_hash": command.action_hash,
            "operation": operation,
            "database_identity_hash": self.database_identity_hash,
            "backup_receipt_id": backup_receipt_id,
            "command_hash": hashlib.sha256(
                canonical_json(asdict(command)).encode()
            ).hexdigest(),
        }
        payload = envelope.get("payload") if isinstance(envelope, Mapping) else None
        receipt_id = str(payload.get("receipt_id") or "") if isinstance(payload, Mapping) else ""
        if not receipt_id:
            raise CareerError(ErrorCode.PERMISSION_DENIED, "Core lifecycle authorization readback failed")
        bindings = {
            **expected,
            "decision": "allow",
            "approval_status": "approved",
            "receipt_status": "final",
            "issuer_type": "mis_core",
            "receipt_id": receipt_id,
            "readback_ok": True,
        }
        try:
            return verify_core_envelope(
                _migration_trust(self), envelope,
                purpose=LIFECYCLE_AUTHORIZATION_PURPOSE,
                expected_bindings=bindings,
            )
        except ValueError as exc:
            raise CareerError(ErrorCode.PERMISSION_DENIED, "Core lifecycle authorization readback failed") from exc

    def _context_command(
        self, identity: InstallationIdentity, *, operation: str,
    ) -> LifecycleCommand:
        command = self.command_context
        if command is None:
            raise CareerError(
                ErrorCode.PERMISSION_DENIED,
                "frozen migration call requires a Core-bound lifecycle command context",
            )
        if (
            command.workspace_id != identity.workspace_id
            or command.template_id != identity.template_id
            or command.operation != operation
        ):
            raise CareerError(
                ErrorCode.WORKSPACE_MISMATCH,
                "migration identity/operation differs from lifecycle command context",
            )
        return command

    def backup(
        self,
        identity: InstallationIdentity,
        *,
        command: LifecycleCommand | None = None,
    ) -> Mapping[str, Any]:
        if command is None:
            command = self._context_command(identity, operation="backup")
        if identity.template_id != "career_sim":
            raise CareerError(ErrorCode.MIGRATION_FAILED, "migration identity mismatch")
        if command.workspace_id != identity.workspace_id or command.template_id != identity.template_id:
            raise CareerError(ErrorCode.WORKSPACE_MISMATCH, "backup command/identity binding mismatch")
        self._authorize_lifecycle(command, operation="backup")
        backup_id = f"backup:{uuid.uuid4().hex}"
        path = self.store.path.with_name(f".{self.store.path.name}.{uuid.uuid4().hex}.bak")
        receipt = self.store.backup(path)
        conn = self._ledger()
        try:
            conn.execute(
                "INSERT INTO migration_backups VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    backup_id, canonical_json(asdict(receipt)), identity.workspace_id,
                    identity.template_id, self.database_identity_hash, command.actor_id,
                    command.approval_id, command.action_hash,
                    canonical_json(asdict(command)),
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return {
            "backup_receipt_id": backup_id,
            "workspace_id": identity.workspace_id,
            "template_id": identity.template_id,
            "database_identity_hash": self.database_identity_hash,
            "actor_id": command.actor_id,
            "approval_id": command.approval_id,
            "action_hash": command.action_hash,
            **asdict(receipt),
        }

    def apply_once(self, command: LifecycleCommand, migration_ids: Sequence[str]) -> Mapping[str, Any]:
        if (
            command.template_id != "career_sim"
            or command.operation not in {"install", "upgrade"}
            or tuple(migration_ids) != (MIGRATION_ID,)
        ):
            raise CareerError(ErrorCode.MIGRATION_FAILED, "unrecognized migration command")
        self._authorize_lifecycle(command, operation="apply")
        command_json = canonical_json(asdict(command))
        transaction_id = "career-migration:" + hashlib.sha256(canonical_json({
            "database_identity_hash": self.database_identity_hash,
            "workspace_id": command.workspace_id,
            "template_id": command.template_id,
            "idempotency_key": command.idempotency_key,
        }).encode()).hexdigest()
        conn = self._ledger()
        try:
            prior = conn.execute(
                "SELECT command_json FROM migration_transactions ORDER BY rowid LIMIT 1"
            ).fetchone()
            if prior is not None:
                prior_command = LifecycleCommand(**json.loads(prior["command_json"]))
                if (
                    prior_command.workspace_id != command.workspace_id
                    or prior_command.template_id != command.template_id
                ):
                    raise CareerError(
                        ErrorCode.WORKSPACE_MISMATCH,
                        "database lifecycle ledger belongs to another installation identity",
                    )
            existing = conn.execute(
                "SELECT * FROM migration_transactions WHERE transaction_id=?",
                (transaction_id,),
            ).fetchone()
        finally:
            conn.close()
        if existing is not None:
            if (
                existing["action_hash"] != command.action_hash
                or existing["command_json"] != command_json
            ):
                raise CareerError(ErrorCode.MIGRATION_FAILED, "migration idempotency conflict")
            prior_context = self.command_context
            self.command_context = command
            try:
                replay_readback = self.readback(
                    InstallationIdentity(command.workspace_id, command.template_id),
                    migration_ids,
                )
            finally:
                self.command_context = prior_context
            if (
                replay_readback.get("readback_ok") is not True
                or replay_readback.get("readback_hash") != existing["readback_hash"]
            ):
                raise CareerError(
                    ErrorCode.MIGRATION_FAILED,
                    "migration replay terminal readback differs from persisted transaction",
                )
            return {
                "transaction_id": transaction_id,
                **json.loads(existing["migration_json"]),
            }
        migrated = self.store.migrate()
        prior_context = self.command_context
        self.command_context = command
        try:
            readback = self.readback(
                InstallationIdentity(command.workspace_id, command.template_id), migration_ids
            )
        finally:
            self.command_context = prior_context
        if readback.get("readback_ok") is not True:
            raise CareerError(ErrorCode.MIGRATION_FAILED, "migration readback failed")
        conn = self._ledger()
        try:
            conn.execute(
                "INSERT INTO migration_transactions VALUES(?,?,?,?,?)",
                (
                    transaction_id, command.action_hash, command_json,
                    canonical_json(asdict(migrated)), str(readback["readback_hash"]),
                ),
            )
            conn.commit()
        finally:
            conn.close()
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
        command: LifecycleCommand | None = (
            self.command_context
            if self.command_context is not None
            and self.command_context.workspace_id == identity.workspace_id
            and self.command_context.template_id == identity.template_id
            else None
        )
        ledger = self._ledger()
        try:
            for item in ledger.execute(
                "SELECT command_json FROM migration_transactions ORDER BY rowid DESC"
            ).fetchall():
                candidate = LifecycleCommand(**json.loads(item["command_json"]))
                if (
                    candidate.workspace_id == identity.workspace_id
                    and candidate.template_id == identity.template_id
                ):
                    command = candidate
                    break
        finally:
            ledger.close()
        authorized = False
        if command is not None:
            self._authorize_lifecycle(command, operation="readback")
            authorized = True
        ok = (
            identity.template_id == "career_sim"
            and tuple(migration_ids) == (MIGRATION_ID,)
            and verified["ok"]
            and row is not None
            and row["migration_hash"] == migration_hash
            and authorized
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
        conn = self._ledger()
        try:
            row = conn.execute(
                "SELECT * FROM migration_backups WHERE backup_receipt_id=?",
                (backup_receipt_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None or command.template_id != "career_sim":
            raise CareerError(ErrorCode.BACKUP_INVALID, "unknown migration backup receipt")
        if (
            row["workspace_id"] != command.workspace_id
            or row["template_id"] != command.template_id
            or row["database_identity_hash"] != self.database_identity_hash
            or row["actor_id"] != command.actor_id
            or row["approval_id"] != command.approval_id
            or row["action_hash"] != command.action_hash
        ):
            raise CareerError(ErrorCode.BACKUP_INVALID, "backup scope/command binding mismatch")
        self._authorize_lifecycle(
            command, operation=operation, backup_receipt_id=backup_receipt_id
        )
        backup = BackupReceipt(**json.loads(row["receipt_json"]))
        self.store = CareerStore.restore_backup(
            backup_path=backup.backup_path,
            target_path=self.store.path,
            expected_sha256=backup.sha256,
            expected_user_version=backup.sqlite_user_version,
        )
        verified = self.store.verify() if backup.sqlite_user_version == SCHEMA_VERSION else {"ok": True}
        if not verified["ok"]:
            raise CareerError(ErrorCode.MIGRATION_FAILED, f"{operation} readback failed")
        terminal = self._authorize_lifecycle(
            command, operation=f"{operation}_readback",
            backup_receipt_id=backup_receipt_id,
        )
        return {
            "operation": operation, "backup_receipt_id": backup_receipt_id,
            "readback_ok": True, "core_receipt_id": terminal.get("receipt_id"),
            "core_verification_receipt_hash": terminal.get(
                "verification", {}
            ).get("verification_receipt_hash"),
        }

    def receipt(self, transaction_id: str, readback_hash: str) -> LifecycleReceipt:
        conn = self._ledger()
        try:
            item = conn.execute(
                "SELECT * FROM migration_transactions WHERE transaction_id=?",
                (transaction_id,),
            ).fetchone()
        finally:
            conn.close()
        if item is None or item["readback_hash"] != readback_hash:
            raise CareerError(ErrorCode.MIGRATION_FAILED, "transaction/readback receipt binding failed")
        command = LifecycleCommand(**json.loads(item["command_json"]))
        envelope = self.receipt_issuer(
            transaction_id=transaction_id,
            readback_hash=readback_hash,
            command=command,
        )
        payload = envelope.get("payload") if isinstance(envelope, Mapping) else None
        if not isinstance(payload, Mapping):
            raise CareerError(ErrorCode.MIGRATION_FAILED, "Core lifecycle issuer returned unsigned receipt")
        expected = {
            "transaction_id": transaction_id, "readback_hash": readback_hash,
            "action_hash": command.action_hash, "workspace_id": command.workspace_id,
            "template_id": command.template_id, "approval_id": command.approval_id,
            "idempotency_key": command.idempotency_key, "operation": command.operation,
        }
        try:
            verified = verify_core_envelope(
                _migration_trust(self), envelope,
                purpose=LIFECYCLE_RECEIPT_PURPOSE, expected_bindings=expected,
            )
            receipt = LifecycleReceipt(**{field: verified[field] for field in LifecycleReceipt.__dataclass_fields__})
        except (KeyError, TypeError, ValueError) as exc:
            raise CareerError(ErrorCode.MIGRATION_FAILED, "Core lifecycle receipt verification failed") from exc
        if (
            receipt.transaction_id != transaction_id
            or receipt.readback_hash != readback_hash
            or receipt.action_hash != command.action_hash
            or receipt.workspace_id != command.workspace_id
            or receipt.template_id != command.template_id
            or receipt.approval_id != command.approval_id
            or re.fullmatch(r"[0-9a-f]{64}", receipt.receipt_hash) is None
            or not receipt.run_id.startswith("core_run:")
            or not receipt.audit_id.startswith("core_audit:")
            or not receipt.artifact_ids
            or any(not item.startswith("core_artifact:") for item in receipt.artifact_ids)
        ):
            raise CareerError(ErrorCode.MIGRATION_FAILED, "Core lifecycle receipt readback mismatch")
        return receipt


def register_migration_adapter():
    def production_migration_adapter(database_path: str, **dependencies: Any) -> CareerTemplateMigrationAdapter:
        adapter = CareerTemplateMigrationAdapter(
            database_path, core_receipt_verifier=build_production_core_receipt_verifier(),
            **dependencies,
        )
        _MIGRATION_TRUST[adapter] = _PRODUCTION_MIGRATION_TRUST
        return adapter
    return production_migration_adapter
