from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime, timezone
import sqlite3
import tempfile
from pathlib import Path
import unittest

from template_runtime.protocols import (
    InstallationIdentity, LifecycleCommand, LifecycleReceipt,
    TemplateMigrationPort,
)
from templates.quant_research.api import register_api_routes
from templates.quant_research.cli import execute_cli, register_cli_commands
from templates.quant_research.memory import QuantMemoryPolicy
from templates.quant_research.models import QuantContractError, canonical_sha256
from templates.quant_research.repository import QuantRepository, QuantTemplateMigrationAdapter
from templates.quant_research.service import QuantResearchService

from tests.templates.quant_research.support import (
    FakeCoreOutbox, FakeEvidence, FakeGovernance, make_memory, make_provider,
    make_repository, make_request, make_runtime,
)


class PlatformIntegrationTests(unittest.TestCase):
    def test_transactional_outbox_is_frozen_port_and_phase_event_is_atomic(self) -> None:
        core_outbox = FakeCoreOutbox()
        repository = make_repository(core_outbox=core_outbox)
        repository.migrate()
        repository.save_checkpoint(
            workflow_id="qwf_outbox", workspace_id="workspace-a", project_id="project-a",
            run_id="run-a", phase="initialized", state={"ok": True}, expected_version=0,
        )
        self.assertIsNone(repository.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='quant_research_outbox'"
        ).fetchone())
        self.assertEqual(repository.connection.execute(
            "SELECT COUNT(*) FROM mis_core_outbox_test_double"
        ).fetchone()[0], 1)
        self.assertIsNotNone(repository.load_checkpoint(
            "qwf_outbox", "workspace-a", "project-a"
        ))

        rejected = make_repository(core_outbox=FakeCoreOutbox(fail_readback=True))
        rejected.migrate()
        with self.assertRaisesRegex(QuantContractError, "outbox readback"):
            rejected.save_checkpoint(
                workflow_id="qwf_atomic_failure", workspace_id="workspace-a",
                project_id="project-a", run_id="run-a", phase="initialized",
                state={"ok": True}, expected_version=0,
            )
        self.assertIsNone(rejected.load_checkpoint(
            "qwf_atomic_failure", "workspace-a", "project-a"
        ))
        self.assertIsNone(rejected.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='mis_core_outbox_test_double'"
        ).fetchone())

        request = make_request()
        business_rejected = make_repository(core_outbox=FakeCoreOutbox(fail_readback=True))
        business_rejected.migrate()
        with self.assertRaisesRegex(QuantContractError, "outbox readback"):
            business_rejected.put_immutable(request.universe)
        self.assertEqual(business_rejected.connection.execute(
            "SELECT COUNT(*) FROM quant_research_records"
        ).fetchone()[0], 0)

    def test_complete_frozen_migration_port_uses_core_receipt_issuer(self) -> None:
        issued = []

        def issue(*, transaction_id, readback_hash, command):
            issued.append(transaction_id)
            receipt_hash = canonical_sha256((transaction_id, readback_hash, command.action_hash))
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

        def authorize_migration(**values):
            return {
                "verified": True, "prepared_action_status": "approved",
                "approval_status": "approved", "consume_once": values["consume"],
                **values,
            }

        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / "quant-domain.sqlite3"
            repository = QuantRepository(sqlite3.connect(database))
            adapter = QuantTemplateMigrationAdapter(
                repository, backup_dir=Path(temp), receipt_issuer=issue,
                authorize_command=authorize_migration,
            )
            self.assertIsInstance(adapter, TemplateMigrationPort)
            identity = InstallationIdentity("workspace-a", "quant_research")
            self.assertTrue(adapter.dry_run(identity, "1.0.0")["dry_run"])
            command = LifecycleCommand(
                operation="install", workspace_id="workspace-a", template_id="quant_research",
                target_version="1.0.0", idempotency_key="quant:migration:one",
                action_hash="b" * 64, actor_id="operator:a",
                approval_id="approval:quant-migration",
                correlation_id="prepared_action:quant-migration",
            )
            applied = adapter.apply_once(command, [adapter.MIGRATION_ID])
            repository.connection.close()

            restarted_repository = QuantRepository(sqlite3.connect(database))
            restarted = QuantTemplateMigrationAdapter(
                restarted_repository, backup_dir=Path(temp), receipt_issuer=issue,
                authorize_command=authorize_migration,
            )
            readback = restarted.readback(identity, [restarted.MIGRATION_ID])
            self.assertTrue(readback["readback_ok"])
            receipt = restarted.receipt(applied["transaction_id"], readback["readback_hash"])
            self.assertEqual(receipt.audit_id, "core_audit:migration")
            self.assertEqual(issued, [applied["transaction_id"]])
            backup = restarted.backup(identity)
            restarted.repository.connection.close()

            restored_repository = QuantRepository(sqlite3.connect(database))
            restored = QuantTemplateMigrationAdapter(
                restored_repository, backup_dir=Path(temp), receipt_issuer=issue,
                authorize_command=authorize_migration,
            )
            restore_command = replace(
                command, operation="restore", idempotency_key="quant:migration:restore",
                action_hash="c" * 64, approval_id="approval:quant-restore",
                correlation_id="prepared_action:quant-restore",
            )
            with self.assertRaisesRegex(QuantContractError, "invalid governed"):
                restored.restore(command, backup["backup_receipt_id"])
            with self.assertRaisesRegex(QuantContractError, "invalid governed"):
                restored.rollback(restore_command, backup["backup_receipt_id"])
            self.assertTrue(restored.restore(
                restore_command, backup["backup_receipt_id"]
            )["readback_ok"])
            self.assertTrue(restored.restore(
                restore_command, backup["backup_receipt_id"]
            )["readback_ok"])
            self.assertGreaterEqual(restored.repository.connection.execute(
                "SELECT COUNT(*) FROM quant_research_migration_operations"
            ).fetchone()[0], 2)

            denied = QuantTemplateMigrationAdapter(
                restored_repository, backup_dir=Path(temp), receipt_issuer=issue,
                authorize_command=lambda **_: {"verified": False},
            )
            with self.assertRaisesRegex(QuantContractError, "PreparedAction/Approval"):
                denied.apply_once(replace(command, idempotency_key="denied"), [denied.MIGRATION_ID])

    def test_restore_journal_recovers_ledger_after_post_overwrite_crash(self) -> None:
        def authorize_migration(**values):
            return {
                "verified": True, "prepared_action_status": "approved",
                "approval_status": "approved", "consume_once": values["consume"],
                **values,
            }

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            database = root / "quant-domain.sqlite3"
            repository = QuantRepository(sqlite3.connect(database))
            adapter = QuantTemplateMigrationAdapter(
                repository, backup_dir=root, receipt_issuer=lambda **_: None,
                authorize_command=authorize_migration,
            )
            repository.migrate()
            identity = InstallationIdentity("workspace-a", "quant_research")
            backup = adapter.backup(identity)
            command = LifecycleCommand(
                operation="restore", workspace_id="workspace-a",
                template_id="quant_research", target_version="1.0.0",
                idempotency_key="quant:restore:crash", action_hash="d" * 64,
                actor_id="operator:a", approval_id="approval:restore:crash",
                correlation_id="prepared_action:restore:crash",
            )
            original_restore = repository.restore_verified_backup

            def crash_after_overwrite(path, expected_sha256):
                original_restore(path, expected_sha256)
                raise RuntimeError("simulated crash after database overwrite")

            repository.restore_verified_backup = crash_after_overwrite
            with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                adapter.restore(command, backup["backup_receipt_id"])
            self.assertTrue(tuple(root.glob(".quant-restore-*.json")))
            repository.connection.close()

            restarted_repository = QuantRepository(sqlite3.connect(database))
            restarted = QuantTemplateMigrationAdapter(
                restarted_repository, backup_dir=root, receipt_issuer=lambda **_: None,
                authorize_command=lambda **values: {
                    "verified": True, "prepared_action_status": "approved",
                    "approval_status": "approved", "consume_once": False,
                    **values,
                },
            )
            operation_id = "quant-restore:" + canonical_sha256((
                command.workspace_id, command.idempotency_key,
                backup["backup_receipt_id"],
            ))[:24]
            recovered = restarted._get_operation(
                operation_id, command.workspace_id, "transaction"
            )
            self.assertEqual(recovered["command"], asdict(command))
            self.assertFalse(tuple(root.glob(".quant-restore-*.json")))
            self.assertTrue(restarted.restore(
                command, backup["backup_receipt_id"]
            )["idempotent"])

    def test_api_routes_are_callable_and_cli_dispatches_same_operations(self) -> None:
        repository = make_repository()
        repository.migrate()
        request = make_request()
        repository.put_immutable(request.universe)
        prepared_calls = []

        def prepare(**values):
            prepared_calls.append(values)
            return {
                "prepared_action_id": "pa:quant", "approval_id": "approval:quant",
                "status": "prepared", "approval_status": "pending",
                "permission_decision": "allow", "readback_ok": True, **values,
            }

        def authorize(**values):
            if values["permission"] == "quant_research.permission.read":
                return {"decision": "allow"}
            return {"decision": "allow", "readback_ok": True, **values}

        routes = register_api_routes(
            repository,
            authorize=authorize,
            prepare_action=prepare,
            runtime_health=lambda: {"status": "ready", "runtime_contract": "openjiuwen-runtime/v1"},
        )
        self.assertTrue(routes)
        self.assertTrue(all(callable(route["handler"]) for route in routes))
        route_keys = {(route["method"], route["path"]) for route in routes}
        self.assertIn(
            ("POST", "/api/v1/templates/quant_research/backtests/backtest"),
            route_keys,
        )
        self.assertIn(
            ("GET", "/api/v1/templates/quant_research/memory-candidates"),
            route_keys,
        )
        universes = next(route for route in routes if route["operation"] == "universes.list")
        result = universes["handler"](
            workspace_id=request.core.workspace_id, project_id=request.core.project_id
        )
        self.assertEqual(result["items"][0]["id"], request.universe.universe_id)
        action = next(route for route in routes if route["operation"] == "backtests.backtest")
        prepared = action["handler"](
            workspace_id=request.core.workspace_id, project_id=request.core.project_id,
            run_id=request.core.run_id,
            payload={"idempotency_key": "api:backtest", "broker_order_execution": "deny"},
        )
        self.assertEqual(prepared["items"][0]["prepared_action_id"], "pa:quant")
        self.assertRegex(prepared_calls[0]["action_hash"], r"^[0-9a-f]{64}$")

        denied_routes = register_api_routes(
            repository,
            authorize=lambda **_: {"decision": "deny"},
            prepare_action=lambda **_: self.fail("denied mutation reached prepare_action"),
            runtime_health=lambda: {"status": "ready"},
        )
        denied = next(
            route for route in denied_routes if route["operation"] == "backtests.backtest"
        )
        with self.assertRaisesRegex(QuantContractError, "permission readback"):
            denied["handler"](
                workspace_id=request.core.workspace_id,
                project_id=request.core.project_id,
                run_id=request.core.run_id,
                payload={"idempotency_key": "api:denied", "broker_order_execution": "deny"},
            )
        calls = []
        cli = execute_cli(
            ("agentops", "template", "quant-research", "health"), {},
            invoke_api=lambda operation, arguments: calls.append((operation, arguments)) or {"status": "ready"},
        )
        self.assertEqual(cli["status"], "ready")
        self.assertEqual(calls, [("health.read", {})])
        self.assertTrue(all(item["api_operation"] for item in register_cli_commands()))

    def test_malicious_governance_and_evidence_readback_cannot_promote_success(self) -> None:
        class WrongContext(FakeGovernance):
            def verify_execution_context(self, **values):
                result = super().verify_execution_context(**values)
                return {**result, "approval_status": "pending"}

        with self.assertRaisesRegex(QuantContractError, "execution context"):
            QuantResearchService(
                repository=make_repository(), evidence=FakeEvidence(), runtime=make_runtime(),
                governance=WrongContext(),
                memory=make_memory(),
            ).run(request=make_request(workflow_id="qwf_wrong_context"), provider=make_provider())

        class MissingArtifact(FakeEvidence):
            def read_artifact(self, **values):
                return {"verified": False, **values}

        with self.assertRaisesRegex(QuantContractError, "artifact readback"):
            QuantResearchService(
                repository=make_repository(), evidence=MissingArtifact(), runtime=make_runtime(),
                governance=FakeGovernance(),
                memory=make_memory(),
            ).run(request=make_request(workflow_id="qwf_missing_artifact"), provider=make_provider())

        class WrongRoleOutput(FakeGovernance):
            def verify_runtime_receipt(self, **values):
                result = super().verify_runtime_receipt(**values)
                if result["role"] == "risk_officer":
                    result["structured_output"] = {
                        **result["structured_output"], "enforcement": "advisory"
                    }
                return result

        with self.assertRaisesRegex(QuantContractError, "risk_officer structured output"):
            QuantResearchService(
                repository=make_repository(), evidence=FakeEvidence(), runtime=make_runtime(),
                governance=WrongRoleOutput(), memory=make_memory(),
            ).run(request=make_request(workflow_id="qwf_wrong_role_output"), provider=make_provider())

        class RejectingRiskOfficer(FakeGovernance):
            def verify_runtime_receipt(self, **values):
                result = super().verify_runtime_receipt(**values)
                if result["role"] == "risk_officer":
                    output = {**result["structured_output"], "decision": "reject",
                              "violations": ["operator_halt"]}
                    result["structured_output"] = output
                    result["output_hash"] = canonical_sha256(output)
                return result

        with self.assertRaisesRegex(QuantContractError, "Risk Officer rejected"):
            QuantResearchService(
                repository=make_repository(), evidence=FakeEvidence(), runtime=make_runtime(),
                governance=RejectingRiskOfficer(), memory=make_memory(),
            ).run(request=make_request(workflow_id="qwf_risk_rejected"), provider=make_provider())

    def test_memory_is_candidate_only_with_stale_or_superseded_lifecycle(self) -> None:
        class CoreMemory:
            def __init__(self): self.values = {}
            def propose_candidate(self, **values):
                candidate_id = "memory-candidate:quant"
                self.values[candidate_id] = {"candidate_id": candidate_id, "verified": True, **values}
                return candidate_id
            def read_candidate(self, *, candidate_id, workspace_id):
                return self.values[candidate_id]
            def mark_stale_or_superseded(self, **values):
                return {"verified": True, "candidate_id": values["candidate_id"],
                        "workspace_id": values["workspace_id"],
                        "status": "superseded" if values["superseded_by"] else "stale"}

        policy = QuantMemoryPolicy(CoreMemory())
        candidate_id = policy.propose(
            workspace_id="workspace-a", project_id="project-a", run_id="run-a",
            statement="The governed result is reproducible.", source_refs=("artifact:a", "eval:a"),
            snapshot_hash="a" * 64, protocol_hash="b" * 64, idempotency_key="memory:a",
        )
        result = policy.invalidate(
            candidate_id=candidate_id, workspace_id="workspace-a", reason="new snapshot",
            superseded_by="memory-candidate:new", idempotency_key="memory:a:supersede",
        )
        self.assertEqual(result["status"], "superseded")


if __name__ == "__main__":
    unittest.main()
