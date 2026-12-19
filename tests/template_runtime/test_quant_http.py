from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server
from template_runtime.core_receipt_issuer import CORE_RECEIPT_AUDIT_SCHEMA_SQL
from template_runtime.quant_http import dispatch_quant_http
from template_runtime.permission_grants import (
    PERMISSION_GRANT_SCHEMA_SQL,
    TemplateCorePermissionGrantStore,
)
from template_runtime.research_core import RESEARCH_CORE_SCHEMA_SQL
from templates.quant_research.repository import QuantRepository
from tests.templates.quant_research.support import CORE_SIGNER


class QuantHTTPTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.core_database = Path(self.temporary.name) / "core.sqlite3"
        self.conn = sqlite3.connect(self.core_database, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(CORE_RECEIPT_AUDIT_SCHEMA_SQL)
        self.conn.executescript(RESEARCH_CORE_SCHEMA_SQL)
        self.conn.executescript(PERMISSION_GRANT_SCHEMA_SQL)
        self.conn.executescript(
            """
            CREATE TABLE human_accounts(
              account_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,status TEXT NOT NULL
            );
            CREATE TABLE agents(
              agent_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,status TEXT NOT NULL
            );
            CREATE TABLE workspace_agent_memberships(
              workspace_id TEXT NOT NULL,agent_id TEXT NOT NULL,
              PRIMARY KEY(workspace_id,agent_id)
            );
            INSERT INTO human_accounts VALUES('usr-a','workspace-a','active');
            INSERT INTO human_accounts VALUES('usr-auto','workspace-a','active');
            INSERT INTO agents VALUES('agent-a','workspace-a','active');
            INSERT INTO workspace_agent_memberships VALUES('workspace-a','agent-a');
            CREATE TABLE template_installations_v1(
              workspace_id TEXT NOT NULL,template_id TEXT NOT NULL,
              publisher TEXT NOT NULL,version TEXT NOT NULL,state TEXT NOT NULL,
              PRIMARY KEY(workspace_id,template_id)
            );
            INSERT INTO template_installations_v1
              VALUES('workspace-a','quant_research','agentops-mis','1.0.0','active');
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
              'agentops-mis','quant_research','1.0.0',
              '678aefc1446287baa1d1d45ab9f7030498b5c5fb60cd289470b8db4f28fd903c',
              'validated'
            );
            """
        )
        self.conn.execute(
            """UPDATE template_registry_packages_v1 SET manifest_json=?
               WHERE template_id='quant_research'""",
            (Path("templates/quant_research/manifest.json").read_text(encoding="utf-8"),),
        )
        QuantRepository(self.conn, owns_connection=False).migrate()
        self.conn.execute(
            """INSERT INTO template_core_projects_v1(
                   workspace_id,project_id,status,created_at
               ) VALUES('workspace-a','project-a','active','2026-08-09T00:00:00Z')"""
        )
        grants = TemplateCorePermissionGrantStore(self.conn)
        for grant_id, subject_kind, subject_id in (
            ("permission:quant:human", "human", "usr-a"),
            ("permission:quant:agent", "agent", "agent-a"),
        ):
            grants.register(
                grant_id=grant_id, workspace_id="workspace-a",
                template_id="quant_research", subject_kind=subject_kind,
                subject_id=subject_id, action="quant_research.permission.read",
                scope_kind="workspace", scope_id="workspace-a", decision="allow",
                created_at="2026-08-09T00:00:00Z",
            )
        self.environment = {
            "AGENTOPS_CORE_RECEIPT_SIGNING_KEY": str(CORE_SIGNER.private_key),
            "AGENTOPS_CORE_RECEIPT_SIGNING_KEY_ID": "quant-test-core",
            "AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(CORE_SIGNER.store),
            "AGENTOPS_DB_PATH": str(self.core_database),
        }
        self.auth = {
            "mode": "human_session",
            "workspace_id": "workspace-a",
            "account_id": "usr-a",
            "role": "viewer",
            "scopes": ["templates:read"],
        }

    def tearDown(self) -> None:
        self.conn.close()
        self.temporary.cleanup()

    def dispatch(self, path: str, query=None, auth=None):
        with mock.patch.dict(os.environ, self.environment, clear=False):
            return dispatch_quant_http(
                self.conn,
                method="GET",
                path=path,
                query=query or {"project_id": ["project-a"]},
                auth_context=self.auth if auth is None else auth,
            )

    def test_real_read_and_health_are_signed_idempotent_and_degraded(self) -> None:
        path = "/api/v1/templates/quant_research/receipts"
        first = self.dispatch(path)
        second = self.dispatch(path)
        self.assertEqual(first[0], 200)
        self.assertEqual(second[0], 200)
        self.assertEqual(first[1]["status"], "ready")
        self.assertEqual(first[1]["items"], ())
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_core_receipt_audit_v1").fetchone()[0],
            1,
        )
        health = self.dispatch("/api/v1/templates/quant_research/health")
        self.assertEqual(health[0], 503)
        self.assertEqual(health[1]["status"], "degraded")
        self.assertTrue(health[1]["false_success_omitted"])
        self.assertIn("provider_not_configured", health[1]["items"][0]["reasons"])

    def test_auth_query_and_operator_configuration_fail_closed(self) -> None:
        path = "/api/v1/templates/quant_research/settings"
        self.assertEqual(self.dispatch(path, auth={})[0], 401)
        generic_agent = {
            "mode": "agent_token", "workspace_id": "workspace-a",
            "agent_id": "agent-a", "scopes": ["templates:read"],
        }
        self.assertEqual(self.dispatch(path, auth=generic_agent)[0], 403)
        namespaced_agent = {
            **generic_agent, "scopes": ["quant_research.permission.read"],
        }
        self.assertEqual(self.dispatch(path, auth=namespaced_agent)[0], 200)
        self.conn.execute(
            "DELETE FROM workspace_agent_memberships WHERE agent_id='agent-a'"
        )
        self.assertEqual(self.dispatch(path, auth=namespaced_agent)[0], 403)
        self.conn.execute(
            "INSERT INTO workspace_agent_memberships VALUES('workspace-a','agent-a')"
        )
        TemplateCorePermissionGrantStore(self.conn).revoke(
            grant_id="permission:quant:agent", revoked_at="2026-08-12T00:00:00Z",
        )
        self.assertEqual(self.dispatch(path, auth=namespaced_agent)[0], 403)
        self.assertIn("quant_research.permission.read", server.VALID_AGENT_GATEWAY_SCOPES)
        self.assertEqual(
            server.parse_scope_list(["quant_research.permission.read"]),
            ["quant_research.permission.read"],
        )
        self.assertEqual(
            self.dispatch(path, query={"project_id": ["a", "b"]})[0], 400,
        )
        self.assertEqual(
            self.dispatch(path, query={"project_id": ["project-other"]})[0], 403,
        )
        with mock.patch.dict(
            os.environ,
            {
                "AGENTOPS_CORE_RECEIPT_SIGNING_KEY": "",
                "AGENTOPS_CORE_RECEIPT_SIGNING_KEY_ID": "",
            },
            clear=False,
        ):
            unavailable = dispatch_quant_http(
                self.conn, method="GET", path=path,
                query={"project_id": ["project-a"]}, auth_context=self.auth,
            )
        self.assertEqual(unavailable[0], 503)
        self.assertTrue(unavailable[1]["false_success_omitted"])

    def test_human_grant_is_required_and_revocation_is_immediate(self) -> None:
        path = "/api/v1/templates/quant_research/settings"
        self.assertEqual(self.dispatch(path)[0], 200)
        TemplateCorePermissionGrantStore(self.conn).revoke(
            grant_id="permission:quant:human", revoked_at="2026-08-12T00:00:00Z",
        )
        self.assertEqual(self.dispatch(path)[0], 403)

    def test_active_grant_fails_closed_when_installation_is_disabled(self) -> None:
        path = "/api/v1/templates/quant_research/settings"
        self.assertEqual(self.dispatch(path)[0], 200)
        self.conn.execute(
            """UPDATE template_installations_v1 SET state='disabled'
               WHERE workspace_id='workspace-a' AND template_id='quant_research'"""
        )
        self.assertEqual(self.dispatch(path)[0], 403)

    def test_registry_compatibility_signature_and_manifest_drift_fail_closed(self) -> None:
        path = "/api/v1/templates/quant_research/settings"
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
                self.assertEqual(self.dispatch(path)[0], 403)
                self.conn.execute(
                    """UPDATE template_registry_packages_v1
                       SET manifest_json=?,signature_status='unsigned_candidate',
                           compatibility_status='compatible'""",
                    (Path("templates/quant_research/manifest.json").read_text(encoding="utf-8"),),
                )
        with mock.patch.dict(
            os.environ, {"AGENTOPS_DEPLOYMENT_MODE": "private_host"}, clear=False,
        ):
            self.assertEqual(self.dispatch(path)[0], 403)

    def test_core_materializes_manifest_default_once_and_preserves_tombstone(self) -> None:
        auth = {
            "mode": "human_session", "workspace_id": "workspace-a",
            "account_id": "usr-auto", "role": "viewer",
            "scopes": ["quant_research.permission.read"],
        }
        self.assertTrue(server.materialize_template_read_grant(
            self.conn, template_id="quant_research", auth_context=auth,
            scope_id="project-a",
        ))
        row = self.conn.execute(
            """SELECT grant_id,scope_kind,scope_id
               FROM template_core_permission_grants_v1
               WHERE subject_id='usr-auto'"""
        ).fetchone()
        self.assertEqual(
            (row["scope_kind"], row["scope_id"]), ("workspace", "workspace-a"),
        )
        self.assertTrue(row["grant_id"].startswith("permission:"))
        TemplateCorePermissionGrantStore(self.conn).revoke(
            grant_id=row["grant_id"], revoked_at="2026-08-12T00:00:00Z",
        )
        self.assertFalse(server.materialize_template_read_grant(
            self.conn, template_id="quant_research", auth_context=auth,
            scope_id="project-a",
        ))
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM template_core_permission_grants_v1 WHERE grant_id=?",
                (row["grant_id"],),
            ).fetchone()["status"],
            "revoked",
        )
        self.conn.execute(
            """UPDATE template_registry_packages_v1 SET manifest_hash='bad'
               WHERE template_id='quant_research'"""
        )
        other_auth = {**auth, "account_id": "usr-a"}
        self.assertFalse(server.materialize_template_read_grant(
            self.conn, template_id="quant_research", auth_context=other_auth,
            scope_id="project-a",
        ))
        self.assertIsNone(self.conn.execute(
            """SELECT 1 FROM template_core_permission_grants_v1
               WHERE subject_id='usr-a' AND grant_id NOT IN (
                   'permission:quant:human'
               )"""
        ).fetchone())


if __name__ == "__main__":
    unittest.main()
