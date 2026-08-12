from __future__ import annotations

import tempfile
import sqlite3
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from template_runtime.protocols import (
    InstallationIdentity,
    LifecycleCommand,
    LifecycleReceipt,
    TemplateMigrationPort,
)
from templates.career_sim.errors import CareerError, ErrorCode
from templates.career_sim.api import register_api_routes
from templates.career_sim.cli import execute_cli, register_cli
from templates.career_sim.fixtures import FakeMisCorePort, reference_profile
from templates.career_sim.integration import mount_career_template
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
        self.service = CareerSimService(self.store, core_port=self.core, outbox_port=self.core)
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

    @staticmethod
    def migration_receipt_issuer(*, transaction_id, readback_hash, command):
        receipt_hash = content_hash((transaction_id, readback_hash, command.action_hash))
        return LifecycleReceipt(
            receipt_id=f"core_receipt:{receipt_hash[:24]}", operation=command.operation,
            workspace_id=command.workspace_id, template_id=command.template_id,
            previous_state="installing", final_state="installed",
            action_hash=command.action_hash, idempotency_key=command.idempotency_key,
            transaction_id=transaction_id, readback_hash=readback_hash,
            receipt_hash=receipt_hash, approval_id=command.approval_id,
            run_id="core_run:migration", audit_id="core_audit:migration",
            artifact_ids=("core_artifact:migration",),
            occurred_at=datetime.now(timezone.utc).isoformat(),
        )

    @staticmethod
    def lifecycle_authorizer(*, command, operation, backup_receipt_id, database_identity_hash):
        return {
            "readback_ok": True, "decision": "allow", "approval_status": "approved",
            "revoked": False, "workspace_id": command.workspace_id,
            "template_id": command.template_id, "actor_id": command.actor_id,
            "approval_id": command.approval_id, "action_hash": command.action_hash,
            "operation": operation, "database_identity_hash": database_identity_hash,
            "backup_receipt_id": backup_receipt_id,
        }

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
        self.core.read_runtime_receipt = lambda receipt_id, *, run_id, workspace_id, month, **binding: {
            "receipt_id": receipt_id, "run_id": "run:other", "workspace_id": workspace_id,
            "month": month, "status": "completed", "signature_verified": True,
            "model_calls": 1, "cost_usd": 0, **binding,
            "readback_ok": True, "trust_status": "trusted", "revocation_checked": True,
            "revoked": False, "receipt_hash": "a" * 64,
            "signed_payload_hash": "b" * 64, "verified_payload_hash": "b" * 64,
        }
        with self.assertRaises(ValueError):
            self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="runtime:bad", core_run_id="run:career", runtime_receipt_id="runtime:bad")
        self.core.read_runtime_receipt = lambda receipt_id, *, run_id, workspace_id, month, **binding: {
            "receipt_id": receipt_id, "run_id": run_id, "workspace_id": workspace_id,
            "month": month, "status": "completed", "signature_verified": True,
            "model_calls": 8, "cost_usd": 0, **binding,
            "readback_ok": True, "trust_status": "trusted", "revocation_checked": True,
            "revoked": False, "receipt_hash": "a" * 64,
            "signed_payload_hash": "b" * 64, "verified_payload_hash": "b" * 64,
        }
        with self.assertRaises(CareerError) as caught:
            self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="runtime:calls", core_run_id="run:career", runtime_receipt_id="runtime:calls")
        self.assertEqual(caught.exception.code, ErrorCode.COST_BUDGET_EXCEEDED)
        self.assertEqual(self.store.episode(snapshot.episode_id, workspace_id="workspace-a")["latest_month"], 0)

    def test_shared_outbox_receipt_binding_failure_rolls_back(self):
        snapshot = self.create()
        action = ExplainableCareerPolicy().decide(self.service.observe(snapshot.episode_id, permission=self.permission))
        original = self.core.append_in_transaction
        self.core.append_in_transaction = lambda event: replace(
            original(event), template_id="quant_research"
        )
        with self.assertRaises(CareerError):
            self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="event:once", core_run_id="run:career")
        self.assertEqual(len(self.store.steps(snapshot.episode_id, workspace_id="workspace-a")), 0)
        self.core.outbox.clear()
        self.core.append_in_transaction = original
        self.service.step(snapshot.episode_id, action, permission=self.permission, idempotency_key="event:once", core_run_id="run:career")
        self.assertEqual(len(self.core.outbox), 1)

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
        self.assertFalse(report["official_acceptance"])
        self.assertFalse(export_submission(report)["official_acceptance"])
        partial = build_episode_report(state=replace(engine.state, month=0, terminated=False), receipts=(), acceptance_kind="official_target", core_port=self.core)
        self.assertFalse(partial["official_acceptance"])
        self.core.verify_official_receipt = lambda receipt, *, expected: {
            "verified": True, "signature_verified": True, "binding_hash": content_hash({"wrong": True}),
            "receipt_status": "final", "revoked": False, "readback_ok": True,
        }
        rejected = build_episode_report(state=engine.state, receipts=receipts, acceptance_kind="official_target", core_port=self.core)
        self.assertFalse(rejected["official_acceptance"])

        official_state = replace(engine.state, simulator_version="career-official/2026.1")
        official_receipts = []
        for item in receipts:
            official_receipts.append({
                **item,
                "acceptance_kind": "official_target",
                "official_receipt_id": f"official:{item['month']}",
                "request_hash": content_hash((official_state.episode_id, item["month"])),
                "simulator_version": official_state.simulator_version,
            })
        official_receipts[-1]["state_hash"] = official_state.state_hash()

        def verify_trusted(receipt, *, expected):
            self.assertEqual(receipt["state_hash"], expected["state_hash"])
            return {
                "verified": True, "signature_verified": True,
                "binding_hash": content_hash(expected), "receipt_status": "final",
                "issuer_type": "official_simulator", "official_distribution_verified": True,
                "trust_status": "trusted", "revocation_checked": True,
                "revoked": False, "readback_ok": True,
            }

        self.core.verify_official_receipt = verify_trusted
        forged = [dict(item) for item in official_receipts]
        for item in forged[:-1]:
            item["official_receipt_id"] = "official:reused"
            item["request_hash"] = "unverified-non-hash"
        rejected_prefix = build_episode_report(
            state=official_state, receipts=forged,
            acceptance_kind="official_target", core_port=self.core,
        )
        self.assertFalse(rejected_prefix["official_acceptance"])
        self.assertEqual(rejected_prefix["official_chain_receipt_count"], 0)
        accepted = build_episode_report(
            state=official_state, receipts=official_receipts,
            acceptance_kind="official_target", core_port=self.core,
        )
        self.assertTrue(accepted["official_acceptance"])
        self.assertTrue(export_submission(accepted)["official_acceptance"])
        self.core.verify_official_receipt = lambda receipt, *, expected: {
            **verify_trusted(receipt, expected=expected), "revoked": True,
        }
        revoked = build_episode_report(
            state=official_state, receipts=official_receipts,
            acceptance_kind="official_target", core_port=self.core,
        )
        self.assertFalse(revoked["official_acceptance"])

    def test_complete_template_migration_port_and_receipt_binding(self):
        adapter = CareerTemplateMigrationAdapter(
            str(Path(self.temp.name) / "port.db"), receipt_issuer=self.migration_receipt_issuer,
            lifecycle_authorizer=self.lifecycle_authorizer,
        )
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
        self.assertEqual(receipt.audit_id, "core_audit:migration")
        adapter.receipt_issuer = lambda **binding: replace(
            self.migration_receipt_issuer(**binding), workspace_id="workspace-other"
        )
        with self.assertRaises(CareerError):
            adapter.receipt(applied["transaction_id"], readback["readback_hash"])
        adapter.receipt_issuer = self.migration_receipt_issuer
        backup = adapter.backup(identity, command=command)
        cross_workspace = replace(command, workspace_id="workspace-b")
        with self.assertRaises(CareerError):
            adapter.restore(cross_workspace, backup["backup_receipt_id"])
        adapter.lifecycle_authorizer = lambda **kwargs: {
            **self.lifecycle_authorizer(**kwargs), "approval_status": "revoked",
        }
        with self.assertRaises(CareerError):
            adapter.restore(command, backup["backup_receipt_id"])
        adapter.lifecycle_authorizer = self.lifecycle_authorizer
        self.assertTrue(adapter.rollback(command, backup["backup_receipt_id"])["readback_ok"])
        self.assertTrue(adapter.restore(command, backup["backup_receipt_id"])["readback_ok"])
        with self.assertRaises(CareerError):
            adapter.receipt(applied["transaction_id"], "wrong")

    def test_migration_backup_and_transaction_survive_adapter_restart(self):
        database = str(Path(self.temp.name) / "durable-port.db")
        adapter = CareerTemplateMigrationAdapter(
            database, receipt_issuer=self.migration_receipt_issuer,
            lifecycle_authorizer=self.lifecycle_authorizer,
        )
        identity = InstallationIdentity("workspace-a", "career_sim")
        command = LifecycleCommand(
            operation="install", workspace_id="workspace-a", template_id="career_sim",
            target_version="1.0.0", idempotency_key="migration:durable",
            action_hash="c" * 64, actor_id="identity:operator",
            approval_id="approval:migration", correlation_id="career",
        )
        applied = adapter.apply_once(command, [MIGRATION_ID])
        readback = adapter.readback(identity, [MIGRATION_ID])
        backup = adapter.backup(identity, command=command)
        restarted = CareerTemplateMigrationAdapter(
            database, receipt_issuer=self.migration_receipt_issuer,
            lifecycle_authorizer=self.lifecycle_authorizer,
        )
        receipt = restarted.receipt(applied["transaction_id"], readback["readback_hash"])
        self.assertEqual(receipt.action_hash, command.action_hash)
        self.assertTrue(restarted.restore(command, backup["backup_receipt_id"])["readback_ok"])

    def test_unbound_candidate_backup_ledger_is_invalidated_fail_closed(self):
        database = str(Path(self.temp.name) / "legacy-ledger.db")
        ledger = database + ".lifecycle.sqlite3"
        conn = sqlite3.connect(ledger)
        try:
            conn.execute(
                "CREATE TABLE migration_backups(backup_receipt_id TEXT PRIMARY KEY, receipt_json TEXT NOT NULL)"
            )
            conn.execute("INSERT INTO migration_backups VALUES('backup:legacy','{}')")
            conn.commit()
        finally:
            conn.close()
        adapter = CareerTemplateMigrationAdapter(
            database, receipt_issuer=self.migration_receipt_issuer,
            lifecycle_authorizer=self.lifecycle_authorizer,
        )
        command = LifecycleCommand(
            operation="restore", workspace_id="workspace-a", template_id="career_sim",
            target_version="1.0.0", idempotency_key="migration:legacy",
            action_hash="d" * 64, actor_id="identity:operator",
            approval_id="approval:migration", correlation_id="career",
        )
        with self.assertRaises(CareerError):
            adapter.restore(command, "backup:legacy")

    def test_core_relationship_graph_mismatch_is_rejected(self):
        original = self.core.read_authority
        self.core.read_authority = lambda kind, reference, *, workspace_id: (
            {**original(kind, reference, workspace_id=workspace_id), "project_id": "project:other"}
            if kind == "task" else original(kind, reference, workspace_id=workspace_id)
        )
        with self.assertRaisesRegex(ValueError, "relationship binding"):
            self.create()

    def test_runtime_receipt_requires_trust_revocation_and_exact_request_binding(self):
        snapshot = self.create()
        action = ExplainableCareerPolicy().decide(
            self.service.observe(snapshot.episode_id, permission=self.permission)
        )
        original = self.core.read_runtime_receipt
        self.core.read_runtime_receipt = lambda *args, **kwargs: {
            **original(*args, **kwargs), "trust_status": "unknown",
        }
        with self.assertRaisesRegex(ValueError, "runtime receipt"):
            self.service.step(
                snapshot.episode_id, action, permission=self.permission,
                idempotency_key="runtime:untrusted", core_run_id="run:career",
            )

    def test_api_routes_are_callable_and_cli_executes_api(self):
        routes = register_api_routes(self.service)
        self.assertTrue(routes)
        self.assertTrue(all(callable(route["handler"]) for route in routes))
        route_map = {(item["method"], item["path"]): item["handler"] for item in routes}
        created = route_map[("POST", "/api/v1/templates/career_sim/episodes")](
            self.permission,
            {
                "profile": reference_profile().__dict__, "seed": 17,
                "episode_id": "cep_121212121212121212121212",
                "core_project_id": "project:career", "core_task_id": "task:career",
                "core_plan_id": "plan:career", "core_run_id": "run:career",
            },
        )
        episode_id = created["snapshot"]["episode_id"]
        observation = route_map[(
            "GET", "/api/v1/templates/career_sim/episodes/{episode_id}/observation"
        )](self.permission, episode_id)["observation"]
        action = ExplainableCareerPolicy().decide(observation)
        wire_action = {
            "action_id": action.action_id, "allocation": action.allocation.__dict__,
            "reason": action.reason, "expected_state_hash": action.expected_state_hash,
            "policy_version": action.policy_version,
        }
        prepared = route_map[(
            "POST", "/api/v1/templates/career_sim/episodes/{episode_id}/actions/prepare"
        )](self.permission, episode_id, {
            "action": wire_action, "core_run_id": "run:career",
            "idempotency_key": "api:prepare:one",
        })["prepared"]
        self.assertEqual(prepared["approval_status"], "not_required")
        stepped = route_map[(
            "POST", "/api/v1/templates/career_sim/episodes/{episode_id}/steps"
        )](self.permission, episode_id, {
            "action": wire_action, "core_run_id": "run:career",
            "idempotency_key": "api:step:one",
            "runtime_receipt_id": prepared["runtime_receipt_id"],
        })
        self.assertEqual(stepped["snapshot"]["month"], 1)
        resumed = route_map[(
            "POST", "/api/v1/templates/career_sim/episodes/{episode_id}/resume"
        )](self.permission, episode_id)
        self.assertEqual(resumed["snapshot"]["state_hash"], stepped["snapshot"]["state_hash"])
        projected = route_map[(
            "GET", "/api/v1/templates/career_sim/surfaces/{surface}"
        )](self.permission, "state", episode_id)
        self.assertEqual(
            projected["view"]["items"][0]["state_hash"], stepped["snapshot"]["state_hash"]
        )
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

    def test_single_sdk_mount_binds_live_api_cli_and_appshell_descriptors(self):
        class RecordingSDK:
            def __init__(self):
                self.calls = []

            def __getattr__(self, name):
                if not name.startswith("register_"):
                    raise AttributeError(name)
                return lambda declaration: self.calls.append((name, declaration))

        sdk = RecordingSDK()
        receipt = mount_career_template(sdk, service=self.service)
        self.assertTrue(receipt["live_handlers_bound"])
        self.assertEqual(receipt["api_route_count"], 10)
        self.assertEqual(receipt["cli_command_count"], 9)
        self.assertEqual(receipt["ui_route_count"], 20)
        api = [item for name, item in sdk.calls if name == "register_api_route"]
        cli = [item for name, item in sdk.calls if name == "register_cli_command"]
        ui = [item for name, item in sdk.calls if name == "register_ui_extension"]
        self.assertTrue(api and all(callable(item["handler"]) for item in api))
        self.assertTrue(cli and all("api_operation" in item for item in cli))
        self.assertEqual(ui[0]["frontend_module"], "templates/career_sim/ui/index.ts")

    def test_surface_routes_project_distinct_persisted_models(self):
        snapshot = self.create()
        action = ExplainableCareerPolicy().decide(
            self.service.observe(snapshot.episode_id, permission=self.permission)
        )
        self.service.step(
            snapshot.episode_id, action, permission=self.permission,
            idempotency_key="projection:one", core_run_id="run:career",
        )
        timeline = self.service.project_surface(
            "timeline", permission=self.permission, episode_id=snapshot.episode_id
        )
        decisions = self.service.project_surface(
            "decisions", permission=self.permission, episode_id=snapshot.episode_id
        )
        state = self.service.project_surface(
            "state", permission=self.permission, episode_id=snapshot.episode_id
        )
        self.assertIn("receipt_id", timeline[0])
        self.assertIn("action_id", decisions[0])
        self.assertIn("state_hash", state[0])
        self.assertNotEqual(set(timeline[0]), set(decisions[0]))


if __name__ == "__main__":
    unittest.main()
