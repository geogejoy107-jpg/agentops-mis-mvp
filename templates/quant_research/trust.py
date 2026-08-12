"""C0-owned, public-key-only receipt verification for Quant Core authority."""

from __future__ import annotations

import re
from typing import Any, Mapping, Protocol

from .models import QuantContractError, canonical_sha256


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class CoreReceiptVerifier(Protocol):
    def verify(
        self,
        payload: Mapping[str, Any],
        proof: Mapping[str, Any],
        *,
        purpose: str,
        expected_bindings: Mapping[str, Any],
    ) -> Mapping[str, Any]: ...


def build_production_core_receipt_verifier() -> CoreReceiptVerifier:
    """Load the exact C0 operator-configured verifier, never caller trust."""

    try:
        from template_runtime.trust import (
            TrustedCoreReceiptVerifier,
            build_core_receipt_verifier,
        )
        verifier = build_core_receipt_verifier(required=True)
    except (ImportError, RuntimeError) as exc:
        raise QuantContractError("C0 TrustedCoreReceiptVerifier is unavailable") from exc
    return require_operator_c0_verifier(verifier)


def require_c0_verifier(verifier: CoreReceiptVerifier) -> CoreReceiptVerifier:
    """Reject structural truth doubles at every authority-owning composition."""

    try:
        from template_runtime.trust import TrustedCoreReceiptVerifier
    except ImportError as exc:
        raise QuantContractError("exact C0 receipt verifier is unavailable") from exc
    if type(verifier) is not TrustedCoreReceiptVerifier:
        raise QuantContractError("authority composition requires C0 TrustedCoreReceiptVerifier")
    if set(vars(verifier)) != {"path", "openssl"}:
        raise QuantContractError("C0 receipt verifier instance was modified")
    return verifier


def require_operator_c0_verifier(
    verifier: CoreReceiptVerifier,
) -> CoreReceiptVerifier:
    """Reconfirm that a production root still matches current operator config."""

    verifier = require_c0_verifier(verifier)
    try:
        from template_runtime.trust import build_core_receipt_verifier
        configured = build_core_receipt_verifier(required=True)
    except (ImportError, RuntimeError) as exc:
        raise QuantContractError("operator C0 receipt verifier is unavailable") from exc
    configured = require_c0_verifier(configured)
    if verifier.path != configured.path or verifier.openssl != configured.openssl:
        raise QuantContractError("C0 receipt verifier does not match operator configuration")
    return verifier


def require_core_receipt(
    envelope: Mapping[str, Any],
    *,
    verifier: CoreReceiptVerifier,
    purpose: str,
    bindings: Mapping[str, Any],
) -> dict[str, Any]:
    """Verify an exact envelope and return its signed payload."""

    if not isinstance(envelope, Mapping):
        raise QuantContractError("Core receipt envelope must be an object")
    item = dict(envelope)
    if set(item) != {"payload", "proof", "receipt_hash"}:
        raise QuantContractError("Core receipt envelope is not exact")
    payload, proof = item.get("payload"), item.get("proof")
    if not isinstance(payload, Mapping) or not isinstance(proof, Mapping):
        raise QuantContractError("Core receipt payload and proof must be objects")
    receipt_hash = str(item.get("receipt_hash") or "")
    if not _SHA256.fullmatch(receipt_hash) or receipt_hash != canonical_sha256(
        {"payload": dict(payload), "proof": dict(proof)}
    ):
        raise QuantContractError("Core receipt envelope hash is invalid")
    if payload.get("authority") != "mis_core" or not payload.get("audit_id"):
        raise QuantContractError("Core receipt authority and audit binding are required")
    if any(payload.get(key) != value for key, value in bindings.items()):
        raise QuantContractError("Core receipt authority binding mismatch")
    try:
        verification = verifier.verify(
            payload,
            proof,
            purpose=purpose,
            expected_bindings=bindings,
        )
    except Exception as exc:
        raise QuantContractError(
            "Core receipt signature, purpose, revocation, or binding verification failed"
        ) from exc
    if (
        verification.get("verified") is not True
        or verification.get("purpose") != purpose
        or verification.get("revocation_checked") is not True
        or not _SHA256.fullmatch(str(verification.get("trust_store_hash") or ""))
        or not _SHA256.fullmatch(
            str(verification.get("verification_receipt_hash") or "")
        )
    ):
        raise QuantContractError("Core receipt verifier result is incomplete")
    return {
        **dict(payload),
        "core_receipt_hash": receipt_hash,
        "verification_receipt_hash": verification["verification_receipt_hash"],
        "trust_store_hash": verification["trust_store_hash"],
    }


__all__ = [
    "CoreReceiptVerifier",
    "build_production_core_receipt_verifier",
    "require_c0_verifier",
    "require_operator_c0_verifier",
    "require_core_receipt",
]
