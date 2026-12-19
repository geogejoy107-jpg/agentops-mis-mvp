"""Versioned Career domain records and deterministic hashing helpers."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

DOMAIN_SCHEMA_VERSION = "career-domain/v1"
SIMULATOR_CONTRACT_VERSION = "career-simulator/v1"
EPISODE_VERSION = "1.0.0"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CareerProfile:
    profile_id: str
    version: str
    months: int = 48
    starting_role: str = "associate"
    starting_wealth: int = 100
    monthly_income: int = 100
    monthly_expense: int = 60
    model_budget_usd: float = 3.0
    max_model_calls_per_month: int = 7
    simulator_mode: str = "reference"
    simulator_version: str = "career-reference-simulator/1.0.0"
    runtime_provider: str = "none"
    runtime_model: str = "none"
    runtime_policy_hash: str = "0" * 64

    def __post_init__(self) -> None:
        if self.months != 48 or self.simulator_mode not in {"reference", "official"}:
            raise ValueError("Career profile requires 48 months and a known simulator mode")
        if not self.simulator_version or self.simulator_version in {"unknown", "latest"}:
            raise ValueError("Career profile requires an exact simulator version")
        if self.model_budget_usd < 0 or self.max_model_calls_per_month < 0:
            raise ValueError("Career runtime budgets must be non-negative")
        if re.fullmatch(r"[0-9a-f]{64}", self.runtime_policy_hash) is None:
            raise ValueError("Career runtime policy hash must be lowercase sha256")


@dataclass(frozen=True)
class CareerGoal:
    goal_id: str
    kind: str
    target: int
    horizon_month: int
    priority: int


@dataclass(frozen=True)
class SimulationEpisode:
    episode_id: str
    workspace_id: str
    profile_id: str
    episode_version: str
    simulator_version: str
    seed: int
    core_task_id: str
    core_plan_id: str
    core_run_id: str


@dataclass(frozen=True)
class SimulationMonth:
    episode_id: str
    month: int
    state_hash: str
    action_hash: str
    receipt_id: str


@dataclass(frozen=True)
class SimulationQuarter:
    episode_id: str
    quarter: int
    start_month: int
    end_month: int
    allocation_hash: str


@dataclass
class OrganizationState:
    role: str = "associate"
    level: int = 1
    tenure_months: int = 0


@dataclass
class RelationshipState:
    manager: int = 50
    peers: int = 50
    network: int = 25


@dataclass
class SkillState:
    technical: int = 35
    leadership: int = 20
    communication: int = 30


@dataclass
class HealthState:
    energy: int = 80
    stress: int = 20


@dataclass
class WealthState:
    cash: int = 100
    income: int = 100
    expense: int = 60


@dataclass(frozen=True)
class CareerEvent:
    event_id: str
    month: int
    kind: str
    summary: str
    observed: bool = True


@dataclass(frozen=True)
class DecisionOption:
    action_id: str
    label: str
    rationale: str


@dataclass(frozen=True)
class EnergyAllocation:
    performance: int
    learning: int
    relationships: int
    recovery: int

    def validate(self) -> None:
        values = asdict(self).values()
        if any(not isinstance(value, int) or value < 0 or value > 100 for value in values):
            raise ValueError("energy allocation entries must be integers from 0 to 100")
        if sum(values) != 100:
            raise ValueError("energy allocation must total 100")


@dataclass(frozen=True)
class CareerAction:
    action_id: str
    allocation: EnergyAllocation
    reason: str
    expected_state_hash: str
    policy_version: str = "career-policy/v1"

    def action_hash(self, *, episode_id: str, month: int) -> str:
        payload = {
            "episode_id": episode_id,
            "month": month,
            "action_id": self.action_id,
            "allocation": asdict(self.allocation),
            "reason": self.reason,
            "expected_state_hash": self.expected_state_hash,
            "policy_version": self.policy_version,
        }
        return content_hash(payload)


@dataclass(frozen=True)
class ChosenAction:
    month: int
    action_id: str
    action_hash: str
    reason: str


@dataclass(frozen=True)
class RiskItem:
    risk_id: str
    month: int
    kind: str
    severity: str
    status: str
    source_ref: str


@dataclass(frozen=True)
class RiskRegister:
    episode_id: str
    month: int
    items: tuple[RiskItem, ...]


@dataclass(frozen=True)
class PerformanceReview:
    month: int
    rating: int
    summary: str


@dataclass(frozen=True)
class PromotionDecision:
    month: int
    promoted: bool
    from_role: str
    to_role: str
    reason: str


@dataclass(frozen=True)
class CareerOutcome:
    month: int
    score: float
    terminal: bool
    summary: str


@dataclass
class CareerState:
    episode_id: str
    workspace_id: str
    profile_id: str
    profile_version: str
    episode_version: str
    simulator_version: str
    seed: int
    month: int = 0
    quarter: int = 0
    terminated: bool = False
    organization: OrganizationState = field(default_factory=OrganizationState)
    relationships: RelationshipState = field(default_factory=RelationshipState)
    skills: SkillState = field(default_factory=SkillState)
    health: HealthState = field(default_factory=HealthState)
    wealth: WealthState = field(default_factory=WealthState)
    performance: int = 40
    risks: list[RiskItem] = field(default_factory=list)
    reviews: list[PerformanceReview] = field(default_factory=list)
    promotions: list[PromotionDecision] = field(default_factory=list)
    outcomes: list[CareerOutcome] = field(default_factory=list)
    chosen_actions: list[ChosenAction] = field(default_factory=list)
    observed_event_ids: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def state_hash(self) -> str:
        return content_hash({"schema_version": DOMAIN_SCHEMA_VERSION, "state": self.as_dict()})

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "CareerState":
        data = dict(value)
        data["organization"] = OrganizationState(**data["organization"])
        data["relationships"] = RelationshipState(**data["relationships"])
        data["skills"] = SkillState(**data["skills"])
        data["health"] = HealthState(**data["health"])
        data["wealth"] = WealthState(**data["wealth"])
        data["risks"] = [RiskItem(**item) for item in data.get("risks", [])]
        data["reviews"] = [PerformanceReview(**item) for item in data.get("reviews", [])]
        data["promotions"] = [PromotionDecision(**item) for item in data.get("promotions", [])]
        data["outcomes"] = [CareerOutcome(**item) for item in data.get("outcomes", [])]
        data["chosen_actions"] = [ChosenAction(**item) for item in data.get("chosen_actions", [])]
        return cls(**data)


@dataclass(frozen=True)
class StateSnapshot:
    schema_version: str
    episode_id: str
    month: int
    state: dict[str, Any]
    state_hash: str
    simulator_version: str

    @classmethod
    def capture(cls, state: CareerState) -> "StateSnapshot":
        return cls(
            schema_version=DOMAIN_SCHEMA_VERSION,
            episode_id=state.episode_id,
            month=state.month,
            state=state.as_dict(),
            state_hash=state.state_hash(),
            simulator_version=state.simulator_version,
        )

    def restore(self) -> CareerState:
        if self.schema_version != DOMAIN_SCHEMA_VERSION:
            raise ValueError("snapshot schema version mismatch")
        state = CareerState.from_dict(self.state)
        if (
            state.episode_id != self.episode_id
            or state.month != self.month
            or state.simulator_version != self.simulator_version
            or state.state_hash() != self.state_hash
        ):
            raise ValueError("snapshot state hash mismatch")
        return state


CareerStateSnapshot = StateSnapshot


@dataclass(frozen=True)
class CareerReceipt:
    schema_version: str
    receipt_id: str
    episode_id: str
    workspace_id: str
    month: int
    idempotency_key: str
    action_hash: str
    previous_state_hash: str
    state_hash: str
    simulator_version: str
    acceptance_kind: str
    official_receipt_id: str | None
    request_hash: str
    score: float
    event_ref: str
    core_run_id: str
    evidence_refs: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["evidence_refs"] = list(self.evidence_refs)
        return data

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "CareerReceipt":
        data = dict(value)
        data["evidence_refs"] = tuple(data.get("evidence_refs", ()))
        return cls(**data)
