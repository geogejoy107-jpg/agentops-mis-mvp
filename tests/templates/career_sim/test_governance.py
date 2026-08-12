from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from template_runtime.protocols import (
    InstallationIdentity,
    LifecycleCommand,
    TemplateMigrationPort,
)
from templates.career_sim.errors import CareerError, ErrorCode
from templates.career_sim.api import register_api_routes
from templates.career_sim.cli import execute_cli, register_cli
from templates.career_sim.fixtures import FakeMisCorePort, reference_profile
from templates.career_sim.models import content_hash
from templates.career_sim.policy import ExplainableCareerPolicy
from templates.career_sim.reports import build_episode_report, export_submission
from templates.career_sim.service import (
    ADMIN_PERMISSION,
    READ_PERMISSION,
    RUN_PERMISSION,
    CareerSimService,
    PermissionContext,
)
from templates.career_sim.simulator import ReferenceCareerSimulator
from templates.career_sim.store import CareerStore, CareerTemplateMigrationAdapter, MIGRATION_ID


class GovernanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.core = FakeMisCorePort()
        self.store = CareerStore(Path(self.temp.name) / "career.db")
        self.service = CareerSimService(self.store, core_port=self.core)
        self.service.install()
        self.permission = PermissionContext(
            "workspace-a", "identity:operator", frozenset({READ_PERMISSION, RUN_PERMISSION, ADMIN_PERMISSION})
        )

    def tearDown(self):
        self.temp.cleanup()

    def create(self):
        return self.service.create_episode(
            permission=self.permission,
            profile=reference_profile(),
            seed=3,
            episode_id="cep_eeeeeeeeeeeeeeeeeeeeeeee",
            core_project_id="project:career",
            core_task_id="task:career",
            core_plan_id="plan:career",
            core_run_id="run:career",
        )

    def test_core_readback_failure_prevents_episode(self):
        original = self.core.read_authority
        self.core.read_authority = lambda kind, reference, *, workspace_id: (
            {**original(kind, reference, workspace_id=workspace_id), "readback_ok": False}
            if kind == "plan" else original(kind, reference, workspace_id=workspace_id)
        )
        with self.assertRaises(ValueError):
            self.create()

    def test_runtime_receipt_binding_and_monthly_calls_fail_before_step(self):
        snapshot = self.create()
        action = ExplainableCareerPolicy().decide(self.service.observe(snapshot.episode_id, permission=self.permission))
        self.core.read_runtime_receipt = lambda receipt_id, *, run_id, workspace_id, month: {
            "receipt_id": receipt_id, "run_id": "run:other", "workspace_id": workspace_id,
            "month": month, "status": "completed", "signature_verified": True,
            "model_calls": 1, "cost_usd": 0,
        }
        with self.assertRaises(ValueError):
            self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="runtime:bad", core_run_id="run:career", runtime_receipt_id="runtime:bad")
        self.core.read_runtime_receipt = lambda receipt_id, *, run_id, workspace_id, month: {
            "receipt_id": receipt_id, "run_id": run_id, "workspace_id": workspace_id,
            "month": month, "status": "completed", "signature_verified": True,
            "model_calls": 8, "cost_usd": 0,
        }
        with self.assertRaises(CareerError) as caught:
            self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="runtime:calls", core_run_id="run:career", runtime_receipt_id="runtime:calls")
        self.assertEqual(caught.exception.code, ErrorCode.COST_BUDGET_EXCEEDED)
        self.assertEqual(self.store.episode(snapshot.episode_id, workspace_id="workspace-a")["latest_month"], 0)

    def test_core_event_readback_failure_is_reconciled_on_retry(self):
        snapshot = self.create()
        action = ExplainableCareerPolicy().decide(self.service.observe(snapshot.episode_id, permission=self.permission))
        original = self.core.read_domain_event
        self.core.read_domain_event = lambda event_id, *, idempotency_key: {}
        with self.assertRaises(CareerError):
            self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="event:once", core_run_id="run:career")
        self.assertEqual(len(self.store.steps(snapshot.episode_id, workspace_id="workspace-a")), 1)
        self.assertEqual(len(self.core.events), 1)
        self.core.read_domain_event = original
        self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="event:once", core_run_id="run:career")
        self.assertEqual(len(self.core.events), 1)

    def test_official_report_requires_terminal_48_and_exact_trusted_binding(self):
        profile = reference_profile()
        engine = ReferenceCareerSimulator(profile)
        engine.initialize(episode_id="cep_ffffffffffffffffffffffff", workspace_id="workspace-a", profile=profile, seed=9)
        receipts = []
        while not engine.state.terminated:
            action = ExplainableCareerPolicy().decide(engine.observe())
            _, receipt = engine.step(action, idempotency_key=f"report:{engine.state.month + 1}", core_run_id="report")
            receipts.append(receipt.as_dict())
        report = build_episode_report(state=engine.state, receipts=receipts, acceptance_kind="official_target", core_port=self.core)
        self.assertTrue(report["official_acceptance"])
        self.assertTrue(export_submission(report)["official_acceptance"])
        partial = build_episode_report(state=replace(engine.state, month=0, terminated=False), receipts=(), acceptance_kind="official_target", core_port=self.core)
        self.assertFalse(partial["official_acceptance"])
        self.core.verify_official_receipt = lambda receipt, *, expected: {
            "verified": True, "signature_verified": True, "binding_hash": content_hash({"wrong": True}),
            "receipt_status": "final", "revoked": False, "readback_ok": True,
        }
        rejected = build_episode_report(state=engine.state, receipts=receipts, acceptance_kind="official_target", core_port=self.core)
        self.assertFalse(rejected["official_acceptance"])

    def test_complete_template_migration_port_and_receipt_binding(self):
        adapter = CareerTemplateMigrationAdapter(str(Path(self.temp.name) / "port.db"))
        self.assertIsInstance(adapter, TemplateMigrationPort)
        identity = InstallationIdentity("workspace-a", "career_sim")
        self.assertTrue(adapter.dry_run(identity, "1.0.0")["dry_run"])
        command = LifecycleCommand(
            operation="install", workspace_id="workspace-a", template_id="career_sim",
            target_version="1.0.0", idempotency_key="migration:one", action_hash="a" * 64,
            actor_id="identity:operator", approval_id="approval:migration", correlation_id="career",
        )
        applied = adapter.apply_once(command, [MIGRATION_ID])
        readback = adapter.readback(identity, [MIGRATION_ID])
        self.assertTrue(readback["readback_ok"])
        receipt = adapter.receipt(applied["transaction_id"], readback["readback_hash"])
        self.assertEqual(receipt.action_hash, command.action_hash)
        backup = adapter.backup(identity)
        self.assertTrue(adapter.rollback(command, backup["backup_receipt_id"])["readback_ok"])
        self.assertTrue(adapter.restore(command, backup["backup_receipt_id"])["readback_ok"])
        with self.assertRaises(CareerError):
            adapter.receipt(applied["transaction_id"], "wrong")

    def test_api_routes_are_callable_and_cli_executes_api(self):
        routes = register_api_routes(self.service)
        self.assertTrue(routes)
        self.assertTrue(all(callable(route["handler"]) for route in routes))
        health = next(route for route in routes if route["path"].endswith("/health"))["handler"]()
        self.assertEqual(health["api_version"], "career-api/v1")
        calls = []
        result = execute_cli(
            "agentops template career health",
            {},
            invoke_api=lambda operation, arguments: calls.append((operation, arguments)) or health,
        )
        self.assertEqual(result["api_version"], "career-api/v1")
        self.assertEqual(calls, [("health.read", {})])
        self.assertTrue(all("api_operation" in item for item in register_cli()))


if __name__ == "__main__":
    unittest.main()
