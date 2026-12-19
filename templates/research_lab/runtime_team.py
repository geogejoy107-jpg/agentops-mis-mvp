"""Event-driven Research Agent team over the shared openJiuwen runtime port."""

from __future__ import annotations

from dataclasses import asdict
from dataclasses import dataclass
import json
import math
import re
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

from template_runtime.protocols import OpenJiuwenRuntimePort, RuntimeRequest, RuntimeState
from template_runtime.platform import TemplateErrorCode, TemplatePlatformError

from .contracts import CoreRefs, ResearchError, canonical_hash
from .trust import CoreReceiptVerifier, require_core_receipt


RESEARCH_AGENT_ROLES = (
    "research_lead",
    "literature_researcher",
    "protocol_planner",
    "experiment_planner",
    "training_operator",
    "failure_diagnoser",
    "metrics_analyst",
    "evidence_reviewer",
    "paper_writer",
    "memory_curator",
)


def _closed_role_schema(
    version: str,
    role: str,
    properties: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Return one deterministic, closed role-output contract."""

    all_properties = {
        "schema_version": {"const": version},
        "role": {"const": role},
        **properties,
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"urn:agentops:research:{role}:output:v1",
        "type": "object",
        "properties": all_properties,
        "required": list(all_properties),
        "additionalProperties": False,
    }


_ID = {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"}
_SHA256 = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
_NON_EMPTY_TEXT = {"type": "string", "minLength": 1, "maxLength": 8192}
_REF_LIST = {
    "type": "array",
    "items": _ID,
    "maxItems": 256,
    "uniqueItems": True,
}


RESEARCH_OUTPUT_SCHEMAS: Mapping[str, Mapping[str, Any]] = {
    "research-plan/v1": _closed_role_schema(
        "research-plan/v1",
        "research_lead",
        {
            "research_question": _NON_EMPTY_TEXT,
            "hypothesis": _NON_EMPTY_TEXT,
            "objectives": {
                "type": "array", "items": _NON_EMPTY_TEXT,
                "minItems": 1, "maxItems": 32,
            },
            "success_criteria": {
                "type": "array", "items": _NON_EMPTY_TEXT,
                "minItems": 1, "maxItems": 32,
            },
        },
    ),
    "literature-evidence/v1": _closed_role_schema(
        "literature-evidence/v1",
        "literature_researcher",
        {
            "query": _NON_EMPTY_TEXT,
            "evidence_refs": _REF_LIST,
            "synthesis": _NON_EMPTY_TEXT,
            "gaps": {
                "type": "array", "items": _NON_EMPTY_TEXT, "maxItems": 64,
            },
        },
    ),
    "research-protocol/v1": _closed_role_schema(
        "research-protocol/v1",
        "protocol_planner",
        {
            "protocol_id": _ID,
            "protocol_hash": _SHA256,
            "code_commit": {
                "type": "string", "pattern": "^[0-9a-f]{40}$",
            },
            "dataset_version": _NON_EMPTY_TEXT,
            "environment_lock_hash": _SHA256,
            "primary_metric": _ID,
            "seeds": {
                "type": "array",
                "items": {"type": "integer", "minimum": 0},
                "minItems": 1,
                "maxItems": 128,
                "uniqueItems": True,
            },
        },
    ),
    "trial-matrix/v1": _closed_role_schema(
        "trial-matrix/v1",
        "experiment_planner",
        {
            "protocol_id": _ID,
            "protocol_hash": _SHA256,
            "trials": {
                "type": "array",
                "minItems": 1,
                "maxItems": 512,
                "items": {
                    "type": "object",
                    "properties": {
                        "trial_id": _ID,
                        "seed": {"type": "integer", "minimum": 0},
                        "parameters": {
                            "type": "array",
                            "maxItems": 128,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "name": _ID,
                                    "value": {
                                        "oneOf": [
                                            {"type": "string", "maxLength": 4096},
                                            {"type": "number"},
                                            {"type": "boolean"},
                                            {"type": "null"},
                                        ],
                                    },
                                },
                                "required": ["name", "value"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["trial_id", "seed", "parameters"],
                    "additionalProperties": False,
                },
            },
        },
    ),
    "job-attempt/v1": _closed_role_schema(
        "job-attempt/v1",
        "training_operator",
        {
            "attempt_id": _ID,
            "trial_id": _ID,
            "executor": {"type": "string", "enum": ["local", "ssh", "slurm"]},
            "compute_target_id": _ID,
            "dispatch_state": {
                "type": "string",
                "enum": ["prepared", "accepted", "uncertain"],
            },
            "receipt_ref": _ID,
        },
    ),
    "failure-diagnosis/v1": _closed_role_schema(
        "failure-diagnosis/v1",
        "failure_diagnoser",
        {
            "attempt_id": _ID,
            "failure_code": _ID,
            "diagnosis": _NON_EMPTY_TEXT,
            "retryable": {"type": "boolean"},
            "evidence_refs": _REF_LIST,
        },
    ),
    "metric-analysis/v1": _closed_role_schema(
        "metric-analysis/v1",
        "metrics_analyst",
        {
            "attempt_id": _ID,
            "primary_metric": _ID,
            "value": {"type": "number"},
            "artifact_refs": _REF_LIST,
            "analysis": _NON_EMPTY_TEXT,
        },
    ),
    "claim-decision/v1": _closed_role_schema(
        "claim-decision/v1",
        "evidence_reviewer",
        {
            "claim_id": _ID,
            "decision": {
                "type": "string",
                "enum": ["supported", "refuted", "insufficient"],
            },
            "evidence_refs": _REF_LIST,
            "rationale": _NON_EMPTY_TEXT,
        },
    ),
    "manuscript-section/v1": _closed_role_schema(
        "manuscript-section/v1",
        "paper_writer",
        {
            "section_id": _ID,
            "title": _NON_EMPTY_TEXT,
            "content_artifact_ref": _ID,
            "citation_refs": _REF_LIST,
        },
    ),
    "memory-candidate/v1": _closed_role_schema(
        "memory-candidate/v1",
        "memory_curator",
        {
            "memory_type": {
                "type": "string",
                "enum": [
                    "artifact_summary", "agent_lesson", "decision", "risk",
                    "failure_case", "sop",
                ],
            },
            "statement": _NON_EMPTY_TEXT,
            "source_refs": _REF_LIST,
            "review_required": {"const": True},
        },
    ),
}


_RESEARCH_RUNTIME_OUTPUT_MAX_BYTES = 1024 * 1024


def validate_research_runtime_output_bytes(
    content: bytes,
    *,
    role: str,
    schema_version: str,
) -> Mapping[str, Any]:
    """Parse and validate exact Artifact bytes against one frozen role schema.

    This deliberately implements only the closed JSON-Schema vocabulary used
    by ``RESEARCH_OUTPUT_SCHEMAS``.  Supporting a bounded, audited subset keeps
    validation dependency-free without silently accepting unknown keywords.
    """

    if not isinstance(content, bytes) or not 1 <= len(content) <= _RESEARCH_RUNTIME_OUTPUT_MAX_BYTES:
        raise ResearchError(
            "research.runtime_output_bytes_invalid",
            "runtime output must be bounded non-empty bytes",
        )
    matching = [step for step in DEFAULT_TEAM if step.role == role]
    if len(matching) != 1 or matching[0].output_schema != schema_version:
        raise ResearchError(
            "research.runtime_output_schema_mismatch",
            "runtime output role and schema version are not a frozen team step",
        )
    schema = RESEARCH_OUTPUT_SCHEMAS.get(schema_version)
    if schema is None:
        raise ResearchError(
            "research.runtime_output_schema_mismatch",
            "runtime output schema version is not frozen",
        )

    def object_pairs(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, child in pairs:
            if key in value:
                raise ValueError("duplicate JSON object key")
            value[key] = child
        return value

    def reject_constant(value: str) -> None:
        raise ValueError(f"non-finite JSON number: {value}")

    try:
        decoded = json.loads(
            content.decode("utf-8", errors="strict"),
            object_pairs_hook=object_pairs,
            parse_constant=reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise ResearchError(
            "research.runtime_output_json_invalid",
            "runtime output is not strict canonical-shape JSON",
        ) from exc
    if not isinstance(decoded, dict):
        raise ResearchError(
            "research.runtime_output_schema_invalid",
            "runtime output must be a JSON object",
        )
    try:
        _validate_research_schema_value(decoded, schema, path="$", depth=0)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ResearchError(
            "research.runtime_output_schema_invalid",
            "runtime output does not satisfy the frozen role schema",
        ) from exc
    return decoded


def _validate_research_schema_value(
    value: Any,
    schema: Mapping[str, Any],
    *,
    path: str,
    depth: int,
) -> None:
    """Validate the exact schema subset used by the ten Research roles."""

    if depth > 32 or not isinstance(schema, Mapping):
        raise ValueError(f"{path}: schema depth or shape is invalid")
    allowed_keywords = {
        "$schema", "$id", "type", "const", "enum", "properties", "required",
        "additionalProperties", "pattern", "minLength", "maxLength", "items",
        "minItems", "maxItems", "uniqueItems", "oneOf", "minimum",
    }
    if set(schema) - allowed_keywords:
        raise ValueError(f"{path}: unsupported schema keyword")
    if "$schema" in schema and schema["$schema"] != "https://json-schema.org/draft/2020-12/schema":
        raise ValueError(f"{path}: unsupported schema dialect")

    if "oneOf" in schema:
        choices = schema["oneOf"]
        if not isinstance(choices, list) or not choices:
            raise ValueError(f"{path}: oneOf is invalid")
        matches = 0
        for choice in choices:
            try:
                _validate_research_schema_value(
                    value, choice, path=path, depth=depth + 1,
                )
            except (TypeError, ValueError):
                continue
            matches += 1
        if matches != 1:
            raise ValueError(f"{path}: oneOf must match exactly once")

    if "const" in schema and not _strict_json_equal(value, schema["const"]):
        raise ValueError(f"{path}: const mismatch")
    if "enum" in schema:
        enum = schema["enum"]
        if not isinstance(enum, list) or not any(
            _strict_json_equal(value, candidate) for candidate in enum
        ):
            raise ValueError(f"{path}: enum mismatch")

    kind = schema.get("type")
    if kind is not None:
        matches_type = {
            "object": isinstance(value, dict),
            "array": isinstance(value, list),
            "string": isinstance(value, str),
            "integer": isinstance(value, int) and not isinstance(value, bool),
            "number": _is_finite_json_number(value),
            "boolean": isinstance(value, bool),
            "null": value is None,
        }.get(kind)
        if matches_type is not True:
            raise ValueError(f"{path}: JSON type mismatch")

    if isinstance(value, dict):
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, Mapping) or not isinstance(required, list):
            raise ValueError(f"{path}: object schema is invalid")
        if any(not isinstance(key, str) for key in value):
            raise ValueError(f"{path}: object key is invalid")
        if any(key not in value for key in required):
            raise ValueError(f"{path}: required property is missing")
        extras = set(value) - set(properties)
        if extras and schema.get("additionalProperties") is False:
            raise ValueError(f"{path}: additional property is forbidden")
        for key, child in value.items():
            if key in properties:
                _validate_research_schema_value(
                    child,
                    properties[key],
                    path=f"{path}.{key}",
                    depth=depth + 1,
                )
    elif isinstance(value, list):
        minimum = schema.get("minItems", 0)
        maximum = schema.get("maxItems", _RESEARCH_RUNTIME_OUTPUT_MAX_BYTES)
        if (
            isinstance(minimum, bool) or not isinstance(minimum, int)
            or isinstance(maximum, bool) or not isinstance(maximum, int)
            or not minimum <= len(value) <= maximum
        ):
            raise ValueError(f"{path}: array length is invalid")
        if schema.get("uniqueItems") is True:
            identities = [canonical_hash({"item": item}) for item in value]
            if len(identities) != len(set(identities)):
                raise ValueError(f"{path}: array items are not unique")
        if "items" in schema:
            for index, child in enumerate(value):
                _validate_research_schema_value(
                    child,
                    schema["items"],
                    path=f"{path}[{index}]",
                    depth=depth + 1,
                )
    elif isinstance(value, str):
        minimum = schema.get("minLength", 0)
        maximum = schema.get("maxLength", _RESEARCH_RUNTIME_OUTPUT_MAX_BYTES)
        if (
            isinstance(minimum, bool) or not isinstance(minimum, int)
            or isinstance(maximum, bool) or not isinstance(maximum, int)
            or not minimum <= len(value) <= maximum
        ):
            raise ValueError(f"{path}: string length is invalid")
        pattern = schema.get("pattern")
        if pattern is not None and (
            not isinstance(pattern, str) or re.search(pattern, value) is None
        ):
            raise ValueError(f"{path}: string pattern mismatch")

    if "minimum" in schema:
        minimum = schema["minimum"]
        if (
            not _is_finite_json_number(value)
            or isinstance(minimum, bool)
            or not isinstance(minimum, (int, float))
            or value < minimum
        ):
            raise ValueError(f"{path}: numeric minimum mismatch")


def _strict_json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if left is None or right is None:
        return left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return not isinstance(left, bool) and not isinstance(right, bool) and left == right
    return type(left) is type(right) and left == right


def _is_finite_json_number(value: Any) -> bool:
    """Treat arbitrary-precision JSON integers as finite without float coercion."""

    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


@dataclass(frozen=True, slots=True)
class TeamStep:
    role: str
    input_event: str
    output_schema: str
    tool_policy: str
    approval_policy: str

    def __post_init__(self) -> None:
        if self.role not in RESEARCH_AGENT_ROLES:
            raise ResearchError("research.invalid_agent_role", "agent role is not registered")


DEFAULT_TEAM = (
    TeamStep("research_lead", "research_lab.project.created", "research-plan/v1", "research_lab.policy.read_only", "none"),
    TeamStep("literature_researcher", "research_lab.plan.approved", "literature-evidence/v1", "research_lab.policy.deep_search", "policy"),
    TeamStep("protocol_planner", "research_lab.literature.verified", "research-protocol/v1", "research_lab.policy.no_external_write", "policy"),
    TeamStep("experiment_planner", "research_lab.protocol.frozen", "trial-matrix/v1", "research_lab.policy.no_external_write", "none"),
    TeamStep("training_operator", "research_lab.trials.queued", "job-attempt/v1", "research_lab.policy.compute", "always"),
    TeamStep("failure_diagnoser", "research_lab.attempt.failed", "failure-diagnosis/v1", "research_lab.policy.diagnostics", "none"),
    TeamStep("metrics_analyst", "research_lab.attempt.completed", "metric-analysis/v1", "research_lab.policy.read_only", "none"),
    TeamStep("evidence_reviewer", "research_lab.metrics.ready", "claim-decision/v1", "research_lab.policy.read_only", "policy"),
    TeamStep("paper_writer", "research_lab.claim.supported", "manuscript-section/v1", "research_lab.policy.no_external_write", "none"),
    TeamStep("memory_curator", "research_lab.receipt.completed", "memory-candidate/v1", "research_lab.policy.memory_candidate", "policy"),
)


@runtime_checkable
class GovernedOpenJiuwenRuntimePort(OpenJiuwenRuntimePort, Protocol):
    """Runtime surface whose resume transaction uniquely consumes Core authority."""

    def resume(
        self,
        runtime_request_id: str,
        checkpoint_ref: str,
        action_hash: str,
        *,
        approval_id: str,
        core_prepared_action: Mapping[str, Any],
    ) -> Any: ...

class ResearchRuntimeCoordinator:
    def __init__(self, runtime: GovernedOpenJiuwenRuntimePort, governance: "ResearchRuntimeGovernancePort") -> None:
        if not isinstance(runtime, GovernedOpenJiuwenRuntimePort):
            raise TypeError("runtime must implement GovernedOpenJiuwenRuntimePort")
        self.runtime = runtime
        if not isinstance(governance, ResearchRuntimeGovernancePort):
            raise TypeError("governance must implement ResearchRuntimeGovernancePort")
        self.governance = governance

    def health(self) -> Mapping[str, Any]:
        observed = dict(self.runtime.health())
        if observed.get("status") not in {"ready", "degraded", "unavailable"}:
            raise ResearchError("research.runtime_health_invalid", "runtime health must be explicit")
        if observed.get("status") == "ready" and (
            not observed.get("pinned_version")
            or observed.get("installed_version") != observed.get("pinned_version")
        ):
            raise ResearchError(
                "research.runtime_false_ready",
                "ready runtime must report the exact installed pinned version",
            )
        return observed

    def dispatch(self, request: RuntimeRequest, *, input_event: str) -> Mapping[str, Any]:
        matching = [step for step in DEFAULT_TEAM if step.input_event == input_event]
        if len(matching) != 1:
            raise ResearchError("research.workflow_event_unhandled", "event must map to exactly one team step")
        expected_schema_version = matching[0].output_schema
        expected_schema = RESEARCH_OUTPUT_SCHEMAS[expected_schema_version]
        request_schema = getattr(request, "expected_output_schema", None)
        request_schema_version = getattr(
            request, "expected_output_schema_version", None
        )
        if (
            request_schema_version != expected_schema_version
            or request_schema != expected_schema
        ):
            raise ResearchError(
                "research.runtime_output_schema_mismatch",
                "runtime request must bind the team step's expected structured output schema",
            )
        health = self.health()
        if health["status"] != "ready":
            result = {"state": "unavailable", "reason_code": "openjiuwen_runtime_unavailable", "input_event": input_event, "health": health}
            return {**result, "receipt_hash": canonical_hash(result)}
        receipt = self.runtime.start(request)
        if (
            receipt.runtime_request_id != request.runtime_request_id
            or receipt.provider != request.provider
            or receipt.model != request.model
            or receipt.output_schema_version != request_schema_version
            or receipt.expected_output_schema != request_schema
        ):
            raise ResearchError("research.runtime_receipt_mismatch", "runtime receipt must bind request, provider, model and expected structured output schema")
        if (
            receipt.state
            in {RuntimeState.COMPLETED, RuntimeState.RUNNING, RuntimeState.WAITING_APPROVAL}
            and receipt.upstream_version != health["pinned_version"]
        ):
            raise ResearchError("research.runtime_version_drift", "runtime receipt version differs from health pin")
        if not re.fullmatch(r"[0-9a-f]{64}", receipt.receipt_hash):
            raise ResearchError("research.runtime_receipt_invalid", "runtime receipt hash is invalid")
        verification = self.governance.verify_runtime_receipt(
            request=request,
            receipt=receipt,
            role=matching[0].role,
            expected_output_schema_version=expected_schema_version,
            expected_output_schema=expected_schema,
        )
        if verification.get("verified") is not True:
            raise ResearchError("research.runtime_receipt_unverified", "MIS Core did not verify the full runtime request/receipt binding")
        domain_receipt = None
        if receipt.state is RuntimeState.COMPLETED:
            if not receipt.output_ref:
                raise ResearchError("research.runtime_output_missing", "completed runtime must return a governed output reference")
            domain_receipt = self.governance.consume_runtime_output(request=request, role=matching[0].role, output_ref=receipt.output_ref, runtime_receipt_hash=receipt.receipt_hash)
            if domain_receipt.get("committed") is not True or not domain_receipt.get("outbox_receipt_hash"):
                raise ResearchError("research.runtime_output_uncommitted", "runtime output must drive an atomic domain write and outbox event")
        return {"state": receipt.state.value, "role": matching[0].role, "runtime_receipt_id": receipt.runtime_receipt_id, "checkpoint_ref": receipt.checkpoint_ref, "event_ids": list(receipt.event_ids), "approval_ids": list(receipt.approval_ids), "cost_usd": receipt.cost_usd, "domain_receipt": domain_receipt, "receipt_hash": receipt.receipt_hash}

    def dispatch_governed(
        self,
        *,
        runtime_request_id: str,
        input_event_id: str,
        input_ref: str,
        operation_request_hash: str,
        operation_idempotency_key: str,
        refs: CoreRefs,
    ) -> Mapping[str, Any]:
        """Start once, then recover only from Core's immutable dispatch snapshot."""

        reader = getattr(self.governance, "get_runtime_dispatch_recovery", None)
        if not callable(reader):
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "Core runtime dispatch recovery authority is unavailable",
            )
        recovery = dict(reader(
            runtime_request_id=runtime_request_id,
            input_event_id=input_event_id,
            input_ref=input_ref,
            operation_request_hash=operation_request_hash,
            operation_idempotency_key=operation_idempotency_key,
            refs=refs,
        ))
        mode = str(recovery.get("mode") or "")
        request = recovery.get("runtime_request")
        role = str(recovery.get("role") or "")
        if not isinstance(request, RuntimeRequest) or role not in RESEARCH_AGENT_ROLES:
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "Core returned an invalid dispatch request binding",
            )
        matching = [step for step in DEFAULT_TEAM if step.role == role]
        if len(matching) != 1:
            raise ResearchError(
                "research.runtime_dispatch_denied", "Core returned an invalid team role",
            )
        step = matching[0]
        schema = RESEARCH_OUTPUT_SCHEMAS[step.output_schema]
        if (
            request.runtime_request_id != runtime_request_id
            or request.input_ref != input_ref
            or request.expected_output_schema_version != step.output_schema
            or request.expected_output_schema != schema
        ):
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "Core dispatch request no longer binds the frozen team contract",
            )
        if mode == "first_use":
            health = self.health()
            if health["status"] != "ready":
                raise ResearchError(
                    "research.runtime_unavailable",
                    "OpenJiuwen runtime is not ready for governed dispatch",
                )
            authority = recovery.get("dispatch_authority")
            if not isinstance(authority, Mapping):
                raise ResearchError(
                    "research.runtime_dispatch_denied",
                    "Core dispatch authority is incomplete",
                )
            try:
                receipt = self.runtime.start(
                    request, core_dispatch_authority=dict(authority),
                )
            except TemplatePlatformError as exc:
                if exc.code is TemplateErrorCode.RUNTIME_UNAVAILABLE:
                    raise ResearchError(
                        "research.runtime_unavailable",
                        "OpenJiuwen runtime became unavailable before dispatch",
                    ) from exc
                raise
            recovery = dict(reader(
                runtime_request_id=runtime_request_id,
                input_event_id=input_event_id,
                input_ref=input_ref,
                operation_request_hash=operation_request_hash,
                operation_idempotency_key=operation_idempotency_key,
                refs=refs,
            ))
        elif mode == "reconcile":
            health = self.health()
            if health["status"] != "ready":
                raise ResearchError(
                    "research.runtime_unavailable",
                    "OpenJiuwen runtime is not ready for dispatch reconciliation",
                )
            receipt = self.runtime.reconcile(runtime_request_id)
        elif mode == "attested":
            health = None
            receipt = self.runtime.latest_receipt(runtime_request_id)
        else:
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "Core returned an invalid dispatch recovery mode",
            )
        if (
            receipt.runtime_request_id != runtime_request_id
            or receipt.provider != request.provider
            or receipt.model != request.model
            or receipt.output_schema_version != step.output_schema
            or receipt.expected_output_schema != schema
            or receipt.state not in {
                RuntimeState.STARTING, RuntimeState.UNCERTAIN,
                RuntimeState.RECONCILING, RuntimeState.RUNNING,
                RuntimeState.WAITING_APPROVAL, RuntimeState.INTERRUPTED,
                RuntimeState.COMPLETED, RuntimeState.FAILED,
                RuntimeState.CANCELLED, RuntimeState.DEGRADED,
            }
            or not re.fullmatch(r"[0-9a-f]{64}", receipt.receipt_hash)
        ):
            raise ResearchError(
                "research.runtime_receipt_mismatch",
                "runtime dispatch receipt changed its governed binding",
            )
        if (
            receipt.state in {
                RuntimeState.RUNNING, RuntimeState.WAITING_APPROVAL,
                RuntimeState.COMPLETED,
            }
            and health is not None
            and receipt.upstream_version != health["pinned_version"]
        ):
            raise ResearchError(
                "research.runtime_version_drift",
                "runtime dispatch receipt version differs from the health pin",
            )
        verification = self.governance.verify_runtime_receipt(
            request=request,
            receipt=receipt,
            role=role,
            expected_output_schema_version=step.output_schema,
            expected_output_schema=schema,
        )
        if verification.get("verified") is not True:
            raise ResearchError(
                "research.runtime_receipt_unverified",
                "MIS Core did not attest the runtime dispatch receipt",
            )
        domain_receipt = None
        if receipt.state is RuntimeState.COMPLETED:
            if not receipt.output_ref:
                raise ResearchError(
                    "research.runtime_output_missing",
                    "completed runtime dispatch lacks a governed output reference",
                )
            domain_receipt = self.governance.consume_runtime_output(
                request=request,
                role=role,
                output_ref=receipt.output_ref,
                runtime_receipt_hash=receipt.receipt_hash,
            )
        return {
            "state": receipt.state.value,
            "role": role,
            "runtime_request_id": runtime_request_id,
            "runtime_receipt_id": receipt.runtime_receipt_id,
            "checkpoint_ref": receipt.checkpoint_ref,
            "event_ids": list(receipt.event_ids),
            "approval_ids": list(receipt.approval_ids),
            "cost_usd": receipt.cost_usd,
            "authorization_receipt_hash": recovery.get(
                "authorization_receipt_hash"
            ),
            "verification_receipt_hash": verification.get("receipt_hash"),
            "domain_receipt": domain_receipt,
            "receipt_hash": receipt.receipt_hash,
            "recovery_mode": mode,
        }

    def preflight_dispatch(
        self, *, runtime_request_id: str, input_event_id: str, input_ref: str,
        operation_request_hash: str, operation_idempotency_key: str,
        refs: CoreRefs,
    ) -> None:
        reader = getattr(self.governance, "get_runtime_dispatch_recovery", None)
        if not callable(reader):
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "Core runtime dispatch recovery authority is unavailable",
            )
        recovery = dict(reader(
            runtime_request_id=runtime_request_id,
            input_event_id=input_event_id,
            input_ref=input_ref,
            operation_request_hash=operation_request_hash,
            operation_idempotency_key=operation_idempotency_key,
            refs=refs,
        ))
        if recovery.get("mode") != "attested" and self.health()["status"] != "ready":
            raise ResearchError(
                "research.runtime_unavailable",
                "OpenJiuwen runtime is not ready for governed dispatch",
            )

    def resume(
        self, runtime_request_id: str, checkpoint_ref: str, action_hash: str,
        *, refs: CoreRefs | None = None,
    ) -> Mapping[str, Any]:
        if refs is None:
            authority = self.governance.get_runtime_resume_authority(
                runtime_request_id=runtime_request_id,
                checkpoint_ref=checkpoint_ref,
                action_hash=action_hash,
            )
            recovery = {"mode": "first_use", **dict(authority)}
        else:
            recovery_reader = getattr(
                self.governance, "get_runtime_resume_recovery", None,
            )
            if not callable(recovery_reader):
                raise ResearchError(
                    "research.runtime_resume_denied",
                    "Core runtime resume recovery authority is unavailable",
                )
            recovery = dict(recovery_reader(
                runtime_request_id=runtime_request_id,
                checkpoint_ref=checkpoint_ref,
                action_hash=action_hash,
                refs=refs,
            ))
            authority = recovery
        mode = str(recovery.get("mode") or "")
        if mode == "attested":
            receipt = self.runtime.latest_receipt(runtime_request_id)
            approval_id = str(recovery.get("approval_id") or "")
            prepared_action = {"action_id": recovery.get("prepared_action_id")}
        elif mode == "reconcile":
            receipt = self.runtime.reconcile(runtime_request_id)
            approval_id = str(recovery.get("approval_id") or "")
            prepared_action = {"action_id": recovery.get("prepared_action_id")}
        elif mode == "first_use":
            prepared_action = authority.get("prepared_action")
            approval_id = str(authority.get("approval_id") or "")
        else:
            raise ResearchError(
                "research.runtime_resume_denied",
                "Core returned an invalid runtime resume recovery mode",
            )
        if mode != "first_use":
            if not approval_id or not prepared_action.get("action_id"):
                raise ResearchError(
                    "research.runtime_resume_denied",
                    "Core immutable resume recovery is incomplete",
                )
        else:
            action_status = (
                str(prepared_action.get("status") or "")
                if isinstance(prepared_action, Mapping) else ""
            )
            if (
                authority.get("decision") != "allow"
                or not approval_id
                or not isinstance(prepared_action, Mapping)
                or prepared_action.get("approval_id") != approval_id
                or prepared_action.get("action_type") != "template_runtime.resume"
                or prepared_action.get("target_resource") != runtime_request_id
                or prepared_action.get("action_hash") != action_hash
                or action_status not in (
                    {"approved", "consumed"} if refs is None else {"approved"}
                )
                or (
                    action_status == "consumed"
                    and prepared_action.get("provider_side_effect_id")
                    != f"runtime:{runtime_request_id}"
                )
                or not prepared_action.get("action_id")
            ):
                raise ResearchError(
                    "research.runtime_resume_denied",
                    "Core PreparedAction/Approval readback denied runtime resume",
                )
            receipt = self.runtime.resume(
                runtime_request_id,
                checkpoint_ref,
                action_hash,
                approval_id=approval_id,
                core_prepared_action=dict(prepared_action),
            )
        if (
            receipt.runtime_request_id != runtime_request_id
            or receipt.checkpoint_ref != checkpoint_ref
            or approval_id not in receipt.approval_ids
        ):
            raise ResearchError("research.runtime_resume_invalid", "resume receipt does not bind request and checkpoint")
        if receipt.state not in {
            RuntimeState.RESUMING, RuntimeState.UNCERTAIN,
            RuntimeState.RECONCILING, RuntimeState.RUNNING,
            RuntimeState.COMPLETED, RuntimeState.FAILED, RuntimeState.CANCELLED,
        }:
            raise ResearchError("research.runtime_resume_invalid", "resume returned an invalid state")
        verification_authority = (
            authority
            if mode == "first_use"
            else {
                "decision": "allow",
                "approval_id": approval_id,
                "prepared_action": {
                    "action_id": prepared_action["action_id"],
                },
            }
        )
        verification = self.governance.verify_resume_receipt(
            runtime_request_id=runtime_request_id,
            checkpoint_ref=checkpoint_ref,
            action_hash=action_hash,
            receipt=receipt,
            authority=verification_authority,
        )
        if verification.get("verified") is not True:
            raise ResearchError(
                "research.runtime_resume_unverified",
                "MIS Core did not verify the resumed runtime receipt",
            )
        if receipt.state is RuntimeState.COMPLETED and not receipt.output_ref:
            raise ResearchError("research.runtime_output_missing", "completed resumed runtime must return a governed output reference")
        return {
            "state": receipt.state.value,
            "runtime_receipt_id": receipt.runtime_receipt_id,
            "approval_id": approval_id,
            "prepared_action_id": prepared_action["action_id"],
            "verification_receipt_hash": verification.get("receipt_hash"),
            "receipt_hash": receipt.receipt_hash,
        }


