#!/usr/bin/env python3
"""Exercise current release-authority binding and its workflow fail-closed gate."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from current_release_authority import (
    AUTHORIZATION_CANDIDATE_RELATIVE_PATH,
    COMPLETE,
    FINAL_RECEIPT_REQUIREMENT_KEYS,
    LEDGER_RELATIVE_PATH,
    MATRIX_RELATIVE_PATH,
    NOT_RELEASED,
    PUBLISH_AUTHORIZATION_REQUIREMENT_KEYS,
    PROMOTION_REQUIREMENT_KEYS,
    RECEIPT_RELATIVE_PATH,
    bind_current_release_authority,
    canonical_authorization_verification_hash,
)
from github_ci_evidence import ci_status as shared_ci_status
from legacy_merge_readiness_evidence import (
    parse_legacy_merge_readiness_evidence,
)
from merge_readiness_status_smoke import (
    CHECKLIST as LEGACY_CHECKLIST,
    current_branch,
    current_state_from_final_section,
    current_status_from_header,
    git_status_entries,
    unchecked_items,
    upstream_sync,
)
from release_effective_state import (
    NOT_READY,
    READY_TO_MERGE,
    build_legacy_merge_readiness_state,
)


ROOT = Path(__file__).resolve().parents[1]
COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
TAG = "v1.0.0-authority-fixture"
EVIDENCE_MANIFEST_SHA256 = "c" * 64
ARTIFACT_MANIFEST_SHA256 = "d" * 64
WORKFLOW = ROOT / ".github/workflows/private-host-release.yml"
CI_WORKFLOW = ROOT / ".github/workflows/ci.yml"
STRICT_COMMAND = "python3 scripts/current_release_authority_smoke.py"
FORBIDDEN_AUTHORIZATION_ENV = "AGENTOPS_PRE_RELEASE_AUTHORIZATION_RECEIPT"
_UNSET = object()


def require(condition: bool, message: str, failures: list[str]) -> None:
    if not condition:
        failures.append(message)


def legacy_packet(*, ready: bool = True) -> dict[str, Any]:
    return build_legacy_merge_readiness_state(
        declared_release_status=READY_TO_MERGE if ready else NOT_READY,
        declared_final_state=READY_TO_MERGE if ready else NOT_READY,
        unchecked_count=0,
        working_tree_entries=0,
        upstream_ahead=0,
        upstream_behind=0,
        ci_head_matches=True,
        ci_status="completed",
        ci_conclusion="success",
    )


def current_checkout_legacy_packet(expected_head: str) -> dict[str, Any]:
    """Collect the real checkout's legacy evidence for production CLI output."""

    text = (
        LEGACY_CHECKLIST.read_text(encoding="utf-8")
        if LEGACY_CHECKLIST.exists()
        else ""
    )
    branch = current_branch()
    sync = upstream_sync()
    ci = shared_ci_status(ROOT, expected_head, branch)
    return build_legacy_merge_readiness_state(
        declared_release_status=current_status_from_header(text),
        declared_final_state=current_state_from_final_section(text),
        unchecked_count=len(unchecked_items(text)),
        working_tree_entries=len(git_status_entries()),
        upstream_ahead=sync.get("ahead"),
        upstream_behind=sync.get("behind"),
        ci_head_matches=ci.get("head_matches"),
        ci_status=ci.get("status"),
        ci_conclusion=ci.get("conclusion"),
    )


def matrix_text(state: str = "READY_FOR_GOVERNED_RELEASE") -> str:
    return f"""# Exact matrix fixture

Current candidate state: **{state}**.

## Release and external-write gates

| Step | Precondition | Current state |
| --- | --- | --- |
| Synthetic fixture | exact binding | PASS |
"""


def ledger_text(*, row: str | None = None) -> str:
    rows = f"{row}\n" if row else ""
    return f"""# Defect ledger fixture

## Current candidate blockers

| ID | Severity | Lane | Current finding | Required closure evidence | Current state |
| --- | --- | --- | --- | --- | --- |
{rows}
## Retained history

Historical rows do not affect the current table.
"""


def receipt_text(
    *,
    main_commit: str = COMMIT_A,
    test_commit: str = COMMIT_A,
    release_tag: str = TAG,
    final_state: str = COMPLETE,
    canonical_state_changed: str = "true",
    p0: str = "[]",
    p1: str = "[]",
    p2: str = "[]",
    approved_by: str = "owner-attestation",
    verified_by: str = "independent-verifier",
    platform_complete: str = "true",
    security_status: str = "VERIFIED",
    migration_status: str = "COMPLETE",
    dogfood_status: str = "VERIFIED",
) -> str:
    return f"""FINAL_STATE: {final_state}
release_version: 1.0.0
repository: example/agentops-mis
main_commit: {main_commit}
integration_commit: {COMMIT_B}
release_tag: {release_tag}
deployment:
  environment: production
  version: 1.0.0
  health_readback: deploy-health-001
platform:
  complete: {platform_complete}
  template_runtime_version: template-runtime-1.0.0
  openjiuwen_runtime_version: openjiuwen-0.1.16
research:
  complete: true
  template_version: research-1.0.0
  profiles: [research-default]
  real_gpu_receipt: gpu-receipt-001
career:
  complete: true
  template_version: career-1.0.0
  profiles: [career-default]
  episode_receipts: [career-episode-001]
quant:
  complete: true
  template_version: quant-1.0.0
  profiles: [quant-default]
  data_snapshot_receipts: [quant-snapshot-001]
  backtest_receipts: [quant-backtest-001]
tests:
  exact_commit: {test_commit}
  summary: all-tests-passed
  reports: [tests-report-001]
security:
  status: {security_status}
  sbom: sbom-001
  secret_scan: secret-scan-001
  reports: [security-report-001]
migrations:
  status: {migration_status}
  backup_receipt: backup-001
  upgrade_receipt: upgrade-001
  rollback_receipt: rollback-001
mis_dogfooding:
  status: {dogfood_status}
  receipt: dogfood-001
external_writes:
  github: github-write-001
  notion: notion-write-001
  mis: mis-write-001
  deployment: deployment-write-001
defects:
  p0: {p0}
  p1: {p1}
  p2: {p2}
  p3: []
docs: [release-doc-001]
checksums: [checksums-001]
canonical_state_changed: {canonical_state_changed}
approved_by: {approved_by}
verified_by: {verified_by}
"""


def receipt_record(
    text: str,
    *,
    raw_sha256: str | None = None,
    evidence_manifest_sha256: str = EVIDENCE_MANIFEST_SHA256,
    artifact_manifest_sha256: str = ARTIFACT_MANIFEST_SHA256,
) -> dict[str, str]:
    return {
        "schema_version": "external-final-release-receipt/v1",
        "raw_text": text,
        "raw_sha256": _sha256(text) if raw_sha256 is None else raw_sha256,
        "release_evidence_manifest_sha256": evidence_manifest_sha256,
        "artifact_manifest_sha256": artifact_manifest_sha256,
    }


