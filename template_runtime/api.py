"""Typed HTTP-route adapter for Template Platform API v1."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from urllib.parse import unquote

from agentops_mis_core.approval_wall import prepared_action_hash

from .contracts import canonical_json_sha256
from .openjiuwen_provider import OpenJiuwenGatewayProvider
from .openjiuwen_runtime import OpenJiuwenRuntimeService
from .platform import TemplatePlatformError, TemplatePlatformService
from .protocols import RuntimeRequest, TemplateErrorCode
from .sdk import DEFAULT_TEMPLATE_ENTRYPOINTS
from .trust import TrustedManifestVerifier


def _platform_service(
    conn: sqlite3.Connection, *, mis_version: str
) -> TemplatePlatformService:
    deployment_mode = str(
        os.environ.get("AGENTOPS_DEPLOYMENT_MODE") or "local"
    ).strip().lower()
    allow_unsigned_candidates = deployment_mode in {
        "local",
        "development",
        "test",
    }
    return TemplatePlatformService(
        conn,
        mis_version=mis_version,
        signature_verifier=TrustedManifestVerifier.from_environment(),
        allow_unsigned_candidates=allow_unsigned_candidates,
        entrypoints=DEFAULT_TEMPLATE_ENTRYPOINTS,
    )


def _runtime_service(conn: sqlite3.Connection) -> OpenJiuwenRuntimeService:
    return OpenJiuwenRuntimeService(
        conn, provider=OpenJiuwenGatewayProvider.from_environment()
    )


def error_status(error: TemplatePlatformError) -> int:
    if error.code in {
        TemplateErrorCode.NOT_INSTALLED,
        TemplateErrorCode.RECEIPT_INVALID,
    }:
        return 404
    if error.code in {
        TemplateErrorCode.APPROVAL_REQUIRED,
        TemplateErrorCode.APPROVAL_INVALID,
        TemplateErrorCode.PERMISSION_DENIED,
        TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
    }:
        return 403
    if error.code in {
        TemplateErrorCode.IDEMPOTENCY_CONFLICT,
        TemplateErrorCode.ALREADY_INSTALLED,
        TemplateErrorCode.ACTION_HASH_MISMATCH,
        TemplateErrorCode.INVALID_STATE,
    }:
        return 409
    if error.code in {
        TemplateErrorCode.RUNTIME_UNAVAILABLE,
        TemplateErrorCode.DEPENDENCY_UNAVAILABLE,
    }:
        return 503
    return 400


def handle_template_get(
    conn: sqlite3.Connection,
    path: str,
    query: Mapping[str, list[str]],
    *,
    workspace_id: str,
    mis_version: str = "1.6.0",
    runtime_service: OpenJiuwenRuntimeService | None = None,
) -> tuple[dict[str, Any], int] | None:
    if not path.startswith("/api/v1/templates"):
        return None
    service = _platform_service(conn, mis_version=mis_version)
    service.initialize()
    try:
        if path == "/api/v1/templates":
            template_id = (query.get("template_id") or [None])[0]
            version_constraint = (query.get("version_constraint") or [None])[0]
            if template_id and version_constraint:
                return {
                    "contract_version": "template-platform-api/v1",
                    "resolved": service.resolve_package(
                        template_id, version_constraint
                    ),
                    "canonical": False,
                }, 200
            return {
                "contract_version": "template-platform-api/v1",
                "templates": service.list_packages(template_id=template_id),
                "canonical": False,
            }, 200
        if path == "/api/v1/templates/health":
            return service.health(), 200
        if path == "/api/v1/templates/metrics":
            runtime = runtime_service or _runtime_service(conn)
            runtime.initialize()
            return service.metrics(workspace_id=workspace_id), 200
        if path == "/api/v1/templates/audit":
            template_id = (query.get("template_id") or [None])[0]
            correlation_id = (query.get("correlation_id") or [None])[0]
            try:
                limit = int((query.get("limit") or ["100"])[0])
            except (TypeError, ValueError) as exc:
                raise TemplatePlatformError(
                    TemplateErrorCode.INVALID_STATE, "Audit limit is invalid."
                ) from exc
            return {
                "contract_version": "template-platform-audit/v1",
                "workspace_id": workspace_id,
                "events": service.audit_search(
                    workspace_id=workspace_id,
                    template_id=template_id,
                    correlation_id=correlation_id,
                    limit=limit,
                ),
                "payloads_omitted": True,
            }, 200
        if path == "/api/v1/templates/runtime/health":
            runtime = runtime_service or _runtime_service(conn)
            runtime.initialize()
            return runtime.health(), 200
        if path == "/api/v1/templates/installations":
            return {
                "contract_version": "template-platform-api/v1",
                "workspace_id": workspace_id,
                "installations": service.list_installations(workspace_id),
            }, 200
        if path == "/api/v1/templates/profiles":
            template_id = (query.get("template_id") or [None])[0]
            return {
                "contract_version": "template-platform-api/v1",
                "profiles": service.list_profiles(template_id=template_id),
            }, 200
        operation_match = re.fullmatch(
            r"/api/v1/templates/operations/([A-Za-z0-9_.:-]{1,160})", path
        )
        if operation_match:
            operation = service.get_operation(unquote(operation_match.group(1)))
            if operation["workspace_id"] != workspace_id:
                raise TemplatePlatformError(
                    TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                    "Lifecycle operation belongs to another workspace.",
                )
            return operation, 200
        migration_match = re.fullmatch(
            r"/api/v1/templates/operations/([A-Za-z0-9_.:-]{1,160})/migration",
            path,
        )
        if migration_match:
            operation = service.get_operation(unquote(migration_match.group(1)))
            _require_workspace(operation, workspace_id)
            return service.get_migration_plan(operation["operation_id"]), 200
        backup_match = re.fullmatch(
            r"/api/v1/templates/migration/backups/([A-Za-z0-9_.:-]{1,160})",
            path,
        )
        if backup_match:
            backup = service.get_migration_backup(unquote(backup_match.group(1)))
            if backup["workspace_id"] != workspace_id:
                raise TemplatePlatformError(
                    TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                    "Migration backup belongs to another workspace.",
                )
            return backup, 200
        runtime_match = re.fullmatch(
            r"/api/v1/templates/runtime/([A-Za-z0-9_.:-]{1,160})", path
        )
        if runtime_match:
            runtime = runtime_service or _runtime_service(conn)
            runtime.initialize()
            runtime_request_id = unquote(runtime_match.group(1))
            request = runtime.get_request(runtime_request_id)
            if request["workspace_id"] != workspace_id:
                raise TemplatePlatformError(
                    TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                    "Runtime request belongs to another workspace.",
                )
            return {
                "request": request,
                "receipt": _runtime_receipt(runtime.latest_receipt(runtime_request_id)),
            }, 200
        installation_match = re.fullmatch(
            r"/api/v1/templates/installations/([a-z][a-z0-9_]*)", path
        )
        if installation_match:
            return service.get_installation(
                workspace_id, unquote(installation_match.group(1))
            ), 200
        return {
            "error": "template.route_not_found",
            "message": "Template API route was not found.",
        }, 404
    except TemplatePlatformError as exc:
        return exc.as_dict(), error_status(exc)


def handle_template_post(
    conn: sqlite3.Connection,
    path: str,
    body: Mapping[str, Any],
    *,
    workspace_id: str,
    actor_id: str,
    mis_version: str = "1.6.0",
    runtime_service: OpenJiuwenRuntimeService | None = None,
) -> tuple[dict[str, Any], int] | None:
    if not path.startswith("/api/v1/templates"):
        return None
    service = _platform_service(conn, mis_version=mis_version)
    service.initialize()
    try:
        if path == "/api/v1/templates/manifests":
            return service.register_manifest(body.get("manifest", body)), 201
        if path == "/api/v1/templates/profiles":
            return service.register_profile(body.get("profile", body)), 201
        if path == "/api/v1/templates/migration/dry-run":
            requested_workspace = str(body.get("workspace_id") or workspace_id)
            if requested_workspace != workspace_id:
                raise TemplatePlatformError(
                    TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                    "Migration dry-run cannot target another workspace.",
                )
            return service.dry_run_migration(
                workspace_id,
                str(body.get("template_id") or ""),
                str(body.get("target_version") or ""),
            ), 200
        if path == "/api/v1/templates/lifecycle/prepare":
            requested_workspace = str(body.get("workspace_id") or workspace_id)
            if requested_workspace != workspace_id:
                raise TemplatePlatformError(
                    TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                    "Lifecycle preview cannot target another workspace.",
                )
            run_id = str(body.get("run_id") or "")
            audit_id = str(body.get("audit_id") or "")
            _require_run_audit(conn, workspace_id, run_id, audit_id)
            prepared = service.prepare_lifecycle(
                workspace_id=workspace_id,
                template_id=str(body.get("template_id") or ""),
                operation=str(body.get("operation") or ""),
                actor_id=actor_id,
                idempotency_key=str(body.get("idempotency_key") or ""),
                publisher=str(body.get("publisher") or "agentops-mis"),
                target_version=body.get("target_version"),
                profile_id=body.get("profile_id"),
                run_id=run_id,
                audit_id=audit_id,
            )
            return {
                **prepared,
                "next_action": "request_mis_approval",
                "approval_subject": {
                    "subject_type": "template_lifecycle",
                    "subject_id": prepared["operation_id"],
                    "subject_hash": prepared["action_hash"],
                },
                "prepared_action_requirement": {
                    "workspace_id": workspace_id,
                    "run_id": run_id,
                    "requested_by_agent_id": actor_id,
                    "action_type": f"template_lifecycle.{prepared['operation']}",
                    "target_resource": prepared["operation_id"],
                    "action_hash": prepared["action_hash"],
                },
            }, 201
        governance_match = re.fullmatch(
            r"/api/v1/templates/operations/([A-Za-z0-9_.:-]{1,160})/governance/prepare",
            path,
        )
        if governance_match:
            operation = service.get_operation(unquote(governance_match.group(1)))
            _require_workspace(operation, workspace_id)
            run = conn.execute(
                "SELECT * FROM runs WHERE run_id=?", (operation["prepared_run_id"],)
            ).fetchone()
            if not run or (run["workspace_id"] or "local-demo") != workspace_id:
                raise TemplatePlatformError(
                    TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                    "Lifecycle governance requires the exact Core Run.",
                )
            existing = conn.execute(
                """SELECT * FROM prepared_actions
                   WHERE run_id=? AND target_resource=? AND action_type=?
                   ORDER BY created_at DESC LIMIT 1""",
                (
                    operation["prepared_run_id"],
                    operation["operation_id"],
                    f"template_lifecycle.{operation['operation']}",
                ),
            ).fetchone()
            if existing:
                approval = conn.execute(
                    "SELECT * FROM approvals WHERE approval_id=?",
                    (existing["approval_id"],),
                ).fetchone()
                return {"prepared_action": dict(existing), "approval": dict(approval)}, 200
            now = datetime.now(timezone.utc)
            created_at = now.isoformat().replace("+00:00", "Z")
            expires_at = (now + timedelta(days=2)).isoformat().replace("+00:00", "Z")
            approval_id = f"ap_template_{uuid.uuid4().hex}"
            normalized_args = json.dumps(
                {
                    "template_action_hash": operation["action_hash"],
                    "operation": operation["operation"],
                    "target_version": operation["target_version"],
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            checkpoint = json.dumps(
                {
                    "operation_id": operation["operation_id"],
                    "run_id": operation["prepared_run_id"],
                    "audit_id": operation["prepared_audit_id"],
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            prepared = {
                "action_id": f"pa_template_{uuid.uuid4().hex}",
                "workspace_id": workspace_id,
                "task_id": run["task_id"],
                "run_id": operation["prepared_run_id"],
                "tool_call_id": None,
                "approval_id": approval_id,
                "requested_by_agent_id": run["agent_id"],
                "action_type": f"template_lifecycle.{operation['operation']}",
                "normalized_args_json": normalized_args,
                "target_resource": operation["operation_id"],
                "risk_level": "high",
                "policy_version": "template-platform-v1",
                "checkpoint_json": checkpoint,
                "action_hash": "",
                "idempotency_key": f"template:{operation['idempotency_key']}",
                "status": "prepared",
                "provider_side_effect_id": None,
                "result_summary": None,
                "created_at": created_at,
                "approved_at": None,
                "consumed_at": None,
                "expires_at": expires_at,
            }
            prepared["action_hash"] = prepared_action_hash(prepared)
            with conn:
                conn.execute(
                    """INSERT INTO approvals(
                       approval_id,task_id,run_id,tool_call_id,requested_by_agent_id,
                       approver_user_id,decision,reason,subject_type,subject_id,
                       subject_hash,expires_at,created_at,decided_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        approval_id, run["task_id"], operation["prepared_run_id"], None,
                        run["agent_id"], None, "pending",
                        "Approve exact governed template lifecycle action.",
                        "template_lifecycle", operation["operation_id"],
                        operation["action_hash"], expires_at, created_at, None,
                    ),
                )
                conn.execute(
                    """INSERT INTO prepared_actions(
                       action_id,workspace_id,task_id,run_id,tool_call_id,approval_id,
                       requested_by_agent_id,action_type,normalized_args_json,target_resource,
                       risk_level,policy_version,checkpoint_json,action_hash,idempotency_key,
                       status,provider_side_effect_id,result_summary,created_at,approved_at,
                       consumed_at,expires_at
                       ) VALUES(:action_id,:workspace_id,:task_id,:run_id,:tool_call_id,
                       :approval_id,:requested_by_agent_id,:action_type,:normalized_args_json,
                       :target_resource,:risk_level,:policy_version,:checkpoint_json,:action_hash,
                       :idempotency_key,:status,:provider_side_effect_id,:result_summary,
                       :created_at,:approved_at,:consumed_at,:expires_at)""",
                    prepared,
                )
            return {"prepared_action": prepared, "approval": {"approval_id": approval_id, "decision": "pending"}}, 201
        approval_match = re.fullmatch(
            r"/api/v1/templates/operations/([A-Za-z0-9_.:-]{1,160})/approval",
            path,
        )
        if approval_match:
            operation_id = unquote(approval_match.group(1))
            operation = service.get_operation(operation_id)
            _require_workspace(operation, workspace_id)
            approval_id = str(body.get("approval_id") or "")
            approval = conn.execute(
                "SELECT * FROM approvals WHERE approval_id=?", (approval_id,)
            ).fetchone()
            if not approval:
                raise TemplatePlatformError(
                    TemplateErrorCode.APPROVAL_INVALID,
                    "MIS Approval reference was not found.",
                )
            if (
                approval["subject_type"] != "template_lifecycle"
                or approval["subject_id"] != operation_id
                or approval["subject_hash"] != operation["action_hash"]
            ):
                raise TemplatePlatformError(
                    TemplateErrorCode.ACTION_HASH_MISMATCH,
                    "MIS Approval is not bound to this exact lifecycle action.",
                )
            approval_run_id = approval["run_id"] if "run_id" in approval.keys() else None
            if approval_run_id != operation["prepared_run_id"]:
                raise TemplatePlatformError(
                    TemplateErrorCode.ACTION_HASH_MISMATCH,
                    "MIS Approval belongs to a different Run than the lifecycle preview.",
                )
            approval_run = conn.execute(
                "SELECT * FROM runs WHERE run_id=?", (approval_run_id,)
            ).fetchone()
            if not approval_run or (approval_run["workspace_id"] or "local-demo") != workspace_id:
                raise TemplatePlatformError(
                    TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                    "MIS Approval Run belongs to another workspace.",
                )
            _require_prepared_action(
                conn,
                approval_id=approval_id,
                workspace_id=workspace_id,
                run_id=operation["prepared_run_id"],
                requested_by_agent_id=operation["actor_id"],
                action_type=f"template_lifecycle.{operation['operation']}",
                target_resource=operation_id,
                action_hash=operation["action_hash"],
                expected_status="approved"
                if approval["decision"] == "approved"
                else approval["decision"],
            )
            return service.record_approval(
                operation_id,
                approval_id=approval_id,
                approval_status=approval["decision"],
                approved_action_hash=approval["subject_hash"],
            ), 200
        execute_match = re.fullmatch(
            r"/api/v1/templates/operations/([A-Za-z0-9_.:-]{1,160})/execute",
            path,
        )
        if execute_match:
            operation_id = unquote(execute_match.group(1))
            operation = service.get_operation(operation_id)
            _require_workspace(operation, workspace_id)
            core_prepared_action = _require_lifecycle_authority(
                conn,
                operation=operation,
                workspace_id=workspace_id,
            )
            run_id = str(body.get("run_id") or "")
            if run_id != operation["prepared_run_id"]:
                raise TemplatePlatformError(
                    TemplateErrorCode.ACTION_HASH_MISMATCH,
                    "MIS Run does not match the approved lifecycle preview.",
                )
            run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if not run or (run["workspace_id"] or "local-demo") != workspace_id:
                raise TemplatePlatformError(
                    TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                    "MIS Run reference is missing or belongs to another workspace.",
                )
            audit_id = str(body.get("audit_id") or "")
            if audit_id != operation["prepared_audit_id"]:
                raise TemplatePlatformError(
                    TemplateErrorCode.ACTION_HASH_MISMATCH,
                    "MIS Audit does not match the approved lifecycle preview.",
                )
            _require_run_audit(conn, workspace_id, run_id, audit_id)
            artifact_ids = tuple(
                value
                for value in body.get("artifact_ids", [])
                if isinstance(value, str) and value
            )
            if artifact_ids:
                placeholders = ",".join("?" for _ in artifact_ids)
                found = {
                    row[0]
                    for row in conn.execute(
                        f"SELECT artifact_id FROM artifacts WHERE artifact_id IN ({placeholders}) AND run_id=?",
                        (*artifact_ids, run_id),
                    ).fetchall()
                }
                if found != set(artifact_ids):
                    raise TemplatePlatformError(
                        TemplateErrorCode.RECEIPT_INVALID,
                        "One or more MIS Artifact references were not found.",
                    )
            return service.execute_lifecycle(
                operation_id,
                run_id=run_id,
                audit_id=audit_id,
                artifact_ids=artifact_ids,
                core_prepared_action=core_prepared_action,
            ), 200
        restore_match = re.fullmatch(
            r"/api/v1/templates/operations/([A-Za-z0-9_.:-]{1,160})/restore",
            path,
        )
        if restore_match:
            operation_id = unquote(restore_match.group(1))
            operation = service.get_operation(operation_id)
            _require_workspace(operation, workspace_id)
            core_prepared_action = _require_lifecycle_authority(
                conn,
                operation=operation,
                workspace_id=workspace_id,
            )
            run_id = str(body.get("run_id") or "")
            audit_id = str(body.get("audit_id") or "")
            _require_run_audit(conn, workspace_id, run_id, audit_id)
            approval = conn.execute(
                "SELECT * FROM approvals WHERE approval_id=?",
                (operation.get("approval_id"),),
            ).fetchone()
            if (
                not approval
                or approval["decision"] != "approved"
                or approval["subject_id"] != operation_id
                or approval["subject_hash"] != operation["action_hash"]
                or approval["run_id"] != run_id
            ):
                raise TemplatePlatformError(
                    TemplateErrorCode.APPROVAL_INVALID,
                    "Restore approval is missing, revoked, or no longer bound.",
                )
            return service.restore_migration_backup(
                operation_id,
                str(body.get("backup_id") or ""),
                action_hash=str(body.get("action_hash") or ""),
                run_id=run_id,
                audit_id=audit_id,
                core_prepared_action=core_prepared_action,
            ), 200
        if path == "/api/v1/templates/runtime/start":
            runtime = runtime_service or _runtime_service(conn)
            runtime.initialize()
            run_id = str(body.get("run_id") or "")
            agent_id = str(body.get("agent_id") or actor_id)
            template_id = str(body.get("template_id") or "")
            _require_runtime_authority(
                conn,
                service,
                workspace_id=workspace_id,
                run_id=run_id,
                agent_id=agent_id,
                template_id=template_id,
                input_ref=str(body.get("input_ref") or ""),
                policy_hash=str(body.get("policy_hash") or ""),
            )
            request = RuntimeRequest(
                runtime_request_id=str(body.get("runtime_request_id") or ""),
                workspace_id=workspace_id,
                project_id=str(body.get("project_id") or ""),
                template_id=template_id,
                profile_id=body.get("profile_id"),
                run_id=run_id,
                agent_id=agent_id,
                team_id=body.get("team_id"),
                provider=str(body.get("provider") or "openjiuwen"),
                model=str(body.get("model") or ""),
                policy_hash=str(body.get("policy_hash") or ""),
                idempotency_key=str(body.get("idempotency_key") or ""),
                checkpoint_ref=body.get("checkpoint_ref"),
                input_ref=str(body.get("input_ref") or ""),
                expected_output_schema=body.get("expected_output_schema")
                if "expected_output_schema" in body
                else {"type": "object"},
                expected_output_schema_version=str(
                    body.get("expected_output_schema_version")
                    or "template-runtime-output/v1"
                ),
            )
            return _runtime_receipt(runtime.start(request)), 201
        runtime_action_match = re.fullmatch(
            r"/api/v1/templates/runtime/([A-Za-z0-9_.:-]{1,160})/(interrupt|wait-approval|resume|cancel|reconcile)",
            path,
        )
        if runtime_action_match:
            runtime = runtime_service or _runtime_service(conn)
            runtime.initialize()
            runtime_request_id = unquote(runtime_action_match.group(1))
            action = runtime_action_match.group(2)
            request = runtime.get_request(runtime_request_id)
            if request["workspace_id"] != workspace_id:
                raise TemplatePlatformError(
                    TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
                    "Runtime request belongs to another workspace.",
                )
            if action == "interrupt":
                receipt = runtime.interrupt(
                    runtime_request_id, str(body.get("reason") or "operator interrupt")
                )
            elif action == "wait-approval":
                receipt = runtime.wait_for_approval(
                    runtime_request_id,
                    action_hash=str(body.get("action_hash") or ""),
                    checkpoint_ref=str(body.get("checkpoint_ref") or ""),
                    tool_call_id=str(body.get("tool_call_id") or ""),
                )
            elif action == "resume":
                action_hash = str(body.get("action_hash") or "")
                approval_id = str(body.get("approval_id") or "")
                core_prepared_action = _require_runtime_resume_approval(
                    conn,
                    workspace_id=workspace_id,
                    runtime_request_id=runtime_request_id,
                    run_id=request["run_id"],
                    requested_by_agent_id=request["agent_id"],
                    approval_id=approval_id,
                    action_hash=action_hash,
                )
                receipt = runtime.resume(
                    runtime_request_id,
                    str(body.get("checkpoint_ref") or ""),
                    action_hash,
                    approval_id=approval_id,
                    core_prepared_action=core_prepared_action,
                )
            elif action == "cancel":
                receipt = runtime.cancel(
                    runtime_request_id, str(body.get("action_hash") or "")
                )
            else:
                receipt = runtime.reconcile(runtime_request_id)
            return _runtime_receipt(receipt), 200
        return {
            "error": "template.route_not_found",
            "message": "Template API route was not found.",
        }, 404
    except TemplatePlatformError as exc:
        return exc.as_dict(), error_status(exc)


