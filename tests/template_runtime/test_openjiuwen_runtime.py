from __future__ import annotations

from dataclasses import replace
import sqlite3
import unittest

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

    def resume(self, runtime_request_id, checkpoint_ref):
        return {"state": "running", "checkpoint_ref": checkpoint_ref}

    def cancel(self, runtime_request_id):
        return {"state": "cancelled"}

    def reconcile(self, runtime_request_id):
        return {
            "state": "completed",
            "output_ref": "artifact:artifact_output_1",
        }


class FailingProvider(FakeProvider):
    def interrupt(self, runtime_request_id, reason):
        raise RuntimeError("upstream interrupt failed")

    def resume(self, runtime_request_id, checkpoint_ref):
        raise RuntimeError("upstream resume failed")

    def cancel(self, runtime_request_id):
        raise RuntimeError("upstream cancel failed")

    def reconcile(self, runtime_request_id):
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
        self.assertEqual(resumed.state, RuntimeState.FAILED)
        self.assertEqual(resumed.error_code, TemplateErrorCode.RUNTIME_DEGRADED)
        self.assertEqual(resumed.approval_ids, ("approval_1",))

        reconciled = service.reconcile("runtime_request_resume")
        self.assertEqual(reconciled.state, RuntimeState.DEGRADED)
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

            def resume(self, runtime_request_id, checkpoint_ref):
                return {"state": "unknown", "cost_usd": float("nan")}

            def cancel(self, runtime_request_id):
                return {"cost_usd": -1}

            def reconcile(self, runtime_request_id):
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
        self.assertEqual(resumed.state, RuntimeState.FAILED)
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
            RuntimeState.DEGRADED,
        )


if __name__ == "__main__":
    unittest.main()
