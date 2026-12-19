#!/usr/bin/env python3
"""Report and guard the v1.5 merge-readiness state.

Default mode is intentionally CI-safe: it validates checklist structure and
explicit blocker state without requiring the current in-progress CI run to have
already completed. Use --require-ready-to-merge only for a final local
release/merge candidate.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from current_release_authority import bind_current_release_authority
from github_ci_evidence import ci_status as shared_ci_status
from legacy_merge_readiness_evidence import (
    current_state_from_final_section as parse_current_state_from_final_section,
    current_status_from_header as parse_current_status_from_header,
    unchecked_items as parse_unchecked_items,
)
from release_effective_state import build_legacy_merge_readiness_state


ROOT = Path(__file__).resolve().parents[1]
CHECKLIST = ROOT / "docs" / "V1_5_MERGE_READINESS_CHECKLIST.md"
ALLOWED_STATES = {"NOT_READY", "READY_FOR_RC", "RC_FAILED", "RC_PASSED", "READY_TO_MERGE", "MERGED"}
READY_STATES = {"READY_FOR_RC", "RC_PASSED", "READY_TO_MERGE", "MERGED"}


def run(args: list[str], *, timeout: int = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False)


def git_text(args: list[str]) -> str:
    proc = run(["git", *args])
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "git command failed").strip())
    return (proc.stdout or "").strip()


def maybe_git_text(args: list[str]) -> str | None:
    proc = run(["git", *args])
    if proc.returncode != 0:
        return None
    return (proc.stdout or "").strip()


def current_branch() -> str:
    return maybe_git_text(["branch", "--show-current"]) or os.environ.get("GITHUB_REF_NAME") or "DETACHED"


def upstream_sync() -> dict[str, int | None]:
    upstream = maybe_git_text(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
    if not upstream:
        return {"ahead": None, "behind": None}
    counts = maybe_git_text(["rev-list", "--left-right", "--count", f"{upstream}...HEAD"])
    if not counts:
        return {"ahead": None, "behind": None}
    behind_text, ahead_text = counts.split()
    return {"ahead": int(ahead_text), "behind": int(behind_text)}


def git_status_entries() -> list[str]:
    raw = maybe_git_text(["status", "--porcelain"]) or ""
    return [line for line in raw.splitlines() if line.strip()]


def current_status_from_header(text: str) -> str:
    return parse_current_status_from_header(text)


def current_state_from_final_section(text: str) -> str:
    return parse_current_state_from_final_section(text)


def unchecked_items(text: str) -> list[dict[str, Any]]:
    return parse_unchecked_items(text)


def final_required_items(text: str) -> list[str]:
    match = re.search(r"`READY_TO_MERGE` requires:\s*```text\s*(.*?)\s*```", text, re.DOTALL)
    if not match:
        return []
    items: list[str] = []
    for line in match.group(1).splitlines():
        stripped = line.strip()
        item = re.match(r"^\[(?: |x|X)\]\s*(.+)$", stripped)
        if item:
            items.append(item.group(1).strip())
    return items


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-ready-to-merge", action="store_true", help="Fail unless checklist and exact HEAD satisfy READY_TO_MERGE conditions.")
    parser.add_argument("--require-clean", action="store_true", help="Fail if the working tree is dirty.")
    parser.add_argument("--require-green-ci", action="store_true", help="Fail unless current HEAD has completed successful CI evidence.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    failures: list[str] = []
    text = CHECKLIST.read_text(encoding="utf-8") if CHECKLIST.exists() else ""
    head_sha = git_text(["rev-parse", "HEAD"])
    branch = current_branch()
    header_status = current_status_from_header(text)
    final_state = current_state_from_final_section(text)
    unchecked = unchecked_items(text)
    required = final_required_items(text)
    status_entries = git_status_entries()
    upstream = upstream_sync()
    ci = shared_ci_status(ROOT, head_sha, branch)
    green_ci = ci.get("head_matches") is True and ci.get("status") == "completed" and ci.get("conclusion") == "success"
    legacy_effective = build_legacy_merge_readiness_state(
        declared_release_status=header_status,
        declared_final_state=final_state,
        unchecked_count=len(unchecked),
        working_tree_entries=len(status_entries),
        upstream_ahead=upstream.get("ahead"),
        upstream_behind=upstream.get("behind"),
        ci_head_matches=ci.get("head_matches"),
        ci_status=ci.get("status"),
        ci_conclusion=ci.get("conclusion"),
    )
    effective = bind_current_release_authority(
        legacy_effective,
        root=ROOT,
        expected_commit=head_sha,
    )

    if not CHECKLIST.exists():
        failures.append("missing docs/V1_5_MERGE_READINESS_CHECKLIST.md")
    if header_status not in ALLOWED_STATES:
        failures.append(f"invalid checklist header status: {header_status}")
    if final_state not in ALLOWED_STATES:
        failures.append(f"invalid checklist final state: {final_state}")
    if header_status != final_state:
        failures.append(f"header status and final state disagree: {header_status} != {final_state}")
    if header_status in READY_STATES and unchecked:
        failures.append(f"ready-like status cannot have unchecked checklist items: {len(unchecked)}")
    if header_status == "NOT_READY" and not unchecked:
        failures.append("NOT_READY checklist should expose at least one unchecked blocker")
    if not required:
        failures.append("READY_TO_MERGE required-condition block is missing")
    if args.require_clean:
        if status_entries:
            failures.append(f"working tree is not clean: {len(status_entries)} entries")
    if args.require_green_ci:
        if not green_ci:
            failures.append(f"current HEAD lacks completed successful CI evidence: {ci}")
    if args.require_ready_to_merge:
        if not effective["promotion_ready"]:
            failures.append(
                "current authority is not promotion-ready: "
                f"{effective['promotion_blocking_reasons']}"
            )

    output = {
        "ok": not failures,
        "operation": "merge_readiness_status_smoke",
        "release_state": {
            **effective,
            "allowed_states": sorted(ALLOWED_STATES),
        },
        "branch": branch,
        "head_sha": head_sha,
        "upstream_sync": upstream,
        "working_tree_entries": len(status_entries),
        "ci": ci,
        "blockers": {
            "unchecked_count": len(unchecked),
            "unchecked_items": unchecked[:20],
            "final_required_conditions": required,
        },
        "strict": {
            "require_ready_to_merge": args.require_ready_to_merge,
            "require_clean": args.require_clean,
            "require_green_ci": args.require_green_ci,
        },
        "safety": {
            "read_only": True,
            "ledger_mutated": False,
            "live_execution_performed": False,
            "token_omitted": True,
        },
        "failures": failures,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
