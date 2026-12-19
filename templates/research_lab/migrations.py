"""Research v0-to-v1 migration through the shared migration transaction."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime
import json
import math
import re
from typing import Any, Protocol, runtime_checkable

from template_runtime.protocols import InstallationIdentity, LifecycleCommand, LifecycleReceipt, TemplateMigrationPort

from .contracts import ResearchError, canonical_hash, require_id, require_sha256
from .migration_journal import MigrationRestartJournal
from .trust import CoreReceiptVerifier, require_core_receipt


LEGACY_SCHEMA = "research_lab_mis_evidence_v1"
TARGET_SCHEMA = "research-lab-domain/v1"

_LEGACY_KIND_MAP = {
    "experiment": "experiment",
    "trial": "trial",
    "attempt": "job_attempt",
    "metric": "metric_snapshot",
    "artifact": "research_artifact",
}
_RFC3339_UTC = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z"
)


def _require_utc_timestamp(value: Any, field: str) -> str:
    timestamp = str(value or "")
    if _RFC3339_UTC.fullmatch(timestamp) is None:
        raise ResearchError(
            "research.migration_invalid_timestamp",
            f"{field} must be an immutable UTC RFC3339 timestamp",
        )
    try:
        datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ResearchError(
            "research.migration_invalid_timestamp",
            f"{field} must be an immutable UTC RFC3339 timestamp",
        ) from exc
    return timestamp


def _optional_timestamp(value: Mapping[str, Any], field: str, fallback: str) -> str:
    observed = value.get(field)
    return fallback if observed is None or observed == "" else _require_utc_timestamp(observed, field)


def _require_legacy_id(value: Mapping[str, Any], field: str) -> str:
    observed = value.get(field)
    if not isinstance(observed, str):
        raise ResearchError(
            "research.migration_invalid_relationship",
            f"legacy {field} is missing or invalid",
        )
    try:
        return require_id(observed, field)
    except ResearchError as exc:
        raise ResearchError(
            "research.migration_invalid_relationship",
            f"legacy {field} is missing or invalid",
        ) from exc


def _legacy_parameters(value: Mapping[str, Any]) -> Mapping[str, Any]:
    direct = value.get("parameters")
    if direct is not None:
        if not isinstance(direct, Mapping):
            raise ResearchError(
                "research.migration_invalid_value",
                "legacy trial parameters must be an object",
            )
        return deepcopy(dict(direct))
    encoded = value.get("params_json")
    if encoded is None or encoded == "":
        return {}
    if not isinstance(encoded, str):
        raise ResearchError(
            "research.migration_invalid_value",
            "legacy trial params_json must be a JSON object",
        )
    try:
        decoded = json.loads(encoded)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ResearchError(
            "research.migration_invalid_value",
            "legacy trial params_json is invalid JSON",
        ) from exc
    if not isinstance(decoded, Mapping):
        raise ResearchError(
            "research.migration_invalid_value",
            "legacy trial params_json must decode to an object",
        )
    return deepcopy(dict(decoded))


def _common_value(
    *,
    source_kind: str,
    source_id: str,
    source_value: Mapping[str, Any],
    source_hash: str,
    workspace_id: str,
    project_id: str,
    task_id: str,
    run_id: str,
    migrated_at: str,
) -> dict[str, Any]:
    provenance = {
        "source_schema": LEGACY_SCHEMA,
        "source_kind": source_kind,
        "source_id": source_id,
        "source_hash": source_hash,
        "source_value": deepcopy(dict(source_value)),
        "migration_checksum": migration_checksum(),
        "migrated_at": migrated_at,
    }
    return {
        "workspace_id": workspace_id,
        "project_id": project_id,
        "task_id": task_id,
        "run_id": run_id,
        "schema_version": TARGET_SCHEMA,
        "legacy_read_only": True,
        "migrated_at": migrated_at,
        "idempotency_key": f"research_lab:migration:{source_hash}",
        "migration_provenance": provenance,
    }


def migration_checksum() -> str:
    return canonical_hash({"from": LEGACY_SCHEMA, "to": TARGET_SCHEMA, "mapping": "experiment_trial_attempt_metric_artifact"})


def dry_run_legacy(records: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    errors: list[Mapping[str, Any]] = []
    counts: dict[str, int] = {}
    seen: set[tuple[str, str]] = set()
    for index, record in enumerate(records):
        kind = str(record.get("kind") or "")
        record_id = str(record.get("id") or "")
        if kind not in {"experiment", "trial", "attempt", "metric", "artifact"}:
            errors.append({"index": index, "code": "unsupported_kind", "kind": kind})
        if not record_id:
            errors.append({"index": index, "code": "missing_id"})
        identity = (kind, record_id)
        if identity in seen:
            errors.append({"index": index, "code": "duplicate_identity", "identity": list(identity)})
        seen.add(identity)
        counts[kind] = counts.get(kind, 0) + 1
    result = {"from_schema": LEGACY_SCHEMA, "to_schema": TARGET_SCHEMA, "record_count": len(records), "counts": counts, "valid": not errors, "errors": errors, "migration_checksum": migration_checksum(), "data_loss": False}
    return {**result, "dry_run_hash": canonical_hash(result)}


def transform_legacy(
    record: Mapping[str, Any],
    *,
    workspace_id: str,
    project_id: str,
    task_id: str,
    run_id: str,
    migrated_at: str,
) -> Mapping[str, Any]:
    """Map one immutable v0 row into a readable, non-runnable v1 record.

    ``migrated_at`` is supplied by Core migration authority.  Deliberately not
    reading the process clock here keeps restarts and exact replays byte-for-byte
    deterministic.
    """

    if not isinstance(record, Mapping):
        raise ResearchError(
            "research.migration_invalid_record", "legacy record must be an object"
        )
    kind = str(record.get("kind") or "")
    if kind not in _LEGACY_KIND_MAP:
        raise ResearchError(
            "research.migration_invalid_record", "legacy record cannot be mapped"
        )
    raw_record_id = record.get("id")
    if not isinstance(raw_record_id, str):
        raise ResearchError(
            "research.migration_invalid_record", "legacy record id must be a string"
        )
    record_id = require_id(raw_record_id, "legacy record id")
    for field, value in (
        ("workspace_id", workspace_id),
        ("project_id", project_id),
        ("task_id", task_id),
        ("run_id", run_id),
    ):
        require_id(value, field)
    timestamp = _require_utc_timestamp(migrated_at, "migrated_at")
    source_value_raw = record.get("value")
    if not isinstance(source_value_raw, Mapping):
        raise ResearchError(
            "research.migration_invalid_value", "legacy record value must be an object"
        )
    source_value = deepcopy(dict(source_value_raw))
    try:
        source_hash = canonical_hash(dict(record))
    except (TypeError, ValueError) as exc:
        raise ResearchError(
            "research.migration_invalid_value",
            "legacy record value must be canonical JSON",
        ) from exc

    target = _common_value(
        source_kind=kind,
        source_id=record_id,
        source_value=source_value,
        source_hash=source_hash,
        workspace_id=workspace_id,
        project_id=project_id,
        task_id=task_id,
        run_id=run_id,
        migrated_at=timestamp,
    )

    if kind == "experiment":
        status = str(source_value.get("status") or "archived")
        if status == "canceled":
            status = "cancelled"
        if status not in {
            "planned", "queued", "running", "completed", "failed",
            "cancelled", "archived",
        }:
            raise ResearchError(
                "research.migration_invalid_value", "legacy experiment status is invalid"
            )
        stage = str(source_value.get("stage") or (
            "completed" if status == "completed" else "pilot"
        ))
        if stage not in {
            "smoke", "reproduction", "pilot", "search", "confirmatory",
            "ablation", "robustness", "completed",
        }:
            raise ResearchError(
                "research.migration_invalid_value", "legacy experiment stage is invalid"
            )
        target.update({
            "experiment_id": record_id,
            "name": str(source_value.get("name") or record_id),
            "stage": stage,
            "status": status,
            "created_at": _optional_timestamp(source_value, "created_at", timestamp),
        })
        for field in (
            "research_project_id", "research_question_id", "protocol_id",
            "protocol_hash",
        ):
            if source_value.get(field) not in {None, ""}:
                target[field] = source_value[field]
    elif kind == "trial":
        experiment_id = _require_legacy_id(source_value, "experiment_id")
        parameters = _legacy_parameters(source_value)
        state = str(
            source_value.get("state") or source_value.get("status") or "invalidated"
        )
        if state == "canceled":
            state = "cancelled"
        if state not in {
            "queued", "running", "paused", "completed", "failed",
            "cancelled", "invalidated", "blocked",
        }:
            raise ResearchError(
                "research.migration_invalid_value", "legacy trial state is invalid"
            )
        seed = source_value.get("seed", parameters.get("seed"))
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
            raise ResearchError(
                "research.migration_invalid_value", "legacy trial seed must be an integer"
            )
        attempt_count = source_value.get("attempt_count", 0)
        if (
            isinstance(attempt_count, bool)
            or not isinstance(attempt_count, int)
            or attempt_count < 0
        ):
            raise ResearchError(
                "research.migration_invalid_value",
                "legacy trial attempt_count must be a non-negative integer",
            )
        target.update({
            "trial_id": record_id,
            "experiment_id": experiment_id,
            "parameters": parameters,
            "seed": seed,
            "state": state,
            "attempt_count": attempt_count,
            "created_at": _optional_timestamp(source_value, "created_at", timestamp),
        })
    elif kind == "attempt":
        experiment_id = _require_legacy_id(source_value, "experiment_id")
        trial_id = _require_legacy_id(source_value, "trial_id")
        legacy_run_id = _require_legacy_id(source_value, "run_id")
        state = str(
            source_value.get("state") or source_value.get("status")
            or "remote_unknown"
        )
        if state == "canceled":
            state = "cancelled"
        if state not in {
            "prepared", "submitted", "running", "disconnected", "preempted",
            "reconciling", "completed", "failed", "timed_out", "cancelled",
            "remote_unknown",
        }:
            raise ResearchError(
                "research.migration_invalid_value", "legacy attempt state is invalid"
            )
        attempt_number = source_value.get("attempt_number", 1)
        if (
            isinstance(attempt_number, bool)
            or not isinstance(attempt_number, int)
            or attempt_number < 1
        ):
            raise ResearchError(
                "research.migration_invalid_value",
                "legacy attempt number must be a positive integer",
            )
        target.update({
            "job_attempt_id": record_id,
            "trial_id": trial_id,
            "experiment_id": experiment_id,
            "attempt_number": attempt_number,
            "executor": str(source_value.get("executor") or "legacy"),
            "compute_target_id": str(
                source_value.get("compute_target_id") or "legacy:unknown"
            ),
            "state": state,
            "legacy_run_id": legacy_run_id,
            "heartbeat_at": source_value.get("heartbeat_at"),
            "checkpoint_id": source_value.get("checkpoint_id"),
            "created_at": _optional_timestamp(source_value, "created_at", timestamp),
        })
    elif kind == "metric":
        experiment_id = _require_legacy_id(source_value, "experiment_id")
        trial_id = _require_legacy_id(source_value, "trial_id")
        attempt_id = _require_legacy_id(source_value, "attempt_id")
        metric_value = source_value.get("value")
        if (
            isinstance(metric_value, bool)
            or not isinstance(metric_value, (int, float))
            or not math.isfinite(float(metric_value))
        ):
            raise ResearchError(
                "research.migration_invalid_value", "legacy metric value must be finite"
            )
        step = source_value.get("step", 0)
        if isinstance(step, bool) or not isinstance(step, int) or step < 0:
            raise ResearchError(
                "research.migration_invalid_value",
                "legacy metric step must be a non-negative integer",
            )
        target.update({
            "metric_snapshot_id": record_id,
            "job_attempt_id": attempt_id,
            "trial_id": trial_id,
            "experiment_id": experiment_id,
            "name": str(source_value.get("name") or "legacy_metric"),
            "value": float(metric_value),
            "step": step,
            "recorded_at": _optional_timestamp(source_value, "recorded_at", timestamp),
        })
        for field in ("artifact_id", "artifact_sha256"):
            if source_value.get(field) not in {None, ""}:
                target[field] = source_value[field]
    else:
        legacy_run_id = _require_legacy_id(source_value, "run_id")
        content_hash = str(source_value.get("content_hash") or source_value.get("sha256") or "")
        try:
            require_sha256(content_hash, "legacy artifact content_hash")
        except ResearchError as exc:
            raise ResearchError(
                "research.migration_invalid_value",
                "legacy artifact content hash must be lowercase sha256",
            ) from exc
        size_bytes = source_value.get("size_bytes")
        if size_bytes is not None and (
            isinstance(size_bytes, bool)
            or not isinstance(size_bytes, int)
            or size_bytes < 0
        ):
            raise ResearchError(
                "research.migration_invalid_value",
                "legacy artifact size must be a non-negative integer",
            )
        target.update({
            "artifact_id": record_id,
            "sha256": content_hash,
            "media_type": str(source_value.get("media_type") or "application/octet-stream"),
            "artifact_type": str(source_value.get("artifact_type") or "research_artifact"),
            "legacy_run_id": legacy_run_id,
            "created_at": _optional_timestamp(source_value, "created_at", timestamp),
        })
        if size_bytes is not None:
            target["size_bytes"] = size_bytes

    target_kind = _LEGACY_KIND_MAP[kind]
    return {
        "namespace": "research_lab",
        "kind": target_kind,
        "record_id": record_id,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "task_id": task_id,
        "run_id": run_id,
        "schema_version": TARGET_SCHEMA,
        "migrated_at": timestamp,
        "legacy_source_schema": LEGACY_SCHEMA,
        "legacy_kind": kind,
        "legacy_source_kind": kind,
        "legacy_source_id": record_id,
        "legacy_source_hash": source_hash,
        "legacy_source_value_hash": canonical_hash(source_value),
        "legacy_read_only": True,
        "target_kind": target_kind,
        "target_record_id": record_id,
        "value": target,
    }


def verify_migration(source: Sequence[Mapping[str, Any]], migrated: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    source_ids = sorted((str(item.get("kind")), str(item.get("id"))) for item in source)
    reverse_kind = {"job_attempt": "attempt", "metric_snapshot": "metric", "research_artifact": "artifact", "experiment": "experiment", "trial": "trial"}
    target_ids = sorted((reverse_kind.get(str(item.get("kind")), "unknown"), str(item.get("record_id"))) for item in migrated)
    source_by_identity = {(str(item.get("kind")), str(item.get("id"))): item for item in source}
    content_verified = True
    for item in migrated:
        source_kind = reverse_kind.get(str(item.get("kind")), "unknown")
        original = source_by_identity.get((source_kind, str(item.get("record_id"))))
        value = item.get("value")
        provenance = value.get("migration_provenance") if isinstance(value, Mapping) else None
        if (
            original is None
            or not isinstance(original.get("value"), Mapping)
            or not isinstance(value, Mapping)
            or not isinstance(provenance, Mapping)
            or item.get("legacy_source_schema") != LEGACY_SCHEMA
            or item.get("legacy_source_kind") != source_kind
            or item.get("legacy_source_id") != str(original.get("id"))
            or item.get("legacy_source_hash") != canonical_hash(dict(original))
            or item.get("legacy_source_value_hash") != canonical_hash(dict(original["value"]))
            or provenance.get("source_value") != dict(original["value"])
            or provenance.get("source_hash") != item.get("legacy_source_hash")
            or item.get("target_kind") != item.get("kind")
            or item.get("target_record_id") != item.get("record_id")
            or value.get("legacy_read_only") is not True
            or value.get("migrated_at") != item.get("migrated_at")
        ):
            content_verified = False
            break
        try:
            expected = transform_legacy(
                original,
                workspace_id=str(item.get("workspace_id") or ""),
                project_id=str(item.get("project_id") or ""),
                task_id=str(item.get("task_id") or ""),
                run_id=str(item.get("run_id") or ""),
                migrated_at=str(item.get("migrated_at") or ""),
            )
        except (ResearchError, TypeError, ValueError):
            content_verified = False
            break
        observed_value = dict(value)
        # Core is allowed to append signed transaction bindings after the
        # deterministic scientific transform.  It may not rewrite any mapped
        # field or the preserved legacy source.
        for field in (
            "migration_transaction_id", "migration_request_hash",
            "migration_backup_receipt_id",
        ):
            observed_value.pop(field, None)
        if observed_value != expected["value"] or any(
            item.get(field) != expected[field]
            for field in expected
            if field != "value"
        ):
            content_verified = False
            break
    result = {"verified": source_ids == target_ids and content_verified, "content_verified": content_verified, "source_count": len(source), "target_count": len(migrated), "source_identity_hash": canonical_hash(source_ids), "target_identity_hash": canonical_hash(target_ids), "historical_readable": all(item.get("legacy_read_only") is True for item in migrated)}
    return {**result, "readback_hash": canonical_hash(result)}


def rollback_plan(*, backup_receipt_id: str, backup_sha256: str) -> Mapping[str, Any]:
    if not backup_receipt_id:
        raise ResearchError("research.rollback_backup_invalid", "verified shared backup receipt is required")
    require_sha256(backup_sha256, "backup_sha256")
    plan = {"operation": "restore_shared_backup", "backup_receipt_id": backup_receipt_id, "backup_sha256": backup_sha256, "delete_v1_records": False, "archive_v1_records": True, "requires_approval": True, "readback_required": True}
    return {**plan, "action_hash": canonical_hash(plan)}


@runtime_checkable
class CoreMigrationTransactionPort(Protocol):
    """C0-owned transactional implementation; C1 never creates migration authority."""
    def load_legacy_records(self, identity: InstallationIdentity) -> Sequence[Mapping[str, Any]]: ...
    def create_backup(self, identity: InstallationIdentity) -> Mapping[str, Any]: ...
    def create_backup_once(self, *, identity: InstallationIdentity, request_hash: str) -> Mapping[str, Any]: ...
    def find_migration_by_request_hash(self, *, identity: InstallationIdentity, request_hash: str) -> Mapping[str, Any] | None: ...
    def authorize_migration(self, *, command: LifecycleCommand, migration_ids: Sequence[str], request_hash: str) -> Mapping[str, Any]: ...
    def apply_domain_migration_once(self, *, command: LifecycleCommand, migration_ids: Sequence[str], transformed: Sequence[Mapping[str, Any]], backup_receipt_id: str, backup_sha256: str, request_hash: str) -> Mapping[str, Any]: ...
    def readback_domain_migration(self, *, identity: InstallationIdentity, migration_ids: Sequence[str]) -> Mapping[str, Any]: ...
    def restore_backup_once(self, *, command: LifecycleCommand, backup_receipt_id: str, mode: str, request_hash: str) -> Mapping[str, Any]: ...
    def get_lifecycle_receipt(self, *, transaction_id: str, readback_hash: str) -> LifecycleReceipt: ...
    def attest_lifecycle_receipt(self, *, transaction_id: str, readback_hash: str, lifecycle_receipt_hash: str) -> Mapping[str, Any]: ...


class ResearchMigrationAdapter:
    """Complete frozen TemplateMigrationPort adapter with Core-owned atomicity."""
    migration_id = "research_lab.migration.0_1_0_to_1_0_0"

    def __init__(self, core: CoreMigrationTransactionPort, trust: CoreReceiptVerifier, journal: MigrationRestartJournal | None = None) -> None:
        if not isinstance(core, CoreMigrationTransactionPort):
            raise TypeError("core must implement CoreMigrationTransactionPort")
        self.core = core
        self.trust = trust
        self.journal = journal

    @staticmethod
    def _identity(command: LifecycleCommand) -> InstallationIdentity:
        return InstallationIdentity(command.workspace_id, command.template_id)

    def dry_run(self, identity: InstallationIdentity, target_version: str) -> Mapping[str, Any]:
        if identity.template_id != "research_lab" or target_version != "1.0.0":
            raise ResearchError("research.migration_target_invalid", "migration target must be research_lab/1.0.0")
        return dry_run_legacy(self.core.load_legacy_records(identity))

    def backup(self, identity: InstallationIdentity) -> Mapping[str, Any]:
        receipt = require_core_receipt(self.core.create_backup(identity), trust=self.trust, purpose="research.migration-backup/v1", bindings={"verified": True, "workspace_id": identity.workspace_id, "template_id": identity.template_id})
        require_sha256(str(receipt.get("backup_sha256") or ""), "backup_sha256")
        if not receipt.get("backup_receipt_id"):
            raise ResearchError("research.migration_backup_invalid", "Core backup receipt must be verified")
        return receipt
    def apply_once(self, command: LifecycleCommand, migration_ids: Sequence[str]) -> Mapping[str, Any]:
        if tuple(migration_ids) != (self.migration_id,) or command.template_id != "research_lab" or command.target_version != "1.0.0":
            raise ResearchError("research.migration_set_invalid", "exact Research migration set is required")
        identity = self._identity(command)
        source = tuple(self.core.load_legacy_records(identity))
        preview = dry_run_legacy(source)
        if not preview["valid"]:
            raise ResearchError("research.migration_dry_run_failed", "migration dry-run must pass before apply")
        base_request = {"command": {field: getattr(command, field) for field in command.__dataclass_fields__}, "migration_ids": list(migration_ids), "source_hash": canonical_hash(source), "dry_run_hash": preview["dry_run_hash"]}
        request_hash = canonical_hash(base_request)
        journaled = self.journal.read(request_hash) if self.journal else None
        prior = self.core.find_migration_by_request_hash(identity=identity, request_hash=request_hash)
        if prior is not None:
            prior = require_core_receipt(prior, trust=self.trust, purpose="research.migration-apply/v1", bindings={"committed": True, "request_hash": request_hash, "workspace_id": identity.workspace_id, "template_id": identity.template_id})
            if not prior.get("transaction_id"):
                raise ResearchError("research.migration_replay_invalid", "persisted migration replay receipt is incomplete")
            if self.journal and journaled and journaled.get("backup"):
                journaled_apply = self.journal.record_apply_once(request_hash, prior)
                if journaled_apply.get("receipt_hash") != prior["receipt_hash"]:
                    raise ResearchError("research.migration_journal_conflict", "journaled apply receipt conflicts with Core authority")
            return prior
        if journaled and journaled.get("apply"):
            raise ResearchError("research.migration_journal_conflict", "journal records apply but Core authoritative readback is missing")
        backup = require_core_receipt(self.core.create_backup_once(identity=identity, request_hash=request_hash), trust=self.trust, purpose="research.migration-backup-once/v1", bindings={"verified": True, "request_hash": request_hash, "workspace_id": identity.workspace_id, "template_id": identity.template_id})
        if not backup.get("backup_receipt_id"):
            raise ResearchError("research.migration_backup_invalid", "persisted Core backup receipt is invalid")
        require_sha256(str(backup.get("backup_sha256") or ""), "backup_sha256")
        if self.journal:
            journaled_backup = self.journal.record_backup_once(request_hash, backup)
            if journaled_backup["receipt_hash"] != backup["receipt_hash"]:
                raise ResearchError("research.migration_journal_conflict", "journaled backup receipt conflicts with Core authority")
        authorization = require_core_receipt(self.core.authorize_migration(command=command, migration_ids=migration_ids, request_hash=request_hash), trust=self.trust, purpose="research.migration-authorization/v1", bindings={"decision": "allow", "executed_once": True, "request_hash": request_hash, "backup_receipt_id": backup["backup_receipt_id"], "workspace_id": identity.workspace_id, "template_id": identity.template_id})
        if authorization.get("decision") != "allow":
            raise ResearchError("research.migration_not_authorized", "Core PreparedAction/Approval denied migration")
        transformed = tuple(
            transform_legacy(
                item,
                workspace_id=command.workspace_id,
                project_id=str(authorization.get("project_id") or ""),
                task_id=str(authorization.get("task_id") or ""),
                run_id=str(authorization.get("run_id") or ""),
                migrated_at=str(authorization.get("authorized_at") or ""),
            )
            for item in source
        )
        applied = require_core_receipt(self.core.apply_domain_migration_once(command=command, migration_ids=migration_ids, transformed=transformed, backup_receipt_id=str(backup["backup_receipt_id"]), backup_sha256=str(backup["backup_sha256"]), request_hash=request_hash), trust=self.trust, purpose="research.migration-apply/v1", bindings={"committed": True, "request_hash": request_hash, "backup_receipt_id": backup["backup_receipt_id"], "workspace_id": identity.workspace_id, "template_id": identity.template_id})
        if not applied.get("transaction_id"):
            raise ResearchError("research.migration_apply_failed", "Core migration transaction did not commit")
        if self.journal:
            journaled_apply = self.journal.record_apply_once(request_hash, applied)
            if journaled_apply.get("receipt_hash") != applied["receipt_hash"]:
                raise ResearchError("research.migration_journal_conflict", "journaled apply receipt conflicts with Core authority")
        return {**applied, "request_hash": request_hash, "backup_receipt_id": backup["backup_receipt_id"], "backup_sha256": backup["backup_sha256"], "authorization_receipt_hash": authorization["receipt_hash"]}

    def readback(self, identity: InstallationIdentity, migration_ids: Sequence[str]) -> Mapping[str, Any]:
        observed = require_core_receipt(self.core.readback_domain_migration(identity=identity, migration_ids=migration_ids), trust=self.trust, purpose="research.migration-readback/v1", bindings={"verified": True, "workspace_id": identity.workspace_id, "template_id": identity.template_id})
        if not re.fullmatch(r"[0-9a-f]{64}", str(observed.get("readback_hash") or "")):
            raise ResearchError("research.migration_readback_failed", "Core migration readback failed")
        return observed

    def _restore(self, command: LifecycleCommand, backup_receipt_id: str, mode: str) -> Mapping[str, Any]:
        request_hash = canonical_hash({"command": {field: getattr(command, field) for field in command.__dataclass_fields__}, "backup_receipt_id": backup_receipt_id, "mode": mode})
        observed = require_core_receipt(self.core.restore_backup_once(command=command, backup_receipt_id=backup_receipt_id, mode=mode, request_hash=request_hash), trust=self.trust, purpose="research.migration-restore/v1", bindings={"request_hash": request_hash, "backup_receipt_id": backup_receipt_id, "restored": True, "workspace_id": command.workspace_id, "template_id": command.template_id})
        if not re.fullmatch(r"[0-9a-f]{64}", str(observed.get("readback_hash") or "")):
            raise ResearchError("research.migration_restore_failed", "Core backup restore/readback failed")
        return observed

    def rollback(self, command: LifecycleCommand, backup_receipt_id: str) -> Mapping[str, Any]:
        return self._restore(command, backup_receipt_id, "rollback")

    def restore(self, command: LifecycleCommand, backup_receipt_id: str) -> Mapping[str, Any]:
        return self._restore(command, backup_receipt_id, "restore")

    def receipt(self, transaction_id: str, readback_hash: str) -> LifecycleReceipt:
        require_sha256(readback_hash, "readback_hash")
        receipt = self.core.get_lifecycle_receipt(transaction_id=transaction_id, readback_hash=readback_hash)
        if receipt.transaction_id != transaction_id or receipt.readback_hash != readback_hash or receipt.template_id != "research_lab":
            raise ResearchError("research.migration_receipt_invalid", "Core LifecycleReceipt does not bind migration readback")
        document_hash = canonical_hash(asdict(receipt))
        require_core_receipt(self.core.attest_lifecycle_receipt(transaction_id=transaction_id, readback_hash=readback_hash, lifecycle_receipt_hash=document_hash), trust=self.trust, purpose="research.migration-lifecycle-receipt/v1", bindings={"transaction_id": transaction_id, "readback_hash": readback_hash, "lifecycle_receipt_hash": document_hash, "template_id": "research_lab", "verified": True})
        return receipt
