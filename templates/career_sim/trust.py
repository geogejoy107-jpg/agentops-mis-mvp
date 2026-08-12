"""Purpose-separated C0 receipt verification for Career governed paths."""

from __future__ import annotations

import re
from typing import Any, Mapping

from .errors import IntegrationUnavailable
from .models import content_hash
from .ports import CoreReceiptVerifierPort

AUTHORITY_PURPOSE = "career.core.authority"
AUTHORIZATION_PURPOSE = "career.core.authorization"
RUNTIME_RECEIPT_PURPOSE = "career.runtime.receipt"
PREPARED_ACTION_PURPOSE = "career.core.prepared_action"
MEMORY_REVIEW_PURPOSE = "career.core.memory_review"
LIFECYCLE_AUTHORIZATION_PURPOSE = "career.lifecycle.authorization"
LIFECYCLE_RECEIPT_PURPOSE = "career.lifecycle.receipt"


def build_production_core_receipt_verifier() -> CoreReceiptVerifierPort:
    """Return only C0's operator-configured public-key verifier."""
    try:
        from template_runtime.trust import TrustedCoreReceiptVerifier, build_core_receipt_verifier
        verifier = build_core_receipt_verifier(required=True)
    except (ImportError, RuntimeError) as exc:
        raise IntegrationUnavailable("C0 public-key receipt verifier is unavailable") from exc
    if type(verifier) is not TrustedCoreReceiptVerifier:
        raise IntegrationUnavailable("Career production requires C0 TrustedCoreReceiptVerifier")
    return verifier


def require_production_core_receipt_verifier(verifier: CoreReceiptVerifierPort) -> CoreReceiptVerifierPort:
    configured = build_production_core_receipt_verifier()
    if (
        type(verifier) is not type(configured)
        or set(vars(verifier)) != {"path", "openssl"}
        or verifier.path != configured.path
        or verifier.openssl != configured.openssl
    ):
        raise IntegrationUnavailable("Career production trust is not the configured C0 verifier")
    return configured


def verify_core_envelope(
    verifier: CoreReceiptVerifierPort,
    envelope: Mapping[str, Any],
    *,
    purpose: str,
    expected_bindings: Mapping[str, Any],
    require_receipt_hash: bool = False,
) -> dict[str, Any]:
    """Verify payload+proof; caller truth booleans have no authority."""
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{2,127}", purpose):
        raise ValueError("Core receipt purpose is invalid")
    payload, proof = envelope.get("payload"), envelope.get("proof")
    expected_fields = {"payload", "proof", "receipt_hash"} if require_receipt_hash else {"payload", "proof"}
    if set(envelope) != expected_fields or not isinstance(payload, Mapping) or not isinstance(proof, Mapping):
        suffix = ", proof, and receipt_hash" if require_receipt_hash else " and proof"
        raise ValueError(f"Core receipt must contain only payload{suffix}")
    receipt_hash = None
    if require_receipt_hash:
        receipt_hash = str(envelope.get("receipt_hash") or "")
        if (
            re.fullmatch(r"[0-9a-f]{64}", receipt_hash) is None
            or receipt_hash != content_hash({"payload": dict(payload), "proof": dict(proof)})
        ):
            raise ValueError("Core receipt envelope hash is invalid")
    if any(payload.get(key) != value for key, value in expected_bindings.items()):
        raise ValueError("Core receipt payload binding mismatch")
    try:
        verification = verifier.verify(
            payload, proof, purpose=purpose, expected_bindings=expected_bindings,
        )
    except Exception as exc:
        raise ValueError("Core receipt signature, purpose, binding, or revocation verification failed") from exc
    if (
        verification.get("verified") is not True
        or verification.get("purpose") != purpose
        or verification.get("revocation_checked") is not True
        or not isinstance(verification.get("verification_receipt_hash"), str)
        or re.fullmatch(r"[0-9a-f]{64}", str(verification["verification_receipt_hash"])) is None
    ):
        raise ValueError("Core receipt verifier returned incomplete evidence")
    return {
        **dict(payload),
        **({"core_receipt_hash": receipt_hash} if receipt_hash is not None else {}),
        "verification": dict(verification),
    }
