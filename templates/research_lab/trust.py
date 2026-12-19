"""Opaque MIS Core receipt verification for the Research domain.

The domain owns no signing key and implements no signature algorithm. C0
injects a public-key-only verifier through this narrow structural protocol.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any, Mapping, Protocol
from urllib.parse import unquote, urlsplit

from .contracts import ResearchError, canonical_hash


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SENSITIVE_KEY = re.compile(r"(?:^|[_-])(?:token|secret|password|passwd|api[_-]?key|private[_-]?key|credential)(?:$|[_-])", re.I)
_SECRET_VALUE = re.compile(
    r"(?:^|\b)(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_]{8,}|"
    r"Bearer\s+\S+|agtok_\S+|agtsess_\S+|(?:AKIA|ASIA)[0-9A-Z]{16}|"
    r"AIza[0-9A-Za-z_-]{20,})",
    re.I,
)
_CREDENTIAL_MARKER = re.compile(
    r"(?:-----BEGIN [A-Z0-9 ]*(?:PRIVATE KEY|OPENSSH KEY)-----|"
    r"(?:authorization|proxy-authorization)\s*:\s*(?:bearer|basic)\s+\S+)",
    re.I,
)
_CREDENTIAL_ASSIGNMENT = re.compile(
    r"[\"']?(?:aws[_-]?(?:secret[_-]?access[_-]?key|access[_-]?key[_-]?id|session[_-]?token)|"
    r"(?:gcp|google|azure)[_-]?(?:api[_-]?key|client[_-]?secret|private[_-]?key|credential)|"
    r"(?:api[_-]?key|client[_-]?secret|private[_-]?key|account[_-]?key|access[_-]?token|"
    r"refresh[_-]?token|password|passwd|secret|token|credential|connection[_-]?string|"
    r"database[_-]?url))[\"']?\s*[:=]\s*"
    r"(?P<value>\"[^\"\r\n]*\"|'[^'\r\n]*'|\$\{\{[^}\r\n]+\}\}|"
    r"\{\{[^}\r\n]+\}\}|[^\s,;]+)",
    re.I,
)
_URI_SCHEME_START = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")
_URI_SCHEME_CHARS = _URI_SCHEME_START | frozenset("0123456789+.-")
_URI_TERMINATORS = frozenset("\"'<>")
_SAFE_PLACEHOLDER = re.compile(
    r"(?:\$[A-Za-z_][A-Za-z0-9_]*|\$\{[A-Za-z_][A-Za-z0-9_]*\}|"
    r"\$\{\{\s*(?:secrets|vars)\.[A-Za-z_][A-Za-z0-9_]*\s*\}\}|"
    r"\{\{\s*[A-Za-z_][A-Za-z0-9_.-]*\s*\}\}|"
    r"<\s*(?:redacted|masked|placeholder|secret-ref)\s*>|"
    r"(?:redacted|masked|placeholder|secret-ref)|\*{4,})",
    re.I,
)


def receipt_purpose(value: str) -> str:
    """Map the domain's version separator onto C0's strict purpose grammar."""
    normalized = value.replace("/", ".")
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{2,127}", normalized):
        raise ResearchError("research.core_receipt_purpose_invalid", "Core receipt purpose is invalid")
    return normalized


def core_receipt_payload(receipt: Mapping[str, Any]) -> Mapping[str, Any]:
    """Read the untrusted payload for routing only; callers must then verify it."""
    payload = receipt.get("payload")
    return payload if isinstance(payload, Mapping) else {}


class CoreReceiptVerifier(Protocol):
    """C0-owned receipt verifier; implementations contain public keys only."""

    def verify(
        self,
        payload: Mapping[str, Any],
        proof: Mapping[str, Any],
        *,
        purpose: str,
        expected_bindings: Mapping[str, Any],
    ) -> Mapping[str, Any]: ...


def build_production_core_receipt_verifier() -> CoreReceiptVerifier:
    """Bind production composition to C0's public-key-only implementation."""
    try:
        from template_runtime.trust import (
            TrustedCoreReceiptVerifier,
            build_core_receipt_verifier,
        )
    except (ImportError, ModuleNotFoundError) as exc:
        raise ResearchError("research.core_verifier_unavailable", "C0 TrustedCoreReceiptVerifier is unavailable") from exc
    verifier = build_core_receipt_verifier(required=True)
    if type(verifier) is not TrustedCoreReceiptVerifier:
        raise ResearchError("research.core_verifier_untrusted", "production composition requires C0 TrustedCoreReceiptVerifier")
    return verifier


