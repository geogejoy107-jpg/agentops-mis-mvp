from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unittest
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from templates.research_lab.contracts import CoreRefs, ResearchError
from templates.research_lab.operations import WRITE_OPERATIONS
from template_runtime.contracts import canonical_json_sha256
from template_runtime.research_operations_mount import (
    ResearchExecutionGatewayPort,
    build_research_read_handlers,
    build_research_write_handlers,
)
from tests.templates.research_lab.support import TEST_TRUST, signed


NOW = "2026-08-12T00:00:00Z"


class ResearchOperationsMountTests(unittest.TestCase):
    def test_declared_operation_count_is_not_the_effective_mount_count(self) -> None:
        self.assertEqual(len(WRITE_OPERATIONS), 15)
        self.assertEqual(
            set(build_research_write_handlers()),
            {"budgets/evaluate"},
        )
        root = Path(__file__).resolve().parents[2]
        evidence = (
            root / "docs/templates/research_lab/C0_INTEGRATION_CHANGE_REQUEST.md"
        ).read_text(encoding="utf-8")
        normalized_evidence = " ".join(evidence.split())
        self.assertIn(
            "Exactly 15 advanced write operation contracts are declared; "
            "that declaration count is not a mount count.",
            normalized_evidence,
        )
        self.assertRegex(
            evidence,
            re.compile(
                r"Advanced write mount:\s*`CONFIGURATION_DEPENDENT`"
            ),
        )
        self.assertIn("mounted_write_operations", evidence)

    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE approvals(
              approval_id TEXT PRIMARY KEY, task_id TEXT, run_id TEXT,
              decision TEXT, subject_type TEXT, subject_id TEXT,
              created_at TEXT, decided_at TEXT
            );
            CREATE TABLE memories(
              memory_id TEXT PRIMARY KEY, workspace_id TEXT, project_id TEXT,
              review_status TEXT, source_ref TEXT, created_at TEXT, updated_at TEXT
            );
            CREATE TABLE template_domain_records_v1(
              workspace_id TEXT,project_id TEXT,namespace TEXT,kind TEXT,
              record_id TEXT,value_json TEXT,value_hash TEXT,version INTEGER,
              updated_at TEXT
            );
            CREATE TABLE template_domain_record_history_v1(
              workspace_id TEXT,project_id TEXT,namespace TEXT,kind TEXT,
              record_id TEXT,version INTEGER,anchor_type TEXT,value_json TEXT,
              value_hash TEXT,previous_history_hash TEXT,history_hash TEXT,
              audit_id TEXT,receipt_json TEXT,updated_at TEXT
            );
            INSERT INTO approvals VALUES(
              'approval:own','task:one','run:one','approved','prepared_action',
              'action:one','2026-08-12T00:00:00Z','2026-08-12T00:01:00Z'
            );
            INSERT INTO approvals VALUES(
              'approval:foreign','task:two','run:two','approved','prepared_action',
              'action:two','2026-08-12T00:00:00Z','2026-08-12T00:01:00Z'
            );
            INSERT INTO memories VALUES(
              'memory:own','workspace:one','project:one','candidate','artifact:one',
              '2026-08-12T00:00:00Z','2026-08-12T00:00:00Z'
            );
            INSERT INTO memories VALUES(
              'memory:foreign','workspace:two','project:two','approved','artifact:two',
              '2026-08-12T00:00:00Z','2026-08-12T00:00:00Z'
            );
            """
        )
        self.refs = CoreRefs(
            "workspace:one", "project:one", "task:one", "plan:one",
            "run:one", "human:one",
        )
        attempt = {
            "job_attempt_id": "attempt:one", "trial_id": "trial:one",
            "experiment_id": "experiment:one", "attempt_number": 1,
            "executor": "local", "state": "running", "heartbeat_at": NOW,
            "checkpoint_id": None, "workspace_id": self.refs.workspace_id,
            "project_id": self.refs.project_id, "task_id": self.refs.task_id,
            "run_id": self.refs.run_id,
        }
        self.conn.execute(
            """INSERT INTO template_domain_records_v1 VALUES(
                   ?,?,'research_lab','job_attempt',?,?,?,?,?)""",
            (
                self.refs.workspace_id, self.refs.project_id, "attempt:one",
                json.dumps(attempt, sort_keys=True, separators=(",", ":")),
                canonical_json_sha256(attempt), 1, NOW,
            ),
        )
        self._insert_history(
            version=1,
            anchor_type="genesis",
            value=attempt,
            value_hash=canonical_json_sha256(attempt),
            previous_history_hash="genesis",
            updated_at=NOW,
        )

    def _insert_history(
        self, *, version: int, anchor_type: str, value: Mapping[str, object], value_hash: str,
        previous_history_hash: str, updated_at: str,
    ) -> str:
        document = {
            "workspace_id": self.refs.workspace_id,
            "project_id": self.refs.project_id,
            "namespace": "research_lab",
            "kind": "job_attempt",
            "record_id": "attempt:one",
            "version": version,
            "anchor_type": anchor_type,
            "value_json": json.dumps(value, sort_keys=True, separators=(",", ":")),
            "value_hash": value_hash,
            "previous_history_hash": previous_history_hash,
            "updated_at": updated_at,
        }
        history_hash = canonical_json_sha256(document)
        receipt = None
        audit_id = None
        if anchor_type != "legacy_snapshot":
            receipt = signed(
                {
                    "workspace_id": self.refs.workspace_id,
                    "project_id": self.refs.project_id,
                    "namespace": "research_lab",
                    "kind": "job_attempt",
                    "record_id": "attempt:one",
                    "version": version,
                    "value": dict(value),
                    "value_hash": value_hash,
                    "history_anchor_type": anchor_type,
                    "previous_history_hash": previous_history_hash,
                    "history_hash": history_hash,
                    "committed": True,
                },
                "research.domain-record-commit/v1",
            )
            audit_id = receipt["payload"]["audit_id"]
        self.conn.execute(
            "INSERT INTO template_domain_record_history_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                self.refs.workspace_id, self.refs.project_id, "research_lab",
                "job_attempt", "attempt:one", version, anchor_type,
                document["value_json"], value_hash, previous_history_hash,
                history_hash, audit_id,
                None if receipt is None else json.dumps(receipt, sort_keys=True, separators=(",", ":")),
                updated_at,
            ),
        )
        return history_hash

    def tearDown(self) -> None:
        self.conn.close()

    def test_core_readbacks_are_exactly_scoped(self) -> None:
        handlers = build_research_read_handlers(
            self.conn,
            runtime_health=lambda: {"status": "unavailable", "reasons": ["provider_not_configured"]},
            receipt_verifier=TEST_TRUST,
        )
        approvals = handlers["approvals"]("approvals", self.refs)
        memory = handlers["memory"]("memory", self.refs)
        logs = handlers["attempts/logs"]("attempts/attempt:one/logs", self.refs)
        self.assertEqual([item["approval_id"] for item in approvals["items"]], ["approval:own"])
        self.assertEqual([item["memory_id"] for item in memory["items"]], ["memory:own"])
        self.assertEqual(logs["state"], "ready")
        self.assertEqual(logs["observation_level"], "exact_core_persisted_revisions")
        self.assertEqual(logs["current"]["state"], "running")
        self.assertEqual(logs["current"]["version"], 1)
        self.assertEqual(len(logs["items"]), 1)
        self.assertEqual(logs["items"][0]["record_hash"], logs["current"]["record_hash"])
        self.assertTrue(logs["raw_prompt_response_omitted"])

        attempt = json.loads(self.conn.execute(
            "SELECT value_json FROM template_domain_records_v1 WHERE record_id='attempt:one'",
        ).fetchone()["value_json"])
        attempt.update({"state": "completed", "heartbeat_at": None})
        attempt_hash = canonical_json_sha256(attempt)
        self.conn.execute(
            """UPDATE template_domain_records_v1
               SET value_json=?,value_hash=?,version=2,updated_at=?
               WHERE record_id='attempt:one'""",
            (json.dumps(attempt, sort_keys=True, separators=(",", ":")), attempt_hash,
             "2026-08-12T00:01:00Z"),
        )
        first_history_hash = self.conn.execute(
            "SELECT history_hash FROM template_domain_record_history_v1 WHERE version=1"
        ).fetchone()[0]
        self._insert_history(
            version=2, anchor_type="revision", value=attempt, value_hash=attempt_hash,
            previous_history_hash=first_history_hash,
            updated_at="2026-08-12T00:01:00Z",
        )
        logs = handlers["attempts/logs"]("attempts/attempt:one/logs", self.refs)
        self.assertEqual((logs["current"]["version"], len(logs["items"])), (2, 2))
        self.assertEqual(logs["items"][-1]["record_hash"], attempt_hash)
        self.conn.execute(
            "UPDATE template_domain_record_history_v1 SET previous_history_hash='wrong' WHERE version=2",
        )
        with self.assertRaisesRegex(ResearchError, "revision chain"):
            handlers["attempts/logs"]("attempts/attempt:one/logs", self.refs)

        with self.assertRaisesRegex(ResearchError, "not present"):
            handlers["attempts/logs"]("attempts/attempt:foreign/logs", self.refs)
        self.conn.execute(
            """UPDATE template_domain_records_v1 SET value_hash=?
               WHERE record_id='attempt:one'""",
            ("0" * 64,),
        )
        with self.assertRaisesRegex(ResearchError, "integrity"):
            handlers["attempts/logs"]("attempts/attempt:one/logs", self.refs)

    def test_attempt_log_fails_closed_on_scope_history_gap_and_storage_failure(self) -> None:
        handlers = build_research_read_handlers(
            self.conn, runtime_health=lambda: {"status": "ready"}, receipt_verifier=TEST_TRUST,
        )
        self.conn.execute(
            """UPDATE template_domain_records_v1 SET value_json=?,value_hash=?
               WHERE record_id='attempt:one'""",
            (
                json.dumps({
                    "job_attempt_id": "attempt:one", "workspace_id": "workspace:other",
                    "project_id": self.refs.project_id, "task_id": self.refs.task_id,
                    "run_id": self.refs.run_id,
                }, sort_keys=True, separators=(",", ":")),
                canonical_json_sha256({
                    "job_attempt_id": "attempt:one", "workspace_id": "workspace:other",
                    "project_id": self.refs.project_id, "task_id": self.refs.task_id,
                    "run_id": self.refs.run_id,
                }),
            ),
        )
        with self.assertRaisesRegex(ResearchError, "authenticated Core scope"):
            handlers["attempts/logs"]("attempts/attempt:one/logs", self.refs)

        self.conn.execute("DELETE FROM template_domain_records_v1")
        with self.assertRaisesRegex(ResearchError, "not present"):
            handlers["attempts/logs"]("attempts/attempt:one/logs", self.refs)

        self.conn.execute("DROP TABLE template_domain_records_v1")
        with self.assertRaises(sqlite3.OperationalError):
            handlers["attempts/logs"]("attempts/attempt:one/logs", self.refs)

    def test_invalid_persisted_version_is_storage_unavailable(self) -> None:
        handlers = build_research_read_handlers(
            self.conn, runtime_health=lambda: {"status": "ready"}, receipt_verifier=TEST_TRUST,
        )
        self.conn.execute(
            "UPDATE template_domain_records_v1 SET version='corrupt' WHERE record_id='attempt:one'",
        )
        with self.assertRaisesRegex(ResearchError, "invalid Core version") as raised:
            handlers["attempts/logs"]("attempts/attempt:one/logs", self.refs)
        self.assertEqual(raised.exception.code, "research.attempt_log_storage_unavailable")

    def test_legacy_snapshot_is_truthfully_degraded_not_exact(self) -> None:
        attempt = json.loads(self.conn.execute(
            "SELECT value_json FROM template_domain_records_v1 WHERE record_id='attempt:one'",
        ).fetchone()["value_json"])
        self.conn.execute("DELETE FROM template_domain_record_history_v1")
        self.conn.execute(
            "UPDATE template_domain_records_v1 SET version=7 WHERE record_id='attempt:one'",
        )
        self._insert_history(
            version=7, anchor_type="legacy_snapshot", value=attempt,
            value_hash=canonical_json_sha256(attempt),
            previous_history_hash="legacy_snapshot", updated_at=NOW,
        )
        handlers = build_research_read_handlers(
            self.conn, runtime_health=lambda: {"status": "ready"},
            receipt_verifier=TEST_TRUST,
        )
        logs = handlers["attempts/logs"]("attempts/attempt:one/logs", self.refs)
        self.assertEqual(logs["state"], "degraded")
        self.assertFalse(logs["history_complete"])
        self.assertEqual(logs["legacy_anchor_version"], 7)
        self.assertEqual(logs["first_exact_version"], 8)
        self.assertEqual(
            logs["observation_level"],
            "core_persisted_revisions_since_legacy_snapshot",
        )

    def test_every_signed_revision_must_bind_the_exact_attempt_scope(self) -> None:
        attempt = json.loads(self.conn.execute(
            "SELECT value_json FROM template_domain_records_v1 WHERE record_id='attempt:one'",
        ).fetchone()["value_json"])
        foreign = {**attempt, "task_id": "task:foreign", "run_id": "run:foreign"}
        foreign_hash = canonical_json_sha256(foreign)
        self.conn.execute("DELETE FROM template_domain_record_history_v1")
        first_hash = self._insert_history(
            version=1, anchor_type="genesis", value=foreign,
            value_hash=foreign_hash, previous_history_hash="genesis", updated_at=NOW,
        )
        current_hash = canonical_json_sha256(attempt)
        self._insert_history(
            version=2, anchor_type="revision", value=attempt,
            value_hash=current_hash, previous_history_hash=first_hash,
            updated_at="2026-08-12T00:01:00Z",
        )
        self.conn.execute(
            """UPDATE template_domain_records_v1
               SET value_json=?,value_hash=?,version=2,updated_at=?
               WHERE record_id='attempt:one'""",
            (
                json.dumps(attempt, sort_keys=True, separators=(",", ":")),
                current_hash,
                "2026-08-12T00:01:00Z",
            ),
        )
        handlers = build_research_read_handlers(
            self.conn, runtime_health=lambda: {"status": "ready"},
            receipt_verifier=TEST_TRUST,
        )
        with self.assertRaisesRegex(ResearchError, "exact Core scope") as raised:
            handlers["attempts/logs"]("attempts/attempt:one/logs", self.refs)
        self.assertEqual(raised.exception.code, "research.attempt_log_storage_unavailable")

    def test_unmounted_mutations_and_degraded_health_are_truthful(self) -> None:
        handlers = build_research_read_handlers(
            self.conn,
            runtime_health=lambda: {"status": "unavailable", "reasons": ["provider_not_configured"]},
            receipt_verifier=TEST_TRUST,
        )
        self.assertEqual(
            set(handlers),
            {"settings", "runtime/health", "approvals", "memory", "attempts/logs"},
        )
        settings = handlers["settings"]("settings", self.refs)
        health = handlers["runtime/health"]("runtime/health", self.refs)
        self.assertFalse(settings["mutation_operations_mounted"])
        self.assertTrue(settings["false_success_omitted"])
        self.assertEqual(health["state"], "degraded")
        self.assertTrue(health["false_success_omitted"])

    def test_budget_handler_uses_frozen_schema_and_has_no_external_effect_mode(self) -> None:
        handlers = build_research_write_handlers()
        self.assertEqual(set(handlers), {"budgets/evaluate"})
        handler = handlers["budgets/evaluate"]
        self.assertEqual(handler.transaction_mode, "sqlite")
        request = {
            "body": {
                "idempotency_key": "budget:one",
                "requested_at": NOW,
                "budget": {
                    "gpu_hours": 10,
                    "max_tokens": 1000,
                    "model_cost_usd": 50,
                    "max_concurrency": 2,
                    "max_retries": 1,
                    "timeout_seconds": 300,
                    "approval_gpu_hour_threshold": 2,
                    "approval_cost_threshold_usd": 10,
                },
                "consumed": {"gpu_hours": 9, "tokens": 100, "cost_usd": 0},
                "request": {"gpu_hours": 2, "tokens": 10, "cost_usd": 12},
                "stage": "pilot",
            },
        }
        result = handler.execute_once(
            request=request, refs=self.refs, request_hash="a" * 64,
        )
        self.assertFalse(result["allowed"])
        self.assertTrue(result["approval_required"])
        committed_at = datetime.fromisoformat(result["committed_at"].replace("Z", "+00:00"))
        self.assertIsNotNone(committed_at.tzinfo)
        self.assertNotEqual(result["committed_at"], request["body"]["requested_at"])
        for mutated in (
            {**request["body"], "extra": 1},
            {**request["body"], "budget": {**request["body"]["budget"], "gpu_hours": float("inf")}},
            {**request["body"], "budget": {**request["body"]["budget"], "max_concurrency": 1.5}},
            {**request["body"], "request": {**request["body"]["request"], "tokens": 1.5}},
            {**request["body"], "requested_at": "not-a-timestamp"},
            {**request["body"], "budget": {**request["body"]["budget"], "gpu_hours": 10**10000}},
        ):
            with self.subTest(mutated=mutated), self.assertRaises(ResearchError):
                handler.preflight(
                    request={"body": mutated}, refs=self.refs, request_hash="a" * 64,
                )

    def test_attempt_cancel_handler_records_only_authorized_durable_intent(self) -> None:
        calls = []

        class Authority:
            def authorize_and_request_local_execution_cancel(
                inner_self, *, refs, attempt_id, prepared_action_id, approval_id,
            ):
                calls.append((refs, attempt_id, prepared_action_id, approval_id))
                return {
                    "execution": {
                        "execution_id": "local_exec_1",
                        "state": "cancel_requested", "version": 8,
                    },
                    "authorization": {"receipt_hash": "a" * 64},
                    "cancel_request_hash": "b" * 64,
                }

            def verify_local_execution_cancel_intent(inner_self, **values):
                calls.append(("verify", values))
                return {"state": "terminating", "version": 9}

        handlers = build_research_write_handlers(
            local_cancel_authority=Authority(),
        )
        self.assertEqual(
            set(handlers), {"budgets/evaluate", "attempts/cancel"},
        )
        handler = handlers["attempts/cancel"]
        self.assertEqual(handler.transaction_mode, "sqlite")
        request = {"body": {
            "idempotency_key": "cancel:one", "requested_at": NOW,
            "attempt_id": "attempt:one", "prepared_action_id": "pa:cancel",
            "approval_id": "apr:cancel",
        }}
        result = handler.execute_once(
            request=request, refs=self.refs, request_hash="c" * 64,
        )
        self.assertEqual(
            (
                result["execution_state"], result["cancel_intent_recorded"],
                result["cancellation_confirmed"], result["signals_sent"],
                result["processes_started"],
                result["external_side_effects_performed"],
            ),
            ("cancel_requested", True, False, 0, 0, False),
        )
        self.assertTrue(handler.verify_committed_replay(
            request=request, refs=self.refs, request_hash="c" * 64,
            staged_result={}, committed_result={**result},
        ))
        self.assertEqual(calls[0][1:], (
            "attempt:one", "pa:cancel", "apr:cancel",
        ))
        with self.assertRaises(ResearchError):
            handler.preflight(
                request={"body": {**request["body"], "signal": "SIGKILL"}},
                refs=self.refs, request_hash="c" * 64,
            )

    def test_attempt_execute_uses_one_injected_dispatch_and_exact_readbacks(self) -> None:
        calls: list[tuple[str, Mapping[str, object]]] = []
        request_hash = "d" * 64
        body = {
            "idempotency_key": "execute:one",
            "requested_at": NOW,
            "attempt_id": "attempt:one",
            "prepared_action_id": "action:execute",
            "approval_id": "approval:execute",
        }

        def readback(values: Mapping[str, object]) -> Mapping[str, object]:
            refs = values["refs"]
            self.assertIsInstance(refs, CoreRefs)
            return {
                "schema_version": "research-execution-dispatch/v1",
                "operation_request_hash": request_hash,
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
                "idempotency_key": body["idempotency_key"],
                "requested_at": body["requested_at"],
                "attempt_id": body["attempt_id"],
                "prepared_action_id": body["prepared_action_id"],
                "approval_id": body["approval_id"],
                "dispatch_id": "dispatch:one",
                "execution_id": "execution:one",
                "executor": "ssh",
                "compute_target_id": "target:remote-one",
                "dispatch_state": "accepted",
                "dispatched_at": "2026-08-12T00:02:00Z",
                "authorization_receipt_hash": "a" * 64,
                "dispatch_receipt_hash": "b" * 64,
                "execution_dispatch_receipt": {
                    "payload": {"dispatch_id": "dispatch:one"},
                    "proof": {"purpose": "research.execution-dispatch.v1"},
                    "receipt_hash": "b" * 64,
                },
                "audit_id": "audit:dispatch-one",
                "authority": "research_execution_gateway",
                "durably_observed": True,
                "external_side_effects_performed": True,
            }

        def committed_readback(values: Mapping[str, object]) -> Mapping[str, object]:
            refs = values["refs"]
            return {
                "schema_version": "research-attempt-execution-commit/v1",
                "operation_request_hash": request_hash,
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
                "idempotency_key": body["idempotency_key"],
                "requested_at": body["requested_at"],
                "attempt_id": body["attempt_id"],
                "prepared_action_id": body["prepared_action_id"],
                "approval_id": body["approval_id"],
                "dispatch_id": "dispatch:one",
                "execution_id": "execution:one",
                "executor": "ssh",
                "compute_target_id": "target:remote-one",
                "attempt_state": "running",
                "attempt_version": 2,
                "dispatch_receipt_hash": "b" * 64,
                "authorization_receipt_hash": "a" * 64,
                "execution_receipt_hash": "c" * 64,
                "domain_transition_committed": True,
                "audit_id": "audit:execution-one",
                "authority": "mis_core",
                "committed": True,
                "committed_at": "2026-08-12T00:02:01Z",
                "external_side_effects_performed": True,
            }

        class Gateway:
            def dispatch_attempt_once(inner_self, **values):
                calls.append(("dispatch", values))
                self.assertEqual(
                    values["operation_request_hash"], request_hash,
                )
                return readback(values)

            def find_attempt_dispatch_by_request_hash(inner_self, **values):
                calls.append(("find", values))
                self.assertEqual(
                    values["operation_request_hash"], request_hash,
                )
                return readback(values)

            def finalize_attempt_dispatch_once(inner_self, **values):
                calls.append(("finalize", values))
                self.assertEqual(values["staged_dispatch"]["dispatch_id"], "dispatch:one")
                return committed_readback(values)

            def find_committed_attempt_execution_by_request_hash(
                inner_self, **values,
            ):
                calls.append(("find_committed", values))
                return committed_readback(values)

        gateway = Gateway()
        self.assertIsInstance(gateway, ResearchExecutionGatewayPort)
        self.assertNotIn("attempts/execute", build_research_write_handlers())
        handler = build_research_write_handlers(
            attempt_execution_gateway=gateway,
        )["attempts/execute"]
        self.assertEqual(handler.transaction_mode, "external")

        staged = handler.execute_once(
            request={"body": body}, refs=self.refs, request_hash=request_hash,
        )
        self.assertEqual([name for name, _ in calls], ["dispatch", "find"])
        self.assertEqual(
            (
                staged["dispatch_state"], staged["dispatch_durably_observed"],
                staged["external_side_effects_performed"],
            ),
            ("accepted", True, True),
        )
        self.assertNotIn("command", staged)
        self.assertNotIn("environment", staged)
        self.assertEqual(
            staged["execution_dispatch_receipt"]["receipt_hash"], "b" * 64,
        )

        self.assertEqual(
            handler.reconcile(
                request={"body": body}, refs=self.refs,
                request_hash=request_hash,
            ),
            staged,
        )
        validated = handler.validate_staged_result(
            request={"body": body}, refs=self.refs,
            request_hash=request_hash, staged_result=staged,
        )
        self.assertEqual(validated, staged)
        finalized = handler.finalize_sqlite(
            request={"body": body}, refs=self.refs,
            request_hash=request_hash, staged_result=staged,
        )
        self.assertTrue(finalized["domain_transition_committed"])
        self.assertEqual((finalized["attempt_state"], finalized["attempt_version"]), (
            "running", 2,
        ))
        self.assertEqual(finalized["execution_receipt_hash"], "c" * 64)
        self.assertTrue(handler.verify_committed_replay(
            request={"body": body}, refs=self.refs,
            request_hash=request_hash, staged_result=staged,
            committed_result={
                **finalized,
                "operation": "attempts/execute",
                "request_hash": request_hash,
                "run_id": self.refs.run_id,
                "committed": True,
            },
        ))
        self.assertEqual([name for name, _ in calls].count("dispatch"), 1)

        for injected in (
            {**body, "command": ["python", "train.py"]},
            {**body, "executor": "ssh"},
            {**body, "environment": {"TOKEN": "caller-value"}},
        ):
            with self.subTest(injected=injected), self.assertRaises(ResearchError):
                handler.preflight(
                    request={"body": injected}, refs=self.refs,
                    request_hash=request_hash,
                )

    def test_attempt_execute_reconcile_never_dispatches_missing_effect(self) -> None:
        calls: list[str] = []

        class MissingGateway:
            def dispatch_attempt_once(inner_self, **values):
                calls.append("dispatch")
                raise AssertionError("reconcile must not dispatch")

            def find_attempt_dispatch_by_request_hash(inner_self, **values):
                calls.append("find")
                return None

            def finalize_attempt_dispatch_once(inner_self, **values):
                raise AssertionError("missing dispatch must not finalize")

            def find_committed_attempt_execution_by_request_hash(
                inner_self, **values,
            ):
                return None

        body = {
            "idempotency_key": "execute:missing",
            "requested_at": NOW,
            "attempt_id": "attempt:one",
            "prepared_action_id": "action:execute",
            "approval_id": "approval:execute",
        }
        handler = build_research_write_handlers(
            attempt_execution_gateway=MissingGateway(),
        )["attempts/execute"]
        with self.assertRaisesRegex(ResearchError, "was not repeated"):
            handler.reconcile(
                request={"body": body}, refs=self.refs,
                request_hash="e" * 64,
            )
        self.assertEqual(calls, ["find"])

        class IncompleteGateway:
            def dispatch_attempt_once(inner_self, **values):
                return {}

        with self.assertRaisesRegex(TypeError, "complete"):
            build_research_write_handlers(
                attempt_execution_gateway=IncompleteGateway(),
            )

    def test_claim_and_invalidation_handlers_bind_frozen_inputs_to_service(self) -> None:
        calls: list[tuple[str, Mapping[str, object]]] = []

        class Decision:
            def to_dict(self):
                return {"status": "supported", "eligible": True}

        class Service:
            def start_job_attempt(inner_self, *, refs, **values):
                calls.append(("start", values))
                return {
                    "job_attempt_id": "attempt:one", "trial_id": values["trial_id"],
                    "attempt_number": 1, "executor": values["executor"],
                    "compute_target_id": values["compute_target_id"],
                    "state": "prepared", "version": 1,
                    "admission_receipt_hash": "a" * 64,
                }

            def decide_claim(inner_self, *, refs, **values):
                calls.append(("claim", values))
                return ({
                    "research_claim_id": values["claim_id"],
                    "status": "supported",
                    "claim_evidence_ids": ["cev:one"],
                    "version": 1,
                }, Decision())

            def invalidate_evidence(inner_self, *, refs, **values):
                calls.append(("invalidate", values))
                return (values["root_evidence_id"], "claim:dependent")

        handlers = build_research_write_handlers(service=Service())
        self.assertEqual(
            set(handlers),
            {
                "attempts/start", "budgets/evaluate", "claims/decide",
                "evidence/invalidate",
            },
        )
        attempt_request = {"body": {
            "idempotency_key": "attempt:one", "requested_at": NOW,
            "trial_id": "trial:one", "executor": "local",
            "compute_target_id": "target:one",
        }}
        attempt = handlers["attempts/start"].execute_once(
            request=attempt_request, refs=self.refs, request_hash="0" * 64,
        )
        self.assertEqual((attempt["state"], attempt["executor_started"]), ("prepared", False))
        claim_request = {"body": {
            "idempotency_key": "claim:one", "requested_at": NOW,
            "claim_id": "claim:one", "statement": "candidate wins",
            "stage": "confirmatory", "evidence": [{"evidence_id": "ev:one"}],
            "reviewer_id": "reviewer:one",
        }}
        claim = handlers["claims/decide"].execute_once(
            request=claim_request, refs=self.refs, request_hash="a" * 64,
        )
        self.assertEqual((claim["status"], claim["version"]), ("supported", 1))
        invalidation_request = {"body": {
            "idempotency_key": "invalidate:one", "requested_at": NOW,
            "root_evidence_id": "ev:one",
            "reason": "stale artifact",
        }}
        invalidated = handlers["evidence/invalidate"].execute_once(
            request=invalidation_request, refs=self.refs, request_hash="b" * 64,
        )
        self.assertEqual(invalidated["affected_count"], 2)
        self.assertEqual([call[0] for call in calls], ["start", "claim", "invalidate"])
        for handler_name, body in (
            ("attempts/start", {**attempt_request["body"], "executor": "docker"}),
            ("attempts/start", {**attempt_request["body"], "executor": "ssh"}),
            ("claims/decide", {**claim_request["body"], "reviewer_id": "bad id"}),
            ("evidence/invalidate", {**invalidation_request["body"], "edges": []}),
            ("evidence/invalidate", {**invalidation_request["body"], "reason": "x" * 501}),
        ):
            with self.subTest(handler=handler_name), self.assertRaises(ResearchError):
                handlers[handler_name].preflight(
                    request={"body": body}, refs=self.refs, request_hash="c" * 64,
                )

    def test_migration_dry_run_reads_only_the_core_owned_projection(self) -> None:
        calls: list[str] = []

        def source(*, workspace_id):
            calls.append(workspace_id)
            return {
                "schema_state": "ready",
                "records": (
                    {"kind": "experiment", "id": "experiment:one", "value": {}},
                    {"kind": "trial", "id": "trial:one", "value": {}},
                ),
            }

        handler = build_research_write_handlers(legacy_source=source)["migration/dry-run"]
        request = {"body": {
            "idempotency_key": "migration:one", "requested_at": NOW,
            "target_version": "1.0.0",
        }}
        preview = handler.execute_once(
            request=request, refs=self.refs, request_hash="d" * 64,
        )
        self.assertEqual(calls, [self.refs.workspace_id])
        self.assertEqual((preview["valid"], preview["record_count"]), (True, 2))
        self.assertEqual(preview["target_project_id"], self.refs.project_id)
        self.assertFalse(preview["caller_records_accepted"])
        for body in (
            {**request["body"], "records": []},
            {**request["body"], "target_version": "2.0.0"},
        ):
            with self.assertRaises(ResearchError):
                handler.preflight(
                    request={"body": body}, refs=self.refs, request_hash="e" * 64,
                )

    def test_migration_apply_and_restore_use_only_core_authority(self) -> None:
        calls: list[tuple[str, Mapping[str, object]]] = []
        migration_ids = ["research_lab.migration.0_1_0_to_1_0_0"]
        apply_hash = "a" * 64
        restore_hash = "b" * 64

        class Authority:
            def create_research_migration_backup_once(inner_self, **values):
                calls.append(("backup", values))
                refs = values["refs"]
                return {
                    "request_hash": values["request_hash"],
                    "workspace_id": refs.workspace_id,
                    "project_id": refs.project_id,
                    "task_id": refs.task_id,
                    "plan_id": refs.plan_id,
                    "run_id": refs.run_id,
                    "actor_id": refs.actor_id,
                    "prepared_action_id": values["prepared_action_id"],
                    "approval_id": values["approval_id"],
                    "target_version": values["target_version"],
                    "migration_ids": list(values["migration_ids"]),
                    "backup_receipt_id": "rbkp_aaaaaaaaaaaaaaaaaaaaaaaa",
                    "backup_sha256": "1" * 64,
                    "receipt_hash": "2" * 64,
                    "verified": True,
                    "authority": "mis_core",
                    "audit_id": "aud_migration_backup",
                }

            def apply_research_migration_once(inner_self, **values):
                calls.append(("apply", values))
                result = apply_result(values["refs"], values["request_hash"])
                self.assertEqual(
                    values["backup_receipt_id"],
                    "rbkp_aaaaaaaaaaaaaaaaaaaaaaaa",
                )
                return result

            def find_research_migration_by_request_hash(inner_self, **values):
                calls.append(("find_apply", values))
                return apply_result(values["refs"], values["request_hash"])

            def restore_research_migration_once(inner_self, **values):
                calls.append(("restore", values))
                return restore_result(values["refs"], values["request_hash"])

            def find_research_migration_restore_by_request_hash(
                inner_self, **values,
            ):
                calls.append(("find_restore", values))
                return restore_result(values["refs"], values["request_hash"])

        def apply_result(refs, request_hash):
            return {
                "request_hash": request_hash,
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
                "target_version": "1.0.0",
                "migration_ids": migration_ids,
                "prepared_action_id": "action:apply",
                "approval_id": "approval:apply",
                "backup_receipt_id": "rbkp_aaaaaaaaaaaaaaaaaaaaaaaa",
                "migration_transaction_id": "rmig_aaaaaaaaaaaaaaaaaaaaaaaa",
                "record_count": 5,
                "migration_checksum": "migration-checksum",
                "source_hash": "3" * 64,
                "dry_run_hash": "4" * 64,
                "bindings_hash": "5" * 64,
                "readback_hash": "6" * 64,
                "authorization_receipt_hash": "7" * 64,
                "receipt_hash": "8" * 64,
                "audit_id": "aud_migration_apply",
                "authority": "mis_core",
                "committed": True,
                "committed_at": NOW,
            }

        def restore_result(refs, request_hash):
            return {
                "request_hash": request_hash,
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "plan_id": refs.plan_id,
                "run_id": refs.run_id,
                "actor_id": refs.actor_id,
                "migration_transaction_id": "rmig_aaaaaaaaaaaaaaaaaaaaaaaa",
                "backup_receipt_id": "rbkp_aaaaaaaaaaaaaaaaaaaaaaaa",
                "mode": "restore",
                "prepared_action_id": "action:restore",
                "approval_id": "approval:restore",
                "restore_transaction_id": "rrst_bbbbbbbbbbbbbbbbbbbbbbbb",
                "record_count": 5,
                "archive_bindings_hash": "9" * 64,
                "readback_hash": "a" * 64,
                "authorization_receipt_hash": "b" * 64,
                "receipt_hash": "c" * 64,
                "audit_id": "aud_migration_restore",
                "authority": "mis_core",
                "restored": True,
                "delete_v1_records": False,
                "archive_v1_records": True,
                "restored_at": NOW,
            }

        handlers = build_research_write_handlers(migration_authority=Authority())
        self.assertEqual(
            {"migration/apply", "migration/restore"},
            {name for name in handlers if name.startswith("migration/")},
        )
        apply = handlers["migration/apply"]
        restore = handlers["migration/restore"]
        self.assertEqual((apply.transaction_mode, restore.transaction_mode), (
            "external", "external",
        ))
        apply_body = {
            "idempotency_key": "migration:apply", "requested_at": NOW,
            "target_version": "1.0.0", "migration_ids": migration_ids,
            "prepared_action_id": "action:apply",
            "approval_id": "approval:apply",
        }
        applied = apply.execute_once(
            request={"body": apply_body}, refs=self.refs,
            request_hash=apply_hash,
        )
        self.assertTrue(applied["migration_committed"])
        self.assertFalse(applied["caller_records_accepted"])
        self.assertFalse(applied["legacy_source_mutated"])
        self.assertEqual(applied["record_count"], 5)
        self.assertTrue(apply.verify_committed_replay(
            request={"body": apply_body}, refs=self.refs,
            request_hash=apply_hash, staged_result=applied,
            committed_result={
                **applied, "operation": "migration/apply",
                "request_hash": apply_hash, "run_id": self.refs.run_id,
                "committed": True,
            },
        ))
        replay = apply.reconcile(
            request={"body": apply_body}, refs=self.refs,
            request_hash=apply_hash,
        )
        self.assertEqual(replay, applied)

        restore_body = {
            "idempotency_key": "migration:restore", "requested_at": NOW,
            "backup_receipt_id": "rbkp_aaaaaaaaaaaaaaaaaaaaaaaa",
            "migration_transaction_id": "rmig_aaaaaaaaaaaaaaaaaaaaaaaa",
            "mode": "restore", "prepared_action_id": "action:restore",
            "approval_id": "approval:restore",
        }
        restored = restore.execute_once(
            request={"body": restore_body}, refs=self.refs,
            request_hash=restore_hash,
        )
        self.assertTrue(restored["restored"])
        self.assertTrue(restored["archive_v1_records"])
        self.assertFalse(restored["delete_v1_records"])
        self.assertTrue(restore.verify_committed_replay(
            request={"body": restore_body}, refs=self.refs,
            request_hash=restore_hash, staged_result=restored,
            committed_result={
                **restored, "operation": "migration/restore",
                "request_hash": restore_hash, "run_id": self.refs.run_id,
                "committed": True,
            },
        ))
        self.assertEqual(
            restore.reconcile(
                request={"body": restore_body}, refs=self.refs,
                request_hash=restore_hash,
            ),
            restored,
        )
        self.assertEqual(
            [name for name, _ in calls],
            [
                "backup", "apply", "find_apply", "find_apply", "restore",
                "find_restore", "find_restore",
            ],
        )
        self.assertNotIn("records", calls[0][1])

        for body in (
            {**apply_body, "records": []},
            {**apply_body, "migration_ids": migration_ids + ["unexpected"]},
            {**apply_body, "migration_ids": tuple(migration_ids)},
            {**restore_body, "mode": "delete"},
            {**restore_body, "source": []},
        ):
            handler = apply if "target_version" in body else restore
            with self.subTest(body=body), self.assertRaises(ResearchError):
                handler.preflight(
                    request={"body": body}, refs=self.refs,
                    request_hash="d" * 64,
                )

    def test_migration_reconcile_never_repeats_missing_core_mutation(self) -> None:
        class MissingAuthority:
            @staticmethod
            def find_research_migration_by_request_hash(**values):
                return None

            @staticmethod
            def find_research_migration_restore_by_request_hash(**values):
                return None

        handlers = build_research_write_handlers(
            migration_authority=MissingAuthority(),
        )
        with self.assertRaisesRegex(ResearchError, "was not repeated"):
            handlers["migration/apply"].reconcile(
                request={"body": {
                    "idempotency_key": "migration:apply", "requested_at": NOW,
                    "target_version": "1.0.0",
                    "migration_ids": [
                        "research_lab.migration.0_1_0_to_1_0_0",
                    ],
                    "prepared_action_id": "action:apply",
                    "approval_id": "approval:apply",
                }}, refs=self.refs, request_hash="a" * 64,
            )
        with self.assertRaisesRegex(ResearchError, "was not repeated"):
            handlers["migration/restore"].reconcile(
                request={"body": {
                    "idempotency_key": "migration:restore",
                    "requested_at": NOW,
                    "backup_receipt_id": "rbkp_aaaaaaaaaaaaaaaaaaaaaaaa",
                    "migration_transaction_id": "rmig_aaaaaaaaaaaaaaaaaaaaaaaa",
                    "mode": "restore",
                    "prepared_action_id": "action:restore",
                    "approval_id": "approval:restore",
                }}, refs=self.refs, request_hash="b" * 64,
            )

    def test_migration_apply_rejects_backup_with_different_authority_ids(self) -> None:
        class MismatchedBackupAuthority:
            @staticmethod
            def create_research_migration_backup_once(**values):
                refs = values["refs"]
                return {
                    "request_hash": values["request_hash"],
                    "workspace_id": refs.workspace_id,
                    "project_id": refs.project_id,
                    "task_id": refs.task_id,
                    "plan_id": refs.plan_id,
                    "run_id": refs.run_id,
                    "actor_id": refs.actor_id,
                    "prepared_action_id": "action:other",
                    "approval_id": "approval:other",
                    "target_version": values["target_version"],
                    "migration_ids": list(values["migration_ids"]),
                    "backup_receipt_id": "rbkp_aaaaaaaaaaaaaaaaaaaaaaaa",
                    "backup_sha256": "1" * 64,
                    "receipt_hash": "2" * 64,
                    "verified": True,
                    "authority": "mis_core",
                    "audit_id": "aud_migration_backup",
                }

            @staticmethod
            def apply_research_migration_once(**values):
                raise AssertionError("mismatched backup authority must not apply")

        handler = build_research_write_handlers(
            migration_authority=MismatchedBackupAuthority(),
        )["migration/apply"]
        with self.assertRaisesRegex(ResearchError, "exact signed Core readback"):
            handler.execute_once(
                request={"body": {
                    "idempotency_key": "migration:authority-mismatch",
                    "requested_at": NOW,
                    "target_version": "1.0.0",
                    "migration_ids": [
                        "research_lab.migration.0_1_0_to_1_0_0",
                    ],
                    "prepared_action_id": "action:apply",
                    "approval_id": "approval:apply",
                }},
                refs=self.refs,
                request_hash="d" * 64,
            )

    def test_literature_search_handler_is_external_exact_and_reconcilable(self) -> None:
        calls = []

        class Search:
            def stage(
                inner_self, refs, query, limit, idempotency_key,
                operation_request_hash,
            ):
                calls.append((query, limit, idempotency_key, refs, operation_request_hash))
                return {
                    "schema_version": "research-literature-safe-stage/v1",
                    "request_hash": "a" * 64, "results_hash": "b" * 64,
                    "idempotency_key": idempotency_key,
                    "external_write_performed": False,
                    "raw_response_persisted": False,
                    "abstract_persisted": False,
                    "items": [],
                }

            def validate_stage(inner_self, **kwargs):
                return kwargs["staged_result"]

            def finalize_stage(inner_self, **kwargs):
                return {
                    "state": "committed", "committed": True,
                    "authority": "mis_core", "request_hash": "a" * 64,
                    "receipt_hash": "c" * 64,
                    "audit_id": "aud_tpl_1234567890abcdef12345678",
                    "external_write_performed": False,
                    "raw_response_persisted": False,
                    "abstract_persisted": False, "items": [],
                    "committed_at": NOW,
                }

        handler = build_research_write_handlers(
            literature_search=Search(),
        )["literature/search"]
        self.assertEqual(handler.transaction_mode, "external")
        body = {
            "idempotency_key": "literature:one", "requested_at": NOW,
            "query": "  graph\nlearning  ", "limit": 3,
        }
        first = handler.execute_once(
            request={"body": body}, refs=self.refs, request_hash="a" * 64,
        )
        staged = handler.validate_staged_result(
            request={"body": body}, refs=self.refs, request_hash="a" * 64,
            staged_result=first,
        )
        finalized = handler.finalize_sqlite(
            request={"body": body}, refs=self.refs, request_hash="a" * 64,
            staged_result=staged,
        )
        self.assertTrue(finalized["committed"])
        self.assertEqual([value[:3] for value in calls], [
            ("graph learning", 3, "literature:one"),
        ])
        self.assertEqual([value[4] for value in calls], ["a" * 64])
        for invalid in (
            {**body, "query": "x"},
            {**body, "limit": True},
            {**body, "limit": 21},
            {**body, "raw_response": "caller content"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ResearchError):
                handler.preflight(
                    request={"body": invalid}, refs=self.refs,
                    request_hash="a" * 64,
                )

        with self.assertRaisesRegex(ResearchError, "reconcile"):
            handler.reconcile(
                request={"body": body}, refs=self.refs, request_hash="a" * 64,
            )

    def test_memory_candidate_is_artifact_bound_and_candidate_only(self) -> None:
        class Repository:
            def require_core(inner_self, *, authority, record_id, refs):
                self.assertEqual((authority, record_id), ("artifact", "artifact:one"))
                return {
                    "artifact_id": record_id, "run_id": refs.run_id,
                    "sha256": "a" * 64, "sha256_verified": True,
                }

        class Service:
            repository = Repository()

        calls = []

        def create(**values):
            calls.append(values)
            refs = values["refs"]
            return {
                "memory_id": "memory:one", "workspace_id": refs.workspace_id,
                "project_id": refs.project_id, "task_id": refs.task_id,
                "run_id": refs.run_id, "actor_id": refs.actor_id,
                "review_status": "candidate", "memory_type": values["memory_type"],
                "source_artifact_id": values["source_artifact_id"],
                "source_artifact_sha256": values["source_artifact_sha256"],
                "canonical_text_sha256": hashlib.sha256(
                    values["canonical_text"].encode("utf-8")
                ).hexdigest(),
                "value_hash": "c" * 64,
                "confidence": values["confidence"],
                "ttl_review_due_at": values["ttl_review_due_at"],
            }

        handler = build_research_write_handlers(
            service=Service(), memory_candidate_creator=create,
        )["memory/candidate"]
        request = {"body": {
            "idempotency_key": "memory:one", "requested_at": NOW,
            "memory_type": "artifact_summary",
            "canonical_text": "Verified experiment summary.",
            "source_artifact_id": "artifact:one", "confidence": 0.8,
            "ttl_review_due_at": "2027-01-01T00:00:00Z",
        }}
        saved = handler.execute_once(
            request=request, refs=self.refs, request_hash="f" * 64,
        )
        self.assertEqual(saved["review_status"], "candidate")
        self.assertFalse(saved["promotion_performed"])
        self.assertEqual(calls[0]["source_artifact_sha256"], "a" * 64)
        for body in (
            {**request["body"], "review_status": "approved"},
            {**request["body"], "canonical_text": "api_key=do-not-store"},
            {
                **request["body"],
                "canonical_text": "AWS_SECRET_ACCESS_KEY=do-not-store-this-value",
            },
            {
                **request["body"],
                "canonical_text": "postgresql://research:do-not-store@db.internal/core",
            },
            {
                **request["body"],
                "canonical_text": "amqps://research:do-not-store@broker.internal/vhost",
            },
            {
                **request["body"],
                "canonical_text": 'AWS_SECRET_ACCESS_KEY = "abc def ghi"',
            },
            {**request["body"], "confidence": 10**10000},
            {**request["body"], "ttl_review_due_at": "2026-01-01T00:00:00Z"},
        ):
            with self.assertRaises(ResearchError):
                handler.preflight(
                    request={"body": body}, refs=self.refs, request_hash="0" * 64,
                )

    def test_bdci_export_derives_evidence_and_materializes_no_inline_content(self) -> None:
        protocol_hash = "a" * 64
        records = {
            ("experiment", "experiment:one"): {
                "experiment_id": "experiment:one", "protocol_id": "protocol:one",
                "protocol_hash": protocol_hash,
            },
            ("protocol", "protocol:one"): {
                "protocol_id": "protocol:one", "experiment_id": "experiment:one",
                "protocol_hash": protocol_hash, "frozen": True,
                "primary_metric": "accuracy", "code_commit": "b" * 40,
                "dataset_version": "dataset-v1", "environment_lock_hash": "c" * 64,
                "seeds": [7, 11],
            },
            ("research_claim", "claim:one"): {
                "research_claim_id": "claim:one", "status": "supported",
                "protocol_hash": protocol_hash, "claim_evidence_ids": ["evidence:one"],
            },
            ("claim_evidence", "evidence:one"): {
                "claim_evidence_id": "evidence:one", "research_claim_id": "claim:one",
                "status": "active", "protocol_hash": protocol_hash,
                "job_attempt_id": "attempt:one", "evaluation_id": "evaluation:one",
                "reviewer_id": "reviewer:one", "metric_artifact_id": "artifact:metric",
                "figure_table_artifact_id": "artifact:figure",
                "seed": 7, "role": "candidate",
            },
            ("trial", "trial:one"): {
                "trial_id": "trial:one", "state": "completed",
                "protocol_hash": protocol_hash, "seed": 7,
                "parameters": {"role": "candidate"},
            },
            ("job_attempt", "attempt:one"): {
                "job_attempt_id": "attempt:one", "state": "completed",
                "run_id": self.refs.run_id, "protocol_hash": protocol_hash,
                "trial_id": "trial:one",
            },
        }
        metric = {
            "metric_snapshot_id": "metric:one", "job_attempt_id": "attempt:one",
            "artifact_id": "artifact:metric",
        }
        artifacts = {
            artifact_id: {
                "artifact_id": artifact_id, "run_id": self.refs.run_id,
                "sha256": hashlib.sha256(artifact_id.encode()).hexdigest(),
                "sha256_verified": True, "media_type": "application/json",
            }
            for artifact_id in (
                "artifact:paper", "artifact:tex", "artifact:manifest",
                "artifact:metric", "artifact:figure",
            )
        }

        class Repository:
            def require(inner_self, *, kind, record_id, workspace_id, project_id):
                try:
                    return records[(kind, record_id)]
                except KeyError as exc:
                    raise ResearchError("research.not_found", "missing") from exc

            def list(inner_self, *, kind, workspace_id, project_id, filters=None):
                return [metric] if kind == "metric_snapshot" else []

            def require_core(inner_self, *, authority, record_id, refs):
                if authority == "artifact":
                    return artifacts[record_id]
                if authority == "evaluation":
                    return {
                        "evaluation_id": record_id, "status": "passed",
                        "run_id": refs.run_id, "job_attempt_id": "attempt:one",
                        "claim_id": "claim:one", "reviewer_id": "reviewer:one",
                        "protocol_hash": protocol_hash,
                        "metric_artifact_id": "artifact:metric",
                        "figure_table_artifact_id": "artifact:figure",
                        "supports_claim": True, "support_strength": "strong",
                    }
                if authority == "identity":
                    return {"identity_id": record_id}
                raise AssertionError((authority, record_id))

        class Service:
            repository = Repository()

            def validate_core_evidence_chain(inner_self, *, refs, artifact_ids, evaluation_ids):
                self.assertEqual(tuple(evaluation_ids), ("evaluation:one",))
                self.assertEqual(set(artifact_ids), set(artifacts))
                return {
                    "verified": True, "run_status": "completed",
                    "evidence_chain_hash": "d" * 64,
                }

        content = {
            "artifact:paper": ("text/markdown", "# Verified results\n"),
            "artifact:tex": ("application/x-tex", "\\section{Results}\n"),
            "artifact:manifest": (
                "application/json",
                '{"input_schema":{"prediction":"number"},"output_schema":{"score":"number"}}',
            ),
        }
        materialized = []

        def read_content(*, refs, artifact_id, allowed_media_types):
            media_type, text = content[artifact_id]
            self.assertIn(media_type, allowed_media_types)
            return {
                "artifact_id": artifact_id, "media_type": media_type, "text": text,
                "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "size_bytes": len(text.encode()),
            }

        def materialize(**values):
            materialized.append(values)
            package = values["package"]
            entries = package["manifest"]["entries"]
            return {
                "package_id": "bdci_pkg_one",
                "package_hash": package["package_hash"],
                "entry_count": 6,
                "workspace_id": values["refs"].workspace_id,
                "project_id": values["refs"].project_id,
                "task_id": values["refs"].task_id,
                "run_id": values["refs"].run_id,
                "total_size_bytes": sum(item["size_bytes"] for item in entries),
                "entries": entries,
            }

        handler = build_research_write_handlers(
            service=Service(), artifact_content_reader=read_content,
            bdci_package_materializer=materialize,
        )["exports/bdci"]
        body = {
            "idempotency_key": "bdci:one", "requested_at": NOW,
            "experiment_id": "experiment:one", "claim_ids": ["claim:one"],
            "short_paper_artifact_id": "artifact:paper",
            "iclr_export_artifact_id": "artifact:tex",
            "input_output_manifest_artifact_id": "artifact:manifest",
        }
        result = handler.execute_once(
            request={"body": body}, refs=self.refs, request_hash="e" * 64,
        )
        self.assertEqual((result["entry_count"], result["materialized"]), (6, True))
        self.assertEqual(
            (result["published"], result["submission_performed"], result["content_inline"]),
            (False, False, False),
        )
        self.assertNotIn("files", result)
        self.assertEqual(materialized[0]["request_hash"], "e" * 64)
        for invalid in (
            {**body, "short_paper": "caller content"},
            {**body, "claim_ids": ["claim:one", "claim:one"]},
            {**body, "claim_ids": ["claim:z", "claim:a"]},
            {**body, "iclr_export_artifact_id": "artifact:paper"},
        ):
            with self.assertRaises(ResearchError):
                handler.preflight(
                    request={"body": invalid}, refs=self.refs, request_hash="f" * 64,
                )

    def test_runtime_resume_handler_rejects_authority_fields_and_binds_core_refs(self) -> None:
        class Coordinator:
            def __init__(inner_self) -> None:
                inner_self.calls = []

            def resume(
                inner_self, runtime_request_id, checkpoint_ref, action_hash,
                *, refs,
            ):
                inner_self.calls.append({
                    "runtime_request_id": runtime_request_id,
                    "checkpoint_ref": checkpoint_ref,
                    "action_hash": action_hash,
                    "refs": refs,
                })
                return {
                    "state": "running",
                    "runtime_receipt_id": "runtime_receipt:one",
                    "approval_id": "approval:core",
                    "prepared_action_id": "action:core",
                    "verification_receipt_hash": "c" * 64,
                    "receipt_hash": "d" * 64,
                }

        coordinator = Coordinator()
        handler = build_research_write_handlers(
            runtime_resume_coordinator=coordinator,
        )["runtime/resume"]
        body = {
            "idempotency_key": "runtime-resume:one",
            "requested_at": NOW,
            "runtime_request_id": "runtime_request:one",
            "checkpoint_ref": "checkpoint:one",
            "action_hash": "a" * 64,
        }
        handler.preflight(
            request={"body": body}, refs=self.refs, request_hash="b" * 64,
        )
        result = handler.execute_once(
            request={"body": body}, refs=self.refs, request_hash="b" * 64,
        )
        self.assertEqual(len(coordinator.calls), 1)

        self.assertEqual(coordinator.calls[0], {
            "runtime_request_id": "runtime_request:one",
            "checkpoint_ref": "checkpoint:one",
            "action_hash": "a" * 64,
            "refs": self.refs,
        })
        self.assertEqual(result["state"], "running")
        self.assertEqual(result["approval_id"], "approval:core")
        self.assertEqual(result["prepared_action_id"], "action:core")
        self.assertIn("committed_at", result)
        self.assertTrue(result["runtime_receipt_verified"])
        self.assertTrue(result["runtime_acceptance_verified"])
        self.assertTrue(result["reconcile_required"])
        self.assertRegex(
            result["next_reconcile_idempotency_key"],
            r"^runtime-reconcile:[0-9a-f]{48}$",
        )

        for authority_field, value in (
            ("workspace_id", self.refs.workspace_id),
            ("project_id", self.refs.project_id),
            ("task_id", self.refs.task_id),
            ("plan_id", self.refs.plan_id),
            ("run_id", self.refs.run_id),
            ("actor_id", self.refs.actor_id),
            ("approval_id", "approval:caller"),
            ("prepared_action_id", "action:caller"),
        ):
            with self.subTest(authority_field=authority_field):
                with self.assertRaises(ResearchError):
                    handler.preflight(
                        request={"body": {**body, authority_field: value}},
                        refs=self.refs,
                        request_hash="e" * 64,
                    )
        self.assertEqual(len(coordinator.calls), 1)

    def test_runtime_dispatch_handler_returns_reconcile_contract_without_restarting(self) -> None:
        class Coordinator:
            def __init__(inner_self) -> None:
                inner_self.calls = []

            def health(inner_self):
                return {
                    "status": "ready", "pinned_version": "0.1.16",
                    "installed_version": "0.1.16",
                }

            def dispatch_governed(inner_self, **values):
                inner_self.calls.append(values)
                return {
                    "state": "running", "role": "research_lead",
                    "runtime_request_id": values["runtime_request_id"],
                    "runtime_receipt_id": "runtime_receipt:dispatch",
                    "authorization_receipt_hash": "a" * 64,
                    "verification_receipt_hash": "b" * 64,
                    "domain_receipt": None, "receipt_hash": "c" * 64,
                }

        coordinator = Coordinator()
        handler = build_research_write_handlers(
            runtime_dispatch_coordinator=coordinator,
        )["runtime/dispatch"]
        body = {
            "idempotency_key": "runtime-dispatch:one", "requested_at": NOW,
            "runtime_request_id": "runtime_request:dispatch",
            "input_event_id": "event:project-created",
            "input_ref": "artifact:input",
        }
        handler.preflight(
            request={"body": body}, refs=self.refs, request_hash="d" * 64,
        )
        result = handler.execute_once(
            request={"body": body}, refs=self.refs, request_hash="d" * 64,
        )
        self.assertEqual(len(coordinator.calls), 1)
        self.assertEqual(coordinator.calls[0]["refs"], self.refs)
        self.assertEqual(coordinator.calls[0]["operation_request_hash"], "d" * 64)
        self.assertEqual(result["state"], "running")
        self.assertTrue(result["runtime_receipt_verified"])
        self.assertTrue(result["runtime_acceptance_verified"])
        self.assertTrue(result["reconcile_required"])
        self.assertFalse(result["provider_start_repeated"])
        self.assertRegex(
            result["next_reconcile_idempotency_key"],
            r"^runtime-dispatch-reconcile:[0-9a-f]{48}$",
        )
        coordinator.dispatch_governed = lambda **values: {
            "state": "degraded", "role": "research_lead",
            "runtime_request_id": values["runtime_request_id"],
            "runtime_receipt_id": "runtime_receipt:degraded",
            "authorization_receipt_hash": "a" * 64,
            "verification_receipt_hash": "b" * 64,
            "domain_receipt": None, "receipt_hash": "c" * 64,
        }
        degraded = handler.execute_once(
            request={"body": body}, refs=self.refs, request_hash="d" * 64,
        )
        self.assertTrue(degraded["reconcile_required"])
        self.assertFalse(degraded["runtime_acceptance_verified"])
        self.assertRegex(
            degraded["next_reconcile_idempotency_key"],
            r"^runtime-dispatch-reconcile:[0-9a-f]{48}$",
        )
        with self.assertRaises(ResearchError):
            handler.preflight(
                request={"body": {**body, "provider": "caller"}},
                refs=self.refs, request_hash="e" * 64,
            )

    def test_runtime_dispatch_preflight_fails_closed_when_runtime_not_ready(self) -> None:
        class Coordinator:
            def health(self):
                return {"status": "degraded"}

            def dispatch_governed(self, **values):  # pragma: no cover
                raise AssertionError("dispatch must not execute")

        handler = build_research_write_handlers(
            runtime_dispatch_coordinator=Coordinator(),
        )["runtime/dispatch"]
        with self.assertRaisesRegex(ResearchError, "not ready"):
            handler.preflight(
                request={"body": {
                    "idempotency_key": "runtime-dispatch:down",
                    "requested_at": NOW,
                    "runtime_request_id": "runtime_request:down",
                    "input_event_id": "event:down",
                    "input_ref": "artifact:input",
                }}, refs=self.refs, request_hash="f" * 64,
            )


if __name__ == "__main__":
    unittest.main()
