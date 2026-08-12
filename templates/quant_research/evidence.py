"""Claim gates and report construction with 100% numeric evidence binding."""

from __future__ import annotations

from typing import Mapping, Sequence

from .models import (
    BacktestRun,
    InvestmentClaim,
    QuantContractError,
    QuantReport,
    canonical_sha256,
)
from .ports import MisEvidencePort
from .trust import CoreReceiptVerifier, require_c0_verifier, require_core_receipt


RESEARCH_DISCLAIMER = (
    "Research-only output; not investment advice. Live trading and broker order "
    "execution are denied by product policy."
)


def build_claims_and_report(
    *,
    workspace_id: str,
    project_id: str,
    run_id: str,
    backtest: BacktestRun,
    snapshot_hash: str,
    proposal_hash: str,
    risk_decision_hash: str,
    evidence: MisEvidencePort,
    core_receipt_verifier: CoreReceiptVerifier,
    limitations: Sequence[str],
    idempotency_prefix: str,
    report_writer_output_hash: str | None = None,
    title: str = "Quant Research Evidence Report",
) -> tuple[tuple[InvestmentClaim, ...], QuantReport, tuple[str, ...]]:
    if not backtest.metrics:
        raise QuantContractError("cannot report a backtest without metrics")
    claim_artifacts = sorted({metric.artifact_id for metric in backtest.metrics})
    verifier = require_c0_verifier(core_receipt_verifier)
    claim_created = evidence.create_evaluation(
        run_id=run_id,
        evaluator="quant_research.claim_evidence_gate/v1",
        passed=True,
        summary="Every numeric claim is bound to the immutable backtest artifact.",
        artifact_ids=claim_artifacts,
        metadata={
            "metric_count": len(backtest.metrics),
            "snapshot_hash": snapshot_hash,
            "protocol_hash": backtest.protocol_hash,
            "proposal_hash": proposal_hash,
            "risk_decision_hash": risk_decision_hash,
            "raw_content_omitted": True,
        },
        idempotency_key=f"{idempotency_prefix}:claim_gate",
    )
    claim_payload = claim_created.get("payload") if isinstance(claim_created, Mapping) else None
    claim_eval_id = str(claim_payload.get("evaluation_id")) if isinstance(claim_payload, Mapping) else ""
    if not claim_eval_id:
        raise QuantContractError("claim gate creation receipt lacks an id")
    require_core_receipt(
        claim_created, verifier=verifier,
        purpose="quant.core.evidence.evaluation.create",
        bindings={
            "evaluation_id": claim_eval_id, "run_id": run_id,
            "evaluator": "quant_research.claim_evidence_gate/v1", "passed": True,
            "summary": "Every numeric claim is bound to the immutable backtest artifact.",
            "artifact_ids": tuple(claim_artifacts),
            "metadata": {
                "metric_count": len(backtest.metrics), "snapshot_hash": snapshot_hash,
                "protocol_hash": backtest.protocol_hash, "proposal_hash": proposal_hash,
                "risk_decision_hash": risk_decision_hash, "raw_content_omitted": True,
            },
            "idempotency_key": f"{idempotency_prefix}:claim_gate", "status": "created",
        },
    )
    claim_readback = evidence.read_evaluation(
        evaluation_id=claim_eval_id,
        run_id=run_id,
        artifact_ids=claim_artifacts,
    )
    expected_claim = {
        "evaluation_id": claim_eval_id,
        "run_id": run_id,
        "artifact_ids": tuple(claim_artifacts),
        "passed": True,
        "evaluator": "quant_research.claim_evidence_gate/v1",
    }
    require_core_receipt(
        claim_readback, verifier=verifier,
        purpose="quant.core.evidence.evaluation.read", bindings=expected_claim,
    )
    claims = tuple(
        InvestmentClaim(
            claim_id=f"qcl_{canonical_sha256((backtest.backtest_run_id, metric.name))[:24]}",
            workspace_id=workspace_id,
            project_id=project_id,
            run_id=run_id,
            statement=f"Backtest metric {metric.name} equals {metric.value:.12g} {metric.unit}.",
            metric_name=metric.name,
            metric_value=metric.value,
            artifact_id=metric.artifact_id,
            evaluation_id=claim_eval_id,
            snapshot_hash=snapshot_hash,
            protocol_hash=backtest.protocol_hash,
            proposal_hash=proposal_hash,
            risk_decision_hash=risk_decision_hash,
            limitations=tuple(limitations),
        )
        for metric in backtest.metrics
    )
    bindings = {claim.metric_name: claim.artifact_id for claim in claims}
    if set(bindings) != {metric.name for metric in backtest.metrics}:
        raise QuantContractError("report metric evidence coverage is incomplete")
    report_payload = {
        "schema_version": "quant-report/v1",
        "backtest_run_id": backtest.backtest_run_id,
        "snapshot_hash": snapshot_hash,
        "protocol_hash": backtest.protocol_hash,
        "proposal_hash": proposal_hash,
        "risk_decision_hash": risk_decision_hash,
        "claims": claims,
        "bindings": bindings,
        "disclaimer": RESEARCH_DISCLAIMER,
        "limitations": tuple(limitations),
        "report_writer_output_hash": report_writer_output_hash,
    }
    report_hash = canonical_sha256(report_payload)
    report_created = evidence.create_artifact(
        run_id=run_id,
        kind="quant_report",
        content_hash=report_hash,
        content=report_payload,
        summary="Evidence-bound Quant Research report; numeric content omitted from ledger summary.",
        metadata={
            "claim_count": len(claims),
            "evidence_coverage": 1.0,
            "snapshot_hash": snapshot_hash,
            "protocol_hash": backtest.protocol_hash,
            "proposal_hash": proposal_hash,
            "risk_decision_hash": risk_decision_hash,
            "research_only": True,
            "live_trading": False,
        },
        idempotency_key=f"{idempotency_prefix}:report_artifact",
    )
    report_payload_receipt = report_created.get("payload") if isinstance(report_created, Mapping) else None
    report_artifact_id = str(report_payload_receipt.get("artifact_id")) if isinstance(report_payload_receipt, Mapping) else ""
    if not report_artifact_id:
        raise QuantContractError("report artifact creation receipt lacks an id")
    require_core_receipt(
        report_created, verifier=verifier,
        purpose="quant.core.evidence.artifact.create",
        bindings={
            "artifact_id": report_artifact_id, "run_id": run_id,
            "kind": "quant_report", "content_hash": report_hash,
            "summary": "Evidence-bound Quant Research report; numeric content omitted from ledger summary.",
            "metadata": {
                "claim_count": len(claims), "evidence_coverage": 1.0,
                "snapshot_hash": snapshot_hash, "protocol_hash": backtest.protocol_hash,
                "proposal_hash": proposal_hash, "risk_decision_hash": risk_decision_hash,
                "research_only": True, "live_trading": False,
            },
            "idempotency_key": f"{idempotency_prefix}:report_artifact", "status": "created",
        },
    )
    report_readback = evidence.read_artifact(
        artifact_id=report_artifact_id,
        run_id=run_id,
        content_hash=report_hash,
    )
    expected_report = {
        "artifact_id": report_artifact_id,
        "run_id": run_id,
        "content_hash": report_hash,
        "kind": "quant_report",
    }
    require_core_receipt(
        report_readback, verifier=verifier,
        purpose="quant.core.evidence.artifact.read", bindings=expected_report,
    )
    report = QuantReport(
        report_id=f"qrp_{report_hash[:24]}",
        workspace_id=workspace_id,
        project_id=project_id,
        run_id=run_id,
        title=title,
        claim_ids=tuple(claim.claim_id for claim in claims),
        metric_artifact_bindings=bindings,
        report_artifact_id=report_artifact_id,
        proposal_hash=proposal_hash,
        risk_decision_hash=risk_decision_hash,
        evidence_coverage=1.0,
        disclaimer=RESEARCH_DISCLAIMER,
        limitations=tuple(limitations),
    )
    return claims, report, (claim_eval_id,)


