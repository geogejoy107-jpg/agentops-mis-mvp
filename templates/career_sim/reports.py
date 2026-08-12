"""Redacted Career decision and terminal reports."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .evaluators import evaluate_receipt_chain, independent_reference_score
from .models import CareerState, content_hash


def build_episode_report(
    *, state: CareerState, receipts: Sequence[Mapping[str, Any]], acceptance_kind: str
) -> dict[str, Any]:
    chain = evaluate_receipt_chain(receipts)
    return {
        "schema_version": "career-episode-report/v1",
        "episode_id": state.episode_id,
        "profile_id": state.profile_id,
        "profile_version": state.profile_version,
        "episode_version": state.episode_version,
        "simulator_version": state.simulator_version,
        "acceptance_kind": acceptance_kind,
        "official_acceptance": acceptance_kind == "official_target",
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
