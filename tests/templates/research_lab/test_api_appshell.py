from __future__ import annotations

import json
import unittest
from pathlib import Path

from template_runtime.research_operations_mount import build_research_write_handlers
from templates.research_lab.api import ROUTE_PREFIX, ResearchAPI, route_contracts
from templates.research_lab.contracts import CoreRefs, ResearchError, canonical_hash
from templates.research_lab.literature_crossref import CrossrefBackoffError
from templates.research_lab.repository import ResearchRepository
from templates.research_lab.service import ResearchService
from templates.research_lab.ui import app_shell_extension

from .support import FakeCore, TEST_TRUST


ROOT = Path(__file__).resolve().parents[3]
REFS = CoreRefs("ws_1", "prj_1", "tsk_tpl_v1_research_20260810", "plan_1", "run_1", "agt_c1")


class APIAppShellTests(unittest.TestCase):
    class Operations:
        def execute(self, *, operation, body, refs):
            value = {
                "authority": "mis_core", "audit_id": "aud_test",
                "committed": True, "operation": operation,
            }
            return {**value, "receipt_hash": canonical_hash(value)}
        def query(self, *, resource, refs): return {"resource": resource, "state": "ready"}
    def setUp(self) -> None:
        self.authorized = []
        self.api = ResearchAPI(ResearchService(ResearchRepository(FakeCore(), TEST_TRUST), now=lambda: "2026-08-12T00:00:00Z"), lambda action, refs: self.authorized.append(action), lambda: {"state": "degraded", "external_blockers": ["openjiuwen"]})

    def test_route_contracts_are_concrete_and_dispatch_health_truthfully(self) -> None:
        routes = route_contracts()
        self.assertGreaterEqual(len(routes), 15)
        self.assertTrue(all(item["path"].startswith(ROUTE_PREFIX) and item["method"] in {"GET", "POST"} for item in routes))
        status, body = self.api.dispatch(method="GET", path=f"{ROUTE_PREFIX}/health", body={}, refs=REFS)
        self.assertEqual(status, 503)
        self.assertEqual(body["state"], "degraded")
        self.assertTrue(body["false_success_omitted"])

    def test_runtime_dispatch_maps_verified_lifecycle_without_false_success(self) -> None:
        class DispatchOperations(self.Operations):
            state = "running"

            def execute(inner_self, *, operation, body, refs):
                active = {
                    "starting", "uncertain", "reconciling", "running",
                    "waiting_approval", "interrupted", "degraded",
                }
                value = {
                    "authority": "mis_core", "audit_id": "aud_dispatch",
                    "committed": True, "operation": operation,
                    "state": inner_self.state,
                    "runtime_receipt_verified": True,
                    "runtime_acceptance_verified": inner_self.state in {
                        "running", "waiting_approval", "completed", "failed",
                        "cancelled",
                    },
                    "completion_claimed": inner_self.state == "completed",
                    "reconcile_required": inner_self.state in active,
                    "next_reconcile_idempotency_key": (
                        "runtime-dispatch-reconcile:" + "a" * 48
                        if inner_self.state in active else None
                    ),
                    "domain_receipt": (
                        {"committed": True, "outbox_receipt_hash": "b" * 64}
                        if inner_self.state == "completed" else None
                    ),
                }
                return {**value, "receipt_hash": canonical_hash(value)}

        operations = DispatchOperations()
        authorized: list[str] = []
        api = ResearchAPI(
            self.api.service,
            lambda action, refs: authorized.append(action),
            self.api.health_provider,
            operations,
        )
        status, body = api.dispatch(
            method="POST", path=f"{ROUTE_PREFIX}/runtime/dispatch",
            body={"idempotency_key": "dispatch:one"}, refs=REFS,
        )
        self.assertEqual(status, 202, body)
        self.assertEqual(
            authorized[-1], "research_lab.permission.compute.remote",
        )
        self.assertTrue(body["data"]["reconcile_required"])
        operations.state = "waiting_approval"
        self.assertEqual(api.dispatch(
            method="POST", path=f"{ROUTE_PREFIX}/runtime/dispatch",
            body={"idempotency_key": "dispatch:two"}, refs=REFS,
        )[0], 202)
        operations.state = "completed"
        self.assertEqual(api.dispatch(
            method="POST", path=f"{ROUTE_PREFIX}/runtime/dispatch",
            body={"idempotency_key": "dispatch:three"}, refs=REFS,
        )[0], 200)
        operations.state = "completed"

        class MissingOutputProof(DispatchOperations):
            def execute(inner_self, *, operation, body, refs):
                result = dict(super().execute(
                    operation=operation, body=body, refs=refs,
                ))
                result["domain_receipt"] = None
                unsigned = {key: value for key, value in result.items() if key != "receipt_hash"}
                result["receipt_hash"] = canonical_hash(unsigned)
                return result

        missing = MissingOutputProof()
        missing.state = "completed"
        status, body = ResearchAPI(
            self.api.service, self.api.authorize, self.api.health_provider,
            missing,
        ).dispatch(
            method="POST", path=f"{ROUTE_PREFIX}/runtime/dispatch",
            body={"idempotency_key": "dispatch:no-proof"}, refs=REFS,
        )
        self.assertEqual(status, 422, body)
        self.assertEqual(
            body["error"]["code"], "research.runtime_output_uncommitted",
        )
        for state in ("failed", "cancelled", "degraded"):
            operations.state = state
            status, body = api.dispatch(
                method="POST", path=f"{ROUTE_PREFIX}/runtime/dispatch",
                body={"idempotency_key": f"dispatch:{state}"}, refs=REFS,
            )
            self.assertEqual(status, 503, body)
            self.assertTrue(body["false_success_omitted"])
            if state == "degraded":
                self.assertTrue(body["error"]["reconcile_required"])
                self.assertRegex(
                    body["error"]["next_reconcile_idempotency_key"],
                    r"^runtime-dispatch-reconcile:[0-9a-f]{48}$",
                )
        ready = ResearchAPI(
            self.api.service, self.api.authorize, lambda: {"state": "ready"},
        )
        self.assertEqual(
            ready.dispatch(
                method="GET", path=f"{ROUTE_PREFIX}/health", body={}, refs=REFS,
            )[0],
            200,
        )
        unavailable = ResearchAPI(
            self.api.service, self.api.authorize, lambda: {"state": "unavailable"},
        )
        status, body = unavailable.dispatch(
            method="GET", path=f"{ROUTE_PREFIX}/health", body={}, refs=REFS,
        )
        self.assertEqual(status, 503)
        self.assertTrue(body["false_success_omitted"])

    def test_project_route_mutates_core_backed_service_and_lists_readback(self) -> None:
        status, created = self.api.dispatch(method="POST", path=f"{ROUTE_PREFIX}/projects", body={"name": "API Project", "research_contract": {"objective": "bounded"}, "idempotency_key": "api-create"}, refs=REFS)
        self.assertEqual(status, 201)
        status, listed = self.api.dispatch(method="GET", path=f"{ROUTE_PREFIX}/projects", body={}, refs=REFS)
        self.assertEqual(status, 200)
        self.assertEqual(listed["data"][0]["research_project_id"], created["data"]["research_project_id"])

    def test_deep_link_experiment_route_reads_real_scoped_record(self) -> None:
        _, project = self.api.dispatch(method="POST", path=f"{ROUTE_PREFIX}/projects", body={"name": "Deep", "research_contract": {}, "idempotency_key": "deep-project"}, refs=REFS)
        self.api.service.record_domain_object(refs=REFS, kind="research_question", record_id="que_deep", value={"question": "q"}, idempotency_key="deep-question")
        body = {"research_project_id": project["data"]["research_project_id"], "research_question_id": "que_deep", "protocol_id": "pro_deep", "protocol_version": 1, "research_question": "q", "hypothesis": "h", "stage": "confirmatory", "code_commit": "a" * 40, "dataset_version": "d1", "environment_lock_hash": "b" * 64, "primary_metric": "accuracy", "seeds": [7], "configuration": {"metric_direction": "maximize"}, "idempotency_key": "deep-exp"}
        status, created = self.api.dispatch(method="POST", path=f"{ROUTE_PREFIX}/experiments", body=body, refs=REFS)
        self.assertEqual(status, 201)
        experiment_id = created["data"]["experiment_id"]
        status, detail = self.api.dispatch(method="GET", path=f"{ROUTE_PREFIX}/experiments/{experiment_id}", body={}, refs=REFS)
        self.assertEqual((status, detail["data"]["experiment_id"]), (200, experiment_id))

    def test_appshell_points_to_real_component_and_all_surfaces(self) -> None:
        extension = app_shell_extension()
        self.assertEqual(len(extension["pages"]), 18)
        component = ROOT / extension["component"]
        self.assertTrue(component.is_file())
        source = component.read_text(encoding="utf-8")
        self.assertIn("fetch(`/api/v1/templates/research_lab/", source)
        self.assertIn("credentials: \"same-origin\"", source)
        self.assertIn("const responseState = body.state ?? responseData?.state", source)
        self.assertIn("responseState === \"degraded\"", source)
        self.assertIn("const observedState = payload?.state ?? dataState", source)
        for resource in ("attempts/start", "claims/decide", "evidence/invalidate", "literature/search", "budgets/evaluate", "runtime/dispatch", "runtime/resume", "memory/candidate", "migration/apply", "exports/bdci"):
            self.assertTrue(any(route["path"].endswith(resource) for route in route_contracts()))

    def test_governed_action_and_read_surfaces_dispatch_to_host_operations(self) -> None:
        api = ResearchAPI(self.api.service, self.api.authorize, self.api.health_provider, self.Operations())
        status, body = api.dispatch(method="POST", path=f"{ROUTE_PREFIX}/claims/decide", body={"claim_id": "clm_1"}, refs=REFS)
        self.assertEqual((status, body["data"]["operation"]), (200, "claims/decide"))
        status, body = api.dispatch(method="GET", path=f"{ROUTE_PREFIX}/runtime/health", body={}, refs=REFS)
        self.assertEqual((status, body["data"]["resource"]), (200, "runtime/health"))

    def test_runtime_resume_maps_verified_lifecycle_without_false_success(self) -> None:
        class ResumeOperations(self.Operations):
            state = "running"

            def execute(inner_self, *, operation, body, refs):
                value = {
                    "authority": "mis_core", "audit_id": "aud_resume",
                    "committed": True, "operation": operation,
                    "state": inner_self.state,
                    "runtime_receipt_verified": True,
                    "runtime_acceptance_verified": inner_self.state in {
                        "running", "completed", "failed", "cancelled",
                    },
                    "completion_claimed": inner_self.state == "completed",
                    "reconcile_required": inner_self.state in {
                        "resuming", "uncertain", "reconciling", "running",
                    },
                    "next_reconcile_idempotency_key": (
                        "runtime-reconcile:" + "a" * 48
                        if inner_self.state == "running" else None
                    ),
                }
                return {**value, "receipt_hash": canonical_hash(value)}

        operations = ResumeOperations()
        api = ResearchAPI(
            self.api.service, self.api.authorize, self.api.health_provider,
            operations,
        )
        status, body = api.dispatch(
            method="POST", path=f"{ROUTE_PREFIX}/runtime/resume",
            body={"idempotency_key": "resume:one"}, refs=REFS,
        )
        self.assertEqual(status, 202, body)
        self.assertFalse(body["data"]["completion_claimed"])
        self.assertRegex(
            body["data"]["next_reconcile_idempotency_key"],
            r"^runtime-reconcile:[0-9a-f]{48}$",
        )
        operations.state = "completed"
        self.assertEqual(api.dispatch(
            method="POST", path=f"{ROUTE_PREFIX}/runtime/resume",
            body={"idempotency_key": "resume:two"}, refs=REFS,
        )[0], 200)
        operations.state = "failed"
        status, body = api.dispatch(
            method="POST", path=f"{ROUTE_PREFIX}/runtime/resume",
            body={"idempotency_key": "resume:three"}, refs=REFS,
        )
        self.assertEqual(status, 503)
        self.assertTrue(body["false_success_omitted"])
        operations.state = "cancelled"
        status, body = api.dispatch(
            method="POST", path=f"{ROUTE_PREFIX}/runtime/resume",
            body={"idempotency_key": "resume:four"}, refs=REFS,
        )
        self.assertEqual(status, 503)
        self.assertEqual(
            body["error"]["code"], "research.runtime_resume_cancelled",
        )

        class DirectCancelledCoordinator:
            def resume(
                inner_self, runtime_request_id, checkpoint_ref, action_hash,
                *, refs,
            ):
                return {
                    "state": "cancelled",
                    "runtime_receipt_id": "runtime_receipt:cancelled",
                    "approval_id": "approval:core",
                    "prepared_action_id": "action:core",
                    "verification_receipt_hash": "c" * 64,
                    "receipt_hash": "d" * 64,
                }

        cancelled_handler = build_research_write_handlers(
            runtime_resume_coordinator=DirectCancelledCoordinator(),
        )["runtime/resume"]

        class MountedResumeOperations(self.Operations):
            def execute(inner_self, *, operation, body, refs):
                request_hash = canonical_hash({
                    "operation": operation,
                    "body": body,
                    **{
                        field: getattr(refs, field)
                        for field in refs.__dataclass_fields__
                    },
                })
                result = cancelled_handler.execute_once(
                    request={"body": body}, refs=refs,
                    request_hash=request_hash,
                )
                outer = {
                    **result,
                    "authority": "mis_core",
                    "audit_id": "aud_direct_cancelled",
                    "committed": True,
                    "operation": operation,
                }
                return {**outer, "receipt_hash": canonical_hash(outer)}

        mounted = ResearchAPI(
            self.api.service, self.api.authorize, self.api.health_provider,
            MountedResumeOperations(),
        )
        status, body = mounted.dispatch(
            method="POST", path=f"{ROUTE_PREFIX}/runtime/resume",
            body={
                "idempotency_key": "runtime-resume:direct-cancelled",
                "requested_at": "2026-08-12T00:00:00Z",
                "runtime_request_id": "runtime_request:cancelled",
                "checkpoint_ref": "checkpoint:cancelled",
                "action_hash": "a" * 64,
            },
            refs=REFS,
        )
        self.assertEqual(status, 503, body)
        self.assertEqual(
            body["error"]["code"], "research.runtime_resume_cancelled",
        )
        self.assertTrue(body["false_success_omitted"])

        class DegradedOperations(self.Operations):
            def query(self, *, resource, refs):
                return {"resource": resource, "state": "degraded", "false_success_omitted": True}

        degraded = ResearchAPI(
            self.api.service, self.api.authorize, self.api.health_provider,
            DegradedOperations(),
        )
        status, body = degraded.dispatch(
            method="GET", path=f"{ROUTE_PREFIX}/runtime/health", body={}, refs=REFS,
        )
        self.assertEqual(status, 503)
        self.assertTrue(body["data"]["false_success_omitted"])

    def test_crossref_backoff_returns_bounded_retry_guidance(self) -> None:
        class ThrottledOperations(self.Operations):
            def execute(self, *, operation, body, refs):
                raise CrossrefBackoffError(status=429, retry_after_seconds=37)

        api = ResearchAPI(
            self.api.service, self.api.authorize, self.api.health_provider,
            ThrottledOperations(),
        )
        status, body = api.dispatch(
            method="POST", path=f"{ROUTE_PREFIX}/literature/search",
            body={}, refs=REFS,
        )
        self.assertEqual(status, 429)
        self.assertEqual(body["error"], {
            "code": "research.crossref_backoff",
            "message": "Crossref returned HTTP 429; retry after 37 seconds",
            "retry_after_seconds": 37,
        })

    def test_local_reconcile_active_lease_is_conflict_and_uses_local_permission(self) -> None:
        class ActiveLeaseOperations(self.Operations):
            def execute(self, *, operation, body, refs):
                if operation != "attempts/reconcile":
                    raise AssertionError("unexpected operation")
                raise ResearchError(
                    "research.local_execution_reconcile_conflict",
                    "local execution owner lease is still active",
                )

        api = ResearchAPI(
            self.api.service, self.api.authorize, self.api.health_provider,
            ActiveLeaseOperations(),
        )
        status, body = api.dispatch(
            method="POST", path=f"{ROUTE_PREFIX}/attempts/reconcile",
            body={
                "idempotency_key": "reconcile_active_lease",
                "requested_at": "2026-08-12T00:00:00Z",
                "attempt_id": "attempt_active",
            }, refs=REFS,
        )
        self.assertEqual(
            (status, body["error"]["code"]),
            (409, "research.local_execution_reconcile_conflict"),
        )
        self.assertEqual(
            self.authorized[-1], "research_lab.permission.compute.local",
        )

    def test_attempt_logs_require_read_authorization_before_observation(self) -> None:
        class MustNotRun(self.Operations):
            def query(self, *, resource, refs):
                raise AssertionError("unauthorized request reached attempt-log storage")

        def deny(action, refs):
            raise PermissionError("read denied")

        api = ResearchAPI(
            self.api.service, deny, self.api.health_provider, MustNotRun(),
        )
        with self.assertRaisesRegex(PermissionError, "read denied"):
            api.dispatch(
                method="GET",
                path=f"{ROUTE_PREFIX}/attempts/attempt:one/logs",
                body={}, refs=REFS,
            )


if __name__ == "__main__":
    unittest.main()
