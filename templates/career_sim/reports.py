"""Redacted Career decision and terminal reports."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .evaluators import evaluate_receipt_chain, independent_reference_score
from .models import CareerState, content_hash
from .ports import MisCorePort


def build_episode_report(
    *,
    state: CareerState,
    receipts: Sequence[Mapping[str, Any]],
    acceptance_kind: str,
    core_port: MisCorePort | None = None,
) -> dict[str, Any]:
    chain = evaluate_receipt_chain(receipts)
    official_acceptance = False
    official_verification: Mapping[str, Any] = {
        "verified": False,
        "reason": "not an official, terminal, trusted receipt chain",
    }
    if (
        acceptance_kind == "official_target"
        and state.month == 48
        and state.terminated
        and chain["pass"]
        and len(receipts) == 48
        and core_port is not None
        and not state.simulator_version.startswith("career-reference-simulator/")
        and receipts[-1].get("acceptance_kind") == "official_target"
        and isinstance(receipts[-1].get("official_receipt_id"), str)
        and receipts[-1].get("official_receipt_id")
        and receipts[-1].get("state_hash") == state.state_hash()
        and all(
            item.get("acceptance_kind") == "official_target"
            and isinstance(item.get("official_receipt_id"), str)
            and bool(item.get("official_receipt_id"))
            and isinstance(item.get("request_hash"), str)
            and bool(item.get("request_hash"))
            and item.get("simulator_version") == state.simulator_version
            for item in receipts
        )
    ):
        expected = {
            "episode_id": state.episode_id,
            "month": 48,
            "terminated": True,
            "state_hash": state.state_hash(),
            "simulator_version": state.simulator_version,
            "official_receipt_id": receipts[-1]["official_receipt_id"],
            "acceptance_kind": "official_target",
        }
        official_verification = core_port.verify_official_receipt(
            receipts[-1],
            expected=expected,
        )
        official_acceptance = (
            official_verification.get("verified") is True
            and official_verification.get("signature_verified") is True
            and official_verification.get("binding_hash") == content_hash(expected)
            and official_verification.get("receipt_status") == "final"
            and official_verification.get("issuer_type") == "official_simulator"
            and official_verification.get("official_distribution_verified") is True
            and official_verification.get("trust_status") == "trusted"
            and official_verification.get("revocation_checked") is True
            and official_verification.get("revoked") is False
            and official_verification.get("readback_ok") is True
        )
    return {
        "schema_version": "career-episode-report/v1",
        "episode_id": state.episode_id,
        "profile_id": state.profile_id,
        "profile_version": state.profile_version,
        "episode_version": state.episode_version,
        "simulator_version": state.simulator_version,
        "acceptance_kind": acceptance_kind,
        "official_acceptance": official_acceptance,
        "official_receipt_verification": dict(official_verification),
        "months_completed": state.month,
        "terminated": state.terminated,
        "score": independent_reference_score(state),
        "state_hash": state.state_hash(),
        "receipt_chain": chain,
        "reviews": [item.__dict__ for item in state.reviews],
        "promotions": [item.__dict__ for item in state.promotions],
        "risk_summary": {
            "total": len(state.risks),
            "open": sum(item.status == "open" for item in state.risks),
        },
        "raw_prompt_omitted": True,
        "raw_response_omitted": True,
        "credentials_omitted": True,
    }


def export_submission(report: Mapping[str, Any]) -> dict[str, Any]:
    if report.get("official_acceptance") is True and (
        report.get("terminated") is not True
        or int(report.get("months_completed", 0)) != 48
        or report.get("official_receipt_verification", {}).get("verified") is not True
        or report.get("official_receipt_verification", {}).get("trust_status") != "trusted"
        or report.get("official_receipt_verification", {}).get("revocation_checked") is not True
    ):
        raise ValueError("official submission is not bound to a trusted terminal receipt")
    return {
        "schema_version": "bdci-2026-career-submission/v1",
        "profile_id": report["profile_id"],
        "episode_id": report["episode_id"],
        "state_hash": report["state_hash"],
        "score": report["score"],
        "official_acceptance": report["official_acceptance"],
        "report_sha256": content_hash(report),
    }


def create_report_exporter():
    return build_episode_report
