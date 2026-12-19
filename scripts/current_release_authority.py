#!/usr/bin/env python3
"""Bind legacy merge-readiness evidence to current platform release authority.

The v1.5 checklist remains historical parser input.  This module reads the
separate current platform truth, fails closed on missing or ambiguous sources,
and prevents an otherwise-green legacy packet from becoming an unqualified
promotion or release verdict.

Both authorization stages are deliberately fail-closed.  Repository-tracked
authorization/receipt placeholders are ignored.  Only explicit external
records, exact digest bindings, and independently trusted verifier readbacks
may authorize the first publish or verify the post-release Final Pack receipt.
The production CLI wires neither external adapter nor verifier today.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import stat
import unicodedata
from pathlib import Path
from typing import Any, Callable, Mapping

from release_effective_state import (
    READY_TO_MERGE,
    REQUIREMENT_KEYS,
    build_legacy_merge_readiness_state,
)


NOT_RELEASED = "NOT_RELEASED"
COMPLETE = "COMPLETE"
PROMOTION_CANDIDATE_STATES = (
    "READY_FOR_GOVERNED_RELEASE",
    "RELEASED",
)
CLOSED_DEFECT_STATES = (
    "CLOSED",
    "VERIFIED_CLOSED",
)

MATRIX_RELATIVE_PATH = Path(
    "docs/templates/platform/EXACT_RELEASE_ACCEPTANCE_MATRIX_V1.md"
)
LEDGER_RELATIVE_PATH = Path("docs/templates/platform/DEFECT_LEDGER_V1.md")
# Compatibility-only placeholder locations.  The binder never reads these as
# authority; tests use them to prove tracked self-attestations are ignored.
RECEIPT_RELATIVE_PATH = Path(
    "docs/templates/platform/FINAL_RELEASE_RECEIPT.yaml"
)
AUTHORIZATION_CANDIDATE_RELATIVE_PATH = Path(
    "docs/templates/platform/PRE_RELEASE_AUTHORIZATION_CANDIDATE.json"
)

PROMOTION_REQUIREMENT_KEYS = (
    "legacy_release_state_shape_valid",
    "legacy_ready_to_merge",
    "expected_commit_valid",
    "matrix_present",
    "matrix_state_marker_valid",
    "matrix_candidate_state_promotable",
    "defect_ledger_present",
    "defect_ledger_shape_valid",
    "no_open_current_defects",
)
PUBLISH_AUTHORIZATION_REQUIREMENT_KEYS = (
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
)
FINAL_RECEIPT_REQUIREMENT_KEYS = (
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
)

_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_TAG_RE = re.compile(r"^v[A-Za-z0-9._-]+$")
_MATRIX_STATE_RE = re.compile(
    r"^Current candidate state: \*\*([A-Z][A-Z0-9_]*)\*\*\.$"
)
_MATRIX_MARKER_LIKE_RE = re.compile(
    r"current[ \t]+candidate[ \t]+state[ \t]*:",
    re.IGNORECASE,
)
_DEFECT_ID_RE = re.compile(r"^CUR-[A-Z0-9][A-Z0-9-]*$")
_SAFE_REFERENCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@:+-]{0,199}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_AUTHORIZATION_KEYS = (
    "schema_version",
    "source",
    "action",
    "decision",
    "commit",
    "release_tag",
    "matrix_sha256",
    "defect_ledger_sha256",
    "release_evidence_manifest_sha256",
    "artifact_manifest_sha256",
    "authorization_id",
    "approval_reference",
    "verification_reference",
    "verification_hash",
    "approved_by",
    "verified_by",
    "readback_verified",
)
_AUTHORIZATION_SCHEMA = "pre-release-governed-authorization/v1"
_AUTHORIZATION_SOURCE = "external_governed_attestation"
_AUTHORIZATION_ACTION = "github_release_publish"
_AUTHORIZATION_HASH_KEYS = tuple(
    key for key in _AUTHORIZATION_KEYS if key != "verification_hash"
)
_FINAL_RECEIPT_RECORD_SCHEMA = "external-final-release-receipt/v1"
_FINAL_RECEIPT_RECORD_KEYS = (
    "schema_version",
    "raw_text",
    "raw_sha256",
    "release_evidence_manifest_sha256",
    "artifact_manifest_sha256",
)
_LEDGER_HEADER_CELLS = (
    "ID",
    "Severity",
    "Lane",
    "Current finding",
    "Required closure evidence",
    "Current state",
)
_TABLE_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
_LEDGER_EXTERNAL_HEADING = (
    "### Current external gates (isolated; never internal defect waivers)"
)
_RECEIPT_NESTED_KEYS = {
    "deployment": ("environment", "version", "health_readback"),
    "platform": (
        "complete",
        "template_runtime_version",
        "openjiuwen_runtime_version",
    ),
    "research": (
        "complete",
        "template_version",
        "profiles",
        "real_gpu_receipt",
    ),
    "career": (
        "complete",
        "template_version",
        "profiles",
        "episode_receipts",
    ),
    "quant": (
        "complete",
        "template_version",
        "profiles",
        "data_snapshot_receipts",
        "backtest_receipts",
    ),
    "tests": ("exact_commit", "summary", "reports"),
    "security": ("status", "sbom", "secret_scan", "reports"),
    "migrations": (
        "status",
        "backup_receipt",
        "upgrade_receipt",
        "rollback_receipt",
    ),
    "mis_dogfooding": ("status", "receipt"),
    "external_writes": ("github", "notion", "mis", "deployment"),
    "defects": ("p0", "p1", "p2", "p3"),
}
_RECEIPT_SCALAR_KEYS = (
    "FINAL_STATE",
    "release_version",
    "repository",
    "main_commit",
    "integration_commit",
    "release_tag",
    "docs",
    "checksums",
    "canonical_state_changed",
    "approved_by",
    "verified_by",
)
_RECEIPT_TOP_LEVEL_KEYS = (
    "FINAL_STATE",
    "release_version",
    "repository",
    "main_commit",
    "integration_commit",
    "release_tag",
    *_RECEIPT_NESTED_KEYS,
    "docs",
    "checksums",
    "canonical_state_changed",
    "approved_by",
    "verified_by",
)
_SUCCESS_STATES = {
    "COMPLETE",
    "COMPLETED",
    "PASS",
    "PASSED",
    "SUCCESS",
    "SUCCEEDED",
    "VERIFIED",
}
_SAFE_PLAIN_SCALAR_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9 ._/@:+-]{0,499}$"
)
_MAX_AUTHORITY_FILE_BYTES = 1_048_576
_RECEIPT_BOOLEAN_PATHS = {
    ("platform", "complete"),
    ("research", "complete"),
    ("career", "complete"),
    ("quant", "complete"),
    (None, "canonical_state_changed"),
}
_RECEIPT_LIST_PATHS = {
    ("research", "profiles"),
    ("career", "profiles"),
    ("career", "episode_receipts"),
    ("quant", "profiles"),
    ("quant", "data_snapshot_receipts"),
    ("quant", "backtest_receipts"),
    ("tests", "reports"),
    ("security", "reports"),
    ("defects", "p0"),
    ("defects", "p1"),
    ("defects", "p2"),
    ("defects", "p3"),
    (None, "docs"),
    (None, "checksums"),
}


def _read(root: Path, relative_path: Path) -> str | None:
    """Read one bounded, regular authority file without following symlinks."""

    relative = Path(relative_path)
    parts = relative.parts
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    cloexec = getattr(os, "O_CLOEXEC", 0)
    nonblock = getattr(os, "O_NONBLOCK", 0)
    if (
        relative.is_absolute()
        or not parts
        or any(part in {"", ".", ".."} for part in parts)
        or nofollow == 0
        or directory == 0
        or nonblock == 0
    ):
        return None

    directory_fd: int | None = None
    file_fd: int | None = None
    try:
        directory_fd = os.open(
            root,
            os.O_RDONLY | directory | nofollow | cloexec,
        )
        for component in parts[:-1]:
            next_fd = os.open(
                component,
                os.O_RDONLY | directory | nofollow | cloexec,
                dir_fd=directory_fd,
            )
            try:
                os.close(directory_fd)
            except OSError:
                try:
                    os.close(next_fd)
                except OSError:
                    pass
                raise
            directory_fd = next_fd

        path_metadata = os.stat(
            parts[-1],
            dir_fd=directory_fd,
            follow_symlinks=False,
        )
        if (
            not stat.S_ISREG(path_metadata.st_mode)
            or path_metadata.st_size > _MAX_AUTHORITY_FILE_BYTES
        ):
            return None
        file_fd = os.open(
            parts[-1],
            os.O_RDONLY | nofollow | cloexec | nonblock,
            dir_fd=directory_fd,
        )
        metadata = os.fstat(file_fd)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_size > _MAX_AUTHORITY_FILE_BYTES
            or (metadata.st_dev, metadata.st_ino)
            != (path_metadata.st_dev, path_metadata.st_ino)
        ):
            return None

        chunks: list[bytes] = []
        observed_bytes = 0
        while True:
            chunk = os.read(
                file_fd,
                min(65_536, _MAX_AUTHORITY_FILE_BYTES + 1 - observed_bytes),
            )
            if not chunk:
                break
            chunks.append(chunk)
            observed_bytes += len(chunk)
            if observed_bytes > _MAX_AUTHORITY_FILE_BYTES:
                return None
        final_metadata = os.fstat(file_fd)
        if (
            final_metadata.st_size != metadata.st_size
            or final_metadata.st_mtime_ns != metadata.st_mtime_ns
            or final_metadata.st_ctime_ns != metadata.st_ctime_ns
        ):
            return None
        return b"".join(chunks).decode("utf-8")
    except (FileNotFoundError, IsADirectoryError, OSError, UnicodeError, ValueError):
        return None
    finally:
        if file_fd is not None:
            try:
                os.close(file_fd)
            except OSError:
                pass
        if directory_fd is not None:
            try:
                os.close(directory_fd)
            except OSError:
                pass


def _sha256(text: str | None) -> str | None:
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _valid_commit(value: object) -> bool:
    return type(value) is str and bool(_COMMIT_RE.fullmatch(value))


def _valid_tag(value: object) -> bool:
    return type(value) is str and bool(_TAG_RE.fullmatch(value))


def _matrix_observation(text: str | None) -> dict[str, Any]:
    def marker_probe(line: str) -> bool:
        normalized = unicodedata.normalize("NFKC", html.unescape(line))
        without_format = "".join(
            character
            for character in normalized
            if unicodedata.category(character) != "Cf"
        )
        format_as_space = "".join(
            " " if unicodedata.category(character) == "Cf" else character
            for character in normalized
        )
        candidates = (without_format, format_as_space)
        return any(
            _MATRIX_MARKER_LIKE_RE.search(
                re.sub(r"\s+", " ", re.sub(r"[*_`~]", "", candidate))
            )
            for candidate in candidates
        )

    marker_like_lines = [
        line
        for line in (text or "").splitlines()
        if marker_probe(line)
    ]
    canonical_match = (
        _MATRIX_STATE_RE.fullmatch(marker_like_lines[0])
        if len(marker_like_lines) == 1
        else None
    )
    marker_valid = canonical_match is not None
    state = canonical_match.group(1) if canonical_match is not None else None
    return {
        "present": text is not None,
        "shape_valid": marker_valid,
        "candidate_state": state,
        "marker_like_count": len(marker_like_lines),
        "sha256": _sha256(text),
    }


def _section(text: str, heading: str) -> str | None:
    marker = f"## {heading}"
    lines = text.splitlines(keepends=True)
    offset = 0
    canonical_starts: list[int] = []
    marker_like_count = 0
    for line_with_ending in lines:
        line = line_with_ending.rstrip("\r\n")
        normalized = unicodedata.normalize("NFKC", html.unescape(line))
        normalized = "".join(
            " " if unicodedata.category(character) == "Cf" else character
            for character in normalized
        )
        normalized = re.sub(r"\s+", " ", normalized).strip()
        normalized = re.sub(r"[*_`~]", "", normalized)
        marker_probe = re.sub(r"^(?:[>*+-] )+", "", normalized)
        if marker_probe.casefold() == marker.casefold():
            marker_like_count += 1
        if line == marker:
            canonical_starts.append(offset)
        offset += len(line_with_ending)
    if marker_like_count != 1 or len(canonical_starts) != 1:
        return None
    start = canonical_starts[0] + len(marker)
    next_heading = re.search(r"(?m)^##\s+", text[start:])
    end = start + next_heading.start() if next_heading else len(text)
    return text[start:end]


def _normalize_table_cell(value: str) -> str:
    normalized = value.strip()
    while len(normalized) >= 2 and normalized[0] == "`" and normalized[-1] == "`":
        normalized = normalized[1:-1].strip()
    return normalized


def _strict_table_cells(line: str) -> list[str] | None:
    if not line.startswith("|") or not line.endswith("|"):
        return None
    return [cell.strip() for cell in line[1:-1].split("|")]


def _ledger_observation(text: str | None) -> dict[str, Any]:
    section = _section(text, "Current candidate blockers") if text is not None else None
    rows: list[tuple[str, str]] = []
    table_present = False
    separator_valid = False
    prelude_valid = False
    malformed_current_row = False
    if section is not None:
        lines = section.splitlines()
        header_indices = [
            index
            for index, line in enumerate(lines)
            if _strict_table_cells(line) == list(_LEDGER_HEADER_CELLS)
        ]
        table_present = len(header_indices) == 1
        if table_present:
            header_index = header_indices[0]
            prelude_valid = all(not line.strip() for line in lines[:header_index])
            separator_index = header_index + 1
            separator_cells = (
                _strict_table_cells(lines[separator_index])
                if separator_index < len(lines)
                else None
            )
            separator_valid = bool(
                separator_cells
                and len(separator_cells) == len(_LEDGER_HEADER_CELLS)
                and all(
                    _TABLE_SEPARATOR_CELL_RE.fullmatch(cell)
                    for cell in separator_cells
                )
            )
            data_start = separator_index + 1
            table_ended = False
            lower_subsection_started = False
            for line in lines[data_start:]:
                if not line.strip():
                    table_ended = True
                    continue
                if table_ended:
                    if line == _LEDGER_EXTERNAL_HEADING:
                        lower_subsection_started = True
                        continue
                    if (
                        (
                            not lower_subsection_started
                            and (
                                "|" in line
                                or re.match(
                                    r"^[ \t]*(?:[>*+-][ \t]+)*(?:`)?CUR-[A-Za-z0-9-]+\b",
                                    line,
                                )
                            )
                        )
                        or (
                            lower_subsection_started
                            and re.search(r"\bCUR-[A-Za-z0-9-]+\b", line)
                        )
                    ):
                        malformed_current_row = True
                    continue
                cells = _strict_table_cells(line)
                if (
                    cells is None
                    or len(cells) != len(_LEDGER_HEADER_CELLS)
                    or not all(cells)
                    or not _DEFECT_ID_RE.fullmatch(cells[0])
                ):
                    malformed_current_row = True
                    continue
                rows.append((cells[0], _normalize_table_cell(cells[-1])))
        else:
            malformed_current_row = any(line.strip() for line in lines)
    if any(not state for _defect_id, state in rows):
        malformed_current_row = True
    ids = [row[0] for row in rows]
    shape_valid = (
        section is not None
        and table_present
        and separator_valid
        and prelude_valid
        and not malformed_current_row
        and len(ids) == len(set(ids))
    )
    if not shape_valid:
        rows = []
    open_ids = [
        defect_id
        for defect_id, state in rows
        if state not in CLOSED_DEFECT_STATES
    ]
    return {
        "present": text is not None,
        "shape_valid": shape_valid,
        "current_defect_count": len(rows) if shape_valid else None,
        "open_current_defect_ids": open_ids if shape_valid else [],
        "sha256": _sha256(text),
    }


def _parse_receipt_list(value: str) -> list[str] | None:
    if value == "[]":
        return []
    if not (value.startswith("[") and value.endswith("]")):
        return None
    inner = value[1:-1]
    if not inner or inner.strip() != inner:
        return None
    items = inner.split(", ")
    if not items or any(not _safe_reference_present(item) for item in items):
        return None
    return items


def _parse_receipt_scalar(
    value: str,
    *,
    group: str | None,
    key: str,
) -> tuple[bool, Any]:
    if value != value.strip() or "\t" in value:
        return False, None
    path = (group, key)
    if path in _RECEIPT_BOOLEAN_PATHS:
        if value == "true":
            return True, True
        if value == "false":
            return True, False
        if value == "":
            return True, None
        return False, None
    if path in _RECEIPT_LIST_PATHS:
        if value == "":
            return True, None
        parsed_list = _parse_receipt_list(value)
        return parsed_list is not None, parsed_list
    if value == "":
        return True, None
    if not _SAFE_PLAIN_SCALAR_RE.fullmatch(value):
        return False, None
    return True, value


def _parse_strict_receipt_yaml(text: str) -> dict[str, Any] | None:
    """Parse only the Final Pack contract's closed, safe YAML subset."""

    if not text or "\r" in text or "\t" in text or "\x00" in text:
        return None
    lines = text.splitlines()
    if not lines or any(not line for line in lines):
        return None
    parsed: dict[str, Any] = {}
    current_group: str | None = None
    for line in lines:
        if line.startswith("  "):
            if current_group is None or line.startswith("   "):
                return None
            match = re.fullmatch(
                r"  ([A-Za-z_][A-Za-z0-9_]*):(?: (.*))?",
                line,
            )
            if match is None:
                return None
            key, raw_value = match.group(1), match.group(2) or ""
            allowed = _RECEIPT_NESTED_KEYS[current_group]
            group_values = parsed[current_group]
            if key not in allowed or key in group_values:
                return None
            valid, value = _parse_receipt_scalar(
                raw_value,
                group=current_group,
                key=key,
            )
            if not valid:
                return None
            group_values[key] = value
            continue
        if line.startswith((" ", "-", "?", ":", "#", "%", "---", "...")):
            return None
        match = re.fullmatch(
            r"([A-Za-z_][A-Za-z0-9_]*):(?: (.*))?",
            line,
        )
        if match is None:
            return None
        key, raw_value = match.group(1), match.group(2) or ""
        if key not in _RECEIPT_TOP_LEVEL_KEYS or key in parsed:
            return None
        if key in _RECEIPT_NESTED_KEYS:
            if raw_value:
                return None
            parsed[key] = {}
            current_group = key
            continue
        current_group = None
        valid, value = _parse_receipt_scalar(raw_value, group=None, key=key)
        if not valid:
            return None
        parsed[key] = value
    if tuple(parsed) != _RECEIPT_TOP_LEVEL_KEYS:
        return None
    for group, keys in _RECEIPT_NESTED_KEYS.items():
        values = parsed.get(group)
        if type(values) is not dict or tuple(values) != keys:
            return None
    return parsed


