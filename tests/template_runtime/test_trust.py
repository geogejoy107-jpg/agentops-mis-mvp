from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from template_runtime.contracts import canonical_json_sha256
from template_runtime.trust import (
    TrustedCoreReceiptVerifier,
    TrustedManifestVerifier,
    build_core_receipt_verifier,
)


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
