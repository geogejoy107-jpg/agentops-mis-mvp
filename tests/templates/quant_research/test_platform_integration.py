from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime, timezone
import inspect
import os
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest import mock

from template_runtime.protocols import (
    InstallationIdentity, LifecycleCommand, LifecycleReceipt,
    TemplateMigrationPort,
)
from template_runtime.trust import (
    TrustedCoreReceiptVerifier,
    build_core_receipt_verifier,
)
from templates.quant_research.api import register_api_routes
from templates.quant_research.cli import execute_cli, register_cli_commands
from templates.quant_research.composition import (
    build_quant_production_migration_adapter,
    build_quant_production_service,
    register_quant_production_api_routes,
)
from templates.quant_research.evidence import build_claims_and_report
from templates.quant_research.memory import QuantMemoryPolicy
from templates.quant_research.models import QuantContractError, canonical_sha256
from templates.quant_research.providers import SnapshotBuilder
from templates.quant_research.repository import QuantRepository, QuantTemplateMigrationAdapter
from templates.quant_research.service import QuantResearchService
from templates.quant_research.trust import require_core_receipt

from tests.templates.quant_research.support import (
    CORE_SIGNER, FakeCoreOutbox, FakeEvidence, FakeGovernance, FakeMemoryCore,
    make_memory, make_provider, make_repository, make_request, make_runtime,
    make_service_for_tests,
)