@runtime_checkable
class ResearchRuntimeGovernancePort(Protocol):
    def verify_runtime_receipt(self, *, request: RuntimeRequest, receipt: Any, role: str, expected_output_schema_version: str, expected_output_schema: Mapping[str, Any]) -> Mapping[str, Any]: ...
    def consume_runtime_output(self, *, request: RuntimeRequest, role: str, output_ref: str, runtime_receipt_hash: str) -> Mapping[str, Any]: ...
    def get_runtime_resume_authority(self, *, runtime_request_id: str, checkpoint_ref: str, action_hash: str) -> Mapping[str, Any]: ...
    def get_runtime_resume_recovery(self, *, runtime_request_id: str, checkpoint_ref: str, action_hash: str, refs: CoreRefs) -> Mapping[str, Any]: ...
    def verify_resume_receipt(self, *, runtime_request_id: str, checkpoint_ref: str, action_hash: str, receipt: Any, authority: Mapping[str, Any]) -> Mapping[str, Any]: ...


@runtime_checkable
class CoreRuntimeDomainPort(Protocol):
    def verify_runtime_receipt_readback(self, *, request: RuntimeRequest, receipt: Mapping[str, Any], role: str, expected_output_schema_version: str, expected_output_schema: Mapping[str, Any], request_hash: str) -> Mapping[str, Any]: ...
    def read_runtime_output(self, *, output_ref: str, workspace_id: str, project_id: str, run_id: str) -> Mapping[str, Any]: ...
    def commit_runtime_domain_output_and_event(self, *, request: RuntimeRequest, role: str, output: Mapping[str, Any], runtime_receipt_hash: str, idempotency_key: str) -> Mapping[str, Any]: ...
    def read_runtime_resume_authority(self, *, runtime_request_id: str, checkpoint_ref: str, action_hash: str) -> Mapping[str, Any]: ...
    def read_runtime_resume_recovery(self, *, runtime_request_id: str, checkpoint_ref: str, action_hash: str, refs: CoreRefs) -> Mapping[str, Any]: ...
    def verify_runtime_resume_receipt_readback(self, *, runtime_request_id: str, checkpoint_ref: str, action_hash: str, receipt: Mapping[str, Any], approval_id: str, prepared_action_id: str) -> Mapping[str, Any]: ...


