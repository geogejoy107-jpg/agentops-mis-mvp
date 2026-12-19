from __future__ import annotations

import base64
from dataclasses import asdict
import hashlib
import json
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from template_runtime.contracts import canonical_json_sha256
from template_runtime.core_receipt_issuer import CoreReceiptIssuer
from template_runtime.openjiuwen_runtime import (
    OPENJIUWEN_PINNED_VERSION,
    OpenJiuwenRuntimeService,
)
from template_runtime.platform import TemplatePlatformError
from template_runtime.protocols import RuntimeRequest, RuntimeState
from template_runtime.research_core import (
    GovernedResearchOperationsCore,
    ResearchCoreAdapter,
)
from templates.research_lab.contracts import ResearchError, canonical_hash
from templates.research_lab.contracts import CoreRefs
from templates.research_lab.runtime_team import (
    CoreResearchRuntimeGovernance,
    DEFAULT_TEAM,
    RESEARCH_OUTPUT_SCHEMAS,
    ResearchRuntimeCoordinator,
)


class _Provider:
    def capabilities(self):
        return {
            "schema_version": "openjiuwen-gateway-capabilities/v1",
            "status": "ready",
            "runtime_contract_version": "openjiuwen-runtime/v1",
            "openjiuwen_version": OPENJIUWEN_PINNED_VERSION,
            "capabilities": {
                name: True for name in (
                    "start_intent_token", "start_reconcile",
                    "interrupt_intent_token", "interrupt_reconcile",
                    "resume_intent_token", "resume_reconcile",
                    "cancel_intent_token", "cancel_reconcile",
                )
            },
            "read_only_probe": True,
        }

    def start(self, request):
        return {
            "state": "completed",
            "output_ref": "artifact:runtime_output_1",
            "event_ids": ["runtime_event_1"],
            "input_tokens": 4,
            "output_tokens": 2,
            "cost_usd": 0.01,
            "latency_ms": 8,
            "start_intent_token": request["start_intent_token"],
        }

    def interrupt(self, runtime_request_id, reason, interrupt_intent_token):
        raise AssertionError("not used")

    def resume(self, runtime_request_id, checkpoint_ref, resume_intent_token):
        raise AssertionError("not used")

    def cancel(self, runtime_request_id, cancel_intent_token):
        raise AssertionError("not used")

    def reconcile(
        self, runtime_request_id, resume_intent_token=None,
        cancel_intent_token=None, start_intent_token=None,
        interrupt_intent_token=None,
    ):
        raise AssertionError("not used")


class ResearchRuntimeAttestationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.openssl = shutil.which("openssl")
        if not self.openssl:
            self.skipTest("openssl is unavailable")
        private_key = self.root / "private.pem"
        public_key = self.root / "public.pem"
        subprocess.run(
            [self.openssl, "genpkey", "-algorithm", "ed25519", "-out", str(private_key)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                self.openssl, "pkey", "-in", str(private_key), "-pubout",
                "-out", str(public_key),
            ],
            check=True,
            capture_output=True,
        )
        private_key.chmod(0o600)
        trust_store = self.root / "trust.json"
        trust_store.write_text(
            json.dumps({
                "keys": {
                    "core-runtime-test": {
                        "algorithm": "ed25519",
                        "revoked": False,
                        "purposes": [
                            "research.runtime-receipt.v1",
                            "research.runtime-output-attestation.v1",
                            "research.runtime-resume-authorization.v1",
                            "research.runtime-dispatch-authorization.v1",
                            "research.runtime-resume-receipt.v1",
                            "research.permission-decision.v1",
                            "research.domain-record-commit.v1",
                            "research.outbox-event-commit.v1",
                            "research.runtime-output-commit.v1",
                            "research.operation-execute.v1",
                        ],
                        "public_key_pem": public_key.read_text(encoding="utf-8"),
                    }
                }
            }),
            encoding="utf-8",
        )
        trust_store.chmod(0o600)
        self.issuer = CoreReceiptIssuer(
            private_key,
            key_id="core-runtime-test",
            trust_store_path=trust_store,
            openssl=self.openssl,
        )

        class _Verifier:
            trust_store_hash = "7" * 64

            def verify(inner_self, payload, proof, *, purpose, expected_bindings):
                if proof.get("purpose") != purpose:
                    raise ValueError("wrong purpose")
                if any(payload.get(key) != value for key, value in expected_bindings.items()):
                    raise ValueError("wrong binding")
                message = self.root / "verify.json"
                signature = self.root / "verify.sig"
                message.write_text(
                    json.dumps(
                        {"purpose": purpose, "payload": dict(payload)},
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    encoding="utf-8",
                )
                signature.write_bytes(base64.b64decode(proof["value"], validate=True))
                completed = subprocess.run(
                    [
                        self.openssl, "pkeyutl", "-verify", "-pubin", "-inkey",
                        str(public_key), "-rawin", "-in", str(message), "-sigfile",
                        str(signature),
                    ],
                    capture_output=True,
                )
                if completed.returncode != 0:
                    raise ValueError("signature invalid")
                return {"verified": True}

        self.verifier = _Verifier()
        self.issuer.receipt_verifier = self.verifier
        self.conn = sqlite3.connect(self.root / "runtime-output.sqlite3", timeout=5)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.core = ResearchCoreAdapter(
            self.conn, issuer=self.issuer, receipt_verifier=self.verifier,
        )
        self.core.initialize()

    def tearDown(self) -> None:
        self.conn.close()
        self.temp.cleanup()

    @staticmethod
    def request() -> RuntimeRequest:
        return RuntimeRequest(
            runtime_request_id="runtime_request_1",
            workspace_id="ws_1",
            project_id="prj_1",
            template_id="research_lab",
            profile_id="research_profile_1",
            run_id="run_1",
            agent_id="agent_1",
            team_id="research_team_1",
            provider="openjiuwen",
            model="test-model",
            policy_hash="a" * 64,
            idempotency_key="runtime-idempotency-1",
            checkpoint_ref=None,
            input_ref="artifact:runtime_input_1",
            expected_output_schema=RESEARCH_OUTPUT_SCHEMAS["research-plan/v1"],
            expected_output_schema_version="research-plan/v1",
        )

    def seed_runtime(self, *, structured_override=None):
        runtime = OpenJiuwenRuntimeService(
            self.conn,
            provider=_Provider(),
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 11),
        )
        runtime.initialize()
        self.core.register_project(
            workspace_id="ws_1",
            project_id="prj_1",
            created_at="2026-08-14T00:00:00Z",
        )
        self.conn.commit()
        request = self.request()
        receipt = runtime.start(request)
        self.runtime_receipt = receipt
        document = asdict(receipt)
        for field in ("state", "error_code"):
            value = document[field]
            document[field] = value.value if hasattr(value, "value") else value
        self.seed_output_artifact(document, structured_override=structured_override)
        return request, document

    def seed_output_artifact(self, receipt, *, structured_override=None):
        artifact_created_at = "2020-01-01T00:00:00Z"
        self.conn.executescript(
            """
            CREATE TABLE tasks(task_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL);
            CREATE TABLE agents(agent_id TEXT PRIMARY KEY);
            CREATE TABLE users(user_id TEXT PRIMARY KEY);
            CREATE TABLE agent_plans(
              plan_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,run_id TEXT,
              agent_id TEXT,status TEXT
            );
            CREATE TABLE runs(
              run_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,agent_id TEXT,
              agent_plan_id TEXT,status TEXT
            );
            CREATE TABLE artifacts(
              artifact_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,
              artifact_type TEXT,content_hash TEXT,created_at TEXT
            );
            INSERT INTO tasks VALUES('task_1','ws_1');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO agent_plans
              VALUES('plan_1','ws_1','task_1','run_1','agent_1','approved');
            INSERT INTO runs
              VALUES('run_1','ws_1','task_1','agent_1','plan_1','completed');
            """
        )
        structured = structured_override or {
            "schema_version": "research-plan/v1",
            "role": "research_lead",
            "research_question": "Does the governed output remain exact?",
            "hypothesis": "The signed Core chain rejects every drift.",
            "objectives": ["verify exact bytes"],
            "success_criteria": ["atomic domain and outbox commit"],
        }
        content = json.dumps(
            structured, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        content_hash = hashlib.sha256(content).hexdigest()
        self.conn.execute(
            """INSERT INTO artifacts(
                   artifact_id,task_id,run_id,artifact_type,content_hash,created_at
               ) VALUES('runtime_output_1','task_1','run_1','research_artifact',?,?)""",
            (content_hash, artifact_created_at),
        )
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        self.core.register_core_authority_record(
            authority="artifact",
            record_id="runtime_output_1",
            workspace_id="ws_1",
            project_id="prj_1",
            payload={
                "workspace_id": "ws_1",
                "project_id": "prj_1",
                "task_id": "task_1",
                "run_id": "run_1",
                "artifact_id": "runtime_output_1",
                "sha256": content_hash,
                "sha256_verified": True,
                "media_type": "application/json",
            },
            created_at=artifact_created_at,
        )
        self.conn.execute("BEGIN IMMEDIATE")
        self.core.register_verified_artifact_content(
            refs=refs,
            artifact_id="runtime_output_1",
            media_type="application/json",
            content=content,
            ingested_at=artifact_created_at,
        )
        self.conn.commit()
        self.seeded_structured = structured

    def attest(self, request, receipt, *, role="research_lead", schema=None):
        expected_schema = schema or request.expected_output_schema
        return self.core.verify_runtime_receipt_readback(
            request=request,
            receipt=receipt,
            role=role,
            expected_output_schema_version=request.expected_output_schema_version,
            expected_output_schema=expected_schema,
            request_hash=canonical_hash(asdict(request)),
        )

    def seed_governed_output(self, *, structured_override=None):
        request, receipt = self.seed_runtime(structured_override=structured_override)
        self.attest(request, receipt)
        return request, receipt, self.seeded_structured

    @staticmethod
    def output_key(request, receipt):
        return "research_lab:runtime-output:" + canonical_hash({
            "runtime_request_id": request.runtime_request_id,
            "runtime_receipt_hash": receipt["receipt_hash"],
        })

    def test_runtime_output_reads_real_bytes_and_commits_exactly_once(self):
        request, receipt, structured = self.seed_governed_output()
        output = self.core.read_runtime_output(
            output_ref="artifact:runtime_output_1",
            workspace_id="ws_1",
            project_id="prj_1",
            run_id="run_1",
        )
        self.assertEqual(output["structured_output"], structured)
        self.assertTrue(output["sha256_verified"])
        key = self.output_key(request, receipt)
        first = self.core.commit_runtime_domain_output_and_event(
            request=request,
            role="research_lead",
            output=output,
            runtime_receipt_hash=receipt["receipt_hash"],
            idempotency_key=key,
        )
        before = self.conn.execute(
            "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
        ).fetchone()[0]
        replay = self.core.commit_runtime_domain_output_and_event(
            request=request,
            role="research_lead",
            output=output,
            runtime_receipt_hash=receipt["receipt_hash"],
            idempotency_key=key,
        )
        self.assertEqual(first, replay)
        self.assertEqual(
            before,
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
            ).fetchone()[0],
        )
        self.assertEqual(len(key), 92)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_domain_records_v1 WHERE kind='runtime_output'"
            ).fetchone()[0],
            1,
        )
        event_id = self.conn.execute(
            "SELECT event_id FROM template_core_research_runtime_output_commits_v1"
        ).fetchone()[0]
        self.assertEqual(len(event_id), 92)
        row = self.conn.execute(
            "SELECT receipt_json,outbox_receipt_json FROM template_core_research_runtime_output_commits_v1"
        ).fetchone()
        self.assertNotIn("research_question", row["receipt_json"])
        self.assertNotIn("research_question", row["outbox_receipt_json"])

    def test_governed_dispatch_consumes_authority_once_and_only_reconciles_after_drift(self):
        class RunningProvider(_Provider):
            def __init__(inner_self):
                inner_self.start_calls = 0
                inner_self.reconcile_calls = 0
                inner_self.complete = False

            def start(inner_self, request):
                inner_self.start_calls += 1
                return {
                    "state": "running",
                    "start_intent_token": request["start_intent_token"],
                }

            def reconcile(inner_self, runtime_request_id, **tokens):
                inner_self.reconcile_calls += 1
                result = {
                    "state": "running",
                    "start_intent_token": tokens["start_intent_token"],
                    "start_intent_status": "accepted",
                }
                if inner_self.complete:
                    result.update({
                        "state": "completed",
                        "output_ref": "artifact:runtime_output_dispatch_1",
                    })
                return result

        self.core.register_project(
            workspace_id="ws_1", project_id="prj_1",
            created_at="2026-08-12T00:00:00Z",
        )
        self.conn.executescript(
            """
            CREATE TABLE tasks(task_id TEXT PRIMARY KEY,workspace_id TEXT,status TEXT);
            CREATE TABLE agents(agent_id TEXT PRIMARY KEY);
            CREATE TABLE users(user_id TEXT PRIMARY KEY);
            CREATE TABLE agent_plans(
              plan_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,run_id TEXT,
              agent_id TEXT,status TEXT
            );
            CREATE TABLE runs(
              run_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,agent_id TEXT,
              agent_plan_id TEXT,status TEXT
            );
            CREATE TABLE artifacts(
              artifact_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,
              artifact_type TEXT,content_hash TEXT,created_at TEXT
            );
            CREATE TABLE approvals(
              approval_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,
              requested_by_agent_id TEXT,decision TEXT,subject_type TEXT,
              subject_id TEXT,subject_hash TEXT,expires_at TEXT
            );
            CREATE TABLE prepared_actions(
              action_id TEXT PRIMARY KEY,approval_id TEXT,workspace_id TEXT,
              task_id TEXT,run_id TEXT,requested_by_agent_id TEXT,
              action_type TEXT,target_resource TEXT,action_hash TEXT,status TEXT,
              consumed_at TEXT,provider_side_effect_id TEXT,expires_at TEXT
            );
            INSERT INTO tasks VALUES('task_1','ws_1','running');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO agent_plans VALUES(
              'plan_1','ws_1','task_1','run_1','agent_1','approved'
            );
            INSERT INTO runs VALUES(
              'run_1','ws_1','task_1','agent_1','plan_1','running'
            );
            """
        )
        refs = CoreRefs(
            "ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1",
        )
        input_bytes = b'{"research_question":"governed dispatch"}'
        input_sha = hashlib.sha256(input_bytes).hexdigest()
        self.conn.execute(
            "INSERT INTO artifacts VALUES(?,?,?,?,?,?)",
            (
                "runtime_input_1", "task_1", "run_1", "research_artifact",
                input_sha, "2026-08-12T00:00:00Z",
            ),
        )
        self.core.register_core_authority_record(
            authority="artifact", record_id="runtime_input_1",
            workspace_id="ws_1", project_id="prj_1",
            payload={
                "workspace_id": "ws_1", "project_id": "prj_1",
                "task_id": "task_1", "run_id": "run_1",
                "artifact_id": "runtime_input_1", "sha256": input_sha,
                "sha256_verified": True, "media_type": "application/json",
            },
            created_at="2026-08-12T00:00:00Z",
        )
        self.core.register_core_authority_record(
            authority="permission", record_id="permission_remote_1",
            workspace_id="ws_1", project_id="prj_1",
            payload={
                "workspace_id": "ws_1", "project_id": "prj_1",
                "permission_id": "permission_remote_1",
                "template_id": "research_lab", "actor_id": "agent_1",
                "action": "research_lab.permission.compute.remote",
                "scope": "run", "scope_id": "run_1", "decision": "allow",
            },
            created_at="2026-08-12T00:00:00Z",
        )
        self.conn.execute("BEGIN IMMEDIATE")
        self.core.register_verified_artifact_content(
            refs=refs, artifact_id="runtime_input_1",
            media_type="application/json", content=input_bytes,
            ingested_at="2026-08-12T00:00:00Z",
        )
        event = {
            "event_id": "event_dispatch_1", "workspace_id": "ws_1",
            "project_id": "prj_1", "task_id": "task_1", "run_id": "run_1",
            "template_id": "research_lab",
            "event_type": "research_lab.project.created",
            "evidence_refs": ["artifact:runtime_input_1"],
            "occurred_at": "2026-08-12T00:00:00Z",
        }
        self.conn.execute(
            """INSERT INTO template_domain_outbox_v1(
                   event_id,workspace_id,project_id,namespace,event_hash,
                   event_json,status,created_at
               ) VALUES(?,?,?,?,?,?,'pending',?)""",
            (
                event["event_id"], "ws_1", "prj_1", "research_lab",
                canonical_hash(event),
                json.dumps(event, sort_keys=True, separators=(",", ":")),
                event["occurred_at"],
            ),
        )
        self.conn.commit()

        step = DEFAULT_TEAM[0]
        schema = RESEARCH_OUTPUT_SCHEMAS[step.output_schema]
        runtime_request_id = "runtime_dispatch_1"
        runtime_key = "research-runtime:" + canonical_hash({
            "runtime_request_id": runtime_request_id,
            "workspace_id": "ws_1", "run_id": "run_1",
            "input_event_id": event["event_id"],
        })[:48]
        policy_hash = canonical_hash({
            "contract_version": "research-runtime-dispatch-policy/v1",
            "profile_id": "research_lab_full",
            "team_id": "research_lab.production", "role": step.role,
            "input_event": step.input_event, "tool_policy": step.tool_policy,
            "approval_policy": step.approval_policy,
            "provider": "openjiuwen", "model": "research-default",
            "output_schema_version": step.output_schema,
            "output_schema_hash": canonical_hash(schema),
        })
        request = RuntimeRequest(
            runtime_request_id=runtime_request_id, workspace_id="ws_1",
            project_id="prj_1", template_id="research_lab",
            profile_id="research_lab_full", run_id="run_1", agent_id="agent_1",
            team_id="research_lab.production", provider="openjiuwen",
            model="research-default", policy_hash=policy_hash,
            idempotency_key=runtime_key, checkpoint_ref=None,
            input_ref="artifact:runtime_input_1", expected_output_schema=schema,
            expected_output_schema_version=step.output_schema,
        )
        request_hash = canonical_hash(asdict(request))
        action_hash = canonical_hash({
            "operation": "template_runtime.dispatch",
            "runtime_request_id": runtime_request_id,
            "request_hash": request_hash,
            "input_event_id": event["event_id"],
            "input_event_hash": canonical_hash(event),
            "input_ref": "artifact:runtime_input_1",
            "input_artifact_sha256": input_sha,
        })
        self.conn.execute(
            "INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?)",
            (
                "approval_dispatch_1", "task_1", "run_1", "agent_1",
                "approved", "template_runtime", runtime_request_id,
                action_hash, None,
            ),
        )
        self.conn.execute(
            "INSERT INTO prepared_actions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "pa_dispatch_1", "approval_dispatch_1", "ws_1", "task_1",
                "run_1", "agent_1", "template_runtime.dispatch",
                runtime_request_id, action_hash, "approved", None, None, None,
            ),
        )
        self.conn.commit()

        provider = RunningProvider()
        runtime = OpenJiuwenRuntimeService(
            self.conn, provider=provider,
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 11),
            start_authority_validator=self.core.validate_runtime_dispatch_authority_locked,
        )
        runtime.initialize()
        coordinator = ResearchRuntimeCoordinator(
            runtime, CoreResearchRuntimeGovernance(self.core, self.verifier),
        )
        arguments = {
            "runtime_request_id": runtime_request_id,
            "input_event_id": event["event_id"],
            "input_ref": "artifact:runtime_input_1",
            "operation_request_hash": "d" * 64,
            "operation_idempotency_key": "dispatch:first",
            "refs": refs,
        }
        first = coordinator.dispatch_governed(**arguments)
        self.assertEqual(first["state"], "running")
        self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 0))
        self.assertRegex(first["authorization_receipt_hash"], r"^[0-9a-f]{64}$")
        action = self.conn.execute(
            "SELECT * FROM prepared_actions WHERE action_id='pa_dispatch_1'"
        ).fetchone()
        self.assertEqual(
            (action["status"], action["provider_side_effect_id"]),
            ("consumed", "runtime:runtime_dispatch_1"),
        )

        output = {
            "schema_version": "research-plan/v1",
            "role": "research_lead",
            "research_question": "Can an authorized dispatch finish after drift?",
            "hypothesis": "The signed dispatch snapshot preserves exact scope.",
            "objectives": ["verify late completion"],
            "success_criteria": ["commit exact output and outbox once"],
        }
        output_bytes = json.dumps(
            output, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        output_sha = hashlib.sha256(output_bytes).hexdigest()
        self.conn.execute(
            "INSERT INTO artifacts VALUES(?,?,?,?,?,?)",
            (
                "runtime_output_dispatch_1", "task_1", "run_1",
                "research_artifact", output_sha, "2026-08-12T00:00:00Z",
            ),
        )
        self.core.register_core_authority_record(
            authority="artifact", record_id="runtime_output_dispatch_1",
            workspace_id="ws_1", project_id="prj_1",
            payload={
                "workspace_id": "ws_1", "project_id": "prj_1",
                "task_id": "task_1", "run_id": "run_1",
                "artifact_id": "runtime_output_dispatch_1",
                "sha256": output_sha, "sha256_verified": True,
                "media_type": "application/json",
            },
            created_at="2026-08-12T00:00:00Z",
        )
        self.conn.execute("BEGIN IMMEDIATE")
        self.core.register_verified_artifact_content(
            refs=refs, artifact_id="runtime_output_dispatch_1",
            media_type="application/json", content=output_bytes,
            ingested_at="2026-08-12T00:00:00Z",
        )
        self.conn.commit()

        self.conn.execute(
            """UPDATE template_core_research_authority_v1 SET status='revoked'
               WHERE authority_kind='permission'"""
        )
        self.conn.execute(
            """UPDATE template_core_projects_v1 SET status='archived'
               WHERE workspace_id='ws_1' AND project_id='prj_1'"""
        )
        self.conn.execute("UPDATE runs SET status='completed' WHERE run_id='run_1'")
        self.conn.commit()
        recovered = coordinator.dispatch_governed(**arguments)
        self.assertEqual(recovered["state"], "running")
        self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 1))

        provider_counts = (provider.start_calls, provider.reconcile_calls)
        for changed_refs in (
            CoreRefs("ws_other", "prj_1", "task_1", "plan_1", "run_1", "agent_1"),
            CoreRefs("ws_1", "prj_other", "task_1", "plan_1", "run_1", "agent_1"),
            CoreRefs("ws_1", "prj_1", "task_other", "plan_1", "run_1", "agent_1"),
            CoreRefs("ws_1", "prj_1", "task_1", "plan_other", "run_1", "agent_1"),
            CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_other", "agent_1"),
            CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_other"),
        ):
            with self.subTest(changed_refs=changed_refs), self.assertRaises(
                (ResearchError, ValueError)
            ):
                coordinator.dispatch_governed(**{**arguments, "refs": changed_refs})
        for changed_input in (
            {"input_event_id": "event_other"},
            {"input_ref": "artifact:runtime_input_other"},
        ):
            with self.subTest(changed_input=changed_input), self.assertRaises(
                ResearchError
            ):
                coordinator.dispatch_governed(**{**arguments, **changed_input})
        uncommitted_key = "runtime-dispatch-reconcile:" + "f" * 48
        with self.assertRaisesRegex(ResearchError, "committed continuation"):
            coordinator.dispatch_governed(**{
                **arguments,
                "operation_request_hash": "e" * 64,
                "operation_idempotency_key": uncommitted_key,
            })
        self.assertEqual(
            (provider.start_calls, provider.reconcile_calls), provider_counts,
        )

        continuation_key = "runtime-dispatch-reconcile:" + "a" * 48
        committed_at = "2026-08-12T00:00:01Z"
        previous_request = {
            "operation": "runtime/dispatch",
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
            "body": {
                "idempotency_key": "dispatch:committed",
                "requested_at": "2026-08-12T00:00:00Z",
                "runtime_request_id": runtime_request_id,
                "input_event_id": event["event_id"],
                "input_ref": "artifact:runtime_input_1",
            },
        }
        previous_hash = canonical_hash(previous_request)
        committed_result = {
            "runtime_request_id": runtime_request_id,
            "reconcile_required": True,
            "next_reconcile_idempotency_key": continuation_key,
            "operation": "runtime/dispatch",
            "request_hash": previous_hash,
            "run_id": refs.run_id,
            "committed": True,
            "committed_at": committed_at,
        }
        self.conn.execute(
            """INSERT INTO template_research_operations_v1(
                   request_hash,workspace_id,project_id,run_id,operation,
                   idempotency_key,request_json,status,result_json,
                   prepared_at,committed_at
               ) VALUES(?,?,?,?,?,?,?,'committed',?,?,?)""",
            (
                previous_hash, "ws_1", "prj_1", "run_1", "runtime/dispatch",
                "dispatch:committed", json.dumps(
                    previous_request, sort_keys=True, separators=(",", ":"),
                ),
                json.dumps(committed_result, sort_keys=True, separators=(",", ":")),
                "2026-08-12T00:00:00Z", committed_at,
            ),
        )
        self.conn.commit()
        with self.assertRaisesRegex(ResearchError, "signed state"):
            coordinator.dispatch_governed(**{
                **arguments,
                "operation_request_hash": "e" * 64,
                "operation_idempotency_key": continuation_key,
            })
        self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 1))

        self.conn.execute(
            "DELETE FROM template_research_operations_v1 WHERE request_hash=?",
            (previous_hash,),
        )
        self.conn.commit()
        class ContinuationOperation:
            timeout_seconds = 30
            transaction_mode = "sqlite"

            def execute_once(inner_self, **_values):
                return {
                    "runtime_request_id": runtime_request_id,
                    "reconcile_required": True,
                    "next_reconcile_idempotency_key": continuation_key,
                    "committed_at": committed_at,
                }

            def reconcile(inner_self, **values):
                return inner_self.execute_once(**values)

        operations = GovernedResearchOperationsCore(
            self.conn, issuer=self.issuer, receipt_verifier=self.verifier,
            write_handlers={"runtime/dispatch": ContinuationOperation()},
            read_handlers={},
        )
        operations.execute_research_once(
            operation="runtime/dispatch", request=previous_request, refs=refs,
            request_hash=previous_hash,
        )

        self.conn.execute(
            "UPDATE template_runtime_requests_v1 SET model='tampered-model' "
            "WHERE runtime_request_id=?", (runtime_request_id,),
        )
        self.conn.commit()
        with self.assertRaises(ResearchError):
            coordinator.dispatch_governed(**{
                **arguments,
                "operation_request_hash": "e" * 64,
                "operation_idempotency_key": continuation_key,
            })
        self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 1))
        self.conn.execute(
            "UPDATE template_runtime_requests_v1 SET model='research-default' "
            "WHERE runtime_request_id=?", (runtime_request_id,),
        )
        self.conn.commit()

        provider.complete = True
        continued = coordinator.dispatch_governed(**{
            **arguments,
            "operation_request_hash": "e" * 64,
            "operation_idempotency_key": continuation_key,
        })
        self.assertEqual(continued["state"], "completed")
        self.assertTrue(continued["domain_receipt"]["committed"])
        self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 2))
        replayed = coordinator.dispatch_governed(**{
            **arguments,
            "operation_request_hash": "e" * 64,
            "operation_idempotency_key": continuation_key,
        })
        self.assertEqual(replayed["domain_receipt"], continued["domain_receipt"])
        self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 2))
        self.assertEqual(
            self.conn.execute(
                """SELECT COUNT(*) FROM template_domain_records_v1
                   WHERE kind='runtime_output'
                     AND record_id='runtime_output_dispatch_1'"""
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                """SELECT COUNT(*) FROM template_domain_outbox_v1
                   WHERE event_id LIKE 'evt_research_runtime_output_%'"""
            ).fetchone()[0],
            1,
        )
        loaded = self.core._load_runtime_output_locked(
            runtime_request_id=runtime_request_id,
            output_ref="artifact:runtime_output_dispatch_1",
            expected_workspace_id="ws_1", expected_project_id="prj_1",
            expected_run_id="run_1",
            expected_artifact_id="runtime_output_dispatch_1",
            expected_role="research_lead",
            expected_runtime_receipt_hash=continued["receipt_hash"],
        )
        forged_value = self.core._runtime_output_domain_value(
            loaded=loaded, idempotency_key="runtime-output:forged",
            committed_at=loaded["runtime_receipt_created_at"],
        )
        forged_event = self.core._runtime_output_event(
            loaded=loaded, event_id="evt_research_runtime_output_forged",
            committed_at=loaded["runtime_receipt_created_at"],
        )
        snapshot = self.conn.execute(
            """SELECT authorization_receipt_hash
               FROM template_core_research_runtime_dispatch_authorizations_v1
               WHERE runtime_request_id=?""", (runtime_request_id,),
        ).fetchone()
        self.assertFalse(self.core._verify_runtime_dispatch_domain_authority(
            workspace_id="ws_1", project_id="prj_1",
            operations=({
                "kind": "runtime_output",
                "record_id": "runtime_output_dispatch_1",
                "expected_version": 0,
                "value": forged_value,
            },),
            events=(forged_event,),
            authority={
                "runtime_request_id": runtime_request_id,
                "runtime_receipt_hash": continued["receipt_hash"],
                "authorization_receipt_hash": snapshot[
                    "authorization_receipt_hash"
                ],
            },
        ))

        self.conn.execute(
            """DROP TRIGGER
               trg_template_core_research_runtime_dispatch_authorizations_no_update"""
        )
        self.conn.execute(
            """UPDATE template_core_research_runtime_dispatch_authorizations_v1
               SET authorization_receipt_hash=? WHERE runtime_request_id=?""",
            ("0" * 64, runtime_request_id),
        )
        self.conn.commit()
        with self.assertRaises(ValueError):
            self.core.assert_runtime_dispatch_recovery_references(
                runtime_request_id=runtime_request_id, refs=refs,
            )
        with self.assertRaises((ResearchError, ValueError)):
            coordinator.dispatch_governed(**{
                **arguments,
                "operation_request_hash": "f" * 64,
                "operation_idempotency_key": continuation_key,
            })
        self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 2))

    def test_runtime_output_rejects_untrusted_locator_and_tampered_bytes(self):
        request, receipt, _ = self.seed_governed_output()
        for output_ref in ("runtime_output_1", "artifact:../runtime_output_1"):
            with self.subTest(output_ref=output_ref), self.assertRaises(ResearchError):
                self.core.read_runtime_output(
                    output_ref=output_ref,
                    workspace_id="ws_1",
                    project_id="prj_1",
                    run_id="run_1",
                )
        self.conn.execute(
            "DROP TRIGGER trg_template_core_research_artifact_content_no_update"
        )
        self.conn.execute(
            """UPDATE template_core_research_artifact_content_v1
               SET content_blob=?,size_bytes=2
               WHERE artifact_id='runtime_output_1'""",
            (sqlite3.Binary(b'{}'),),
        )
        with self.assertRaises(ResearchError):
            self.core.read_runtime_output(
                output_ref="artifact:runtime_output_1",
                workspace_id="ws_1",
                project_id="prj_1",
                run_id="run_1",
            )

    def test_signed_output_attestation_rejects_self_consistent_three_anchor_replacement(self):
        self.seed_governed_output()
        replacement = {
            "schema_version": "research-plan/v1",
            "role": "research_lead",
            "research_question": "Can a privileged rewrite replace signed bytes?",
            "hypothesis": "The completed-output signature detects replacement.",
            "objectives": ["replace every unsigned Artifact anchor"],
            "success_criteria": ["readback remains fail closed"],
        }
        content = json.dumps(
            replacement, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        digest = hashlib.sha256(content).hexdigest()
        authority_row = self.conn.execute(
            """SELECT payload_json FROM template_core_research_authority_v1
               WHERE authority_kind='artifact' AND record_id='runtime_output_1'"""
        ).fetchone()
        authority = json.loads(authority_row["payload_json"])
        authority["sha256"] = digest
        self.conn.execute(
            "DROP TRIGGER trg_template_core_research_artifact_content_no_update"
        )
        self.conn.execute(
            "UPDATE artifacts SET content_hash=? WHERE artifact_id='runtime_output_1'",
            (digest,),
        )
        self.conn.execute(
            """UPDATE template_core_research_authority_v1
               SET payload_json=?,payload_hash=?
               WHERE authority_kind='artifact' AND record_id='runtime_output_1'""",
            (
                json.dumps(authority, sort_keys=True, separators=(",", ":")),
                canonical_hash(authority),
            ),
        )
        self.conn.execute(
            """UPDATE template_core_research_artifact_content_v1
               SET content_blob=?,content_sha256=?,size_bytes=?
               WHERE artifact_id='runtime_output_1'""",
            (sqlite3.Binary(content), digest, len(content)),
        )
        with self.assertRaises(ResearchError):
            self.core.read_runtime_output(
                output_ref="artifact:runtime_output_1",
                workspace_id="ws_1",
                project_id="prj_1",
                run_id="run_1",
            )

    def test_runtime_output_rejects_json_that_drifts_from_frozen_role_schema(self):
        with self.assertRaises(ResearchError):
            self.seed_governed_output(structured_override={
                "schema_version": "research-plan/v1",
                "role": "research_lead",
                "research_question": "missing required fields",
            })

    def test_runtime_output_rejects_self_consistent_authority_extension_and_time_drift(self):
        mutations = ("extra", "created_at")
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.seed_governed_output()
                if mutation == "extra":
                    row = self.conn.execute(
                        """SELECT payload_json FROM template_core_research_authority_v1
                           WHERE authority_kind='artifact'"""
                    ).fetchone()
                    payload = json.loads(row["payload_json"])
                    payload["forged_extra"] = True
                    self.conn.execute(
                        """UPDATE template_core_research_authority_v1
                           SET payload_json=?,payload_hash=?
                           WHERE authority_kind='artifact'""",
                        (
                            json.dumps(payload, sort_keys=True, separators=(",", ":")),
                            canonical_hash(payload),
                        ),
                    )
                else:
                    self.conn.execute(
                        """UPDATE template_core_research_authority_v1
                           SET created_at='2099-01-01T00:00:00Z'
                           WHERE authority_kind='artifact'"""
                    )
                with self.assertRaises(ResearchError):
                    self.core.read_runtime_output(
                        output_ref="artifact:runtime_output_1",
                        workspace_id="ws_1",
                        project_id="prj_1",
                        run_id="run_1",
                    )
                self.tearDown()
                self.setUp()

    def test_runtime_output_rejects_when_latest_receipt_is_not_completed(self):
        self.seed_governed_output()
        latest = self.conn.execute(
            """SELECT * FROM template_runtime_receipts_v1
               WHERE runtime_request_id='runtime_request_1'
               ORDER BY revision DESC LIMIT 1"""
        ).fetchone()
        document = {
            "runtime_receipt_id": "runtime_receipt_later_running",
            "runtime_request_id": latest["runtime_request_id"],
            "request_hash": latest["request_hash"],
            "revision": int(latest["revision"]) + 1,
            "previous_receipt_hash": latest["receipt_hash"],
            "state": "running",
            "provider": latest["provider"],
            "model": latest["model"],
            "upstream_version": latest["upstream_version"],
            "output_schema_version": latest["output_schema_version"],
            "expected_output_schema": json.loads(latest["expected_output_schema_json"]),
            "output_ref": None,
            "checkpoint_ref": latest["checkpoint_ref"],
            "event_ids": [],
            "tool_call_ids": [],
            "approval_ids": [],
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cost_usd": 0,
            "latency_ms": 0,
            "error_code": None,
            "created_at": "2026-08-14T00:01:00Z",
        }
        receipt_hash = canonical_hash(document)
        self.conn.execute(
            """INSERT INTO template_runtime_receipts_v1(
                   runtime_receipt_id,runtime_request_id,request_hash,revision,
                   previous_receipt_hash,state,provider,model,upstream_version,
                   output_schema_version,expected_output_schema_json,
                   hash_contract_version,output_ref,checkpoint_ref,event_ids_json,
                   tool_call_ids_json,approval_ids_json,input_tokens,output_tokens,
                   reasoning_tokens,cost_usd,latency_ms,error_code,receipt_hash,created_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,'runtime-receipt/v2',?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                document["runtime_receipt_id"], document["runtime_request_id"],
                document["request_hash"], document["revision"],
                document["previous_receipt_hash"], document["state"],
                document["provider"], document["model"], document["upstream_version"],
                document["output_schema_version"],
                json.dumps(document["expected_output_schema"], sort_keys=True, separators=(",", ":")),
                document["output_ref"], document["checkpoint_ref"], "[]", "[]", "[]",
                0, 0, 0, 0, 0, None, receipt_hash, document["created_at"],
            ),
        )
        with self.assertRaises(ResearchError):
            self.core.read_runtime_output(
                output_ref="artifact:runtime_output_1",
                workspace_id="ws_1",
                project_id="prj_1",
                run_id="run_1",
            )

    def test_runtime_output_commit_rejects_wrong_key_and_rolls_back_children(self):
        request, receipt, _ = self.seed_governed_output()
        output = self.core.read_runtime_output(
            output_ref="artifact:runtime_output_1",
            workspace_id="ws_1",
            project_id="prj_1",
            run_id="run_1",
        )
        with self.assertRaises(ResearchError):
            self.core.commit_runtime_domain_output_and_event(
                request=request,
                role="research_lead",
                output=output,
                runtime_receipt_hash=receipt["receipt_hash"],
                idempotency_key="caller-controlled",
            )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_domain_records_v1 WHERE kind='runtime_output'"
            ).fetchone()[0],
            0,
        )

    def test_runtime_output_aggregate_failure_rolls_back_domain_outbox_and_audit(self):
        request, receipt, _ = self.seed_governed_output()
        output = self.core.read_runtime_output(
            output_ref="artifact:runtime_output_1",
            workspace_id="ws_1",
            project_id="prj_1",
            run_id="run_1",
        )
        baseline_audits = self.conn.execute(
            "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
        ).fetchone()[0]
        original = self.issuer.issue_audited

        def fail_aggregate(conn, payload, *, purpose, created_at):
            if purpose == "research.runtime-output-commit.v1":
                raise RuntimeError("injected aggregate signing failure")
            return original(
                conn, payload, purpose=purpose, created_at=created_at,
            )

        self.issuer.issue_audited = fail_aggregate
        try:
            with self.assertRaises(ResearchError):
                self.core.commit_runtime_domain_output_and_event(
                    request=request,
                    role="research_lead",
                    output=output,
                    runtime_receipt_hash=receipt["receipt_hash"],
                    idempotency_key=self.output_key(request, receipt),
                )
        finally:
            self.issuer.issue_audited = original
        for table in (
            "template_domain_records_v1",
            "template_domain_record_history_v1",
            "template_domain_outbox_v1",
            "template_core_research_runtime_output_commits_v1",
        ):
            self.assertEqual(
                self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                0,
                table,
            )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
            ).fetchone()[0],
            baseline_audits,
        )

    def test_runtime_output_commit_preserves_caller_owned_transaction(self):
        request, receipt, _ = self.seed_governed_output()
        output = self.core.read_runtime_output(
            output_ref="artifact:runtime_output_1",
            workspace_id="ws_1",
            project_id="prj_1",
            run_id="run_1",
        )
        self.conn.execute("BEGIN")
        self.conn.execute("INSERT INTO users VALUES('caller_owned_marker')")
        self.core.commit_runtime_domain_output_and_event(
            request=request,
            role="research_lead",
            output=output,
            runtime_receipt_hash=receipt["receipt_hash"],
            idempotency_key=self.output_key(request, receipt),
        )
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_output_commits_v1"
            ).fetchone()[0],
            0,
        )
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM users WHERE user_id='caller_owned_marker'"
        ).fetchone())

    def test_concurrent_runtime_output_finalizers_converge_on_one_commit(self):
        request, receipt, _ = self.seed_governed_output()
        output = dict(self.core.read_runtime_output(
            output_ref="artifact:runtime_output_1",
            workspace_id="ws_1",
            project_id="prj_1",
            run_id="run_1",
        ))
        key = self.output_key(request, receipt)
        database = self.root / "runtime-output.sqlite3"
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def finalize():
            conn = sqlite3.connect(database, timeout=5)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            adapter = ResearchCoreAdapter(
                conn, issuer=self.issuer, receipt_verifier=self.verifier,
            )
            try:
                barrier.wait(timeout=5)
                results.append(adapter.commit_runtime_domain_output_and_event(
                    request=request,
                    role="research_lead",
                    output=output,
                    runtime_receipt_hash=receipt["receipt_hash"],
                    idempotency_key=key,
                ))
            except Exception as exc:
                errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=finalize) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_output_commits_v1"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_domain_outbox_v1"
            ).fetchone()[0],
            1,
        )

    def test_runtime_output_requires_attestation_and_exact_artifact_contract(self):
        mutations = (
            ("missing_attestation", None),
            ("wrong_type", "UPDATE artifacts SET artifact_type='generic'"),
            ("wrong_scope", "UPDATE artifacts SET task_id='task_other'"),
            ("wrong_hash", "UPDATE artifacts SET content_hash='" + "0" * 64 + "'"),
            (
                "wrong_ingested_at",
                "UPDATE template_core_research_artifact_content_v1 "
                "SET ingested_at='2099-01-01T00:00:00Z'",
            ),
            (
                "wrong_media",
                "UPDATE template_core_research_artifact_content_v1 "
                "SET media_type='text/markdown'",
            ),
        )
        for name, statement in mutations:
            with self.subTest(name=name):
                request, receipt, _ = self.seed_governed_output()
                if name == "missing_attestation":
                    self.conn.execute(
                        "DROP TRIGGER trg_template_core_research_runtime_output_attestations_no_delete"
                    )
                    self.conn.execute(
                        "DELETE FROM template_core_research_runtime_output_attestations_v1"
                    )
                    self.conn.execute(
                        "DROP TRIGGER trg_template_core_research_runtime_attestations_no_delete"
                    )
                    self.conn.execute(
                        "DELETE FROM template_core_research_runtime_attestations_v1"
                    )
                elif name in {"wrong_media", "wrong_ingested_at"}:
                    self.conn.execute(
                        "DROP TRIGGER trg_template_core_research_artifact_content_no_update"
                    )
                    self.conn.execute(statement)
                else:
                    self.conn.execute(statement)
                with self.assertRaises(ResearchError):
                    self.core.read_runtime_output(
                        output_ref="artifact:runtime_output_1",
                        workspace_id="ws_1",
                        project_id="prj_1",
                        run_id="run_1",
                    )
                self.tearDown()
                self.setUp()

    def test_runtime_output_replay_rejects_domain_and_aggregate_double_tamper(self):
        request, receipt, _ = self.seed_governed_output()
        output = self.core.read_runtime_output(
            output_ref="artifact:runtime_output_1",
            workspace_id="ws_1",
            project_id="prj_1",
            run_id="run_1",
        )
        key = self.output_key(request, receipt)
        self.core.commit_runtime_domain_output_and_event(
            request=request,
            role="research_lead",
            output=output,
            runtime_receipt_hash=receipt["receipt_hash"],
            idempotency_key=key,
        )
        self.conn.execute(
            "DROP TRIGGER trg_template_core_research_runtime_output_commits_no_update"
        )
        self.conn.execute(
            "DROP TRIGGER trg_template_domain_record_history_no_update"
        )
        self.conn.execute(
            """UPDATE template_domain_record_history_v1
               SET history_hash=? WHERE kind='runtime_output'""",
            ("0" * 64,),
        )
        self.conn.execute(
            """UPDATE template_core_research_runtime_output_commits_v1
               SET domain_history_hash=?""",
            ("0" * 64,),
        )
        with self.assertRaises(ResearchError):
            self.core.commit_runtime_domain_output_and_event(
                request=request,
                role="research_lead",
                output=output,
                runtime_receipt_hash=receipt["receipt_hash"],
                idempotency_key=key,
            )

    def test_runtime_output_replay_rejects_mutated_child_identity_columns(self):
        mutations = (
            "UPDATE template_domain_records_v1 SET idempotency_key='forged' "
            "WHERE kind='runtime_output'",
            "UPDATE template_domain_outbox_v1 "
            "SET created_at='2099-01-01T00:00:00Z'",
        )
        for statement in mutations:
            with self.subTest(statement=statement):
                request, receipt, _ = self.seed_governed_output()
                output = self.core.read_runtime_output(
                    output_ref="artifact:runtime_output_1",
                    workspace_id="ws_1",
                    project_id="prj_1",
                    run_id="run_1",
                )
                key = self.output_key(request, receipt)
                self.core.commit_runtime_domain_output_and_event(
                    request=request,
                    role="research_lead",
                    output=output,
                    runtime_receipt_hash=receipt["receipt_hash"],
                    idempotency_key=key,
                )
                self.conn.execute(statement)
                with self.assertRaises(ResearchError):
                    self.core.commit_runtime_domain_output_and_event(
                        request=request,
                        role="research_lead",
                        output=output,
                        runtime_receipt_hash=receipt["receipt_hash"],
                        idempotency_key=key,
                    )
                self.tearDown()
                self.setUp()

    def test_runtime_output_replay_rejects_missing_domain_idempotency_anchor(self):
        request, receipt, _ = self.seed_governed_output()
        output = self.core.read_runtime_output(
            output_ref="artifact:runtime_output_1",
            workspace_id="ws_1",
            project_id="prj_1",
            run_id="run_1",
        )
        key = self.output_key(request, receipt)
        self.core.commit_runtime_domain_output_and_event(
            request=request,
            role="research_lead",
            output=output,
            runtime_receipt_hash=receipt["receipt_hash"],
            idempotency_key=key,
        )
        self.conn.execute(
            "DELETE FROM template_domain_record_idempotency_v1 WHERE idempotency_key=?",
            (key,),
        )
        with self.assertRaises(ResearchError):
            self.core.commit_runtime_domain_output_and_event(
                request=request,
                role="research_lead",
                output=output,
                runtime_receipt_hash=receipt["receipt_hash"],
                idempotency_key=key,
            )

    def test_runtime_output_replay_rejects_self_consistent_outbox_tamper(self):
        request, receipt, _ = self.seed_governed_output()
        output = self.core.read_runtime_output(
            output_ref="artifact:runtime_output_1",
            workspace_id="ws_1",
            project_id="prj_1",
            run_id="run_1",
        )
        key = self.output_key(request, receipt)
        self.core.commit_runtime_domain_output_and_event(
            request=request,
            role="research_lead",
            output=output,
            runtime_receipt_hash=receipt["receipt_hash"],
            idempotency_key=key,
        )
        row = self.conn.execute(
            "SELECT event_id,event_json FROM template_domain_outbox_v1"
        ).fetchone()
        event = json.loads(row["event_json"])
        event["event_type"] = "research.runtime.output.forged"
        self.conn.execute(
            """UPDATE template_domain_outbox_v1
               SET event_json=?,event_hash=? WHERE event_id=?""",
            (
                json.dumps(event, sort_keys=True, separators=(",", ":")),
                canonical_hash(event), row["event_id"],
            ),
        )
        self.conn.execute(
            "DROP TRIGGER trg_template_core_research_runtime_output_commits_no_update"
        )
        self.conn.execute(
            """UPDATE template_core_research_runtime_output_commits_v1
               SET event_hash=?""",
            (canonical_hash(event),),
        )
        with self.assertRaises(ResearchError):
            self.core.commit_runtime_domain_output_and_event(
                request=request,
                role="research_lead",
                output=output,
                runtime_receipt_hash=receipt["receipt_hash"],
                idempotency_key=key,
            )

    def test_initialize_without_runtime_tables_and_missing_or_half_schema_fail_closed(self):
        self.assertIsNotNone(self.conn.execute(
            """SELECT 1 FROM sqlite_master WHERE type='table'
               AND name='template_core_research_runtime_attestations_v1'"""
        ).fetchone())
        request = self.request()
        with self.assertRaisesRegex(ResearchError, "exact runtime request/receipt chain"):
            self.attest(request, {"runtime_receipt_id": "missing"})
        self.conn.execute("CREATE TABLE template_runtime_requests_v1(runtime_request_id TEXT)")
        with self.assertRaisesRegex(ResearchError, "exact runtime request/receipt chain"):
            self.attest(request, {"runtime_receipt_id": "missing"})

    def test_initialize_rejects_half_existing_output_attestation_schema(self):
        self.conn.close()
        database = self.root / "half-output-attestation.sqlite3"
        self.conn = sqlite3.connect(database)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            """CREATE TABLE template_core_research_runtime_output_attestations_v1(
                   runtime_receipt_id TEXT PRIMARY KEY
               )"""
        )
        self.core = ResearchCoreAdapter(
            self.conn, issuer=self.issuer, receipt_verifier=self.verifier,
        )
        with self.assertRaisesRegex(RuntimeError, "schema is incomplete"):
            self.core.initialize()

    def test_initialize_rejects_half_existing_resume_attestation_schema(self):
        self.conn.close()
        database = self.root / "half-resume-attestation.sqlite3"
        self.conn = sqlite3.connect(database)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            """CREATE TABLE template_core_research_runtime_resume_attestations_v1(
                   runtime_receipt_id TEXT PRIMARY KEY
               )"""
        )
        self.core = ResearchCoreAdapter(
            self.conn, issuer=self.issuer, receipt_verifier=self.verifier,
        )
        with self.assertRaisesRegex(RuntimeError, "schema is incomplete"):
            self.core.initialize()

    def test_initialize_rejects_half_existing_resume_authorization_schema(self):
        self.conn.close()
        database = self.root / "half-resume-authorization.sqlite3"
        self.conn = sqlite3.connect(database)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            """CREATE TABLE template_core_research_runtime_resume_authorizations_v1(
                   runtime_request_id TEXT PRIMARY KEY
               )"""
        )
        self.core = ResearchCoreAdapter(
            self.conn, issuer=self.issuer, receipt_verifier=self.verifier,
        )
        with self.assertRaisesRegex(RuntimeError, "schema is incomplete"):
            self.core.initialize()

    def test_exact_readback_attests_once_and_replay_returns_exact_envelope(self):
        request, receipt = self.seed_runtime()
        first = self.attest(request, receipt)
        counts = (
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_attestations_v1"
            ).fetchone()[0],
            self.conn.execute(
                """SELECT COUNT(*) FROM template_core_receipt_audit_v1
                   WHERE purpose='research.runtime-receipt.v1'"""
            ).fetchone()[0],
        )
        replay = self.attest(request, receipt)
        self.assertEqual(replay, first)
        self.assertEqual(counts, (1, 1))
        self.assertEqual(
            counts,
            (
                self.conn.execute(
                    "SELECT COUNT(*) FROM template_core_research_runtime_attestations_v1"
                ).fetchone()[0],
                self.conn.execute(
                    """SELECT COUNT(*) FROM template_core_receipt_audit_v1
                       WHERE purpose='research.runtime-receipt.v1'"""
                ).fetchone()[0],
            ),
        )
        payload = first["payload"]
        self.assertEqual(set(first), {"payload", "proof", "receipt_hash"})
        self.assertEqual(
            set(first["proof"]),
            {
                "algorithm", "key_id", "key_fingerprint_sha256", "purpose",
                "payload_sha256", "value",
            },
        )
        self.assertEqual(first["proof"]["purpose"], "research.runtime-receipt.v1")
        self.assertEqual(
            self.conn.execute(
                """SELECT purpose FROM template_core_receipt_audit_v1
                   WHERE audit_id=?""",
                (payload["audit_id"],),
            ).fetchone()[0],
            "research.runtime-receipt.v1",
        )
        self.assertEqual(payload["request_hash"], canonical_hash(asdict(request)))
        self.assertEqual(payload["runtime_receipt_hash"], receipt["receipt_hash"])
        self.assertEqual(payload["runtime_receipt_document_hash"], canonical_hash(receipt))
        self.assertEqual(payload["attested_at"], receipt["created_at"])
        self.assertEqual(
            self.conn.execute(
                """SELECT attested_at
                   FROM template_core_research_runtime_attestations_v1"""
            ).fetchone()[0],
            receipt["created_at"],
        )
        self.assertEqual(payload["policy_hash"], request.policy_hash)
        self.assertEqual(payload["input_ref"], request.input_ref)
        self.assertEqual(payload["provider"], request.provider)
        self.assertEqual(payload["model"], request.model)
        self.assertEqual(
            payload["expected_output_schema_hash"],
            canonical_hash(request.expected_output_schema),
        )
        class _CorePort:
            def verify_runtime_receipt_readback(inner_self, **kwargs):
                return self.core.verify_runtime_receipt_readback(**kwargs)

            def read_runtime_output(inner_self, **kwargs):
                return {}

            def commit_runtime_domain_output_and_event(inner_self, **kwargs):
                return {}

            def read_runtime_resume_authority(inner_self, **kwargs):
                return {}

            def read_runtime_resume_recovery(inner_self, **kwargs):
                return {}

            def verify_runtime_resume_receipt_readback(inner_self, **kwargs):
                return {}

        consumer_verified = CoreResearchRuntimeGovernance(
            _CorePort(), self.verifier,
        ).verify_runtime_receipt(
            request=request,
            receipt=self.runtime_receipt,
            role="research_lead",
            expected_output_schema_version=request.expected_output_schema_version,
            expected_output_schema=request.expected_output_schema,
        )
        self.assertTrue(consumer_verified["verified"])

    def test_completed_attestation_dual_signs_atomically_and_legacy_missing_seal_is_not_backfilled(self):
        request, receipt = self.seed_runtime()
        lifecycle = self.attest(request, receipt)
        seal = self.conn.execute(
            """SELECT receipt_json FROM
               template_core_research_runtime_output_attestations_v1"""
        ).fetchone()
        self.assertIsNotNone(seal)
        self.assertEqual(
            json.loads(seal["receipt_json"])["proof"]["purpose"],
            "research.runtime-output-attestation.v1",
        )
        self.assertEqual(
            self.conn.execute(
                """SELECT COUNT(*) FROM template_core_receipt_audit_v1
                   WHERE purpose IN (
                     'research.runtime-receipt.v1',
                     'research.runtime-output-attestation.v1'
                   )"""
            ).fetchone()[0],
            2,
        )
        self.conn.execute(
            "DROP TRIGGER trg_template_core_research_runtime_output_attestations_no_delete"
        )
        self.conn.execute(
            "DELETE FROM template_core_research_runtime_output_attestations_v1"
        )
        replay = self.attest(request, receipt)
        self.assertEqual(replay, lifecycle)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_output_attestations_v1"
            ).fetchone()[0],
            0,
        )
        with self.assertRaises(ResearchError):
            self.core.read_runtime_output(
                output_ref="artifact:runtime_output_1",
                workspace_id="ws_1",
                project_id="prj_1",
                run_id="run_1",
            )

    def test_completed_attestation_rejects_artifact_created_after_receipt(self):
        request, receipt = self.seed_runtime()
        self.conn.execute(
            "UPDATE artifacts SET created_at='2099-01-01T00:00:00Z'"
        )
        self.conn.execute(
            """UPDATE template_core_research_authority_v1
               SET created_at='2099-01-01T00:00:00Z'
               WHERE authority_kind='artifact'"""
        )
        self.conn.execute(
            "DROP TRIGGER trg_template_core_research_artifact_content_no_update"
        )
        self.conn.execute(
            """UPDATE template_core_research_artifact_content_v1
               SET ingested_at='2099-01-01T00:00:00Z'"""
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_attestations_v1"
            ).fetchone()[0],
            0,
        )

    def test_output_seal_insert_failure_rolls_back_lifecycle_and_both_audits(self):
        request, receipt = self.seed_runtime()
        self.conn.execute(
            """CREATE TEMP TRIGGER reject_runtime_output_seal
               BEFORE INSERT ON template_core_research_runtime_output_attestations_v1
               BEGIN SELECT RAISE(ABORT, 'injected output seal failure'); END"""
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_attestations_v1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_output_attestations_v1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                """SELECT COUNT(*) FROM template_core_receipt_audit_v1
                   WHERE purpose IN (
                     'research.runtime-receipt.v1',
                     'research.runtime-output-attestation.v1'
                   )"""
            ).fetchone()[0],
            0,
        )

    def test_request_receipt_and_schema_tampering_fail_closed(self):
        request, receipt = self.seed_runtime()
        self.conn.execute(
            "UPDATE template_runtime_requests_v1 SET policy_hash=?",
            ("b" * 64,),
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt)

        self.conn.execute(
            "UPDATE template_runtime_requests_v1 SET policy_hash=?",
            (request.policy_hash,),
        )
        self.conn.execute(
            "UPDATE template_runtime_requests_v1 SET request_hash=?",
            ("c" * 64,),
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt)

        self.conn.execute(
            "UPDATE template_runtime_requests_v1 SET request_hash=?",
            (receipt["request_hash"],),
        )
        self.conn.execute(
            "UPDATE template_runtime_receipts_v1 SET provider='forged-provider'"
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt)

        self.conn.execute(
            "UPDATE template_runtime_receipts_v1 SET provider=?",
            (request.provider,),
        )
        self.conn.execute(
            "UPDATE template_runtime_receipts_v1 SET receipt_hash=?",
            ("d" * 64,),
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt)

        self.conn.execute(
            "UPDATE template_runtime_receipts_v1 SET receipt_hash=?",
            (receipt["receipt_hash"],),
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt, schema={"type": "array"})

    def test_frozen_role_schema_mapping_rejects_all_cross_bindings(self):
        request, receipt = self.seed_runtime()
        with self.assertRaises(ResearchError):
            self.attest(request, receipt, role="unregistered_role")
        with self.assertRaises(ResearchError):
            self.attest(
                request,
                receipt,
                schema=RESEARCH_OUTPUT_SCHEMAS["claim-decision/v1"],
            )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt, role="evidence_reviewer")

    def test_receipt_chain_tampering_fails_closed(self):
        request, receipt = self.seed_runtime()
        self.conn.execute(
            "UPDATE template_runtime_receipts_v1 SET previous_receipt_hash=?",
            ("f" * 64,),
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt)

    def test_legacy_v1_hash_contracts_fail_closed(self):
        request, receipt = self.seed_runtime()
        self.conn.execute(
            "UPDATE template_runtime_requests_v1 SET hash_contract_version='runtime-request/v1'"
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt)

        self.conn.execute(
            "UPDATE template_runtime_requests_v1 SET hash_contract_version='runtime-request/v2'"
        )
        self.conn.execute(
            "UPDATE template_runtime_receipts_v1 SET hash_contract_version='runtime-receipt/v1'"
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt)

    def test_role_replay_drift_and_ledger_double_tampering_fail_closed(self):
        request, receipt = self.seed_runtime()
        self.attest(request, receipt)
        with self.assertRaises(ResearchError):
            self.attest(request, receipt, role="reviewer")

        self.conn.execute(
            "DROP TRIGGER trg_template_core_research_runtime_attestations_no_update"
        )
        row = self.conn.execute(
            "SELECT receipt_json FROM template_core_research_runtime_attestations_v1"
        ).fetchone()
        forged = json.loads(row["receipt_json"])
        forged["payload"]["issuer_key_id"] = "forged-runtime-key"
        forged["proof"]["key_id"] = "forged-runtime-key"
        forged["proof"]["payload_sha256"] = canonical_json_sha256(
            forged["payload"]
        )
        forged["receipt_hash"] = canonical_json_sha256({
            "payload": forged["payload"], "proof": forged["proof"],
        })
        self.conn.execute(
            """UPDATE template_core_research_runtime_attestations_v1
               SET attestation_receipt_hash=?,receipt_json=?""",
            (
                forged["receipt_hash"],
                json.dumps(forged, sort_keys=True, separators=(",", ":")),
            ),
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt)

    def test_replay_rejects_envelope_payload_and_proof_extra_keys(self):
        request, receipt = self.seed_runtime()
        self.attest(request, receipt)
        self.conn.execute(
            "DROP TRIGGER trg_template_core_research_runtime_attestations_no_update"
        )
        row = self.conn.execute(
            "SELECT receipt_json FROM template_core_research_runtime_attestations_v1"
        ).fetchone()
        original = json.loads(row["receipt_json"])
        for location in ("envelope", "payload", "proof"):
            with self.subTest(location=location):
                forged = json.loads(json.dumps(original))
                target = forged if location == "envelope" else forged[location]
                target["unexpected"] = "ignored-by-permissive-verifiers"
                forged["receipt_hash"] = canonical_json_sha256({
                    "payload": forged["payload"], "proof": forged["proof"],
                })
                self.conn.execute(
                    """UPDATE template_core_research_runtime_attestations_v1
                       SET attestation_receipt_hash=?,receipt_json=?""",
                    (
                        forged["receipt_hash"],
                        json.dumps(forged, sort_keys=True, separators=(",", ":")),
                    ),
                )
                with self.assertRaises(ResearchError):
                    self.attest(request, receipt)

    def test_replay_rejects_attested_at_column_drift(self):
        request, receipt = self.seed_runtime()
        self.attest(request, receipt)
        self.conn.execute(
            "DROP TRIGGER trg_template_core_research_runtime_attestations_no_update"
        )
        self.conn.execute(
            """UPDATE template_core_research_runtime_attestations_v1
               SET attested_at='2099-01-01T00:00:00Z'"""
        )
        with self.assertRaises(ResearchError):
            self.attest(request, receipt)

    def test_writer_reservation_closes_validation_to_signing_race(self):
        self.conn.close()
        database = self.root / "runtime-race.sqlite3"
        self.conn = sqlite3.connect(database, timeout=5)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.core = ResearchCoreAdapter(
            self.conn, issuer=self.issuer, receipt_verifier=self.verifier,
        )
        self.core.initialize()
        request, receipt = self.seed_runtime()
        attacker = sqlite3.connect(database, timeout=0)
        outcome = {"attempted": False, "succeeded": False, "error": ""}

        class _RacingReceipt(dict):
            def get(inner_self, key, default=None):
                if key == "runtime_receipt_id" and not outcome["attempted"]:
                    outcome["attempted"] = True
                    try:
                        attacker.execute(
                            """UPDATE template_runtime_receipts_v1
                               SET provider='forged-provider'"""
                        )
                        attacker.commit()
                        outcome["succeeded"] = True
                    except sqlite3.OperationalError as exc:
                        outcome["error"] = str(exc)
                        attacker.rollback()
                return super().get(key, default)

        try:
            observed = self.attest(request, _RacingReceipt(receipt))
        finally:
            attacker.close()
        self.assertTrue(observed["payload"]["verified"])
        self.assertTrue(outcome["attempted"])
        self.assertFalse(outcome["succeeded"])
        self.assertIn("locked", outcome["error"].lower())
        self.assertEqual(
            self.conn.execute(
                "SELECT provider FROM template_runtime_receipts_v1"
            ).fetchone()[0],
            request.provider,
        )

    def test_caller_owned_transaction_is_not_committed(self):
        request, receipt = self.seed_runtime()
        self.conn.execute("BEGIN")
        observed = self.attest(request, receipt)
        self.assertTrue(observed["payload"]["verified"])
        self.assertTrue(self.conn.in_transaction)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_attestations_v1"
            ).fetchone()[0],
            1,
        )
        self.conn.rollback()
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_attestations_v1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                """SELECT COUNT(*) FROM template_core_receipt_audit_v1
                   WHERE purpose='research.runtime-receipt.v1'"""
            ).fetchone()[0],
            0,
        )

    def test_attestation_ledger_rejects_update_and_delete(self):
        request, receipt = self.seed_runtime()
        self.attest(request, receipt)
        with self.assertRaisesRegex(sqlite3.DatabaseError, "immutable"):
            self.conn.execute(
                "UPDATE template_core_research_runtime_attestations_v1 SET role='reviewer'"
            )
        with self.assertRaisesRegex(sqlite3.DatabaseError, "append-only"):
            self.conn.execute(
                "DELETE FROM template_core_research_runtime_attestations_v1"
            )

    def test_concrete_resume_authority_and_noncompleted_receipt_attest_exactly_once(self):
        class ResumeProvider(_Provider):
            def __init__(inner_self):
                inner_self.resume_calls = 0

            def start(inner_self, request):
                return {
                    "state": "running",
                    "event_ids": ["runtime_event_start"],
                    "start_intent_token": request["start_intent_token"],
                }

            def interrupt(
                inner_self, runtime_request_id, reason, interrupt_intent_token,
            ):
                return {
                    "state": "interrupted",
                    "checkpoint_ref": "checkpoint_1",
                    "interrupt_intent_token": interrupt_intent_token,
                }

            def resume(
                inner_self, runtime_request_id, checkpoint_ref, resume_intent_token,
            ):
                inner_self.resume_calls += 1
                return {
                    "state": "running",
                    "checkpoint_ref": checkpoint_ref,
                    "resume_intent_token": resume_intent_token,
                }

        provider = ResumeProvider()
        runtime = OpenJiuwenRuntimeService(
            self.conn,
            provider=provider,
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 11),
            resume_authority_validator=(
                self.core.validate_runtime_resume_authority_locked
            ),
        )
        runtime.initialize()
        self.core.register_project(
            workspace_id="ws_1", project_id="prj_1",
            created_at="2026-08-14T00:00:00Z",
        )
        self.conn.executescript(
            """
            CREATE TABLE tasks(task_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL);
            CREATE TABLE agents(agent_id TEXT PRIMARY KEY);
            CREATE TABLE users(user_id TEXT PRIMARY KEY);
            CREATE TABLE agent_plans(
              plan_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,run_id TEXT,
              agent_id TEXT,status TEXT
            );
            CREATE TABLE runs(
              run_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,agent_id TEXT,
              agent_plan_id TEXT,status TEXT
            );
            CREATE TABLE artifacts(
              artifact_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,
              artifact_type TEXT,content_hash TEXT,created_at TEXT
            );
            CREATE TABLE approvals(
              approval_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,
              requested_by_agent_id TEXT,decision TEXT,subject_type TEXT,
              subject_id TEXT,subject_hash TEXT,expires_at TEXT
            );
            CREATE TABLE prepared_actions(
              action_id TEXT PRIMARY KEY,approval_id TEXT,workspace_id TEXT,
              task_id TEXT,run_id TEXT,requested_by_agent_id TEXT,
              action_type TEXT,target_resource TEXT,action_hash TEXT,status TEXT,
              consumed_at TEXT,provider_side_effect_id TEXT,expires_at TEXT
            );
            INSERT INTO tasks VALUES('task_1','ws_1');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO agent_plans
              VALUES('plan_1','ws_1','task_1','run_1','agent_1','approved');
            INSERT INTO runs
              VALUES('run_1','ws_1','task_1','agent_1','plan_1','running');
            """
        )
        request = self.request()
        runtime.start(request)
        runtime.interrupt("runtime_request_1", "checkpoint")
        action_hash = "b" * 64
        runtime.wait_for_approval(
            "runtime_request_1", action_hash=action_hash,
            checkpoint_ref="checkpoint_1", tool_call_id="tool_1",
        )
        self.conn.execute(
            """INSERT INTO approvals VALUES(
                 'approval_1','task_1','run_1','agent_1','approved',
                 'template_runtime','runtime_request_1',?,NULL
               )""",
            (action_hash,),
        )
        self.conn.execute(
            """INSERT INTO prepared_actions VALUES(
                 'pa_1','approval_1','ws_1','task_1','run_1','agent_1',
                 'template_runtime.resume','runtime_request_1',?,'approved',
                 NULL,NULL,NULL
               )""",
            (action_hash,),
        )
        self.conn.commit()
        authority = self.core.read_runtime_resume_authority(
            runtime_request_id="runtime_request_1",
            checkpoint_ref="checkpoint_1", action_hash=action_hash,
        )
        self.conn.execute(
            "UPDATE runs SET status='completed' WHERE run_id='run_1'"
        )
        self.conn.commit()
        with self.assertRaises(TemplatePlatformError):
            runtime.resume(
                "runtime_request_1", "checkpoint_1", action_hash,
                approval_id="approval_1",
                core_prepared_action=authority["prepared_action"],
            )
        self.assertEqual(provider.resume_calls, 0)
        self.assertIsNone(runtime._resume_intent("runtime_request_1"))
        self.conn.execute(
            "UPDATE runs SET status='running' WHERE run_id='run_1'"
        )
        self.conn.commit()
        resumed = runtime.resume(
            "runtime_request_1", "checkpoint_1", action_hash,
            approval_id="approval_1",
            core_prepared_action=authority["prepared_action"],
        )
        document = asdict(resumed)
        for field in ("state", "error_code"):
            value = document[field]
            document[field] = value.value if hasattr(value, "value") else value
        self.conn.execute(
            """UPDATE template_runtime_resume_intents_v1
               SET status='uncertain',owner_token=NULL,owner_lease_expires_at=NULL
               WHERE runtime_request_id='runtime_request_1'"""
        )
        with self.assertRaisesRegex(
            ResearchError, "exact runtime resume chain",
        ):
            self.core.verify_runtime_resume_receipt_readback(
                runtime_request_id="runtime_request_1",
                checkpoint_ref="checkpoint_1", action_hash=action_hash,
                receipt=document, approval_id="approval_1",
                prepared_action_id="pa_1",
            )
        self.conn.execute(
            """UPDATE template_runtime_resume_intents_v1
               SET status='accepted'
               WHERE runtime_request_id='runtime_request_1'"""
        )
        self.conn.execute(
            "UPDATE approvals SET task_id='task_forged' WHERE approval_id='approval_1'"
        )
        live_drift = self.core.verify_runtime_resume_receipt_readback(
            runtime_request_id="runtime_request_1",
            checkpoint_ref="checkpoint_1", action_hash=action_hash,
            receipt=document, approval_id="approval_1",
            prepared_action_id="pa_1",
        )
        self.conn.execute(
            "UPDATE approvals SET task_id='task_1' WHERE approval_id='approval_1'"
        )
        self.conn.execute(
            "UPDATE prepared_actions SET task_id='task_forged' WHERE action_id='pa_1'"
        )
        self.assertEqual(self.core.verify_runtime_resume_receipt_readback(
            runtime_request_id="runtime_request_1",
            checkpoint_ref="checkpoint_1", action_hash=action_hash,
            receipt=document, approval_id="approval_1",
            prepared_action_id="pa_1",
        ), live_drift)
        self.conn.execute(
            "UPDATE prepared_actions SET task_id='task_1' WHERE action_id='pa_1'"
        )
        first = self.core.verify_runtime_resume_receipt_readback(
            runtime_request_id="runtime_request_1",
            checkpoint_ref="checkpoint_1", action_hash=action_hash,
            receipt=document, approval_id="approval_1",
            prepared_action_id="pa_1",
        )
        self.assertEqual(first, live_drift)
        replay = self.core.verify_runtime_resume_receipt_readback(
            runtime_request_id="runtime_request_1",
            checkpoint_ref="checkpoint_1", action_hash=action_hash,
            receipt=document, approval_id="approval_1",
            prepared_action_id="pa_1",
        )
        self.assertEqual(replay, first)
        self.assertEqual(first["payload"]["state"], "running")
        self.assertFalse(first["payload"]["output_committed"])
        self.assertIsNone(first["payload"]["output_ref"])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_resume_attestations_v1"
            ).fetchone()[0],
            1,
        )

        direct_cancelled = runtime._record_receipt(
            "runtime_request_1",
            state=RuntimeState.CANCELLED,
            result={
                "checkpoint_ref": "checkpoint_1",
                "approval_ids": ["approval_1"],
            },
        )
        cancelled_document = asdict(direct_cancelled)
        for field in ("state", "error_code"):
            value = cancelled_document[field]
            cancelled_document[field] = (
                value.value if hasattr(value, "value") else value
            )
        self.conn.execute(
            """UPDATE template_runtime_resume_intents_v1
               SET status='finalized'
               WHERE runtime_request_id='runtime_request_1'"""
        )
        cancelled_attestation = self.core.verify_runtime_resume_receipt_readback(
            runtime_request_id="runtime_request_1",
            checkpoint_ref="checkpoint_1",
            action_hash=action_hash,
            receipt=cancelled_document,
            approval_id="approval_1",
            prepared_action_id="pa_1",
        )
        self.assertEqual(cancelled_attestation["payload"]["state"], "cancelled")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_runtime_cancel_intents_v1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_resume_attestations_v1"
            ).fetchone()[0],
            2,
        )
        self.core.assert_runtime_resume_recovery_references(
            runtime_request_id="runtime_request_1",
            refs=CoreRefs(
                "ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1",
            ),
        )
        with self.assertRaisesRegex(ValueError, "scope"):
            self.core.assert_runtime_resume_recovery_references(
                runtime_request_id="runtime_request_1",
                refs=CoreRefs(
                    "ws_1", "prj_1", "task_other", "plan_1", "run_1",
                    "agent_1",
                ),
            )

    def test_consumed_v2_resume_intent_recovers_by_reconcile_without_second_resume(self):
        class RecoveringProvider(_Provider):
            def __init__(inner_self):
                inner_self.resume_calls = 0
                inner_self.reconcile_calls = 0

            def start(inner_self, request):
                return {
                    "state": "running",
                    "start_intent_token": request["start_intent_token"],
                }

            def interrupt(
                inner_self, runtime_request_id, reason, interrupt_intent_token,
            ):
                return {
                    "state": "interrupted",
                    "checkpoint_ref": "checkpoint_1",
                    "interrupt_intent_token": interrupt_intent_token,
                }

            def resume(
                inner_self, runtime_request_id, checkpoint_ref,
                resume_intent_token,
            ):
                inner_self.resume_calls += 1
                return {
                    "state": "uncertain",
                    "checkpoint_ref": checkpoint_ref,
                    "resume_intent_token": resume_intent_token,
                }

            def reconcile(
                inner_self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
            ):
                inner_self.reconcile_calls += 1
                self.assertIsNotNone(resume_intent_token)
                self.assertIsNone(cancel_intent_token)
                self.assertIsNone(start_intent_token)
                self.assertIsNone(interrupt_intent_token)
                return {
                    "state": "running",
                    "checkpoint_ref": "checkpoint_1",
                    "resume_intent_token": resume_intent_token,
                }

        provider = RecoveringProvider()
        runtime = OpenJiuwenRuntimeService(
            self.conn,
            provider=provider,
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 11),
            resume_authority_validator=(
                self.core.validate_runtime_resume_authority_locked
            ),
        )
        runtime.initialize()
        self.core.register_project(
            workspace_id="ws_1", project_id="prj_1",
            created_at="2026-08-14T00:00:00Z",
        )
        self.conn.executescript(
            """
            CREATE TABLE tasks(task_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL);
            CREATE TABLE agents(agent_id TEXT PRIMARY KEY);
            CREATE TABLE users(user_id TEXT PRIMARY KEY);
            CREATE TABLE agent_plans(
              plan_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,run_id TEXT,
              agent_id TEXT,status TEXT
            );
            CREATE TABLE runs(
              run_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,agent_id TEXT,
              agent_plan_id TEXT,status TEXT
            );
            CREATE TABLE artifacts(
              artifact_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,
              artifact_type TEXT,content_hash TEXT,created_at TEXT
            );
            CREATE TABLE approvals(
              approval_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,
              requested_by_agent_id TEXT,decision TEXT,subject_type TEXT,
              subject_id TEXT,subject_hash TEXT,expires_at TEXT
            );
            CREATE TABLE prepared_actions(
              action_id TEXT PRIMARY KEY,approval_id TEXT,workspace_id TEXT,
              task_id TEXT,run_id TEXT,requested_by_agent_id TEXT,
              action_type TEXT,target_resource TEXT,action_hash TEXT,status TEXT,
              consumed_at TEXT,provider_side_effect_id TEXT,expires_at TEXT
            );
            INSERT INTO tasks VALUES('task_1','ws_1');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO agent_plans
              VALUES('plan_1','ws_1','task_1','run_1','agent_1','approved');
            INSERT INTO runs
              VALUES('run_1','ws_1','task_1','agent_1','plan_1','running');
            """
        )
        request = self.request()
        runtime.start(request)
        runtime.interrupt("runtime_request_1", "checkpoint")
        action_hash = "b" * 64
        runtime.wait_for_approval(
            "runtime_request_1", action_hash=action_hash,
            checkpoint_ref="checkpoint_1", tool_call_id="tool_1",
        )
        self.conn.execute(
            """INSERT INTO approvals VALUES(
                 'approval_1','task_1','run_1','agent_1','approved',
                 'template_runtime','runtime_request_1',?,NULL
               )""",
            (action_hash,),
        )
        self.conn.execute(
            """INSERT INTO prepared_actions VALUES(
                 'pa_1','approval_1','ws_1','task_1','run_1','agent_1',
                 'template_runtime.resume','runtime_request_1',?,'approved',
                 NULL,NULL,NULL
               )""",
            (action_hash,),
        )
        self.conn.commit()
        authority = self.core.read_runtime_resume_authority(
            runtime_request_id="runtime_request_1",
            checkpoint_ref="checkpoint_1", action_hash=action_hash,
        )
        uncertain = runtime.resume(
            "runtime_request_1", "checkpoint_1", action_hash,
            approval_id="approval_1",
            core_prepared_action=authority["prepared_action"],
        )
        self.assertEqual(uncertain.state.value, "uncertain")
        self.assertEqual(provider.resume_calls, 1)
        self.assertEqual(provider.reconcile_calls, 0)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_resume_attestations_v1"
            ).fetchone()[0],
            0,
        )

        refs = CoreRefs(
            "ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1",
        )
        coordinator = ResearchRuntimeCoordinator(
            runtime, CoreResearchRuntimeGovernance(self.core, self.verifier),
        )
        recovered = coordinator.resume(
            "runtime_request_1", "checkpoint_1", action_hash, refs=refs,
        )
        self.assertEqual(recovered["state"], "running")
        self.assertEqual(provider.resume_calls, 1)
        self.assertEqual(provider.reconcile_calls, 1)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_runtime_resume_attestations_v1"
            ).fetchone()[0],
            1,
        )
        progressed = coordinator.resume(
            "runtime_request_1", "checkpoint_1", action_hash, refs=refs,
        )
        self.assertEqual(progressed["state"], "running")
        self.assertEqual(provider.resume_calls, 1)
        self.assertEqual(provider.reconcile_calls, 2)

    def test_completed_resume_attests_bytes_and_commits_output_atomically(self):
        class CompletedResumeProvider(_Provider):
            def __init__(inner_self):
                inner_self.resume_calls = 0

            def start(inner_self, request):
                return {
                    "state": "running",
                    "start_intent_token": request["start_intent_token"],
                }

            def interrupt(
                inner_self, runtime_request_id, reason, interrupt_intent_token,
            ):
                return {
                    "state": "interrupted",
                    "checkpoint_ref": "checkpoint_1",
                    "interrupt_intent_token": interrupt_intent_token,
                }

            def resume(
                inner_self, runtime_request_id, checkpoint_ref,
                resume_intent_token,
            ):
                inner_self.resume_calls += 1
                return {
                    "state": "completed",
                    "output_ref": "artifact:runtime_output_1",
                    "checkpoint_ref": checkpoint_ref,
                    "resume_intent_token": resume_intent_token,
                }

        provider = CompletedResumeProvider()
        runtime = OpenJiuwenRuntimeService(
            self.conn,
            provider=provider,
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 11),
            resume_authority_validator=(
                self.core.validate_runtime_resume_authority_locked
            ),
        )
        runtime.initialize()
        self.core.register_project(
            workspace_id="ws_1", project_id="prj_1",
            created_at="2026-08-14T00:00:00Z",
        )
        self.conn.executescript(
            """
            CREATE TABLE tasks(task_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL);
            CREATE TABLE agents(agent_id TEXT PRIMARY KEY);
            CREATE TABLE users(user_id TEXT PRIMARY KEY);
            CREATE TABLE agent_plans(
              plan_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,run_id TEXT,
              agent_id TEXT,status TEXT
            );
            CREATE TABLE runs(
              run_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,agent_id TEXT,
              agent_plan_id TEXT,status TEXT
            );
            CREATE TABLE artifacts(
              artifact_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,
              artifact_type TEXT,content_hash TEXT,created_at TEXT
            );
            CREATE TABLE approvals(
              approval_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,
              requested_by_agent_id TEXT,decision TEXT,subject_type TEXT,
              subject_id TEXT,subject_hash TEXT,expires_at TEXT
            );
            CREATE TABLE prepared_actions(
              action_id TEXT PRIMARY KEY,approval_id TEXT,workspace_id TEXT,
              task_id TEXT,run_id TEXT,requested_by_agent_id TEXT,
              action_type TEXT,target_resource TEXT,action_hash TEXT,status TEXT,
              consumed_at TEXT,provider_side_effect_id TEXT,expires_at TEXT
            );
            INSERT INTO tasks VALUES('task_1','ws_1');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO agent_plans
              VALUES('plan_1','ws_1','task_1','run_1','agent_1','approved');
            INSERT INTO runs
              VALUES('run_1','ws_1','task_1','agent_1','plan_1','running');
            """
        )
        request = self.request()
        started = runtime.start(request)
        started_document = asdict(started)
        for field in ("state", "error_code"):
            value = started_document[field]
            started_document[field] = (
                value.value if hasattr(value, "value") else value
            )
        self.attest(request, started_document)
        runtime.interrupt("runtime_request_1", "checkpoint")
        action_hash = "b" * 64
        runtime.wait_for_approval(
            "runtime_request_1", action_hash=action_hash,
            checkpoint_ref="checkpoint_1", tool_call_id="tool_1",
        )
        self.conn.execute(
            """INSERT INTO approvals VALUES(
                 'approval_1','task_1','run_1','agent_1','approved',
                 'template_runtime','runtime_request_1',?,NULL
               )""",
            (action_hash,),
        )
        self.conn.execute(
            """INSERT INTO prepared_actions VALUES(
                 'pa_1','approval_1','ws_1','task_1','run_1','agent_1',
                 'template_runtime.resume','runtime_request_1',?,'approved',
                 NULL,NULL,NULL
               )""",
            (action_hash,),
        )
        content = json.dumps(
            {
                "schema_version": "research-plan/v1",
                "role": "research_lead",
                "research_question": "Can resume commit exact bytes?",
                "hypothesis": "One writer transaction binds every receipt.",
                "objectives": ["verify completed resume"],
                "success_criteria": ["domain and outbox commit atomically"],
            },
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        content_hash = hashlib.sha256(content).hexdigest()
        artifact_created_at = "2020-01-01T00:00:00Z"
        self.conn.execute(
            """INSERT INTO artifacts VALUES(
                 'runtime_output_1','task_1','run_1','research_artifact',?,?
               )""",
            (content_hash, artifact_created_at),
        )
        self.core.register_core_authority_record(
            authority="artifact", record_id="runtime_output_1",
            workspace_id="ws_1", project_id="prj_1",
            payload={
                "workspace_id": "ws_1", "project_id": "prj_1",
                "task_id": "task_1", "run_id": "run_1",
                "artifact_id": "runtime_output_1", "sha256": content_hash,
                "sha256_verified": True, "media_type": "application/json",
            },
            created_at=artifact_created_at,
        )
        refs = CoreRefs(
            "ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1",
        )
        self.conn.execute("BEGIN IMMEDIATE")
        self.core.register_verified_artifact_content(
            refs=refs, artifact_id="runtime_output_1",
            media_type="application/json", content=content,
            ingested_at=artifact_created_at,
        )
        self.conn.commit()
        authority = self.core.read_runtime_resume_authority(
            runtime_request_id="runtime_request_1",
            checkpoint_ref="checkpoint_1", action_hash=action_hash,
        )
        completed = runtime.resume(
            "runtime_request_1", "checkpoint_1", action_hash,
            approval_id="approval_1",
            core_prepared_action=authority["prepared_action"],
        )
        document = asdict(completed)
        for field in ("state", "error_code"):
            value = document[field]
            document[field] = value.value if hasattr(value, "value") else value
        audit_before = self.conn.execute(
            "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
        ).fetchone()[0]
        self.conn.execute(
            """CREATE TRIGGER fail_completed_resume_attestation
               BEFORE INSERT ON template_core_research_runtime_resume_attestations_v1
               BEGIN SELECT RAISE(ABORT, 'injected resume seal failure'); END"""
        )
        self.conn.commit()
        with self.assertRaisesRegex(
            ResearchError, "exact runtime resume chain",
        ):
            self.core.verify_runtime_resume_receipt_readback(
                runtime_request_id="runtime_request_1",
                checkpoint_ref="checkpoint_1", action_hash=action_hash,
                receipt=document, approval_id="approval_1",
                prepared_action_id="pa_1",
            )
        self.assertEqual(
            self.conn.execute(
                """SELECT COUNT(*) FROM template_core_research_runtime_attestations_v1
                   WHERE runtime_receipt_id=?""",
                (document["runtime_receipt_id"],),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_domain_records_v1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_domain_outbox_v1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
            ).fetchone()[0],
            audit_before,
        )
        self.conn.execute("DROP TRIGGER fail_completed_resume_attestation")
        self.conn.commit()
        envelope = self.core.verify_runtime_resume_receipt_readback(
            runtime_request_id="runtime_request_1",
            checkpoint_ref="checkpoint_1", action_hash=action_hash,
            receipt=document, approval_id="approval_1",
            prepared_action_id="pa_1",
        )
        payload = envelope["payload"]
        self.assertTrue(payload["output_committed"])
        self.assertEqual(payload["output_ref"], "artifact:runtime_output_1")
        for field in (
            "outbox_receipt_hash", "output_attestation_receipt_hash",
            "runtime_output_commit_receipt_hash",
        ):
            self.assertRegex(payload[field], r"^[0-9a-f]{64}$")
        before = self.conn.execute(
            "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
        ).fetchone()[0]
        self.conn.execute(
            """UPDATE template_core_projects_v1 SET status='archived'
               WHERE workspace_id='ws_1' AND project_id='prj_1'"""
        )
        self.conn.execute(
            "UPDATE runs SET status='completed' WHERE run_id='run_1'"
        )
        self.conn.execute(
            "UPDATE approvals SET decision='rejected' WHERE approval_id='approval_1'"
        )
        self.conn.execute(
            """UPDATE artifacts SET content_hash=?
               WHERE artifact_id='runtime_output_1'""",
            ("f" * 64,),
        )
        self.conn.commit()
        replay = self.core.verify_runtime_resume_receipt_readback(
            runtime_request_id="runtime_request_1",
            checkpoint_ref="checkpoint_1", action_hash=action_hash,
            receipt=document, approval_id="approval_1",
            prepared_action_id="pa_1",
        )
        self.assertEqual(replay, envelope)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
            ).fetchone()[0],
            before,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_domain_records_v1"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_domain_outbox_v1"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                """SELECT COUNT(*) FROM template_core_receipt_audit_v1
                   WHERE purpose='research.runtime-resume-receipt.v1'"""
            ).fetchone()[0],
            1,
        )
        coordinator = ResearchRuntimeCoordinator(
            runtime, CoreResearchRuntimeGovernance(self.core, self.verifier),
        )
        replayed = coordinator.resume(
            "runtime_request_1", "checkpoint_1", action_hash, refs=refs,
        )
        self.assertEqual(replayed["state"], "completed")
        self.assertEqual(replayed["receipt_hash"], document["receipt_hash"])
        self.assertEqual(provider.resume_calls, 1)
        self.assertEqual(
            self.conn.execute(
                """SELECT COUNT(*) FROM template_core_receipt_audit_v1
                   WHERE purpose='research.runtime-resume-receipt.v1'"""
            ).fetchone()[0],
            1,
        )


if __name__ == "__main__":
    unittest.main()
