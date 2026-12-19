#!/usr/bin/env python3
"""Validate the historical commercial clean-room component catalog."""
from __future__ import annotations

import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "COMMERCIAL_MIGRATION_CLEAN_ROOM_BREAKDOWN.md"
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
    re.compile(r"AGENTOPS_(API|ADMIN)_KEY=", re.IGNORECASE),
]


def require(condition: bool, message: str, failures: list[str]) -> None:
    if not condition:
        failures.append(message)


def main() -> int:
    failures: list[str] = []
    text = DOC.read_text(encoding="utf-8")

    required_markers = {
        "classification": "Status: **HISTORICAL_PROJECT_EVIDENCE**.",
        "candidate_state": "Current candidate state:\n> **NOT_RELEASED**",
        "release_authority": CURRENT_RELEASE_AUTHORITY,
        "defect_authority": CURRENT_DEFECT_AUTHORITY,
        "decisions_authority": CURRENT_DECISIONS_AUTHORITY,
        "pr_number": "PR #22",
        "conflicting": "CONFLICTING",
        "changed_files": "changed files: `254`",
        "additions": "additions: `55257`",
        "direct_merge_block": "Do not merge PR #22 directly.",
        "historical_source_rule": "then-current\n`origin/main`",
        "generated_artifacts_block": "Do not copy generated docs, DB files, caches, `node_modules`, `dist`, `.env`",
        "historical_lane_catalog": "Historical Component Lane Catalog",
        "lane_1": "Lane 1: Commercial Read Models",
        "lane_2": "Lane 2: Workspace And RBAC Scope",
        "lane_3": "Lane 3: Storage Boundary",
        "lane_4": "Lane 4: Commercial Evidence Packets",
        "lane_5": "Lane 5: UI Route Retirement And Parity",
        "lane_6": "Lane 6: Deployment And BYOC Readiness",
        "no_billing": "no billing provider call",
        "no_cleanup": "no cleanup execution",
        "token_omitted": "`token_omitted=true`",
        "historical_order": "Historical Recorded Order — Not Current Priority",
        "historical_next_slice": "Historical Proposed Next Slice — Not Executable",
        "current_recommendation": "Current commercial component recommendation: **none**",
        "no_current_queue": "emits no current lane, order, or next action",
    }
    for label, marker in required_markers.items():
        require(marker in text, f"missing breakdown marker {label}: {marker}", failures)

    forbidden_claims = [
        "merge PR #22 directly",
        "hosted SaaS ready",
        "billing ready",
        "cleanup execution enabled",
        "Postgres required for local MVP",
    ]
    for claim in forbidden_claims:
        if claim == "merge PR #22 directly":
            require("Do not merge PR #22 directly." in text, "direct merge must be explicitly blocked", failures)
        else:
            require(claim not in text, f"unsafe commercial claim found: {claim}", failures)

    for stale_current_heading in ["## Recommended Order", "## Next Slice"]:
        require(
            stale_current_heading not in text,
            f"historical catalog still exposes current scheduling heading: {stale_current_heading}",
            failures,
        )

    secret_hits = [pattern.pattern for pattern in SECRET_PATTERNS if pattern.search(text)]
    require(not secret_hits, f"secret-like marker found in breakdown doc: {secret_hits}", failures)

    output = {
        "operation": "commercial_migration_breakdown_smoke",
        "ok": not failures,
        "failure_count": len(failures),
        "failures": failures,
        "doc": str(DOC.relative_to(ROOT)),
        "classification": "HISTORICAL_PROJECT_EVIDENCE",
        "candidate_state": CURRENT_CANDIDATE_STATE,
        "current_authority": {
            "release_truth": CURRENT_RELEASE_AUTHORITY,
            "defects": CURRENT_DEFECT_AUTHORITY,
            "decisions_and_backlog": CURRENT_DECISIONS_AUTHORITY,
        },
        "contract": "PR #22 and its clean-room lanes are retained as a non-executable historical component catalog; they cannot select current work.",
        "historical_component_catalog": True,
        "catalog_is_current_priority": False,
        "current_recommendation": None,
        "current_recommendation_source": CURRENT_DECISIONS_AUTHORITY,
        "safety": {
            "read_only": True,
            "ledger_mutated": False,
            "billing_call_performed": False,
            "cleanup_execution_performed": False,
            "live_execution_performed": False,
            "token_omitted": True,
        },
    }
    print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