def _require_workspace(operation: Mapping[str, Any], workspace_id: str) -> None:
    if operation.get("workspace_id") != workspace_id:
        raise TemplatePlatformError(
            TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
            "Lifecycle operation belongs to another workspace.",
        )


def _require_run_audit(
    conn: sqlite3.Connection, workspace_id: str, run_id: str, audit_id: str
) -> None:
    run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if not run or (run["workspace_id"] or "local-demo") != workspace_id:
        raise TemplatePlatformError(
            TemplateErrorCode.CROSS_TEMPLATE_SCOPE,
            "MIS Run reference is missing or belongs to another workspace.",
        )
    audit = conn.execute(
        "SELECT * FROM audit_logs WHERE audit_id=?", (audit_id,)
    ).fetchone()
    if (
        not audit
        or "entity_type" not in audit.keys()
        or "entity_id" not in audit.keys()
        or audit["entity_type"] not in {"run", "runs"}
        or audit["entity_id"] != run_id
    ):
        raise TemplatePlatformError(
            TemplateErrorCode.RECEIPT_INVALID,
            "MIS Audit must be bound to the exact Core Run.",
        )


def _require_runtime_authority(
    conn: sqlite3.Connection,
    service: TemplatePlatformService,
    *,
    workspace_id: str,
    run_id: str,
    agent_id: str,
    template_id: str,
    input_ref: str,
    policy_hash: str,
) -> None:
    run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if (
        not run
        or (run["workspace_id"] or "local-demo") != workspace_id
        or run["agent_id"] != agent_id
    ):
        raise TemplatePlatformError(
            TemplateErrorCode.PERMISSION_DENIED,
            "Runtime Run and Agent authority readback failed.",
        )
    agent = conn.execute("SELECT * FROM agents WHERE agent_id=?", (agent_id,)).fetchone()
    member = conn.execute(
        "SELECT 1 FROM workspace_agent_memberships WHERE workspace_id=? AND agent_id=?",
        (workspace_id, agent_id),
    ).fetchone()
    if not agent or not member or agent["status"] == "disabled":
        raise TemplatePlatformError(
            TemplateErrorCode.PERMISSION_DENIED,
            "Agent is not an enabled member of this workspace.",
        )
    installation = service.get_installation(workspace_id, template_id)
    if installation["state"] != "active":
        raise TemplatePlatformError(
            TemplateErrorCode.INVALID_STATE, "Template must be active before runtime start."
        )
    artifact_id = input_ref.removeprefix("artifact:")
    artifact = conn.execute(
        "SELECT * FROM artifacts WHERE artifact_id=? AND run_id=?",
        (artifact_id, run_id),
    ).fetchone()
    if not artifact:
        raise TemplatePlatformError(
            TemplateErrorCode.RECEIPT_INVALID,
            "Runtime input must be an Artifact reference bound to the exact Run.",
        )
    package = service.get_package(
        template_id, installation["version"], installation["publisher"]
    )
    expected_policy_hash = canonical_json_sha256(
        {
            "workspace_id": workspace_id,
            "template_id": template_id,
            "manifest_hash": package["manifest_hash"],
            "agent_id": agent_id,
            "permission_level": agent["permission_level"],
            "allowed_tools": agent["allowed_tools"],
        }
    )
    if policy_hash != expected_policy_hash:
        raise TemplatePlatformError(
            TemplateErrorCode.PERMISSION_DENIED,
            "Runtime policy hash does not match Core Agent permission readback.",
            details={"expected_policy_hash": expected_policy_hash},
        )