def receipt_without_group(text: str, group: str) -> str:
    lines = text.splitlines()
    start = lines.index(f"{group}:")
    end = start + 1
    while end < len(lines) and lines[end].startswith("  "):
        end += 1
    return "\n".join([*lines[:start], *lines[end:]]) + "\n"


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def authorization_json(
    *,
    matrix: str | None = None,
    ledger: str | None = None,
    **overrides: Any,
) -> str:
    supplied_hash = overrides.pop("verification_hash", _UNSET)
    payload: dict[str, Any] = {
        "schema_version": "pre-release-governed-authorization/v1",
        "source": "external_governed_attestation",
        "action": "github_release_publish",
        "decision": "AUTHORIZED",
        "commit": COMMIT_A,
        "release_tag": TAG,
        "matrix_sha256": _sha256(matrix_text() if matrix is None else matrix),
        "defect_ledger_sha256": _sha256(
            ledger_text() if ledger is None else ledger
        ),
        "release_evidence_manifest_sha256": EVIDENCE_MANIFEST_SHA256,
        "artifact_manifest_sha256": ARTIFACT_MANIFEST_SHA256,
        "authorization_id": "auth-fixture-001",
        "approval_reference": "approval-fixture-001",
        "verification_reference": "verification-fixture-001",
        "approved_by": "release-owner",
        "verified_by": "independent-verifier",
        "readback_verified": True,
    }
    payload.update(overrides)
    payload["verification_hash"] = canonical_authorization_verification_hash(payload)
    if supplied_hash is not _UNSET:
        payload["verification_hash"] = supplied_hash
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))


def write_fixture(
    root: Path,
    *,
    matrix: str | None = None,
    ledger: str | None = None,
    receipt: str | None = None,
) -> None:
    values = {
        MATRIX_RELATIVE_PATH: matrix_text() if matrix is None else matrix,
        LEDGER_RELATIVE_PATH: ledger_text() if ledger is None else ledger,
    }
    if receipt is not None:
        values[RECEIPT_RELATIVE_PATH] = receipt
    for relative, value in values.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")


def fixture_packet(
    root: Path,
    *,
    ready: bool = True,
    authorization: object = _UNSET,
    trusted_authorization_verifier: object = _UNSET,
    trusted_final_receipt_verifier: object = _UNSET,
    final_receipt_record: object = _UNSET,
) -> dict[str, Any]:
    matrix = (root / MATRIX_RELATIVE_PATH).read_text(encoding="utf-8")
    ledger = (root / LEDGER_RELATIVE_PATH).read_text(encoding="utf-8")
    authorization_input = (
        authorization_json(matrix=matrix, ledger=ledger)
        if authorization is _UNSET
        else authorization
    )
    authorization_verifier = (
        (
            lambda envelope: envelope.get("parsed_observation", {}).get(
                "authorization_id"
            )
            == "auth-fixture-001"
        )
        if trusted_authorization_verifier is _UNSET
        else trusted_authorization_verifier
    )
    final_receipt_verifier = (
        (
            lambda envelope: (
                type(envelope.get("raw_sha256")) is str
                and envelope.get("parsed_observation", {}).get("shape_valid") is True
            )
        )
        if trusted_final_receipt_verifier is _UNSET
        else trusted_final_receipt_verifier
    )
    receipt_path = root / RECEIPT_RELATIVE_PATH
    external_receipt = (
        (
            receipt_record(receipt_path.read_text(encoding="utf-8"))
            if receipt_path.exists()
            else None
        )
        if final_receipt_record is _UNSET
        else final_receipt_record
    )
    return bind_current_release_authority(
        legacy_packet(ready=ready),
        root=root,
        expected_commit=COMMIT_A,
        expected_tag=TAG,
        expected_release_evidence_manifest_sha256=EVIDENCE_MANIFEST_SHA256,
        expected_artifact_manifest_sha256=ARTIFACT_MANIFEST_SHA256,
        pre_release_authorization=authorization_input,
        final_release_receipt=external_receipt,
        trusted_authorization_verifier=authorization_verifier,
        trusted_final_receipt_verifier=final_receipt_verifier,
    )


