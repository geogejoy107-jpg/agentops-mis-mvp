from __future__ import annotations

import sqlite3
import hashlib
import json
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
import unittest

from templates.quant_research.models import QuantContractError
from templates.quant_research.evidence import build_claims_and_report, validate_report_consistency
from templates.quant_research.portfolio import assess_portfolio_risk, construct_portfolio, rank_candidates
from templates.quant_research.models import SignalDefinition, canonical_sha256
from templates.quant_research.providers import SnapshotBuilder
from templates.quant_research.repository import QuantRepository
from templates.quant_research.service import QuantResearchService, WorkflowInterrupted

from tests.templates.quant_research.support import (
    FakeEvidence, FakeGovernance, make_provider, make_repository, make_request,
    make_runtime, make_memory, CORE_SIGNER,
)


def make_service(repository, evidence):
    return QuantResearchService(
        repository=repository,
        evidence=evidence,
        runtime=make_runtime(),
        governance=FakeGovernance(),
        memory=make_memory(),
        core_receipt_verifier=CORE_SIGNER.verifier,
    )


def rewrite_checkpoint_state(repository, request, updates):
    row = repository.connection.execute(
        """SELECT state_json FROM quant_research_workflow_checkpoints
           WHERE workflow_id=? AND workspace_id=? AND project_id=?""",
        (request.workflow_id, request.core.workspace_id, request.core.project_id),
    ).fetchone()
    state = json.loads(row["state_json"])
    state.update(updates)
    state_json = json.dumps(
        state, ensure_ascii=False, allow_nan=False, sort_keys=True,
        separators=(",", ":"),
    )
    repository.connection.execute(
        """UPDATE quant_research_workflow_checkpoints
           SET state_json=?,state_hash=?
           WHERE workflow_id=? AND workspace_id=? AND project_id=?""",
        (
            state_json, canonical_sha256(state), request.workflow_id,
            request.core.workspace_id, request.core.project_id,
        ),
    )
    repository.connection.commit()