def _require_runtime_resume_approval(
    conn: sqlite3.Connection,
    *,
    workspace_id: str,
    runtime_request_id: str,
    run_id: str,
    requested_by_agent_id: str,
    approval_id: str,
    action_hash: str,
) -> dict[str, Any]:
    try:
        approval = conn.execute(
            "SELECT * FROM approvals WHERE approval_id=?", (approval_id,)
        ).fetchone()
    except sqlite3.OperationalError as exc:
        raise TemplatePlatformError(
            TemplateErrorCode.APPROVAL_INVALID,
            "Core Approval authority store is unavailable.",
        ) from exc
    approval_columns = set(approval.keys()) if approval else set()
    required_approval_columns = {
        "decision", "subject_type", "subject_id", "subject_hash", "run_id"
    }
    if (
        not approval
        or not required_approval_columns.issubset(approval_columns)
        or approval["decision"] != "approved"
        or approval["subject_type"] != "template_runtime"
        or approval["subject_id"] != runtime_request_id
        or approval["subject_hash"] != action_hash
        or approval["run_id"] != run_id
    ):
        raise TemplatePlatformError(
            TemplateErrorCode.APPROVAL_INVALID,
            "Runtime resume requires exact Core Approval and PreparedAction readback.",
        )
    receipt_exists = any(
        approval_id in json.loads(row["approval_ids_json"])
        for row in conn.execute(
            """SELECT approval_ids_json FROM template_runtime_receipts_v1
               WHERE runtime_request_id=?""",
            (runtime_request_id,),
        ).fetchall()
    )
    intent_exists = conn.execute(
        """SELECT 1 FROM template_runtime_resume_intents_v1
           WHERE runtime_request_id=? AND approval_id=? AND action_hash=?""",
        (runtime_request_id, approval_id, action_hash),
    ).fetchone()
    return _require_prepared_action(
        conn,
        approval_id=approval_id,
        workspace_id=workspace_id,
        run_id=run_id,
        requested_by_agent_id=requested_by_agent_id,
        action_type="template_runtime.resume",
        target_resource=runtime_request_id,
        action_hash=action_hash,
        expected_status="consumed" if receipt_exists or intent_exists else "approved",
    )


