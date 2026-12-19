from __future__ import annotations

import json
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
import base64
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from template_runtime.core_receipt_issuer import (
    CORE_RECEIPT_AUDIT_SCHEMA_SQL,
    CoreReceiptIssuer,
)
from template_runtime.trust import build_core_receipt_verifier
import template_runtime.trust as trust_module


class CoreReceiptIssuerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.openssl = shutil.which("openssl")
        if not self.openssl:
            self.skipTest("openssl is unavailable")
        self.private_key = self.root / "private.pem"
        self.public_key = self.root / "public.pem"
        subprocess.run(
            [self.openssl, "genpkey", "-algorithm", "ed25519", "-out", str(self.private_key)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [self.openssl, "pkey", "-in", str(self.private_key), "-pubout", "-out", str(self.public_key)],
            check=True,
            capture_output=True,
        )
        self.private_key.chmod(0o600)
        self.trust_store = self.root / "trust.json"
        self.trust_store.write_text(
            json.dumps(
                {
                    "keys": {
                        "core-production": {
                            "algorithm": "ed25519",
                            "revoked": False,
                            "purposes": ["research.domain-record-commit.v1"],
                            "public_key_pem": self.public_key.read_text(encoding="utf-8"),
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        self.trust_store.chmod(0o600)
        self.database = self.root / "core.sqlite3"
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.executescript(CORE_RECEIPT_AUDIT_SCHEMA_SQL)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_issued_envelope_verifies_with_public_key_only_boundary(self) -> None:
        issuer = CoreReceiptIssuer(
            self.private_key,
            key_id="core-production",
            trust_store_path=self.trust_store,
            openssl=self.openssl,
        )
        payload = {
            "workspace_id": "workspace-a",
            "record_id": "experiment-1",
            "committed": True,
        }
        envelope = issuer.issue(payload, purpose="research.domain-record-commit.v1")
        message = self.root / "verify.json"
        signature = self.root / "verify.sig"
        message.write_text(
            json.dumps(
                {
                    "purpose": "research.domain-record-commit.v1",
                    "payload": payload,
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        signature.write_bytes(base64.b64decode(envelope["proof"]["value"]))
        completed = subprocess.run(
            [
                self.openssl,
                "pkeyutl",
                "-verify",
                "-pubin",
                "-inkey",
                str(self.public_key),
                "-rawin",
                "-in",
                str(message),
                "-sigfile",
                str(signature),
            ],
            capture_output=True,
        )
        self.assertEqual(completed.returncode, 0)
        self.assertNotIn("private", json.dumps(envelope).lower())
        der = subprocess.run(
            [self.openssl, "pkey", "-pubin", "-in", str(self.public_key), "-outform", "DER"],
            check=True,
            capture_output=True,
        ).stdout
        self.assertEqual(
            envelope["proof"]["key_fingerprint_sha256"],
            hashlib.sha256(der).hexdigest(),
        )

    def test_audited_receipt_requires_canonical_chain_readback(self) -> None:
        issuer = CoreReceiptIssuer(
            self.private_key,
            key_id="core-production",
            trust_store_path=self.trust_store,
            openssl=self.openssl,
        )
        payload = {
            "workspace_id": "workspace-a",
            "record_id": "experiment-1",
            "committed": True,
        }
        with closing(sqlite3.connect(self.database)) as conn, conn:
            seed_metadata = json.dumps(
                {"source": "preexisting-server-audit"}, ensure_ascii=False
            )
            seed_hash = hashlib.sha256(json.dumps(
                {
                    "actor_type": "system", "actor_id": "server",
                    "action": "preexisting.action", "entity_type": "run",
                    "entity_id": "run_existing", "before_hash": None,
                    "after_hash": "a" * 64,
                    "metadata_json": json.loads(seed_metadata),
                    "previous": "genesis",
                },
                ensure_ascii=False, sort_keys=True, default=str,
            ).encode("utf-8")).hexdigest()
            conn.execute(
                """INSERT INTO audit_logs(
                       audit_id,actor_type,actor_id,action,entity_type,entity_id,
                       before_hash,after_hash,metadata_json,tamper_chain_hash,created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "aud_seed", "system", "server", "preexisting.action",
                    "run", "run_existing", None, "a" * 64, seed_metadata,
                    seed_hash, "2026-08-11T00:00:00Z",
                ),
            )
            envelope = issuer.issue_audited(
                conn,
                payload,
                purpose="research.domain-record-commit.v1",
                created_at="2026-08-12T00:00:00Z",
            )
            row = conn.execute(
                "SELECT action,tamper_chain_hash FROM audit_logs WHERE audit_id=?",
                (envelope["payload"]["audit_id"],),
            ).fetchone()
            self.assertEqual(row[0], "template_core.receipt.issue")
            self.assertRegex(row[1], r"^[0-9a-f]{64}$")
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0], 2
            )
        with patch.dict(
            os.environ,
            {
                "AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(self.trust_store),
                "AGENTOPS_DB_PATH": str(self.database),
            },
            clear=False,
        ):
            verifier = build_core_receipt_verifier(required=True)
            verification = verifier.verify(
                envelope["payload"],
                envelope["proof"],
                purpose="research.domain-record-commit.v1",
                expected_bindings=payload,
            )
            self.assertTrue(verification["audit_readback_verified"])
            with closing(sqlite3.connect(self.database)) as conn, conn:
                conn.execute(
                    "DELETE FROM audit_logs WHERE audit_id=?",
                    (envelope["payload"]["audit_id"],),
                )
                conn.commit()
            with self.assertRaisesRegex(ValueError, "Audit|chain"):
                verifier.verify(
                    envelope["payload"],
                    envelope["proof"],
                    purpose="research.domain-record-commit.v1",
                    expected_bindings=payload,
                )

    def test_unset_database_environment_uses_server_default_binding(self) -> None:
        issuer = CoreReceiptIssuer(
            self.private_key,
            key_id="core-production",
            trust_store_path=self.trust_store,
            openssl=self.openssl,
        )
        payload = {"workspace_id": "workspace-default", "record_id": "record-default"}
        with closing(sqlite3.connect(self.database)) as conn, conn:
            envelope = issuer.issue_audited(
                conn,
                payload,
                purpose="research.domain-record-commit.v1",
                created_at="2026-08-12T00:00:00Z",
            )
            conn.commit()
        with (
            patch.dict(
                os.environ,
                {"AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(self.trust_store)},
                clear=True,
            ),
            patch(
                "template_runtime.trust._DEFAULT_CORE_DATABASE", self.database
            ),
        ):
            verifier = build_core_receipt_verifier(required=True)
            verification = verifier.verify(
                envelope["payload"], envelope["proof"],
                purpose="research.domain-record-commit.v1",
                expected_bindings=payload,
            )
        self.assertTrue(verification["audit_readback_verified"])
        self.assertEqual(
            trust_module._DEFAULT_CORE_DATABASE,
            Path(trust_module.__file__).resolve().parents[1] / "agentops_mis.db",
        )

    def test_signing_failure_rolls_back_both_audit_anchors(self) -> None:
        issuer = CoreReceiptIssuer(
            self.private_key,
            key_id="core-production",
            trust_store_path=self.trust_store,
            openssl=self.openssl,
        )
        with closing(sqlite3.connect(self.database, isolation_level=None)) as conn, conn:
            with patch.object(issuer, "issue", side_effect=RuntimeError("sign failed")):
                with self.assertRaisesRegex(RuntimeError, "sign failed"):
                    issuer.issue_audited(
                        conn,
                        {"workspace_id": "workspace-a", "record_id": "record-fail"},
                        purpose="research.domain-record-commit.v1",
                        created_at="2026-08-12T00:00:00Z",
                    )
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0], 0)

    def test_caller_cannot_override_nested_core_audit_id(self) -> None:
        issuer = CoreReceiptIssuer(
            self.private_key,
            key_id="core-production",
            trust_store_path=self.trust_store,
            openssl=self.openssl,
        )
        with closing(sqlite3.connect(self.database)) as conn, conn:
            with self.assertRaisesRegex(ValueError, "issuer-owned"):
                issuer.issue_audited(
                    conn,
                    {
                        "audit_id": "aud_nested",
                        "core_audit_id": "aud_attacker_override",
                        "workspace_id": "workspace-a",
                    },
                    purpose="research.domain-record-commit.v1",
                    created_at="2026-08-12T00:00:00Z",
                )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0], 0,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT head_hash FROM audit_chain_state WHERE singleton_id=1"
                ).fetchone()[0],
                "genesis",
            )

    def test_duplicate_companion_binding_mismatch_does_not_advance_chain(self) -> None:
        issuer = CoreReceiptIssuer(
            self.private_key,
            key_id="core-production",
            trust_store_path=self.trust_store,
            openssl=self.openssl,
        )
        payload = {"workspace_id": "workspace-a", "record_id": "record-replay"}
        with closing(sqlite3.connect(self.database, isolation_level=None)) as conn, conn:
            envelope = issuer.issue_audited(
                conn, payload,
                purpose="research.domain-record-commit.v1",
                created_at="2026-08-12T00:00:00Z",
            )
            audit_id = envelope["payload"]["audit_id"]
            head = conn.execute(
                "SELECT head_hash FROM audit_chain_state WHERE singleton_id=1"
            ).fetchone()[0]
            conn.execute(
                "UPDATE template_core_receipt_audit_v1 SET created_at='changed' WHERE audit_id=?",
                (audit_id,),
            )
            with self.assertRaisesRegex(ValueError, "authority binding"):
                issuer.issue_audited(
                    conn, payload,
                    purpose="research.domain-record-commit.v1",
                    created_at="2026-08-12T00:00:00Z",
                )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0], 1
            )
            self.assertEqual(
                conn.execute(
                    "SELECT head_hash FROM audit_chain_state WHERE singleton_id=1"
                ).fetchone()[0],
                head,
            )
    def test_same_key_id_rotation_changes_epoch_and_rejects_resigning_old_payload(self) -> None:
        first = CoreReceiptIssuer(
            self.private_key,
            key_id="core-production",
            trust_store_path=self.trust_store,
            openssl=self.openssl,
        )
        with closing(sqlite3.connect(self.database)) as conn, conn:
            old = first.issue_audited(
                conn,
                {"workspace_id": "workspace-a", "record_id": "experiment-1"},
                purpose="research.domain-record-commit.v1",
                created_at="2026-08-12T00:00:00Z",
            )
        rotated_private = self.root / "rotated-private.pem"
        rotated_public = self.root / "rotated-public.pem"
        subprocess.run(
            [self.openssl, "genpkey", "-algorithm", "ed25519", "-out", str(rotated_private)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [self.openssl, "pkey", "-in", str(rotated_private), "-pubout", "-out", str(rotated_public)],
            check=True,
            capture_output=True,
        )
        rotated_private.chmod(0o600)
        store = json.loads(self.trust_store.read_text(encoding="utf-8"))
        store["keys"]["core-production"]["public_key_pem"] = rotated_public.read_text(encoding="utf-8")
        self.trust_store.write_text(json.dumps(store), encoding="utf-8")
        self.trust_store.chmod(0o600)
        rotated = CoreReceiptIssuer(
            rotated_private,
            key_id="core-production",
            trust_store_path=self.trust_store,
            openssl=self.openssl,
        )
        resigned = rotated.issue(old["payload"], purpose="research.domain-record-commit.v1")
        with patch.dict(
            os.environ,
            {
                "AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(self.trust_store),
                "AGENTOPS_DB_PATH": str(self.database),
            },
            clear=False,
        ):
            verifier = build_core_receipt_verifier(required=True)
            with self.assertRaisesRegex(ValueError, "epoch"):
                verifier.verify(
                    resigned["payload"],
                    resigned["proof"],
                    purpose="research.domain-record-commit.v1",
                    expected_bindings={"workspace_id": "workspace-a"},
                )

    def test_tamper_wrong_purpose_and_wrong_binding_fail(self) -> None:
        issuer = CoreReceiptIssuer(
            self.private_key,
            key_id="core-production",
            trust_store_path=self.trust_store,
            openssl=self.openssl,
        )
        payload = {"workspace_id": "workspace-a", "committed": True}
        envelope = issuer.issue(payload, purpose="research.domain-record-commit.v1")
        with self.assertRaises(ValueError):
            issuer.issue(payload, purpose="research.outbox-event-commit.v1")
        tampered_message = self.root / "tampered.json"
        signature = self.root / "tampered.sig"
        tampered_message.write_text(
            json.dumps(
                {
                    "purpose": "research.domain-record-commit.v1",
                    "payload": {**payload, "committed": False},
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        signature.write_bytes(base64.b64decode(envelope["proof"]["value"]))
        completed = subprocess.run(
            [
                self.openssl,
                "pkeyutl",
                "-verify",
                "-pubin",
                "-inkey",
                str(self.public_key),
                "-rawin",
                "-in",
                str(tampered_message),
                "-sigfile",
                str(signature),
            ],
            capture_output=True,
        )
        self.assertNotEqual(completed.returncode, 0)

    def test_environment_rejects_missing_wrong_and_unsafe_keys(self) -> None:
        environment = {
            "AGENTOPS_CORE_RECEIPT_SIGNING_KEY": str(self.private_key),
            "AGENTOPS_CORE_RECEIPT_SIGNING_KEY_ID": "core-production",
            "AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(self.trust_store),
        }
        with patch.dict(os.environ, environment, clear=False):
            self.assertIsInstance(CoreReceiptIssuer.from_environment(), CoreReceiptIssuer)
        link = self.root / "private-link.pem"
        link.symlink_to(self.private_key)
        with self.assertRaises(RuntimeError):
            CoreReceiptIssuer(
                link,
                key_id="core-production",
                trust_store_path=self.trust_store,
                openssl=self.openssl,
            )
        other_private = self.root / "other-private.pem"
        subprocess.run(
            [self.openssl, "genpkey", "-algorithm", "ed25519", "-out", str(other_private)],
            check=True,
            capture_output=True,
        )
        other_private.chmod(0o600)
        with self.assertRaises(RuntimeError):
            CoreReceiptIssuer(
                other_private,
                key_id="core-production",
                trust_store_path=self.trust_store,
                openssl=self.openssl,
            )


if __name__ == "__main__":
    unittest.main()
