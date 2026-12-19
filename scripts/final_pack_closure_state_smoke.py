#!/usr/bin/env python3
"""Exercise Final Pack closure-state fixtures and conservative current defaults."""
from __future__ import annotations

import argparse
import copy
import json
import re
from typing import Any, Callable

from final_pack_closure_state import (
    BLOCKED_EXTERNALLY,
    COMMIT_KEYS,
    COMPLETE,
    DEFECT_KEYS,
    EXTERNAL_FLAG_KEYS,
    EXTERNAL_REQUIREMENT_KEYS,
    FAILED,
    FINAL_PACK_CONDITION_BINDINGS,
    INTERNAL_FLAG_KEYS,
    INTERNAL_REQUIREMENT_KEYS,
    LINEAGE_OBSERVATION_KEYS,
    MAX_DEFECT_COUNT,
    NOT_RELEASED,
    RECEIPT_REQUIREMENT_KEYS,
    REQUIREMENT_GROUP_ORDER,
    build_final_pack_closure_state,
)


COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
SECRET_PATTERNS = (
    re.compile(r"authorization\s*:", re.IGNORECASE),
    re.compile(r"bearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9._~+/=-]{8,}\b", re.IGNORECASE),
    re.compile(r"\bntn_[A-Za-z0-9._~+/=-]{8,}\b"),
    re.compile(r"\bagt(?:ok|sess)_[A-Za-z0-9._~+/=-]{8,}\b"),
    re.compile(
        r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b"
        r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
    ),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
)
EXPECTED_INTERNAL_REQUIREMENT_KEYS = (
    "internal_observation_shape_valid",
    "platform_complete",
    "research_implementation_complete",
    "career_implementation_complete",
    "quant_implementation_complete",
    "migrations_and_rollback_pass",
    "security_review_pass",
    "concurrency_and_recovery_pass",
    "no_production_placeholders",
    "docs_and_operations_complete",
    "mis_dogfood_ledger_verified",
    "defect_counts_shape_valid",
    "defect_counts_type_valid",
    "no_open_p0_p1_p2_defects",
    "p3_disposition_shape_valid",
    "p3_documented_and_explicitly_accepted",
    "commit_observation_shape_valid",
    "integration_commit_valid",
    "integration_test_commit_matches_integration",
)
EXPECTED_EXTERNAL_REQUIREMENT_KEYS = (
    "external_observation_shape_valid",
    "external_observation_types_valid",
    "research_line_complete",
    "career_line_complete",
    "quant_line_complete",
    "real_integration_tests_pass",
    "final_pr_mergeable",
    "deployment_readback_verified",
    "main_commit_valid",
    "lineage_observation_shape_valid",
    "lineage_observation_type_valid",
    "integration_to_main_lineage_readback_verified",
    "main_test_commit_matches_main",
    "deployment_commit_matches_main",
    "external_stage_consistency_valid",
)
EXPECTED_RECEIPT_REQUIREMENT_KEYS = (
    "receipt_observation_shape_valid",
    "receipt_stage_consistency_valid",
    "final_release_receipt_verified",
    "receipt_commit_matches_main",
)
EXPECTED_FINAL_PACK_CONDITION_BINDINGS = (
    ("PLATFORM_COMPLETE", ("internal", "platform_complete")),
    ("RESEARCH_LINE_COMPLETE", ("external", "research_line_complete")),
    ("CAREER_LINE_COMPLETE", ("external", "career_line_complete")),
    ("QUANT_LINE_COMPLETE", ("external", "quant_line_complete")),
    (
        "REAL_INTEGRATION_TESTS_PASS",
        ("external", "real_integration_tests_pass"),
    ),
    (
        "MIGRATIONS_AND_ROLLBACK_PASS",
        ("internal", "migrations_and_rollback_pass"),
    ),
    ("SECURITY_REVIEW_PASS", ("internal", "security_review_pass")),
    (
        "CONCURRENCY_AND_RECOVERY_PASS",
        ("internal", "concurrency_and_recovery_pass"),
    ),
    (
        "NO_PRODUCTION_PLACEHOLDERS",
        ("internal", "no_production_placeholders"),
    ),
    (
        "NO_OPEN_P0_P1_P2_DEFECTS",
        ("internal", "no_open_p0_p1_p2_defects"),
    ),
    (
        "DOCS_AND_OPERATIONS_COMPLETE",
        ("internal", "docs_and_operations_complete"),
    ),
    (
        "MIS_DOGFOOD_LEDGER_VERIFIED",
        ("internal", "mis_dogfood_ledger_verified"),
    ),
    (
        "FINAL_RELEASE_RECEIPT_VERIFIED",
        ("receipt", "final_release_receipt_verified"),
    ),
    ("FINAL_PR_MERGEABLE", ("external", "final_pr_mergeable")),
)


