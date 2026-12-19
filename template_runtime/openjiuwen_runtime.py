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
OPENJIUWEN_GATEWAY_CAPABILITY_SCHEMA = "openjiuwen-gateway-capabilities/v1"
OPENJIUWEN_RUNTIME_CONTRACT_VERSION = "openjiuwen-runtime/v1"
OPENJIUWEN_REQUIRED_GATEWAY_CAPABILITIES = frozenset({
    "start_intent_token",
    "start_reconcile",
    "interrupt_intent_token",
    "interrupt_reconcile",
    "resume_intent_token",
    "resume_reconcile",
    "cancel_intent_token",
    "cancel_reconcile",
})


class RuntimeProvider(Protocol):
    def capabilities(self) -> Mapping[str, Any]: ...

    def start(self, request: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def interrupt(
        self, runtime_request_id: str, reason: str, interrupt_intent_token: str
    ) -> Mapping[str, Any]: ...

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
        start_intent_token: str | None = None,
        interrupt_intent_token: str | None = None,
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
    expected_output_schema_json TEXT NOT NULL DEFAULT '{"type":"object"}',
    expected_output_schema_version TEXT NOT NULL DEFAULT 'template-runtime-output/v1',
    hash_contract_version TEXT NOT NULL DEFAULT 'runtime-request/v2',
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
    expected_output_schema_json TEXT NOT NULL DEFAULT '{"type":"object"}',
    hash_contract_version TEXT NOT NULL DEFAULT 'runtime-receipt/v2',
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
    prepared_action_id TEXT NOT NULL,
    intent_contract_version TEXT NOT NULL DEFAULT 'runtime-resume-intent/v2',
    status TEXT NOT NULL,
    owner_token TEXT,
    owner_lease_expires_at TEXT,
    desired_operation TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(runtime_request_id) REFERENCES template_runtime_requests_v1(runtime_request_id)
);

