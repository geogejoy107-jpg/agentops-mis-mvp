from __future__ import annotations

from dataclasses import replace
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from template_runtime.contracts import canonical_json_sha256
from template_runtime.openjiuwen_runtime import (
    OPENJIUWEN_PINNED_VERSION,
    OpenJiuwenRuntimeService,
)
from template_runtime.platform import TemplatePlatformError
from template_runtime.protocols import (
    OpenJiuwenRuntimePort,
    RuntimeRequest,
    RuntimeState,
    TemplateErrorCode,
)


class FakeProvider:
    def __init__(self) -> None:
        self.raw = False
        self.resume_calls = 0
        self.reconcile_calls = 0
        self.cancel_calls = 0
        self.cancel_intent_tokens = []

    def start(self, request):
        if self.raw:
            return {"state": "completed", "raw_response": "forbidden"}
        return {
            "state": "completed",
            "output_ref": "artifact:artifact_output_1",
            "event_ids": ["event_1"],
            "input_tokens": 10,
            "output_tokens": 5,
            "reasoning_tokens": 2,
            "cost_usd": 0.01,
            "latency_ms": 25,
        }

    def interrupt(self, runtime_request_id, reason):
        return {"state": "interrupted", "checkpoint_ref": "checkpoint_1"}

    def resume(self, runtime_request_id, checkpoint_ref, resume_intent_token):
        self.resume_calls += 1
        return {
            "state": "running",
            "checkpoint_ref": checkpoint_ref,
            "resume_intent_token": resume_intent_token,
        }

    def cancel(self, runtime_request_id, cancel_intent_token):
        self.cancel_calls += 1
        self.cancel_intent_tokens.append(cancel_intent_token)
        return {
            "state": "cancelled",
            "cancel_intent_token": cancel_intent_token,
        }

    def reconcile(
        self, runtime_request_id, resume_intent_token=None, cancel_intent_token=None
    ):
        self.reconcile_calls += 1
        result = {
            "state": "completed",
            "output_ref": "artifact:artifact_output_1",
        }
        if resume_intent_token:
            result["state"] = "running"
            result["resume_intent_token"] = resume_intent_token
        if cancel_intent_token:
            result["cancel_intent_token"] = cancel_intent_token
        return result


class FailingProvider(FakeProvider):
    def interrupt(self, runtime_request_id, reason):
        raise RuntimeError("upstream interrupt failed")

    def resume(self, runtime_request_id, checkpoint_ref, resume_intent_token):
        raise RuntimeError("upstream resume failed")

    def cancel(self, runtime_request_id, cancel_intent_token):
        raise RuntimeError("upstream cancel failed")

    def reconcile(
        self, runtime_request_id, resume_intent_token=None, cancel_intent_token=None
    ):
        raise RuntimeError("upstream reconcile failed")


def runtime_request(suffix: str = "1") -> RuntimeRequest:
    return RuntimeRequest(
        runtime_request_id=f"runtime_request_{suffix}",
        workspace_id="ws_1",
        project_id="project_1",
        template_id="research_lab",
        profile_id="bdci_2026_research",
        run_id="run_1",
        agent_id="agent_1",
        team_id="team_1",
        provider="openjiuwen",
        model="test-model",
        policy_hash="a" * 64,
        idempotency_key=f"runtime_key_{suffix}",
        checkpoint_ref=None,
        input_ref="artifact:artifact_input_1",
    )


class OpenJiuwenRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")

    def tearDown(self) -> None:
        self.conn.close()

    def service(self, provider=None, version=OPENJIUWEN_PINNED_VERSION):
        service = OpenJiuwenRuntimeService(
            self.conn,
            provider=provider,
            version_probe=lambda: version,
            python_version_probe=lambda: (3, 11),
        )
        service.initialize()
        return service

    @staticmethod
    def file_service(database: Path, provider: FakeProvider) -> OpenJiuwenRuntimeService:
        conn = sqlite3.connect(database, timeout=10)
        conn.row_factory = sqlite3.Row
        service = OpenJiuwenRuntimeService(
            conn,
            provider=provider,
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 11),
        )
        service.initialize()
        return service

    def prepare_file_resume(self, database: Path, provider: FakeProvider) -> None:
        service = self.file_service(database, provider)
        service.start(runtime_request())
        service.interrupt("runtime_request_1", "checkpoint")
        service.wait_for_approval(
            "runtime_request_1",
            action_hash="b" * 64,
            checkpoint_ref="checkpoint_1",
            tool_call_id="tool_1",
        )
        service.conn.close()

    def test_missing_provider_is_unavailable_and_never_false_success(self) -> None:
        service = self.service(provider=None)
        self.assertIsInstance(service, OpenJiuwenRuntimePort)
        health = service.health()
        self.assertEqual(health["status"], "unavailable")
        self.assertIn("provider_not_configured", health["reasons"])
        receipt = service.start(runtime_request())
        self.assertEqual(receipt.state, RuntimeState.DEGRADED)
        self.assertEqual(receipt.error_code, TemplateErrorCode.RUNTIME_UNAVAILABLE)
        self.assertIsNone(receipt.output_ref)
        self.assertFalse(health["false_success"])
        self.assertFalse(health["raw_prompt_response_storage"])

    def test_exact_version_provider_completes_with_reference_only_receipt(self) -> None:
        provider = FakeProvider()
        service = self.service(provider=provider)
        self.assertEqual(service.health()["status"], "ready")
        receipt = service.start(runtime_request())
        self.assertEqual(receipt.state, RuntimeState.COMPLETED)
        self.assertEqual(receipt.output_ref, "artifact:artifact_output_1")
        self.assertEqual(receipt.upstream_version, OPENJIUWEN_PINNED_VERSION)
        self.assertEqual(service.start(runtime_request()).receipt_hash, receipt.receipt_hash)

    def test_idempotency_key_is_bound_to_complete_request(self) -> None:
        service = self.service(provider=FakeProvider())
        request = runtime_request()
        service.start(request)
        with self.assertRaises(TemplatePlatformError) as raised:
            service.start(replace(request, project_id="project_2"))
        self.assertEqual(raised.exception.code, TemplateErrorCode.IDEMPOTENCY_CONFLICT)

    def test_request_requires_sha256_policy_typed_artifact_and_bounded_ids(self) -> None:
        service = self.service(provider=FakeProvider())
        for invalid in (
            replace(runtime_request("policy"), policy_hash="z" * 64),
            replace(runtime_request("input"), input_ref="raw-file"),
            replace(runtime_request("identifier"), project_id="project bad"),
        ):
            with self.subTest(request=invalid.runtime_request_id), self.assertRaises(
                TemplatePlatformError
            ) as raised:
                service.start(invalid)
            self.assertEqual(raised.exception.code, TemplateErrorCode.INVALID_STATE)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_runtime_requests_v1"
            ).fetchone()[0],
            0,
        )

    def test_request_tampering_invalidates_receipt_chain(self) -> None:
        service = self.service(provider=FakeProvider())
        service.start(runtime_request())
        self.conn.execute(
            "UPDATE template_runtime_requests_v1 SET project_id='project_forged'"
        )
        self.conn.commit()
        with self.assertRaises(TemplatePlatformError) as raised:
            service.latest_receipt("runtime_request_1")
        self.assertEqual(raised.exception.code, TemplateErrorCode.RECEIPT_INVALID)

    def test_version_mismatch_is_unavailable(self) -> None:
        service = self.service(provider=FakeProvider(), version="0.1.15")
        self.assertEqual(service.health()["status"], "unavailable")
        self.assertIn("upstream_version_mismatch", service.health()["reasons"])
        receipt = service.start(runtime_request())
        self.assertEqual(receipt.error_code, TemplateErrorCode.RUNTIME_UNAVAILABLE)

    def test_python_314_is_truthfully_unavailable(self) -> None:
        service = OpenJiuwenRuntimeService(
            self.conn,
            provider=FakeProvider(),
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 14),
        )
        service.initialize()
        self.assertEqual(service.health()["status"], "unavailable")
        self.assertIn("python_version_incompatible", service.health()["reasons"])

    def test_interrupt_approval_resume_consumes_action_once(self) -> None:
        service = self.service(provider=FakeProvider())
        service.start(runtime_request())
        interrupted = service.interrupt("runtime_request_1", "operator checkpoint")
        self.assertEqual(interrupted.state, RuntimeState.INTERRUPTED)
        action_hash = "b" * 64
        waiting = service.wait_for_approval(
            "runtime_request_1",
            action_hash=action_hash,
            checkpoint_ref="checkpoint_1",
            tool_call_id="tool_call_1",
        )
        self.assertEqual(waiting.state, RuntimeState.WAITING_APPROVAL)
        resumed = service.resume(
            "runtime_request_1",
            "checkpoint_1",
            action_hash,
            approval_id="approval_1",
        )
        self.assertEqual(resumed.state, RuntimeState.RUNNING)
        self.assertEqual(resumed.approval_ids, ("approval_1",))
        replayed = service.resume(
            "runtime_request_1",
            "checkpoint_1",
            action_hash,
            approval_id="approval_1",
        )
        self.assertEqual(replayed.runtime_receipt_id, resumed.runtime_receipt_id)
        self.assertEqual(replayed.receipt_hash, resumed.receipt_hash)
        self.assertEqual(service.provider.resume_calls, 1)
        self.assertEqual(service.provider.reconcile_calls, 0)

    def test_resume_intent_survives_post_provider_receipt_crash_and_reconciles_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            conn = sqlite3.connect(database)
            conn.row_factory = sqlite3.Row
            provider = FakeProvider()
            service = OpenJiuwenRuntimeService(
                conn, provider=provider, version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
                python_version_probe=lambda: (3, 11),
            )
            service.initialize()
            service.start(runtime_request())
            service.interrupt("runtime_request_1", "operator checkpoint")
            action_hash = "b" * 64
            service.wait_for_approval(
                "runtime_request_1", action_hash=action_hash,
                checkpoint_ref="checkpoint_1", tool_call_id="tool_call_1",
            )
            conn.executescript("""
                CREATE TABLE approvals(approval_id TEXT PRIMARY KEY);
                CREATE TABLE prepared_actions(
                    action_id TEXT PRIMARY KEY,approval_id TEXT,workspace_id TEXT,
                    run_id TEXT,requested_by_agent_id TEXT,action_type TEXT,
                    target_resource TEXT,action_hash TEXT,status TEXT,
                    consumed_at TEXT,provider_side_effect_id TEXT
                );
            """)
            conn.execute("INSERT INTO approvals VALUES('approval_1')")
            conn.execute(
                "INSERT INTO prepared_actions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("pa_1", "approval_1", "ws_1", "run_1", "agent_1",
                 "template_runtime.resume", "runtime_request_1", action_hash,
                 "approved", None, None),
            )
            conn.commit()
            prepared = dict(conn.execute("SELECT * FROM prepared_actions").fetchone())
            original = service._record_receipt

            def crash_after_provider(*args, **kwargs):
                raise RuntimeError("simulated process loss before receipt persistence")

            service._record_receipt = crash_after_provider
            with self.assertRaises(RuntimeError):
                service.resume(
                    "runtime_request_1", "checkpoint_1", action_hash,
                    approval_id="approval_1", core_prepared_action=prepared,
                )
            self.assertEqual(provider.resume_calls, 1)
            self.assertEqual(
                conn.execute("SELECT status FROM prepared_actions").fetchone()[0],
                "consumed",
            )
            self.assertEqual(
                conn.execute("SELECT state FROM template_runtime_requests_v1").fetchone()[0],
                RuntimeState.RESUMING.value,
            )
            service._record_receipt = original
            conn.close()

            # The crashed owner remains authoritative until its bounded lease
            # expires; process restart alone must not steal a live claim.
            expiry = sqlite3.connect(database)
            expiry.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET owner_lease_expires_at='1970-01-01T00:00:00Z'"""
            )
            expiry.commit()
            expiry.close()

            restarted_conn = sqlite3.connect(database)
            restarted_conn.row_factory = sqlite3.Row
            restarted = OpenJiuwenRuntimeService(
                restarted_conn, provider=provider,
                version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
                python_version_probe=lambda: (3, 11),
            )
            restarted.initialize()
            receipt = restarted.resume(
                "runtime_request_1", "checkpoint_1", action_hash,
                approval_id="approval_1",
                core_prepared_action=dict(
                    restarted_conn.execute("SELECT * FROM prepared_actions").fetchone()
                ),
            )
            self.assertEqual(provider.resume_calls, 1)
            self.assertEqual(provider.reconcile_calls, 1)
            self.assertEqual(receipt.state, RuntimeState.RUNNING)
            self.assertEqual(
                restarted_conn.execute(
                    "SELECT status FROM template_runtime_resume_intents_v1"
                ).fetchone()[0],
                "finalized",
            )
            restarted_conn.close()

    def test_resume_provider_observes_committed_core_consumption_and_intent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            writer = sqlite3.connect(database)
            writer.row_factory = sqlite3.Row

            class ObservingProvider(FakeProvider):
                observed = None

                def resume(self, runtime_request_id, checkpoint_ref, resume_intent_token):
                    reader = sqlite3.connect(database)
                    self.observed = (
                        reader.execute("SELECT status FROM prepared_actions").fetchone()[0],
                        reader.execute(
                            "SELECT status FROM template_runtime_resume_intents_v1"
                        ).fetchone()[0],
                        reader.execute(
                            "SELECT state FROM template_runtime_requests_v1"
                        ).fetchone()[0],
                    )
                    reader.close()
                    return super().resume(
                        runtime_request_id, checkpoint_ref, resume_intent_token
                    )

            provider = ObservingProvider()
            service = OpenJiuwenRuntimeService(
                writer, provider=provider, version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
                python_version_probe=lambda: (3, 11),
            )
            service.initialize()
            service.start(runtime_request())
            service.interrupt("runtime_request_1", "checkpoint")
            action_hash = "b" * 64
            service.wait_for_approval(
                "runtime_request_1", action_hash=action_hash,
                checkpoint_ref="checkpoint_1", tool_call_id="tool_1",
            )
            writer.executescript("""
                CREATE TABLE approvals(approval_id TEXT PRIMARY KEY);
                CREATE TABLE prepared_actions(
                    action_id TEXT PRIMARY KEY,approval_id TEXT,workspace_id TEXT,
                    run_id TEXT,requested_by_agent_id TEXT,action_type TEXT,
                    target_resource TEXT,action_hash TEXT,status TEXT
                );
            """)
            writer.execute("INSERT INTO approvals VALUES('approval_1')")
            writer.execute(
                "INSERT INTO prepared_actions VALUES(?,?,?,?,?,?,?,?,?)",
                ("pa_1", "approval_1", "ws_1", "run_1", "agent_1",
                 "template_runtime.resume", "runtime_request_1", action_hash,
                 "approved"),
            )
            writer.commit()
            service.resume(
                "runtime_request_1", "checkpoint_1", action_hash,
                approval_id="approval_1",
                core_prepared_action=dict(
                    writer.execute("SELECT * FROM prepared_actions").fetchone()
                ),
            )
            self.assertEqual(
                provider.observed,
                ("consumed", "dispatched", RuntimeState.RESUMING.value),
            )
            writer.close()

    def test_late_resume_cannot_overwrite_concurrent_retry_reconciliation(self) -> None:
        class BlockingProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.resume_entered = threading.Event()
                self.release_resume = threading.Event()

            def resume(self, runtime_request_id, checkpoint_ref, resume_intent_token):
                self.resume_entered.set()
                self.release_resume.wait(10)
                return super().resume(
                    runtime_request_id, checkpoint_ref, resume_intent_token
                )

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            provider = BlockingProvider()
            self.prepare_file_resume(database, provider)
            results: list = []
            errors: list[BaseException] = []

            def original_resume():
                service = self.file_service(database, provider)
                try:
                    results.append(service.resume(
                        "runtime_request_1", "checkpoint_1", "b" * 64,
                        approval_id="approval_1",
                    ))
                except BaseException as exc:
                    errors.append(exc)
                finally:
                    service.conn.close()

            thread = threading.Thread(target=original_resume)
            thread.start()
            self.assertTrue(provider.resume_entered.wait(10))
            retry = self.file_service(database, provider)
            reconciled = retry.resume(
                "runtime_request_1", "checkpoint_1", "b" * 64,
                approval_id="approval_1",
            )
            self.assertEqual(reconciled.state, RuntimeState.WAITING_APPROVAL)
            self.assertEqual(provider.reconcile_calls, 0)
            provider.release_resume.set()
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            latest = retry.latest_receipt("runtime_request_1")
            self.assertEqual(latest.state, RuntimeState.RUNNING)
            self.assertEqual(results[0].receipt_hash, latest.receipt_hash)
            self.assertEqual((provider.resume_calls, provider.reconcile_calls), (1, 0))
            self.assertEqual(
                retry.conn.execute(
                    "SELECT status FROM template_runtime_resume_intents_v1"
                ).fetchone()[0],
                "finalized",
            )
            retry.conn.close()

    def test_late_resume_cannot_overwrite_concurrent_cancel(self) -> None:
        class BlockingProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.resume_entered = threading.Event()
                self.release_resume = threading.Event()

            def resume(self, runtime_request_id, checkpoint_ref, resume_intent_token):
                self.resume_entered.set()
                self.release_resume.wait(10)
                return super().resume(
                    runtime_request_id, checkpoint_ref, resume_intent_token
                )

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            provider = BlockingProvider()
            self.prepare_file_resume(database, provider)
            results: list = []

            def original_resume():
                service = self.file_service(database, provider)
                try:
                    results.append(service.resume(
                        "runtime_request_1", "checkpoint_1", "b" * 64,
                        approval_id="approval_1",
                    ))
                finally:
                    service.conn.close()

            thread = threading.Thread(target=original_resume)
            thread.start()
            self.assertTrue(provider.resume_entered.wait(10))
            canceller = self.file_service(database, provider)
            cancel_hash = canonical_json_sha256(
                {"runtime_request_id": "runtime_request_1", "operation": "cancel"}
            )
            cancelled = canceller.cancel("runtime_request_1", cancel_hash)
            self.assertEqual(cancelled.state, RuntimeState.WAITING_APPROVAL)
            self.assertEqual((provider.cancel_calls, provider.reconcile_calls), (0, 0))
            self.assertEqual(
                canceller.conn.execute(
                    "SELECT desired_operation FROM template_runtime_resume_intents_v1"
                ).fetchone()[0],
                "cancel",
            )
            provider.release_resume.set()
            thread.join(10)
            self.assertFalse(thread.is_alive())
            latest = canceller.latest_receipt("runtime_request_1")
            self.assertEqual(latest.state, RuntimeState.CANCELLED)
            self.assertEqual(results[0].state, RuntimeState.CANCELLED)
            self.assertEqual(results[0].receipt_hash, latest.receipt_hash)
            self.assertEqual(provider.resume_calls, 1)
            self.assertEqual(provider.cancel_calls, 1)
            self.assertEqual(provider.reconcile_calls, 0)
            self.assertEqual(
                canceller.conn.execute(
                    "SELECT status FROM template_runtime_resume_intents_v1"
                ).fetchone()[0],
                "cancelled",
            )
            canceller.conn.close()

    def test_concurrent_reconcilers_have_one_provider_owner(self) -> None:
        class BlockingProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.block_reconcile = False
                self.reconcile_entered = threading.Event()
                self.release_reconcile = threading.Event()

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None,
            ):
                if self.block_reconcile:
                    self.reconcile_entered.set()
                    self.release_reconcile.wait(10)
                return super().reconcile(
                    runtime_request_id, resume_intent_token, cancel_intent_token
                )

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            provider = BlockingProvider()
            self.prepare_file_resume(database, provider)
            initial = self.file_service(database, provider)
            initial.resume(
                "runtime_request_1", "checkpoint_1", "b" * 64,
                approval_id="approval_1",
            )
            initial.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET status='dispatched',owner_token=NULL"""
            )
            initial.conn.execute(
                """UPDATE template_runtime_requests_v1
                   SET state='resuming' WHERE runtime_request_id='runtime_request_1'"""
            )
            initial.conn.commit()
            initial.conn.close()
            provider.block_reconcile = True
            results: list = []

            def first_reconcile():
                service = self.file_service(database, provider)
                try:
                    results.append(service.reconcile("runtime_request_1"))
                finally:
                    service.conn.close()

            thread = threading.Thread(target=first_reconcile)
            thread.start()
            self.assertTrue(provider.reconcile_entered.wait(10))
            follower = self.file_service(database, provider)
            follower_receipt = follower.reconcile("runtime_request_1")
            self.assertEqual(provider.reconcile_calls, 0)
            provider.release_reconcile.set()
            thread.join(10)
            self.assertFalse(thread.is_alive())
            latest = follower.latest_receipt("runtime_request_1")
            self.assertEqual((results[0].state, latest.state), (RuntimeState.RUNNING,) * 2)
            self.assertEqual(follower_receipt.state, RuntimeState.RUNNING)
            self.assertEqual(provider.reconcile_calls, 1)
            self.assertEqual(
                follower.conn.execute(
                    "SELECT status FROM template_runtime_resume_intents_v1"
                ).fetchone()[0],
                "finalized",
            )
            follower.conn.close()

    def test_cancel_queues_behind_active_reconcile_then_converges_once(self) -> None:
        class BlockingProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.reconcile_entered = threading.Event()
                self.release_reconcile = threading.Event()

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None,
            ):
                self.reconcile_entered.set()
                self.release_reconcile.wait(10)
                return super().reconcile(
                    runtime_request_id, resume_intent_token, cancel_intent_token
                )

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            provider = BlockingProvider()
            self.prepare_file_resume(database, provider)
            initial = self.file_service(database, provider)
            initial.resume(
                "runtime_request_1", "checkpoint_1", "b" * 64,
                approval_id="approval_1",
            )
            initial.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET status='uncertain',owner_token=NULL,
                       owner_lease_expires_at=NULL"""
            )
            initial.conn.commit()
            initial.conn.close()
            results: list = []

            def reconcile_owner():
                service = self.file_service(database, provider)
                try:
                    results.append(service.reconcile("runtime_request_1"))
                finally:
                    service.conn.close()

            thread = threading.Thread(target=reconcile_owner)
            thread.start()
            self.assertTrue(provider.reconcile_entered.wait(10))
            canceller = self.file_service(database, provider)
            cancel_hash = canonical_json_sha256(
                {"runtime_request_id": "runtime_request_1", "operation": "cancel"}
            )
            queued = canceller.cancel("runtime_request_1", cancel_hash)
            self.assertEqual(queued.state, RuntimeState.RUNNING)
            self.assertEqual(provider.cancel_calls, 0)
            provider.release_reconcile.set()
            thread.join(10)
            self.assertFalse(thread.is_alive())
            latest = canceller.latest_receipt("runtime_request_1")
            self.assertEqual((results[0].state, latest.state), (RuntimeState.CANCELLED,) * 2)
            self.assertEqual(
                (provider.resume_calls, provider.reconcile_calls, provider.cancel_calls),
                (1, 1, 1),
            )
            self.assertEqual(
                tuple(canceller.conn.execute(
                    """SELECT status,desired_operation,owner_token
                       FROM template_runtime_resume_intents_v1"""
                ).fetchone()),
                ("cancelled", "cancel", None),
            )
            canceller.conn.close()

    def test_queued_cancel_accepts_reconciled_cancel_without_duplicate_dispatch(self) -> None:
        class BlockingCancelledProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.reconcile_entered = threading.Event()
                self.release_reconcile = threading.Event()

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None,
            ):
                self.reconcile_entered.set()
                self.release_reconcile.wait(10)
                self.reconcile_calls += 1
                return {
                    "state": "cancelled",
                    "resume_intent_token": resume_intent_token,
                    "cancel_intent_token": cancel_intent_token,
                }

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            provider = BlockingCancelledProvider()
            self.prepare_file_resume(database, provider)
            initial = self.file_service(database, provider)
            initial.resume(
                "runtime_request_1", "checkpoint_1", "b" * 64,
                approval_id="approval_1",
            )
            initial.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET status='uncertain',owner_token=NULL,
                       owner_lease_expires_at=NULL"""
            )
            initial.conn.commit()
            initial.conn.close()
            results: list = []

            def reconcile_owner():
                service = self.file_service(database, provider)
                try:
                    results.append(service.reconcile("runtime_request_1"))
                finally:
                    service.conn.close()

            thread = threading.Thread(target=reconcile_owner)
            thread.start()
            self.assertTrue(provider.reconcile_entered.wait(10))
            canceller = self.file_service(database, provider)
            cancel_hash = canonical_json_sha256(
                {"runtime_request_id": "runtime_request_1", "operation": "cancel"}
            )
            queued = canceller.cancel("runtime_request_1", cancel_hash)
            self.assertEqual(queued.state, RuntimeState.RUNNING)
            provider.release_reconcile.set()
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(results[0].state, RuntimeState.CANCELLED)
            self.assertEqual(provider.cancel_calls, 0)
            self.assertEqual(provider.reconcile_calls, 1)
            self.assertEqual(
                tuple(canceller.conn.execute(
                    """SELECT status,desired_operation,owner_token
                       FROM template_runtime_resume_intents_v1"""
                ).fetchone()),
                ("cancelled", "cancel", None),
            )
            canceller.conn.close()

    def test_expired_reconcile_claim_is_recovered_after_process_restart(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            provider = FakeProvider()
            self.prepare_file_resume(database, provider)
            service = self.file_service(database, provider)
            service.resume(
                "runtime_request_1", "checkpoint_1", "b" * 64,
                approval_id="approval_1",
            )
            service.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET status='reconciling',owner_token='dead-process',
                       owner_lease_expires_at='1970-01-01T00:00:00Z'"""
            )
            service.conn.execute(
                """UPDATE template_runtime_requests_v1 SET state='reconciling'
                   WHERE runtime_request_id='runtime_request_1'"""
            )
            service.conn.commit()
            service.conn.close()

            restarted = self.file_service(database, provider)
            recovered = restarted.reconcile("runtime_request_1")
            self.assertEqual(recovered.state, RuntimeState.RUNNING)
            self.assertEqual(provider.reconcile_calls, 1)
            self.assertEqual(
                tuple(restarted.conn.execute(
                    """SELECT status,owner_token,owner_lease_expires_at
                       FROM template_runtime_resume_intents_v1"""
                ).fetchone()),
                ("finalized", None, None),
            )
            restarted.conn.close()

    def test_expired_dispatched_owner_recovers_queued_cancel_without_resume_replay(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            provider = FakeProvider()
            self.prepare_file_resume(database, provider)
            crashed = self.file_service(database, provider)
            crashed.resume(
                "runtime_request_1", "checkpoint_1", "b" * 64,
                approval_id="approval_1",
            )
            crashed.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET status='dispatched',owner_token='dead-resume',
                       owner_lease_expires_at='1970-01-01T00:00:00Z',
                       desired_operation='cancel'"""
            )
            crashed.conn.commit()
            crashed.conn.close()

            restarted = self.file_service(database, provider)
            receipt = restarted.reconcile("runtime_request_1")
            self.assertEqual(receipt.state, RuntimeState.CANCELLED)
            self.assertEqual(
                (provider.resume_calls, provider.reconcile_calls, provider.cancel_calls),
                (1, 1, 1),
            )
            self.assertEqual(
                tuple(restarted.conn.execute(
                    """SELECT status,desired_operation,owner_token,
                              owner_lease_expires_at
                       FROM template_runtime_resume_intents_v1"""
                ).fetchone()),
                ("cancelled", "cancel", None, None),
            )
            restarted.conn.close()

    def test_expired_cancel_claim_reconciles_without_relaunching_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            provider = FakeProvider()
            self.prepare_file_resume(database, provider)
            service = self.file_service(database, provider)
            service.resume(
                "runtime_request_1", "checkpoint_1", "b" * 64,
                approval_id="approval_1",
            )
            service.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET status='canceling',owner_token='dead-process',
                       owner_lease_expires_at='1970-01-01T00:00:00Z'"""
            )
            service.conn.commit()
            service.conn.close()

            restarted = self.file_service(database, provider)
            recovered = restarted.reconcile("runtime_request_1")
            self.assertEqual(recovered.state, RuntimeState.CANCELLED)
            self.assertEqual(provider.cancel_calls, 1)
            self.assertEqual(provider.reconcile_calls, 1)
            cancel_hash = canonical_json_sha256(
                {"runtime_request_id": "runtime_request_1", "operation": "cancel"}
            )
            replay = restarted.cancel("runtime_request_1", cancel_hash)
            self.assertEqual(replay.receipt_hash, recovered.receipt_hash)
            self.assertEqual(provider.cancel_calls, 1)
            self.assertEqual(
                restarted.conn.execute(
                    "SELECT status FROM template_runtime_resume_intents_v1"
                ).fetchone()[0],
                "cancelled",
            )
            restarted.conn.close()

    def test_crash_after_provider_cancel_reconciles_without_duplicate_cancel(self) -> None:
        class StatefulProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.state = "running"

            def cancel(self, runtime_request_id, cancel_intent_token):
                result = super().cancel(runtime_request_id, cancel_intent_token)
                self.state = "cancelled"
                return result

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None,
            ):
                self.reconcile_calls += 1
                result = {"state": self.state}
                if resume_intent_token:
                    result["resume_intent_token"] = resume_intent_token
                if cancel_intent_token:
                    result["cancel_intent_token"] = cancel_intent_token
                return result

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            provider = StatefulProvider()
            self.prepare_file_resume(database, provider)
            service = self.file_service(database, provider)
            service.resume(
                "runtime_request_1", "checkpoint_1", "b" * 64,
                approval_id="approval_1",
            )
            original = service._persist_owned_cancel_result

            def crash_before_cancel_receipt(*args, **kwargs):
                raise SystemExit("simulated process loss after provider cancel")

            service._persist_owned_cancel_result = crash_before_cancel_receipt
            cancel_hash = canonical_json_sha256(
                {"runtime_request_id": "runtime_request_1", "operation": "cancel"}
            )
            with self.assertRaises(SystemExit):
                service.cancel("runtime_request_1", cancel_hash)
            self.assertEqual(provider.cancel_calls, 1)
            service._persist_owned_cancel_result = original
            service.conn.execute(
                """UPDATE template_runtime_resume_intents_v1
                   SET owner_lease_expires_at='1970-01-01T00:00:00Z'"""
            )
            service.conn.commit()
            service.conn.close()

            restarted = self.file_service(database, provider)
            recovered = restarted.reconcile("runtime_request_1")
            self.assertEqual(recovered.state, RuntimeState.CANCELLED)
            self.assertEqual((provider.cancel_calls, provider.reconcile_calls), (1, 1))
            self.assertEqual(
                restarted.conn.execute(
                    "SELECT status FROM template_runtime_resume_intents_v1"
                ).fetchone()[0],
                "cancelled",
            )
            restarted.conn.close()

    def test_uncertain_cancel_reconciles_same_token_without_duplicate_side_effect(self) -> None:
        class LostResponseProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.cancelled = False

            def cancel(self, runtime_request_id, cancel_intent_token):
                self.cancel_calls += 1
                self.cancel_intent_tokens.append(cancel_intent_token)
                self.cancelled = True
                raise TimeoutError("cancel accepted but response was lost")

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None,
            ):
                self.reconcile_calls += 1
                return {
                    "state": "running" if self.reconcile_calls == 1 else "cancelled",
                    "cancel_intent_token": cancel_intent_token,
                }

        provider = LostResponseProvider()
        service = self.service(provider=provider)
        service.start(runtime_request("lost-cancel"))
        cancel_hash = canonical_json_sha256(
            {
                "runtime_request_id": "runtime_request_lost-cancel",
                "operation": "cancel",
            }
        )
        first = service.cancel("runtime_request_lost-cancel", cancel_hash)
        self.assertEqual(first.state, RuntimeState.UNCERTAIN)
        intent = service._cancel_intent("runtime_request_lost-cancel")
        token = intent["cancel_intent_token"]
        self.assertEqual((intent["status"], provider.cancel_calls), ("uncertain", 1))

        pending = service.reconcile("runtime_request_lost-cancel")
        self.assertEqual(pending.state, RuntimeState.UNCERTAIN)
        self.assertEqual(provider.cancel_calls, 1)
        self.assertEqual(provider.cancel_intent_tokens, [token])

        finalized = service.reconcile("runtime_request_lost-cancel")
        self.assertEqual(finalized.state, RuntimeState.CANCELLED)
        self.assertEqual(provider.cancel_calls, 1)
        self.assertEqual(provider.reconcile_calls, 2)
        self.assertEqual(
            service._cancel_intent("runtime_request_lost-cancel")["status"],
            "finalized",
        )

    def test_confirmed_missing_cancel_retries_only_the_same_identity(self) -> None:
        class IdempotentProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.side_effect_tokens = set()

            def cancel(self, runtime_request_id, cancel_intent_token):
                self.cancel_calls += 1
                self.cancel_intent_tokens.append(cancel_intent_token)
                if self.cancel_calls == 1:
                    raise TimeoutError("cancel was not accepted")
                self.side_effect_tokens.add(cancel_intent_token)
                return {
                    "state": "cancelled",
                    "cancel_intent_token": cancel_intent_token,
                }

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None,
            ):
                self.reconcile_calls += 1
                return {
                    "state": "uncertain",
                    "cancel_intent_token": cancel_intent_token,
                    "cancel_intent_status": "not_found",
                }

        provider = IdempotentProvider()
        service = self.service(provider=provider)
        service.start(runtime_request("missing-cancel"))
        action_hash = canonical_json_sha256(
            {
                "runtime_request_id": "runtime_request_missing-cancel",
                "operation": "cancel",
            }
        )
        self.assertEqual(
            service.cancel("runtime_request_missing-cancel", action_hash).state,
            RuntimeState.UNCERTAIN,
        )
        receipt = service.reconcile("runtime_request_missing-cancel")
        self.assertEqual(receipt.state, RuntimeState.CANCELLED)
        self.assertEqual(provider.cancel_calls, 2)
        self.assertEqual(len(set(provider.cancel_intent_tokens)), 1)
        self.assertEqual(provider.side_effect_tokens, set(provider.cancel_intent_tokens))

    def test_approval_wait_and_resume_require_exact_runtime_state(self) -> None:
        service = self.service(provider=FakeProvider())
        service.start(runtime_request())
        with self.assertRaises(TemplatePlatformError) as raised:
            service.wait_for_approval(
                "runtime_request_1",
                action_hash="b" * 64,
                checkpoint_ref="checkpoint_1",
                tool_call_id="tool_call_1",
            )
        self.assertEqual(raised.exception.code, TemplateErrorCode.INVALID_STATE)

    def test_approval_wait_rejects_non_hex_action_hash(self) -> None:
        service = self.service(provider=FakeProvider())
        service.start(runtime_request())
        service.interrupt("runtime_request_1", "operator checkpoint")
        with self.assertRaises(TemplatePlatformError) as raised:
            service.wait_for_approval(
                "runtime_request_1",
                action_hash="z" * 64,
                checkpoint_ref="checkpoint_1",
                tool_call_id="tool_call_1",
            )
        self.assertEqual(raised.exception.code, TemplateErrorCode.ACTION_HASH_MISMATCH)
        service.interrupt("runtime_request_1", "operator checkpoint")
        with self.assertRaises(TemplatePlatformError) as raised:
            service.resume(
                "runtime_request_1",
                "checkpoint_1",
                "b" * 64,
                approval_id="approval_1",
            )
        self.assertEqual(raised.exception.code, TemplateErrorCode.INVALID_STATE)

    def test_upstream_control_failures_are_persisted_fail_closed(self) -> None:
        service = self.service(provider=FakeProvider())
        service.start(runtime_request())
        service.provider = FailingProvider()
        interrupted = service.interrupt("runtime_request_1", "operator checkpoint")
        self.assertEqual(interrupted.state, RuntimeState.FAILED)
        self.assertEqual(interrupted.error_code, TemplateErrorCode.RUNTIME_DEGRADED)

        self.conn.execute("DELETE FROM template_runtime_receipts_v1")
        self.conn.execute("DELETE FROM template_runtime_requests_v1")
        self.conn.commit()
        service.provider = FakeProvider()
        service.start(runtime_request("resume"))
        service.interrupt("runtime_request_resume", "operator checkpoint")
        service.wait_for_approval(
            "runtime_request_resume",
            action_hash="b" * 64,
            checkpoint_ref="checkpoint_1",
            tool_call_id="tool_call_1",
        )
        service.provider = FailingProvider()
        resumed = service.resume(
            "runtime_request_resume",
            "checkpoint_1",
            "b" * 64,
            approval_id="approval_1",
        )
        self.assertEqual(resumed.state, RuntimeState.UNCERTAIN)
        self.assertEqual(resumed.error_code, TemplateErrorCode.RUNTIME_DEGRADED)
        self.assertEqual(resumed.approval_ids, ("approval_1",))

        reconciled = service.reconcile("runtime_request_resume")
        self.assertEqual(reconciled.state, RuntimeState.UNCERTAIN)
        self.assertEqual(reconciled.error_code, TemplateErrorCode.RUNTIME_DEGRADED)

        cancel_hash = canonical_json_sha256(
            {"runtime_request_id": "runtime_request_resume", "operation": "cancel"}
        )
        cancelled = service.cancel("runtime_request_resume", cancel_hash)
        self.assertEqual(cancelled.state, RuntimeState.FAILED)
        self.assertEqual(cancelled.error_code, TemplateErrorCode.RUNTIME_DEGRADED)

    def test_cancel_requires_bounded_action_hash(self) -> None:
        service = self.service(provider=FakeProvider())
        service.start(runtime_request())
        expected = canonical_json_sha256(
            {"runtime_request_id": "runtime_request_1", "operation": "cancel"}
        )
        with self.assertRaises(TemplatePlatformError) as raised:
            service.cancel("runtime_request_1", "0" * 64)
        self.assertEqual(raised.exception.code, TemplateErrorCode.ACTION_HASH_MISMATCH)
        receipt = service.cancel("runtime_request_1", expected)
        self.assertEqual(receipt.state, RuntimeState.CANCELLED)

    def test_raw_provider_fields_fail_closed_without_storage(self) -> None:
        provider = FakeProvider()
        provider.raw = True
        service = self.service(provider=provider)
        receipt = service.start(runtime_request())
        self.assertEqual(receipt.state, RuntimeState.FAILED)
        self.assertEqual(receipt.error_code, TemplateErrorCode.RUNTIME_DEGRADED)
        serialized = " ".join(
            str(value)
            for row in self.conn.execute(
                "SELECT * FROM template_runtime_receipts_v1"
            ).fetchall()
            for value in row
            if value is not None
        )
        self.assertNotIn("forbidden", serialized)

    def test_nested_secret_and_unknown_state_fail_closed(self) -> None:
        class UnsafeProvider(FakeProvider):
            def start(self, request):
                return {
                    "state": "completed",
                    "output_ref": "artifact:artifact_output_1",
                    "metadata": {"access_token": "must-not-persist"},
                }

        receipt = self.service(provider=UnsafeProvider()).start(runtime_request("nested"))
        self.assertEqual(receipt.state, RuntimeState.FAILED)
        self.assertEqual(receipt.error_code, TemplateErrorCode.RUNTIME_DEGRADED)

    def test_persisted_runtime_receipt_tampering_is_rejected(self) -> None:
        service = self.service(provider=FakeProvider())
        service.start(runtime_request())
        self.conn.execute(
            "UPDATE template_runtime_receipts_v1 SET output_ref='artifact:forged'"
        )
        self.conn.commit()
        with self.assertRaises(TemplatePlatformError) as raised:
            service.latest_receipt("runtime_request_1")
        self.assertEqual(raised.exception.code, TemplateErrorCode.RECEIPT_INVALID)

        self.conn.execute(
            "UPDATE template_runtime_receipts_v1 SET output_ref='artifact:artifact_output_1', request_hash=?",
            ("0" * 64,),
        )
        self.conn.commit()
        with self.assertRaises(TemplatePlatformError) as raised:
            service.latest_receipt("runtime_request_1")
        self.assertEqual(raised.exception.code, TemplateErrorCode.RECEIPT_INVALID)

    def test_unbounded_or_negative_provider_usage_fails_closed(self) -> None:
        class InvalidUsageProvider(FakeProvider):
            def start(self, request):
                return {
                    "state": "completed",
                    "output_ref": "artifact:artifact_output_1",
                    "cost_usd": -1,
                    "event_ids": ["event"] * 257,
                }

        receipt = self.service(provider=InvalidUsageProvider()).start(
            runtime_request("invalid_usage")
        )
        self.assertEqual(receipt.state, RuntimeState.FAILED)
        self.assertEqual(receipt.error_code, TemplateErrorCode.RUNTIME_DEGRADED)
        self.assertEqual(receipt.cost_usd, 0)
        self.assertEqual(receipt.event_ids, ())
        persisted = str(self.conn.execute("SELECT * FROM template_runtime_receipts_v1").fetchall())
        self.assertNotIn("must-not-persist", persisted)

        class InvalidStateProvider(FakeProvider):
            def start(self, request):
                return {"state": "magically_done", "output_ref": "artifact:artifact_output_1"}

        receipt = self.service(provider=InvalidStateProvider()).start(runtime_request("state"))
        self.assertEqual(receipt.state, RuntimeState.FAILED)
        self.assertEqual(receipt.error_code, TemplateErrorCode.RUNTIME_DEGRADED)

    def test_malformed_control_results_persist_fail_closed_receipts(self) -> None:
        class InvalidControlProvider(FakeProvider):
            def interrupt(self, runtime_request_id, reason):
                return {"checkpoint_ref": "bad checkpoint", "cost_usd": -1}

            def resume(self, runtime_request_id, checkpoint_ref, resume_intent_token):
                return {"state": "unknown", "cost_usd": float("nan")}

            def cancel(self, runtime_request_id, cancel_intent_token):
                return {"cost_usd": -1}

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None,
            ):
                return {"state": "completed", "output_ref": "not-typed"}

        service = self.service(provider=InvalidControlProvider())
        service.start(runtime_request())
        interrupted = service.interrupt("runtime_request_1", "fault injection")
        self.assertEqual(interrupted.state, RuntimeState.FAILED)
        self.assertEqual(interrupted.error_code, TemplateErrorCode.RUNTIME_DEGRADED)

        service._set_state("runtime_request_1", RuntimeState.INTERRUPTED)
        service.wait_for_approval(
            "runtime_request_1",
            action_hash="b" * 64,
            checkpoint_ref="checkpoint_1",
            tool_call_id="tool_call_1",
        )
        resumed = service.resume(
            "runtime_request_1", "checkpoint_1", "b" * 64, approval_id="approval_1"
        )
        self.assertEqual(resumed.state, RuntimeState.UNCERTAIN)
        self.assertEqual(resumed.error_code, TemplateErrorCode.RUNTIME_DEGRADED)

        cancel_hash = canonical_json_sha256(
            {"runtime_request_id": "runtime_request_1", "operation": "cancel"}
        )
        self.assertEqual(
            service.cancel("runtime_request_1", cancel_hash).state,
            RuntimeState.FAILED,
        )
        self.assertEqual(
            service.reconcile("runtime_request_1").state,
            RuntimeState.UNCERTAIN,
        )


if __name__ == "__main__":
    unittest.main()