class EqualitySpoof:
    """Object that compares equal to strings but is not an exact string."""

    def __eq__(self, other: object) -> bool:
        return True


class RaisingEq:
    """Object whose equality operator must never be reached by exact-type gates."""

    def __eq__(self, other: object) -> bool:
        raise RuntimeError("unexpected equality comparison")


def all_green() -> dict[str, Any]:
    return {
        "declared_final_state": COMPLETE,
        "internal_observations": {key: True for key in INTERNAL_FLAG_KEYS},
        "external_observations": {key: True for key in EXTERNAL_FLAG_KEYS},
        "defect_counts": {key: 0 for key in DEFECT_KEYS},
        "p3_disposition": {
            "documented": False,
            "explicitly_accepted": False,
        },
        "commits": {
            "integration": COMMIT_A,
            "integration_test": COMMIT_A,
            "main": COMMIT_B,
            "main_test": COMMIT_B,
            "deployment": COMMIT_B,
            "receipt": COMMIT_B,
        },
        "lineage_observations": {
            "source": "github_readback",
            "relation": "squash_merge",
            "reference_id": "integration-main-readback",
            "verification_hash": "e" * 64,
            "verified": True,
        },
        "receipt_observations": {"verified": True},
        "external_blockers": [],
        "failed_decision_reference": None,
        "failure_reason": None,
    }


def current_defaults() -> dict[str, Any]:
    return {
        "declared_final_state": None,
        "internal_observations": {key: False for key in INTERNAL_FLAG_KEYS},
        "external_observations": {key: False for key in EXTERNAL_FLAG_KEYS},
        "defect_counts": {key: None for key in DEFECT_KEYS},
        "p3_disposition": {
            "documented": False,
            "explicitly_accepted": False,
        },
        "commits": {key: None for key in COMMIT_KEYS},
        "lineage_observations": {
            "source": None,
            "relation": None,
            "reference_id": None,
            "verification_hash": None,
            "verified": False,
        },
        "receipt_observations": {"verified": False},
        "external_blockers": [],
        "failed_decision_reference": None,
        "failure_reason": None,
    }


def packet(inputs: dict[str, Any]) -> dict[str, Any]:
    return build_final_pack_closure_state(**inputs)


def require(condition: bool, message: str, failures: list[str]) -> None:
    if not condition:
        failures.append(message)


def valid_blocker(
    open_keys: list[str], *, category: str = "gpu_capacity"
) -> dict[str, Any]:
    return {
        "id": "external-resource-gate",
        "category": category,
        "description": "One governed external resource remains unavailable.",
        "recovery_action": "Provide the resource, then rerun governed acceptance.",
        "code_resolvable": False,
        "open_external_requirements": open_keys,
        "evidence_reference": {
            "source": "agentops_mis",
            "reference_id": "external-gate-readback",
            "verification_hash": "c" * 64,
            "verified": True,
        },
    }


def mutate_internal_shape(inputs: dict[str, Any]) -> None:
    inputs["internal_observations"]["unexpected"] = True


def mutate_defect_shape(inputs: dict[str, Any]) -> None:
    inputs["defect_counts"].pop("p2")


def mutate_open_defect(inputs: dict[str, Any]) -> None:
    inputs["defect_counts"]["p1"] = 1


def mutate_defect_type(inputs: dict[str, Any]) -> None:
    inputs["defect_counts"]["p3"] = -1


def mutate_p3_disposition_shape(inputs: dict[str, Any]) -> None:
    inputs["p3_disposition"]["documented"] = "true"


def mutate_p3_unaccepted(inputs: dict[str, Any]) -> None:
    inputs["defect_counts"]["p3"] = 1


def mutate_commit_shape(inputs: dict[str, Any]) -> None:
    inputs["commits"].pop("receipt")


def mutate_integration_commit(inputs: dict[str, Any]) -> None:
    inputs["commits"]["integration"] = COMMIT_A.upper()


def mutate_integration_test_commit(inputs: dict[str, Any]) -> None:
    inputs["commits"]["integration_test"] = COMMIT_B


def mutate_main_commit(inputs: dict[str, Any]) -> None:
    inputs["commits"]["main"] = COMMIT_B.upper()


def mutate_main_test_commit(inputs: dict[str, Any]) -> None:
    inputs["commits"]["main_test"] = COMMIT_A


def mutate_lineage_shape(inputs: dict[str, Any]) -> None:
    inputs["lineage_observations"]["unexpected"] = True


def mutate_lineage_verified(inputs: dict[str, Any]) -> None:
    inputs["lineage_observations"] = {
        "source": None,
        "relation": None,
        "reference_id": None,
        "verification_hash": None,
        "verified": False,
    }


def mutate_lineage_type(inputs: dict[str, Any]) -> None:
    inputs["lineage_observations"]["verified"] = 1


def mutate_external_shape(inputs: dict[str, Any]) -> None:
    inputs["external_observations"]["unexpected"] = True


