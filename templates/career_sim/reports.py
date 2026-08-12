"""Redacted Career decision and terminal reports."""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from .evaluators import evaluate_receipt_chain, independent_reference_score
from .models import CareerState, content_hash
from .ports import MisCorePort


def _trusted_official_receipt(
    core_port: MisCorePort,
    receipt: Mapping[str, Any],
    *,
    expected: Mapping[str, Any],
) -> Mapping[str, Any]:
    receipt_id = str(receipt.get("official_receipt_id", ""))
    verification = core_port.read_official_receipt(receipt_id, expected=expected)
    if not (
        verification.get("receipt_id") == receipt_id
        and verification.get("verified") is True
        and verification.get("signature_verified") is True
        and verification.get("binding_hash") == content_hash(expected)
        and verification.get("receipt_status") == "final"
        and verification.get("issuer_type") == "official_simulator"
        and verification.get("official_distribution_verified") is True
        and verification.get("trust_status") == "trusted"
        and verification.get("revocation_checked") is True
        and verification.get("revoked") is False
        and verification.get("readback_ok") is True
    ):
        raise ValueError("official receipt failed exact trusted Core readback")
    return verification


def _trusted_terminal_acceptance(
    core_port: MisCorePort,
    receipt_id: str,
    *,
    expected: Mapping[str, Any],
) -> Mapping[str, Any]:
    if not isinstance(receipt_id, str) or not receipt_id:
        raise ValueError("Core terminal acceptance receipt id is required")
    verification = core_port.read_official_acceptance_terminal(
        receipt_id, expected=expected,
    )
    if not (
        verification.get("receipt_id") == receipt_id
        and verification.get("verified") is True
        and verification.get("signature_verified") is True
        and verification.get("binding_hash") == content_hash(expected)
        and verification.get("receipt_status") == "final"
        and verification.get("issuer_type") == "mis_core"
        and verification.get("trust_status") == "trusted"
        and verification.get("revocation_checked") is True
        and verification.get("revoked") is False
        and verification.get("readback_ok") is True
    ):
        raise ValueError("terminal official acceptance failed exact trusted Core readback")
    return verification


