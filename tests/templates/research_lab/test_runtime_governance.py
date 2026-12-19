from __future__ import annotations

from copy import deepcopy
import json
import unittest
from dataclasses import replace

from template_runtime.protocols import RuntimeReceipt, RuntimeRequest, RuntimeState
from templates.research_lab.contracts import ResearchError, canonical_hash
from templates.research_lab.manifest import register_with_sdk
from templates.research_lab.runtime_team import (
    CoreResearchRuntimeGovernance,
    DEFAULT_TEAM,
    RESEARCH_OUTPUT_SCHEMAS,
    ResearchRuntimeCoordinator,
    validate_research_runtime_output_bytes,
)
from .support import TEST_TRUST, signed


def receipt(
    state: RuntimeState,
    *,
    output_ref: str | None = None,
    schema: str = "research-plan/v1",
    expected_output_schema=None,
    runtime_request_id: str = "rq_1",
) -> RuntimeReceipt:
    return RuntimeReceipt(
        runtime_receipt_id="rr_1",
        runtime_request_id=runtime_request_id,
        request_hash="b" * 64,
        revision=1,
        previous_receipt_hash=None,
        state=state,
        provider="provider",
        model="model",
        upstream_version="0.1.16",
        output_schema_version=schema,
        output_ref=output_ref,
        checkpoint_ref="ckp_1",
        event_ids=(),
        tool_call_ids=(),
        approval_ids=(),
        input_tokens=1,
        output_tokens=1,
        reasoning_tokens=0,
        cost_usd=0.01,
        latency_ms=10,
        receipt_hash="a" * 64,
        created_at="2026-08-12T00:00:00Z",
        error_code=None,
        expected_output_schema=(
            RESEARCH_OUTPUT_SCHEMAS[schema]
            if expected_output_schema is None
            else expected_output_schema
        ),
    )


def runtime_request(
    *,
    expected_output_schema=None,
    expected_output_schema_version: str = "research-plan/v1",
    runtime_request_id: str = "rq_1",
) -> RuntimeRequest:
    return RuntimeRequest(
        runtime_request_id, "ws_1", "prj_1", "research_lab", None, "run_1", "agt_1",
        "team_1", "provider", "model", "a" * 64, "idem", None,
        "artifact:art_input",
        (
            RESEARCH_OUTPUT_SCHEMAS["research-plan/v1"]
            if expected_output_schema is None
            else expected_output_schema
        ),
        expected_output_schema_version,
    )


class Runtime:
    def __init__(self, resume_state=RuntimeState.RUNNING):
        self.resume_calls = []
        self.start_requests = []
        self.start_receipts = []
        self.resume_state = resume_state
    def health(self): return {"status": "ready", "pinned_version": "0.1.16", "installed_version": "0.1.16"}
    def start(self, request):
        self.start_requests.append(request)
        observed = replace(
            receipt(
                RuntimeState.COMPLETED,
                output_ref="art_output",
                schema=request.expected_output_schema_version,
                expected_output_schema=request.expected_output_schema,
                runtime_request_id=request.runtime_request_id,
            ),
            provider=request.provider,
            model=request.model,
        )
        self.start_receipts.append(observed)
        return observed
    def interrupt(self, runtime_request_id, reason): return receipt(RuntimeState.INTERRUPTED)
    def resume(self, runtime_request_id, checkpoint_ref, action_hash, *, approval_id, core_prepared_action):
        self.resume_calls.append({
            "runtime_request_id": runtime_request_id,
            "checkpoint_ref": checkpoint_ref,
            "action_hash": action_hash,
            "approval_id": approval_id,
            "core_prepared_action": core_prepared_action,
        })
        return replace(
            receipt(self.resume_state), approval_ids=(approval_id,),
        )
    def cancel(self, runtime_request_id, action_hash): return receipt(RuntimeState.CANCELLED)
    def reconcile(self, runtime_request_id): return receipt(RuntimeState.RUNNING)


