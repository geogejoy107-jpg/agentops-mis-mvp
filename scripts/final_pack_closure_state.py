#!/usr/bin/env python3
"""Derive Final Pack closure eligibility from already-observed facts.

This module is deliberately pure: it performs no filesystem, Git, network,
ledger, provider, deployment, or receipt writes.  Callers must obtain governed
observations independently.  A structurally valid packet is advisory only and
cannot issue a receipt or promote canonical state.
"""
from __future__ import annotations

import re
from typing import Any


SCHEMA_VERSION = 1
NOT_RELEASED = "NOT_RELEASED"
COMPLETE = "COMPLETE"
BLOCKED_EXTERNALLY = "BLOCKED_EXTERNALLY"
FAILED = "FAILED"
FINAL_STATES = (COMPLETE, BLOCKED_EXTERNALLY, FAILED)

INTERNAL_FLAG_KEYS = (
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
)
EXTERNAL_FLAG_KEYS = (
    "research_line_complete",
    "career_line_complete",
    "quant_line_complete",
    "real_integration_tests_pass",
    "final_pr_mergeable",
    "deployment_readback_verified",
)
DEFECT_KEYS = ("p0", "p1", "p2", "p3")
MAX_DEFECT_COUNT = 2**31 - 1
P3_DISPOSITION_KEYS = ("documented", "explicitly_accepted")
COMMIT_KEYS = (
    "integration",
    "integration_test",
    "main",
    "main_test",
    "deployment",
    "receipt",
)
LINEAGE_OBSERVATION_KEYS = (
    "source",
    "relation",
    "reference_id",
    "verification_hash",
    "verified",
)
LINEAGE_SOURCE_RELATIONS = {
    "git_readback": ("same_commit", "ancestor", "merge_commit"),
    "github_readback": (
        "same_commit",
        "merge_commit",
        "squash_merge",
        "rebase_merge",
    ),
}
RECEIPT_OBSERVATION_KEYS = ("verified",)

