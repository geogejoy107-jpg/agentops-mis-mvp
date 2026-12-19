from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from template_runtime.contracts import canonical_json_sha256
from template_runtime.trust import (
    TrustedCoreReceiptVerifier,
    TrustedManifestVerifier,
    _audit_chain_hash,
    _build_core_bound_receipt_verifier,
    _verify_canonical_audit_anchor,
    build_core_receipt_verifier,
)
from template_runtime.core_receipt_issuer import CORE_RECEIPT_AUDIT_SCHEMA_SQL


class _StreamingOnlyCursor:
    def __init__(self, cursor: sqlite3.Cursor) -> None:
        self.cursor = cursor

    def __iter__(self):
        return iter(self.cursor)

    def fetchall(self):
        raise AssertionError("canonical Audit verification must stream the ledger")


class _StreamingOnlyConnection:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def execute(self, statement: str, parameters=()):
        cursor = self.connection.execute(statement, parameters)
        if "FROM audit_logs ORDER BY rowid" in statement:
            return _StreamingOnlyCursor(cursor)
        return cursor

    @property
    def in_transaction(self) -> bool:
        return self.connection.in_transaction

    def rollback(self) -> None:
        self.connection.rollback()


class _ConcurrentAppendCursor(_StreamingOnlyCursor):
    def __init__(self, cursor: sqlite3.Cursor, append) -> None:
        super().__init__(cursor)
        self.append = append

    def __iter__(self):
        iterator = iter(self.cursor)
        first = next(iterator)
        self.append()
        yield first
        yield from iterator


class _ConcurrentAppendConnection(_StreamingOnlyConnection):
    def __init__(self, connection: sqlite3.Connection, append) -> None:
        super().__init__(connection)
        self.append = append

    def execute(self, statement: str, parameters=()):
        cursor = self.connection.execute(statement, parameters)
        if "FROM audit_logs ORDER BY rowid" in statement:
            return _ConcurrentAppendCursor(cursor, self.append)
        return cursor


