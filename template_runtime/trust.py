"""Configurable trusted manifest verification for production registration."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .contracts import canonical_json_sha256


def _validated_operator_file(path: Path) -> tuple[Path, tuple[int, int, int]]:
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("operator file must be an absolute regular non-symlink")
    resolved = path.resolve(strict=True)
    stat = resolved.stat()
    if stat.st_uid != os.geteuid() or stat.st_mode & 0o022:
        raise ValueError("operator file must be process-owned and not group/world writable")
    return resolved, (stat.st_dev, stat.st_ino, stat.st_uid)


def _trusted_store_path(environment_key: str) -> Path | None:
    raw = str(os.environ.get(environment_key) or "").strip()
    if not raw:
        return None
    try:
        return _validated_operator_file(Path(raw))[0]
    except (OSError, ValueError):
        return None


def _openssl_path() -> str:
    for candidate in (
        Path("/opt/homebrew/bin/openssl"),
        Path("/usr/local/bin/openssl"),
        Path("/usr/bin/openssl"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise RuntimeError("openssl executable is unavailable")


class TrustedManifestVerifier:
    """Verify Ed25519 signatures against an operator-owned, revocable key store."""

    def __init__(self, trust_store_path: Path, *, openssl: str | None = None) -> None:
        self.path = trust_store_path.resolve()
        self.openssl = openssl or _openssl_path()

    @classmethod
    def from_environment(cls) -> "TrustedManifestVerifier | None":
        path = _trusted_store_path("AGENTOPS_TEMPLATE_TRUST_STORE")
        return cls(path) if path else None

    def __call__(self, payload: Mapping[str, Any], signature: Mapping[str, Any]) -> Mapping[str, Any]:
        store = json.loads(self.path.read_bytes())
        keys = store.get("keys") if isinstance(store, Mapping) else None
        key_id = str(signature.get("key_id") or "")
        key = keys.get(key_id) if isinstance(keys, Mapping) else None
        if (
            not isinstance(key, Mapping)
            or key.get("revoked") is not False
            or key.get("algorithm") != "ed25519"
            or signature.get("algorithm") != "ed25519"
        ):
            raise ValueError("signature key is missing, revoked, or incompatible")
        public_key = str(key.get("public_key_pem") or "")
        if "BEGIN PUBLIC KEY" not in public_key:
            raise ValueError("trusted key is invalid")
        message = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        signature_bytes = base64.b64decode(str(signature.get("value") or ""), validate=True)
        with tempfile.TemporaryDirectory(prefix="agentops-template-signature-") as directory:
            root = Path(directory)
            key_path, message_path, signature_path = root / "key.pem", root / "payload.json", root / "signature.bin"
            key_path.write_text(public_key, encoding="utf-8")
            message_path.write_bytes(message)
            signature_path.write_bytes(signature_bytes)
            completed = subprocess.run(
                [self.openssl, "pkeyutl", "-verify", "-pubin", "-inkey", str(key_path), "-rawin", "-in", str(message_path), "-sigfile", str(signature_path)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10, check=False,
            )
        if completed.returncode != 0:
            raise ValueError("signature verification failed")
        payload_hash = canonical_json_sha256(payload)
        receipt = {
            "algorithm": "ed25519", "key_id": key_id,
            "payload_sha256": payload_hash,
            "trust_store_hash": canonical_json_sha256(store),
            "revocation_checked": True,
        }
        receipt_id = f"sigverify_{payload_hash[:24]}"
        return {**receipt, "verified": True, "receipt_id": receipt_id,
                "receipt_hash": canonical_json_sha256({**receipt, "receipt_id": receipt_id})}


@dataclass(frozen=True, slots=True, init=False)
class TrustedCoreReceiptVerifier:
    """Verify Core-issued receipts using public keys only and exact bindings."""

    _path: Path
    _openssl: str
    _store_identity: tuple[int, int, int]

    def __init__(self, trust_store_path: Path) -> None:
        path, identity = _validated_operator_file(trust_store_path)
        openssl = str(Path(_openssl_path()).resolve(strict=True))
        object.__setattr__(self, "_path", path)
        object.__setattr__(self, "_openssl", openssl)
        object.__setattr__(self, "_store_identity", identity)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def openssl(self) -> str:
        return self._openssl

    @classmethod
    def from_environment(cls) -> "TrustedCoreReceiptVerifier | None":
        path = _trusted_store_path("AGENTOPS_CORE_RECEIPT_TRUST_STORE")
        return cls(path) if path else None

    def verify(
        self,
        payload: Mapping[str, Any],
        proof: Mapping[str, Any],
        *,
        purpose: str,
        expected_bindings: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        if type(self) is not TrustedCoreReceiptVerifier:
            raise ValueError("Core verifier must be the exact production class")
        path, identity = _validated_operator_file(self._path)
        if path != self._path or identity != self._store_identity:
            raise ValueError("Core receipt trust store identity changed")
        if str(Path(self._openssl).resolve(strict=True)) != self._openssl:
            raise ValueError("Core verifier executable identity changed")
        if not re.fullmatch(r"[a-z][a-z0-9_.-]{2,127}", purpose):
            raise ValueError("receipt purpose is invalid")
        if any(payload.get(key) != value for key, value in expected_bindings.items()):
            raise ValueError("receipt payload does not match expected authority bindings")
        if proof.get("purpose") != purpose or proof.get("algorithm") != "ed25519":
            raise ValueError("receipt proof has the wrong purpose or algorithm")
        store = json.loads(self._path.read_bytes())
        keys = store.get("keys") if isinstance(store, Mapping) else None
        key_id = str(proof.get("key_id") or "")
        key = keys.get(key_id) if isinstance(keys, Mapping) else None
        purposes = key.get("purposes") if isinstance(key, Mapping) else None
        if (
            not isinstance(key, Mapping)
            or key.get("revoked") is not False
            or key.get("algorithm") != "ed25519"
            or not isinstance(purposes, list)
            or purpose not in purposes
        ):
            raise ValueError("receipt verification key is missing, revoked, or out of scope")
        public_key = str(key.get("public_key_pem") or "")
        if "BEGIN PUBLIC KEY" not in public_key:
            raise ValueError("receipt public key is invalid")
        signed = {"purpose": purpose, "payload": dict(payload)}
        message = json.dumps(
            signed,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        payload_hash = canonical_json_sha256(payload)
        if proof.get("payload_sha256") != payload_hash:
            raise ValueError("receipt proof payload hash does not match")
        signature_bytes = base64.b64decode(str(proof.get("value") or ""), validate=True)
        with tempfile.TemporaryDirectory(prefix="agentops-core-receipt-") as directory:
            root = Path(directory)
            key_path = root / "key.pem"
            message_path = root / "payload.json"
            signature_path = root / "signature.bin"
            key_path.write_text(public_key, encoding="utf-8")
            message_path.write_bytes(message)
            signature_path.write_bytes(signature_bytes)
            completed = subprocess.run(
                [
                    self._openssl,
                    "pkeyutl",
                    "-verify",
                    "-pubin",
                    "-inkey",
                    str(key_path),
                    "-rawin",
                    "-in",
                    str(message_path),
                    "-sigfile",
                    str(signature_path),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        if completed.returncode != 0:
            raise ValueError("Core receipt signature verification failed")
        verification = {
            "verified": True,
            "algorithm": "ed25519",
            "key_id": key_id,
            "purpose": purpose,
            "payload_sha256": payload_hash,
            "bindings_sha256": canonical_json_sha256(expected_bindings),
            "trust_store_hash": canonical_json_sha256(store),
            "revocation_checked": True,
        }
        return {**verification, "verification_receipt_hash": canonical_json_sha256(verification)}


def build_core_receipt_verifier(*, required: bool = True) -> TrustedCoreReceiptVerifier | None:
    """Composition boundary for domains; never loads or returns a signing secret."""
    verifier = TrustedCoreReceiptVerifier.from_environment()
    if required and verifier is None:
        raise RuntimeError("AGENTOPS_CORE_RECEIPT_TRUST_STORE is not safely configured")
    return verifier


__all__ = [
    "TrustedCoreReceiptVerifier",
    "TrustedManifestVerifier",
    "build_core_receipt_verifier",
]
