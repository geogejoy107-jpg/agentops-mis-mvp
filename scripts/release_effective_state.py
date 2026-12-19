#!/usr/bin/env python3
"""Build historical v1.5 merge-readiness evidence from observed facts.

This module intentionally performs no filesystem, git, environment, or network
access.  Callers are responsible for collecting observations and passing them
to :func:`build_legacy_merge_readiness_state`, then binding that packet through
``current_release_authority.bind_current_release_authority`` before making any
current promotion or release decision.
"""
from __future__ import annotations

from typing import Any


READY_TO_MERGE = "READY_TO_MERGE"
NOT_READY = "NOT_READY"

REQUIREMENT_KEYS = (
    "declared_release_status_ready",
    "declared_final_state_ready",
    "unchecked_count_zero",
    "working_tree_clean",
    "upstream_synchronized",
    "ci_head_matches",
    "ci_completed",
    "ci_successful",
)


def _is_exact_zero(value: object) -> bool:
    """Reject booleans and other values that only compare equal to integer zero."""

    return type(value) is int and value == 0


def build_legacy_merge_readiness_state(
    *,
    declared_release_status: str,
    declared_final_state: str,
    unchecked_count: int,
    working_tree_entries: int,
    upstream_ahead: int | None,
    upstream_behind: int | None,
    ci_head_matches: bool | None,
    ci_status: str | None,
    ci_conclusion: str | None,
) -> dict[str, Any]:
    """Return the preserved fail-closed v2 legacy merge-readiness packet.

    ``READY_TO_MERGE`` is effective only when both declared states are ready and
    every local, upstream, and exact-head CI observation is affirmative.
    Missing or non-canonical observations remain visible under ``observed`` and
    make the effective state ``NOT_READY``.
    """

    requirements = {
        "declared_release_status_ready": declared_release_status == READY_TO_MERGE,
        "declared_final_state_ready": declared_final_state == READY_TO_MERGE,
        "unchecked_count_zero": _is_exact_zero(unchecked_count),
        "working_tree_clean": _is_exact_zero(working_tree_entries),
        "upstream_synchronized": (
            _is_exact_zero(upstream_ahead) and _is_exact_zero(upstream_behind)
        ),
        "ci_head_matches": ci_head_matches is True,
        "ci_completed": ci_status == "completed",
        "ci_successful": ci_conclusion == "success",
    }
    blocking_reasons = [
        requirement for requirement in REQUIREMENT_KEYS if not requirements[requirement]
    ]
    eligible = not blocking_reasons
    effective_state = READY_TO_MERGE if eligible else NOT_READY

    return {
        "schema_version": 2,
        "declared_state": {
            "release_status": declared_release_status,
            "final_state": declared_final_state,
        },
        "effective_state": effective_state,
        "release_status": effective_state,
        "final_state": effective_state,
        "eligible": eligible,
        "ready_to_merge": eligible,
        "requirements": requirements,
        "blocking_reasons": blocking_reasons,
        "observed": {
            "unchecked_count": unchecked_count,
            "working_tree_entries": working_tree_entries,
            "upstream": {
                "ahead": upstream_ahead,
                "behind": upstream_behind,
            },
            "ci": {
                "head_matches": ci_head_matches,
                "status": ci_status,
                "conclusion": ci_conclusion,
            },
        },
    }


__all__ = [
    "NOT_READY",
    "READY_TO_MERGE",
    "REQUIREMENT_KEYS",
    "build_legacy_merge_readiness_state",
]
