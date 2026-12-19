from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from template_runtime.core_receipt_issuer import CoreReceiptIssuer
from template_runtime.contracts import canonical_json_sha256
from template_runtime.research_http import (
    ResearchHTTPBridge,
    dispatch_research_http,
    research_route_references,
)
from template_runtime.research_core import ResearchCoreAdapter
from tests.templates.research_lab.support import (
    TEST_KEY_ID,
    TEST_PRIVATE_KEY,
    TEST_PUBLIC_KEY,
)


class _Core:
    def assert_core_references(self, *, workspace_id, references):
        if references["run_id"] != "run_1":
            raise ValueError("Core graph mismatch")


class _API:
    def __init__(self) -> None:
        self.calls = []

    def dispatch(self, *, method, path, body, refs):
        self.calls.append((method, path, dict(body), refs))
        return 200, {
            "api_version": "template-platform-api/v1",
            "data": {"actor_id": refs.actor_id, "workspace_id": refs.workspace_id},
        }


class _DeniedAPI(_API):
    def dispatch(self, *, method, path, body, refs):
        raise PermissionError("role denied")


class ResearchHTTPBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.api = _API()
        self.bridge = ResearchHTTPBridge(self.conn, core=_Core(), api=self.api)
        self.route = {
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
        }

    def tearDown(self) -> None:
        self.conn.close()

    def test_bound_auth_dispatches_and_ignores_no_caller_authority(self) -> None:
        status, payload = self.bridge.dispatch(
            method="GET",
            path="/api/v1/templates/research_lab/health",
            body={},
            auth_context={
                "mode": "human_session",
                "workspace_id": "ws_1",
                "account_id": "user_1",
            },
            route_references=self.route,
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"], {"actor_id": "user_1", "workspace_id": "ws_1"})
        self.assertEqual(len(self.api.calls), 1)

    def test_body_authority_and_unbound_auth_fail_before_api(self) -> None:
        status, payload = self.bridge.dispatch(
            method="POST",
            path="/api/v1/templates/research_lab/projects",
            body={"actor_id": "caller", "workspace_id": "other"},
            auth_context={
                "mode": "human_session",
                "workspace_id": "ws_1",
                "account_id": "user_1",
            },
            route_references=self.route,
        )
        self.assertEqual((status, payload["error"]["code"]), (403, "research.auth_scope_override"))
        status, payload = self.bridge.dispatch(
            method="GET",
            path="/api/v1/templates/research_lab/health",
            body={},
            auth_context={
                "mode": "global_api_key",
                "workspace_id": "ws_1",
                "agent_id": "header_agent",
            },
            route_references=self.route,
        )
        self.assertEqual((status, payload["error"]["code"]), (401, "research.authentication_required"))
        self.assertEqual(self.api.calls, [])

    def test_graph_mismatch_fails_before_api(self) -> None:
        status, payload = self.bridge.dispatch(
            method="GET",
            path="/api/v1/templates/research_lab/health",
            body={},
            auth_context={
                "mode": "agent_session",
                "workspace_id": "ws_1",
                "agent_id": "agent_1",
            },
            route_references={**self.route, "run_id": "run_other"},
        )
        self.assertEqual((status, payload["error"]["code"]), (403, "research.core_scope_invalid"))
        status, payload = dispatch_research_http(
            self.conn,
            method="GET",
            path="/api/v1/templates/research_lab/health",
            body={},
            query={**{key: [value] for key, value in self.route.items()}, "actor_id": ["forged"]},
            auth_context={
                "mode": "human_session",
                "workspace_id": "ws_1",
                "account_id": "user_1",
            },
        )
        self.assertEqual(
            (status, payload["error"]["code"]),
            (403, "research.auth_scope_override"),
        )
        self.assertEqual(self.api.calls, [])

    def test_api_permission_denial_is_not_misreported_as_server_error(self) -> None:
        bridge = ResearchHTTPBridge(self.conn, core=_Core(), api=_DeniedAPI())
        status, payload = bridge.dispatch(
            method="GET",
            path="/api/v1/templates/research_lab/health",
            body={},
            auth_context={
                "mode": "human_session",
                "workspace_id": "ws_1",
                "account_id": "user_1",
            },
            route_references=self.route,
        )
        self.assertEqual((status, payload["error"]["code"]), (403, "research.permission_denied"))

    def test_server_entrypoint_requires_exact_query_refs_and_fails_closed(self) -> None:
        self.assertEqual(
            research_route_references({key: [value] for key, value in self.route.items()}),
            self.route,
        )
        status, payload = dispatch_research_http(
            self.conn,
            method="GET",
            path="/api/v1/templates/research_lab/health",
            body={},
            query={"project_id": ["prj_1"]},
            auth_context={
                "mode": "human_session",
                "workspace_id": "ws_1",
                "account_id": "user_1",
            },
        )
        self.assertEqual((status, payload["error"]["code"]), (400, "research.core_references_invalid"))
        status, payload = dispatch_research_http(
            self.conn,
            method="GET",
            path="/api/v1/templates/research_lab/health",
            body={},
            query={key: [value] for key, value in self.route.items()},
            auth_context={"mode": "global_api_key"},
        )
        self.assertEqual(
            (status, payload["error"]["code"]),
            (401, "research.authentication_required"),
        )
        with mock.patch(
            "template_runtime.research_http.build_research_http_bridge",
            side_effect=RuntimeError("Core receipt signer is not configured"),
        ):
            status, payload = dispatch_research_http(
                self.conn,
                method="GET",
                path="/api/v1/templates/research_lab/health",
                body={},
                query={key: [value] for key, value in self.route.items()},
                auth_context={"mode": "human_session"},
            )
        self.assertEqual(
            (status, payload["error"]["code"], payload["false_success_omitted"]),
            (503, "research.production_composition_unavailable", True),
        )

    def test_real_bridge_accepts_active_core_grant_and_rejects_revocation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.conn.close()
            core_database = Path(directory) / "core.sqlite3"
            self.conn = sqlite3.connect(core_database, isolation_level=None)
            self.conn.row_factory = sqlite3.Row
            trust_store = Path(directory) / "trust.json"
            trust_store.write_text(json.dumps({"keys": {TEST_KEY_ID: {
                "algorithm": "ed25519",
                "revoked": False,
                "purposes": [
                    "research.domain-record-commit.v1",
                    "research.outbox-event-commit.v1",
                    "research.runtime-receipt.v1",
                    "research.runtime-output-attestation.v1",
                    "research.runtime-resume-authorization.v1",
                    "research.runtime-resume-receipt.v1",
                    "research.runtime-output-commit.v1",
                    "research.permission-decision.v1",
                    "research.operation-execute.v1",
                    "research.literature-search-artifacts.v1",
                    "research.core-authority.artifact.v1",
                    "research.execution-authorization.v1",
                    "research.migration-backup-once.v1",
                    "research.migration-apply.v1",
                    "research.migration-restore.v1",
                ],
                "public_key_pem": TEST_PUBLIC_KEY.read_text(encoding="utf-8"),
            }}}), encoding="utf-8")
            trust_store.chmod(0o600)
            environment = {
                "AGENTOPS_CORE_RECEIPT_SIGNING_KEY": str(TEST_PRIVATE_KEY),
                "AGENTOPS_CORE_RECEIPT_SIGNING_KEY_ID": TEST_KEY_ID,
                "AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(trust_store),
                "AGENTOPS_DB_PATH": str(core_database),
            }
            self.conn.executescript(
                """
                CREATE TABLE tasks(task_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL);
                CREATE TABLE agents(agent_id TEXT PRIMARY KEY);
                CREATE TABLE users(user_id TEXT PRIMARY KEY);
                CREATE TABLE agent_plans(
                  plan_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,run_id TEXT,
                  agent_id TEXT,status TEXT
                );
                CREATE TABLE runs(
                  run_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,agent_id TEXT,
                  agent_plan_id TEXT,status TEXT
                );
                INSERT INTO tasks VALUES('task_1','ws_1');
                INSERT INTO agents VALUES('agent_1');
                INSERT INTO agent_plans VALUES('plan_1','ws_1','task_1','run_1','agent_1','approved');
                INSERT INTO runs VALUES('run_1','ws_1','task_1','agent_1','plan_1','running');
                """
            )
            with mock.patch.dict(os.environ, environment, clear=False):
                core = ResearchCoreAdapter(
                    self.conn, issuer=CoreReceiptIssuer.from_environment(required=True),
                )
                core.initialize()
                core.register_project(
                    workspace_id="ws_1", project_id="prj_1",
                    created_at="2026-08-12T00:00:00Z",
                )
                core.register_core_authority_record(
                    authority="permission", record_id="perm_read_1",
                    workspace_id="ws_1", project_id="prj_1",
                    payload={
                        "workspace_id": "ws_1", "project_id": "prj_1",
                        "permission_id": "perm_read_1", "template_id": "research_lab",
                        "actor_id": "agent_1", "action": "research_lab.permission.read",
                        "scope": "template", "scope_id": "research_lab",
                        "decision": "allow",
                    },
                    created_at="2026-08-12T00:00:00Z",
                )
                query = {key: [value] for key, value in self.route.items()}
                auth = {
                    "mode": "agent_token", "workspace_id": "ws_1",
                    "agent_id": "agent_1", "scopes": ["research:read"],
                }
                status, payload = dispatch_research_http(
                    self.conn, method="GET",
                    path="/api/v1/templates/research_lab/health",
                    body={}, query=query, auth_context=auth,
                )
                self.assertEqual(
                    (
                        status, payload.get("state"),
                        payload.get("false_success_omitted"),
                    ),
                    (503, "degraded", True),
                    payload,
                )
                self.assertEqual(
                    payload["diagnostics"]["local_execution_supervisor"],
                    {
                        "state": "unavailable",
                        "durable_supervisor_available": False,
                        "terminal_envelope_consumer": "contract_only",
                        "durable_cancel_intent": "ready",
                        "cancel_signal_dispatch": "unavailable",
                        "supervisor_producer": "unavailable",
                        "supervisor_identity_prebound": False,
                        "protected_key_custody_verified": False,
                        "same_uid_sidecar_trusted": False,
                        "worker_restart_terminal_supervision_verified": False,
                    },
                )
                status, payload = dispatch_research_http(
                    self.conn, method="GET",
                    path="/api/v1/templates/research_lab/settings",
                    body={}, query=query, auth_context=auth,
                )
                self.assertEqual(status, 200, payload)
                self.assertTrue(payload["data"]["read_operations_mounted"])
                self.assertTrue(payload["data"]["mutation_operations_mounted"])
                self.assertEqual(
                    payload["data"]["mounted_write_operations"],
                    (
                        "attempts/cancel", "attempts/reconcile", "attempts/start",
                        "budgets/evaluate", "claims/decide",
                        "evidence/invalidate", "exports/bdci",
                        "literature/search", "memory/candidate",
                        "migration/apply", "migration/dry-run",
                        "migration/restore", "runtime/resume",
                    ),
                )
                self.assertFalse(payload["data"]["all_declared_mutations_mounted"])
                status, preview = dispatch_research_http(
                    self.conn, method="POST",
                    path="/api/v1/templates/research_lab/migration/dry-run",
                    body={
                        "idempotency_key": "migration_dry_run_1",
                        "requested_at": "2026-08-12T00:00:00Z",
                        "target_version": "1.0.0",
                    }, query=query, auth_context=auth,
                )
                self.assertEqual(status, 200, preview)
                self.assertEqual(
                    (
                        preview["data"]["source_state"],
                        preview["data"]["record_count"],
                        preview["data"]["requires_apply"],
                        preview["data"]["caller_records_accepted"],
                    ),
                    ("absent", 0, False, False),
                )
                core.register_core_authority_record(
                    authority="permission", record_id="perm_write_1",
                    workspace_id="ws_1", project_id="prj_1",
                    payload={
                        "workspace_id": "ws_1", "project_id": "prj_1",
                        "permission_id": "perm_write_1", "template_id": "research_lab",
                        "actor_id": "agent_1",
                        "action": "research_lab.permission.experiment.write",
                        "scope": "project", "scope_id": "prj_1", "decision": "allow",
                    },
                    created_at="2026-08-12T00:00:00Z",
                )
                core.register_core_authority_record(
                    authority="permission", record_id="perm_compute_1",
                    workspace_id="ws_1", project_id="prj_1",
                    payload={
                        "workspace_id": "ws_1", "project_id": "prj_1",
                        "permission_id": "perm_compute_1",
                        "template_id": "research_lab", "actor_id": "agent_1",
                        "action": "research_lab.permission.compute.local",
                        "scope": "run", "scope_id": "run_1",
                        "decision": "allow",
                    },
                    created_at="2026-08-12T00:00:00Z",
                )
                core.register_core_authority_record(
                    authority="permission", record_id="perm_cancel_1",
                    workspace_id="ws_1", project_id="prj_1",
                    payload={
                        "workspace_id": "ws_1", "project_id": "prj_1",
                        "permission_id": "perm_cancel_1",
                        "template_id": "research_lab", "actor_id": "agent_1",
                        "action": "research_lab.permission.compute.cancel",
                        "scope": "run", "scope_id": "run_1",
                        "decision": "allow",
                    },
                    created_at="2026-08-12T00:00:00Z",
                )
                status, unavailable_reconcile = dispatch_research_http(
                    self.conn, method="POST",
                    path="/api/v1/templates/research_lab/attempts/reconcile",
                    body={
                        "idempotency_key": "reconcile_missing_1",
                        "requested_at": "2026-08-12T00:00:00Z",
                        "attempt_id": "attempt_missing",
                    }, query=query, auth_context=auth,
                )
                self.assertEqual(
                    (
                        status,
                        unavailable_reconcile["error"]["code"],
                    ),
                    (404, "research.local_execution_not_found"),
                )
                self.assertIsNone(
                    self.conn.execute(
                        """SELECT 1 FROM template_research_operations_v1
                           WHERE operation='attempts/reconcile'"""
                    ).fetchone()
                )
                self.conn.execute(
                    "UPDATE runs SET status='blocked' WHERE run_id='run_1'"
                )
                status, unavailable_cancel = dispatch_research_http(
                    self.conn, method="POST",
                    path="/api/v1/templates/research_lab/attempts/cancel",
                    body={
                        "idempotency_key": "cancel_missing_1",
                        "requested_at": "2026-08-12T00:00:00Z",
                        "attempt_id": "attempt_missing",
                        "prepared_action_id": "pa_cancel_missing",
                        "approval_id": "apr_cancel_missing",
                    }, query=query, auth_context=auth,
                )
                self.assertEqual(
                    (
                        status, unavailable_cancel["error"]["code"],
                        self.conn.execute(
                            "SELECT status FROM runs WHERE run_id='run_1'"
                        ).fetchone()[0],
                    ),
                    (404, "research.local_execution_not_found", "blocked"),
                )
                self.conn.execute(
                    "UPDATE runs SET status='running' WHERE run_id='run_1'"
                )
                core.register_core_authority_record(
                    authority="artifact", record_id="artifact_memory_1",
                    workspace_id="ws_1", project_id="prj_1",
                    payload={
                        "workspace_id": "ws_1", "project_id": "prj_1",
                        "artifact_id": "artifact_memory_1", "run_id": "run_1",
                        "sha256": "b" * 64, "sha256_verified": True,
                    },
                    created_at="2026-08-12T00:00:00Z",
                )
                status, memory = dispatch_research_http(
                    self.conn, method="POST",
                    path="/api/v1/templates/research_lab/memory/candidate",
                    body={
                        "idempotency_key": "memory_candidate_1",
                        "requested_at": "2026-08-12T00:00:00Z",
                        "memory_type": "artifact_summary",
                        "canonical_text": "Verified Research Artifact summary.",
                        "source_artifact_id": "artifact_memory_1",
                        "confidence": 0.8,
                        "ttl_review_due_at": "2027-01-01T00:00:00Z",
                    }, query=query, auth_context=auth,
                )
                self.assertEqual(status, 200, memory)
                self.assertEqual(memory["data"]["review_status"], "candidate")
                self.assertFalse(memory["data"]["promotion_performed"])
                self.assertRegex(memory["data"]["canonical_text_sha256"], r"^[0-9a-f]{64}$")
                self.assertRegex(memory["data"]["value_hash"], r"^[0-9a-f]{64}$")
                self.assertNotIn("canonical_text", memory["data"])
                status, replayed_memory = dispatch_research_http(
                    self.conn, method="POST",
                    path="/api/v1/templates/research_lab/memory/candidate",
                    body={
                        "idempotency_key": "memory_candidate_1",
                        "requested_at": "2026-08-12T00:00:00Z",
                        "memory_type": "artifact_summary",
                        "canonical_text": "Verified Research Artifact summary.",
                        "source_artifact_id": "artifact_memory_1", "confidence": 0.8,
                        "ttl_review_due_at": "2027-01-01T00:00:00Z",
                    }, query=query, auth_context=auth,
                )
                self.assertEqual((status, replayed_memory["data"]), (200, memory["data"]))
                status, memories = dispatch_research_http(
                    self.conn, method="GET",
                    path="/api/v1/templates/research_lab/memory",
                    body={}, query=query, auth_context=auth,
                )
                self.assertEqual(status, 200, memories)
                self.assertEqual(
                    [(item["memory_id"], item["review_status"]) for item in memories["data"]["items"]],
                    [(memory["data"]["memory_id"], "candidate")],
                )
                candidate = memories["data"]["items"][0]
                self.assertEqual(candidate["canonical_text_sha256"], memory["data"]["canonical_text_sha256"])
                self.assertEqual(candidate["value_hash"], memory["data"]["value_hash"])
                self.assertEqual(
                    (candidate["workspace_id"], candidate["project_id"], candidate["task_id"], candidate["run_id"]),
                    ("ws_1", "prj_1", "task_1", "run_1"),
                )
                self.assertNotIn("canonical_text", candidate)
                self.assertNotIn("idempotency_key", candidate)
                self.conn.execute(
                    """UPDATE template_core_research_memory_candidates_v1
                       SET canonical_text='tampered candidate' WHERE memory_id=?""",
                    (candidate["memory_id"],),
                )
                status, tampered_memory = dispatch_research_http(
                    self.conn, method="GET",
                    path="/api/v1/templates/research_lab/memory",
                    body={}, query=query, auth_context=auth,
                )
                self.assertEqual(status, 422, tampered_memory)
                self.assertEqual(
                    tampered_memory["error"]["code"],
                    "research.memory_candidate_integrity_invalid",
                )
                self.conn.execute(
                    """UPDATE template_core_research_memory_candidates_v1
                       SET canonical_text='Verified Research Artifact summary.'
                       WHERE memory_id=?""",
                    (candidate["memory_id"],),
                )
                attempt = {
                    "job_attempt_id": "attempt:real", "trial_id": "trial:real",
                    "experiment_id": "experiment:real", "attempt_number": 1,
                    "executor": "local", "state": "running",
                    "heartbeat_at": "2026-08-12T00:00:00Z",
                    "checkpoint_id": None, "workspace_id": "ws_1",
                    "project_id": "prj_1", "task_id": "task_1",
                    "run_id": "run_1", "idempotency_key": "attempt-real",
                    "created_at": "2026-08-12T00:00:00Z",
                }
                event = {
                    "event_id": "event:attempt-real",
                    "event_type": "research_lab.domain.changed",
                    "schema_version": "template-event/v1", "workspace_id": "ws_1",
                    "project_id": "prj_1", "template_id": "research_lab",
                    "profile_id": None, "task_id": "task_1", "run_id": "run_1",
                    "actor": {"type": "agent", "id": "agent_1"},
                    "occurred_at": "2026-08-12T00:00:00Z",
                    "idempotency_key": "attempt-real", "correlation_id": "run_1",
                    "sequence": 0,
                    "payload": {
                        "kind": "job_attempt", "record_id": "attempt:real",
                        "record_hash": canonical_json_sha256(attempt),
                    },
                    "evidence_refs": [],
                }
                core.transact_domain_records_and_events(
                    namespace="research_lab", workspace_id="ws_1",
                    operations=({
                        "kind": "job_attempt", "record_id": "attempt:real",
                        "expected_version": None, "value": attempt,
                    },),
                    events=(event,),
                )
                status, payload = dispatch_research_http(
                    self.conn, method="GET",
                    path="/api/v1/templates/research_lab/attempts/attempt:real/logs",
                    body={}, query=query, auth_context=auth,
                )
                self.assertEqual(status, 200, payload)
                self.assertEqual(payload["data"]["state"], "ready")
                self.assertEqual(
                    payload["data"]["observation_level"],
                    "exact_core_persisted_revisions",
                )
                self.assertEqual(payload["data"]["current"]["state"], "running")
                self.assertEqual(len(payload["data"]["items"]), 1)
                canonical_attempt_json = json.dumps(
                    attempt, sort_keys=True, separators=(",", ":"),
                )
                self.conn.execute(
                    """UPDATE template_domain_records_v1 SET value_json=?
                       WHERE workspace_id='ws_1' AND project_id='prj_1'
                         AND namespace='research_lab' AND kind='job_attempt'
                         AND record_id='attempt:real'""",
                    ("{",),
                )
                status, payload = dispatch_research_http(
                    self.conn, method="GET",
                    path="/api/v1/templates/research_lab/attempts/attempt:real/logs",
                    body={}, query=query, auth_context=auth,
                )
                self.assertEqual(
                    (status, payload["error"]["code"]),
                    (503, "research.attempt_log_storage_unavailable"),
                )
                self.conn.execute(
                    """UPDATE template_domain_records_v1
                       SET value_json=?,version='corrupt'
                       WHERE workspace_id='ws_1' AND project_id='prj_1'
                         AND namespace='research_lab' AND kind='job_attempt'
                         AND record_id='attempt:real'""",
                    (canonical_attempt_json,),
                )
                status, payload = dispatch_research_http(
                    self.conn, method="GET",
                    path="/api/v1/templates/research_lab/attempts/attempt:real/logs",
                    body={}, query=query, auth_context=auth,
                )
                self.assertEqual(
                    (status, payload["error"]["code"]),
                    (503, "research.attempt_log_storage_unavailable"),
                )
                core.register_core_authority_record(
                    authority="permission", record_id="perm_write_1",
                    workspace_id="ws_1", project_id="prj_1",
                    payload={
                        "workspace_id": "ws_1", "project_id": "prj_1",
                        "permission_id": "perm_write_1", "template_id": "research_lab",
                        "actor_id": "agent_1",
                        "action": "research_lab.permission.experiment.write",
                        "scope": "project", "scope_id": "prj_1",
                        "decision": "allow",
                    },
                    created_at="2026-08-12T00:00:00Z",
                )
                status, payload = dispatch_research_http(
                    self.conn, method="POST",
                    path="/api/v1/templates/research_lab/budgets/evaluate",
                    body={
                        "idempotency_key": "budget_1",
                        "requested_at": "2026-08-12T00:00:00Z",
                        "budget": {
                            "gpu_hours": 10,
                            "max_tokens": 1000,
                            "model_cost_usd": 50,
                            "max_concurrency": 2,
                            "max_retries": 1,
                            "timeout_seconds": 300,
                            "approval_gpu_hour_threshold": 2,
                            "approval_cost_threshold_usd": 10,
                        },
                        "consumed": {
                            "gpu_hours": 9, "tokens": 100, "cost_usd": 0,
                        },
                        "request": {
                            "gpu_hours": 2, "tokens": 10, "cost_usd": 12,
                        },
                        "stage": "pilot",
                    }, query=query,
                    auth_context=auth,
                )
                self.assertEqual(status, 200, payload)
                self.assertFalse(payload["data"]["allowed"])
                self.assertTrue(payload["data"]["approval_required"])
                self.assertTrue(payload["data"]["committed"])
                status, replay = dispatch_research_http(
                    self.conn, method="POST",
                    path="/api/v1/templates/research_lab/budgets/evaluate",
                    body={
                        "idempotency_key": "budget_1",
                        "requested_at": "2026-08-12T00:00:00Z",
                        "budget": {
                            "gpu_hours": 10, "max_tokens": 1000,
                            "model_cost_usd": 50, "max_concurrency": 2,
                            "max_retries": 1, "timeout_seconds": 300,
                            "approval_gpu_hour_threshold": 2,
                            "approval_cost_threshold_usd": 10,
                        },
                        "consumed": {"gpu_hours": 9, "tokens": 100, "cost_usd": 0},
                        "request": {"gpu_hours": 2, "tokens": 10, "cost_usd": 12},
                        "stage": "pilot",
                    }, query=query, auth_context=auth,
                )
                self.assertEqual(status, 200, replay)
                self.assertEqual(payload["data"], replay["data"])
                status, conflict = dispatch_research_http(
                    self.conn, method="POST",
                    path="/api/v1/templates/research_lab/budgets/evaluate",
                    body={
                        "idempotency_key": "budget_1",
                        "requested_at": "2026-08-12T00:00:00Z",
                        "budget": {
                            "gpu_hours": 10, "max_tokens": 1000,
                            "model_cost_usd": 50, "max_concurrency": 2,
                            "max_retries": 1, "timeout_seconds": 300,
                            "approval_gpu_hour_threshold": 2,
                            "approval_cost_threshold_usd": 10,
                        },
                        "consumed": {"gpu_hours": 9, "tokens": 100, "cost_usd": 0},
                        "request": {"gpu_hours": 3, "tokens": 10, "cost_usd": 12},
                        "stage": "pilot",
                    }, query=query, auth_context=auth,
                )
                self.assertEqual(
                    (status, conflict["error"]["code"]),
                    (409, "research.operation_idempotency_conflict"),
                )
                self.assertEqual(
                    self.conn.execute(
                        """SELECT COUNT(*) FROM template_research_operations_v1
                           WHERE operation='budgets/evaluate' AND status='committed'"""
                    ).fetchone()[0],
                    1,
                )
                self.conn.execute(
                    """UPDATE template_core_research_authority_v1 SET status='revoked'
                       WHERE authority_kind='permission' AND record_id='perm_read_1'"""
                )
                status, payload = dispatch_research_http(
                    self.conn, method="GET",
                    path="/api/v1/templates/research_lab/health",
                    body={}, query=query, auth_context=auth,
                )
                self.assertEqual(
                    (status, payload["error"]["code"]),
                    (403, "research.permission_denied"),
                )

    def test_literature_mount_is_gated_by_core_signing_capability(self) -> None:
        import template_runtime.research_http as research_http

        class Issuer:
            def __init__(self, purposes):
                self.allowed_purposes = frozenset(purposes)

        class Core:
            def __init__(self, conn, *, issuer, receipt_verifier=None):
                self.conn = conn

            def verify_runtime_receipt_readback(self, **kwargs):
                return {}

            def read_runtime_output(self, **kwargs):
                return {}

            def commit_runtime_domain_output_and_event(self, **kwargs):
                return {}

            def read_runtime_resume_authority(self, **kwargs):
                return {}

            def read_runtime_resume_recovery(self, **kwargs):
                return {}

            def verify_runtime_resume_receipt_readback(self, **kwargs):
                return {}

            def __getattr__(self, name):
                return lambda **kwargs: None

        class Runtime:
            def __init__(self, conn, *, provider, resume_authority_validator=None):
                pass

            def health(self):
                return {"status": "unavailable"}

            def start(self, request):
                return None

            def interrupt(self, runtime_request_id, reason):
                return None

            def resume(
                self, runtime_request_id, checkpoint_ref, action_hash, **kwargs,
            ):
                return None

            def cancel(self, runtime_request_id, action_hash):
                return None

            def reconcile(self, runtime_request_id):
                return None

        captured = []
        runtime_purposes = {
            "research.runtime-receipt.v1",
            "research.runtime-output-attestation.v1",
            "research.runtime-resume-authorization.v1",
            "research.runtime-resume-receipt.v1",
            "research.domain-record-commit.v1",
            "research.outbox-event-commit.v1",
            "research.runtime-output-commit.v1",
        }

        def handlers(**kwargs):
            captured.append(kwargs.get("literature_search"))
            return {}

        patches = (
            mock.patch.object(research_http.CoreReceiptIssuer, "from_environment"),
            mock.patch.object(research_http, "_build_core_bound_receipt_verifier", return_value=object()),
            mock.patch.object(research_http, "ResearchCoreAdapter", Core),
            mock.patch.object(research_http, "ResearchRepository", return_value=object()),
            mock.patch.object(research_http, "ResearchService", return_value=object()),
            mock.patch.object(research_http.OpenJiuwenGatewayProvider, "from_environment", return_value=object()),
            mock.patch.object(research_http, "OpenJiuwenRuntimeService", Runtime),
            mock.patch.object(research_http, "build_research_write_handlers", side_effect=handlers),
            mock.patch.object(research_http, "build_research_read_handlers", return_value={}),
            mock.patch.object(research_http, "GovernedResearchOperationsCore", return_value=object()),
            mock.patch.object(research_http, "ResearchOperationsAdapter", return_value=object()),
            mock.patch.object(research_http, "ResearchAPI", return_value=object()),
        )
        with ExitStack() as stack:
            signer = stack.enter_context(patches[0])
            for patcher in patches[1:]:
                stack.enter_context(patcher)
            signer.return_value = Issuer({"research.operation-execute.v1", *runtime_purposes})
            research_http.build_research_http_bridge(self.conn, auth_context={})
            signer.return_value = Issuer({
                "research.operation-execute.v1",
                "research.literature-search-artifacts.v1",
                *runtime_purposes,
            })
            research_http.build_research_http_bridge(self.conn, auth_context={})
        self.assertIsNone(captured[0])
        self.assertIsNotNone(captured[1])

    def test_research_composition_requires_completed_runtime_signing_purposes(self) -> None:
        import template_runtime.research_http as research_http

        class Issuer:
            allowed_purposes = frozenset({"research.runtime-receipt.v1"})

        with (
            mock.patch.object(
                research_http.CoreReceiptIssuer,
                "from_environment",
                return_value=Issuer(),
            ),
            self.assertRaisesRegex(RuntimeError, "required Research runtime purposes"),
        ):
            research_http.build_research_http_bridge(self.conn, auth_context={})


if __name__ == "__main__":
    unittest.main()