def require_core_receipt(
    receipt: Mapping[str, Any],
    *,
    trust: CoreReceiptVerifier,
    purpose: str,
    bindings: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    envelope = dict(receipt)
    if set(envelope) != {"payload", "proof", "receipt_hash"}:
        raise ResearchError("research.core_receipt_envelope_invalid", "Core receipt envelope must contain only payload, proof, and receipt_hash")
    payload = envelope.get("payload")
    proof = envelope.get("proof")
    if not isinstance(payload, Mapping) or not isinstance(proof, Mapping):
        raise ResearchError("research.core_receipt_envelope_invalid", "Core receipt payload and proof must be objects")
    supplied_hash = str(envelope.get("receipt_hash") or "")
    unsigned = {"payload": dict(payload), "proof": dict(proof)}
    if not _SHA256.fullmatch(supplied_hash) or supplied_hash != canonical_hash(unsigned):
        raise ResearchError("research.core_receipt_noncanonical", "Core receipt envelope hash verification failed")
    if payload.get("authority") != "mis_core" or not payload.get("audit_id"):
        raise ResearchError("research.core_receipt_untrusted", "Core receipt authority and Audit ID are required")
    expected = dict(bindings or {})
    for field, required in expected.items():
        if payload.get(field) != required:
            raise ResearchError("research.core_receipt_mismatch", f"Core receipt does not bind {field}")
    try:
        verification = trust.verify(
            payload,
            proof,
            purpose=receipt_purpose(purpose),
            expected_bindings=expected,
        )
    except Exception as exc:
        raise ResearchError("research.core_receipt_untrusted", "Core receipt signature, purpose, revocation, or authority binding verification failed") from exc
    if verification.get("verified") is not True:
        raise ResearchError("research.core_receipt_untrusted", "Core receipt verifier did not return verified evidence")
    return {**dict(payload), "receipt_hash": supplied_hash}


def reject_untrusted_payload(value: Any, *, path: str = "payload") -> None:
    """Reject caller attempts to persist authority flags or plaintext secrets."""
    if isinstance(value, Mapping):
        for raw_key, child in value.items():
            key = str(raw_key)
            if key in {"canonical", "signature_verified", "authority", "verified", "executed_once"}:
                raise ResearchError("research.reserved_authority_field", f"{path}.{key} is Core-owned")
            if _SENSITIVE_KEY.search(key):
                raise ResearchError("research.secret_literal", f"{path}.{key} cannot contain credential material")
            reject_untrusted_payload(child, path=f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            reject_untrusted_payload(child, path=f"{path}[{index}]")
    elif isinstance(value, str):
        reject_sensitive_text(value, path=path)


def _iter_uri_candidates(value: str) -> Iterator[str]:
    """Yield URI-shaped spans in one pass without regex suffix backtracking.

    RFC 3986 does not bound scheme length, so a fixed-size regex prefix would
    create a credential-scanner bypass.  This state machine instead consumes
    each maximal scheme run and URI body once.  It therefore remains linear
    for both ordinary text and arbitrarily long valid schemes.
    """
    length = len(value)
    cursor = 0
    while cursor < length:
        if value[cursor] not in _URI_SCHEME_START:
            cursor += 1
            continue

        start = cursor
        cursor += 1
        while cursor < length and value[cursor] in _URI_SCHEME_CHARS:
            cursor += 1
        if cursor + 2 >= length or value[cursor : cursor + 3] != "://":
            continue

        end = cursor + 3
        while (
            end < length
            and not value[end].isspace()
            and value[end] not in _URI_TERMINATORS
        ):
            end += 1
        if end > cursor + 3:
            yield value[start:end]
        cursor = end


def reject_sensitive_text(value: str, *, path: str = "text") -> None:
    """Reject plaintext that resembles a credential or credential assignment."""
    sensitive = bool(_SECRET_VALUE.search(value) or _CREDENTIAL_MARKER.search(value))
    for match in _CREDENTIAL_ASSIGNMENT.finditer(value):
        assigned = match.group("value").strip().strip("\"'").strip()
        if not _SAFE_PLACEHOLDER.fullmatch(assigned):
            sensitive = True
            break
    if not sensitive:
        for raw_uri in _iter_uri_candidates(value):
            try:
                parsed = urlsplit(raw_uri)
                userinfo = parsed.netloc.rsplit("@", 1)[0] if "@" in parsed.netloc else ""
                if ":" not in userinfo:
                    continue
                password = unquote(userinfo.split(":", 1)[1]).strip()
            except (TypeError, ValueError, UnicodeError):
                sensitive = True
                break
            if password and not _SAFE_PLACEHOLDER.fullmatch(password):
                sensitive = True
                break
    if sensitive:
        raise ResearchError(
            "research.secret_literal",
            f"{path} contains credential-shaped plaintext",
        )