INTERNAL_REQUIREMENT_KEYS = (
    "internal_observation_shape_valid",
    *INTERNAL_FLAG_KEYS,
    "defect_counts_shape_valid",
    "defect_counts_type_valid",
    "no_open_p0_p1_p2_defects",
    "p3_disposition_shape_valid",
    "p3_documented_and_explicitly_accepted",
    "commit_observation_shape_valid",
    "integration_commit_valid",
    "integration_test_commit_matches_integration",
)
EXTERNAL_REQUIREMENT_KEYS = (
    "external_observation_shape_valid",
    "external_observation_types_valid",
    *EXTERNAL_FLAG_KEYS,
    "main_commit_valid",
    "lineage_observation_shape_valid",
    "lineage_observation_type_valid",
    "integration_to_main_lineage_readback_verified",
    "main_test_commit_matches_main",
    "deployment_commit_matches_main",
    "external_stage_consistency_valid",
)
EXTERNAL_COVERABLE_KEYS = (
    *EXTERNAL_FLAG_KEYS,
    "main_commit_valid",
    "integration_to_main_lineage_readback_verified",
    "main_test_commit_matches_main",
    "deployment_commit_matches_main",
)
EXTERNAL_BLOCKER_CATEGORY_KEYS = {
    "provider_credential": (
        "research_line_complete",
        "quant_line_complete",
        "real_integration_tests_pass",
        "final_pr_mergeable",
        "main_commit_valid",
        "integration_to_main_lineage_readback_verified",
        "main_test_commit_matches_main",
        "deployment_readback_verified",
        "deployment_commit_matches_main",
    ),
    "gpu_capacity": (
        "research_line_complete",
        "real_integration_tests_pass",
        "final_pr_mergeable",
        "main_commit_valid",
        "integration_to_main_lineage_readback_verified",
        "main_test_commit_matches_main",
        "deployment_readback_verified",
        "deployment_commit_matches_main",
    ),
    "official_career_simulator": (
        "career_line_complete",
        "real_integration_tests_pass",
        "final_pr_mergeable",
        "main_commit_valid",
        "integration_to_main_lineage_readback_verified",
        "main_test_commit_matches_main",
        "deployment_readback_verified",
        "deployment_commit_matches_main",
    ),
    "official_quant_data": (
        "quant_line_complete",
        "real_integration_tests_pass",
        "final_pr_mergeable",
        "main_commit_valid",
        "integration_to_main_lineage_readback_verified",
        "main_test_commit_matches_main",
        "deployment_readback_verified",
        "deployment_commit_matches_main",
    ),
    "repository_permission": (
        "final_pr_mergeable",
        "main_commit_valid",
        "integration_to_main_lineage_readback_verified",
        "main_test_commit_matches_main",
        "deployment_readback_verified",
        "deployment_commit_matches_main",
    ),
    "deployment_permission": (
        "deployment_readback_verified",
        "deployment_commit_matches_main",
    ),
}
EXTERNAL_BLOCKER_CATEGORY_ROOT_KEYS = {
    "provider_credential": ("research_line_complete", "quant_line_complete"),
    "gpu_capacity": ("research_line_complete",),
    "official_career_simulator": ("career_line_complete",),
    "official_quant_data": ("quant_line_complete",),
    "repository_permission": (
        "final_pr_mergeable",
        "main_commit_valid",
        "integration_to_main_lineage_readback_verified",
        "main_test_commit_matches_main",
    ),
    "deployment_permission": (
        "deployment_readback_verified",
        "deployment_commit_matches_main",
    ),
}
EVIDENCE_REFERENCE_SOURCES = (
    "agentops_mis",
    "github_readback",
    "deployment_readback",
    "owner_attestation",
)
EXTERNAL_BLOCKER_CATEGORY_EVIDENCE_SOURCES = {
    "provider_credential": ("agentops_mis", "owner_attestation"),
    "gpu_capacity": ("agentops_mis", "owner_attestation"),
    "official_career_simulator": ("agentops_mis", "owner_attestation"),
    "official_quant_data": ("agentops_mis", "owner_attestation"),
    "repository_permission": (
        "agentops_mis",
        "github_readback",
        "owner_attestation",
    ),
    "deployment_permission": (
        "agentops_mis",
        "deployment_readback",
        "owner_attestation",
    ),
}
RECEIPT_REQUIREMENT_KEYS = (
    "receipt_observation_shape_valid",
    "receipt_stage_consistency_valid",
    "final_release_receipt_verified",
    "receipt_commit_matches_main",
)
REQUIREMENT_GROUP_ORDER = ("internal", "external", "receipt")
FINAL_PACK_CONDITION_BINDINGS = (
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

COMMIT_RE = re.compile(r"[0-9a-f]{40}\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
BLOCKER_ID_RE = re.compile(r"[a-z0-9][a-z0-9._:-]{0,63}\Z")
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


def _exact_dict(value: object, keys: tuple[str, ...]) -> bool:
    return (
        type(value) is dict
        and all(type(key) is str for key in value)
        and set(value) == set(keys)
    )


def _exact_true(value: object) -> bool:
    return value is True


def _exact_zero(value: object) -> bool:
    return type(value) is int and value == 0


def _valid_defect_count(value: object) -> bool:
    return type(value) is int and 0 <= value <= MAX_DEFECT_COUNT


def _valid_commit(value: object) -> bool:
    return type(value) is str and COMMIT_RE.fullmatch(value) is not None


def _valid_sha256(value: object) -> bool:
    return type(value) is str and SHA256_RE.fullmatch(value) is not None


def _bounded_safe_text(value: object, *, maximum: int) -> bool:
    if type(value) is not str or not value or value != value.strip():
        return False
    if len(value) > maximum or any(
        ord(char) < 32 or 127 <= ord(char) <= 159 for char in value
    ):
        return False
    return not any(pattern.search(value) for pattern in SECRET_PATTERNS)


def _valid_blocker_id(value: object) -> bool:
    return (
        type(value) is str
        and BLOCKER_ID_RE.fullmatch(value) is not None
        and not any(pattern.search(value) for pattern in SECRET_PATTERNS)
    )


def _false_keys(requirements: dict[str, bool], order: tuple[str, ...]) -> list[str]:
    return [key for key in order if requirements[key] is not True]


def _external_blocker_summary(
    external_blockers: object,
    open_external_keys: list[str],
) -> dict[str, Any]:
    list_shape_valid = type(external_blockers) is list
    blocker_count = len(external_blockers) if list_shape_valid else None
    count_exactly_one = list_shape_valid and blocker_count == 1
    blocker_shape_valid = False
    blocker_safe = False
    non_code_resolvable = False
    coverage_types_valid = False
    coverage_exact = False
    category_allowed = False
    coverage_allowed_for_category = False
    category_root_covered = False
    evidence_reference_shape_valid = False
    evidence_reference_claim_valid = False
    evidence_source_allowed_for_category = False

    if count_exactly_one:
        blocker = external_blockers[0]
        blocker_keys = (
            "id",
            "category",
            "description",
            "recovery_action",
            "code_resolvable",
            "open_external_requirements",
            "evidence_reference",
        )
        blocker_shape_valid = _exact_dict(blocker, blocker_keys)
        if blocker_shape_valid:
            blocker_safe = (
                _valid_blocker_id(blocker["id"])
                and _bounded_safe_text(blocker["description"], maximum=400)
                and _bounded_safe_text(blocker["recovery_action"], maximum=400)
            )
            non_code_resolvable = blocker["code_resolvable"] is False
            category = blocker["category"]
            category_allowed = (
                type(category) is str and category in EXTERNAL_BLOCKER_CATEGORY_KEYS
            )
            coverage = blocker["open_external_requirements"]
            coverage_types_valid = (
                type(coverage) is list
                and all(type(key) is str for key in coverage)
            )
            coverage_exact = coverage_types_valid and coverage == open_external_keys
            coverage_allowed_for_category = (
                category_allowed
                and coverage_types_valid
                and all(
                    key in EXTERNAL_BLOCKER_CATEGORY_KEYS[category]
                    for key in coverage
                )
            )
            category_root_covered = (
                category_allowed
                and coverage_types_valid
                and any(
                    key in coverage
                    for key in EXTERNAL_BLOCKER_CATEGORY_ROOT_KEYS[category]
                )
            )
            evidence = blocker["evidence_reference"]
            evidence_reference_shape_valid = _exact_dict(
                evidence,
                ("source", "reference_id", "verification_hash", "verified"),
            )
            if evidence_reference_shape_valid:
                evidence_reference_claim_valid = (
                    type(evidence["source"]) is str
                    and evidence["source"] in EVIDENCE_REFERENCE_SOURCES
                    and _valid_blocker_id(evidence["reference_id"])
                    and _valid_sha256(evidence["verification_hash"])
                    and evidence["verified"] is True
                )
                evidence_source_allowed_for_category = (
                    category_allowed
                    and type(evidence["source"]) is str
                    and evidence["source"]
                    in EXTERNAL_BLOCKER_CATEGORY_EVIDENCE_SOURCES[category]
                )

    return {
        "list_shape_valid": list_shape_valid,
        "count": blocker_count,
        "count_exactly_one": count_exactly_one,
        "shape_valid": blocker_shape_valid,
        "safe_bounded_text": blocker_safe,
        "non_code_resolvable": non_code_resolvable,
        "category_allowed": category_allowed,
        "coverage_types_valid": coverage_types_valid,
        "coverage_exact": coverage_exact,
        "coverage_allowed_for_category": coverage_allowed_for_category,
        "category_root_covered": category_root_covered,
        "evidence_reference_shape_valid": evidence_reference_shape_valid,
        "evidence_reference_claim_valid": evidence_reference_claim_valid,
        "evidence_source_allowed_for_category": evidence_source_allowed_for_category,
    }


def build_final_pack_closure_state(
    *,
    declared_final_state: object,
    internal_observations: object,
    external_observations: object,
    defect_counts: object,
    p3_disposition: object,
    commits: object,
    lineage_observations: object,
    receipt_observations: object,
    external_blockers: object,
    failed_decision_reference: object,
    failure_reason: object,
) -> dict[str, Any]:
    """Build a fail-closed Final Pack closure-state v1 packet.

    Receipt issuance requires every internal and external requirement.  A final
    ``COMPLETE`` eligibility additionally requires a receipt-readback claim
    bound to the same exact commit.  ``BLOCKED_EXTERNALLY`` eligibility ignores
    receipt absence, but requires every internal gate plus exactly one safe,
    closed-category blocker covering all and only the open external requirements.
    ``FAILED`` eligibility is never inferred; it requires an explicit verified
    decision claim and bounded safe reason.  Because this pure helper cannot
    authenticate caller-supplied observations, it never attains a final state.
    """

    internal_shape_valid = _exact_dict(internal_observations, INTERNAL_FLAG_KEYS)
    external_shape_valid = _exact_dict(external_observations, EXTERNAL_FLAG_KEYS)
    external_types_valid = (
        external_shape_valid
        and all(
            type(external_observations.get(key)) is bool
            for key in EXTERNAL_FLAG_KEYS
        )
    )
    defect_shape_valid = _exact_dict(defect_counts, DEFECT_KEYS)
    defect_type_valid = (
        defect_shape_valid
        and all(_valid_defect_count(defect_counts.get(key)) for key in DEFECT_KEYS)
    )
    p3_disposition_shape_valid = (
        _exact_dict(p3_disposition, P3_DISPOSITION_KEYS)
        and all(type(p3_disposition.get(key)) is bool for key in P3_DISPOSITION_KEYS)
    )
    commit_shape_valid = _exact_dict(commits, COMMIT_KEYS)
    lineage_shape_valid = _exact_dict(
        lineage_observations, LINEAGE_OBSERVATION_KEYS
    )
    receipt_shape_valid = _exact_dict(receipt_observations, RECEIPT_OBSERVATION_KEYS)

    internal_values = internal_observations if internal_shape_valid else {}
    external_values = external_observations if external_shape_valid else {}
    defect_values = defect_counts if defect_shape_valid else {}
    p3_values = p3_disposition if p3_disposition_shape_valid else {}
    commit_values = commits if commit_shape_valid else {}
    lineage_values = lineage_observations if lineage_shape_valid else {}
    receipt_values = receipt_observations if receipt_shape_valid else {}

    integration_commit = commit_values.get("integration")
    integration_test_commit = commit_values.get("integration_test")
    main_commit = commit_values.get("main")
    main_test_commit = commit_values.get("main_test")
    deployment_commit = commit_values.get("deployment")
    receipt_commit = commit_values.get("receipt")
    integration_valid = _valid_commit(integration_commit)
    main_valid = _valid_commit(main_commit)

    lineage_verified = (
        lineage_shape_valid and lineage_values.get("verified") is True
    )
    lineage_pending = (
        lineage_shape_valid
        and lineage_values.get("verified") is False
        and all(
            lineage_values.get(key) is None
            for key in ("source", "relation", "reference_id", "verification_hash")
        )
    )
    lineage_type_valid = lineage_pending or (
        lineage_verified
        and type(lineage_values.get("source")) is str
        and type(lineage_values.get("relation")) is str
        and _valid_blocker_id(lineage_values.get("reference_id"))
        and _valid_sha256(lineage_values.get("verification_hash"))
    )
    lineage_source = lineage_values.get("source")
    lineage_relation = lineage_values.get("relation")
    lineage_relation_allowed = (
        lineage_type_valid
        and lineage_verified
        and lineage_source in LINEAGE_SOURCE_RELATIONS
        and lineage_relation in LINEAGE_SOURCE_RELATIONS[lineage_source]
    )
    lineage_commit_relation_consistent = (
        lineage_relation_allowed
        and integration_valid
        and main_valid
        and (
            (lineage_relation == "same_commit" and integration_commit == main_commit)
            or (
                lineage_relation != "same_commit"
                and integration_commit != main_commit
            )
        )
    )
    lineage_claim_valid = (
        lineage_verified
        and lineage_relation_allowed
        and lineage_commit_relation_consistent
    )

    external_truth = {
        key: external_types_valid and external_values.get(key) is True
        for key in EXTERNAL_FLAG_KEYS
    }
    main_test_matches = (
        commit_shape_valid
        and main_valid
        and _valid_commit(main_test_commit)
        and main_test_commit == main_commit
    )
    deployment_matches = (
        commit_shape_valid
        and main_valid
        and _valid_commit(deployment_commit)
        and deployment_commit == main_commit
    )
    domain_lines_complete = all(
        external_truth[key]
        for key in (
            "research_line_complete",
            "career_line_complete",
            "quant_line_complete",
        )
    )
    real_integrations_complete = external_truth["real_integration_tests_pass"]
    final_pr_mergeable = external_truth["final_pr_mergeable"]
    deployment_readback_verified = external_truth["deployment_readback_verified"]
    external_stage_consistency_valid = (
        external_types_valid
        and commit_shape_valid
        and lineage_shape_valid
        and lineage_type_valid
        and (domain_lines_complete or external_values.get("real_integration_tests_pass") is False)
        and (real_integrations_complete or external_values.get("final_pr_mergeable") is False)
        and (final_pr_mergeable or main_commit is None)
        and (
            main_valid
            or (
                main_commit is None
                and lineage_pending
                and main_test_commit is None
                and deployment_commit is None
                and external_values.get("deployment_readback_verified") is False
            )
        )
        and (
            (lineage_claim_valid and main_test_matches)
            or (
                (lineage_pending or lineage_claim_valid)
                and main_test_commit is None
                and deployment_commit is None
                and external_values.get("deployment_readback_verified") is False
            )
        )
        and (deployment_matches or deployment_commit is None)
        and (not deployment_readback_verified or deployment_matches)
    )

    internal_requirements: dict[str, bool] = {
        "internal_observation_shape_valid": internal_shape_valid,
        **{
            key: internal_shape_valid and _exact_true(internal_values.get(key))
            for key in INTERNAL_FLAG_KEYS
        },
        "defect_counts_shape_valid": defect_shape_valid,
        "defect_counts_type_valid": defect_type_valid,
        "no_open_p0_p1_p2_defects": (
            defect_type_valid
            and all(
                _exact_zero(defect_values.get(key))
                for key in ("p0", "p1", "p2")
            )
        ),
        "p3_disposition_shape_valid": p3_disposition_shape_valid,
        "p3_documented_and_explicitly_accepted": (
            defect_type_valid
            and p3_disposition_shape_valid
            and (
                defect_values.get("p3") == 0
                or (
                    p3_values.get("documented") is True
                    and p3_values.get("explicitly_accepted") is True
                )
            )
        ),
        "commit_observation_shape_valid": commit_shape_valid,
        "integration_commit_valid": integration_valid,
        "integration_test_commit_matches_integration": (
            commit_shape_valid
            and integration_valid
            and _valid_commit(integration_test_commit)
            and integration_test_commit == integration_commit
        ),
    }
    external_requirements: dict[str, bool] = {
        "external_observation_shape_valid": external_shape_valid,
        "external_observation_types_valid": external_types_valid,
        **{
            key: external_truth[key]
            for key in EXTERNAL_FLAG_KEYS
        },
        "main_commit_valid": main_valid,
        "lineage_observation_shape_valid": lineage_shape_valid,
        "lineage_observation_type_valid": lineage_type_valid,
        "integration_to_main_lineage_readback_verified": (
            lineage_claim_valid
        ),
        "main_test_commit_matches_main": main_test_matches,
        "deployment_commit_matches_main": deployment_matches,
        "external_stage_consistency_valid": external_stage_consistency_valid,
    }
    final_release_receipt_verified = (
        receipt_shape_valid and _exact_true(receipt_values.get("verified"))
    )
    receipt_commit_matches_main = (
        commit_shape_valid
        and main_valid
        and _valid_commit(receipt_commit)
        and receipt_commit == main_commit
    )
    canonical_receipt_pending = (
        receipt_shape_valid
        and receipt_values.get("verified") is False
        and receipt_commit is None
    )
    verified_receipt_at_valid_stage = (
        final_release_receipt_verified
        and receipt_commit_matches_main
        and all(internal_requirements.values())
        and all(external_requirements.values())
    )
    receipt_stage_consistency_valid = (
        canonical_receipt_pending or verified_receipt_at_valid_stage
    )
    receipt_requirements: dict[str, bool] = {
        "receipt_observation_shape_valid": receipt_shape_valid,
        "receipt_stage_consistency_valid": receipt_stage_consistency_valid,
        "final_release_receipt_verified": final_release_receipt_verified,
        "receipt_commit_matches_main": receipt_commit_matches_main,
    }

    internal_blockers = _false_keys(internal_requirements, INTERNAL_REQUIREMENT_KEYS)
    external_blockers_for_complete = _false_keys(
        external_requirements, EXTERNAL_REQUIREMENT_KEYS
    )
    receipt_blockers = _false_keys(receipt_requirements, RECEIPT_REQUIREMENT_KEYS)
    issuance_blockers = [*internal_blockers, *external_blockers_for_complete]
    if not receipt_stage_consistency_valid:
        issuance_blockers.append("receipt_stage_consistency_valid")
    complete_blockers = [
        *internal_blockers,
        *external_blockers_for_complete,
        *receipt_blockers,
    ]

    open_external_keys = [
        key for key in EXTERNAL_COVERABLE_KEYS if external_requirements[key] is not True
    ]
    blocker_summary = _external_blocker_summary(external_blockers, open_external_keys)
    blocked_external_blockers = list(internal_blockers)
    if external_requirements["external_observation_shape_valid"] is not True:
        blocked_external_blockers.append("external_observation_shape_valid")
    if external_requirements["external_observation_types_valid"] is not True:
        blocked_external_blockers.append("external_observation_types_valid")
    if external_requirements["lineage_observation_shape_valid"] is not True:
        blocked_external_blockers.append("lineage_observation_shape_valid")
    if external_requirements["lineage_observation_type_valid"] is not True:
        blocked_external_blockers.append("lineage_observation_type_valid")
    if external_requirements["external_stage_consistency_valid"] is not True:
        blocked_external_blockers.append("external_stage_consistency_valid")
    if receipt_requirements["receipt_observation_shape_valid"] is not True:
        blocked_external_blockers.append("receipt_observation_shape_valid")
    if receipt_requirements["receipt_stage_consistency_valid"] is not True:
        blocked_external_blockers.append("receipt_stage_consistency_valid")
    if not open_external_keys:
        blocked_external_blockers.append("open_external_requirement_present")
    if blocker_summary["count_exactly_one"] is not True:
        blocked_external_blockers.append("external_blocker_count_exactly_one")
    if blocker_summary["shape_valid"] is not True:
        blocked_external_blockers.append("external_blocker_shape_valid")
    if blocker_summary["safe_bounded_text"] is not True:
        blocked_external_blockers.append("external_blocker_safe_bounded_text")
    if blocker_summary["non_code_resolvable"] is not True:
        blocked_external_blockers.append("external_blocker_non_code_resolvable")
    if blocker_summary["category_allowed"] is not True:
        blocked_external_blockers.append("external_blocker_category_allowed")
    if blocker_summary["coverage_types_valid"] is not True:
        blocked_external_blockers.append("external_blocker_coverage_types_valid")
    if blocker_summary["coverage_exact"] is not True:
        blocked_external_blockers.append("external_blocker_coverage_exact")
    if blocker_summary["coverage_allowed_for_category"] is not True:
        blocked_external_blockers.append("external_blocker_category_coverage_allowed")
    if blocker_summary["category_root_covered"] is not True:
        blocked_external_blockers.append("external_blocker_category_root_covered")
    if blocker_summary["evidence_reference_shape_valid"] is not True:
        blocked_external_blockers.append("external_blocker_evidence_reference_shape_valid")
    if blocker_summary["evidence_reference_claim_valid"] is not True:
        blocked_external_blockers.append("external_blocker_evidence_reference_claim_valid")
    if blocker_summary["evidence_source_allowed_for_category"] is not True:
        blocked_external_blockers.append(
            "external_blocker_evidence_source_allowed_for_category"
        )

    failed_reference_shape_valid = _exact_dict(
        failed_decision_reference,
        ("source", "reference_id", "verification_hash", "verified"),
    )
    failed_reference_values = (
        failed_decision_reference if failed_reference_shape_valid else {}
    )
    failed_reference_claim_valid = (
        failed_reference_shape_valid
        and type(failed_reference_values.get("source")) is str
        and failed_reference_values.get("source")
        in ("agentops_mis", "owner_attestation")
        and _valid_blocker_id(failed_reference_values.get("reference_id"))
        and _valid_sha256(failed_reference_values.get("verification_hash"))
        and failed_reference_values.get("verified") is True
    )
    failure_reason_valid = _bounded_safe_text(failure_reason, maximum=400)
    failed_blockers: list[str] = []
    if not failed_reference_shape_valid:
        failed_blockers.append("failed_decision_reference_shape_valid")
    if not failed_reference_claim_valid:
        failed_blockers.append("failed_decision_reference_claim_valid")
    if not failure_reason_valid:
        failed_blockers.append("failure_reason_safe_bounded")

    receipt_issuance_eligible = not issuance_blockers
    complete_eligible = not complete_blockers
    blocked_externally_eligible = not blocked_external_blockers
    failed_eligible = not failed_blockers

    declared_supported = (
        type(declared_final_state) is str and declared_final_state in FINAL_STATES
    )
    declared_value = declared_final_state if declared_supported else None
    preflight_target_eligible = (
        (declared_value == COMPLETE and complete_eligible)
        or (declared_value == BLOCKED_EXTERNALLY and blocked_externally_eligible)
        or (declared_value == FAILED and failed_eligible)
    )

    if declared_value == COMPLETE:
        blocking_reasons = list(complete_blockers)
    elif declared_value == BLOCKED_EXTERNALLY:
        blocking_reasons = list(blocked_external_blockers)
    elif declared_value == FAILED:
        blocking_reasons = list(failed_blockers)
    else:
        blocking_reasons = list(complete_blockers)
        blocking_reasons.append(
            "declared_final_state_required"
            if declared_final_state is None
            else "declared_final_state_supported"
        )
    blocking_reasons.append("governed_final_state_authority_required")

    return {
        "schema_version": SCHEMA_VERSION,
        "operation": "final_pack_closure_state",
        "advisory_preflight": True,
        "declared_final_state": declared_value,
        "candidate_state": NOT_RELEASED,
        "final_state": None,
        "preflight_target_eligible": preflight_target_eligible,
        "receipt_issuance_eligible": receipt_issuance_eligible,
        "complete_eligible": complete_eligible,
        "blocked_externally_eligible": blocked_externally_eligible,
        "failed_eligible": failed_eligible,
        "requirement_group_order": list(REQUIREMENT_GROUP_ORDER),
        "requirements": {
            "internal": internal_requirements,
            "external": external_requirements,
            "receipt": receipt_requirements,
        },
        "final_pack_conditions": {
            name: {
                "group": group,
                "requirement": requirement,
                "satisfied": {
                    "internal": internal_requirements,
                    "external": external_requirements,
                    "receipt": receipt_requirements,
                }[group][requirement],
            }
            for name, (group, requirement) in FINAL_PACK_CONDITION_BINDINGS
        },
        "eligibility": {
            "receipt_issuance": {
                "eligible": receipt_issuance_eligible,
                "blocking_reasons": issuance_blockers,
            },
            "complete": {
                "eligible": complete_eligible,
                "blocking_reasons": complete_blockers,
            },
            "blocked_externally": {
                "eligible": blocked_externally_eligible,
                "blocking_reasons": blocked_external_blockers,
            },
            "failed": {
                "eligible": failed_eligible,
                "blocking_reasons": failed_blockers,
            },
        },
        "blocking_reasons": blocking_reasons,
        "observed": {
            "defect_counts": {
                key: defect_values.get(key)
                if _valid_defect_count(defect_values.get(key))
                else None
                for key in DEFECT_KEYS
            },
            "p3_disposition": {
                key: p3_values.get(key)
                if type(p3_values.get(key)) is bool
                else None
                for key in P3_DISPOSITION_KEYS
            },
            "commits": {
                key: commit_values.get(key)
                if _valid_commit(commit_values.get(key))
                else None
                for key in COMMIT_KEYS
            },
            "lineage": {
                "shape_valid": lineage_shape_valid,
                "type_valid": lineage_type_valid,
                "pending": lineage_pending,
                "reference_claim_valid": lineage_claim_valid,
                "commit_relation_consistent": lineage_commit_relation_consistent,
                "authority_authenticated": False,
            },
            "open_external_requirements": open_external_keys,
            "external_blocker": blocker_summary,
            "failure_decision": {
                "reference_shape_valid": failed_reference_shape_valid,
                "reference_claim_valid": failed_reference_claim_valid,
                "reason_safe_bounded": failure_reason_valid,
            },
        },
        "authority": {
            "attained": False,
            "caller_assertions_authoritative": False,
            "independent_authenticated_readback_required": True,
        },
        "safety": {
            "read_only": True,
            "receipt_issued": False,
            "canonical_state_changed": False,
            "ledger_mutated": False,
            "live_execution_performed": False,
            "external_provider_calls": False,
            "token_omitted": True,
        },
    }
