#!/usr/bin/env python3
"""Strict, duplicate-aware parser for the historical v1.5 checklist.

The checklist is legacy evidence, not current release authority.  This parser
exists to make every legacy consumer fail closed on duplicate state markers or
non-canonical task-list bullets instead of five scripts interpreting the same
Markdown differently.
"""
from __future__ import annotations

import html
import re
import unicodedata
from typing import Any


_HEADER_RE = re.compile(r"^> Current status: `([A-Z_]+)`$")
_FINAL_RE = re.compile(
    r"(?m)^Current state:\n\n```text\n([A-Z_]+)\n```$"
)
_HEADER_LIKE_RE = re.compile(r"current\s+status\s*:", re.IGNORECASE)
_FINAL_LIKE_RE = re.compile(r"current\s+state\s*:", re.IGNORECASE)
_CANONICAL_CHECKBOX_RE = re.compile(r"^- \[([ xX])\](?: (.+))?$")
_OTHER_BULLET_CHECKBOX_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)*([-*+])[ \t]+\[([ xX])\](?:[ \t]+(.*))?$"
)
_ORDERED_BULLET_CHECKBOX_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)*[0-9]{1,4}[.)][ \t]+\[([ xX])\](?:[ \t]+(.*))?$"
)
_QUOTED_BARE_CHECKBOX_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)+\[([ xX])\](?:[ \t]+(.*))?$"
)
_BARE_CHECKBOX_RE = re.compile(r"^\[([ xX])\](?: (.+))?$")


def _normalized_probes(value: str) -> tuple[str, str]:
    normalized = unicodedata.normalize("NFKC", html.unescape(value))
    without_format = "".join(
        character
        for character in normalized
        if unicodedata.category(character) != "Cf"
    )
    format_as_space = "".join(
        " " if unicodedata.category(character) == "Cf" else character
        for character in normalized
    )
    return tuple(
        re.sub(r"\s+", " ", candidate)
        for candidate in (without_format, format_as_space)
    )


def _marker_like(value: str, pattern: re.Pattern[str]) -> bool:
    return any(
        pattern.search(re.sub(r"[*_`~]", "", candidate))
        for candidate in _normalized_probes(value)
    )


def _noncanonical_checkbox(value: str) -> tuple[str, str] | None:
    unordered = _OTHER_BULLET_CHECKBOX_RE.fullmatch(value)
    if unordered is not None:
        return unordered.group(2), (unordered.group(3) or "").strip()
    for pattern in (_ORDERED_BULLET_CHECKBOX_RE, _QUOTED_BARE_CHECKBOX_RE):
        match = pattern.fullmatch(value)
        if match is not None:
            return match.group(1), (match.group(2) or "").strip()
    return None


def parse_legacy_merge_readiness_evidence(text: str) -> dict[str, Any]:
    lines = text.splitlines()
    header_like = [line for line in lines if _marker_like(line, _HEADER_LIKE_RE)]
    header_matches = [
        match
        for line in header_like
        if (match := _HEADER_RE.fullmatch(line)) is not None
    ]
    final_like_count = sum(_marker_like(line, _FINAL_LIKE_RE) for line in lines)
    final_matches = list(_FINAL_RE.finditer(text))

    unchecked: list[dict[str, Any]] = []
    checkbox_shape_anomalies: list[int] = []
    for line_no, line in enumerate(lines, start=1):
        canonical = _CANONICAL_CHECKBOX_RE.fullmatch(line)
        if canonical is not None:
            if canonical.group(1) == " ":
                unchecked.append(
                    {"line": line_no, "label": (canonical.group(2) or "").strip()}
                )
            if not canonical.group(2):
                checkbox_shape_anomalies.append(line_no)
            continue
        other_checkbox = _noncanonical_checkbox(line)
        if other_checkbox is not None:
            checkbox_shape_anomalies.append(line_no)
            state, label = other_checkbox
            if state == " ":
                unchecked.append(
                    {"line": line_no, "label": label}
                )
            continue
        bare = _BARE_CHECKBOX_RE.fullmatch(line.strip())
        if bare is not None:
            if bare.group(1) == " ":
                unchecked.append(
                    {"line": line_no, "label": (bare.group(2) or "").strip()}
                )
            continue
        normalized_checkbox: tuple[str, str] | None = None
        for probe in _normalized_probes(line):
            normalized_checkbox = _noncanonical_checkbox(probe)
            if normalized_checkbox is None:
                normalized_bare = _BARE_CHECKBOX_RE.fullmatch(probe.strip())
                if normalized_bare is not None:
                    normalized_checkbox = (
                        normalized_bare.group(1),
                        (normalized_bare.group(2) or "").strip(),
                    )
            if normalized_checkbox is not None:
                break
        if normalized_checkbox is not None:
            checkbox_shape_anomalies.append(line_no)
            state, label = normalized_checkbox
            if state == " ":
                unchecked.append({"line": line_no, "label": label})

    header_valid = len(header_like) == 1 and len(header_matches) == 1
    final_valid = final_like_count == 1 and len(final_matches) == 1
    shape_valid = header_valid and final_valid and not checkbox_shape_anomalies
    return {
        "shape_valid": shape_valid,
        "header_marker_valid": header_valid,
        "final_marker_valid": final_valid,
        "header_marker_like_count": len(header_like),
        "final_marker_like_count": final_like_count,
        "status": header_matches[0].group(1) if shape_valid else "UNKNOWN",
        "final_state": final_matches[0].group(1) if shape_valid else "UNKNOWN",
        "unchecked_items": unchecked,
        "checkbox_shape_anomaly_lines": checkbox_shape_anomalies,
    }


def current_status_from_header(text: str) -> str:
    return parse_legacy_merge_readiness_evidence(text)["status"]


def current_state_from_final_section(text: str) -> str:
    return parse_legacy_merge_readiness_evidence(text)["final_state"]


def unchecked_items(text: str) -> list[dict[str, Any]]:
    return parse_legacy_merge_readiness_evidence(text)["unchecked_items"]


def unchecked_count(text: str) -> int:
    return len(unchecked_items(text))


__all__ = [
    "current_state_from_final_section",
    "current_status_from_header",
    "parse_legacy_merge_readiness_evidence",
    "unchecked_count",
    "unchecked_items",
]
