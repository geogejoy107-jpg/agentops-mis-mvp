"""Restart-safe Quant research-to-receipt orchestration."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import re
import time
from typing import Any, Mapping

from template_runtime.protocols import RuntimeRequest

from .backtest import DeterministicBacktester, check_risk_limits
from .cache import ContentAddressedCache
from .evidence import build_claims_and_report, validate_report_consistency
from .models import (
    BacktestProtocol,
    BacktestRun,
    CandidateAsset,
    CoreRefs,
    DataCutoff,
    MarketBar,
    MarketDataSnapshot,
    MarketDataSource,
    MarketUniverse,
    PortfolioProposal,
    Position,
    QuantContractError,
    QuantReceipt,
    ResearchThesis,
    RiskLimit,
    RiskDecision,
    SignalDefinition,
    canonical_sha256,
    utc_now,
)
from .memory import QuantMemoryPolicy
from .runtime import AGENT_ROLES
from .portfolio import (
    assess_portfolio_risk,
    build_point_in_time_decision_weights,
    construct_portfolio,
    materialize_risk_decision,
    rank_candidates,
)
from .ports import MisEvidencePort, MisGovernancePort
from .providers import (
    DataRequest,
    MarketDataProvider,
    SnapshotBuilder,
    assert_snapshot_fresh,
)
from .repository import QuantRepository
from .runtime import QuantRuntimeCoordinator
from .trust import (
    CoreReceiptVerifier,
    build_production_core_receipt_verifier,
    require_c0_verifier,
    require_core_receipt,
    require_operator_c0_verifier,
)


_COMMIT = re.compile(r"^[0-9a-f]{40}$")
PHASES = (
    "initialized",
    "snapshot_persisted",
    "research_persisted",
    "portfolio_persisted",
    "risk_passed",
    "backtest_persisted",
    "report_persisted",
    "receipt_persisted",
)
ROLE_OUTPUT_CONTRACTS = {
    "quant_research_lead": {
        "workflow_mode": "governed_research", "seed": 2026,
    },
    "market_data_analyst": {
        "snapshot_policy": "point_in_time", "silent_update": False,
    },
    "fundamental_thematic_analyst": {
        "thesis_status": "candidate",
        "title": "Cross-sectional point-in-time momentum thesis",
        "hypothesis": "Assets with stronger trailing adjusted returns may persist over the next rebalance window.",
    },
    "signal_engineer": {
        "signal_direction": "higher_is_better",
        "formula": "adjusted_close[t-1] / adjusted_close[t-1-lookback] - 1",
        "lookback_sessions": 3,
    },
    "portfolio_constructor": {
        "weighting_method": "equal_weight_top_n", "top_n": 2,
        "cash_weight": 0.0, "risk_budget": 0.2,
    },
    "risk_officer": {
        "enforcement": "fail_closed", "decision": "approve", "violations": [],
    },
    "backtest_reviewer": {
        "review_policy": "deterministic_oos", "decision": "approve",
        "rebalance_every": 2, "transaction_cost_bps": 10.0,
        "slippage_bps": 5.0,
    },
    "report_writer": {
        "report_policy": "evidence_bound", "title": "Quant Research Evidence Report",
    },
    "memory_curator": {
        "memory_action": "candidate_only",
        "statement": "Evidence-bound Quant report completed for the governed snapshot.",
    },
}


def _runtime_output_matches(role: str, output: Any) -> bool:
    if not isinstance(output, Mapping):
        return False
    expected = {
        "schema_version": "quant-agent-output/v1", "role": role,
        **ROLE_OUTPUT_CONTRACTS[role],
    }
    if role in {"risk_officer", "backtest_reviewer"}:
        expected.pop("decision", None)
    if role == "risk_officer":
        expected.pop("violations", None)
        if output.get("decision") not in {"approve", "reject"}:
            return False
        if not isinstance(output.get("violations"), list):
            return False
    if role == "backtest_reviewer" and output.get("decision") not in {"approve", "reject"}:
        return False
    return all(output.get(key) == value for key, value in expected.items())


def _core_authority_binding(
    request: "QuantResearchRequest", action_hash: str
) -> Mapping[str, str]:
    """Immutable authority consumed when the workflow is first initialized."""

    return {
        "schema_version": "quant-core-authority-binding/v1",
        "workspace_id": request.core.workspace_id,
        "project_id": request.core.project_id,
        "identity_id": request.core.identity_id,
        "permission_id": request.core.permission_id,
        "task_id": request.core.task_id,
        "plan_id": request.core.plan_id,
        "run_id": request.core.run_id,
        "prepared_action_id": request.core.prepared_action_id,
        "approval_id": request.core.approval_id,
        "action_hash": action_hash,
        "code_commit": request.code_commit,
    }


class WorkflowInterrupted(RuntimeError):
    """Intentional interruption used to prove checkpoint/restart behavior."""


@dataclass(frozen=True, slots=True)
class QuantResearchRequest:
    workflow_id: str
    core: CoreRefs
    code_commit: str
    universe: MarketUniverse
    source: MarketDataSource
    data_request: DataRequest
    signal_lookback_sessions: int
    portfolio_top_n: int
    cash_weight: float
    risk_budget: float
    risk_limit: RiskLimit
    backtest_start_date: str
    backtest_end_date: str
    out_of_sample_start: str
    rebalance_every: int
    transaction_cost_bps: float
    slippage_bps: float
    benchmark: str
    seed: int = 2026
    annualization: int = 252
    runtime_request: RuntimeRequest | None = None
    max_cost_usd: float = 3.0
    max_runtime_minutes: int = 60
    max_rows: int = 1_000_000
    max_bytes: int = 256 * 1024 * 1024
    snapshot_reference_time: str | None = None
    snapshot_max_age_days: int = 3650

    def __post_init__(self) -> None:
        if not _COMMIT.fullmatch(self.code_commit):
            raise QuantContractError("code_commit must be an exact lowercase Git SHA")
        if self.universe.workspace_id != self.core.workspace_id:
            raise QuantContractError("universe workspace does not match Core refs")
        if self.universe.project_id != self.core.project_id:
            raise QuantContractError("universe project does not match Core refs")
        if self.source.workspace_id != self.core.workspace_id:
            raise QuantContractError("data source workspace does not match Core refs")
        if self.source.project_id != self.core.project_id:
            raise QuantContractError("data source project does not match Core refs")
        if self.risk_limit.workspace_id != self.core.workspace_id:
            raise QuantContractError("risk limit workspace does not match Core refs")
        try:
            cutoff = datetime.fromisoformat(self.data_request.cutoff.replace("Z", "+00:00"))
            backtest_end = datetime.fromisoformat(
                f"{self.backtest_end_date}T23:59:59+00:00"
            )
        except ValueError as exc:
            raise QuantContractError("request cutoff/backtest dates are invalid") from exc
        if cutoff.tzinfo is None:
            raise QuantContractError("request cutoff requires timezone")
        if cutoff.astimezone(timezone.utc) <= backtest_end:
            raise QuantContractError("data cutoff must be after the backtest window")
        if self.runtime_request is None:
            raise QuantContractError("production Quant workflow requires shared runtime execution")
        if (
            self.data_request.max_rows > self.max_rows
            or self.data_request.max_bytes > self.max_bytes
            or self.max_rows < 1
            or self.max_bytes < 1
        ):
            raise QuantContractError("data request exceeds the approved import budget")
        if self.max_cost_usd < 0 or self.max_runtime_minutes < 1:
            raise QuantContractError("invalid execution budget")


@dataclass(frozen=True, slots=True)
class QuantResearchResult:
    receipt: QuantReceipt
    snapshot: MarketDataSnapshot
    candidates: tuple[CandidateAsset, ...]
    portfolio: PortfolioProposal
    backtest: BacktestRun


class QuantResearchService:
    def __init__(
        self,
        *,
        repository: QuantRepository,
        evidence: MisEvidencePort,
        runtime: QuantRuntimeCoordinator | None = None,
        governance: MisGovernancePort,
        memory: QuantMemoryPolicy | None = None,
        data_cache: ContentAddressedCache | None = None,
    ) -> None:
        """Construct production service from a fresh operator-configured root."""

        self._initialize(
            repository=repository,
            evidence=evidence,
            runtime=runtime,
            governance=governance,
            memory=memory,
            core_receipt_verifier=build_production_core_receipt_verifier(),
            data_cache=data_cache,
            operator_configured=True,
        )

    @classmethod
    def _for_tests(
        cls,
        *,
        repository: QuantRepository,
        evidence: MisEvidencePort,
        governance: MisGovernancePort,
        core_receipt_verifier: CoreReceiptVerifier,
        runtime: QuantRuntimeCoordinator | None = None,
        memory: QuantMemoryPolicy | None = None,
        data_cache: ContentAddressedCache | None = None,
    ) -> "QuantResearchService":
        """Explicit test-only composition; never exported as a production entrypoint."""

        instance = cls.__new__(cls)
        instance._initialize(
            repository=repository,
            evidence=evidence,
            runtime=runtime,
            governance=governance,
            memory=memory,
            core_receipt_verifier=core_receipt_verifier,
            data_cache=data_cache,
            operator_configured=False,
        )
        return instance

    def _initialize(
        self,
        *,
        repository: QuantRepository,
        evidence: MisEvidencePort,
        runtime: QuantRuntimeCoordinator | None,
        governance: MisGovernancePort,
        memory: QuantMemoryPolicy | None,
        core_receipt_verifier: CoreReceiptVerifier,
        data_cache: ContentAddressedCache | None,
        operator_configured: bool,
    ) -> None:
        self.repository = repository
        self.evidence = evidence
        self.runtime = runtime
        self.governance = governance
        self.memory = memory
        self.__core_receipt_verifier = require_c0_verifier(core_receipt_verifier)
        self.__operator_configured = operator_configured
        repository.core_receipt_verifier = self.__core_receipt_verifier
        if memory is not None:
            memory._bind_authority_root(self.__core_receipt_verifier)
        self.data_cache = data_cache
        self.snapshot_builder = SnapshotBuilder._for_authority_root(
            self.__core_receipt_verifier
        )
        self.backtester = DeterministicBacktester()

    def _refresh_authority_consumers(self) -> None:
        verifier = self.__core_receipt_verifier
        if self.__operator_configured:
            verifier = require_operator_c0_verifier(verifier)
        else:
            verifier = require_c0_verifier(verifier)
        self.repository.core_receipt_verifier = verifier
        if self.memory is not None:
            self.memory._bind_authority_root(verifier)
        self.snapshot_builder._bind_authority_root(verifier)

    def run(
        self,
        *,
        request: QuantResearchRequest,
        provider: MarketDataProvider,
        interrupt_after_phase: str | None = None,
    ) -> QuantResearchResult:
        self._refresh_authority_consumers()
        started = time.monotonic()
        action_hash = canonical_sha256(request)
        authority_binding = _core_authority_binding(request, action_hash)
        checkpoint = (
            self.repository.load_checkpoint(
                request.workflow_id, request.core.workspace_id, request.core.project_id
            )
            if self.repository.current_schema_version() > 0 else None
        )
        if checkpoint and (
            checkpoint["project_id"] != request.core.project_id
            or checkpoint["run_id"] != request.core.run_id
        ):
            raise QuantContractError("workflow checkpoint is bound to another Core context")
        if checkpoint and checkpoint["state"].get("core_authority_binding") != authority_binding:
            raise QuantContractError(
                "workflow checkpoint Core authority binding differs from the consumed action"
            )
        budget_envelope = self.governance.reserve_budget(
            workspace_id=request.core.workspace_id, project_id=request.core.project_id,
            run_id=request.core.run_id, max_cost_usd=request.max_cost_usd,
            max_runtime_minutes=request.max_runtime_minutes, max_rows=request.max_rows,
            max_bytes=request.max_bytes, action_hash=action_hash,
        )
        expected_budget = {
            "workspace_id": request.core.workspace_id,
            "project_id": request.core.project_id, "run_id": request.core.run_id,
            "action_hash": action_hash, "reserved": True,
            "max_cost_usd": request.max_cost_usd,
            "max_runtime_minutes": request.max_runtime_minutes,
            "max_rows": request.max_rows, "max_bytes": request.max_bytes,
        }
        require_core_receipt(
            budget_envelope, verifier=self.__core_receipt_verifier,
            purpose="quant.core.budget.reserve", bindings=expected_budget,
        )
        consume_action = checkpoint is None
        context_envelope = self.governance.verify_execution_context(
            workspace_id=request.core.workspace_id, project_id=request.core.project_id,
            identity_id=request.core.identity_id, permission_id=request.core.permission_id,
            task_id=request.core.task_id, plan_id=request.core.plan_id, run_id=request.core.run_id,
            prepared_action_id=request.core.prepared_action_id, approval_id=request.core.approval_id,
            action_hash=action_hash, code_commit=request.code_commit,
            required_permission="quant_research.permission.execute",
            consume=consume_action,
        )
        required_context = {
            "workspace_id": request.core.workspace_id,
            "project_id": request.core.project_id, "task_id": request.core.task_id,
            "identity_id": request.core.identity_id,
            "permission_id": request.core.permission_id,
            "plan_id": request.core.plan_id, "run_id": request.core.run_id,
            "prepared_action_id": request.core.prepared_action_id,
            "approval_id": request.core.approval_id, "action_hash": action_hash,
            "code_commit": request.code_commit,
            "permission": "quant_research.permission.execute",
            "prepared_action_status": "approved", "approval_status": "approved",
            "plan_verified": True, "run_status": "running",
            "permission_decision": "allow",
            "task_project_id": request.core.project_id,
            "plan_task_id": request.core.task_id,
            "run_plan_id": request.core.plan_id,
            "run_project_id": request.core.project_id,
            "run_identity_id": request.core.identity_id,
            "permission_identity_id": request.core.identity_id,
        }
        required_context[
            "consume_once" if consume_action else "consumed_by_run"
        ] = True
        require_core_receipt(
            context_envelope, verifier=self.__core_receipt_verifier,
            purpose="quant.core.execution.consume", bindings=required_context,
        )
        self.repository.migrate()
        version = int(checkpoint["version"]) if checkpoint else 0
        state = dict(checkpoint["state"]) if checkpoint else {}
        if not checkpoint:
            state["core_authority_binding"] = dict(authority_binding)
        prefix = f"quant_research:{request.core.run_id}:{request.workflow_id}"
        if not checkpoint:
            version = self._checkpoint(request, "initialized", state, version)
            self._interrupt("initialized", interrupt_after_phase)

        runtime_receipt_ids: tuple[str, ...] = tuple(state.get("runtime_receipt_ids", ()))
        runtime_pass = bool(state.get("runtime_integration_pass", False))
        runtime_output_hashes: tuple[str, ...] = tuple(state.get("runtime_output_hashes", ()))
        runtime_structured_outputs = dict(state.get("runtime_structured_outputs", {}))
        runtime_reference_bindings = list(state.get("runtime_reference_bindings", ()))
        if not runtime_receipt_ids:
            if self.runtime is None or request.runtime_request is None:
                raise QuantContractError("shared runtime coordinator is required")
            base = request.runtime_request
            if (base.workspace_id, base.project_id, base.run_id, base.template_id) != (
                request.core.workspace_id, request.core.project_id, request.core.run_id, "quant_research"
            ):
                raise QuantContractError("runtime request is not bound to Quant Core context")
            verified_runtime = []
            def verify_runtime_role(
                role: str, role_request: RuntimeRequest, receipt: Any
            ) -> None:
                expected_request_id = role_request.runtime_request_id
                envelope = self.governance.verify_runtime_receipt(
                    receipt=receipt, workspace_id=request.core.workspace_id,
                    run_id=request.core.run_id, expected_role=role,
                    expected_request_id=expected_request_id, provider=base.provider,
                    model=base.model, policy_hash=base.policy_hash,
                )
                raw_payload = envelope.get("payload") if isinstance(envelope, Mapping) else None
                if not isinstance(raw_payload, Mapping):
                    raise QuantContractError("runtime receipt envelope lacks a payload")
                output_hash = raw_payload.get("output_hash")
                output = raw_payload.get("structured_output")
                expected = {"runtime_receipt_id": receipt.runtime_receipt_id,
                            "runtime_request_id": expected_request_id,
                            "request_hash": receipt.request_hash,
                            "revision": receipt.revision,
                            "previous_receipt_hash": receipt.previous_receipt_hash,
                            "state": receipt.state.value,
                            "role": role, "run_id": request.core.run_id,
                            "output_ref": receipt.output_ref, "provider": base.provider,
                            "model": base.model, "policy_hash": base.policy_hash,
                            "upstream_version": receipt.upstream_version,
                            "output_schema_version": "quant-agent-output/v1",
                            "receipt_hash": receipt.receipt_hash,
                            "cost_usd": receipt.cost_usd,
                            "input_tokens": receipt.input_tokens,
                            "output_tokens": receipt.output_tokens,
                            "reasoning_tokens": receipt.reasoning_tokens,
                            "checkpoint_ref": receipt.checkpoint_ref,
                            "event_ids": receipt.event_ids,
                            "tool_call_ids": receipt.tool_call_ids,
                            "approval_ids": receipt.approval_ids,
                            "latency_ms": receipt.latency_ms,
                            "created_at": receipt.created_at,
                            "error_code": None,
                            "output_hash": output_hash,
                            "structured_output": output}
                item = require_core_receipt(
                    envelope, verifier=self.__core_receipt_verifier,
                    purpose="quant.core.runtime.receipt", bindings=expected,
                )
                if not _runtime_output_matches(role, output) or canonical_sha256(output) != output_hash:
                    raise QuantContractError(f"runtime role {role} structured output is invalid")
                runtime_structured_outputs[role] = dict(output)
                runtime_reference_bindings.append({
                    "runtime_receipt_id": receipt.runtime_receipt_id,
                    "request_hash": receipt.request_hash,
                    "revision": receipt.revision,
                    "previous_receipt_hash": receipt.previous_receipt_hash,
                    "state": receipt.state.value,
                    "output_hash": output_hash, "expected_role": role,
                    "expected_request_id": expected_request_id,
                    "provider": base.provider, "model": base.model,
                    "policy_hash": base.policy_hash,
                    "upstream_version": receipt.upstream_version,
                    "output_schema_version": receipt.output_schema_version,
                    "receipt_hash": receipt.receipt_hash, "cost_usd": receipt.cost_usd,
                    "input_tokens": receipt.input_tokens,
                    "output_tokens": receipt.output_tokens,
                    "reasoning_tokens": receipt.reasoning_tokens,
                    "trust_store_hash": item["trust_store_hash"],
                    "output_ref": receipt.output_ref,
                    "checkpoint_ref": receipt.checkpoint_ref,
                    "event_ids": tuple(receipt.event_ids),
                    "tool_call_ids": tuple(receipt.tool_call_ids),
                    "approval_ids": tuple(receipt.approval_ids),
                    "latency_ms": receipt.latency_ms,
                    "created_at": receipt.created_at,
                    "error_code": None,
                })
                verified_runtime.append(item)
            runtime_receipts = self.runtime.run_team(
                base, max_cost_usd=request.max_cost_usd,
                deadline_monotonic=started + request.max_runtime_minutes * 60,
                verify_receipt=verify_runtime_role,
            )
            runtime_cost = sum(receipt.cost_usd for receipt in runtime_receipts)
            runtime_minutes = (time.monotonic() - started) / 60
            if runtime_cost > request.max_cost_usd or runtime_minutes > request.max_runtime_minutes:
                raise QuantContractError("runtime cost/time budget exceeded")
            runtime_receipt_ids = tuple(receipt.runtime_receipt_id for receipt in runtime_receipts)
            runtime_output_hashes = tuple(str(item.get("output_hash", "")) for item in verified_runtime)
            if any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in runtime_output_hashes):
                raise QuantContractError("runtime structured outputs require verified content hashes")
            runtime_pass = True
            state.update(
                runtime_receipt_ids=list(runtime_receipt_ids),
                runtime_output_hashes=list(runtime_output_hashes),
                runtime_structured_outputs=runtime_structured_outputs,
                runtime_reference_bindings=runtime_reference_bindings,
                runtime_integration_pass=True,
            )
        elif runtime_pass:
            if (
                len(runtime_receipt_ids) != len(AGENT_ROLES)
                or len(runtime_output_hashes) != len(AGENT_ROLES)
            ):
                raise QuantContractError("checkpoint runtime receipt set is incomplete")
            verified_outputs: list[str] = []
            if len(runtime_reference_bindings) != len(AGENT_ROLES):
                raise QuantContractError("checkpoint runtime bindings are incomplete")
            for role, receipt_id, output_hash, binding in zip(
                AGENT_ROLES, runtime_receipt_ids, runtime_output_hashes,
                runtime_reference_bindings, strict=True,
            ):
                envelope = self.governance.verify_runtime_reference(
                    runtime_receipt_id=receipt_id,
                    workspace_id=request.core.workspace_id,
                    run_id=request.core.run_id,
                    output_hash=output_hash,
                    **{key: binding[key] for key in (
                        "expected_role", "expected_request_id", "provider", "model",
                        "policy_hash", "upstream_version", "output_schema_version",
                        "receipt_hash", "cost_usd", "input_tokens", "output_tokens",
                        "reasoning_tokens", "trust_store_hash", "output_ref",
                        "checkpoint_ref", "event_ids", "tool_call_ids", "approval_ids",
                        "latency_ms", "created_at", "request_hash", "revision",
                        "previous_receipt_hash", "state", "error_code",
                    )},
                )
                expected = {
                    "runtime_receipt_id": receipt_id,
                    "run_id": request.core.run_id,
                    "output_hash": output_hash,
                    **binding,
                }
                require_core_receipt(
                    envelope, verifier=self.__core_receipt_verifier,
                    purpose="quant.core.runtime.reference", bindings=expected,
                )
                verified_outputs.append(output_hash)
            if tuple(verified_outputs) != runtime_output_hashes:
                raise QuantContractError("checkpoint runtime outputs are incomplete")

        if not runtime_pass or len(runtime_output_hashes) != len(AGENT_ROLES):
            raise QuantContractError("all nine verified role outputs are required")
        role_outputs = dict(zip(AGENT_ROLES, runtime_output_hashes, strict=True))
        for role, output_hash in role_outputs.items():
            output = runtime_structured_outputs.get(role)
            if not _runtime_output_matches(role, output) or canonical_sha256(output) != output_hash:
                raise QuantContractError(f"runtime role {role} output binding is incomplete")
        runtime_parameters = {
            "seed": runtime_structured_outputs["quant_research_lead"]["seed"],
            "signal_lookback_sessions": runtime_structured_outputs["signal_engineer"]["lookback_sessions"],
            "portfolio_top_n": runtime_structured_outputs["portfolio_constructor"]["top_n"],
            "cash_weight": runtime_structured_outputs["portfolio_constructor"]["cash_weight"],
            "risk_budget": runtime_structured_outputs["portfolio_constructor"]["risk_budget"],
            "rebalance_every": runtime_structured_outputs["backtest_reviewer"]["rebalance_every"],
            "transaction_cost_bps": runtime_structured_outputs["backtest_reviewer"]["transaction_cost_bps"],
            "slippage_bps": runtime_structured_outputs["backtest_reviewer"]["slippage_bps"],
        }
        if any(getattr(request, key) != value for key, value in runtime_parameters.items()):
            raise QuantContractError("runtime team parameters do not bind the governed request")

        snapshot = self._load_snapshot(
            state, request.core.workspace_id, request.core.project_id
        )
        if snapshot is None:
            placeholder_artifact = "art_quant_snapshot_pending"
            snapshot, quality = self.snapshot_builder.build(
                provider=provider,
                request=request.data_request,
                source=request.source,
                universe=request.universe,
                artifact_id=placeholder_artifact,
                official_authority=self.governance,
                run_id=request.core.run_id,
                runtime_output_hashes={
                    role: role_outputs[role]
                    for role in ("quant_research_lead", "market_data_analyst")
                },
                cache=self.data_cache,
            )
            snapshot_artifact_id = self._create_artifact(
                run_id=request.core.run_id,
                kind="quant_market_data_snapshot",
                content_hash=snapshot.content_hash,
                content={
                    "schema_version": "quant-market-snapshot/v1",
                    "dataset_id": request.data_request.dataset_id,
                    "cutoff": snapshot.cutoff,
                    "source_version": snapshot.source_version,
                    "bars": snapshot.bars,
                    "runtime_output_hashes": {
                        role: role_outputs[role]
                        for role in ("quant_research_lead", "market_data_analyst")
                    },
                },
                summary="Immutable point-in-time Quant market data snapshot; rows omitted from ledger summary.",
                metadata={
                    "snapshot_id": snapshot.snapshot_id,
                    "row_count": snapshot.row_count,
                    "cutoff": snapshot.cutoff,
                    "source_mode": snapshot.source_mode,
                    "quality_report_hash": snapshot.quality_report_hash,
                    "official_receipt_id": request.source.official_receipt_id,
                    "role_output_hashes": {
                        role: role_outputs[role]
                        for role in ("quant_research_lead", "market_data_analyst")
                    },
                },
                idempotency_key=f"{prefix}:snapshot_artifact",
            )
            snapshot = replace(snapshot, artifact_id=snapshot_artifact_id)
            cutoff = DataCutoff(
                cutoff_id=f"qco_{canonical_sha256((snapshot.snapshot_id, snapshot.cutoff))[:24]}",
                workspace_id=request.core.workspace_id,
                project_id=request.core.project_id,
                snapshot_id=snapshot.snapshot_id,
                effective_at=snapshot.cutoff,
            )
            self.repository.put_immutable(request.universe)
            self.repository.put_immutable(request.source)
            self.repository.put_immutable(snapshot)
            self.repository.put_immutable(cutoff)
            snapshot_eval_id = self._create_evaluation(
                run_id=request.core.run_id,
                evaluator="quant_research.data_quality/v1",
                passed=quality.passed,
                summary="Snapshot schema, duplicates, missing sessions, cutoff and corporate actions validated.",
                artifact_ids=(snapshot_artifact_id,),
                metadata={
                    "quality_report_hash": snapshot.quality_report_hash,
                    "row_count": quality.row_count,
                    "duplicates": quality.duplicates,
                    "future_availability_rows": quality.future_availability_rows,
                },
                idempotency_key=f"{prefix}:snapshot_quality",
            )
            state.update(
                snapshot_id=snapshot.snapshot_id,
                snapshot_artifact_id=snapshot_artifact_id,
                snapshot_evaluation_id=snapshot_eval_id,
                official_receipt_verified=(snapshot.source_mode == "official"),
            )
            version = self._checkpoint(request, "snapshot_persisted", state, version)
            self._interrupt("snapshot_persisted", interrupt_after_phase)

        if request.snapshot_reference_time is not None:
            assert_snapshot_fresh(
                snapshot,
                reference_time=request.snapshot_reference_time,
                max_age_days=request.snapshot_max_age_days,
            )

        signal = SignalDefinition(
            signal_id=f"qsg_{canonical_sha256((request.workflow_id, 'momentum', role_outputs['fundamental_thematic_analyst'], role_outputs['signal_engineer']))[:24]}",
            workspace_id=request.core.workspace_id,
            project_id=request.core.project_id,
            name="point_in_time_momentum",
            formula=str(runtime_structured_outputs["signal_engineer"]["formula"]),
            lookback_sessions=int(runtime_parameters["signal_lookback_sessions"]),
            direction=str(runtime_structured_outputs["signal_engineer"]["signal_direction"]),
            protocol_hash=canonical_sha256({
                "formula": "point_in_time_momentum/v1",
                "lookback": request.signal_lookback_sessions,
                "snapshot_id": snapshot.snapshot_id,
                "runtime_output_hashes": runtime_output_hashes,
            }),
        )
        thesis = ResearchThesis(
            thesis_id=f"qth_{canonical_sha256((request.workflow_id, snapshot.snapshot_id))[:24]}",
            workspace_id=request.core.workspace_id,
            project_id=request.core.project_id,
            run_id=request.core.run_id,
            title=str(runtime_structured_outputs["fundamental_thematic_analyst"]["title"]),
            hypothesis=str(runtime_structured_outputs["fundamental_thematic_analyst"]["hypothesis"]),
            snapshot_id=snapshot.snapshot_id,
            cutoff=snapshot.cutoff,
            status=str(runtime_structured_outputs["fundamental_thematic_analyst"]["thesis_status"]),
            runtime_output_hashes={
                role: role_outputs[role]
                for role in (
                    "quant_research_lead",
                    "fundamental_thematic_analyst",
                    "signal_engineer",
                )
            },
        )
        candidates = rank_candidates(
            snapshot=snapshot,
            signal=signal,
            workspace_id=request.core.workspace_id,
            project_id=request.core.project_id,
            evidence_artifact_id=snapshot.artifact_id,
        )
        if not state.get("research_persisted"):
            self.repository.put_immutable(thesis)
            self.repository.put_immutable(signal)
            for candidate in candidates:
                self.repository.put_immutable(candidate)
            state["research_persisted"] = True
            version = self._checkpoint(request, "research_persisted", state, version)
            self._interrupt("research_persisted", interrupt_after_phase)

        decision_weights = build_point_in_time_decision_weights(
            snapshot=snapshot, start_date=request.backtest_start_date,
            end_date=request.backtest_end_date,
            lookback_sessions=int(runtime_parameters["signal_lookback_sessions"]),
            rebalance_every=int(runtime_parameters["rebalance_every"]),
            top_n=int(runtime_parameters["portfolio_top_n"]),
            cash_weight=float(runtime_parameters["cash_weight"]),
            seed=int(runtime_parameters["seed"]),
        )
        latest_weights = decision_weights[sorted(decision_weights)[-1]]
        proposal_candidates = tuple(
            item for item in candidates if item.symbol in latest_weights
        )
        computed_proposal = construct_portfolio(
            proposal_id=f"qpp_{canonical_sha256((request.workflow_id, snapshot.snapshot_id, 'portfolio'))[:24]}",
            workspace_id=request.core.workspace_id,
            project_id=request.core.project_id,
            run_id=request.core.run_id,
            candidates=proposal_candidates,
            snapshot=snapshot,
            top_n=int(runtime_parameters["portfolio_top_n"]),
            cash_weight=float(runtime_parameters["cash_weight"]),
            risk_budget=float(runtime_parameters["risk_budget"]),
            runtime_output_hash=role_outputs["portfolio_constructor"],
            decision_weights=decision_weights,
        )
        if not state.get("portfolio_persisted"):
            for position in computed_proposal.positions:
                self.repository.put_immutable(position)
            self.repository.put_immutable(request.risk_limit)
            state["portfolio_persisted"] = True
            version = self._checkpoint(request, "portfolio_persisted", state, version)
            self._interrupt("portfolio_persisted", interrupt_after_phase)

        risk_runtime_output = runtime_structured_outputs["risk_officer"]
        if (
            risk_runtime_output.get("decision") != "approve"
            or tuple(risk_runtime_output.get("violations", ()))
        ):
            raise QuantContractError("Risk Officer rejected the governed portfolio")
        risk_receipt_id = runtime_receipt_ids[AGENT_ROLES.index("risk_officer")]
        risk_output_hash = runtime_output_hashes[AGENT_ROLES.index("risk_officer")]
        if state.get("risk_passed"):
            proposal, risk_decision = self._load_approved_portfolio(
                state=state,
                workspace_id=request.core.workspace_id,
                project_id=request.core.project_id,
                run_id=request.core.run_id,
                snapshot=snapshot,
                risk_limit=request.risk_limit,
                snapshot_artifact_id=snapshot.artifact_id,
                risk_runtime_receipt_id=risk_receipt_id,
                risk_runtime_output_hash=risk_output_hash,
                idempotency_prefix=prefix,
            )
            if (
                proposal.proposal_id != computed_proposal.proposal_id
                or proposal.proposal_hash != computed_proposal.proposal_hash
            ):
                raise QuantContractError(
                    "durable Risk Officer-approved proposal differs from governed recomputation"
                )
        else:
            proposal = computed_proposal
            assessment = assess_portfolio_risk(
                proposal, request.risk_limit, snapshot=snapshot
            )
            proposal_artifact_id = self._create_artifact(
                run_id=request.core.run_id,
                kind="quant_portfolio_proposal",
                content_hash=proposal.proposal_hash,
                content=proposal.execution_payload,
                summary="Exact pre-approval portfolio proposal and decision schedule.",
                metadata={
                    "proposal_id": proposal.proposal_id,
                    "proposal_hash": proposal.proposal_hash,
                    "snapshot_id": proposal.snapshot_id,
                    "workspace_id": proposal.workspace_id,
                    "project_id": proposal.project_id,
                    "run_id": proposal.run_id,
                },
                idempotency_key=f"{prefix}:portfolio_proposal_artifact",
            )
            risk_eval_id = self._create_evaluation(
                run_id=request.core.run_id,
                evaluator="quant_research.risk_officer/v1",
                passed=assessment.passed,
                summary="Pre-backtest concentration, sector, turnover, cash and stress policy evaluated.",
                artifact_ids=(snapshot.artifact_id, proposal_artifact_id),
                metadata={
                    "proposal_id": proposal.proposal_id,
                    "proposal_hash": proposal.proposal_hash,
                    "workspace_id": proposal.workspace_id,
                    "project_id": proposal.project_id,
                    "policy_hash": assessment.policy_hash,
                    "violation_count": len(assessment.violations),
                    "stress_scenario_count": len(assessment.stress_losses),
                    "risk_officer_required": True,
                },
                idempotency_key=f"{prefix}:risk_officer",
            )
            risk_decision = materialize_risk_decision(
                proposal=proposal,
                assessment=assessment,
                evaluation_id=risk_eval_id,
                risk_officer_agent_id="quant_research.risk_officer",
                runtime_receipt_id=risk_receipt_id,
                runtime_output_hash=risk_output_hash,
            )
            if not risk_decision.passed:
                raise QuantContractError("Risk Officer rejected portfolio: " + ", ".join(risk_decision.violations))
            proposal = replace(proposal, risk_evaluation_id=risk_eval_id)
            self.repository.put_immutable(proposal)
            self.repository.put_immutable(risk_decision)
            state.update(
                risk_passed=True,
                proposal_id=proposal.proposal_id,
                proposal_hash=proposal.proposal_hash,
                proposal_artifact_id=proposal_artifact_id,
                risk_decision_id=risk_decision.decision_id,
                risk_decision_hash=risk_decision.risk_decision_hash,
                risk_evaluation_id=risk_eval_id,
            )
            version = self._checkpoint(request, "risk_passed", state, version)
            self._interrupt("risk_passed", interrupt_after_phase)

        risk_eval_id = risk_decision.evaluation_id

        protocol = BacktestProtocol(
            protocol_id=f"qbp_{canonical_sha256((request.workflow_id, snapshot.snapshot_id, 'protocol'))[:24]}",
            workspace_id=request.core.workspace_id,
            project_id=request.core.project_id,
            version="1.0.0",
            snapshot_id=snapshot.snapshot_id,
            cutoff=snapshot.cutoff,
            proposal_id=proposal.proposal_id,
            proposal_hash=proposal.proposal_hash,
            risk_decision_id=risk_decision.decision_id,
            risk_decision_hash=risk_decision.risk_decision_hash,
            risk_evaluation_id=risk_decision.evaluation_id,
            start_date=request.backtest_start_date,
            end_date=request.backtest_end_date,
            lookback_sessions=int(runtime_parameters["signal_lookback_sessions"]),
            rebalance_every=int(runtime_parameters["rebalance_every"]),
            top_n=int(runtime_parameters["portfolio_top_n"]),
            benchmark=request.benchmark,
            transaction_cost_bps=float(runtime_parameters["transaction_cost_bps"]),
            slippage_bps=float(runtime_parameters["slippage_bps"]),
            annualization=request.annualization,
            seed=int(runtime_parameters["seed"]),
            out_of_sample_start=request.out_of_sample_start,
            runtime_output_hashes=(
                role_outputs["risk_officer"],
                role_outputs["backtest_reviewer"],
            ),
        )
        computation = self.backtester.compute(
            snapshot=snapshot, protocol=protocol, approved_proposal=proposal,
            risk_limit=request.risk_limit, risk_decision=risk_decision,
        )
        if runtime_structured_outputs["backtest_reviewer"].get("decision") != "approve":
            raise QuantContractError("Backtest Reviewer rejected the governed protocol")
        backtest_artifact_id = self._create_artifact(
            run_id=request.core.run_id,
            kind="quant_backtest",
            content_hash=computation.deterministic_hash,
            content={
                "schema_version": "quant-backtest-computation/v1",
                "snapshot_hash": snapshot.content_hash,
                "protocol_hash": protocol.protocol_hash,
                "proposal_id": proposal.proposal_id,
                "proposal_hash": proposal.proposal_hash,
                "risk_decision_id": risk_decision.decision_id,
                "risk_decision_hash": risk_decision.risk_decision_hash,
                "risk_evaluation_id": risk_decision.evaluation_id,
                "equity_curve": computation.equity_curve,
                "benchmark_curve": computation.benchmark_curve,
                "trades": computation.raw_trades,
                "metrics": computation.metrics,
            },
            summary="Deterministic backtest curves, trades and metrics; numeric body stored in governed artifact.",
            metadata={
                "snapshot_hash": snapshot.content_hash,
                "cutoff": snapshot.cutoff,
                "protocol_hash": protocol.protocol_hash,
                "proposal_id": proposal.proposal_id,
                "proposal_hash": proposal.proposal_hash,
                "risk_decision_id": risk_decision.decision_id,
                "risk_decision_hash": risk_decision.risk_decision_hash,
                "cost_bps": request.transaction_cost_bps,
                "slippage_bps": request.slippage_bps,
                "source_mode": snapshot.source_mode,
                "backtest_reviewer_output_hash": role_outputs["backtest_reviewer"],
            },
            idempotency_key=f"{prefix}:backtest_artifact",
        )
        backtest = self.backtester.materialize(
            computation=computation,
            protocol=protocol,
            workspace_id=request.core.workspace_id,
            project_id=request.core.project_id,
            run_id=request.core.run_id,
            code_commit=request.code_commit,
            source_mode=snapshot.source_mode,
            risk_decision=risk_decision,
            artifact_id=backtest_artifact_id,
        )
        realized_violations = check_risk_limits(
            backtest, request.risk_limit.max_drawdown, request.risk_limit.max_volatility
        )
        backtest_eval_id = self._create_evaluation(
            run_id=request.core.run_id,
            evaluator="quant_research.backtest_reviewer/v1",
            passed=not realized_violations,
            summary="Determinism, cost, out-of-sample and realized risk checks evaluated.",
            artifact_ids=(backtest_artifact_id,),
            metadata={
                "deterministic_hash": computation.deterministic_hash,
                "proposal_hash": proposal.proposal_hash,
                "risk_decision_hash": risk_decision.risk_decision_hash,
                "oos_observation_count": len(computation.out_of_sample_returns),
                "realized_violation_count": len(realized_violations),
                "future_leakage_guard": True,
                "survivorship_policy": protocol.survivorship_policy,
                "backtest_reviewer_output_hash": role_outputs["backtest_reviewer"],
            },
            idempotency_key=f"{prefix}:backtest_review",
        )
        if realized_violations:
            raise QuantContractError("realized risk limits failed: " + ", ".join(realized_violations))
        if not state.get("backtest_persisted"):
            self.repository.put_immutable(protocol)
            for trade in backtest.trades:
                self.repository.put_immutable(trade)
            for metric in backtest.metrics:
                self.repository.put_immutable(metric)
            self.repository.put_immutable(backtest)
            state.update(
                backtest_persisted=True,
                backtest_run_id=backtest.backtest_run_id,
                backtest_artifact_id=backtest_artifact_id,
                backtest_evaluation_id=backtest_eval_id,
            )
            version = self._checkpoint(request, "backtest_persisted", state, version)
            self._interrupt("backtest_persisted", interrupt_after_phase)

        limitations = [
            "Historical research does not predict future performance.",
            "The strategy is research-only and cannot execute broker orders.",
        ]
        if snapshot.source_mode != "official":
            limitations.append(
                "Official competition/target data was unavailable; this receipt is reference-path evidence only."
            )
        if not runtime_pass:
            limitations.append(
                "Shared openJiuwen team execution was not run; deterministic domain-engine evidence only."
            )
        claims, report, claim_eval_ids = build_claims_and_report(
            workspace_id=request.core.workspace_id,
            project_id=request.core.project_id,
            run_id=request.core.run_id,
            backtest=backtest,
            snapshot_hash=snapshot.content_hash,
            proposal_hash=proposal.proposal_hash,
            risk_decision_hash=risk_decision.risk_decision_hash,
            evidence=self.evidence,
            core_receipt_verifier=self.__core_receipt_verifier,
            limitations=limitations,
            idempotency_prefix=prefix,
            report_writer_output_hash=role_outputs["report_writer"],
            title=str(runtime_structured_outputs["report_writer"]["title"]),
        )
        validate_report_consistency(report, claims, backtest)
        if self.memory is None:
            raise QuantContractError("MIS Core memory candidate port is required")
        memory_candidate_id = self.memory.propose(
            workspace_id=request.core.workspace_id,
            project_id=request.core.project_id,
            run_id=request.core.run_id,
            statement=(
                f"{runtime_structured_outputs['memory_curator']['statement']} "
                f"memory_curator_output={role_outputs['memory_curator']}."
            ),
            source_refs=(
                snapshot.artifact_id, str(state["proposal_artifact_id"]),
                backtest_artifact_id, report.report_artifact_id,
                runtime_receipt_ids[AGENT_ROLES.index("memory_curator")],
            ),
            snapshot_hash=snapshot.content_hash,
            protocol_hash=protocol.protocol_hash,
            idempotency_key=f"{prefix}:memory_candidate",
        )
        if not state.get("report_persisted"):
            for claim in claims:
                self.repository.put_immutable(claim)
            self.repository.put_immutable(report)
            state.update(report_persisted=True, report_id=report.report_id)
            version = self._checkpoint(request, "report_persisted", state, version)
            self._interrupt("report_persisted", interrupt_after_phase)

        audit_id = self._create_audit(
            run_id=request.core.run_id,
            event_type="quant_research.workflow.completed",
            summary="Quant research workflow completed its available domain path with external gates stated explicitly.",
            refs=(
                snapshot.artifact_id, str(state["proposal_artifact_id"]),
                backtest_artifact_id, report.report_artifact_id,
            ),
            metadata={
                "snapshot_hash": snapshot.content_hash,
                "protocol_hash": protocol.protocol_hash,
                "proposal_id": proposal.proposal_id,
                "proposal_hash": proposal.proposal_hash,
                "risk_decision_id": risk_decision.decision_id,
                "risk_decision_hash": risk_decision.risk_decision_hash,
                "source_mode": snapshot.source_mode,
                "official_data_integration_pass": (
                    snapshot.source_mode == "official"
                    and provider.__class__.__name__ == "HttpsOfficialProvider"
                    and bool(request.source.official_receipt_id)
                    and bool(snapshot.official_verification_receipt_id)
                    and bool(snapshot.official_verification_receipt_hash)
                    and bool(snapshot.official_data_binding_hash)
                ),
                "runtime_integration_pass": runtime_pass,
                "live_trading": False,
                "raw_prompt_response_omitted": True,
            },
            idempotency_key=f"{prefix}:completion_audit",
        )
        artifact_ids = (
            snapshot.artifact_id, str(state["proposal_artifact_id"]),
            backtest_artifact_id, report.report_artifact_id,
        )
        evaluation_ids = (
            str(state["snapshot_evaluation_id"]),
            risk_eval_id,
            backtest_eval_id,
            *claim_eval_ids,
        )
        if snapshot.source_mode == "official" and state.get(
            "official_receipt_verified"
        ) is not True:
            raise QuantContractError(
                "official snapshot checkpoint lacks trusted receipt verification"
            )
        official_pass = (
            snapshot.source_mode == "official"
            and provider.__class__.__name__ == "HttpsOfficialProvider"
            and bool(request.source.official_receipt_id)
            and bool(snapshot.official_verification_receipt_id)
            and bool(snapshot.official_verification_receipt_hash)
            and bool(snapshot.official_data_binding_hash)
            and state.get("official_receipt_verified") is True
        )
        receipt_payload = {
            "schema_version": "quant-receipt/v1",
            "workspace_id": request.core.workspace_id,
            "project_id": request.core.project_id,
            "identity_id": request.core.identity_id,
            "permission_id": request.core.permission_id,
            "task_id": request.core.task_id,
            "plan_id": request.core.plan_id,
            "run_id": request.core.run_id,
            "prepared_action_id": request.core.prepared_action_id,
            "approval_id": request.core.approval_id,
            "snapshot_hash": snapshot.content_hash,
            "cutoff": snapshot.cutoff,
            "code_commit": request.code_commit,
            "protocol_hash": protocol.protocol_hash,
            "cost_assumptions": {
                "transaction_cost_bps": request.transaction_cost_bps,
                "slippage_bps": request.slippage_bps,
            },
            "portfolio_id": proposal.proposal_id,
            "proposal_hash": proposal.proposal_hash,
            "risk_decision_id": risk_decision.decision_id,
            "risk_decision_hash": risk_decision.risk_decision_hash,
            "risk_evaluation_id": risk_eval_id,
            "backtest_run_id": backtest.backtest_run_id,
            "report_id": report.report_id,
            "artifact_ids": artifact_ids,
            "evaluation_ids": evaluation_ids,
            "audit_ids": (audit_id,),
            "source_mode": snapshot.source_mode,
            "provider_integration_receipt_id": request.source.official_receipt_id,
            "official_provider_class": (
                provider.__class__.__name__ if snapshot.source_mode == "official" else None
            ),
            "runtime_receipt_ids": runtime_receipt_ids,
            "runtime_output_hashes": runtime_output_hashes,
            "memory_candidate_ids": (memory_candidate_id,),
            "official_verification_receipt_id": snapshot.official_verification_receipt_id,
            "official_verification_receipt_hash": snapshot.official_verification_receipt_hash,
            "official_data_binding_hash": snapshot.official_data_binding_hash,
            "official_data_integration_pass": official_pass,
            "real_backtest_pass": official_pass and bool(backtest_eval_id),
            "runtime_integration_pass": runtime_pass,
            "evidence_readback_pass": True,
            "live_trading": False,
        }
        receipt_hash = canonical_sha256(receipt_payload)
        receipt = QuantReceipt(
            receipt_id=f"qrc_{receipt_hash[:24]}",
            workspace_id=request.core.workspace_id,
            project_id=request.core.project_id,
            identity_id=request.core.identity_id,
            permission_id=request.core.permission_id,
            task_id=request.core.task_id,
            plan_id=request.core.plan_id,
            run_id=request.core.run_id,
            prepared_action_id=request.core.prepared_action_id,
            approval_id=request.core.approval_id,
            snapshot_id=snapshot.snapshot_id,
            snapshot_hash=snapshot.content_hash,
            cutoff=snapshot.cutoff,
            code_commit=request.code_commit,
            protocol_hash=protocol.protocol_hash,
            cost_assumptions=receipt_payload["cost_assumptions"],
            portfolio_id=proposal.proposal_id,
            proposal_hash=proposal.proposal_hash,
            risk_decision_id=risk_decision.decision_id,
            risk_decision_hash=risk_decision.risk_decision_hash,
            risk_evaluation_id=risk_eval_id,
            backtest_run_id=backtest.backtest_run_id,
            report_id=report.report_id,
            artifact_ids=artifact_ids,
            evaluation_ids=evaluation_ids,
            audit_ids=(audit_id,),
            source_mode=snapshot.source_mode,
            provider_integration_receipt_id=request.source.official_receipt_id,
            official_provider_class=receipt_payload["official_provider_class"],
            runtime_receipt_ids=runtime_receipt_ids,
            runtime_output_hashes=runtime_output_hashes,
            memory_candidate_ids=(memory_candidate_id,),
            official_verification_receipt_id=snapshot.official_verification_receipt_id,
            official_verification_receipt_hash=snapshot.official_verification_receipt_hash,
            official_data_binding_hash=snapshot.official_data_binding_hash,
            official_data_integration_pass=official_pass,
            real_backtest_pass=official_pass and bool(backtest_eval_id),
            runtime_integration_pass=runtime_pass,
            evidence_readback_pass=True,
            live_trading=False,
            receipt_hash=receipt_hash,
            created_at=snapshot.created_at,
        )
        if not state.get("receipt_persisted"):
            self.repository.put_immutable(receipt)
            state.update(receipt_persisted=True, receipt_id=receipt.receipt_id)
            self._checkpoint(request, "receipt_persisted", state, version)
            self._interrupt("receipt_persisted", interrupt_after_phase)
        if (time.monotonic() - started) / 60 > request.max_runtime_minutes:
            raise QuantContractError("workflow runtime budget exceeded")
        return QuantResearchResult(
            receipt=receipt,
            snapshot=snapshot,
            candidates=candidates,
            portfolio=proposal,
            backtest=backtest,
        )

    def _create_artifact(self, **values: Any) -> str:
        if canonical_sha256(values.get("content")) != values.get("content_hash"):
            raise QuantContractError("artifact body does not match declared content hash")
        created_envelope = self.evidence.create_artifact(**values)
        created_payload = (
            created_envelope.get("payload")
            if isinstance(created_envelope, Mapping) else None
        )
        artifact_id = (
            str(created_payload.get("artifact_id"))
            if isinstance(created_payload, Mapping) else ""
        )
        if not artifact_id:
            raise QuantContractError("artifact creation receipt lacks an id")
        create_bindings = {
            "artifact_id": artifact_id,
            "run_id": values["run_id"],
            "kind": values["kind"],
            "content_hash": values["content_hash"],
            "summary": values["summary"],
            "metadata": values["metadata"],
            "idempotency_key": values["idempotency_key"],
            "status": "created",
        }
        require_core_receipt(
            created_envelope, verifier=self.__core_receipt_verifier,
            purpose="quant.core.evidence.artifact.create", bindings=create_bindings,
        )
        readback = self.evidence.read_artifact(
            artifact_id=artifact_id, run_id=values["run_id"], content_hash=values["content_hash"]
        )
        expected = {"artifact_id": artifact_id, "run_id": values["run_id"],
                    "content_hash": values["content_hash"], "kind": values["kind"]}
        require_core_receipt(
            readback, verifier=self.__core_receipt_verifier,
            purpose="quant.core.evidence.artifact.read", bindings=expected,
        )
        return artifact_id

    def _create_evaluation(self, **values: Any) -> str:
        created_envelope = self.evidence.create_evaluation(**values)
        created_payload = created_envelope.get("payload") if isinstance(created_envelope, Mapping) else None
        evaluation_id = str(created_payload.get("evaluation_id")) if isinstance(created_payload, Mapping) else ""
        if not evaluation_id:
            raise QuantContractError("evaluation creation receipt lacks an id")
        require_core_receipt(
            created_envelope, verifier=self.__core_receipt_verifier,
            purpose="quant.core.evidence.evaluation.create",
            bindings={
                "evaluation_id": evaluation_id, "run_id": values["run_id"],
                "evaluator": values["evaluator"], "passed": values["passed"],
                "summary": values["summary"], "artifact_ids": tuple(values["artifact_ids"]),
                "metadata": values["metadata"], "idempotency_key": values["idempotency_key"],
                "status": "created",
            },
        )
        readback = self.evidence.read_evaluation(
            evaluation_id=evaluation_id, run_id=values["run_id"], artifact_ids=values["artifact_ids"]
        )
        expected = {"evaluation_id": evaluation_id, "run_id": values["run_id"],
                    "artifact_ids": tuple(values["artifact_ids"]), "passed": values["passed"],
                    "evaluator": values["evaluator"]}
        require_core_receipt(
            readback, verifier=self.__core_receipt_verifier,
            purpose="quant.core.evidence.evaluation.read", bindings=expected,
        )
        return evaluation_id

    def _create_audit(self, **values: Any) -> str:
        created_envelope = self.evidence.create_audit(**values)
        created_payload = created_envelope.get("payload") if isinstance(created_envelope, Mapping) else None
        audit_id = str(created_payload.get("audit_id")) if isinstance(created_payload, Mapping) else ""
        if not audit_id:
            raise QuantContractError("audit creation receipt lacks an id")
        require_core_receipt(
            created_envelope, verifier=self.__core_receipt_verifier,
            purpose="quant.core.evidence.audit.create",
            bindings={
                "audit_id": audit_id, "run_id": values["run_id"],
                "event_type": values["event_type"], "summary": values["summary"],
                "refs": tuple(values["refs"]), "metadata": values["metadata"],
                "idempotency_key": values["idempotency_key"], "status": "created",
            },
        )
        readback = self.evidence.read_audit(
            audit_id=audit_id, run_id=values["run_id"], refs=values["refs"]
        )
        expected = {"audit_id": audit_id, "run_id": values["run_id"],
                    "refs": tuple(values["refs"]), "event_type": values["event_type"]}
        require_core_receipt(
            readback, verifier=self.__core_receipt_verifier,
            purpose="quant.core.evidence.audit.read", bindings=expected,
        )
        return audit_id

    def _checkpoint(
        self,
        request: QuantResearchRequest,
        phase: str,
        state: Mapping[str, Any],
        expected_version: int,
    ) -> int:
        if phase not in PHASES:
            raise QuantContractError("unknown workflow phase")
        return self.repository.save_checkpoint(
            workflow_id=request.workflow_id,
            workspace_id=request.core.workspace_id,
            project_id=request.core.project_id,
            run_id=request.core.run_id,
            phase=phase,
            state=state,
            expected_version=expected_version,
        )

    @staticmethod
    def _interrupt(phase: str, requested: str | None) -> None:
        if requested == phase:
            raise WorkflowInterrupted(f"workflow interrupted after {phase}")

    def _load_snapshot(
        self, state: Mapping[str, Any], workspace_id: str, project_id: str
    ) -> MarketDataSnapshot | None:
        snapshot_id = state.get("snapshot_id")
        if not isinstance(snapshot_id, str):
            return None
        payload = self.repository.get(
            "MarketDataSnapshot", snapshot_id, workspace_id, project_id
        )
        if payload is None:
            raise QuantContractError("checkpoint references a missing snapshot")
        bars = tuple(MarketBar(**bar) for bar in payload["bars"])
        return MarketDataSnapshot(
            snapshot_id=payload["snapshot_id"],
            workspace_id=payload["workspace_id"],
            project_id=payload["project_id"],
            source_id=payload["source_id"],
            universe_id=payload["universe_id"],
            cutoff=payload["cutoff"],
            source_mode=payload["source_mode"],
            source_version=payload["source_version"],
            dataset_id=payload["dataset_id"],
            request_hash=payload["request_hash"],
            content_hash=payload["content_hash"],
            row_count=payload["row_count"],
            bars=bars,
            lineage=tuple(payload["lineage"]),
            quality_report_hash=payload["quality_report_hash"],
            artifact_id=payload["artifact_id"],
            created_at=payload["created_at"],
            runtime_output_hashes=dict(payload.get("runtime_output_hashes", {})),
            official_verification_receipt_id=payload.get("official_verification_receipt_id"),
            official_verification_receipt_hash=payload.get("official_verification_receipt_hash"),
            official_data_binding_hash=payload.get("official_data_binding_hash"),
        )

    def _load_approved_portfolio(
        self,
        *,
        state: Mapping[str, Any],
        workspace_id: str,
        project_id: str,
        run_id: str,
        snapshot: MarketDataSnapshot,
        risk_limit: RiskLimit,
        snapshot_artifact_id: str,
        risk_runtime_receipt_id: str,
        risk_runtime_output_hash: str,
        idempotency_prefix: str,
    ) -> tuple[PortfolioProposal, RiskDecision]:
        required = (
            "proposal_id", "proposal_hash", "proposal_artifact_id",
            "risk_decision_id", "risk_decision_hash", "risk_evaluation_id",
        )
        if any(not isinstance(state.get(key), str) or not state[key] for key in required):
            raise QuantContractError("risk checkpoint binding is incomplete")
        proposal_payload = self.repository.get(
            "PortfolioProposal", str(state["proposal_id"]), workspace_id, project_id
        )
        decision_payload = self.repository.get(
            "RiskDecision", str(state["risk_decision_id"]), workspace_id, project_id
        )
        if proposal_payload is None or decision_payload is None:
            raise QuantContractError("risk checkpoint references missing durable approval records")
        proposal = PortfolioProposal(
            proposal_id=proposal_payload["proposal_id"],
            workspace_id=proposal_payload["workspace_id"],
            project_id=proposal_payload["project_id"],
            run_id=proposal_payload["run_id"],
            snapshot_id=proposal_payload["snapshot_id"],
            snapshot_hash=proposal_payload["snapshot_hash"],
            cutoff=proposal_payload["cutoff"],
            positions=tuple(Position(**item) for item in proposal_payload["positions"]),
            cash_weight=proposal_payload["cash_weight"],
            expected_turnover=proposal_payload["expected_turnover"],
            risk_budget=proposal_payload["risk_budget"],
            policy_hash=proposal_payload["policy_hash"],
            decision_weights={
                key: dict(value)
                for key, value in proposal_payload.get("decision_weights", {}).items()
            },
            risk_evaluation_id=proposal_payload.get("risk_evaluation_id"),
        )
        decision = RiskDecision(
            decision_id=decision_payload["decision_id"],
            workspace_id=decision_payload["workspace_id"],
            project_id=decision_payload["project_id"],
            run_id=decision_payload["run_id"],
            proposal_id=decision_payload["proposal_id"],
            proposal_hash=decision_payload["proposal_hash"],
            passed=decision_payload["passed"],
            violations=tuple(decision_payload["violations"]),
            stress_losses=dict(decision_payload["stress_losses"]),
            evaluation_id=decision_payload["evaluation_id"],
            risk_officer_agent_id=decision_payload["risk_officer_agent_id"],
            runtime_receipt_id=decision_payload["runtime_receipt_id"],
            runtime_output_hash=decision_payload["runtime_output_hash"],
            policy_hash=decision_payload["policy_hash"],
        )
        expected = {
            "proposal_id": proposal.proposal_id,
            "proposal_hash": proposal.proposal_hash,
            "risk_decision_id": decision.decision_id,
            "risk_decision_hash": decision.risk_decision_hash,
            "risk_evaluation_id": decision.evaluation_id,
        }
        if any(state.get(key) != value for key, value in expected.items()):
            raise QuantContractError("durable risk approval differs from checkpoint binding")
        if (
            proposal.workspace_id != workspace_id
            or proposal.project_id != project_id
            or proposal.run_id != run_id
            or proposal.risk_evaluation_id != decision.evaluation_id
            or decision.workspace_id != workspace_id
            or decision.project_id != project_id
            or decision.run_id != run_id
            or decision.proposal_id != proposal.proposal_id
            or decision.proposal_hash != proposal.proposal_hash
            or decision.runtime_receipt_id != risk_runtime_receipt_id
            or decision.runtime_output_hash != risk_runtime_output_hash
            or not decision.passed
            or bool(decision.violations)
        ):
            raise QuantContractError("durable Risk Officer decision binding is invalid")
        assessment = assess_portfolio_risk(proposal, risk_limit, snapshot=snapshot)
        if (
            decision.passed != assessment.passed
            or decision.violations != assessment.violations
            or dict(decision.stress_losses) != dict(assessment.stress_losses)
            or decision.policy_hash != assessment.policy_hash
        ):
            raise QuantContractError("durable Risk Officer decision readback is not exact")
        expected_decision = materialize_risk_decision(
            proposal=proposal,
            assessment=assessment,
            evaluation_id=decision.evaluation_id,
            risk_officer_agent_id="quant_research.risk_officer",
            runtime_receipt_id=risk_runtime_receipt_id,
            runtime_output_hash=risk_runtime_output_hash,
        )
        if decision != expected_decision or decision.decision_id != decision.deterministic_id:
            raise QuantContractError(
                "durable Risk Officer decision hash or deterministic identity is invalid"
            )
        anchored_artifact_id = self._create_artifact(
            run_id=run_id,
            kind="quant_portfolio_proposal",
            content_hash=proposal.proposal_hash,
            content=proposal.execution_payload,
            summary="Exact pre-approval portfolio proposal and decision schedule.",
            metadata={
                "proposal_id": proposal.proposal_id,
                "proposal_hash": proposal.proposal_hash,
                "snapshot_id": proposal.snapshot_id,
                "workspace_id": proposal.workspace_id,
                "project_id": proposal.project_id,
                "run_id": proposal.run_id,
            },
            idempotency_key=f"{idempotency_prefix}:portfolio_proposal_artifact",
        )
        if anchored_artifact_id != state["proposal_artifact_id"]:
            raise QuantContractError(
                "Core proposal Artifact immutable idempotency anchor differs from checkpoint"
            )
        anchored_evaluation_id = self._create_evaluation(
            run_id=run_id,
            evaluator="quant_research.risk_officer/v1",
            passed=assessment.passed,
            summary="Pre-backtest concentration, sector, turnover, cash and stress policy evaluated.",
            artifact_ids=(snapshot_artifact_id, anchored_artifact_id),
            metadata={
                "proposal_id": proposal.proposal_id,
                "proposal_hash": proposal.proposal_hash,
                "workspace_id": proposal.workspace_id,
                "project_id": proposal.project_id,
                "policy_hash": assessment.policy_hash,
                "violation_count": len(assessment.violations),
                "stress_scenario_count": len(assessment.stress_losses),
                "risk_officer_required": True,
            },
            idempotency_key=f"{idempotency_prefix}:risk_officer",
        )
        if anchored_evaluation_id != decision.evaluation_id:
            raise QuantContractError(
                "Core risk Evaluation immutable idempotency anchor differs from decision"
            )
        artifact = self.evidence.read_artifact(
            artifact_id=str(state["proposal_artifact_id"]),
            run_id=run_id,
            content_hash=proposal.proposal_hash,
        )
        artifact_expected = {
            "artifact_id": str(state["proposal_artifact_id"]),
            "run_id": run_id,
            "content_hash": proposal.proposal_hash,
            "kind": "quant_portfolio_proposal",
        }
        require_core_receipt(
            artifact, verifier=self.__core_receipt_verifier,
            purpose="quant.core.evidence.artifact.read", bindings=artifact_expected,
        )
        evaluation = self.evidence.read_evaluation(
            evaluation_id=decision.evaluation_id,
            run_id=run_id,
            artifact_ids=(snapshot_artifact_id, str(state["proposal_artifact_id"])),
        )
        evaluation_expected = {
            "evaluation_id": decision.evaluation_id,
            "run_id": run_id,
            "artifact_ids": (snapshot_artifact_id, str(state["proposal_artifact_id"])),
            "passed": True,
            "evaluator": "quant_research.risk_officer/v1",
        }
        require_core_receipt(
            evaluation, verifier=self.__core_receipt_verifier,
            purpose="quant.core.evidence.evaluation.read", bindings=evaluation_expected,
        )
        return proposal, decision
