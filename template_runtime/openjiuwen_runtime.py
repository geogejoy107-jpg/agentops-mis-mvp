"""Pinned, fail-closed openJiuwen runtime adapter for Template Platform v1."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import math
import re
import sqlite3
import sys
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Protocol

from .contracts import canonical_json_sha256
from .platform import TemplatePlatformError, _json, _new_id, _utc_now
from .protocols import RuntimeReceipt, RuntimeRequest, RuntimeState, TemplateErrorCode


OPENJIUWEN_DISTRIBUTION = "openjiuwen"
OPENJIUWEN_PINNED_VERSION = "0.1.16"
OPENJIUWEN_SOURCE_TAG = "v0.1.16"
OPENJIUWEN_SOURCE_TAG_OBJECT = "3a322735253ce43b576620eeba41e7689e883864"
OPENJIUWEN_SOURCE_COMMIT = "1bd42cfebfc45205cfd81183f8fa7ba254a566d2"
OPENJIUWEN_REQUIRED_PYTHON = ">=3.11,<3.14"
OPENJIUWEN_GATEWAY_MAX_TIMEOUT_SECONDS = 30.0
RUNTIME_OWNER_LEASE_SAFETY_SECONDS = 90.0


class RuntimeProvider(Protocol):
    def start(self, request: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def interrupt(self, runtime_request_id: str, reason: str) -> Mapping[str, Any]: ...

    def resume(
        self, runtime_request_id: str, checkpoint_ref: str, resume_intent_token: str
    ) -> Mapping[str, Any]: ...

    def cancel(
        self, runtime_request_id: str, cancel_intent_token: str
    ) -> Mapping[str, Any]: ...

    def reconcile(
        self,
        runtime_request_id: str,
        resume_intent_token: str | None = None,
        cancel_intent_token: str | None = None,
    ) -> Mapping[str, Any]: ...


RUNTIME_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS template_runtime_requests_v1 (
    runtime_request_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    template_id TEXT NOT NULL,
    profile_id TEXT,
    run_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    team_id TEXT,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    input_ref TEXT NOT NULL,
    initial_checkpoint_ref TEXT,
    checkpoint_ref TEXT,
    request_hash TEXT NOT NULL,
    pending_action_hash TEXT,
    action_hash_consumed_at TEXT,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(workspace_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS template_runtime_receipts_v1 (
    runtime_receipt_id TEXT PRIMARY KEY,
    runtime_request_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    revision INTEGER NOT NULL,
    previous_receipt_hash TEXT,
    state TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    upstream_version TEXT NOT NULL,
    output_schema_version TEXT NOT NULL,
    output_ref TEXT,
    checkpoint_ref TEXT,
    event_ids_json TEXT NOT NULL DEFAULT '[]',
    tool_call_ids_json TEXT NOT NULL DEFAULT '[]',
    approval_ids_json TEXT NOT NULL DEFAULT '[]',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    receipt_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(runtime_request_id, revision),
    FOREIGN KEY(runtime_request_id) REFERENCES template_runtime_requests_v1(runtime_request_id)
);

CREATE TABLE IF NOT EXISTS template_runtime_resume_intents_v1 (
    resume_intent_token TEXT PRIMARY KEY,
    runtime_request_id TEXT NOT NULL UNIQUE,
    request_hash TEXT NOT NULL,
    checkpoint_ref TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    approval_id TEXT NOT NULL,
    status TEXT NOT NULL,
    owner_token TEXT,
    owner_lease_expires_at TEXT,
    desired_operation TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(runtime_request_id) REFERENCES template_runtime_requests_v1(runtime_request_id)
);

CREATE TABLE IF NOT EXISTS template_runtime_cancel_intents_v1 (
    cancel_intent_token TEXT PRIMARY KEY,
    runtime_request_id TEXT NOT NULL UNIQUE,
    request_hash TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    owner_token TEXT,
    owner_lease_expires_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(runtime_request_id) REFERENCES template_runtime_requests_v1(runtime_request_id)
);

CREATE INDEX IF NOT EXISTS idx_template_runtime_scope_v1
ON template_runtime_requests_v1(workspace_id,template_id,run_id,updated_at);

CREATE INDEX IF NOT EXISTS idx_template_runtime_receipt_request_v1
ON template_runtime_receipts_v1(runtime_request_id,revision);
"""


