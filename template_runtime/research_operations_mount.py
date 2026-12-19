"""Core-owned Research operations mounted by the shared server.

External execution and mutation handlers remain absent until their PreparedAction,
runtime and reconciliation authorities are composed. Mounted SQLite-only handlers
and bounded reads never accept workspace, task, project or run authority from
request bodies.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Callable, Mapping
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from typing import Any, Protocol, runtime_checkable

from templates.research_lab.contracts import CoreRefs, ResearchError
from templates.research_lab.budgets import BudgetGate, ResearchBudget
from templates.research_lab.exports import (
    bdci_evaluation_script,
    build_verified_bdci_submission_package,
)
from templates.research_lab.migrations import dry_run_legacy
from templates.research_lab.service import ResearchService
from templates.research_lab.trust import (
    CoreReceiptVerifier,
    reject_sensitive_text,
    require_core_receipt,
)
from templates.research_lab.literature_crossref import normalize_literature_query
from templates.research_lab.local_recovery import LocalExecutionRecoveryCoordinator
from template_runtime.contracts import canonical_json_sha256


_ATTEMPT_LOG_RESOURCE = re.compile(
    r"attempts/([A-Za-z0-9][A-Za-z0-9_.:-]{0,127})/logs"
)
_ATTEMPT_LOG_HISTORY_LIMIT = 256
_BUDGET_FIELDS = frozenset({
    "gpu_hours", "max_tokens", "model_cost_usd", "max_concurrency",
    "max_retries", "timeout_seconds", "approval_gpu_hour_threshold",
    "approval_cost_threshold_usd",
})
_USAGE_FIELDS = frozenset({"gpu_hours", "tokens", "cost_usd"})
_MAX_BUDGET_NUMBER = 10**15
_MEMORY_TYPES = frozenset({"artifact_summary", "agent_lesson", "decision", "risk", "failure_case", "sop"})
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_RESEARCH_MIGRATION_IDS = ("research_lab.migration.0_1_0_to_1_0_0",)
_LOWER_SHA256 = re.compile(r"[0-9a-f]{64}")


@runtime_checkable
class ResearchExecutionGatewayPort(Protocol):
    """Injected boundary for one idempotent, durably observable dispatch.

    ``dispatch_attempt_once`` is the only method permitted to cause the external
    side effect.  The implementation must bind the PreparedAction and Approval,
    use ``operation_request_hash`` as its idempotency authority, and durably
    record the exact readback before returning.  The lookup method is read-only:
    it must never dispatch, retry, signal, or otherwise mutate the executor.
    """

    def dispatch_attempt_once(
        self,
        *,
        refs: CoreRefs,
        operation_request_hash: str,
        idempotency_key: str,
        requested_at: str,
        attempt_id: str,
        prepared_action_id: str,
        approval_id: str,
    ) -> Mapping[str, Any]: ...

    def find_attempt_dispatch_by_request_hash(
        self, *, refs: CoreRefs, operation_request_hash: str,
    ) -> Mapping[str, Any] | None: ...

    def finalize_attempt_dispatch_once(
        self,
        *,
        refs: CoreRefs,
        operation_request_hash: str,
        staged_dispatch: Mapping[str, Any],
    ) -> Mapping[str, Any]: ...

    def find_committed_attempt_execution_by_request_hash(
        self, *, refs: CoreRefs, operation_request_hash: str,
    ) -> Mapping[str, Any] | None: ...


def _committed_at() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class _BudgetEvaluateUseCase:
    """Pure policy evaluation with only its governed operation receipt persisted."""

    timeout_seconds = 5
    transaction_mode = "sqlite"

    def preflight(
        self, *, request: Mapping[str, Any], refs: CoreRefs, request_hash: str,
    ) -> None:
        self._evaluate(request)

    def execute_once(
        self, *, request: Mapping[str, Any], refs: CoreRefs, request_hash: str,
    ) -> Mapping[str, Any]:
        return {
            **self._evaluate(request),
            "committed_at": _committed_at(),
        }

    def reconcile(
        self, *, request: Mapping[str, Any], refs: CoreRefs, request_hash: str,
    ) -> Mapping[str, Any]:
        return self.execute_once(request=request, refs=refs, request_hash=request_hash)

    @staticmethod
    def _evaluate(request: Mapping[str, Any]) -> Mapping[str, Any]:
        body = dict(request.get("body") or {})
        allowed = {
            "idempotency_key", "requested_at", "budget", "consumed", "request", "stage",
        }
        if set(body) != allowed:
            raise ResearchError(
                "research.invalid_budget_request",
                "budget evaluation requires only the frozen v1 request fields",
            )
        budget_data = _bounded_numbers(
            body.get("budget"), expected=_BUDGET_FIELDS, label="budget",
        )
        consumed = _bounded_numbers(
            body.get("consumed"), expected=_USAGE_FIELDS, label="consumed",
        )
        requested = _bounded_numbers(
            body.get("request"), expected=_USAGE_FIELDS, label="request",
        )
        integer_fields = (
            "max_tokens", "max_concurrency", "max_retries", "timeout_seconds",
        )
        if any(not isinstance(budget_data[field], int) for field in integer_fields):
            raise ResearchError(
                "research.invalid_budget_request",
                "budget integer fields must be exact integers",
            )
        if any(not isinstance(values["tokens"], int) for values in (consumed, requested)):
            raise ResearchError(
                "research.invalid_budget_request",
                "consumed.tokens and request.tokens must be exact integers",
            )
        idempotency_key = str(body.get("idempotency_key") or "")
        requested_at = str(body.get("requested_at") or "")
        if (
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", idempotency_key) is None
            or not _is_aware_timestamp(requested_at)
        ):
            raise ResearchError(
                "research.invalid_budget_request",
                "budget evaluation requires bounded idempotency_key and timezone-aware requested_at",
            )
        budget = ResearchBudget(
            token_budget=int(budget_data.pop("max_tokens")), **budget_data,
        )
        return BudgetGate.evaluate(
            budget=budget,
            consumed=consumed,
            request=requested,
            stage=str(body["stage"]),
        )


class _AttemptStartUseCase:
    """Reserve one governed Attempt without starting an executor process."""

    timeout_seconds = 5
    transaction_mode = "sqlite"

    def __init__(self, service: ResearchService) -> None:
        self.service = service

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        saved = self.service.start_job_attempt(refs=refs, **values)
        return {
            "job_attempt_id": saved["job_attempt_id"],
            "trial_id": saved["trial_id"],
            "attempt_number": saved["attempt_number"],
            "executor": saved["executor"],
            "compute_target_id": saved["compute_target_id"],
            "state": saved["state"],
            "version": saved["version"],
            "admission_receipt_hash": saved["admission_receipt_hash"],
            "executor_started": False,
            "committed_at": _committed_at(),
        }

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        return self.execute_once(request=request, refs=refs, request_hash=request_hash)

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, str]:
        body = dict(request.get("body") or {})
        if set(body) != {
            "idempotency_key", "requested_at", "trial_id", "executor",
            "compute_target_id",
        }:
            raise ResearchError(
                "research.invalid_attempt_start_request",
                "attempt start requires only the frozen v1 request fields",
            )
        _require_operation_metadata(body, label="attempt start")
        for field in ("trial_id", "compute_target_id"):
            if re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", str(body[field]),
            ) is None:
                raise ResearchError(
                    "research.invalid_attempt_start_request", f"{field} is invalid",
                )
        executor = str(body["executor"])
        if executor != "local":
            raise ResearchError(
                "research.invalid_attempt_start_request",
                "attempt reservation currently permits the local executor only",
            )
        return {
            "trial_id": str(body["trial_id"]),
            "executor": executor,
            "compute_target_id": str(body["compute_target_id"]),
            "idempotency_key": str(body["idempotency_key"]),
        }


class _AttemptExecuteUseCase:
    """Dispatch one governed Attempt through an injected execution gateway.

    The request cannot carry commands, environment, executor configuration, or
    target selection.  Those values are derived by the trusted gateway from the
    Core-owned Attempt.  Reconciliation and all validation hooks only read the
    gateway's immutable dispatch record; they never repeat the side effect.
    """

    # One production path can perform POST + exact readback and a recovery can
    # perform GET + one strictly idempotent POST. Each transport call is capped
    # at 15 seconds, so 45 seconds is an honest end-to-end handler bound while
    # retaining the Core owner's required 30-second safety margin.
    timeout_seconds = 45
    transaction_mode = "external"
    _STAGE_FIELDS = frozenset({
        "schema_version", "operation_request_hash", "workspace_id",
        "project_id", "task_id", "plan_id", "run_id", "actor_id",
        "idempotency_key", "requested_at", "attempt_id",
        "prepared_action_id", "approval_id", "dispatch_id", "execution_id",
        "executor", "compute_target_id", "dispatch_state", "dispatched_at",
        "authorization_receipt_hash", "dispatch_receipt_hash",
        "execution_dispatch_receipt", "audit_id", "authority",
        "durably_observed", "external_side_effects_performed",
    })
    _CORE_STAGE_FIELDS = frozenset({
        "attempt_id", "dispatch_id", "execution_id", "executor",
        "compute_target_id", "dispatch_state", "prepared_action_id",
        "approval_id", "authorization_receipt_hash",
        "execution_dispatch_receipt_hash", "execution_dispatch_receipt",
        "execution_gateway_audit_id", "execution_gateway_authority",
        "dispatch_durably_observed", "external_side_effects_performed",
        "dispatched_at",
    })

    def __init__(self, gateway: ResearchExecutionGatewayPort) -> None:
        if not isinstance(gateway, ResearchExecutionGatewayPort):
            raise TypeError(
                "attempt execute requires a complete ResearchExecutionGatewayPort"
            )
        self.gateway = gateway

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        dispatched = self._stage_result(
            self.gateway.dispatch_attempt_once(
                refs=refs,
                operation_request_hash=request_hash,
                **values,
            ),
            refs=refs,
            request_hash=request_hash,
            values=values,
        )
        # A dispatch is not a usable success until the gateway can read back its
        # immutable idempotency record.  Failure here leaves Core uncertain so a
        # later reconcile can observe, but never repeat, the original effect.
        exact = self._readback(
            refs=refs, request_hash=request_hash, values=values,
            missing_code="research.attempt_execute_readback_invalid",
            missing_message="execution dispatch is absent from gateway readback",
        )
        if dict(dispatched) != dict(exact):
            raise ResearchError(
                "research.attempt_execute_readback_invalid",
                "execution dispatch changed before exact gateway readback",
            )
        return exact

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        recover = getattr(self.gateway, "recover_attempt_dispatch_once", None)
        if recover is not None:
            observed = recover(
                refs=refs,
                operation_request_hash=request_hash,
                **values,
            )
            return self._stage_result(
                observed, refs=refs, request_hash=request_hash, values=values,
            )
        return self._readback(
            refs=refs, request_hash=request_hash, values=values,
            missing_code="research.attempt_execute_reconcile_required",
            missing_message=(
                "gateway has no durable dispatch for this request; execution "
                "was not repeated"
            ),
        )

    def validate_staged_result(
        self, *, request, refs, request_hash, staged_result,
    ) -> Mapping[str, Any]:
        values = self._inputs(request)
        exact = self._readback(
            refs=refs, request_hash=request_hash, values=values,
            missing_code="research.attempt_execute_readback_invalid",
            missing_message="staged execution dispatch is absent from gateway readback",
        )
        if dict(staged_result) != dict(exact):
            raise ResearchError(
                "research.attempt_execute_readback_invalid",
                "staged execution dispatch changed from exact gateway readback",
            )
        return exact

    def finalize_sqlite(
        self, *, request, refs, request_hash, staged_result,
    ) -> Mapping[str, Any]:
        exact_stage = json.loads(json.dumps(
            staged_result, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ))
        if set(exact_stage) != self._CORE_STAGE_FIELDS:
            raise ResearchError(
                "research.attempt_execute_readback_invalid",
                "durable execution stage changed before Core finalization",
            )
        committed = self.gateway.finalize_attempt_dispatch_once(
            refs=refs,
            operation_request_hash=request_hash,
            staged_dispatch=exact_stage,
        )
        return self._committed_result(
            committed,
            refs=refs,
            request_hash=request_hash,
            values=self._inputs(request),
            staged_result=exact_stage,
        )

    def verify_committed_replay(
        self, *, request, refs, request_hash, staged_result, committed_result,
    ) -> bool:
        values = self._inputs(request)
        exact_stage = json.loads(json.dumps(
            staged_result, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ))
        if set(exact_stage) != self._CORE_STAGE_FIELDS:
            raise ResearchError(
                "research.attempt_execute_readback_invalid",
                "committed execution stage changed from the Core ledger",
            )
        observed = self.gateway.find_committed_attempt_execution_by_request_hash(
            refs=refs,
            operation_request_hash=request_hash,
        )
        if observed is None:
            raise ResearchError(
                "research.attempt_execute_core_readback_invalid",
                "committed attempt execution is absent from Core readback",
            )
        exact = dict(self._committed_result(
            observed,
            refs=refs,
            request_hash=request_hash,
            values=values,
            staged_result=exact_stage,
        ))
        expected = {
            **exact,
            "operation": "attempts/execute",
            "request_hash": request_hash,
            "run_id": refs.run_id,
            "committed": True,
        }
        if dict(committed_result) != expected:
            raise ResearchError(
                "research.attempt_execute_readback_invalid",
                "committed execution dispatch changed from exact gateway readback",
            )
        return True

    def _readback(
        self,
        *,
        refs: CoreRefs,
        request_hash: str,
        values: Mapping[str, str],
        missing_code: str,
        missing_message: str,
    ) -> Mapping[str, Any]:
        observed = self.gateway.find_attempt_dispatch_by_request_hash(
            refs=refs,
            operation_request_hash=request_hash,
        )
        if observed is None:
            raise ResearchError(missing_code, missing_message)
        return self._stage_result(
            observed,
            refs=refs,
            request_hash=request_hash,
            values=values,
        )

    @classmethod
    def _stage_result(
        cls,
        observed: Mapping[str, Any],
        *,
        refs: CoreRefs,
        request_hash: str,
        values: Mapping[str, str],
    ) -> Mapping[str, Any]:
        readback = dict(observed)
        dispatch_id = str(readback.get("dispatch_id") or "")
        execution_id = str(readback.get("execution_id") or "")
        executor = str(readback.get("executor") or "")
        compute_target_id = str(readback.get("compute_target_id") or "")
        dispatched_at = str(readback.get("dispatched_at") or "")
        dispatch_receipt = readback.get("execution_dispatch_receipt")
        if (
            set(readback) != cls._STAGE_FIELDS
            or readback.get("schema_version")
            != "research-execution-dispatch/v1"
            or readback.get("operation_request_hash") != request_hash
            or readback.get("workspace_id") != refs.workspace_id
            or readback.get("project_id") != refs.project_id
            or readback.get("task_id") != refs.task_id
            or readback.get("plan_id") != refs.plan_id
            or readback.get("run_id") != refs.run_id
            or readback.get("actor_id") != refs.actor_id
            or any(
                readback.get(field) != values[field]
                for field in (
                    "idempotency_key", "requested_at", "attempt_id",
                    "prepared_action_id", "approval_id",
                )
            )
            or any(
                _SAFE_ID.fullmatch(item) is None
                for item in (
                    dispatch_id, execution_id, executor, compute_target_id,
                )
            )
            or readback.get("dispatch_state") != "accepted"
            or not _is_aware_timestamp(dispatched_at)
            or any(
                _LOWER_SHA256.fullmatch(str(readback.get(field) or "")) is None
                for field in (
                    "authorization_receipt_hash", "dispatch_receipt_hash",
                )
            )
            or not isinstance(dispatch_receipt, Mapping)
            or set(dispatch_receipt) != {"payload", "proof", "receipt_hash"}
            or dispatch_receipt.get("receipt_hash")
            != readback.get("dispatch_receipt_hash")
            or _SAFE_ID.fullmatch(str(readback.get("audit_id") or "")) is None
            or readback.get("authority") != "research_execution_gateway"
            or readback.get("durably_observed") is not True
            or readback.get("external_side_effects_performed") is not True
        ):
            raise ResearchError(
                "research.attempt_execute_readback_invalid",
                "execution gateway did not return an exact durable dispatch readback",
            )
        return {
            "attempt_id": values["attempt_id"],
            "dispatch_id": dispatch_id,
            "execution_id": execution_id,
            "executor": executor,
            "compute_target_id": compute_target_id,
            "dispatch_state": "accepted",
            "prepared_action_id": values["prepared_action_id"],
            "approval_id": values["approval_id"],
            "authorization_receipt_hash": readback[
                "authorization_receipt_hash"
            ],
            "execution_dispatch_receipt_hash": readback[
                "dispatch_receipt_hash"
            ],
            # The complete signed envelope is part of the durable safe stage.
            # Only Core verifies and consumes it; the public committed result
            # below deliberately exposes its hash rather than this document.
            "execution_dispatch_receipt": json.loads(
                json.dumps(
                    dispatch_receipt,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
            ),
            "execution_gateway_audit_id": readback["audit_id"],
            "execution_gateway_authority": readback["authority"],
            "dispatch_durably_observed": True,
            "external_side_effects_performed": True,
            "dispatched_at": dispatched_at,
        }

    @staticmethod
    def _committed_result(
        observed: Mapping[str, Any],
        *,
        refs: CoreRefs,
        request_hash: str,
        values: Mapping[str, str],
        staged_result: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        committed = dict(observed)
        expected_fields = {
            "schema_version", "operation_request_hash", "workspace_id",
            "project_id", "task_id", "plan_id", "run_id", "actor_id",
            "idempotency_key", "requested_at", "attempt_id",
            "prepared_action_id", "approval_id", "dispatch_id", "execution_id",
            "executor", "compute_target_id", "attempt_state", "attempt_version",
            "dispatch_receipt_hash", "authorization_receipt_hash",
            "execution_receipt_hash", "domain_transition_committed", "audit_id",
            "authority", "committed", "committed_at",
            "external_side_effects_performed",
        }
        attempt_version = committed.get("attempt_version")
        committed_at = str(committed.get("committed_at") or "")
        exact_bindings = {
            "operation_request_hash": request_hash,
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "plan_id": refs.plan_id,
            "run_id": refs.run_id,
            "actor_id": refs.actor_id,
            **{
                field: values[field]
                for field in (
                    "idempotency_key", "requested_at", "attempt_id",
                    "prepared_action_id", "approval_id",
                )
            },
            **{
                field: staged_result[field]
                for field in (
                    "dispatch_id", "execution_id", "executor",
                    "compute_target_id",
                )
            },
            "dispatch_receipt_hash": staged_result[
                "execution_dispatch_receipt_hash"
            ],
            "authorization_receipt_hash": staged_result[
                "authorization_receipt_hash"
            ],
        }
        if (
            set(committed) != expected_fields
            or committed.get("schema_version")
            != "research-attempt-execution-commit/v1"
            or any(
                committed.get(field) != value
                for field, value in exact_bindings.items()
            )
            or committed.get("attempt_state") != "running"
            or isinstance(attempt_version, bool)
            or not isinstance(attempt_version, int)
            or attempt_version < 1
            or any(
                _LOWER_SHA256.fullmatch(str(committed.get(field) or "")) is None
                for field in (
                    "dispatch_receipt_hash", "authorization_receipt_hash",
                    "execution_receipt_hash",
                )
            )
            or committed.get("domain_transition_committed") is not True
            or _SAFE_ID.fullmatch(str(committed.get("audit_id") or "")) is None
            or committed.get("authority") != "mis_core"
            or committed.get("committed") is not True
            or not _is_aware_timestamp(committed_at)
            or committed.get("external_side_effects_performed") is not True
        ):
            raise ResearchError(
                "research.attempt_execute_core_readback_invalid",
                "attempt execute lacks an exact Core-authoritative domain transition",
            )
        return {
            **{
                field: staged_result[field]
                for field in (
                    "attempt_id", "dispatch_id", "execution_id", "executor",
                    "compute_target_id", "dispatch_state",
                    "prepared_action_id", "approval_id",
                    "execution_dispatch_receipt_hash",
                    "execution_gateway_audit_id",
                    "execution_gateway_authority",
                )
            },
            "attempt_state": "running",
            "attempt_version": attempt_version,
            "authorization_receipt_hash": committed[
                "authorization_receipt_hash"
            ],
            "execution_receipt_hash": committed["execution_receipt_hash"],
            "core_execution_audit_id": committed["audit_id"],
            "domain_transition_committed": True,
            "execution_completion_claimed": False,
            "external_side_effects_performed": True,
            "committed_at": committed_at,
        }

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, str]:
        body = dict(request.get("body") or {})
        expected = {
            "idempotency_key", "requested_at", "attempt_id",
            "prepared_action_id", "approval_id",
        }
        if set(body) != expected:
            raise ResearchError(
                "research.invalid_attempt_execute_request",
                "attempt execute requires only the frozen v1 request fields",
            )
        _require_operation_metadata(body, label="attempt execute")
        for field in ("attempt_id", "prepared_action_id", "approval_id"):
            if _SAFE_ID.fullmatch(str(body.get(field) or "")) is None:
                raise ResearchError(
                    "research.invalid_attempt_execute_request",
                    f"{field} is invalid",
                )
        return {
            field: str(body[field])
            for field in (
                "idempotency_key", "requested_at", "attempt_id",
                "prepared_action_id", "approval_id",
            )
        }


class _AttemptReconcileUseCase:
    """Reconcile one expired local Attempt without replaying or signalling."""

    timeout_seconds = 5
    transaction_mode = "sqlite"

    def __init__(self, authority: Any) -> None:
        self.authority = authority

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        candidate = self.authority.get_expired_local_execution_for_attempt(
            refs=refs, attempt_id=values["attempt_id"],
        )
        result = dict(
            LocalExecutionRecoveryCoordinator(self.authority).reconcile_once(
                candidate,
            )
        )
        if (
            result.get("execution_id") != candidate.get("execution_id")
            or result.get("observed_version") != candidate.get("version")
            or result.get("decision") not in {
                "quarantined", "identity_reclaimed", "deferred",
            }
            or not str(result.get("observation_id") or "")
        ):
            raise ResearchError(
                "research.local_execution_recovery_invalid",
                "local recovery returned an invalid bounded result",
            )
        return {
            **result,
            "attempt_id": values["attempt_id"],
            "executor": "local",
            "supervision_deferred": (
                result["decision"] == "identity_reclaimed"
            ),
            "processes_started": 0,
            "signals_sent": 0,
            "external_side_effects_performed": False,
            "committed_at": _committed_at(),
        }

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        return self.execute_once(
            request=request, refs=refs, request_hash=request_hash,
        )

    def verify_committed_replay(
        self, *, request, refs, request_hash, staged_result, committed_result,
    ) -> bool:
        values = self._inputs(request)
        execution_id = str(committed_result.get("execution_id") or "")
        observation_id = str(committed_result.get("observation_id") or "")
        observation = self.authority.get_local_recovery_observation(
            refs=refs, execution_id=execution_id,
            observation_id=observation_id,
        )
        if (
            observation is None
            or committed_result.get("attempt_id") != values["attempt_id"]
            or committed_result.get("executor") != "local"
            or committed_result.get("observed_version")
            != observation.get("observed_version")
            or committed_result.get("probe_outcome")
            != observation.get("probe_outcome")
            or committed_result.get("decision") != observation.get("decision")
            or committed_result.get("detail_code")
            != observation.get("detail_code")
            or committed_result.get("processes_started") != 0
            or committed_result.get("signals_sent") != 0
            or committed_result.get("external_side_effects_performed") is not False
            or committed_result.get("supervision_deferred")
            is not (observation.get("decision") == "identity_reclaimed")
        ):
            raise ResearchError(
                "research.local_execution_recovery_invalid",
                "committed local recovery no longer binds its Core observation",
            )
        return True

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, str]:
        body = dict(request.get("body") or {})
        if set(body) != {"idempotency_key", "requested_at", "attempt_id"}:
            raise ResearchError(
                "research.invalid_attempt_reconcile_request",
                "attempt reconcile requires only the frozen local v1 fields",
            )
        _require_operation_metadata(body, label="attempt reconcile")
        attempt_id = str(body.get("attempt_id") or "")
        if _SAFE_ID.fullmatch(attempt_id) is None:
            raise ResearchError(
                "research.invalid_attempt_reconcile_request",
                "attempt reconcile requires a bounded attempt id",
            )
        return {"attempt_id": attempt_id}


class _RuntimeResumeUseCase:
    """Resume or reconcile one Core-scoped runtime request exactly once."""

    timeout_seconds = 30
    transaction_mode = "external"

    def __init__(self, coordinator: Any) -> None:
        if not callable(getattr(coordinator, "resume", None)):
            raise TypeError("runtime resume requires a complete coordinator")
        self.coordinator = coordinator

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        return self._execute(request=request, refs=refs)

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        # The coordinator selects immutable replay or reconcile-only from Core's
        # consumed authorization snapshot.  It never repeats provider.resume.
        return self._execute(request=request, refs=refs)

    def _execute(self, *, request, refs) -> Mapping[str, Any]:
        values = self._inputs(request)
        result = dict(self.coordinator.resume(
            values["runtime_request_id"], values["checkpoint_ref"],
            values["action_hash"], refs=refs,
        ))
        state = str(result.get("state") or "")
        if (
            state not in {
                "resuming", "uncertain", "reconciling", "running",
                "completed", "failed", "cancelled",
            }
            or _SAFE_ID.fullmatch(str(result.get("runtime_receipt_id") or ""))
            is None
            or _SAFE_ID.fullmatch(str(result.get("approval_id") or "")) is None
            or _SAFE_ID.fullmatch(str(result.get("prepared_action_id") or ""))
            is None
            or any(
                _LOWER_SHA256.fullmatch(str(result.get(field) or "")) is None
                for field in ("verification_receipt_hash", "receipt_hash")
            )
        ):
            raise ResearchError(
                "research.runtime_resume_invalid",
                "runtime resume coordinator returned an invalid governed result",
            )
        reconcile_required = state in {
            "resuming", "uncertain", "reconciling", "running",
        }
        return {
            **result,
            "runtime_receipt_verified": True,
            "runtime_acceptance_verified": state in {
                "running", "completed", "failed", "cancelled",
            },
            "completion_claimed": state == "completed",
            "reconcile_required": reconcile_required,
            "next_reconcile_idempotency_key": (
                "runtime-reconcile:" + canonical_json_sha256({
                    "previous_idempotency_key": values["idempotency_key"],
                    "runtime_request_id": values["runtime_request_id"],
                    "runtime_receipt_id": result["runtime_receipt_id"],
                    "runtime_receipt_hash": result["receipt_hash"],
                })[:48]
                if reconcile_required else None
            ),
            "provider_resume_repeated": False,
            "committed_at": _committed_at(),
        }

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, str]:
        body = dict(request.get("body") or {})
        expected = {
            "idempotency_key", "requested_at", "runtime_request_id",
            "checkpoint_ref", "action_hash",
        }
        if set(body) != expected:
            raise ResearchError(
                "research.invalid_runtime_resume_request",
                "runtime resume accepts only the frozen v1 request fields",
            )
        _require_operation_metadata(body, label="runtime resume")
        for field in ("runtime_request_id", "checkpoint_ref"):
            if _SAFE_ID.fullmatch(str(body.get(field) or "")) is None:
                raise ResearchError(
                    "research.invalid_runtime_resume_request",
                    f"runtime resume {field} is invalid",
                )
        if _LOWER_SHA256.fullmatch(str(body.get("action_hash") or "")) is None:
            raise ResearchError(
                "research.invalid_runtime_resume_request",
                "runtime resume action_hash must be lowercase sha256",
            )
        return {field: str(body[field]) for field in expected}


class _RuntimeDispatchUseCase:
    """Start once and reconcile by immutable Core continuation keys."""

    timeout_seconds = 30
    transaction_mode = "external"

    def __init__(self, coordinator: Any) -> None:
        if not callable(getattr(coordinator, "dispatch_governed", None)):
            raise TypeError("runtime dispatch requires a governed coordinator")
        self.coordinator = coordinator

    def preflight(self, *, request, refs, request_hash) -> None:
        values = self._inputs(request)
        preflight = getattr(self.coordinator, "preflight_dispatch", None)
        if callable(preflight):
            preflight(
                runtime_request_id=values["runtime_request_id"],
                input_event_id=values["input_event_id"],
                input_ref=values["input_ref"],
                operation_request_hash=request_hash,
                operation_idempotency_key=values["idempotency_key"],
                refs=refs,
            )
            return
        health = dict(self.coordinator.health())
        if health.get("status") != "ready":
            raise ResearchError(
                "research.runtime_unavailable",
                "OpenJiuwen runtime is not ready for governed dispatch",
            )

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        return self._execute(request=request, refs=refs, request_hash=request_hash)

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        return self._execute(request=request, refs=refs, request_hash=request_hash)

    def _execute(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        result = dict(self.coordinator.dispatch_governed(
            runtime_request_id=values["runtime_request_id"],
            input_event_id=values["input_event_id"],
            input_ref=values["input_ref"],
            operation_request_hash=request_hash,
            operation_idempotency_key=values["idempotency_key"],
            refs=refs,
        ))
        state = str(result.get("state") or "")
        lifecycle = {
            "starting", "uncertain", "reconciling", "running",
            "waiting_approval", "interrupted", "completed", "failed",
            "cancelled", "degraded",
        }
        if (
            state not in lifecycle
            or result.get("runtime_request_id") != values["runtime_request_id"]
            or _SAFE_ID.fullmatch(str(result.get("runtime_receipt_id") or ""))
            is None
            or _SAFE_ID.fullmatch(str(result.get("role") or "")) is None
            or any(
                _LOWER_SHA256.fullmatch(str(result.get(field) or "")) is None
                for field in ("authorization_receipt_hash", "verification_receipt_hash", "receipt_hash")
            )
        ):
            raise ResearchError(
                "research.runtime_dispatch_invalid",
                "runtime dispatch coordinator returned an invalid governed result",
            )
        reconcile_required = state in {
            "starting", "uncertain", "reconciling", "running",
            "waiting_approval", "interrupted", "degraded",
        }
        domain_receipt = result.get("domain_receipt")
        if state == "completed" and (
            not isinstance(domain_receipt, Mapping)
            or domain_receipt.get("committed") is not True
            or _LOWER_SHA256.fullmatch(
                str(domain_receipt.get("outbox_receipt_hash") or "")
            ) is None
        ):
            raise ResearchError(
                "research.runtime_output_uncommitted",
                "completed runtime dispatch lacks committed Core output proof",
            )
        next_key = (
            "runtime-dispatch-reconcile:" + canonical_json_sha256({
                "previous_idempotency_key": values["idempotency_key"],
                "runtime_request_id": values["runtime_request_id"],
                "runtime_receipt_id": result["runtime_receipt_id"],
                "runtime_receipt_hash": result["receipt_hash"],
            })[:48]
            if reconcile_required else None
        )
        return {
            **result,
            "runtime_receipt_verified": True,
            "runtime_acceptance_verified": state in {
                "running", "waiting_approval", "completed", "failed", "cancelled",
            },
            "completion_claimed": state == "completed",
            "reconcile_required": reconcile_required,
            "next_reconcile_idempotency_key": next_key,
            "provider_start_repeated": False,
            "committed_at": _committed_at(),
        }

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, str]:
        body = dict(request.get("body") or {})
        expected = {
            "idempotency_key", "requested_at", "runtime_request_id",
            "input_event_id", "input_ref",
        }
        if set(body) != expected:
            raise ResearchError(
                "research.invalid_runtime_dispatch_request",
                "runtime dispatch accepts only the frozen v1 request fields",
            )
        _require_operation_metadata(body, label="runtime dispatch")
        for field in ("runtime_request_id", "input_event_id", "input_ref"):
            if _SAFE_ID.fullmatch(str(body.get(field) or "")) is None:
                raise ResearchError(
                    "research.invalid_runtime_dispatch_request",
                    f"runtime dispatch {field} is invalid",
                )
        if not str(body["input_ref"]).startswith("artifact:"):
            raise ResearchError(
                "research.invalid_runtime_dispatch_request",
                "runtime dispatch input_ref must be an Artifact reference",
            )
        return {field: str(body[field]) for field in expected}


class _AttemptCancelUseCase:
    """Record one approved Local cancel intent without dispatching a signal."""

    timeout_seconds = 5
    transaction_mode = "sqlite"

    def __init__(self, authority: Any) -> None:
        self.authority = authority

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        result = self.authority.authorize_and_request_local_execution_cancel(
            refs=refs,
            attempt_id=values["attempt_id"],
            prepared_action_id=values["prepared_action_id"],
            approval_id=values["approval_id"],
        )
        execution = dict(result["execution"])
        authorization = dict(result["authorization"])
        return {
            "attempt_id": values["attempt_id"],
            "execution_id": execution["execution_id"],
            "execution_state": execution["state"],
            "execution_version": execution["version"],
            "cancel_request_hash": result["cancel_request_hash"],
            "authorization_receipt_hash": authorization["receipt_hash"],
            "prepared_action_id": values["prepared_action_id"],
            "approval_id": values["approval_id"],
            "cancel_intent_recorded": True,
            "attempt_state_changed": False,
            "cancellation_confirmed": False,
            "signal_dispatch_deferred": True,
            "signals_sent": 0,
            "processes_started": 0,
            "external_side_effects_performed": False,
            "committed_at": _committed_at(),
        }

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        return self.execute_once(
            request=request, refs=refs, request_hash=request_hash,
        )

    def verify_committed_replay(
        self, *, request, refs, request_hash, staged_result, committed_result,
    ) -> bool:
        values = self._inputs(request)
        self.authority.verify_local_execution_cancel_intent(
            refs=refs,
            attempt_id=values["attempt_id"],
            execution_id=str(committed_result.get("execution_id") or ""),
            intent_version=committed_result.get("execution_version"),
            cancel_request_hash=str(
                committed_result.get("cancel_request_hash") or ""
            ),
            prepared_action_id=values["prepared_action_id"],
            approval_id=values["approval_id"],
            authorization_receipt_hash=str(
                committed_result.get("authorization_receipt_hash") or ""
            ),
        )
        if (
            committed_result.get("attempt_id") != values["attempt_id"]
            or committed_result.get("execution_state") != "cancel_requested"
            or committed_result.get("prepared_action_id")
            != values["prepared_action_id"]
            or committed_result.get("approval_id") != values["approval_id"]
            or committed_result.get("cancel_intent_recorded") is not True
            or committed_result.get("attempt_state_changed") is not False
            or committed_result.get("cancellation_confirmed") is not False
            or committed_result.get("signal_dispatch_deferred") is not True
            or committed_result.get("signals_sent") != 0
            or committed_result.get("processes_started") != 0
            or committed_result.get("external_side_effects_performed") is not False
        ):
            raise ResearchError(
                "research.local_execution_cancel_integrity_invalid",
                "committed local cancel result no longer binds its Core intent",
            )
        return True

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, str]:
        body = dict(request.get("body") or {})
        expected = {
            "idempotency_key", "requested_at", "attempt_id",
            "prepared_action_id", "approval_id",
        }
        if set(body) != expected:
            raise ResearchError(
                "research.invalid_attempt_cancel_request",
                "attempt cancel requires only the frozen v1 request fields",
            )
        _require_operation_metadata(body, label="attempt cancel")
        for field in ("attempt_id", "prepared_action_id", "approval_id"):
            if _SAFE_ID.fullmatch(str(body.get(field) or "")) is None:
                raise ResearchError(
                    "research.invalid_attempt_cancel_request",
                    f"{field} is invalid",
                )
        return {
            field: str(body[field])
            for field in ("attempt_id", "prepared_action_id", "approval_id")
        }

class _MigrationDryRunUseCase:
    """Inspect only the Core-owned legacy projection; caller rows are forbidden."""

    timeout_seconds = 5
    transaction_mode = "sqlite"

    def __init__(self, source: Callable[..., Mapping[str, Any]]) -> None:
        self.source = source

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        body = self._inputs(request)
        observed = dict(self.source(workspace_id=refs.workspace_id))
        state = str(observed.get("schema_state") or "")
        records = observed.get("records")
        if state not in {"absent", "ready"} or not isinstance(records, (list, tuple)):
            raise ResearchError(
                "research.legacy_source_invalid",
                "Core legacy source returned an invalid bounded projection",
            )
        preview = dry_run_legacy(tuple(dict(item) for item in records))
        return {
            **preview,
            "source_state": state,
            "target_version": body["target_version"],
            "target_project_id": refs.project_id,
            "requires_apply": bool(records),
            "caller_records_accepted": False,
            "committed_at": _committed_at(),
        }

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        return self.execute_once(request=request, refs=refs, request_hash=request_hash)

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, str]:
        body = dict(request.get("body") or {})
        if set(body) != {"idempotency_key", "requested_at", "target_version"}:
            raise ResearchError(
                "research.invalid_migration_dry_run_request",
                "migration dry-run accepts metadata and target_version only",
            )
        _require_operation_metadata(body, label="migration dry-run")
        if body["target_version"] != "1.0.0":
            raise ResearchError(
                "research.migration_target_invalid",
                "migration target must be research_lab/1.0.0",
            )
        return {
            "idempotency_key": str(body["idempotency_key"]),
            "requested_at": str(body["requested_at"]),
            "target_version": str(body["target_version"]),
        }


class _MigrationApplyUseCase:
    """Apply only the immutable legacy snapshot read and signed by Core."""

    timeout_seconds = 20
    transaction_mode = "external"

    def __init__(self, authority: Any) -> None:
        self.authority = authority

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        backup = dict(self.authority.create_research_migration_backup_once(
            refs=refs,
            target_version=values["target_version"],
            migration_ids=values["migration_ids"],
            prepared_action_id=values["prepared_action_id"],
            approval_id=values["approval_id"],
            request_hash=request_hash,
        ))
        self._validate_backup(
            backup, refs=refs, request_hash=request_hash, values=values,
        )
        committed = dict(self.authority.apply_research_migration_once(
            refs=refs,
            target_version=values["target_version"],
            migration_ids=values["migration_ids"],
            backup_receipt_id=str(backup["backup_receipt_id"]),
            prepared_action_id=values["prepared_action_id"],
            approval_id=values["approval_id"],
            request_hash=request_hash,
        ))
        return self._result(
            committed, refs=refs, request_hash=request_hash, values=values,
            backup_receipt_id=str(backup["backup_receipt_id"]),
        )

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        committed = self.authority.find_research_migration_by_request_hash(
            refs=refs, request_hash=request_hash,
        )
        if committed is None:
            raise ResearchError(
                "research.migration_apply_reconcile_required",
                "Core has no committed migration for this request; apply was not repeated",
            )
        return self._result(
            dict(committed), refs=refs, request_hash=request_hash, values=values,
            backup_receipt_id=str(committed.get("backup_receipt_id") or ""),
        )

    def validate_staged_result(
        self, *, request, refs, request_hash, staged_result,
    ) -> Mapping[str, Any]:
        values = self._inputs(request)
        committed = self.authority.find_research_migration_by_request_hash(
            refs=refs, request_hash=request_hash,
        )
        if committed is None:
            raise ResearchError(
                "research.migration_apply_readback_invalid",
                "staged migration apply is absent from Core",
            )
        exact = self._result(
            dict(committed), refs=refs, request_hash=request_hash, values=values,
            backup_receipt_id=str(committed.get("backup_receipt_id") or ""),
        )
        if dict(staged_result) != dict(exact):
            raise ResearchError(
                "research.migration_apply_readback_invalid",
                "staged migration apply changed from exact Core readback",
            )
        return exact

    def finalize_sqlite(
        self, *, request, refs, request_hash, staged_result,
    ) -> Mapping[str, Any]:
        return self.validate_staged_result(
            request=request, refs=refs, request_hash=request_hash,
            staged_result=staged_result,
        )

    def verify_committed_replay(
        self, *, request, refs, request_hash, staged_result, committed_result,
    ) -> bool:
        exact = dict(self.validate_staged_result(
            request=request, refs=refs, request_hash=request_hash,
            staged_result=staged_result,
        ))
        expected = {
            **exact, "operation": "migration/apply",
            "request_hash": request_hash, "run_id": refs.run_id,
            "committed": True,
        }
        if dict(committed_result) != expected:
            raise ResearchError(
                "research.migration_apply_readback_invalid",
                "committed migration apply changed from exact Core readback",
            )
        return True

    @staticmethod
    def _validate_backup(
        backup: Mapping[str, Any], *, refs: CoreRefs, request_hash: str,
        values: Mapping[str, Any],
    ) -> None:
        if (
            backup.get("request_hash") != request_hash
            or backup.get("workspace_id") != refs.workspace_id
            or backup.get("project_id") != refs.project_id
            or backup.get("task_id") != refs.task_id
            or backup.get("plan_id") != refs.plan_id
            or backup.get("run_id") != refs.run_id
            or backup.get("actor_id") != refs.actor_id
            or backup.get("prepared_action_id") != values["prepared_action_id"]
            or backup.get("approval_id") != values["approval_id"]
            or backup.get("target_version") != values["target_version"]
            or tuple(backup.get("migration_ids") or ()) != values["migration_ids"]
            or _SAFE_ID.fullmatch(str(backup.get("backup_receipt_id") or "")) is None
            or _LOWER_SHA256.fullmatch(str(backup.get("backup_sha256") or "")) is None
            or _LOWER_SHA256.fullmatch(str(backup.get("receipt_hash") or "")) is None
            or backup.get("verified") is not True
            or backup.get("authority") != "mis_core"
            or not str(backup.get("audit_id") or "")
        ):
            raise ResearchError(
                "research.migration_backup_readback_invalid",
                "migration backup did not return exact signed Core readback",
            )

    @staticmethod
    def _result(
        committed: Mapping[str, Any], *, refs: CoreRefs, request_hash: str,
        values: Mapping[str, Any], backup_receipt_id: str,
    ) -> Mapping[str, Any]:
        record_count = committed.get("record_count")
        if (
            committed.get("request_hash") != request_hash
            or committed.get("workspace_id") != refs.workspace_id
            or committed.get("project_id") != refs.project_id
            or committed.get("task_id") != refs.task_id
            or committed.get("plan_id") != refs.plan_id
            or committed.get("run_id") != refs.run_id
            or committed.get("actor_id") != refs.actor_id
            or committed.get("target_version") != values["target_version"]
            or tuple(committed.get("migration_ids") or ()) != values["migration_ids"]
            or committed.get("prepared_action_id") != values["prepared_action_id"]
            or committed.get("approval_id") != values["approval_id"]
            or committed.get("backup_receipt_id") != backup_receipt_id
            or committed.get("committed") is not True
            or isinstance(record_count, bool)
            or not isinstance(record_count, int)
            or record_count < 0
            or _SAFE_ID.fullmatch(
                str(committed.get("migration_transaction_id") or "")
            ) is None
            or any(
                _LOWER_SHA256.fullmatch(str(committed.get(field) or "")) is None
                for field in (
                    "receipt_hash", "authorization_receipt_hash",
                    "bindings_hash", "readback_hash", "source_hash",
                    "dry_run_hash",
                )
            )
            or not str(committed.get("audit_id") or "")
            or committed.get("authority") != "mis_core"
            or not str(committed.get("committed_at") or "")
        ):
            raise ResearchError(
                "research.migration_apply_readback_invalid",
                "migration apply did not return exact signed Core readback",
            )
        return {
            "migration_transaction_id": committed["migration_transaction_id"],
            "backup_receipt_id": backup_receipt_id,
            "target_version": values["target_version"],
            "migration_ids": list(values["migration_ids"]),
            "record_count": record_count,
            "migration_checksum": committed["migration_checksum"],
            "source_hash": committed["source_hash"],
            "dry_run_hash": committed["dry_run_hash"],
            "bindings_hash": committed["bindings_hash"],
            "readback_hash": committed["readback_hash"],
            "prepared_action_id": values["prepared_action_id"],
            "approval_id": values["approval_id"],
            "authorization_receipt_hash": committed["authorization_receipt_hash"],
            "migration_receipt_hash": committed["receipt_hash"],
            "migration_audit_id": committed["audit_id"],
            "migration_authority": committed.get("authority"),
            "migration_committed": True,
            "caller_records_accepted": False,
            "legacy_source_mutated": False,
            "external_side_effects_performed": False,
            "committed_at": committed["committed_at"],
        }

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, Any]:
        body = dict(request.get("body") or {})
        expected = {
            "idempotency_key", "requested_at", "target_version",
            "migration_ids", "prepared_action_id", "approval_id",
        }
        if set(body) != expected:
            raise ResearchError(
                "research.invalid_migration_apply_request",
                "migration apply requires only the frozen v1 request fields",
            )
        _require_operation_metadata(body, label="migration apply")
        if (
            body.get("target_version") != "1.0.0"
            or not isinstance(body.get("migration_ids"), list)
            or tuple(body["migration_ids"]) != _RESEARCH_MIGRATION_IDS
        ):
            raise ResearchError(
                "research.migration_set_invalid",
                "migration apply requires the exact Research v1 migration set",
            )
        for field in ("prepared_action_id", "approval_id"):
            if _SAFE_ID.fullmatch(str(body.get(field) or "")) is None:
                raise ResearchError(
                    "research.invalid_migration_apply_request",
                    f"{field} is invalid",
                )
        return {
            "target_version": "1.0.0",
            "migration_ids": _RESEARCH_MIGRATION_IDS,
            "prepared_action_id": str(body["prepared_action_id"]),
            "approval_id": str(body["approval_id"]),
        }


class _MigrationRestoreUseCase:
    """Archive one unchanged Core migration projection without deleting history."""

    timeout_seconds = 20
    transaction_mode = "external"

    def __init__(self, authority: Any) -> None:
        self.authority = authority

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        committed = dict(self.authority.restore_research_migration_once(
            refs=refs, request_hash=request_hash, **values,
        ))
        return self._result(
            committed, refs=refs, request_hash=request_hash, values=values,
        )

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        committed = self.authority.find_research_migration_restore_by_request_hash(
            refs=refs, request_hash=request_hash,
        )
        if committed is None:
            raise ResearchError(
                "research.migration_restore_reconcile_required",
                "Core has no committed restore for this request; restore was not repeated",
            )
        return self._result(
            dict(committed), refs=refs, request_hash=request_hash, values=values,
        )

    def validate_staged_result(
        self, *, request, refs, request_hash, staged_result,
    ) -> Mapping[str, Any]:
        values = self._inputs(request)
        committed = self.authority.find_research_migration_restore_by_request_hash(
            refs=refs, request_hash=request_hash,
        )
        if committed is None:
            raise ResearchError(
                "research.migration_restore_readback_invalid",
                "staged migration restore is absent from Core",
            )
        exact = self._result(
            dict(committed), refs=refs, request_hash=request_hash, values=values,
        )
        if dict(staged_result) != dict(exact):
            raise ResearchError(
                "research.migration_restore_readback_invalid",
                "staged migration restore changed from exact Core readback",
            )
        return exact

    def finalize_sqlite(
        self, *, request, refs, request_hash, staged_result,
    ) -> Mapping[str, Any]:
        return self.validate_staged_result(
            request=request, refs=refs, request_hash=request_hash,
            staged_result=staged_result,
        )

    def verify_committed_replay(
        self, *, request, refs, request_hash, staged_result, committed_result,
    ) -> bool:
        exact = dict(self.validate_staged_result(
            request=request, refs=refs, request_hash=request_hash,
            staged_result=staged_result,
        ))
        expected = {
            **exact, "operation": "migration/restore",
            "request_hash": request_hash, "run_id": refs.run_id,
            "committed": True,
        }
        if dict(committed_result) != expected:
            raise ResearchError(
                "research.migration_restore_readback_invalid",
                "committed migration restore changed from exact Core readback",
            )
        return True

    @staticmethod
    def _result(
        committed: Mapping[str, Any], *, refs: CoreRefs, request_hash: str,
        values: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        record_count = committed.get("record_count")
        if (
            committed.get("request_hash") != request_hash
            or committed.get("workspace_id") != refs.workspace_id
            or committed.get("project_id") != refs.project_id
            or committed.get("task_id") != refs.task_id
            or committed.get("plan_id") != refs.plan_id
            or committed.get("run_id") != refs.run_id
            or committed.get("actor_id") != refs.actor_id
            or committed.get("migration_transaction_id")
            != values["migration_transaction_id"]
            or committed.get("backup_receipt_id") != values["backup_receipt_id"]
            or committed.get("mode") != values["mode"]
            or committed.get("prepared_action_id") != values["prepared_action_id"]
            or committed.get("approval_id") != values["approval_id"]
            or committed.get("restored") is not True
            or committed.get("delete_v1_records") is not False
            or committed.get("archive_v1_records") is not True
            or isinstance(record_count, bool)
            or not isinstance(record_count, int)
            or record_count < 0
            or _SAFE_ID.fullmatch(
                str(committed.get("restore_transaction_id") or "")
            ) is None
            or any(
                _LOWER_SHA256.fullmatch(str(committed.get(field) or "")) is None
                for field in (
                    "receipt_hash", "authorization_receipt_hash",
                    "archive_bindings_hash", "readback_hash",
                )
            )
            or not str(committed.get("audit_id") or "")
            or committed.get("authority") != "mis_core"
            or not str(committed.get("restored_at") or "")
        ):
            raise ResearchError(
                "research.migration_restore_readback_invalid",
                "migration restore did not return exact signed Core readback",
            )
        return {
            "restore_transaction_id": committed["restore_transaction_id"],
            "migration_transaction_id": values["migration_transaction_id"],
            "backup_receipt_id": values["backup_receipt_id"],
            "mode": values["mode"],
            "record_count": record_count,
            "archive_bindings_hash": committed["archive_bindings_hash"],
            "readback_hash": committed["readback_hash"],
            "prepared_action_id": values["prepared_action_id"],
            "approval_id": values["approval_id"],
            "authorization_receipt_hash": committed["authorization_receipt_hash"],
            "restore_receipt_hash": committed["receipt_hash"],
            "restore_audit_id": committed["audit_id"],
            "restore_authority": committed.get("authority"),
            "restored": True,
            "delete_v1_records": False,
            "archive_v1_records": True,
            "external_side_effects_performed": False,
            "committed_at": committed["restored_at"],
        }

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, str]:
        body = dict(request.get("body") or {})
        expected = {
            "idempotency_key", "requested_at", "backup_receipt_id",
            "migration_transaction_id", "mode", "prepared_action_id",
            "approval_id",
        }
        if set(body) != expected:
            raise ResearchError(
                "research.invalid_migration_restore_request",
                "migration restore requires only the frozen v1 request fields",
            )
        _require_operation_metadata(body, label="migration restore")
        if body.get("mode") not in {"rollback", "restore"}:
            raise ResearchError(
                "research.migration_restore_invalid",
                "migration restore mode must be rollback or restore",
            )
        for field in (
            "backup_receipt_id", "migration_transaction_id",
            "prepared_action_id", "approval_id",
        ):
            if _SAFE_ID.fullmatch(str(body.get(field) or "")) is None:
                raise ResearchError(
                    "research.invalid_migration_restore_request",
                    f"{field} is invalid",
                )
        return {
            field: str(body[field])
            for field in (
                "backup_receipt_id", "migration_transaction_id", "mode",
                "prepared_action_id", "approval_id",
            )
        }


class _MemoryCandidateUseCase:
    timeout_seconds = 5
    transaction_mode = "sqlite"

    def __init__(
        self,
        service: ResearchService,
        creator: Callable[..., Mapping[str, Any]],
    ) -> None:
        self.service = service
        self.creator = creator

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        artifact = self.service.repository.require_core(
            authority="artifact", record_id=values["source_artifact_id"], refs=refs,
        )
        artifact_sha256 = str(artifact.get("sha256") or "")
        if (
            artifact.get("run_id") != refs.run_id
            or artifact.get("sha256_verified") is not True
            or re.fullmatch(r"[0-9a-f]{64}", artifact_sha256) is None
        ):
            raise ResearchError(
                "research.memory_source_unverified",
                "memory candidate source must be a verified Artifact from the current Run",
            )
        committed_at = _committed_at()
        saved = dict(self.creator(
            refs=refs, source_artifact_sha256=artifact_sha256,
            created_at=committed_at, **values,
        ))
        if (
            saved.get("review_status") != "candidate"
            or saved.get("workspace_id") != refs.workspace_id
            or saved.get("project_id") != refs.project_id
            or saved.get("task_id") != refs.task_id
            or saved.get("run_id") != refs.run_id
            or saved.get("actor_id") != refs.actor_id
            or saved.get("memory_type") != values["memory_type"]
            or saved.get("source_artifact_id") != values["source_artifact_id"]
            or saved.get("source_artifact_sha256") != artifact_sha256
            or saved.get("canonical_text_sha256")
            != hashlib.sha256(values["canonical_text"].encode("utf-8")).hexdigest()
            or re.fullmatch(r"[0-9a-f]{64}", str(saved.get("value_hash") or "")) is None
        ):
            raise ResearchError(
                "research.memory_candidate_readback_invalid",
                "Core memory candidate readback is not exactly scoped",
            )
        return {
            "memory_id": saved["memory_id"], "review_status": "candidate",
            "memory_type": saved["memory_type"],
            "source_artifact_id": saved["source_artifact_id"],
            "source_artifact_sha256": saved["source_artifact_sha256"],
            "canonical_text_sha256": saved["canonical_text_sha256"],
            "value_hash": saved["value_hash"],
            "confidence": saved["confidence"],
            "ttl_review_due_at": saved["ttl_review_due_at"],
            "promotion_performed": False,
            "committed_at": committed_at,
        }

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        return self.execute_once(request=request, refs=refs, request_hash=request_hash)

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, Any]:
        body = dict(request.get("body") or {})
        if set(body) != {
            "idempotency_key", "requested_at", "memory_type", "canonical_text",
            "source_artifact_id", "confidence", "ttl_review_due_at",
        }:
            raise ResearchError(
                "research.invalid_memory_candidate_request",
                "memory candidate requires only the frozen v1 request fields",
            )
        _require_operation_metadata(body, label="memory candidate")
        memory_type = str(body["memory_type"])
        text = body["canonical_text"]
        confidence = body["confidence"]
        source_artifact_id = str(body["source_artifact_id"])
        if memory_type not in _MEMORY_TYPES:
            raise ResearchError("research.invalid_memory_candidate_request", "memory_type is invalid")
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > 1000:
            raise ResearchError(
                "research.invalid_memory_candidate_request",
                "canonical_text is empty, oversized, or appears to contain a secret",
            )
        try:
            reject_sensitive_text(text, path="memory_candidate.canonical_text")
        except ResearchError as exc:
            raise ResearchError(
                "research.invalid_memory_candidate_request",
                "canonical_text is empty, oversized, or appears to contain a secret",
            ) from exc
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", source_artifact_id) is None:
            raise ResearchError("research.invalid_memory_candidate_request", "source_artifact_id is invalid")
        try:
            normalized_confidence = float(confidence)
        except (OverflowError, TypeError, ValueError):
            normalized_confidence = math.nan
        if (
            isinstance(confidence, bool) or not isinstance(confidence, (int, float))
            or not math.isfinite(normalized_confidence)
            or not 0 <= normalized_confidence <= 1
        ):
            raise ResearchError("research.invalid_memory_candidate_request", "confidence must be between zero and one")
        ttl = str(body["ttl_review_due_at"])
        try:
            ttl_value = datetime.fromisoformat(ttl.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ResearchError("research.invalid_memory_candidate_request", "ttl_review_due_at is invalid") from exc
        now = datetime.now(timezone.utc)
        if ttl_value.tzinfo is None or not now < ttl_value <= now + timedelta(days=365):
            raise ResearchError(
                "research.invalid_memory_candidate_request",
                "ttl_review_due_at must be within the next 365 days",
            )
        return {
            "memory_type": memory_type, "canonical_text": text.strip(),
            "source_artifact_id": source_artifact_id,
            "confidence": normalized_confidence, "ttl_review_due_at": ttl,
            "idempotency_key": str(body["idempotency_key"]),
        }


class _BdciExportUseCase:
    """Build one local, checksummed BDCI package from Core-owned evidence only."""

    timeout_seconds = 5
    transaction_mode = "sqlite"

    def __init__(
        self,
        service: ResearchService,
        content_reader: Callable[..., Mapping[str, Any]],
        materializer: Callable[..., Mapping[str, Any]],
    ) -> None:
        self.service = service
        self.content_reader = content_reader
        self.materializer = materializer

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        repository = self.service.repository
        experiment = repository.require(
            kind="experiment", record_id=values["experiment_id"],
            workspace_id=refs.workspace_id, project_id=refs.project_id,
        )
        protocol = repository.require(
            kind="protocol", record_id=str(experiment.get("protocol_id") or ""),
            workspace_id=refs.workspace_id, project_id=refs.project_id,
        )
        if (
            protocol.get("frozen") is not True
            or experiment.get("protocol_hash") != protocol.get("protocol_hash")
            or protocol.get("experiment_id") != values["experiment_id"]
            or protocol.get("primary_metric") != "accuracy"
            or re.fullmatch(r"[0-9a-f]{64}", str(protocol.get("protocol_hash") or "")) is None
        ):
            raise ResearchError(
                "research.bdci_protocol_invalid",
                "BDCI export requires one frozen accuracy Protocol bound to the Experiment",
            )

        source_roles = (
            ("short_paper_artifact_id", frozenset({"text/markdown"})),
            ("iclr_export_artifact_id", frozenset({"text/x-tex", "application/x-tex"})),
            ("input_output_manifest_artifact_id", frozenset({"application/json"})),
        )
        sources = {
            role: dict(self.content_reader(
                refs=refs, artifact_id=values[role], allowed_media_types=media,
            ))
            for role, media in source_roles
        }
        try:
            io_manifest = json.loads(sources["input_output_manifest_artifact_id"]["text"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ResearchError(
                "research.bdci_manifest_invalid",
                "input/output manifest Artifact must contain canonical JSON",
            ) from exc
        if not isinstance(io_manifest, Mapping) or set(io_manifest) != {
            "input_schema", "output_schema",
        }:
            raise ResearchError(
                "research.bdci_manifest_invalid",
                "input/output manifest must contain only input_schema and output_schema",
            )

        claims = []
        attempts: dict[str, Mapping[str, Any]] = {}
        metrics: dict[str, Mapping[str, Any]] = {}
        evidence_artifact_ids: set[str] = set(values[role] for role, _ in source_roles)
        evaluation_ids: set[str] = set()
        reviewer_ids: set[str] = set()
        metric_records = repository.list(
            kind="metric_snapshot", workspace_id=refs.workspace_id,
            project_id=refs.project_id,
        )
        for claim_id in values["claim_ids"]:
            claim = repository.require(
                kind="research_claim", record_id=claim_id,
                workspace_id=refs.workspace_id, project_id=refs.project_id,
            )
            evidence_ids = tuple(claim.get("claim_evidence_ids") or ())
            if (
                claim.get("status") != "supported"
                or claim.get("invalidated") is True
                or claim.get("protocol_hash") != protocol["protocol_hash"]
                or not evidence_ids
                or len(evidence_ids) != len(set(map(str, evidence_ids)))
            ):
                raise ResearchError(
                    "research.bdci_unsupported_claim",
                    "BDCI package contains a weak, invalidated, or cross-Protocol Claim",
                )
            claim_bindings: list[dict[str, Any]] = []
            for evidence_id in evidence_ids:
                evidence_id = str(evidence_id)
                evidence = repository.require(
                    kind="claim_evidence", record_id=evidence_id,
                    workspace_id=refs.workspace_id, project_id=refs.project_id,
                )
                attempt_id = str(evidence.get("job_attempt_id") or "")
                evaluation_id = str(evidence.get("evaluation_id") or "")
                reviewer_id = str(evidence.get("reviewer_id") or "")
                metric_artifact_id = str(evidence.get("metric_artifact_id") or "")
                figure_artifact_id = str(evidence.get("figure_table_artifact_id") or "")
                seed = evidence.get("seed")
                role = str(evidence.get("role") or "")
                if (
                    _SAFE_ID.fullmatch(evidence_id) is None
                    or evidence.get("status") != "active"
                    or evidence.get("invalidated") is True
                    or evidence.get("research_claim_id") != claim_id
                    or evidence.get("protocol_hash") != protocol["protocol_hash"]
                    or any(_SAFE_ID.fullmatch(item) is None for item in (
                        attempt_id, evaluation_id, reviewer_id,
                        metric_artifact_id, figure_artifact_id,
                    ))
                    or isinstance(seed, bool)
                    or not isinstance(seed, int)
                    or role not in {"baseline", "candidate"}
                ):
                    raise ResearchError(
                        "research.bdci_evidence_invalid",
                        "Claim evidence is stale, invalidated, or incompletely bound",
                    )
                attempt = repository.require(
                    kind="job_attempt", record_id=attempt_id,
                    workspace_id=refs.workspace_id, project_id=refs.project_id,
                )
                trial_id = str(attempt.get("trial_id") or "")
                trial = repository.require(
                    kind="trial", record_id=trial_id,
                    workspace_id=refs.workspace_id, project_id=refs.project_id,
                )
                evaluation = repository.require_core(
                    authority="evaluation", record_id=evaluation_id, refs=refs,
                )
                reviewer = repository.require_core(
                    authority="identity", record_id=reviewer_id, refs=refs,
                )
                if (
                    attempt.get("state") != "completed"
                    or attempt.get("run_id") != refs.run_id
                    or attempt.get("protocol_hash") != protocol["protocol_hash"]
                    or trial.get("state") != "completed"
                    or trial.get("trial_id") != trial_id
                    or trial.get("protocol_hash") != protocol["protocol_hash"]
                    or trial.get("seed") != seed
                    or trial.get("parameters", {}).get("role") != role
                    or evaluation.get("status") != "passed"
                    or evaluation.get("run_id") != refs.run_id
                    or evaluation.get("job_attempt_id") != attempt_id
                    or evaluation.get("claim_id") != claim_id
                    or evaluation.get("reviewer_id") != reviewer_id
                    or evaluation.get("protocol_hash") != protocol["protocol_hash"]
                    or evaluation.get("metric_artifact_id") != metric_artifact_id
                    or evaluation.get("figure_table_artifact_id") != figure_artifact_id
                    or evaluation.get("supports_claim") is not True
                    or evaluation.get("support_strength") not in {"strong", "replicated"}
                    or reviewer.get("identity_id", reviewer_id) != reviewer_id
                ):
                    raise ResearchError(
                        "research.bdci_evidence_binding_invalid",
                        "Attempt, Evaluation, Claim, Run and reviewer readback are not exactly bound",
                    )
                matching_metrics = [
                    item for item in metric_records
                    if item.get("job_attempt_id") == attempt_id
                    and item.get("artifact_id") == metric_artifact_id
                ]
                if len(matching_metrics) != 1:
                    raise ResearchError(
                        "research.bdci_metric_invalid",
                        "every Claim evidence item requires one exact MetricSnapshot",
                    )
                attempts[attempt_id] = attempt
                metric_id = str(matching_metrics[0].get("metric_snapshot_id") or "")
                metrics[metric_id] = matching_metrics[0]
                evaluation_ids.add(evaluation_id)
                reviewer_ids.add(reviewer_id)
                evidence_artifact_ids.update((metric_artifact_id, figure_artifact_id))
                claim_bindings.append({
                    "claim_evidence_id": evidence_id,
                    "job_attempt_id": attempt_id,
                    "seed": seed,
                    "role": role,
                    "evaluation_id": evaluation_id,
                    "metric_artifact_id": metric_artifact_id,
                    "figure_table_artifact_id": figure_artifact_id,
                    "reviewer_id": reviewer_id,
                })
            claims.append({
                "research_claim_id": claim_id,
                "status": "supported",
                "evidence": sorted(
                    claim_bindings,
                    key=lambda item: (
                        item["role"], item["seed"], item["claim_evidence_id"],
                    ),
                ),
            })

        evidence_chain = self.service.validate_core_evidence_chain(
            refs=refs,
            artifact_ids=tuple(sorted(evidence_artifact_ids)),
            evaluation_ids=tuple(sorted(evaluation_ids)),
        )
        if evidence_chain.get("verified") is not True or evidence_chain.get("run_status") != "completed":
            raise ResearchError(
                "research.bdci_evidence_chain_invalid",
                "BDCI export requires a completed, verified Core evidence chain",
            )
        artifact_records = [
            repository.require_core(authority="artifact", record_id=item, refs=refs)
            for item in sorted(evidence_artifact_ids)
        ]
        reproducibility = {
            "schema_version": "research-reproducibility-bundle/v1",
            "protocol": {
                key: protocol[key] for key in (
                    "protocol_hash", "code_commit", "dataset_version",
                    "environment_lock_hash", "seeds",
                )
            },
            "attempt_refs": sorted(attempts),
            "metric_refs": sorted(metrics),
            "artifacts": [
                {
                    "artifact_id": item["artifact_id"],
                    "sha256": item["sha256"],
                    "media_type": item.get("media_type"),
                }
                for item in artifact_records
            ],
            "claim_refs": list(values["claim_ids"]),
            "claim_evidence_bindings": claims,
            "evaluation_ids": sorted(evaluation_ids),
            "reviewer_ids": sorted(reviewer_ids),
            "core_evidence_chain_hash": evidence_chain["evidence_chain_hash"],
            "contains_raw_prompts_or_secrets": False,
        }
        reproducibility["bundle_hash"] = canonical_json_sha256(reproducibility)
        evaluation_script = bdci_evaluation_script(
            input_schema=dict(io_manifest["input_schema"]),
            output_schema=dict(io_manifest["output_schema"]),
            metric="accuracy",
        )
        source_reference_hash = canonical_json_sha256({
            "experiment_id": values["experiment_id"],
            "protocol_hash": protocol["protocol_hash"],
            "claim_ids": list(values["claim_ids"]),
            "evaluation_ids": sorted(evaluation_ids),
            "reviewer_ids": sorted(reviewer_ids),
            "claim_evidence_bindings": claims,
            "source_artifacts": {
                role: {
                    "artifact_id": value["artifact_id"],
                    "content_sha256": value["content_sha256"],
                }
                for role, value in sorted(sources.items())
            },
        })
        package = build_verified_bdci_submission_package(
            short_paper=sources["short_paper_artifact_id"]["text"],
            iclr_export=sources["iclr_export_artifact_id"]["text"],
            reproducibility=reproducibility,
            input_output_manifest=io_manifest,
            evaluation_script=evaluation_script,
            claims=claims,
            core_readback_receipt_hash=evidence_chain["evidence_chain_hash"],
        )
        committed_at = _committed_at()
        saved = dict(self.materializer(
            refs=refs,
            request_hash=request_hash,
            package=package,
            source_reference_hash=source_reference_hash,
            evidence_chain_hash=evidence_chain["evidence_chain_hash"],
            materialized_at=committed_at,
        ))
        expected = {
            "package_hash": package["package_hash"],
            "entry_count": 6,
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "run_id": refs.run_id,
        }
        if any(saved.get(key) != value for key, value in expected.items()):
            raise ResearchError(
                "research.bdci_package_readback_invalid",
                "BDCI package materialization did not return exact Core readback",
            )
        return {
            "package_id": saved["package_id"],
            "schema_version": "bdci-2026-submission/v1",
            "package_hash": package["package_hash"],
            "manifest_hash": canonical_json_sha256(package["manifest"]),
            "source_reference_hash": source_reference_hash,
            "evidence_chain_hash": evidence_chain["evidence_chain_hash"],
            "experiment_id": values["experiment_id"],
            "protocol_hash": protocol["protocol_hash"],
            "claim_ids": list(values["claim_ids"]),
            "evaluation_ids": sorted(evaluation_ids),
            "source_artifact_ids": [values[role] for role, _ in source_roles],
            "entry_count": 6,
            "total_size_bytes": saved["total_size_bytes"],
            "entries": saved["entries"],
            "materialized": True,
            "content_inline": False,
            "published": False,
            "submission_performed": False,
            "external_publish_performed": False,
            "committed_at": committed_at,
        }

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        return self.execute_once(request=request, refs=refs, request_hash=request_hash)

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, Any]:
        body = dict(request.get("body") or {})
        expected = {
            "idempotency_key", "requested_at", "experiment_id", "claim_ids",
            "short_paper_artifact_id", "iclr_export_artifact_id",
            "input_output_manifest_artifact_id",
        }
        if set(body) != expected:
            raise ResearchError(
                "research.invalid_bdci_export_request",
                "BDCI export accepts only metadata and Core record/Artifact IDs",
            )
        _require_operation_metadata(body, label="BDCI export")
        scalar_ids = (
            "experiment_id", "short_paper_artifact_id", "iclr_export_artifact_id",
            "input_output_manifest_artifact_id",
        )
        if any(_SAFE_ID.fullmatch(str(body.get(field) or "")) is None for field in scalar_ids):
            raise ResearchError("research.invalid_bdci_export_request", "BDCI export IDs are invalid")
        raw_claims = body.get("claim_ids")
        if (
            not isinstance(raw_claims, list)
            or not 1 <= len(raw_claims) <= 64
            or any(not isinstance(item, str) or _SAFE_ID.fullmatch(item) is None for item in raw_claims)
            or raw_claims != sorted(set(raw_claims))
        ):
            raise ResearchError(
                "research.invalid_bdci_export_request",
                "claim_ids must be one to 64 unique, lexically sorted Core IDs",
            )
        sources = [str(body[field]) for field in scalar_ids[1:]]
        if len(set(sources)) != 3:
            raise ResearchError(
                "research.invalid_bdci_export_request",
                "BDCI source Artifact IDs must be distinct",
            )
        return {
            "idempotency_key": str(body["idempotency_key"]),
            "requested_at": str(body["requested_at"]),
            "experiment_id": str(body["experiment_id"]),
            "claim_ids": tuple(raw_claims),
            **{field: str(body[field]) for field in scalar_ids[1:]},
        }


class _ClaimDecideUseCase:
    timeout_seconds = 5
    transaction_mode = "sqlite"

    def __init__(self, service: ResearchService) -> None:
        self.service = service

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        saved, decision = self.service.decide_claim(refs=refs, **values)
        return {
            "research_claim_id": saved["research_claim_id"],
            "status": saved["status"],
            "decision": decision.to_dict(),
            "claim_evidence_ids": list(saved["claim_evidence_ids"]),
            "version": saved["version"],
            "committed_at": _committed_at(),
        }

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        return self.execute_once(request=request, refs=refs, request_hash=request_hash)

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, Any]:
        body = dict(request.get("body") or {})
        required = {
            "idempotency_key", "requested_at", "claim_id", "statement",
            "stage", "evidence", "reviewer_id",
        }
        if frozenset(body) not in {
            frozenset(required), frozenset({*required, "expected_version"}),
        }:
            raise ResearchError(
                "research.invalid_claim_request",
                "claim decision requires only the frozen v1 request fields",
            )
        _require_operation_metadata(body, label="claim decision")
        for field in ("claim_id", "reviewer_id"):
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", str(body[field])) is None:
                raise ResearchError(
                    "research.invalid_claim_request", f"{field} is invalid",
                )
        if not isinstance(body["statement"], str) or not body["statement"].strip():
            raise ResearchError("research.invalid_claim_request", "statement is required")
        if not isinstance(body["evidence"], list) or not all(
            isinstance(item, Mapping) for item in body["evidence"]
        ):
            raise ResearchError(
                "research.invalid_claim_request", "evidence must be an object list",
            )
        expected_version = body.get("expected_version")
        if expected_version is not None and (
            isinstance(expected_version, bool)
            or not isinstance(expected_version, int)
            or expected_version < 1
        ):
            raise ResearchError(
                "research.invalid_claim_request", "expected_version must be a positive integer",
            )
        return {
            "claim_id": str(body["claim_id"]),
            "statement": body["statement"],
            "stage": str(body["stage"]),
            "evidence": tuple(dict(item) for item in body["evidence"]),
            "reviewer_id": str(body["reviewer_id"]),
            "expected_version": expected_version,
        }


class _LiteratureSearchUseCase:
    """Bounded external read followed by Core-owned Artifact materialization."""

    timeout_seconds = 20
    transaction_mode = "external"

    def __init__(self, search: Any) -> None:
        if any(
            not callable(getattr(search, method, None))
            for method in ("stage", "validate_stage", "finalize_stage")
        ):
            raise TypeError("literature search use case requires staged Core finalization")
        self.search = search

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        result = dict(
            self.search.stage(
                refs=refs, operation_request_hash=request_hash, **values,
            )
        )
        return self.validate_staged_result(
            request=request, refs=refs, request_hash=request_hash,
            staged_result=result,
        )

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        self._inputs(request)
        raise ResearchError(
            "research.literature_reconcile_required",
            "literature search reconcile has no durable safe stage; Crossref was not resent",
        )

    def validate_staged_result(
        self, *, request, refs, request_hash, staged_result,
    ) -> Mapping[str, Any]:
        values = self._inputs(request)
        return dict(self.search.validate_stage(
            refs=refs, operation_request_hash=request_hash,
            staged_result=staged_result, **values,
        ))

    def finalize_sqlite(
        self, *, request, refs, request_hash, staged_result,
    ) -> Mapping[str, Any]:
        values = self._inputs(request)
        result = dict(self.search.finalize_stage(
            refs=refs, operation_request_hash=request_hash,
            staged_result=staged_result, **values,
        ))
        if (
            result.get("state") != "committed"
            or result.get("committed") is not True
            or result.get("authority") != "mis_core"
            or result.get("request_hash") != request_hash
            or result.get("external_write_performed") is not False
            or result.get("raw_response_persisted") is not False
            or result.get("abstract_persisted") is not False
            or not isinstance(result.get("items"), list)
            or not str(result.get("committed_at") or "")
        ):
            raise ResearchError(
                "research.literature_core_readback_invalid",
                "literature search did not return exact Core Artifact readback",
            )
        # The Artifact receipt has already been verified above.  Its issuer-owned
        # fields must remain evidence about the nested receipt rather than
        # masquerading as caller-owned fields in the outer operation receipt.
        artifact_receipt_hash = str(result.pop("receipt_hash"))
        artifact_audit_id = str(result.pop("audit_id"))
        artifact_receipt_authority = str(result.pop("authority"))
        return {
            **result,
            "artifact_receipt_hash": artifact_receipt_hash,
            "artifact_audit_id": artifact_audit_id,
            "artifact_receipt_authority": artifact_receipt_authority,
        }

    def verify_committed_replay(
        self, *, request, refs, request_hash, staged_result, committed_result,
    ) -> bool:
        """Re-read exact Core Artifact authority without repeating Crossref."""

        expected = self.finalize_sqlite(
            request=request, refs=refs, request_hash=request_hash,
            staged_result=staged_result,
        )
        exact_operation_result = {
            **dict(expected),
            "operation": "literature/search",
            "request_hash": request_hash,
            "run_id": refs.run_id,
            "committed": True,
        }
        if dict(committed_result) != exact_operation_result:
            raise ResearchError(
                "research.literature_core_readback_invalid",
                "literature committed replay changed from exact Core Artifact readback",
            )
        return True

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, Any]:
        body = dict(request.get("body") or {})
        expected = {"idempotency_key", "requested_at", "query", "limit"}
        if set(body) != expected:
            raise ResearchError(
                "research.invalid_literature_query",
                "literature search accepts only the frozen v1 request fields",
            )
        _require_operation_metadata(body, label="literature search")
        query = normalize_literature_query(body.get("query"))
        limit = body.get("limit")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ResearchError(
                "research.invalid_literature_query",
                "literature limit must be an integer from 1 to 20",
            )
        return {
            "query": query,
            "limit": limit,
            "idempotency_key": str(body["idempotency_key"]),
        }

class _EvidenceInvalidateUseCase:
    timeout_seconds = 5
    transaction_mode = "sqlite"

    def __init__(self, service: ResearchService) -> None:
        self.service = service

    def preflight(self, *, request, refs, request_hash) -> None:
        self._inputs(request)

    def execute_once(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        values = self._inputs(request)
        affected = self.service.invalidate_evidence(refs=refs, **values)
        return {
            "root_evidence_id": values["root_evidence_id"],
            "affected_ids": list(affected),
            "affected_count": len(affected),
            "committed_at": _committed_at(),
        }

    def reconcile(self, *, request, refs, request_hash) -> Mapping[str, Any]:
        return self.execute_once(request=request, refs=refs, request_hash=request_hash)

    @staticmethod
    def _inputs(request: Mapping[str, Any]) -> dict[str, Any]:
        body = dict(request.get("body") or {})
        required = {"idempotency_key", "requested_at", "root_evidence_id", "reason"}
        if set(body) != required:
            raise ResearchError(
                "research.invalid_evidence_invalidation_request",
                "evidence invalidation requires only the frozen v1 request fields",
            )
        _require_operation_metadata(body, label="evidence invalidation")
        if re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", str(body["root_evidence_id"]),
        ) is None:
            raise ResearchError(
                "research.invalid_evidence_invalidation_request",
                "root_evidence_id is invalid",
            )
        if (
            not isinstance(body["reason"], str)
            or not body["reason"].strip()
            or len(body["reason"].strip()) > 500
        ):
            raise ResearchError(
                "research.invalid_evidence_invalidation_request",
                "reason must contain 1 to 500 characters",
            )
        return {
            "root_evidence_id": str(body["root_evidence_id"]),
            "reason": body["reason"].strip(),
        }


def _bounded_numbers(
    value: Any, *, expected: frozenset[str], label: str,
) -> dict[str, int | float]:
    if not isinstance(value, Mapping) or set(value) != expected:
        raise ResearchError(
            "research.invalid_budget_request",
            f"{label} must contain the exact frozen v1 numeric fields",
        )
    result: dict[str, int | float] = {}
    for field in sorted(expected):
        observed = value[field]
        try:
            finite = math.isfinite(float(observed))
        except (OverflowError, TypeError, ValueError):
            finite = False
        if (
            isinstance(observed, bool)
            or not isinstance(observed, (int, float))
            or not finite
            or observed < 0
            or observed > _MAX_BUDGET_NUMBER
        ):
            raise ResearchError(
                "research.invalid_budget_request",
                f"{label}.{field} must be a finite non-negative number",
            )
        result[field] = observed
    return result


def _is_aware_timestamp(value: str) -> bool:
    try:
        observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return observed.tzinfo is not None


def _require_operation_metadata(body: Mapping[str, Any], *, label: str) -> None:
    if (
        re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}",
            str(body.get("idempotency_key") or ""),
        ) is None
        or not _is_aware_timestamp(str(body.get("requested_at") or ""))
    ):
        raise ResearchError(
            "research.invalid_operation_metadata",
            f"{label} requires bounded idempotency_key and timezone-aware requested_at",
        )


def build_research_write_handlers(
    *, service: ResearchService | None = None,
    legacy_source: Callable[..., Mapping[str, Any]] | None = None,
    memory_candidate_creator: Callable[..., Mapping[str, Any]] | None = None,
    artifact_content_reader: Callable[..., Mapping[str, Any]] | None = None,
    bdci_package_materializer: Callable[..., Mapping[str, Any]] | None = None,
    literature_search: Any | None = None,
    local_recovery_authority: Any | None = None,
    local_cancel_authority: Any | None = None,
    attempt_execution_gateway: ResearchExecutionGatewayPort | None = None,
    migration_authority: Any | None = None,
    runtime_dispatch_coordinator: Any | None = None,
    runtime_resume_coordinator: Any | None = None,
) -> Mapping[str, Any]:
    """Return only production handlers whose complete authority is composed."""

    handlers: dict[str, Any] = {"budgets/evaluate": _BudgetEvaluateUseCase()}
    if service is not None:
        handlers.update({
            "attempts/start": _AttemptStartUseCase(service),
            "claims/decide": _ClaimDecideUseCase(service),
            "evidence/invalidate": _EvidenceInvalidateUseCase(service),
        })
    if local_recovery_authority is not None:
        handlers["attempts/reconcile"] = _AttemptReconcileUseCase(
            local_recovery_authority,
        )
    if local_cancel_authority is not None:
        handlers["attempts/cancel"] = _AttemptCancelUseCase(
            local_cancel_authority,
        )
    if attempt_execution_gateway is not None:
        handlers["attempts/execute"] = _AttemptExecuteUseCase(
            attempt_execution_gateway,
        )
    if runtime_resume_coordinator is not None:
        handlers["runtime/resume"] = _RuntimeResumeUseCase(
            runtime_resume_coordinator,
        )
    if runtime_dispatch_coordinator is not None:
        handlers["runtime/dispatch"] = _RuntimeDispatchUseCase(
            runtime_dispatch_coordinator,
        )
    if legacy_source is not None:
        handlers["migration/dry-run"] = _MigrationDryRunUseCase(legacy_source)
    if migration_authority is not None:
        handlers.update({
            "migration/apply": _MigrationApplyUseCase(migration_authority),
            "migration/restore": _MigrationRestoreUseCase(migration_authority),
        })
    if literature_search is not None:
        handlers["literature/search"] = _LiteratureSearchUseCase(literature_search)
    if service is not None and memory_candidate_creator is not None:
        handlers["memory/candidate"] = _MemoryCandidateUseCase(
            service, memory_candidate_creator,
        )
    if (
        service is not None
        and artifact_content_reader is not None
        and bdci_package_materializer is not None
    ):
        handlers["exports/bdci"] = _BdciExportUseCase(
            service, artifact_content_reader, bdci_package_materializer,
        )
    return handlers


def _attempt_history_item(
    row: sqlite3.Row, *, expected_version: int, previous_history_hash: str,
    expected_anchor_type: str, attempt_id: str, refs: CoreRefs,
    receipt_verifier: CoreReceiptVerifier,
) -> Mapping[str, Any]:
    try:
        version = int(row["version"])
    except (TypeError, ValueError) as exc:
        raise ResearchError(
            "research.attempt_log_storage_unavailable",
            "Research attempt history contains an invalid Core version",
        ) from exc
    anchor_type = str(row["anchor_type"] or "")
    try:
        value = json.loads(row["value_json"])
    except (TypeError, ValueError) as exc:
        raise ResearchError(
            "research.attempt_log_storage_unavailable",
            "Research attempt history contains an invalid Core snapshot",
        ) from exc
    document = {
        "workspace_id": refs.workspace_id,
        "project_id": refs.project_id,
        "namespace": "research_lab",
        "kind": "job_attempt",
        "record_id": attempt_id,
        "version": version,
        "anchor_type": anchor_type,
        "value_json": row["value_json"],
        "value_hash": row["value_hash"],
        "previous_history_hash": row["previous_history_hash"],
        "updated_at": row["updated_at"],
    }
    if (
        version != expected_version
        or anchor_type != expected_anchor_type
        or row["previous_history_hash"] != previous_history_hash
        or not isinstance(value, Mapping)
        or canonical_json_sha256(value) != row["value_hash"]
        or not re.fullmatch(r"[0-9a-f]{64}", str(row["value_hash"] or ""))
        or canonical_json_sha256(document) != row["history_hash"]
    ):
        raise ResearchError(
            "research.attempt_log_storage_unavailable",
            "Research attempt history failed its exact Core revision chain",
        )
    if any(
        value.get(field) != expected
        for field, expected in {
            "job_attempt_id": attempt_id,
            "workspace_id": refs.workspace_id,
            "project_id": refs.project_id,
            "task_id": refs.task_id,
            "run_id": refs.run_id,
        }.items()
    ):
        raise ResearchError(
            "research.attempt_log_storage_unavailable",
            "Research attempt history revision does not bind its exact Core scope",
        )
    if anchor_type == "legacy_snapshot":
        if row["audit_id"] is not None or row["receipt_json"] is not None:
            raise ResearchError(
                "research.attempt_log_storage_unavailable",
                "Research legacy snapshot contains a false Core receipt binding",
            )
    else:
        try:
            receipt = json.loads(row["receipt_json"])
            verified = require_core_receipt(
                receipt,
                trust=receipt_verifier,
                purpose="research.domain-record-commit/v1",
                bindings={
                    "workspace_id": refs.workspace_id,
                    "project_id": refs.project_id,
                    "namespace": "research_lab",
                    "kind": "job_attempt",
                    "record_id": attempt_id,
                    "version": version,
                    "value_hash": row["value_hash"],
                    "history_anchor_type": anchor_type,
                    "previous_history_hash": row["previous_history_hash"],
                    "history_hash": row["history_hash"],
                    "committed": True,
                },
            )
        except ResearchError as exc:
            raise ResearchError(
                "research.attempt_log_storage_unavailable",
                "Research attempt revision failed its Core receipt verification",
            ) from exc
        except (TypeError, ValueError) as exc:
            raise ResearchError(
                "research.attempt_log_storage_unavailable",
                "Research attempt history contains an invalid Core receipt",
            ) from exc
        if (
            verified.get("audit_id") != row["audit_id"]
            or verified.get("value") != value
        ):
            raise ResearchError(
                "research.attempt_log_storage_unavailable",
                "Research attempt revision does not bind its Core Audit receipt",
            )
    return {
        "version": version,
        "anchor_type": anchor_type,
        "updated_at": row["updated_at"],
        "record_hash": row["value_hash"],
        "previous_history_hash": row["previous_history_hash"],
        "history_hash": row["history_hash"],
        "state": value.get("state"),
        "executor": value.get("executor"),
        "heartbeat_at": value.get("heartbeat_at"),
        "checkpoint_id": value.get("checkpoint_id"),
    }


def build_research_read_handlers(
    conn: sqlite3.Connection,
    *,
    runtime_health: Callable[[], Mapping[str, Any]],
    receipt_verifier: CoreReceiptVerifier,
    mounted_write_operations: tuple[str, ...] = (),
) -> dict[str, Callable[[str, CoreRefs], Mapping[str, Any]]]:
    """Return the bounded read operations that have real Core authority today."""

    def settings(resource: str, refs: CoreRefs) -> Mapping[str, Any]:
        return {
            "state": "degraded",
            "template_id": "research_lab",
            "core_project_id": refs.project_id,
            "core_run_id": refs.run_id,
            "read_operations_mounted": True,
            "mutation_operations_mounted": bool(mounted_write_operations),
            "mounted_write_operations": mounted_write_operations,
            "all_declared_mutations_mounted": False,
            "false_success_omitted": True,
        }

    def health(resource: str, refs: CoreRefs) -> Mapping[str, Any]:
        observed = dict(runtime_health())
        ready = observed.get("status") == "ready"
        return {
            "state": "ready" if ready else "degraded",
            "template_id": "research_lab",
            "core_run_id": refs.run_id,
            "runtime": observed,
            "mutation_operations_mounted": bool(mounted_write_operations),
            "mounted_write_operations": mounted_write_operations,
            "all_declared_mutations_mounted": False,
            "false_success_omitted": not ready,
        }

    def approvals(resource: str, refs: CoreRefs) -> Mapping[str, Any]:
        rows = conn.execute(
            """SELECT approval_id,decision,subject_type,subject_id,created_at,decided_at
               FROM approvals
               WHERE task_id=? AND run_id=?
               ORDER BY created_at,approval_id""",
            (refs.task_id, refs.run_id),
        ).fetchall()
        return {
            "state": "ready",
            "core_task_id": refs.task_id,
            "core_run_id": refs.run_id,
            "items": tuple(dict(row) for row in rows),
        }

    def memory(resource: str, refs: CoreRefs) -> Mapping[str, Any]:
        tables = {
            str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        rows = ()
        if "memories" in tables:
            rows = conn.execute(
                """SELECT memory_id,review_status,source_ref,created_at,updated_at
                   FROM memories
                   WHERE workspace_id=? AND project_id=?
                   ORDER BY created_at,memory_id""",
                (refs.workspace_id, refs.project_id),
            ).fetchall()
        candidates = ()
        if "template_core_research_memory_candidates_v1" in tables:
            stored_candidates = conn.execute(
                """SELECT memory_id,review_status,memory_type,canonical_text,
                          confidence,source_artifact_id,source_artifact_sha256,
                          canonical_text_sha256,value_hash,ttl_review_due_at,
                          idempotency_key,workspace_id,project_id,task_id,run_id,
                          actor_id,created_at,updated_at
                   FROM template_core_research_memory_candidates_v1
                   WHERE workspace_id=? AND project_id=?
                   ORDER BY created_at,memory_id""",
                (refs.workspace_id, refs.project_id),
            ).fetchall()
            verified_candidates = []
            for row in stored_candidates:
                candidate = dict(row)
                canonical_text_sha256 = hashlib.sha256(
                    str(candidate["canonical_text"]).encode("utf-8")
                ).hexdigest()
                unsigned = {
                    key: candidate[key]
                    for key in (
                        "memory_id", "workspace_id", "project_id", "task_id",
                        "run_id", "actor_id", "idempotency_key", "memory_type",
                        "canonical_text", "canonical_text_sha256",
                        "source_artifact_id", "source_artifact_sha256", "confidence",
                        "review_status", "ttl_review_due_at", "created_at", "updated_at",
                    )
                }
                if (
                    candidate["canonical_text_sha256"] != canonical_text_sha256
                    or candidate["value_hash"] != canonical_json_sha256(unsigned)
                ):
                    raise ResearchError(
                        "research.memory_candidate_integrity_invalid",
                        "stored memory candidate integrity verification failed",
                    )
                verified_candidates.append({
                    key: value
                    for key, value in candidate.items()
                    if key not in {"canonical_text", "idempotency_key"}
                } | {"source_ref": candidate["source_artifact_id"]})
            candidates = tuple(verified_candidates)
        items = sorted(
            (dict(row) for row in (*rows, *candidates)),
            key=lambda item: (str(item.get("created_at") or ""), str(item["memory_id"])),
        )
        return {
            "state": "ready",
            "policy": "candidate_only",
            "core_project_id": refs.project_id,
            "items": tuple(items),
        }

    def attempt_logs(resource: str, refs: CoreRefs) -> Mapping[str, Any]:
        matched = _ATTEMPT_LOG_RESOURCE.fullmatch(resource)
        if matched is None:
            raise RuntimeError("Research attempt log resource is invalid")
        attempt_id = matched.group(1)
        conn.execute("SAVEPOINT research_attempt_log_read")
        try:
            stored = conn.execute(
                """SELECT value_json,value_hash,version,updated_at
                   FROM template_domain_records_v1
                   WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                     AND kind='job_attempt' AND record_id=?""",
                (refs.workspace_id, refs.project_id, attempt_id),
            ).fetchone()
            if stored is None:
                raise ResearchError(
                    "research.attempt_not_found",
                    "Research attempt is not present in the bound Core project",
                )
            try:
                attempt = json.loads(stored["value_json"])
            except (TypeError, ValueError) as exc:
                raise ResearchError(
                    "research.attempt_log_storage_unavailable",
                    "Research attempt is not a valid Core record",
                ) from exc
            if (
                not isinstance(attempt, Mapping)
                or canonical_json_sha256(attempt) != stored["value_hash"]
                or attempt.get("job_attempt_id") != attempt_id
            ):
                raise ResearchError(
                    "research.attempt_log_storage_unavailable",
                    "Research attempt failed exact Core integrity readback",
                )
            if any(
                attempt.get(field) != expected
                for field, expected in {
                    "workspace_id": refs.workspace_id,
                    "project_id": refs.project_id,
                    "task_id": refs.task_id,
                    "run_id": refs.run_id,
                }.items()
            ):
                raise ResearchError(
                    "research.attempt_scope_mismatch",
                    "Research attempt does not bind the authenticated Core scope",
                )
            rows = conn.execute(
                """SELECT version,anchor_type,value_json,value_hash,
                          previous_history_hash,history_hash,audit_id,receipt_json,updated_at
                   FROM template_domain_record_history_v1
                   WHERE workspace_id=? AND project_id=? AND namespace='research_lab'
                     AND kind='job_attempt' AND record_id=?
                   ORDER BY version
                   LIMIT ?""",
                (
                    refs.workspace_id, refs.project_id, attempt_id,
                    _ATTEMPT_LOG_HISTORY_LIMIT + 1,
                ),
            ).fetchall()
            if not rows or len(rows) > _ATTEMPT_LOG_HISTORY_LIMIT:
                raise ResearchError(
                    "research.attempt_log_unavailable",
                    "Research attempt history is missing or exceeds the bounded Core read limit",
                )
            first_anchor_type = str(rows[0]["anchor_type"] or "")
            complete = first_anchor_type == "genesis"
            if first_anchor_type not in {"genesis", "legacy_snapshot"}:
                raise ResearchError(
                    "research.attempt_log_storage_unavailable",
                    "Research attempt history has no valid Core anchor",
                )
            try:
                expected_version = 1 if complete else int(rows[0]["version"])
            except (TypeError, ValueError) as exc:
                raise ResearchError(
                    "research.attempt_log_storage_unavailable",
                    "Research attempt history contains an invalid Core anchor version",
                ) from exc
            previous_history_hash = "genesis" if complete else "legacy_snapshot"
            collected: list[Mapping[str, Any]] = []
            for index, row in enumerate(rows):
                expected_anchor_type = first_anchor_type if index == 0 else "revision"
                item = _attempt_history_item(
                    row,
                    expected_version=expected_version,
                    previous_history_hash=previous_history_hash,
                    expected_anchor_type=expected_anchor_type,
                    attempt_id=attempt_id,
                    refs=refs,
                    receipt_verifier=receipt_verifier,
                )
                collected.append(item)
                previous_history_hash = str(item["history_hash"])
                expected_version += 1
            items = tuple(collected)
            try:
                version = int(stored["version"])
            except (TypeError, ValueError) as exc:
                raise ResearchError(
                    "research.attempt_log_storage_unavailable",
                    "Research attempt contains an invalid Core version",
                ) from exc
            if (
                version < 1
                or items[-1]["version"] != version
                or items[-1]["record_hash"] != stored["value_hash"]
            ):
                raise ResearchError(
                    "research.attempt_log_storage_unavailable",
                    "Research attempt history does not exactly bind the current Core snapshot",
                )
            result = {
                "state": "ready" if complete else "degraded",
                "core_task_id": refs.task_id,
                "core_run_id": refs.run_id,
                "job_attempt_id": attempt_id,
                "observation_level": (
                    "exact_core_persisted_revisions"
                    if complete
                    else "core_persisted_revisions_since_legacy_snapshot"
                ),
                "history_complete": complete,
                "current": {
                    "state": attempt.get("state"),
                    "executor": attempt.get("executor"),
                    "trial_id": attempt.get("trial_id"),
                    "experiment_id": attempt.get("experiment_id"),
                    "attempt_number": attempt.get("attempt_number"),
                    "heartbeat_at": attempt.get("heartbeat_at"),
                    "checkpoint_id": attempt.get("checkpoint_id"),
                    "version": version,
                    "record_hash": stored["value_hash"],
                    "updated_at": stored["updated_at"],
                },
                "live_executor_stream_mounted": False,
                "raw_prompt_response_omitted": True,
                "items": items,
            }
            if not complete:
                result.update({
                    "legacy_anchor_version": items[0]["version"],
                    "first_exact_version": items[0]["version"] + 1,
                    "false_success_omitted": True,
                })
            conn.execute("RELEASE SAVEPOINT research_attempt_log_read")
            return result
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT research_attempt_log_read")
            conn.execute("RELEASE SAVEPOINT research_attempt_log_read")
            raise

    return {
        "settings": settings,
        "runtime/health": health,
        "approvals": approvals,
        "memory": memory,
        "attempts/logs": attempt_logs,
    }


__all__ = ["build_research_read_handlers", "build_research_write_handlers"]
