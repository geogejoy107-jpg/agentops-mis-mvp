"""Core-only Ed25519 receipt issuance for governed template adapters.

Domain templates must only receive :class:`TrustedCoreReceiptVerifier`.  This
module is intentionally mounted by the MIS Core composition root so private
signing material never crosses the domain-template boundary.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import sqlite3
from pathlib import Path
from typing import Any, Mapping

from .contracts import canonical_json_sha256


_PURPOSE_RE = re.compile(r"[a-z][a-z0-9_.-]{2,127}")
_KEY_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")

CORE_RECEIPT_AUDIT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS audit_logs (
    audit_id TEXT PRIMARY KEY,
    actor_type TEXT NOT NULL CHECK(actor_type IN ('user','agent','system')),
    actor_id TEXT,
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    before_hash TEXT,
    after_hash TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    tamper_chain_hash TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_chain_state (
    singleton_id INTEGER PRIMARY KEY CHECK(singleton_id = 1),
    head_hash TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

INSERT OR IGNORE INTO audit_chain_state(singleton_id, head_hash, updated_at)
SELECT 1,
       COALESCE((SELECT tamper_chain_hash FROM audit_logs ORDER BY rowid DESC LIMIT 1), 'genesis'),
       CURRENT_TIMESTAMP;

CREATE TRIGGER IF NOT EXISTS trg_audit_chain_head_after_insert
AFTER INSERT ON audit_logs
BEGIN
    UPDATE audit_chain_state
    SET head_hash = NEW.tamper_chain_hash,
        updated_at = NEW.created_at
    WHERE singleton_id = 1;
END;

CREATE TABLE IF NOT EXISTS template_core_receipt_audit_v1 (
    audit_id TEXT PRIMARY KEY,
    purpose TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    key_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class CoreReceiptIssuer:
    """Issue purpose-scoped receipts with an operator-owned Ed25519 key."""

    def __init__(
        self,
        private_key_path: Path,
        *,
        key_id: str,
        trust_store_path: Path,
        openssl: str | None = None,
    ) -> None:
        self.private_key_path = _safe_operator_file(private_key_path, "signing key")
        self.trust_store_path = _safe_operator_file(trust_store_path, "trust store")
        if _KEY_ID_RE.fullmatch(key_id) is None:
            raise ValueError("Core receipt signing key id is invalid")
        self.key_id = key_id
        self.openssl = openssl or shutil.which("openssl") or ""
        if not Path(self.openssl).is_absolute() or not Path(self.openssl).is_file():
            raise RuntimeError("A trusted absolute openssl executable is required")
        self.allowed_purposes, self.public_key_fingerprint = (
            self._assert_public_key_binding()
        )

    @classmethod
    def from_environment(cls, *, required: bool = True) -> "CoreReceiptIssuer | None":
        key_path = str(os.environ.get("AGENTOPS_CORE_RECEIPT_SIGNING_KEY") or "").strip()
        key_id = str(os.environ.get("AGENTOPS_CORE_RECEIPT_SIGNING_KEY_ID") or "").strip()
        trust_path = str(os.environ.get("AGENTOPS_CORE_RECEIPT_TRUST_STORE") or "").strip()
        if not key_path or not key_id or not trust_path:
            if required:
                raise RuntimeError("Core receipt signing key, key id and trust store are required")
            return None
        return cls(Path(key_path), key_id=key_id, trust_store_path=Path(trust_path))

    def issue(self, payload: Mapping[str, Any], *, purpose: str) -> dict[str, Any]:
        """Return an opaque payload/proof envelope accepted by C0's verifier."""
        if _PURPOSE_RE.fullmatch(purpose) is None:
            raise ValueError("Core receipt purpose is invalid")
        if purpose not in self.allowed_purposes:
            raise ValueError("Core receipt signing key is not authorized for this purpose")
        document = dict(payload)
        message = json.dumps(
            {"purpose": purpose, "payload": document},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        with tempfile.TemporaryDirectory(prefix="agentops-core-issue-") as directory:
            root = Path(directory)
            message_path = root / "message.json"
            signature_path = root / "signature.bin"
            message_path.write_bytes(message)
            completed = subprocess.run(
                [
                    self.openssl,
                    "pkeyutl",
                    "-sign",
                    "-inkey",
                    str(self.private_key_path),
                    "-rawin",
                    "-in",
                    str(message_path),
                    "-out",
                    str(signature_path),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            if completed.returncode != 0:
                raise RuntimeError("Core receipt signing failed")
            signature = signature_path.read_bytes()
        if len(signature) != 64:
            raise RuntimeError("Core receipt signature has an invalid length")
        envelope = {
            "payload": document,
            "proof": {
                "algorithm": "ed25519",
                "key_id": self.key_id,
                "key_fingerprint_sha256": self.public_key_fingerprint,
                "purpose": purpose,
                "payload_sha256": canonical_json_sha256(document),
                "value": base64.b64encode(signature).decode("ascii"),
            },
        }
        return {**envelope, "receipt_hash": canonical_json_sha256(envelope)}

    def issue_audited(
        self,
        conn: sqlite3.Connection,
        payload: Mapping[str, Any],
        *,
        purpose: str,
        created_at: str,
    ) -> dict[str, Any]:
        """Atomically persist both Audit anchors and issue their envelope."""

        savepoint = "template_core_receipt_issue"
        conn.execute(f"SAVEPOINT {savepoint}")
        try:
            envelope = self._issue_audited(
                conn, payload, purpose=purpose, created_at=created_at,
            )
        except Exception:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise
        conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        return envelope

    def _issue_audited(
        self,
        conn: sqlite3.Connection,
        payload: Mapping[str, Any],
        *,
        purpose: str,
        created_at: str,
    ) -> dict[str, Any]:
        """Persist the Core Audit anchor before issuing the bound envelope.

        The caller owns the surrounding transaction.  A signing failure then
        rolls the domain mutation, outbox entry and Audit anchor back together.
        """
        if not created_at:
            raise ValueError("Core receipt Audit requires an immutable timestamp")
        base = dict(payload)
        if "authority" in base or "core_audit_id" in base:
            raise ValueError("Core receipt authority fields are issuer-owned")
        supplied_key_id = base.pop("issuer_key_id", self.key_id)
        supplied_fingerprint = base.pop(
            "issuer_key_fingerprint", self.public_key_fingerprint
        )
        if supplied_key_id != self.key_id or supplied_fingerprint != self.public_key_fingerprint:
            raise ValueError("Core receipt issuer epoch fields are issuer-owned")
        epoch_binding = {
            "key_id": self.key_id,
            "public_key_fingerprint_sha256": self.public_key_fingerprint,
        }
        audit_id = f"aud_tpl_{canonical_json_sha256({'purpose': purpose, 'payload': base, 'issuer_epoch': epoch_binding})[:24]}"
        authority_binding = (
            {"core_audit_id": audit_id}
            if "audit_id" in base
            else {"audit_id": audit_id}
        )
        document = {
            "authority": "mis_core",
            **authority_binding,
            "issuer_key_id": self.key_id,
            "issuer_key_fingerprint": self.public_key_fingerprint,
            **base,
        }
        payload_hash = canonical_json_sha256(document)
        metadata = {
            "schema": "template.core-receipt-audit/v2",
            "purpose": purpose,
            "payload_sha256": payload_hash,
            "issuer_key_id": self.key_id,
            "issuer_key_fingerprint_sha256": self.public_key_fingerprint,
        }
        metadata_json = json.dumps(metadata, ensure_ascii=False)
        conn.create_function(
            "agentops_audit_chain_hash", 9, _audit_chain_hash_sql,
            deterministic=True,
        )
        conn.execute(
            """INSERT OR IGNORE INTO audit_logs(
                   audit_id,actor_type,actor_id,action,entity_type,entity_id,
                   before_hash,after_hash,metadata_json,tamper_chain_hash,created_at
               )
               SELECT ?,'system','mis_core','template_core.receipt.issue',
                      'template_core_receipt',?,NULL,?,?,
                      agentops_audit_chain_hash(
                          'system','mis_core','template_core.receipt.issue',
                          'template_core_receipt',?,NULL,?,?,head_hash
                      ),?
               FROM audit_chain_state WHERE singleton_id=1""",
            (
                audit_id, audit_id, payload_hash, metadata_json,
                audit_id, payload_hash, metadata_json, created_at,
            ),
        )
        canonical = conn.execute(
            """SELECT actor_type,actor_id,action,entity_type,entity_id,
                      before_hash,after_hash,metadata_json,tamper_chain_hash,created_at
               FROM audit_logs WHERE audit_id=?""",
            (audit_id,),
        ).fetchone()
        if canonical is None:
            raise RuntimeError("Core receipt canonical Audit anchor was not persisted")
        canonical_values = tuple(canonical)
        expected_prefix = (
            "system", "mis_core", "template_core.receipt.issue",
            "template_core_receipt", audit_id, None, payload_hash, metadata_json,
        )
        if canonical_values[:8] != expected_prefix or canonical_values[9] != created_at:
            raise ValueError("Core receipt Audit id replay changed its canonical binding")
        if not re.fullmatch(r"[0-9a-f]{64}", str(canonical_values[8] or "")):
            raise ValueError("Core receipt canonical Audit anchor has no tamper-chain hash")
        existing = conn.execute(
            """SELECT purpose,payload_hash,key_id,created_at
               FROM template_core_receipt_audit_v1 WHERE audit_id=?""",
            (audit_id,),
        ).fetchone()
        expected = (purpose, payload_hash, self.key_id, created_at)
        if existing is not None and tuple(existing) != expected:
            raise ValueError("Core receipt Audit id replay changed its authority binding")
        if existing is None:
            conn.execute(
                """INSERT INTO template_core_receipt_audit_v1(
                       audit_id,purpose,payload_hash,key_id,created_at
                   ) VALUES(?,?,?,?,?)""",
                (audit_id, purpose, payload_hash, self.key_id, created_at),
            )
        return self.issue(document, purpose=purpose)

    def _assert_public_key_binding(self) -> tuple[frozenset[str], str]:
        store = json.loads(self.trust_store_path.read_text(encoding="utf-8"))
        keys = store.get("keys") if isinstance(store, Mapping) else None
        key = keys.get(self.key_id) if isinstance(keys, Mapping) else None
        if (
            not isinstance(key, Mapping)
            or key.get("algorithm") != "ed25519"
            or key.get("revoked") is not False
            or not isinstance(key.get("purposes"), list)
        ):
            raise RuntimeError("Core signing key is missing, revoked or invalid in the trust store")
        completed = subprocess.run(
            [
                self.openssl,
                "pkey",
                "-in",
                str(self.private_key_path),
                "-pubout",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        configured = str(key.get("public_key_pem") or "").strip().encode("utf-8")
        if completed.returncode != 0 or completed.stdout.strip() != configured:
            raise RuntimeError("Core private signing key does not match the configured trust root")
        fingerprint = _public_key_fingerprint(
            configured.decode("utf-8"), openssl=self.openssl
        )
        return (
            frozenset(str(purpose) for purpose in key["purposes"]),
            fingerprint,
        )


def _audit_chain_hash_sql(
    actor_type: Any,
    actor_id: Any,
    action: Any,
    entity_type: Any,
    entity_id: Any,
    before_hash: Any,
    after_hash: Any,
    metadata_json: Any,
    previous_hash: Any,
) -> str:
    metadata = json.loads(str(metadata_json or "{}"))
    value = {
        "actor_type": actor_type,
        "actor_id": actor_id,
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "before_hash": before_hash,
        "after_hash": after_hash,
        "metadata_json": metadata,
        "previous": previous_hash,
    }
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, default=str
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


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
        raise RuntimeError("Core receipt public key fingerprint could not be derived")
    return hashlib.sha256(completed.stdout).hexdigest()


def _safe_operator_file(path: Path, label: str) -> Path:
    if not path.is_absolute() or path.is_symlink():
        raise RuntimeError(f"Core {label} must be an absolute non-symlink file")
    try:
        metadata = path.stat()
    except OSError as exc:
        raise RuntimeError(f"Core {label} is unavailable") from exc
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise RuntimeError(f"Core {label} must be a private regular file")
    if hasattr(os, "getuid") and metadata.st_uid != os.getuid():
        raise RuntimeError(f"Core {label} must be owned by the service account")
    return path.resolve(strict=True)


__all__ = ["CORE_RECEIPT_AUDIT_SCHEMA_SQL", "CoreReceiptIssuer"]
