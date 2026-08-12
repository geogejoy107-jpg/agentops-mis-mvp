from __future__ import annotations

import sqlite3
import unittest
from dataclasses import replace

from template_runtime.adapters import TemplateLifecycleAdapter, TemplateRegistryAdapter
from template_runtime.platform import TemplatePlatformError, TemplatePlatformService
from template_runtime.protocols import (
    InstallationIdentity,
    LifecycleCommand,
    TemplateLifecyclePort,
    TemplateRegistryPort,
)

from test_platform_service import versioned_manifest


class PortAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript("""
        CREATE TABLE approvals(approval_id TEXT PRIMARY KEY,decision TEXT,subject_type TEXT,subject_id TEXT,subject_hash TEXT,run_id TEXT);
        CREATE TABLE prepared_actions(action_id TEXT PRIMARY KEY,approval_id TEXT,workspace_id TEXT,run_id TEXT,requested_by_agent_id TEXT,action_type TEXT,target_resource TEXT,action_hash TEXT,status TEXT);
        """)
        self.service = TemplatePlatformService(self.conn)
        self.service.initialize()
        self.service.register_manifest(versioned_manifest("1.0.0"))

    def tearDown(self) -> None:
        self.conn.close()

    def test_registry_uri_is_bounded_and_port_conformant(self) -> None:
        adapter = TemplateRegistryAdapter(self.service, workspace_id="ws_1")
        self.assertIsInstance(adapter, TemplateRegistryPort)
        identity = adapter.discover("registry://agentops-mis/research_lab/1.0.0")
        self.assertEqual(identity.template_id, "research_lab")
        self.assertEqual(
            adapter.resolve("research_lab", "^1.0.0", "1.6.0").version,
            "1.0.0",
        )
        for unsafe in (
            "file:///etc/passwd",
            "registry://agentops-mis/../1.0.0",
            "https://example.com/package.json",
        ):
            with self.subTest(unsafe=unsafe), self.assertRaises(TemplatePlatformError):
                adapter.discover(unsafe)
        with self.assertRaises(TemplatePlatformError):
            adapter.get_installation(InstallationIdentity("ws_other", "research_lab"))

    def test_lifecycle_port_executes_only_exact_persisted_command(self) -> None:
        prepared = self.service.prepare_lifecycle(
            workspace_id="ws_1",
            template_id="research_lab",
            operation="install",
            actor_id="agent_1",
            idempotency_key="install_key",
            target_version="1.0.0",
            run_id="run_1",
            audit_id="audit_1",
        )
        self.service.record_approval(
            prepared["operation_id"],
            approval_id="approval_1",
            approval_status="approved",
            approved_action_hash=prepared["action_hash"],
        )
        command = LifecycleCommand(
            operation="install",
            workspace_id="ws_1",
            template_id="research_lab",
            target_version="1.0.0",
            idempotency_key="install_key",
            action_hash=prepared["action_hash"],
            actor_id="agent_1",
            approval_id="approval_1",
            correlation_id=prepared["operation_id"],
        )
        adapter = TemplateLifecycleAdapter(self.service, workspace_id="ws_1")
        with self.assertRaises(TemplatePlatformError):
            adapter.execute_once(command)
        self.conn.execute(
            "INSERT INTO approvals VALUES(?,?,?,?,?,?)",
            ("approval_1", "approved", "template_lifecycle", prepared["operation_id"], prepared["action_hash"], "run_1"),
        )
        self.conn.execute(
            "INSERT INTO prepared_actions VALUES(?,?,?,?,?,?,?,?,?)",
            ("action_1", "approval_1", "ws_1", "run_1", "agent_1", "template_lifecycle.install", prepared["operation_id"], prepared["action_hash"], "approved"),
        )
        self.assertIsInstance(adapter, TemplateLifecyclePort)
        self.assertEqual(adapter.preview(command)["status"], "approved")
        receipt = adapter.execute_once(command)
        self.assertEqual(receipt.final_state, "installed")
        readback = adapter.readback(InstallationIdentity("ws_1", "research_lab"))
        self.assertEqual(readback.active_version, "1.0.0")
        forged = replace(command, action_hash="0" * 64)
        with self.assertRaises(TemplatePlatformError):
            adapter.preview(forged)
        with self.assertRaises(TemplatePlatformError):
            adapter.readback(InstallationIdentity("ws_other", "research_lab"))


if __name__ == "__main__":
    unittest.main()