class CoreResearchRuntimeGovernance:
    """Concrete MIS Core adapter: governed runtime output atomically drives domain state."""

    def __init__(self, core: CoreRuntimeDomainPort, trust: CoreReceiptVerifier) -> None:
        if not isinstance(core, CoreRuntimeDomainPort):
            raise TypeError("core must implement CoreRuntimeDomainPort")
        self.core = core
        self.trust = trust

    def consume_runtime_output(self, *, request: RuntimeRequest, role: str, output_ref: str, runtime_receipt_hash: str) -> Mapping[str, Any]:
        output = dict(self.core.read_runtime_output(output_ref=output_ref, workspace_id=request.workspace_id, project_id=request.project_id, run_id=request.run_id))
        if (
            _artifact_identifier(output.get("artifact_id"))
            != _artifact_identifier(output_ref, require_prefix=True)
            or output.get("run_id") != request.run_id
            or output.get("sha256_verified") is not True
            or output.get("output_schema")
            != next(step.output_schema for step in DEFAULT_TEAM if step.role == role)
        ):
            raise ResearchError("research.runtime_output_readback_invalid", "runtime output Artifact does not bind Run, role and structured schema")
        key = "research_lab:runtime-output:" + canonical_hash({
            "runtime_request_id": request.runtime_request_id,
            "runtime_receipt_hash": runtime_receipt_hash,
        })
        receipt = require_core_receipt(self.core.commit_runtime_domain_output_and_event(request=request, role=role, output=output, runtime_receipt_hash=runtime_receipt_hash, idempotency_key=key), trust=self.trust, purpose="research.runtime-output-commit/v1", bindings={"idempotency_key": key, "run_id": request.run_id, "runtime_receipt_hash": runtime_receipt_hash, "output_ref": output_ref, "committed": True})
        if receipt.get("committed") is not True or receipt.get("idempotency_key") != key or receipt.get("run_id") != request.run_id or not re.fullmatch(r"[0-9a-f]{64}", str(receipt.get("outbox_receipt_hash") or "")):
            raise ResearchError("research.runtime_output_uncommitted", "Core did not atomically commit runtime output and outbox event")
        return receipt

    def get_runtime_dispatch_recovery(
        self, *, runtime_request_id: str, input_event_id: str,
        input_ref: str, operation_request_hash: str,
        operation_idempotency_key: str, refs: CoreRefs,
    ) -> Mapping[str, Any]:
        observed = dict(self.core.read_runtime_dispatch_recovery(
            runtime_request_id=runtime_request_id,
            input_event_id=input_event_id,
            input_ref=input_ref,
            operation_request_hash=operation_request_hash,
            operation_idempotency_key=operation_idempotency_key,
            refs=refs,
        ))
        mode = observed.get("mode")
        request = observed.get("runtime_request")
        if (
            mode not in {"first_use", "reconcile", "attested"}
            or not isinstance(request, RuntimeRequest)
            or request.runtime_request_id != runtime_request_id
            or request.input_ref != input_ref
            or not str(observed.get("role") or "")
            or (
                mode == "first_use"
                and not isinstance(observed.get("dispatch_authority"), Mapping)
            )
            or (
                mode in {"reconcile", "attested"}
                and re.fullmatch(
                    r"[0-9a-f]{64}",
                    str(observed.get("authorization_receipt_hash") or ""),
                ) is None
            )
        ):
            raise ResearchError(
                "research.runtime_dispatch_denied",
                "Core returned invalid runtime dispatch recovery authority",
            )
        return observed

    def get_runtime_resume_authority(self, *, runtime_request_id: str, checkpoint_ref: str, action_hash: str) -> Mapping[str, Any]:
        authority = dict(
            self.core.read_runtime_resume_authority(
                runtime_request_id=runtime_request_id,
                checkpoint_ref=checkpoint_ref,
                action_hash=action_hash,
            )
        )
        prepared_action = authority.get("prepared_action")
        approval_id = str(authority.get("approval_id") or "")
        action_status = (
            str(prepared_action.get("status") or "")
            if isinstance(prepared_action, Mapping) else ""
        )
        if (
            set(authority) != {"decision", "approval_id", "prepared_action"}
            or authority.get("decision") != "allow"
            or not approval_id
            or not isinstance(prepared_action, Mapping)
            or prepared_action.get("approval_id") != approval_id
            or prepared_action.get("action_type") != "template_runtime.resume"
            or prepared_action.get("target_resource") != runtime_request_id
            or prepared_action.get("action_hash") != action_hash
            or action_status not in {"approved", "consumed"}
            or (
                action_status == "consumed"
                and prepared_action.get("provider_side_effect_id")
                != f"runtime:{runtime_request_id}"
            )
            or not prepared_action.get("action_id")
        ):
            raise ResearchError(
                "research.runtime_resume_denied",
                "Core resume authority does not bind the current approved or consumed action",
            )
        return {
            "decision": "allow",
            "approval_id": approval_id,
            "prepared_action": dict(prepared_action),
        }

    def get_runtime_resume_recovery(
        self, *, runtime_request_id: str, checkpoint_ref: str,
        action_hash: str, refs: CoreRefs,
    ) -> Mapping[str, Any]:
        observed = dict(self.core.read_runtime_resume_recovery(
            runtime_request_id=runtime_request_id,
            checkpoint_ref=checkpoint_ref,
            action_hash=action_hash,
            refs=refs,
        ))
        if (
            observed.get("mode") not in {"first_use", "reconcile", "attested"}
            or (
                observed.get("mode") in {"reconcile", "attested"}
                and (
                    not observed.get("approval_id")
                    or not observed.get("prepared_action_id")
                    or re.fullmatch(
                        r"[0-9a-f]{64}",
                        str(observed.get("authorization_receipt_hash") or ""),
                    ) is None
                )
            )
        ):
            raise ResearchError(
                "research.runtime_resume_denied",
                "Core returned invalid runtime resume recovery authority",
            )
        return observed

    def verify_resume_receipt(self, *, runtime_request_id: str, checkpoint_ref: str, action_hash: str, receipt: Any, authority: Mapping[str, Any]) -> Mapping[str, Any]:
        prepared_action = authority.get("prepared_action")
        approval_id = str(authority.get("approval_id") or "")
        if not isinstance(prepared_action, Mapping) or not prepared_action.get("action_id") or not approval_id:
            raise ResearchError(
                "research.runtime_resume_unverified",
                "resume verification requires the exact authority given to the runtime",
            )
        prepared_action_id = str(prepared_action["action_id"])
        document = asdict(receipt)
        for field in ("state", "error_code"):
            value = document.get(field)
            document[field] = value.value if hasattr(value, "value") else value
        document_hash = canonical_hash(document)
        observed = self.core.verify_runtime_resume_receipt_readback(
            runtime_request_id=runtime_request_id,
            checkpoint_ref=checkpoint_ref,
            action_hash=action_hash,
            receipt=document,
            approval_id=approval_id,
            prepared_action_id=prepared_action_id,
        )
        verified = require_core_receipt(observed, trust=self.trust, purpose="research.runtime-resume-receipt/v1", bindings={"runtime_request_id": runtime_request_id, "checkpoint_ref": checkpoint_ref, "action_hash": action_hash, "runtime_receipt_hash": receipt.receipt_hash, "runtime_receipt_document_hash": document_hash, "approval_id": approval_id, "prepared_action_id": prepared_action_id, "state": document["state"], "output_ref": document.get("output_ref"), "verified": True})
        if receipt.state is RuntimeState.COMPLETED and (
            verified.get("output_committed") is not True
            or any(
                re.fullmatch(r"[0-9a-f]{64}", str(verified.get(field) or ""))
                is None
                for field in (
                    "outbox_receipt_hash",
                    "output_attestation_receipt_hash",
                    "runtime_output_commit_receipt_hash",
                )
            )
        ):
            raise ResearchError("research.runtime_output_uncommitted", "completed resumed runtime output must be atomically committed by Core")
        return verified
    def verify_runtime_receipt(self, *, request: RuntimeRequest, receipt: Any, role: str, expected_output_schema_version: str, expected_output_schema: Mapping[str, Any]) -> Mapping[str, Any]:
        request_document = asdict(request)
        request_hash = canonical_hash(request_document)
        receipt_document = asdict(receipt)
        for field in ("state", "error_code"):
            value = receipt_document.get(field)
            receipt_document[field] = value.value if hasattr(value, "value") else value
        receipt_document_hash = canonical_hash(receipt_document)
        expected_schema_hash = canonical_hash(expected_output_schema)
        observed = require_core_receipt(
            self.core.verify_runtime_receipt_readback(
                request=request,
                receipt=receipt_document,
                role=role,
                expected_output_schema_version=expected_output_schema_version,
                expected_output_schema=expected_output_schema,
                request_hash=request_hash,
            ),
            trust=self.trust,
            purpose="research.runtime-receipt/v1",
            bindings={
                "request_hash": request_hash,
                "runtime_receipt_hash": receipt.receipt_hash,
                "runtime_receipt_document_hash": receipt_document_hash,
                "runtime_request_id": request.runtime_request_id,
                "policy_hash": request.policy_hash,
                "input_ref": request.input_ref,
                "provider": request.provider,
                "model": request.model,
                "output_schema_version": expected_output_schema_version,
                "expected_output_schema_hash": expected_schema_hash,
                "verified": True,
            },
        )
        if (
            observed.get("verified") is not True
            or observed.get("request_hash") != request_hash
            or observed.get("runtime_receipt_hash") != receipt.receipt_hash
            or observed.get("runtime_request_id") != request.runtime_request_id
            or observed.get("policy_hash") != request.policy_hash
            or observed.get("input_ref") != request.input_ref
            or observed.get("provider") != request.provider
            or observed.get("model") != request.model
            or observed.get("output_schema_version") != expected_output_schema_version
            or observed.get("expected_output_schema_hash") != expected_schema_hash
            or not observed.get("audit_id")
        ):
            raise ResearchError("research.runtime_receipt_unverified", "MIS Core runtime receipt attestation is incomplete or mismatched")
        return observed


def _artifact_identifier(value: Any, *, require_prefix: bool = False) -> str:
    reference = str(value or "")
    has_prefix = reference.startswith("artifact:")
    if require_prefix and not has_prefix:
        raise ResearchError(
            "research.runtime_output_readback_invalid",
            "runtime output reference must use artifact:<id>",
        )
    artifact_id = reference.removeprefix("artifact:") if has_prefix else reference
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", artifact_id):
        raise ResearchError(
            "research.runtime_output_readback_invalid",
            "runtime output Artifact identifier is invalid",
        )
    return artifact_id


research_runtime_coordinator = ResearchRuntimeCoordinator