class CanonicalAuditStreamingTests(unittest.TestCase):
    def test_anchor_verification_streams_without_fetchall(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.executescript(CORE_RECEIPT_AUDIT_SCHEMA_SQL)
        payload = {"core_audit_id": "aud_stream_anchor", "committed": True}
        payload_hash = canonical_json_sha256(payload)
        purpose = "research.domain-record-commit.v1"
        key_id = "core-stream"
        key_fingerprint = "f" * 64
        metadata = {
            "schema": "template.core-receipt-audit/v2",
            "purpose": purpose,
            "payload_sha256": payload_hash,
            "issuer_key_id": key_id,
            "issuer_key_fingerprint_sha256": key_fingerprint,
        }
        row = {
            "actor_type": "system",
            "actor_id": "mis_core",
            "action": "template_core.receipt.issue",
            "entity_type": "template_core_receipt",
            "entity_id": "aud_stream_anchor",
            "before_hash": None,
            "after_hash": payload_hash,
            "metadata_json": json.dumps(metadata, sort_keys=True),
        }
        chain_hash = _audit_chain_hash(row, "genesis")
        connection.execute(
            """INSERT INTO audit_logs(
                   audit_id,actor_type,actor_id,action,entity_type,entity_id,
                   before_hash,after_hash,metadata_json,tamper_chain_hash,created_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "audit-row-stream",
                row["actor_type"],
                row["actor_id"],
                row["action"],
                row["entity_type"],
                row["entity_id"],
                row["before_hash"],
                row["after_hash"],
                row["metadata_json"],
                chain_hash,
                "2026-08-12T00:00:00Z",
            ),
        )
        verified = _verify_canonical_audit_anchor(
            payload,
            purpose=purpose,
            key_id=key_id,
            key_fingerprint=key_fingerprint,
            core_connection=_StreamingOnlyConnection(connection),
        )
        self.assertTrue(verified["audit_readback_verified"])
        self.assertEqual(verified["audit_id"], "aud_stream_anchor")
        connection.close()

    def test_wal_append_during_stream_uses_one_consistent_read_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "core.sqlite3"
            setup = sqlite3.connect(database)
            setup.executescript(CORE_RECEIPT_AUDIT_SCHEMA_SQL)
            setup.execute("PRAGMA journal_mode=WAL")
            setup.close()
            reader = sqlite3.connect(database)
            writer = sqlite3.connect(database)
            reader.row_factory = sqlite3.Row
            writer.row_factory = sqlite3.Row
            payload = {"core_audit_id": "aud_wal_anchor", "committed": True}
            payload_hash = canonical_json_sha256(payload)
            purpose = "research.domain-record-commit.v1"
            key_id = "core-wal"
            key_fingerprint = "a" * 64
            metadata = {
                "schema": "template.core-receipt-audit/v2",
                "purpose": purpose,
                "payload_sha256": payload_hash,
                "issuer_key_id": key_id,
                "issuer_key_fingerprint_sha256": key_fingerprint,
            }
            anchor = {
                "actor_type": "system",
                "actor_id": "mis_core",
                "action": "template_core.receipt.issue",
                "entity_type": "template_core_receipt",
                "entity_id": "aud_wal_anchor",
                "before_hash": None,
                "after_hash": payload_hash,
                "metadata_json": json.dumps(metadata, sort_keys=True),
            }
            anchor_hash = _audit_chain_hash(anchor, "genesis")
            writer.execute(
                """INSERT INTO audit_logs VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    "audit-wal-anchor",
                    anchor["actor_type"],
                    anchor["actor_id"],
                    anchor["action"],
                    anchor["entity_type"],
                    anchor["entity_id"],
                    anchor["before_hash"],
                    anchor["after_hash"],
                    anchor["metadata_json"],
                    anchor_hash,
                    "2026-08-12T00:00:00Z",
                ),
            )
            writer.commit()
            appended = False

            def append_concurrently() -> None:
                nonlocal appended
                self.assertFalse(appended)
                appended = True
                later = {
                    "actor_type": "system",
                    "actor_id": "mis_core",
                    "action": "later.audit",
                    "entity_type": "run",
                    "entity_id": "run_later",
                    "before_hash": None,
                    "after_hash": "b" * 64,
                    "metadata_json": "{}",
                }
                writer.execute(
                    """INSERT INTO audit_logs VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        "audit-wal-later",
                        later["actor_type"],
                        later["actor_id"],
                        later["action"],
                        later["entity_type"],
                        later["entity_id"],
                        later["before_hash"],
                        later["after_hash"],
                        later["metadata_json"],
                        _audit_chain_hash(later, anchor_hash),
                        "2026-08-12T00:00:01Z",
                    ),
                )
                writer.commit()

            verified = _verify_canonical_audit_anchor(
                payload,
                purpose=purpose,
                key_id=key_id,
                key_fingerprint=key_fingerprint,
                core_connection=_ConcurrentAppendConnection(
                    reader, append_concurrently
                ),
            )
            self.assertTrue(verified["audit_readback_verified"])
            self.assertTrue(appended)
            self.assertEqual(
                writer.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0], 2
            )
            reader.close()
            writer.close()


class TrustedCoreReceiptVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.private_key = self.root / "private.pem"
        self.public_key = self.root / "public.pem"
        self.openssl = shutil.which("openssl")
        if not self.openssl:
            self.skipTest("openssl is unavailable")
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
        public_der = subprocess.run(
            [self.openssl, "pkey", "-pubin", "-in", str(self.public_key), "-outform", "DER"],
            check=True,
            capture_output=True,
        ).stdout
        self.key_fingerprint = hashlib.sha256(public_der).hexdigest()
        self.store = self.root / "trust.json"
        self.store.write_text(json.dumps({"keys": {"core-1": {
            "algorithm": "ed25519", "revoked": False,
            "purposes": ["core.prepared_action.consume"],
            "public_key_pem": self.public_key.read_text(),
        }}}), encoding="utf-8")
        self.store.chmod(0o600)
        self.payload = {"action_id": "pa_1", "action_hash": "a" * 64, "status": "consumed"}
        self.proof = self._proof(self.payload, "core.prepared_action.consume")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _proof(self, payload: dict, purpose: str) -> dict:
        message = self.root / "message.json"
        signature = self.root / "signature.bin"
        message.write_text(json.dumps({"purpose": purpose, "payload": payload}, sort_keys=True, separators=(",", ":")), encoding="utf-8")
        subprocess.run(
            [self.openssl, "pkeyutl", "-sign", "-inkey", str(self.private_key), "-rawin", "-in", str(message), "-out", str(signature)],
            check=True,
            capture_output=True,
        )
        return {
            "algorithm": "ed25519", "key_id": "core-1", "purpose": purpose,
            "key_fingerprint_sha256": self.key_fingerprint,
            "payload_sha256": canonical_json_sha256(payload),
            "value": base64.b64encode(signature.read_bytes()).decode("ascii"),
        }

    def _signature_value(self, payload: dict) -> str:
        message = self.root / "manifest.json"
        signature = self.root / "manifest-signature.bin"
        message.write_text(json.dumps(payload, sort_keys=True, separators=(",", ":")), encoding="utf-8")
        subprocess.run(
            [self.openssl, "pkeyutl", "-sign", "-inkey", str(self.private_key), "-rawin", "-in", str(message), "-out", str(signature)],
            check=True,
            capture_output=True,
        )
        return base64.b64encode(signature.read_bytes()).decode("ascii")

    def _verifier(self) -> TrustedCoreReceiptVerifier:
        with patch.dict(
            os.environ,
            {"AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(self.store)},
            clear=False,
        ):
            verifier = build_core_receipt_verifier()
        self.assertIsInstance(verifier, TrustedCoreReceiptVerifier)
        return verifier

    def test_manifest_verifier_uses_same_revocable_public_key_boundary(self) -> None:
        payload = {"id": "research_lab", "version": "1.0.0"}
        signature = {
            "algorithm": "ed25519", "key_id": "core-1",
            "value": self._signature_value(payload),
        }
        result = TrustedManifestVerifier(self.store)(payload, signature)
        self.assertTrue(result["verified"])
        self.assertEqual(result["payload_sha256"], canonical_json_sha256(payload))
        store = json.loads(self.store.read_text())
        store["keys"]["core-1"]["revoked"] = True
        self.store.write_text(json.dumps(store), encoding="utf-8")
        with self.assertRaises(ValueError):
            TrustedManifestVerifier(self.store)(payload, signature)

    def test_valid_signature_is_exactly_purpose_and_binding_scoped(self) -> None:
        result = self._verifier().verify(
            self.payload,
            self.proof,
            purpose="core.prepared_action.consume",
            expected_bindings={"action_id": "pa_1", "action_hash": "a" * 64},
        )
        self.assertTrue(result["verified"])
        self.assertTrue(result["revocation_checked"])
        self.assertEqual(len(result["verification_receipt_hash"]), 64)

    def test_supervisor_terminal_purpose_enforces_key_epoch_and_revocation(self) -> None:
        purpose = "research.local-supervisor-terminal.v1"
        store = json.loads(self.store.read_text(encoding="utf-8"))
        store["keys"]["core-1"]["purposes"].append(purpose)
        self.store.write_text(json.dumps(store), encoding="utf-8")
        payload = {
            "authority": "local_supervisor",
            "execution_id": "local_exec_1",
            "execution_version": 7,
        }
        proof = self._proof(payload, purpose)
        verifier = self._verifier()
        result = verifier.verify(
            payload, proof, purpose=purpose,
            expected_bindings={
                "authority": "local_supervisor",
                "execution_id": "local_exec_1",
                "execution_version": 7,
            },
        )
        self.assertEqual(
            (
                result["verified"], result["key_id"],
                result["key_fingerprint_sha256"],
                result["revocation_checked"],
            ),
            (True, "core-1", self.key_fingerprint, True),
        )
        with self.assertRaises(ValueError):
            verifier.verify(
                payload, {**proof, "key_fingerprint_sha256": "0" * 64},
                purpose=purpose, expected_bindings={"execution_id": "local_exec_1"},
            )
        with self.assertRaises(ValueError):
            verifier.verify(
                payload, proof, purpose="research.operation-execute.v1",
                expected_bindings={"execution_id": "local_exec_1"},
            )
        store["keys"]["core-1"]["revoked"] = True
        self.store.write_text(json.dumps(store), encoding="utf-8")
        with self.assertRaises(ValueError):
            verifier.verify(
                payload, proof, purpose=purpose,
                expected_bindings={"execution_id": "local_exec_1"},
            )

    def test_tamper_wrong_purpose_and_wrong_binding_fail(self) -> None:
        verifier = self._verifier()
        cases = (
            ({**self.payload, "status": "approved"}, self.proof, "core.prepared_action.consume", {"action_id": "pa_1"}),
            (self.payload, self.proof, "core.approval.issue", {"action_id": "pa_1"}),
            (self.payload, self.proof, "core.prepared_action.consume", {"action_id": "pa_2"}),
        )
        for payload, proof, purpose, bindings in cases:
            with self.subTest(purpose=purpose, bindings=bindings), self.assertRaises(ValueError):
                verifier.verify(payload, proof, purpose=purpose, expected_bindings=bindings)

    def test_revoked_wrong_key_algorithm_and_malformed_proof_fail(self) -> None:
        verifier = self._verifier()
        variants = (
            {**self.proof, "key_id": "missing"},
            {**self.proof, "algorithm": "hmac-sha256"},
            {**self.proof, "value": "%%%"},
        )
        for proof in variants:
            with self.subTest(proof=proof), self.assertRaises(ValueError):
                verifier.verify(self.payload, proof, purpose="core.prepared_action.consume", expected_bindings={"action_id": "pa_1"})
        value = json.loads(self.store.read_text())
        value["keys"]["core-1"]["revoked"] = True
        self.store.write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaises(ValueError):
            verifier.verify(self.payload, self.proof, purpose="core.prepared_action.consume", expected_bindings={"action_id": "pa_1"})

    def test_factory_rejects_relative_symlink_and_writable_store(self) -> None:
        link = self.root / "link.json"
        link.symlink_to(self.store)
        with patch.dict(os.environ, {"AGENTOPS_CORE_RECEIPT_TRUST_STORE": "trust.json"}, clear=False):
            with self.assertRaises(RuntimeError):
                build_core_receipt_verifier()
        with patch.dict(os.environ, {"AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(link)}, clear=False):
            with self.assertRaises(RuntimeError):
                build_core_receipt_verifier()
        self.store.chmod(0o622)
        with patch.dict(os.environ, {"AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(self.store)}, clear=False):
            with self.assertRaises(RuntimeError):
                build_core_receipt_verifier()

    def test_c0_bound_factory_rejects_foreign_or_in_memory_ledger(self) -> None:
        database = self.root / "core.sqlite3"
        foreign = self.root / "foreign.sqlite3"
        with closing(sqlite3.connect(database)) as configured, configured, closing(sqlite3.connect(foreign)) as other, other:
            configured.executescript(CORE_RECEIPT_AUDIT_SCHEMA_SQL)
            other.executescript(CORE_RECEIPT_AUDIT_SCHEMA_SQL)
            with patch.dict(
                os.environ,
                {
                    "AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(self.store),
                    "AGENTOPS_DB_PATH": str(database),
                },
                clear=False,
            ):
                verifier = _build_core_bound_receipt_verifier(configured)
                self.assertIs(type(verifier), TrustedCoreReceiptVerifier)
                self.assertFalse(hasattr(verifier, "__dict__"))
                with self.assertRaisesRegex(RuntimeError, "configured MIS Core"):
                    _build_core_bound_receipt_verifier(other)
                with closing(sqlite3.connect(":memory:")) as memory, memory:
                    memory.executescript(CORE_RECEIPT_AUDIT_SCHEMA_SQL)
                    with self.assertRaisesRegex(RuntimeError, "configured MIS Core"):
                        _build_core_bound_receipt_verifier(memory)
    def test_exact_verifier_rejects_arbitrary_unsafe_path_and_store_replacement(self) -> None:
        unsafe = self.root / "unsafe.json"
        unsafe.write_bytes(self.store.read_bytes())
        unsafe.chmod(0o622)
        with self.assertRaises(TypeError):
            TrustedCoreReceiptVerifier(unsafe)

        verifier = self._verifier()
        replacement = self.root / "replacement.json"
        replacement.write_bytes(self.store.read_bytes())
        replacement.chmod(0o600)
        self.store.unlink()
        replacement.rename(self.store)
        with self.assertRaises(ValueError):
            verifier.verify(
                self.payload,
                self.proof,
                purpose="core.prepared_action.consume",
                expected_bindings={"action_id": "pa_1"},
            )

    def test_factory_verifier_instance_cannot_be_mutated_after_construction(self) -> None:
        with patch.dict(
            os.environ,
            {"AGENTOPS_CORE_RECEIPT_TRUST_STORE": str(self.store)},
            clear=False,
        ):
            verifier = build_core_receipt_verifier()
        for attribute, value in (
            ("verify", lambda *args, **kwargs: {"verified": True}),
            ("path", self.root / "caller.json"),
            ("openssl", "/tmp/caller-openssl"),
            ("extra_verifier", object()),
        ):
            with self.subTest(attribute=attribute), self.assertRaises(
                (AttributeError, TypeError)
            ):
                setattr(verifier, attribute, value)
        self.assertTrue(
            verifier.verify(
                self.payload,
                self.proof,
                purpose="core.prepared_action.consume",
                expected_bindings={"action_id": "pa_1"},
            )["verified"]
        )

    def test_object_setattr_and_unregistered_construction_fail_closed(self) -> None:
        verifier = self._verifier()
        for attribute, value in (
            ("_path", self.root / "caller.json"),
            ("_store_identity", (1, 2, 3)),
            ("verify", lambda *args, **kwargs: {"verified": True}),
        ):
            with self.subTest(attribute=attribute), self.assertRaises(
                (AttributeError, TypeError)
            ):
                object.__setattr__(verifier, attribute, value)
        with self.assertRaisesRegex(ValueError, "production factory"):
            TrustedCoreReceiptVerifier().verify(
                self.payload,
                self.proof,
                purpose="core.prepared_action.consume",
                expected_bindings={"action_id": "pa_1"},
            )

    def test_class_level_verify_monkeypatch_fails_closed(self) -> None:
        verifier = self._verifier()
        with patch.object(
            TrustedCoreReceiptVerifier,
            "verify",
            lambda *args, **kwargs: {"verified": True},
        ):
            with self.assertRaisesRegex(ValueError, "implementation changed"):
                verifier.verify(
                    self.payload,
                    self.proof,
                    purpose="core.prepared_action.consume",
                    expected_bindings={"action_id": "pa_1"},
                )

    def test_symlink_swap_after_factory_fails_closed(self) -> None:
        verifier = self._verifier()
        original = self.root / "original.json"
        self.store.rename(original)
        self.store.symlink_to(original)
        with self.assertRaises(OSError):
            verifier.verify(
                self.payload,
                self.proof,
                purpose="core.prepared_action.consume",
                expected_bindings={"action_id": "pa_1"},
            )

    def test_concurrent_store_swap_cannot_change_the_open_descriptor(self) -> None:
        verifier = self._verifier()
        original = self.root / "original.json"
        replacement = self.root / "replacement.json"
        replacement.write_text("{}", encoding="utf-8")
        replacement.chmod(0o600)
        read_started = threading.Event()
        swap_finished = threading.Event()
        original_read = os.read

        def swap_store() -> None:
            read_started.wait(timeout=5)
            self.store.rename(original)
            replacement.rename(self.store)
            swap_finished.set()

        def coordinated_read(descriptor: int, size: int) -> bytes:
            read_started.set()
            if not swap_finished.wait(timeout=5):
                raise AssertionError("store swap did not complete")
            return original_read(descriptor, size)

        worker = threading.Thread(target=swap_store)
        worker.start()
        try:
            with patch("template_runtime.trust.os.read", side_effect=coordinated_read):
                with self.assertRaisesRegex(ValueError, "identity changed"):
                    verifier.verify(
                        self.payload,
                        self.proof,
                        purpose="core.prepared_action.consume",
                        expected_bindings={"action_id": "pa_1"},
                    )
        finally:
            worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        with self.assertRaises(ValueError):
            verifier.verify(
                self.payload,
                self.proof,
                purpose="core.prepared_action.consume",
                expected_bindings={"action_id": "pa_1"},
            )

    def test_malformed_store_fails_without_secret_material(self) -> None:
        verifier = self._verifier()
        self.store.write_text("not-json", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            verifier.verify(
                self.payload, self.proof,
                purpose="core.prepared_action.consume",
                expected_bindings={"action_id": "pa_1"},
            )


if __name__ == "__main__":
    unittest.main()
