from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from templates.research_lab.contracts import CoreRefs, ResearchError, canonical_hash
from templates.research_lab.executors import ExecutionRequest, _verify_authorization, SlurmExecutor
from templates.research_lab.repository import ResearchRepository
from templates.research_lab.service import ResearchService
from templates.research_lab.trust import _iter_uri_candidates, reject_sensitive_text
from .support import FakeCore, TEST_PUBLIC_KEY, TEST_TRUST, TestCoreReceiptVerifier, signed
from .c0_snapshot import exported_c0


class TrustBoundaryAttackTests(unittest.TestCase):
    def test_uri_scanner_is_linear_for_long_non_uri_text(self):
        class CountingText(str):
            accesses = 0

            def __getitem__(self, key):
                type(self).accesses += 1
                return super().__getitem__(key)

        counts = []
        for size in (20_000, 40_000):
            value = CountingText("a" * size)
            CountingText.accesses = 0
            self.assertEqual(list(_iter_uri_candidates(value)), [])
            counts.append(CountingText.accesses)
            self.assertLessEqual(CountingText.accesses, size + 4)
        self.assertLessEqual(counts[1], counts[0] * 2 + 4)

    def test_uri_scanner_preserves_generic_userinfo_and_placeholders(self):
        very_long_scheme = "x" * 512
        unsafe = (
            "prefix "
            f"{very_long_scheme}://service:plain-secret@internal.invalid/path "
            "suffix"
        )
        with self.assertRaisesRegex(ResearchError, "credential-shaped"):
            reject_sensitive_text(unsafe)

        safe = (
            "custom+transport://service:${DATABASE_PASSWORD}@internal.invalid/path "
            "postgresql://service:${{ secrets.DB_PASSWORD }}@db.internal/core "
            "redis://service:{{ vault.redis_password }}@cache.internal/0"
        )
        reject_sensitive_text(safe)

    def test_caller_boolean_and_self_hash_cannot_forge_core_authorization(self):
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        payload = {"authority": "mis_core", "signature_verified": True, "audit_id": "aud_forged", "decision": "allow", "executed_once": True, "request_hash": "a" * 64, "tool_id": "research_lab.tool.local_execute", "prepared_action_id": "pa", "approval_id": "apr"}
        proof = {"algorithm": "ed25519", "key_id": "attacker", "purpose": "research.execution-authorization/v1", "payload_sha256": canonical_hash(payload), "value": "forged"}
        envelope = {"payload": payload, "proof": proof}
        with self.assertRaisesRegex(ResearchError, "signature|authority|bind"):
            _verify_authorization({**envelope, "receipt_hash": canonical_hash(envelope)}, trust=TEST_TRUST, refs=refs, request_hash="a" * 64, tool_id="research_lab.tool.local_execute", prepared_action_id="pa", approval_id="apr")

    def test_revoked_core_key_fails_closed(self):
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        receipt = signed({**{field: getattr(refs, field) for field in refs.__dataclass_fields__}, "decision": "allow", "executed_once": True, "request_hash": "a" * 64, "tool_id": "research_lab.tool.local_execute", "prepared_action_id": "pa", "approval_id": "apr"}, "research.execution-authorization/v1")
        revoked = TestCoreReceiptVerifier(revoked=True)
        with self.assertRaisesRegex(ResearchError, "signature|revocation"):
            _verify_authorization(receipt, trust=revoked, refs=refs, request_hash="a" * 64, tool_id="research_lab.tool.local_execute", prepared_action_id="pa", approval_id="apr")

    def test_generic_authority_and_plaintext_secret_fields_are_rejected(self):
        core = FakeCore(); refs = CoreRefs("ws_1", "prj_1", "tsk_tpl_v1_research_20260810", "plan_1", "run_1", "agt_c1")
        service = ResearchService(ResearchRepository(core, TEST_TRUST), now=lambda: "2026-08-12T00:00:00Z")
        credential_shape = "sk-" + "live" + "-forbidden"
        for contract in (
            {"canonical": True},
            {"nested": {"api_key": "secret"}},
            {"nested": {"value": credential_shape}},
            {"nested": {"value": "AWS_SECRET_ACCESS_KEY=do-not-store-this-value"}},
            {"nested": {"value": "postgresql://user:do-not-store@db.internal/core"}},
            {"nested": {"value": "amqps://user:do-not-store@broker.internal/vhost"}},
            {"nested": {"value": "mssql://sa:do-not-store@db.internal/core"}},
            {"nested": {"value": "https://user:do-not-store@example.invalid/private"}},
            {"nested": {"value": "redis://:do-not-store@cache.internal/0"}},
            {"nested": {"value": 'AWS_SECRET_ACCESS_KEY = "abc def ghi"'}},
        ):
            with self.subTest(contract=contract), self.assertRaises(ResearchError):
                service.create_project(refs=refs, name="unsafe", research_contract=contract, idempotency_key="unsafe")
        for placeholder in (
            "DATABASE_URL=${DATABASE_URL}",
            "API_KEY=${API_KEY}",
            "password=<redacted>",
            "client_secret=REDACTED",
            "postgresql://service:${DATABASE_PASSWORD}@db.internal/core",
            "DATABASE_URL=$DATABASE_URL",
            "password=${{ secrets.DB_PASSWORD }}",
            "client_secret={{ vault.client_secret }}",
        ):
            with self.subTest(placeholder=placeholder):
                service.create_project(
                    refs=refs,
                    name="safe placeholder",
                    research_contract={"configuration_template": placeholder},
                    idempotency_key="safe-" + canonical_hash(placeholder)[:12],
                )
        with tempfile.TemporaryDirectory() as raw, self.assertRaisesRegex(ResearchError, "credential"):
            ExecutionRequest("att", ("/usr/bin/true",), Path(raw), {"VISIBLE": credential_shape}, 1)

    def test_slurm_substring_cannot_forge_completed(self):
        class Authority:
            def authorize_execute_once(self, **kwargs):
                refs = kwargs["refs"]
                return signed({**{field: getattr(refs, field) for field in refs.__dataclass_fields__}, "decision": "allow", "executed_once": True, "execution_lease_id": "lease_attack_test", "request_hash": kwargs["request_hash"], "tool_id": kwargs["tool_id"], "prepared_action_id": kwargs["prepared_action_id"], "approval_id": kwargs["approval_id"]}, "research.execution-authorization/v1")
            def finalize_execution_authorization(self, **kwargs):
                self.finalized = dict(kwargs)
        class Runner:
            def run(self, *args, **kwargs): return {"return_code": 0, "stdout": "42|NOT_COMPLETED|0:0|00:01"}
        authority = Authority()
        with self.assertRaisesRegex(ResearchError, "schema"):
            SlurmExecutor(Runner(), authority=authority, trust=TEST_TRUST, refs=CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")).reconcile("42", prepared_action_id="pa", approval_id="apr")
        self.assertEqual(authority.finalized["outcome"], "failed")

    def test_record_receipts_are_verified_per_record_not_per_batch(self):
        class SwappedCore(FakeCore):
            def transact_domain_records_and_events(self, **kwargs):
                transaction = super().transact_domain_records_and_events(**kwargs)
                transaction["records"] = list(reversed(transaction["records"]))
                return transaction
        refs = CoreRefs("ws_1", "prj_1", "tsk_tpl_v1_research_20260810", "plan_1", "run_1", "agt_c1")
        operations = (
            {"kind":"experiment", "record_id":"exp_1", "value":{"created_at":"2026-08-12T00:00:00Z"}},
            {"kind":"trial", "record_id":"trl_1", "value":{"created_at":"2026-08-12T00:00:00Z"}},
        )
        with self.assertRaisesRegex(ResearchError, "bind kind|bind record_id"):
            ResearchRepository(SwappedCore(), TEST_TRUST).put_many(refs=refs, operations=operations)

    def test_real_c0_public_key_verifier_accepts_envelope_and_rejects_revocation(self):
        root = Path(__file__).resolve().parents[3]
        receipt = signed({"decision": "allow", "executed_once": True, "request_hash": "a" * 64, "tool_id": "research_lab.tool.local_execute"}, "research.execution-authorization/v1")
        with exported_c0(root) as c0, tempfile.TemporaryDirectory() as raw:
            trust_store = Path(raw) / "trust.json"
            trust_store.write_text(json.dumps({"keys": {"mis-core-test-v1": {"algorithm": "ed25519", "revoked": False, "purposes": ["research.execution-authorization.v1"], "public_key_pem": TEST_PUBLIC_KEY.read_text()}}}), encoding="utf-8")
            trust_store.chmod(0o600)
            script = """
import json, os, sys
from pathlib import Path
from templates.research_lab.trust import build_production_core_receipt_verifier
receipt = json.loads(sys.stdin.read())
store = Path(sys.argv[1])
os.environ['AGENTOPS_CORE_RECEIPT_TRUST_STORE'] = str(store)
verifier = build_production_core_receipt_verifier()
verified = verifier.verify(receipt['payload'], receipt['proof'], purpose='research.execution-authorization.v1', expected_bindings={'request_hash': 'a' * 64, 'tool_id': 'research_lab.tool.local_execute'})
assert verified['verified'] is True and verified['revocation_checked'] is True
data = json.loads(store.read_text()); data['keys']['mis-core-test-v1']['revoked'] = True; store.write_text(json.dumps(data)); store.chmod(0o600)
try:
    verifier.verify(receipt['payload'], receipt['proof'], purpose='research.execution-authorization.v1', expected_bindings={'request_hash': 'a' * 64})
except ValueError:
    pass
else:
    raise AssertionError('revoked key accepted')
"""
            environment = {**os.environ, "PYTHONPATH": os.pathsep.join((str(c0), str(root)))}
            completed = subprocess.run([sys.executable, "-P", "-W", "error", "-c", script, str(trust_store)], cwd="/tmp", env=environment, input=json.dumps(receipt), capture_output=True, text=True, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_production_composition_rejects_non_c0_verifier(self):
        root = Path(__file__).resolve().parents[3]
        script = """
from unittest.mock import patch
from templates.research_lab.contracts import ResearchError
from templates.research_lab.trust import build_production_core_receipt_verifier
class Fake:
    def verify(self, *args, **kwargs): return {'verified': True}
with patch('template_runtime.trust.build_core_receipt_verifier', return_value=Fake()):
    try:
        build_production_core_receipt_verifier()
    except ResearchError as exc:
        assert exc.code == 'research.core_verifier_untrusted'
    else:
        raise AssertionError('fake production verifier accepted')
"""
        with exported_c0(root) as c0:
            environment = {**os.environ, "PYTHONPATH": os.pathsep.join((str(c0), str(root)))}
            completed = subprocess.run([sys.executable, "-P", "-W", "error", "-c", script], cwd="/tmp", env=environment, capture_output=True, text=True, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()