def _safe_reference_present(value: object) -> bool:
    return type(value) is str and bool(_SAFE_REFERENCE_RE.fullmatch(value))


def _valid_sha256(value: object) -> bool:
    return type(value) is str and bool(_SHA256_RE.fullmatch(value))


def _exact_string(value: object, expected: str) -> bool:
    return type(value) is str and value == expected


def _json_object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def canonical_authorization_verification_hash(
    value: Mapping[str, Any],
) -> str | None:
    """Hash the exact non-self-referential authorization payload.

    This digest provides deterministic content binding only.  It is not a
    signature and cannot replace the trusted external verifier.
    """

    if type(value) is not dict or not all(key in value for key in _AUTHORIZATION_HASH_KEYS):
        return None
    payload = {key: value[key] for key in _AUTHORIZATION_HASH_KEYS}
    encoded = json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def parse_pre_release_authorization(value: object) -> dict[str, Any]:
    """Parse an external authorization record without treating it as trusted."""

    parsed: object = value
    if type(value) is str:
        try:
            parsed = json.loads(
                value,
                object_pairs_hook=_json_object_without_duplicates,
            )
        except (json.JSONDecodeError, ValueError, TypeError):
            parsed = None
    shape_valid = (
        type(parsed) is dict and set(parsed) == set(_AUTHORIZATION_KEYS)
    )
    values = parsed if shape_valid else {}
    approved_by = values.get("approved_by")
    verified_by = values.get("verified_by")
    canonical_hash = canonical_authorization_verification_hash(values)
    supplied_hash = values.get("verification_hash")
    references_valid = (
        _safe_reference_present(values.get("authorization_id"))
        and _safe_reference_present(values.get("approval_reference"))
        and _safe_reference_present(values.get("verification_reference"))
    )
    identities_present = (
        _safe_reference_present(approved_by)
        and _safe_reference_present(verified_by)
    )
    return {
        "present": value is not None and not (type(value) is str and value == ""),
        "shape_valid": shape_valid,
        "schema_valid": _exact_string(
            values.get("schema_version"), _AUTHORIZATION_SCHEMA
        ),
        "external_source_recognized": _exact_string(
            values.get("source"), _AUTHORIZATION_SOURCE
        ),
        "action_matches": _exact_string(
            values.get("action"), _AUTHORIZATION_ACTION
        ),
        "decision_authorized": _exact_string(
            values.get("decision"), "AUTHORIZED"
        ),
        "commit": values.get("commit") if _valid_commit(values.get("commit")) else None,
        "release_tag": (
            values.get("release_tag") if _valid_tag(values.get("release_tag")) else None
        ),
        "matrix_sha256": (
            values.get("matrix_sha256")
            if type(values.get("matrix_sha256")) is str
            and bool(_SHA256_RE.fullmatch(values.get("matrix_sha256")))
            else None
        ),
        "defect_ledger_sha256": (
            values.get("defect_ledger_sha256")
            if _valid_sha256(values.get("defect_ledger_sha256"))
            else None
        ),
        "release_evidence_manifest_sha256": (
            values.get("release_evidence_manifest_sha256")
            if _valid_sha256(values.get("release_evidence_manifest_sha256"))
            else None
        ),
        "artifact_manifest_sha256": (
            values.get("artifact_manifest_sha256")
            if _valid_sha256(values.get("artifact_manifest_sha256"))
            else None
        ),
        "readback_claimed": values.get("readback_verified") is True,
        "references_valid": references_valid,
        "identities_present": identities_present,
        "independently_verified": identities_present and approved_by != verified_by,
        "authorization_id": (
            values.get("authorization_id")
            if _safe_reference_present(values.get("authorization_id"))
            else None
        ),
        "approval_reference": (
            values.get("approval_reference")
            if _safe_reference_present(values.get("approval_reference"))
            else None
        ),
        "verification_reference": (
            values.get("verification_reference")
            if _safe_reference_present(values.get("verification_reference"))
            else None
        ),
        "verification_hash": (
            supplied_hash
            if type(supplied_hash) is str
            and bool(_SHA256_RE.fullmatch(supplied_hash))
            else None
        ),
        "canonical_verification_hash": canonical_hash,
        "verification_hash_matches": (
            canonical_hash is not None and supplied_hash == canonical_hash
        ),
        "approved_by": approved_by if _safe_reference_present(approved_by) else None,
        "verified_by": verified_by if _safe_reference_present(verified_by) else None,
        "_parsed_authorization": parsed if shape_valid else None,
    }