def mutate_external_type(inputs: dict[str, Any]) -> None:
    inputs["external_observations"]["research_line_complete"] = 1


def mutate_external_stage(inputs: dict[str, Any]) -> None:
    inputs["external_observations"]["research_line_complete"] = False


def mutate_deployment_commit(inputs: dict[str, Any]) -> None:
    inputs["commits"]["deployment"] = COMMIT_A


def mutate_receipt_shape(inputs: dict[str, Any]) -> None:
    inputs["receipt_observations"]["unexpected"] = True


def mutate_receipt_stage(inputs: dict[str, Any]) -> None:
    inputs["receipt_observations"]["verified"] = 1


def mutate_premature_receipt(inputs: dict[str, Any]) -> None:
    inputs["receipt_observations"]["verified"] = True
    inputs["commits"]["receipt"] = COMMIT_A


def mutate_receipt_verified(inputs: dict[str, Any]) -> None:
    inputs["receipt_observations"]["verified"] = False


def mutate_receipt_commit(inputs: dict[str, Any]) -> None:
    inputs["commits"]["receipt"] = COMMIT_A


def fixture_requirement_mutators() -> list[tuple[str, Callable[[dict[str, Any]], None]]]:
    mutators: list[tuple[str, Callable[[dict[str, Any]], None]]] = [
        ("internal_observation_shape_valid", mutate_internal_shape),
    ]
    for key in INTERNAL_FLAG_KEYS:
        mutators.append((key, lambda inputs, key=key: inputs["internal_observations"].__setitem__(key, False)))
    mutators.extend(
        [
            ("defect_counts_shape_valid", mutate_defect_shape),
            ("defect_counts_type_valid", mutate_defect_type),
            ("no_open_p0_p1_p2_defects", mutate_open_defect),
            ("p3_disposition_shape_valid", mutate_p3_disposition_shape),
            (
                "p3_documented_and_explicitly_accepted",
                mutate_p3_unaccepted,
            ),
            ("commit_observation_shape_valid", mutate_commit_shape),
            ("integration_commit_valid", mutate_integration_commit),
            (
                "integration_test_commit_matches_integration",
                mutate_integration_test_commit,
            ),
            ("external_observation_shape_valid", mutate_external_shape),
            ("external_observation_types_valid", mutate_external_type),
        ]
    )
    for key in EXTERNAL_FLAG_KEYS:
        mutators.append((key, lambda inputs, key=key: inputs["external_observations"].__setitem__(key, False)))
    mutators.extend(
        [
            ("main_commit_valid", mutate_main_commit),
            ("lineage_observation_shape_valid", mutate_lineage_shape),
            ("lineage_observation_type_valid", mutate_lineage_type),
            (
                "integration_to_main_lineage_readback_verified",
                mutate_lineage_verified,
            ),
            ("main_test_commit_matches_main", mutate_main_test_commit),
            ("deployment_commit_matches_main", mutate_deployment_commit),
            ("external_stage_consistency_valid", mutate_external_stage),
            ("receipt_observation_shape_valid", mutate_receipt_shape),
            ("receipt_stage_consistency_valid", mutate_receipt_stage),
            ("final_release_receipt_verified", mutate_receipt_verified),
            ("receipt_commit_matches_main", mutate_receipt_commit),
        ]
    )
    return mutators


