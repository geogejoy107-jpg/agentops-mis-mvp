#!/usr/bin/env python3
"""Static smoke for the Notion Project Memory connector boundary.

This script is intentionally read-only. It does not call Notion, does not read
environment tokens, and does not mutate the MIS ledger. Its job is to prevent
the project-memory collaboration layer from being confused with the execution
authority ledger.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


REQUIRED_FRAGMENTS = {
    "docs/NOTION_PROJECT_MEMORY_CONNECTOR_LAYER.md": [
        "Status: **HISTORICAL_PROJECT_EVIDENCE**.",
        "Current candidate state: **NOT_RELEASED**",
        "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md",
        "docs/templates/platform/DEFECT_LEDGER_V1.md",
        "docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md",
        "Web GPT",
        "Notion Project Ledger",
        "AgentOps MIS SQLite/API",
        "Authority Model",
        "prepared-action approval",
        "Historical Preview Proposal — Not Current Priority",
        "Current Notion component recommendation: **none**",
    ],
    "docs/project/CHATGPT_PROJECT_INSTRUCTIONS.md": [
        "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md",
        "docs/templates/platform/DEFECT_LEDGER_V1.md",
        "docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md",
        "retain reviewed project history",
    ],
    "docs/project/PROJECT_OPERATING_RULES.md": [
        "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md",
        "docs/templates/platform/DEFECT_LEDGER_V1.md",
        "docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md",
        "AgentOps MIS SQLite/API",
        "Historical project governance",
    ],
    "docs/API_SPEC.md": [
        "POST /api/integrations/notion/sync-memory-candidates",
        "NOTION_TOKEN=",
    ],
    "server.py": [
        "notion_sync_memory_candidates",
        "notion_import_preview",
        "notion_export_live_or_gate",
        "prepared_action_required",
        "token_omitted",
    ],
    "README.md": [
        "Notion External Base",
        "dry-run",
    ],
}


FORBIDDEN_DOC_FRAGMENTS = [
    "Notion is the runtime authority",
    "Notion owns runtime execution",
    "Collaboration authority after review",
    "Next implementation slice should add",
    "## Current Notion Surfaces",
    "## Current Product Use",
    "store full prompt",
    "store full raw response",
    "commit NOTION_TOKEN",
]


def read_text(relative_path: str) -> str:
    path = ROOT / relative_path
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")


def main() -> int:
    failures: list[dict[str, object]] = []
    fragment_results: dict[str, dict[str, object]] = {}

    for relative_path, fragments in REQUIRED_FRAGMENTS.items():
        text = read_text(relative_path)
        missing = [fragment for fragment in fragments if fragment not in text]
        fragment_results[relative_path] = {
            "missing_file": not bool(text),
            "missing_fragments": missing,
            "ok": bool(text) and not missing,
        }
        if not text:
            failures.append({"file": relative_path, "reason": "missing_file"})
        if missing:
            failures.append({"file": relative_path, "reason": "missing_fragments", "missing": missing})

    scanned_doc = read_text("docs/NOTION_PROJECT_MEMORY_CONNECTOR_LAYER.md")
    forbidden_hits = [fragment for fragment in FORBIDDEN_DOC_FRAGMENTS if fragment in scanned_doc]
    if forbidden_hits:
        failures.append({"file": "docs/NOTION_PROJECT_MEMORY_CONNECTOR_LAYER.md", "reason": "forbidden_fragments", "hits": forbidden_hits})

    payload = {
        "operation": "notion_project_memory_connector_layer_smoke",
        "ok": not failures,
        "classification": "HISTORICAL_PROJECT_EVIDENCE",
        "candidate_state": "NOT_RELEASED",
        "contract": "Notion Project Memory is candidate/historical Web GPT collaboration context; current platform documents and MIS execution ledgers retain their respective authority.",
        "current_authority": {
            "release_truth": "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md",
            "defects": "docs/templates/platform/DEFECT_LEDGER_V1.md",
            "decisions_and_backlog": "docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md",
        },
        "current_recommendation": None,
        "current_recommendation_source": "docs/templates/platform/DECISIONS_AND_BACKLOG_V1.md",
        "evidence": {
            "fragment_results": fragment_results,
            "forbidden_doc_fragment_hits": forbidden_hits,
        },
        "safety": {
            "read_only": True,
            "notion_api_called": False,
            "ledger_mutated": False,
            "token_omitted": True,
            "raw_prompt_omitted": True,
            "raw_response_omitted": True,
        },
        "historical_preview_notes": [
            "The old read-only Project Ledger preview proposal is provenance, not current priority.",
            "Notion Inbox/Proposed entries remain candidates, not current platform facts.",
            "Any future live Notion writeback still requires prepared-action approval.",
        ],
        "failures": failures,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