def _build_episode_report(
    *,
    state: CareerState,
    receipts: Sequence[Mapping[str, Any]],
    acceptance_kind: str,
    core_port: MisCorePort | None = None,
    terminal_acceptance_receipt_id: str | None = None,
) -> dict[str, Any]:
    chain = evaluate_receipt_chain(receipts)
    official_acceptance = False
    official_verification: Mapping[str, Any] = {
        "verified": False,
        "reason": "not an official, terminal, trusted receipt chain",
    }
    official_chain_verifications: list[Mapping[str, Any]] = []
    official_terminal_binding: Mapping[str, Any] | None = None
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
        and len({item.get("official_receipt_id") for item in receipts}) == 48
        and len({item.get("receipt_id") for item in receipts}) == 48
        and all(
            item.get("acceptance_kind") == "official_target"
            and isinstance(item.get("official_receipt_id"), str)
            and bool(item.get("official_receipt_id"))
            and isinstance(item.get("request_hash"), str)
            and re.fullmatch(r"[0-9a-f]{64}", item.get("request_hash")) is not None
            and isinstance(item.get("action_hash"), str)
            and re.fullmatch(r"[0-9a-f]{64}", item.get("action_hash")) is not None
            and isinstance(item.get("previous_state_hash"), str)
            and re.fullmatch(r"[0-9a-f]{64}", item.get("previous_state_hash")) is not None
            and isinstance(item.get("state_hash"), str)
            and re.fullmatch(r"[0-9a-f]{64}", item.get("state_hash")) is not None
            and isinstance(item.get("core_run_id"), str)
            and bool(item.get("core_run_id"))
            and item.get("simulator_version") == state.simulator_version
            and item.get("episode_id") == state.episode_id
            and item.get("workspace_id") == state.workspace_id
            and isinstance(item.get("receipt_id"), str)
            and bool(item.get("receipt_id"))
            for item in receipts
        )
    ):
        try:
            for item in receipts:
                expected = {
                    "episode_id": state.episode_id,
                    "workspace_id": state.workspace_id,
                    "receipt_id": item["receipt_id"],
                    "month": int(item["month"]),
                    "previous_state_hash": item["previous_state_hash"],
                    "state_hash": item["state_hash"],
                    "action_hash": item["action_hash"],
                    "request_hash": item["request_hash"],
                    "core_run_id": item["core_run_id"],
                    "simulator_version": state.simulator_version,
                    "official_receipt_id": item["official_receipt_id"],
                    "acceptance_kind": "official_target",
                    "terminated": int(item["month"]) == 48,
                }
                official_chain_verifications.append(
                    _trusted_official_receipt(core_port, item, expected=expected)
                )
            terminal_expected = {
                "workspace_id": state.workspace_id,
                "episode_id": state.episode_id,
                "state_hash": state.state_hash(),
                "simulator_version": state.simulator_version,
                "months_completed": 48,
                "terminated": True,
                "receipt_chain_hash": content_hash(list(receipts)),
                "domain_receipt_ids_hash": content_hash(
                    [item["receipt_id"] for item in receipts]
                ),
                "official_receipt_ids_hash": content_hash(
                    [item["official_receipt_id"] for item in receipts]
                ),
            }
            official_verification = _trusted_terminal_acceptance(
                core_port,
                str(terminal_acceptance_receipt_id or ""),
                expected=terminal_expected,
            )
            official_terminal_binding = terminal_expected
        except (TypeError, ValueError, KeyError) as exc:
            official_chain_verifications = []
            official_verification = {
                "verified": False,
                "reason": str(exc),
            }
        else:
            official_acceptance = len(official_chain_verifications) == 48
    return {
        "schema_version": "career-episode-report/v1",
        "episode_id": state.episode_id,
        "workspace_id": state.workspace_id,
        "profile_id": state.profile_id,
        "profile_version": state.profile_version,
        "episode_version": state.episode_version,
        "simulator_version": state.simulator_version,
        "acceptance_kind": acceptance_kind,
        "official_acceptance": official_acceptance,
        "official_receipt_verification": dict(official_verification),
        "official_chain_receipt_count": len(official_chain_verifications),
        "terminal_acceptance_receipt_id": (
            terminal_acceptance_receipt_id if official_acceptance else None
        ),
        "official_terminal_binding": (
            dict(official_terminal_binding) if official_acceptance else None
        ),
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


def build_episode_report(
    *,
    state: CareerState,
    receipts: Sequence[Mapping[str, Any]],
    acceptance_kind: str,
    core_port: MisCorePort | None = None,
    terminal_acceptance_receipt_id: str | None = None,
) -> dict[str, Any]:
    """Build an informational report; public callers cannot promote acceptance.

    The governed service uses the private builder with its composition-root Core
    port and persisted receipts. Retaining the legacy parameters fail-closes old
    callers instead of letting them inject a verifier.
    """
    return _build_episode_report(
        state=state, receipts=receipts,
        acceptance_kind=(
            "untrusted_external_request"
            if core_port is not None or terminal_acceptance_receipt_id is not None
            else acceptance_kind
        ),
        core_port=None, terminal_acceptance_receipt_id=None,
    )


def _export_governed_submission(
    report: Mapping[str, Any],
    *,
    core_port: MisCorePort,
    terminal_acceptance_receipt_id: str,
) -> dict[str, Any]:
    """Export only after a fresh Core terminal readback; report flags are hints."""
    if (
        report.get("official_acceptance") is not True
        or report.get("terminated") is not True
        or int(report.get("months_completed", 0)) != 48
        or int(report.get("official_chain_receipt_count", 0)) != 48
        or report.get("terminal_acceptance_receipt_id") != terminal_acceptance_receipt_id
    ):
        raise ValueError("official submission is not bound to a trusted terminal receipt")
    expected = report.get("official_terminal_binding")
    if not isinstance(expected, Mapping) or (
        expected.get("workspace_id") != report["workspace_id"]
        or expected.get("episode_id") != report["episode_id"]
        or expected.get("state_hash") != report["state_hash"]
        or expected.get("simulator_version") != report["simulator_version"]
        or expected.get("months_completed") != 48
        or expected.get("terminated") is not True
    ):
        raise ValueError("official terminal binding/report mismatch")
    _trusted_terminal_acceptance(
        core_port, terminal_acceptance_receipt_id, expected=expected,
    )
    return {
        "schema_version": "bdci-2026-career-submission/v1",
        "profile_id": report["profile_id"],
        "episode_id": report["episode_id"],
        "state_hash": report["state_hash"],
        "score": report["score"],
        "official_acceptance": report["official_acceptance"],
        "report_sha256": content_hash(report),
        "terminal_acceptance_receipt_id": terminal_acceptance_receipt_id,
    }


def export_submission(
    report: Mapping[str, Any],
    *,
    core_port: MisCorePort | None = None,
    terminal_acceptance_receipt_id: str | None = None,
) -> dict[str, Any]:
    """Permit non-official candidate export; official export is service-only."""
    if report.get("official_acceptance") is not True:
        return {
            "schema_version": "bdci-2026-career-submission/v1",
            "profile_id": report["profile_id"],
            "episode_id": report["episode_id"],
            "state_hash": report["state_hash"],
            "score": report["score"],
            "official_acceptance": False,
            "report_sha256": content_hash(report),
        }
    raise ValueError(
        "direct report mappings cannot produce official submissions; "
        "use the governed Career service with persisted receipts"
    )


def create_report_exporter():
    return build_episode_report