class Governance:
    def __init__(self, allow=True, *, action_status="approved"):
        self.allow = allow; self.outputs = []; self.verifications = []; self.action_status = action_status
    def consume_runtime_output(self, **kwargs):
        self.outputs.append(kwargs)
        return {"committed": True, "outbox_receipt_hash": "b" * 64}
    def verify_runtime_receipt(self, **kwargs):
        self.verifications.append(kwargs)
        return {"verified": True}
    def get_runtime_resume_authority(self, **kwargs):
        return {
            "decision": "allow" if self.allow else "deny",
            "approval_id": "approval_1",
            "prepared_action": {
                "action_id": "pa_1",
                "approval_id": "approval_1",
                "action_type": "template_runtime.resume",
                "target_resource": kwargs["runtime_request_id"],
                "action_hash": kwargs["action_hash"],
                "status": self.action_status,
                "provider_side_effect_id": "runtime:" + kwargs["runtime_request_id"]
                if self.action_status == "consumed" else None,
            },
        }
    def get_runtime_resume_recovery(self, **kwargs):
        return {"mode": "first_use", **self.get_runtime_resume_authority(**kwargs)}
    def verify_resume_receipt(self, **kwargs): return {"verified": True, "receipt_hash": "c" * 64}


class SDK:
    def __init__(self): self.calls = []
    def __getattr__(self, name):
        if name.startswith("register_"):
            return lambda declaration: self.calls.append((name, declaration))
        raise AttributeError(name)


