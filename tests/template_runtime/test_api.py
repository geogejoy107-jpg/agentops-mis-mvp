from __future__ import annotations

import os
import sqlite3
import unittest

from template_runtime.contracts import canonical_json_sha256, manifest_content_sha256
from template_runtime.api import handle_template_get, handle_template_post
from template_runtime.openjiuwen_runtime import (
    OPENJIUWEN_PINNED_VERSION,
    OpenJiuwenRuntimeService,
)
from template_runtime.platform import TemplatePlatformService
from template_runtime.protocols import RuntimeState

from test_contracts import manifest
from test_platform_service import versioned_manifest


CORE_FIXTURE_SQL = """
CREATE TABLE approvals (
    approval_id TEXT PRIMARY KEY,
    decision TEXT NOT NULL,
    subject_type TEXT,
    subject_id TEXT,
    subject_hash TEXT,
    task_id TEXT,
    requested_by_agent_id TEXT,
    expires_at TEXT,
    run_id TEXT
);
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    workspace_id TEXT,
    agent_id TEXT
);
CREATE TABLE audit_logs (
    audit_id TEXT PRIMARY KEY,
    entity_type TEXT,
    entity_id TEXT
);
CREATE TABLE artifacts (artifact_id TEXT PRIMARY KEY, run_id TEXT);
CREATE TABLE agents (
    agent_id TEXT PRIMARY KEY,
    status TEXT,
    permission_level TEXT,
    allowed_tools TEXT
);
CREATE TABLE workspace_agent_memberships (workspace_id TEXT, agent_id TEXT);
CREATE TABLE prepared_actions (
    action_id TEXT PRIMARY KEY,
    approval_id TEXT,
    workspace_id TEXT,
    task_id TEXT,
    run_id TEXT,
    requested_by_agent_id TEXT,
    action_type TEXT,
    target_resource TEXT,
    action_hash TEXT,
    status TEXT,
    expires_at TEXT
);
"""


class FakeProvider:
    def __init__(self):
        self.resume_calls = 0
        self.reconcile_calls = 0

    def capabilities(self):
        return {
            "schema_version": "openjiuwen-gateway-capabilities/v1",
            "status": "ready",
            "runtime_contract_version": "openjiuwen-runtime/v1",
            "openjiuwen_version": OPENJIUWEN_PINNED_VERSION,
            "capabilities": {
                "start_intent_token": True,
                "start_reconcile": True,
                "interrupt_intent_token": True,
                "interrupt_reconcile": True,
                "resume_intent_token": True,
                "resume_reconcile": True,
                "cancel_intent_token": True,
                "cancel_reconcile": True,
            },
            "read_only_probe": True,
        }

    def start(self, request):
        return {
            "state": "completed",
            "output_ref": "artifact:artifact_output",
            "start_intent_token": request["start_intent_token"],
        }

    def interrupt(self, runtime_request_id, reason, interrupt_intent_token):
        return {
            "state": "interrupted", "checkpoint_ref": "checkpoint_1",
            "interrupt_intent_token": interrupt_intent_token,
        }

    def resume(self, runtime_request_id, checkpoint_ref, resume_intent_token):
        self.resume_calls += 1
        return {
            "state": "running", "checkpoint_ref": checkpoint_ref,
            "resume_intent_token": resume_intent_token,
        }

    def cancel(self, runtime_request_id, cancel_intent_token):
        return {
            "state": "cancelled",
            "cancel_intent_token": cancel_intent_token,
        }

    def reconcile(
        self, runtime_request_id, resume_intent_token=None, cancel_intent_token=None,
        start_intent_token=None,
        interrupt_intent_token=None,
    ):
        self.reconcile_calls += 1
        return {
            "state": "running" if resume_intent_token else "completed",
            "output_ref": "artifact:artifact_output",
            **({"resume_intent_token": resume_intent_token} if resume_intent_token else {}),
            **({"cancel_intent_token": cancel_intent_token} if cancel_intent_token else {}),
            **({"start_intent_token": start_intent_token} if start_intent_token else {}),
            **({
                "state": "interrupted", "checkpoint_ref": "checkpoint_1",
                "interrupt_intent_token": interrupt_intent_token,
            } if interrupt_intent_token else {}),
        }


class TemplateAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(CORE_FIXTURE_SQL)
        self.conn.execute("INSERT INTO runs VALUES('run_1','ws_1',NULL)")
        self.conn.execute("INSERT INTO audit_logs VALUES('audit_1','runs','run_1')")
        self.conn.commit()

    def tearDown(self) -> None:
        self.conn.close()

    def post(self, path, body, workspace="ws_1"):
        result = handle_template_post(
            self.conn,
            path,
            body,
            workspace_id=workspace,
            actor_id="user_1",
        )
        self.assertIsNotNone(result)
        return result

    def insert_prepared(
        self,
        *,
        approval_id: str,
        operation: dict,
        action_id: str = "action_lifecycle",
        status: str = "approved",
    ) -> None:
        self.conn.execute(
            """INSERT INTO prepared_actions(
                   action_id,approval_id,workspace_id,run_id,
                   requested_by_agent_id,action_type,target_resource,
                   action_hash,status
               ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                action_id,
                approval_id,
                operation["workspace_id"],
                operation["prepared_run_id"],
                operation["actor_id"],
                f"template_lifecycle.{operation['operation']}",
                operation["operation_id"],
                operation["action_hash"],
                status,
            ),
        )

    def test_typed_manifest_health_and_catalog_routes(self) -> None:
        payload, status = self.post(
            "/api/v1/templates/manifests", {"manifest": manifest()}
        )
        self.assertEqual(status, 201)
        self.assertEqual(payload["template_id"], "research_lab")
        catalog, status = handle_template_get(
            self.conn,
            "/api/v1/templates",
            {},
            workspace_id="ws_1",
        )
        self.assertEqual(status, 200)
        self.assertEqual(catalog["contract_version"], "template-platform-api/v1")
        self.assertEqual(len(catalog["templates"]), 1)
        health, status = handle_template_get(
            self.conn,
            "/api/v1/templates/health",
            {},
            workspace_id="ws_1",
        )
        self.assertEqual(status, 200)
        self.assertFalse(health["canonical"])
        runtime_health, status = handle_template_get(
            self.conn,
            "/api/v1/templates/runtime/health",
            {},
            workspace_id="ws_1",
        )
        self.assertEqual(status, 200)
        self.assertEqual(runtime_health["contract_version"], "openjiuwen-runtime/v1")
        self.assertFalse(runtime_health["false_success"])
        provider = FakeProvider()
        runtime = OpenJiuwenRuntimeService(
            self.conn,
            provider=provider,
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 11),
        )
        runtime_health, status = handle_template_get(
            self.conn,
            "/api/v1/templates/runtime/health",
            {},
            workspace_id="ws_1",
            runtime_service=runtime,
        )
        self.assertEqual(status, 200)
        self.assertEqual(runtime_health["status"], "ready")
        self.assertTrue(runtime_health["provider_ready"])
        self.assertEqual(
            runtime_health["provider_capability_probe"],
            {"state": "ready", "method": "GET", "read_only": True},
        )
        self.assertEqual(
            runtime_health["remote_openjiuwen_version"], OPENJIUWEN_PINNED_VERSION
        )
        class FailingProbeProvider(FakeProvider):
            def capabilities(self):
                raise RuntimeError("remote secret")

        degraded_runtime = OpenJiuwenRuntimeService(
            self.conn,
            provider=FailingProbeProvider(),
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 11),
        )
        runtime_health, status = handle_template_get(
            self.conn,
            "/api/v1/templates/runtime/health",
            {},
            workspace_id="ws_1",
            runtime_service=degraded_runtime,
        )
        self.assertEqual(status, 200)
        self.assertEqual(runtime_health["status"], "degraded")
        self.assertFalse(runtime_health["provider_ready"])
        self.assertNotIn("remote secret", repr(runtime_health))
        metrics, status = handle_template_get(
            self.conn,
            "/api/v1/templates/metrics",
            {},
            workspace_id="ws_1",
        )
        self.assertEqual(status, 200)
        self.assertEqual(metrics["workspace_id"], "ws_1")
        self.assertEqual(metrics["contract_version"], "template-platform-metrics/v1")
        self.assertTrue(metrics["sensitive_payloads_omitted"])
        audit, status = handle_template_get(
            self.conn,
            "/api/v1/templates/audit",
            {"limit": ["10"]},
            workspace_id="ws_1",
        )
        self.assertEqual(status, 200)
        self.assertTrue(audit["payloads_omitted"])
        self.assertEqual(audit["events"], [])
        profiles, status = handle_template_get(
            self.conn,
            "/api/v1/templates/profiles",
            {},
            workspace_id="ws_1",
        )
        self.assertEqual(status, 200)
        self.assertEqual(profiles["profiles"], [])

    def test_unsigned_manifest_is_local_only_and_fails_closed_in_production(self) -> None:
        previous = os.environ.get("AGENTOPS_DEPLOYMENT_MODE")
        os.environ["AGENTOPS_DEPLOYMENT_MODE"] = "production"
        try:
            payload, status = self.post(
                "/api/v1/templates/manifests", {"manifest": manifest()}
            )
        finally:
            if previous is None:
                os.environ.pop("AGENTOPS_DEPLOYMENT_MODE", None)
            else:
                os.environ["AGENTOPS_DEPLOYMENT_MODE"] = previous
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "template.invalid_manifest")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_registry_packages_v1"
            ).fetchone()[0],
            0,
        )

    def test_lifecycle_route_binds_real_approval_run_audit_and_artifact(self) -> None:
        self.post("/api/v1/templates/manifests", {"manifest": manifest()})
        prepared, status = self.post(
            "/api/v1/templates/lifecycle/prepare",
            {
                "template_id": "research_lab",
                "operation": "install",
                "target_version": "1.0.0",
                "idempotency_key": "install_1",
                "run_id": "run_1",
                "audit_id": "audit_1",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(prepared["next_action"], "request_mis_approval")
        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,decision,subject_type,subject_id,subject_hash,run_id
               ) VALUES(?,?,?,?,?,?)""",
            (
                "approval_1",
                "approved",
                "template_lifecycle",
                prepared["operation_id"],
                prepared["action_hash"],
                "run_1",
            ),
        )
        self.conn.execute("INSERT INTO artifacts VALUES('artifact_1','run_1')")
        self.conn.commit()
        denied, status = self.post(
            f"/api/v1/templates/operations/{prepared['operation_id']}/approval",
            {"approval_id": "approval_1"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(denied["error"], "template.approval_invalid")
        self.insert_prepared(approval_id="approval_1", operation=prepared)
        self.conn.commit()
        approved, status = self.post(
            f"/api/v1/templates/operations/{prepared['operation_id']}/approval",
            {"approval_id": "approval_1"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(approved["status"], "approved")
        receipt, status = self.post(
            f"/api/v1/templates/operations/{prepared['operation_id']}/execute",
            {
                "run_id": "run_1",
                "audit_id": "audit_1",
                "artifact_ids": ["artifact_1"],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["final_state"], "installed")
        self.assertEqual(receipt["artifact_ids"], ["artifact_1"])

    def test_lifecycle_execute_rechecks_revoked_core_authority(self) -> None:
        self.post("/api/v1/templates/manifests", {"manifest": manifest()})
        prepared, _ = self.post(
            "/api/v1/templates/lifecycle/prepare",
            {
                "template_id": "research_lab",
                "operation": "install",
                "target_version": "1.0.0",
                "idempotency_key": "install_revoke",
                "run_id": "run_1",
                "audit_id": "audit_1",
            },
        )
        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,decision,subject_type,subject_id,subject_hash,run_id
               ) VALUES(?,?,?,?,?,?)""",
            (
                "approval_revoke",
                "approved",
                "template_lifecycle",
                prepared["operation_id"],
                prepared["action_hash"],
                "run_1",
            ),
        )
        self.insert_prepared(
            approval_id="approval_revoke",
            operation=prepared,
            action_id="action_revoke",
        )
        self.conn.commit()
        _, status = self.post(
            f"/api/v1/templates/operations/{prepared['operation_id']}/approval",
            {"approval_id": "approval_revoke"},
        )
        self.assertEqual(status, 200)
        self.conn.execute(
            "UPDATE prepared_actions SET status='rejected' WHERE approval_id='approval_revoke'"
        )
        self.conn.commit()
        payload, status = self.post(
            f"/api/v1/templates/operations/{prepared['operation_id']}/execute",
            {"run_id": "run_1", "audit_id": "audit_1"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "template.approval_invalid")
        self.assertIsNone(
            self.conn.execute(
                "SELECT 1 FROM template_installations_v1 WHERE workspace_id='ws_1'"
            ).fetchone()
        )

    def test_lifecycle_execution_atomically_consumes_core_prepared_action(self) -> None:
        self.post("/api/v1/templates/manifests", {"manifest": manifest()})
        operation, status = self.post(
            "/api/v1/templates/lifecycle/prepare",
            {
                "template_id": "research_lab",
                "operation": "install",
                "target_version": "1.0.0",
                "idempotency_key": "consume-core-action",
                "run_id": "run_1",
                "audit_id": "audit_1",
            },
        )
        self.assertEqual(status, 201)
        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,decision,subject_type,subject_id,subject_hash,run_id
               ) VALUES(?,?,?,?,?,?)""",
            (
                "approval_consume",
                "approved",
                "template_lifecycle",
                operation["operation_id"],
                operation["action_hash"],
                "run_1",
            ),
        )
        self.insert_prepared(
            approval_id="approval_consume", operation=operation, action_id="action_consume"
        )
        _, status = self.post(
            f"/api/v1/templates/operations/{operation['operation_id']}/approval",
            {"approval_id": "approval_consume"},
        )
        self.assertEqual(status, 200)
        receipt, status = self.post(
            f"/api/v1/templates/operations/{operation['operation_id']}/execute",
            {"run_id": "run_1", "audit_id": "audit_1"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM prepared_actions WHERE action_id='action_consume'"
            ).fetchone()[0],
            "consumed",
        )
        replay, status = self.post(
            f"/api/v1/templates/operations/{operation['operation_id']}/execute",
            {"run_id": "run_1", "audit_id": "audit_1"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay["receipt_id"], receipt["receipt_id"])

    def test_direct_service_mutation_cannot_bypass_mounted_core_authority(self) -> None:
        service = TemplatePlatformService(self.conn)
        service.initialize()
        service.register_manifest(versioned_manifest("1.0.0"))
        operation = service.prepare_lifecycle(
            workspace_id="ws_1", template_id="research_lab", operation="install",
            actor_id="user_1", idempotency_key="direct-bypass", target_version="1.0.0",
            run_id="run_1", audit_id="audit_1",
        )
        service.record_approval(
            operation["operation_id"], approval_id="approval_direct",
            approval_status="approved", approved_action_hash=operation["action_hash"],
        )
        with self.assertRaises(Exception):
            service.execute_lifecycle(
                operation["operation_id"], run_id="run_1", audit_id="audit_1"
            )
        self.assertIsNone(
            self.conn.execute(
                "SELECT 1 FROM template_installations_v1 WHERE workspace_id='ws_1'"
            ).fetchone()
        )

    def test_cross_workspace_and_forged_approval_are_rejected(self) -> None:
        self.post("/api/v1/templates/manifests", {"manifest": manifest()})
        payload, status = self.post(
            "/api/v1/templates/lifecycle/prepare",
            {
                "workspace_id": "ws_other",
                "template_id": "research_lab",
                "operation": "install",
                "target_version": "1.0.0",
                "idempotency_key": "install_other",
                "run_id": "run_1",
                "audit_id": "audit_1",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "template.cross_template_scope")

        prepared, _ = self.post(
            "/api/v1/templates/lifecycle/prepare",
            {
                "template_id": "research_lab",
                "operation": "install",
                "target_version": "1.0.0",
                "idempotency_key": "install_1",
                "run_id": "run_1",
                "audit_id": "audit_1",
            },
        )
        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,decision,subject_type,subject_id,subject_hash,run_id
               ) VALUES('approval_bad','approved','template_lifecycle',?,'bad','run_1')""",
            (prepared["operation_id"],),
        )
        self.conn.commit()
        payload, status = self.post(
            f"/api/v1/templates/operations/{prepared['operation_id']}/approval",
            {"approval_id": "approval_bad"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "template.action_hash_mismatch")

    def test_lifecycle_preview_requires_core_run_and_audit_readback(self) -> None:
        self.post("/api/v1/templates/manifests", {"manifest": manifest()})
        payload, status = self.post(
            "/api/v1/templates/lifecycle/prepare",
            {
                "template_id": "research_lab",
                "operation": "install",
                "target_version": "1.0.0",
                "idempotency_key": "missing_core",
                "run_id": "run_missing",
                "audit_id": "audit_missing",
            },
        )
        self.assertIn(status, {403, 404})
        self.assertIn(
            payload["error"],
            {"template.cross_template_scope", "template.receipt_invalid"},
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_lifecycle_operations_v1"
            ).fetchone()[0],
            0,
        )

        self.conn.execute(
            "INSERT INTO audit_logs VALUES('audit_wrong_run','runs','run_other')"
        )
        self.conn.commit()
        payload, status = self.post(
            "/api/v1/templates/lifecycle/prepare",
            {
                "template_id": "research_lab",
                "operation": "install",
                "target_version": "1.0.0",
                "idempotency_key": "wrong_audit_binding",
                "run_id": "run_1",
                "audit_id": "audit_wrong_run",
            },
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "template.receipt_invalid")

    def test_approval_execute_and_artifacts_are_bound_to_preview_run(self) -> None:
        self.post("/api/v1/templates/manifests", {"manifest": manifest()})
        prepared, _ = self.post(
            "/api/v1/templates/lifecycle/prepare",
            {
                "template_id": "research_lab",
                "operation": "install",
                "target_version": "1.0.0",
                "idempotency_key": "install_bound",
                "run_id": "run_1",
                "audit_id": "audit_1",
            },
        )
        self.conn.executemany(
            "INSERT OR IGNORE INTO runs VALUES(?,?,NULL)",
            (("run_1", "ws_1"), ("run_other", "ws_1")),
        )
        self.conn.executemany(
            "INSERT OR IGNORE INTO audit_logs VALUES(?,?,?)",
            (("audit_1", "runs", "run_1"), ("audit_other", "runs", "run_other")),
        )
        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,decision,subject_type,subject_id,subject_hash,run_id
               ) VALUES(?,?,?,?,?,?)""",
            (
                "approval_wrong_run",
                "approved",
                "template_lifecycle",
                prepared["operation_id"],
                prepared["action_hash"],
                "run_other",
            ),
        )
        self.conn.commit()
        payload, status = self.post(
            f"/api/v1/templates/operations/{prepared['operation_id']}/approval",
            {"approval_id": "approval_wrong_run"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "template.action_hash_mismatch")

        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,decision,subject_type,subject_id,subject_hash,run_id
               ) VALUES(?,?,?,?,?,?)""",
            (
                "approval_bound",
                "approved",
                "template_lifecycle",
                prepared["operation_id"],
                prepared["action_hash"],
                "run_1",
            ),
        )
        self.conn.execute("INSERT INTO artifacts VALUES('artifact_other','run_other')")
        self.insert_prepared(approval_id="approval_bound", operation=prepared)
        self.conn.commit()
        _, status = self.post(
            f"/api/v1/templates/operations/{prepared['operation_id']}/approval",
            {"approval_id": "approval_bound"},
        )
        self.assertEqual(status, 200)
        payload, status = self.post(
            f"/api/v1/templates/operations/{prepared['operation_id']}/execute",
            {"run_id": "run_other", "audit_id": "audit_1"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "template.action_hash_mismatch")
        payload, status = self.post(
            f"/api/v1/templates/operations/{prepared['operation_id']}/execute",
            {
                "run_id": "run_1",
                "audit_id": "audit_1",
                "artifact_ids": ["artifact_other"],
            },
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "template.receipt_invalid")

    def test_migration_dry_run_plan_and_receipt_are_checksum_bound(self) -> None:
        self.post("/api/v1/templates/manifests", {"manifest": manifest()})
        install, _ = self.post(
            "/api/v1/templates/lifecycle/prepare",
            {
                "template_id": "research_lab",
                "operation": "install",
                "target_version": "1.0.0",
                "idempotency_key": "migration_install",
                "run_id": "run_1",
                "audit_id": "audit_1",
            },
        )
        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,decision,subject_type,subject_id,subject_hash,run_id
               ) VALUES(?,?,?,?,?,?)""",
            ("approval_install", "approved", "template_lifecycle", install["operation_id"], install["action_hash"], "run_1"),
        )
        self.insert_prepared(approval_id="approval_install", operation=install)
        self.conn.commit()
        self.post(
            f"/api/v1/templates/operations/{install['operation_id']}/approval",
            {"approval_id": "approval_install"},
        )
        self.post(
            f"/api/v1/templates/operations/{install['operation_id']}/execute",
            {"run_id": "run_1", "audit_id": "audit_1"},
        )
        v2 = manifest()
        v2["version"] = "1.1.0"
        v2["migrations"] = [{
            **v2["migrations"][0],
            "id": "research_lab.migration.1_1_0",
            "from_version": "1.0.0",
            "to_version": "1.1.0",
            "checksum": "d" * 64,
        }]
        v2["integrity"]["content_sha256"] = manifest_content_sha256(v2)
        self.post("/api/v1/templates/manifests", {"manifest": v2})
        preview, status = self.post(
            "/api/v1/templates/migration/dry-run",
            {"template_id": "research_lab", "target_version": "1.1.0"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(preview["checksums"], {"research_lab.migration.1_1_0": "d" * 64})

    def test_restore_consumes_core_authority_and_replays_exact_receipt(self) -> None:
        service = TemplatePlatformService(self.conn)
        service.initialize()
        service.register_manifest(versioned_manifest("1.0.0"))
        service.register_manifest(versioned_manifest("1.1.0"))
        now = "2026-08-12T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO template_installations_v1(
                workspace_id,template_id,publisher,version,state,revision,installed_at,updated_at
            ) VALUES(?,?,?,?,?,?,?,?)""",
            ("ws_1", "research_lab", "agentops-mis", "1.0.0", "active", 1, now, now),
        )
        operation = service.prepare_lifecycle(
            workspace_id="ws_1", template_id="research_lab", operation="upgrade",
            actor_id="user_1", idempotency_key="restore-api", target_version="1.1.0",
            run_id="run_1", audit_id="audit_1",
        )
        service.record_approval(
            operation["operation_id"], approval_id="approval_restore",
            approval_status="approved", approved_action_hash=operation["action_hash"],
        )
        backup = service.create_migration_backup(operation["operation_id"])
        self.conn.execute(
            "UPDATE template_lifecycle_operations_v1 SET status='failed' WHERE operation_id=?",
            (operation["operation_id"],),
        )
        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,decision,subject_type,subject_id,subject_hash,run_id
               ) VALUES(?,?,?,?,?,?)""",
            ("approval_restore", "approved", "template_lifecycle", operation["operation_id"], operation["action_hash"], "run_1"),
        )
        self.insert_prepared(
            approval_id="approval_restore", operation=operation, action_id="action_restore"
        )
        body = {
            "backup_id": backup["backup_id"], "action_hash": operation["action_hash"],
            "run_id": "run_1", "audit_id": "audit_1",
        }
        restored, status = self.post(
            f"/api/v1/templates/operations/{operation['operation_id']}/restore", body
        )
        self.assertEqual(status, 200)
        self.assertTrue(restored["restored"])
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM prepared_actions WHERE action_id='action_restore'"
            ).fetchone()[0],
            "consumed",
        )
        replay, status = self.post(
            f"/api/v1/templates/operations/{operation['operation_id']}/restore", body
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay["restore_receipt_id"], restored["restore_receipt_id"])
        forged, status = self.post(
            f"/api/v1/templates/operations/{operation['operation_id']}/restore",
            {**body, "backup_id": "tplbackup_forged"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(forged["error"], "template.idempotency_conflict")

    def test_runtime_routes_require_core_scope_policy_and_prepared_action(self) -> None:
        registered, _ = self.post(
            "/api/v1/templates/manifests", {"manifest": manifest()}
        )
        self.conn.execute(
            """INSERT INTO template_installations_v1(
                workspace_id,template_id,publisher,version,state,revision,installed_at,updated_at
            ) VALUES('ws_1','research_lab','agentops-mis','1.0.0','active',1,'now','now')"""
        )
        self.conn.execute("INSERT INTO runs VALUES('run_runtime','ws_1','agent_1')")
        self.conn.execute(
            "INSERT INTO agents VALUES('agent_1','running','standard','[\"research_lab.tool.local\"]')"
        )
        self.conn.execute(
            "INSERT INTO workspace_agent_memberships VALUES('ws_1','agent_1')"
        )
        self.conn.execute("INSERT INTO artifacts VALUES('artifact_input','run_runtime')")
        self.conn.execute("INSERT INTO artifacts VALUES('artifact_output','run_runtime')")
        self.conn.commit()
        policy_hash = canonical_json_sha256(
            {
                "workspace_id": "ws_1",
                "template_id": "research_lab",
                "manifest_hash": registered["manifest_hash"],
                "agent_id": "agent_1",
                "permission_level": "standard",
                "allowed_tools": '["research_lab.tool.local"]',
            }
        )
        provider = FakeProvider()
        runtime = OpenJiuwenRuntimeService(
            self.conn,
            provider=provider,
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 11),
        )
        body = {
            "runtime_request_id": "runtime_1",
            "project_id": "project_1",
            "template_id": "research_lab",
            "run_id": "run_runtime",
            "agent_id": "agent_1",
            "provider": "openjiuwen",
            "model": "test-model",
            "policy_hash": policy_hash,
            "idempotency_key": "runtime_key_1",
            "input_ref": "artifact:artifact_input",
            "expected_output_schema": {
                "type": "object",
                "properties": {"summary": {"type": "string"}},
                "required": ["summary"],
            },
            "expected_output_schema_version": "research-summary/v1",
        }
        payload, status = handle_template_post(
            self.conn,
            "/api/v1/templates/runtime/start",
            {**body, "policy_hash": "0" * 64},
            workspace_id="ws_1",
            actor_id="agent_1",
            runtime_service=runtime,
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "template.permission_denied")
        payload, status = handle_template_post(
            self.conn,
            "/api/v1/templates/runtime/start",
            body,
            workspace_id="ws_1",
            actor_id="agent_1",
            runtime_service=runtime,
        )
        self.assertEqual(status, 201)
        self.assertEqual(payload["state"], "completed")
        self.assertEqual(payload["output_schema_version"], "research-summary/v1")
        self.assertEqual(
            payload["expected_output_schema"], body["expected_output_schema"]
        )
        self.assertEqual(
            payload["cancel_action_hash"],
            canonical_json_sha256(
                {"runtime_request_id": "runtime_1", "operation": "cancel"}
            ),
        )

        runtime._set_state("runtime_1", RuntimeState.RUNNING)
        runtime.interrupt("runtime_1", "prepare governed resume")
        runtime.wait_for_approval(
            "runtime_1",
            action_hash="e" * 64,
            checkpoint_ref="checkpoint_1",
            tool_call_id="tool_1",
        )
        payload, status = handle_template_post(
            self.conn,
            "/api/v1/templates/runtime/runtime_1/resume",
            {
                "checkpoint_ref": "checkpoint_1",
                "action_hash": "e" * 64,
                "approval_id": "forged",
            },
            workspace_id="ws_1",
            actor_id="agent_1",
            runtime_service=runtime,
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "template.approval_invalid")
        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,decision,subject_type,subject_id,subject_hash,
                   task_id,requested_by_agent_id,run_id
               ) VALUES('approval_resume','approved','template_runtime','runtime_1',?,
                        'task_runtime','agent_1','run_runtime')""",
            ("e" * 64,),
        )
        self.conn.execute(
            """INSERT INTO prepared_actions(
                   action_id,approval_id,workspace_id,task_id,run_id,
                   requested_by_agent_id,action_type,target_resource,
                   action_hash,status
               ) VALUES('action_1','approval_resume','ws_1','task_runtime',
                        'run_runtime','agent_1','template_runtime.resume',
                        'runtime_1',?,'approved')""",
            ("e" * 64,),
        )
        self.conn.commit()
        payload, status = handle_template_post(
            self.conn,
            "/api/v1/templates/runtime/runtime_1/resume",
            {
                "checkpoint_ref": "checkpoint_1",
                "action_hash": "e" * 64,
                "approval_id": "approval_resume",
            },
            workspace_id="ws_1",
            actor_id="agent_1",
            runtime_service=runtime,
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["approval_ids"], ["approval_resume"])
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM prepared_actions WHERE action_id='action_1'"
            ).fetchone()[0],
            "consumed",
        )
        self.assertEqual(provider.resume_calls, 1)
        self.assertEqual(provider.reconcile_calls, 0)

        # Model a crash after provider success but before its receipt is durable.
        # The durable intent must make API readback accept the consumed action,
        # and the retry must reconcile instead of dispatching resume again.
        self.conn.execute(
            "DELETE FROM template_runtime_receipts_v1 WHERE approval_ids_json != '[]'"
        )
        self.conn.execute(
            """UPDATE template_runtime_resume_intents_v1
               SET status='dispatched' WHERE runtime_request_id='runtime_1'"""
        )
        self.conn.execute(
            """UPDATE template_runtime_requests_v1
               SET state='resuming' WHERE runtime_request_id='runtime_1'"""
        )
        self.conn.commit()
        payload, status = handle_template_post(
            self.conn,
            "/api/v1/templates/runtime/runtime_1/resume",
            {
                "checkpoint_ref": "checkpoint_1",
                "action_hash": "e" * 64,
                "approval_id": "approval_resume",
            },
            workspace_id="ws_1",
            actor_id="agent_1",
            runtime_service=runtime,
        )
        self.assertEqual(status, 200)
        self.assertEqual(provider.resume_calls, 1)
        self.assertEqual(provider.reconcile_calls, 1)
        cancel_hash = payload["cancel_action_hash"]
        payload, status = handle_template_post(
            self.conn,
            "/api/v1/templates/runtime/runtime_1/cancel",
            {"action_hash": cancel_hash},
            workspace_id="ws_1",
            actor_id="agent_1",
            runtime_service=runtime,
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "cancelled")
        self.assertEqual(payload["cancel_action_hash"], cancel_hash)

    def test_non_template_path_is_not_claimed(self) -> None:
        self.assertIsNone(
            handle_template_get(
                self.conn, "/api/tasks", {}, workspace_id="ws_1"
            )
        )
        self.assertIsNone(
            handle_template_post(
                self.conn,
                "/api/tasks",
                {},
                workspace_id="ws_1",
                actor_id="user_1",
            )
        )


if __name__ == "__main__":
    unittest.main()
