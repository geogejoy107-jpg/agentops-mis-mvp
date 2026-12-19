from __future__ import annotations

import inspect
import hashlib
import io
import json
import sqlite3
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import server
from template_runtime.research_core import RESEARCH_CORE_SCHEMA_SQL, ResearchCoreAdapter
from template_runtime.research_core import migrate_research_local_execution_schema_v1
from templates.research_lab.contracts import canonical_hash


class ResearchServerMountTests(unittest.TestCase):
    def test_local_execution_schema_upgrade_adds_terminal_evidence_columns(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(
                """CREATE TABLE template_core_research_local_executions_v1(
                       execution_id TEXT PRIMARY KEY,state TEXT NOT NULL)"""
            )
            migrate_research_local_execution_schema_v1(conn)
            columns = {
                row["name"] for row in conn.execute(
                    "PRAGMA table_info(template_core_research_local_executions_v1)"
                )
            }
            self.assertTrue({
                "launcher_identity_json", "launcher_identity_hash",
                "output_identity_json", "output_identity_hash",
                "launcher_release_requested_at",
                "terminal_receipt_json", "terminal_receipt_hash",
            }.issubset(columns))
            migrate_research_local_execution_schema_v1(conn)
        finally:
            conn.close()

    def test_local_execution_schema_upgrade_rejects_launcher_without_output_binding(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(
                """CREATE TABLE template_core_research_local_executions_v1(
                       execution_id TEXT PRIMARY KEY,state TEXT NOT NULL,
                       launcher_identity_json TEXT,launcher_identity_hash TEXT,
                       identity_json TEXT,identity_hash TEXT)"""
            )
            conn.execute(
                """INSERT INTO template_core_research_local_executions_v1(
                       execution_id,state,launcher_identity_json,
                       launcher_identity_hash,identity_json,identity_hash)
                   VALUES('legacy_running','running','{}',?,'{}',?)""",
                ("a" * 64, "b" * 64),
            )
            with self.assertRaisesRegex(ValueError, "lacks a reconstructable output"):
                migrate_research_local_execution_schema_v1(conn)
        finally:
            conn.close()

    def test_local_execution_schema_upgrade_rejects_target_without_launcher(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(
                """CREATE TABLE template_core_research_local_executions_v1(
                       execution_id TEXT PRIMARY KEY,state TEXT NOT NULL,
                       identity_json TEXT,identity_hash TEXT)"""
            )
            conn.execute(
                """INSERT INTO template_core_research_local_executions_v1
                   VALUES('legacy_target','running','{}',?)""",
                ("b" * 64,),
            )
            with self.assertRaisesRegex(ValueError, "lacks a reconstructable launcher"):
                migrate_research_local_execution_schema_v1(conn)
        finally:
            conn.close()

    def test_post_preserves_query_references_for_research_dispatch(self) -> None:
        handler = server.Handler.__new__(server.Handler)
        handler.path = (
            "/api/v1/templates/research_lab/projects"
            "?project_id=prj_1&task_id=task_1&plan_id=plan_1&run_id=run_1"
        )
        encoded = json.dumps({"name": "Project"}).encode("utf-8")
        handler.headers = {"Content-Length": str(len(encoded))}
        handler.rfile = io.BytesIO(encoded)
        observed = {}

        def handle_post_api(_self, path, body, query):
            observed.update(path=path, body=body, query=query)
            return "dispatched"

        handler.handle_post_api = types.MethodType(handle_post_api, handler)
        with mock.patch.object(server, "private_host_restart_audit_tick"):
            self.assertEqual(handler.do_POST(), "dispatched")
        self.assertEqual(observed["path"], "/api/v1/templates/research_lab/projects")
        self.assertEqual(observed["body"], {"name": "Project"})
        self.assertEqual(
            {key: values[0] for key, values in observed["query"].items()},
            {
                "project_id": "prj_1",
                "task_id": "task_1",
                "plan_id": "plan_1",
                "run_id": "run_1",
            },
        )

    def test_research_dispatch_precedes_generic_template_handlers(self) -> None:
        get_source = inspect.getsource(server.Handler.handle_get_api)
        post_source = inspect.getsource(server.Handler.handle_post_api)
        self.assertLess(
            get_source.index("dispatch_research_http("),
            get_source.index("handle_template_get("),
        )
        self.assertLess(
            post_source.index("dispatch_research_http("),
            post_source.index("handle_template_post("),
        )

    def test_init_schema_upgrades_provisional_memory_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            database = Path(raw) / "mis.sqlite3"
            conn = sqlite3.connect(database)
            try:
                conn.executescript(
                    """CREATE TABLE template_core_research_memory_candidates_v1 (
                         memory_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,
                         project_id TEXT NOT NULL,task_id TEXT NOT NULL,run_id TEXT NOT NULL,
                         actor_id TEXT NOT NULL,memory_type TEXT NOT NULL,
                         canonical_text TEXT NOT NULL,source_artifact_id TEXT NOT NULL,
                         source_artifact_sha256 TEXT NOT NULL,confidence REAL NOT NULL,
                         review_status TEXT NOT NULL,ttl_review_due_at TEXT NOT NULL,
                         idempotency_key TEXT NOT NULL,created_at TEXT NOT NULL,
                         updated_at TEXT NOT NULL,UNIQUE(workspace_id,idempotency_key));
                       INSERT INTO template_core_research_memory_candidates_v1 VALUES(
                         'memory_1','ws_1','prj_1','task_1','run_1','agent_1',
                         'artifact_summary','verified summary','artifact_1',
                         'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                         0.8,'candidate','2027-01-01T00:00:00Z','idem_1',
                         '2026-08-12T00:00:00Z','2026-08-12T00:00:00Z');"""
                )
                conn.commit()
            finally:
                conn.close()
            with (
                mock.patch.object(server, "DB_PATH", database),
                mock.patch.object(server, "CAREER_DB_PATH", Path(raw) / "career.sqlite3"),
            ):
                server.init_schema()
            conn = sqlite3.connect(database)
            try:
                columns = {
                    row[1]
                    for row in conn.execute(
                        "PRAGMA table_info(template_core_research_memory_candidates_v1)"
                    ).fetchall()
                }
                hashes = conn.execute(
                    """SELECT canonical_text_sha256,value_hash
                       FROM template_core_research_memory_candidates_v1"""
                ).fetchone()
            finally:
                conn.close()
            self.assertTrue({"canonical_text_sha256", "value_hash"}.issubset(columns))
            self.assertTrue(all(len(value) == 64 for value in hashes))

    def test_init_schema_rejects_half_existing_runtime_output_attestation_table(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            database = Path(raw) / "mis.sqlite3"
            conn = sqlite3.connect(database)
            try:
                conn.execute(
                    """CREATE TABLE
                       template_core_research_runtime_output_attestations_v1(
                         runtime_receipt_id TEXT PRIMARY KEY
                       )"""
                )
                conn.commit()
            finally:
                conn.close()
            with (
                mock.patch.object(server, "DB_PATH", database),
                mock.patch.object(server, "CAREER_DB_PATH", Path(raw) / "career.sqlite3"),
                self.assertRaisesRegex(RuntimeError, "schema is incomplete"),
            ):
                server.init_schema()

    def test_init_schema_rejects_half_existing_resume_authorization_table(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            database = Path(raw) / "mis.sqlite3"
            conn = sqlite3.connect(database)
            try:
                conn.execute(
                    """CREATE TABLE
                       template_core_research_runtime_resume_authorizations_v1(
                         runtime_request_id TEXT PRIMARY KEY
                       )"""
                )
                conn.commit()
            finally:
                conn.close()
            with (
                mock.patch.object(server, "DB_PATH", database),
                mock.patch.object(server, "CAREER_DB_PATH", Path(raw) / "career.sqlite3"),
                self.assertRaisesRegex(RuntimeError, "schema is incomplete"),
            ):
                server.init_schema()


class ResearchArtifactProductionIngestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.create_function(
            "agentops_audit_chain_hash", 9,
            server.audit_chain_hash_sql, deterministic=True,
        )
        self.conn.executescript(server.SCHEMA_SQL)
        self.conn.executescript(RESEARCH_CORE_SCHEMA_SQL)
        now = "2026-08-12T00:00:00Z"
        self.conn.execute(
            "INSERT INTO users(user_id,name,email,role,created_at) VALUES(?,?,?,?,?)",
            ("user_1", "Owner", "owner@example.local", "founder", now),
        )
        self.conn.execute(
            """INSERT INTO agents(
                   agent_id,name,role,description,runtime_type,model_provider,
                   model_name,status,permission_level,allowed_tools,
                   budget_limit_usd,owner_user_id,created_at,updated_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "agent_1", "Research Agent", "Researcher", "test", "mock",
                "local", "test", "running", "standard", "[]", 1.0,
                "user_1", now, now,
            ),
        )
        self.conn.execute(
            """INSERT INTO tasks(
                   task_id,workspace_id,title,status,priority,risk_level,
                   created_at,updated_at
               ) VALUES(?,?,?,?,?,?,?,?)""",
            ("task_1", "ws_1", "Research", "running", "medium", "low", now, now),
        )
        self.conn.execute(
            """INSERT INTO agent_plans(
                   plan_id,workspace_id,task_id,run_id,agent_id,
                   task_understanding,risk_level,approval_required,
                   status,created_at,updated_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "plan_1", "ws_1", "task_1", "run_1", "agent_1", "research",
                "low", 0, "approved", now, now,
            ),
        )
        self.conn.execute(
            """INSERT INTO runs(
                   run_id,workspace_id,task_id,agent_id,runtime_type,status,
                   started_at,agent_plan_id,created_at
               ) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                "run_1", "ws_1", "task_1", "agent_1", "mock", "completed",
                now, "plan_1", now,
            ),
        )
        self.conn.execute(
            """INSERT INTO template_core_projects_v1(
                   workspace_id,project_id,status,created_at
               ) VALUES('ws_1','project_1','active',?)""",
            (now,),
        )
        scope_record = {
            "job_attempt_id": "attempt_scope",
            "workspace_id": "ws_1", "project_id": "project_1",
            "task_id": "task_1", "run_id": "run_1",
        }
        self.conn.execute(
            """INSERT INTO template_domain_records_v1(
                   workspace_id,project_id,namespace,kind,record_id,value_json,
                   value_hash,version,updated_at
               ) VALUES(?,?,'research_lab','job_attempt','attempt_scope',?,?,1,?)""",
            (
                "ws_1", "project_1",
                json.dumps(scope_record, sort_keys=True, separators=(",", ":")),
                canonical_hash(scope_record), now,
            ),
        )
        ResearchCoreAdapter.artifact_content_port(
            self.conn
        )._migrate_domain_record_history_v1()

    def tearDown(self) -> None:
        self.conn.close()

    def content_digest(
        self, artifact_id: str, content: str, media_type: str = "text/markdown",
    ) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    def record(self, artifact_id: str, content: str, digest: str) -> tuple[dict, int]:
        return server.agent_gateway_record_artifact(
            self.conn,
            {
                "workspace_id": "ws_1",
                "agent_id": "agent_1",
                "run_id": "run_1",
                "artifact_id": artifact_id,
                "artifact_type": "research_artifact",
                "title": "Verified research source",
                "summary": "Governed source for BDCI export.",
                "content_hash": digest,
                "media_type": "text/markdown",
                "research_content": content,
                "created_at": "2026-08-12T00:01:00Z",
            },
        )

    def test_generic_resume_cannot_consume_research_action_or_execution_lease(self) -> None:
        prepared, prepare_status = server.agent_gateway_prepare_action(
            self.conn,
            {
                "action_id": "action_research_local",
                "approval_id": "approval_research_local",
                "workspace_id": "ws_1",
                "run_id": "run_1",
                "agent_id": "agent_1",
                "requested_by_agent_id": "agent_1",
                "approver_user_id": "user_1",
                "action_type": "research_lab.tool.local_process",
                "normalized_args_json": {
                    "project_id": "project_1",
                    "request_hash": "a" * 64,
                    "tool_id": "local_process",
                },
                "risk_level": "high",
                "expires_at": "2026-08-13T00:00:00Z",
            },
        )
        self.assertEqual(prepare_status, 201, prepared)
        self.conn.execute(
            "UPDATE approvals SET decision='approved',decided_at=? WHERE approval_id=?",
            ("2026-08-12T00:01:00Z", "approval_research_local"),
        )
        self.conn.execute(
            "UPDATE prepared_actions SET status='approved',approved_at=? WHERE action_id=?",
            ("2026-08-12T00:01:00Z", "action_research_local"),
        )
        action = self.conn.execute(
            "SELECT * FROM prepared_actions WHERE action_id='action_research_local'"
        ).fetchone()
        self.conn.execute(
            """INSERT INTO prepared_action_execution_leases(
                   lease_id,action_id,workspace_id,requested_by_agent_id,
                   action_hash,status,started_at,expires_at,completed_at,failure_reason
               ) VALUES(?,?,?,?,?,'executing',?,?,NULL,NULL)""",
            (
                "lease_research_local", "action_research_local", "ws_1", "agent_1",
                action["action_hash"], "2026-08-12T00:01:00Z", "2026-08-13T00:00:00Z",
            ),
        )
        before_action = dict(action)
        before_lease = dict(self.conn.execute(
            "SELECT * FROM prepared_action_execution_leases WHERE lease_id='lease_research_local'"
        ).fetchone())
        before_run = dict(self.conn.execute(
            "SELECT * FROM runs WHERE run_id='run_1'"
        ).fetchone())
        before_task = dict(self.conn.execute(
            "SELECT * FROM tasks WHERE task_id='task_1'"
        ).fetchone())
        before_audits = self.conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
        before_events = self.conn.execute("SELECT COUNT(*) FROM runtime_events").fetchone()[0]

        blocked, resume_status = server.agent_gateway_resume_prepared_action(
            self.conn,
            "action_research_local",
            {
                "workspace_id": "ws_1",
                "agent_id": "agent_1",
                "lease_id": "lease_research_local",
                "provider_side_effect_id": "must_not_be_recorded",
            },
        )

        self.assertEqual(resume_status, 409, blocked)
        self.assertEqual(
            blocked["error"], "research_prepared_action_generic_resume_forbidden"
        )
        self.assertTrue(blocked["execute_once"])
        self.assertEqual(
            dict(self.conn.execute(
                "SELECT * FROM prepared_actions WHERE action_id='action_research_local'"
            ).fetchone()),
            before_action,
        )
        self.assertEqual(
            dict(self.conn.execute(
                "SELECT * FROM prepared_action_execution_leases WHERE lease_id='lease_research_local'"
            ).fetchone()),
            before_lease,
        )
        self.assertEqual(
            dict(self.conn.execute("SELECT * FROM runs WHERE run_id='run_1'").fetchone()),
            before_run,
        )
        self.assertEqual(
            dict(self.conn.execute("SELECT * FROM tasks WHERE task_id='task_1'").fetchone()),
            before_task,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0],
            before_audits,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM runtime_events").fetchone()[0],
            before_events,
        )

    def test_claimed_research_approval_cannot_be_mutated(self) -> None:
        prepared, status = server.agent_gateway_prepare_action(
            self.conn,
            {
                "action_id": "action_research_claimed",
                "approval_id": "approval_research_claimed",
                "workspace_id": "ws_1", "run_id": "run_1",
                "agent_id": "agent_1", "requested_by_agent_id": "agent_1",
                "approver_user_id": "user_1",
                "action_type": "research_lab.tool.local_process",
                "normalized_args_json": {
                    "project_id": "project_1", "request_hash": "b" * 64,
                    "tool_id": "local_process",
                },
                "risk_level": "high",
                "expires_at": "2026-08-13T00:00:00Z",
            },
        )
        self.assertEqual(status, 201, prepared)
        self.conn.execute(
            "UPDATE approvals SET decision='approved' WHERE approval_id=?",
            ("approval_research_claimed",),
        )
        self.conn.execute(
            "UPDATE prepared_actions SET status='approved' WHERE action_id=?",
            ("action_research_claimed",),
        )
        action = self.conn.execute(
            "SELECT * FROM prepared_actions WHERE action_id=?",
            ("action_research_claimed",),
        ).fetchone()
        self.conn.execute(
            """INSERT INTO prepared_action_execution_leases(
                   lease_id,action_id,workspace_id,requested_by_agent_id,
                   action_hash,status,started_at,expires_at
               ) VALUES(?,?,?,?,?,'executing',?,?)""",
            (
                "lease_research_claimed", "action_research_claimed", "ws_1",
                "agent_1", action["action_hash"], "2026-08-12T00:01:00Z",
                "2026-08-13T00:00:00Z",
            ),
        )
        handler = server.Handler.__new__(server.Handler)
        observed = {}
        handler.send_json = lambda payload, status=200: observed.update(
            payload=payload, status=status,
        )
        before = dict(self.conn.execute(
            "SELECT * FROM approvals WHERE approval_id=?",
            ("approval_research_claimed",),
        ).fetchone())
        handler.decide_approval(
            self.conn, "approval_research_claimed", "rejected",
        )
        self.assertEqual(observed["status"], 409)
        self.assertEqual(
            observed["payload"]["error"],
            "research_execution_authorization_already_claimed",
        )
        self.assertEqual(dict(self.conn.execute(
            "SELECT * FROM approvals WHERE approval_id=?",
            ("approval_research_claimed",),
        ).fetchone()), before)

    def test_production_artifact_path_ingests_exact_content_and_replays(self) -> None:
        content = "# Verified results\n\nAccuracy: 0.91\n"
        digest = self.content_digest("artifact_paper", content)
        first, status = self.record("artifact_paper", content, digest)
        self.assertEqual(status, 201, first)
        self.assertNotIn(content, json.dumps(first))
        self.assertEqual(
            first["research_content"],
            {
                "artifact_id": "artifact_paper",
                "media_type": "text/markdown",
                "content_sha256": digest,
                "size_bytes": len(content.encode("utf-8")),
                "content_stored": True,
                "raw_content_omitted": True,
            },
        )
        replay, replay_status = self.record("artifact_paper", content, digest)
        self.assertEqual((replay_status, replay["idempotent_replay"]), (200, True))
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_artifact_content_v1"
            ).fetchone()[0],
            1,
        )
        authority = self.conn.execute(
            """SELECT project_id,payload_json,status
               FROM template_core_research_authority_v1
               WHERE authority_kind='artifact' AND record_id='artifact_paper'"""
        ).fetchone()
        self.assertEqual((authority["project_id"], authority["status"]), ("project_1", "active"))
        self.assertNotIn(content, authority["payload_json"])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0], 1,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM runtime_events").fetchone()[0], 1,
        )
        evidence = " ".join(
            str(value or "")
            for table in ("audit_logs", "runtime_events")
            for row in self.conn.execute(f"SELECT * FROM {table}").fetchall()
            for value in tuple(row)
        )
        self.assertNotIn(content, evidence)

    def test_invalid_hash_secret_and_raw_prompt_roll_back_metadata(self) -> None:
        secret_fixture = "token=" + "sk-" + "secret12345678"
        cases = (
            (
                "artifact_hash", "# expected\n", "# different\n",
                "artifact_content_hash_mismatch",
            ),
            (
                "artifact_secret", secret_fixture, secret_fixture,
                "secret_literal",
            ),
            (
                "artifact_prompt", "raw user prompt: private request", "raw user prompt: private request",
                "raw_prompt_forbidden",
            ),
        )
        for artifact_id, authority_content, submitted_content, expected_error in cases:
            with self.subTest(artifact_id=artifact_id):
                digest = self.content_digest(artifact_id, authority_content)
                response, status = self.record(
                    artifact_id, submitted_content, digest,
                )
                self.assertIn(status, {409, 422}, response)
                self.assertIn(expected_error, response["error"])
                self.assertEqual(
                    self.conn.execute(
                        "SELECT COUNT(*) FROM artifacts WHERE artifact_id=?",
                        (artifact_id,),
                    ).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    self.conn.execute(
                        """SELECT COUNT(*) FROM template_core_research_authority_v1
                           WHERE authority_kind='artifact' AND record_id=?""",
                        (artifact_id,),
                    ).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    self.conn.execute(
                        """SELECT COUNT(*)
                           FROM template_core_research_artifact_content_v1
                           WHERE artifact_id=?""",
                        (artifact_id,),
                    ).fetchone()[0],
                    0,
                )

    def test_sensitive_research_metadata_rolls_back_every_production_write(self) -> None:
        content = "# governed\n"
        digest = self.content_digest("artifact_metadata", content)
        for field, value in (
            ("title", "raw user prompt: confidential instruction"),
            ("summary", "source https://reader:actual-password@example.org/paper"),
            ("uri", "https://reader:actual-password@example.org/paper"),
        ):
            with self.subTest(field=field):
                body = {
                    "workspace_id": "ws_1", "agent_id": "agent_1",
                    "run_id": "run_1", "artifact_id": f"artifact_{field}",
                    "artifact_type": "research_artifact",
                    "title": "Verified research source",
                    "summary": "Governed source for BDCI export.",
                    "content_hash": digest, "media_type": "text/markdown",
                    "research_content": content,
                    "created_at": "2026-08-12T00:01:00Z",
                    field: value,
                }
                response, status = server.agent_gateway_record_artifact(self.conn, body)
                self.assertEqual(status, 422, response)
                self.assertIn(
                    response["error"],
                    {"research.artifact_raw_prompt_forbidden", "research.secret_literal"},
                )
                self.assertEqual(
                    sum(
                        self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                        for table in (
                            "artifacts", "template_core_research_authority_v1",
                            "template_core_research_artifact_content_v1",
                            "runtime_events", "audit_logs",
                        )
                    ),
                    0,
                )

    def test_ingestion_rejects_missing_or_ambiguous_core_derived_project_scope(self) -> None:
        content = "# scoped\n"
        digest = self.content_digest("artifact_scope", content)
        self.conn.execute(
            "DELETE FROM template_domain_records_v1 WHERE record_id='attempt_scope'"
        )
        response, status = self.record("artifact_scope", content, digest)
        self.assertEqual((status, response["error"]), (422, "research.artifact_project_scope_invalid"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0], 0)
        for project_id in ("project_1", "project_2"):
            if project_id == "project_2":
                self.conn.execute(
                    """INSERT INTO template_core_projects_v1(
                           workspace_id,project_id,status,created_at
                       ) VALUES('ws_1',?,'active','2026-08-12T00:00:00Z')""",
                    (project_id,),
                )
            record = {
                "job_attempt_id": f"attempt_{project_id}", "workspace_id": "ws_1",
                "project_id": project_id, "task_id": "task_1", "run_id": "run_1",
            }
            self.conn.execute(
                """INSERT INTO template_domain_records_v1(
                       workspace_id,project_id,namespace,kind,record_id,value_json,
                       value_hash,version,updated_at
                   ) VALUES(?,?,'research_lab','job_attempt',?,?,?,1,?)""",
                (
                    "ws_1", project_id, record["job_attempt_id"],
                    json.dumps(record, sort_keys=True, separators=(",", ":")),
                    canonical_hash(record), "2026-08-12T00:00:00Z",
                ),
            )
        ResearchCoreAdapter.artifact_content_port(
            self.conn
        )._migrate_domain_record_history_v1()
        response, status = self.record("artifact_scope", content, digest)
        self.assertEqual((status, response["error"]), (422, "research.artifact_project_scope_invalid"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0], 0)

    def test_ingestion_rejects_hash_forged_project_scope(self) -> None:
        self.conn.execute(
            "UPDATE template_domain_records_v1 SET value_hash=? WHERE record_id='attempt_scope'",
            ("0" * 64,),
        )
        content = "# forged scope\n"
        response, status = self.record(
            "artifact_forged", content,
            self.content_digest("artifact_forged", content),
        )
        self.assertEqual(status, 422, response)
        self.assertEqual(
            response["error"], "research.artifact_project_scope_integrity_invalid",
        )
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0], 0)

    def test_ingestion_rejects_cross_workspace_or_timestamp_drifted_authority(self) -> None:
        content = "# authority conflict\n"
        digest = self.content_digest("artifact_conflict", content)
        base_payload = {
            "workspace_id": "ws_1", "project_id": "project_1",
            "task_id": "task_1", "run_id": "run_1",
            "artifact_id": "artifact_conflict", "sha256": digest,
            "sha256_verified": True, "media_type": "text/markdown",
        }
        for mode in ("cross_workspace", "timestamp_drift"):
            with self.subTest(mode=mode):
                workspace_id, project_id, payload = "ws_1", "project_1", dict(base_payload)
                created_at = "1999-01-01T00:00:00Z"
                if mode == "cross_workspace":
                    workspace_id, project_id = "ws_other", "project_other"
                    payload.update(workspace_id=workspace_id, project_id=project_id)
                    self.conn.execute(
                        """INSERT OR IGNORE INTO template_core_projects_v1(
                               workspace_id,project_id,status,created_at
                           ) VALUES(?,?,'active','2026-08-12T00:00:00Z')""",
                        (workspace_id, project_id),
                    )
                self.conn.execute(
                    """INSERT INTO template_core_research_authority_v1(
                           workspace_id,project_id,authority_kind,record_id,
                           payload_json,payload_hash,status,created_at
                       ) VALUES(?,?,'artifact','artifact_conflict',?,?,'active',?)""",
                    (
                        workspace_id, project_id,
                        json.dumps(payload, sort_keys=True, separators=(",", ":")),
                        canonical_hash(payload), created_at,
                    ),
                )
                response, status = self.record("artifact_conflict", content, digest)
                self.assertEqual(status, 409, response)
                self.assertEqual(response["error"], "research.artifact_authority_conflict")
                self.assertEqual(
                    self.conn.execute(
                        "SELECT COUNT(*) FROM artifacts WHERE artifact_id='artifact_conflict'"
                    ).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    self.conn.execute(
                        """SELECT COUNT(*) FROM template_core_research_artifact_content_v1
                           WHERE artifact_id='artifact_conflict'"""
                    ).fetchone()[0],
                    0,
                )
                self.conn.execute(
                    """DELETE FROM template_core_research_authority_v1
                       WHERE authority_kind='artifact' AND record_id='artifact_conflict'"""
                )


if __name__ == "__main__":
    unittest.main()