class ServiceTests(unittest.TestCase):
    def test_full_reference_flow_is_evidence_complete_but_not_real_gate(self) -> None:
        evidence = FakeEvidence()
        repository = make_repository()
        result = make_service(repository, evidence).run(
            request=make_request(), provider=make_provider()
        )
        self.assertEqual(result.receipt.source_mode, "reference_fixture")
        self.assertFalse(result.receipt.official_data_integration_pass)
        self.assertFalse(result.receipt.real_backtest_pass)
        self.assertTrue(result.receipt.runtime_integration_pass)
        self.assertIsNone(result.receipt.provider_integration_receipt_id)
        self.assertEqual(len(result.receipt.runtime_receipt_ids), 9)
        self.assertFalse(result.receipt.live_trading)
        self.assertEqual(len(result.receipt.artifact_ids), 4)
        self.assertGreaterEqual(len(result.receipt.evaluation_ids), 4)
        self.assertEqual(len(result.receipt.audit_ids), 1)
        self.assertTrue(result.backtest.trades)
        self.assertEqual(result.portfolio.risk_evaluation_id, result.receipt.risk_evaluation_id)
        self.assertEqual(result.portfolio.proposal_hash, result.receipt.proposal_hash)
        self.assertEqual(result.backtest.proposal_hash, result.receipt.proposal_hash)
        self.assertEqual(result.backtest.risk_decision_id, result.receipt.risk_decision_id)
        self.assertEqual(result.backtest.risk_decision_hash, result.receipt.risk_decision_hash)
        backtest_artifact = next(
            values for values in evidence.ids.values()
            if values.get("kind") == "quant_backtest"
        )
        self.assertEqual(
            backtest_artifact["content"]["risk_decision_hash"],
            result.receipt.risk_decision_hash,
        )
        backtest_evaluation = next(
            values for values in evidence.ids.values()
            if values.get("evaluator") == "quant_research.backtest_reviewer/v1"
        )
        self.assertEqual(
            backtest_evaluation["metadata"]["risk_decision_hash"],
            result.receipt.risk_decision_hash,
        )
        checkpoint = repository.load_checkpoint(
            "qwf_reference", "local-demo", "proj_quant"
        )
        self.assertEqual(checkpoint["state"]["proposal_hash"], result.receipt.proposal_hash)
        self.assertEqual(
            checkpoint["state"]["risk_decision_hash"], result.receipt.risk_decision_hash
        )
        proposal_artifact = evidence.ids[checkpoint["state"]["proposal_artifact_id"]]
        self.assertEqual(proposal_artifact["content_hash"], result.receipt.proposal_hash)
        risk_evaluation = evidence.ids[result.receipt.risk_evaluation_id]
        self.assertIn(checkpoint["state"]["proposal_artifact_id"], risk_evaluation["artifact_ids"])
        self.assertEqual(risk_evaluation["metadata"]["proposal_hash"], result.receipt.proposal_hash)
        report = repository.get(
            "QuantReport", result.receipt.report_id, "local-demo", "proj_quant"
        )
        self.assertEqual(report["proposal_hash"], result.receipt.proposal_hash)
        self.assertEqual(report["risk_decision_hash"], result.receipt.risk_decision_hash)
        completion_audit = evidence.ids[result.receipt.audit_ids[0]]
        self.assertEqual(
            completion_audit["metadata"]["risk_decision_hash"],
            result.receipt.risk_decision_hash,
        )
        self.assertEqual(repository.load_checkpoint(
            "qwf_reference", "local-demo", "proj_quant"
        )["phase"], "receipt_persisted")

    def test_proposal_hash_covers_all_execution_semantics(self) -> None:
        result = make_service(make_repository(), FakeEvidence()).run(
            request=make_request(workflow_id="qwf_proposal_hash_coverage"),
            provider=make_provider(),
        )
        proposal = result.portfolio
        first, second = proposal.positions
        mutations = (
            replace(
                proposal, workspace_id="other-workspace",
                positions=tuple(replace(item, workspace_id="other-workspace") for item in proposal.positions),
            ),
            replace(
                proposal, project_id="other-project",
                positions=tuple(replace(item, project_id="other-project") for item in proposal.positions),
            ),
            replace(proposal, run_id="other-run"),
            replace(proposal, snapshot_id="other-snapshot"),
            replace(proposal, snapshot_hash="f" * 64),
            replace(proposal, cutoff="2026-01-17T23:59:59Z"),
            replace(
                proposal,
                positions=(replace(first, target_weight=0.4),
                           replace(second, target_weight=0.6)),
            ),
            replace(proposal, cash_weight=0.1,
                    positions=(replace(first, target_weight=0.45),
                               replace(second, target_weight=0.45)),
                    decision_weights={
                        date: {symbol: 0.45 for symbol in weights}
                        for date, weights in proposal.decision_weights.items()
                    }),
            replace(proposal, expected_turnover=proposal.expected_turnover + 0.1),
            replace(proposal, risk_budget=proposal.risk_budget + 0.01),
            replace(proposal, policy_hash="e" * 64),
            replace(
                proposal,
                decision_weights={
                    date: {symbol: weight for symbol, weight in zip(
                        sorted(weights), (0.4, 0.6), strict=True
                    )}
                    for date, weights in proposal.decision_weights.items()
                },
            ),
        )
        self.assertTrue(all(item.proposal_hash != proposal.proposal_hash for item in mutations))

    def test_restart_resumes_from_hashed_checkpoint(self) -> None:
        evidence = FakeEvidence()
        repository = make_repository()
        governance = FakeGovernance()
        service = QuantResearchService(
            repository=repository, evidence=evidence, runtime=make_runtime(),
            governance=governance,
            memory=make_memory(),
        )
        request = make_request(workflow_id="qwf_restart")
        with self.assertRaises(WorkflowInterrupted):
            service.run(
                request=request, provider=make_provider(),
                interrupt_after_phase="backtest_persisted",
            )
        before = repository.row_counts()
        result = service.run(request=request, provider=make_provider())
        after = repository.row_counts()
        self.assertEqual(result.receipt.source_mode, "reference_fixture")
        self.assertGreater(after["quant_research_records"], before["quant_research_records"])
        repeated = service.run(request=request, provider=make_provider())
        self.assertEqual(repeated.receipt.receipt_hash, result.receipt.receipt_hash)
        self.assertEqual(repeated.receipt, result.receipt)
        self.assertEqual(repository.row_counts(), after)
        self.assertTrue(governance.execution_calls[0]["consume"])
        self.assertTrue(all(
            not call["consume"] for call in governance.execution_calls[1:]
        ))

    def test_checkpoint_cannot_resume_under_another_core_run(self) -> None:
        evidence = FakeEvidence()
        repository = make_repository()
        service = make_service(repository, evidence)
        request = make_request(workflow_id="qwf_core_scope")
        with self.assertRaises(WorkflowInterrupted):
            service.run(
                request=request, provider=make_provider(),
                interrupt_after_phase="initialized",
            )
        other = replace(
            request,
            core=replace(
                request.core,
                run_id="run_quant_other",
                prepared_action_id="prepared_action:quant_other",
                approval_id="approval:quant_other",
            ),
            runtime_request=replace(request.runtime_request, run_id="run_quant_other"),
        )
        with self.assertRaisesRegex(QuantContractError, "another Core context"):
            service.run(request=other, provider=make_provider())

    def test_checkpoint_tamper_fails(self) -> None:
        repository = make_repository()
        repository.migrate()
        repository.save_checkpoint(
            workflow_id="qwf_tamper", workspace_id="local-demo", project_id="proj_quant",
            run_id="run_quant_reference", phase="initialized", state={"ok": True},
            expected_version=0,
        )
        with repository.connection:
            repository.connection.execute(
                "UPDATE quant_research_workflow_checkpoints SET state_json='{}' WHERE workflow_id='qwf_tamper'"
            )
        with self.assertRaisesRegex(QuantContractError, "hash mismatch"):
            repository.load_checkpoint("qwf_tamper", "local-demo", "proj_quant")

    def test_checkpoint_namespace_isolated_by_project(self) -> None:
        repository = make_repository()
        repository.migrate()
        for project, run in (("project-a", "run-a"), ("project-b", "run-b")):
            repository.save_checkpoint(
                workflow_id="same-workflow", workspace_id="workspace-a",
                project_id=project, run_id=run, phase="initialized",
                state={"project": project}, expected_version=0,
            )
        self.assertEqual(repository.load_checkpoint(
            "same-workflow", "workspace-a", "project-a"
        )["run_id"], "run-a")
        self.assertEqual(repository.load_checkpoint(
            "same-workflow", "workspace-a", "project-b"
        )["run_id"], "run-b")

    def test_repository_workspace_isolation_and_immutable_ids(self) -> None:
        repository = make_repository()
        repository.migrate()
        request = make_request()
        repository.put_immutable(request.universe)
        self.assertIsNotNone(repository.get(
            "MarketUniverse", request.universe.universe_id, "local-demo", "proj_quant"
        ))
        self.assertIsNone(repository.get(
            "MarketUniverse", request.universe.universe_id, "other-workspace", "other-project"
        ))
        changed = request.universe.__class__(
            universe_id=request.universe.universe_id,
            workspace_id=request.universe.workspace_id,
            project_id=request.universe.project_id,
            name="Changed", symbols=request.universe.symbols,
            effective_at=request.universe.effective_at,
        )
        with self.assertRaisesRegex(QuantContractError, "immutable"):
            repository.put_immutable(changed)
        other_workspace = request.universe.__class__(
            universe_id=request.universe.universe_id,
            workspace_id="other-workspace",
            project_id="other-project",
            name="Same local id, isolated workspace",
            symbols=request.universe.symbols,
            effective_at=request.universe.effective_at,
        )
        repository.put_immutable(other_workspace)
        self.assertEqual(
            repository.get(
                "MarketUniverse", request.universe.universe_id,
                "other-workspace", "other-project",
            )["name"],
            "Same local id, isolated workspace",
        )
        other_project = replace(
            request.universe, project_id="proj_quant_other",
            name="Same id isolated in another project",
        )
        repository.put_immutable(other_project)
        self.assertEqual(
            repository.get(
                "MarketUniverse", request.universe.universe_id,
                "local-demo", "proj_quant_other",
            )["name"],
            "Same id isolated in another project",
        )
        self.assertEqual(len(repository.list(
            "MarketUniverse", "local-demo", "proj_quant"
        )), 1)

    def test_budget_reservation_fails_before_schema_or_side_effects(self) -> None:
        class DeniedBudget(FakeGovernance):
            def reserve_budget(self, **values):
                return {"verified": False, **values}

        repository = make_repository()
        with self.assertRaisesRegex(QuantContractError, "receipt envelope"):
            QuantResearchService(
                repository=repository, evidence=FakeEvidence(), runtime=make_runtime(),
                governance=DeniedBudget(), memory=make_memory(),
            ).run(request=make_request(workflow_id="qwf_budget_denied"), provider=make_provider())
        self.assertEqual(repository.current_schema_version(), 0)

    def test_restart_revalidates_complete_runtime_binding(self) -> None:
        repository = make_repository()
        evidence = FakeEvidence()
        request = make_request(workflow_id="qwf_runtime_rebind")
        first = QuantResearchService(
            repository=repository, evidence=evidence, runtime=make_runtime(),
            governance=FakeGovernance(), memory=make_memory(),
        )
        with self.assertRaises(WorkflowInterrupted):
            first.run(
                request=request, provider=make_provider(),
                interrupt_after_phase="snapshot_persisted",
            )

        class WrongRuntimeModel(FakeGovernance):
            def verify_runtime_reference(self, **values):
                return {"verified": True, **values, "model": "substituted-model"}

        with self.assertRaisesRegex(QuantContractError, "receipt envelope"):
            QuantResearchService(
                repository=repository, evidence=evidence, runtime=make_runtime(),
                governance=WrongRuntimeModel(), memory=make_memory(),
            ).run(request=request, provider=make_provider())

    def test_persisted_snapshot_tamper_fails_storage_and_content_hashes(self) -> None:
        repository = make_repository()
        evidence = FakeEvidence()
        request = make_request(workflow_id="qwf_snapshot_body_tamper")
        service = QuantResearchService(
            repository=repository, evidence=evidence, runtime=make_runtime(),
            governance=FakeGovernance(), memory=make_memory(),
        )
        with self.assertRaises(WorkflowInterrupted):
            service.run(
                request=request, provider=make_provider(),
                interrupt_after_phase="snapshot_persisted",
            )
        row = repository.connection.execute(
            """SELECT record_id,payload_json,payload_hash
               FROM quant_research_records WHERE domain_type='MarketDataSnapshot'"""
        ).fetchone()
        payload = json.loads(row["payload_json"])
        payload["bars"][0]["close"] *= 7
        payload["bars"][0]["adjusted_close"] *= 7
        tampered_json = json.dumps(
            payload, ensure_ascii=False, allow_nan=False, sort_keys=True,
            separators=(",", ":"),
        )
        repository.connection.execute(
            """UPDATE quant_research_records SET payload_json=?
               WHERE domain_type='MarketDataSnapshot'""",
            (tampered_json,),
        )
        repository.connection.commit()
        with self.assertRaisesRegex(QuantContractError, "payload hash mismatch"):
            repository.get(
                "MarketDataSnapshot", row["record_id"],
                request.core.workspace_id, request.core.project_id,
            )

        repository.connection.execute(
            """UPDATE quant_research_records SET payload_hash=?
               WHERE domain_type='MarketDataSnapshot'""",
            (canonical_sha256(payload),),
        )
        repository.connection.commit()
        with self.assertRaisesRegex(QuantContractError, "snapshot content hash"):
            service.run(request=request, provider=make_provider())

    def test_restart_rejects_rehashed_proposal_body_rewrite_and_same_id_fork(self) -> None:
        repository = make_repository()
        evidence = FakeEvidence()
        request = make_request(workflow_id="qwf_proposal_body_tamper")
        service = QuantResearchService(
            repository=repository, evidence=evidence, runtime=make_runtime(),
            governance=FakeGovernance(), memory=make_memory(),
        )
        with self.assertRaises(WorkflowInterrupted):
            service.run(
                request=request, provider=make_provider(),
                interrupt_after_phase="risk_passed",
            )
        checkpoint = repository.load_checkpoint(
            request.workflow_id, request.core.workspace_id, request.core.project_id
        )
        original_hash = checkpoint["state"]["proposal_hash"]
        row = repository.connection.execute(
            """SELECT record_id,payload_json FROM quant_research_records
               WHERE domain_type='PortfolioProposal'"""
        ).fetchone()
        payload = json.loads(row["payload_json"])
        decision_date = sorted(payload["decision_weights"])[0]
        symbols = sorted(payload["decision_weights"][decision_date])
        payload["decision_weights"][decision_date] = {
            symbols[0]: 0.4, symbols[1]: 0.6,
        }
        tampered_json = json.dumps(
            payload, ensure_ascii=False, allow_nan=False, sort_keys=True,
            separators=(",", ":"),
        )
        repository.connection.execute(
            """UPDATE quant_research_records SET payload_json=?,payload_hash=?
               WHERE domain_type='PortfolioProposal'""",
            (tampered_json, canonical_sha256(payload)),
        )
        repository.connection.commit()
        self.assertEqual(payload["proposal_id"], checkpoint["state"]["proposal_id"])
        self.assertNotEqual(
            canonical_sha256({
                key: value for key, value in payload.items()
                if key not in {"schema_version", "domain_type", "risk_evaluation_id"}
            }),
            original_hash,
        )
        with self.assertRaisesRegex(
            QuantContractError,
            "durable risk approval|durable Risk Officer|governed recomputation",
        ):
            service.run(request=request, provider=make_provider())

    def test_restart_rejects_rehashed_risk_decision_rebinding(self) -> None:
        repository = make_repository()
        evidence = FakeEvidence()
        request = make_request(workflow_id="qwf_risk_decision_tamper")
        service = QuantResearchService(
            repository=repository, evidence=evidence, runtime=make_runtime(),
            governance=FakeGovernance(), memory=make_memory(),
        )
        with self.assertRaises(WorkflowInterrupted):
            service.run(
                request=request, provider=make_provider(),
                interrupt_after_phase="risk_passed",
            )
        row = repository.connection.execute(
            """SELECT payload_json FROM quant_research_records
               WHERE domain_type='RiskDecision'"""
        ).fetchone()
        payload = json.loads(row["payload_json"])
        payload["proposal_hash"] = "f" * 64
        repository.connection.execute(
            """UPDATE quant_research_records SET payload_json=?,payload_hash=?
               WHERE domain_type='RiskDecision'""",
            (
                json.dumps(payload, ensure_ascii=False, allow_nan=False,
                           sort_keys=True, separators=(",", ":")),
                canonical_sha256(payload),
            ),
        )
        repository.connection.commit()
        with self.assertRaisesRegex(QuantContractError, "durable risk approval|durable Risk Officer"):
            service.run(request=request, provider=make_provider())

    def test_restart_rejects_replacement_core_authority_tuple(self) -> None:
        repository = make_repository()
        evidence = FakeEvidence()
        governance = FakeGovernance()
        request = make_request(workflow_id="qwf_authority_replacement")
        service = QuantResearchService(
            repository=repository, evidence=evidence, runtime=make_runtime(),
            governance=governance, memory=make_memory(),
        )
        with self.assertRaises(WorkflowInterrupted):
            service.run(
                request=request, provider=make_provider(),
                interrupt_after_phase="risk_passed",
            )
        replacement = replace(
            request,
            core=replace(
                request.core,
                prepared_action_id="prepared_action:replacement",
                approval_id="approval:replacement",
            ),
        )
        with self.assertRaisesRegex(QuantContractError, "Core authority binding"):
            service.run(request=replacement, provider=make_provider())
        self.assertEqual(len(governance.execution_calls), 1)
        binding = repository.load_checkpoint(
            request.workflow_id, request.core.workspace_id, request.core.project_id
        )["state"]["core_authority_binding"]
        self.assertEqual(binding["approval_id"], request.core.approval_id)
        self.assertEqual(binding["prepared_action_id"], request.core.prepared_action_id)

    def test_restart_rejects_rehashed_evaluation_rebinding(self) -> None:
        repository = make_repository()
        evidence = FakeEvidence()
        request = make_request(workflow_id="qwf_evaluation_rebinding")
        service = make_service(repository, evidence)
        with self.assertRaises(WorkflowInterrupted):
            service.run(
                request=request, provider=make_provider(),
                interrupt_after_phase="risk_passed",
            )
        checkpoint = repository.load_checkpoint(
            request.workflow_id, request.core.workspace_id, request.core.project_id
        )
        old_evaluation_id = checkpoint["state"]["risk_evaluation_id"]
        values = dict(evidence.ids[old_evaluation_id])
        values["idempotency_key"] = "qwf_evaluation_rebinding:substitute"
        new_evaluation_id = evidence.create_evaluation(**values)

        proposal_row = repository.connection.execute(
            "SELECT payload_json FROM quant_research_records WHERE domain_type='PortfolioProposal'"
        ).fetchone()
        proposal = json.loads(proposal_row["payload_json"])
        proposal["risk_evaluation_id"] = new_evaluation_id
        decision_row = repository.connection.execute(
            "SELECT payload_json FROM quant_research_records WHERE domain_type='RiskDecision'"
        ).fetchone()
        decision = json.loads(decision_row["payload_json"])
        decision["evaluation_id"] = new_evaluation_id
        decision_body = {
            "schema_version": "quant-risk-decision/v1",
            **{
                key: decision[key] for key in (
                    "workspace_id", "project_id", "run_id", "proposal_id",
                    "proposal_hash", "passed", "violations", "stress_losses",
                    "evaluation_id", "risk_officer_agent_id", "runtime_receipt_id",
                    "runtime_output_hash", "policy_hash",
                )
            },
        }
        rebound_hash = canonical_sha256(decision_body)
        decision["decision_id"] = f"qrd_{rebound_hash[:24]}"
        repository.connection.execute(
            """UPDATE quant_research_records SET payload_json=?,payload_hash=?
               WHERE domain_type='PortfolioProposal'""",
            (
                json.dumps(proposal, ensure_ascii=False, allow_nan=False,
                           sort_keys=True, separators=(",", ":")),
                canonical_sha256(proposal),
            ),
        )
        repository.connection.execute(
            """UPDATE quant_research_records
               SET record_id=?,payload_json=?,payload_hash=?
               WHERE domain_type='RiskDecision'""",
            (
                decision["decision_id"],
                json.dumps(decision, ensure_ascii=False, allow_nan=False,
                           sort_keys=True, separators=(",", ":")),
                canonical_sha256(decision),
            ),
        )
        repository.connection.commit()
        rewrite_checkpoint_state(
            repository, request,
            {"risk_evaluation_id": new_evaluation_id,
             "risk_decision_hash": rebound_hash,
             "risk_decision_id": decision["decision_id"]},
        )
        with self.assertRaisesRegex(
            QuantContractError, "risk checkpoint binding is incomplete"
        ):
            service.run(request=request, provider=make_provider())

    def test_restart_rejects_arbitrary_risk_decision_id_fork(self) -> None:
        repository = make_repository()
        evidence = FakeEvidence()
        request = make_request(workflow_id="qwf_risk_identity_fork")
        service = make_service(repository, evidence)
        with self.assertRaises(WorkflowInterrupted):
            service.run(
                request=request, provider=make_provider(),
                interrupt_after_phase="risk_passed",
            )
        row = repository.connection.execute(
            """SELECT workspace_id,project_id,run_id,payload_json,created_at
               FROM quant_research_records WHERE domain_type='RiskDecision'"""
        ).fetchone()
        payload = json.loads(row["payload_json"])
        payload["decision_id"] = "qrd_arbitrary_identity_fork"
        payload_json = json.dumps(
            payload, ensure_ascii=False, allow_nan=False, sort_keys=True,
            separators=(",", ":"),
        )
        repository.connection.execute(
            """INSERT INTO quant_research_records
               (domain_type,record_id,workspace_id,project_id,run_id,payload_json,payload_hash,created_at)
               VALUES ('RiskDecision',?,?,?,?,?,?,?)""",
            (
                payload["decision_id"], row["workspace_id"], row["project_id"],
                row["run_id"], payload_json, canonical_sha256(payload), row["created_at"],
            ),
        )
        repository.connection.commit()
        rewrite_checkpoint_state(
            repository, request, {"risk_decision_id": payload["decision_id"]}
        )
        with self.assertRaisesRegex(
            QuantContractError, "decision hash or deterministic identity"
        ):
            service.run(request=request, provider=make_provider())

    def test_migration_backup_and_safe_rollback(self) -> None:
        repository = make_repository()
        preview = repository.migration_preview()
        self.assertFalse(preview["destructive"])
        receipt = repository.migrate()
        self.assertEqual(receipt.to_version, 1)
        with tempfile.TemporaryDirectory() as temp:
            backup = Path(temp) / "quant-backup.sqlite3"
            backup_receipt = repository.backup(backup)
            self.assertTrue(backup.exists())
            self.assertEqual(backup_receipt.operation, "backup")
            restored = make_repository()
            restore_receipt = restored.restore_verified_backup(
                backup, hashlib.sha256(backup.read_bytes()).hexdigest()
            )
            self.assertEqual(restore_receipt.operation, "restore_verified_backup")
            with self.assertRaisesRegex(QuantContractError, "sha256"):
                restored.restore_verified_backup(backup, "0" * 64)
        rollback = repository.rollback_empty_install()
        self.assertEqual(rollback.to_version, 0)

    def test_risk_budget_cannot_bypass_risk_officer_policy(self) -> None:
        request = make_request()
        snapshot, _ = SnapshotBuilder().build(
            provider=make_provider(), request=request.data_request,
            source=request.source, universe=request.universe, artifact_id="art_risk",
        )
        signal = SignalDefinition(
            signal_id="qsg_risk", workspace_id=request.core.workspace_id,
            project_id=request.core.project_id, name="momentum", formula="v1",
            lookback_sessions=3, direction="higher_is_better",
            protocol_hash=canonical_sha256({"signal": "risk-test"}),
        )
        candidates = rank_candidates(
            snapshot=snapshot, signal=signal, workspace_id=request.core.workspace_id,
            project_id=request.core.project_id, evidence_artifact_id="art_risk",
        )
        proposal = construct_portfolio(
            proposal_id="qpp_risk", workspace_id=request.core.workspace_id,
            project_id=request.core.project_id, run_id=request.core.run_id,
            candidates=candidates, snapshot=snapshot, top_n=2,
            cash_weight=0.0, risk_budget=0.9,
        )
        assessment = assess_portfolio_risk(proposal, request.risk_limit)
        self.assertFalse(assessment.passed)
        self.assertIn("max_risk_budget", assessment.violations)

    def test_concurrent_idempotent_domain_writes_converge(self) -> None:
        request = make_request()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "quant.sqlite3"
            from tests.templates.quant_research.support import FakeCoreOutbox
            first = QuantRepository(
                sqlite3.connect(path, check_same_thread=False), core_outbox=FakeCoreOutbox(),
                core_receipt_verifier=CORE_SIGNER.verifier,
            )
            second = QuantRepository(
                sqlite3.connect(path, check_same_thread=False), core_outbox=FakeCoreOutbox(),
                core_receipt_verifier=CORE_SIGNER.verifier,
            )
            first.migrate()
            errors: list[Exception] = []

            def writer(repository):
                try:
                    for _ in range(20):
                        repository.put_immutable(request.universe)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=writer, args=(repository,)) for repository in (first, second)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            self.assertEqual(len(first.list("MarketUniverse", "local-demo", "proj_quant")), 1)
            first.connection.close()
            second.connection.close()

    def test_unsupported_or_changed_claim_is_rejected(self) -> None:
        evidence = FakeEvidence()
        result = make_service(make_repository(), evidence).run(
            request=make_request(workflow_id="qwf_claim_tamper"), provider=make_provider()
        )
        claims, report, _ = build_claims_and_report(
            workspace_id="local-demo", project_id="proj_quant",
            run_id="run_quant_reference", backtest=result.backtest,
            snapshot_hash=result.snapshot.content_hash, evidence=evidence,
            core_receipt_verifier=CORE_SIGNER.verifier,
            proposal_hash=result.portfolio.proposal_hash,
            risk_decision_hash=result.receipt.risk_decision_hash,
            limitations=("research-only",), idempotency_prefix="claim-tamper",
        )
        poisoned = (replace(claims[0], metric_value=claims[0].metric_value + 1.0), *claims[1:])
        with self.assertRaisesRegex(QuantContractError, "does not match"):
            validate_report_consistency(report, poisoned, result.backtest)

    def test_fixture_cannot_be_relabelled_official_without_mis_verifier(self) -> None:
        request = make_request(workflow_id="qwf_false_official")
        source = replace(
            request.source, source_mode="official", refresh_policy="explicit_refresh",
            official_receipt_id="receipt_self_asserted",
        )
        request = replace(
            request, source=source,
            data_request=replace(request.data_request, refresh_nonce="refresh:false-official"),
        )
        fixture = make_provider()
        with self.assertRaisesRegex(QuantContractError, "cannot be promoted"):
            fixture.__class__(
                fixture.path, provider_id=source.provider_id,
                dataset_id=source.dataset_id, source_mode="official",
                license=source.license, official_receipt_id=source.official_receipt_id,
            )


if __name__ == "__main__":
    unittest.main()