CREATE TABLE IF NOT EXISTS template_runtime_start_intents_v1 (
    start_intent_token TEXT PRIMARY KEY,
    runtime_request_id TEXT NOT NULL UNIQUE,
    request_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    owner_token TEXT,
    owner_lease_expires_at TEXT,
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

CREATE TABLE IF NOT EXISTS template_runtime_interrupt_intents_v1 (
    interrupt_intent_token TEXT PRIMARY KEY,
    runtime_request_id TEXT NOT NULL UNIQUE,
    request_hash TEXT NOT NULL,
    reason_hash TEXT NOT NULL,
    source_state TEXT NOT NULL CHECK(source_state='running'),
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
        start_authority_validator: Callable[..., None] | None = None,
        resume_authority_validator: Callable[..., None] | None = None,
    ) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.provider = provider
        self.version_probe = version_probe or self._installed_version
        self.python_version_probe = python_version_probe or (
            lambda: (sys.version_info.major, sys.version_info.minor)
        )
        self.start_authority_validator = start_authority_validator
        self.resume_authority_validator = resume_authority_validator

    def initialize(self) -> None:
        with self.conn:
            self.conn.executescript(RUNTIME_SCHEMA_SQL)
            interrupt_columns = {
                row["name"] for row in self.conn.execute(
                    "PRAGMA table_info(template_runtime_interrupt_intents_v1)"
                ).fetchall()
            }
            if "source_state" not in interrupt_columns:
                self.conn.execute(
                    """ALTER TABLE template_runtime_interrupt_intents_v1
                       ADD COLUMN source_state TEXT NOT NULL DEFAULT 'running'
                       CHECK(source_state='running')"""
                )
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
            resume_authority_upgrade = "prepared_action_id" not in columns
            if resume_authority_upgrade:
                self.conn.execute(
                    """ALTER TABLE template_runtime_resume_intents_v1
                       ADD COLUMN prepared_action_id TEXT"""
                )
                core_tables = {
                    row[0]
                    for row in self.conn.execute(
                        """SELECT name FROM sqlite_master WHERE type='table'
                           AND name IN ('approvals','prepared_actions')"""
                    )
                }
                prepared_columns = (
                    {
                        row["name"]
                        for row in self.conn.execute(
                            "PRAGMA table_info(prepared_actions)"
                        )
                    }
                    if "prepared_actions" in core_tables
                    else set()
                )
                if core_tables == {"approvals", "prepared_actions"} and {
                    "action_id", "approval_id", "action_type", "target_resource",
                    "action_hash",
                }.issubset(prepared_columns):
                    self.conn.execute(
                        """UPDATE template_runtime_resume_intents_v1 AS intent
                           SET prepared_action_id=(
                               SELECT MIN(pa.action_id) FROM prepared_actions AS pa
                               WHERE pa.approval_id=intent.approval_id
                                 AND pa.action_type='template_runtime.resume'
                                 AND pa.target_resource=intent.runtime_request_id
                                 AND pa.action_hash=intent.action_hash
                               HAVING COUNT(*)=1
                           )
                           WHERE prepared_action_id IS NULL"""
                    )
            resume_contract_upgrade = "intent_contract_version" not in columns
            if resume_contract_upgrade:
                self.conn.execute(
                    """ALTER TABLE template_runtime_resume_intents_v1
                       ADD COLUMN intent_contract_version TEXT NOT NULL
                       DEFAULT 'runtime-resume-intent/v1'"""
                )
                for intent in self.conn.execute(
                    "SELECT * FROM template_runtime_resume_intents_v1"
                ).fetchall():
                    base_payload = {
                        "operation": "resume",
                        "runtime_request_id": intent["runtime_request_id"],
                        "request_hash": intent["request_hash"],
                        "checkpoint_ref": intent["checkpoint_ref"],
                        "action_hash": intent["action_hash"],
                        "approval_id": intent["approval_id"],
                    }
                    legacy_token = canonical_json_sha256(base_payload)
                    v2_token = canonical_json_sha256(
                        {
                            **base_payload,
                            "prepared_action_id": intent["prepared_action_id"],
                        }
                    ) if intent["prepared_action_id"] else ""
                    detected_contract = (
                        "runtime-resume-intent/v2"
                        if intent["resume_intent_token"] == v2_token
                        else "runtime-resume-intent/v1"
                        if intent["resume_intent_token"] == legacy_token
                        else "runtime-resume-intent/invalid"
                    )
                    self.conn.execute(
                        """UPDATE template_runtime_resume_intents_v1
                           SET intent_contract_version=? WHERE resume_intent_token=?""",
                        (detected_contract, intent["resume_intent_token"]),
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
            request_schema_upgrade = "expected_output_schema_json" not in request_columns
            if request_schema_upgrade:
                self.conn.execute(
                    """ALTER TABLE template_runtime_requests_v1
                       ADD COLUMN expected_output_schema_json TEXT NOT NULL
                       DEFAULT '{"type":"object"}'"""
                )
            if "hash_contract_version" not in request_columns:
                self.conn.execute(
                    """ALTER TABLE template_runtime_requests_v1
                       ADD COLUMN hash_contract_version TEXT NOT NULL
                       DEFAULT 'runtime-request/v1'"""
                )
            if "expected_output_schema_version" not in request_columns:
                self.conn.execute(
                    """ALTER TABLE template_runtime_requests_v1
                       ADD COLUMN expected_output_schema_version TEXT NOT NULL
                       DEFAULT 'template-runtime-output/v1'"""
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
            receipt_schema_upgrade = "expected_output_schema_json" not in receipt_columns
            if receipt_schema_upgrade:
                self.conn.execute(
                    """ALTER TABLE template_runtime_receipts_v1
                       ADD COLUMN expected_output_schema_json TEXT NOT NULL
                       DEFAULT '{"type":"object"}'"""
                )
            if "hash_contract_version" not in receipt_columns:
                self.conn.execute(
                    """ALTER TABLE template_runtime_receipts_v1
                       ADD COLUMN hash_contract_version TEXT NOT NULL
                       DEFAULT 'runtime-receipt/v1'"""
                )
            receipt_chain_upgrade = "previous_receipt_hash" not in receipt_columns
            if receipt_chain_upgrade:
                self.conn.execute(
                    "ALTER TABLE template_runtime_receipts_v1 ADD COLUMN previous_receipt_hash TEXT"
                )
            if receipt_chain_upgrade:
                self._backfill_receipt_chain()

    def health(self) -> dict[str, Any]:
        python_version = self.python_version_probe()
        python_compatible = (3, 11) <= python_version < (3, 14)
        installed_version = self.version_probe()
        exact_version = installed_version == OPENJIUWEN_PINNED_VERSION
        provider_configured = self.provider is not None
        provider_ready = False
        provider_probe_state = "unconfigured"
        remote_version: str | None = None
        reasons = []
        if not python_compatible:
            reasons.append("python_version_incompatible")
        if installed_version is None:
            reasons.append("dependency_not_installed")
        elif not exact_version:
            reasons.append("upstream_version_mismatch")
        if not provider_configured:
            reasons.append("provider_not_configured")
        else:
            probe = getattr(self.provider, "capabilities", None)
            if not callable(probe):
                provider_probe_state = "unsupported"
                reasons.append("provider_capability_probe_unsupported")
            else:
                try:
                    capabilities = probe()
                except Exception:
                    provider_probe_state = "failed"
                    reasons.append("provider_capability_probe_failed")
                else:
                    provider_probe_state, provider_reasons, remote_version = (
                        self._validate_provider_capabilities(capabilities)
                    )
                    reasons.extend(provider_reasons)
                    provider_ready = not provider_reasons
        local_unavailable = (
            not python_compatible
            or not exact_version
            or not provider_configured
            or provider_probe_state in {"unsupported", "invalid"}
        )
        status = (
            "ready"
            if not reasons
            else "degraded"
            if provider_probe_state == "failed" and not local_unavailable
            else "unavailable"
        )
        return {
            "status": status,
            "contract_version": OPENJIUWEN_RUNTIME_CONTRACT_VERSION,
            "distribution": OPENJIUWEN_DISTRIBUTION,
            "pinned_version": OPENJIUWEN_PINNED_VERSION,
            "installed_version": installed_version,
            "source_tag": OPENJIUWEN_SOURCE_TAG,
            "source_tag_object": OPENJIUWEN_SOURCE_TAG_OBJECT,
            "source_commit": OPENJIUWEN_SOURCE_COMMIT,
            "python_requirement": OPENJIUWEN_REQUIRED_PYTHON,
            "python_version": ".".join(str(part) for part in python_version),
            "python_compatible": python_compatible,
            "provider_configured": provider_configured,
            "provider_ready": provider_ready,
            "provider_capability_probe": {
                "state": provider_probe_state,
                "method": "GET",
                "read_only": True,
            },
            "remote_openjiuwen_version": remote_version,
            "reasons": reasons,
            "false_success": False,
            "raw_prompt_response_storage": False,
        }

    @staticmethod
    def _validate_provider_capabilities(
        observed: Any,
    ) -> tuple[str, list[str], str | None]:
        expected_fields = {
            "schema_version",
            "status",
            "runtime_contract_version",
            "openjiuwen_version",
            "capabilities",
            "read_only_probe",
        }
        if not isinstance(observed, Mapping) or set(observed) != expected_fields:
            return "invalid", ["provider_capability_document_invalid"], None
        raw_remote_version = observed.get("openjiuwen_version")
        remote_version = (
            raw_remote_version
            if isinstance(raw_remote_version, str)
            and re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,63}", raw_remote_version)
            else None
        )
        reasons: list[str] = []
        if observed.get("schema_version") != OPENJIUWEN_GATEWAY_CAPABILITY_SCHEMA:
            reasons.append("provider_capability_contract_mismatch")
        if observed.get("status") != "ready":
            reasons.append("provider_not_ready")
        if observed.get("runtime_contract_version") != OPENJIUWEN_RUNTIME_CONTRACT_VERSION:
            reasons.append("provider_runtime_contract_mismatch")
        if remote_version != OPENJIUWEN_PINNED_VERSION:
            reasons.append("provider_version_mismatch")
        if observed.get("read_only_probe") is not True:
            reasons.append("provider_probe_not_read_only")
        capabilities = observed.get("capabilities")
        if (
            not isinstance(capabilities, Mapping)
            or set(capabilities) != OPENJIUWEN_REQUIRED_GATEWAY_CAPABILITIES
            or any(capabilities.get(name) is not True for name in capabilities)
        ):
            reasons.append("provider_intent_capability_missing")
        return ("ready" if not reasons else "invalid"), reasons, remote_version

    def start(
        self,
        request: RuntimeRequest,
        *,
        core_dispatch_authority: Mapping[str, Any] | None = None,
    ) -> RuntimeReceipt:
        self._validate_request(request)
        request_hash = self._request_hash(request)
        owner_token = _new_id("rtowner")
        start_intent_token = canonical_json_sha256(
            {
                "operation": "start",
                "runtime_request_id": request.runtime_request_id,
                "request_hash": request_hash,
            }
        )
        ready = self.health()["status"] == "ready"
        if core_dispatch_authority is not None and not ready:
            raise TemplatePlatformError(
                TemplateErrorCode.RUNTIME_UNAVAILABLE,
                "Governed runtime dispatch requires a ready provider before authority consumption.",
            )
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            # Both the capability probe and writer-lock acquisition may block.
            # Authority expiry is evaluated only after the durable-consumption
            # transaction owns the writer lock.
            now = _utc_now()
            existing = self.conn.execute(
                """SELECT * FROM template_runtime_requests_v1
                   WHERE workspace_id=? AND idempotency_key=?""",
                (request.workspace_id, request.idempotency_key),
            ).fetchone()
            if existing:
                self._validate_start_replay(
                    existing, request, request_hash, start_intent_token
                )
                intent = self._start_intent(request.runtime_request_id)
                self.conn.commit()
                if intent and intent["status"] != "finalized":
                    return self._reconcile_start_intent(existing, intent)
                return self.latest_receipt(request.runtime_request_id)
            self.conn.execute(
                """INSERT INTO template_runtime_requests_v1(
                    runtime_request_id,workspace_id,project_id,template_id,profile_id,
                    run_id,agent_id,team_id,provider,model,policy_hash,idempotency_key,
                    input_ref,initial_checkpoint_ref,checkpoint_ref,expected_output_schema_json,
                    expected_output_schema_version,hash_contract_version,request_hash,
                    state,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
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
                    self._json_output_schema(request.expected_output_schema),
                    request.expected_output_schema_version,
                    "runtime-request/v2",
                    request_hash,
                    RuntimeState.PREPARED.value,
                    now,
                    now,
                ),
            )
            if core_dispatch_authority is not None:
                if not callable(self.start_authority_validator):
                    raise TemplatePlatformError(
                        TemplateErrorCode.APPROVAL_INVALID,
                        "Runtime dispatch Core authority validator is unavailable.",
                    )
                inserted = self.conn.execute(
                    """SELECT * FROM template_runtime_requests_v1
                       WHERE runtime_request_id=?""",
                    (request.runtime_request_id,),
                ).fetchone()
                self.start_authority_validator(
                    request=inserted,
                    start_intent_token=start_intent_token,
                    authority=dict(core_dispatch_authority),
                    consumed_at=now,
                )
            if ready:
                self.conn.execute(
                    """INSERT INTO template_runtime_start_intents_v1(
                           start_intent_token,runtime_request_id,request_hash,status,
                           owner_token,owner_lease_expires_at,created_at,updated_at
                       ) VALUES(?,?,?,'dispatched',?,?,?,?)""",
                    (
                        start_intent_token,
                        request.runtime_request_id,
                        request_hash,
                        owner_token,
                        self._owner_lease_deadline(),
                        now,
                        now,
                    ),
                )
                self._record_receipt(
                    request.runtime_request_id,
                    state=RuntimeState.STARTING,
                    commit=False,
                )
            else:
                self._record_receipt(
                    request.runtime_request_id,
                    state=RuntimeState.DEGRADED,
                    error_code=TemplateErrorCode.RUNTIME_UNAVAILABLE,
                    commit=False,
                )
            self.conn.commit()
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            raise TemplatePlatformError(
                TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                "Runtime start identity is already bound to another request.",
            ) from exc
        except Exception:
            self.conn.rollback()
            raise
        if not ready:
            return self.latest_receipt(request.runtime_request_id)
        try:
            payload = asdict(request)
            payload["expected_output_schema"] = self._validated_output_schema(
                request.expected_output_schema
            )
            payload["start_intent_token"] = start_intent_token
            result = self._safe_provider_result(self.provider.start(payload))
            self._require_start_intent_token(result, start_intent_token)
            state = self._runtime_state(result, RuntimeState.COMPLETED)
            if state == RuntimeState.COMPLETED and not result.get("output_ref"):
                raise TemplatePlatformError(
                    TemplateErrorCode.RECEIPT_INVALID,
                    "Completed runtime start omitted its output Artifact reference.",
                )
            return self._persist_owned_start_result(
                request.runtime_request_id,
                start_intent_token,
                owner_token,
                expected_status="dispatched",
                state=state,
                result=result,
            )
        except Exception:
            return self._persist_owned_start_uncertain(
                request.runtime_request_id,
                start_intent_token,
                owner_token,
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
        row = self._request_row(runtime_request_id)
        if not isinstance(reason, str) or not reason or len(reason) > 500:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime interrupt reason must be bounded and non-empty.",
            )
        reason_hash = canonical_json_sha256({"reason": reason})
        token = canonical_json_sha256(
            {
                "operation": "interrupt",
                "runtime_request_id": runtime_request_id,
                "request_hash": row["request_hash"],
                "reason_hash": reason_hash,
            }
        )
        now = _utc_now()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._request_row(runtime_request_id)
            existing_intent = self._interrupt_intent(runtime_request_id)
            if existing_intent is None and row["state"] != RuntimeState.RUNNING.value:
                raise TemplatePlatformError(
                    TemplateErrorCode.INVALID_STATE,
                    "Only a running runtime can be interrupted.",
                )
            if (
                existing_intent is not None
                and existing_intent["status"] != "finalized"
                and row["state"] not in {
                    RuntimeState.RUNNING.value,
                    RuntimeState.UNCERTAIN.value,
                }
            ):
                raise TemplatePlatformError(
                    TemplateErrorCode.INVALID_STATE,
                    "A pending interrupt cannot overwrite the current runtime state.",
                )
            self.conn.execute(
                """INSERT OR IGNORE INTO template_runtime_interrupt_intents_v1(
                       interrupt_intent_token,runtime_request_id,request_hash,reason_hash,
                       source_state,status,created_at,updated_at
                   ) VALUES(?,?,?,?,'running','queued',?,?)""",
                (token, runtime_request_id, row["request_hash"], reason_hash, now, now),
            )
            intent = self._interrupt_intent(runtime_request_id)
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        if (
            intent is None
            or intent["interrupt_intent_token"] != token
            or intent["request_hash"] != row["request_hash"]
            or intent["reason_hash"] != reason_hash
            or intent["source_state"] != RuntimeState.RUNNING.value
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                "Runtime interrupt replay differs from the durable intent.",
            )
        if intent["status"] == "finalized":
            return self.latest_receipt(runtime_request_id)
        if intent["status"] == "queued":
            return self._dispatch_interrupt(row, intent, reason)
        return self._reconcile_interrupt(row, intent, reason)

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
        if not approval_id:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_REQUIRED,
                "Runtime resume requires an MIS Approval reference.",
            )
        owner_token = _new_id("rtowner")
        now = _utc_now()
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            row = self._request_row(runtime_request_id)
            intent = self._resume_intent(runtime_request_id)
            if row["action_hash_consumed_at"] or intent:
                self._validate_resume_replay(
                    row,
                    intent,
                    checkpoint_ref,
                    action_hash,
                    approval_id,
                    core_prepared_action,
                )
                self.conn.commit()
                if intent["status"] in {
                    "accepted", "finalized", "cancelled", "cancel_reconciled"
                }:
                    receipt = self.latest_receipt(runtime_request_id)
                    if (
                        intent["status"] == "finalized"
                        and approval_id not in receipt.approval_ids
                    ):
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
            prepared_action_id = self._consume_core_resume_authority(
                row,
                core_prepared_action,
                approval_id=approval_id,
            )
            resume_intent_token = canonical_json_sha256(
                {
                    "operation": "resume",
                    "runtime_request_id": runtime_request_id,
                    "request_hash": row["request_hash"],
                    "checkpoint_ref": checkpoint_ref,
                    "action_hash": action_hash,
                    "approval_id": approval_id,
                    "prepared_action_id": prepared_action_id,
                }
            )
            changed = self.conn.execute(
                """UPDATE template_runtime_requests_v1 SET state=?,
                   action_hash_consumed_at=?,updated_at=? WHERE runtime_request_id=?""",
                (
                    RuntimeState.RESUMING.value,
                    now,
                    now,
                    runtime_request_id,
                ),
            ).rowcount
            if changed != 1:
                raise TemplatePlatformError(
                    TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                    "Runtime resume state changed before intent persistence.",
                )
            self.conn.execute(
                """INSERT INTO template_runtime_resume_intents_v1(
                    resume_intent_token,runtime_request_id,request_hash,checkpoint_ref,action_hash,
                    approval_id,prepared_action_id,intent_contract_version,status,owner_token,
                    owner_lease_expires_at,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,'runtime-resume-intent/v2','dispatched',?,?,?,?)""",
                (
                    resume_intent_token,
                    runtime_request_id,
                    row["request_hash"],
                    checkpoint_ref,
                    action_hash,
                    approval_id,
                    prepared_action_id,
                    owner_token,
                    self._owner_lease_deadline(),
                    now,
                    now,
                ),
            )
            self._record_receipt(
                runtime_request_id,
                state=RuntimeState.RESUMING,
                result={"approval_ids": [approval_id]},
                commit=False,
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
            if result.get("resume_intent_status") == "not_found" or state in {
                RuntimeState.UNCERTAIN,
                RuntimeState.RECONCILING,
                RuntimeState.RESUMING,
                RuntimeState.DEGRADED,
            }:
                return self._persist_owned_resume_failure(
                    runtime_request_id,
                    resume_intent_token,
                    owner_token,
                    expected_status="dispatched",
                    approval_id=approval_id,
                )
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
                final_intent_status=(
                    "finalized"
                    if state in {
                        RuntimeState.COMPLETED, RuntimeState.FAILED,
                        RuntimeState.CANCELLED,
                    }
                    else "accepted"
                ),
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
        start_intent = self._start_intent(runtime_request_id)
        later_control_exists = any((
            self._interrupt_intent(runtime_request_id),
            self._resume_intent(runtime_request_id),
            self._cancel_intent(runtime_request_id),
        ))
        if (
            start_intent
            and start_intent["status"] != "finalized"
            and not (
                start_intent["status"] == "accepted" and later_control_exists
            )
        ):
            return self._reconcile_start_intent(row, start_intent)
        interrupt_intent = self._interrupt_intent(runtime_request_id)
        if interrupt_intent and interrupt_intent["status"] != "finalized":
            if row["state"] not in {
                RuntimeState.RUNNING.value,
                RuntimeState.UNCERTAIN.value,
            }:
                return self.latest_receipt(runtime_request_id)
            return self._reconcile_interrupt(row, interrupt_intent, None)
        intent = self._resume_intent(runtime_request_id)
        if intent:
            if intent["status"] in {
                "finalized", "cancelled", "cancel_reconciled"
            } and row["state"] in {
                RuntimeState.COMPLETED.value,
                RuntimeState.FAILED.value,
                RuntimeState.CANCELLED.value,
            }:
                return self.latest_receipt(runtime_request_id)
            if intent["status"] not in {"cancelled", "cancel_reconciled"}:
                return self._reconcile_resume_intent(row, intent)
        cancel_intent = self._cancel_intent(runtime_request_id)
        if cancel_intent and cancel_intent["status"] != "finalized":
            return self._reconcile_direct_cancel(row, cancel_intent)
        try:
            result = self._safe_provider_result(
                self.provider.reconcile(runtime_request_id)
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

    def _start_intent(self, runtime_request_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM template_runtime_start_intents_v1 WHERE runtime_request_id=?",
            (runtime_request_id,),
        ).fetchone()

    def _interrupt_intent(self, runtime_request_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM template_runtime_interrupt_intents_v1 WHERE runtime_request_id=?",
            (runtime_request_id,),
        ).fetchone()

    @staticmethod
    def _require_interrupt_intent_token(
        result: Mapping[str, Any], interrupt_intent_token: str
    ) -> None:
        if result.get("interrupt_intent_token") != interrupt_intent_token:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime provider receipt does not bind the durable interrupt intent.",
            )

    def _dispatch_interrupt(
        self, row: sqlite3.Row, intent: sqlite3.Row, reason: str
    ) -> RuntimeReceipt:
        token = intent["interrupt_intent_token"]
        self._validate_interrupt_intent(row, intent)
        owner_token = _new_id("rtowner")
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            current = self._request_row(row["runtime_request_id"])
            if (
                current["request_hash"] != row["request_hash"]
                or current["state"] != RuntimeState.RUNNING.value
            ):
                raise TemplatePlatformError(
                    TemplateErrorCode.INVALID_STATE,
                    "Runtime is no longer eligible for interrupt dispatch.",
                )
            claimed = self.conn.execute(
                """UPDATE template_runtime_interrupt_intents_v1
                   SET status='dispatched',owner_token=?,owner_lease_expires_at=?,updated_at=?
                   WHERE interrupt_intent_token=? AND status='queued'""",
                (owner_token, self._owner_lease_deadline(), _utc_now(), token),
            ).rowcount
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        if claimed != 1:
            return self.latest_receipt(row["runtime_request_id"])
        try:
            result = self._safe_provider_result(
                self.provider.interrupt(row["runtime_request_id"], reason, token)
            )
            self._require_interrupt_intent_token(result, token)
            return self._finalize_interrupt(row, token, owner_token, result)
        except Exception:
            return self._mark_interrupt_uncertain(row, token, owner_token, "dispatched")

    def _reconcile_interrupt(
        self, row: sqlite3.Row, intent: sqlite3.Row, reason: str | None
    ) -> RuntimeReceipt:
        token = intent["interrupt_intent_token"]
        self._validate_interrupt_intent(row, intent)
        owner_token = _new_id("rtowner")
        now = _utc_now()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            current = self._request_row(row["runtime_request_id"])
            if (
                current["request_hash"] != row["request_hash"]
                or current["state"] not in {
                    RuntimeState.RUNNING.value,
                    RuntimeState.UNCERTAIN.value,
                }
            ):
                raise TemplatePlatformError(
                    TemplateErrorCode.INVALID_STATE,
                    "Runtime is no longer eligible for interrupt reconciliation.",
                )
            claimed = self.conn.execute(
                """UPDATE template_runtime_interrupt_intents_v1
                   SET status='reconciling',owner_token=?,owner_lease_expires_at=?,updated_at=?
                   WHERE interrupt_intent_token=? AND (
                       status='uncertain' OR (
                           status IN ('dispatched','reconciling') AND
                           (owner_token IS NULL OR owner_lease_expires_at<=?)
                       )
                   )""",
                (owner_token, self._owner_lease_deadline(), now, token, now),
            ).rowcount
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        if claimed != 1:
            return self.latest_receipt(row["runtime_request_id"])
        try:
            result = self._safe_provider_result(
                self.provider.reconcile(
                    row["runtime_request_id"], interrupt_intent_token=token
                )
            )
            self._require_interrupt_intent_token(result, token)
            if result.get("interrupt_intent_status") == "not_found":
                return self._mark_interrupt_uncertain(
                    row, token, owner_token, "reconciling"
                )
            return self._finalize_interrupt(row, token, owner_token, result)
        except Exception:
            return self._mark_interrupt_uncertain(
                row, token, owner_token, "reconciling"
            )

    def _mark_interrupt_uncertain(
        self,
        row: sqlite3.Row,
        token: str,
        owner_token: str,
        expected_status: str,
    ) -> RuntimeReceipt:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            current = self._request_row(row["runtime_request_id"])
            if (
                current["request_hash"] != row["request_hash"]
                or current["state"] != row["state"]
                or current["state"] not in {
                    RuntimeState.RUNNING.value,
                    RuntimeState.UNCERTAIN.value,
                }
            ):
                self.conn.execute(
                    """UPDATE template_runtime_interrupt_intents_v1
                       SET status='uncertain',owner_token=NULL,
                           owner_lease_expires_at=NULL,updated_at=?
                       WHERE interrupt_intent_token=? AND status=? AND owner_token=?""",
                    (_utc_now(), token, expected_status, owner_token),
                )
                self.conn.commit()
                return self.latest_receipt(row["runtime_request_id"])
            changed = self.conn.execute(
                """UPDATE template_runtime_interrupt_intents_v1
                   SET status='uncertain',owner_token=NULL,
                       owner_lease_expires_at=NULL,updated_at=?
                   WHERE interrupt_intent_token=? AND status=? AND owner_token=?""",
                (_utc_now(), token, expected_status, owner_token),
            ).rowcount
            if changed != 1:
                self.conn.rollback()
                return self.latest_receipt(row["runtime_request_id"])
            receipt = self._record_receipt(
                row["runtime_request_id"], state=RuntimeState.UNCERTAIN,
                error_code=TemplateErrorCode.RUNTIME_DEGRADED, commit=False,
            )
            self.conn.commit()
            return receipt
        except Exception:
            self.conn.rollback()
            raise

    @staticmethod
    def _validate_interrupt_intent(row: sqlite3.Row, intent: sqlite3.Row) -> None:
        expected = canonical_json_sha256(
            {
                "operation": "interrupt",
                "runtime_request_id": row["runtime_request_id"],
                "request_hash": row["request_hash"],
                "reason_hash": intent["reason_hash"],
            }
        )
        if (
            intent["runtime_request_id"] != row["runtime_request_id"]
            or intent["request_hash"] != row["request_hash"]
            or intent["interrupt_intent_token"] != expected
            or intent["source_state"] != RuntimeState.RUNNING.value
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime interrupt intent checksum verification failed.",
            )

    def _finalize_interrupt(
        self,
        row: sqlite3.Row,
        token: str,
        owner_token: str,
        result: Mapping[str, Any],
    ) -> RuntimeReceipt:
        checkpoint_ref = self._bounded_reference(
            result.get("checkpoint_ref"), "checkpoint_ref", allow_opaque=True
        )
        state = self._runtime_state(result, RuntimeState.INTERRUPTED)
        if state != RuntimeState.INTERRUPTED or not checkpoint_ref:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime interrupt requires an interrupted state and checkpoint reference.",
            )
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            current = self.conn.execute(
                "SELECT * FROM template_runtime_requests_v1 WHERE runtime_request_id=?",
                (row["runtime_request_id"],),
            ).fetchone()
            if (
                current is None
                or current["request_hash"] != row["request_hash"]
                or current["state"] != row["state"]
                or row["state"] not in {
                    RuntimeState.RUNNING.value,
                    RuntimeState.UNCERTAIN.value,
                }
            ):
                raise TemplatePlatformError(
                    TemplateErrorCode.INVALID_STATE,
                    "Runtime state changed before interrupt finalization.",
                )
            changed = self.conn.execute(
                """UPDATE template_runtime_interrupt_intents_v1
                   SET status='finalized',owner_token=NULL,
                       owner_lease_expires_at=NULL,updated_at=?
                   WHERE interrupt_intent_token=? AND owner_token=?
                     AND status IN ('dispatched','reconciling')""",
                (_utc_now(), token, owner_token),
            ).rowcount
            if changed != 1:
                self.conn.rollback()
                return self.latest_receipt(row["runtime_request_id"])
            changed = self.conn.execute(
                """UPDATE template_runtime_requests_v1
                   SET checkpoint_ref=?,updated_at=?
                   WHERE runtime_request_id=? AND state=?""",
                (
                    checkpoint_ref, _utc_now(), row["runtime_request_id"],
                    row["state"],
                ),
            ).rowcount
            if changed != 1:
                raise TemplatePlatformError(
                    TemplateErrorCode.INVALID_STATE,
                    "Runtime state changed before interrupt finalization.",
                )
            receipt = self._record_receipt(
                row["runtime_request_id"], state=RuntimeState.INTERRUPTED,
                result=result, commit=False,
            )
            self.conn.commit()
            return receipt
        except Exception:
            self.conn.rollback()
            raise

    def _validate_start_replay(
        self,
        row: sqlite3.Row,
        request: RuntimeRequest,
        request_hash: str,
        start_intent_token: str,
    ) -> None:
        intent = self._start_intent(request.runtime_request_id)
        contract = self._row_hash_contract(row, "runtime-request/v1")
        if contract == "runtime-request/v1":
            expected_hash = self._legacy_request_hash(request)
            compatible_schema = (
                self._validated_output_schema(request.expected_output_schema)
                == {"type": "object"}
                and request.expected_output_schema_version
                == "template-runtime-output/v1"
            )
            expected_token = canonical_json_sha256(
                {
                    "operation": "start",
                    "runtime_request_id": request.runtime_request_id,
                    "request_hash": expected_hash,
                }
            )
        elif contract == "runtime-request/v2":
            expected_hash = request_hash
            compatible_schema = True
            expected_token = start_intent_token
        else:
            expected_hash = ""
            compatible_schema = False
            expected_token = ""
        if (
            row["runtime_request_id"] != request.runtime_request_id
            or not compatible_schema
            or row["request_hash"] != expected_hash
            or row["request_hash"] != self._request_hash(row)
            or (
                intent is not None
                and (
                    intent["start_intent_token"] != expected_token
                    or intent["request_hash"] != expected_hash
                )
            )
            or (
                intent is None
                and row["state"]
                in {
                    RuntimeState.STARTING.value,
                    RuntimeState.UNCERTAIN.value,
                    RuntimeState.RECONCILING.value,
                }
            )
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                "Runtime idempotency key is bound to different start content.",
            )

    @staticmethod
    def _legacy_request_hash(request: RuntimeRequest) -> str:
        return canonical_json_sha256(
            {
                name: getattr(request, name)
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
            | {"checkpoint_ref": request.checkpoint_ref}
        )

    @staticmethod
    def _require_start_intent_token(
        result: Mapping[str, Any], start_intent_token: str
    ) -> None:
        if result.get("start_intent_token") != start_intent_token:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime provider receipt does not bind the durable start intent.",
            )

    def _persist_owned_start_result(
        self,
        runtime_request_id: str,
        start_intent_token: str,
        owner_token: str,
        *,
        expected_status: str,
        state: RuntimeState,
        result: Mapping[str, Any],
    ) -> RuntimeReceipt:
        final_status = (
            "finalized"
            if state in {
                RuntimeState.COMPLETED,
                RuntimeState.FAILED,
                RuntimeState.CANCELLED,
            }
            else "accepted"
        )
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            changed = self.conn.execute(
                """UPDATE template_runtime_start_intents_v1
                   SET status='finalizing',updated_at=?
                   WHERE start_intent_token=? AND status=? AND owner_token=?""",
                (_utc_now(), start_intent_token, expected_status, owner_token),
            ).rowcount
            if changed != 1:
                self.conn.rollback()
                return self.latest_receipt(runtime_request_id)
            receipt = self._record_receipt(
                runtime_request_id,
                state=state,
                result=result,
                commit=False,
            )
            changed = self.conn.execute(
                """UPDATE template_runtime_start_intents_v1
                   SET status=?,owner_token=NULL,
                       owner_lease_expires_at=NULL,updated_at=?
                   WHERE start_intent_token=? AND status='finalizing'
                     AND owner_token=?""",
                (final_status, _utc_now(), start_intent_token, owner_token),
            ).rowcount
            if changed != 1:
                raise TemplatePlatformError(
                    TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                    "Runtime start ownership changed before receipt persistence.",
                )
            self.conn.commit()
            return receipt
        except Exception:
            self.conn.rollback()
            raise

    def _persist_owned_start_failure_receipt(
        self,
        runtime_request_id: str,
        start_intent_token: str,
        owner_token: str,
        *,
        expected_status: str,
        state: RuntimeState,
        error_code: TemplateErrorCode,
        final_status: str,
    ) -> RuntimeReceipt:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            changed = self.conn.execute(
                """UPDATE template_runtime_start_intents_v1
                   SET status=?,owner_token=NULL,owner_lease_expires_at=NULL,updated_at=?
                   WHERE start_intent_token=? AND status=? AND owner_token=?""",
                (
                    final_status,
                    _utc_now(),
                    start_intent_token,
                    expected_status,
                    owner_token,
                ),
            ).rowcount
            if changed != 1:
                self.conn.rollback()
                return self.latest_receipt(runtime_request_id)
            receipt = self._record_receipt(
                runtime_request_id,
                state=state,
                error_code=error_code,
                commit=False,
            )
            self.conn.commit()
            return receipt
        except Exception:
            self.conn.rollback()
            raise

    def _persist_owned_start_uncertain(
        self,
        runtime_request_id: str,
        start_intent_token: str,
        owner_token: str,
        *,
        expected_status: str = "dispatched",
    ) -> RuntimeReceipt:
        return self._persist_owned_start_failure_receipt(
            runtime_request_id,
            start_intent_token,
            owner_token,
            expected_status=expected_status,
            state=RuntimeState.UNCERTAIN,
            error_code=TemplateErrorCode.RUNTIME_DEGRADED,
            final_status="uncertain",
        )

    def _reconcile_start_intent(
        self, row: sqlite3.Row, intent: sqlite3.Row
    ) -> RuntimeReceipt:
        token = intent["start_intent_token"]
        if (
            intent["request_hash"] != row["request_hash"]
            or token
            != canonical_json_sha256(
                {
                    "operation": "start",
                    "runtime_request_id": row["runtime_request_id"],
                    "request_hash": row["request_hash"],
                }
            )
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime start intent checksum verification failed.",
            )
        owner_token = _new_id("rtowner")
        now = _utc_now()
        with self.conn:
            claimed = self.conn.execute(
                """UPDATE template_runtime_start_intents_v1
                   SET status='reconciling',owner_token=?,owner_lease_expires_at=?,updated_at=?
                   WHERE start_intent_token=? AND (
                       status IN ('uncertain','accepted') OR (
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
                self.provider.reconcile(
                    row["runtime_request_id"],
                    start_intent_token=token,
                )
            )
            self._require_start_intent_token(result, token)
            state = self._runtime_state(result, RuntimeState.UNCERTAIN)
            if result.get("start_intent_status") == "not_found" or state in {
                RuntimeState.STARTING,
                RuntimeState.RECONCILING,
                RuntimeState.UNCERTAIN,
                RuntimeState.DEGRADED,
            }:
                return self._persist_owned_start_uncertain(
                    row["runtime_request_id"],
                    token,
                    owner_token,
                    expected_status="reconciling",
                )
            if state == RuntimeState.COMPLETED and not result.get("output_ref"):
                raise TemplatePlatformError(
                    TemplateErrorCode.RECEIPT_INVALID,
                    "Completed runtime reconciliation omitted its output Artifact reference.",
                )
            return self._persist_owned_start_result(
                row["runtime_request_id"],
                token,
                owner_token,
                expected_status="reconciling",
                state=state,
                result=result,
            )
        except Exception:
            return self._persist_owned_start_uncertain(
                row["runtime_request_id"],
                token,
                owner_token,
                expected_status="reconciling",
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
        prepared_action: Mapping[str, Any] | None,
    ) -> None:
        prepared_action_id = (
            str(prepared_action.get("action_id") or "")
            if prepared_action is not None
            else ""
        )
        expected_token = (
            self._resume_intent_expected_token(row, intent)
            if intent is not None and intent["prepared_action_id"]
            else ""
        )
        if (
            intent is None
            or row["checkpoint_ref"] != checkpoint_ref
            or row["pending_action_hash"] != action_hash
            or not approval_id
            or intent["request_hash"] != row["request_hash"]
            or intent["checkpoint_ref"] != checkpoint_ref
            or intent["action_hash"] != action_hash
            or intent["approval_id"] != approval_id
            or not intent["prepared_action_id"]
            or intent["resume_intent_token"] != expected_token
            or (
                prepared_action_id
                and intent["prepared_action_id"] != prepared_action_id
            )
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.IDEMPOTENCY_CONFLICT,
                "Runtime resume replay differs from the durable intent.",
            )

    @staticmethod
    def _resume_intent_expected_token(
        row: sqlite3.Row, intent: sqlite3.Row
    ) -> str:
        contract = intent["intent_contract_version"]
        payload = {
            "operation": "resume",
            "runtime_request_id": row["runtime_request_id"],
            "request_hash": row["request_hash"],
            "checkpoint_ref": intent["checkpoint_ref"],
            "action_hash": intent["action_hash"],
            "approval_id": intent["approval_id"],
        }
        if contract == "runtime-resume-intent/v2":
            payload["prepared_action_id"] = intent["prepared_action_id"]
        elif contract != "runtime-resume-intent/v1":
            return ""
        return canonical_json_sha256(payload)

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
                self.provider.reconcile(
                    row["runtime_request_id"], cancel_intent_token=token
                )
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
                and final_intent_status in {"accepted", "finalized"}
                and state != RuntimeState.CANCELLED
            )
            cancel_already_observed = bool(
                intent and intent["desired_operation"] == "cancel"
                and final_intent_status in {"accepted", "finalized"}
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
        expected_token = (
            self._resume_intent_expected_token(row, intent)
            if intent["prepared_action_id"]
            else ""
        )
        if (
            not expected_token
            or token != expected_token
            or intent["request_hash"] != row["request_hash"]
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime resume intent checksum verification failed.",
            )
        owner_token = _new_id("rtowner")
        previous_status = intent["status"]
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            claimed = self.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET status='reconciling',owner_token=?,owner_lease_expires_at=?,updated_at=?
                   WHERE resume_intent_token=? AND (
                       status IN ('uncertain','accepted','finalized','cancel_uncertain')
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
                    resume_intent_token=token,
                    cancel_intent_token=(
                        cancel_intent["cancel_intent_token"]
                        if cancel_intent else None
                    ),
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
            if result.get("resume_intent_status") == "not_found" or state in {
                RuntimeState.UNCERTAIN,
                RuntimeState.RECONCILING,
                RuntimeState.RESUMING,
                RuntimeState.DEGRADED,
            }:
                return self._persist_owned_resume_failure(
                    row["runtime_request_id"],
                    token,
                    owner_token,
                    expected_status="reconciling",
                    approval_id=intent["approval_id"],
                )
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
            final_intent_status = (
                "cancelled" if cancel_requested
                else "finalized"
                if state in {
                    RuntimeState.COMPLETED, RuntimeState.FAILED,
                    RuntimeState.CANCELLED,
                }
                else "accepted"
            )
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
        intent = self._resume_intent(runtime_request_id)
        if intent is None or not intent["approval_id"]:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime resume cancellation lost its Approval binding.",
            )
        return self._persist_owned_resume_result(
            runtime_request_id,
            resume_intent_token,
            owner_token,
            expected_status="canceling",
            final_intent_status="cancelled",
            state=RuntimeState.CANCELLED,
            result={**result, "approval_ids": [intent["approval_id"]]},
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
            "output_schema_version": request["expected_output_schema_version"],
            "expected_output_schema": self._schema_from_row(request),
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
                    upstream_version,output_schema_version,expected_output_schema_json,hash_contract_version,output_ref,checkpoint_ref,
                    event_ids_json,tool_call_ids_json,approval_ids_json,input_tokens,
                    output_tokens,reasoning_tokens,cost_usd,latency_ms,error_code,
                    receipt_hash,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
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
                    self._json_output_schema(receipt.expected_output_schema),
                    "runtime-receipt/v2",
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
            expected_output_schema=self._schema_from_row(row),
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
            self._receipt_hash_payload(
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
                "expected_output_schema": dict(receipt.expected_output_schema),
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
                },
                self._row_hash_contract(row, "runtime-receipt/v1"),
            )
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
                    expected_output_schema=self._schema_from_row(row),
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
                receipt_hash = canonical_json_sha256(
                    self._receipt_hash_payload(
                        payload,
                        self._row_hash_contract(row, "runtime-receipt/v1"),
                    )
                )
                self.conn.execute(
                    """UPDATE template_runtime_receipts_v1
                       SET revision=?,previous_receipt_hash=?,receipt_hash=?
                       WHERE runtime_receipt_id=?""",
                    (revision, previous_hash, receipt_hash, row["runtime_receipt_id"]),
                )
                previous_hash = receipt_hash

    @staticmethod
    def _receipt_hash_payload(
        payload: Mapping[str, Any], contract: str
    ) -> dict[str, Any]:
        value = dict(payload)
        if contract == "runtime-receipt/v1":
            value.pop("expected_output_schema", None)
        elif contract != "runtime-receipt/v2":
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Runtime receipt uses an unknown hash contract.",
            )
        return value

    def _require_core_authority_tables(self) -> None:
        tables = {
            row[0]
            for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('approvals','prepared_actions')"
            )
        }
        if tables != {"approvals", "prepared_actions"}:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Core runtime Approval/PreparedAction authority store is unavailable or incomplete.",
            )
        approval_columns = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(approvals)")
        }
        prepared_columns = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(prepared_actions)")
        }
        if not {
            "approval_id", "decision", "subject_type", "subject_id",
            "subject_hash", "task_id", "run_id", "requested_by_agent_id",
            "expires_at",
        }.issubset(approval_columns) or not {
            "action_id", "approval_id", "workspace_id", "task_id", "run_id",
            "requested_by_agent_id", "action_type", "target_resource",
            "action_hash", "status", "expires_at",
        }.issubset(prepared_columns):
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Core runtime Approval/PreparedAction authority schema is incomplete.",
            )

    def _consume_core_resume_authority(
        self,
        request: sqlite3.Row,
        prepared_action: Mapping[str, Any] | None,
        *,
        approval_id: str,
    ) -> str:
        self._require_core_authority_tables()
        if prepared_action is None:
            candidates = self.conn.execute(
                "SELECT * FROM prepared_actions WHERE approval_id=?",
                (approval_id,),
            ).fetchall()
            if len(candidates) != 1:
                raise TemplatePlatformError(
                    TemplateErrorCode.APPROVAL_INVALID,
                    "Runtime resume requires one exact current Core PreparedAction.",
                )
            prepared_action = dict(candidates[0])
        action_id = str(prepared_action.get("action_id") or "")
        try:
            approval = self.conn.execute(
                "SELECT * FROM approvals WHERE approval_id=?", (approval_id,)
            ).fetchone()
        except sqlite3.OperationalError as exc:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Core Approval authority schema is incomplete.",
            ) from exc
        approval_required = {
            "decision",
            "subject_type",
            "subject_id",
            "subject_hash",
            "run_id",
        }
        if (
            not approval
            or not approval_required.issubset(approval.keys())
            or approval["decision"] != "approved"
            or approval["subject_type"] != "template_runtime"
            or approval["subject_id"] != request["runtime_request_id"]
            or approval["subject_hash"] != request["pending_action_hash"]
            or approval["requested_by_agent_id"] != request["agent_id"]
            or approval["run_id"] != request["run_id"]
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Core Approval changed or was revoked before runtime resume.",
            )
        if not action_id:
            raise TemplatePlatformError(
                TemplateErrorCode.APPROVAL_INVALID,
                "Runtime resume requires an exact Core PreparedAction identifier.",
            )
        current = self.conn.execute(
            "SELECT * FROM prepared_actions WHERE action_id=?", (action_id,)
        ).fetchone()
        expected = {
            "approval_id": approval_id,
            "workspace_id": request["workspace_id"],
            "task_id": approval["task_id"],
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
        consumed_at = _utc_now()
        consumed_time = datetime.fromisoformat(consumed_at.replace("Z", "+00:00"))
        for value in (approval["expires_at"], current["expires_at"]):
            if value is None:
                continue
            try:
                expires = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except ValueError as exc:
                raise TemplatePlatformError(
                    TemplateErrorCode.APPROVAL_INVALID,
                    "Core runtime authority expiry is invalid.",
                ) from exc
            if expires.tzinfo is None or expires <= consumed_time:
                raise TemplatePlatformError(
                    TemplateErrorCode.APPROVAL_INVALID,
                    "Core runtime authority expired before resume consumption.",
                )
        if self.resume_authority_validator is not None:
            try:
                self.resume_authority_validator(
                    request=request,
                    approval=approval,
                    prepared_action=current,
                    consumed_at=consumed_at,
                )
            except TemplatePlatformError:
                raise
            except Exception as exc:
                raise TemplatePlatformError(
                    TemplateErrorCode.APPROVAL_INVALID,
                    "Core runtime authority graph changed before resume.",
                ) from exc
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(prepared_actions)")}
        assignments = ["status='consumed'"]
        values: list[Any] = []
        if "consumed_at" in columns:
            assignments.append("consumed_at=?")
            values.append(consumed_at)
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
        return action_id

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
        health = self.health()
        if health["status"] != "ready":
            raise TemplatePlatformError(
                TemplateErrorCode.RUNTIME_UNAVAILABLE,
                "Pinned openJiuwen runtime is unavailable.",
                details={"health": health},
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
        OpenJiuwenRuntimeService._validated_output_schema(
            request.expected_output_schema
        )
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
            or not re.fullmatch(
                r"[A-Za-z0-9_.:-]+/[A-Za-z0-9_.:-]{1,200}",
                request.expected_output_schema_version,
            )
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

        payload = {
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
        } | {
            "checkpoint_ref": value("initial_checkpoint_ref")
            if row_like
            else request.checkpoint_ref,
        }
        if not row_like or OpenJiuwenRuntimeService._row_hash_contract(
            request, "runtime-request/v1"
        ) == "runtime-request/v2":
            payload["expected_output_schema"] = (
                OpenJiuwenRuntimeService._schema_from_row(request)
                if row_like
                else OpenJiuwenRuntimeService._validated_output_schema(
                    request.expected_output_schema
                )
            )
            payload["expected_output_schema_version"] = value(
                "expected_output_schema_version"
            )
        return canonical_json_sha256(payload)

    @staticmethod
    def _row_hash_contract(row: Mapping[str, Any], legacy: str) -> str:
        try:
            return str(row["hash_contract_version"])
        except (KeyError, IndexError):
            return legacy

    @staticmethod
    def _validated_output_schema(value: Any) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE,
                "Runtime expected output schema must be a JSON Schema object.",
            )
        try:
            encoded = json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            decoded = json.loads(encoded)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE,
                "Runtime expected output schema must be canonical JSON.",
            ) from exc
        if (
            not isinstance(decoded, dict)
            or not decoded
            or len(encoded.encode("utf-8")) > 64 * 1024
            or ("type" not in decoded and "$ref" not in decoded and "oneOf" not in decoded)
        ):
            raise TemplatePlatformError(
                TemplateErrorCode.INVALID_STATE,
                "Runtime expected output schema is empty, unbounded, or lacks a schema root.",
            )
        return decoded

    @staticmethod
    def _json_output_schema(value: Any) -> str:
        return json.dumps(
            OpenJiuwenRuntimeService._validated_output_schema(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )

    @staticmethod
    def _schema_from_row(row: Mapping[str, Any]) -> dict[str, Any]:
        try:
            raw = row["expected_output_schema_json"]
        except (KeyError, IndexError):
            raw = '{"type":"object"}'
        try:
            return OpenJiuwenRuntimeService._validated_output_schema(json.loads(raw))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise TemplatePlatformError(
                TemplateErrorCode.RECEIPT_INVALID,
                "Persisted runtime expected output schema is invalid.",
            ) from exc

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
    "OPENJIUWEN_GATEWAY_CAPABILITY_SCHEMA",
    "OPENJIUWEN_PINNED_VERSION",
    "OPENJIUWEN_REQUIRED_PYTHON",
    "OPENJIUWEN_REQUIRED_GATEWAY_CAPABILITIES",
    "OPENJIUWEN_RUNTIME_CONTRACT_VERSION",
    "OPENJIUWEN_SOURCE_COMMIT",
    "OPENJIUWEN_SOURCE_TAG",
    "OPENJIUWEN_SOURCE_TAG_OBJECT",
    "OpenJiuwenRuntimeService",
    "RUNTIME_SCHEMA_SQL",
    "RuntimeProvider",
]
