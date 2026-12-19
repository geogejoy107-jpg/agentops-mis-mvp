from __future__ import annotations

import base64
import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from template_runtime.core_receipt_issuer import CoreReceiptIssuer
from template_runtime.research_core import (
    GovernedResearchOperationsCore,
    ResearchCoreAdapter,
    _literature_artifact_id,
)
from template_runtime.research_operations_mount import build_research_write_handlers
from templates.research_lab.contracts import CoreRefs, ResearchError, canonical_hash
from templates.research_lab.literature_crossref import (
    GovernedCrossrefSearch,
    SQLiteLiteratureSearchJournal,
)
from templates.research_lab.trust import require_core_receipt


NOW = "2026-08-12T00:00:00Z"


class ResearchLiteratureCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.openssl = shutil.which("openssl")
        if not self.openssl:
            self.skipTest("openssl is unavailable")
        private_key = root / "private.pem"
        public_key = root / "public.pem"
        subprocess.run(
            [self.openssl, "genpkey", "-algorithm", "ed25519", "-out", str(private_key)],
            check=True, capture_output=True,
        )
        subprocess.run(
            [self.openssl, "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)],
            check=True, capture_output=True,
        )
        private_key.chmod(0o600)
        trust_store = root / "trust.json"
        trust_store.write_text(
            json.dumps(
                {
                    "keys": {
                        "core-literature": {
                            "algorithm": "ed25519",
                            "revoked": False,
                            "purposes": [
                                "research.literature-search-artifacts.v1",
                                "research.operation-execute.v1",
                            ],
                            "public_key_pem": public_key.read_text(encoding="utf-8"),
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        trust_store.chmod(0o600)
        self.issuer = CoreReceiptIssuer(
            private_key,
            key_id="core-literature",
            trust_store_path=trust_store,
            openssl=self.openssl,
        )
        self.public_key = public_key
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE users(user_id TEXT PRIMARY KEY);
            CREATE TABLE agents(agent_id TEXT PRIMARY KEY);
            CREATE TABLE tasks(task_id TEXT PRIMARY KEY,workspace_id TEXT);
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
              artifact_type TEXT,title TEXT,uri TEXT,summary TEXT,
              content_hash TEXT,created_at TEXT
            );
            INSERT INTO agents VALUES('agent_1');
            INSERT INTO tasks VALUES('task_1','ws_1');
            INSERT INTO agent_plans VALUES(
              'plan_1','ws_1','task_1','run_1','agent_1','approved'
            );
            INSERT INTO runs VALUES(
              'run_1','ws_1','task_1','agent_1','plan_1','completed'
            );
            """
        )
        self.core = ResearchCoreAdapter(self.conn, issuer=self.issuer)
        self.core.initialize()
        self.core.register_project(
            workspace_id="ws_1", project_id="prj_1", created_at=NOW,
        )
        self.conn.commit()
        self.refs = CoreRefs(
            "ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1",
        )

        outer = self

        class PublicVerifier:
            def verify(inner_self, payload, proof, *, purpose, expected_bindings):
                if proof.get("purpose") != purpose:
                    raise ValueError("wrong purpose")
                if any(payload.get(key) != value for key, value in expected_bindings.items()):
                    raise ValueError("wrong binding")
                message = root / "verify.json"
                signature = root / "verify.sig"
                message.write_text(
                    json.dumps(
                        {"purpose": purpose, "payload": dict(payload)},
                        sort_keys=True, separators=(",", ":"),
                    ),
                    encoding="utf-8",
                )
                signature.write_bytes(
                    base64.b64decode(str(proof.get("value") or ""), validate=True)
                )
                completed = subprocess.run(
                    [
                        outer.openssl, "pkeyutl", "-verify", "-pubin",
                        "-inkey", str(outer.public_key), "-rawin", "-in",
                        str(message), "-sigfile", str(signature),
                    ],
                    capture_output=True,
                )
                if completed.returncode:
                    raise ValueError("signature invalid")
                return {"verified": True}

        self.verifier = PublicVerifier()
        self.issuer.receipt_verifier = self.verifier

    def tearDown(self) -> None:
        self.conn.close()
        self.temp.cleanup()

    @staticmethod
    def item(*, doi: str = "10.1000/example", title: str = "Safe Paper") -> dict:
        metadata = {
            "doi": doi,
            "title": title,
            "authors": ["Ada Lovelace", "Turing"],
            "year": 2026,
            "publication_url": f"https://doi.org/{doi}",
            "locator": "Crossref metadata record",
        }
        return {
            **metadata,
            "literature_id": f"lit_{canonical_hash({'identity': doi})[:20]}",
            "metadata_hash": canonical_hash(metadata),
        }

    def commit(self, *, request_hash: str, items: list[dict], idem: str = "idem_1"):
        return self.core.commit_literature_search_artifacts(
            refs=self.refs,
            request_hash=request_hash,
            results_hash=canonical_hash(items),
            items=items,
            idempotency_key=idem,
        )

    def test_atomic_artifact_authority_receipt_and_exact_replay(self) -> None:
        items = [self.item()]
        request_hash = canonical_hash({"request": "safe-query-hash-only"})
        receipt = self.commit(request_hash=request_hash, items=items)
        verified = require_core_receipt(
            receipt,
            trust=self.verifier,
            purpose="research.literature-search-artifacts/v1",
            bindings={
                "workspace_id": "ws_1",
                "project_id": "prj_1",
                "task_id": "task_1",
                "run_id": "run_1",
                "request_hash": request_hash,
                "results_hash": canonical_hash(items),
                "idempotency_key": "idem_1",
                "committed": True,
            },
        )
        self.assertEqual(
            receipt["proof"]["purpose"],
            "research.literature-search-artifacts.v1",
        )
        artifact_ref = verified["artifact_refs"][0]
        self.assertEqual(artifact_ref["metadata_hash"], items[0]["metadata_hash"])
        artifact = self.conn.execute("SELECT * FROM artifacts").fetchone()
        self.assertEqual(artifact["artifact_id"], artifact_ref["artifact_id"])
        self.assertEqual(artifact["content_hash"], items[0]["metadata_hash"])
        authority = self.conn.execute(
            """SELECT payload_json,payload_hash FROM template_core_research_authority_v1
               WHERE authority_kind='artifact'"""
        ).fetchone()
        authority_payload = json.loads(authority["payload_json"])
        self.assertEqual(authority_payload["literature_metadata"], items[0])
        self.assertEqual(canonical_hash(authority_payload), authority["payload_hash"])
        counts = tuple(
            self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "artifacts", "template_core_research_authority_v1",
                "template_core_research_literature_searches_v1",
                "template_core_receipt_audit_v1",
            )
        )
        replay = self.commit(request_hash=request_hash, items=items)
        self.assertEqual(replay, receipt)
        self.assertEqual(
            counts,
            tuple(
                self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in (
                    "artifacts", "template_core_research_authority_v1",
                    "template_core_research_literature_searches_v1",
                    "template_core_receipt_audit_v1",
                )
            ),
        )
        dump = "\n".join(self.conn.iterdump()).lower()
        self.assertNotIn("safe-query-hash-only", dump)
        self.assertNotIn("abstract", dump)
        self.assertNotIn("raw_response", dump)

    def test_nfc_metadata_and_bounded_base_artifact_title_are_preserved(self) -> None:
        title = "Paper Ⅳ " + "x" * 500
        items = [self.item(title=title)]
        request_hash = canonical_hash({"request": "nfc-compatibility"})
        self.commit(request_hash=request_hash, items=items, idem="idem_nfc")
        row = self.conn.execute(
            "SELECT title FROM artifacts"
        ).fetchone()
        self.assertLessEqual(len(row["title"]), 160)
        self.assertIn("Ⅳ", row["title"])
        self.assertTrue(row["title"].endswith("…"))
        authority = json.loads(
            self.conn.execute(
                """SELECT payload_json FROM template_core_research_authority_v1
                   WHERE authority_kind='artifact'"""
            ).fetchone()[0]
        )
        self.assertEqual(authority["literature_metadata"]["title"], title)

    def test_changed_idempotency_results_and_global_artifact_collision_fail_closed(self) -> None:
        first = [self.item()]
        first_hash = canonical_hash({"request": 1})
        self.commit(request_hash=first_hash, items=first, idem="idem_conflict")
        with self.assertRaises(ResearchError) as observed:
            self.commit(
                request_hash=canonical_hash({"request": 2}),
                items=first,
                idem="idem_conflict",
            )
        self.assertEqual(
            observed.exception.code,
            "research.literature_artifact_idempotency_conflict",
        )
        changed = [self.item(doi="10.1000/changed", title="Changed Paper")]
        with self.assertRaises(ResearchError):
            self.commit(request_hash=first_hash, items=changed, idem="new_idem")

        colliding_hash = canonical_hash({"request": "collision"})
        artifact_id = _literature_artifact_id(
            refs=self.refs,
            request_hash=colliding_hash,
            metadata_hash=first[0]["metadata_hash"],
        )
        self.conn.execute(
            """INSERT INTO artifacts(
                   artifact_id,task_id,run_id,artifact_type,title,uri,summary,
                   content_hash,created_at
               ) VALUES(?,?,?,'research_artifact','occupied',NULL,NULL,?,?)""",
            (artifact_id, "task_1", "run_1", "f" * 64, NOW),
        )
        self.conn.commit()
        with self.assertRaises(ResearchError) as collision:
            self.commit(
                request_hash=colliding_hash, items=first, idem="idem_collision",
            )
        self.assertEqual(
            collision.exception.code, "research.literature_artifact_id_conflict",
        )
        self.assertIsNone(
            self.conn.execute(
                """SELECT 1 FROM template_core_research_literature_searches_v1
                   WHERE request_hash=?""",
                (colliding_hash,),
            ).fetchone()
        )

    def test_multi_artifact_collision_and_invalid_scope_rollback_everything(self) -> None:
        items = [
            self.item(doi="10.1000/a", title="First"),
            self.item(doi="10.1000/z", title="Second"),
        ]
        request_hash = canonical_hash({"request": "multi-collision"})
        colliding_id = _literature_artifact_id(
            refs=self.refs,
            request_hash=request_hash,
            metadata_hash=items[1]["metadata_hash"],
        )
        self.conn.execute(
            """INSERT INTO artifacts(
                   artifact_id,task_id,run_id,artifact_type,title,uri,summary,
                   content_hash,created_at
               ) VALUES(?,?,?,'research_artifact','occupied',NULL,NULL,?,?)""",
            (colliding_id, "task_1", "run_1", "f" * 64, NOW),
        )
        self.conn.commit()
        with self.assertRaises(ResearchError) as collision:
            self.commit(
                request_hash=request_hash,
                items=items,
                idem="idem_multi_collision",
            )
        self.assertEqual(
            collision.exception.code, "research.literature_artifact_id_conflict",
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0], 1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_authority_v1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_research_literature_searches_v1"
            ).fetchone()[0],
            0,
        )

        invalid_refs = CoreRefs(
            "ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_missing",
        )
        with self.assertRaisesRegex(ValueError, "reference graph"):
            self.core.commit_literature_search_artifacts(
                refs=invalid_refs,
                request_hash=canonical_hash({"request": "bad-scope"}),
                results_hash=canonical_hash([items[0]]),
                items=[items[0]],
                idempotency_key="idem_bad_scope",
            )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0], 1,
        )

    def test_receipt_failure_rolls_back_all_literature_authority(self) -> None:
        self.issuer.allowed_purposes = frozenset({"research.operation-execute.v1"})
        with self.assertRaisesRegex(ValueError, "not authorized"):
            self.commit(
                request_hash=canonical_hash({"request": "signing-failure"}),
                items=[self.item()],
                idem="idem_signing_failure",
            )
        for table in (
            "artifacts", "template_core_research_authority_v1",
            "template_core_research_literature_searches_v1",
            "template_core_receipt_audit_v1", "audit_logs",
        ):
            self.assertEqual(
                self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                0,
                table,
            )

    def test_production_stage_finalizes_through_real_core_port(self) -> None:
        items = [self.item()]

        class Connector:
            def search(inner_self, *, query, limit):
                self.assertEqual((query, limit), ("safe query", 1))
                return tuple(items)

        search = GovernedCrossrefSearch(
            connector=Connector(),
            journal=SQLiteLiteratureSearchJournal(self.conn),
            artifact_authority=self.core,
            trust=self.verifier,
        )
        request_hash = canonical_hash({"operation": "literature/search"})
        staged = search.stage(
            refs=self.refs,
            query="safe query",
            limit=1,
            idempotency_key="idem_production_stage",
            operation_request_hash=request_hash,
        )
        finalized = search.finalize_stage(
            refs=self.refs,
            query="safe query",
            limit=1,
            idempotency_key="idem_production_stage",
            operation_request_hash=request_hash,
            staged_result=staged,
        )
        self.assertEqual(finalized["state"], "committed")
        self.assertEqual(finalized["request_hash"], request_hash)
        self.assertEqual(finalized["results_hash"], canonical_hash(items))
        self.assertRegex(finalized["committed_at"], r"(?:Z|[+-]\d\d:\d\d)$")
        self.assertEqual(
            finalized["items"][0]["source_artifact_id"],
            self.conn.execute("SELECT artifact_id FROM artifacts").fetchone()[0],
        )
        self.assertFalse(finalized["raw_response_persisted"])
        self.assertFalse(finalized["abstract_persisted"])

    def test_artifact_and_staged_cache_tampering_fail_closed(self) -> None:
        items = [self.item()]
        request_hash = canonical_hash({"request": "artifact-tamper"})
        self.commit(request_hash=request_hash, items=items, idem="idem_artifact_tamper")
        self.conn.execute("UPDATE artifacts SET title='forged'")
        self.conn.commit()
        with self.assertRaises(ResearchError) as tampered_artifact:
            self.commit(
                request_hash=request_hash,
                items=items,
                idem="idem_artifact_tamper",
            )
        self.assertEqual(
            tampered_artifact.exception.code,
            "research.literature_artifact_readback_invalid",
        )

        class Handler:
            timeout_seconds = 10
            transaction_mode = "external"

            def execute_once(inner_self, **kwargs):
                raise AssertionError("seeded staged operation must not execute")

            def reconcile(inner_self, **kwargs):
                raise AssertionError("corrupt staged operation must not reconcile")

            def validate_staged_result(inner_self, **kwargs):
                raise AssertionError("corrupt durable stage must fail before validation")

            def finalize_sqlite(inner_self, **kwargs):
                raise AssertionError("corrupt durable stage must not finalize")

        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers={"literature/search": Handler()},
            read_handlers={},
        )
        request = {
            "operation": "literature/search",
            "workspace_id": self.refs.workspace_id,
            "project_id": self.refs.project_id,
            "task_id": self.refs.task_id,
            "plan_id": self.refs.plan_id,
            "run_id": self.refs.run_id,
            "actor_id": self.refs.actor_id,
            "body": {"idempotency_key": "idem_stage_tamper", "requested_at": NOW},
        }
        operation_hash = canonical_hash(request)
        original_stage = {"items": items, "results_hash": canonical_hash(items)}
        self.conn.execute(
            """INSERT INTO template_research_operations_v1(
                   request_hash,workspace_id,project_id,run_id,operation,
                   idempotency_key,request_json,status,owner_token,
                   owner_lease_expires_at,staged_result_json,staged_result_hash,
                   result_json,receipt_json,prepared_at,committed_at
               ) VALUES(?,?,?,?,?,?,?,'uncertain',NULL,NULL,?,?,NULL,NULL,?,NULL)""",
            (
                operation_hash, self.refs.workspace_id, self.refs.project_id,
                self.refs.run_id, "literature/search", "idem_stage_tamper",
                json.dumps(request, sort_keys=True, separators=(",", ":")),
                json.dumps(
                    {**original_stage, "results_hash": "0" * 64},
                    sort_keys=True, separators=(",", ":"),
                ),
                canonical_hash(original_stage), NOW,
            ),
        )
        self.conn.commit()
        with self.assertRaises(ResearchError) as corrupt_stage:
            operations.execute_research_once(
                operation="literature/search",
                request=request,
                refs=self.refs,
                request_hash=operation_hash,
            )
        self.assertEqual(
            corrupt_stage.exception.code,
            "research.operation_staged_result_invalid",
        )

    def test_external_finalizer_is_atomic_and_reuses_durable_safe_stage(self) -> None:
        core = self.core
        refs = self.refs
        items = [self.item()]
        calls: list[str] = []

        class Handler:
            timeout_seconds = 10
            transaction_mode = "external"

            def execute_once(inner_self, *, request, refs, request_hash):
                calls.append("execute")
                return {"items": items, "results_hash": canonical_hash(items)}

            def reconcile(inner_self, *, request, refs, request_hash):
                calls.append("reconcile")
                raise AssertionError("durable safe stage must avoid network reconciliation")

            def validate_staged_result(
                inner_self, *, request, refs, request_hash, staged_result,
            ):
                calls.append("validate")
                self.assertEqual(staged_result, {
                    "items": items, "results_hash": canonical_hash(items),
                })
                return staged_result

            def finalize_sqlite(
                inner_self, *, request, refs, request_hash, staged_result,
            ):
                calls.append("finalize")
                receipt = core.commit_literature_search_artifacts(
                    refs=refs,
                    request_hash=request_hash,
                    results_hash=staged_result["results_hash"],
                    items=staged_result["items"],
                    idempotency_key=request["body"]["idempotency_key"],
                )
                return {
                    "committed_at": NOW,
                    "result_count": len(items),
                    "artifact_receipt_hash": receipt["receipt_hash"],
                }

        class FailSecondReceipt:
            def __init__(inner_self, delegate):
                inner_self.delegate = delegate
                inner_self.calls = 0

            def issue_audited(inner_self, *args, **kwargs):
                inner_self.calls += 1
                if inner_self.calls == 2:
                    raise RuntimeError("operation signing failed")
                return inner_self.delegate.issue_audited(*args, **kwargs)

        failing = FailSecondReceipt(self.issuer)
        core.issuer = failing
        handler = Handler()
        operations = GovernedResearchOperationsCore(
            self.conn, issuer=failing,
            write_handlers={"literature/search": handler},
            read_handlers={},
        )
        request = {
            "operation": "literature/search",
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
            "body": {
                "idempotency_key": "idem_atomic_finalize",
                "requested_at": NOW,
            },
        }
        request_hash = canonical_hash(request)
        with self.assertRaisesRegex(RuntimeError, "operation signing failed"):
            operations.execute_research_once(
                operation="literature/search",
                request=request,
                refs=refs,
                request_hash=request_hash,
            )
        row = self.conn.execute(
            """SELECT status,staged_result_json,staged_result_hash,receipt_json
               FROM template_research_operations_v1 WHERE request_hash=?""",
            (request_hash,),
        ).fetchone()
        self.assertEqual(row["status"], "uncertain")
        self.assertEqual(
            canonical_hash(json.loads(row["staged_result_json"])),
            row["staged_result_hash"],
        )
        self.assertIsNone(row["receipt_json"])
        for table in (
            "artifacts", "template_core_research_authority_v1",
            "template_core_research_literature_searches_v1",
            "template_core_receipt_audit_v1", "audit_logs",
        ):
            self.assertEqual(
                self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                0,
                table,
            )

        core.issuer = self.issuer
        operations.issuer = self.issuer
        recovered = operations.execute_research_once(
            operation="literature/search",
            request=request,
            refs=refs,
            request_hash=request_hash,
        )
        self.assertEqual(
            calls,
            ["execute", "validate", "finalize", "validate", "finalize"],
        )
        self.assertEqual(recovered["payload"]["result_count"], 1)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0], 1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_core_receipt_audit_v1"
            ).fetchone()[0],
            2,
        )

    def test_production_literature_handler_stages_then_atomically_finalizes(self) -> None:
        items = [self.item()]

        class Connector:
            calls = 0

            def search(inner_self, *, query, limit):
                inner_self.calls += 1
                self.assertEqual((query, limit), ("graph learning", 3))
                return tuple(items)

        connector = Connector()
        staged_search = GovernedCrossrefSearch.for_core_staging(
            connector=connector,
            artifact_authority=self.core,
            trust=self.verifier,
        )
        handler = build_research_write_handlers(
            literature_search=staged_search,
        )["literature/search"]
        operations = GovernedResearchOperationsCore(
            self.conn,
            issuer=self.issuer,
            write_handlers={"literature/search": handler},
            read_handlers={},
        )
        request = {
            "operation": "literature/search",
            "workspace_id": self.refs.workspace_id,
            "project_id": self.refs.project_id,
            "task_id": self.refs.task_id,
            "plan_id": self.refs.plan_id,
            "run_id": self.refs.run_id,
            "actor_id": self.refs.actor_id,
            "body": {
                "idempotency_key": "literature_pipeline_1",
                "requested_at": NOW,
                "query": "graph learning",
                "limit": 3,
            },
        }
        request_hash = canonical_hash(request)
        receipt = operations.execute_research_once(
            operation="literature/search",
            request=request,
            refs=self.refs,
            request_hash=request_hash,
        )
        verified = require_core_receipt(
            receipt,
            trust=self.verifier,
            purpose="research.operation-execute/v1",
            bindings={
                "operation": "literature/search",
                "request_hash": request_hash,
                "run_id": self.refs.run_id,
                "committed": True,
            },
        )
        self.assertEqual(connector.calls, 1)
        self.assertEqual(verified["state"], "committed")
        self.assertEqual(verified["artifact_receipt_authority"], "mis_core")
        self.assertRegex(verified["artifact_audit_id"], r"^aud_tpl_[0-9a-f]{24}$")
        self.assertRegex(verified["artifact_receipt_hash"], r"^[0-9a-f]{64}$")
        self.assertEqual(verified["items"][0]["identifier_status"], "crossref_recorded")
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0], 1,
        )
        replay = operations.execute_research_once(
            operation="literature/search",
            request=request,
            refs=self.refs,
            request_hash=request_hash,
        )
        self.assertEqual(replay, receipt)
        self.assertEqual(connector.calls, 1)

        row = self.conn.execute(
            """SELECT receipt_json,result_json,committed_at
               FROM template_research_operations_v1 WHERE request_hash=?""",
            (request_hash,),
        ).fetchone()
        audit_id = str(receipt["payload"]["audit_id"])
        audit = self.conn.execute(
            """SELECT purpose,payload_hash,key_id,created_at
               FROM template_core_receipt_audit_v1 WHERE audit_id=?""",
            (audit_id,),
        ).fetchone()
        mutations = (
            (
                "receipt_json", '{"forged":true}',
                "UPDATE template_research_operations_v1 SET receipt_json=? WHERE request_hash=?",
                row["receipt_json"],
            ),
            (
                "result_json", '{"committed_at":"2026-08-12T00:00:00Z"}',
                "UPDATE template_research_operations_v1 SET result_json=? WHERE request_hash=?",
                row["result_json"],
            ),
            (
                "committed_at", "2026-08-13T00:00:00Z",
                "UPDATE template_research_operations_v1 SET committed_at=? WHERE request_hash=?",
                row["committed_at"],
            ),
        )
        for label, forged, statement, original in mutations:
            with self.subTest(tamper=label):
                self.conn.execute(statement, (forged, request_hash))
                self.conn.commit()
                with self.assertRaises(ResearchError):
                    operations.execute_research_once(
                        operation="literature/search", request=request,
                        refs=self.refs, request_hash=request_hash,
                    )
                self.assertEqual(connector.calls, 1)
                self.conn.execute(statement, (original, request_hash))
                self.conn.commit()
        self.conn.execute(
            """UPDATE template_core_receipt_audit_v1 SET payload_hash=?
               WHERE audit_id=?""",
            ("0" * 64, audit_id),
        )
        self.conn.commit()
        with self.assertRaises(ResearchError):
            operations.execute_research_once(
                operation="literature/search", request=request,
                refs=self.refs, request_hash=request_hash,
            )
        self.assertEqual(connector.calls, 1)
        self.conn.execute(
            """UPDATE template_core_receipt_audit_v1
               SET purpose=?,payload_hash=?,key_id=?,created_at=? WHERE audit_id=?""",
            (*tuple(audit), audit_id),
        )
        self.conn.commit()
        artifact_id = str(verified["items"][0]["source_artifact_id"])
        artifact_title = self.conn.execute(
            "SELECT title FROM artifacts WHERE artifact_id=?", (artifact_id,),
        ).fetchone()[0]
        self.conn.execute(
            "UPDATE artifacts SET title='tampered title' WHERE artifact_id=?",
            (artifact_id,),
        )
        self.conn.commit()
        with self.assertRaises(ResearchError):
            operations.execute_research_once(
                operation="literature/search", request=request,
                refs=self.refs, request_hash=request_hash,
            )
        self.assertEqual(connector.calls, 1)
        self.conn.execute(
            "UPDATE artifacts SET title=? WHERE artifact_id=?",
            (artifact_title, artifact_id),
        )
        authority_hash = self.conn.execute(
            """SELECT payload_hash FROM template_core_research_authority_v1
               WHERE authority_kind='artifact' AND record_id=?""",
            (artifact_id,),
        ).fetchone()[0]
        self.conn.execute(
            """UPDATE template_core_research_authority_v1 SET payload_hash=?
               WHERE authority_kind='artifact' AND record_id=?""",
            ("0" * 64, artifact_id),
        )
        self.conn.commit()
        with self.assertRaises(ResearchError):
            operations.execute_research_once(
                operation="literature/search", request=request,
                refs=self.refs, request_hash=request_hash,
            )
        self.assertEqual(connector.calls, 1)
        self.conn.execute(
            """UPDATE template_core_research_authority_v1 SET payload_hash=?
               WHERE authority_kind='artifact' AND record_id=?""",
            (authority_hash, artifact_id),
        )
        self.conn.commit()

    def test_stage_persist_failure_releases_owner_without_refetch(self) -> None:
        items = [self.item()]

        class Connector:
            calls = 0

            def search(inner_self, *, query, limit):
                inner_self.calls += 1
                return tuple(items)

        connector = Connector()
        handler = build_research_write_handlers(
            literature_search=GovernedCrossrefSearch.for_core_staging(
                connector=connector, artifact_authority=self.core,
                trust=self.verifier,
            ),
        )["literature/search"]
        operations = GovernedResearchOperationsCore(
            self.conn, issuer=self.issuer,
            write_handlers={"literature/search": handler}, read_handlers={},
        )
        request = {
            "operation": "literature/search",
            "workspace_id": self.refs.workspace_id,
            "project_id": self.refs.project_id,
            "task_id": self.refs.task_id,
            "plan_id": self.refs.plan_id,
            "run_id": self.refs.run_id,
            "actor_id": self.refs.actor_id,
            "body": {
                "idempotency_key": "literature_stage_failure_1",
                "requested_at": NOW, "query": "bounded failure", "limit": 1,
            },
        }
        request_hash = canonical_hash(request)
        with mock.patch.object(
            operations, "_persist_staged_external_result",
            side_effect=RuntimeError("stage persistence failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "stage persistence failed"):
                operations.execute_research_once(
                    operation="literature/search", request=request,
                    refs=self.refs, request_hash=request_hash,
                )
        row = self.conn.execute(
            """SELECT status,owner_token,owner_lease_expires_at,staged_result_json
               FROM template_research_operations_v1 WHERE request_hash=?""",
            (request_hash,),
        ).fetchone()
        self.assertEqual(tuple(row), ("uncertain", None, None, None))
        with self.assertRaises(ResearchError) as retry:
            operations.execute_research_once(
                operation="literature/search", request=request,
                refs=self.refs, request_hash=request_hash,
            )
        self.assertEqual(retry.exception.code, "research.literature_reconcile_required")
        self.assertEqual(connector.calls, 1)


if __name__ == "__main__":
    unittest.main()