def exercise_fixtures(failures: list[str]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    green = packet(all_green())
    require(green["final_state"] is None, "pure preflight must never attain COMPLETE", failures)
    require(green["candidate_state"] == NOT_RELEASED, "pure preflight candidate state mismatch", failures)
    require(green["receipt_issuance_eligible"] is True, "all-green issuance not eligible", failures)
    require(green["complete_eligible"] is True, "all-green completion not eligible", failures)
    require(green["preflight_target_eligible"] is True, "all-green target not eligible", failures)
    require(
        green["blocking_reasons"] == ["governed_final_state_authority_required"],
        "all-green preflight must retain authority blocker",
        failures,
    )
    require(green["authority"]["attained"] is False, "pure preflight claimed authority", failures)
    require(
        green["requirement_group_order"] == list(REQUIREMENT_GROUP_ORDER),
        "requirement group order changed",
        failures,
    )
    require(
        tuple(INTERNAL_REQUIREMENT_KEYS) == EXPECTED_INTERNAL_REQUIREMENT_KEYS
        and tuple(green["requirements"]["internal"])
        == EXPECTED_INTERNAL_REQUIREMENT_KEYS,
        "internal requirement order changed",
        failures,
    )
    require(
        tuple(EXTERNAL_REQUIREMENT_KEYS) == EXPECTED_EXTERNAL_REQUIREMENT_KEYS
        and tuple(green["requirements"]["external"])
        == EXPECTED_EXTERNAL_REQUIREMENT_KEYS,
        "external requirement order changed",
        failures,
    )
    require(
        tuple(RECEIPT_REQUIREMENT_KEYS) == EXPECTED_RECEIPT_REQUIREMENT_KEYS
        and tuple(green["requirements"]["receipt"])
        == EXPECTED_RECEIPT_REQUIREMENT_KEYS,
        "receipt requirement order changed",
        failures,
    )
    require(
        tuple(FINAL_PACK_CONDITION_BINDINGS)
        == EXPECTED_FINAL_PACK_CONDITION_BINDINGS,
        "authoritative Final Pack condition bindings changed",
        failures,
    )
    require(
        tuple(green["final_pack_conditions"])
        == tuple(name for name, _ in EXPECTED_FINAL_PACK_CONDITION_BINDINGS),
        "authoritative Final Pack condition output order changed",
        failures,
    )
    for name, (group, requirement) in EXPECTED_FINAL_PACK_CONDITION_BINDINGS:
        require(
            green["final_pack_conditions"][name]
            == {
                "group": group,
                "requirement": requirement,
                "satisfied": green["requirements"][group][requirement],
            },
            f"authoritative Final Pack condition binding changed: {name}",
            failures,
        )
    results.append({"name": "all_green_complete_eligible_only", "pass": green["complete_eligible"] is True})

    pre_receipt = all_green()
    pre_receipt["receipt_observations"]["verified"] = False
    pre_receipt["commits"]["receipt"] = None
    pre_receipt_packet = packet(pre_receipt)
    require(pre_receipt_packet["receipt_issuance_eligible"] is True, "pre-receipt issuance should be eligible", failures)
    require(pre_receipt_packet["complete_eligible"] is False, "pre-receipt completion must be false", failures)
    require(pre_receipt_packet["final_state"] is None, "pre-receipt final state must be null", failures)
    require(pre_receipt_packet["candidate_state"] == NOT_RELEASED, "pre-receipt candidate must remain NOT_RELEASED", failures)
    require(
        pre_receipt_packet["eligibility"]["complete"]["blocking_reasons"]
        == ["final_release_receipt_verified", "receipt_commit_matches_main"],
        "pre-receipt blocker order mismatch",
        failures,
    )
    results.append({"name": "receipt_two_stage", "pass": pre_receipt_packet["receipt_issuance_eligible"] is True})

    expected_order = [
        *EXPECTED_INTERNAL_REQUIREMENT_KEYS,
        *EXPECTED_EXTERNAL_REQUIREMENT_KEYS,
        *EXPECTED_RECEIPT_REQUIREMENT_KEYS,
    ]
    mutators = fixture_requirement_mutators()
    require([name for name, _ in mutators] == expected_order, "fixture mutator order does not cover every requirement", failures)
    for name, mutate in mutators:
        inputs = all_green()
        mutate(inputs)
        result = packet(inputs)
        group = next(group for group in REQUIREMENT_GROUP_ORDER if name in result["requirements"][group])
        require(result["requirements"][group][name] is False, f"{name}: requirement did not fail", failures)
        require(result["complete_eligible"] is False, f"{name}: completion remained eligible", failures)
        require(result["final_state"] is None, f"{name}: final state must be null", failures)
        require(name in result["eligibility"]["complete"]["blocking_reasons"], f"{name}: blocker missing", failures)
    results.append({"name": "every_requirement_false", "pass": len(mutators) == len(expected_order)})

    for key in INTERNAL_FLAG_KEYS:
        inputs = all_green()
        inputs["internal_observations"][key] = 1
        require(packet(inputs)["requirements"]["internal"][key] is False, f"{key}: integer one bypassed strict bool", failures)
    for key in EXTERNAL_FLAG_KEYS:
        inputs = all_green()
        inputs["external_observations"][key] = "true"
        require(packet(inputs)["requirements"]["external"][key] is False, f"{key}: string true bypassed strict bool", failures)
    for key in DEFECT_KEYS:
        inputs = all_green()
        inputs["defect_counts"][key] = False
        require(packet(inputs)["requirements"]["internal"]["no_open_p0_p1_p2_defects"] is False, f"{key}: bool bypassed exact int zero", failures)
    lineage_type = all_green()
    lineage_type["lineage_observations"]["verified"] = 1
    require(
        packet(lineage_type)["requirements"]["external"]
        ["lineage_observation_type_valid"]
        is False,
        "integer one bypassed lineage exact types",
        failures,
    )
    p3_accepted = all_green()
    p3_accepted["defect_counts"]["p3"] = 2
    p3_accepted["p3_disposition"] = {
        "documented": True,
        "explicitly_accepted": True,
    }
    require(
        packet(p3_accepted)["requirements"]["internal"]
        ["p3_documented_and_explicitly_accepted"]
        is True,
        "documented and explicitly accepted P3 did not qualify",
        failures,
    )
    p3_variants = (
        ("negative", -1, True, True, "defect_counts_type_valid"),
        (
            "oversized",
            10**5000,
            True,
            True,
            "defect_counts_type_valid",
        ),
        ("boolean", False, True, True, "defect_counts_type_valid"),
        ("string", "0", True, True, "defect_counts_type_valid"),
        (
            "undocumented",
            1,
            False,
            True,
            "p3_documented_and_explicitly_accepted",
        ),
        (
            "unaccepted",
            1,
            True,
            False,
            "p3_documented_and_explicitly_accepted",
        ),
        ("disposition_type", 1, 1, True, "p3_disposition_shape_valid"),
    )
    for name, count, documented, accepted, requirement in p3_variants:
        inputs = all_green()
        inputs["defect_counts"]["p3"] = count
        inputs["p3_disposition"] = {
            "documented": documented,
            "explicitly_accepted": accepted,
        }
        result = packet(inputs)
        require(
            result["requirements"]["internal"][requirement] is False,
            f"P3 variant {name} bypassed {requirement}",
            failures,
        )
        require(result["complete_eligible"] is False, f"P3 variant {name} remained complete-eligible", failures)
        if name == "oversized":
            require(
                result["observed"]["defect_counts"]["p3"] is None,
                "oversized defect count leaked into JSON output",
                failures,
            )
            json.dumps(result, sort_keys=True)
    require(MAX_DEFECT_COUNT == 2**31 - 1, "unexpected defect-count bound", failures)
    results.append({"name": "strict_type_deception", "pass": True})

    commit_requirements = {
        "integration": ("internal", "integration_commit_valid"),
        "integration_test": (
            "internal",
            "integration_test_commit_matches_integration",
        ),
        "main": ("external", "main_commit_valid"),
        "main_test": ("external", "main_test_commit_matches_main"),
        "deployment": ("external", "deployment_commit_matches_main"),
        "receipt": ("receipt", "receipt_commit_matches_main"),
    }
    malformed_commit_values: tuple[tuple[str, object], ...] = (
        ("short", "a" * 39),
        ("uppercase", "A" * 40),
        ("non_hex", "g" * 40),
        ("whitespace", " " + COMMIT_A),
        ("boolean", True),
    )
    for commit_key in COMMIT_KEYS:
        group, requirement = commit_requirements[commit_key]
        for case_name, value in malformed_commit_values:
            inputs = all_green()
            inputs["commits"][commit_key] = value
            result = packet(inputs)
            require(
                result["requirements"][group][requirement] is False,
                f"{commit_key}_{case_name}: malformed commit bypassed {requirement}",
                failures,
            )
            require(
                result["complete_eligible"] is False,
                f"{commit_key}_{case_name}: completion remained eligible",
                failures,
            )
    results.append({"name": "malformed_commit_identities", "pass": True})

    lineage_variants: tuple[
        tuple[str, Callable[[dict[str, Any]], None]], ...
    ] = (
        (
            "source",
            lambda data: data["lineage_observations"].__setitem__(
                "source", "caller"
            ),
        ),
        (
            "relation",
            lambda data: data["lineage_observations"].__setitem__(
                "relation", "claimed"
            ),
        ),
        (
            "source_relation",
            lambda data: data["lineage_observations"].update(
                {"source": "git_readback", "relation": "squash_merge"}
            ),
        ),
        (
            "reference",
            lambda data: data["lineage_observations"].__setitem__(
                "reference_id", ""
            ),
        ),
        (
            "hash",
            lambda data: data["lineage_observations"].__setitem__(
                "verification_hash", "E" * 64
            ),
        ),
        (
            "verified_type",
            lambda data: data["lineage_observations"].__setitem__(
                "verified", 1
            ),
        ),
        (
            "same_commit_mismatch",
            lambda data: data["lineage_observations"].__setitem__(
                "relation", "same_commit"
            ),
        ),
    )
    for name, mutate in lineage_variants:
        inputs = all_green()
        mutate(inputs)
        result = packet(inputs)
        require(
            result["requirements"]["external"]
            ["integration_to_main_lineage_readback_verified"]
            is False,
            f"lineage variant {name} bypassed readback claim",
            failures,
        )
        require(
            result["complete_eligible"] is False,
            f"lineage variant {name} remained complete-eligible",
            failures,
        )

    same_commit_lineage = all_green()
    for key in ("main", "main_test", "deployment", "receipt"):
        same_commit_lineage["commits"][key] = COMMIT_A
    same_commit_lineage["lineage_observations"].update(
        {"source": "git_readback", "relation": "same_commit"}
    )
    require(
        packet(same_commit_lineage)["complete_eligible"] is True,
        "exact same-commit Git lineage did not qualify",
        failures,
    )
    results.append({"name": "lineage_reference_contract", "pass": True})

    blocked_inputs = all_green()
    blocked_inputs["declared_final_state"] = BLOCKED_EXTERNALLY
    blocked_inputs["external_observations"]["research_line_complete"] = False
    blocked_inputs["external_observations"]["real_integration_tests_pass"] = False
    blocked_inputs["external_observations"]["final_pr_mergeable"] = False
    blocked_inputs["external_observations"]["deployment_readback_verified"] = False
    blocked_inputs["commits"]["main"] = None
    blocked_inputs["commits"]["main_test"] = None
    blocked_inputs["commits"]["deployment"] = None
    blocked_inputs["commits"]["receipt"] = None
    blocked_inputs["lineage_observations"] = {
        "source": None,
        "relation": None,
        "reference_id": None,
        "verification_hash": None,
        "verified": False,
    }
    blocked_inputs["receipt_observations"]["verified"] = False
    open_keys = [
        "research_line_complete",
        "real_integration_tests_pass",
        "final_pr_mergeable",
        "deployment_readback_verified",
        "main_commit_valid",
        "integration_to_main_lineage_readback_verified",
        "main_test_commit_matches_main",
        "deployment_commit_matches_main",
    ]
    blocked_inputs["external_blockers"] = [valid_blocker(open_keys)]
    blocked = packet(blocked_inputs)
    require(blocked["final_state"] is None, "pure preflight must not attain BLOCKED_EXTERNALLY", failures)
    require(blocked["blocked_externally_eligible"] is True, "blocked eligibility false", failures)
    require(blocked["preflight_target_eligible"] is True, "blocked target preflight not eligible", failures)
    require(
        blocked["eligibility"]["blocked_externally"]["blocking_reasons"] == [],
        "receipt absence leaked into external eligibility blockers",
        failures,
    )
    require(
        blocked["blocking_reasons"] == ["governed_final_state_authority_required"],
        "blocked target did not retain authority blocker",
        failures,
    )
    require(blocked["complete_eligible"] is False, "externally blocked fixture cannot be complete", failures)

    inconsistent_stage = copy.deepcopy(blocked_inputs)
    inconsistent_stage["commits"]["main"] = COMMIT_B
    inconsistent_packet = packet(inconsistent_stage)
    require(
        inconsistent_packet["requirements"]["external"]
        ["external_stage_consistency_valid"]
        is False,
        "pre-merge blocker accepted a populated main release commit",
        failures,
    )
    require(
        "external_stage_consistency_valid"
        in inconsistent_packet["eligibility"]["blocked_externally"]
        ["blocking_reasons"],
        "pre-merge chronology violation was not a blocked-state veto",
        failures,
    )

    inconsistent_downstream = copy.deepcopy(blocked_inputs)
    inconsistent_downstream["external_observations"][
        "real_integration_tests_pass"
    ] = True
    downstream_packet = packet(inconsistent_downstream)
    require(
        downstream_packet["requirements"]["external"]
        ["external_stage_consistency_valid"]
        is False,
        "incomplete domain line accepted downstream real-integration success",
        failures,
    )

    blocker_variants: list[tuple[str, Callable[[dict[str, Any]], None]]] = [
        ("missing", lambda data: data.__setitem__("external_blockers", [])),
        ("multiple", lambda data: data.__setitem__("external_blockers", [valid_blocker(open_keys), valid_blocker(open_keys)])),
        ("blank_id", lambda data: data["external_blockers"][0].__setitem__("id", "")),
        ("blank_description", lambda data: data["external_blockers"][0].__setitem__("description", "")),
        ("blank_recovery", lambda data: data["external_blockers"][0].__setitem__("recovery_action", "")),
        ("resolvable", lambda data: data["external_blockers"][0].__setitem__("code_resolvable", True)),
        ("unknown_category", lambda data: data["external_blockers"][0].__setitem__("category", "arbitrary")),
        ("category_coverage", lambda data: data["external_blockers"][0].__setitem__("category", "repository_permission")),
        ("wrong_coverage", lambda data: data["external_blockers"][0].__setitem__("open_external_requirements", ["research_line_complete"])),
        (
            "coverage_type",
            lambda data: data["external_blockers"][0][
                "open_external_requirements"
            ].__setitem__(0, EqualitySpoof()),
        ),
        ("evidence_shape", lambda data: data["external_blockers"][0]["evidence_reference"].__setitem__("unexpected", True)),
        ("evidence_source", lambda data: data["external_blockers"][0]["evidence_reference"].__setitem__("source", "caller")),
        (
            "evidence_source_type",
            lambda data: data["external_blockers"][0][
                "evidence_reference"
            ].__setitem__("source", RaisingEq()),
        ),
        ("evidence_reference", lambda data: data["external_blockers"][0]["evidence_reference"].__setitem__("reference_id", "")),
        ("evidence_hash", lambda data: data["external_blockers"][0]["evidence_reference"].__setitem__("verification_hash", "C" * 64)),
        ("evidence_unverified", lambda data: data["external_blockers"][0]["evidence_reference"].__setitem__("verified", False)),
        (
            "secret",
            lambda data: data["external_blockers"][0].__setitem__(
                "description", "Bear" + "er secret-value"
            ),
        ),
        ("modern_secret", lambda data: data["external_blockers"][0].__setitem__("description", "s" + "k-proj-" + "x" * 12)),
        (
            "github_refresh_secret",
            lambda data: data["external_blockers"][0].__setitem__(
                "description", "gh" + "r_" + "A" * 24
            ),
        ),
        (
            "slack_secret",
            lambda data: data["external_blockers"][0].__setitem__(
                "description", "xo" + "xb-" + "A" * 12
            ),
        ),
        (
            "private_key_marker",
            lambda data: data["external_blockers"][0].__setitem__(
                "description", "-----BEGIN " + "PRIVATE KEY-----"
            ),
        ),
        (
            "c1_control",
            lambda data: data["external_blockers"][0].__setitem__(
                "description", "safe\u0085text"
            ),
        ),
        ("receipt_shape", mutate_receipt_shape),
        ("receipt_type", mutate_receipt_stage),
        ("premature_receipt", mutate_premature_receipt),
        ("too_long", lambda data: data["external_blockers"][0].__setitem__("recovery_action", "x" * 401)),
    ]
    for name, mutate in blocker_variants:
        inputs = copy.deepcopy(blocked_inputs)
        mutate(inputs)
        result = packet(inputs)
        require(result["blocked_externally_eligible"] is False, f"external blocker variant {name} bypassed gate", failures)
        require(result["final_state"] is None, f"external blocker variant {name} set final state", failures)
        if name in {"receipt_shape", "receipt_type", "premature_receipt"}:
            require(
                "receipt_stage_consistency_valid"
                in result["eligibility"]["blocked_externally"][
                    "blocking_reasons"
                ],
                f"external blocker variant {name} omitted receipt-stage veto",
                failures,
            )

    no_open = all_green()
    no_open["declared_final_state"] = BLOCKED_EXTERNALLY
    no_open["external_blockers"] = [valid_blocker([])]
    require(packet(no_open)["blocked_externally_eligible"] is False, "BLOCKED_EXTERNALLY allowed without an open external key", failures)

    relabeled_pr = all_green()
    relabeled_pr["declared_final_state"] = BLOCKED_EXTERNALLY
    relabeled_pr["external_observations"]["final_pr_mergeable"] = False
    relabeled_pr["external_observations"]["deployment_readback_verified"] = False
    relabeled_pr["commits"]["main"] = None
    relabeled_pr["commits"]["main_test"] = None
    relabeled_pr["commits"]["deployment"] = None
    relabeled_pr["commits"]["receipt"] = None
    relabeled_pr["lineage_observations"] = {
        "source": None,
        "relation": None,
        "reference_id": None,
        "verification_hash": None,
        "verified": False,
    }
    relabeled_pr["receipt_observations"]["verified"] = False
    relabeled_keys = [
        "final_pr_mergeable",
        "deployment_readback_verified",
        "main_commit_valid",
        "integration_to_main_lineage_readback_verified",
        "main_test_commit_matches_main",
        "deployment_commit_matches_main",
    ]
    relabeled_pr["external_blockers"] = [
        valid_blocker(relabeled_keys, category="gpu_capacity")
    ]
    relabeled_packet = packet(relabeled_pr)
    require(
        relabeled_packet["blocked_externally_eligible"] is False,
        "generic PR/deployment failure was relabeled as GPU capacity",
        failures,
    )
    require(
        "external_blocker_category_root_covered"
        in relabeled_packet["eligibility"]["blocked_externally"]["blocking_reasons"],
        "relabelled external blocker did not expose missing category root",
        failures,
    )

    repo_permission = copy.deepcopy(relabeled_pr)
    repo_permission["external_blockers"] = [
        valid_blocker(relabeled_keys, category="repository_permission")
    ]
    repo_permission["external_blockers"][0]["evidence_reference"]["source"] = "github_readback"
    require(
        packet(repo_permission)["blocked_externally_eligible"] is True,
        "repository-permission blocker with exact roots did not qualify",
        failures,
    )
    results.append({"name": "blocked_externally_eligible_only", "pass": blocked["blocked_externally_eligible"] is True})

    failed_inputs = all_green()
    failed_inputs["declared_final_state"] = FAILED
    failed_inputs["failed_decision_reference"] = {
        "source": "agentops_mis",
        "reference_id": "failed-decision-readback",
        "verification_hash": "d" * 64,
        "verified": True,
    }
    failed_inputs["failure_reason"] = "Governed terminal decision verified by readback."
    failed_packet = packet(failed_inputs)
    require(failed_packet["final_state"] is None, "pure preflight must not attain FAILED", failures)
    require(failed_packet["failed_eligible"] is True, "verified FAILED decision did not qualify", failures)
    require(failed_packet["preflight_target_eligible"] is True, "FAILED target preflight not eligible", failures)
    failed_variants: tuple[
        tuple[str, Callable[[dict[str, Any]], None]], ...
    ] = (
        (
            "missing_reference",
            lambda data: data.__setitem__("failed_decision_reference", None),
        ),
        (
            "reference_shape",
            lambda data: data["failed_decision_reference"].__setitem__(
                "unexpected", True
            ),
        ),
        (
            "reference_source",
            lambda data: data["failed_decision_reference"].__setitem__(
                "source", "caller"
            ),
        ),
        (
            "reference_source_type",
            lambda data: data["failed_decision_reference"].__setitem__(
                "source", EqualitySpoof()
            ),
        ),
        (
            "reference_id",
            lambda data: data["failed_decision_reference"].__setitem__(
                "reference_id", ""
            ),
        ),
        (
            "reference_hash",
            lambda data: data["failed_decision_reference"].__setitem__(
                "verification_hash", "D" * 64
            ),
        ),
        (
            "reference_unverified",
            lambda data: data["failed_decision_reference"].__setitem__(
                "verified", False
            ),
        ),
        ("blank_reason", lambda data: data.__setitem__("failure_reason", "")),
        (
            "long_reason",
            lambda data: data.__setitem__("failure_reason", "x" * 401),
        ),
        (
            "secret_reason",
            lambda data: data.__setitem__(
                "failure_reason", "Author" + "ization: secret-value"
            ),
        ),
        (
            "github_refresh_reason",
            lambda data: data.__setitem__(
                "failure_reason", "gh" + "r_" + "A" * 24
            ),
        ),
        (
            "c1_control_reason",
            lambda data: data.__setitem__("failure_reason", "safe\u0085text"),
        ),
    )
    for name, mutate in failed_variants:
        inputs = copy.deepcopy(failed_inputs)
        mutate(inputs)
        result = packet(inputs)
        require(result["failed_eligible"] is False, f"FAILED variant {name} bypassed gate", failures)
        require(result["final_state"] is None, f"FAILED variant {name} set final state", failures)
    results.append({"name": "explicit_failed_eligible_only", "pass": failed_packet["failed_eligible"] is True})

    unsupported = all_green()
    unsupported["declared_final_state"] = "complete"
    unsupported_packet = packet(unsupported)
    require(unsupported_packet["final_state"] is None, "unsupported declaration set final state", failures)
    require(unsupported_packet["candidate_state"] == NOT_RELEASED, "unsupported declaration changed candidate state", failures)

    deterministic_inputs = all_green()
    first = packet(deterministic_inputs)
    second = packet(deterministic_inputs)
    require(first == second, "pure helper output is not deterministic", failures)
    first["requirements"]["internal"]["platform_complete"] = False
    require(packet(deterministic_inputs)["requirements"]["internal"]["platform_complete"] is True, "helper reused mutable state", failures)
    results.append({"name": "deterministic_isolated_output", "pass": True})
    return results


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--require-final-state",
        choices=(COMPLETE, BLOCKED_EXTERNALLY, FAILED),
        help=(
            "Negative authority guard: fail because this pure preflight never "
            "attains a canonical final state."
        ),
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    failures: list[str] = []
    fixture_results = exercise_fixtures(failures)
    current = packet(current_defaults())

    require(current["final_state"] is None, "current conservative final state must be null", failures)
    require(current["candidate_state"] == NOT_RELEASED, "current candidate state must be NOT_RELEASED", failures)
    require(current["receipt_issuance_eligible"] is False, "current issuance must be ineligible", failures)
    require(current["complete_eligible"] is False, "current completion must be ineligible", failures)
    if args.require_final_state:
        require(
            current["final_state"] == args.require_final_state,
            f"current conservative observations do not satisfy final state {args.require_final_state}",
            failures,
        )

    output = {
        "ok": not failures,
        "operation": "final_pack_closure_state_smoke",
        "schema_version": 1,
        "advisory_preflight": True,
        "observation_source": "conservative_unverified_defaults",
        "required_final_state": args.require_final_state,
        "fixture_case_count": len(fixture_results),
        "fixture_results": fixture_results,
        "current_state": current,
        "safety": {
            "read_only": True,
            "receipt_issued": False,
            "canonical_state_changed": False,
            "ledger_mutated": False,
            "live_execution_performed": False,
            "external_provider_calls": False,
            "token_omitted": True,
        },
        "failures": failures,
    }
    serialized = json.dumps(output, ensure_ascii=False, indent=2)
    secret_hits = [pattern.pattern for pattern in SECRET_PATTERNS if pattern.search(serialized)]
    if secret_hits:
        output["ok"] = False
        output["failures"].append("serialized output contained token-like material")
        serialized = json.dumps(output, ensure_ascii=False, indent=2)
    print(serialized)
    return 1 if output["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