def _require_lifecycle_authority(
    conn: sqlite3.Connection,
    *,
    operation: Mapping[str, Any],
    workspace_id: str,
) -> dict[str, Any]:
    approval_id = str(operation.get("approval_id") or "")
    try:
        approval = conn.execute(
            "SELECT * FROM approvals WHERE approval_id=?", (approval_id,)
        ).fetchone()
    except sqlite3.OperationalError as exc:
        raise TemplatePlatformError(
            TemplateErrorCode.APPROVAL_INVALID,
            "Core Approval authority store is unavailable.",
        ) from exc
    if (
        not approval
        or approval["decision"] != "approved"
        or approval["subject_type"] != "template_lifecycle"
        or approval["subject_id"] != operation["operation_id"]
        or approval["subject_hash"] != operation["action_hash"]
        or approval["run_id"] != operation["prepared_run_id"]
    ):
        raise TemplatePlatformError(
            TemplateErrorCode.APPROVAL_INVALID,
            "Lifecycle execution requires current exact Core Approval readback.",
        )
    receipt_exists = conn.execute(
        "SELECT 1 FROM template_lifecycle_receipts_v1 WHERE operation_id=?",
        (operation["operation_id"],),
    ).fetchone()
    if not receipt_exists:
        receipt_exists = conn.execute(
            "SELECT 1 FROM template_migration_restore_receipts_v1 WHERE operation_id=?",
            (operation["operation_id"],),
        ).fetchone()
    try:
        run = conn.execute(
            "SELECT agent_id FROM runs WHERE run_id=?", (operation["prepared_run_id"],)
        ).fetchone()
    except sqlite3.OperationalError:
        run = None
    return _require_prepared_action(
        conn,
        approval_id=approval_id,
        workspace_id=workspace_id,
        run_id=operation["prepared_run_id"],
        requested_by_agent_id=operation["actor_id"],
        alternate_requested_by_agent_id=run["agent_id"] if run else None,
        action_type=f"template_lifecycle.{operation['operation']}",
        target_resource=operation["operation_id"],
        action_hash=operation["action_hash"],
        expected_status="consumed" if receipt_exists else "approved",
    )


