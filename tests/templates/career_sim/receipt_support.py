"""Real Ed25519 test authority; private material never enters production code."""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from templates.career_sim.models import content_hash


class TestReceiptAuthority:
    def __init__(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="career-receipt-key-")
        self.root = Path(self._temporary.name)
        self.openssl = shutil.which("openssl")
        if self.openssl is None:
            raise RuntimeError("openssl is required")
        self.private, self.public = self.root / "private.pem", self.root / "public.pem"
        subprocess.run((self.openssl, "genpkey", "-algorithm", "ed25519", "-out", str(self.private)), check=True, capture_output=True)
        subprocess.run((self.openssl, "pkey", "-in", str(self.private), "-pubout", "-out", str(self.public)), check=True, capture_output=True)
        self.revoked = False

    def close(self) -> None:
        self._temporary.cleanup()

    def sign(self, payload, purpose):
        with tempfile.TemporaryDirectory(prefix="sign-", dir=self.root) as directory:
            root = Path(directory)
            message, signature = root / "message.json", root / "signature.bin"
            message.write_text(json.dumps({"purpose": purpose, "payload": dict(payload)}, sort_keys=True, separators=(",", ":")), encoding="utf-8")
            subprocess.run((self.openssl, "pkeyutl", "-sign", "-inkey", str(self.private), "-rawin", "-in", str(message), "-out", str(signature)), check=True, capture_output=True)
            value = base64.b64encode(signature.read_bytes()).decode("ascii")
        return {"payload": dict(payload), "proof": {"algorithm": "ed25519", "key_id": "career-test", "purpose": purpose, "payload_sha256": content_hash(payload), "value": value}}

    def envelope(self, payload, purpose):
        signed = self.sign(payload, purpose)
        return {
            **signed,
            "receipt_hash": content_hash({
                "payload": signed["payload"], "proof": signed["proof"],
            }),
        }

    def verify(self, payload, proof, *, purpose, expected_bindings):
        if self.revoked or proof.get("purpose") != purpose or proof.get("payload_sha256") != content_hash(payload) or any(payload.get(k) != v for k, v in expected_bindings.items()):
            raise ValueError("untrusted receipt")
        with tempfile.TemporaryDirectory(prefix="verify-", dir=self.root) as directory:
            root = Path(directory)
            message, signature = root / "message.json", root / "signature.bin"
            message.write_text(json.dumps({"purpose": purpose, "payload": dict(payload)}, sort_keys=True, separators=(",", ":")), encoding="utf-8")
            signature.write_bytes(base64.b64decode(proof.get("value", ""), validate=True))
            result = subprocess.run((self.openssl, "pkeyutl", "-verify", "-pubin", "-inkey", str(self.public), "-rawin", "-in", str(message), "-sigfile", str(signature)), capture_output=True)
        if result.returncode:
            raise ValueError("bad signature")
        evidence = {"verified": True, "purpose": purpose, "revocation_checked": True, "payload_sha256": content_hash(payload)}
        return {**evidence, "verification_receipt_hash": content_hash(evidence)}
