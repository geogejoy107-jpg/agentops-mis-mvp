from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from template_runtime.migration import TemplateMigrationAdapter
from template_runtime.platform import TemplatePlatformService
from template_runtime.protocols import (
    InstallationIdentity,
    LifecycleCommand,
    TemplateMigrationPort,
)

from test_platform_service import profile, versioned_manifest


class MigrationAdapterTests(unittest.TestCase):
    def test_frozen_port_is_restart_safe_and_exactly_bound(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "platform.sqlite"
            conn = sqlite3.connect(database)
            service = TemplatePlatformService(conn)
            service.initialize()
            service.register_manifest(versioned_manifest("1.0.0"))
            service.register_manifest(versioned_manifest("1.1.0"))
            service.register_profile(profile())

            install = service.prepare_lifecycle(
                workspace_id="ws_1",
                template_id="research_lab",
                operation="install",
                actor_id="agent_1",
                idempotency_key="install_key",
                target_version="1.0.0",
                run_id="run_1",
                audit_id="audit_1",
            )
            service.record_approval(
                install["operation_id"],
                approval_id="approval_install",
                approval_status="approved",
                approved_action_hash=install["action_hash"],
            )
            service.execute_lifecycle(
                install["operation_id"], run_id="run_1", audit_id="audit_1"
            )
            conn.executescript("""
            CREATE TABLE approvals(approval_id TEXT PRIMARY KEY,decision TEXT,subject_type TEXT,subject_id TEXT,subject_hash TEXT,run_id TEXT);
            CREATE TABLE prepared_actions(action_id TEXT PRIMARY KEY,approval_id TEXT,workspace_id TEXT,run_id TEXT,requested_by_agent_id TEXT,action_type TEXT,target_resource TEXT,action_hash TEXT,status TEXT);
            """)
            prepared = service.prepare_lifecycle(
                workspace_id="ws_1",
                template_id="research_lab",
                operation="upgrade",
                actor_id="agent_1",
                idempotency_key="upgrade_key",
                target_version="1.1.0",
                run_id="run_1",
                audit_id="audit_1",
            )
            service.record_approval(
                prepared["operation_id"],
                approval_id="approval_upgrade",
                approval_status="approved",
                approved_action_hash=prepared["action_hash"],
            )
            identity = InstallationIdentity("ws_1", "research_lab")
            adapter = TemplateMigrationAdapter(service, workspace_id="ws_1")
            with self.assertRaises(Exception):
                adapter.dry_run(InstallationIdentity("ws_other", "research_lab"), "1.1.0")
            with self.assertRaises(Exception):
                adapter.backup(identity)
            conn.execute(
                "INSERT INTO approvals VALUES(?,?,?,?,?,?)",
                ("approval_upgrade", "approved", "template_lifecycle", prepared["operation_id"], prepared["action_hash"], "run_1"),
            )
            conn.execute(
                "INSERT INTO prepared_actions VALUES(?,?,?,?,?,?,?,?,?)",
                ("action_upgrade", "approval_upgrade", "ws_1", "run_1", "agent_1", "template_lifecycle.upgrade", prepared["operation_id"], prepared["action_hash"], "approved"),
            )
            command = LifecycleCommand(
                operation="upgrade",
                workspace_id="ws_1",
                template_id="research_lab",
                target_version="1.1.0",
                idempotency_key="upgrade_key",
                action_hash=prepared["action_hash"],
                actor_id="agent_1",
                approval_id="approval_upgrade",
                correlation_id=prepared["operation_id"],
            )
            self.assertIsInstance(adapter, TemplateMigrationPort)
            plan = adapter.dry_run(identity, "1.1.0")
            backup = adapter.backup(identity)
            self.assertEqual(backup["snapshot"]["version"], "1.0.0")
            receipt = adapter.apply_once(command, plan["migration_ids"])
            conn.close()

            restarted_conn = sqlite3.connect(database)
            restarted = TemplateMigrationAdapter(
                TemplatePlatformService(restarted_conn), workspace_id="ws_1"
            )
            restarted.service.initialize()
            readback = restarted.readback(identity, plan["migration_ids"])
            self.assertEqual(readback["installation"]["version"], "1.1.0")
            typed = restarted.receipt(
                receipt["transaction_id"], receipt["readback_hash"]
            )
            self.assertEqual(typed.receipt_hash, receipt["receipt_hash"])
            with self.assertRaises(Exception):
                restarted.receipt(receipt["transaction_id"], "0" * 64)
            restarted_conn.close()


if __name__ == "__main__":
    unittest.main()