def _require_prepared_action(
    conn: sqlite3.Connection,
    *,
    approval_id: str,
    workspace_id: str,
    run_id: str,
    requested_by_agent_id: str,
    alternate_requested_by_agent_id: str | None = None,
    action_type: str,
    target_resource: str,
    action_hash: str,
    expected_status: str,
) -> dict[str, Any]:
    try:
        prepared = conn.execute(
            "SELECT * FROM prepared_actions WHERE approval_id=?", (approval_id,)
        ).fetchone()
    except sqlite3.OperationalError as exc:
        raise TemplatePlatformError(
            TemplateErrorCode.APPROVAL_INVALID,
            "Core PreparedAction authority store is unavailable.",
        ) from exc
    if not prepared:
        raise TemplatePlatformError(
            TemplateErrorCode.APPROVAL_INVALID,
            "Core PreparedAction reference was not found.",
        )
    keys = set(prepared.keys())
    required = {
        "workspace_id",
        "run_id",
        "requested_by_agent_id",
        "action_type",
        "target_resource",
        "action_hash",
        "status",
    }
    if not required.issubset(keys) or (
        prepared["workspace_id"] != workspace_id
        or prepared["run_id"] != run_id
        or prepared["requested_by_agent_id"] not in {
            requested_by_agent_id,
            alternate_requested_by_agent_id,
        }
        or prepared["action_type"] != action_type
        or prepared["target_resource"] != target_resource
        or not _prepared_action_binds_template_hash(prepared, action_hash)
        or prepared["status"] != expected_status
    ):
        raise TemplatePlatformError(
            TemplateErrorCode.APPROVAL_INVALID,
            "Core PreparedAction does not match the exact approved action.",
        )
    return dict(prepared)


def _prepared_action_binds_template_hash(prepared: sqlite3.Row, action_hash: str) -> bool:
    if prepared["action_hash"] == action_hash:
        return True
    try:
        args = json.loads(prepared["normalized_args_json"] or "{}")
        return (
            args.get("template_action_hash") == action_hash
            and prepared_action_hash(dict(prepared)) == prepared["action_hash"]
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return False


def _runtime_receipt(receipt: Any) -> dict[str, Any]:
    payload = asdict(receipt)
    payload["state"] = receipt.state.value
    payload["error_code"] = receipt.error_code.value if receipt.error_code else None
    payload["event_ids"] = list(receipt.event_ids)
    payload["tool_call_ids"] = list(receipt.tool_call_ids)
    payload["approval_ids"] = list(receipt.approval_ids)
    payload["cancel_action_hash"] = canonical_json_sha256(
        {
            "runtime_request_id": receipt.runtime_request_id,
            "operation": "cancel",
        }
    )
    return payload


__all__ = ["error_status", "handle_template_get", "handle_template_post"]
