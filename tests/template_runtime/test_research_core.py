from __future__ import annotations

import json
import base64
import hashlib
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from agentops_mis_core.approval_wall import prepared_action_hash

from template_runtime.core_receipt_issuer import CoreReceiptIssuer
from template_runtime.research_core import (
    GovernedResearchOperationsCore,
    GovernedResearchUseCase,
    ResearchCoreAdapter,
)
from template_runtime.research_operations_mount import build_research_write_handlers
from templates.research_lab.contracts import CoreRefs, canonical_hash
from templates.research_lab.repository import ResearchRepository
from templates.research_lab.contracts import ResearchError
from templates.research_lab.executors import local_process_identity
from templates.research_lab.local_recovery import LocalExecutionRecoveryCoordinator
from templates.research_lab.service import ResearchService
from templates.research_lab.trust import require_core_receipt


class ResearchCoreTests(unittest.TestCase):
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
            [self.openssl, "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)],
            check=True,
            capture_output=True,
        )
        supervisor_private_key = self.root / "supervisor-private.pem"
        supervisor_public_key = self.root / "supervisor-public.pem"
        subprocess.run(
            [
                self.openssl, "genpkey", "-algorithm", "ed25519", "-out",
                str(supervisor_private_key),
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                self.openssl, "pkey", "-in", str(supervisor_private_key),
                "-pubout", "-out", str(supervisor_public_key),
            ],
            check=True,
            capture_output=True,
        )
        private_key.chmod(0o600)
        supervisor_private_key.chmod(0o600)
        trust_store = self.root / "trust.json"
        trust_store.write_text(
            json.dumps(
                {
                    "keys": {
                        "core-research": {
                            "algorithm": "ed25519",
                            "revoked": False,
                            "purposes": [
                                "research.domain-record-commit.v1",
                                "research.outbox-event-commit.v1",
                                "research.operation-execute.v1",
                                "research.core-authority.artifact.v1",
                                "research.core-authority.evaluation.v1",
                                "research.core-authority.identity.v1",
                                "research.core-authority.permission.v1",
                                "research.core-authority.run.v1",
                                "research.attempt-admission.v1",
                                "research.permission-decision.v1",
                                "research.execution-authorization.v1",
                                "research.attempt-dispatch-authorization.v1",
                                "research.execution-receipt.v1",
                                "research.migration-backup-once.v1",
                                "research.migration-apply.v1",
                                "research.migration-restore.v1",
                            ],
                            "public_key_pem": public_key.read_text(encoding="utf-8"),
                        },
                        "local-supervisor-test": {
                            "algorithm": "ed25519",
                            "revoked": False,
                            "purposes": [
                                "research.local-supervisor-terminal.v1",
                                "research.execution-dispatch.v1",
                            ],
                            "public_key_pem": supervisor_public_key.read_text(
                                encoding="utf-8"
                            ),
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        trust_store.chmod(0o600)
        self.issuer = CoreReceiptIssuer(
            private_key,
            key_id="core-research",
            trust_store_path=trust_store,
            openssl=self.openssl,
        )
        self.supervisor_issuer = CoreReceiptIssuer(
            supervisor_private_key,
            key_id="local-supervisor-test",
            trust_store_path=trust_store,
            openssl=self.openssl,
        )
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.core = ResearchCoreAdapter(self.conn, issuer=self.issuer)
        self.core.initialize()
        self.core.register_project(
            workspace_id="ws_1", project_id="prj_1", created_at="2026-08-12T00:00:00Z"
        )
        self.conn.commit()
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")

        class PublicVerifier:
            def __init__(inner_self):
                inner_self.trust_store_hash = "7" * 64

            def verify(inner_self, payload, proof, *, purpose, expected_bindings):
                if proof.get("purpose") != purpose:
                    raise ValueError("wrong purpose")
                if any(payload.get(key) != value for key, value in expected_bindings.items()):
                    raise ValueError("wrong binding")
                verification_keys = {
                    "core-research": public_key,
                    "local-supervisor-test": supervisor_public_key,
                }
                verification_key = verification_keys.get(proof.get("key_id"))
                if verification_key is None:
                    raise ValueError("unknown verification key")
                message = self.root / "research-verify.json"
                signature = self.root / "research-verify.sig"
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
                        self.openssl,
                        "pkeyutl",
                        "-verify",
                        "-pubin",
                        "-inkey",
                        str(verification_key),
                        "-rawin",
                        "-in",
                        str(message),
                        "-sigfile",
                        str(signature),
                    ],
                    capture_output=True,
                )
                if completed.returncode != 0:
                    raise ValueError("signature invalid")
                verification = {
                    "verified": True,
                    "key_id": proof.get("key_id"),
                    "key_fingerprint_sha256": proof.get(
                        "key_fingerprint_sha256"
                    ),
                    "purpose": purpose,
                    "revocation_checked": True,
                    "trust_store_hash": inner_self.trust_store_hash,
                }
                return {
                    **verification,
                    "verification_receipt_hash": canonical_hash(verification),
                }

        self.public_verifier = PublicVerifier()
        self.issuer.receipt_verifier = self.public_verifier
        self.core.receipt_verifier = self.public_verifier

    def tearDown(self) -> None:
        self.conn.close()
        self.temp.cleanup()

    @staticmethod
    def operation(value: dict | None = None) -> dict:
        document = {
            "workspace_id": "ws_1",
            "project_id": "prj_1",
            "task_id": "task_1",
            "run_id": "run_1",
            "record_id": "exp_1",
            "idempotency_key": "idem_1",
            "created_at": "2026-08-12T00:00:00Z",
            **(value or {}),
        }
        return {
            "kind": "experiment",
            "record_id": "exp_1",
            "expected_version": None,
            "value": document,
        }

    @staticmethod
    def event() -> dict:
        return {
            "event_id": "evt_1",
            "event_type": "research_lab.domain.changed",
            "workspace_id": "ws_1",
            "project_id": "prj_1",
            "template_id": "research_lab",
            "occurred_at": "2026-08-12T00:00:00Z",
        }

    def _prepare_text_artifact(
        self,
        *,
        artifact_id: str = "artifact_text",
        content: bytes = b"# Verified paper\n",
        media_type: str = "text/markdown",
    ) -> tuple[CoreRefs, str]:
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        content_sha256 = hashlib.sha256(content).hexdigest()
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS artifacts(
                   artifact_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,
                   artifact_type TEXT,title TEXT,uri TEXT,summary TEXT,
                   content_hash TEXT,created_at TEXT
               )"""
        )
        self.conn.execute(
            """INSERT INTO artifacts(
                   artifact_id,task_id,run_id,artifact_type,title,uri,summary,
                   content_hash,created_at
               ) VALUES(?,?,?,'research_artifact','verified',NULL,NULL,?,?)""",
            (artifact_id, refs.task_id, refs.run_id, content_sha256, "2026-08-12T00:00:00Z"),
        )
        self.conn.commit()
        self.core.register_core_authority_record(
            authority="artifact",
            record_id=artifact_id,
            workspace_id=refs.workspace_id,
            project_id=refs.project_id,
            payload={
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "run_id": refs.run_id,
                "artifact_id": artifact_id,
                "sha256": content_sha256,
                "sha256_verified": True,
                "media_type": media_type,
            },
            created_at="2026-08-12T00:00:00Z",
        )
        return refs, content_sha256

    @staticmethod
    def _bdci_package() -> dict:
        files = {
            "paper/short-paper.md": "# Results\n",
            "paper/iclr-export.tex": "\\section{Results}\n",
            "evaluation/evaluate.py": "#!/usr/bin/env python3\nprint('ok')\n",
            "submission/input-output-manifest.json": '{"input_schema":{"x":"number"},"output_schema":{"y":"number"}}',
            "submission/reproducibility.json": '{"bundle_hash":"abc"}',
            "submission/claims.json": '[{"research_claim_id":"claim_1"}]',
        }
        entries = [
            {
                "path": path,
                "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                "size_bytes": len(content.encode("utf-8")),
            }
            for path, content in sorted(files.items())
        ]
        manifest = {
            "schema_version": "bdci-2026-submission/v1",
            "entries": entries,
            "required_outputs": [
                "short_paper", "iclr_export", "reproducibility_bundle",
                "evaluation_script", "input_output_manifest", "submission_package",
            ],
            "core_readback_receipt_hash": "3" * 64,
            "contains_raw_prompts_or_secrets": False,
            "total_size_bytes": sum(item["size_bytes"] for item in entries),
        }
        return {
            "package_hash": canonical_hash(manifest),
            "manifest": manifest,
            "files": files,
        }

    def test_verified_artifact_content_requires_caller_transaction_and_rolls_back(self) -> None:
        content = b"# Verified paper\n"
        refs, content_sha256 = self._prepare_text_artifact(content=content)
        with self.assertRaisesRegex(RuntimeError, "caller transaction"):
            self.core.register_verified_artifact_content(
                refs=refs,
                artifact_id="artifact_text",
                media_type="text/markdown",
                content=content,
                ingested_at="2026-08-12T00:01:00Z",
            )
        self.conn.execute("BEGIN")
        stored = self.core.register_verified_artifact_content(
            refs=refs,
            artifact_id="artifact_text",
            media_type="text/markdown",
            content=content,
            ingested_at="2026-08-12T00:01:00Z",
        )
        self.assertEqual(stored["content_sha256"], content_sha256)
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_artifact_content_v1"
            ).fetchone()[0],
            0,
        )

    def test_artifact_content_port_has_no_receipt_signing_authority(self) -> None:
        port = ResearchCoreAdapter.artifact_content_port(self.conn)
        self.assertFalse(hasattr(port, "issuer"))

    def test_verified_artifact_content_is_scoped_hashed_utf8_and_append_only(self) -> None:
        content = b"# Verified paper\n"
        refs, content_sha256 = self._prepare_text_artifact(content=content)
        self.conn.execute("BEGIN")
        self.core.register_verified_artifact_content(
            refs=refs,
            artifact_id="artifact_text",
            media_type="text/markdown",
            content=content,
            ingested_at="2026-08-12T00:01:00Z",
        )
        self.conn.commit()
        readback = self.core.read_verified_artifact_text(
            refs=refs,
            artifact_id="artifact_text",
            allowed_media_types=frozenset({"text/markdown"}),
        )
        self.assertEqual(
            readback,
            {
                "artifact_id": "artifact_text",
                "media_type": "text/markdown",
                "text": content.decode(),
                "content_sha256": content_sha256,
                "size_bytes": len(content),
            },
        )
        with self.assertRaisesRegex(ResearchError, "unexpected media"):
            self.core.read_verified_artifact_text(
                refs=refs,
                artifact_id="artifact_text",
                allowed_media_types=frozenset({"application/json"}),
            )
        foreign = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_other", "agent_1")
        with self.assertRaisesRegex(ResearchError, "unavailable"):
            self.core.read_verified_artifact_text(
                refs=foreign,
                artifact_id="artifact_text",
                allowed_media_types=frozenset({"text/markdown"}),
            )
        for statement in (
            "UPDATE template_core_research_artifact_content_v1 SET size_bytes=1",
            "DELETE FROM template_core_research_artifact_content_v1",
        ):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                self.conn.execute(statement)
        self.conn.rollback()

    def test_verified_artifact_content_rejects_invalid_bytes_secrets_and_immutability(self) -> None:
        content = b"# Verified paper\n"
        secret_fixture = b"token=" + b"sk-" + b"secret12345678"
        refs, _ = self._prepare_text_artifact(content=content)
        self.conn.execute("BEGIN")
        for invalid, message in (
            (b"\xff", "strict UTF-8"),
            (secret_fixture, "credential-shaped"),
        ):
            with self.assertRaisesRegex((ValueError, ResearchError), message):
                self.core.register_verified_artifact_content(
                    refs=refs,
                    artifact_id="artifact_text",
                    media_type="text/markdown",
                    content=invalid,
                    ingested_at="2026-08-12T00:01:00Z",
                )
        self.core.register_verified_artifact_content(
            refs=refs,
            artifact_id="artifact_text",
            media_type="text/markdown",
            content=content,
            ingested_at="2026-08-12T00:01:00Z",
        )
        with self.assertRaisesRegex(ValueError, "immutable"):
            self.core.register_verified_artifact_content(
                refs=refs,
                artifact_id="artifact_text",
                media_type="text/markdown",
                content=content,
                ingested_at="2026-08-12T00:02:00Z",
            )
        self.conn.rollback()

    def test_bdci_package_materialization_is_exact_scoped_and_caller_atomic(self) -> None:
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        package = self._bdci_package()
        kwargs = {
            "refs": refs,
            "request_hash": "1" * 64,
            "package": package,
            "source_reference_hash": "2" * 64,
            "evidence_chain_hash": "3" * 64,
            "materialized_at": "2026-08-12T00:02:00Z",
        }
        with self.assertRaisesRegex(RuntimeError, "caller transaction"):
            self.core.materialize_bdci_package(**kwargs)
        self.conn.execute("BEGIN")
        rolled_back = self.core.materialize_bdci_package(**kwargs)
        self.assertEqual((rolled_back["entry_count"], rolled_back["files"]), (6, package["files"]))
        self.assertEqual(rolled_back["entries"], package["manifest"]["entries"])
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        self.assertIsNone(
            self.core.read_bdci_package(refs=refs, request_hash="1" * 64)
        )
        self.conn.execute("BEGIN")
        committed = self.core.materialize_bdci_package(**kwargs)
        replay = self.core.materialize_bdci_package(**kwargs)
        self.assertEqual(replay, committed)
        self.conn.commit()
        self.assertEqual(
            self.core.read_bdci_package(refs=refs, request_hash="1" * 64),
            committed,
        )
        foreign = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_other", "agent_1")
        self.assertIsNone(
            self.core.read_bdci_package(refs=foreign, request_hash="1" * 64)
        )
        for table in (
            "template_core_research_bdci_packages_v1",
            "template_core_research_bdci_package_entries_v1",
        ):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                self.conn.execute(f"DELETE FROM {table}")
        self.conn.rollback()

    def test_bdci_package_rejects_manifest_or_entry_drift(self) -> None:
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        package = self._bdci_package()
        self.conn.execute("BEGIN")
        with self.assertRaisesRegex(ValueError, "exact six entries"):
            self.core.materialize_bdci_package(
                refs=refs,
                request_hash="1" * 64,
                package={**package, "files": {"paper/short-paper.md": "x"}},
                source_reference_hash="2" * 64,
                evidence_chain_hash="3" * 64,
                materialized_at="2026-08-12T00:02:00Z",
            )
        drifted_manifest = {**package["manifest"], "entries": []}
        with self.assertRaisesRegex(ValueError, "does not exactly bind"):
            self.core.materialize_bdci_package(
                refs=refs,
                request_hash="1" * 64,
                package={
                    **package,
                    "manifest": drifted_manifest,
                    "package_hash": canonical_hash(drifted_manifest),
                },
                source_reference_hash="2" * 64,
                evidence_chain_hash="3" * 64,
                materialized_at="2026-08-12T00:02:00Z",
            )
        for field, value in (
            ("total_size_bytes", 999999),
            ("contains_raw_prompts_or_secrets", True),
            ("required_outputs", []),
            ("core_readback_receipt_hash", "4" * 64),
        ):
            invalid_manifest = {**package["manifest"], field: value}
            with self.assertRaisesRegex(ValueError, "aggregate contract"):
                self.core.materialize_bdci_package(
                    refs=refs,
                    request_hash="1" * 64,
                    package={
                        **package,
                        "manifest": invalid_manifest,
                        "package_hash": canonical_hash(invalid_manifest),
                    },
                    source_reference_hash="2" * 64,
                    evidence_chain_hash="3" * 64,
                    materialized_at="2026-08-12T00:02:00Z",
                )
        self.conn.rollback()

    def test_record_and_outbox_commit_are_atomic_and_idempotent(self) -> None:
        first = self.core.transact_domain_records_and_events(
            namespace="research_lab",
            workspace_id="ws_1",
            operations=(self.operation(),),
            events=(self.event(),),
        )
        second = self.core.transact_domain_records_and_events(
            namespace="research_lab",
            workspace_id="ws_1",
            operations=(self.operation(),),
            events=(self.event(),),
        )
        self.assertEqual(first["records"][0]["payload"]["version"], 1)
        self.assertEqual(first["records"][0]["payload"]["authority"], "mis_core")
        self.assertTrue(first["records"][0]["payload"]["audit_id"].startswith("aud_tpl_"))
        verified = require_core_receipt(
            first["records"][0],
            trust=self.public_verifier,
            purpose="research.domain-record-commit/v1",
            bindings={
                "namespace": "research_lab",
                "workspace_id": "ws_1",
                "project_id": "prj_1",
                "kind": "experiment",
                "record_id": "exp_1",
                "committed": True,
                "value_hash": canonical_hash(self.operation()["value"]),
            },
        )
        self.assertEqual(verified["version"], 1)
        self.assertEqual(second["records"][0]["payload"]["version"], 1)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_domain_outbox_v1").fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_core_receipt_audit_v1").fetchone()[0],
            2,
        )
        with self.assertRaisesRegex(ValueError, "idempotency"):
            self.core.transact_domain_records_and_events(
                namespace="research_lab",
                workspace_id="ws_1",
                operations=(self.operation({"status": "changed"}),),
                events=(),
            )
        stored = self.core.get_domain_record(
            namespace="research_lab",
            kind="experiment",
            record_id="exp_1",
            workspace_id="ws_1",
            project_id="prj_1",
        )
        self.assertNotIn("status", stored)

    def test_initialize_migrates_legacy_operation_intents_without_false_commit(self) -> None:
        legacy = sqlite3.connect(":memory:")
        legacy.row_factory = sqlite3.Row
        try:
            legacy.executescript(
                """
                CREATE TABLE template_research_operations_v1 (
                  request_hash TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,
                  project_id TEXT NOT NULL,run_id TEXT NOT NULL,operation TEXT NOT NULL,
                  idempotency_key TEXT NOT NULL,request_json TEXT NOT NULL,
                  status TEXT NOT NULL CHECK(status IN ('prepared','committed','uncertain')),
                  result_json TEXT,prepared_at TEXT NOT NULL,committed_at TEXT,
                  UNIQUE(workspace_id,operation,idempotency_key)
                );
                INSERT INTO template_research_operations_v1 VALUES(
                  'legacy_hash','ws_1','prj_1','run_1','attempts/execute','legacy_idem',
                  '{}','prepared',NULL,'2026-08-12T00:00:00Z',NULL
                );
                """
            )
            adapter = ResearchCoreAdapter(legacy, issuer=self.issuer)
            adapter.initialize()
            row = legacy.execute(
                "SELECT status,owner_token,owner_lease_expires_at,receipt_json FROM template_research_operations_v1"
            ).fetchone()
            self.assertEqual(tuple(row), ("uncertain", None, None, None))
            columns = {
                item["name"]
                for item in legacy.execute(
                    "PRAGMA table_info(template_research_operations_v1)"
                ).fetchall()
            }
            self.assertTrue(
                {"owner_token", "owner_lease_expires_at", "receipt_json"}.issubset(columns)
            )
            adapter.initialize()
            self.assertEqual(
                legacy.execute(
                    "SELECT COUNT(*) FROM template_research_operations_v1"
                ).fetchone()[0],
                1,
            )
        finally:
            legacy.close()

    def test_initialize_backfills_legacy_memory_candidate_integrity_hashes(self) -> None:
        legacy = sqlite3.connect(":memory:")
        legacy.row_factory = sqlite3.Row
        try:
            legacy.executescript(
                """
                CREATE TABLE template_core_research_memory_candidates_v1 (
                  memory_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,
                  project_id TEXT NOT NULL,task_id TEXT NOT NULL,run_id TEXT NOT NULL,
                  actor_id TEXT NOT NULL,memory_type TEXT NOT NULL,
                  canonical_text TEXT NOT NULL,source_artifact_id TEXT NOT NULL,
                  source_artifact_sha256 TEXT NOT NULL,confidence REAL NOT NULL,
                  review_status TEXT NOT NULL,ttl_review_due_at TEXT NOT NULL,
                  idempotency_key TEXT NOT NULL,created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL,UNIQUE(workspace_id,idempotency_key)
                );
                INSERT INTO template_core_research_memory_candidates_v1 VALUES(
                  'memory_legacy','ws_1','prj_1','task_1','run_1','agent_1',
                  'artifact_summary','Verified legacy summary.','artifact_1',
                  'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                  0.75,'candidate','2027-01-01T00:00:00Z','memory_legacy_key',
                  '2026-08-12T00:00:00Z','2026-08-12T00:00:00Z'
                );
                """
            )
            adapter = ResearchCoreAdapter(legacy, issuer=self.issuer)
            adapter.initialize()
            observed = dict(legacy.execute(
                "SELECT * FROM template_core_research_memory_candidates_v1"
            ).fetchone())
            expected_text_hash = hashlib.sha256(
                observed["canonical_text"].encode("utf-8")
            ).hexdigest()
            self.assertEqual(observed["canonical_text_sha256"], expected_text_hash)
            unsigned = {
                key: observed[key]
                for key in observed
                if key != "value_hash"
            }
            self.assertEqual(observed["value_hash"], canonical_hash(unsigned))
            adapter.initialize()
            self.assertEqual(
                legacy.execute(
                    "SELECT COUNT(*) FROM template_core_research_memory_candidates_v1"
                ).fetchone()[0],
                1,
            )
        finally:
            legacy.close()

    def test_initialize_creates_one_truthful_legacy_snapshot_anchor(self) -> None:
        legacy = sqlite3.connect(":memory:")
        legacy.row_factory = sqlite3.Row
        try:
            value = {
                "workspace_id": "ws_legacy", "project_id": "prj_legacy",
                "job_attempt_id": "attempt:legacy", "state": "running",
            }
            legacy.executescript(
                """CREATE TABLE template_core_projects_v1(
                     workspace_id TEXT,project_id TEXT,status TEXT,created_at TEXT,
                     PRIMARY KEY(workspace_id,project_id));
                   CREATE TABLE template_domain_records_v1(
                     workspace_id TEXT,project_id TEXT,namespace TEXT,kind TEXT,
                     record_id TEXT,version INTEGER,value_json TEXT,value_hash TEXT,
                     idempotency_key TEXT,updated_at TEXT,
                     PRIMARY KEY(workspace_id,project_id,namespace,kind,record_id));
                   INSERT INTO template_core_projects_v1 VALUES(
                     'ws_legacy','prj_legacy','active','2026-08-12T00:00:00Z');"""
            )
            legacy.execute(
                """INSERT INTO template_domain_records_v1 VALUES(
                     'ws_legacy','prj_legacy','research_lab','job_attempt',
                     'attempt:legacy',7,?,?,NULL,'2026-08-12T00:07:00Z')""",
                (json.dumps(value, sort_keys=True, separators=(",", ":")), canonical_hash(value)),
            )
            adapter = ResearchCoreAdapter(legacy, issuer=self.issuer)
            adapter.initialize()
            row = legacy.execute(
                """SELECT version,anchor_type,value_json,value_hash,
                          previous_history_hash,audit_id,receipt_json
                   FROM template_domain_record_history_v1"""
            ).fetchone()
            self.assertEqual((row["version"], row["anchor_type"]), (7, "legacy_snapshot"))
            self.assertEqual(json.loads(row["value_json"]), value)
            self.assertEqual(row["value_hash"], canonical_hash(value))
            self.assertEqual(row["previous_history_hash"], "legacy_snapshot")
            self.assertIsNone(row["audit_id"])
            self.assertIsNone(row["receipt_json"])
            adapter.initialize()
            self.assertEqual(
                legacy.execute("SELECT COUNT(*) FROM template_domain_record_history_v1").fetchone()[0],
                1,
            )
        finally:
            legacy.close()

    def test_history_is_append_only_and_initialization_rejects_orphans(self) -> None:
        self.core.transact_domain_records_and_events(
            namespace="research_lab", workspace_id="ws_1",
            operations=(self.operation(),), events=(),
        )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
            self.conn.execute(
                "UPDATE template_domain_record_history_v1 SET value_hash=?",
                ("0" * 64,),
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
            self.conn.execute("DELETE FROM template_domain_record_history_v1")
        self.conn.execute("DROP TRIGGER trg_template_domain_record_history_no_update")
        self.conn.execute("DROP TRIGGER trg_template_domain_record_history_no_delete")
        self.conn.execute("DELETE FROM template_domain_records_v1")
        with self.assertRaisesRegex(ValueError, "orphan chain"):
            self.core.initialize()

    def test_historical_idempotency_replay_cannot_overwrite_newer_version(self) -> None:
        first_operation = self.operation({"status": "alpha", "idempotency_key": "idem_a"})
        second_operation = self.operation({"status": "beta", "idempotency_key": "idem_b"})
        second_operation["expected_version"] = 1
        first = self.core.transact_domain_records_and_events(
            namespace="research_lab",
            workspace_id="ws_1",
            operations=(first_operation,),
            events=(),
        )
        second = self.core.transact_domain_records_and_events(
            namespace="research_lab",
            workspace_id="ws_1",
            operations=(second_operation,),
            events=(),
        )
        replay = self.core.transact_domain_records_and_events(
            namespace="research_lab",
            workspace_id="ws_1",
            operations=(first_operation,),
            events=(),
        )
        self.assertEqual(first["records"][0], replay["records"][0])
        self.assertEqual(first["records"][0]["payload"]["version"], 1)
        self.assertEqual(second["records"][0]["payload"]["version"], 2)
        stored = self.core.get_domain_record(
            namespace="research_lab",
            kind="experiment",
            record_id="exp_1",
            workspace_id="ws_1",
            project_id="prj_1",
        )
        self.assertEqual((stored["status"], stored["version"]), ("beta", 2))
        history = self.conn.execute(
            """SELECT version,anchor_type,value_json,value_hash,
                      previous_history_hash,history_hash,audit_id,receipt_json,updated_at
               FROM template_domain_record_history_v1
               WHERE workspace_id='ws_1' AND project_id='prj_1'
                 AND namespace='research_lab' AND kind='experiment'
                 AND record_id='exp_1' ORDER BY version"""
        ).fetchall()
        self.assertEqual([row["version"] for row in history], [1, 2])
        self.assertEqual([row["anchor_type"] for row in history], ["genesis", "revision"])
        self.assertEqual(history[0]["previous_history_hash"], "genesis")
        self.assertEqual(history[1]["previous_history_hash"], history[0]["history_hash"])
        for row in history:
            expected = canonical_hash({
                "workspace_id": "ws_1",
                "project_id": "prj_1",
                "namespace": "research_lab",
                "kind": "experiment",
                "record_id": "exp_1",
                "version": row["version"],
                "anchor_type": row["anchor_type"],
                "value_json": row["value_json"],
                "value_hash": row["value_hash"],
                "previous_history_hash": row["previous_history_hash"],
                "updated_at": row["updated_at"],
            })
            self.assertEqual(row["history_hash"], expected)
            receipt = json.loads(row["receipt_json"])
            self.assertEqual(receipt["payload"]["audit_id"], row["audit_id"])
            self.assertEqual(receipt["payload"]["history_hash"], row["history_hash"])

    def test_repository_multi_version_flow_writes_one_contiguous_history_row_per_version(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE tasks(task_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL);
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
            INSERT INTO tasks VALUES('task_1','ws_1');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO agent_plans VALUES('plan_1','ws_1','task_1','run_1','agent_1','approved');
            INSERT INTO runs VALUES('run_1','ws_1','task_1','agent_1','plan_1','running');
            """
        )
        repository = ResearchRepository(self.core, self.public_verifier)
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        first = repository.put(
            kind="job_attempt", record_id="attempt:history", refs=refs,
            value={
                "job_attempt_id": "attempt:history", "state": "prepared",
                "created_at": "2026-08-12T00:00:00Z", "idempotency_key": "history-1",
            },
        )
        second = repository.put(
            kind="job_attempt", record_id="attempt:history", refs=refs,
            expected_version=1,
            value={
                **dict(first), "state": "running",
                "updated_at": "2026-08-12T00:01:00Z", "idempotency_key": "history-2",
            },
        )
        replay = repository.put(
            kind="job_attempt", record_id="attempt:history", refs=refs,
            expected_version=1,
            value={
                **dict(first), "state": "running",
                "updated_at": "2026-08-12T00:01:00Z", "idempotency_key": "history-2",
            },
        )
        self.assertEqual((first["version"], second["version"], replay["version"]), (1, 2, 2))
        rows = self.conn.execute(
            """SELECT version,previous_history_hash,history_hash
               FROM template_domain_record_history_v1
               WHERE workspace_id='ws_1' AND project_id='prj_1'
                 AND namespace='research_lab' AND kind='job_attempt'
                 AND record_id='attempt:history' ORDER BY version"""
        ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(tuple(rows[0])[:2], (1, "genesis"))
        self.assertEqual(rows[1]["previous_history_hash"], rows[0]["history_hash"])

    def test_core_legacy_research_projection_is_scoped_bounded_and_fail_closed(self) -> None:
        self.assertEqual(
            self.core.load_legacy_research_records(workspace_id="ws_1"),
            {"schema_state": "absent", "records": ()},
        )
        self.conn.execute(
            "CREATE TABLE research_experiments(experiment_id TEXT,workspace_id TEXT,name TEXT)"
        )
        with self.assertRaisesRegex(ResearchError, "partially"):
            self.core.load_legacy_research_records(workspace_id="ws_1")
        self.conn.executescript(
            """
            CREATE TABLE research_trials(
              trial_id TEXT,experiment_id TEXT,workspace_id TEXT,params_json TEXT
            );
            CREATE TABLE research_attempts(
              attempt_id TEXT,experiment_id TEXT,trial_id TEXT,workspace_id TEXT,
              run_id TEXT
            );
            CREATE TABLE research_metrics(
              metric_id TEXT,experiment_id TEXT,trial_id TEXT,attempt_id TEXT,
              workspace_id TEXT,value REAL
            );
            CREATE TABLE artifacts(
              artifact_id TEXT,run_id TEXT,artifact_type TEXT,content_hash TEXT
            );
            INSERT INTO research_experiments VALUES('exp_1','ws_1','private');
            INSERT INTO research_experiments VALUES('exp_other','ws_other','foreign');
            INSERT INTO research_trials VALUES('trial_1','exp_1','ws_1','{}');
            INSERT INTO research_attempts VALUES('attempt_1','exp_1','trial_1','ws_1','run_1');
            INSERT INTO research_metrics VALUES('metric_1','exp_1','trial_1','attempt_1','ws_1',1.0);
            INSERT INTO artifacts VALUES('artifact_1','run_1','research_artifact','abc');
            INSERT INTO artifacts VALUES('artifact_other','run_1','other','def');
            """
        )
        observed = self.core.load_legacy_research_records(workspace_id="ws_1")
        self.assertEqual(observed["schema_state"], "ready")
        self.assertEqual(
            [(item["kind"], item["id"]) for item in observed["records"]],
            [
                ("experiment", "exp_1"), ("trial", "trial_1"),
                ("attempt", "attempt_1"), ("metric", "metric_1"),
                ("artifact", "artifact_1"),
            ],
        )
        self.assertNotIn("exp_other", repr(observed))
        self.conn.execute(
            """WITH RECURSIVE numbers(value) AS (
                   SELECT 1 UNION ALL SELECT value + 1 FROM numbers WHERE value < 10001
               )
               INSERT INTO research_experiments(experiment_id,workspace_id,name)
               SELECT printf('exp_limit_%05d',value),'ws_limit','bounded' FROM numbers"""
        )
        with self.assertRaisesRegex(ResearchError, "bounded dry-run limit"):
            self.core.load_legacy_research_records(workspace_id="ws_limit")
        self.conn.execute("ALTER TABLE research_metrics RENAME TO research_metrics_valid")
        self.conn.execute("CREATE TABLE research_metrics(metric_id TEXT)")
        with self.assertRaisesRegex(ResearchError, "lacks required columns"):
            self.core.load_legacy_research_records(workspace_id="ws_1")

    def test_core_migration_backup_apply_and_archive_restore_are_durable(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE tasks(
              task_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,status TEXT
            );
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
            CREATE TABLE approvals(
              approval_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,tool_call_id TEXT,
              requested_by_agent_id TEXT,approver_user_id TEXT,decision TEXT,reason TEXT,
              subject_type TEXT,subject_id TEXT,subject_hash TEXT,expires_at TEXT,
              created_at TEXT,decided_at TEXT
            );
            CREATE TABLE prepared_actions(
              action_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,run_id TEXT,
              tool_call_id TEXT,approval_id TEXT,requested_by_agent_id TEXT,
              action_type TEXT,normalized_args_json TEXT,target_resource TEXT,
              risk_level TEXT,policy_version TEXT,checkpoint_json TEXT,
              action_hash TEXT,idempotency_key TEXT,status TEXT,
              provider_side_effect_id TEXT,result_summary TEXT,created_at TEXT,
              approved_at TEXT,consumed_at TEXT,expires_at TEXT
            );
            CREATE TABLE prepared_action_execution_leases(
              lease_id TEXT PRIMARY KEY,action_id TEXT UNIQUE,workspace_id TEXT,
              requested_by_agent_id TEXT,action_hash TEXT,status TEXT,
              started_at TEXT,expires_at TEXT,completed_at TEXT,failure_reason TEXT
            );
            CREATE TABLE research_experiments(
              experiment_id TEXT,workspace_id TEXT,name TEXT,stage TEXT,status TEXT,
              protocol_hash TEXT,created_at TEXT,updated_at TEXT
            );
            CREATE TABLE research_trials(
              trial_id TEXT,experiment_id TEXT,workspace_id TEXT,status TEXT,
              params_json TEXT,created_at TEXT,updated_at TEXT
            );
            CREATE TABLE research_attempts(
              attempt_id TEXT,experiment_id TEXT,trial_id TEXT,workspace_id TEXT,
              attempt_number INTEGER,status TEXT,run_id TEXT,created_at TEXT,
              updated_at TEXT
            );
            CREATE TABLE research_metrics(
              metric_id TEXT,experiment_id TEXT,trial_id TEXT,attempt_id TEXT,
              workspace_id TEXT,name TEXT,value REAL,step INTEGER,recorded_at TEXT
            );
            CREATE TABLE artifacts(
              artifact_id TEXT,task_id TEXT,run_id TEXT,artifact_type TEXT,
              title TEXT,uri TEXT,summary TEXT,content_hash TEXT,created_at TEXT
            );
            INSERT INTO tasks VALUES('task_1','ws_1','running');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO users VALUES('reviewer_1');
            INSERT INTO agent_plans VALUES(
              'plan_1','ws_1','task_1','run_1','agent_1','approved'
            );
            INSERT INTO runs VALUES(
              'run_1','ws_1','task_1','agent_1','plan_1','running'
            );
            INSERT INTO research_experiments VALUES(
              'exp_legacy','ws_1','Legacy','pilot','completed',NULL,
              '2026-08-01T00:00:00Z','2026-08-01T00:01:00Z'
            );
            INSERT INTO research_trials VALUES(
              'trial_legacy','exp_legacy','ws_1','completed','{"seed":7}',
              '2026-08-01T00:00:00Z','2026-08-01T00:01:00Z'
            );
            INSERT INTO research_attempts VALUES(
              'attempt_legacy','exp_legacy','trial_legacy','ws_1',1,
              'completed','legacy_run_1','2026-08-01T00:00:00Z',
              '2026-08-01T00:01:00Z'
            );
            INSERT INTO research_metrics VALUES(
              'metric_legacy','exp_legacy','trial_legacy','attempt_legacy',
              'ws_1','accuracy',0.9,1,'2026-08-01T00:01:00Z'
            );
            INSERT INTO artifacts VALUES(
              'artifact_legacy','task_1','legacy_run_1','research_artifact',
              'legacy','artifact://legacy','legacy summary',
              'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
              '2026-08-01T00:01:00Z'
            );
            """
        )
        refs = CoreRefs(
            "ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1",
        )
        apply_hash = canonical_hash({"operation": "migration/apply", "key": "one"})
        restore_hash = canonical_hash({"operation": "migration/restore", "key": "one"})

        def approve(tool_id: str, request_hash: str, suffix: str) -> tuple[str, str]:
            action = {
                "action_id": f"pa_migration_{suffix}",
                "workspace_id": refs.workspace_id,
                "task_id": refs.task_id,
                "run_id": refs.run_id,
                "tool_call_id": None,
                "approval_id": f"apr_migration_{suffix}",
                "requested_by_agent_id": refs.actor_id,
                "action_type": tool_id,
                "normalized_args_json": json.dumps(
                    {"project_id": refs.project_id, "request_hash": request_hash,
                     "tool_id": tool_id}, sort_keys=True,
                ),
                "target_resource": "research_lab://migration",
                "risk_level": "high",
                "policy_version": "approval-wall-v1",
                "checkpoint_json": "{}",
                "action_hash": "",
                "idempotency_key": f"migration:{suffix}",
                "status": "approved",
                "provider_side_effect_id": None,
                "result_summary": None,
                "created_at": "2026-08-12T00:00:00Z",
                "approved_at": "2026-08-12T00:01:00Z",
                "consumed_at": None,
                "expires_at": "2099-08-12T00:00:00Z",
            }
            action["action_hash"] = prepared_action_hash(action)
            columns = tuple(action)
            self.conn.execute(
                f"INSERT INTO prepared_actions({','.join(columns)}) "
                f"VALUES({','.join('?' for _ in columns)})",
                tuple(action[column] for column in columns),
            )
            self.conn.execute(
                """INSERT INTO approvals(
                       approval_id,task_id,run_id,tool_call_id,
                       requested_by_agent_id,approver_user_id,decision,reason,
                       subject_type,subject_id,subject_hash,expires_at,created_at,
                       decided_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    action["approval_id"], refs.task_id, refs.run_id, None,
                    refs.actor_id, "reviewer_1", "approved", "migration",
                    "prepared_action", action["action_id"],
                    action["action_hash"], action["expires_at"],
                    action["created_at"], action["approved_at"],
                ),
            )
            return action["action_id"], action["approval_id"]

        apply_action, apply_approval = approve(
            "research_lab.tool.migration_apply", apply_hash, "apply",
        )
        restore_action, restore_approval = approve(
            "research_lab.tool.migration_restore", restore_hash, "restore",
        )
        self.conn.commit()
        migration_ids = self.core._research_migration_ids()
        with self.assertRaisesRegex(ResearchError, "missing"):
            self.core.create_research_migration_backup_once(
                refs=refs, target_version="1.0.0",
                migration_ids=migration_ids,
                prepared_action_id="pa_missing",
                approval_id="apr_missing", request_hash="f" * 64,
            )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_migration_backups_v1"
            ).fetchone()[0],
            0,
        )
        self.conn.execute("BEGIN")
        with self.assertRaisesRegex(ResearchError, "top-level"):
            self.core.create_research_migration_backup_once(
                refs=refs, target_version="1.0.0",
                migration_ids=migration_ids,
                prepared_action_id=apply_action,
                approval_id=apply_approval, request_hash=apply_hash,
            )
        self.conn.rollback()
        backup = self.core.create_research_migration_backup_once(
            refs=refs, target_version="1.0.0", migration_ids=migration_ids,
            prepared_action_id=apply_action, approval_id=apply_approval,
            request_hash=apply_hash,
        )
        self.assertEqual(
            self.core.create_research_migration_backup_once(
                refs=refs, target_version="1.0.0", migration_ids=migration_ids,
                prepared_action_id=apply_action, approval_id=apply_approval,
                request_hash=apply_hash,
            )["receipt_hash"],
            backup["receipt_hash"],
        )
        applied = self.core.apply_research_migration_once(
            refs=refs, target_version="1.0.0", migration_ids=migration_ids,
            backup_receipt_id=backup["backup_receipt_id"],
            prepared_action_id=apply_action, approval_id=apply_approval,
            request_hash=apply_hash,
        )
        self.assertTrue(applied["committed"])
        self.assertEqual(applied["record_count"], 5)
        self.assertEqual(
            self.core.find_research_migration_by_request_hash(
                refs=refs, request_hash=apply_hash,
            )["receipt_hash"],
            applied["receipt_hash"],
        )
        self.conn.execute(
            """UPDATE research_experiments SET name='drifted'
               WHERE experiment_id='exp_legacy'"""
        )
        self.assertEqual(
            self.core.apply_research_migration_once(
                refs=refs, target_version="1.0.0",
                migration_ids=migration_ids,
                backup_receipt_id=backup["backup_receipt_id"],
                prepared_action_id=apply_action,
                approval_id=apply_approval, request_hash=apply_hash,
            )["receipt_hash"],
            applied["receipt_hash"],
        )
        self.conn.execute(
            """UPDATE research_experiments SET name='Legacy'
               WHERE experiment_id='exp_legacy'"""
        )
        for kind, record_id in (
            ("experiment", "exp_legacy"),
            ("trial", "trial_legacy"),
            ("job_attempt", "attempt_legacy"),
            ("metric_snapshot", "metric_legacy"),
            ("research_artifact", "artifact_legacy"),
        ):
            observed = self.core.get_domain_record(
                namespace="research_lab", kind=kind, record_id=record_id,
                workspace_id=refs.workspace_id, project_id=refs.project_id,
            )
            self.assertTrue(observed["legacy_read_only"])
            self.assertFalse(observed["archived"])
        self.conn.execute("SAVEPOINT migration_post_apply_revision")
        experiment = self.core.get_domain_record(
            namespace="research_lab", kind="experiment",
            record_id="exp_legacy", workspace_id=refs.workspace_id,
            project_id=refs.project_id,
        )
        self.core.transact_domain_records_and_events(
            namespace="research_lab", workspace_id=refs.workspace_id,
            operations=({
                "kind": "experiment", "record_id": "exp_legacy",
                "expected_version": int(experiment["version"]),
                "value": {
                    **dict(experiment), "name": "post migration edit",
                    "updated_at": "2026-08-12T00:02:00Z",
                    "idempotency_key": "post-migration-edit",
                },
            },), events=(),
        )
        with self.assertRaisesRegex(ResearchError, "changed after apply"):
            self.core.restore_research_migration_once(
                refs=refs,
                migration_transaction_id=applied["migration_transaction_id"],
                backup_receipt_id=backup["backup_receipt_id"], mode="restore",
                prepared_action_id=restore_action, approval_id=restore_approval,
                request_hash=restore_hash,
            )
        self.conn.execute("ROLLBACK TO SAVEPOINT migration_post_apply_revision")
        self.conn.execute("RELEASE SAVEPOINT migration_post_apply_revision")
        restored = self.core.restore_research_migration_once(
            refs=refs,
            migration_transaction_id=applied["migration_transaction_id"],
            backup_receipt_id=backup["backup_receipt_id"], mode="restore",
            prepared_action_id=restore_action, approval_id=restore_approval,
            request_hash=restore_hash,
        )
        self.assertTrue(restored["restored"])
        self.assertFalse(restored["delete_v1_records"])
        self.assertEqual(
            self.core.find_research_migration_restore_by_request_hash(
                refs=refs, request_hash=restore_hash,
            )["receipt_hash"],
            restored["receipt_hash"],
        )
        with self.assertRaisesRegex(ResearchError, "replay changed"):
            self.core.restore_research_migration_once(
                refs=refs,
                migration_transaction_id=applied["migration_transaction_id"],
                backup_receipt_id=backup["backup_receipt_id"], mode="rollback",
                prepared_action_id=restore_action,
                approval_id=restore_approval, request_hash=restore_hash,
            )
        self.assertEqual(
            self.core.list_domain_records(
                namespace="research_lab", kind="experiment",
                workspace_id=refs.workspace_id, project_id=refs.project_id,
                filters={},
            ),
            (),
        )
        archived = self.core.get_domain_record(
            namespace="research_lab", kind="experiment", record_id="exp_legacy",
            workspace_id=refs.workspace_id, project_id=refs.project_id,
        )
        self.assertTrue(archived["archived"])
        self.assertEqual(
            len(self.core.list_domain_records(
                namespace="research_lab", kind="experiment",
                workspace_id=refs.workspace_id, project_id=refs.project_id,
                filters={"archived": True},
            )),
            1,
        )
        history_count = self.conn.execute(
            """SELECT COUNT(*) FROM template_domain_record_history_v1
               WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                 AND kind='experiment' AND record_id='exp_legacy'""",
            (refs.workspace_id, refs.project_id),
        ).fetchone()[0]
        self.assertEqual(history_count, 2)

    def test_core_transaction_rejects_inner_scope_drift(self) -> None:
        with self.assertRaisesRegex(ValueError, "record scope"):
            self.core.transact_domain_records_and_events(
                namespace="research_lab",
                workspace_id="ws_1",
                operations=(self.operation({"workspace_id": "ws_other"}),),
                events=(),
            )
        with self.assertRaisesRegex(ValueError, "event scope"):
            self.core.transact_domain_records_and_events(
                namespace="research_lab",
                workspace_id="ws_1",
                operations=(self.operation(),),
                events=({**self.event(), "template_id": "career"},),
            )

    def test_domain_readback_rejects_stored_hash_mismatch(self) -> None:
        self.core.transact_domain_records_and_events(
            namespace="research_lab",
            workspace_id="ws_1",
            operations=(self.operation(),),
            events=(),
        )
        self.conn.execute(
            """UPDATE template_domain_records_v1 SET value_json='{}'
               WHERE workspace_id='ws_1' AND project_id='prj_1'
                 AND namespace='research_lab' AND kind='experiment' AND record_id='exp_1'"""
        )
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, "stored hash"):
            self.core.get_domain_record(
                namespace="research_lab",
                kind="experiment",
                record_id="exp_1",
                workspace_id="ws_1",
                project_id="prj_1",
            )
        with self.assertRaisesRegex(ValueError, "stored hash"):
            self.core.list_domain_records(
                namespace="research_lab",
                kind="experiment",
                workspace_id="ws_1",
                project_id="prj_1",
                filters={},
            )

    def test_receipt_failure_rolls_back_record_and_event(self) -> None:
        self.issuer.allowed_purposes = frozenset({"research.domain-record-commit.v1"})
        with self.assertRaisesRegex(ValueError, "not authorized"):
            self.core.transact_domain_records_and_events(
                namespace="research_lab",
                workspace_id="ws_1",
                operations=(self.operation(),),
                events=(self.event(),),
            )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_domain_records_v1").fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_domain_outbox_v1").fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_domain_record_history_v1").fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_core_receipt_audit_v1").fetchone()[0],
            0,
        )

    def test_reference_graph_requires_exact_workspace_task_plan_run_and_actor(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE tasks(task_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL);
            CREATE TABLE agents(agent_id TEXT PRIMARY KEY);
            CREATE TABLE users(user_id TEXT PRIMARY KEY);
            CREATE TABLE human_accounts(
              account_id TEXT PRIMARY KEY,workspace_id TEXT,status TEXT
            );
            CREATE TABLE agent_plans(
              plan_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,run_id TEXT,
              agent_id TEXT,status TEXT
            );
            CREATE TABLE runs(
              run_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,agent_id TEXT,
              agent_plan_id TEXT,status TEXT
            );
            INSERT INTO tasks VALUES('task_1','ws_1');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO agents VALUES('agent_2');
            INSERT INTO human_accounts VALUES('husr_1','ws_1','active');
            INSERT INTO human_accounts VALUES('husr_disabled','ws_1','disabled');
            INSERT INTO agent_plans VALUES('plan_1','ws_1','task_1','run_1','agent_1','approved');
            INSERT INTO runs VALUES('run_1','ws_1','task_1','agent_1','plan_1','running');
            """
        )
        references = {
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
            "actor_id": "agent_1",
        }
        self.core.assert_core_references(workspace_id="ws_1", references=references)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.core.assert_core_references(
                workspace_id="other", references=references
            )
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.core.assert_core_references(
                workspace_id="ws_1", references={**references, "actor_id": "agent_2"}
            )
        self.core.assert_core_references(
            workspace_id="ws_1", references={**references, "actor_id": "husr_1"}
        )
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.core.assert_core_references(
                workspace_id="ws_1",
                references={**references, "actor_id": "husr_disabled"},
            )

    def test_real_repository_core_authority_and_attempt_admission_ports(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE tasks(task_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL);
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
            INSERT INTO tasks VALUES('task_1','ws_1');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO agent_plans VALUES('plan_1','ws_1','task_1','run_1','agent_1','approved');
            INSERT INTO runs VALUES('run_1','ws_1','task_1','agent_1','plan_1','running');
            """
        )
        self.core.register_core_authority_record(
            authority="artifact",
            record_id="artifact_1",
            workspace_id="ws_1",
            project_id="prj_1",
            payload={
                "workspace_id": "ws_1",
                "project_id": "prj_1",
                "artifact_id": "artifact_1",
                "run_id": "run_1",
                "sha256": "a" * 64,
                "sha256_verified": True,
            },
            created_at="2026-08-12T00:00:00Z",
        )
        self.core.register_core_authority_record(
            authority="permission",
            record_id="perm_read_1",
            workspace_id="ws_1",
            project_id="prj_1",
            payload={
                "workspace_id": "ws_1",
                "project_id": "prj_1",
                "permission_id": "perm_read_1",
                "template_id": "research_lab",
                "actor_id": "agent_1",
                "action": "research_lab.permission.read",
                "scope": "template",
                "scope_id": "research_lab",
                "decision": "allow",
            },
            created_at="2026-08-12T00:00:00Z",
        )
        self.core.configure_research_compute_target(
            workspace_id="ws_1",
            project_id="prj_1",
            compute_target_id="local_cpu",
            executor="local",
            budget_allowed=True,
            concurrency_allowed=True,
            retry_allowed=True,
            approval_satisfied=True,
            max_attempt_number=2,
            configured_at="2026-08-12T00:00:00Z",
        )
        repository = ResearchRepository(self.core, self.public_verifier)
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        permission = self.core.authorize_research_action(
            action="research_lab.permission.read", refs=refs
        )
        verified_permission = require_core_receipt(
            permission,
            trust=self.public_verifier,
            purpose="research.permission-decision/v1",
            bindings={
                "workspace_id": "ws_1",
                "project_id": "prj_1",
                "task_id": "task_1",
                "plan_id": "plan_1",
                "run_id": "run_1",
                "actor_id": "agent_1",
                "template_id": "research_lab",
                "action": "research_lab.permission.read",
                "decision": "allow",
            },
        )
        self.assertEqual(verified_permission["permission_id"], "perm_read_1")
        with self.assertRaisesRegex(PermissionError, "missing"):
            self.core.authorize_research_action(
                action="research_lab.permission.experiment.write", refs=refs
            )
        artifact = repository.require_core(
            authority="artifact", record_id="artifact_1", refs=refs
        )
        self.assertEqual(artifact["sha256"], "a" * 64)
        admission = repository.admit_attempt(
            refs=refs,
            executor="local",
            compute_target_id="local_cpu",
            trial_id="trial_1",
            attempt_number=2,
        )
        self.assertEqual(admission["decision"], "allow")
        self.assertEqual(
            admission,
            repository.admit_attempt(
                refs=refs,
                executor="local",
                compute_target_id="local_cpu",
                trial_id="trial_1",
                attempt_number=2,
            ),
        )
        self.conn.execute("UPDATE runs SET status='completed' WHERE run_id='run_1'")
        with self.assertRaisesRegex(ResearchError, "no longer satisfies"):
            repository.admit_attempt(
                refs=refs, executor="local", compute_target_id="local_cpu",
                trial_id="trial_1", attempt_number=2,
            )
        self.conn.execute("UPDATE runs SET status='running' WHERE run_id='run_1'")
        with self.assertRaisesRegex(ResearchError, "admission denied"):
            repository.admit_attempt(
                refs=refs, executor="local", compute_target_id="local_cpu",
                trial_id="trial_1", attempt_number=3,
            )
        denied = self.core.authorize_research_attempt(
            workspace_id="ws_1", project_id="prj_1", task_id="task_1",
            run_id="run_1", executor="ssh", compute_target_id="missing_target",
            trial_id="trial_2", attempt_number=1,
        )
        replayed_denied = self.core.authorize_research_attempt(
            workspace_id="ws_1", project_id="prj_1", task_id="task_1",
            run_id="run_1", executor="ssh", compute_target_id="missing_target",
            trial_id="trial_2", attempt_number=1,
        )
        self.assertEqual(denied, replayed_denied)
        self.assertEqual(denied["payload"]["decision"], "deny")
        self.core.configure_research_compute_target(
            workspace_id="ws_1", project_id="prj_1",
            compute_target_id="missing_target", executor="ssh",
            budget_allowed=True, concurrency_allowed=True, retry_allowed=True,
            approval_satisfied=True, max_attempt_number=2,
            configured_at="2026-08-12T00:05:00Z",
        )
        refreshed = self.core.authorize_research_attempt(
            workspace_id="ws_1", project_id="prj_1", task_id="task_1",
            run_id="run_1", executor="ssh", compute_target_id="missing_target",
            trial_id="trial_2", attempt_number=1,
        )
        self.assertEqual(refreshed["payload"]["decision"], "allow")
        self.assertNotEqual(refreshed["receipt_hash"], denied["receipt_hash"])
        self.conn.execute(
            """UPDATE template_core_research_authority_v1 SET payload_json='{}'
               WHERE authority_kind='artifact' AND record_id='artifact_1'"""
        )
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, "stored hash"):
            repository.require_core(
                authority="artifact", record_id="artifact_1", refs=refs
            )

    def _stage_attempt_execution_fixture(self):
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
            CREATE TABLE approvals(
              approval_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,tool_call_id TEXT,
              requested_by_agent_id TEXT,approver_user_id TEXT,decision TEXT,reason TEXT,
              subject_type TEXT,subject_id TEXT,subject_hash TEXT,expires_at TEXT,
              created_at TEXT,decided_at TEXT
            );
            CREATE TABLE prepared_actions(
              action_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,run_id TEXT,
              tool_call_id TEXT,approval_id TEXT,requested_by_agent_id TEXT,
              action_type TEXT,normalized_args_json TEXT,target_resource TEXT,
              risk_level TEXT,policy_version TEXT,checkpoint_json TEXT,
              action_hash TEXT,idempotency_key TEXT,status TEXT,
              provider_side_effect_id TEXT,result_summary TEXT,created_at TEXT,
              approved_at TEXT,consumed_at TEXT,expires_at TEXT
            );
            CREATE TABLE prepared_action_execution_leases(
              lease_id TEXT PRIMARY KEY,action_id TEXT UNIQUE,workspace_id TEXT,
              requested_by_agent_id TEXT,action_hash TEXT,status TEXT,
              started_at TEXT,expires_at TEXT,completed_at TEXT,failure_reason TEXT
            );
            INSERT INTO tasks VALUES('task_1','ws_1','running');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO users VALUES('reviewer_1');
            INSERT INTO agent_plans VALUES(
              'plan_1','ws_1','task_1','run_1','agent_1','approved'
            );
            INSERT INTO runs VALUES(
              'run_1','ws_1','task_1','agent_1','plan_1','running'
            );
            """
        )
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        body = {
            "idempotency_key": "execute:one",
            "requested_at": "2026-08-12T00:02:00Z",
            "attempt_id": "attempt:one",
            "prepared_action_id": "action:execute",
            "approval_id": "approval:execute",
        }
        request = {
            "operation": "attempts/execute",
            **{field: getattr(refs, field) for field in refs.__dataclass_fields__},
            "body": body,
        }
        request_hash = canonical_hash(request)
        action = {
            "action_id": body["prepared_action_id"], "workspace_id": "ws_1",
            "task_id": "task_1", "run_id": "run_1", "tool_call_id": None,
            "approval_id": body["approval_id"], "requested_by_agent_id": "agent_1",
            "action_type": "research_lab.tool.ssh_execute",
            "normalized_args_json": json.dumps({
                "project_id": "prj_1", "request_hash": request_hash,
                "tool_id": "research_lab.tool.ssh_execute",
            }, sort_keys=True),
            "target_resource": "ssh://target:one", "risk_level": "high",
            "policy_version": "approval-wall-v1", "checkpoint_json": "{}",
            "action_hash": "", "idempotency_key": "execute:one",
            "status": "approved", "provider_side_effect_id": None,
            "result_summary": None, "created_at": "2026-08-12T00:00:00Z",
            "approved_at": "2026-08-12T00:01:00Z", "consumed_at": None,
            "expires_at": "2099-08-12T00:00:00Z",
        }
        action["action_hash"] = prepared_action_hash(action)
        self.conn.execute(
            f"INSERT INTO prepared_actions({','.join(action)}) VALUES({','.join('?' for _ in action)})",
            tuple(action.values()),
        )
        self.conn.execute(
            """INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (body["approval_id"], "task_1", "run_1", None, "agent_1", "reviewer_1",
             "approved", "exact remote execution", "prepared_action",
             body["prepared_action_id"], action["action_hash"], action["expires_at"],
             action["created_at"], action["approved_at"]),
        )
        self.core.configure_research_compute_target(
            workspace_id="ws_1", project_id="prj_1", compute_target_id="target:one",
            executor="ssh", budget_allowed=True, concurrency_allowed=True,
            retry_allowed=True, approval_satisfied=True, max_attempt_number=2,
            configured_at="2026-08-12T00:00:00Z",
        )
        admission = self.core.authorize_research_attempt(
            workspace_id="ws_1", project_id="prj_1", task_id="task_1",
            run_id="run_1", executor="ssh", compute_target_id="target:one",
            trial_id="trial:one", attempt_number=1,
        )
        self.core.transact_domain_records_and_events(
            namespace="research_lab", workspace_id="ws_1",
            operations=(
                {"kind": "trial", "record_id": "trial:one", "value": {
                    "trial_id": "trial:one", "state": "running",
                    "active_attempt_id": "attempt:one", "attempt_count": 1,
                    "workspace_id": "ws_1", "project_id": "prj_1",
                    "task_id": "task_1", "run_id": "run_1",
                    "created_at": "2026-08-12T00:00:00Z",
                    "idempotency_key": "trial:one",
                }},
                {"kind": "job_attempt", "record_id": "attempt:one", "value": {
                    "job_attempt_id": "attempt:one", "trial_id": "trial:one",
                    "attempt_number": 1, "executor": "ssh",
                    "compute_target_id": "target:one", "state": "prepared",
                    "admission_receipt_hash": admission["receipt_hash"],
                    "workspace_id": "ws_1", "project_id": "prj_1",
                    "task_id": "task_1", "run_id": "run_1",
                    "created_at": "2026-08-12T00:00:00Z",
                    "idempotency_key": "attempt:one",
                }},
            ), events=(),
        )
        self.conn.execute(
            """INSERT INTO template_research_operations_v1(
                   request_hash,workspace_id,project_id,run_id,operation,
                   idempotency_key,request_json,status,prepared_at
               ) VALUES(?,?,?,?,?,?,?,'executing',?)""",
            (request_hash, "ws_1", "prj_1", "run_1", "attempts/execute",
             body["idempotency_key"], json.dumps(request, sort_keys=True,
             separators=(",", ":")), body["requested_at"]),
        )
        self.conn.commit()
        launch_authority = self.core.prepare_attempt_dispatch_once(
            refs=refs, operation_request_hash=request_hash,
            attempt_id=body["attempt_id"],
            gateway_audience="research_execution_gateway",
            gateway_origin_hash="e" * 64,
            gateway_signer_key_id="local-supervisor-test",
            gateway_signer_fingerprint=self.supervisor_issuer.public_key_fingerprint,
        )
        authorization = launch_authority["authorization_receipt"]
        dispatch_payload = {
            "schema_version": "research-execution-dispatch/v1",
            "operation_request_hash": request_hash,
            **{field: getattr(refs, field) for field in refs.__dataclass_fields__},
            **body, "dispatch_id": "dispatch:one", "execution_id": "execution:one",
            "executor": "ssh", "compute_target_id": "target:one",
            "dispatch_state": "accepted", "dispatched_at": "2026-08-12T00:02:01Z",
            "authorization_receipt_hash": authorization["receipt_hash"],
            "launch_spec_hash": launch_authority["launch_spec_hash"],
            "dispatch_authorization_receipt_hash": launch_authority[
                "dispatch_authorization_receipt"
            ]["receipt_hash"],
            "authority": "research_execution_gateway", "durably_observed": True,
            "external_side_effects_performed": True, "audit_id": "audit:dispatch-one",
        }
        dispatch_receipt = self.supervisor_issuer.issue(
            dispatch_payload, purpose="research.execution-dispatch.v1",
        )
        stage = {
            "attempt_id": body["attempt_id"], "dispatch_id": "dispatch:one",
            "execution_id": "execution:one", "executor": "ssh",
            "compute_target_id": "target:one", "dispatch_state": "accepted",
            "prepared_action_id": body["prepared_action_id"],
            "approval_id": body["approval_id"],
            "authorization_receipt_hash": authorization["receipt_hash"],
            "execution_dispatch_receipt_hash": dispatch_receipt["receipt_hash"],
            "execution_dispatch_receipt": dispatch_receipt,
            "execution_gateway_audit_id": "audit:dispatch-one",
            "execution_gateway_authority": "research_execution_gateway",
            "dispatch_durably_observed": True,
            "external_side_effects_performed": True,
            "dispatched_at": "2026-08-12T00:02:01Z",
        }
        self.conn.execute(
            """UPDATE template_research_operations_v1
               SET staged_result_json=?,staged_result_hash=?
               WHERE request_hash=?""",
            (json.dumps(stage, sort_keys=True, separators=(",", ":")),
             canonical_hash(stage), request_hash),
        )
        self.conn.commit()
        return refs, request_hash, stage

    def test_attempt_dispatch_core_commit_is_atomic_verified_and_replay_safe(self) -> None:
        refs, request_hash, stage = self._stage_attempt_execution_fixture()
        baseline_audits = self.conn.execute(
            "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
        ).fetchone()[0]
        self.conn.execute("SAVEPOINT attempt_execute_rollback")
        rolled_back = self.core.finalize_attempt_dispatch_once(
            refs=refs, operation_request_hash=request_hash, staged_dispatch=stage,
        )
        self.assertEqual((rolled_back["attempt_state"], rolled_back["attempt_version"]),
                         ("running", 3))
        self.conn.execute("ROLLBACK TO attempt_execute_rollback")
        self.conn.execute("RELEASE attempt_execute_rollback")
        self.assertEqual(
            self.core.get_domain_record(namespace="research_lab", kind="job_attempt",
                record_id="attempt:one", workspace_id="ws_1", project_id="prj_1")["state"],
            "prepared",
        )
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM template_core_research_attempt_execution_commits_v1"
        ).fetchone()[0], 0)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM template_domain_outbox_v1"
        ).fetchone()[0], 0)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
        ).fetchone()[0], baseline_audits)
        self.assertEqual(tuple(self.conn.execute(
            "SELECT status,consumed_at FROM prepared_actions WHERE action_id='action:execute'"
        ).fetchone()), ("approved", None))
        self.assertEqual(self.conn.execute(
            "SELECT status FROM prepared_action_execution_leases"
        ).fetchone()[0], "executing")

        self.conn.execute("BEGIN")
        committed = self.core.finalize_attempt_dispatch_once(
            refs=refs, operation_request_hash=request_hash, staged_dispatch=stage,
        )
        self.conn.commit()
        self.assertEqual((committed["attempt_state"], committed["attempt_version"]),
                         ("running", 3))
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM template_domain_record_history_v1 WHERE kind='job_attempt'"
        ).fetchone()[0], 3)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM template_domain_outbox_v1"
        ).fetchone()[0], 3)
        self.conn.execute("BEGIN")
        replay = self.core.finalize_attempt_dispatch_once(
            refs=refs,
            operation_request_hash=request_hash,
            staged_dispatch=stage,
        )
        self.conn.commit()
        self.assertEqual(replay, committed)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM template_domain_outbox_v1"
        ).fetchone()[0], 3)
        self.assertEqual(tuple(self.conn.execute(
            "SELECT status,provider_side_effect_id FROM prepared_actions"
        ).fetchone()), ("consumed", "execution:one"))
        self.assertEqual(self.conn.execute(
            "SELECT status FROM prepared_action_execution_leases"
        ).fetchone()[0], "completed")
        self.conn.execute("BEGIN")
        replay = self.core.finalize_attempt_dispatch_once(
            refs=refs, operation_request_hash=request_hash, staged_dispatch=stage,
        )
        self.conn.commit()
        self.assertEqual(replay, committed)
        self.assertEqual(
            self.core.find_committed_attempt_execution_by_request_hash(
                refs=refs, operation_request_hash=request_hash,
            ), committed,
        )
        self.conn.execute("SAVEPOINT attempt_execute_tamper")
        event_id = self.conn.execute(
            "SELECT submitted_event_id FROM template_core_research_attempt_execution_commits_v1"
        ).fetchone()[0]
        self.conn.execute(
            "UPDATE template_domain_outbox_v1 SET event_json='{}' WHERE event_id=?",
            (event_id,),
        )
        with self.assertRaisesRegex(ResearchError, "history, outbox or Audit"):
            self.core.find_committed_attempt_execution_by_request_hash(
                refs=refs, operation_request_hash=request_hash,
            )
        self.conn.execute("ROLLBACK TO attempt_execute_tamper")
        self.conn.execute("RELEASE attempt_execute_tamper")
        self.conn.execute("SAVEPOINT attempt_execute_double_tamper")
        self.conn.execute(
            "UPDATE template_domain_outbox_v1 SET event_json='{}',event_hash=? WHERE event_id=?",
            (canonical_hash({}), event_id),
        )
        with self.assertRaisesRegex(ResearchError, "history, outbox or Audit"):
            self.core.find_committed_attempt_execution_by_request_hash(
                refs=refs, operation_request_hash=request_hash,
            )
        self.conn.execute("ROLLBACK TO attempt_execute_double_tamper")
        self.conn.execute("RELEASE attempt_execute_double_tamper")
        self.conn.execute("BEGIN")
        try:
            with self.assertRaisesRegex(ResearchError, "exact durable Core stage"):
                self.core.finalize_attempt_dispatch_once(
                    refs=refs, operation_request_hash=request_hash,
                    staged_dispatch={
                        **stage,
                        "execution_dispatch_receipt": {},
                        "execution_gateway_audit_id": "audit:tampered",
                    },
                )
        finally:
            self.conn.rollback()
        with self.assertRaisesRegex(ResearchError, "exact durable Core stage"):
            self.conn.execute("BEGIN")
            try:
                self.core.finalize_attempt_dispatch_once(
                    refs=refs, operation_request_hash=request_hash,
                    staged_dispatch={**stage, "execution_id": "execution:other"},
                )
            finally:
                self.conn.rollback()

    def test_attempt_dispatch_rejects_unsigned_core_signed_and_wrong_binding(self) -> None:
        refs, request_hash, stage = self._stage_attempt_execution_fixture()
        variants = []
        unsigned = dict(stage)
        unsigned["execution_dispatch_receipt"] = {
            "payload": stage["execution_dispatch_receipt"]["payload"]
        }
        variants.append(unsigned)
        original_purposes = self.issuer.allowed_purposes
        self.issuer.allowed_purposes = frozenset({
            *original_purposes, "research.execution-dispatch.v1",
        })
        try:
            core_signed_receipt = self.issuer.issue(
                stage["execution_dispatch_receipt"]["payload"],
                purpose="research.execution-dispatch.v1",
            )
        finally:
            self.issuer.allowed_purposes = original_purposes
        variants.append({
            **stage, "execution_dispatch_receipt": core_signed_receipt,
            "execution_dispatch_receipt_hash": core_signed_receipt["receipt_hash"],
        })
        wrong = self.supervisor_issuer.issue(
            {**stage["execution_dispatch_receipt"]["payload"],
             "execution_id": "execution:wrong"},
            purpose="research.execution-dispatch.v1",
        )
        variants.append({
            **stage, "execution_dispatch_receipt": wrong,
            "execution_dispatch_receipt_hash": wrong["receipt_hash"],
        })
        extended_proof = {
            **stage["execution_dispatch_receipt"]["proof"],
            "unsigned_extension": {"token": "must-not-enter-durable-stage"},
        }
        extended_envelope = {
            "payload": stage["execution_dispatch_receipt"]["payload"],
            "proof": extended_proof,
        }
        extended_envelope["receipt_hash"] = canonical_hash(extended_envelope)
        variants.append({
            **stage,
            "execution_dispatch_receipt": extended_envelope,
            "execution_dispatch_receipt_hash": extended_envelope["receipt_hash"],
        })
        for candidate in variants:
            with self.subTest(candidate=candidate["execution_dispatch_receipt"]), \
                 self.assertRaises(ResearchError):
                self.conn.execute("BEGIN")
                try:
                    # Make the exact staged readback contain the tested candidate;
                    # rejection must therefore come from trust/binding, not hash drift.
                    self.conn.execute(
                        """UPDATE template_research_operations_v1
                           SET staged_result_json=?,staged_result_hash=?""",
                        (json.dumps(candidate, sort_keys=True, separators=(",", ":")),
                         canonical_hash(candidate)),
                    )
                    self.core.finalize_attempt_dispatch_once(
                        refs=refs, operation_request_hash=request_hash,
                        staged_dispatch=candidate,
                    )
                finally:
                    self.conn.rollback()
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM template_core_research_attempt_execution_commits_v1"
        ).fetchone()[0], 0)

    def test_attempt_dispatch_finalizes_after_live_launch_authority_drift(self) -> None:
        refs, request_hash, stage = self._stage_attempt_execution_fixture()
        self.conn.execute(
            """UPDATE approvals
               SET decision='rejected',expires_at='2020-01-01T00:00:00Z'
               WHERE approval_id='approval:execute'"""
        )
        self.conn.execute(
            """UPDATE prepared_actions
               SET status='expired',expires_at='2020-01-01T00:00:00Z'
               WHERE action_id='action:execute'"""
        )
        self.conn.execute("UPDATE runs SET status='blocked' WHERE run_id='run_1'")
        self.conn.execute(
            """UPDATE template_core_research_compute_targets_v1
               SET status='disabled',budget_allowed=0,concurrency_allowed=0,
                   retry_allowed=0,approval_satisfied=0,executor='slurm'
               WHERE compute_target_id='target:one'"""
        )
        self.conn.commit()

        self.conn.execute("BEGIN")
        committed = self.core.finalize_attempt_dispatch_once(
            refs=refs,
            operation_request_hash=request_hash,
            staged_dispatch=stage,
        )
        self.conn.commit()

        self.assertEqual(committed["attempt_state"], "running")
        self.assertEqual(committed["executor"], "ssh")
        self.assertEqual(committed["compute_target_id"], "target:one")
        self.assertEqual(tuple(self.conn.execute(
            """SELECT status,provider_side_effect_id
               FROM prepared_actions WHERE action_id='action:execute'"""
        ).fetchone()), ("consumed", "execution:one"))
        self.assertEqual(self.conn.execute(
            "SELECT status FROM prepared_action_execution_leases"
        ).fetchone()[0], "completed")
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM template_domain_outbox_v1"
        ).fetchone()[0], 3)

    def test_attempt_dispatch_requires_untampered_launch_snapshot_and_domain_cas(self) -> None:
        refs, request_hash, stage = self._stage_attempt_execution_fixture()
        self.conn.execute(
            "DROP TRIGGER trg_template_core_research_attempt_dispatch_auth_no_update"
        )
        self.conn.execute(
            """UPDATE template_core_research_attempt_dispatch_authorizations_v1
               SET compute_target_id='target:other'
               WHERE operation_request_hash=?""",
            (request_hash,),
        )
        self.conn.commit()
        self.conn.execute("BEGIN")
        try:
            with self.assertRaisesRegex(ResearchError, "binding changed"):
                self.core.finalize_attempt_dispatch_once(
                    refs=refs,
                    operation_request_hash=request_hash,
                    staged_dispatch=stage,
                )
        finally:
            self.conn.rollback()
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM template_core_research_attempt_execution_commits_v1"
        ).fetchone()[0], 0)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM template_domain_outbox_v1"
        ).fetchone()[0], 0)
        self.assertEqual(self.conn.execute(
            "SELECT status FROM prepared_actions WHERE action_id='action:execute'"
        ).fetchone()[0], "approved")

    def test_execution_authorization_consumes_exact_prepared_action_once(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE tasks(
              task_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL,status TEXT
            );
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
            CREATE TABLE approvals(
              approval_id TEXT PRIMARY KEY,task_id TEXT,run_id TEXT,tool_call_id TEXT,
              requested_by_agent_id TEXT,approver_user_id TEXT,decision TEXT,reason TEXT,
              subject_type TEXT,subject_id TEXT,subject_hash TEXT,expires_at TEXT,
              created_at TEXT,decided_at TEXT
            );
            CREATE TABLE prepared_actions(
              action_id TEXT PRIMARY KEY,workspace_id TEXT,task_id TEXT,run_id TEXT,
              tool_call_id TEXT,approval_id TEXT,requested_by_agent_id TEXT,
              action_type TEXT,normalized_args_json TEXT,target_resource TEXT,
              risk_level TEXT,policy_version TEXT,checkpoint_json TEXT,
              action_hash TEXT,idempotency_key TEXT,status TEXT,
              provider_side_effect_id TEXT,result_summary TEXT,created_at TEXT,
              approved_at TEXT,consumed_at TEXT,expires_at TEXT
            );
            CREATE TABLE prepared_action_execution_leases(
              lease_id TEXT PRIMARY KEY,action_id TEXT UNIQUE,workspace_id TEXT,
              requested_by_agent_id TEXT,action_hash TEXT,status TEXT,
              started_at TEXT,expires_at TEXT,completed_at TEXT,failure_reason TEXT
            );
            INSERT INTO tasks VALUES('task_1','ws_1','running');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO users VALUES('reviewer_1');
            INSERT INTO agent_plans VALUES(
              'plan_1','ws_1','task_1','run_1','agent_1','approved'
            );
            INSERT INTO runs VALUES(
              'run_1','ws_1','task_1','agent_1','plan_1','running'
            );
            """
        )
        request_hash = canonical_hash({"attempt": "att_1", "argv": ["python"]})
        tool_id = "research_lab.tool.local_execute"
        action = {
            "action_id": "pa_research_local_1",
            "workspace_id": "ws_1", "task_id": "task_1", "run_id": "run_1",
            "tool_call_id": None, "approval_id": "apr_research_local_1",
            "requested_by_agent_id": "agent_1", "action_type": tool_id,
            "normalized_args_json": json.dumps(
                {"project_id": "prj_1", "request_hash": request_hash,
                 "tool_id": tool_id},
                sort_keys=True,
            ),
            "target_resource": "local://compute/local_cpu", "risk_level": "high",
            "policy_version": "approval-wall-v1", "checkpoint_json": "{}",
            "action_hash": "", "idempotency_key": "pa_local_1",
            "status": "approved", "provider_side_effect_id": None,
            "result_summary": None, "created_at": "2026-08-12T00:00:00Z",
            "approved_at": "2026-08-12T00:01:00Z", "consumed_at": None,
            "expires_at": "2099-08-12T00:00:00Z",
        }
        action["action_hash"] = prepared_action_hash(action)
        columns = tuple(action)
        self.conn.execute(
            f"INSERT INTO prepared_actions({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
            tuple(action[column] for column in columns),
        )
        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,task_id,run_id,tool_call_id,requested_by_agent_id,
                   approver_user_id,decision,reason,subject_type,subject_id,
                   subject_hash,expires_at,created_at,decided_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                action["approval_id"], "task_1", "run_1", None, "agent_1",
                "reviewer_1", "approved", "exact local execution",
                "prepared_action", action["action_id"], action["action_hash"],
                action["expires_at"], action["created_at"], action["approved_at"],
            ),
        )
        self.conn.commit()
        refs = CoreRefs(
            "ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1",
        )

        class FailingAuthorizationIssuer:
            receipt_verifier = self.public_verifier

            def issue_audited(inner_self, *args, **kwargs):
                self.issuer.issue_audited(*args, **kwargs)
                raise RuntimeError("authorization signing response lost")

        audit_count = self.conn.execute(
            "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
        ).fetchone()[0]
        self.conn.execute("BEGIN")
        failing_core = ResearchCoreAdapter(
            self.conn,
            issuer=FailingAuthorizationIssuer(),
            receipt_verifier=self.public_verifier,
        )
        with self.assertRaisesRegex(RuntimeError, "signing response lost"):
            failing_core.authorize_execute_once(
                refs=refs, tool_id=tool_id,
                prepared_action_id=action["action_id"],
                approval_id=action["approval_id"], request_hash=request_hash,
            )
        self.assertTrue(self.conn.in_transaction)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM prepared_action_execution_leases"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_execution_authorizations_v1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
            ).fetchone()[0],
            audit_count,
        )
        self.conn.commit()

        argv_hash = canonical_hash(["/usr/bin/python3", "train.py"])
        argv_tail_hash = canonical_hash(["train.py"])
        executable_sha256 = "b" * 64
        workdir = self.root.resolve()
        workdir_stat = workdir.stat()
        output_dir = workdir / "core-local-output"
        output_dir.mkdir()
        (output_dir / "stdout.log").write_bytes(b"")
        (output_dir / "stderr.log").write_bytes(b"")
        output_stat = output_dir.stat()
        stdout_stat = (output_dir / "stdout.log").stat()
        stderr_stat = (output_dir / "stderr.log").stat()
        empty_log_sha256 = hashlib.sha256(b"").hexdigest()
        authorized = self.core.authorize_and_reserve_local_execution(
            refs=refs, attempt_id="att_local_1", tool_id=tool_id,
            prepared_action_id=action["action_id"],
            approval_id=action["approval_id"], request_hash=request_hash,
            spec={
                "argv_hash": argv_hash,
                "runtime_argv_hash": argv_hash,
                "argv_tail_hash": argv_tail_hash,
                "executable_sha256": executable_sha256,
                "executable_path": "/usr/bin/python3",
                "executable_device": 1,
                "executable_inode": 2,
                "workdir": {
                    "path": str(workdir), "device": int(workdir_stat.st_dev),
                    "inode": int(workdir_stat.st_ino),
                },
                "workdir_hash": canonical_hash({
                    "path": str(workdir), "device": int(workdir_stat.st_dev),
                    "inode": int(workdir_stat.st_ino),
                }),
                "output_dir_name": output_dir.name,
                "environment_value_hashes": {},
                "timeout_seconds": 0.5,
                "admission_receipt_hash": "c" * 64,
            },
        )
        first = authorized["authorization"]
        verified = require_core_receipt(
            first, trust=self.public_verifier,
            purpose="research.execution-authorization/v1",
            bindings={
                "workspace_id": "ws_1", "project_id": "prj_1",
                "task_id": "task_1", "plan_id": "plan_1", "run_id": "run_1",
                "actor_id": "agent_1", "tool_id": tool_id,
                "prepared_action_id": action["action_id"],
                "approval_id": action["approval_id"],
                "action_hash": action["action_hash"],
                "request_hash": request_hash, "decision": "allow",
                "executed_once": True,
            },
        )
        self.assertRegex(verified["execution_lease_id"], r"^pa_lease_research_")
        reserved = authorized["execution"]
        self.assertEqual((reserved["state"], reserved["version"]), ("reserved", 1))
        claimed = self.core.claim_local_execution_spawn(
            refs=refs, execution_id=reserved["execution_id"], expected_version=1,
            owner_token="supervisor_1",
            owner_lease_expires_at="2099-08-12T00:00:00Z",
        )
        self.assertEqual((claimed["state"], claimed["version"]), ("spawn_pending", 2))
        with self.assertRaisesRegex(
            sqlite3.IntegrityError, "transition is invalid",
        ):
            self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET launcher_identity_json='{}',launcher_identity_hash=?,
                       version=version+1 WHERE execution_id=?""",
                (canonical_hash({}), reserved["execution_id"]),
            )
        output_bound = self.core.bind_local_output_identity(
            refs=refs, execution_id=reserved["execution_id"], expected_version=2,
            owner_token="supervisor_1",
            output_identity={
                "device": int(output_stat.st_dev), "inode": int(output_stat.st_ino),
                "stdout": {
                    "device": int(stdout_stat.st_dev),
                    "inode": int(stdout_stat.st_ino),
                    "mode": int(stdout_stat.st_mode),
                    "nlink": int(stdout_stat.st_nlink),
                },
                "stderr": {
                    "device": int(stderr_stat.st_dev),
                    "inode": int(stderr_stat.st_ino),
                    "mode": int(stderr_stat.st_mode),
                    "nlink": int(stderr_stat.st_nlink),
                },
            },
        )
        self.assertEqual(
            (output_bound["state"], output_bound["version"]),
            ("spawn_pending", 3),
        )
        with self.assertRaisesRegex(
            sqlite3.IntegrityError, "transition is invalid",
        ):
            self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET launcher_release_requested_at=?,version=version+1
                   WHERE execution_id=?""",
                ("2099-08-12T00:00:00Z", reserved["execution_id"]),
            )
        with self.assertRaisesRegex(ResearchError, "compare-and-swap"):
            self.core.claim_local_execution_spawn(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=1, owner_token="supervisor_2",
                owner_lease_expires_at="2099-08-12T00:00:00Z",
            )
        with self.assertRaisesRegex(ResearchError, "pre-launcher crash closure"):
            self.core.quarantine_expired_local_spawn(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=2,
            )
        absent_process_group = 987654321
        with self.assertRaises(ProcessLookupError):
            import os
            os.killpg(absent_process_group, 0)
        identity = {
            "pid": absent_process_group, "ppid": 1,
            "pgid": absent_process_group, "session_id": absent_process_group,
            "process_start_identity": "darwin:boot:start",
            "argv_hash": argv_hash, "argv_tail_hash": argv_tail_hash,
            "executable_path": "/usr/bin/python3",
            "executable_sha256": executable_sha256,
            "executable_device": 1, "executable_inode": 2,
            "boot_id": "0123456789abcdef",
        }
        launcher_identity = {
            **identity,
            "pid": 4319, "pgid": 4319, "session_id": 4319,
            "process_start_identity": "darwin:boot:launcher",
            "argv_hash": "e" * 64, "argv_tail_hash": "f" * 64,
            "executable_path": "/usr/bin/launcher",
            "executable_sha256": "1" * 64,
            "executable_inode": 3,
        }
        with self.assertRaisesRegex(ResearchError, "identity fields are invalid"):
            self.core.bind_local_launcher_identity(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=3, owner_token="supervisor_1",
                identity={**launcher_identity, "boot_id": "not-a-boot-id"},
            )
        self.assertEqual(
            self.core.get_local_execution(
                refs=refs, execution_id=reserved["execution_id"],
            )["version"],
            3,
        )
        launcher = self.core.bind_local_launcher_identity(
            refs=refs, execution_id=reserved["execution_id"], expected_version=3,
            owner_token="supervisor_1", identity=launcher_identity,
        )
        self.assertEqual((launcher["state"], launcher["version"]), ("spawn_pending", 4))
        supervisor_capability_hash = canonical_hash({
            "protocol": "research.local-supervisor-terminal-envelope/v1",
            "execution_id": reserved["execution_id"],
            "request_hash": request_hash,
        })
        supervisor_binding = self.core.bind_local_supervisor_authority(
            refs=refs, execution_id=reserved["execution_id"],
            expected_version=4, owner_token="supervisor_1",
            supervisor_id="local_supervisor_fixture",
            supervisor_epoch="epoch_1",
            key_id=self.supervisor_issuer.key_id,
            key_fingerprint_sha256=(
                self.supervisor_issuer.public_key_fingerprint
            ),
            capability_hash=supervisor_capability_hash,
        )
        self.assertEqual(
            (
                supervisor_binding["bound_execution_version"],
                supervisor_binding["key_id"],
            ),
            (4, "local-supervisor-test"),
        )
        self.assertEqual(
            self.core.bind_local_supervisor_authority(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=4, owner_token="supervisor_1",
                supervisor_id="local_supervisor_fixture",
                supervisor_epoch="epoch_1",
                key_id=self.supervisor_issuer.key_id,
                key_fingerprint_sha256=(
                    self.supervisor_issuer.public_key_fingerprint
                ),
                capability_hash=supervisor_capability_hash,
            ),
            supervisor_binding,
        )
        with self.assertRaisesRegex(ResearchError, "different authority"):
            self.core.bind_local_supervisor_authority(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=4, owner_token="supervisor_1",
                supervisor_id="local_supervisor_fixture",
                supervisor_epoch="epoch_2",
                key_id=self.supervisor_issuer.key_id,
                key_fingerprint_sha256=(
                    self.supervisor_issuer.public_key_fingerprint
                ),
                capability_hash=supervisor_capability_hash,
            )
        with self.assertRaisesRegex(
            sqlite3.IntegrityError, "supervisor binding is immutable",
        ):
            self.conn.execute(
                """UPDATE template_core_research_local_supervisor_bindings_v1
                   SET supervisor_epoch='forged' WHERE execution_id=?""",
                (reserved["execution_id"],),
            )
        self.conn.execute("SAVEPOINT test_expired_pre_release_quarantine")
        expired_pre_release = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        ).isoformat().replace("+00:00", "Z")
        self.conn.execute(
            """UPDATE template_core_research_local_executions_v1
               SET version=version+1,owner_lease_expires_at=?
               WHERE execution_id=?""",
            (expired_pre_release, reserved["execution_id"]),
        )
        quarantined = self.core.quarantine_expired_local_spawn(
            refs=refs, execution_id=reserved["execution_id"], expected_version=5,
        )
        self.assertEqual(
            (quarantined["state"], quarantined["version"]), ("failed", 6),
        )
        self.conn.execute("ROLLBACK TO test_expired_pre_release_quarantine")
        self.conn.execute("RELEASE test_expired_pre_release_quarantine")
        self.conn.execute("SAVEPOINT test_pre_release_launcher_failure")
        pre_release_failed = self.core.fail_local_execution_before_bind(
            refs=refs, execution_id=reserved["execution_id"],
            expected_version=4, owner_token="supervisor_1",
            request_hash=request_hash,
            provider_side_effect_id="launcher_stopped_before_release",
            result_summary="launcher stopped before inherited pipe release",
        )
        self.assertEqual(
            (pre_release_failed["state"], pre_release_failed["version"]),
            ("failed", 5),
        )
        self.conn.execute("ROLLBACK TO test_pre_release_launcher_failure")
        self.conn.execute("RELEASE test_pre_release_launcher_failure")
        self.assertEqual(
            self.core.get_local_execution(
                refs=refs, execution_id=reserved["execution_id"],
            )["version"],
            4,
        )
        with self.assertRaisesRegex(ResearchError, "compare-and-swap"):
            self.core.bind_local_process_identity(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=4, owner_token="supervisor_1", identity=identity,
            )
        release_intent = self.core.mark_local_launcher_release_intent(
            refs=refs, execution_id=reserved["execution_id"],
            expected_version=4, owner_token="supervisor_1",
        )
        self.assertEqual(
            (release_intent["state"], release_intent["version"]),
            ("spawn_pending", 5),
        )
        self.assertIsNotNone(release_intent["launcher_release_requested_at"])
        with self.assertRaisesRegex(
            sqlite3.IntegrityError, "transition is invalid",
        ):
            self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET state='failed',version=version+1,
                       terminal_receipt_json='{}',terminal_receipt_hash=?,
                       terminal_at=?,owner_token=NULL,owner_lease_expires_at=NULL
                   WHERE execution_id=?""",
                (
                    canonical_hash({}), "2099-08-12T00:00:00Z",
                    reserved["execution_id"],
                ),
            )
        with self.assertRaisesRegex(ResearchError, "compare-and-swap"):
            self.core.fail_local_execution_before_bind(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=5, owner_token="supervisor_1",
                request_hash=request_hash,
                provider_side_effect_id="must_not_close_after_release",
                result_summary="must remain open after release intent",
            )
        self.assertEqual(
            self.core.get_local_execution(
                refs=refs, execution_id=reserved["execution_id"],
            )["version"],
            5,
        )
        self.conn.execute("SAVEPOINT test_atomic_spawn_target_recovery")
        self.conn.execute(
            """UPDATE template_core_research_local_executions_v1
               SET version=version+1,owner_lease_expires_at=?
               WHERE execution_id=?""",
            (
                (datetime.now(timezone.utc) - timedelta(seconds=1))
                .isoformat().replace("+00:00", "Z"),
                reserved["execution_id"],
            ),
        )
        recovered_target_identity = {
            **identity,
            **{
                field: launcher_identity[field]
                for field in (
                    "pid", "ppid", "pgid", "session_id",
                    "process_start_identity", "boot_id",
                )
            },
        }
        original_observer = self.core.record_local_recovery_observation
        self.core.record_local_recovery_observation = (
            lambda **_kwargs: (_ for _ in ()).throw(
                RuntimeError("simulated observation failure")
            )
        )
        with self.assertRaisesRegex(RuntimeError, "observation failure"):
            self.core.reclaim_and_bind_expired_local_spawn_target(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=6, owner_token="supervisor_recovery_atomic",
                owner_lease_expires_at="2099-08-12T00:00:00Z",
                observed_identity=recovered_target_identity,
            )
        after_failed_atomic_recovery = self.core.get_local_execution(
            refs=refs, execution_id=reserved["execution_id"],
        )
        self.assertEqual(
            (
                after_failed_atomic_recovery["state"],
                after_failed_atomic_recovery["version"],
                after_failed_atomic_recovery["owner_token"],
                after_failed_atomic_recovery["identity"],
            ),
            ("spawn_pending", 6, "supervisor_1", None),
        )
        self.core.record_local_recovery_observation = original_observer
        atomically_bound = self.core.reclaim_and_bind_expired_local_spawn_target(
            refs=refs, execution_id=reserved["execution_id"],
            expected_version=6, owner_token="supervisor_recovery_atomic",
            owner_lease_expires_at="2099-08-12T00:00:00Z",
            observed_identity=recovered_target_identity,
        )
        self.assertEqual(
            (atomically_bound["state"], atomically_bound["version"]),
            ("running", 8),
        )
        self.assertEqual(
            (
                atomically_bound["recovery_observation"]["observed_version"],
                atomically_bound["recovery_observation"]["decision"],
                atomically_bound["recovery_observation"]["detail_code"],
            ),
            (
                6, "identity_reclaimed",
                "released_target_bound_supervision_deferred",
            ),
        )
        self.conn.execute("ROLLBACK TO SAVEPOINT test_atomic_spawn_target_recovery")
        self.conn.execute("RELEASE SAVEPOINT test_atomic_spawn_target_recovery")
        running = self.core.bind_local_process_identity(
            refs=refs, execution_id=reserved["execution_id"], expected_version=5,
            owner_token="supervisor_1", identity=identity,
        )
        self.assertEqual((running["state"], running["version"]), ("running", 6))
        with self.assertRaisesRegex(
            sqlite3.IntegrityError, "transition is invalid",
        ):
            forged_identity = {**identity, "executable_inode": 99}
            self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET identity_json=?,identity_hash=?,version=version+1
                   WHERE execution_id=?""",
                (
                    json.dumps(forged_identity, sort_keys=True),
                    canonical_hash(forged_identity), reserved["execution_id"],
                ),
            )
        with self.assertRaisesRegex(
            sqlite3.IntegrityError, "transition is invalid",
        ):
            self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET state='completed',version=version+1
                   WHERE execution_id=?""",
                (reserved["execution_id"],),
            )
        current_row = self.conn.execute(
            """SELECT launcher_identity_json,launcher_identity_hash,
                      launcher_release_requested_at,cancel_request_hash,version
               FROM template_core_research_local_executions_v1
               WHERE execution_id=?""",
            (reserved["execution_id"],),
        ).fetchone()
        for column, replacement in (
            ("launcher_identity_json", "{}"),
            ("launcher_identity_hash", "9" * 64),
            ("launcher_release_requested_at", "2099-01-01T00:00:00Z"),
        ):
            with self.subTest(column=column), self.assertRaisesRegex(
                sqlite3.IntegrityError, "transition is invalid",
            ):
                self.conn.execute(
                    f"""UPDATE template_core_research_local_executions_v1
                        SET {column}=?,version=version+1 WHERE execution_id=?""",
                    (replacement, reserved["execution_id"]),
                )
        self.assertEqual(
            tuple(self.conn.execute(
                """SELECT launcher_identity_json,launcher_identity_hash,
                          launcher_release_requested_at,cancel_request_hash,version
                   FROM template_core_research_local_executions_v1
                   WHERE execution_id=?""",
                (reserved["execution_id"],),
            ).fetchone()),
            tuple(current_row),
        )
        expired_owner_lease = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        ).isoformat().replace("+00:00", "Z")
        self.conn.execute(
            """UPDATE template_core_research_local_executions_v1
               SET version=version+1,owner_lease_expires_at=?
               WHERE execution_id=?""",
            (expired_owner_lease, reserved["execution_id"]),
        )
        recovery_candidates = self.core.list_expired_local_executions()
        self.assertEqual(
            [candidate["execution_id"] for candidate in recovery_candidates],
            [reserved["execution_id"]],
        )
        observation = self.core.record_local_recovery_observation(
            refs=refs, execution_id=reserved["execution_id"],
            observed_version=7, probe_outcome="absent", decision="deferred",
            detail_code="target_identity_not_adoptable",
            expected_identity_hash=canonical_hash(identity),
        )
        replayed_observation = self.core.record_local_recovery_observation(
            refs=refs, execution_id=reserved["execution_id"],
            observed_version=7, probe_outcome="absent", decision="deferred",
            detail_code="target_identity_not_adoptable",
            expected_identity_hash=canonical_hash(identity),
        )
        self.assertEqual(
            replayed_observation["observation_id"], observation["observation_id"],
        )
        with self.assertRaisesRegex(
            sqlite3.IntegrityError, "observation is immutable",
        ):
            self.conn.execute(
                """UPDATE template_core_research_local_recovery_observations_v1
                   SET detail_code='forged' WHERE observation_id=?""",
                (observation["observation_id"],),
            )
        with self.assertRaisesRegex(ResearchError, "compare-and-swap"):
            self.core.bind_local_process_identity(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=7, owner_token="supervisor_1",
                identity=identity,
            )
        original_observer = self.core.record_local_recovery_observation
        self.core.record_local_recovery_observation = (
            lambda **_kwargs: (_ for _ in ()).throw(
                RuntimeError("simulated observation failure")
            )
        )
        with self.assertRaisesRegex(RuntimeError, "observation failure"):
            self.core.reclaim_local_execution_owner(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=7, owner_token="supervisor_rollback",
                owner_lease_expires_at="2099-08-12T00:00:00Z",
                observed_identity=identity,
            )
        after_failed_reclaim = self.core.get_local_execution(
            refs=refs, execution_id=reserved["execution_id"],
        )
        self.assertEqual(
            (after_failed_reclaim["version"], after_failed_reclaim["owner_token"]),
            (7, "supervisor_1"),
        )
        self.core.record_local_recovery_observation = original_observer
        reclaimed = self.core.reclaim_local_execution_owner(
            refs=refs, execution_id=reserved["execution_id"],
            expected_version=7, owner_token="supervisor_recovered",
            owner_lease_expires_at="2099-08-12T00:00:00Z",
            observed_identity=identity,
        )
        self.assertEqual((reclaimed["state"], reclaimed["version"]), ("running", 8))
        self.assertEqual(
            (
                reclaimed["recovery_observation"]["observed_version"],
                reclaimed["recovery_observation"]["decision"],
                reclaimed["recovery_observation"]["detail_code"],
            ),
            (
                7, "identity_reclaimed",
                "exact_target_reclaimed_supervision_deferred",
            ),
        )
        heartbeat = self.core.heartbeat_local_execution_owner(
            refs=refs, execution_id=reserved["execution_id"], expected_version=8,
            owner_token="supervisor_recovered",
            owner_lease_expires_at="2099-09-12T00:00:00Z",
            observed_identity={**identity, "ppid": 2},
        )
        self.assertEqual((heartbeat["state"], heartbeat["version"]), ("running", 9))
        with self.assertRaisesRegex(ResearchError, "identity does not match"):
            self.core.heartbeat_local_execution_owner(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=10, owner_token="supervisor_recovered",
                owner_lease_expires_at="2099-10-12T00:00:00Z",
                observed_identity={**identity, "executable_inode": 99},
            )
        with self.assertRaisesRegex(ResearchError, "identity-fenced"):
            self.core.reclaim_local_execution_owner(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=9, owner_token="supervisor_forged",
                owner_lease_expires_at="2099-08-12T00:00:00Z",
                observed_identity={**identity, "executable_inode": 99},
            )
        self.conn.execute("SAVEPOINT test_governed_local_cancel_intent")
        cancel_attempt = {
            "job_attempt_id": "att_local_1", "trial_id": "trial_local_1",
            "experiment_id": "exp_local_1", "attempt_number": 1,
            "executor": "local", "state": "running",
            "heartbeat_at": "2026-08-12T00:00:00Z",
            "updated_at": "2026-08-12T00:00:00Z",
            "checkpoint_id": None, "workspace_id": refs.workspace_id,
            "project_id": refs.project_id, "task_id": refs.task_id,
            "run_id": refs.run_id,
        }
        self.core.transact_domain_records_and_events(
            namespace="research_lab", workspace_id=refs.workspace_id,
            operations=({
                "kind": "job_attempt", "record_id": "att_local_1",
                "value": cancel_attempt,
            },),
            events=(),
        )
        cancel_hash = self.core.local_cancel_request_hash(
            refs=refs, attempt_id="att_local_1",
        )
        cancel_tool_id = "research_lab.tool.local_cancel_intent"
        cancel_action = {
            **action,
            "action_id": "pa_research_cancel_1",
            "approval_id": "apr_research_cancel_1",
            "action_type": cancel_tool_id,
            "normalized_args_json": json.dumps(
                {
                    "project_id": refs.project_id,
                    "request_hash": cancel_hash,
                    "tool_id": cancel_tool_id,
                },
                sort_keys=True,
            ),
            "idempotency_key": "pa_cancel_1",
            "action_hash": "",
        }
        cancel_action["action_hash"] = prepared_action_hash(cancel_action)
        self.conn.execute(
            f"INSERT INTO prepared_actions({','.join(columns)}) "
            f"VALUES({','.join('?' for _ in columns)})",
            tuple(cancel_action[column] for column in columns),
        )
        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,task_id,run_id,tool_call_id,requested_by_agent_id,
                   approver_user_id,decision,reason,subject_type,subject_id,
                   subject_hash,expires_at,created_at,decided_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                cancel_action["approval_id"], refs.task_id, refs.run_id, None,
                refs.actor_id, "reviewer_1", "approved", "cancel local attempt",
                "prepared_action", cancel_action["action_id"],
                cancel_action["action_hash"], cancel_action["expires_at"],
                cancel_action["created_at"], cancel_action["approved_at"],
            ),
        )
        cancel_handlers = build_research_write_handlers(
            local_cancel_authority=self.core,
        )
        cancel_operation = "attempts/cancel"
        cancel_request = {
            "operation": cancel_operation,
            "body": {
                "idempotency_key": "cancel_att_local_1",
                "requested_at": "2026-08-12T00:10:00Z",
                "attempt_id": "att_local_1",
                "prepared_action_id": cancel_action["action_id"],
                "approval_id": cancel_action["approval_id"],
            },
            "workspace_id": refs.workspace_id, "project_id": refs.project_id,
            "task_id": refs.task_id, "plan_id": refs.plan_id,
            "run_id": refs.run_id, "actor_id": refs.actor_id,
        }
        cancel_operation_hash = canonical_hash(cancel_request)
        self.conn.execute(
            "UPDATE runs SET status='blocked' WHERE run_id=?", (refs.run_id,),
        )
        self.conn.execute(
            "UPDATE tasks SET status='blocked' WHERE task_id=?", (refs.task_id,),
        )
        governed_cancel = GovernedResearchOperationsCore(
            self.conn, issuer=self.issuer,
            receipt_verifier=self.public_verifier,
            write_handlers={cancel_operation: cancel_handlers[cancel_operation]},
            read_handlers={},
        )
        class FailingCancelOperationIssuer:
            receipt_verifier = self.public_verifier

            def issue_audited(inner_self, *args, **kwargs):
                receipt = self.issuer.issue_audited(*args, **kwargs)
                if kwargs.get("purpose") == "research.operation-execute.v1":
                    raise RuntimeError("simulated cancel operation receipt loss")
                return receipt

        failing_cancel = GovernedResearchOperationsCore(
            self.conn, issuer=FailingCancelOperationIssuer(),
            receipt_verifier=self.public_verifier,
            write_handlers={cancel_operation: cancel_handlers[cancel_operation]},
            read_handlers={},
        )
        audit_count_before_cancel_failure = self.conn.execute(
            "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
        ).fetchone()[0]
        with self.assertRaisesRegex(RuntimeError, "cancel operation receipt loss"):
            failing_cancel.execute_research_once(
                operation=cancel_operation, request=cancel_request, refs=refs,
                request_hash=cancel_operation_hash,
            )
        self.assertEqual(
            (
                self.core.get_local_execution(
                    refs=refs, execution_id=reserved["execution_id"],
                )["state"],
                self.conn.execute(
                    "SELECT status FROM prepared_actions WHERE action_id=?",
                    (cancel_action["action_id"],),
                ).fetchone()[0],
                self.conn.execute(
                    """SELECT COUNT(*)
                       FROM template_core_research_execution_authorizations_v1
                       WHERE request_hash=?""",
                    (cancel_hash,),
                ).fetchone()[0],
                self.conn.execute(
                    """SELECT COUNT(*) FROM template_research_operations_v1
                       WHERE request_hash=?""",
                    (cancel_operation_hash,),
                ).fetchone()[0],
                self.conn.execute(
                    "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
                ).fetchone()[0],
            ),
            ("running", "approved", 0, 0, audit_count_before_cancel_failure),
        )
        self.assertEqual(
            (
                self.conn.execute(
                    "SELECT status FROM runs WHERE run_id=?", (refs.run_id,),
                ).fetchone()[0],
                self.conn.execute(
                    "SELECT status FROM tasks WHERE task_id=?", (refs.task_id,),
                ).fetchone()[0],
            ),
            ("blocked", "blocked"),
        )
        cancel_receipt = governed_cancel.execute_research_once(
            operation=cancel_operation, request=cancel_request, refs=refs,
            request_hash=cancel_operation_hash,
        )
        self.assertEqual(
            (
                cancel_receipt["payload"]["execution_state"],
                cancel_receipt["payload"]["cancel_intent_recorded"],
                cancel_receipt["payload"]["cancellation_confirmed"],
                cancel_receipt["payload"]["signals_sent"],
                cancel_receipt["payload"]["processes_started"],
            ),
            ("cancel_requested", True, False, 0, 0),
        )
        self.assertEqual(
            tuple(self.conn.execute(
                """SELECT status,provider_side_effect_id
                   FROM prepared_actions WHERE action_id=?""",
                (cancel_action["action_id"],),
            ).fetchone()),
            ("consumed", "local_cancel_" + cancel_hash[:24]),
        )
        self.assertEqual(
            self.core.get_local_execution(
                refs=refs, execution_id=reserved["execution_id"],
            )["cancel_request_hash"],
            cancel_hash,
        )
        self.assertEqual(
            (
                self.conn.execute(
                    "SELECT status FROM runs WHERE run_id=?", (refs.run_id,),
                ).fetchone()[0],
                self.conn.execute(
                    "SELECT status FROM tasks WHERE task_id=?", (refs.task_id,),
                ).fetchone()[0],
            ),
            ("blocked", "blocked"),
        )
        replayed_cancel = governed_cancel.execute_research_once(
            operation=cancel_operation, request=cancel_request, refs=refs,
            request_hash=cancel_operation_hash,
        )
        self.assertEqual(replayed_cancel["receipt_hash"], cancel_receipt["receipt_hash"])
        second_cancel_action = {
            **cancel_action,
            "action_id": "pa_research_cancel_2",
            "approval_id": "apr_research_cancel_2",
            "idempotency_key": "pa_cancel_2",
            "action_hash": "",
        }
        second_cancel_action["action_hash"] = prepared_action_hash(
            second_cancel_action,
        )
        self.conn.execute(
            f"INSERT INTO prepared_actions({','.join(columns)}) "
            f"VALUES({','.join('?' for _ in columns)})",
            tuple(second_cancel_action[column] for column in columns),
        )
        self.conn.execute(
            """INSERT INTO approvals(
                   approval_id,task_id,run_id,tool_call_id,requested_by_agent_id,
                   approver_user_id,decision,reason,subject_type,subject_id,
                   subject_hash,expires_at,created_at,decided_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                second_cancel_action["approval_id"], refs.task_id, refs.run_id,
                None, refs.actor_id, "reviewer_1", "approved",
                "duplicate cancel local attempt", "prepared_action",
                second_cancel_action["action_id"],
                second_cancel_action["action_hash"],
                second_cancel_action["expires_at"],
                second_cancel_action["created_at"],
                second_cancel_action["approved_at"],
            ),
        )
        second_cancel_request = {
            **cancel_request,
            "body": {
                **cancel_request["body"],
                "idempotency_key": "cancel_att_local_1_again",
                "prepared_action_id": second_cancel_action["action_id"],
                "approval_id": second_cancel_action["approval_id"],
            },
        }
        with self.assertRaisesRegex(ResearchError, "no cancellable"):
            governed_cancel.execute_research_once(
                operation=cancel_operation, request=second_cancel_request,
                refs=refs, request_hash=canonical_hash(second_cancel_request),
            )
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM prepared_actions WHERE action_id=?",
                (second_cancel_action["action_id"],),
            ).fetchone()[0],
            "approved",
        )
        terminating = self.core.claim_local_execution_cancel(
            refs=refs, execution_id=reserved["execution_id"],
            expected_version=10, owner_token="supervisor_recovered",
        )
        self.assertEqual(
            (terminating["state"], terminating["version"]),
            ("terminating", 11),
        )
        replayed_after_claim = governed_cancel.execute_research_once(
            operation=cancel_operation, request=cancel_request, refs=refs,
            request_hash=cancel_operation_hash,
        )
        self.assertEqual(
            replayed_after_claim["receipt_hash"], cancel_receipt["receipt_hash"],
        )
        self.conn.execute("ROLLBACK TO test_governed_local_cancel_intent")
        self.conn.execute("RELEASE test_governed_local_cancel_intent")
        cancel = self.core.request_local_execution_cancel(
            refs=refs, execution_id=reserved["execution_id"], expected_version=9,
            cancel_request_hash="d" * 64,
        )
        self.assertEqual(
            (cancel["state"], cancel["version"], cancel["cancel_request_hash"]),
            ("cancel_requested", 10, "d" * 64),
        )
        supervisor_payload = {
            "authority": "local_supervisor",
            "schema_version": (
                "research.local-supervisor-terminal-envelope/v1"
            ),
            "supervisor_id": "local_supervisor_fixture",
            "supervisor_epoch": "epoch_1",
            "supervisor_key_id": self.supervisor_issuer.key_id,
            "supervisor_key_fingerprint": (
                self.supervisor_issuer.public_key_fingerprint
            ),
            "supervisor_capability_hash": supervisor_capability_hash,
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
            "execution_id": reserved["execution_id"],
            "attempt_id": "att_local_1",
            "execution_version": 10,
            "owner_token": "supervisor_recovered",
            "request_hash": request_hash,
            "authorization_receipt_hash": first["receipt_hash"],
            "admission_receipt_hash": "c" * 64,
            "execution_spec_hash": reserved["spec_hash"],
            "policy_snapshot_hash": canonical_hash({
                "request_hash": request_hash,
                "spec_hash": reserved["spec_hash"],
                "authorization_receipt_hash": first["receipt_hash"],
                "admission_receipt_hash": "c" * 64,
            }),
            "output_identity_hash": output_bound["output_identity_hash"],
            "observed_identity_hash": canonical_hash(identity),
            "pgid": identity["pgid"],
            "state": "cancelled",
            "return_code": -15,
            "termination_reason": "cancel_request",
            "process_group_gone": True,
            "stdout": {
                "path": "stdout.log", "sha256": empty_log_sha256,
                "size_bytes": 0,
            },
            "stderr": {
                "path": "stderr.log", "sha256": empty_log_sha256,
                "size_bytes": 0,
            },
            "observed_at": datetime.now(timezone.utc).isoformat().replace(
                "+00:00", "Z"
            ),
        }
        supervisor_envelope = self.supervisor_issuer.issue(
            supervisor_payload,
            purpose="research.local-supervisor-terminal.v1",
        )
        original_core_purposes = self.issuer.allowed_purposes
        self.issuer.allowed_purposes = frozenset({
            *original_core_purposes,
            "research.local-supervisor-terminal.v1",
        })
        try:
            core_signed_envelope = self.issuer.issue(
                {
                    **supervisor_payload,
                    "supervisor_key_id": self.issuer.key_id,
                    "supervisor_key_fingerprint": (
                        self.issuer.public_key_fingerprint
                    ),
                },
                purpose="research.local-supervisor-terminal.v1",
            )
        finally:
            self.issuer.allowed_purposes = original_core_purposes
        with self.assertRaisesRegex(ResearchError, "not canonical"):
            self.core.consume_local_supervisor_terminal_envelope(
                refs=refs, envelope=core_signed_envelope,
            )
        original_supervisor_key_id = self.supervisor_issuer.key_id
        self.supervisor_issuer.key_id = self.issuer.key_id
        try:
            aliased_core_key_envelope = self.supervisor_issuer.issue(
                {
                    **supervisor_payload,
                    "supervisor_key_id": self.issuer.key_id,
                },
                purpose="research.local-supervisor-terminal.v1",
            )
        finally:
            self.supervisor_issuer.key_id = original_supervisor_key_id
        with self.assertRaisesRegex(ResearchError, "not canonical"):
            self.core.consume_local_supervisor_terminal_envelope(
                refs=refs, envelope=aliased_core_key_envelope,
            )
        drifted_envelope = self.supervisor_issuer.issue(
            {**supervisor_payload, "request_hash": "0" * 64},
            purpose="research.local-supervisor-terminal.v1",
        )
        with self.assertRaisesRegex(ResearchError, "durable execution bindings"):
            self.core.consume_local_supervisor_terminal_envelope(
                refs=refs, envelope=drifted_envelope,
            )
        release_deadline = datetime.fromisoformat(
            release_intent["launcher_release_requested_at"].replace(
                "Z", "+00:00"
            )
        ) + timedelta(seconds=0.5)
        fractional_timeout_envelope = self.supervisor_issuer.issue(
            {
                **supervisor_payload,
                "state": "timed_out",
                "return_code": -9,
                "termination_reason": "timeout",
                "observed_at": release_deadline.isoformat().replace(
                    "+00:00", "Z"
                ),
            },
            purpose="research.local-supervisor-terminal.v1",
        )
        self.conn.execute("SAVEPOINT test_fractional_supervisor_timeout")
        fractional_timeout = self.core.consume_local_supervisor_terminal_envelope(
            refs=refs, envelope=fractional_timeout_envelope,
        )
        self.assertEqual(
            (fractional_timeout["state"], fractional_timeout["version"]),
            ("timed_out", 11),
        )
        self.conn.execute("ROLLBACK TO test_fractional_supervisor_timeout")
        self.conn.execute("RELEASE test_fractional_supervisor_timeout")
        self.conn.execute("SAVEPOINT test_supervisor_terminal_envelope")
        supervisor_finalized = (
            self.core.consume_local_supervisor_terminal_envelope(
                refs=refs, envelope=supervisor_envelope,
            )
        )
        self.assertEqual(
            (
                supervisor_finalized["state"],
                supervisor_finalized["version"],
                supervisor_finalized["supervisor_terminal_verified"],
                supervisor_finalized["supervisor_terminal_envelope_hash"],
            ),
            ("cancelled", 11, True, supervisor_envelope["receipt_hash"]),
        )
        stored_supervisor_provenance = self.conn.execute(
            """SELECT envelope_json,envelope_hash,verification_json,
                      verification_hash
               FROM template_core_research_local_supervisor_terminals_v1
               WHERE execution_id=?""",
            (reserved["execution_id"],),
        ).fetchone()
        self.assertEqual(
            (
                stored_supervisor_provenance["envelope_json"],
                stored_supervisor_provenance["envelope_hash"],
                canonical_hash(json.loads(
                    stored_supervisor_provenance["verification_json"]
                )),
            ),
            (
                json.dumps(
                    supervisor_envelope, sort_keys=True,
                    separators=(",", ":"),
                ),
                supervisor_envelope["receipt_hash"],
                stored_supervisor_provenance["verification_hash"],
            ),
        )
        self.assertFalse(any(
            key.startswith("supervisor_")
            for key in supervisor_finalized["terminal_receipt"]
        ))
        with self.assertRaisesRegex(
            sqlite3.IntegrityError,
            "supervisor terminal provenance is immutable",
        ):
            self.conn.execute(
                """UPDATE template_core_research_local_supervisor_terminals_v1
                   SET envelope_hash=? WHERE execution_id=?""",
                ("0" * 64, reserved["execution_id"]),
            )
        replayed_supervisor_finalized = (
            self.core.consume_local_supervisor_terminal_envelope(
                refs=refs, envelope=supervisor_envelope,
            )
        )
        self.assertEqual(
            (
                replayed_supervisor_finalized["version"],
                replayed_supervisor_finalized["terminal_receipt"],
            ),
            (
                supervisor_finalized["version"],
                supervisor_finalized["terminal_receipt"],
            ),
        )
        self.public_verifier.trust_store_hash = "8" * 64
        with self.assertRaisesRegex(ResearchError, "different evidence"):
            self.core.consume_local_supervisor_terminal_envelope(
                refs=refs, envelope=supervisor_envelope,
            )
        self.public_verifier.trust_store_hash = "7" * 64
        with self.assertRaisesRegex(ResearchError, "different evidence"):
            different_terminal = self.supervisor_issuer.issue(
                {
                    **supervisor_payload,
                    "supervisor_id": "local_supervisor_other",
                },
                purpose="research.local-supervisor-terminal.v1",
            )
            self.core.consume_local_supervisor_terminal_envelope(
                refs=refs, envelope=different_terminal,
            )
        self.conn.execute("ROLLBACK TO test_supervisor_terminal_envelope")
        self.conn.execute("RELEASE test_supervisor_terminal_envelope")
        self.conn.execute("SAVEPOINT test_expired_supervisor_terminal")
        self.conn.execute(
            """UPDATE template_core_research_local_executions_v1
               SET version=version+1,owner_lease_expires_at=?
               WHERE execution_id=?""",
            (
                (datetime.now(timezone.utc) - timedelta(seconds=1))
                .isoformat().replace("+00:00", "Z"),
                reserved["execution_id"],
            ),
        )
        expired_supervisor_envelope = self.supervisor_issuer.issue(
            {**supervisor_payload, "execution_version": 11},
            purpose="research.local-supervisor-terminal.v1",
        )
        with self.assertRaisesRegex(ResearchError, "compare-and-swap"):
            self.core.consume_local_supervisor_terminal_envelope(
                refs=refs, envelope=expired_supervisor_envelope,
            )
        self.conn.execute("ROLLBACK TO test_expired_supervisor_terminal")
        self.conn.execute("RELEASE test_expired_supervisor_terminal")
        with self.assertRaises(ResearchError) as replay:
            self.core.authorize_execute_once(
                refs=refs, tool_id=tool_id,
                prepared_action_id=action["action_id"],
                approval_id=action["approval_id"], request_hash=request_hash,
            )
        self.assertEqual(
            replay.exception.code,
            "research.execution_authorization_already_claimed",
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM prepared_action_execution_leases"
            ).fetchone()[0],
            1,
        )
        # A legitimate launch is historical authority.  Later rejection,
        # expiry, or Run blocking must stop new launches without making the
        # already-running side effect impossible to close durably.
        self.conn.execute(
            "UPDATE approvals SET decision='rejected' WHERE approval_id=?",
            (action["approval_id"],),
        )
        self.conn.execute(
            "UPDATE prepared_actions SET status='rejected' WHERE action_id=?",
            (action["action_id"],),
        )
        self.conn.execute(
            "UPDATE runs SET status='blocked' WHERE run_id='run_1'"
        )
        self.conn.execute(
            """UPDATE prepared_action_execution_leases
               SET expires_at='2000-01-01T00:00:00Z'"""
        )
        with self.assertRaisesRegex(ResearchError, "lacks bound process"):
            invalid_completed_envelope = self.supervisor_issuer.issue(
                {
                    **supervisor_payload,
                    "state": "completed", "return_code": 9,
                    "termination_reason": "clean_exit",
                    "stdout": {
                        "path": "stdout.log", "sha256": "2" * 64,
                        "size_bytes": 0,
                    },
                    "stderr": {
                        "path": "stderr.log", "sha256": "3" * 64,
                        "size_bytes": 0,
                    },
                },
                purpose="research.local-supervisor-terminal.v1",
            )
            self.core.consume_local_supervisor_terminal_envelope(
                refs=refs, envelope=invalid_completed_envelope,
            )
        with self.assertRaisesRegex(ResearchError, "does not bind"):
            self.core.finalize_local_execution(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=10, owner_token="supervisor_recovered",
                request_hash=request_hash, terminal_state="cancelled",
                provider_side_effect_id="local_process_att_1",
                result_summary="forged supervisor provenance",
                terminal_receipt={
                    "execution_id": reserved["execution_id"],
                    "execution_version": 11,
                    "request_hash": request_hash,
                    "state": "cancelled",
                    "provider_side_effect_id": "local_process_att_1",
                    "result_summary": "forged supervisor provenance",
                    "observed_identity_hash": canonical_hash(identity),
                    "pgid": identity["pgid"], "return_code": -15,
                    "process_group_gone": True,
                    "termination_reason": "cancel_request",
                    "stdout": {
                        "path": "stdout.log", "sha256": empty_log_sha256,
                        "size_bytes": 0,
                    },
                    "stderr": {
                        "path": "stderr.log", "sha256": empty_log_sha256,
                        "size_bytes": 0,
                    },
                    "supervisor_terminal_verified": True,
                },
            )
        self.assertEqual(
            self.core.get_local_execution(
                refs=refs, execution_id=reserved["execution_id"],
            )["state"],
            "cancel_requested",
        )
        with self.assertRaisesRegex(
            ResearchError, "requires a signed supervisor terminal envelope",
        ):
            self.core.finalize_local_execution(
                refs=refs, execution_id=reserved["execution_id"],
                expected_version=10, owner_token="supervisor_recovered",
                request_hash=request_hash, terminal_state="cancelled",
                provider_side_effect_id="local_process_att_1",
                result_summary=(
                    "local process completed with verified terminal evidence"
                ),
                terminal_receipt={
                    "execution_id": reserved["execution_id"],
                    "execution_version": 11,
                    "request_hash": request_hash,
                    "state": "cancelled",
                    "provider_side_effect_id": "local_process_att_1",
                    "result_summary": (
                        "local process completed with verified terminal evidence"
                    ),
                    "observed_identity_hash": canonical_hash(identity),
                    "pgid": identity["pgid"], "return_code": -15,
                    "process_group_gone": True,
                    "termination_reason": "cancel_request",
                    "stdout": {
                        "path": "stdout.log", "sha256": empty_log_sha256,
                        "size_bytes": 0,
                    },
                    "stderr": {
                        "path": "stderr.log", "sha256": empty_log_sha256,
                        "size_bytes": 0,
                    },
                },
            )
        original_stdout = output_dir / "stdout.bound.log"
        (output_dir / "stdout.log").rename(original_stdout)
        (output_dir / "stdout.log").write_bytes(b"")
        with self.assertRaisesRegex(ResearchError, "log identity changed"):
            replacement_log_envelope = self.supervisor_issuer.issue(
                {
                    **supervisor_payload,
                    "stdout": {
                        "path": "stdout.log", "sha256": empty_log_sha256,
                        "size_bytes": 0,
                    },
                    "stderr": {
                        "path": "stderr.log", "sha256": empty_log_sha256,
                        "size_bytes": 0,
                    },
                },
                purpose="research.local-supervisor-terminal.v1",
            )
            self.core.consume_local_supervisor_terminal_envelope(
                refs=refs, envelope=replacement_log_envelope,
            )
        (output_dir / "stdout.log").unlink()
        original_stdout.rename(output_dir / "stdout.log")
        finalized = self.core.consume_local_supervisor_terminal_envelope(
            refs=refs, envelope=supervisor_envelope,
        )
        self.assertEqual((finalized["state"], finalized["version"]), ("cancelled", 11))
        self.assertEqual(
            tuple(self.conn.execute(
                "SELECT status,completed_at FROM prepared_action_execution_leases"
            ).fetchone())[:1],
            ("failed",),
        )
        self.assertEqual(
            tuple(self.conn.execute(
                """SELECT status,provider_side_effect_id,consumed_at
                   FROM prepared_actions WHERE action_id=?""",
                (action["action_id"],),
            ).fetchone())[:2],
            ("consumed", "local_process_att_local_1"),
        )
        with self.assertRaisesRegex(
            sqlite3.IntegrityError, "terminal evidence is immutable",
        ):
            self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET identity_json='{}' WHERE execution_id=?""",
                (reserved["execution_id"],),
            )
        self.conn.commit()
        with self.assertRaises(ResearchError) as revoked:
            self.core.authorize_execute_once(
                refs=refs, tool_id=tool_id,
                prepared_action_id=action["action_id"],
                approval_id=action["approval_id"], request_hash=request_hash,
            )
        self.assertEqual(
            revoked.exception.code,
            "research.execution_authorization_integrity_invalid",
        )

        # Exercise the real recovery coordinator against the real Core ledger.
        # No workload is started: one candidate is this test process and one is
        # a confirmed-absent PID used only for signal-zero existence probing.
        self.conn.execute("UPDATE runs SET status='running' WHERE run_id='run_1'")

        def stage_recovery_candidate(
            suffix: str, process_identity: Mapping[str, Any],
            *, attempt_suffix: str | None = None,
        ) -> Mapping[str, Any]:
            candidate_attempt_id = (
                f"att_recovery_{attempt_suffix or suffix}"
            )
            candidate_request_hash = canonical_hash({
                "attempt": candidate_attempt_id,
                "fixture": suffix,
                "argv_hash": process_identity["argv_hash"],
            })
            candidate_action = {
                **action,
                "action_id": f"pa_recovery_{suffix}",
                "approval_id": f"apr_recovery_{suffix}",
                "normalized_args_json": json.dumps(
                    {
                        "project_id": refs.project_id,
                        "request_hash": candidate_request_hash,
                        "tool_id": tool_id,
                    },
                    sort_keys=True,
                ),
                "idempotency_key": f"pa_recovery_{suffix}",
                "status": "approved",
                "provider_side_effect_id": None,
                "result_summary": None,
                "consumed_at": None,
            }
            candidate_action["action_hash"] = prepared_action_hash(
                candidate_action,
            )
            self.conn.execute(
                f"INSERT INTO prepared_actions({','.join(columns)}) "
                f"VALUES({','.join('?' for _ in columns)})",
                tuple(candidate_action[column] for column in columns),
            )
            self.conn.execute(
                """INSERT INTO approvals(
                       approval_id,task_id,run_id,tool_call_id,
                       requested_by_agent_id,approver_user_id,decision,reason,
                       subject_type,subject_id,subject_hash,expires_at,
                       created_at,decided_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    candidate_action["approval_id"], refs.task_id, refs.run_id,
                    None, refs.actor_id, "reviewer_1", "approved",
                    "exact local recovery fixture", "prepared_action",
                    candidate_action["action_id"],
                    candidate_action["action_hash"],
                    candidate_action["expires_at"],
                    candidate_action["created_at"],
                    candidate_action["approved_at"],
                ),
            )
            candidate_output = self.root / f"recovery-output-{suffix}"
            candidate_output.mkdir()
            for filename in ("stdout.log", "stderr.log"):
                (candidate_output / filename).write_bytes(b"")
            candidate_output_stat = candidate_output.stat()
            candidate_stdout_stat = (candidate_output / "stdout.log").stat()
            candidate_stderr_stat = (candidate_output / "stderr.log").stat()
            candidate_spec = {
                "argv_hash": process_identity["argv_hash"],
                "runtime_argv_hash": process_identity["argv_hash"],
                "argv_tail_hash": process_identity["argv_tail_hash"],
                "executable_sha256": process_identity["executable_sha256"],
                "executable_path": process_identity["executable_path"],
                "executable_device": process_identity["executable_device"],
                "executable_inode": process_identity["executable_inode"],
                "workdir": {
                    "path": str(workdir), "device": int(workdir_stat.st_dev),
                    "inode": int(workdir_stat.st_ino),
                },
                "workdir_hash": canonical_hash({
                    "path": str(workdir), "device": int(workdir_stat.st_dev),
                    "inode": int(workdir_stat.st_ino),
                }),
                "output_dir_name": candidate_output.name,
                "environment_value_hashes": {},
            }
            authorized_candidate = self.core.authorize_and_reserve_local_execution(
                refs=refs, attempt_id=candidate_attempt_id, tool_id=tool_id,
                prepared_action_id=candidate_action["action_id"],
                approval_id=candidate_action["approval_id"],
                request_hash=candidate_request_hash, spec=candidate_spec,
            )["execution"]
            claimed_candidate = self.core.claim_local_execution_spawn(
                refs=refs, execution_id=authorized_candidate["execution_id"],
                expected_version=1, owner_token=f"dead_owner_{suffix}",
                owner_lease_expires_at="2099-08-12T00:00:00Z",
            )
            output_bound_candidate = self.core.bind_local_output_identity(
                refs=refs, execution_id=authorized_candidate["execution_id"],
                expected_version=int(claimed_candidate["version"]),
                owner_token=f"dead_owner_{suffix}",
                output_identity={
                    "device": int(candidate_output_stat.st_dev),
                    "inode": int(candidate_output_stat.st_ino),
                    "stdout": {
                        "device": int(candidate_stdout_stat.st_dev),
                        "inode": int(candidate_stdout_stat.st_ino),
                        "mode": int(candidate_stdout_stat.st_mode),
                        "nlink": int(candidate_stdout_stat.st_nlink),
                    },
                    "stderr": {
                        "device": int(candidate_stderr_stat.st_dev),
                        "inode": int(candidate_stderr_stat.st_ino),
                        "mode": int(candidate_stderr_stat.st_mode),
                        "nlink": int(candidate_stderr_stat.st_nlink),
                    },
                },
            )
            launcher_bound_candidate = self.core.bind_local_launcher_identity(
                refs=refs, execution_id=authorized_candidate["execution_id"],
                expected_version=int(output_bound_candidate["version"]),
                owner_token=f"dead_owner_{suffix}", identity=process_identity,
            )
            released_candidate = self.core.mark_local_launcher_release_intent(
                refs=refs, execution_id=authorized_candidate["execution_id"],
                expected_version=int(launcher_bound_candidate["version"]),
                owner_token=f"dead_owner_{suffix}",
            )
            running_candidate = self.core.bind_local_process_identity(
                refs=refs, execution_id=authorized_candidate["execution_id"],
                expected_version=int(released_candidate["version"]),
                owner_token=f"dead_owner_{suffix}", identity=process_identity,
            )
            self.conn.execute(
                """UPDATE template_core_research_local_executions_v1
                   SET version=version+1,owner_lease_expires_at=?
                   WHERE execution_id=? AND version=?""",
                (
                    expired_owner_lease, authorized_candidate["execution_id"],
                    running_candidate["version"],
                ),
            )
            return self.core.get_local_execution(
                refs=refs, execution_id=authorized_candidate["execution_id"],
            )

        current_identity = local_process_identity(os.getpid()).public_snapshot()
        live_candidate = stage_recovery_candidate("live", current_identity)
        live_result = LocalExecutionRecoveryCoordinator(
            self.core,
        ).reconcile_startup()
        self.assertEqual(
            (
                live_result["scanned"], live_result["identity_reclaimed"],
                live_result["deferred"], live_result["processes_started"],
                live_result["signals_sent"],
            ),
            (1, 1, 0, 0, 0),
        )
        self.assertEqual(
            live_result["results"][0]["detail_code"],
            "exact_target_reclaimed_supervision_deferred",
        )
        recovered_live = self.core.get_local_execution(
            refs=refs, execution_id=live_candidate["execution_id"],
        )
        self.assertEqual((recovered_live["state"], recovered_live["version"]), ("running", 8))
        self.assertTrue(recovered_live["owner_token"].startswith("local_recovery_"))
        self.assertEqual(recovered_live["identity"], current_identity)
        with self.assertRaises(ResearchError) as active_lease_error:
            self.core.get_expired_local_execution_for_attempt(
                refs=refs, attempt_id="att_recovery_live",
            )
        self.assertEqual(
            active_lease_error.exception.code,
            "research.local_execution_reconcile_conflict",
        )

        absent_pid = 987_654_321
        with self.assertRaises(ProcessLookupError):
            os.kill(absent_pid, 0)
        absent_identity = {
            **current_identity,
            "pid": absent_pid, "ppid": 1, "pgid": absent_pid,
            "session_id": absent_pid,
            "process_start_identity": "absent:recovery:fixture",
        }
        absent_candidate = stage_recovery_candidate("absent", absent_identity)
        absent_result = LocalExecutionRecoveryCoordinator(
            self.core,
        ).reconcile_startup()
        self.assertEqual(
            (
                absent_result["scanned"], absent_result["identity_reclaimed"],
                absent_result["deferred"], absent_result["processes_started"],
                absent_result["signals_sent"],
            ),
            (1, 0, 1, 0, 0),
        )
        self.assertEqual(
            (
                absent_result["results"][0]["probe_outcome"],
                absent_result["results"][0]["detail_code"],
            ),
            ("absent", "target_identity_not_adoptable"),
        )
        deferred_absent = self.core.get_local_execution(
            refs=refs, execution_id=absent_candidate["execution_id"],
        )
        self.assertEqual(
            (
                deferred_absent["state"], deferred_absent["version"],
                deferred_absent["owner_token"],
                deferred_absent["terminal_receipt"],
            ),
            ("running", 7, "dead_owner_absent", None),
        )
        self.conn.execute(
            """UPDATE template_core_research_local_executions_v1
               SET version=version+1,
                   owner_lease_expires_at='2099-08-12T00:00:00Z'
               WHERE execution_id=?""",
            (absent_candidate["execution_id"],),
        )

        # A target that changes between the first and confirmation probes must
        # retain its prior owner. Only a deferred observation may be appended.
        probe_race_candidate = stage_recovery_candidate(
            "probe_race", current_identity,
        )
        probe_race_before = self.core.get_local_execution(
            refs=refs, execution_id=probe_race_candidate["execution_id"],
        )
        observations_before_probe_race = self.conn.execute(
            """SELECT COUNT(*)
               FROM template_core_research_local_recovery_observations_v1
               WHERE execution_id=?""",
            (probe_race_candidate["execution_id"],),
        ).fetchone()[0]
        probe_calls = 0

        def changing_identity_probe(pid):
            nonlocal probe_calls
            probe_calls += 1
            if probe_calls == 1:
                return local_process_identity(pid)
            raise ResearchError(
                "research.process_identity_unavailable",
                "target identity changed before recovery claim",
            )

        probe_race_result = LocalExecutionRecoveryCoordinator(
            self.core, identity_probe=changing_identity_probe,
        ).reconcile_once(probe_race_candidate)
        self.assertEqual(
            (
                probe_race_result["decision"],
                probe_race_result["probe_outcome"],
                probe_race_result["detail_code"],
            ),
            ("deferred", "unavailable", "pre_claim_identity_changed"),
        )
        probe_race_after = self.core.get_local_execution(
            refs=refs, execution_id=probe_race_candidate["execution_id"],
        )
        stable_recovery_fields = (
            "state", "version", "owner_token", "owner_lease_expires_at",
        )
        self.assertEqual(
            tuple(probe_race_after[field] for field in stable_recovery_fields),
            tuple(probe_race_before[field] for field in stable_recovery_fields),
        )
        probe_race_observations = self.conn.execute(
            """SELECT decision,detail_code
               FROM template_core_research_local_recovery_observations_v1
               WHERE execution_id=? ORDER BY created_at,observation_id""",
            (probe_race_candidate["execution_id"],),
        ).fetchall()
        self.assertEqual(
            len(probe_race_observations), observations_before_probe_race + 1,
        )
        self.assertEqual(
            tuple(probe_race_observations[-1]),
            ("deferred", "pre_claim_identity_changed"),
        )
        self.conn.execute(
            """UPDATE template_core_research_local_executions_v1
               SET version=version+1,
                   owner_lease_expires_at='2099-08-12T00:00:00Z'
               WHERE execution_id=?""",
            (probe_race_candidate["execution_id"],),
        )

        first_live = stage_recovery_candidate("race_a", current_identity)
        second_live = stage_recovery_candidate("race_b", current_identity)
        stale_candidates = self.core.list_expired_local_executions()
        self.assertEqual(
            {item["execution_id"] for item in stale_candidates},
            {first_live["execution_id"], second_live["execution_id"]},
        )
        coordinator_a = LocalExecutionRecoveryCoordinator(self.core)
        won = coordinator_a.reconcile_once(stale_candidates[0])
        self.assertEqual(won["decision"], "identity_reclaimed")
        winning_execution_id = stale_candidates[0]["execution_id"]
        winning_owner = self.core.get_local_execution(
            refs=refs, execution_id=winning_execution_id,
        )["owner_token"]

        class SnapshotAuthority:
            def list_expired_local_executions(inner_self, *, limit=100):
                return stale_candidates[:limit]

            def __getattr__(inner_self, name):
                return getattr(self.core, name)

        raced = LocalExecutionRecoveryCoordinator(
            SnapshotAuthority(),
        ).reconcile_startup()
        self.assertEqual(
            (
                raced["scanned"], raced["identity_reclaimed"],
                raced["deferred"], raced["processes_started"],
                raced["signals_sent"],
            ),
            (2, 1, 1, 0, 0),
        )
        self.assertEqual(
            (
                raced["results"][0]["detail_code"],
                raced["results"][0]["error_code"],
                raced["results"][1]["detail_code"],
            ),
            (
                "candidate_reconcile_conflict",
                "research.local_execution_reclaim_conflict",
                "exact_target_reclaimed_supervision_deferred",
            ),
        )
        self.assertEqual(
            self.core.get_local_execution(
                refs=refs, execution_id=winning_execution_id,
            )["owner_token"],
            winning_owner,
        )

        # The production operation wrapper must bind one exact local attempt,
        # atomically sign the result, and replay by immutable observation
        # readback instead of probing or mutating the process a second time.
        self.conn.execute(
            """UPDATE template_core_research_local_executions_v1
               SET version=version+1,owner_lease_expires_at=?
               WHERE execution_id=?""",
            (expired_owner_lease, absent_candidate["execution_id"]),
        )
        reconcile_handlers = build_research_write_handlers(
            local_recovery_authority=self.core,
        )
        self.assertEqual(
            set(reconcile_handlers), {"budgets/evaluate", "attempts/reconcile"},
        )
        operation = "attempts/reconcile"
        reconcile_request = {
            "operation": operation,
            "body": {
                "idempotency_key": "reconcile_absent_once",
                "requested_at": "2026-08-12T00:10:00Z",
                "attempt_id": "att_recovery_absent",
            },
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
        }
        reconcile_request_hash = canonical_hash(reconcile_request)
        governed_reconcile = GovernedResearchOperationsCore(
            self.conn, issuer=self.issuer,
            receipt_verifier=self.public_verifier,
            write_handlers={operation: reconcile_handlers[operation]},
            read_handlers={},
        )
        first_reconcile_receipt = governed_reconcile.execute_research_once(
            operation=operation, request=reconcile_request, refs=refs,
            request_hash=reconcile_request_hash,
        )
        self.assertEqual(
            (
                first_reconcile_receipt["payload"]["decision"],
                first_reconcile_receipt["payload"]["processes_started"],
                first_reconcile_receipt["payload"]["signals_sent"],
                first_reconcile_receipt["payload"][
                    "external_side_effects_performed"
                ],
            ),
            ("deferred", 0, 0, False),
        )
        observation_count = self.conn.execute(
            """SELECT COUNT(*)
               FROM template_core_research_local_recovery_observations_v1
               WHERE execution_id=?""",
            (absent_candidate["execution_id"],),
        ).fetchone()[0]
        replayed_reconcile_receipt = governed_reconcile.execute_research_once(
            operation=operation, request=reconcile_request, refs=refs,
            request_hash=reconcile_request_hash,
        )
        self.assertEqual(
            replayed_reconcile_receipt["receipt_hash"],
            first_reconcile_receipt["receipt_hash"],
        )
        self.assertEqual(
            self.conn.execute(
                """SELECT COUNT(*)
                   FROM template_core_research_local_recovery_observations_v1
                   WHERE execution_id=?""",
                (absent_candidate["execution_id"],),
            ).fetchone()[0],
            observation_count,
        )
        foreign_refs = CoreRefs(
            "ws_other", refs.project_id, refs.task_id, refs.plan_id,
            refs.run_id, refs.actor_id,
        )
        with self.assertRaises(ResearchError) as foreign_scope_error:
            self.core.get_expired_local_execution_for_attempt(
                refs=foreign_refs, attempt_id="att_recovery_absent",
            )
        self.assertEqual(
            foreign_scope_error.exception.code,
            "research.local_execution_not_found",
        )
        with self.assertRaisesRegex(ResearchError, "idempotency conflict"):
            changed_request = {
                **reconcile_request,
                "body": {
                    **reconcile_request["body"],
                    "attempt_id": "att_recovery_race_a",
                },
            }
            governed_reconcile.execute_research_once(
                operation=operation, request=changed_request, refs=refs,
                request_hash=canonical_hash(changed_request),
            )

        receipt_failure_candidate = stage_recovery_candidate(
            "receipt_fail", current_identity,
        )
        failure_operation_request = {
            **reconcile_request,
            "body": {
                "idempotency_key": "reconcile_receipt_failure",
                "requested_at": "2026-08-12T00:11:00Z",
                "attempt_id": "att_recovery_receipt_fail",
            },
        }
        failure_operation_hash = canonical_hash(failure_operation_request)

        class FailingRecoveryReceiptIssuer:
            receipt_verifier = self.public_verifier

            def issue_audited(inner_self, *args, **kwargs):
                self.issuer.issue_audited(*args, **kwargs)
                raise RuntimeError("simulated recovery receipt loss")

        failing_reconcile = GovernedResearchOperationsCore(
            self.conn, issuer=FailingRecoveryReceiptIssuer(),
            receipt_verifier=self.public_verifier,
            write_handlers={operation: reconcile_handlers[operation]},
            read_handlers={},
        )
        audit_count_before_failure = self.conn.execute(
            "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
        ).fetchone()[0]
        observation_count_before_failure = self.conn.execute(
            "SELECT COUNT(*) FROM template_core_research_local_recovery_observations_v1"
        ).fetchone()[0]
        with self.assertRaisesRegex(RuntimeError, "recovery receipt loss"):
            failing_reconcile.execute_research_once(
                operation=operation, request=failure_operation_request,
                refs=refs, request_hash=failure_operation_hash,
            )
        rolled_back_candidate = self.core.get_local_execution(
            refs=refs, execution_id=receipt_failure_candidate["execution_id"],
        )
        self.assertEqual(
            (
                rolled_back_candidate["version"],
                rolled_back_candidate["owner_token"],
            ),
            (
                receipt_failure_candidate["version"],
                receipt_failure_candidate["owner_token"],
            ),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
            ).fetchone()[0],
            audit_count_before_failure,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_local_recovery_observations_v1"
            ).fetchone()[0],
            observation_count_before_failure,
        )
        self.assertIsNone(
            self.conn.execute(
                """SELECT 1 FROM template_research_operations_v1
                   WHERE request_hash=?""",
                (failure_operation_hash,),
            ).fetchone()
        )
        recovered_after_receipt_failure = governed_reconcile.execute_research_once(
            operation=operation, request=failure_operation_request, refs=refs,
            request_hash=failure_operation_hash,
        )
        self.assertEqual(
            recovered_after_receipt_failure["payload"]["decision"],
            "identity_reclaimed",
        )
        stage_recovery_candidate(
            "ambiguous_a", current_identity, attempt_suffix="ambiguous",
        )
        with self.assertRaisesRegex(
            sqlite3.IntegrityError, "workspace_id.*project_id.*attempt_id",
        ):
            stage_recovery_candidate(
                "ambiguous_b", current_identity, attempt_suffix="ambiguous",
            )

    def test_governed_operation_replays_exact_request_and_rejects_drift(self) -> None:
        calls: list[str] = []

        class CountingIssuer:
            def __init__(inner_self, delegate):
                inner_self.delegate = delegate
                inner_self.calls = 0

            def issue_audited(inner_self, *args, **kwargs):
                inner_self.calls += 1
                return inner_self.delegate.issue_audited(*args, **kwargs)

        class UseCase(GovernedResearchUseCase):
            timeout_seconds = 30

            def execute_once(inner_self, *, request, refs, request_hash):
                calls.append(str(request["body"]["value"]))
                return {
                    "result_ref": "artifact_1",
                    "committed_at": "2026-08-12T00:00:00Z",
                }

            def reconcile(inner_self, *, request, refs, request_hash):
                calls.append("reconcile")
                return {
                    "result_ref": "artifact_1",
                    "committed_at": "2026-08-12T00:00:00Z",
                }

        counting_issuer = CountingIssuer(self.issuer)
        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=counting_issuer,
            receipt_verifier=self.public_verifier,
            write_handlers={"budgets/evaluate": UseCase()},
            read_handlers={"settings": lambda resource, refs: {"state": "ready"}},
        )
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": "budgets/evaluate",
            "body": {"idempotency_key": "op_1", "value": 1},
            "workspace_id": "ws_1",
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
            "actor_id": "agent_1",
        }
        request["body"]["requested_at"] = "2026-08-12T00:00:00Z"
        first = operations.execute_research_once(
            operation="budgets/evaluate",
            request=request,
            refs=refs,
            request_hash=canonical_hash(request),
        )
        second = operations.execute_research_once(
            operation="budgets/evaluate",
            request=request,
            refs=refs,
            request_hash=canonical_hash(request),
        )
        self.assertEqual(calls, ["1"])
        self.assertEqual(counting_issuer.calls, 1)
        self.assertEqual(first, second)
        drift = {**request, "body": {"idempotency_key": "op_1", "value": 2}}
        with self.assertRaisesRegex(ValueError, "idempotency"):
            operations.execute_research_once(
                operation="budgets/evaluate",
                request=drift,
                refs=refs,
                request_hash=canonical_hash(drift),
            )
        self.assertEqual(operations.query_research(resource="settings", refs=refs)["state"], "ready")
        with self.assertRaisesRegex(RuntimeError, "not mounted"):
            operations.query_research(resource="memory", refs=refs)
        for field, value in (
            ("operation", "attempts/execute"),
            ("workspace_id", "ws_other"),
            ("project_id", "prj_other"),
            ("task_id", "task_other"),
            ("plan_id", "plan_other"),
            ("run_id", "run_other"),
            ("actor_id", "agent_other"),
        ):
            changed = {**request, field: value}
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "scope"):
                operations.execute_research_once(
                    operation="budgets/evaluate",
                    request=changed,
                    refs=refs,
                    request_hash=canonical_hash(changed),
                )

    def test_sqlite_operation_commits_domain_history_outbox_and_receipt_atomically(self) -> None:
        calls: list[str] = []

        class SqliteUseCase(GovernedResearchUseCase):
            timeout_seconds = 5
            transaction_mode = "sqlite"

            def execute_once(inner_self, *, request, refs, request_hash):
                calls.append("execute")
                self.core.transact_domain_records_and_events(
                    namespace="research_lab",
                    workspace_id=refs.workspace_id,
                    operations=(self.operation({"idempotency_key": "domain_sqlite_1"}),),
                    events=(self.event(),),
                )
                return {
                    "result_ref": "exp_1",
                    "committed_at": "2026-08-12T00:00:00Z",
                }

            def reconcile(inner_self, *, request, refs, request_hash):
                calls.append("reconcile")
                raise AssertionError("exact replay must not reconcile")

        operation = "budgets/evaluate"
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": operation,
            "body": {
                "idempotency_key": "sqlite_operation_1",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
        }
        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers={operation: SqliteUseCase()},
            read_handlers={},
        )
        first = operations.execute_research_once(
            operation=operation, request=request, refs=refs,
            request_hash=canonical_hash(request),
        )
        second = operations.execute_research_once(
            operation=operation, request=request, refs=refs,
            request_hash=canonical_hash(request),
        )
        self.assertEqual(first, second)
        self.assertEqual(calls, ["execute"])
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM template_research_operations_v1"
            ).fetchone()[0],
            "committed",
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_domain_records_v1").fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_domain_record_history_v1").fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_domain_outbox_v1").fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_core_receipt_audit_v1").fetchone()[0],
            3,
        )

    def test_real_attempt_claim_and_invalidation_handlers_commit_through_core_atomically(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE tasks(task_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL);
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
            INSERT INTO tasks VALUES('task_1','ws_1');
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO agent_plans VALUES(
              'plan_1','ws_1','task_1','run_1','agent_1','approved'
            );
            INSERT INTO runs VALUES(
              'run_1','ws_1','task_1','agent_1','plan_1','running'
            );
            """
        )
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        repository = ResearchRepository(self.core, self.public_verifier)
        service = ResearchService(
            repository, now=lambda: "2026-08-12T00:00:00Z",
        )
        self.core.configure_research_compute_target(
            workspace_id=refs.workspace_id,
            project_id=refs.project_id,
            compute_target_id="local_cpu",
            executor="local",
            budget_allowed=True,
            concurrency_allowed=True,
            retry_allowed=True,
            approval_satisfied=True,
            max_attempt_number=3,
            configured_at="2026-08-12T00:00:00Z",
        )
        protocol_hash = "2" * 64
        statement = "candidate wins"
        statement_hash = canonical_hash({"statement": statement})

        def authority(authority_kind: str, record_id: str, **payload) -> None:
            self.core.register_core_authority_record(
                authority=authority_kind,
                record_id=record_id,
                workspace_id=refs.workspace_id,
                project_id=refs.project_id,
                payload={
                    "workspace_id": refs.workspace_id,
                    "project_id": refs.project_id,
                    f"{authority_kind}_id": record_id,
                    **payload,
                },
                created_at="2026-08-12T00:00:00Z",
            )

        authority(
            "identity", "reviewer_1", claim_review_permission_id="permission_claim_1",
        )
        authority(
            "permission", "permission_claim_1",
            action="research_lab.permission.claim.review", decision="allow",
            actor_id="reviewer_1", template_id="research_lab", scope="project",
            scope_id=refs.project_id,
        )
        authority(
            "run", refs.run_id, status="completed", plan_id=refs.plan_id,
            task_id=refs.task_id,
        )
        repository.put(
            kind="protocol", record_id="protocol_1", refs=refs,
            value={
                "protocol_id": "protocol_1", "protocol_hash": protocol_hash,
                "stage": "confirmatory", "code_commit": "1" * 40,
                "dataset_version": "dataset-v1", "environment_lock_hash": "3" * 64,
                "primary_metric": "accuracy",
                "configuration": {"metric_direction": "maximize"},
                "idempotency_key": "fixture_protocol",
                "created_at": "2026-08-12T00:00:00Z",
            },
        )
        evidence = []
        for index, (role, seed) in enumerate(
            (("baseline", 7), ("baseline", 11), ("candidate", 7), ("candidate", 11))
        ):
            trial_id = f"trial_{index}"
            attempt_id = f"attempt_{index}"
            metric_id = f"metric_{index}"
            figure_id = f"figure_{index}"
            evaluation_id = f"evaluation_{index}"
            repository.put_many(
                refs=refs,
                operations=(
                    {
                        "kind": "trial", "record_id": trial_id,
                        "value": {
                            "trial_id": trial_id, "protocol_id": "protocol_1",
                            "protocol_hash": protocol_hash, "seed": seed,
                            "parameters": {"role": role}, "state": "completed",
                            "idempotency_key": f"fixture_trial_{index}",
                            "created_at": "2026-08-12T00:00:00Z",
                        },
                    },
                    {
                        "kind": "job_attempt", "record_id": attempt_id,
                        "value": {
                            "job_attempt_id": attempt_id, "trial_id": trial_id,
                            "protocol_id": "protocol_1", "run_id": refs.run_id,
                            "state": "completed",
                            "idempotency_key": f"fixture_attempt_{index}",
                            "created_at": "2026-08-12T00:00:00Z",
                        },
                    },
                ),
            )
            for artifact_id in (metric_id, figure_id):
                authority(
                    "artifact", artifact_id, run_id=refs.run_id,
                    job_attempt_id=attempt_id, sha256_verified=True,
                )
            authority(
                "evaluation", evaluation_id, run_id=refs.run_id,
                job_attempt_id=attempt_id, metric_artifact_id=metric_id,
                figure_table_artifact_id=figure_id, reviewer_id="reviewer_1",
                claim_id="claim_1", claim_statement_hash=statement_hash,
                protocol_hash=protocol_hash, metric_name="accuracy",
                metric_direction="maximize", supports_claim=True,
                support_strength="strong", status="passed",
            )
            evidence.append({
                "evidence_id": f"evidence_{index}", "protocol_hash": protocol_hash,
                "code_commit": "1" * 40, "dataset_version": "dataset-v1",
                "environment_lock_hash": "3" * 64, "seed": seed,
                "run_id": refs.run_id, "job_attempt_id": attempt_id,
                "metric_artifact_id": metric_id,
                "figure_table_artifact_id": figure_id,
                "evaluation_id": evaluation_id, "role": role,
            })

        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers=build_research_write_handlers(service=service),
            read_handlers={},
        )
        repository.put(
            kind="trial", record_id="trial_reserve", refs=refs,
            value={
                "trial_id": "trial_reserve", "experiment_id": "experiment_reserve",
                "protocol_id": "protocol_1", "protocol_hash": protocol_hash,
                "seed": 7, "parameters": {"role": "candidate"}, "state": "queued",
                "attempt_count": 0, "idempotency_key": "fixture_trial_reserve",
                "created_at": "2026-08-12T00:00:00Z",
            },
        )
        reservation_request = {
            "operation": "attempts/start",
            "body": {
                "idempotency_key": "operation_attempt_1",
                "requested_at": "2026-08-12T00:00:00Z",
                "trial_id": "trial_reserve", "executor": "local",
                "compute_target_id": "local_cpu",
            },
            "workspace_id": refs.workspace_id, "project_id": refs.project_id,
            "task_id": refs.task_id, "plan_id": refs.plan_id,
            "run_id": refs.run_id, "actor_id": refs.actor_id,
        }
        reservation = operations.execute_research_once(
            operation="attempts/start", request=reservation_request, refs=refs,
            request_hash=canonical_hash(reservation_request),
        )
        self.assertEqual(
            (reservation["payload"]["state"], reservation["payload"]["executor_started"]),
            ("prepared", False),
        )
        self.assertEqual(
            reservation,
            operations.execute_research_once(
                operation="attempts/start", request=reservation_request, refs=refs,
                request_hash=canonical_hash(reservation_request),
            ),
        )
        claim_request = {
            "operation": "claims/decide",
            "body": {
                "idempotency_key": "operation_claim_1",
                "requested_at": "2026-08-12T00:00:00Z", "claim_id": "claim_1",
                "statement": statement, "stage": "confirmatory",
                "evidence": evidence, "reviewer_id": "reviewer_1",
            },
            "workspace_id": refs.workspace_id, "project_id": refs.project_id,
            "task_id": refs.task_id, "plan_id": refs.plan_id,
            "run_id": refs.run_id, "actor_id": refs.actor_id,
        }
        first = operations.execute_research_once(
            operation="claims/decide", request=claim_request, refs=refs,
            request_hash=canonical_hash(claim_request),
        )
        counts_after_claim = tuple(self.conn.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0] for table in (
            "template_domain_records_v1", "template_domain_record_history_v1",
            "template_domain_outbox_v1", "template_core_receipt_audit_v1",
        ))
        replay = operations.execute_research_once(
            operation="claims/decide", request=claim_request, refs=refs,
            request_hash=canonical_hash(claim_request),
        )
        self.assertEqual(first, replay)
        self.assertEqual(
            counts_after_claim,
            tuple(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                  for table in (
                      "template_domain_records_v1", "template_domain_record_history_v1",
                      "template_domain_outbox_v1", "template_core_receipt_audit_v1",
                  )),
        )
        claim = repository.require(
            kind="research_claim", record_id="claim_1",
            workspace_id=refs.workspace_id, project_id=refs.project_id,
        )
        self.assertEqual((claim["status"], len(claim["claim_evidence_ids"])), ("supported", 4))

        root_evidence_id = claim["claim_evidence_ids"][0]
        invalidation_request = {
            "operation": "evidence/invalidate",
            "body": {
                "idempotency_key": "operation_invalidate_1",
                "requested_at": "2026-08-12T00:01:00Z",
                "root_evidence_id": root_evidence_id,
                "reason": "artifact withdrawn",
            },
            "workspace_id": refs.workspace_id, "project_id": refs.project_id,
            "task_id": refs.task_id, "plan_id": refs.plan_id,
            "run_id": refs.run_id, "actor_id": refs.actor_id,
        }
        invalidated = operations.execute_research_once(
            operation="evidence/invalidate", request=invalidation_request, refs=refs,
            request_hash=canonical_hash(invalidation_request),
        )
        self.assertEqual(invalidated["payload"]["affected_count"], 2)
        self.assertEqual(
            repository.require(
                kind="research_claim", record_id="claim_1",
                workspace_id=refs.workspace_id, project_id=refs.project_id,
            )["status"],
            "invalidated",
        )
        self.assertEqual(
            self.conn.execute(
                """SELECT COUNT(*) FROM template_research_operations_v1
                   WHERE operation IN ('attempts/start','claims/decide','evidence/invalidate')
                     AND status='committed'"""
            ).fetchone()[0],
            3,
        )

    def test_sqlite_operation_failure_rolls_back_every_governed_effect(self) -> None:
        class FailingOperationIssuer:
            def issue_audited(inner_self, conn, payload, *, purpose, created_at):
                if purpose == "research.operation-execute.v1":
                    raise RuntimeError("operation receipt failed")
                return self.issuer.issue_audited(
                    conn, payload, purpose=purpose, created_at=created_at,
                )

        class SqliteUseCase(GovernedResearchUseCase):
            timeout_seconds = 5
            transaction_mode = "sqlite"

            def execute_once(inner_self, *, request, refs, request_hash):
                self.core.transact_domain_records_and_events(
                    namespace="research_lab",
                    workspace_id=refs.workspace_id,
                    operations=(self.operation({"idempotency_key": "domain_sqlite_fail"}),),
                    events=(self.event(),),
                )
                return {
                    "result_ref": "exp_1",
                    "committed_at": "2026-08-12T00:00:00Z",
                }

            def reconcile(inner_self, *, request, refs, request_hash):
                raise AssertionError("new atomic request cannot reconcile")

        operation = "budgets/evaluate"
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": operation,
            "body": {
                "idempotency_key": "sqlite_operation_fail",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
        }
        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=FailingOperationIssuer(),
            write_handlers={operation: SqliteUseCase()},
            read_handlers={},
        )
        with self.assertRaisesRegex(RuntimeError, "operation receipt failed"):
            operations.execute_research_once(
                operation=operation, request=request, refs=refs,
                request_hash=canonical_hash(request),
            )
        for table in (
            "template_research_operations_v1",
            "template_domain_records_v1",
            "template_domain_record_history_v1",
            "template_domain_outbox_v1",
            "template_core_receipt_audit_v1",
            "audit_logs",
        ):
            with self.subTest(table=table):
                self.assertEqual(
                    self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                    0,
                )

    def test_sqlite_operation_joins_caller_transaction_without_committing_it(self) -> None:
        class SqliteUseCase(GovernedResearchUseCase):
            timeout_seconds = 5
            transaction_mode = "sqlite"

            def execute_once(inner_self, *, request, refs, request_hash):
                return {
                    "result_ref": "internal",
                    "committed_at": "2026-08-12T00:00:00Z",
                }

            def reconcile(inner_self, *, request, refs, request_hash):
                raise AssertionError("new atomic request cannot reconcile")

        operation = "budgets/evaluate"
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": operation,
            "body": {
                "idempotency_key": "sqlite_caller_transaction",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
        }
        operations = GovernedResearchOperationsCore(
            self.conn, issuer=self.issuer,
            write_handlers={operation: SqliteUseCase()}, read_handlers={},
        )
        self.conn.execute("BEGIN")
        self.conn.execute(
            "INSERT INTO template_core_projects_v1 VALUES(?,?,?,?)",
            ("ws_parent", "prj_parent", "active", "2026-08-12T00:00:00Z"),
        )
        operations.execute_research_once(
            operation=operation, request=request, refs=refs,
            request_hash=canonical_hash(request),
        )
        self.assertTrue(self.conn.in_transaction)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_research_operations_v1").fetchone()[0],
            1,
        )
        self.conn.rollback()
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_research_operations_v1").fetchone()[0],
            0,
        )
        self.assertIsNone(
            self.conn.execute(
                "SELECT 1 FROM template_core_projects_v1 WHERE workspace_id='ws_parent'"
            ).fetchone()
        )

    def test_sqlite_handler_cannot_commit_or_rollback_the_atomic_scope(self) -> None:
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        for transaction_action in ("commit", "rollback"):
            class BreakingUseCase(GovernedResearchUseCase):
                timeout_seconds = 5
                transaction_mode = "sqlite"

                def execute_once(inner_self, *, request, refs, request_hash):
                    self.conn.execute(
                        """INSERT INTO template_core_projects_v1(
                               workspace_id,project_id,status,created_at
                           ) VALUES(?,?,'active','2026-08-12T00:00:00Z')""",
                        (
                            f"ws_handler_{transaction_action}",
                            f"prj_handler_{transaction_action}",
                        ),
                    )
                    getattr(self.conn, transaction_action)()
                    return {"committed_at": "2026-08-12T00:00:00Z"}

                def reconcile(inner_self, *, request, refs, request_hash):
                    raise AssertionError("new request cannot reconcile")

            operation = f"budgets/{transaction_action}"
            request = {
                "operation": operation,
                "body": {
                    "idempotency_key": f"handler_{transaction_action}",
                    "requested_at": "2026-08-12T00:00:00Z",
                },
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
            }
            operations = GovernedResearchOperationsCore(
                self.conn, issuer=self.issuer,
                write_handlers={operation: BreakingUseCase()}, read_handlers={},
            )
            self.conn.execute("BEGIN")
            self.conn.execute(
                "INSERT INTO template_core_projects_v1 VALUES(?,?,?,?)",
                (
                    f"ws_parent_{transaction_action}",
                    f"prj_parent_{transaction_action}",
                    "active", "2026-08-12T00:00:00Z",
                ),
            )
            with self.subTest(transaction_action=transaction_action), self.assertRaises(
                sqlite3.DatabaseError
            ):
                operations.execute_research_once(
                    operation=operation, request=request, refs=refs,
                    request_hash=canonical_hash(request),
                )
            self.assertTrue(self.conn.in_transaction)
            self.assertIsNotNone(
                self.conn.execute(
                    "SELECT 1 FROM template_core_projects_v1 WHERE workspace_id=?",
                    (f"ws_parent_{transaction_action}",),
                ).fetchone()
            )
            self.assertIsNone(
                self.conn.execute(
                    "SELECT 1 FROM template_core_projects_v1 WHERE workspace_id=?",
                    (f"ws_handler_{transaction_action}",),
                ).fetchone()
            )
            self.assertEqual(
                self.conn.execute(
                    "SELECT COUNT(*) FROM template_research_operations_v1"
                ).fetchone()[0],
                0,
            )
            self.conn.rollback()

    def test_register_project_never_commits_a_caller_transaction(self) -> None:
        self.conn.execute("BEGIN")
        self.conn.execute(
            "INSERT INTO template_core_projects_v1 VALUES(?,?,?,?)",
            ("ws_parent", "prj_parent", "active", "2026-08-12T00:00:00Z"),
        )
        self.core.register_project(
            workspace_id="ws_child", project_id="prj_child",
            created_at="2026-08-12T00:00:00Z",
        )
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        for workspace_id in ("ws_parent", "ws_child"):
            self.assertIsNone(
                self.conn.execute(
                    "SELECT 1 FROM template_core_projects_v1 WHERE workspace_id=?",
                    (workspace_id,),
                ).fetchone()
            )

    def test_external_operation_rejects_caller_owned_transaction_before_handler(self) -> None:
        calls: list[str] = []

        class ExternalUseCase(GovernedResearchUseCase):
            timeout_seconds = 5

            def execute_once(inner_self, *, request, refs, request_hash):
                calls.append("execute")
                raise AssertionError("external handler must not run")

            def reconcile(inner_self, *, request, refs, request_hash):
                calls.append("reconcile")
                raise AssertionError("external handler must not run")

        operation = "runtime/dispatch"
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": operation,
            "body": {
                "idempotency_key": "external_caller_transaction",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
        }
        operations = GovernedResearchOperationsCore(
            self.conn, issuer=self.issuer,
            write_handlers={operation: ExternalUseCase()}, read_handlers={},
        )
        self.conn.execute("BEGIN")
        with self.assertRaisesRegex(RuntimeError, "caller-owned"):
            operations.execute_research_once(
                operation=operation, request=request, refs=refs,
                request_hash=canonical_hash(request),
            )
        self.assertEqual(calls, [])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM template_research_operations_v1").fetchone()[0],
            0,
        )
        self.conn.rollback()

    def test_preflight_failures_leave_no_intent_or_handler_calls(self) -> None:
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        for error in (
            ResearchError("research.preflight_denied", "preflight denied"),
            ValueError("invalid preflight request"),
        ):
            with self.subTest(error=type(error).__name__):
                calls: list[str] = []

                class RejectedUseCase(GovernedResearchUseCase):
                    timeout_seconds = 30

                    def preflight(inner_self, *, request, refs, request_hash):
                        calls.append("preflight")
                        raise error

                    def execute_once(inner_self, *, request, refs, request_hash):
                        calls.append("execute")
                        raise AssertionError("rejected preflight must not execute")

                    def reconcile(inner_self, *, request, refs, request_hash):
                        calls.append("reconcile")
                        raise AssertionError("rejected preflight must not reconcile")

                operation = f"attempts/preflight-{type(error).__name__.lower()}"
                request = {
                    "operation": operation,
                    "body": {
                        "idempotency_key": f"preflight_{type(error).__name__}",
                        "requested_at": "2026-08-12T00:00:00Z",
                    },
                    "workspace_id": "ws_1",
                    "project_id": "prj_1",
                    "task_id": "task_1",
                    "plan_id": "plan_1",
                    "run_id": "run_1",
                    "actor_id": "agent_1",
                }
                operations = GovernedResearchOperationsCore(
                    self.conn,
                    issuer=self.issuer,
                    write_handlers={operation: RejectedUseCase()},
                    read_handlers={},
                )
                with self.assertRaises(type(error)):
                    operations.execute_research_once(
                        operation=operation,
                        request=request,
                        refs=refs,
                        request_hash=canonical_hash(request),
                    )
                self.assertEqual(calls, ["preflight"])
                self.assertEqual(
                    self.conn.execute(
                        "SELECT COUNT(*) FROM template_research_operations_v1"
                    ).fetchone()[0],
                    0,
                )

    def test_preflight_cannot_mutate_request_hash_or_core_scope(self) -> None:
        calls: list[tuple[str, str, str]] = []

        class MutatingUseCase(GovernedResearchUseCase):
            timeout_seconds = 30

            def preflight(inner_self, *, request, refs, request_hash):
                calls.append((request_hash, request["workspace_id"], refs.workspace_id))
                request["body"]["value"] = "mutated"
                request["workspace_id"] = "ws_other"
                object.__setattr__(refs, "workspace_id", "ws_other")

            def execute_once(inner_self, *, request, refs, request_hash):
                raise AssertionError("mutating preflight must not execute")

            def reconcile(inner_self, *, request, refs, request_hash):
                raise AssertionError("mutating preflight must not reconcile")

        operation = "attempts/preflight-mutation"
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": operation,
            "body": {
                "idempotency_key": "preflight_mutation_1",
                "requested_at": "2026-08-12T00:00:00Z",
                "value": "original",
            },
            "workspace_id": "ws_1",
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
            "actor_id": "agent_1",
        }
        request_hash = canonical_hash(request)
        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers={operation: MutatingUseCase()},
            read_handlers={},
        )
        with self.assertRaisesRegex(ValueError, "preflight mutated Core scope"):
            operations.execute_research_once(
                operation=operation,
                request=request,
                refs=refs,
                request_hash=request_hash,
            )
        self.assertEqual(calls, [(request_hash, "ws_1", "ws_1")])
        self.assertEqual(request["body"]["value"], "original")
        self.assertEqual(request["workspace_id"], "ws_1")
        self.assertEqual(refs.workspace_id, "ws_1")
        self.assertEqual(canonical_hash(request), request_hash)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_research_operations_v1"
            ).fetchone()[0],
            0,
        )

    def test_preflight_preserves_execute_once_and_replay_safety(self) -> None:
        calls: list[str] = []

        class UseCase(GovernedResearchUseCase):
            timeout_seconds = 30

            def preflight(inner_self, *, request, refs, request_hash):
                calls.append("preflight")
                self.assertEqual(canonical_hash(request), request_hash)

            def execute_once(inner_self, *, request, refs, request_hash):
                calls.append("execute")
                return {
                    "result_ref": "preflight-artifact",
                    "committed_at": "2026-08-12T00:00:00Z",
                }

            def reconcile(inner_self, *, request, refs, request_hash):
                calls.append("reconcile")
                return {
                    "result_ref": "reconciled-artifact",
                    "committed_at": "2026-08-12T00:00:01Z",
                }

        operation = "attempts/preflight-execute"
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": operation,
            "body": {
                "idempotency_key": "preflight_execute_1",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": "ws_1",
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
            "actor_id": "agent_1",
        }
        request_hash = canonical_hash(request)
        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers={operation: UseCase()},
            read_handlers={},
        )
        first = operations.execute_research_once(
            operation=operation,
            request=request,
            refs=refs,
            request_hash=request_hash,
        )
        replay = operations.execute_research_once(
            operation=operation,
            request=request,
            refs=refs,
            request_hash=request_hash,
        )
        self.assertEqual(first, replay)
        self.assertEqual(calls, ["preflight", "execute"])

    def test_preflight_sqlite_writes_are_rolled_back_before_execute(self) -> None:
        calls: list[str] = []

        class AccidentallyWritingUseCase(GovernedResearchUseCase):
            timeout_seconds = 30

            def preflight(inner_self, *, request, refs, request_hash):
                calls.append("preflight")
                self.conn.execute(
                    """INSERT INTO template_core_projects_v1(
                           workspace_id,project_id,status,created_at
                       ) VALUES('ws_preflight','prj_preflight','active',
                                '2026-08-12T00:00:00Z')"""
                )
                self.conn.execute(
                    """UPDATE template_core_projects_v1 SET status='archived'
                       WHERE workspace_id=? AND project_id=?""",
                    (refs.workspace_id, refs.project_id),
                )

            def execute_once(inner_self, *, request, refs, request_hash):
                calls.append("execute")
                self.assertIsNone(
                    self.conn.execute(
                        """SELECT 1 FROM template_core_projects_v1
                           WHERE workspace_id='ws_preflight'"""
                    ).fetchone()
                )
                self.assertEqual(
                    self.conn.execute(
                        """SELECT status FROM template_core_projects_v1
                           WHERE workspace_id=? AND project_id=?""",
                        (refs.workspace_id, refs.project_id),
                    ).fetchone()[0],
                    "active",
                )
                return {
                    "result_ref": "preflight-write-rolled-back",
                    "committed_at": "2026-08-12T00:00:00Z",
                }

            def reconcile(inner_self, *, request, refs, request_hash):
                raise AssertionError("successful execute must not reconcile")

        operation = "attempts/preflight-sqlite"
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": operation,
            "body": {
                "idempotency_key": "preflight_sqlite_1",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": "ws_1",
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
            "actor_id": "agent_1",
        }
        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers={operation: AccidentallyWritingUseCase()},
            read_handlers={},
        )
        result = operations.execute_research_once(
            operation=operation,
            request=request,
            refs=refs,
            request_hash=canonical_hash(request),
        )
        self.assertEqual(result["payload"]["result_ref"], "preflight-write-rolled-back")
        self.assertEqual(calls, ["preflight", "execute"])
        self.assertIsNone(
            self.conn.execute(
                "SELECT 1 FROM template_core_projects_v1 WHERE workspace_id='ws_preflight'"
            ).fetchone()
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_research_operations_v1"
            ).fetchone()[0],
            1,
        )

    def test_preflight_cannot_commit_or_rollback_around_the_read_only_wall(self) -> None:
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        for transaction_action in ("commit", "rollback"):
            calls: list[str] = []

            class TransactionBreakingUseCase(GovernedResearchUseCase):
                timeout_seconds = 30

                def preflight(inner_self, *, request, refs, request_hash):
                    calls.append("preflight")
                    self.conn.execute(
                        """INSERT INTO template_core_projects_v1(
                               workspace_id,project_id,status,created_at
                           ) VALUES(?,?,'active','2026-08-12T00:00:00Z')""",
                        (
                            f"ws_preflight_{transaction_action}",
                            f"prj_preflight_{transaction_action}",
                        ),
                    )
                    getattr(self.conn, transaction_action)()

                def execute_once(inner_self, *, request, refs, request_hash):
                    calls.append("execute")
                    raise AssertionError("transaction-breaking preflight must not execute")

                def reconcile(inner_self, *, request, refs, request_hash):
                    calls.append("reconcile")
                    raise AssertionError("transaction-breaking preflight must not reconcile")

            operation = f"attempts/preflight-{transaction_action}"
            request = {
                "operation": operation,
                "body": {
                    "idempotency_key": f"preflight_{transaction_action}",
                    "requested_at": "2026-08-12T00:00:00Z",
                },
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
            }
            operations = GovernedResearchOperationsCore(
                self.conn, issuer=self.issuer,
                write_handlers={operation: TransactionBreakingUseCase()},
                read_handlers={},
            )
            with self.subTest(transaction_action=transaction_action), self.assertRaises(
                sqlite3.DatabaseError
            ):
                operations.execute_research_once(
                    operation=operation, request=request, refs=refs,
                    request_hash=canonical_hash(request),
                )
            self.assertEqual(calls, ["preflight"])
            self.assertIsNone(
                self.conn.execute(
                    "SELECT 1 FROM template_core_projects_v1 WHERE workspace_id=?",
                    (f"ws_preflight_{transaction_action}",),
                ).fetchone()
            )
            self.assertEqual(
                self.conn.execute(
                    "SELECT COUNT(*) FROM template_research_operations_v1"
                ).fetchone()[0],
                0,
            )

    def test_preflight_composes_and_retains_the_host_authorizer(self) -> None:
        calls: list[int] = []

        def host_authorizer(action, arg1, arg2, database, source):
            calls.append(action)
            return sqlite3.SQLITE_OK

        class ReadOnlyUseCase(GovernedResearchUseCase):
            timeout_seconds = 5

            def preflight(inner_self, *, request, refs, request_hash):
                self.conn.execute("SELECT 1").fetchone()

            def execute_once(inner_self, *, request, refs, request_hash):
                return {"committed_at": "2026-08-12T00:00:00Z"}

            def reconcile(inner_self, *, request, refs, request_hash):
                raise AssertionError("new request cannot reconcile")

        operation = "budgets/host-authorizer"
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": operation,
            "body": {
                "idempotency_key": "host_authorizer",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
        }
        operations = GovernedResearchOperationsCore(
            self.conn, issuer=self.issuer,
            write_handlers={operation: ReadOnlyUseCase()}, read_handlers={},
            base_authorizer=host_authorizer,
        )
        operations.execute_research_once(
            operation=operation, request=request, refs=refs,
            request_hash=canonical_hash(request),
        )
        before = len(calls)
        self.conn.execute("SELECT 987654321").fetchone()
        self.assertGreater(len(calls), before)

    def test_uncertain_replay_repeats_preflight_before_reconcile(self) -> None:
        calls: list[str] = []

        class RecoverableUseCase(GovernedResearchUseCase):
            timeout_seconds = 30

            def preflight(inner_self, *, request, refs, request_hash):
                calls.append("preflight")

            def execute_once(inner_self, *, request, refs, request_hash):
                calls.append("execute")
                raise RuntimeError("downstream response lost")

            def reconcile(inner_self, *, request, refs, request_hash):
                calls.append("reconcile")
                return {
                    "result_ref": "recovered-after-preflight",
                    "committed_at": "2026-08-12T00:00:01Z",
                }

        operation = "attempts/preflight-reconcile"
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": operation,
            "body": {
                "idempotency_key": "preflight_reconcile_1",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": "ws_1",
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
            "actor_id": "agent_1",
        }
        request_hash = canonical_hash(request)
        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers={operation: RecoverableUseCase()},
            read_handlers={},
        )
        with self.assertRaisesRegex(RuntimeError, "response lost"):
            operations.execute_research_once(
                operation=operation,
                request=request,
                refs=refs,
                request_hash=request_hash,
            )
        recovered = operations.execute_research_once(
            operation=operation,
            request=request,
            refs=refs,
            request_hash=request_hash,
        )
        self.assertEqual(recovered["payload"]["result_ref"], "recovered-after-preflight")
        self.assertEqual(calls, ["preflight", "execute", "preflight", "reconcile"])

    def test_receipt_failure_rolls_back_audit_and_leaves_reconcilable_intent(self) -> None:
        class UseCase(GovernedResearchUseCase):
            timeout_seconds = 30

            def execute_once(inner_self, *, request, refs, request_hash):
                return {
                    "result_ref": "accepted-downstream",
                    "committed_at": "2026-08-12T00:00:00Z",
                }

            def reconcile(inner_self, *, request, refs, request_hash):
                raise AssertionError("not reached in the failing call")

        class FailingIssuer:
            def issue_audited(inner_self, *args, **kwargs):
                self.assertTrue(
                    self.conn.in_transaction,
                    "operation result must open its transaction before Audit issuance",
                )
                self.issuer.issue_audited(*args, **kwargs)
                raise RuntimeError("signing response lost")

        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=FailingIssuer(),
            write_handlers={"attempts/fail-receipt": UseCase()},
            read_handlers={},
        )
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": "attempts/fail-receipt",
            "body": {
                "idempotency_key": "receipt_failure_1",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": "ws_1",
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
            "actor_id": "agent_1",
        }
        request_hash = canonical_hash(request)
        with self.assertRaisesRegex(RuntimeError, "signing response lost"):
            operations.execute_research_once(
                operation="attempts/fail-receipt",
                request=request,
                refs=refs,
                request_hash=request_hash,
            )
        row = self.conn.execute(
            """SELECT status,owner_token,owner_lease_expires_at,result_json,receipt_json
               FROM template_research_operations_v1 WHERE request_hash=?""",
            (request_hash,),
        ).fetchone()
        self.assertEqual(tuple(row), ("uncertain", None, None, None, None))
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
            ).fetchone()[0],
            0,
        )

    def test_uncertain_operation_reconciles_without_reexecuting(self) -> None:
        calls: list[str] = []

        class CrashAfterSideEffect(GovernedResearchUseCase):
            timeout_seconds = 30

            def execute_once(inner_self, *, request, refs, request_hash):
                calls.append("execute")
                raise RuntimeError("response lost after downstream acceptance")

            def reconcile(inner_self, *, request, refs, request_hash):
                calls.append("reconcile")
                return {
                    "result_ref": "artifact_recovered",
                    "committed_at": "2026-08-12T00:00:01Z",
                }

        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers={"attempts/execute": CrashAfterSideEffect()},
            read_handlers={},
        )
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": "attempts/execute",
            "body": {
                "idempotency_key": "crash_1",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": "ws_1",
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
            "actor_id": "agent_1",
        }
        request_hash = canonical_hash(request)
        with self.assertRaisesRegex(RuntimeError, "response lost"):
            operations.execute_research_once(
                operation="attempts/execute",
                request=request,
                refs=refs,
                request_hash=request_hash,
            )
        recovered = operations.execute_research_once(
            operation="attempts/execute",
            request=request,
            refs=refs,
            request_hash=request_hash,
        )
        self.assertEqual(calls, ["execute", "reconcile"])
        self.assertEqual(recovered["payload"]["result_ref"], "artifact_recovered")
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM template_research_operations_v1 WHERE request_hash=?",
                (request_hash,),
            ).fetchone()[0],
            "committed",
        )

    def test_reconcile_failure_releases_owner_and_allows_another_reconcile(self) -> None:
        calls: list[str] = []

        class FlakyReconciliation(GovernedResearchUseCase):
            timeout_seconds = 30

            def execute_once(inner_self, *, request, refs, request_hash):
                calls.append("execute")
                raise RuntimeError("dispatch response lost")

            def reconcile(inner_self, *, request, refs, request_hash):
                calls.append("reconcile")
                if calls.count("reconcile") == 1:
                    raise RuntimeError("reconcile backend unavailable")
                return {
                    "result_ref": "artifact_recovered_after_retry",
                    "committed_at": "2026-08-12T00:00:02Z",
                }

        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers={"attempts/reconcile": FlakyReconciliation()},
            read_handlers={},
        )
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": "attempts/reconcile",
            "body": {
                "idempotency_key": "reconcile_retry_1",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": "ws_1",
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
            "actor_id": "agent_1",
        }
        request_hash = canonical_hash(request)
        with self.assertRaisesRegex(RuntimeError, "dispatch response lost"):
            operations.execute_research_once(
                operation="attempts/reconcile",
                request=request,
                refs=refs,
                request_hash=request_hash,
            )
        with self.assertRaisesRegex(RuntimeError, "reconcile backend unavailable"):
            operations.execute_research_once(
                operation="attempts/reconcile",
                request=request,
                refs=refs,
                request_hash=request_hash,
            )
        failed = self.conn.execute(
            """SELECT status,owner_token,owner_lease_expires_at
               FROM template_research_operations_v1 WHERE request_hash=?""",
            (request_hash,),
        ).fetchone()
        self.assertEqual(tuple(failed), ("uncertain", None, None))

        recovered = operations.execute_research_once(
            operation="attempts/reconcile",
            request=request,
            refs=refs,
            request_hash=request_hash,
        )
        self.assertEqual(calls, ["execute", "reconcile", "reconcile"])
        self.assertEqual(
            recovered["payload"]["result_ref"],
            "artifact_recovered_after_retry",
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM template_research_operations_v1 WHERE request_hash=?",
                (request_hash,),
            ).fetchone()[0],
            "committed",
        )

    def test_reconcile_failure_cleanup_preserves_committed_and_successor_owner_cas(self) -> None:
        class OwnershipChangesDuringReconcile(GovernedResearchUseCase):
            timeout_seconds = 30

            def execute_once(inner_self, *, request, refs, request_hash):
                raise AssertionError("pre-seeded operation must reconcile")

            def reconcile(inner_self, *, request, refs, request_hash):
                mode = request["body"]["mode"]
                if mode == "committed":
                    self.conn.execute(
                        """UPDATE template_research_operations_v1
                           SET status='committed',owner_token=NULL,
                               owner_lease_expires_at=NULL,
                               receipt_json='{"durable":"other-committer"}'
                           WHERE request_hash=?""",
                        (request_hash,),
                    )
                else:
                    self.conn.execute(
                        """UPDATE template_research_operations_v1
                           SET owner_token='successor-owner',
                               owner_lease_expires_at='2999-01-01T00:00:00Z'
                           WHERE request_hash=? AND status='reconciling'""",
                        (request_hash,),
                    )
                self.conn.commit()
                raise RuntimeError(f"{mode} callback failed")

        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers={"attempts/reconcile": OwnershipChangesDuringReconcile()},
            read_handlers={},
        )
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        for mode in ("committed", "successor"):
            with self.subTest(mode=mode):
                request = {
                    "operation": "attempts/reconcile",
                    "body": {
                        "idempotency_key": f"reconcile_cas_{mode}",
                        "requested_at": "2026-08-12T00:00:00Z",
                        "mode": mode,
                    },
                    "workspace_id": "ws_1",
                    "project_id": "prj_1",
                    "task_id": "task_1",
                    "plan_id": "plan_1",
                    "run_id": "run_1",
                    "actor_id": "agent_1",
                }
                request_hash = canonical_hash(request)
                self.conn.execute(
                    """INSERT INTO template_research_operations_v1(
                           request_hash,workspace_id,project_id,run_id,operation,
                           idempotency_key,request_json,status,owner_token,
                           owner_lease_expires_at,result_json,prepared_at,committed_at
                       ) VALUES(?,?,?,?,?,?,?,'uncertain',NULL,NULL,NULL,?,NULL)""",
                    (
                        request_hash,
                        refs.workspace_id,
                        refs.project_id,
                        refs.run_id,
                        "attempts/reconcile",
                        request["body"]["idempotency_key"],
                        json.dumps(request, sort_keys=True, separators=(",", ":")),
                        "2026-08-12T00:00:00Z",
                    ),
                )
                self.conn.commit()
                with self.assertRaisesRegex(RuntimeError, f"{mode} callback failed"):
                    operations.execute_research_once(
                        operation="attempts/reconcile",
                        request=request,
                        refs=refs,
                        request_hash=request_hash,
                    )
                observed = self.conn.execute(
                    """SELECT status,owner_token,owner_lease_expires_at,receipt_json
                       FROM template_research_operations_v1 WHERE request_hash=?""",
                    (request_hash,),
                ).fetchone()
                if mode == "committed":
                    self.assertEqual(observed["status"], "committed")
                    self.assertIsNone(observed["owner_token"])
                    self.assertEqual(
                        json.loads(observed["receipt_json"]),
                        {"durable": "other-committer"},
                    )
                else:
                    self.assertEqual(
                        tuple(observed)[:3],
                        (
                            "reconciling",
                            "successor-owner",
                            "2999-01-01T00:00:00Z",
                        ),
                    )

    def test_live_owner_blocks_follower_and_expired_owner_reconciles_with_cas(self) -> None:
        calls: list[str] = []

        class UseCase(GovernedResearchUseCase):
            timeout_seconds = 30

            def execute_once(inner_self, *, request, refs, request_hash):
                calls.append("execute")
                raise AssertionError("follower must not execute")

            def reconcile(inner_self, *, request, refs, request_hash):
                calls.append("reconcile")
                return {
                    "result_ref": "authoritative-reconcile",
                    "committed_at": "2026-08-12T00:00:01Z",
                }

        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers={"attempts/reconcile": UseCase()},
            read_handlers={},
        )
        refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        request = {
            "operation": "attempts/reconcile",
            "body": {
                "idempotency_key": "owner_1",
                "requested_at": "2026-08-12T00:00:00Z",
            },
            "workspace_id": "ws_1",
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
            "actor_id": "agent_1",
        }
        request_hash = canonical_hash(request)
        self.conn.execute(
            """INSERT INTO template_research_operations_v1(
                   request_hash,workspace_id,project_id,run_id,operation,
                   idempotency_key,request_json,status,owner_token,
                   owner_lease_expires_at,result_json,prepared_at,committed_at
               ) VALUES(?,?,?,?,?,?,?,'executing','original-owner',
                        '2999-01-01T00:00:00Z',NULL,?,NULL)""",
            (
                request_hash,
                refs.workspace_id,
                refs.project_id,
                refs.run_id,
                "attempts/reconcile",
                "owner_1",
                json.dumps(request, sort_keys=True, separators=(",", ":")),
                "2026-08-12T00:00:00Z",
            ),
        )
        self.conn.commit()
        with self.assertRaisesRegex(RuntimeError, "already owned"):
            operations.execute_research_once(
                operation="attempts/reconcile",
                request=request,
                refs=refs,
                request_hash=request_hash,
            )
        self.assertEqual(calls, [])
        self.conn.execute(
            """UPDATE template_research_operations_v1
               SET owner_lease_expires_at='1970-01-01T00:00:00Z'
               WHERE request_hash=?""",
            (request_hash,),
        )
        self.conn.commit()
        recovered = operations.execute_research_once(
            operation="attempts/reconcile",
            request=request,
            refs=refs,
            request_hash=request_hash,
        )
        self.assertEqual(calls, ["reconcile"])
        self.assertEqual(recovered["payload"]["result_ref"], "authoritative-reconcile")
        with self.assertRaisesRegex(ValueError, "intent changed"):
            operations._commit_operation_result(
                operation="attempts/reconcile",
                request=request,
                refs=refs,
                request_hash=request_hash,
                idempotency_key="owner_1",
                result={
                    "result_ref": "late-original",
                    "committed_at": "2026-08-12T00:00:02Z",
                },
                expected_status="executing",
                owner_token="original-owner",
            )
        stored = json.loads(
            self.conn.execute(
                "SELECT result_json FROM template_research_operations_v1 WHERE request_hash=?",
                (request_hash,),
            ).fetchone()[0]
        )
        self.assertEqual(stored["result_ref"], "authoritative-reconcile")


if __name__ == "__main__":
    unittest.main()