def _final_receipt_record(value: object) -> dict[str, Any]:
    shape_valid = (
        type(value) is dict
        and set(value) == set(_FINAL_RECEIPT_RECORD_KEYS)
        and value.get("schema_version") == _FINAL_RECEIPT_RECORD_SCHEMA
        and type(value.get("raw_text")) is str
        and _valid_sha256(value.get("raw_sha256"))
        and _valid_sha256(value.get("release_evidence_manifest_sha256"))
        and _valid_sha256(value.get("artifact_manifest_sha256"))
    )
    raw_text = value.get("raw_text") if shape_valid else None
    supplied_sha256 = value.get("raw_sha256") if shape_valid else None
    calculated_sha256 = _sha256(raw_text)
    return {
        "present": value is not None,
        "shape_valid": shape_valid,
        "raw_text": raw_text,
        "supplied_sha256": supplied_sha256,
        "calculated_sha256": calculated_sha256,
        "raw_digest_matches": (
            shape_valid and supplied_sha256 == calculated_sha256
        ),
        "release_evidence_manifest_sha256": (
            value.get("release_evidence_manifest_sha256") if shape_valid else None
        ),
        "artifact_manifest_sha256": (
            value.get("artifact_manifest_sha256") if shape_valid else None
        ),
    }


def _receipt_observation(text: str | None) -> dict[str, Any]:
    parsed = _parse_strict_receipt_yaml(text) if text is not None else None
    values = parsed if parsed is not None else {}
    tests = values.get("tests") if type(values.get("tests")) is dict else {}
    defects = values.get("defects") if type(values.get("defects")) is dict else {}
    approved_by = values.get("approved_by")
    verified_by = values.get("verified_by")
    approved_by_present = _safe_reference_present(approved_by)
    verified_by_present = _safe_reference_present(verified_by)

    def nonblank(group: str, key: str) -> bool:
        nested = values.get(group)
        return type(nested) is dict and _safe_reference_present(nested.get(key))

    def nonempty_list(group: str, key: str) -> bool:
        nested = values.get(group)
        value = nested.get(key) if type(nested) is dict else None
        return type(value) is list and bool(value)

    definition_of_finished_complete = bool(
        parsed is not None
        and values.get("FINAL_STATE") == COMPLETE
        and _safe_reference_present(values.get("release_version"))
        and _safe_reference_present(values.get("repository"))
        and _valid_commit(values.get("main_commit"))
        and _valid_commit(values.get("integration_commit"))
        and _valid_tag(values.get("release_tag"))
        and all(nonblank("deployment", key) for key in _RECEIPT_NESTED_KEYS["deployment"])
        and values["platform"].get("complete") is True
        and nonblank("platform", "template_runtime_version")
        and nonblank("platform", "openjiuwen_runtime_version")
        and values["research"].get("complete") is True
        and nonblank("research", "template_version")
        and nonempty_list("research", "profiles")
        and nonblank("research", "real_gpu_receipt")
        and values["career"].get("complete") is True
        and nonblank("career", "template_version")
        and nonempty_list("career", "profiles")
        and nonempty_list("career", "episode_receipts")
        and values["quant"].get("complete") is True
        and nonblank("quant", "template_version")
        and nonempty_list("quant", "profiles")
        and nonempty_list("quant", "data_snapshot_receipts")
        and nonempty_list("quant", "backtest_receipts")
        and _valid_commit(tests.get("exact_commit"))
        and nonblank("tests", "summary")
        and nonempty_list("tests", "reports")
        and values["security"].get("status") in _SUCCESS_STATES
        and nonblank("security", "sbom")
        and nonblank("security", "secret_scan")
        and nonempty_list("security", "reports")
        and values["migrations"].get("status") in _SUCCESS_STATES
        and all(
            nonblank("migrations", key)
            for key in ("backup_receipt", "upgrade_receipt", "rollback_receipt")
        )
        and values["mis_dogfooding"].get("status") in _SUCCESS_STATES
        and nonblank("mis_dogfooding", "receipt")
        and all(
            nonblank("external_writes", key)
            for key in _RECEIPT_NESTED_KEYS["external_writes"]
        )
        and all(defects.get(key) == [] for key in _RECEIPT_NESTED_KEYS["defects"])
        and type(values.get("docs")) is list
        and bool(values.get("docs"))
        and type(values.get("checksums")) is list
        and bool(values.get("checksums"))
        and values.get("canonical_state_changed") is True
        and approved_by_present
        and verified_by_present
        and approved_by != verified_by
    )
    return {
        "present": text is not None and text != "",
        "shape_valid": parsed is not None,
        "final_state": values.get("FINAL_STATE"),
        "integration_commit": values.get("integration_commit"),
        "main_commit": values.get("main_commit"),
        "test_commit": tests.get("exact_commit"),
        "release_tag": values.get("release_tag"),
        "canonical_state_changed": values.get("canonical_state_changed"),
        "p0_p1_p2_clear": all(defects.get(key) == [] for key in ("p0", "p1", "p2")),
        "definition_of_finished_complete": definition_of_finished_complete,
        "approved_by_present": approved_by_present,
        "verified_by_present": verified_by_present,
        "independently_verified": (
            approved_by_present and verified_by_present and approved_by != verified_by
        ),
        "sha256": _sha256(text),
        "_parsed_receipt": parsed,
    }