def with_fixture(
    failures: list[str],
    name: str,
    configure: Callable[[Path], None],
    check: Callable[[dict[str, Any]], bool],
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        configure(root)
        packet = fixture_packet(root)
        require(check(packet), f"{name}: canonical gate expectation failed", failures)
        return packet


def exercise_fixtures(failures: list[str]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    legacy_text = LEGACY_CHECKLIST.read_text(encoding="utf-8")
    parsed_legacy = parse_legacy_merge_readiness_evidence(legacy_text)
    require(
        parsed_legacy["shape_valid"] is True
        and parsed_legacy["status"] == READY_TO_MERGE
        and parsed_legacy["final_state"] == READY_TO_MERGE
        and parsed_legacy["unchecked_items"] == [],
        "real legacy checklist no longer has one exact state pair and canonical checkboxes",
        failures,
    )
    legacy_parser_attacks = (
        (
            "legacy_duplicate_header_marker",
            legacy_text + "\n> Current status: `READY_TO_MERGE`\n",
            0,
        ),
        (
            "legacy_duplicate_final_marker",
            legacy_text + "\nCurrent state:\n\n```text\nREADY_TO_MERGE\n```\n",
            0,
        ),
        (
            "legacy_unicode_duplicate_header_marker",
            legacy_text + "\n> Cur\u200brent status： `READY_TO_MERGE`\n",
            0,
        ),
        (
            "legacy_unicode_duplicate_final_marker",
            legacy_text + "\nCur\u200brent state：\n\n```text\nREADY_TO_MERGE\n```\n",
            0,
        ),
        (
            "legacy_html_duplicate_header_marker",
            legacy_text + "\n> Current&nbsp;status&colon; `READY_TO_MERGE`\n",
            0,
        ),
        (
            "legacy_markdown_duplicate_final_marker",
            legacy_text + "\nCurrent **state**:\n\n```text\nREADY_TO_MERGE\n```\n",
            0,
        ),
        (
            "legacy_star_unchecked_bullet",
            legacy_text + "\n* [ ] hidden blocker\n",
            1,
        ),
        (
            "legacy_plus_unchecked_bullet",
            legacy_text + "\n+ [ ] hidden blocker\n",
            1,
        ),
        (
            "legacy_indented_unchecked_bullet",
            legacy_text + "\n  - [ ] hidden blocker\n",
            1,
        ),
        (
            "legacy_ordered_unchecked_bullet",
            legacy_text + "\n1. [ ] hidden blocker\n",
            1,
        ),
        (
            "legacy_blockquoted_unchecked_bullet",
            legacy_text + "\n> - [ ] hidden blocker\n",
            1,
        ),
        (
            "legacy_unicode_unchecked_bullet",
            legacy_text + "\n- [\u00a0] hidden blocker\n",
            1,
        ),
    )
    for name, attacked_text, expected_unchecked in legacy_parser_attacks:
        attacked = parse_legacy_merge_readiness_evidence(attacked_text)
        require(
            attacked["shape_valid"] is False
            and attacked["status"] == "UNKNOWN"
            and attacked["final_state"] == "UNKNOWN"
            and len(attacked["unchecked_items"]) == expected_unchecked,
            f"{name}: ambiguous legacy checklist did not fail closed",
            failures,
        )
        results.append({"name": name, "pass": True})
    legacy_green = legacy_packet()
    require(legacy_green["schema_version"] == 2, "legacy helper schema changed", failures)
    require(
        legacy_green["effective_state"] == READY_TO_MERGE
        and legacy_green["eligible"] is True,
        "historical all-green v1.5 fixture no longer reports READY_TO_MERGE",
        failures,
    )
    require(
        list(PROMOTION_REQUIREMENT_KEYS)
        == [
            "legacy_release_state_shape_valid",
            "legacy_ready_to_merge",
            "expected_commit_valid",
            "matrix_present",
            "matrix_state_marker_valid",
            "matrix_candidate_state_promotable",
            "defect_ledger_present",
            "defect_ledger_shape_valid",
            "no_open_current_defects",
        ],
        "promotion requirement order changed",
        failures,
    )
    require(
        list(PUBLISH_AUTHORIZATION_REQUIREMENT_KEYS)
        == [
            "expected_release_tag_valid",
            "pre_release_authorization_shape_valid",
            "pre_release_authorization_external_source_recognized",
            "pre_release_authorization_action_matches",
            "pre_release_authorization_decision_authorized",
            "pre_release_authorization_commit_matches_expected",
            "pre_release_authorization_tag_matches_expected",
            "pre_release_authorization_matrix_hash_matches",
            "pre_release_authorization_defect_ledger_hash_matches",
            "pre_release_authorization_release_evidence_manifest_hash_matches",
            "pre_release_authorization_artifact_manifest_hash_matches",
            "pre_release_authorization_verification_hash_matches",
            "pre_release_authorization_readback_claimed",
            "pre_release_authorization_trusted_readback",
            "pre_release_authorization_references_valid",
            "pre_release_authorization_identities_present",
            "pre_release_authorization_independently_verified",
        ],
        "publish authorization requirement order changed",
        failures,
    )
    require(
        list(FINAL_RECEIPT_REQUIREMENT_KEYS)
        == [
            "final_release_receipt_present",
            "final_release_receipt_record_shape_valid",
            "final_release_receipt_raw_digest_matches",
            "receipt_release_evidence_manifest_hash_matches",
            "receipt_artifact_manifest_hash_matches",
            "final_release_receipt_shape_valid",
            "final_release_receipt_complete",
            "receipt_integration_commit_valid",
            "receipt_main_commit_matches_expected",
            "receipt_test_commit_matches_expected",
            "receipt_release_tag_matches_expected",
            "receipt_canonical_state_changed",
            "receipt_p0_p1_p2_clear",
            "final_release_receipt_definition_of_finished_complete",
            "receipt_approved_by_present",
            "receipt_verified_by_present",
            "receipt_independently_verified",
            "final_release_receipt_trusted_readback",
        ],
        "final receipt requirement order changed",
        failures,
    )
    results.append({"name": "legacy_v2_fixture_preserved", "pass": True})

    positive = with_fixture(
        failures,
        "all_green_current_authority",
        lambda root: write_fixture(root, receipt=receipt_text()),
        lambda packet: (
            packet["schema_version"] == 3
            and packet["promotion_ready"] is True
            and packet["release_publish_authorized"] is True
            and packet["final_receipt_verified"] is True
            and packet["canonical_promotion_ready"] is True
            and packet["effective_state"] == COMPLETE
            and packet["release_status"] == "RELEASED"
            and packet["final_state"] == COMPLETE
            and packet["legacy_merge_ready"] is True
            and packet["merge_candidate_eligible"] is True
            and packet["legacy_declared_state"]
            == legacy_green["declared_state"]
            and "declared_state" not in packet
            and "eligible" not in packet
            and "ready_to_merge" not in packet
            and "blocking_reasons" not in packet
        ),
    )
    require(
        positive["legacy_release_state"] == legacy_green,
        "binder changed embedded legacy packet",
        failures,
    )
    results.append({"name": "all_green_current_authority", "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        write_fixture(root)
        matrix = (root / MATRIX_RELATIVE_PATH).read_text(encoding="utf-8")
        ledger = (root / LEDGER_RELATIVE_PATH).read_text(encoding="utf-8")
        authorization_value = authorization_json(matrix=matrix, ledger=ledger)
        seen_authorization: dict[str, Any] = {}

        def capture_authorization(envelope: dict[str, Any]) -> bool:
            seen_authorization.update(envelope)
            return True

        packet = fixture_packet(
            root,
            authorization=authorization_value,
            trusted_authorization_verifier=capture_authorization,
        )
        require(
            packet["release_publish_authorized"] is True
            and seen_authorization.get("raw_text") == authorization_value
            and seen_authorization.get("raw_sha256")
            == _sha256(authorization_value)
            and seen_authorization.get("parsed_authorization", {}).get(
                "release_evidence_manifest_sha256"
            )
            == EVIDENCE_MANIFEST_SHA256
            and seen_authorization.get("parsed_authorization", {}).get(
                "artifact_manifest_sha256"
            )
            == ARTIFACT_MANIFEST_SHA256
            and "raw_text" not in json.dumps(packet, ensure_ascii=True),
            "trusted authorization verifier was not bound to raw external identity",
            failures,
        )
    results.append({"name": "authorization_verifier_raw_identity_bound", "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        receipt_value = receipt_text()
        write_fixture(root, receipt=receipt_value)
        seen: dict[str, Any] = {}

        def capture_receipt(envelope: dict[str, Any]) -> bool:
            seen.update(envelope)
            return True

        packet = fixture_packet(
            root,
            trusted_final_receipt_verifier=capture_receipt,
        )
        serialized_packet = json.dumps(packet, ensure_ascii=True, sort_keys=True)
        require(
            packet["final_receipt_verified"] is True
            and seen.get("raw_text") == receipt_value
            and seen.get("raw_sha256") == _sha256(receipt_value)
            and seen.get("release_evidence_manifest_sha256")
            == EVIDENCE_MANIFEST_SHA256
            and seen.get("artifact_manifest_sha256")
            == ARTIFACT_MANIFEST_SHA256
            and seen.get("parsed_receipt", {}).get("FINAL_STATE") == COMPLETE
            and "raw_text" not in serialized_packet
            and receipt_value not in serialized_packet,
            "trusted receipt verifier was not bound to raw identity or raw text leaked",
            failures,
        )
    results.append({"name": "receipt_verifier_raw_identity_bound", "pass": True})

    with_fixture(
        failures,
        "canonical_not_released_veto",
        lambda root: write_fixture(
            root,
            matrix=matrix_text(NOT_RELEASED),
            receipt=receipt_text(),
        ),
        lambda packet: (
            packet["candidate_state"] == NOT_RELEASED
            and packet["promotion_ready"] is False
            and packet["release_publish_authorized"] is False
            and packet["final_receipt_verified"] is False
            and "matrix_candidate_state_promotable"
            in packet["promotion_blocking_reasons"]
        ),
    )
    results.append({"name": "canonical_not_released_veto", "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        write_fixture(root, matrix=matrix_text(NOT_RELEASED))
        authorization_verifier_called = {"value": False}

        def premature_authorization_verifier(_envelope: dict[str, Any]) -> bool:
            authorization_verifier_called["value"] = True
            return True

        packet = fixture_packet(
            root,
            trusted_authorization_verifier=premature_authorization_verifier,
        )
        require(
            packet["promotion_ready"] is False
            and packet["release_publish_authorized"] is False
            and authorization_verifier_called["value"] is False,
            "trusted authorization verifier ran before promotion prerequisites",
            failures,
        )
    results.append({"name": "authorization_verifier_after_promotion_only", "pass": True})

    open_row = (
        "| CUR-C2-001 | P0 | shared | open finding | close it | "
        "`INTERNAL_REMEDIATION_REQUIRED` |"
    )
    with_fixture(
        failures,
        "open_current_defect_veto",
        lambda root: write_fixture(
            root,
            ledger=ledger_text(row=open_row),
            receipt=receipt_text(),
        ),
        lambda packet: (
            packet["promotion_ready"] is False
            and packet["observed"]["defect_ledger"]["open_current_defect_ids"]
            == ["CUR-C2-001"]
            and "no_open_current_defects" in packet["promotion_blocking_reasons"]
        ),
    )
    results.append({"name": "open_current_defect_veto", "pass": True})

    missing_receipt = with_fixture(
        failures,
        "missing_receipt_veto",
        lambda root: write_fixture(root),
        lambda packet: (
            packet["promotion_ready"] is True
            and packet["release_publish_authorized"] is True
            and packet["final_receipt_verified"] is False
            and packet["release_status"] == NOT_RELEASED
            and packet["effective_state"] == NOT_RELEASED
            and "final_release_receipt_present"
            in packet["final_receipt_blocking_reasons"]
        ),
    )
    require(
        missing_receipt["final_state"] is None,
        "missing receipt manufactured a final state",
        failures,
    )
    results.append({"name": "publish_before_final_receipt", "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        write_fixture(root, receipt=receipt_text())
        final_verifier_called = {"value": False}

        def premature_final_verifier(_envelope: dict[str, Any]) -> bool:
            final_verifier_called["value"] = True
            return True

        packet = fixture_packet(
            root,
            authorization="",
            trusted_final_receipt_verifier=premature_final_verifier,
        )
        require(
            packet["promotion_ready"] is True
            and packet["release_publish_authorized"] is False
            and packet["final_receipt_verified"] is False
            and packet["release_status"] == NOT_RELEASED
            and "pre_release_authorization_shape_valid"
            in packet["release_publish_blocking_reasons"]
            and final_verifier_called["value"] is False,
            "trusted final receipt retroactively bypassed missing publish authorization",
            failures,
        )
    results.append(
        {
            "name": "trusted_final_receipt_cannot_bypass_missing_authorization",
            "pass": True,
        }
    )

    authorization_cases: tuple[tuple[str, dict[str, Any], str], ...] = (
        (
            "authorization_commit_mismatch",
            {"commit": COMMIT_B},
            "pre_release_authorization_commit_matches_expected",
        ),
        (
            "authorization_tag_mismatch",
            {"release_tag": "v1.0.1-other"},
            "pre_release_authorization_tag_matches_expected",
        ),
        (
            "authorization_denied",
            {"decision": "DENIED"},
            "pre_release_authorization_decision_authorized",
        ),
        (
            "authorization_untrusted_source",
            {"source": "github_environment_protected_secret"},
            "pre_release_authorization_external_source_recognized",
        ),
        (
            "authorization_unverified_readback",
            {"readback_verified": False},
            "pre_release_authorization_readback_claimed",
        ),
        (
            "authorization_matrix_hash_mismatch",
            {"matrix_sha256": "d" * 64},
            "pre_release_authorization_matrix_hash_matches",
        ),
        (
            "authorization_ledger_hash_mismatch",
            {"defect_ledger_sha256": "e" * 64},
            "pre_release_authorization_defect_ledger_hash_matches",
        ),
        (
            "authorization_evidence_manifest_hash_mismatch",
            {"release_evidence_manifest_sha256": "e" * 64},
            "pre_release_authorization_release_evidence_manifest_hash_matches",
        ),
        (
            "authorization_artifact_manifest_hash_mismatch",
            {"artifact_manifest_sha256": "e" * 64},
            "pre_release_authorization_artifact_manifest_hash_matches",
        ),
        (
            "authorization_verification_hash_mismatch",
            {"verification_hash": "f" * 64},
            "pre_release_authorization_verification_hash_matches",
        ),
        (
            "authorization_same_identity",
            {"verified_by": "release-owner"},
            "pre_release_authorization_independently_verified",
        ),
    )
    for name, overrides, blocker in authorization_cases:
        with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
            root = Path(raw)
            write_fixture(root)
            packet = fixture_packet(root, authorization=authorization_json(**overrides))
            require(
                packet["promotion_ready"] is True
                and packet["release_publish_authorized"] is False
                and blocker in packet["release_publish_blocking_reasons"],
                f"{name}: invalid pre-release authorization bypassed gate",
                failures,
            )
        results.append({"name": name, "pass": True})

    malformed_authorizations = (
        (
            "authorization_malformed_json",
            "{",
            "pre_release_authorization_shape_valid",
        ),
        (
            "authorization_duplicate_key",
            authorization_json()[:-1] + ',"decision":"AUTHORIZED"}',
            "pre_release_authorization_shape_valid",
        ),
        (
            "authorization_integer_readback",
            authorization_json(readback_verified=1),
            "pre_release_authorization_readback_claimed",
        ),
    )
    for name, authorization, blocker in malformed_authorizations:
        with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
            root = Path(raw)
            write_fixture(root)
            packet = fixture_packet(root, authorization=authorization)
            require(
                packet["release_publish_authorized"] is False
                and blocker in packet["release_publish_blocking_reasons"],
                f"{name}: malformed authorization bypassed gate",
                failures,
            )
        results.append({"name": name, "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        write_fixture(root)
        packet = fixture_packet(root, trusted_authorization_verifier=None)
        require(
            packet["promotion_ready"] is True
            and packet["observed"]["pre_release_authorization"][
                "readback_claimed"
            ]
            is True
            and packet["observed"]["pre_release_authorization"][
                "trusted_readback"
            ]
            is False
            and packet["release_publish_authorized"] is False
            and "pre_release_authorization_trusted_readback"
            in packet["release_publish_blocking_reasons"],
            "self-claimed authorization readback bypassed trusted verifier",
            failures,
        )
    results.append({"name": "authorization_self_claim_without_verifier", "pass": True})

    receipt_cases: tuple[tuple[str, dict[str, str], str], ...] = (
        (
            "receipt_main_commit_mismatch",
            {"main_commit": COMMIT_B},
            "receipt_main_commit_matches_expected",
        ),
        (
            "receipt_test_commit_mismatch",
            {"test_commit": COMMIT_B},
            "receipt_test_commit_matches_expected",
        ),
        (
            "receipt_tag_mismatch",
            {"release_tag": "v1.0.1-other"},
            "receipt_release_tag_matches_expected",
        ),
        (
            "receipt_not_complete",
            {"final_state": "BLOCKED_EXTERNALLY"},
            "final_release_receipt_complete",
        ),
        (
            "receipt_not_canonical",
            {"canonical_state_changed": "false"},
            "receipt_canonical_state_changed",
        ),
        (
            "receipt_open_p1",
            {"p1": "[CUR-C1-001]"},
            "receipt_p0_p1_p2_clear",
        ),
        (
            "receipt_unapproved",
            {"approved_by": ""},
            "receipt_approved_by_present",
        ),
        (
            "receipt_unverified",
            {"verified_by": ""},
            "receipt_verified_by_present",
        ),
        (
            "receipt_same_identity",
            {"verified_by": "owner-attestation"},
            "receipt_independently_verified",
        ),
    )
    for name, overrides, blocker in receipt_cases:
        with_fixture(
            failures,
            name,
            lambda root, values=overrides: write_fixture(
                root, receipt=receipt_text(**values)
            ),
            lambda packet, expected=blocker: (
                packet["promotion_ready"] is True
                and packet["release_publish_authorized"] is True
                and packet["final_receipt_verified"] is False
                and expected in packet["final_receipt_blocking_reasons"]
            ),
        )
        results.append({"name": name, "pass": True})

    malformed_receipts = (
        (
            "receipt_unterminated_flow",
            receipt_text() + "malformed: [unterminated\n",
        ),
        (
            "receipt_multiple_yaml_documents",
            receipt_text() + "---\nFINAL_STATE: COMPLETE\n",
        ),
        (
            "receipt_unsafe_yaml_tag",
            receipt_text().replace(
                "release_version: 1.0.0",
                "release_version: !!python/object/apply:os.system [id]",
            ),
        ),
        (
            "receipt_unknown_top_level_key",
            receipt_text() + "unknown_key: forbidden\n",
        ),
        (
            "receipt_duplicate_top_level_key",
            receipt_text() + "FINAL_STATE: COMPLETE\n",
        ),
    )
    for name, malformed_receipt in malformed_receipts:
        with_fixture(
            failures,
            name,
            lambda root, text=malformed_receipt: write_fixture(
                root,
                receipt=text,
            ),
            lambda packet: (
                packet["release_publish_authorized"] is True
                and packet["final_receipt_verified"] is False
                and "final_release_receipt_shape_valid"
                in packet["final_receipt_blocking_reasons"]
            ),
        )
        results.append({"name": name, "pass": True})

    for group in (
        "deployment",
        "platform",
        "research",
        "career",
        "quant",
        "tests",
        "security",
        "migrations",
        "mis_dogfooding",
        "external_writes",
        "defects",
    ):
        name = f"receipt_missing_{group}_group"
        missing_group_receipt = receipt_without_group(receipt_text(), group)
        with_fixture(
            failures,
            name,
            lambda root, text=missing_group_receipt: write_fixture(
                root,
                receipt=text,
            ),
            lambda packet: (
                packet["final_receipt_verified"] is False
                and "final_release_receipt_shape_valid"
                in packet["final_receipt_blocking_reasons"]
            ),
        )
        results.append({"name": name, "pass": True})

    receipt_completion_cases = (
        ("receipt_platform_incomplete", {"platform_complete": "false"}),
        ("receipt_security_incomplete", {"security_status": "FAILED"}),
        ("receipt_migration_incomplete", {"migration_status": "PENDING"}),
        ("receipt_dogfood_incomplete", {"dogfood_status": "NOT_RUN"}),
    )
    for name, overrides in receipt_completion_cases:
        with_fixture(
            failures,
            name,
            lambda root, values=overrides: write_fixture(
                root,
                receipt=receipt_text(**values),
            ),
            lambda packet: (
                packet["requirements"]["final_receipt"][
                    "final_release_receipt_shape_valid"
                ]
                is True
                and packet["final_receipt_verified"] is False
                and "final_release_receipt_definition_of_finished_complete"
                in packet["final_receipt_blocking_reasons"]
            ),
        )
        results.append({"name": name, "pass": True})

    receipt_dof_mutations = (
        ("receipt_release_version_blank", "release_version: 1.0.0", "release_version:"),
        ("receipt_repository_blank", "repository: example/agentops-mis", "repository:"),
        (
            "receipt_deployment_readback_blank",
            "  health_readback: deploy-health-001",
            "  health_readback:",
        ),
        (
            "receipt_research_incomplete",
            "research:\n  complete: true",
            "research:\n  complete: false",
        ),
        (
            "receipt_career_incomplete",
            "career:\n  complete: true",
            "career:\n  complete: false",
        ),
        (
            "receipt_quant_incomplete",
            "quant:\n  complete: true",
            "quant:\n  complete: false",
        ),
        ("receipt_test_reports_empty", "  reports: [tests-report-001]", "  reports: []"),
        (
            "receipt_external_write_blank",
            "  github: github-write-001",
            "  github:",
        ),
        ("receipt_p3_open", "  p3: []", "  p3: [CUR-P3-001]"),
        ("receipt_docs_empty", "docs: [release-doc-001]", "docs: []"),
        ("receipt_checksums_empty", "checksums: [checksums-001]", "checksums: []"),
    )
    for name, original, replacement in receipt_dof_mutations:
        mutated_receipt = receipt_text().replace(original, replacement, 1)
        require(
            mutated_receipt != receipt_text(),
            f"{name}: fixture mutation did not apply",
            failures,
        )
        with_fixture(
            failures,
            name,
            lambda root, text=mutated_receipt: write_fixture(root, receipt=text),
            lambda packet: (
                packet["requirements"]["final_receipt"][
                    "final_release_receipt_shape_valid"
                ]
                is True
                and packet["final_receipt_verified"] is False
                and "final_release_receipt_definition_of_finished_complete"
                in packet["final_receipt_blocking_reasons"]
            ),
        )
        results.append({"name": name, "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        receipt_value = receipt_text()
        write_fixture(root)
        packet = fixture_packet(
            root,
            final_receipt_record=receipt_record(
                receipt_value,
                raw_sha256="f" * 64,
            ),
        )
        require(
            packet["release_publish_authorized"] is True
            and packet["final_receipt_verified"] is False
            and "final_release_receipt_raw_digest_matches"
            in packet["final_receipt_blocking_reasons"],
            "receipt raw-digest mismatch bypassed final gate",
            failures,
        )
    results.append({"name": "receipt_raw_digest_mismatch", "pass": True})

    malformed_receipt_records: tuple[tuple[str, object], ...] = (
        ("receipt_record_raw_string_rejected", receipt_text()),
        (
            "receipt_record_unknown_key_rejected",
            {**receipt_record(receipt_text()), "unknown": "forbidden"},
        ),
        (
            "receipt_record_missing_manifest_rejected",
            {
                key: value
                for key, value in receipt_record(receipt_text()).items()
                if key != "artifact_manifest_sha256"
            },
        ),
    )
    for name, malformed_record in malformed_receipt_records:
        with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
            root = Path(raw)
            write_fixture(root)
            packet = fixture_packet(root, final_receipt_record=malformed_record)
            require(
                packet["release_publish_authorized"] is True
                and packet["final_receipt_verified"] is False
                and "final_release_receipt_record_shape_valid"
                in packet["final_receipt_blocking_reasons"],
                f"{name}: malformed external record bypassed final gate",
                failures,
            )
        results.append({"name": name, "pass": True})

    final_manifest_cases = (
        (
            "receipt_evidence_manifest_mismatch",
            receipt_record(
                receipt_text(),
                evidence_manifest_sha256="e" * 64,
            ),
            "receipt_release_evidence_manifest_hash_matches",
        ),
        (
            "receipt_artifact_manifest_mismatch",
            receipt_record(
                receipt_text(),
                artifact_manifest_sha256="e" * 64,
            ),
            "receipt_artifact_manifest_hash_matches",
        ),
    )
    for name, record, blocker in final_manifest_cases:
        with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
            root = Path(raw)
            write_fixture(root)
            packet = fixture_packet(root, final_receipt_record=record)
            require(
                packet["release_publish_authorized"] is True
                and packet["final_receipt_verified"] is False
                and blocker in packet["final_receipt_blocking_reasons"],
                f"{name}: mismatched manifest bypassed final gate",
                failures,
            )
        results.append({"name": name, "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        write_fixture(root, receipt=receipt_text())
        packet = fixture_packet(root, trusted_final_receipt_verifier=None)
        require(
            packet["release_publish_authorized"] is True
            and packet["observed"]["final_release_receipt"][
                "trusted_readback"
            ]
            is False
            and packet["final_receipt_verified"] is False
            and packet["release_status"] == NOT_RELEASED
            and "final_release_receipt_trusted_readback"
            in packet["final_receipt_blocking_reasons"],
            "tracked Final Pack receipt bypassed trusted verifier",
            failures,
        )
    results.append({"name": "final_receipt_without_trusted_verifier", "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        forged_receipt = receipt_text()
        write_fixture(root, receipt=forged_receipt)
        authorization_path = root / AUTHORIZATION_CANDIDATE_RELATIVE_PATH
        authorization_path.parent.mkdir(parents=True, exist_ok=True)
        authorization_path.write_text(authorization_json(), encoding="utf-8")
        verifier_called = {"authorization": False, "receipt": False}

        def forged_authorization_verifier(_envelope: dict[str, Any]) -> bool:
            verifier_called["authorization"] = True
            return True

        def forged_receipt_verifier(_envelope: dict[str, Any]) -> bool:
            verifier_called["receipt"] = True
            return True

        packet = bind_current_release_authority(
            legacy_packet(),
            root=root,
            expected_commit=COMMIT_A,
            expected_tag=TAG,
            expected_release_evidence_manifest_sha256=EVIDENCE_MANIFEST_SHA256,
            expected_artifact_manifest_sha256=ARTIFACT_MANIFEST_SHA256,
            trusted_authorization_verifier=forged_authorization_verifier,
            trusted_final_receipt_verifier=forged_receipt_verifier,
        )
        require(
            packet["promotion_ready"] is True
            and packet["release_publish_authorized"] is False
            and packet["final_receipt_verified"] is False
            and packet["observed"]["pre_release_authorization"]["present"]
            is False
            and packet["observed"]["final_release_receipt"][
                "external_record_present"
            ]
            is False
            and verifier_called == {"authorization": False, "receipt": False},
            "forged repository-tracked authorization/receipt became authority",
            failures,
        )
    results.append({"name": "tracked_authority_placeholders_ignored", "pass": True})

    with_fixture(
        failures,
        "duplicate_matrix_marker",
        lambda root: write_fixture(
            root,
            matrix=matrix_text() + "\nCurrent candidate state: **RELEASED**.\n",
            receipt=receipt_text(),
        ),
        lambda packet: (
            packet["promotion_ready"] is False
            and "matrix_state_marker_valid" in packet["promotion_blocking_reasons"]
        ),
    )
    results.append({"name": "duplicate_matrix_marker", "pass": True})

    matrix_ambiguities = (
        ("matrix_marker_trailing_space", "Current candidate state: **NOT_RELEASED**. "),
        ("matrix_marker_blockquote", "> Current candidate state: **NOT_RELEASED**."),
        ("matrix_marker_dash_list", "- Current candidate state: **NOT_RELEASED**."),
        ("matrix_marker_star_list", "* Current candidate state: **NOT_RELEASED**."),
        ("matrix_marker_nbsp", "Current\u00a0candidate state: **NOT_RELEASED**."),
        ("matrix_marker_narrow_nbsp", "Current\u202fcandidate state: **NOT_RELEASED**."),
        ("matrix_marker_zero_width", "Current\u200bcandidate state: **NOT_RELEASED**."),
        ("matrix_marker_fullwidth_colon", "Current candidate state： **NOT_RELEASED**."),
        ("matrix_marker_markdown_obfuscation", "Current **candidate** state: **NOT_RELEASED**."),
        ("matrix_marker_html_space", "Current&nbsp;candidate state: **NOT_RELEASED**."),
        ("matrix_marker_html_colon", "Current candidate state&colon; **NOT_RELEASED**."),
    )
    for name, conflicting_line in matrix_ambiguities:
        with_fixture(
            failures,
            name,
            lambda root, line=conflicting_line: write_fixture(
                root,
                matrix=matrix_text() + f"\n{line}\n",
                receipt=receipt_text(),
            ),
            lambda packet: (
                packet["promotion_ready"] is False
                and "matrix_state_marker_valid"
                in packet["promotion_blocking_reasons"]
            ),
        )
        results.append({"name": name, "pass": True})

    with_fixture(
        failures,
        "malformed_ledger_row",
        lambda root: write_fixture(
            root,
            ledger=ledger_text(row="| CUR-BROKEN | P0 | too few |"),
            receipt=receipt_text(),
        ),
        lambda packet: (
            packet["promotion_ready"] is False
            and "defect_ledger_shape_valid" in packet["promotion_blocking_reasons"]
        ),
    )
    results.append({"name": "malformed_ledger_row", "pass": True})

    ledger_ambiguities = (
        (
            "ledger_noncanonical_id",
            ledger_text(row="| BAD-001 | P0 | lane | finding | close | OPEN |"),
        ),
        (
            "ledger_indented_current_row",
            ledger_text(row="  | CUR-HIDDEN-001 | P0 | lane | finding | close | OPEN |"),
        ),
        (
            "ledger_lowercase_current_id",
            ledger_text(row="| cur-p0-001 | P0 | lane | finding | close | OPEN |"),
        ),
        (
            "ledger_post_table_blockquote_row",
            ledger_text().replace(
                "\n## Retained history",
                "\n> | CUR-HIDDEN-001 | P0 | lane | finding | close | OPEN |\n## Retained history",
            ),
        ),
        (
            "ledger_post_table_list_row",
            ledger_text().replace(
                "\n## Retained history",
                "\n- | CUR-HIDDEN-001 | P0 | lane | finding | close | OPEN |\n## Retained history",
            ),
        ),
        (
            "ledger_post_table_plain_row",
            ledger_text().replace(
                "\n## Retained history",
                "\nCUR-HIDDEN-001 P0 OPEN\n## Retained history",
            ),
        ),
        (
            "ledger_similar_duplicate_heading",
            ledger_text()
            + "\n## current candidate blockers\n\n"
            + "| CUR-HIDDEN-001 | P0 | lane | finding | close | OPEN |\n",
        ),
        (
            "ledger_unicode_duplicate_heading",
            ledger_text()
            + "\n＃＃ Current\u00a0candidate blockers\n\n"
            + "| CUR-HIDDEN-001 | P0 | lane | finding | close | OPEN |\n",
        ),
        (
            "ledger_blockquoted_duplicate_heading",
            ledger_text()
            + "\n> ## Current candidate blockers\n\n"
            + "> | CUR-HIDDEN-001 | P0 | lane | finding | close | OPEN |\n",
        ),
        (
            "ledger_html_duplicate_heading",
            ledger_text()
            + "\n## Current&nbsp;candidate blockers\n\n"
            + "| CUR-HIDDEN-001 | P0 | lane | finding | close | OPEN |\n",
        ),
        (
            "ledger_markdown_duplicate_heading",
            ledger_text()
            + "\n## Current **candidate** blockers\n\n"
            + "| CUR-HIDDEN-001 | P0 | lane | finding | close | OPEN |\n",
        ),
        (
            "ledger_fake_subheading_hidden_row",
            ledger_text().replace(
                "\n## Retained history",
                "\n### Similar external gates\n> | CUR-HIDDEN-001 | P0 | lane | finding | close | OPEN |\n## Retained history",
            ),
        ),
        (
            "ledger_exact_subheading_hidden_current_id",
            ledger_text().replace(
                "\n## Retained history",
                "\n### Current external gates (isolated; never internal defect waivers)\nCUR-HIDDEN-001 P0 OPEN\n## Retained history",
            ),
        ),
    )
    for name, ambiguous_ledger in ledger_ambiguities:
        with_fixture(
            failures,
            name,
            lambda root, text=ambiguous_ledger: write_fixture(
                root,
                ledger=text,
                receipt=receipt_text(),
            ),
            lambda packet: (
                packet["promotion_ready"] is False
                and "defect_ledger_shape_valid"
                in packet["promotion_blocking_reasons"]
            ),
        )
        results.append({"name": name, "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        write_fixture(root, receipt=receipt_text())
        packet = fixture_packet(root, ready=False)
        require(
            packet["promotion_ready"] is False
            and "legacy_ready_to_merge" in packet["promotion_blocking_reasons"],
            "legacy NOT_READY bypassed current binder",
            failures,
        )
    results.append({"name": "legacy_not_ready_veto", "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        write_fixture(root)
        tampered_legacy = legacy_packet()
        tampered_legacy["requirements"]["ci_successful"] = False
        packet = bind_current_release_authority(
            tampered_legacy,
            root=root,
            expected_commit=COMMIT_A,
            expected_tag=TAG,
        )
        require(
            packet["promotion_ready"] is False
            and packet["legacy_merge_ready"] is False
            and "legacy_release_state_shape_valid"
            in packet["promotion_blocking_reasons"],
            "internally inconsistent legacy packet bypassed binder",
            failures,
        )
    results.append({"name": "tampered_legacy_packet_veto", "pass": True})

    for name, mutate in (
        (
            "tampered_legacy_observation_veto",
            lambda packet: packet["observed"]["ci"].update(
                {"conclusion": "failure"}
            ),
        ),
        (
            "tampered_legacy_extra_key_veto",
            lambda packet: packet.update({"current_authority": True}),
        ),
    ):
        with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
            root = Path(raw)
            write_fixture(root)
            tampered = legacy_packet()
            mutate(tampered)
            packet = bind_current_release_authority(
                tampered,
                root=root,
                expected_commit=COMMIT_A,
                expected_tag=TAG,
            )
            require(
                packet["promotion_ready"] is False
                and packet["legacy_merge_ready"] is False
                and "legacy_release_state_shape_valid"
                in packet["promotion_blocking_reasons"],
                f"{name}: non-canonical legacy packet bypassed binder",
                failures,
            )
        results.append({"name": name, "pass": True})

    for name, relative_path, observation_key, blocker in (
        (
            "matrix_authority_symlink_veto",
            MATRIX_RELATIVE_PATH,
            "matrix",
            "matrix_present",
        ),
        (
            "ledger_authority_symlink_veto",
            LEDGER_RELATIVE_PATH,
            "defect_ledger",
            "defect_ledger_present",
        ),
    ):
        with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
            base = Path(raw)
            root = base / "root"
            outside = base / "outside"
            write_fixture(root, receipt=receipt_text())
            write_fixture(outside, receipt=receipt_text())
            authority_path = root / relative_path
            authority_path.unlink()
            authority_path.symlink_to(outside / relative_path)
            packet = fixture_packet(root)
            require(
                packet["promotion_ready"] is False
                and packet["release_publish_authorized"] is False
                and packet["observed"][observation_key]["present"] is False
                and blocker in packet["promotion_blocking_reasons"],
                f"{name}: symlinked authority file bypassed the binder",
                failures,
            )
        results.append({"name": name, "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        base = Path(raw)
        root = base / "root"
        outside = base / "outside"
        write_fixture(outside, receipt=receipt_text())
        root.mkdir()
        (root / "docs").symlink_to(outside / "docs", target_is_directory=True)
        packet = fixture_packet(root)
        require(
            packet["promotion_ready"] is False
            and packet["release_publish_authorized"] is False
            and packet["observed"]["matrix"]["present"] is False
            and packet["observed"]["defect_ledger"]["present"] is False,
            "authority_parent_symlink_veto: parent symlink bypassed the binder",
            failures,
        )
    results.append({"name": "authority_parent_symlink_veto", "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        write_fixture(root)
        matrix_path = root / MATRIX_RELATIVE_PATH
        matrix_path.unlink()
        matrix_path.mkdir()
        packet = bind_current_release_authority(
            legacy_packet(),
            root=root,
            expected_commit=COMMIT_A,
            expected_tag=TAG,
        )
        require(
            packet["promotion_ready"] is False
            and packet["observed"]["matrix"]["present"] is False,
            "matrix_non_regular_veto: directory authority bypassed the binder",
            failures,
        )
    results.append({"name": "matrix_non_regular_veto", "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        write_fixture(root)
        matrix_path = root / MATRIX_RELATIVE_PATH
        matrix_path.unlink()
        os.mkfifo(matrix_path)
        fifo_program = """
import json
import sys
from pathlib import Path
from current_release_authority import bind_current_release_authority
from current_release_authority_smoke import COMMIT_A, TAG, legacy_packet
packet = bind_current_release_authority(
    legacy_packet(),
    root=Path(sys.argv[1]),
    expected_commit=COMMIT_A,
    expected_tag=TAG,
)
print(json.dumps({
    "promotion_ready": packet["promotion_ready"],
    "matrix_present": packet["observed"]["matrix"]["present"],
}))
"""
        try:
            fifo_process = subprocess.run(
                [sys.executable, "-c", fifo_program, str(root)],
                cwd=ROOT,
                env={**os.environ, "PYTHONPATH": str(ROOT / "scripts")},
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
        except subprocess.TimeoutExpired:
            fifo_process = None
        fifo_result: dict[str, Any] = {}
        if (
            fifo_process is not None
            and fifo_process.returncode == 0
            and fifo_process.stdout
        ):
            try:
                parsed_fifo_result = json.loads(fifo_process.stdout)
            except json.JSONDecodeError:
                parsed_fifo_result = None
            if isinstance(parsed_fifo_result, dict):
                fifo_result = parsed_fifo_result
        require(
            fifo_process is not None
            and fifo_result.get("promotion_ready") is False
            and fifo_result.get("matrix_present") is False,
            "matrix_fifo_veto: FIFO authority blocked or bypassed the binder",
            failures,
        )
    results.append({"name": "matrix_fifo_veto", "pass": True})

    with tempfile.TemporaryDirectory(prefix="agentops-current-release-") as raw:
        root = Path(raw)
        write_fixture(root)
        (root / MATRIX_RELATIVE_PATH).write_text(
            "x" * 1_048_577,
            encoding="utf-8",
        )
        packet = bind_current_release_authority(
            legacy_packet(),
            root=root,
            expected_commit=COMMIT_A,
            expected_tag=TAG,
        )
        require(
            packet["promotion_ready"] is False
            and packet["observed"]["matrix"]["present"] is False,
            "matrix_oversized_veto: oversized authority bypassed the binder",
            failures,
        )
    results.append({"name": "matrix_oversized_veto", "pass": True})
    return results


def git_head() -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    return (proc.stdout or "").strip() if proc.returncode == 0 else ""


def validate_workflow_wiring(failures: list[str]) -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8") if WORKFLOW.exists() else ""
    ci = CI_WORKFLOW.read_text(encoding="utf-8") if CI_WORKFLOW.exists() else ""
    authority_source = (ROOT / "scripts/current_release_authority.py").read_text(
        encoding="utf-8"
    )
    require(bool(workflow), "private Host release workflow is missing", failures)
    require(bool(ci), "CI workflow is missing", failures)
    require(
        "_read(root / RECEIPT_RELATIVE_PATH)" not in authority_source
        and "_read(root / AUTHORIZATION_CANDIDATE_RELATIVE_PATH)"
        not in authority_source,
        "core authority still reads repository-tracked self-attestation files",
        failures,
    )
    require(
        "python3 scripts/current_release_authority_smoke.py" in ci,
        "CI does not exercise current release authority smoke",
        failures,
    )
    require(
        '- "integration/**"' in ci,
        "CI push trigger does not cover integration branches",
        failures,
    )
    first_mutation = workflow.find("gh release create")
    first_strict = workflow.find(STRICT_COMMAND)
    require(first_mutation >= 0, "release workflow missing gh release create", failures)
    require(
        first_strict >= 0 and first_strict < first_mutation,
        "strict current-authority gate is not before first release mutation",
        failures,
    )
    require(
        workflow.count("--require-release-publish-authorized") >= 1
        and workflow.count("verify_release_authority") >= 3,
        "release workflow must gate both draft creation and public promotion",
        failures,
    )
    require(
        '--expected-head "$GITHUB_SHA"' in workflow
        and '--expected-tag "$RELEASE_TAG"' in workflow,
        "release workflow does not bind authority to exact head and tag",
        failures,
    )
    require(
        FORBIDDEN_AUTHORIZATION_ENV not in workflow
        and "secrets.AGENTOPS_PRE_RELEASE_AUTHORIZATION_RECEIPT" not in workflow,
        "repository-controlled JSON secret must not act as a trusted verifier",
        failures,
    )
    build_start = workflow.find("  build-preview:")
    publish_start = workflow.find("  publish:")
    build_block = (
        workflow[build_start:publish_start]
        if build_start >= 0 and publish_start > build_start
        else ""
    )
    publish_block = workflow[publish_start:] if publish_start >= 0 else ""
    require(
        "permissions:\n      contents: read" in build_block,
        "build-preview job is not contents:read",
        failures,
    )
    require(
        "permissions:\n      contents: write" in publish_block,
        "publish job lacks its isolated contents:write permission",
        failures,
    )
    require(
        "environment: private-host-release" in publish_block,
        "publish job is not bound to the protected release environment",
        failures,
    )
    require(
        "persist-credentials: false" in publish_block,
        "publish checkout persists write credentials",
        failures,
    )
    download_index = workflow.find("actions/download-artifact@v4", publish_start)
    require(
        first_strict >= 0 and download_index >= 0 and first_strict < download_index,
        "publish authorization is not checked before candidate download",
        failures,
    )
    require(
        "; then\n            exit 1\n          fi\n          release_created=true"
        in publish_block,
        "create failure can infer ownership instead of failing without cleanup ownership",
        failures,
    )
    create_failure_start = publish_block.find(
        'if ! GH_TOKEN="${{ github.token }}" gh release create'
    )
    create_success_assignment = publish_block.find(
        "release_created=true",
        create_failure_start,
    )
    create_failure_block = (
        publish_block[create_failure_start:create_success_assignment]
        if create_failure_start >= 0 and create_success_assignment > create_failure_start
        else ""
    )
    require(
        "gh release view" not in create_failure_block,
        "create-failure branch still claims another actor's draft by readback",
        failures,
    )
    require(
        "AgentOps-Release-Owner: ${GITHUB_RUN_ID}:${GITHUB_RUN_ATTEMPT}"
        in publish_block
        and 'current_release_id="$(GH_TOKEN=' in publish_block
        and '[ "$current_release_id" != "$release_id" ]' in publish_block
        and "immutable database ID is not owned by this run" in publish_block
        and "Refusing to delete release without this run's unique ownership marker"
        in publish_block,
        "release cleanup is not guarded by immutable release ID plus run marker",
        failures,
    )
    edit_index = publish_block.find("gh release edit")
    public_state_index = publish_block.find(
        'gh release view "$RELEASE_TAG" --json isDraft',
        edit_index,
    )
    public_download_index = publish_block.find(
        'gh release download "$RELEASE_TAG" --dir "$public_roundtrip"',
        edit_index,
    )
    public_digest_index = publish_block.find(
        'public_manifest="$(asset_manifest "$public_roundtrip")"',
        edit_index,
    )
    public_install_index = publish_block.find(
        'sh "$public_roundtrip/install-agentops-mis-private-host.sh"',
        edit_index,
    )
    success_index = publish_block.rfind("success=true")
    require(
        0 <= edit_index < public_state_index < public_download_index
        < public_digest_index < public_install_index < success_index,
        "public promotion lacks ordered state readback, fresh download, digest check, install, and success",
        failures,
    )
    require(
        'test "$public_manifest" = "$draft_manifest"' in publish_block
        and 'test "$public_manifest" = "$candidate_manifest"' in publish_block,
        "public release asset digests are not exact-equal to draft and build candidates",
        failures,
    )
    production_consumers = (
        "scripts/release_evidence_packet_smoke.py",
        "scripts/merge_readiness_status_smoke.py",
        "scripts/commercial_current_evidence_status_smoke.py",
        "scripts/commercial_promotion_preflight_smoke.py",
        "scripts/commercial_promotion_packet_smoke.py",
    )
    for relative in production_consumers:
        source = (ROOT / relative).read_text(encoding="utf-8")
        require(
            "build_legacy_merge_readiness_state(" in source
            and "bind_current_release_authority(" in source,
            f"{relative} does not bind explicit legacy evidence to current authority",
            failures,
        )
        require(
            "build_release_effective_state(" not in source,
            f"{relative} still calls the unqualified release-state builder",
            failures,
        )
        require(
            'effective["eligible"]' not in source
            and "effective['eligible']" not in source,
            f"{relative} still consumes an unqualified eligible verdict",
            failures,
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-promotion-ready", action="store_true")
    parser.add_argument("--require-release-publish-authorized", action="store_true")
    parser.add_argument("--require-final-receipt-verified", action="store_true")
    parser.add_argument("--expected-head", default=None)
    parser.add_argument("--expected-tag", default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    failures: list[str] = []
    fixture_results = exercise_fixtures(failures)
    validate_workflow_wiring(failures)
    actual_head = git_head()
    expected_head = args.expected_head or actual_head
    require(
        expected_head == actual_head,
        "expected head does not match the checked-out commit",
        failures,
    )
    current = bind_current_release_authority(
        current_checkout_legacy_packet(expected_head),
        root=ROOT,
        expected_commit=expected_head,
        expected_tag=args.expected_tag,
    )
    require(
        current["observed"]["defect_ledger"]["shape_valid"] is True
        and current["observed"]["defect_ledger"]["open_current_defect_ids"]
        == [
            "CUR-C0-001",
            "CUR-C1-001",
            "CUR-C2-001",
            "CUR-C3-001",
            "CUR-JS-001",
            "CUR-PKG-001",
            "CUR-REL-001",
        ],
        "real current defect ledger did not parse to the exact seven open IDs",
        failures,
    )
    require(
        current["observed"]["pre_release_authorization"]["trusted_readback"]
        is False
        and current["observed"]["final_release_receipt"]["trusted_readback"]
        is False,
        "production CLI unexpectedly installed a trusted verifier",
        failures,
    )
    require(
        current["release_publish_authorized"] is False,
        "production CLI authorized publish without an external verifier adapter",
        failures,
    )
    if current["candidate_state"] == NOT_RELEASED:
        require(
            current["promotion_ready"] is False,
            "NOT_RELEASED current state became promotion-ready",
            failures,
        )
        require(
            current["release_publish_authorized"] is False,
            "NOT_RELEASED current state became publish-authorized",
            failures,
        )
        require(
            current["final_receipt_verified"] is False,
            "NOT_RELEASED current state accepted a final receipt",
            failures,
        )
    if args.require_promotion_ready:
        require(
            current["promotion_ready"] is True,
            "current canonical authority is not promotion-ready: "
            f"{current['promotion_blocking_reasons']}",
            failures,
        )
    if args.require_release_publish_authorized:
        require(
            current["release_publish_authorized"] is True,
            "current release publish is not authorized: "
            f"{current['release_publish_blocking_reasons']}",
            failures,
        )
    if args.require_final_receipt_verified:
        require(
            current["final_receipt_verified"] is True,
            "current post-release final receipt is not verified: "
            f"{current['final_receipt_blocking_reasons']}",
            failures,
        )

    output = {
        "ok": not failures,
        "operation": "current_release_authority_smoke",
        "schema_version": 3,
        "fixture_case_count": len(fixture_results),
        "fixture_results": fixture_results,
        "current_state": current,
        "strict": {
            "require_promotion_ready": args.require_promotion_ready,
            "require_release_publish_authorized": (
                args.require_release_publish_authorized
            ),
            "require_final_receipt_verified": args.require_final_receipt_verified,
        },
        "safety": {
            "read_only": True,
            "release_mutated": False,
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
