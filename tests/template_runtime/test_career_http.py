from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server
from agentops_mis_core import human_auth
from template_runtime.career_http import dispatch_career_http
from template_runtime.core_receipt_issuer import CORE_RECEIPT_AUDIT_SCHEMA_SQL
from template_runtime.permission_grants import (
    PERMISSION_GRANT_SCHEMA_SQL,
    TemplateCorePermissionGrantStore,
)
from template_runtime.research_core import RESEARCH_CORE_SCHEMA_SQL
from templates.career_sim.fixtures import reference_profile
from templates.career_sim.simulator import ReferenceCareerSimulator
from templates.career_sim.store import CareerStore
from tests.templates.career_sim.receipt_support import TestReceiptAuthority


class CareerHTTPTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.authority = TestReceiptAuthority()
        self.core_database = Path(self.temporary.name) / "core.sqlite3"
        self.conn = sqlite3.connect(self.core_database, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(CORE_RECEIPT_AUDIT_SCHEMA_SQL)
        self.conn.executescript(RESEARCH_CORE_SCHEMA_SQL)
        self.conn.executescript(PERMISSION_GRANT_SCHEMA_SQL)
        human_auth.init_schema(self.conn)
        self.conn.execute(
            """CREATE TABLE agents(
                   agent_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,status TEXT NOT NULL
               )"""
        )
        self.conn.execute(
            "INSERT INTO agents VALUES('agent-career','workspace-a','active')"
        )
        self.conn.executescript(
            """
            INSERT INTO template_core_projects_v1 VALUES(
              'workspace-a','project:career-http','active','2026-08-09T00:00:00Z'
            );
            CREATE TABLE tasks(
              task_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,status TEXT NOT NULL,
              owner_agent_id TEXT,created_at TEXT NOT NULL
            );
            CREATE TABLE agent_plans(
              plan_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,task_id TEXT NOT NULL,
              run_id TEXT,agent_id TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL
            );
            CREATE TABLE runs(
              run_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,task_id TEXT NOT NULL,
              agent_id TEXT NOT NULL,agent_plan_id TEXT NOT NULL,status TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            INSERT INTO tasks VALUES(
              'task:career-http','workspace-a','running','agent-career','2026-08-09T00:00:00Z'
            );
            INSERT INTO agent_plans VALUES(
              'plan:career-http','workspace-a','task:career-http','run:career-http',
              'agent-career','approved','2026-08-09T00:00:00Z'
            );
            INSERT INTO runs VALUES(
              'run:career-http','workspace-a','task:career-http','agent-career',
              'plan:career-http','running','2026-08-09T00:00:00Z'
            );
            """
        )
        self.conn.execute(
            """CREATE TABLE workspace_agent_memberships(
                   workspace_id TEXT NOT NULL,agent_id TEXT NOT NULL,
                   PRIMARY KEY(workspace_id,agent_id)
               )"""
        )
        self.conn.execute(
            "INSERT INTO workspace_agent_memberships VALUES('workspace-a','agent-career')"
        )
        self.conn.execute(
            """INSERT INTO human_accounts(
                   account_id,workspace_id,username,display_name,role,
                   password_hash,password_salt,password_params_json,status,
                   created_at,updated_at,last_login_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)""",
            (
                "usr-career", "workspace-a", "career", "Career Reader", "viewer",
                "hash", "salt", "{}", "active",
                "2026-08-09T00:00:00Z", "2026-08-09T00:00:00Z",
            ),
        )
        self.conn.execute(
            """INSERT INTO human_accounts(
                   account_id,workspace_id,username,display_name,role,
                   password_hash,password_salt,password_params_json,status,
                   created_at,updated_at,last_login_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)""",
            (
                "usr-auto", "workspace-a", "career-auto", "Career Auto", "viewer",
                "hash", "salt", "{}", "active",
                "2026-08-09T00:00:00Z", "2026-08-09T00:00:00Z",
            ),
        )
        self.conn.executescript(
            """
            CREATE TABLE template_installations_v1(
              workspace_id TEXT NOT NULL,template_id TEXT NOT NULL,
              publisher TEXT NOT NULL,version TEXT NOT NULL,state TEXT NOT NULL,
              PRIMARY KEY(workspace_id,template_id)
            );
            INSERT INTO template_installations_v1
              VALUES('workspace-a','career_sim','agentops-mis','1.0.0','active');
            CREATE TABLE template_registry_packages_v1(
              publisher TEXT NOT NULL,template_id TEXT NOT NULL,version TEXT NOT NULL,
              manifest_json TEXT,manifest_hash TEXT NOT NULL,
              signature_status TEXT NOT NULL DEFAULT 'unsigned_candidate',
              compatibility_status TEXT NOT NULL DEFAULT 'compatible',
              status TEXT NOT NULL,
              PRIMARY KEY(publisher,template_id,version)
            );
            INSERT INTO template_registry_packages_v1(
              publisher,template_id,version,manifest_hash,status
            ) VALUES(
              'agentops-mis','career_sim','1.0.0',
              '5df7f7b34a36e3ebe482e7a00c56743cae7ae25c1250ca451ab69e4fada1a982',
              'validated'
            );
            """
        )
        self.conn.execute(
            """UPDATE template_registry_packages_v1 SET manifest_json=?
               WHERE template_id='career_sim'""",
            (Path("templates/career_sim/manifest.json").read_text(encoding="utf-8"),),
        )
        grants = TemplateCorePermissionGrantStore(self.conn)
        for grant_id, subject_kind, subject_id in (
            ("permission:career:human", "human", "usr-career"),
            ("permission:career:agent", "agent", "agent-career"),
        ):
            grants.register(
                grant_id=grant_id, workspace_id="workspace-a",
                template_id="career_sim", subject_kind=subject_kind,
                subject_id=subject_id, action="career_sim.permission.read",
                scope_kind="workspace", scope_id="workspace-a", decision="allow",
                created_at="2026-08-09T00:00:00Z",
            )
        self.career_database = Path(self.temporary.name) / "career.sqlite3"
        CareerStore(self.career_database).migrate()
        self.episode_id = "cep_aaaaaaaaaaaaaaaaaaaaaaaa"
        self.trust_store = Path(self.temporary.name) / "trust.json"
        self.trust_store.write_text(json.dumps({"keys": {"career-test": {
            "algorithm": "ed25519", "revoked": False,
            "purposes": ["career.core.authority", "career.core.authorization"],
            "public_key_pem": self.authority.public.read_text(),
        }}}))
        self.trust_store.chmod(0o600)
        self.environment = {
            "AGENTOPS_CORE_RECEIPT_SIGNING_KEY": str(self.authority.private),
            "AGENTOPS_CORE_RECEIPT_SIGNING_KEY_ID": "career-test",
            "AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(self.trust_store),
            "AGENTOPS_DB_PATH": str(self.core_database),
        }
        self.auth = {
            "mode": "human_session", "workspace_id": "workspace-a",
            "account_id": "usr-career", "role": "viewer",
        }
        self.agent_auth = {
            "mode": "agent_token", "workspace_id": "workspace-a",
            "agent_id": "agent-career", "scopes": ["career_sim.permission.read"],
        }

    def tearDown(self) -> None:
        self.conn.close()
        self.authority.close()
        self.temporary.cleanup()

    def dispatch(self, surface: str, *, auth=None, query=None):
        with mock.patch.dict(os.environ, self.environment, clear=False):
            return dispatch_career_http(
                self.conn,
                method="GET",
                path=f"/api/v1/templates/career_sim/surfaces/{surface}",
                query=query or {},
                auth_context=self.auth if auth is None else auth,
                career_database_path=self.career_database,
            )

    def dispatch_agent_episode(self, surface: str, *, auth=None, query=None):
        with mock.patch.dict(os.environ, self.environment, clear=False):
            return dispatch_career_http(
                self.conn,
                method="GET",
                path=(
                    "/api/v1/templates/career_sim/"
                    f"agent-episode-surfaces/{surface}"
                ),
                query=query or {},
                auth_context=self.agent_auth if auth is None else auth,
                career_database_path=self.career_database,
            )

    def create_episode(self) -> None:
        profile = reference_profile()
        engine = ReferenceCareerSimulator(profile)
        snapshot = engine.initialize(
            episode_id=self.episode_id, workspace_id="workspace-a",
            profile=profile, seed=2026,
        )
        CareerStore(self.career_database).create_episode(
            profile=profile, snapshot=snapshot,
            acceptance_kind=engine.acceptance_kind,
            core_project_id="project:career-http",
            core_task_id="task:career-http",
            core_plan_id="plan:career-http",
            core_run_id="run:career-http",
        )

    def test_signed_home_and_runtime_health_are_real_and_idempotent(self) -> None:
        first = self.dispatch("home")
        second = self.dispatch("home")
        self.assertEqual(first[0], 200)
        self.assertEqual(second[0], 200)
        self.assertEqual(first[1]["view"]["state"], "empty")
        health = self.dispatch("runtime-health")
        self.assertEqual(health[0], 503)
        self.assertEqual(health[1]["view"]["state"], "degraded")
        self.assertEqual(health[1]["view"]["items"][0]["status"], "degraded")
        self.assertTrue(health[1]["false_success_omitted"])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_core_receipt_audit_v1").fetchone()[0],
            3,
        )

    def test_scope_agent_query_and_missing_keys_fail_closed(self) -> None:
        self.assertEqual(self.dispatch("home", auth={})[0], 401)
        self.assertEqual(self.dispatch("home", auth={
            "mode": "agent_token", "workspace_id": "workspace-a",
            "agent_id": "agent-a", "scopes": ["templates:read"],
        })[0], 403)
        namespaced_agent = {
            "mode": "agent_token", "workspace_id": "workspace-a",
            "agent_id": "agent-career", "scopes": ["career_sim.permission.read"],
        }
        self.assertEqual(self.dispatch("home", auth=namespaced_agent)[0], 200)
        self.conn.execute(
            "DELETE FROM workspace_agent_memberships WHERE agent_id='agent-career'"
        )
        self.assertEqual(self.dispatch("home", auth=namespaced_agent)[0], 403)
        self.conn.execute(
            "INSERT INTO workspace_agent_memberships VALUES('workspace-a','agent-career')"
        )
        TemplateCorePermissionGrantStore(self.conn).revoke(
            grant_id="permission:career:agent", revoked_at="2026-08-12T00:00:00Z",
        )
        self.assertEqual(self.dispatch("home", auth=namespaced_agent)[0], 403)
        self.assertEqual(self.dispatch_agent_episode(
            "state", auth=namespaced_agent,
            query={"episode_id": [self.episode_id]},
        )[0], 403)
        self.assertEqual(self.dispatch("home", query={"episode_id": ["x"]})[0], 400)
        self.assertEqual(self.dispatch("home", auth={**self.auth, "workspace_id": "workspace-b"})[0], 403)
        with mock.patch.dict(
            os.environ,
            {"AGENTOPS_CORE_RECEIPT_SIGNING_KEY": "", "AGENTOPS_CORE_RECEIPT_SIGNING_KEY_ID": ""},
            clear=False,
        ):
            result = dispatch_career_http(
                self.conn, method="GET",
                path="/api/v1/templates/career_sim/surfaces/home", query={},
                auth_context=self.auth, career_database_path=self.career_database,
            )
        self.assertEqual(result[0], 503)
        self.assertTrue(result[1]["false_success_omitted"])

    def test_human_grant_is_required_and_revocation_is_immediate(self) -> None:
        self.assertEqual(self.dispatch("home")[0], 200)
        TemplateCorePermissionGrantStore(self.conn).revoke(
            grant_id="permission:career:human", revoked_at="2026-08-12T00:00:00Z",
        )
        self.assertEqual(self.dispatch("home")[0], 403)
        TemplateCorePermissionGrantStore(self.conn).register(
            grant_id="permission:career:human:second",
            workspace_id="workspace-a", template_id="career_sim",
            subject_kind="human", subject_id="usr-career",
            action="career_sim.permission.read", scope_kind="workspace",
            scope_id="workspace-a", decision="allow",
            created_at="2026-08-12T00:01:00Z",
        )
        self.assertEqual(self.dispatch("home")[0], 200)

    def test_active_grant_fails_closed_when_installation_is_disabled(self) -> None:
        self.assertEqual(self.dispatch("home")[0], 200)
        self.assertEqual(self.dispatch_agent_episode(
            "state", query={"episode_id": [self.episode_id]},
        )[0], 503)
        self.conn.execute(
            """UPDATE template_installations_v1 SET state='disabled'
               WHERE workspace_id='workspace-a' AND template_id='career_sim'"""
        )
        self.assertEqual(self.dispatch("home")[0], 403)
        self.assertEqual(self.dispatch_agent_episode(
            "state", query={"episode_id": [self.episode_id]},
        )[0], 403)

    def test_registry_compatibility_signature_and_manifest_drift_fail_closed(self) -> None:
        for column, value in (
            ("compatibility_status", "mis_version_too_old"),
            ("signature_status", "revoked"),
            ("manifest_json", "[]"),
            ("manifest_json", '{"permissions":null}'),
        ):
            with self.subTest(column=column):
                self.conn.execute(
                    f"UPDATE template_registry_packages_v1 SET {column}=?",
                    (value,),
                )
                self.assertEqual(self.dispatch("home")[0], 403)
                self.conn.execute(
                    """UPDATE template_registry_packages_v1
                       SET manifest_json=?,signature_status='unsigned_candidate',
                           compatibility_status='compatible'""",
                    (Path("templates/career_sim/manifest.json").read_text(encoding="utf-8"),),
                )
        with mock.patch.dict(
            os.environ, {"AGENTOPS_DEPLOYMENT_MODE": "private_host"}, clear=False,
        ):
            self.assertEqual(self.dispatch("home")[0], 403)

    def test_permission_registry_storage_failure_is_typed_503(self) -> None:
        self.conn.execute("DROP TABLE template_registry_packages_v1")
        status, payload = self.dispatch("home")
        self.assertEqual((status, payload["error_code"]), (
            503, "career.core_storage_unavailable",
        ))
        self.assertTrue(payload["false_success_omitted"])

    def test_manifest_default_materializes_a_valid_career_core_reference(self) -> None:
        auth = {
            "mode": "human_session", "workspace_id": "workspace-a",
            "account_id": "usr-auto", "role": "viewer",
            "scopes": ["career_sim.permission.read"],
        }
        self.assertTrue(server.materialize_template_read_grant(
            self.conn, template_id="career_sim", auth_context=auth,
            scope_id="workspace-a",
        ))
        grant_id = self.conn.execute(
            """SELECT grant_id FROM template_core_permission_grants_v1
               WHERE subject_id='usr-auto'"""
        ).fetchone()["grant_id"]
        self.assertTrue(grant_id.startswith("permission:"))
        self.assertEqual(self.dispatch("home", auth=auth)[0], 200)

    def test_unmounted_surface_falls_through_to_typed_unavailable_router(self) -> None:
        for surface in (
            "profiles", "timeline", "state", "events", "decisions", "energy",
            "relationships", "skills-health-wealth", "risks", "reviews",
            "promotions", "replay", "reports", "settings", "episode-create",
            "benchmark", "memory", "unknown",
        ):
            with self.subTest(surface=surface):
                self.assertIsNone(self.dispatch(
                    surface, query={"episode_id": [self.episode_id]},
                ))

    def test_agent_episode_route_requires_exact_query_and_agent_identity(self) -> None:
        for query in (
            {},
            {"episode_id": [self.episode_id, self.episode_id]},
            {"episode_id": ["../career.sqlite3"]},
            {"episode_id": [self.episode_id], "workspace_id": ["workspace-b"]},
        ):
            with self.subTest(query=query):
                self.assertEqual(self.dispatch_agent_episode(
                    "state", query=query,
                )[0], 400)
        self.assertEqual(self.dispatch_agent_episode(
            "state", auth=self.auth,
            query={"episode_id": [self.episode_id]},
        )[0], 403)
        self.assertEqual(self.dispatch(
            "home", auth=self.agent_auth,
            query={"episode_id": [self.episode_id]},
        )[0], 400)
        with mock.patch.dict(os.environ, self.environment, clear=False):
            self.assertIsNone(dispatch_career_http(
                self.conn, method="POST",
                path=(
                    "/api/v1/templates/career_sim/"
                    "agent-episode-surfaces/state"
                ),
                query={"episode_id": [self.episode_id]},
                auth_context=self.agent_auth,
                career_database_path=self.career_database,
            ))

    def test_agent_episode_route_reports_missing_real_core_relationship(self) -> None:
        # These are the real production-shaped Core tables.  Task/plan/run
        # carry no project_id, so their individual existence cannot prove that
        # the episode's project and execution graph are related.
        for table in ("tasks", "agent_plans", "runs"):
            with self.subTest(table=table):
                columns = {
                    row[1] for row in self.conn.execute(f"PRAGMA table_info({table})")
                }
                self.assertNotIn("project_id", columns)
        status, payload = self.dispatch_agent_episode(
            "state", query={"episode_id": [self.episode_id]},
        )
        self.assertEqual(status, 503)
        self.assertEqual(
            payload["error_code"],
            "career.core_episode_relationship_unavailable",
        )
        self.assertTrue(payload["false_success_omitted"])

    def test_domain_mutation_cannot_reopen_removed_validation_use_gap(self) -> None:
        self.create_episode()
        query = {"episode_id": [self.episode_id]}
        from template_runtime import career_http

        original_episode_id = career_http._episode_id
        mutation_ran = False

        def parse_then_mutate(values):
            nonlocal mutation_ran
            episode_id = original_episode_id(values)
            domain = sqlite3.connect(self.career_database)
            try:
                domain.execute(
                    "UPDATE career_episodes SET latest_state_hash=? WHERE episode_id=?",
                    ("0" * 64, episode_id),
                )
                domain.commit()
            finally:
                domain.close()
            mutation_ran = True
            return episode_id

        with (
            mock.patch(
                "template_runtime.career_http._episode_id",
                side_effect=parse_then_mutate,
            ),
            mock.patch("template_runtime.career_http.create_service") as service,
            mock.patch("template_runtime.career_http.surface_handler") as handler,
        ):
            status, payload = self.dispatch_agent_episode("state", query=query)
        self.assertTrue(mutation_ran)
        self.assertEqual(status, 503)
        self.assertEqual(
            payload["error_code"],
            "career.core_episode_relationship_unavailable",
        )
        self.assertTrue(payload["false_success_omitted"])
        service.assert_not_called()
        handler.assert_not_called()


if __name__ == "__main__":
    unittest.main()
