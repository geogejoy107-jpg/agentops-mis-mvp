"""C0-owned, public-key-only receipt verification for Quant Core authority."""

from __future__ import annotations

import re
from typing import Any, Mapping

from .models import QuantContractError, canonical_sha256


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _build_current_c0_verifier() -> Any:
    """Freshly build C0's exact zero-field verifier from operator config."""

    try:
        from template_runtime.trust import (
            TrustedCoreReceiptVerifier,
            build_core_receipt_verifier,
        )
        verifier = build_core_receipt_verifier(required=True)
    except (ImportError, RuntimeError) as exc:
        raise QuantContractError(
            "operator C0 receipt verifier is unavailable"
        ) from exc
    if type(verifier) is not TrustedCoreReceiptVerifier or hasattr(verifier, "__dict__"):
        raise QuantContractError("C0 factory returned a mutable or non-exact verifier")
    return verifier


def require_core_receipt(
    envelope: Mapping[str, Any],
    *,
    purpose: str,
    bindings: Mapping[str, Any],
) -> dict[str, Any]:
    """Verify an exact envelope and return its signed payload.

    A new C0 factory verifier is created only after the external callback has
    returned. There is no caller verifier or testing injection parameter.
    """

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
    active = _build_current_c0_verifier()
    try:
        verification = active.verify(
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
    "require_core_receipt",
]
