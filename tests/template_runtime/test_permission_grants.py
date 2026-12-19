from __future__ import annotations

import json
import sqlite3
import unittest
from unittest.mock import patch
from pathlib import Path

from template_runtime.permission_grants import (
    PERMISSION_GRANT_SCHEMA_SQL,
    TemplateCorePermissionGrantStore,
)
from template_runtime.research_core import RESEARCH_CORE_SCHEMA_SQL


class TemplatePermissionGrantTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(RESEARCH_CORE_SCHEMA_SQL)
        self.conn.executescript(PERMISSION_GRANT_SCHEMA_SQL)
        self.conn.executescript(
            """
            CREATE TABLE agents(
              agent_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,status TEXT NOT NULL
            );
            CREATE TABLE workspace_agent_memberships(
              workspace_id TEXT NOT NULL,agent_id TEXT NOT NULL,
              PRIMARY KEY(workspace_id,agent_id)
            );
            INSERT INTO agents VALUES('agent_1','ws_1','active');
            INSERT INTO workspace_agent_memberships VALUES('ws_1','agent_1');
            INSERT INTO template_core_projects_v1
              VALUES('ws_1','prj_1','active','2026-08-12T00:00:00Z');
            CREATE TABLE template_installations_v1(
              workspace_id TEXT NOT NULL,template_id TEXT NOT NULL,
              publisher TEXT NOT NULL,version TEXT NOT NULL,state TEXT NOT NULL,
              PRIMARY KEY(workspace_id,template_id)
            );
            INSERT INTO template_installations_v1
              VALUES('ws_1','quant_research','agentops-mis','1.0.0','active');
            CREATE TABLE template_registry_packages_v1(
              publisher TEXT NOT NULL,template_id TEXT NOT NULL,version TEXT NOT NULL,
              manifest_json TEXT NOT NULL,manifest_hash TEXT NOT NULL,
              signature_status TEXT NOT NULL,compatibility_status TEXT NOT NULL,
              status TEXT NOT NULL,
              PRIMARY KEY(publisher,template_id,version)
            );
            """
        )
        manifest_json = Path("templates/quant_research/manifest.json").read_text(
            encoding="utf-8"
        )
        self.conn.execute(
            """INSERT INTO template_registry_packages_v1
               VALUES('agentops-mis','quant_research','1.0.0',?,?,'unsigned_candidate',
                      'compatible','validated')""",
            (manifest_json, "678aefc1446287baa1d1d45ab9f7030498b5c5fb60cd289470b8db4f28fd903c"),
        )
        self.store = TemplateCorePermissionGrantStore(self.conn)
        self.values = {
            "grant_id": "permission:quant:reader",
            "workspace_id": "ws_1",
            "template_id": "quant_research",
            "subject_kind": "agent",
            "subject_id": "agent_1",
            "action": "quant_research.permission.read",
            "scope_kind": "project",
            "scope_id": "prj_1",
            "decision": "allow",
            "created_at": "2026-08-12T00:00:00Z",
        }

    def tearDown(self) -> None:
        self.conn.close()

    def authority(self) -> dict[str, str]:
        omitted = {"grant_id", "decision", "created_at"}
        return {key: value for key, value in self.values.items() if key not in omitted}

    def test_integrity_ambiguity_membership_and_revocation_fail_closed(self) -> None:
        self.store.register(**self.values)
        self.assertEqual(
            self.store.resolve(**self.authority())["grant_id"],
            self.values["grant_id"],
        )
        duplicate = {**self.values, "grant_id": "permission:quant:duplicate"}
        self.store.register(**duplicate)
        with self.assertRaisesRegex(PermissionError, "ambiguous"):
            self.store.resolve(**self.authority())
        self.store.revoke(
            grant_id=duplicate["grant_id"], revoked_at="2026-08-12T01:00:00Z",
        )
        self.conn.execute("DELETE FROM workspace_agent_memberships")
        with self.assertRaisesRegex(PermissionError, "inactive"):
            self.store.resolve(**self.authority())
        self.conn.execute("INSERT INTO workspace_agent_memberships VALUES('ws_1','agent_1')")
        self.store.revoke(
            grant_id=self.values["grant_id"], revoked_at="2026-08-12T02:00:00Z",
        )
        self.conn.execute(
            """UPDATE template_core_permission_grants_v1
               SET status='active',revoked_at=NULL WHERE grant_id=?""",
            (self.values["grant_id"],),
        )
        with self.assertRaisesRegex(PermissionError, "lifecycle"):
            self.store.resolve(**self.authority())

    def test_materialize_once_preserves_revoked_tombstone(self) -> None:
        self.assertTrue(self.store.materialize_once(**self.values))
        self.store.revoke(
            grant_id=self.values["grant_id"], revoked_at="2026-08-12T02:00:00Z",
        )
        self.assertFalse(self.store.materialize_once(**self.values))
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM template_core_permission_grants_v1 WHERE grant_id=?",
                (self.values["grant_id"],),
            ).fetchone()["status"],
            "revoked",
        )

    def test_installation_registry_and_frozen_manifest_are_rechecked(self) -> None:
        self.store.register(**self.values)
        self.conn.execute(
            """UPDATE template_installations_v1 SET state='disabled'
               WHERE workspace_id='ws_1' AND template_id='quant_research'"""
        )
        with self.assertRaisesRegex(PermissionError, "template"):
            self.store.resolve(**self.authority())
        self.conn.execute(
            """UPDATE template_installations_v1 SET state='active'
               WHERE workspace_id='ws_1' AND template_id='quant_research'"""
        )
        self.conn.execute(
            """UPDATE template_registry_packages_v1 SET manifest_hash='bad'
               WHERE template_id='quant_research'"""
        )
        with self.assertRaisesRegex(PermissionError, "template"):
            self.store.resolve(**self.authority())

    def test_compatibility_signature_and_malformed_manifest_fail_closed(self) -> None:
        for column, value in (
            ("compatibility_status", "mis_version_too_old"),
            ("signature_status", "revoked"),
            ("manifest_json", "[]"),
            ("manifest_json", '{"permissions":null}'),
        ):
            with self.subTest(column=column, value=value):
                self.conn.execute(
                    f"UPDATE template_registry_packages_v1 SET {column}=?",
                    (value,),
                )
                with self.assertRaisesRegex(ValueError, "Template Core permission"):
                    self.store.register(**self.values)
                manifest_json = Path("templates/quant_research/manifest.json").read_text(
                    encoding="utf-8"
                )
                self.conn.execute(
                    """UPDATE template_registry_packages_v1
                       SET manifest_json=?,signature_status='unsigned_candidate',
                           compatibility_status='compatible'""",
                    (manifest_json,),
                )

    def test_production_mode_rejects_existing_unsigned_candidate_grant(self) -> None:
        self.store.register(**self.values)
        with patch.dict(
            "os.environ", {"AGENTOPS_DEPLOYMENT_MODE": "private_host"}, clear=False,
        ):
            with self.assertRaisesRegex(PermissionError, "template"):
                self.store.resolve(**self.authority())

    def test_production_mode_rechecks_current_verified_trust(self) -> None:
        manifest = json.loads(
            Path("templates/quant_research/manifest.json").read_text(encoding="utf-8")
        )
        manifest["integrity"]["signature"] = {
            "status": "verified", "algorithm": "ed25519",
            "key_id": "revoked-or-missing", "value": "invalid",
        }
        self.conn.execute(
            """UPDATE template_registry_packages_v1
               SET manifest_json=?,signature_status='verified'""",
            (json.dumps(manifest),),
        )
        with patch.dict(
            "os.environ", {"AGENTOPS_DEPLOYMENT_MODE": "private_host"}, clear=False,
        ):
            with self.assertRaisesRegex(ValueError, "manifest trust"):
                self.store.register(**self.values)


if __name__ == "__main__":
    unittest.main()