def _legacy_shape_valid(value: object) -> bool:
    if type(value) is not dict:
        return False
    declared = value.get("declared_state")
    observed = value.get("observed")
    upstream = observed.get("upstream") if type(observed) is dict else None
    ci = observed.get("ci") if type(observed) is dict else None
    if not all(type(item) is dict for item in (declared, observed, upstream, ci)):
        return False
    rebuilt = build_legacy_merge_readiness_state(
        declared_release_status=declared.get("release_status"),
        declared_final_state=declared.get("final_state"),
        unchecked_count=observed.get("unchecked_count"),
        working_tree_entries=observed.get("working_tree_entries"),
        upstream_ahead=upstream.get("ahead"),
        upstream_behind=upstream.get("behind"),
        ci_head_matches=ci.get("head_matches"),
        ci_status=ci.get("status"),
        ci_conclusion=ci.get("conclusion"),
    )
    return (
        type(value.get("requirements")) is dict
        and list(value.get("requirements", {})) == list(REQUIREMENT_KEYS)
        and value == rebuilt
    )


def _false_keys(requirements: Mapping[str, bool], order: tuple[str, ...]) -> list[str]:
    return [key for key in order if requirements.get(key) is not True]


def bind_current_release_authority(
    legacy_release_state: Mapping[str, Any],
    *,
    root: Path,
    expected_commit: str,
    expected_tag: str | None = None,
    expected_release_evidence_manifest_sha256: str | None = None,
    expected_artifact_manifest_sha256: str | None = None,
    pre_release_authorization: object = None,
    final_release_receipt: object = None,
    trusted_authorization_verifier: (
        Callable[[Mapping[str, Any]], object] | None
    ) = None,
    trusted_final_receipt_verifier: (
        Callable[[Mapping[str, Any]], object] | None
    ) = None,
) -> dict[str, Any]:
    """Return a fail-closed current release-state packet.

    ``legacy_release_state`` remains embedded unchanged for provenance, but its
    ``READY_TO_MERGE`` result is only one promotion requirement.  Current
    platform truth and current blockers are authoritative.  Publishing a
    release requires an explicit external authorization bound to the exact
    commit, tag, evidence manifest, and artifact manifest plus a trusted
    external readback.  Repository-tracked authorization/receipt placeholders
    are never authority inputs.  The post-release Final Pack receipt is an
    explicit external record evaluated only after publish authorization and can
    never authorize the first publish side effect.
    """

    legacy = dict(legacy_release_state) if type(legacy_release_state) is dict else {}
    matrix_text = _read(root, MATRIX_RELATIVE_PATH)
    ledger_text = _read(root, LEDGER_RELATIVE_PATH)
    matrix = _matrix_observation(matrix_text)
    ledger = _ledger_observation(ledger_text)
    authorization = parse_pre_release_authorization(pre_release_authorization)
    parsed_authorization = authorization.pop("_parsed_authorization", None)
    authorization_raw_text = (
        pre_release_authorization
        if type(pre_release_authorization) is str
        else (
            json.dumps(
                pre_release_authorization,
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            )
            if type(pre_release_authorization) is dict
            else None
        )
    )
    authorization_raw_sha256 = _sha256(authorization_raw_text)
    receipt_record = _final_receipt_record(final_release_receipt)
    receipt_text = receipt_record["raw_text"]
    receipt = _receipt_observation(receipt_text)
    parsed_receipt = receipt.pop("_parsed_receipt", None)
    trusted_authorization_readback = False

    legacy_shape_valid = _legacy_shape_valid(legacy)
    legacy_ready = (
        legacy_shape_valid
        and legacy.get("eligible") is True
        and legacy.get("ready_to_merge") is True
        and legacy.get("effective_state") == READY_TO_MERGE
        and legacy.get("release_status") == READY_TO_MERGE
        and legacy.get("final_state") == READY_TO_MERGE
        and all(
            legacy["requirements"].get(key) is True
            for key in REQUIREMENT_KEYS
        )
        and legacy.get("blocking_reasons") == []
    )
    promotion_requirements: dict[str, bool] = {
        "legacy_release_state_shape_valid": legacy_shape_valid,
        "legacy_ready_to_merge": legacy_ready,
        "expected_commit_valid": _valid_commit(expected_commit),
        "matrix_present": matrix["present"] is True,
        "matrix_state_marker_valid": matrix["shape_valid"] is True,
        "matrix_candidate_state_promotable": (
            matrix["shape_valid"] is True
            and matrix["candidate_state"] in PROMOTION_CANDIDATE_STATES
        ),
        "defect_ledger_present": ledger["present"] is True,
        "defect_ledger_shape_valid": ledger["shape_valid"] is True,
        "no_open_current_defects": (
            ledger["shape_valid"] is True
            and ledger["open_current_defect_ids"] == []
        ),
    }
    promotion_blockers = _false_keys(
        promotion_requirements, PROMOTION_REQUIREMENT_KEYS
    )
    publish_authorization_requirements: dict[str, bool] = {
        "expected_release_tag_valid": _valid_tag(expected_tag),
        "pre_release_authorization_shape_valid": (
            authorization["shape_valid"] is True
            and authorization["schema_valid"] is True
        ),
        "pre_release_authorization_external_source_recognized": (
            authorization["external_source_recognized"] is True
        ),
        "pre_release_authorization_action_matches": (
            authorization["action_matches"] is True
        ),
        "pre_release_authorization_decision_authorized": (
            authorization["decision_authorized"] is True
        ),
        "pre_release_authorization_commit_matches_expected": (
            _valid_commit(expected_commit)
            and authorization["commit"] == expected_commit
        ),
        "pre_release_authorization_tag_matches_expected": (
            _valid_tag(expected_tag)
            and authorization["release_tag"] == expected_tag
        ),
        "pre_release_authorization_matrix_hash_matches": (
            matrix["sha256"] is not None
            and authorization["matrix_sha256"] == matrix["sha256"]
        ),
        "pre_release_authorization_defect_ledger_hash_matches": (
            ledger["sha256"] is not None
            and authorization["defect_ledger_sha256"] == ledger["sha256"]
        ),
        "pre_release_authorization_release_evidence_manifest_hash_matches": (
            _valid_sha256(expected_release_evidence_manifest_sha256)
            and authorization["release_evidence_manifest_sha256"]
            == expected_release_evidence_manifest_sha256
        ),
        "pre_release_authorization_artifact_manifest_hash_matches": (
            _valid_sha256(expected_artifact_manifest_sha256)
            and authorization["artifact_manifest_sha256"]
            == expected_artifact_manifest_sha256
        ),
        "pre_release_authorization_verification_hash_matches": (
            authorization["verification_hash_matches"] is True
        ),
        "pre_release_authorization_readback_claimed": (
            authorization["readback_claimed"] is True
        ),
        "pre_release_authorization_trusted_readback": (
            False
        ),
        "pre_release_authorization_references_valid": (
            authorization["references_valid"] is True
        ),
        "pre_release_authorization_identities_present": (
            authorization["identities_present"] is True
        ),
        "pre_release_authorization_independently_verified": (
            authorization["independently_verified"] is True
        ),
    }
    authorization_pre_verifier_blockers = [
        key
        for key in PUBLISH_AUTHORIZATION_REQUIREMENT_KEYS
        if key != "pre_release_authorization_trusted_readback"
        and publish_authorization_requirements.get(key) is not True
    ]
    if (
        not promotion_blockers
        and not authorization_pre_verifier_blockers
        and trusted_authorization_verifier is not None
    ):
        try:
            trusted_authorization_readback = (
                trusted_authorization_verifier(
                    {
                        "raw_text": authorization_raw_text,
                        "raw_sha256": authorization_raw_sha256,
                        "parsed_authorization": parsed_authorization,
                        "parsed_observation": dict(authorization),
                    }
                )
                is True
            )
        except Exception:
            trusted_authorization_readback = False
    publish_authorization_requirements[
        "pre_release_authorization_trusted_readback"
    ] = trusted_authorization_readback is True
    publish_authorization_blockers = _false_keys(
        publish_authorization_requirements,
        PUBLISH_AUTHORIZATION_REQUIREMENT_KEYS,
    )
    promotion_ready = not promotion_blockers
    release_publish_authorized = (
        promotion_ready and not publish_authorization_blockers
    )
    trusted_final_receipt_readback = False
    final_receipt_requirements: dict[str, bool] = {
        "final_release_receipt_present": receipt_record["present"] is True,
        "final_release_receipt_record_shape_valid": (
            receipt_record["shape_valid"] is True
        ),
        "final_release_receipt_raw_digest_matches": (
            receipt_record["raw_digest_matches"] is True
        ),
        "receipt_release_evidence_manifest_hash_matches": (
            _valid_sha256(expected_release_evidence_manifest_sha256)
            and receipt_record["release_evidence_manifest_sha256"]
            == expected_release_evidence_manifest_sha256
        ),
        "receipt_artifact_manifest_hash_matches": (
            _valid_sha256(expected_artifact_manifest_sha256)
            and receipt_record["artifact_manifest_sha256"]
            == expected_artifact_manifest_sha256
        ),
        "final_release_receipt_shape_valid": receipt["shape_valid"] is True,
        "final_release_receipt_complete": receipt["final_state"] == COMPLETE,
        "receipt_integration_commit_valid": _valid_commit(
            receipt["integration_commit"]
        ),
        "receipt_main_commit_matches_expected": (
            _valid_commit(expected_commit)
            and receipt["main_commit"] == expected_commit
        ),
        "receipt_test_commit_matches_expected": (
            _valid_commit(expected_commit)
            and receipt["test_commit"] == expected_commit
        ),
        "receipt_release_tag_matches_expected": (
            _valid_tag(expected_tag) and receipt["release_tag"] == expected_tag
        ),
        "receipt_canonical_state_changed": (
            receipt["canonical_state_changed"] is True
        ),
        "receipt_p0_p1_p2_clear": receipt["p0_p1_p2_clear"] is True,
        "final_release_receipt_definition_of_finished_complete": (
            receipt["definition_of_finished_complete"] is True
        ),
        "receipt_approved_by_present": receipt["approved_by_present"] is True,
        "receipt_verified_by_present": receipt["verified_by_present"] is True,
        "receipt_independently_verified": (
            receipt["independently_verified"] is True
        ),
        "final_release_receipt_trusted_readback": (
            False
        ),
    }
    final_pre_verifier_blockers = [
        key
        for key in FINAL_RECEIPT_REQUIREMENT_KEYS
        if key != "final_release_receipt_trusted_readback"
        and final_receipt_requirements.get(key) is not True
    ]
    if (
        release_publish_authorized
        and not final_pre_verifier_blockers
        and trusted_final_receipt_verifier is not None
    ):
        try:
            trusted_final_receipt_readback = (
                trusted_final_receipt_verifier(
                    {
                        "raw_text": receipt_text,
                        "raw_sha256": receipt_record["calculated_sha256"],
                        "release_evidence_manifest_sha256": receipt_record[
                            "release_evidence_manifest_sha256"
                        ],
                        "artifact_manifest_sha256": receipt_record[
                            "artifact_manifest_sha256"
                        ],
                        "parsed_receipt": parsed_receipt,
                        "parsed_observation": dict(receipt),
                    }
                )
                is True
            )
        except Exception:
            trusted_final_receipt_readback = False
    final_receipt_requirements[
        "final_release_receipt_trusted_readback"
    ] = trusted_final_receipt_readback is True
    final_receipt_blockers = _false_keys(
        final_receipt_requirements,
        FINAL_RECEIPT_REQUIREMENT_KEYS,
    )
    final_receipt_verified = (
        release_publish_authorized and not final_receipt_blockers
    )
    canonical_promotion_ready = final_receipt_verified
    candidate_state = matrix["candidate_state"] or NOT_RELEASED

    return {
        "schema_version": 3,
        "operation": "current_release_authority",
        "candidate_state": candidate_state,
        "legacy_declared_state": legacy.get("declared_state"),
        "effective_state": COMPLETE if final_receipt_verified else NOT_RELEASED,
        "release_status": "RELEASED" if final_receipt_verified else NOT_RELEASED,
        "final_state": COMPLETE if canonical_promotion_ready else None,
        "legacy_merge_ready": legacy_ready,
        "merge_candidate_eligible": promotion_ready,
        "promotion_ready": promotion_ready,
        "release_publish_authorized": release_publish_authorized,
        "final_receipt_verified": final_receipt_verified,
        "canonical_promotion_ready": canonical_promotion_ready,
        "requirement_group_order": [
            "promotion",
            "publish_authorization",
            "final_receipt",
        ],
        "requirements": {
            "promotion": promotion_requirements,
            "publish_authorization": publish_authorization_requirements,
            "final_receipt": final_receipt_requirements,
        },
        "promotion_blocking_reasons": promotion_blockers,
        "release_publish_blocking_reasons": [
            *promotion_blockers,
            *publish_authorization_blockers,
        ],
        "final_receipt_blocking_reasons": [
            *promotion_blockers,
            *publish_authorization_blockers,
            *final_receipt_blockers,
        ],
        "canonical_promotion_blocking_reasons": [
            *promotion_blockers,
            *publish_authorization_blockers,
            *final_receipt_blockers,
        ],
        "observed": {
            "expected_commit": expected_commit if _valid_commit(expected_commit) else None,
            "expected_tag": expected_tag if _valid_tag(expected_tag) else None,
            "expected_release_evidence_manifest_sha256": (
                expected_release_evidence_manifest_sha256
                if _valid_sha256(expected_release_evidence_manifest_sha256)
                else None
            ),
            "expected_artifact_manifest_sha256": (
                expected_artifact_manifest_sha256
                if _valid_sha256(expected_artifact_manifest_sha256)
                else None
            ),
            "matrix": matrix,
            "defect_ledger": ledger,
            "pre_release_authorization": {
                **authorization,
                "raw_sha256": authorization_raw_sha256,
                "trusted_readback": trusted_authorization_readback,
            },
            "final_release_receipt": {
                **receipt,
                "external_record_present": receipt_record["present"],
                "external_record_shape_valid": receipt_record["shape_valid"],
                "supplied_raw_sha256": receipt_record["supplied_sha256"],
                "raw_digest_matches": receipt_record["raw_digest_matches"],
                "release_evidence_manifest_sha256": receipt_record[
                    "release_evidence_manifest_sha256"
                ],
                "artifact_manifest_sha256": receipt_record[
                    "artifact_manifest_sha256"
                ],
                "trusted_readback": trusted_final_receipt_readback,
            },
        },
        "legacy_release_state": legacy,
    }


__all__ = [
    "CLOSED_DEFECT_STATES",
    "COMPLETE",
    "AUTHORIZATION_CANDIDATE_RELATIVE_PATH",
    "FINAL_RECEIPT_REQUIREMENT_KEYS",
    "LEDGER_RELATIVE_PATH",
    "MATRIX_RELATIVE_PATH",
    "NOT_RELEASED",
    "PROMOTION_CANDIDATE_STATES",
    "PROMOTION_REQUIREMENT_KEYS",
    "PUBLISH_AUTHORIZATION_REQUIREMENT_KEYS",
    "RECEIPT_RELATIVE_PATH",
    "bind_current_release_authority",
    "canonical_authorization_verification_hash",
    "parse_pre_release_authorization",
]
