"""Configurable trusted manifest verification for production registration."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import stat
import tempfile
import sqlite3
from pathlib import Path
from threading import RLock
from typing import Any, Mapping
from weakref import WeakKeyDictionary

from .contracts import canonical_json_sha256


_DEFAULT_CORE_DATABASE = Path(__file__).resolve().parents[1] / "agentops_mis.db"


def _validated_operator_file(path: Path) -> tuple[Path, tuple[int, int, int]]:
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("operator file must be an absolute regular non-symlink")
    resolved = path.resolve(strict=True)
    stat = resolved.stat()
    if stat.st_uid != os.geteuid() or stat.st_mode & 0o022:
        raise ValueError("operator file must be process-owned and not group/world writable")
    return resolved, (stat.st_dev, stat.st_ino, stat.st_uid)


_MAX_TRUST_STORE_BYTES = 1_048_576


def _operator_path(environment_key: str) -> Path:
    raw = str(os.environ.get(environment_key) or "").strip()
    path = Path(raw)
    if not raw or not path.is_absolute():
        raise ValueError("operator file must be an absolute regular non-symlink")
    return path


def _read_operator_json(
    path: Path,
    *,
    expected_identity: tuple[int, int, int] | None = None,
) -> tuple[Mapping[str, Any], tuple[int, int, int]]:
    """Read one operator store through a single identity-bound descriptor."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        before = os.fstat(descriptor)
        root_identity = (before.st_dev, before.st_ino, before.st_uid)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or before.st_mode & 0o022
            or before.st_size > _MAX_TRUST_STORE_BYTES
            or (expected_identity is not None and root_identity != expected_identity)
        ):
            raise ValueError(
                "operator file must be identity-bound, process-owned, bounded, and not "
                "group/world writable"
            )
        chunks: list[bytes] = []
        remaining = _MAX_TRUST_STORE_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(65_536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        content = b"".join(chunks)
        after = os.fstat(descriptor)
        identity = lambda value: (
            value.st_dev,
            value.st_ino,
            value.st_uid,
            value.st_mode,
            value.st_size,
            value.st_mtime_ns,
            value.st_ctime_ns,
        )
        if len(content) > _MAX_TRUST_STORE_BYTES or identity(before) != identity(after):
            raise ValueError("operator file identity changed while it was read")
    finally:
        os.close(descriptor)
    value = json.loads(content)
    if not isinstance(value, Mapping):
        raise ValueError("operator trust store must be a JSON object")
    return value, root_identity


def _trusted_store_path(environment_key: str) -> Path | None:
    raw = str(os.environ.get(environment_key) or "").strip()
    if not raw:
        return None
    try:
        return _validated_operator_file(Path(raw))[0]
    except (OSError, ValueError):
        return None


def _verify_core_receipt(
    trust_store_path: Path,
    trust_store_identity: tuple[int, int, int],
    core_connection: sqlite3.Connection | None,
    payload: Mapping[str, Any],
    proof: Mapping[str, Any],
    *,
    purpose: str,
    expected_bindings: Mapping[str, Any],
) -> Mapping[str, Any]:
    store, _ = _read_operator_json(
        trust_store_path,
        expected_identity=trust_store_identity,
    )
    openssl = str(Path(_openssl_path()).resolve(strict=True))
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{2,127}", purpose):
        raise ValueError("receipt purpose is invalid")
    if any(payload.get(key) != value for key, value in expected_bindings.items()):
        raise ValueError("receipt payload does not match expected authority bindings")
    if proof.get("purpose") != purpose or proof.get("algorithm") != "ed25519":
        raise ValueError("receipt proof has the wrong purpose or algorithm")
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
    key_fingerprint = _public_key_fingerprint(public_key, openssl=openssl)
    if proof.get("key_fingerprint_sha256") != key_fingerprint:
        raise ValueError("receipt proof does not bind the active signing-key epoch")
    if payload.get("authority") == "mis_core":
        if (
            payload.get("issuer_key_id") != key_id
            or payload.get("issuer_key_fingerprint") != key_fingerprint
        ):
            raise ValueError("receipt payload does not bind the active signing-key epoch")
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
                openssl,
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
    audit_verification = _verify_canonical_audit_anchor(
        payload,
        purpose=purpose,
        key_id=key_id,
        key_fingerprint=key_fingerprint,
        core_connection=core_connection,
    ) if payload.get("authority") == "mis_core" else {}
    verification = {
        "verified": True,
        "algorithm": "ed25519",
        "key_id": key_id,
        "purpose": purpose,
        "payload_sha256": payload_hash,
        "bindings_sha256": canonical_json_sha256(expected_bindings),
        "trust_store_hash": canonical_json_sha256(store),
        "revocation_checked": True,
        "key_fingerprint_sha256": key_fingerprint,
        **audit_verification,
    }
    return {
        **verification,
        "verification_receipt_hash": canonical_json_sha256(verification),
    }


def _public_key_fingerprint(public_key_pem: str, *, openssl: str) -> str:
    completed = subprocess.run(
        [openssl, "pkey", "-pubin", "-outform", "DER"],
        input=public_key_pem.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=False,
    )
    if completed.returncode != 0 or not completed.stdout:
        raise ValueError("receipt public key fingerprint is unavailable")
    return hashlib.sha256(completed.stdout).hexdigest()


def _audit_chain_hash(row: Mapping[str, Any], previous_hash: str) -> str:
    try:
        metadata = json.loads(str(row["metadata_json"] or "{}"))
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("canonical Audit metadata is malformed") from exc
    value = {
        "actor_type": row["actor_type"],
        "actor_id": row["actor_id"],
        "action": row["action"],
        "entity_type": row["entity_type"],
        "entity_id": row["entity_id"],
        "before_hash": row["before_hash"],
        "after_hash": row["after_hash"],
        "metadata_json": metadata,
        "previous": previous_hash,
    }
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, default=str
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _verify_canonical_audit_anchor(
    payload: Mapping[str, Any],
    *,
    purpose: str,
    key_id: str,
    key_fingerprint: str,
    core_connection: sqlite3.Connection | None,
) -> Mapping[str, Any]:
    audit_id = str(payload.get("core_audit_id") or payload.get("audit_id") or "")
    if re.fullmatch(r"aud[A-Za-z0-9_.:-]{2,127}", audit_id) is None:
        raise ValueError("receipt canonical Audit id is invalid")
    owns_connection = core_connection is None
    identity = None
    path = None
    if core_connection is None:
        raw_path = str(os.environ.get("AGENTOPS_DB_PATH") or "").strip()
        path = Path(raw_path) if raw_path else _DEFAULT_CORE_DATABASE
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            raise ValueError("Core receipt Audit database path is unsafe or unavailable")
        identity = path.stat()
        uri = f"file:{path.resolve(strict=True).as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
    else:
        conn = core_connection
    previous_hash = "genesis"
    anchor: sqlite3.Row | None = None
    started_read_transaction = False
    try:
        if owns_connection:
            conn.execute("PRAGMA query_only=ON")
        if not conn.in_transaction:
            conn.execute("BEGIN")
            started_read_transaction = True
        rows = conn.execute(
            """SELECT actor_type,actor_id,action,entity_type,entity_id,
                      before_hash,after_hash,metadata_json,tamper_chain_hash
               FROM audit_logs ORDER BY rowid"""
        )
        for row in rows:
            expected_hash = _audit_chain_hash(row, previous_hash)
            if row["tamper_chain_hash"] != expected_hash:
                raise ValueError("canonical Audit tamper chain verification failed")
            previous_hash = expected_hash
            if row["entity_id"] == audit_id:
                if anchor is not None:
                    raise ValueError("Core receipt canonical Audit anchor is ambiguous")
                anchor = row
        state = conn.execute(
            "SELECT head_hash FROM audit_chain_state WHERE singleton_id=1"
        ).fetchone()
        if state is None or state["head_hash"] != previous_hash:
            raise ValueError("canonical Audit chain head readback failed")
    except sqlite3.Error as exc:
        raise ValueError("Core receipt canonical Audit readback failed") from exc
    finally:
        if started_read_transaction:
            conn.rollback()
        if owns_connection:
            conn.close()
    if owns_connection and path is not None and identity is not None:
        after = path.stat()
        if (identity.st_dev, identity.st_ino) != (after.st_dev, after.st_ino):
            raise ValueError("Core receipt Audit database identity changed during readback")
    if anchor is None:
        raise ValueError("Core receipt canonical Audit anchor is missing")
    try:
        metadata = json.loads(anchor["metadata_json"])
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Core receipt canonical Audit anchor is malformed") from exc
    payload_hash = canonical_json_sha256(payload)
    expected = {
        "schema": "template.core-receipt-audit/v2",
        "purpose": purpose,
        "payload_sha256": payload_hash,
        "issuer_key_id": key_id,
        "issuer_key_fingerprint_sha256": key_fingerprint,
    }
    if (
        anchor["actor_type"] != "system"
        or anchor["actor_id"] != "mis_core"
        or anchor["action"] != "template_core.receipt.issue"
        or anchor["entity_type"] != "template_core_receipt"
        or anchor["before_hash"] is not None
        or anchor["after_hash"] != payload_hash
        or metadata != expected
    ):
        raise ValueError("Core receipt canonical Audit anchor binding changed")
    return {
        "audit_id": audit_id,
        "audit_readback_verified": True,
        "audit_chain_head_hash": previous_hash,
    }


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


def _production_core_verify(implementation: Any) -> Any:
    """Capture the production implementation outside caller-mutable instance state."""

    def verify(
        self: "TrustedCoreReceiptVerifier",
        payload: Mapping[str, Any],
        proof: Mapping[str, Any],
        *,
        purpose: str,
        expected_bindings: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        if type(self) is not TrustedCoreReceiptVerifier:
            raise ValueError("Core verifier must be the exact production class")
        with _CORE_VERIFIER_CONFIGS_LOCK:
            configuration = _CORE_VERIFIER_CONFIGS.get(self)
        if configuration is None:
            raise ValueError("Core verifier was not created by the production factory")
        trust_store_path, trust_store_identity, core_connection = configuration
        return implementation(
            trust_store_path,
            trust_store_identity,
            core_connection,
            payload,
            proof,
            purpose=purpose,
            expected_bindings=expected_bindings,
        )

    return verify


class TrustedCoreReceiptVerifier:
    """Verify Core-issued receipts using public keys only and exact bindings."""

    __slots__ = ("__weakref__",)

    def __init__(self) -> None:
        # Production verifiers intentionally retain no caller-supplied path,
        # store identity, implementation, or executable reference.
        pass

    def __getattribute__(self, name: str) -> Any:
        if name == "verify":
            descriptor = type(self).__dict__.get("verify")
            if (
                descriptor is not _CORE_VERIFY_DESCRIPTOR
                or getattr(descriptor, "__code__", None) is not _CORE_VERIFY_CODE
            ):
                raise ValueError("Core receipt verifier implementation changed")
        return object.__getattribute__(self, name)

    @classmethod
    def from_environment(cls) -> "TrustedCoreReceiptVerifier | None":
        if cls is not TrustedCoreReceiptVerifier:
            return None
        try:
            path = _operator_path("AGENTOPS_CORE_RECEIPT_TRUST_STORE")
            _, identity = _read_operator_json(path)
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        verifier = cls()
        with _CORE_VERIFIER_CONFIGS_LOCK:
            _CORE_VERIFIER_CONFIGS[verifier] = (path, identity, None)
        return verifier

    verify = _production_core_verify(_verify_core_receipt)


_CORE_VERIFIER_CONFIGS: WeakKeyDictionary[
    TrustedCoreReceiptVerifier,
    tuple[Path, tuple[int, int, int], sqlite3.Connection | None],
] = WeakKeyDictionary()
_CORE_VERIFIER_CONFIGS_LOCK = RLock()
_CORE_VERIFY_DESCRIPTOR = TrustedCoreReceiptVerifier.__dict__["verify"]
_CORE_VERIFY_CODE = _CORE_VERIFY_DESCRIPTOR.__code__


def build_core_receipt_verifier(
    *,
    required: bool = True,
) -> TrustedCoreReceiptVerifier | None:
    """Composition boundary for domains; never loads or returns a signing secret."""
    verifier = TrustedCoreReceiptVerifier.from_environment()
    if required and verifier is None:
        raise RuntimeError("AGENTOPS_CORE_RECEIPT_TRUST_STORE is not safely configured")
    return verifier


def _build_core_bound_receipt_verifier(
    core_connection: sqlite3.Connection,
) -> TrustedCoreReceiptVerifier:
    """C0-only composition helper bound to the configured canonical ledger."""

    verifier = build_core_receipt_verifier(required=True)
    assert verifier is not None
    expected_path = Path(
        str(os.environ.get("AGENTOPS_DB_PATH") or _DEFAULT_CORE_DATABASE)
    ).resolve(strict=True)
    rows = core_connection.execute("PRAGMA database_list").fetchall()
    main_path = next((str(row[2]) for row in rows if str(row[1]) == "main"), "")
    if not main_path or Path(main_path).resolve(strict=True) != expected_path:
        raise RuntimeError(
            "Core receipt verifier connection is not the configured MIS Core database"
        )
    with _CORE_VERIFIER_CONFIGS_LOCK:
        trust_path, trust_identity, _ = _CORE_VERIFIER_CONFIGS[verifier]
        _CORE_VERIFIER_CONFIGS[verifier] = (
            trust_path, trust_identity, core_connection,
        )
    return verifier


__all__ = [
    "TrustedCoreReceiptVerifier",
    "TrustedManifestVerifier",
    "build_core_receipt_verifier",
]