class RuntimeGovernanceTests(unittest.TestCase):
    def test_all_ten_role_artifact_bytes_satisfy_frozen_schemas(self):
        outputs = {
            "research-plan/v1": {
                "schema_version": "research-plan/v1", "role": "research_lead",
                "research_question": "Does the method improve accuracy?",
                "hypothesis": "The method improves accuracy.",
                "objectives": ["Run a controlled evaluation"],
                "success_criteria": ["Primary metric improves"],
            },
            "literature-evidence/v1": {
                "schema_version": "literature-evidence/v1",
                "role": "literature_researcher", "query": "bounded query",
                "evidence_refs": ["artifact:literature_1"],
                "synthesis": "The evidence supports a focused comparison.",
                "gaps": ["No long-horizon study"],
            },
            "research-protocol/v1": {
                "schema_version": "research-protocol/v1", "role": "protocol_planner",
                "protocol_id": "protocol_1", "protocol_hash": "a" * 64,
                "code_commit": "b" * 40, "dataset_version": "dataset-v1",
                "environment_lock_hash": "c" * 64, "primary_metric": "accuracy",
                "seeds": [1, 2, 3],
            },
            "trial-matrix/v1": {
                "schema_version": "trial-matrix/v1", "role": "experiment_planner",
                "protocol_id": "protocol_1", "protocol_hash": "a" * 64,
                "trials": [{
                    "trial_id": "trial_1", "seed": 1,
                    "parameters": [
                        {"name": "learning_rate", "value": 0.01},
                        {"name": "enabled", "value": True},
                        {"name": "label", "value": "pilot"},
                        {"name": "optional", "value": None},
                    ],
                }],
            },
            "job-attempt/v1": {
                "schema_version": "job-attempt/v1", "role": "training_operator",
                "attempt_id": "attempt_1", "trial_id": "trial_1", "executor": "local",
                "compute_target_id": "target_1", "dispatch_state": "accepted",
                "receipt_ref": "receipt_1",
            },
            "failure-diagnosis/v1": {
                "schema_version": "failure-diagnosis/v1", "role": "failure_diagnoser",
                "attempt_id": "attempt_1", "failure_code": "oom",
                "diagnosis": "The bounded worker exhausted memory.", "retryable": True,
                "evidence_refs": ["artifact:log_1"],
            },
            "metric-analysis/v1": {
                "schema_version": "metric-analysis/v1", "role": "metrics_analyst",
                "attempt_id": "attempt_1", "primary_metric": "accuracy", "value": 0.91,
                "artifact_refs": ["artifact:metrics_1"],
                "analysis": "The primary metric passed the threshold.",
            },
            "claim-decision/v1": {
                "schema_version": "claim-decision/v1", "role": "evidence_reviewer",
                "claim_id": "claim_1", "decision": "supported",
                "evidence_refs": ["artifact:metrics_1"],
                "rationale": "The protocol-bound evidence supports the claim.",
            },
            "manuscript-section/v1": {
                "schema_version": "manuscript-section/v1", "role": "paper_writer",
                "section_id": "results", "title": "Results",
                "content_artifact_ref": "artifact:section_1",
                "citation_refs": ["literature_1"],
            },
            "memory-candidate/v1": {
                "schema_version": "memory-candidate/v1", "role": "memory_curator",
                "memory_type": "agent_lesson", "statement": "Use the frozen protocol.",
                "source_refs": ["artifact:metrics_1"], "review_required": True,
            },
        }
        self.assertEqual(set(outputs), set(RESEARCH_OUTPUT_SCHEMAS))
        roles = {step.output_schema: step.role for step in DEFAULT_TEAM}
        for version, output in outputs.items():
            with self.subTest(version=version):
                content = json.dumps(
                    output, sort_keys=True, separators=(",", ":"),
                ).encode("utf-8")
                self.assertEqual(
                    validate_research_runtime_output_bytes(
                        content, role=roles[version], schema_version=version,
                    ),
                    output,
                )

    def test_actual_output_bytes_fail_closed_on_json_and_schema_drift(self):
        base = {
            "schema_version": "research-plan/v1", "role": "research_lead",
            "research_question": "Question", "hypothesis": "Hypothesis",
            "objectives": ["Objective"], "success_criteria": ["Criterion"],
        }

        def validate(value, *, role="research_lead", version="research-plan/v1"):
            content = value if isinstance(value, bytes) else json.dumps(
                value, separators=(",", ":"),
            ).encode("utf-8")
            return validate_research_runtime_output_bytes(
                content, role=role, schema_version=version,
            )

        invalid_documents = (
            {**base, "unreviewed_extra": True},
            {key: value for key, value in base.items() if key != "hypothesis"},
            {**base, "role": "metrics_analyst"},
            {**base, "schema_version": "metric-analysis/v1"},
            {**base, "objectives": []},
        )
        for document in invalid_documents:
            with self.subTest(document=document), self.assertRaises(ResearchError):
                validate(document)

        invalid_bytes = (
            b"",
            b"[]",
            b'{"schema_version":"research-plan/v1","schema_version":"research-plan/v1"}',
            b'{"schema_version":"research-plan/v1","role":"research_lead","research_question":"Q","hypothesis":"H","objectives":["O"],"success_criteria":[NaN]}',
            b"\xff",
            b"x" * (1024 * 1024 + 1),
        )
        for content in invalid_bytes:
            with self.subTest(length=len(content)), self.assertRaises(ResearchError):
                validate(content)

        with self.assertRaises(ResearchError):
            validate(base, role="metrics_analyst")
        with self.assertRaises(ResearchError):
            validate(base, version="metric-analysis/v1")

        protocol = {
            "schema_version": "research-protocol/v1", "role": "protocol_planner",
            "protocol_id": "protocol_1", "protocol_hash": "a" * 64,
            "code_commit": "b" * 40, "dataset_version": "dataset-v1",
            "environment_lock_hash": "c" * 64, "primary_metric": "accuracy",
            "seeds": [True],
        }
        with self.assertRaises(ResearchError):
            validate(
                protocol, role="protocol_planner", version="research-protocol/v1",
            )
        protocol["seeds"] = [1, 1]
        with self.assertRaises(ResearchError):
            validate(
                protocol, role="protocol_planner", version="research-protocol/v1",
            )
        protocol["seeds"] = [1]
        protocol["protocol_hash"] = "NOT-A-SHA256"
        with self.assertRaises(ResearchError):
            validate(
                protocol, role="protocol_planner", version="research-protocol/v1",
            )

        attempt = {
            "schema_version": "job-attempt/v1", "role": "training_operator",
            "attempt_id": "attempt_1", "trial_id": "trial_1", "executor": "shell",
            "compute_target_id": "target_1", "dispatch_state": "accepted",
            "receipt_ref": "receipt_1",
        }
        with self.assertRaises(ResearchError):
            validate(attempt, role="training_operator", version="job-attempt/v1")

        huge_metric = (
            b'{"schema_version":"metric-analysis/v1","role":"metrics_analyst",'
            b'"attempt_id":"attempt_1","primary_metric":"accuracy","value":'
            + b"9" * 309
            + b',"artifact_refs":["artifact:metrics_1"],'
            b'"analysis":"finite arbitrary-precision integer"}'
        )
        self.assertEqual(
            validate(
                huge_metric,
                role="metrics_analyst",
                version="metric-analysis/v1",
            )["value"],
            int("9" * 309),
        )

    def test_completed_runtime_output_drives_atomic_domain_write(self):
        governance = Governance()
        coordinator = ResearchRuntimeCoordinator(Runtime(), governance)
        request = runtime_request()
        observed = coordinator.dispatch(request, input_event="research_lab.project.created")
        self.assertEqual(observed["state"], "completed")
        self.assertEqual(governance.outputs[0]["output_ref"], "art_output")

    def test_all_ten_roles_bind_exact_closed_request_and_receipt_schemas(self):
        schema_ids = set()
        for index, step in enumerate(DEFAULT_TEAM):
            with self.subTest(role=step.role):
                runtime = Runtime()
                governance = Governance()
                expected = RESEARCH_OUTPUT_SCHEMAS[step.output_schema]
                request = runtime_request(
                    runtime_request_id=f"rq_{index}",
                    expected_output_schema=expected,
                    expected_output_schema_version=step.output_schema,
                )

                observed = ResearchRuntimeCoordinator(
                    runtime, governance,
                ).dispatch(request, input_event=step.input_event)

                self.assertEqual(observed["role"], step.role)
                self.assertEqual(runtime.start_requests, [request])
                self.assertEqual(
                    dict(runtime.start_requests[0].expected_output_schema),
                    dict(expected),
                )
                self.assertEqual(
                    runtime.start_requests[0].expected_output_schema_version,
                    step.output_schema,
                )
                self.assertEqual(
                    dict(runtime.start_receipts[0].expected_output_schema),
                    dict(expected),
                )
                self.assertEqual(
                    runtime.start_receipts[0].output_schema_version,
                    step.output_schema,
                )
                self.assertEqual(governance.verifications[0]["role"], step.role)
                self.assertEqual(
                    governance.verifications[0]["expected_output_schema"],
                    expected,
                )
                self.assertEqual(
                    governance.verifications[0][
                        "expected_output_schema_version"
                    ],
                    step.output_schema,
                )
                self.assertEqual(
                    expected["properties"]["role"], {"const": step.role},
                )
                self.assertEqual(
                    expected["required"], list(expected["properties"]),
                )
                schema_ids.add(expected["$id"])

                def assert_closed(value):
                    if isinstance(value, dict):
                        if value.get("type") == "object":
                            self.assertIs(value.get("additionalProperties"), False)
                        for child in value.values():
                            assert_closed(child)
                    elif isinstance(value, list):
                        for child in value:
                            assert_closed(child)

                assert_closed(expected)
        self.assertEqual(len(schema_ids), len(DEFAULT_TEAM))

    def test_resume_fails_without_core_prepared_action_readback(self):
        with self.assertRaisesRegex(ResearchError, "denied"):
            ResearchRuntimeCoordinator(Runtime(), Governance(False)).resume("rq_1", "ckp_1", "a" * 64)

    def test_resume_gives_current_authority_to_runtime_for_unique_atomic_consumption(self):
        runtime = Runtime()
        observed = ResearchRuntimeCoordinator(runtime, Governance()).resume(
            "rq_1", "ckp_1", "d" * 64,
        )
        self.assertEqual(observed["prepared_action_id"], "pa_1")
        self.assertEqual(observed["verification_receipt_hash"], "c" * 64)
        self.assertEqual(len(runtime.resume_calls), 1)
        self.assertEqual(runtime.resume_calls[0]["approval_id"], "approval_1")
        self.assertEqual(
            runtime.resume_calls[0]["core_prepared_action"]["status"],
            "approved",
        )

    def test_uncertain_resume_and_consumed_authority_remain_reconcileable(self):
        runtime = Runtime(RuntimeState.UNCERTAIN)
        observed = ResearchRuntimeCoordinator(
            runtime, Governance(action_status="consumed"),
        ).resume("rq_1", "ckp_1", "d" * 64)
        self.assertEqual(observed["state"], "uncertain")
        self.assertEqual(
            runtime.resume_calls[0]["core_prepared_action"]["status"],
            "consumed",
        )

        with self.assertRaisesRegex(ResearchError, "denied"):
            bad = Governance(action_status="consumed")
            original = bad.get_runtime_resume_authority
            bad.get_runtime_resume_authority = lambda **kwargs: {
                **original(**kwargs),
                "prepared_action": {
                    **original(**kwargs)["prepared_action"],
                    "provider_side_effect_id": "runtime:other",
                },
            }
            ResearchRuntimeCoordinator(Runtime(), bad).resume(
                "rq_1", "ckp_1", "d" * 64,
            )

    def test_real_runtime_health_contract_is_used_and_false_ready_fails_closed(self):
        coordinator = ResearchRuntimeCoordinator(Runtime(), Governance())
        self.assertEqual(coordinator.health()["status"], "ready")

        class Drifted(Runtime):
            def health(self):
                return {
                    "status": "ready",
                    "pinned_version": "0.1.16",
                    "installed_version": "0.1.15",
                }

        with self.assertRaisesRegex(ResearchError, "exact installed pinned version"):
            ResearchRuntimeCoordinator(Drifted(), Governance()).health()

    def test_request_schema_must_bind_team_step_before_runtime_start(self):
        runtime = Runtime()
        with self.assertRaisesRegex(ResearchError, "expected structured output schema"):
            ResearchRuntimeCoordinator(runtime, Governance()).dispatch(
                runtime_request(expected_output_schema={"type": "string"}),
                input_event="research_lab.project.created",
            )
        with self.assertRaisesRegex(ResearchError, "expected structured output schema"):
            ResearchRuntimeCoordinator(runtime, Governance()).dispatch(
                runtime_request(
                    expected_output_schema_version="template-runtime-output/v1"
                ),
                input_event="research_lab.project.created",
            )
        extra = deepcopy(RESEARCH_OUTPUT_SCHEMAS["research-plan/v1"])
        extra["properties"]["unreviewed_extra"] = {"type": "string"}
        extra["required"].append("unreviewed_extra")
        with self.assertRaisesRegex(ResearchError, "expected structured output schema"):
            ResearchRuntimeCoordinator(runtime, Governance()).dispatch(
                runtime_request(expected_output_schema=extra),
                input_event="research_lab.project.created",
            )
        wrong_role = deepcopy(RESEARCH_OUTPUT_SCHEMAS["research-plan/v1"])
        wrong_role["properties"]["role"] = {"const": "metrics_analyst"}
        with self.assertRaisesRegex(ResearchError, "expected structured output schema"):
            ResearchRuntimeCoordinator(runtime, Governance()).dispatch(
                runtime_request(expected_output_schema=wrong_role),
                input_event="research_lab.project.created",
            )
        self.assertEqual(runtime.start_requests, [])

    def test_receipt_must_echo_exact_requested_schema_mapping(self):
        class Drifted(Runtime):
            def start(self, request):
                return replace(
                    receipt(RuntimeState.COMPLETED, output_ref="art_output"),
                    expected_output_schema={"type": "string"},
                )

        with self.assertRaisesRegex(ResearchError, "must bind request"):
            ResearchRuntimeCoordinator(Drifted(), Governance()).dispatch(
                runtime_request(),
                input_event="research_lab.project.created",
            )

        class WrongRole(Runtime):
            def start(self, request):
                observed = super().start(request)
                wrong = deepcopy(observed.expected_output_schema)
                wrong["properties"]["role"] = {"const": "paper_writer"}
                return replace(observed, expected_output_schema=wrong)

        with self.assertRaisesRegex(ResearchError, "must bind request"):
            ResearchRuntimeCoordinator(WrongRole(), Governance()).dispatch(
                runtime_request(),
                input_event="research_lab.project.created",
            )

        class Extended(Runtime):
            def start(self, request):
                observed = super().start(request)
                extended = deepcopy(observed.expected_output_schema)
                extended["properties"]["extra"] = {"type": "string"}
                extended["required"].append("extra")
                return replace(observed, expected_output_schema=extended)

        with self.assertRaisesRegex(ResearchError, "must bind request"):
            ResearchRuntimeCoordinator(Extended(), Governance()).dispatch(
                runtime_request(),
                input_event="research_lab.project.created",
            )

    def test_unrelated_runtime_receipt_is_rejected_before_domain_write(self):
        class Drifted(Runtime):
            def start(self, request):
                return replace(
                    receipt(RuntimeState.COMPLETED, output_ref="art_output"),
                    runtime_receipt_id="rr_other",
                    runtime_request_id="rq_other",
                    provider="other-provider",
                    model="other-model",
                    receipt_hash="f" * 64,
                )
        request = runtime_request()
        with self.assertRaisesRegex(ResearchError, "must bind"):
            ResearchRuntimeCoordinator(Drifted(), Governance()).dispatch(request, input_event="research_lab.project.created")

    def test_manifest_registers_concrete_sdk_declarations(self):
        sdk = SDK(); register_with_sdk(sdk)
        methods = {name for name, _ in sdk.calls}
        self.assertTrue({"register_workflow", "register_agent_team", "register_tool", "register_api_route", "register_ui_extension", "register_memory_policy", "register_cli_command", "register_fixture", "register_testing_hook", "register_exporter"}.issubset(methods))
        registered_routes = [declaration for name, declaration in sdk.calls if name == "register_api_route"]
        self.assertEqual(len(registered_routes), 41)
        self.assertEqual(len({(item["configuration"]["method"], item["configuration"]["path"]) for item in registered_routes}), 41)

    def test_core_runtime_attestation_binds_policy_input_provider_model_and_audit(self):
        request = runtime_request()
        runtime_receipt = receipt(RuntimeState.COMPLETED, output_ref="art_output")
        class Core:
            def verify_runtime_receipt_readback(self, **kwargs):
                value = {"verified": True, "request_hash": kwargs["request_hash"], "runtime_receipt_hash": kwargs["receipt"]["receipt_hash"], "runtime_receipt_document_hash": canonical_hash(kwargs["receipt"]), "runtime_request_id": kwargs["request"].runtime_request_id, "policy_hash": kwargs["request"].policy_hash, "input_ref": kwargs["request"].input_ref, "provider": kwargs["request"].provider, "model": kwargs["request"].model, "output_schema_version": kwargs["expected_output_schema_version"], "expected_output_schema_hash": canonical_hash(kwargs["expected_output_schema"])}
                return signed(value, "research.runtime-receipt/v1")
            def read_runtime_output(self, **kwargs): return {}
            def commit_runtime_domain_output_and_event(self, **kwargs): return {}
            def read_runtime_resume_authority(self, **kwargs): return {}
            def read_runtime_resume_recovery(self, **kwargs): return {}
            def verify_runtime_resume_receipt_readback(self, **kwargs): return {}
        verified = CoreResearchRuntimeGovernance(Core(), TEST_TRUST).verify_runtime_receipt(request=request, receipt=runtime_receipt, role="research_lead", expected_output_schema_version="research-plan/v1", expected_output_schema=RESEARCH_OUTPUT_SCHEMAS["research-plan/v1"])
        self.assertTrue(verified["verified"])

    def test_runtime_output_compares_artifact_reference_to_bare_core_id(self):
        request = runtime_request()

        class Core:
            def verify_runtime_receipt_readback(self, **kwargs): return {}
            def read_runtime_output(self, **kwargs):
                return {
                    "artifact_id": "art_output",
                    "run_id": "run_1",
                    "sha256_verified": True,
                    "output_schema": "research-plan/v1",
                }
            def commit_runtime_domain_output_and_event(self, **kwargs):
                return signed(
                    {
                        "idempotency_key": kwargs["idempotency_key"],
                        "run_id": "run_1",
                        "runtime_receipt_hash": "f" * 64,
                        "output_ref": "artifact:art_output",
                        "committed": True,
                        "outbox_receipt_hash": "e" * 64,
                    },
                    "research.runtime-output-commit/v1",
                )
            def read_runtime_resume_authority(self, **kwargs): return {}
            def read_runtime_resume_recovery(self, **kwargs): return {}
            def verify_runtime_resume_receipt_readback(self, **kwargs): return {}

        observed = CoreResearchRuntimeGovernance(Core(), TEST_TRUST).consume_runtime_output(
            request=request,
            role="research_lead",
            output_ref="artifact:art_output",
            runtime_receipt_hash="f" * 64,
        )
        self.assertTrue(observed["committed"])
        self.assertEqual(
            observed["idempotency_key"],
            "research_lab:runtime-output:" + canonical_hash({
                "runtime_request_id": request.runtime_request_id,
                "runtime_receipt_hash": "f" * 64,
            }),
        )
        self.assertLessEqual(len(observed["idempotency_key"]), 128)

        with self.assertRaisesRegex(ResearchError, "artifact:<id>"):
            CoreResearchRuntimeGovernance(Core(), TEST_TRUST).consume_runtime_output(
                request=request,
                role="research_lead",
                output_ref="art_output",
                runtime_receipt_hash="f" * 64,
            )

    def test_resume_attestation_binds_full_receipt_and_atomic_completed_output(self):
        runtime_receipt = receipt(RuntimeState.COMPLETED, output_ref="art_output")
        authority = {
            "decision": "allow",
            "approval_id": "approval_1",
            "prepared_action": {
                "action_id": "pa_1",
                "approval_id": "approval_1",
                "action_type": "template_runtime.resume",
                "target_resource": "rq_1",
                "action_hash": "d" * 64,
                "status": "approved",
            },
        }
        class Core:
            def verify_runtime_receipt_readback(self, **kwargs): return {}
            def read_runtime_output(self, **kwargs): return {}
            def commit_runtime_domain_output_and_event(self, **kwargs): return {}
            def read_runtime_resume_authority(self, **kwargs): return authority
            def read_runtime_resume_recovery(self, **kwargs): return {}
            def verify_runtime_resume_receipt_readback(self, **kwargs):
                value = {"runtime_request_id":kwargs["runtime_request_id"], "checkpoint_ref":kwargs["checkpoint_ref"], "action_hash":kwargs["action_hash"], "runtime_receipt_hash":kwargs["receipt"]["receipt_hash"], "runtime_receipt_document_hash":canonical_hash(kwargs["receipt"]), "approval_id":kwargs["approval_id"], "prepared_action_id":kwargs["prepared_action_id"], "state":kwargs["receipt"]["state"], "output_ref":kwargs["receipt"]["output_ref"], "output_committed":True, "outbox_receipt_hash":"e" * 64, "output_attestation_receipt_hash":"a" * 64, "runtime_output_commit_receipt_hash":"b" * 64, "verified":True}
                return signed(value, "research.runtime-resume-receipt/v1")
        governance = CoreResearchRuntimeGovernance(Core(), TEST_TRUST)
        verified = governance.verify_resume_receipt(runtime_request_id="rq_1", checkpoint_ref="ckp_1", action_hash="d" * 64, receipt=runtime_receipt, authority=authority)
        self.assertTrue(verified["output_committed"])

        class Forged(Core):
            def verify_runtime_resume_receipt_readback(self, **kwargs):
                value = dict(super().verify_runtime_resume_receipt_readback(**kwargs)["payload"])
                value["runtime_receipt_document_hash"] = "f" * 64
                return signed(value, "research.runtime-resume-receipt/v1")
        with self.assertRaisesRegex(ResearchError, "bind runtime_receipt_document_hash"):
            CoreResearchRuntimeGovernance(Forged(), TEST_TRUST).verify_resume_receipt(runtime_request_id="rq_1", checkpoint_ref="ckp_1", action_hash="d" * 64, receipt=runtime_receipt, authority=authority)


if __name__ == "__main__":
    unittest.main()
