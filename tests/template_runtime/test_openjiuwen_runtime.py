from __future__ import annotations

from dataclasses import replace
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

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


def gateway_capabilities(**overrides):
    observed = {
        "schema_version": "openjiuwen-gateway-capabilities/v1",
        "status": "ready",
        "runtime_contract_version": "openjiuwen-runtime/v1",
        "openjiuwen_version": OPENJIUWEN_PINNED_VERSION,
        "capabilities": {
            "start_intent_token": True,
            "start_reconcile": True,
            "interrupt_intent_token": True,
            "interrupt_reconcile": True,
            "resume_intent_token": True,
            "resume_reconcile": True,
            "cancel_intent_token": True,
            "cancel_reconcile": True,
        },
        "read_only_probe": True,
    }
    observed.update(overrides)
    return observed


class FakeProvider:
    def __init__(self) -> None:
        self.raw = False
        self.resume_calls = 0
        self.reconcile_calls = 0
        self.cancel_calls = 0
        self.cancel_intent_tokens = []
        self.start_calls = 0
        self.start_intent_tokens = []

    def capabilities(self):
        return gateway_capabilities()

    def start(self, request):
        self.start_calls += 1
        self.start_intent_tokens.append(request["start_intent_token"])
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
            "start_intent_token": request["start_intent_token"],
        }

    def interrupt(self, runtime_request_id, reason, interrupt_intent_token):
        return {
            "state": "interrupted", "checkpoint_ref": "checkpoint_1",
            "interrupt_intent_token": interrupt_intent_token,
        }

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
        self, runtime_request_id, resume_intent_token=None, cancel_intent_token=None,
        start_intent_token=None,
        interrupt_intent_token=None,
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
        if start_intent_token:
            result["start_intent_token"] = start_intent_token
        if interrupt_intent_token:
            result.update({
                "state": "interrupted",
                "checkpoint_ref": "checkpoint_1",
                "interrupt_intent_token": interrupt_intent_token,
            })
        return result


