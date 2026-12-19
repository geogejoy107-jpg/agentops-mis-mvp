#!/usr/bin/env python3
"""Exercise the pure effective-release-state helper's fail-closed contract."""
from __future__ import annotations

import json
from typing import Any

import release_effective_state

from release_effective_state import (
    NOT_READY,
    READY_TO_MERGE,
    REQUIREMENT_KEYS,
    build_legacy_merge_readiness_state,
)


TOP_LEVEL_KEYS = {
    "schema_version",
    "declared_state",
    "effective_state",
    "release_status",
    "final_state",
    "eligible",
    "ready_to_merge",
    "requirements",
    "blocking_reasons",
    "observed",
}

ALL_GREEN: dict[str, Any] = {
    "declared_release_status": READY_TO_MERGE,
    "declared_final_state": READY_TO_MERGE,
    "unchecked_count": 0,
    "working_tree_entries": 0,
    "upstream_ahead": 0,
    "upstream_behind": 0,
    "ci_head_matches": True,
    "ci_status": "completed",
    "ci_conclusion": "success",
}


CASES: tuple[tuple[str, dict[str, Any], list[str]], ...] = (
    (
        "declared_not_ready",
        {
            "declared_release_status": NOT_READY,
            "declared_final_state": NOT_READY,
        },
        ["declared_release_status_ready", "declared_final_state_ready"],
    ),
    (
        "declared_state_mismatch",
        {"declared_final_state": NOT_READY},
        ["declared_final_state_ready"],
    ),
    ("unchecked_item", {"unchecked_count": 1}, ["unchecked_count_zero"]),
    ("dirty_working_tree", {"working_tree_entries": 2}, ["working_tree_clean"]),
    (
        "no_upstream",
        {"upstream_ahead": None, "upstream_behind": None},
        ["upstream_synchronized"],
    ),
    ("ahead_of_upstream", {"upstream_ahead": 1}, ["upstream_synchronized"]),
    ("behind_upstream", {"upstream_behind": 1}, ["upstream_synchronized"]),
    (
        "ci_absent",
        {"ci_head_matches": None, "ci_status": None, "ci_conclusion": None},
        ["ci_head_matches", "ci_completed", "ci_successful"],
    ),
    (
        "ci_in_progress",
        {"ci_status": "in_progress", "ci_conclusion": None},
        ["ci_completed", "ci_successful"],
    ),
    ("ci_failed", {"ci_conclusion": "failure"}, ["ci_successful"]),
    ("ci_wrong_head", {"ci_head_matches": False}, ["ci_head_matches"]),
    ("all_green", {}, []),
)


def require(condition: bool, message: str, failures: list[str]) -> None:
    if not condition:
        failures.append(message)


def main() -> int:
    failures: list[str] = []
    case_results: list[dict[str, Any]] = []

    require(
        list(REQUIREMENT_KEYS)
        == [
            "declared_release_status_ready",
            "declared_final_state_ready",
            "unchecked_count_zero",
            "working_tree_clean",
            "upstream_synchronized",
            "ci_head_matches",
            "ci_completed",
            "ci_successful",
        ],
        "exported requirement order changed",
        failures,
    )

    for name, overrides, expected_blockers in CASES:
        inputs = {**ALL_GREEN, **overrides}
        packet = build_legacy_merge_readiness_state(**inputs)
        expected_ready = not expected_blockers
        expected_effective_state = READY_TO_MERGE if expected_ready else NOT_READY

        require(set(packet) == TOP_LEVEL_KEYS, f"{name}: top-level shape mismatch", failures)
        require(packet["schema_version"] == 2, f"{name}: schema version mismatch", failures)
        require(
            packet["declared_state"]
            == {
                "release_status": inputs["declared_release_status"],
                "final_state": inputs["declared_final_state"],
            },
            f"{name}: declared state mismatch",
            failures,
        )
        require(
            list(packet["requirements"]) == list(REQUIREMENT_KEYS),
            f"{name}: requirement order mismatch",
            failures,
        )
        require(
            packet["blocking_reasons"] == expected_blockers,
            f"{name}: blocker mismatch: {packet['blocking_reasons']}",
            failures,
        )
        require(
            packet["effective_state"] == expected_effective_state,
            f"{name}: effective state mismatch",
            failures,
        )
        require(
            packet["release_status"] == expected_effective_state,
            f"{name}: unqualified release status mismatch",
            failures,
        )
        require(
            packet["final_state"] == expected_effective_state,
            f"{name}: unqualified final state mismatch",
            failures,
        )
        require(packet["eligible"] is expected_ready, f"{name}: eligible mismatch", failures)
        require(
            packet["ready_to_merge"] is expected_ready,
            f"{name}: ready_to_merge mismatch",
            failures,
        )
        require(
            packet["observed"]
            == {
                "unchecked_count": inputs["unchecked_count"],
                "working_tree_entries": inputs["working_tree_entries"],
                "upstream": {
                    "ahead": inputs["upstream_ahead"],
                    "behind": inputs["upstream_behind"],
                },
                "ci": {
                    "head_matches": inputs["ci_head_matches"],
                    "status": inputs["ci_status"],
                    "conclusion": inputs["ci_conclusion"],
                },
            },
            f"{name}: observations changed",
            failures,
        )
        require(
            packet == build_legacy_merge_readiness_state(**inputs),
            f"{name}: helper output is not deterministic",
            failures,
        )

        case_results.append(
            {
                "name": name,
                "effective_state": packet["effective_state"],
                "blocking_reasons": packet["blocking_reasons"],
            }
        )

    first_packet = build_legacy_merge_readiness_state(**ALL_GREEN)
    first_packet["requirements"]["working_tree_clean"] = False
    require(
        build_legacy_merge_readiness_state(**ALL_GREEN)["requirements"]["working_tree_clean"] is True,
        "helper reused a mutable requirements object across calls",
        failures,
    )
    wire_packet = json.loads(
        json.dumps(
            {"legacy_merge_readiness": build_legacy_merge_readiness_state(**ALL_GREEN)}
        )
    )
    require(
        list(wire_packet["legacy_merge_readiness"]["requirements"])
        == list(REQUIREMENT_KEYS),
        "requirements wire order changed",
        failures,
    )
    require(
        not hasattr(release_effective_state, "build_release_effective_state"),
        "unqualified release-state builder remains exported",
        failures,
    )

    output = {
        "ok": not failures,
        "operation": "legacy_merge_readiness_state_smoke",
        "schema_version": 2,
        "requirement_order": list(REQUIREMENT_KEYS),
        "case_count": len(CASES),
        "cases": case_results,
        "failure_count": len(failures),
        "failures": failures,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