def validate_report_consistency(
    report: QuantReport,
    claims: Sequence[InvestmentClaim],
    backtest: BacktestRun,
) -> None:
    claim_by_id = {claim.claim_id: claim for claim in claims}
    metric_by_name = {metric.name: metric for metric in backtest.metrics}
    if report.proposal_hash != backtest.proposal_hash:
        raise QuantContractError("report proposal hash does not match backtest")
    if report.risk_decision_hash != backtest.risk_decision_hash:
        raise QuantContractError("report risk decision hash does not match backtest")
    if set(report.claim_ids) != set(claim_by_id):
        raise QuantContractError("report claim ids do not match generated claims")
    if set(report.metric_artifact_bindings) != set(metric_by_name):
        raise QuantContractError("report metrics do not match backtest metrics")
    for claim in claims:
        metric = metric_by_name.get(claim.metric_name)
        if metric is None or metric.value != claim.metric_value:
            raise QuantContractError("claim value does not match backtest metric")
        if report.metric_artifact_bindings[claim.metric_name] != claim.artifact_id:
            raise QuantContractError("report artifact binding does not match claim")
        if claim.proposal_hash != backtest.proposal_hash:
            raise QuantContractError("claim proposal hash does not match backtest")
        if claim.risk_decision_hash != backtest.risk_decision_hash:
            raise QuantContractError("claim risk decision hash does not match backtest")
