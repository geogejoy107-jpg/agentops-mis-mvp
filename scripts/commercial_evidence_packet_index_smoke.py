#!/usr/bin/env python3
"""Validate the historical commercial evidence component catalog."""
from __future__ import annotations

import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "COMMERCIAL_EVIDENCE_PACKET_INDEX.md"
ACCEPTANCE = ROOT / "docs" / "COMMERCIAL_EVIDENCE_PACKET_INDEX_ACCEPTANCE.md"
CURRENT_CANDIDATE_STATE = "NOT_RELEASED"
CURRENT_RELEASE_AUTHORITY = "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md"
CURRENT_DEFECT_AUTHORITY = "docs/templates/platform/DEFECT_LEDGER_V1.md"
CURRENT_DECISIONS_AUTHORITY = "docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md"

SECRET_PATTERNS = [
    re.compile(r"Authorization:", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"agtok_[A-Za-z0-9_]+"),
    re.compile(r"agtsess_[A-Za-z0-9_]+"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ntn_[A-Za-z0-9]{8,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]+"),
    re.compile(r"gh[opsu]_[A-Za-z0-9_]+"),
    re.compile(r"AGENTOPS_(API|ADMIN)_KEY=", re.IGNORECASE),
]

HISTORICAL_COMPONENTS = [
    "Current Evidence Status",
    "Release Evidence Packet",
    "Commercial Handoff Status",
    "Promotion Preflight",
    "Promotion Packet",
    "Receipt Plan",
    "Receipt Recording",
    "Rerun Bundle Preview",
    "Confirmed Receipt Recording",
    "Prepared Action Receipt Binding",
    "Prepared Action Execution Receipt",
]

RETAINED_REGRESSION_SMOKES = [
    "commercial_current_evidence_status_smoke.py",
    "release_evidence_packet_smoke.py",
    "commercial_handoff_status_smoke.py",
    "commercial_promotion_preflight_smoke.py",
    "commercial_promotion_packet_smoke.py",
    "commercial_receipt_plan_smoke.py",
    "commercial_receipt_recording_smoke.py",
    "commercial_rerun_bundle_preview_smoke.py",
    "commercial_confirmed_receipt_recording_smoke.py",
    "commercial_receipt_prepared_action_binding_smoke.py",
    "commercial_prepared_action_execution_receipt_smoke.py",
]


def require(condition: bool, message: str, failures: list[str]) -> None:
    if not condition:
        failures.append(message)


def main() -> int:
    failures: list[str] = []
    text = DOC.read_text(encoding="utf-8") if DOC.exists() else ""
    acceptance = ACCEPTANCE.read_text(encoding="utf-8") if ACCEPTANCE.exists() else ""

    require(DOC.exists(), "missing docs/COMMERCIAL_EVIDENCE_PACKET_INDEX.md", failures)
    require(ACCEPTANCE.exists(), "missing docs/COMMERCIAL_EVIDENCE_PACKET_INDEX_ACCEPTANCE.md", failures)

    required_markers = {
        "classification": "Status: **HISTORICAL_PROJECT_EVIDENCE**.",
        "candidate_state": "Current candidate state: **NOT_RELEASED**",
        "release_authority": CURRENT_RELEASE_AUTHORITY,
        "defect_authority": CURRENT_DEFECT_AUTHORITY,
        "decisions_authority": CURRENT_DECISIONS_AUTHORITY,
        "historical_catalog": "Historical Component Catalog",
        "lane": "historical Lane 4",
        "historical_main": "then-current `origin/main`",
        "pr22_reference": "PR #22 status: reference evidence only",
        "no_stale_snapshots": "stale packet snapshots copied from PR #22",
        "safe_storage": "Store hashes, paths, counts, and safe summaries only.",
        "historical_sequence": "Historical Implementation Sequence — Not Executable",
        "not_current_priority": "must not be used as current priority",
        "current_recommendation": "Current commercial component recommendation: **none**",
        "no_current_queue": "exposes no current next generator, lane status, or queue",
    }
    for label, marker in required_markers.items():
        require(marker in text, f"missing index marker {label}: {marker}", failures)

    forbidden_inputs = [
        "raw logs",
        "raw prompts",
        "raw model responses",
        "private messages or full transcripts",
        "credentials, tokens, `.env`, or secret-bearing config",
        "local SQLite DBs or DB dumps",
        "`node_modules`, `dist`, caches, or generated export snapshots",
    ]
    for marker in forbidden_inputs:
        require(marker in text, f"missing forbidden input marker: {marker}", failures)

    for component in HISTORICAL_COMPONENTS:
        require(component in text, f"missing historical component row: {component}", failures)
    for smoke in RETAINED_REGRESSION_SMOKES:
        require(smoke in text, f"missing retained regression smoke name: {smoke}", failures)

    for stale_current_marker in [
        "## Next Implementation Slice",
        "| Current Status |",
        "The next generator should be",
    ]:
        require(
            stale_current_marker not in text,
            f"historical catalog still exposes current scheduling marker: {stale_current_marker}",
            failures,
        )

    unsafe_claims = [
        "hosted SaaS ready",
        "billing ready",
        "cleanup execution enabled",
        "Postgres required for local MVP",
        "commercial-ready",
        "live runtime execution performed",
    ]
    for claim in unsafe_claims:
        require(claim not in text, f"unsafe commercial claim found: {claim}", failures)

    acceptance_markers = [
        "Status: **HISTORICAL_PROJECT_EVIDENCE**.",
        "Current candidate state: **NOT_RELEASED**",
        CURRENT_RELEASE_AUTHORITY,
        CURRENT_DEFECT_AUTHORITY,
        CURRENT_DECISIONS_AUTHORITY,
        "index/gate only",
        "does not implement packet generation",
        "No packet is generated or committed",
        "No live Hermes/OpenClaw execution is required",
        "historical generator sequence is not current",
    ]
    for marker in acceptance_markers:
        require(marker in acceptance, f"acceptance missing boundary marker: {marker}", failures)

    secret_hits = [
        pattern.pattern
        for pattern in SECRET_PATTERNS
        if pattern.search(text) or pattern.search(acceptance)
    ]
    require(not secret_hits, f"secret-like marker found in packet index docs: {secret_hits}", failures)

    output = {
        "operation": "commercial_evidence_packet_index_smoke",
        "ok": not failures,
        "failure_count": len(failures),
        "failures": failures,
        "docs": [
            str(DOC.relative_to(ROOT)),
            str(ACCEPTANCE.relative_to(ROOT)),
        ],
        "classification": "HISTORICAL_PROJECT_EVIDENCE",
        "candidate_state": CURRENT_CANDIDATE_STATE,
        "current_authority": {
            "release_truth": CURRENT_RELEASE_AUTHORITY,
            "defects": CURRENT_DEFECT_AUTHORITY,
            "decisions_and_backlog": CURRENT_DECISIONS_AUTHORITY,
        },
        "packet_count": len(HISTORICAL_COMPONENTS),
        "historical_component_count": len(HISTORICAL_COMPONENTS),
        "contract": "The old Lane 4 packet inventory is a non-executable historical component catalog; retained commands are regression surfaces only.",
        "catalog_is_current_priority": False,
        "current_recommendation": None,
        "current_recommendation_source": CURRENT_DECISIONS_AUTHORITY,
        "safety": {
            "read_only": True,
            "ledger_mutated": False,
            "billing_call_performed": False,
            "cleanup_execution_performed": False,
            "live_execution_performed": False,
            "raw_logs_omitted": True,
            "raw_prompts_omitted": True,
            "raw_responses_omitted": True,
            "token_omitted": True,
            "db_omitted": True,
        },
    }
    print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