class FailingProvider(FakeProvider):
    def interrupt(self, runtime_request_id, reason, interrupt_intent_token):
        raise RuntimeError("upstream interrupt failed")

    def resume(self, runtime_request_id, checkpoint_ref, resume_intent_token):
        raise RuntimeError("upstream resume failed")

    def cancel(self, runtime_request_id, cancel_intent_token):
        raise RuntimeError("upstream cancel failed")

    def reconcile(
        self, runtime_request_id, resume_intent_token=None, cancel_intent_token=None,
        start_intent_token=None,
        interrupt_intent_token=None,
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
        expected_output_schema={
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
            "additionalProperties": False,
        },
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
        service._set_state("runtime_request_1", RuntimeState.RUNNING)
        service.interrupt("runtime_request_1", "checkpoint")
        service.wait_for_approval(
            "runtime_request_1",
            action_hash="b" * 64,
            checkpoint_ref="checkpoint_1",
            tool_call_id="tool_1",
        )
        self.authorize_resume(service.conn)
        service.conn.close()

    @staticmethod
    def authorize_resume(
        conn: sqlite3.Connection,
        *,
        runtime_request_id: str = "runtime_request_1",
        approval_id: str = "approval_1",
        action_id: str = "pa_1",
        action_hash: str = "b" * 64,
    ) -> dict:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS approvals(
                approval_id TEXT PRIMARY KEY,decision TEXT,subject_type TEXT,
                subject_id TEXT,subject_hash TEXT,task_id TEXT,run_id TEXT,
                requested_by_agent_id TEXT,expires_at TEXT
            );
            CREATE TABLE IF NOT EXISTS prepared_actions(
                action_id TEXT PRIMARY KEY,approval_id TEXT,workspace_id TEXT,
                task_id TEXT,run_id TEXT,requested_by_agent_id TEXT,action_type TEXT,
                target_resource TEXT,action_hash TEXT,status TEXT,
                consumed_at TEXT,provider_side_effect_id TEXT,expires_at TEXT
            );
        """)
        conn.execute(
            "INSERT OR REPLACE INTO approvals VALUES(?,?,?,?,?,?,?,?,?)",
            (
                approval_id, "approved", "template_runtime", runtime_request_id,
                action_hash, "task_1", "run_1", "agent_1", None,
            ),
        )
        conn.execute(
            "INSERT OR REPLACE INTO prepared_actions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                action_id, approval_id, "ws_1", "task_1", "run_1", "agent_1",
                "template_runtime.resume", runtime_request_id, action_hash,
                "approved", None, None, None,
            ),
        )
        conn.commit()
        return dict(
            conn.execute(
                "SELECT * FROM prepared_actions WHERE action_id=?", (action_id,)
            ).fetchone()
        )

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

    def test_remote_probe_failure_is_degraded_without_stale_ready(self) -> None:
        class ProbeFailure(FakeProvider):
            def capabilities(self):
                raise RuntimeError("secret remote payload")

        provider = ProbeFailure()
        service = self.service(provider=provider)
        health = service.health()
        self.assertEqual(health["status"], "degraded")
        self.assertFalse(health["provider_ready"])
        self.assertEqual(health["provider_capability_probe"]["state"], "failed")
        self.assertIn("provider_capability_probe_failed", health["reasons"])
        self.assertNotIn("secret remote payload", repr(health))
        receipt = service.start(runtime_request("probe-failure"))
        self.assertEqual(receipt.state, RuntimeState.DEGRADED)
        self.assertEqual(provider.start_calls, 0)

    def test_remote_capability_contract_drift_is_unavailable(self) -> None:
        cases = {
            "provider_capability_contract_mismatch": {
                "schema_version": "openjiuwen-gateway-capabilities/v2"
            },
            "provider_not_ready": {"status": "starting"},
            "provider_runtime_contract_mismatch": {
                "runtime_contract_version": "openjiuwen-runtime/v2"
            },
            "provider_version_mismatch": {"openjiuwen_version": "0.1.15"},
            "provider_probe_not_read_only": {"read_only_probe": False},
            "provider_intent_capability_missing": {
                "capabilities": {
                    **gateway_capabilities()["capabilities"],
                    "resume_reconcile": False,
                }
            },
        }
        for expected_reason, overrides in cases.items():
            class DriftProvider(FakeProvider):
                def capabilities(self):
                    return gateway_capabilities(**overrides)

            with self.subTest(expected_reason=expected_reason):
                health = self.service(provider=DriftProvider()).health()
                self.assertEqual(health["status"], "unavailable")
                self.assertEqual(health["provider_capability_probe"]["state"], "invalid")
                self.assertIn(expected_reason, health["reasons"])

    def test_provider_without_capability_probe_is_unavailable(self) -> None:
        class LegacyProvider:
            pass

        health = self.service(provider=LegacyProvider()).health()
        self.assertEqual(health["status"], "unavailable")
        self.assertIn("provider_capability_probe_unsupported", health["reasons"])

    def test_health_reprobes_and_does_not_cache_a_previous_ready_result(self) -> None:
        class ChangingProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.probes = 0

            def capabilities(self):
                self.probes += 1
                if self.probes == 1:
                    return gateway_capabilities()
                raise RuntimeError("offline")

        provider = ChangingProvider()
        service = self.service(provider=provider)
        self.assertEqual(service.health()["status"], "ready")
        self.assertEqual(service.health()["status"], "degraded")
        self.assertEqual(provider.probes, 2)

    def test_idempotency_key_is_bound_to_complete_request(self) -> None:
        service = self.service(provider=FakeProvider())
        request = runtime_request()
        service.start(request)
        with self.assertRaises(TemplatePlatformError) as raised:
            service.start(replace(request, project_id="project_2"))
        self.assertEqual(raised.exception.code, TemplateErrorCode.IDEMPOTENCY_CONFLICT)

    def test_expected_output_schema_is_bound_to_request_provider_and_receipt(self) -> None:
        provider = FakeProvider()
        service = self.service(provider=provider)
        request = runtime_request("schema")
        receipt = service.start(request)
        self.assertEqual(
            dict(receipt.expected_output_schema),
            dict(request.expected_output_schema),
        )
        self.assertEqual(
            receipt.output_schema_version,
            request.expected_output_schema_version,
        )
        persisted = self.conn.execute(
            """SELECT expected_output_schema_json FROM template_runtime_requests_v1
               WHERE runtime_request_id=?""",
            (request.runtime_request_id,),
        ).fetchone()[0]
        self.assertEqual(
            persisted,
            '{"additionalProperties":false,"properties":{"answer":{"type":"string"}},"required":["answer"],"type":"object"}',
        )
        with self.assertRaises(TemplatePlatformError) as raised:
            service.start(
                replace(
                    request,
                    expected_output_schema={"type": "array", "items": {"type": "string"}},
                )
            )
        self.assertEqual(raised.exception.code, TemplateErrorCode.IDEMPOTENCY_CONFLICT)
        with self.assertRaises(TemplatePlatformError) as version_raised:
            service.start(
                replace(
                    request,
                    expected_output_schema_version="research-plan/v1",
                )
            )
        self.assertEqual(
            version_raised.exception.code,
            TemplateErrorCode.IDEMPOTENCY_CONFLICT,
        )
        self.assertEqual(provider.start_calls, 1)

    def test_invalid_expected_output_schema_is_rejected_before_provider_call(self) -> None:
        provider = FakeProvider()
        service = self.service(provider=provider)
        for schema in ({}, {"title": "missing root"}, {"type": float("nan")}):
            with self.subTest(schema=schema), self.assertRaises(TemplatePlatformError) as raised:
                service.start(replace(runtime_request("bad-schema"), expected_output_schema=schema))
            self.assertEqual(raised.exception.code, TemplateErrorCode.INVALID_STATE)
        self.assertEqual(provider.start_calls, 0)

    def test_start_transport_uncertain_replay_reconciles_without_duplicate_start(self) -> None:
        class LostStartProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.accepted = False

            def start(self, request):
                self.start_calls += 1
                self.start_intent_tokens.append(request["start_intent_token"])
                self.accepted = True
                raise TimeoutError("accepted, response lost")

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
            ):
                self.reconcile_calls += 1
                return {
                    "state": "completed" if self.accepted else "uncertain",
                    "output_ref": "artifact:artifact_output_1" if self.accepted else None,
                    "start_intent_token": start_intent_token,
                }

        provider = LostStartProvider()
        service = self.service(provider=provider)
        request = runtime_request("lost-start")
        first = service.start(request)
        self.assertEqual(first.state, RuntimeState.UNCERTAIN)
        recovered = service.start(request)
        self.assertEqual(recovered.state, RuntimeState.COMPLETED)
        self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 1))
        self.assertEqual(len(set(provider.start_intent_tokens)), 1)

    def test_nonterminal_start_is_accepted_and_reconciles_with_same_token(self) -> None:
        class RunningStartProvider(FakeProvider):
            def start(self, request):
                self.start_calls += 1
                self.start_intent_tokens.append(request["start_intent_token"])
                return {
                    "state": "running",
                    "start_intent_token": request["start_intent_token"],
                }

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
            ):
                self.reconcile_calls += 1
                return {
                    "state": "completed",
                    "output_ref": "artifact:artifact_output_1",
                    "start_intent_token": start_intent_token,
                }

        provider = RunningStartProvider()
        service = self.service(provider=provider)
        request = runtime_request("accepted-start")
        running = service.start(request)
        self.assertEqual(running.state, RuntimeState.RUNNING)
        intent = service._start_intent(request.runtime_request_id)
        self.assertEqual(intent["status"], "accepted")

        completed = service.reconcile(request.runtime_request_id)

        self.assertEqual(completed.state, RuntimeState.COMPLETED)
        self.assertEqual(service._start_intent(request.runtime_request_id)["status"], "finalized")
        self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 1))
        self.assertEqual(
            provider.start_intent_tokens,
            [intent["start_intent_token"]],
        )

    def test_governed_start_uses_post_probe_authority_time(self) -> None:
        class CrossingProbeProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.probed = False

            def capabilities(self):
                self.probed = True
                return gateway_capabilities()

        provider = CrossingProbeProvider()
        prepared_action = {"status": "approved"}

        def validate_authority(*, consumed_at, **_values):
            self.assertEqual(consumed_at, "2026-08-12T00:02:00Z")
            if consumed_at >= "2026-08-12T00:01:00Z":
                raise ValueError("runtime dispatch authority expired before consumption")
            prepared_action["status"] = "consumed"  # pragma: no cover

        service = OpenJiuwenRuntimeService(
            self.conn, provider=provider,
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 11),
            start_authority_validator=validate_authority,
        )
        service.initialize()
        with patch(
            "template_runtime.openjiuwen_runtime._utc_now",
            side_effect=lambda: (
                "2026-08-12T00:02:00Z"
                if provider.probed else "2026-08-12T00:00:00Z"
            ),
        ):
            with self.assertRaisesRegex(ValueError, "expired"):
                service.start(
                    runtime_request("expiry-crossing"),
                    core_dispatch_authority={"authority": "test"},
                )
        self.assertEqual(provider.start_calls, 0)
        self.assertEqual(prepared_action["status"], "approved")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_runtime_requests_v1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_runtime_start_intents_v1"
            ).fetchone()[0],
            0,
        )

    def test_governed_start_uses_post_writer_lock_authority_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime-authority-lock.db"
            provider = FakeProvider()
            service = self.file_service(database, provider)
            service.conn.execute("PRAGMA busy_timeout=2000")
            lock_released = threading.Event()
            blocker = sqlite3.connect(database, check_same_thread=False)
            blocker.execute("BEGIN IMMEDIATE")

            prepared_action = {"status": "approved"}

            def validate_authority(*, consumed_at, **_values):
                self.assertEqual(consumed_at, "2026-08-12T00:02:00Z")
                if consumed_at >= "2026-08-12T00:01:00Z":
                    raise ValueError(
                        "runtime dispatch authority expired before consumption"
                    )
                prepared_action["status"] = "consumed"  # pragma: no cover

            service.start_authority_validator = validate_authority

            def release_lock():
                lock_released.set()
                blocker.commit()

            timer = threading.Timer(0.05, release_lock)
            timer.start()
            try:
                with patch(
                    "template_runtime.openjiuwen_runtime._utc_now",
                    side_effect=lambda: (
                        "2026-08-12T00:02:00Z"
                        if lock_released.is_set()
                        else "2026-08-12T00:00:00Z"
                    ),
                ):
                    with self.assertRaisesRegex(ValueError, "expired"):
                        service.start(
                            runtime_request("expiry-lock-crossing"),
                            core_dispatch_authority={"authority": "test"},
                        )
            finally:
                timer.join()
                blocker.close()
                service.conn.close()
            self.assertEqual(provider.start_calls, 0)
            self.assertEqual(prepared_action["status"], "approved")
            check = sqlite3.connect(database)
            try:
                self.assertEqual(
                    check.execute(
                        "SELECT COUNT(*) FROM template_runtime_requests_v1"
                    ).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    check.execute(
                        "SELECT COUNT(*) FROM template_runtime_start_intents_v1"
                    ).fetchone()[0],
                    0,
                )
            finally:
                check.close()

    def test_degraded_start_remains_reconcilable_without_restarting(self) -> None:
        class DegradedStartProvider(FakeProvider):
            def start(self, request):
                self.start_calls += 1
                self.start_intent_tokens.append(request["start_intent_token"])
                return {
                    "state": "degraded",
                    "start_intent_token": request["start_intent_token"],
                }

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
            ):
                self.reconcile_calls += 1
                return {
                    "state": "running",
                    "start_intent_token": start_intent_token,
                    "start_intent_status": "accepted",
                }

        provider = DegradedStartProvider()
        service = self.service(provider=provider)
        request = runtime_request("degraded-start")

        degraded = service.start(request)
        self.assertEqual(degraded.state, RuntimeState.DEGRADED)
        intent = service._start_intent(request.runtime_request_id)
        self.assertEqual(intent["status"], "accepted")

        running = service.reconcile(request.runtime_request_id)
        self.assertEqual(running.state, RuntimeState.RUNNING)
        self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 1))
        self.assertEqual(
            provider.start_intent_tokens, [intent["start_intent_token"]],
        )

    def test_start_bad_or_missing_intent_echo_is_uncertain_and_never_restarts(self) -> None:
        class WrongEchoProvider(FakeProvider):
            def start(self, request):
                self.start_calls += 1
                return {
                    "state": "completed",
                    "output_ref": "artifact:artifact_output_1",
                    "start_intent_token": "0" * 64,
                }

        provider = WrongEchoProvider()
        service = self.service(provider=provider)
        request = runtime_request("wrong-echo")
        first = service.start(request)
        self.assertEqual(first.state, RuntimeState.UNCERTAIN)
        second = service.start(request)
        self.assertEqual(second.state, RuntimeState.COMPLETED)
        self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 1))

    def test_start_crash_after_provider_acceptance_recovers_after_lease_without_restart(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            provider = FakeProvider()
            service = self.file_service(database, provider)
            original = service._persist_owned_start_result

            def crash_after_acceptance(*args, **kwargs):
                raise SystemExit("simulated crash after provider start")

            service._persist_owned_start_result = crash_after_acceptance
            request = runtime_request("crash-start")
            with self.assertRaises(SystemExit):
                service.start(request)
            self.assertEqual(provider.start_calls, 1)
            service._persist_owned_start_result = original
            service.conn.execute(
                """UPDATE template_runtime_start_intents_v1
                   SET owner_lease_expires_at='1970-01-01T00:00:00Z'"""
            )
            service.conn.commit()
            service.conn.close()

            restarted = self.file_service(database, provider)
            recovered = restarted.start(request)
            self.assertEqual(recovered.state, RuntimeState.COMPLETED)
            self.assertEqual((provider.start_calls, provider.reconcile_calls), (1, 1))
            restarted.conn.close()

    def test_concurrent_start_replay_observes_single_provider_owner(self) -> None:
        class BlockingStartProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.start_entered = threading.Event()
                self.release_start = threading.Event()

            def start(self, request):
                self.start_entered.set()
                self.release_start.wait(10)
                return super().start(request)

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            provider = BlockingStartProvider()
            bootstrap = self.file_service(database, provider)
            bootstrap.conn.close()
            request = runtime_request("concurrent-start")
            results: list = []

            def owner_start():
                first_service = self.file_service(database, provider)
                try:
                    results.append(first_service.start(request))
                finally:
                    first_service.conn.close()

            thread = threading.Thread(target=owner_start)
            thread.start()
            self.assertTrue(provider.start_entered.wait(10))
            follower = self.file_service(database, provider)
            replay = follower.start(request)
            self.assertEqual(replay.state, RuntimeState.STARTING)
            self.assertEqual((provider.start_calls, provider.reconcile_calls), (0, 0))
            provider.release_start.set()
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(results[0].state, RuntimeState.COMPLETED)
            self.assertEqual(provider.start_calls, 1)
            follower.conn.close()

    def test_tampered_start_intent_fails_closed_before_reconcile(self) -> None:
        class LostStartProvider(FakeProvider):
            def start(self, request):
                self.start_calls += 1
                raise TimeoutError("unknown acceptance")

        provider = LostStartProvider()
        service = self.service(provider=provider)
        request = runtime_request("tamper-intent")
        self.assertEqual(service.start(request).state, RuntimeState.UNCERTAIN)
        self.conn.execute(
            "UPDATE template_runtime_start_intents_v1 SET request_hash=?",
            ("0" * 64,),
        )
        self.conn.commit()
        with self.assertRaises(TemplatePlatformError) as raised:
            service.start(request)
        self.assertEqual(raised.exception.code, TemplateErrorCode.IDEMPOTENCY_CONFLICT)
        self.assertEqual(provider.reconcile_calls, 0)

    def test_legacy_schema_upgrade_preserves_request_and_receipt_hashes(self) -> None:
        request = replace(
            runtime_request("legacy"), expected_output_schema={"type": "object"}
        )
        request_hash = OpenJiuwenRuntimeService._legacy_request_hash(request)
        created_at = "2026-08-09T00:00:00Z"
        receipt_payload = {
            "runtime_receipt_id": "tplrtrcp_legacy",
            "runtime_request_id": request.runtime_request_id,
            "request_hash": request_hash,
            "revision": 1,
            "previous_receipt_hash": None,
            "state": "completed",
            "provider": request.provider,
            "model": request.model,
            "upstream_version": OPENJIUWEN_PINNED_VERSION,
            "output_schema_version": "template-runtime-output/v1",
            "output_ref": "artifact:artifact_output_1",
            "checkpoint_ref": None,
            "event_ids": [],
            "tool_call_ids": [],
            "approval_ids": [],
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cost_usd": 0.0,
            "latency_ms": 0,
            "error_code": None,
            "created_at": created_at,
        }
        receipt_hash = canonical_json_sha256(receipt_payload)
        self.conn.executescript(
            """
            CREATE TABLE template_runtime_requests_v1 (
                runtime_request_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
                project_id TEXT NOT NULL, template_id TEXT NOT NULL, profile_id TEXT,
                run_id TEXT NOT NULL, agent_id TEXT NOT NULL, team_id TEXT,
                provider TEXT NOT NULL, model TEXT NOT NULL, policy_hash TEXT NOT NULL,
                idempotency_key TEXT NOT NULL, input_ref TEXT NOT NULL,
                initial_checkpoint_ref TEXT, checkpoint_ref TEXT, request_hash TEXT NOT NULL,
                pending_action_hash TEXT, action_hash_consumed_at TEXT, state TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                UNIQUE(workspace_id,idempotency_key)
            );
            CREATE TABLE template_runtime_receipts_v1 (
                runtime_receipt_id TEXT PRIMARY KEY, runtime_request_id TEXT NOT NULL,
                request_hash TEXT NOT NULL, revision INTEGER NOT NULL,
                previous_receipt_hash TEXT, state TEXT NOT NULL, provider TEXT NOT NULL,
                model TEXT NOT NULL, upstream_version TEXT NOT NULL,
                output_schema_version TEXT NOT NULL, output_ref TEXT, checkpoint_ref TEXT,
                event_ids_json TEXT NOT NULL DEFAULT '[]',
                tool_call_ids_json TEXT NOT NULL DEFAULT '[]',
                approval_ids_json TEXT NOT NULL DEFAULT '[]', input_tokens INTEGER NOT NULL,
                output_tokens INTEGER NOT NULL, reasoning_tokens INTEGER NOT NULL,
                cost_usd REAL NOT NULL, latency_ms INTEGER NOT NULL, error_code TEXT,
                receipt_hash TEXT NOT NULL, created_at TEXT NOT NULL,
                UNIQUE(runtime_request_id,revision)
            );
            """
        )
        self.conn.execute(
            """INSERT INTO template_runtime_requests_v1 VALUES(
                ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                request.runtime_request_id, request.workspace_id, request.project_id,
                request.template_id, request.profile_id, request.run_id, request.agent_id,
                request.team_id, request.provider, request.model, request.policy_hash,
                request.idempotency_key, request.input_ref, request.checkpoint_ref,
                request.checkpoint_ref, request_hash, None, None, "completed",
                created_at, created_at,
            ),
        )
        self.conn.execute(
            """INSERT INTO template_runtime_receipts_v1 VALUES(
                ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "tplrtrcp_legacy", request.runtime_request_id, request_hash, 1, None,
                "completed", request.provider, request.model, OPENJIUWEN_PINNED_VERSION,
                "template-runtime-output/v1", "artifact:artifact_output_1", None,
                "[]", "[]", "[]", 0, 0, 0, 0.0, 0, None, receipt_hash, created_at,
            ),
        )
        self.conn.commit()
        service = OpenJiuwenRuntimeService(
            self.conn,
            provider=FakeProvider(),
            version_probe=lambda: OPENJIUWEN_PINNED_VERSION,
            python_version_probe=lambda: (3, 11),
        )
        service.initialize()
        hashes = self.conn.execute(
            """SELECT r.request_hash,c.receipt_hash
               FROM template_runtime_requests_v1 r
               JOIN template_runtime_receipts_v1 c USING(runtime_request_id)"""
        ).fetchone()
        self.assertEqual(tuple(hashes), (request_hash, receipt_hash))
        receipt = service.latest_receipt(request.runtime_request_id)
        self.assertEqual(receipt.receipt_hash, receipt_hash)
        self.assertEqual(dict(receipt.expected_output_schema), {"type": "object"})
        self.assertEqual(service.start(request).receipt_hash, receipt_hash)
        with self.assertRaises(TemplatePlatformError):
            service.start(
                replace(request, expected_output_schema={"type": "string"})
            )
        with self.assertRaises(TemplatePlatformError):
            service.start(
                replace(request, expected_output_schema_version="research-plan/v1")
            )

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
        service._set_state("runtime_request_1", RuntimeState.RUNNING)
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
        prepared = self.authorize_resume(self.conn)
        resumed = service.resume(
            "runtime_request_1",
            "checkpoint_1",
            action_hash,
            approval_id="approval_1",
            core_prepared_action=prepared,
        )
        self.assertEqual(resumed.state, RuntimeState.RUNNING)
        self.assertEqual(resumed.approval_ids, ("approval_1",))
        intent = self.conn.execute(
            "SELECT * FROM template_runtime_resume_intents_v1"
        ).fetchone()
        self.assertEqual(intent["prepared_action_id"], "pa_1")
        self.assertEqual(
            intent["intent_contract_version"], "runtime-resume-intent/v2"
        )
        self.assertEqual(
            tuple(self.conn.execute(
                """SELECT state,approval_ids_json,checkpoint_ref
                   FROM template_runtime_receipts_v1
                   WHERE runtime_request_id=? ORDER BY revision""",
                ("runtime_request_1",),
            ).fetchall()[-2]),
            (RuntimeState.RESUMING.value, '["approval_1"]', "checkpoint_1"),
        )
        replayed = service.resume(
            "runtime_request_1",
            "checkpoint_1",
            action_hash,
            approval_id="approval_1",
            core_prepared_action=prepared,
        )
        self.assertEqual(replayed.runtime_receipt_id, resumed.runtime_receipt_id)
        self.assertEqual(replayed.receipt_hash, resumed.receipt_hash)
        self.assertEqual(service.provider.resume_calls, 1)
        self.assertEqual(service.provider.reconcile_calls, 0)

    def test_provider_direct_cancelled_resume_is_terminal_without_cancel_intent(self) -> None:
        class CancelledResumeProvider(FakeProvider):
            def resume(
                inner_self, runtime_request_id, checkpoint_ref, resume_intent_token,
            ):
                inner_self.resume_calls += 1
                return {
                    "state": "cancelled",
                    "checkpoint_ref": checkpoint_ref,
                    "resume_intent_token": resume_intent_token,
                }

        provider = CancelledResumeProvider()
        service = self.service(provider=provider)
        service.start(runtime_request("direct-cancelled"))
        request_id = "runtime_request_direct-cancelled"
        service._set_state(request_id, RuntimeState.RUNNING)
        service.interrupt(request_id, "provider checkpoint")
        service.wait_for_approval(
            request_id,
            action_hash="b" * 64,
            checkpoint_ref="checkpoint_1",
            tool_call_id="tool_direct_cancelled",
        )
        prepared = self.authorize_resume(
            self.conn, runtime_request_id=request_id,
        )

        receipt = service.resume(
            request_id,
            "checkpoint_1",
            "b" * 64,
            approval_id="approval_1",
            core_prepared_action=prepared,
        )

        self.assertEqual(receipt.state, RuntimeState.CANCELLED)
        self.assertEqual(provider.resume_calls, 1)
        self.assertEqual(service._resume_intent(request_id)["status"], "finalized")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM template_runtime_cancel_intents_v1"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(service.reconcile(request_id).receipt_hash, receipt.receipt_hash)
        self.assertEqual(provider.reconcile_calls, 0)

    def test_interrupt_response_loss_reconciles_without_duplicate_dispatch(self) -> None:
        class LostInterruptProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.interrupt_calls = 0
                self.interrupt_tokens = []
                self.interrupt_accepted = False

            def interrupt(self, runtime_request_id, reason, interrupt_intent_token):
                self.interrupt_calls += 1
                self.interrupt_tokens.append(interrupt_intent_token)
                self.interrupt_accepted = True
                raise TimeoutError("interrupt accepted but response was lost")

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
            ):
                self.reconcile_calls += 1
                self.asserted_interrupt_token = interrupt_intent_token
                return {
                    "state": "interrupted",
                    "checkpoint_ref": "checkpoint_after_lost_response",
                    "interrupt_intent_token": interrupt_intent_token,
                }

        provider = LostInterruptProvider()
        service = self.service(provider=provider)
        service.start(runtime_request("lost-interrupt"))
        service._set_state("runtime_request_lost-interrupt", RuntimeState.RUNNING)
        first = service.interrupt(
            "runtime_request_lost-interrupt", "durable operator checkpoint"
        )
        self.assertEqual(first.state, RuntimeState.UNCERTAIN)
        second = service.interrupt(
            "runtime_request_lost-interrupt", "durable operator checkpoint"
        )
        self.assertEqual(second.state, RuntimeState.INTERRUPTED)
        self.assertEqual(second.checkpoint_ref, "checkpoint_after_lost_response")
        self.assertEqual(provider.interrupt_calls, 1)
        self.assertEqual(provider.reconcile_calls, 1)
        self.assertEqual(provider.interrupt_tokens, [provider.asserted_interrupt_token])

    def test_terminal_runtime_interrupt_fails_before_provider(self) -> None:
        class CountingProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.interrupt_calls = 0

            def interrupt(self, runtime_request_id, reason, interrupt_intent_token):
                self.interrupt_calls += 1
                return super().interrupt(
                    runtime_request_id, reason, interrupt_intent_token
                )

        for index, state in enumerate(
            (RuntimeState.COMPLETED, RuntimeState.FAILED, RuntimeState.CANCELLED)
        ):
            provider = CountingProvider()
            service = self.service(provider=provider)
            request_id = f"runtime_request_terminal-{index}"
            service.start(runtime_request(f"terminal-{index}"))
            service._set_state(request_id, state)
            with self.subTest(state=state), self.assertRaises(TemplatePlatformError):
                service.interrupt(request_id, "must not dispatch")
            self.assertEqual(provider.interrupt_calls, 0)

    def test_tampered_interrupt_intent_fails_before_reconcile(self) -> None:
        provider = FailingProvider()
        service = self.service(provider=provider)
        service.start(runtime_request("tampered-interrupt"))
        service._set_state("runtime_request_tampered-interrupt", RuntimeState.RUNNING)
        first = service.interrupt(
            "runtime_request_tampered-interrupt", "bounded reason"
        )
        self.assertEqual(first.state, RuntimeState.UNCERTAIN)
        self.conn.execute(
            """UPDATE template_runtime_interrupt_intents_v1
               SET reason_hash=? WHERE runtime_request_id=?""",
            ("0" * 64, "runtime_request_tampered-interrupt"),
        )
        self.conn.commit()
        with self.assertRaises(TemplatePlatformError) as raised:
            service.reconcile("runtime_request_tampered-interrupt")
        self.assertEqual(raised.exception.code, TemplateErrorCode.RECEIPT_INVALID)

    def test_interrupt_not_found_stays_uncertain_without_redispatch(self) -> None:
        class NotFoundInterruptProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.interrupt_calls = 0

            def interrupt(self, runtime_request_id, reason, interrupt_intent_token):
                self.interrupt_calls += 1
                raise TimeoutError("interrupt outcome is ambiguous")

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
            ):
                self.reconcile_calls += 1
                return {
                    "state": "uncertain",
                    "interrupt_intent_status": "not_found",
                    "interrupt_intent_token": interrupt_intent_token,
                }

        provider = NotFoundInterruptProvider()
        service = self.service(provider=provider)
        request_id = "runtime_request_interrupt-not-found"
        service.start(runtime_request("interrupt-not-found"))
        service._set_state(request_id, RuntimeState.RUNNING)
        self.assertEqual(
            service.interrupt(request_id, "same durable reason").state,
            RuntimeState.UNCERTAIN,
        )
        self.assertEqual(
            service.interrupt(request_id, "same durable reason").state,
            RuntimeState.UNCERTAIN,
        )
        self.assertEqual(service.reconcile(request_id).state, RuntimeState.UNCERTAIN)
        self.assertEqual(provider.interrupt_calls, 1)
        self.assertEqual(provider.reconcile_calls, 2)

    def test_pending_interrupt_cannot_overwrite_concurrent_terminal_state(self) -> None:
        provider = FailingProvider()
        service = self.service(provider=provider)
        request_id = "runtime_request_interrupt-terminal-race"
        service.start(runtime_request("interrupt-terminal-race"))
        service._set_state(request_id, RuntimeState.RUNNING)
        self.assertEqual(
            service.interrupt(request_id, "bounded reason").state,
            RuntimeState.UNCERTAIN,
        )
        service._record_receipt(request_id, state=RuntimeState.CANCELLED)
        with self.assertRaises(TemplatePlatformError) as raised:
            service.interrupt(request_id, "bounded reason")
        self.assertEqual(raised.exception.code, TemplateErrorCode.INVALID_STATE)
        self.assertEqual(service.latest_receipt(request_id).state, RuntimeState.CANCELLED)
        self.assertEqual(service.reconcile(request_id).state, RuntimeState.CANCELLED)

    def test_interrupt_failure_cannot_overwrite_concurrent_terminal_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "interrupt-terminal-race.sqlite3"

            class TerminalRaceProvider(FakeProvider):
                def interrupt(
                    inner_self, runtime_request_id, reason, interrupt_intent_token
                ):
                    concurrent = self.file_service(database, FakeProvider())
                    try:
                        concurrent._record_receipt(
                            runtime_request_id, state=RuntimeState.CANCELLED
                        )
                    finally:
                        concurrent.conn.close()
                    raise TimeoutError("response lost after concurrent cancellation")

            provider = TerminalRaceProvider()
            service = self.file_service(database, provider)
            try:
                request_id = "runtime_request_interrupt-failure-terminal"
                service.start(runtime_request("interrupt-failure-terminal"))
                service._set_state(request_id, RuntimeState.RUNNING)
                receipt = service.interrupt(request_id, "bounded reason")
                self.assertEqual(receipt.state, RuntimeState.CANCELLED)
                self.assertEqual(service.latest_receipt(request_id).state, RuntimeState.CANCELLED)
                states = [
                    row[0] for row in service.conn.execute(
                        """SELECT state FROM template_runtime_receipts_v1
                           WHERE runtime_request_id=? ORDER BY revision""",
                        (request_id,),
                    )
                ]
                self.assertEqual(states[-1], RuntimeState.CANCELLED.value)
                self.assertNotEqual(states[-1], RuntimeState.UNCERTAIN.value)
            finally:
                service.conn.close()
    def test_resume_fails_closed_without_complete_core_authority_store(self) -> None:
        provider = FakeProvider()
        service = self.service(provider=provider)
        service.start(runtime_request("no-core"))
        service._set_state("runtime_request_no-core", RuntimeState.RUNNING)
        service.interrupt("runtime_request_no-core", "checkpoint")
        service.wait_for_approval(
            "runtime_request_no-core", action_hash="b" * 64,
            checkpoint_ref="checkpoint_1", tool_call_id="tool_1",
        )
        with self.assertRaises(TemplatePlatformError) as raised:
            service.resume(
                "runtime_request_no-core", "checkpoint_1", "b" * 64,
                approval_id="approval_1",
            )
        self.assertEqual(raised.exception.code, TemplateErrorCode.APPROVAL_INVALID)
        self.assertEqual(provider.resume_calls, 0)
        self.assertIsNone(service._resume_intent("runtime_request_no-core"))
        self.conn.execute("CREATE TABLE approvals(approval_id TEXT PRIMARY KEY)")
        self.conn.commit()
        with self.assertRaises(TemplatePlatformError) as incomplete:
            service.resume(
                "runtime_request_no-core", "checkpoint_1", "b" * 64,
                approval_id="approval_1",
            )
        self.assertEqual(incomplete.exception.code, TemplateErrorCode.APPROVAL_INVALID)
        self.assertEqual(provider.resume_calls, 0)

    def test_resume_rechecks_revoked_approval_inside_consumption_transaction(self) -> None:
        provider = FakeProvider()
        service = self.service(provider=provider)
        service.start(runtime_request())
        service._set_state("runtime_request_1", RuntimeState.RUNNING)
        service.interrupt("runtime_request_1", "checkpoint")
        service.wait_for_approval(
            "runtime_request_1", action_hash="b" * 64,
            checkpoint_ref="checkpoint_1", tool_call_id="tool_1",
        )
        prepared = self.authorize_resume(self.conn)
        self.conn.execute(
            "UPDATE approvals SET decision='rejected' WHERE approval_id='approval_1'"
        )
        self.conn.commit()
        with self.assertRaises(TemplatePlatformError) as raised:
            service.resume(
                "runtime_request_1", "checkpoint_1", "b" * 64,
                approval_id="approval_1", core_prepared_action=prepared,
            )
        self.assertEqual(raised.exception.code, TemplateErrorCode.APPROVAL_INVALID)
        self.assertEqual(provider.resume_calls, 0)

    def test_resume_rejects_expired_authority_before_provider_dispatch(self) -> None:
        provider = FakeProvider()
        service = self.service(provider=provider)
        service.start(runtime_request("expired-authority"))
        request_id = "runtime_request_expired-authority"
        service._set_state(request_id, RuntimeState.RUNNING)
        service.interrupt(request_id, "checkpoint")
        service.wait_for_approval(
            request_id, action_hash="b" * 64,
            checkpoint_ref="checkpoint_1", tool_call_id="tool_1",
        )
        prepared = self.authorize_resume(
            self.conn, runtime_request_id=request_id,
        )
        self.conn.execute(
            "UPDATE approvals SET expires_at='2020-01-01T00:00:00Z'"
        )
        self.conn.commit()
        with self.assertRaises(TemplatePlatformError) as raised:
            service.resume(
                request_id, "checkpoint_1", "b" * 64,
                approval_id="approval_1", core_prepared_action=prepared,
            )
        self.assertEqual(raised.exception.code, TemplateErrorCode.APPROVAL_INVALID)
        self.assertEqual(provider.resume_calls, 0)
        self.assertIsNone(service._resume_intent(request_id))

    def test_resume_revalidates_core_graph_before_provider_dispatch(self) -> None:
        provider = FakeProvider()
        service = self.service(provider=provider)
        service.resume_authority_validator = lambda **_: (_ for _ in ()).throw(
            ValueError("Core graph changed")
        )
        service.start(runtime_request("graph-drift"))
        request_id = "runtime_request_graph-drift"
        service._set_state(request_id, RuntimeState.RUNNING)
        service.interrupt(request_id, "checkpoint")
        service.wait_for_approval(
            request_id, action_hash="b" * 64,
            checkpoint_ref="checkpoint_1", tool_call_id="tool_1",
        )
        prepared = self.authorize_resume(
            self.conn, runtime_request_id=request_id,
        )
        with self.assertRaises(TemplatePlatformError) as raised:
            service.resume(
                request_id, "checkpoint_1", "b" * 64,
                approval_id="approval_1", core_prepared_action=prepared,
            )
        self.assertEqual(raised.exception.code, TemplateErrorCode.APPROVAL_INVALID)
        self.assertEqual(provider.resume_calls, 0)
        self.assertIsNone(service._resume_intent(request_id))
        self.assertIsNone(service._resume_intent("runtime_request_1"))
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM prepared_actions WHERE action_id='pa_1'"
            ).fetchone()[0],
            "approved",
        )

    def test_resume_not_found_reconciliation_stays_uncertain_without_redispatch(self) -> None:
        class NotFoundProvider(FakeProvider):
            def resume(self, runtime_request_id, checkpoint_ref, resume_intent_token):
                self.resume_calls += 1
                raise TimeoutError("resume acceptance unknown")

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
            ):
                self.reconcile_calls += 1
                return {
                    "state": "uncertain",
                    "resume_intent_status": "not_found",
                    "resume_intent_token": resume_intent_token,
                }

        provider = NotFoundProvider()
        service = self.service(provider=provider)
        service.start(runtime_request())
        service._set_state("runtime_request_1", RuntimeState.RUNNING)
        service.interrupt("runtime_request_1", "checkpoint")
        service.wait_for_approval(
            "runtime_request_1", action_hash="b" * 64,
            checkpoint_ref="checkpoint_1", tool_call_id="tool_1",
        )
        prepared = self.authorize_resume(self.conn)
        first = service.resume(
            "runtime_request_1", "checkpoint_1", "b" * 64,
            approval_id="approval_1", core_prepared_action=prepared,
        )
        self.assertEqual(first.state, RuntimeState.UNCERTAIN)
        second = service.resume(
            "runtime_request_1", "checkpoint_1", "b" * 64,
            approval_id="approval_1", core_prepared_action=prepared,
        )
        self.assertEqual(second.state, RuntimeState.UNCERTAIN)
        self.assertEqual((provider.resume_calls, provider.reconcile_calls), (1, 1))
        self.assertEqual(
            service._resume_intent("runtime_request_1")["status"], "uncertain"
        )

    def test_legacy_resume_intent_migration_binds_unique_prepared_action(self) -> None:
        service = self.service(provider=FakeProvider())
        service.start(runtime_request())
        service._set_state("runtime_request_1", RuntimeState.RUNNING)
        service.interrupt("runtime_request_1", "checkpoint")
        service.wait_for_approval(
            "runtime_request_1", action_hash="b" * 64,
            checkpoint_ref="checkpoint_1", tool_call_id="tool_1",
        )
        self.authorize_resume(self.conn)
        request_hash = service._request_row("runtime_request_1")["request_hash"]
        legacy_token = canonical_json_sha256(
            {
                "operation": "resume",
                "runtime_request_id": "runtime_request_1",
                "request_hash": request_hash,
                "checkpoint_ref": "checkpoint_1",
                "action_hash": "b" * 64,
                "approval_id": "approval_1",
            }
        )
        self.conn.execute("DROP TABLE template_runtime_resume_intents_v1")
        self.conn.executescript("""
            CREATE TABLE template_runtime_resume_intents_v1 (
                resume_intent_token TEXT PRIMARY KEY,
                runtime_request_id TEXT NOT NULL UNIQUE,
                request_hash TEXT NOT NULL,checkpoint_ref TEXT NOT NULL,
                action_hash TEXT NOT NULL,approval_id TEXT NOT NULL,
                status TEXT NOT NULL,owner_token TEXT,owner_lease_expires_at TEXT,
                desired_operation TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL
            );
        """)
        self.conn.execute(
            """INSERT INTO template_runtime_resume_intents_v1 VALUES(
               ?,?,?,?,?,?,'uncertain',NULL,NULL,NULL,?,?)""",
            (
                legacy_token, "runtime_request_1", request_hash, "checkpoint_1",
                "b" * 64, "approval_1", "2026-08-09T00:00:00Z",
                "2026-08-09T00:00:00Z",
            ),
        )
        self.conn.commit()
        service.initialize()
        intent = service._resume_intent("runtime_request_1")
        self.assertEqual(intent["prepared_action_id"], "pa_1")
        self.assertEqual(intent["resume_intent_token"], legacy_token)
        self.assertEqual(
            intent["intent_contract_version"], "runtime-resume-intent/v1"
        )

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
            service._set_state("runtime_request_1", RuntimeState.RUNNING)
            service.interrupt("runtime_request_1", "operator checkpoint")
            action_hash = "b" * 64
            service.wait_for_approval(
                "runtime_request_1", action_hash=action_hash,
                checkpoint_ref="checkpoint_1", tool_call_id="tool_call_1",
            )
            prepared = self.authorize_resume(conn, action_hash=action_hash)
            original = service._persist_owned_resume_result

            def crash_after_provider(*args, **kwargs):
                raise RuntimeError("simulated process loss before receipt persistence")

            service._persist_owned_resume_result = crash_after_provider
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
            service._persist_owned_resume_result = original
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
                "accepted",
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
            service._set_state("runtime_request_1", RuntimeState.RUNNING)
            service.interrupt("runtime_request_1", "checkpoint")
            action_hash = "b" * 64
            service.wait_for_approval(
                "runtime_request_1", action_hash=action_hash,
                checkpoint_ref="checkpoint_1", tool_call_id="tool_1",
            )
            self.authorize_resume(writer, action_hash=action_hash)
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
            self.assertEqual(reconciled.state, RuntimeState.RESUMING)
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
                "accepted",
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
            self.assertEqual(cancelled.state, RuntimeState.RESUMING)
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
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
            ):
                if self.block_reconcile:
                    self.reconcile_entered.set()
                    self.release_reconcile.wait(10)
                return super().reconcile(
                    runtime_request_id, resume_intent_token, cancel_intent_token, start_intent_token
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
                "accepted",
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
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
            ):
                self.reconcile_entered.set()
                self.release_reconcile.wait(10)
                return super().reconcile(
                    runtime_request_id, resume_intent_token, cancel_intent_token, start_intent_token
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
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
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
                ("accepted", None, None),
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
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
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
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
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
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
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
        service._set_state("runtime_request_1", RuntimeState.RUNNING)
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
        service._set_state("runtime_request_1", RuntimeState.RUNNING)
        interrupted = service.interrupt("runtime_request_1", "operator checkpoint")
        self.assertEqual(interrupted.state, RuntimeState.UNCERTAIN)
        self.assertEqual(interrupted.error_code, TemplateErrorCode.RUNTIME_DEGRADED)

        self.conn.execute("DELETE FROM template_runtime_receipts_v1")
        self.conn.execute("DELETE FROM template_runtime_requests_v1")
        self.conn.commit()
        service.provider = FakeProvider()
        service.start(runtime_request("resume"))
        service._set_state("runtime_request_resume", RuntimeState.RUNNING)
        service.interrupt("runtime_request_resume", "operator checkpoint")
        service.wait_for_approval(
            "runtime_request_resume",
            action_hash="b" * 64,
            checkpoint_ref="checkpoint_1",
            tool_call_id="tool_call_1",
        )
        self.authorize_resume(
            self.conn, runtime_request_id="runtime_request_resume"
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
        service._set_state("runtime_request_1", RuntimeState.RUNNING)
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
        self.assertEqual(receipt.state, RuntimeState.UNCERTAIN)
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
        self.assertEqual(receipt.state, RuntimeState.UNCERTAIN)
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
        self.assertEqual(receipt.state, RuntimeState.UNCERTAIN)
        self.assertEqual(receipt.error_code, TemplateErrorCode.RUNTIME_DEGRADED)
        self.assertEqual(receipt.cost_usd, 0)
        self.assertEqual(receipt.event_ids, ())
        persisted = str(self.conn.execute("SELECT * FROM template_runtime_receipts_v1").fetchall())
        self.assertNotIn("must-not-persist", persisted)

        class InvalidStateProvider(FakeProvider):
            def start(self, request):
                return {"state": "magically_done", "output_ref": "artifact:artifact_output_1"}

        receipt = self.service(provider=InvalidStateProvider()).start(runtime_request("state"))
        self.assertEqual(receipt.state, RuntimeState.UNCERTAIN)
        self.assertEqual(receipt.error_code, TemplateErrorCode.RUNTIME_DEGRADED)

    def test_malformed_control_results_persist_fail_closed_receipts(self) -> None:
        class InvalidControlProvider(FakeProvider):
            def interrupt(self, runtime_request_id, reason, interrupt_intent_token):
                return {"checkpoint_ref": "bad checkpoint", "cost_usd": -1}

            def resume(self, runtime_request_id, checkpoint_ref, resume_intent_token):
                return {"state": "unknown", "cost_usd": float("nan")}

            def cancel(self, runtime_request_id, cancel_intent_token):
                return {"cost_usd": -1}

            def reconcile(
                self, runtime_request_id, resume_intent_token=None,
                cancel_intent_token=None, start_intent_token=None,
                interrupt_intent_token=None,
            ):
                return {"state": "completed", "output_ref": "not-typed"}

        service = self.service(provider=InvalidControlProvider())
        service.start(runtime_request())
        service._set_state("runtime_request_1", RuntimeState.RUNNING)
        interrupted = service.interrupt("runtime_request_1", "fault injection")
        self.assertEqual(interrupted.state, RuntimeState.UNCERTAIN)
        self.assertEqual(interrupted.error_code, TemplateErrorCode.RUNTIME_DEGRADED)
        self.conn.execute("DELETE FROM template_runtime_interrupt_intents_v1")
        self.conn.commit()

        service._set_state("runtime_request_1", RuntimeState.INTERRUPTED)
        service.wait_for_approval(
            "runtime_request_1",
            action_hash="b" * 64,
            checkpoint_ref="checkpoint_1",
            tool_call_id="tool_call_1",
        )
        self.authorize_resume(self.conn)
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
