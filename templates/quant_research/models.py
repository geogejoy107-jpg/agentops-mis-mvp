"""Versioned Quant Research v1 domain models and canonical hashing."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from typing import Any, Mapping, Sequence


DOMAIN_SCHEMA_VERSION = "quant-research-domain/v1"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_EVIDENCE_REF = re.compile(
    r"^(?:artifact|evaluation|audit|run):[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
)


class QuantContractError(ValueError):
    """Raised when a Quant record would violate the frozen domain contract."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _json_value(value: Any) -> Any:
    if is_dataclass(value):
        return {key: _json_value(item) for key, item in asdict(value).items()}
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(
        _json_value(value),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def require_id(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise QuantContractError(f"{field_name} must be a bounded machine id")


def require_sha256(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise QuantContractError(f"{field_name} must be lowercase sha256")


def require_finite(value: float, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise QuantContractError(f"{field_name} must be finite")


@dataclass(frozen=True, slots=True)
class CoreRefs:
    workspace_id: str
    project_id: str
    identity_id: str
    permission_id: str
    task_id: str
    plan_id: str
    run_id: str
    prepared_action_id: str
    approval_id: str

    def __post_init__(self) -> None:
        for name in (
            "workspace_id", "project_id", "identity_id", "permission_id",
            "task_id", "plan_id", "run_id",
            "prepared_action_id", "approval_id",
        ):
            require_id(getattr(self, name), name)


@dataclass(frozen=True, slots=True)
class MarketUniverse:
    universe_id: str
    workspace_id: str
    project_id: str
    name: str
    symbols: tuple[str, ...]
    effective_at: str
    membership_policy: str = "point_in_time"
    membership_by_session: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        require_id(self.universe_id, "universe_id")
        if not self.symbols or len(self.symbols) != len(set(self.symbols)):
            raise QuantContractError("universe symbols must be non-empty and unique")
        if self.membership_policy != "point_in_time":
            raise QuantContractError("only point_in_time universe membership is allowed")
        for session, members in self.membership_by_session.items():
            if len(members) != len(set(members)) or not set(members) <= set(self.symbols):
                raise QuantContractError(f"invalid point-in-time membership for {session}")


@dataclass(frozen=True, slots=True)
class MarketDataSource:
    source_id: str
    workspace_id: str
    project_id: str
    provider_id: str
    dataset_id: str
    source_mode: str
    license: str
    refresh_policy: str
    credential_ref: str | None = None
    official_receipt_id: str | None = None

    def __post_init__(self) -> None:
        require_id(self.source_id, "source_id")
        if self.source_mode not in {"official", "customer_import", "reference_fixture"}:
            raise QuantContractError("source_mode is invalid")
        if self.refresh_policy not in {
            "immutable_manual", "explicit_refresh", "scheduled_explicit"
        }:
            raise QuantContractError("refresh_policy is invalid")
        if self.source_mode in {"official", "customer_import"} and self.refresh_policy == "immutable_manual":
            raise QuantContractError("production data requires an explicit refresh policy")
        if self.source_mode == "official" and not self.official_receipt_id:
            raise QuantContractError("official source requires an integration receipt")
        if self.credential_ref and any(marker in self.credential_ref.lower() for marker in ("token=", "secret=", "password=")):
            raise QuantContractError("credential_ref must be an opaque reference, not a secret")


@dataclass(frozen=True, slots=True)
class MarketBar:
    symbol: str
    session_date: str
    available_at: str
    close: float
    adjusted_close: float
    volume: int
    sector: str
    active: bool
    in_universe: bool
    corporate_action_factor: float = 1.0

    def __post_init__(self) -> None:
        if not self.symbol or not self.sector:
            raise QuantContractError("market bar symbol and sector are required")
        for field_name in ("close", "adjusted_close", "corporate_action_factor"):
            require_finite(getattr(self, field_name), field_name)
            if getattr(self, field_name) <= 0:
                raise QuantContractError(f"{field_name} must be positive")
        if not isinstance(self.volume, int) or self.volume < 0:
            raise QuantContractError("volume must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class DataCutoff:
    cutoff_id: str
    workspace_id: str
    project_id: str
    snapshot_id: str
    effective_at: str
    availability_policy: str = "available_at_lte_decision_time"


@dataclass(frozen=True, slots=True)
class MarketDataSnapshot:
    snapshot_id: str
    workspace_id: str
    project_id: str
    source_id: str
    universe_id: str
    cutoff: str
    source_mode: str
    source_version: str
    dataset_id: str
    request_hash: str
    content_hash: str
    row_count: int
    bars: tuple[MarketBar, ...]
    lineage: tuple[str, ...]
    quality_report_hash: str
    artifact_id: str
    created_at: str
    runtime_output_hashes: Mapping[str, str] = field(default_factory=dict)
    official_verification_receipt_id: str | None = None
    official_verification_receipt_hash: str | None = None
    official_data_binding_hash: str | None = None

    def __post_init__(self) -> None:
        for name in ("request_hash", "content_hash", "quality_report_hash"):
            require_sha256(getattr(self, name), name)
        if self.row_count != len(self.bars) or self.row_count <= 0:
            raise QuantContractError("snapshot row_count must match non-empty bars")
        require_id(self.artifact_id, "artifact_id")
        for output_hash in self.runtime_output_hashes.values():
            require_sha256(output_hash, "runtime_output_hash")
        expected_content_hash = canonical_sha256({
            "schema_version": "quant-market-snapshot/v1",
            "dataset_id": self.dataset_id,
            "cutoff": self.cutoff,
            "source_version": self.source_version,
            "bars": self.bars,
            "runtime_output_hashes": dict(self.runtime_output_hashes),
        })
        if self.content_hash != expected_content_hash:
            raise QuantContractError("snapshot content hash does not match persisted body")
        official_values = (
            self.official_verification_receipt_id,
            self.official_verification_receipt_hash,
            self.official_data_binding_hash,
        )
        if self.source_mode == "official":
            if not all(official_values):
                raise QuantContractError("official snapshot requires trusted verification evidence")
            require_sha256(str(self.official_verification_receipt_hash), "official_verification_receipt_hash")
            require_sha256(str(self.official_data_binding_hash), "official_data_binding_hash")
        elif any(official_values):
            raise QuantContractError("non-official snapshot cannot carry official verification evidence")


@dataclass(frozen=True, slots=True)
class ResearchThesis:
    thesis_id: str
    workspace_id: str
    project_id: str
    run_id: str
    title: str
    hypothesis: str
    snapshot_id: str
    cutoff: str
    runtime_output_hashes: Mapping[str, str] = field(default_factory=dict)
    status: str = "candidate"

    def __post_init__(self) -> None:
        for output_hash in self.runtime_output_hashes.values():
            require_sha256(output_hash, "runtime_output_hash")


@dataclass(frozen=True, slots=True)
class SignalDefinition:
    signal_id: str
    workspace_id: str
    project_id: str
    name: str
    formula: str
    lookback_sessions: int
    direction: str
    protocol_hash: str

    def __post_init__(self) -> None:
        if self.lookback_sessions < 2:
            raise QuantContractError("signal lookback must be at least two sessions")
        if self.direction not in {"higher_is_better", "lower_is_better"}:
            raise QuantContractError("signal direction is invalid")
        require_sha256(self.protocol_hash, "protocol_hash")


@dataclass(frozen=True, slots=True)
class CandidateAsset:
    candidate_id: str
    workspace_id: str
    project_id: str
    symbol: str
    score: float
    rank: int
    signal_id: str
    snapshot_id: str
    cutoff: str
    evidence_artifact_id: str


@dataclass(frozen=True, slots=True)
class Position:
    position_id: str
    workspace_id: str
    project_id: str
    symbol: str
    target_weight: float
    sector: str
    score: float

    def __post_init__(self) -> None:
        require_finite(self.target_weight, "target_weight")
        if not 0 <= self.target_weight <= 1:
            raise QuantContractError("target_weight must be between zero and one")


@dataclass(frozen=True, slots=True)
class PortfolioProposal:
    proposal_id: str
    workspace_id: str
    project_id: str
    run_id: str
    snapshot_id: str
    snapshot_hash: str
    cutoff: str
    positions: tuple[Position, ...]
    cash_weight: float
    expected_turnover: float
    risk_budget: float
    policy_hash: str
    decision_weights: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    risk_evaluation_id: str | None = None

    def __post_init__(self) -> None:
        for name in (
            "proposal_id", "workspace_id", "project_id", "run_id", "snapshot_id",
        ):
            require_id(getattr(self, name), name)
        if any(
            position.workspace_id != self.workspace_id
            or position.project_id != self.project_id
            for position in self.positions
        ):
            raise QuantContractError("proposal positions must share proposal scope")
        if len({position.position_id for position in self.positions}) != len(self.positions):
            raise QuantContractError("proposal position ids must be unique")
        total = self.cash_weight + sum(item.target_weight for item in self.positions)
        if abs(total - 1.0) > 1e-9:
            raise QuantContractError("position and cash weights must sum to one")
        for field_name in ("cash_weight", "expected_turnover", "risk_budget"):
            require_finite(getattr(self, field_name), field_name)
        for decision_date, weights in self.decision_weights.items():
            try:
                datetime.fromisoformat(decision_date)
            except ValueError as exc:
                raise QuantContractError("decision weight date is invalid") from exc
            if not weights:
                raise QuantContractError("decision weights cannot be empty")
            for symbol, weight in weights.items():
                if not symbol:
                    raise QuantContractError("decision weight symbol is required")
                require_finite(weight, "decision_weight")
                if not 0 <= weight <= 1:
                    raise QuantContractError("decision weight must be between zero and one")
            if abs(sum(weights.values()) + self.cash_weight - 1.0) > 1e-9:
                raise QuantContractError("decision weights and cash must sum to one")
        require_sha256(self.policy_hash, "policy_hash")
        require_sha256(self.snapshot_hash, "snapshot_hash")

    @property
    def execution_payload(self) -> Mapping[str, Any]:
        """Canonical pre-approval body covering every execution-relevant input."""

        return {
            "schema_version": "quant-portfolio-proposal/v1",
            "proposal_id": self.proposal_id,
            "workspace_id": self.workspace_id,
            "project_id": self.project_id,
            "run_id": self.run_id,
            "snapshot_id": self.snapshot_id,
            "snapshot_hash": self.snapshot_hash,
            "cutoff": self.cutoff,
            "positions": self.positions,
            "cash_weight": self.cash_weight,
            "expected_turnover": self.expected_turnover,
            "risk_budget": self.risk_budget,
            "policy_hash": self.policy_hash,
            "decision_weights": {
                decision_date: dict(weights)
                for decision_date, weights in self.decision_weights.items()
            },
        }

    @property
    def proposal_hash(self) -> str:
        return canonical_sha256(self.execution_payload)


@dataclass(frozen=True, slots=True)
class RiskLimit:
    limit_id: str
    workspace_id: str
    project_id: str
    max_position_weight: float
    max_sector_weight: float
    max_turnover: float
    max_drawdown: float
    max_volatility: float
    min_cash_weight: float = 0.0
    max_risk_budget: float = 1.0


@dataclass(frozen=True, slots=True)
class RiskDecision:
    decision_id: str
    workspace_id: str
    project_id: str
    run_id: str
    proposal_id: str
    proposal_hash: str
    passed: bool
    violations: tuple[str, ...]
    stress_losses: Mapping[str, float]
    evaluation_id: str
    risk_officer_agent_id: str
    runtime_receipt_id: str
    runtime_output_hash: str
    policy_hash: str

    def __post_init__(self) -> None:
        for name in (
            "decision_id", "workspace_id", "project_id", "run_id",
            "proposal_id", "evaluation_id", "risk_officer_agent_id",
        ):
            require_id(getattr(self, name), name)
        require_sha256(self.proposal_hash, "proposal_hash")
        require_id(self.runtime_receipt_id, "runtime_receipt_id")
        require_sha256(self.runtime_output_hash, "runtime_output_hash")
        require_sha256(self.policy_hash, "policy_hash")

    @property
    def decision_payload(self) -> Mapping[str, Any]:
        """Canonical governed risk-approval body; ``decision_id`` is derived."""

        return {
            "schema_version": "quant-risk-decision/v1",
            "workspace_id": self.workspace_id,
            "project_id": self.project_id,
            "run_id": self.run_id,
            "proposal_id": self.proposal_id,
            "proposal_hash": self.proposal_hash,
            "passed": self.passed,
            "violations": self.violations,
            "stress_losses": dict(self.stress_losses),
            "evaluation_id": self.evaluation_id,
            "risk_officer_agent_id": self.risk_officer_agent_id,
            "runtime_receipt_id": self.runtime_receipt_id,
            "runtime_output_hash": self.runtime_output_hash,
            "policy_hash": self.policy_hash,
        }

    @property
    def risk_decision_hash(self) -> str:
        return canonical_sha256(self.decision_payload)

    @property
    def deterministic_id(self) -> str:
        return f"qrd_{self.risk_decision_hash[:24]}"


@dataclass(frozen=True, slots=True)
class BacktestProtocol:
    protocol_id: str
    workspace_id: str
    project_id: str
    version: str
    snapshot_id: str
    cutoff: str
    proposal_id: str
    proposal_hash: str
    risk_decision_id: str
    risk_decision_hash: str
    risk_evaluation_id: str
    start_date: str
    end_date: str
    lookback_sessions: int
    rebalance_every: int
    top_n: int
    benchmark: str
    transaction_cost_bps: float
    slippage_bps: float
    annualization: int
    seed: int
    out_of_sample_start: str
    runtime_output_hashes: tuple[str, ...] = ()
    survivorship_policy: str = "point_in_time_membership"
    lookahead_policy: str = "available_at_lte_decision_time"

    def __post_init__(self) -> None:
        for name in (
            "protocol_id", "workspace_id", "project_id", "snapshot_id",
            "proposal_id", "risk_decision_id", "risk_evaluation_id",
        ):
            require_id(getattr(self, name), name)
        if self.rebalance_every < 1 or self.top_n < 1 or self.annualization < 1:
            raise QuantContractError("backtest cadence, top_n and annualization must be positive")
        if self.lookback_sessions < 2:
            raise QuantContractError("backtest lookback must be at least two sessions")
        for name in ("transaction_cost_bps", "slippage_bps"):
            require_finite(getattr(self, name), name)
            if getattr(self, name) < 0:
                raise QuantContractError(f"{name} cannot be negative")
        if self.benchmark != "equal_weight":
            raise QuantContractError("v1 supports only the explicit equal_weight benchmark")
        for output_hash in self.runtime_output_hashes:
            require_sha256(output_hash, "runtime_output_hash")
        require_sha256(self.proposal_hash, "proposal_hash")
        require_sha256(self.risk_decision_hash, "risk_decision_hash")

    @property
    def protocol_hash(self) -> str:
        return canonical_sha256(self)


@dataclass(frozen=True, slots=True)
class TradeRecord:
    trade_id: str
    workspace_id: str
    project_id: str
    backtest_run_id: str
    session_date: str
    decision_date: str
    symbol: str
    side: str
    quantity_weight: float
    execution_price: float
    transaction_cost: float
    slippage_cost: float
    pre_weight: float
    post_weight: float


@dataclass(frozen=True, slots=True)
class PerformanceMetric:
    metric_id: str
    workspace_id: str
    project_id: str
    backtest_run_id: str
    name: str
    value: float
    unit: str
    window: str
    artifact_id: str


@dataclass(frozen=True, slots=True)
class BacktestRun:
    backtest_run_id: str
    workspace_id: str
    project_id: str
    run_id: str
    snapshot_id: str
    cutoff: str
    code_commit: str
    protocol_hash: str
    proposal_id: str
    proposal_hash: str
    risk_decision_id: str
    risk_decision_hash: str
    status: str
    source_mode: str
    risk_evaluation_id: str
    equity_curve: tuple[tuple[str, float], ...]
    benchmark_curve: tuple[tuple[str, float], ...]
    trades: tuple[TradeRecord, ...]
    metrics: tuple[PerformanceMetric, ...]
    receipt_hash: str

    def __post_init__(self) -> None:
        for name in (
            "backtest_run_id", "workspace_id", "project_id", "run_id",
            "snapshot_id", "proposal_id", "risk_decision_id", "risk_evaluation_id",
        ):
            require_id(getattr(self, name), name)
        for name in (
            "protocol_hash", "proposal_hash", "risk_decision_hash", "receipt_hash",
        ):
            require_sha256(getattr(self, name), name)


@dataclass(frozen=True, slots=True)
class InvestmentClaim:
    claim_id: str
    workspace_id: str
    project_id: str
    run_id: str
    statement: str
    metric_name: str
    metric_value: float
    artifact_id: str
    evaluation_id: str
    snapshot_hash: str
    protocol_hash: str
    proposal_hash: str
    risk_decision_hash: str
    limitations: tuple[str, ...]
    status: str = "evidence_bound"

    def __post_init__(self) -> None:
        require_sha256(self.snapshot_hash, "snapshot_hash")
        require_sha256(self.protocol_hash, "protocol_hash")
        require_sha256(self.proposal_hash, "proposal_hash")
        require_sha256(self.risk_decision_hash, "risk_decision_hash")


@dataclass(frozen=True, slots=True)
class QuantReport:
    report_id: str
    workspace_id: str
    project_id: str
    run_id: str
    title: str
    claim_ids: tuple[str, ...]
    metric_artifact_bindings: Mapping[str, str]
    report_artifact_id: str
    proposal_hash: str
    risk_decision_hash: str
    evidence_coverage: float
    disclaimer: str
    limitations: tuple[str, ...]

    def __post_init__(self) -> None:
        require_sha256(self.proposal_hash, "proposal_hash")
        require_sha256(self.risk_decision_hash, "risk_decision_hash")
        if self.evidence_coverage != 1.0:
            raise QuantContractError("report evidence coverage must equal 1.0")
        if not self.disclaimer:
            raise QuantContractError("research-only disclaimer is required")


@dataclass(frozen=True, slots=True)
class QuantReceipt:
    receipt_id: str
    workspace_id: str
    project_id: str
    identity_id: str
    permission_id: str
    task_id: str
    plan_id: str
    run_id: str
    prepared_action_id: str
    approval_id: str
    snapshot_id: str
    snapshot_hash: str
    cutoff: str
    code_commit: str
    protocol_hash: str
    cost_assumptions: Mapping[str, float]
    portfolio_id: str
    proposal_hash: str
    risk_decision_id: str
    risk_decision_hash: str
    risk_evaluation_id: str
    backtest_run_id: str
    report_id: str
    artifact_ids: tuple[str, ...]
    evaluation_ids: tuple[str, ...]
    audit_ids: tuple[str, ...]
    source_mode: str
    provider_integration_receipt_id: str | None
    official_provider_class: str | None
    runtime_receipt_ids: tuple[str, ...]
    runtime_output_hashes: tuple[str, ...]
    memory_candidate_ids: tuple[str, ...]
    official_verification_receipt_id: str | None
    official_verification_receipt_hash: str | None
    official_data_binding_hash: str | None
    official_data_integration_pass: bool
    real_backtest_pass: bool
    runtime_integration_pass: bool
    evidence_readback_pass: bool
    live_trading: bool
    receipt_hash: str
    created_at: str = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        for name in (
            "workspace_id", "project_id", "identity_id", "permission_id",
            "task_id", "plan_id", "run_id", "prepared_action_id", "approval_id",
        ):
            require_id(getattr(self, name), name)
        for name in (
            "snapshot_hash", "protocol_hash", "proposal_hash",
            "risk_decision_hash", "receipt_hash",
        ):
            require_sha256(getattr(self, name), name)
        if len(self.runtime_receipt_ids) != 9 or len(self.runtime_output_hashes) != 9:
            raise QuantContractError("Quant receipt requires all nine runtime role receipts and outputs")
        for output_hash in self.runtime_output_hashes:
            require_sha256(output_hash, "runtime_output_hash")
        if not self.memory_candidate_ids:
            raise QuantContractError("Quant receipt requires a governed memory candidate")
        if self.official_data_integration_pass:
            if self.source_mode != "official" or not all((
                self.official_provider_class == "HttpsOfficialProvider",
                self.official_verification_receipt_id,
                self.official_verification_receipt_hash,
                self.official_data_binding_hash,
            )):
                raise QuantContractError("official success requires trusted data verification evidence")
            require_sha256(str(self.official_verification_receipt_hash), "official_verification_receipt_hash")
            require_sha256(str(self.official_data_binding_hash), "official_data_binding_hash")
        if self.live_trading:
            raise QuantContractError("live trading is forbidden")
        for group_name in ("artifact_ids", "evaluation_ids", "audit_ids"):
            group = getattr(self, group_name)
            if not group:
                raise QuantContractError(f"{group_name} must be non-empty")


DOMAIN_OBJECT_TYPES = (
    MarketUniverse,
    MarketDataSource,
    MarketDataSnapshot,
    DataCutoff,
    ResearchThesis,
    SignalDefinition,
    CandidateAsset,
    PortfolioProposal,
    Position,
    RiskLimit,
    RiskDecision,
    BacktestProtocol,
    BacktestRun,
    TradeRecord,
    PerformanceMetric,
    InvestmentClaim,
    QuantReport,
    QuantReceipt,
)


def as_record(value: Any) -> dict[str, Any]:
    if not is_dataclass(value):
        raise QuantContractError("domain record must be a dataclass")
    result = _json_value(value)
    result["schema_version"] = DOMAIN_SCHEMA_VERSION
    result["domain_type"] = type(value).__name__
    return result
