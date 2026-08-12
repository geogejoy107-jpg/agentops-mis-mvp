"""SQLite persistence, transactional outbox and reversible domain migration."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator, Sequence

from .errors import CareerError, ErrorCode
from .models import (
    CareerAction,
    CareerProfile,
    CareerReceipt,
    EnergyAllocation,
    StateSnapshot,
    canonical_json,
    content_hash,
)

SCHEMA_VERSION = 1
MIGRATION_ID = "career_sim.migration.initial_v1"
MIGRATION_PATH = Path(__file__).with_name("migrations") / "0001_initial.sql"
_EVIDENCE_REF_RE = re.compile(
    r"^(?:run|artifact|evaluation|evidence):[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
)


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
                "career_outbox",
                "career_memory_candidates",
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
                    core_task_id,core_plan_id,core_run_id
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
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
        model_cost_usd: float,
        model_budget_usd: float,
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
            new_cost = float(episode["model_cost_usd"]) + max(0.0, float(model_cost_usd))
            if new_cost > float(model_budget_usd) + 1e-9:
                raise CareerError(ErrorCode.COST_BUDGET_EXCEEDED, "episode model budget exceeded")
            conn.execute(
                """INSERT INTO career_steps(
                    episode_id,month,idempotency_key,action_hash,previous_state_hash,state_hash,
                    action_json,snapshot_json,receipt_json,model_cost_usd
                ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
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
                ),
            )
            status = "terminated" if snapshot.state.get("terminated") else "running"
            updated = conn.execute(
                """UPDATE career_episodes SET latest_snapshot_json=?,latest_state_hash=?,
                    latest_month=?,status=?,model_cost_usd=?,row_version=row_version+1
                   WHERE episode_id=? AND latest_state_hash=?""",
                (
                    snapshot_json,
                    snapshot.state_hash,
                    snapshot.month,
                    status,
                    new_cost,
                    receipt.episode_id,
                    receipt.previous_state_hash,
                ),
            ).rowcount
            if updated != 1:
                raise CareerError(ErrorCode.STATE_CONFLICT, "optimistic update failed")
            event_payload = {
                "schema_version": "career-event-payload/v1",
                "episode_id": receipt.episode_id,
                "month": receipt.month,
                "receipt_id": receipt.receipt_id,
                "state_hash": receipt.state_hash,
            }
            outbox_id = f"out_{content_hash([receipt.episode_id, receipt.month, receipt.receipt_id])[:24]}"
            conn.execute(
                """INSERT INTO career_outbox VALUES(?,?,?,?,?,?,?,?,0)""",
                (
                    outbox_id,
                    receipt.episode_id,
                    receipt.month,
                    "career_sim.month.completed",
                    f"career_sim:{receipt.episode_id}:{receipt.month}",
                    content_hash(event_payload),
                    receipt.core_run_id,
                    "pending",
                ),
            )
        return receipt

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

    def pending_outbox(self, *, limit: int = 100) -> tuple[dict[str, Any], ...]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM career_outbox WHERE delivery_status='pending' ORDER BY episode_id,month LIMIT ?",
                (max(1, min(int(limit), 1000)),),
            ).fetchall()
            return tuple(dict(row) for row in rows)
        finally:
            conn.close()

    def mark_outbox(self, outbox_id: str, *, status: str) -> None:
        if status not in {"delivered", "dead_letter"}:
            raise ValueError("invalid outbox status")
        with self.transaction(immediate=True) as conn:
            updated = conn.execute(
                "UPDATE career_outbox SET delivery_status=?,attempts=attempts+1 WHERE outbox_id=?",
                (status, outbox_id),
            ).rowcount
            if updated != 1:
                raise CareerError(ErrorCode.EPISODE_NOT_FOUND, "outbox entry not found")

    def propose_memory(
        self,
        *,
        episode_id: str,
        workspace_id: str,
        month: int,
        summary: str,
        source_refs: Sequence[str],
    ) -> str:
        self.episode(episode_id, workspace_id=workspace_id)
        if not summary.strip() or not source_refs:
            raise ValueError("candidate summary and source refs are required")
        if any(not isinstance(ref, str) or not _EVIDENCE_REF_RE.fullmatch(ref) for ref in source_refs):
            raise ValueError("memory source refs must bind MIS Core evidence")
        candidate_id = f"cmc_{content_hash([episode_id, month, summary, sorted(source_refs)])[:24]}"
        with self.transaction(immediate=True) as conn:
            conn.execute(
                """INSERT OR IGNORE INTO career_memory_candidates
                   VALUES(?,?,?,?,?,'candidate',NULL)""",
                (candidate_id, episode_id, month, summary.strip(), canonical_json(sorted(source_refs))),
            )
        return candidate_id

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