class PlatformIntegrationTests(unittest.TestCase):
    def test_production_composition_retains_no_c0_verifier(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(CORE_SIGNER.store)},
            clear=False,
        ):
            service = build_quant_production_service(
                connection=sqlite3.connect(":memory:"),
                core_outbox=FakeCoreOutbox(), evidence=FakeEvidence(),
                governance=FakeGovernance(), memory_core=FakeMemoryCore(),
                runtime=make_runtime(),
            )
        self.assertFalse(hasattr(service.repository, "core_receipt_verifier"))
        self.assertFalse(hasattr(service.memory, "core_receipt_verifier"))
        self.assertFalse(hasattr(service, "core_receipt_verifier"))
        self.assertFalse(hasattr(service, "_for_tests"))
        self.assertFalse(any(
            isinstance(value, TrustedCoreReceiptVerifier)
            for value in vars(service).values()
        ))

    def test_production_constructors_do_not_accept_caller_verifiers(self) -> None:
        with self.assertRaises(TypeError):
            TrustedCoreReceiptVerifier(Path("/tmp/caller-owned-quant-trust.json"))
        caller = CORE_SIGNER.verifier
        repository = QuantRepository(sqlite3.connect(":memory:"))
        with self.assertRaisesRegex(TypeError, "core_receipt_verifier"):
            QuantResearchService(
                repository=repository, evidence=FakeEvidence(), runtime=make_runtime(),
                governance=FakeGovernance(), memory=QuantMemoryPolicy(FakeMemoryCore()),
                core_receipt_verifier=caller,
            )
        request = make_request()
        with self.assertRaisesRegex(TypeError, "core_receipt_verifier"):
            SnapshotBuilder().build(
                provider=make_provider(), request=request.data_request,
                source=request.source, universe=request.universe,
                artifact_id="art_no_caller_verifier", core_receipt_verifier=caller,
            )
        for production_entrypoint in (
            QuantResearchService,
            SnapshotBuilder.build,
            QuantRepository,
            QuantMemoryPolicy,
            QuantTemplateMigrationAdapter,
            register_api_routes,
            build_claims_and_report,
            require_core_receipt,
            build_quant_production_service,
            build_quant_production_migration_adapter,
            register_quant_production_api_routes,
        ):
            parameters = inspect.signature(production_entrypoint).parameters
            self.assertNotIn("core_receipt_verifier", parameters)
            self.assertNotIn("operator_authority", parameters)

    def test_exact_c0_instance_monkeypatch_is_rejected(self) -> None:
        caller = CORE_SIGNER.verifier
        for attribute, value in (
            ("_path", Path("/tmp/caller-owned-quant-trust.json")),
            ("_store", {"keys": {}}),
            ("verify", lambda *_args, **_kwargs: {"verified": True}),
        ):
            with self.subTest(attribute=attribute), self.assertRaises(
                (AttributeError, TypeError)
            ):
                object.__setattr__(caller, attribute, value)
        self.assertIsInstance(caller, TrustedCoreReceiptVerifier)

    def test_exact_c0_arbitrary_path_and_root_monkeypatch_fail_closed(self) -> None:
        with self.assertRaises(TypeError):
            TrustedCoreReceiptVerifier(Path("/tmp/caller-owned-quant-trust.json"))
        fresh = build_core_receipt_verifier(required=True)
        self.assertIsInstance(fresh, TrustedCoreReceiptVerifier)
        self.assertIsNot(fresh, CORE_SIGNER.verifier)

    def test_governance_callback_cannot_mutate_private_authority_path(self) -> None:
        class MutatingGovernance(FakeGovernance):
            def reserve_budget(self, **values):
                verifier = build_core_receipt_verifier(required=True)
                object.__setattr__(
                    verifier, "_path", Path("/tmp/callback-owned-store.json")
                )
                return super().reserve_budget(**values)

        governance = MutatingGovernance()
        service = make_service_for_tests(
            repository=make_repository(), evidence=FakeEvidence(),
            governance=governance,
        )
        with self.assertRaises((AttributeError, TypeError)):
            service.run(request=make_request(), provider=make_provider())

    def test_governance_callback_cannot_monkeypatch_c0_verify_class(self) -> None:
        original = TrustedCoreReceiptVerifier.verify

        class MutatingGovernance(FakeGovernance):
            def reserve_budget(self, **values):
                TrustedCoreReceiptVerifier.verify = lambda *_args, **_kwargs: {
                    "verified": True,
                    "purpose": "quant.core.budget.reserve",
                    "revocation_checked": True,
                    "trust_store_hash": "a" * 64,
                    "verification_receipt_hash": "b" * 64,
                }
                return super().reserve_budget(**values)

        service = make_service_for_tests(
            repository=make_repository(), evidence=FakeEvidence(),
            governance=MutatingGovernance(),
        )
        try:
            with self.assertRaisesRegex(QuantContractError, "signature"):
                service.run(request=make_request(), provider=make_provider())
        finally:
            TrustedCoreReceiptVerifier.verify = original

    def test_governance_callback_cannot_replace_operator_store_body(self) -> None:
        original = CORE_SIGNER.store.read_bytes()

        class MutatingGovernance(FakeGovernance):
            def reserve_budget(self, **values):
                result = super().reserve_budget(**values)
                CORE_SIGNER.store.write_text('{"keys":{}}', encoding="utf-8")
                return result

        service = make_service_for_tests(
            repository=make_repository(), evidence=FakeEvidence(),
            governance=MutatingGovernance(),
        )
        try:
            with self.assertRaisesRegex(QuantContractError, "signature"):
                service.run(request=make_request(), provider=make_provider())
        finally:
            CORE_SIGNER.store.write_bytes(original)

    def test_exact_c0_ed25519_receipt_accepts_real_signature_and_rejects_forgery(self) -> None:
        purpose = "quant.core.permission.read"
        bindings = {
            "workspace_id": "workspace-a", "project_id": "project-a",
            "permission": "quant_research.permission.read", "decision": "allow",
        }
        valid = CORE_SIGNER.envelope(purpose, bindings)
        verified = require_core_receipt(
            valid, purpose=purpose, bindings=bindings,
        )
        self.assertEqual(verified["decision"], "allow")
        self.assertRegex(verified["trust_store_hash"], r"^[0-9a-f]{64}$")

        with self.assertRaisesRegex(QuantContractError, "receipt envelope"):
            require_core_receipt(
                {"verified": True, **bindings},
                purpose=purpose, bindings=bindings,
            )

        forged = {**valid, "proof": {**valid["proof"], "value": "Zm9yZ2Vk"}}
        forged["receipt_hash"] = canonical_sha256({
            "payload": forged["payload"], "proof": forged["proof"],
        })
        with self.assertRaisesRegex(QuantContractError, "signature"):
            require_core_receipt(
                forged, purpose=purpose,
                bindings=bindings,
            )

        tampered = {**valid, "payload": {**valid["payload"], "decision": "deny"}}
        tampered["receipt_hash"] = canonical_sha256({
            "payload": tampered["payload"], "proof": tampered["proof"],
        })
        with self.assertRaisesRegex(QuantContractError, "signature"):
            require_core_receipt(
                tampered, purpose=purpose,
                bindings={**bindings, "decision": "deny"},
            )

        with self.assertRaisesRegex(QuantContractError, "signature|purpose"):
            require_core_receipt(
                valid,
                purpose="quant.core.permission.mutation", bindings=bindings,
            )

        with self.assertRaisesRegex(QuantContractError, "binding mismatch"):
            require_core_receipt(
                valid, purpose=purpose,
                bindings={**bindings, "decision": "deny"},
            )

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
        with self.assertRaisesRegex(QuantContractError, "receipt envelope"):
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
        with self.assertRaisesRegex(QuantContractError, "receipt envelope"):
            business_rejected.put_immutable(request.universe)
        self.assertEqual(business_rejected.connection.execute(
            "SELECT COUNT(*) FROM quant_research_records"
        ).fetchone()[0], 0)

    def test_complete_frozen_migration_port_uses_core_receipt_issuer(self) -> None:
        issued = []

        def issue(*, transaction_id, readback_hash, command):
            issued.append(transaction_id)
            receipt_hash = canonical_sha256((transaction_id, readback_hash, command.action_hash))
            receipt = LifecycleReceipt(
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
            return CORE_SIGNER.envelope(
                "quant.core.lifecycle.receipt", asdict(receipt)
            )

        def authorize_migration(**values):
            return CORE_SIGNER.envelope("quant.core.migration.authorize", {
                "prepared_action_status": "approved",
                "approval_status": "approved", "consume_once": values["consume"],
                **values,
            })

        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / "quant-domain.sqlite3"
            repository = QuantRepository(
                sqlite3.connect(database)
            )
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

            restarted_repository = QuantRepository(
                sqlite3.connect(database)
            )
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

            restored_repository = QuantRepository(
                sqlite3.connect(database)
            )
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
            with self.assertRaisesRegex(QuantContractError, "receipt envelope"):
                denied.apply_once(replace(command, idempotency_key="denied"), [denied.MIGRATION_ID])

    def test_restore_journal_recovers_ledger_after_post_overwrite_crash(self) -> None:
        def authorize_migration(**values):
            return CORE_SIGNER.envelope("quant.core.migration.authorize", {
                "prepared_action_status": "approved",
                "approval_status": "approved", "consume_once": values["consume"],
                **values,
            })

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            database = root / "quant-domain.sqlite3"
            repository = QuantRepository(
                sqlite3.connect(database)
            )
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

            restarted_repository = QuantRepository(
                sqlite3.connect(database)
            )
            restarted = QuantTemplateMigrationAdapter(
                restarted_repository, backup_dir=root, receipt_issuer=lambda **_: None,
                authorize_command=lambda **values: CORE_SIGNER.envelope(
                    "quant.core.migration.authorize", {
                    "prepared_action_status": "approved",
                    "approval_status": "approved", "consume_once": False,
                    **values,
                }),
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
            return CORE_SIGNER.envelope("quant.core.prepared_action.create", {
                "prepared_action_id": "pa:quant", "approval_id": "approval:quant",
                "status": "prepared", "approval_status": "pending",
                "permission_decision": "allow", "readback_ok": True, **values,
            })

        def authorize(**values):
            if values["permission"] == "quant_research.permission.read":
                return CORE_SIGNER.envelope("quant.core.permission.read", {
                    "workspace_id": values["workspace_id"],
                    "project_id": values["project_id"],
                    "permission": values["permission"], "decision": "allow",
                })
            return CORE_SIGNER.envelope("quant.core.permission.mutation", {
                "decision": "allow", "readback_ok": True, **values,
            })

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
        with self.assertRaisesRegex(QuantContractError, "receipt envelope"):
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

    def test_shared_server_repository_does_not_close_borrowed_connection(self) -> None:
        connection = sqlite3.connect(":memory:")
        repository = QuantRepository(connection, owns_connection=False)
        repository.migrate()
        repository.close()
        self.assertEqual(connection.execute("SELECT 1").fetchone()[0], 1)
        del repository
        self.assertEqual(connection.execute("SELECT 1").fetchone()[0], 1)
        connection.close()

    def test_malicious_governance_and_evidence_readback_cannot_promote_success(self) -> None:
        class WrongContext(FakeGovernance):
            def verify_execution_context(self, **values):
                result = super().verify_execution_context(**values)
                return {**result, "approval_status": "pending"}

        with self.assertRaisesRegex(QuantContractError, "receipt envelope"):
            make_service_for_tests(
                repository=make_repository(), evidence=FakeEvidence(), runtime=make_runtime(),
                governance=WrongContext(),
                memory=make_memory(),
            ).run(request=make_request(workflow_id="qwf_wrong_context"), provider=make_provider())

        class MissingArtifact(FakeEvidence):
            def read_artifact(self, **values):
                return {"verified": False, **values}

        with self.assertRaisesRegex(QuantContractError, "receipt envelope"):
            make_service_for_tests(
                repository=make_repository(), evidence=MissingArtifact(), runtime=make_runtime(),
                governance=FakeGovernance(),
                memory=make_memory(),
            ).run(request=make_request(workflow_id="qwf_missing_artifact"), provider=make_provider())

        class WrongRoleOutput(FakeGovernance):
            def verify_runtime_receipt(self, **values):
                result = super().verify_runtime_receipt(**values)
                payload = dict(result["payload"])
                if payload["role"] == "risk_officer":
                    output = {**payload["structured_output"], "enforcement": "advisory"}
                    payload["structured_output"] = output
                    payload["output_hash"] = canonical_sha256(output)
                payload.pop("authority")
                payload.pop("audit_id")
                return self.signer.envelope("quant.core.runtime.receipt", payload)

        with self.assertRaisesRegex(QuantContractError, "risk_officer structured output"):
            make_service_for_tests(
                repository=make_repository(), evidence=FakeEvidence(), runtime=make_runtime(),
                governance=WrongRoleOutput(), memory=make_memory(),
            ).run(request=make_request(workflow_id="qwf_wrong_role_output"), provider=make_provider())

        class RejectingRiskOfficer(FakeGovernance):
            def verify_runtime_receipt(self, **values):
                result = super().verify_runtime_receipt(**values)
                payload = dict(result["payload"])
                if payload["role"] == "risk_officer":
                    output = {**payload["structured_output"], "decision": "reject",
                              "violations": ["operator_halt"]}
                    payload["structured_output"] = output
                    payload["output_hash"] = canonical_sha256(output)
                payload.pop("authority")
                payload.pop("audit_id")
                return self.signer.envelope("quant.core.runtime.receipt", payload)

        with self.assertRaisesRegex(QuantContractError, "Risk Officer rejected"):
            make_service_for_tests(
                repository=make_repository(), evidence=FakeEvidence(), runtime=make_runtime(),
                governance=RejectingRiskOfficer(), memory=make_memory(),
            ).run(request=make_request(workflow_id="qwf_risk_rejected"), provider=make_provider())

    def test_memory_is_candidate_only_with_stale_or_superseded_lifecycle(self) -> None:
        policy = QuantMemoryPolicy(
            FakeMemoryCore(),
        )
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

        class StructuralMemory(FakeMemoryCore):
            def propose_candidate(self, **values):
                return {"verified": True, "candidate_id": "memory-candidate:forged"}

        with self.assertRaisesRegex(QuantContractError, "creation receipt"):
            QuantMemoryPolicy(
                StructuralMemory(),
            ).propose(
                workspace_id="workspace-a", project_id="project-a", run_id="run-a",
                statement="Forged structural memory.", source_refs=("artifact:a",),
                snapshot_hash="a" * 64, protocol_hash="b" * 64,
                idempotency_key="memory:forged",
            )


if __name__ == "__main__":
    unittest.main()
