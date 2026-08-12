from __future__ import annotations

import sqlite3
import hashlib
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
    make_runtime, make_memory,
)


def make_service(repository, evidence):
    return QuantResearchService(
        repository=repository,
        evidence=evidence,
        runtime=make_runtime(),
        governance=FakeGovernance(),
        memory=make_memory(),
    )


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
        self.assertEqual(len(result.receipt.artifact_ids), 3)
        self.assertGreaterEqual(len(result.receipt.evaluation_ids), 4)
        self.assertEqual(len(result.receipt.audit_ids), 1)
        self.assertTrue(result.backtest.trades)
        self.assertEqual(result.portfolio.risk_evaluation_id, result.receipt.risk_evaluation_id)
        self.assertEqual(repository.load_checkpoint("qwf_reference", "local-demo")["phase"], "receipt_persisted")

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
            repository.load_checkpoint("qwf_tamper", "local-demo")

    def test_repository_workspace_isolation_and_immutable_ids(self) -> None:
        repository = make_repository()
        repository.migrate()
        request = make_request()
        repository.put_immutable(request.universe)
        self.assertIsNotNone(repository.get("MarketUniverse", request.universe.universe_id, "local-demo"))
        self.assertIsNone(repository.get("MarketUniverse", request.universe.universe_id, "other-workspace"))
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
            repository.get("MarketUniverse", request.universe.universe_id, "other-workspace")["name"],
            "Same local id, isolated workspace",
        )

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
            first = QuantRepository(sqlite3.connect(path, check_same_thread=False))
            second = QuantRepository(sqlite3.connect(path, check_same_thread=False))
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
            self.assertEqual(len(first.list("MarketUniverse", "local-demo")), 1)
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
            limitations=("research-only",), idempotency_prefix="claim-tamper",
        )
        poisoned = (replace(claims[0], metric_value=claims[0].metric_value + 1.0), *claims[1:])
        with self.assertRaisesRegex(QuantContractError, "does not match"):
            validate_report_consistency(report, poisoned, result.backtest)

    def test_fixture_cannot_be_relabelled_official_without_mis_verifier(self) -> None:
        request = make_request(workflow_id="qwf_false_official")
        source = replace(
            request.source, source_mode="official",
            official_receipt_id="receipt_self_asserted",
        )
        request = replace(request, source=source)
        fixture = make_provider()
        provider = fixture.__class__(
            fixture.path, provider_id=source.provider_id,
            dataset_id=source.dataset_id, source_mode="official",
            license=source.license, official_receipt_id=source.official_receipt_id,
        )
        with self.assertRaisesRegex(QuantContractError, "MIS integration receipt"):
            QuantResearchService(
                repository=make_repository(), evidence=FakeEvidence(),
                runtime=make_runtime(), governance=FakeGovernance(),
                memory=make_memory(),
            ).run(request=request, provider=provider)


if __name__ == "__main__":
    unittest.main()
