from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import tempfile
from pathlib import Path
import unittest

from template_runtime.protocols import (
    InstallationIdentity, LifecycleCommand, LifecycleReceipt,
    TemplateMigrationPort, TransactionalOutboxPort,
)
from templates.quant_research.api import register_api_routes
from templates.quant_research.cli import execute_cli, register_cli_commands
from templates.quant_research.memory import QuantMemoryPolicy
from templates.quant_research.models import QuantContractError, canonical_sha256
from templates.quant_research.repository import QuantTemplateMigrationAdapter
from templates.quant_research.service import QuantResearchService

from tests.templates.quant_research.support import (
    FakeEvidence, FakeGovernance, make_provider, make_repository, make_request,
    make_runtime,
)


class PlatformIntegrationTests(unittest.TestCase):
    def test_transactional_outbox_is_frozen_port_and_phase_event_is_atomic(self) -> None:
        repository = make_repository()
        self.assertIsInstance(repository, TransactionalOutboxPort)
        repository.migrate()
        repository.save_checkpoint(
            workflow_id="qwf_outbox", workspace_id="workspace-a", project_id="project-a",
            run_id="run-a", phase="initialized", state={"ok": True}, expected_version=0,
        )
        claimed = repository.claim("core-projector", 10)
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0].sequence, 1)
        self.assertEqual(claimed[0].correlation_id, "run-a")
        repository.acknowledge(claimed[0].outbox_id, "a" * 64)
        self.assertEqual(repository.claim("core-projector", 10), ())

    def test_complete_frozen_migration_port_uses_core_receipt_issuer(self) -> None:
        repository = make_repository()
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

        with tempfile.TemporaryDirectory() as temp:
            adapter = QuantTemplateMigrationAdapter(
                repository, backup_dir=Path(temp), receipt_issuer=issue
            )
            self.assertIsInstance(adapter, TemplateMigrationPort)
            identity = InstallationIdentity("workspace-a", "quant_research")
            self.assertTrue(adapter.dry_run(identity, "1.0.0")["dry_run"])
            command = LifecycleCommand(
                operation="install", workspace_id="workspace-a", template_id="quant_research",
                target_version="1.0.0", idempotency_key="quant:migration:one",
                action_hash="b" * 64, actor_id="operator:a",
                approval_id="approval:quant-migration", correlation_id="quant-migration",
            )
            applied = adapter.apply_once(command, [adapter.MIGRATION_ID])
            readback = adapter.readback(identity, [adapter.MIGRATION_ID])
            self.assertTrue(readback["readback_ok"])
            receipt = adapter.receipt(applied["transaction_id"], readback["readback_hash"])
            self.assertEqual(receipt.audit_id, "core_audit:migration")
            self.assertEqual(issued, [applied["transaction_id"]])
            backup = adapter.backup(identity)
            self.assertTrue(adapter.restore(command, backup["backup_receipt_id"])["readback_ok"])

    def test_api_routes_are_callable_and_cli_dispatches_same_operations(self) -> None:
        repository = make_repository()
        repository.migrate()
        request = make_request()
        repository.put_immutable(request.universe)
        prepared_calls = []

        def prepare(**values):
            prepared_calls.append(values)
            return {"prepared_action_id": "pa:quant", "status": "prepared", **values}

        routes = register_api_routes(
            repository,
            authorize=lambda **_: {"decision": "allow"},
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
        result = universes["handler"](workspace_id=request.core.workspace_id)
        self.assertEqual(result["items"][0]["id"], request.universe.universe_id)
        action = next(route for route in routes if route["operation"] == "backtests.backtest")
        prepared = action["handler"](
            workspace_id=request.core.workspace_id, project_id=request.core.project_id,
            run_id=request.core.run_id,
            payload={"idempotency_key": "api:backtest", "broker_order_execution": "deny"},
        )
        self.assertEqual(prepared["items"][0]["prepared_action_id"], "pa:quant")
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
            ).run(request=make_request(workflow_id="qwf_wrong_context"), provider=make_provider())

        class MissingArtifact(FakeEvidence):
            def read_artifact(self, **values):
                return {"verified": False, **values}

        with self.assertRaisesRegex(QuantContractError, "artifact readback"):
            QuantResearchService(
                repository=make_repository(), evidence=MissingArtifact(), runtime=make_runtime(),
                governance=FakeGovernance(),
            ).run(request=make_request(workflow_id="qwf_missing_artifact"), provider=make_provider())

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