class OpenJiuwenRuntimeService:
    """Persisted runtime lifecycle with exact upstream compatibility gates."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        provider: RuntimeProvider | None = None,
        version_probe: Callable[[], str | None] | None = None,
        python_version_probe: Callable[[], tuple[int, int]] | None = None,
    ) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.provider = provider
        self.version_probe = version_probe or self._installed_version
        self.python_version_probe = python_version_probe or (
            lambda: (sys.version_info.major, sys.version_info.minor)
        )

    def initialize(self) -> None:
        with self.conn:
            self.conn.executescript(RUNTIME_SCHEMA_SQL)
            columns = {
                row["name"]
                for row in self.conn.execute(
                    "PRAGMA table_info(template_runtime_resume_intents_v1)"
                ).fetchall()
            }
            if "owner_token" not in columns:
                self.conn.execute(
                    "ALTER TABLE template_runtime_resume_intents_v1 ADD COLUMN owner_token TEXT"
                )
            if "owner_lease_expires_at" not in columns:
                self.conn.execute(
                    """ALTER TABLE template_runtime_resume_intents_v1
                       ADD COLUMN owner_lease_expires_at TEXT"""
                )
            if "desired_operation" not in columns:
                self.conn.execute(
                    """ALTER TABLE template_runtime_resume_intents_v1
                       ADD COLUMN desired_operation TEXT"""
                )
            self.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET owner_lease_expires_at='1970-01-01T00:00:00Z'
                   WHERE status IN ('reconciling','canceling')
                     AND owner_lease_expires_at IS NULL"""
            )
            request_columns = {
                row[1]
                for row in self.conn.execute(
                    "PRAGMA table_info(template_runtime_requests_v1)"
                ).fetchall()
            }
            if "initial_checkpoint_ref" not in request_columns:
                self.conn.execute(
                    "ALTER TABLE template_runtime_requests_v1 ADD COLUMN initial_checkpoint_ref TEXT"
                )
                self.conn.execute(
                    "UPDATE template_runtime_requests_v1 SET initial_checkpoint_ref=checkpoint_ref"
                )
            if "request_hash" not in request_columns:
                self.conn.execute(
                    "ALTER TABLE template_runtime_requests_v1 ADD COLUMN request_hash TEXT NOT NULL DEFAULT ''"
                )
            for row in self.conn.execute(
                "SELECT * FROM template_runtime_requests_v1 WHERE request_hash=''"
            ).fetchall():
                self.conn.execute(
                    "UPDATE template_runtime_requests_v1 SET request_hash=? WHERE runtime_request_id=?",
                    (self._request_hash(row), row["runtime_request_id"]),
                )
            receipt_columns = {
                row[1]
                for row in self.conn.execute(
                    "PRAGMA table_info(template_runtime_receipts_v1)"
                ).fetchall()
            }
            if "request_hash" not in receipt_columns:
                self.conn.execute(
                    "ALTER TABLE template_runtime_receipts_v1 ADD COLUMN request_hash TEXT NOT NULL DEFAULT ''"
                )
                self.conn.execute(
                    """UPDATE template_runtime_receipts_v1
                       SET request_hash=(SELECT request_hash FROM template_runtime_requests_v1 r
                       WHERE r.runtime_request_id=template_runtime_receipts_v1.runtime_request_id)"""
                )
            receipt_chain_upgrade = "previous_receipt_hash" not in receipt_columns
            if receipt_chain_upgrade:
                self.conn.execute(
                    "ALTER TABLE template_runtime_receipts_v1 ADD COLUMN previous_receipt_hash TEXT"
                )
                self._backfill_receipt_chain()

    def health(self) -> dict[str, Any]:
        python_version = self.python_version_probe()
        python_compatible = (3, 11) <= python_version < (3, 14)
        installed_version = self.version_probe()
        exact_version = installed_version == OPENJIUWEN_PINNED_VERSION
        provider_ready = self.provider is not None
        reasons = []
        if not python_compatible:
            reasons.append("python_version_incompatible")
        if installed_version is None:
            reasons.append("dependency_not_installed")
        elif not exact_version:
            reasons.append("upstream_version_mismatch")
        if not provider_ready:
            reasons.append("provider_not_configured")
        return {
            "status": "ready" if not reasons else "unavailable",
            "contract_version": "openjiuwen-runtime/v1",
            "distribution": OPENJIUWEN_DISTRIBUTION,
            "pinned_version": OPENJIUWEN_PINNED_VERSION,
            "installed_version": installed_version,
            "source_tag": OPENJIUWEN_SOURCE_TAG,
            "source_tag_object": OPENJIUWEN_SOURCE_TAG_OBJECT,
            "source_commit": OPENJIUWEN_SOURCE_COMMIT,
            "python_requirement": OPENJIUWEN_REQUIRED_PYTHON,
            "python_version": ".".join(str(part) for part in python_version),
            "python_compatible": python_compatible,
            "provider_ready": provider_ready,
            "reasons": reasons,
            "false_success": False,
            "raw_prompt_response_storage": False,
        }

    def start(self, request: RuntimeRequest) -> RuntimeReceipt:
        self._validate_request(request)
        request_hash = self._request_hash(request)
        existing = self.conn.execute(
            """SELECT * FROM template_runtime_requests_v1
               WHERE workspace_id=? AND idempotency_key=?""",
            (request.workspace_id, request.idempotency_key),
        ).fetchone()
        if existing:
            if (
                existing["runtime_request_id"] != request.runtime_request_id
                or existing["request_hash"] != request_hash
                or existing["request_hash"] != self._request_hash(existing)
            ):
                raise TemplatePlatformError(
                    TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                    "Runtime idempotency key is bound to different request content.",
                )
            return self.latest_receipt(request.runtime_request_id)
        now = _utc_now()
        with self.conn:
            self.conn.execute(
                """INSERT INTO template_runtime_requests_v1(
                    runtime_request_id,workspace_id,project_id,template_id,profile_id,
                    run_id,agent_id,team_id,provider,model,policy_hash,idempotency_key,
                    input_ref,initial_checkpoint_ref,checkpoint_ref,request_hash,state,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    request.runtime_request_id,
                    request.workspace_id,
                    request.project_id,
                    request.template_id,
                    request.profile_id,
                    request.run_id,
                    request.agent_id,
                    request.team_id,
                    request.provider,
                    request.model,
                    request.policy_hash,
                    request.idempotency_key,
                    request.input_ref,
                    request.checkpoint_ref,
                    request.checkpoint_ref,
                    request_hash,
                    RuntimeState.PREPARED.value,
                    now,
                    now,
                ),
            )
        health = self.health()
        if health["status"] != "ready":
            return self._record_receipt(
                request.runtime_request_id,
                state=RuntimeState.DEGRADED,
                error_code=TemplateErrorCode.RUNTIME_UNAVAILABLE,
            )
        self._set_state(request.runtime_request_id, RuntimeState.STARTING)
        try:
            result = self._safe_provider_result(self.provider.start(asdict(request)))
            state = self._runtime_state(result, RuntimeState.COMPLETED)
            if state == RuntimeState.COMPLETED and not result.get("output_ref"):
                return self._record_receipt(
                    request.runtime_request_id,
                    state=RuntimeState.FAILED,
                    error_code=TemplateErrorCode.RECEIPT_INVALID,
                )
            return self._record_receipt(
                request.runtime_request_id, state=state, result=result
            )
        except Exception:
            return self._record_receipt(
                request.runtime_request_id,
                state=RuntimeState.FAILED,
                error_code=TemplateErrorCode.RUNTIME_DEGRADED,
            )

    def wait_for_approval(
        self,
        runtime_request_id: str,
        *,
        action_hash: str,
        checkpoint_ref: str,
        tool_call_id: str,
    ) -> RuntimeReceipt:
        if (
            not re.fullmatch(r"[0-9a-f]{64}", action_hash)
            or not checkpoint_ref
            or not tool_call_id
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.ACTION_HASH_MISMATCH,
                "Approval wait requires action hash, checkpoint and tool call reference.",
            )
        row = self._request_row(runtime_request_id)
        if row["state"] not in {
            RuntimeState.RUNNING.value,
            RuntimeState.INTERRUPTED.value,
        }:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE,
                "Only an active runtime can enter approval wait.",
            )
        with self.conn:
            self.conn.execute(
                """UPDATE template_runtime_requests_v1 SET state=?,checkpoint_ref=?,
                   pending_action_hash=?,action_hash_consumed_at=NULL,updated_at=?
                   WHERE runtime_request_id=?""",
                (
                    RuntimeState.WAITING_APPROVAL.value,
                    checkpoint_ref,
                    action_hash,
                    _utc_now(),
                    runtime_request_id,
                ),
            )
        return self._record_receipt(
            runtime_request_id,
            state=RuntimeState.WAITING_APPROVAL,
            result={"checkpoint_ref": checkpoint_ref, "tool_call_ids": [tool_call_id]},
        )

    def interrupt(self, runtime_request_id: str, reason: str) -> RuntimeReceipt:
        self._require_ready()
        self._request_row(runtime_request_id)
        try:
            result = self._safe_provider_result(
                self.provider.interrupt(runtime_request_id, reason[:500])
            )
            checkpoint_ref = self._bounded_reference(
                result.get("checkpoint_ref"), "checkpoint_ref", allow_opaque=True
            )
            if not checkpoint_ref:
                raise TemplatePlatformError(
                    TemplateErrorCode.RECEIPT_INVALID,
                    "Runtime interrupt requires a bounded checkpoint reference.",
                )
            with self.conn:
                self.conn.execute(
                    "UPDATE template_runtime_requests_v1 SET checkpoint_ref=?,updated_at=? WHERE runtime_request_id=?",
                    (checkpoint_ref, _utc_now(), runtime_request_id),
                )
            return self._record_receipt(
                runtime_request_id, state=RuntimeState.INTERRUPTED, result=result
            )
        except Exception:
            return self._record_receipt(
                runtime_request_id,
                state=RuntimeState.FAILED,
                error_code=TemplateErrorCode.RUNTIME_DEGRADED,
            )

    def resume(
        self,
        runtime_request_id: str,
        checkpoint_ref: str,
        action_hash: str,
        *,
        approval_id: str | None = None,
        core_prepared_action: Mapping[str, Any] | None = None,
    ) -> RuntimeReceipt:
        self._require_ready()
        row = self._request_row(runtime_request_id)
        intent = self._resume_intent(runtime_request_id)
        if row["action_hash_consumed_at"] or intent:
            self._validate_resume_replay(
                row, intent, checkpoint_ref, action_hash, approval_id
            )
            if intent["status"] in {"finalized", "cancelled", "cancel_reconciled"}:
                receipt = self.latest_receipt(runtime_request_id)
                if intent["status"] == "finalized" and approval_id not in receipt.approval_ids:
                    raise TemplatePlatformError(
                        TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                        "Runtime resume replay uses another Approval.",
                    )
                return receipt
            return self._reconcile_resume_intent(row, intent)
        if row["state"] != RuntimeState.WAITING_APPROVAL.value:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE, "Runtime is not resumable."
            )
        if row["checkpoint_ref"] != checkpoint_ref:
            raise TemplatePlatformError(
                TemplateErrorCode.ACTION_HASH_MISMATCH,
                "Checkpoint does not match interrupted runtime state.",
            )
        if not row["pending_action_hash"] or row["pending_action_hash"] != action_hash:
            raise TemplatePlatformError(
                TemplateErrorCode.ACTION_HASH_MISMATCH,
                "Approval action hash does not match prepared tool action.",
            )
        if not approval_id:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_REQUIRED,
                "Runtime resume requires an MIS Approval reference.",
            )
        self._require_core_authority_argument(core_prepared_action)
        resume_intent_token = canonical_json_sha256(
            {
                "operation": "resume",
                "runtime_request_id": runtime_request_id,
                "request_hash": row["request_hash"],
                "checkpoint_ref": checkpoint_ref,
                "action_hash": action_hash,
                "approval_id": approval_id,
            }
        )
        owner_token = _new_id("rtowner")
        now = _utc_now()
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            if core_prepared_action is not None:
                self._consume_core_prepared_action(
                    row,
                    core_prepared_action,
                    approval_id=approval_id,
                )
            self.conn.execute(
                """UPDATE template_runtime_requests_v1 SET state=?,
                   action_hash_consumed_at=?,updated_at=? WHERE runtime_request_id=?""",
                (
                    RuntimeState.RESUMING.value,
                    now,
                    now,
                    runtime_request_id,
                ),
            )
            self.conn.execute(
                """INSERT INTO template_runtime_resume_intents_v1(
                    resume_intent_token,runtime_request_id,request_hash,checkpoint_ref,action_hash,
                    approval_id,status,owner_token,owner_lease_expires_at,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,'dispatched',?,?,?,?)""",
                (
                    resume_intent_token,
                    runtime_request_id,
                    row["request_hash"],
                    checkpoint_ref,
                    action_hash,
                    approval_id,
                    owner_token,
                    self._owner_lease_deadline(),
                    now,
                    now,
                ),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        try:
            result = self._safe_provider_result(
                self.provider.resume(
                    runtime_request_id, checkpoint_ref, resume_intent_token
                )
            )
            self._require_resume_intent_token(result, resume_intent_token)
            state = self._runtime_state(result, RuntimeState.RUNNING)
        except Exception:
            # The provider may have accepted the exact-token request. Never send
            # resume twice: leave the durable intent for reconcile-only recovery.
            return self._persist_owned_resume_failure(
                runtime_request_id,
                resume_intent_token,
                owner_token,
                expected_status="dispatched",
                approval_id=approval_id,
            )
        try:
            return self._persist_owned_resume_result(
                runtime_request_id,
                resume_intent_token,
                owner_token,
                expected_status="dispatched",
                final_intent_status="finalized",
                state=state,
                result={**result, "approval_ids": [approval_id]},
            )
        except TemplatePlatformError:
            return self._persist_owned_resume_failure(
                runtime_request_id,
                resume_intent_token,
                owner_token,
                expected_status="dispatched",
                approval_id=approval_id,
            )

    def cancel(self, runtime_request_id: str, action_hash: str) -> RuntimeReceipt:
        self._require_ready()
        row = self._request_row(runtime_request_id)
        expected = canonical_json_sha256(
            {"runtime_request_id": runtime_request_id, "operation": "cancel"}
        )
        if action_hash != expected:
            raise TemplatePlatformError(
                TemplateErrorCode.ACTION_HASH_MISMATCH,
                "Cancel action hash does not match the bounded runtime action.",
            )
        cancel_intent = self._ensure_cancel_intent(row, action_hash)
        if cancel_intent["status"] == "finalized":
            return self.latest_receipt(runtime_request_id)
        intent = self._resume_intent(runtime_request_id)
        owner_token: str | None = None
        if intent:
            owner_token = _new_id("rtowner")
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                current = self._resume_intent(runtime_request_id)
                if current["status"] in {"cancelled", "cancel_reconciled"}:
                    self.conn.rollback()
                    return self.latest_receipt(runtime_request_id)
                now = _utc_now()
                active_owner = self._intent_owner_is_active(current, now=now)
                if current["status"] in {"dispatched", "reconciling"} and active_owner:
                    self.conn.execute(
                        """UPDATE template_runtime_resume_intents_v1
                           SET desired_operation='cancel',updated_at=?
                           WHERE resume_intent_token=? AND status=? AND owner_token=?""",
                        (
                            now,
                            current["resume_intent_token"],
                            current["status"],
                            current["owner_token"],
                        ),
                    )
                    self.conn.commit()
                    return self.latest_receipt(runtime_request_id)
                if current["status"] == "canceling" and active_owner:
                    self.conn.rollback()
                    return self.latest_receipt(runtime_request_id)
                if current["status"] in {
                    "dispatched", "reconciling", "canceling", "cancel_uncertain",
                }:
                    self.conn.execute(
                        """UPDATE template_runtime_resume_intents_v1
                           SET desired_operation='cancel',updated_at=?
                           WHERE resume_intent_token=?""",
                        (now, current["resume_intent_token"]),
                    )
                    self.conn.commit()
                    return self._reconcile_resume_intent(
                        self._request_row(runtime_request_id),
                        self._resume_intent(runtime_request_id),
                    )
                changed = self.conn.execute(
                    """UPDATE template_runtime_resume_intents_v1
                       SET status='canceling',owner_token=?,owner_lease_expires_at=?,
                           desired_operation='cancel',updated_at=?
                       WHERE resume_intent_token=? AND status NOT IN ('cancelled','canceling')""",
                    (
                        owner_token,
                        self._owner_lease_deadline(),
                        _utc_now(),
                        current["resume_intent_token"],
                    ),
                ).rowcount
                self.conn.commit()
                if changed != 1:
                    return self.latest_receipt(runtime_request_id)
                intent = current
            except Exception:
                self.conn.rollback()
                raise
        if intent and owner_token:
            return self._dispatch_owned_cancel(
                runtime_request_id, intent["resume_intent_token"], owner_token
            )
        if cancel_intent["status"] == "queued":
            return self._dispatch_direct_cancel(row, cancel_intent)
        return self._reconcile_direct_cancel(row, cancel_intent)

    def reconcile(self, runtime_request_id: str) -> RuntimeReceipt:
        self._require_ready()
        row = self._request_row(runtime_request_id)
        intent = self._resume_intent(runtime_request_id)
        if intent and intent["status"] not in {
            "finalized", "cancelled", "cancel_reconciled"
        }:
            return self._reconcile_resume_intent(row, intent)
        cancel_intent = self._cancel_intent(runtime_request_id)
        if cancel_intent and cancel_intent["status"] != "finalized":
            return self._reconcile_direct_cancel(row, cancel_intent)
        try:
            result = self._safe_provider_result(
                self.provider.reconcile(runtime_request_id, None, None)
            )
            state = self._runtime_state(result, RuntimeState.DEGRADED)
            if state == RuntimeState.COMPLETED and not result.get("output_ref"):
                return self._record_receipt(
                    runtime_request_id,
                    state=RuntimeState.FAILED,
                    error_code=TemplateErrorCode.RECEIPT_INVALID,
                )
            return self._record_receipt(runtime_request_id, state=state, result=result)
        except Exception:
            return self._record_receipt(
                runtime_request_id,
                state=RuntimeState.DEGRADED,
                error_code=TemplateErrorCode.RUNTIME_DEGRADED,
            )

    def _resume_intent(self, runtime_request_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM template_runtime_resume_intents_v1 WHERE runtime_request_id=?",
            (runtime_request_id,),
        ).fetchone()

    def _cancel_intent(self, runtime_request_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM template_runtime_cancel_intents_v1 WHERE runtime_request_id=?",
            (runtime_request_id,),
        ).fetchone()

    def _ensure_cancel_intent(
        self, row: sqlite3.Row, action_hash: str
    ) -> sqlite3.Row:
        token = canonical_json_sha256(
            {
                "operation": "cancel",
                "runtime_request_id": row["runtime_request_id"],
                "request_hash": row["request_hash"],
                "action_hash": action_hash,
            }
        )
        now = _utc_now()
        with self.conn:
            self.conn.execute(
                """INSERT OR IGNORE INTO template_runtime_cancel_intents_v1(
                       cancel_intent_token,runtime_request_id,request_hash,action_hash,
                       status,created_at,updated_at
                   ) VALUES(?,?,?,?,'queued',?,?)""",
                (
                    token,
                    row["runtime_request_id"],
                    row["request_hash"],
                    action_hash,
                    now,
                    now,
                ),
            )
        intent = self._cancel_intent(row["runtime_request_id"])
        if (
            intent is None
            or intent["cancel_intent_token"] != token
            or intent["request_hash"] != row["request_hash"]
            or intent["action_hash"] != action_hash
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                "Runtime cancel replay differs from the durable intent.",
            )
        return intent

    def _validate_resume_replay(
        self,
        row: sqlite3.Row,
        intent: sqlite3.Row | None,
        checkpoint_ref: str,
        action_hash: str,
        approval_id: str | None,
    ) -> None:
        if (
            intent is None
            or row["checkpoint_ref"] != checkpoint_ref
            or row["pending_action_hash"] != action_hash
            or not approval_id
            or intent["request_hash"] != row["request_hash"]
            or intent["checkpoint_ref"] != checkpoint_ref
            or intent["action_hash"] != action_hash
            or intent["approval_id"] != approval_id
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                "Runtime resume replay differs from the durable intent.",
            )

    @staticmethod
    def _require_resume_intent_token(
        result: Mapping[str, Any], resume_intent_token: str
    ) -> None:
        if result.get("resume_intent_token") != resume_intent_token:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime provider receipt does not bind the durable resume intent.",
            )

    @staticmethod
    def _require_cancel_intent_token(
        result: Mapping[str, Any], cancel_intent_token: str
    ) -> None:
        if result.get("cancel_intent_token") != cancel_intent_token:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime provider receipt does not bind the durable cancel intent.",
            )

    def _dispatch_direct_cancel(
        self, row: sqlite3.Row, cancel_intent: sqlite3.Row
    ) -> RuntimeReceipt:
        owner_token = _new_id("rtowner")
        token = cancel_intent["cancel_intent_token"]
        with self.conn:
            claimed = self.conn.execute(
                """UPDATE template_runtime_cancel_intents_v1
                   SET status='dispatched',owner_token=?,owner_lease_expires_at=?,updated_at=?
                   WHERE cancel_intent_token=? AND status='queued'""",
                (
                    owner_token,
                    self._owner_lease_deadline(),
                    _utc_now(),
                    token,
                ),
            ).rowcount
        if claimed != 1:
            return self.latest_receipt(row["runtime_request_id"])
        try:
            result = self._safe_provider_result(
                self.provider.cancel(row["runtime_request_id"], token)
            )
            self._require_cancel_intent_token(result, token)
            state = self._runtime_state(result, RuntimeState.CANCELLED)
            if state != RuntimeState.CANCELLED:
                raise TemplatePlatformError(
                    TemplateErrorCode.RECEIPT_INVALID,
                    "Runtime cancel receipt is not terminally cancelled.",
                )
        except Exception:
            with self.conn:
                self.conn.execute(
                    """UPDATE template_runtime_cancel_intents_v1
                       SET status='uncertain',owner_token=NULL,
                           owner_lease_expires_at=NULL,updated_at=?
                       WHERE cancel_intent_token=? AND status='dispatched'
                         AND owner_token=?""",
                    (_utc_now(), token, owner_token),
                )
            return self._record_receipt(
                row["runtime_request_id"],
                state=RuntimeState.UNCERTAIN,
                error_code=TemplateErrorCode.RUNTIME_DEGRADED,
            )
        return self._finalize_direct_cancel(row, token, owner_token, result)

    def _reconcile_direct_cancel(
        self, row: sqlite3.Row, cancel_intent: sqlite3.Row
    ) -> RuntimeReceipt:
        token = cancel_intent["cancel_intent_token"]
        owner_token = _new_id("rtowner")
        now = _utc_now()
        with self.conn:
            claimed = self.conn.execute(
                """UPDATE template_runtime_cancel_intents_v1
                   SET status='reconciling',owner_token=?,owner_lease_expires_at=?,updated_at=?
                   WHERE cancel_intent_token=? AND (
                       status='uncertain' OR (
                           status IN ('dispatched','reconciling') AND
                           (owner_token IS NULL OR owner_lease_expires_at<=?)
                       )
                   )""",
                (
                    owner_token,
                    self._owner_lease_deadline(),
                    now,
                    token,
                    now,
                ),
            ).rowcount
        if claimed != 1:
            return self.latest_receipt(row["runtime_request_id"])
        try:
            result = self._safe_provider_result(
                self.provider.reconcile(row["runtime_request_id"], None, token)
            )
            self._require_cancel_intent_token(result, token)
            state = self._runtime_state(result, RuntimeState.UNCERTAIN)
            if state == RuntimeState.CANCELLED:
                return self._finalize_direct_cancel(row, token, owner_token, result)
            if result.get("cancel_intent_status") == "not_found":
                with self.conn:
                    self.conn.execute(
                        """UPDATE template_runtime_cancel_intents_v1
                           SET status='queued',owner_token=NULL,
                               owner_lease_expires_at=NULL,updated_at=?
                           WHERE cancel_intent_token=? AND status='reconciling'
                             AND owner_token=?""",
                        (_utc_now(), token, owner_token),
                    )
                return self._dispatch_direct_cancel(
                    row, self._cancel_intent(row["runtime_request_id"])
                )
            state = RuntimeState.UNCERTAIN
        except Exception:
            state = RuntimeState.UNCERTAIN
        with self.conn:
            self.conn.execute(
                """UPDATE template_runtime_cancel_intents_v1
                   SET status='uncertain',owner_token=NULL,
                       owner_lease_expires_at=NULL,updated_at=?
                   WHERE cancel_intent_token=? AND status='reconciling'
                     AND owner_token=?""",
                (_utc_now(), token, owner_token),
            )
        return self._record_receipt(
            row["runtime_request_id"],
            state=state,
            error_code=TemplateErrorCode.RUNTIME_DEGRADED,
        )

    def _finalize_direct_cancel(
        self,
        row: sqlite3.Row,
        cancel_intent_token: str,
        owner_token: str,
        result: Mapping[str, Any],
    ) -> RuntimeReceipt:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            changed = self.conn.execute(
                """UPDATE template_runtime_cancel_intents_v1
                   SET status='finalized',owner_token=NULL,
                       owner_lease_expires_at=NULL,updated_at=?
                   WHERE cancel_intent_token=? AND owner_token=?
                     AND status IN ('dispatched','reconciling')""",
                (_utc_now(), cancel_intent_token, owner_token),
            ).rowcount
            if changed != 1:
                self.conn.rollback()
                return self.latest_receipt(row["runtime_request_id"])
            receipt = self._record_receipt(
                row["runtime_request_id"],
                state=RuntimeState.CANCELLED,
                result=result,
                commit=False,
            )
            self.conn.commit()
            return receipt
        except Exception:
            self.conn.rollback()
            raise

    def _persist_owned_resume_result(
        self,
        runtime_request_id: str,
        resume_intent_token: str,
        owner_token: str,
        *,
        expected_status: str,
        final_intent_status: str,
        state: RuntimeState,
        result: Mapping[str, Any],
    ) -> RuntimeReceipt:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            claimed = self.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET status='finalizing',updated_at=?
                   WHERE resume_intent_token=? AND status=? AND owner_token=?""",
                (_utc_now(), resume_intent_token, expected_status, owner_token),
            ).rowcount
            if claimed != 1:
                self.conn.rollback()
                return self.latest_receipt(runtime_request_id)
            receipt = self._record_receipt(
                runtime_request_id, state=state, result=result, commit=False
            )
            intent = self.conn.execute(
                """SELECT desired_operation FROM template_runtime_resume_intents_v1
                   WHERE resume_intent_token=? AND status='finalizing' AND owner_token=?""",
                (resume_intent_token, owner_token),
            ).fetchone()
            queue_cancel = bool(
                intent and intent["desired_operation"] == "cancel"
                and final_intent_status == "finalized"
                and state != RuntimeState.CANCELLED
            )
            cancel_already_observed = bool(
                intent and intent["desired_operation"] == "cancel"
                and final_intent_status == "finalized"
                and state == RuntimeState.CANCELLED
            )
            finalized = self.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET status=?,owner_token=?,owner_lease_expires_at=?,updated_at=?
                   WHERE resume_intent_token=? AND status='finalizing' AND owner_token=?""",
                (
                    (
                        "canceling" if queue_cancel
                        else "cancelled" if cancel_already_observed
                        else final_intent_status
                    ),
                    owner_token if queue_cancel else None,
                    self._owner_lease_deadline() if queue_cancel else None,
                    _utc_now(),
                    resume_intent_token,
                    owner_token,
                ),
            ).rowcount
            if finalized != 1:
                raise TemplatePlatformError(
                    TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                    "Runtime resume intent ownership changed before receipt persistence.",
                )
            if final_intent_status == "cancelled":
                self.conn.execute(
                    """UPDATE template_runtime_cancel_intents_v1
                       SET status='finalized',owner_token=NULL,
                           owner_lease_expires_at=NULL,updated_at=?
                       WHERE runtime_request_id=?""",
                    (_utc_now(), runtime_request_id),
                )
            self.conn.commit()
            if queue_cancel:
                return self._dispatch_owned_cancel(
                    runtime_request_id, resume_intent_token, owner_token
                )
            return receipt
        except Exception:
            self.conn.rollback()
            raise

    def _persist_owned_resume_failure(
        self,
        runtime_request_id: str,
        resume_intent_token: str,
        owner_token: str,
        *,
        expected_status: str,
        approval_id: str,
        uncertain_intent_status: str = "uncertain",
        failure_state: RuntimeState = RuntimeState.UNCERTAIN,
    ) -> RuntimeReceipt:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            claimed = self.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET status=?,owner_token=NULL,owner_lease_expires_at=NULL,updated_at=?
                   WHERE resume_intent_token=? AND status=? AND owner_token=?""",
                (
                    uncertain_intent_status,
                    _utc_now(),
                    resume_intent_token,
                    expected_status,
                    owner_token,
                ),
            ).rowcount
            if claimed != 1:
                self.conn.rollback()
                return self.latest_receipt(runtime_request_id)
            receipt = self._record_receipt(
                runtime_request_id,
                state=failure_state,
                result={"approval_ids": [approval_id]},
                error_code=TemplateErrorCode.RUNTIME_DEGRADED,
                commit=False,
            )
            self.conn.commit()
            return receipt
        except Exception:
            self.conn.rollback()
            raise

    def _reconcile_resume_intent(
        self, row: sqlite3.Row, intent: sqlite3.Row
    ) -> RuntimeReceipt:
        token = intent["resume_intent_token"]
        owner_token = _new_id("rtowner")
        previous_status = intent["status"]
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            claimed = self.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET status='reconciling',owner_token=?,owner_lease_expires_at=?,updated_at=?
                   WHERE resume_intent_token=? AND (
                       status IN ('uncertain','cancel_uncertain')
                       OR (status IN ('dispatched','reconciling','canceling')
                           AND (owner_token IS NULL OR owner_lease_expires_at<=?))
                   )""",
                (
                    owner_token,
                    self._owner_lease_deadline(),
                    _utc_now(),
                    token,
                    _utc_now(),
                ),
            ).rowcount
            if claimed != 1:
                self.conn.rollback()
                return self.latest_receipt(row["runtime_request_id"])
            self.conn.execute(
                "UPDATE template_runtime_requests_v1 SET state=?,updated_at=? WHERE runtime_request_id=?",
                (RuntimeState.RECONCILING.value, _utc_now(), row["runtime_request_id"]),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        try:
            cancel_intent = self._cancel_intent(row["runtime_request_id"])
            result = self._safe_provider_result(
                self.provider.reconcile(
                    row["runtime_request_id"],
                    token,
                    cancel_intent["cancel_intent_token"] if cancel_intent else None,
                )
            )
            self._require_resume_intent_token(result, token)
            if cancel_intent:
                self._require_cancel_intent_token(
                    result, cancel_intent["cancel_intent_token"]
                )
            state = self._runtime_state(result, RuntimeState.RUNNING)
        except Exception:
            return self._persist_owned_resume_failure(
                row["runtime_request_id"],
                token,
                owner_token,
                expected_status="reconciling",
                approval_id=intent["approval_id"],
            )
        try:
            cancel_requested = (
                previous_status in {"canceling", "cancel_uncertain"}
                or intent["desired_operation"] == "cancel"
            )
            if cancel_requested and state != RuntimeState.CANCELLED:
                if result.get("cancel_intent_status") == "not_found":
                    with self.conn:
                        self.conn.execute(
                            """UPDATE template_runtime_cancel_intents_v1
                               SET status='queued',owner_token=NULL,
                                   owner_lease_expires_at=NULL,updated_at=?
                               WHERE runtime_request_id=?""",
                            (_utc_now(), row["runtime_request_id"]),
                        )
                        self.conn.execute(
                            """UPDATE template_runtime_resume_intents_v1
                               SET status='canceling',owner_lease_expires_at=?,updated_at=?
                               WHERE resume_intent_token=? AND status='reconciling'
                                 AND owner_token=?""",
                            (
                                self._owner_lease_deadline(),
                                _utc_now(),
                                token,
                                owner_token,
                            ),
                        )
                    return self._dispatch_owned_cancel(
                        row["runtime_request_id"], token, owner_token
                    )
                if previous_status == "cancel_uncertain":
                    return self._persist_owned_resume_failure(
                        row["runtime_request_id"],
                        token,
                        owner_token,
                        expected_status="reconciling",
                        approval_id=intent["approval_id"],
                        uncertain_intent_status="cancel_uncertain",
                        failure_state=RuntimeState.UNCERTAIN,
                    )
                self.conn.execute("BEGIN IMMEDIATE")
                try:
                    changed = self.conn.execute(
                        """UPDATE template_runtime_resume_intents_v1
                           SET status='canceling',owner_lease_expires_at=?,updated_at=?
                           WHERE resume_intent_token=? AND status='reconciling'
                             AND owner_token=?""",
                        (
                            self._owner_lease_deadline(),
                            _utc_now(),
                            token,
                            owner_token,
                        ),
                    ).rowcount
                    if changed != 1:
                        self.conn.rollback()
                        return self.latest_receipt(row["runtime_request_id"])
                    self.conn.commit()
                except Exception:
                    self.conn.rollback()
                    raise
                return self._dispatch_owned_cancel(
                    row["runtime_request_id"], token, owner_token
                )
            final_intent_status = "cancelled" if cancel_requested else "finalized"
            return self._persist_owned_resume_result(
                row["runtime_request_id"],
                token,
                owner_token,
                expected_status="reconciling",
                final_intent_status=final_intent_status,
                state=state,
                result={**result, "approval_ids": [intent["approval_id"]]},
            )
        except TemplatePlatformError:
            return self._persist_owned_resume_failure(
                row["runtime_request_id"],
                token,
                owner_token,
                expected_status="reconciling",
                approval_id=intent["approval_id"],
            )

    @staticmethod
    def _owner_lease_deadline() -> str:
        return (
            # Production gateway calls are bounded to 30 seconds. A wider lease
            # prevents a live owner from being stolen while still making a
            # crashed owner recoverable without operator state repair.
            datetime.now(timezone.utc)
            + timedelta(
                seconds=OPENJIUWEN_GATEWAY_MAX_TIMEOUT_SECONDS
                + RUNTIME_OWNER_LEASE_SAFETY_SECONDS
            )
        ).isoformat().replace("+00:00", "Z")

    @staticmethod
    def _intent_owner_is_active(intent: sqlite3.Row, *, now: str) -> bool:
        return bool(
            intent["owner_token"]
            and intent["owner_lease_expires_at"]
            and intent["owner_lease_expires_at"] > now
        )

    def _dispatch_owned_cancel(
        self, runtime_request_id: str, resume_intent_token: str, owner_token: str
    ) -> RuntimeReceipt:
        row = self._request_row(runtime_request_id)
        cancel_intent = self._cancel_intent(runtime_request_id)
        if cancel_intent is None:
            action_hash = canonical_json_sha256(
                {"runtime_request_id": runtime_request_id, "operation": "cancel"}
            )
            cancel_intent = self._ensure_cancel_intent(row, action_hash)
        cancel_token = cancel_intent["cancel_intent_token"]
        with self.conn:
            self.conn.execute(
                """UPDATE template_runtime_cancel_intents_v1
                   SET status='dispatched',owner_token=?,owner_lease_expires_at=?,updated_at=?
                   WHERE cancel_intent_token=? AND status='queued'""",
                (
                    owner_token,
                    self._owner_lease_deadline(),
                    _utc_now(),
                    cancel_token,
                ),
            )
        try:
            result = self._safe_provider_result(
                self.provider.cancel(runtime_request_id, cancel_token)
            )
            self._require_cancel_intent_token(result, cancel_token)
            return self._persist_owned_cancel_result(
                runtime_request_id,
                resume_intent_token,
                owner_token,
                cancel_token,
                result,
            )
        except Exception:
            with self.conn:
                self.conn.execute(
                    """UPDATE template_runtime_cancel_intents_v1
                       SET status='uncertain',owner_token=NULL,
                           owner_lease_expires_at=NULL,updated_at=?
                       WHERE cancel_intent_token=? AND owner_token=?""",
                    (_utc_now(), cancel_token, owner_token),
                )
            intent = self._resume_intent(runtime_request_id)
            return self._persist_owned_resume_failure(
                runtime_request_id,
                resume_intent_token,
                owner_token,
                expected_status="canceling",
                approval_id=intent["approval_id"],
                uncertain_intent_status="cancel_uncertain",
                failure_state=RuntimeState.FAILED,
            )

    def _persist_owned_cancel_result(
        self,
        runtime_request_id: str,
        resume_intent_token: str,
        owner_token: str,
        cancel_intent_token: str,
        result: Mapping[str, Any],
    ) -> RuntimeReceipt:
        state = self._runtime_state(result, RuntimeState.CANCELLED)
        if state != RuntimeState.CANCELLED:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime cancel receipt is not terminally cancelled.",
            )
        return self._persist_owned_resume_result(
            runtime_request_id,
            resume_intent_token,
            owner_token,
            expected_status="canceling",
            final_intent_status="cancelled",
            state=RuntimeState.CANCELLED,
            result=result,
        )

    def latest_receipt(self, runtime_request_id: str) -> RuntimeReceipt:
        self._verify_receipt_chain(runtime_request_id)
        row = self.conn.execute(
            """SELECT * FROM template_runtime_receipts_v1
               WHERE runtime_request_id=? ORDER BY revision DESC LIMIT 1""",
            (runtime_request_id,),
        ).fetchone()
        if not row:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID, "Runtime receipt was not found."
            )
        return self._receipt_from_row(row)

    def get_request(self, runtime_request_id: str) -> dict[str, Any]:
        """Return redaction-safe runtime request metadata for scope readback."""
        row = dict(self._request_row(runtime_request_id))
        row.pop("input_ref", None)
        return row

    def _record_receipt(
        self,
        runtime_request_id: str,
        *,
        state: RuntimeState,
        result: Mapping[str, Any] | None = None,
        error_code: TemplateErrorCode | None = None,
        commit: bool = True,
    ) -> RuntimeReceipt:
        request = self._request_row(runtime_request_id)
        request_hash = self._request_hash(request)
        if request["request_hash"] != request_hash:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime request checksum verification failed.",
            )
        result = dict(result or {})
        output_ref = self._bounded_reference(result.get("output_ref"), "output_ref")
        if state == RuntimeState.COMPLETED:
            self._require_output_artifact(request, output_ref)
        checkpoint_ref = self._bounded_reference(
            result.get("checkpoint_ref") or request["checkpoint_ref"],
            "checkpoint_ref",
            allow_opaque=True,
        )
        event_ids = self._bounded_ids(result.get("event_ids", ()), "event_ids")
        tool_call_ids = self._bounded_ids(
            result.get("tool_call_ids", ()), "tool_call_ids"
        )
        approval_ids = self._bounded_ids(
            result.get("approval_ids", ()), "approval_ids"
        )
        previous = self.conn.execute(
            """SELECT revision,receipt_hash FROM template_runtime_receipts_v1
               WHERE runtime_request_id=? ORDER BY revision DESC LIMIT 1""",
            (runtime_request_id,),
        ).fetchone()
        revision = int(previous["revision"]) + 1 if previous else 1
        previous_receipt_hash = previous["receipt_hash"] if previous else None
        now = _utc_now()
        payload = {
            "runtime_receipt_id": _new_id("tplrtrcp"),
            "runtime_request_id": runtime_request_id,
            "request_hash": request_hash,
            "revision": revision,
            "previous_receipt_hash": previous_receipt_hash,
            "state": state,
            "provider": request["provider"],
            "model": request["model"],
            "upstream_version": self.version_probe() or "unavailable",
            "output_schema_version": "template-runtime-output/v1",
            "output_ref": output_ref,
            "checkpoint_ref": checkpoint_ref,
            "event_ids": event_ids,
            "tool_call_ids": tool_call_ids,
            "approval_ids": approval_ids,
            "input_tokens": self._bounded_integer(result.get("input_tokens", 0), "input_tokens", 10**12),
            "output_tokens": self._bounded_integer(result.get("output_tokens", 0), "output_tokens", 10**12),
            "reasoning_tokens": self._bounded_integer(result.get("reasoning_tokens", 0), "reasoning_tokens", 10**12),
            "cost_usd": self._bounded_number(result.get("cost_usd", 0), "cost_usd", 10**7),
            "latency_ms": self._bounded_integer(result.get("latency_ms", 0), "latency_ms", 31 * 24 * 60 * 60 * 1000),
            "error_code": error_code,
            "created_at": now,
        }
        receipt_hash = canonical_json_sha256(
            {
                **payload,
                "state": state.value,
                "event_ids": list(payload["event_ids"]),
                "tool_call_ids": list(payload["tool_call_ids"]),
                "approval_ids": list(payload["approval_ids"]),
                "error_code": error_code.value if error_code else None,
            }
        )
        receipt = RuntimeReceipt(**payload, receipt_hash=receipt_hash)
        def persist() -> None:
            self.conn.execute(
                "UPDATE template_runtime_requests_v1 SET state=?,updated_at=? WHERE runtime_request_id=?",
                (state.value, now, runtime_request_id),
            )
            self.conn.execute(
                """INSERT INTO template_runtime_receipts_v1(
                    runtime_receipt_id,runtime_request_id,request_hash,revision,previous_receipt_hash,state,provider,model,
                    upstream_version,output_schema_version,output_ref,checkpoint_ref,
                    event_ids_json,tool_call_ids_json,approval_ids_json,input_tokens,
                    output_tokens,reasoning_tokens,cost_usd,latency_ms,error_code,
                    receipt_hash,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    receipt.runtime_receipt_id,
                    runtime_request_id,
                    receipt.request_hash,
                    revision,
                    previous_receipt_hash,
                    state.value,
                    receipt.provider,
                    receipt.model,
                    receipt.upstream_version,
                    receipt.output_schema_version,
                    receipt.output_ref,
                    receipt.checkpoint_ref,
                    _json(list(receipt.event_ids)),
                    _json(list(receipt.tool_call_ids)),
                    _json(list(receipt.approval_ids)),
                    receipt.input_tokens,
                    receipt.output_tokens,
                    receipt.reasoning_tokens,
                    receipt.cost_usd,
                    receipt.latency_ms,
                    error_code.value if error_code else None,
                    receipt.receipt_hash,
                    now,
                ),
            )
        if commit:
            with self.conn:
                persist()
        else:
            persist()
        return receipt

    def _receipt_from_row(self, row: sqlite3.Row) -> RuntimeReceipt:
        request = self._request_row(row["runtime_request_id"])
        if request["request_hash"] != self._request_hash(request):
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime request checksum verification failed.",
            )
        receipt = RuntimeReceipt(
            runtime_receipt_id=row["runtime_receipt_id"],
            runtime_request_id=row["runtime_request_id"],
            request_hash=row["request_hash"],
            revision=int(row["revision"]),
            previous_receipt_hash=row["previous_receipt_hash"],
            state=RuntimeState(row["state"]),
            provider=row["provider"],
            model=row["model"],
            upstream_version=row["upstream_version"],
            output_schema_version=row["output_schema_version"],
            output_ref=row["output_ref"],
            checkpoint_ref=row["checkpoint_ref"],
            event_ids=tuple(json.loads(row["event_ids_json"])),
            tool_call_ids=tuple(json.loads(row["tool_call_ids_json"])),
            approval_ids=tuple(json.loads(row["approval_ids_json"])),
            input_tokens=row["input_tokens"],
            output_tokens=row["output_tokens"],
            reasoning_tokens=row["reasoning_tokens"],
            cost_usd=row["cost_usd"],
            latency_ms=row["latency_ms"],
            receipt_hash=row["receipt_hash"],
            created_at=row["created_at"],
            error_code=TemplateErrorCode(row["error_code"])
            if row["error_code"]
            else None,
        )
        if receipt.request_hash != request["request_hash"]:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime receipt belongs to a different request checksum.",
            )
        expected_hash = canonical_json_sha256(
            {
                "runtime_receipt_id": receipt.runtime_receipt_id,
                "runtime_request_id": receipt.runtime_request_id,
                "request_hash": receipt.request_hash,
                "revision": receipt.revision,
                "previous_receipt_hash": receipt.previous_receipt_hash,
                "state": receipt.state.value,
                "provider": receipt.provider,
                "model": receipt.model,
                "upstream_version": receipt.upstream_version,
                "output_schema_version": receipt.output_schema_version,
                "output_ref": receipt.output_ref,
                "checkpoint_ref": receipt.checkpoint_ref,
                "event_ids": list(receipt.event_ids),
                "tool_call_ids": list(receipt.tool_call_ids),
                "approval_ids": list(receipt.approval_ids),
                "input_tokens": receipt.input_tokens,
                "output_tokens": receipt.output_tokens,
                "reasoning_tokens": receipt.reasoning_tokens,
                "cost_usd": receipt.cost_usd,
                "latency_ms": receipt.latency_ms,
                "error_code": receipt.error_code.value if receipt.error_code else None,
                "created_at": receipt.created_at,
            }
        )
        if expected_hash != receipt.receipt_hash:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime receipt checksum verification failed.",
            )
        return receipt

    def _verify_receipt_chain(self, runtime_request_id: str) -> None:
        rows = self.conn.execute(
            """SELECT * FROM template_runtime_receipts_v1
               WHERE runtime_request_id=? ORDER BY revision""",
            (runtime_request_id,),
        ).fetchall()
        previous_hash: str | None = None
        for expected_revision, row in enumerate(rows, 1):
            if (
                int(row["revision"]) != expected_revision
                or row["previous_receipt_hash"] != previous_hash
            ):
                raise TemplatePlatformError(
                    TemplateErrorCode.RECEIPT_INVALID,
                    "Runtime receipt chain ordering verification failed.",
                )
            receipt = self._receipt_from_row(row)
            previous_hash = receipt.receipt_hash

    def _backfill_receipt_chain(self) -> None:
        request_ids = [
            row[0]
            for row in self.conn.execute(
                "SELECT DISTINCT runtime_request_id FROM template_runtime_receipts_v1"
            ).fetchall()
        ]
        for runtime_request_id in request_ids:
            previous_hash: str | None = None
            rows = self.conn.execute(
                """SELECT * FROM template_runtime_receipts_v1
                   WHERE runtime_request_id=? ORDER BY revision,created_at,runtime_receipt_id""",
                (runtime_request_id,),
            ).fetchall()
            for revision, row in enumerate(rows, 1):
                receipt = RuntimeReceipt(
                    runtime_receipt_id=row["runtime_receipt_id"],
                    runtime_request_id=row["runtime_request_id"],
                    request_hash=row["request_hash"],
                    revision=revision,
                    previous_receipt_hash=previous_hash,
                    state=RuntimeState(row["state"]),
                    provider=row["provider"], model=row["model"],
                    upstream_version=row["upstream_version"],
                    output_schema_version=row["output_schema_version"],
                    output_ref=row["output_ref"], checkpoint_ref=row["checkpoint_ref"],
                    event_ids=tuple(json.loads(row["event_ids_json"])),
                    tool_call_ids=tuple(json.loads(row["tool_call_ids_json"])),
                    approval_ids=tuple(json.loads(row["approval_ids_json"])),
                    input_tokens=row["input_tokens"], output_tokens=row["output_tokens"],
                    reasoning_tokens=row["reasoning_tokens"], cost_usd=row["cost_usd"],
                    latency_ms=row["latency_ms"], receipt_hash="",
                    created_at=row["created_at"],
                    error_code=TemplateErrorCode(row["error_code"]) if row["error_code"] else None,
                )
                payload = asdict(receipt)
                payload["state"] = receipt.state.value
                payload["event_ids"] = list(receipt.event_ids)
                payload["tool_call_ids"] = list(receipt.tool_call_ids)
                payload["approval_ids"] = list(receipt.approval_ids)
                payload["error_code"] = receipt.error_code.value if receipt.error_code else None
                payload.pop("receipt_hash")
                receipt_hash = canonical_json_sha256(payload)
                self.conn.execute(
                    """UPDATE template_runtime_receipts_v1
                       SET revision=?,previous_receipt_hash=?,receipt_hash=?
                       WHERE runtime_receipt_id=?""",
                    (revision, previous_hash, receipt_hash, row["runtime_receipt_id"]),
                )
                previous_hash = receipt_hash

    def _require_core_authority_argument(
        self, prepared_action: Mapping[str, Any] | None
    ) -> None:
        tables = {
            row[0]
            for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('approvals','prepared_actions')"
            )
        }
        if tables and tables != {"approvals", "prepared_actions"}:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Core runtime authority store is incomplete.",
            )
        if tables and prepared_action is None:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Runtime resume requires current Core PreparedAction authority.",
            )

    def _consume_core_prepared_action(
        self,
        request: sqlite3.Row,
        prepared_action: Mapping[str, Any],
        *,
        approval_id: str,
    ) -> None:
        action_id = str(prepared_action.get("action_id") or "")
        current = self.conn.execute(
            "SELECT * FROM prepared_actions WHERE action_id=?", (action_id,)
        ).fetchone()
        expected = {
            "approval_id": approval_id,
            "workspace_id": request["workspace_id"],
            "run_id": request["run_id"],
            "requested_by_agent_id": request["agent_id"],
            "action_type": "template_runtime.resume",
            "target_resource": request["runtime_request_id"],
            "action_hash": request["pending_action_hash"],
            "status": "approved",
        }
        if not current or not set(expected).issubset(current.keys()) or any(
            current[key] != value for key, value in expected.items()
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Core PreparedAction changed before runtime resume.",
            )
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(prepared_actions)")}
        assignments = ["status='consumed'"]
        values: list[Any] = []
        if "consumed_at" in columns:
            assignments.append("consumed_at=?")
            values.append(_utc_now())
        if "provider_side_effect_id" in columns:
            assignments.append("provider_side_effect_id=?")
            values.append(f"runtime:{request['runtime_request_id']}")
        changed = self.conn.execute(
            f"UPDATE prepared_actions SET {','.join(assignments)} WHERE action_id=? AND status='approved'",
            (*values, action_id),
        ).rowcount
        if changed != 1:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Core PreparedAction was already consumed or revoked.",
            )

    def _set_state(self, runtime_request_id: str, state: RuntimeState) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE template_runtime_requests_v1 SET state=?,updated_at=? WHERE runtime_request_id=?",
                (state.value, _utc_now(), runtime_request_id),
            )

    def _require_output_artifact(
        self, request: sqlite3.Row, output_ref: str | None
    ) -> None:
        if not output_ref or not output_ref.startswith("artifact:"):
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Completed runtime output must be a Core Artifact reference.",
            )
        artifacts_table = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifacts'"
        ).fetchone()
        if not artifacts_table:
            return
        artifact_id = output_ref.removeprefix("artifact:")
        artifact = self.conn.execute(
            "SELECT 1 FROM artifacts WHERE artifact_id=? AND run_id=?",
            (artifact_id, request["run_id"]),
        ).fetchone()
        if not artifact:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Completed runtime output Artifact is missing or belongs to another Run.",
            )

    def _require_ready(self) -> None:
        if self.health()["status"] != "ready":
            raise TemplatePlatformError(
                TemplateErrorCode.RUNTIME_UNAVAILABLE,
                "Pinned openJiuwen runtime is unavailable.",
                details={"health": self.health()},
            )

    def _request_row(self, runtime_request_id: str) -> sqlite3.Row:
        row = self.conn.execute(
            "SELECT * FROM template_runtime_requests_v1 WHERE runtime_request_id=?",
            (runtime_request_id,),
        ).fetchone()
        if not row:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE, "Runtime request was not found."
            )
        return row

    @staticmethod
    def _validate_request(request: RuntimeRequest) -> None:
        required = {
            "runtime_request_id": request.runtime_request_id,
            "workspace_id": request.workspace_id,
            "project_id": request.project_id,
            "template_id": request.template_id,
            "run_id": request.run_id,
            "agent_id": request.agent_id,
            "provider": request.provider,
            "model": request.model,
            "idempotency_key": request.idempotency_key,
            "input_ref": request.input_ref,
        }
        missing = [name for name, value in required.items() if not value]
        invalid_identifiers = [
            name
            for name, value in required.items()
            if name != "input_ref"
            and isinstance(value, str)
            and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", value)
        ]
        if (
            missing
            or invalid_identifiers
            or not re.fullmatch(r"[0-9a-f]{64}", request.policy_hash)
            or not re.fullmatch(r"artifact:[A-Za-z0-9_.:-]{1,200}", request.input_ref)
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE,
                "Runtime request is incomplete or contains invalid bounded references.",
                details={
                    "missing": missing,
                    "invalid_identifiers": invalid_identifiers,
                    "policy_hash_valid": bool(
                        re.fullmatch(r"[0-9a-f]{64}", request.policy_hash)
                    ),
                    "input_ref_valid": bool(
                        re.fullmatch(
                            r"artifact:[A-Za-z0-9_.:-]{1,200}", request.input_ref
                        )
                    ),
                },
            )

    @staticmethod
    def _request_hash(request: RuntimeRequest | Mapping[str, Any]) -> str:
        row_like = isinstance(request, Mapping) or isinstance(request, sqlite3.Row)

        def value(name: str) -> Any:
            if row_like:
                return request[name]
            return getattr(request, name)

        return canonical_json_sha256(
            {
                name: value(name)
                for name in (
                    "runtime_request_id",
                    "workspace_id",
                    "project_id",
                    "template_id",
                    "profile_id",
                    "run_id",
                    "agent_id",
                    "team_id",
                    "provider",
                    "model",
                    "policy_hash",
                    "idempotency_key",
                    "input_ref",
                )
            }
            | {
                "checkpoint_ref": value("initial_checkpoint_ref")
                if row_like
                else request.checkpoint_ref
            }
        )

    @staticmethod
    def _safe_provider_result(result: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(result, Mapping):
            raise TemplatePlatformError(
                TemplateErrorCode.RUNTIME_DEGRADED,
                "Runtime provider returned a non-object result.",
            )
        forbidden = {
            "prompt",
            "raw_prompt",
            "response",
            "raw_response",
            "secret",
            "token",
            "credentials",
        }
        leaked: set[str] = set()

        def inspect(value: Any, path: str = "result") -> None:
            if isinstance(value, Mapping):
                for key, nested in value.items():
                    normalized = str(key).lower()
                    if normalized in forbidden or any(
                        marker in normalized
                        for marker in ("password", "api_key", "private_key", "access_token", "refresh_token")
                    ):
                        leaked.add(f"{path}.{key}")
                    inspect(nested, f"{path}.{key}")
            elif isinstance(value, (list, tuple)):
                for index, nested in enumerate(value):
                    inspect(nested, f"{path}[{index}]")

        inspect(result)
        if leaked:
            raise TemplatePlatformError(
                TemplateErrorCode.RUNTIME_DEGRADED,
                "Runtime provider attempted to return forbidden raw fields.",
                details={"forbidden_fields": sorted(leaked)},
            )
        return dict(result)

    @staticmethod
    def _runtime_state(result: Mapping[str, Any], default: RuntimeState) -> RuntimeState:
        try:
            return RuntimeState(result.get("state", default.value))
        except (TypeError, ValueError) as exc:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime provider returned an unknown state.",
            ) from exc

    @staticmethod
    def _bounded_ids(value: Any, field: str) -> tuple[str, ...]:
        if not isinstance(value, (list, tuple)) or len(value) > 256:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                f"Runtime receipt {field} must be a bounded reference list.",
            )
        values = tuple(value)
        if any(
            not isinstance(item, str)
            or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", item)
            for item in values
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                f"Runtime receipt {field} contains an invalid reference.",
            )
        return values

    @staticmethod
    def _bounded_reference(
        value: Any, field: str, *, allow_opaque: bool = False
    ) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value or len(value) > 1024:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                f"Runtime receipt {field} is invalid.",
            )
        if any(character.isspace() or ord(character) < 32 for character in value):
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                f"Runtime receipt {field} contains unsafe characters.",
            )
        if not allow_opaque and not re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*:.+", value):
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                f"Runtime receipt {field} must be a typed reference.",
            )
        return value

    @staticmethod
    def _bounded_integer(value: Any, field: str, maximum: int) -> int:
        if isinstance(value, bool):
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID, f"Runtime receipt {field} is invalid."
            )
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID, f"Runtime receipt {field} is invalid."
            ) from exc
        if number < 0 or number > maximum:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                f"Runtime receipt {field} exceeds its bounded range.",
            )
        return number

    @staticmethod
    def _bounded_number(value: Any, field: str, maximum: float) -> float:
        if isinstance(value, bool):
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID, f"Runtime receipt {field} is invalid."
            )
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID, f"Runtime receipt {field} is invalid."
            ) from exc
        if not math.isfinite(number) or number < 0 or number > maximum:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                f"Runtime receipt {field} exceeds its bounded range.",
            )
        return number

    @staticmethod
    def _installed_version() -> str | None:
        if importlib.util.find_spec("openjiuwen") is None:
            return None
        try:
            return importlib.metadata.version(OPENJIUWEN_DISTRIBUTION)
        except importlib.metadata.PackageNotFoundError:
            return None


__all__ = [
    "OPENJIUWEN_DISTRIBUTION",
    "OPENJIUWEN_PINNED_VERSION",
    "OPENJIUWEN_REQUIRED_PYTHON",
    "OPENJIUWEN_SOURCE_COMMIT",
    "OPENJIUWEN_SOURCE_TAG",
    "OPENJIUWEN_SOURCE_TAG_OBJECT",
    "OpenJiuwenRuntimeService",
    "RUNTIME_SCHEMA_SQL",
    "RuntimeProvider",
]
