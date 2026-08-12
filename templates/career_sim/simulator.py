"""Career simulator contract, deterministic reference engine and official adapter.

The reference engine is production-quality offline/recovery infrastructure and
test oracle. It is explicitly not the official BDCI acceptance simulator.
"""

from __future__ import annotations

import hashlib
import importlib
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import asdict
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

from .errors import CareerError, ErrorCode, IntegrationUnavailable
from .evaluators import evaluate_future_isolation
from .models import (
    EPISODE_VERSION,
    SIMULATOR_CONTRACT_VERSION,
    CareerAction,
    CareerEvent,
    CareerOutcome,
    CareerProfile,
    CareerReceipt,
    CareerState,
    ChosenAction,
    PerformanceReview,
    PromotionDecision,
    RiskItem,
    StateSnapshot,
    content_hash,
)

REFERENCE_SIMULATOR_VERSION = "career-reference-simulator/1.0.0"
OFFICIAL_GATE_STATUS = "NOT_AVAILABLE"


def _bounded(value: int, minimum: int = 0, maximum: int = 100) -> int:
    return max(minimum, min(maximum, int(value)))


@runtime_checkable
class CareerSimulatorExecutor(Protocol):
    contract_version: str
    simulator_version: str
    acceptance_kind: str

    def initialize(
        self, *, episode_id: str, workspace_id: str, profile: CareerProfile, seed: int
    ) -> StateSnapshot: ...

    def observe(self) -> dict[str, Any]: ...
    def legal_actions(self) -> tuple[dict[str, str], ...]: ...

    def step(
        self,
        action: CareerAction,
        *,
        idempotency_key: str,
        core_run_id: str,
    ) -> tuple[StateSnapshot, CareerReceipt]: ...

    def score(self) -> float: ...
    def snapshot(self) -> StateSnapshot: ...
    def restore(self, snapshot: StateSnapshot) -> None: ...
    def terminate(self) -> StateSnapshot: ...


class ReferenceCareerSimulator:
    """Deterministic 48-month simulator used for offline operation and testing."""

    contract_version = SIMULATOR_CONTRACT_VERSION
    simulator_version = REFERENCE_SIMULATOR_VERSION
    acceptance_kind = "offline_reference_only"

    ACTIONS: dict[str, tuple[str, str]] = {
        "focus_performance": ("Focus on performance", "Raise near-term delivery at a health cost."),
        "train_skill": ("Train a skill", "Invest wealth and energy in durable capability."),
        "build_relationships": ("Build relationships", "Invest in manager, peer and network trust."),
        "recover_health": ("Recover health", "Reduce stress and restore energy."),
        "save_wealth": ("Build wealth buffer", "Prioritize cash resilience over visibility."),
    }

    EVENT_KINDS = (
        ("routine", "A normal delivery month."),
        ("deadline", "A high-pressure deadline arrived."),
        ("learning", "A valuable learning opportunity appeared."),
        ("relationship", "A stakeholder relationship needs attention."),
        ("health", "Sustained workload is affecting health."),
        ("market", "External conditions changed the opportunity set."),
    )

    def __init__(self, profile: CareerProfile | None = None):
        self.profile = profile
        self._state: CareerState | None = None
        self._receipts_by_key: dict[str, CareerReceipt] = {}

    @property
    def state(self) -> CareerState:
        if self._state is None:
            raise CareerError(ErrorCode.EPISODE_NOT_FOUND, "simulator is not initialized")
        return self._state

    def initialize(
        self, *, episode_id: str, workspace_id: str, profile: CareerProfile, seed: int
    ) -> StateSnapshot:
        if profile.months != 48:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "Career v1 requires exactly 48 months")
        if profile.simulator_mode != "reference":
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                "reference executor refuses a non-reference profile",
            )
        if profile.simulator_version != self.simulator_version:
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                f"reference simulator pin mismatch: expected {self.simulator_version}",
            )
        self.profile = profile
        self._state = CareerState(
            episode_id=episode_id,
            workspace_id=workspace_id,
            profile_id=profile.profile_id,
            profile_version=profile.version,
            episode_version=EPISODE_VERSION,
            simulator_version=self.simulator_version,
            seed=int(seed),
        )
        self._state.organization.role = profile.starting_role
        self._state.wealth.cash = profile.starting_wealth
        self._state.wealth.income = profile.monthly_income
        self._state.wealth.expense = profile.monthly_expense
        self._receipts_by_key.clear()
        return self.snapshot()

    def _event_for_month(self, month: int) -> CareerEvent:
        digest = hashlib.sha256(f"{self.state.seed}:{month}:career-event/v1".encode()).digest()
        kind, summary = self.EVENT_KINDS[digest[0] % len(self.EVENT_KINDS)]
        return CareerEvent(
            event_id=f"evt_{hashlib.sha256(f'{self.state.seed}:{month}'.encode()).hexdigest()[:20]}",
            month=month,
            kind=kind,
            summary=summary,
        )

    def observe(self) -> dict[str, Any]:
        state = self.state
        next_month = min(state.month + 1, 48)
        event = self._event_for_month(next_month) if not state.terminated else None
        # This object deliberately contains no event schedule, RNG state or
        # information whose source month is later than next_month.
        observation = {
            "schema_version": "career-observation/v1",
            "episode_id": state.episode_id,
            "observed_through_month": next_month,
            "state_month": state.month,
            "state_hash": state.state_hash(),
            "current_event": asdict(event) if event else None,
            "organization": asdict(state.organization),
            "relationships": asdict(state.relationships),
            "skills": asdict(state.skills),
            "health": asdict(state.health),
            "wealth": asdict(state.wealth),
            "performance": state.performance,
            "active_risks": [asdict(item) for item in state.risks if item.status == "open"],
            "legal_actions": [item["action_id"] for item in self.legal_actions()],
            "future_fields_omitted": True,
            "field_provenance": {
                "current_event": next_month,
                "organization": state.month,
                "relationships": state.month,
                "skills": state.month,
                "health": state.month,
                "wealth": state.month,
                "performance": state.month,
                "active_risks": state.month,
                "legal_actions": state.month,
            },
        }
        isolation = evaluate_future_isolation(observation)
        if not isolation["pass"]:
            raise CareerError(
                ErrorCode.FUTURE_ACCESS_DENIED,
                "reference observation failed its versioned envelope: "
                + ", ".join(isolation["violation_paths"]),
            )
        return observation

    def legal_actions(self) -> tuple[dict[str, str], ...]:
        if self.state.terminated:
            return ()
        return tuple(
            {"action_id": action_id, "label": values[0], "rationale": values[1]}
            for action_id, values in sorted(self.ACTIONS.items())
        )

    def _apply_event(self, event: CareerEvent) -> None:
        state = self.state
        if event.event_id in state.observed_event_ids:
            raise CareerError(ErrorCode.DUPLICATE_CONFLICT, "event already applied")
        state.observed_event_ids.append(event.event_id)
        if event.kind == "deadline":
            state.performance -= 2
            state.health.stress += 7
        elif event.kind == "learning":
            state.skills.technical += 2
        elif event.kind == "relationship":
            state.relationships.manager -= 3
        elif event.kind == "health":
            state.health.energy -= 5
            state.health.stress += 4
        elif event.kind == "market":
            state.wealth.income -= 3

    def _apply_action(self, action: CareerAction) -> None:
        state = self.state
        allocation = action.allocation
        try:
            allocation.validate()
        except ValueError as exc:
            raise CareerError(ErrorCode.INVALID_ALLOCATION, str(exc)) from exc
        if action.action_id not in self.ACTIONS:
            raise CareerError(ErrorCode.INVALID_ACTION, f"unknown action {action.action_id}")
        if action.action_id == "focus_performance":
            state.performance += 8
            state.health.energy -= 4
            state.health.stress += 4
        elif action.action_id == "train_skill":
            state.skills.technical += 5
            state.skills.communication += 1
            state.performance += 2
            state.wealth.cash -= 10
        elif action.action_id == "build_relationships":
            state.relationships.manager += 4
            state.relationships.peers += 4
            state.relationships.network += 5
            state.performance += 1
            state.wealth.cash -= 5
        elif action.action_id == "recover_health":
            state.health.energy += 9
            state.health.stress -= 8
            state.performance -= 2
        elif action.action_id == "save_wealth":
            state.wealth.cash += 25
            state.relationships.peers -= 2

        state.performance += (allocation.performance - 25) // 12
        state.skills.leadership += allocation.learning // 25
        state.relationships.network += allocation.relationships // 25
        state.health.energy += allocation.recovery // 20
        state.health.stress -= allocation.recovery // 25

    def _periodic_review(self) -> None:
        state = self.state
        if state.month % 6:
            return
        rating = _bounded(
            round(
                state.performance * 0.55
                + state.skills.technical * 0.15
                + state.relationships.manager * 0.15
                + state.health.energy * 0.15
            )
        )
        state.reviews.append(
            PerformanceReview(
                month=state.month,
                rating=rating,
                summary="Six-month review derived only from observed state.",
            )
        )
        should_promote = rating >= 66 and state.organization.level < 4
        old_role = state.organization.role
        if should_promote:
            state.organization.level += 1
            state.organization.role = ("associate", "senior", "lead", "principal")[
                state.organization.level - 1
            ]
            state.wealth.income += 15
        state.promotions.append(
            PromotionDecision(
                month=state.month,
                promoted=should_promote,
                from_role=old_role,
                to_role=state.organization.role,
                reason="Observed six-month rating threshold" if should_promote else "Threshold not met",
            )
        )

    def _update_risks(self) -> None:
        state = self.state
        candidates = []
        if state.health.energy < 30 or state.health.stress > 70:
            candidates.append(("burnout", "high"))
        if state.wealth.cash < 0:
            candidates.append(("liquidity", "medium"))
        if state.relationships.manager < 25:
            candidates.append(("manager_relationship", "medium"))
        existing = {item.kind for item in state.risks if item.status == "open"}
        for kind, severity in candidates:
            if kind not in existing:
                state.risks.append(
                    RiskItem(
                        risk_id=f"risk_{content_hash([state.episode_id, state.month, kind])[:20]}",
                        month=state.month,
                        kind=kind,
                        severity=severity,
                        status="open",
                        source_ref=f"episode:{state.episode_id}:month:{state.month}",
                    )
                )

    def step(
        self,
        action: CareerAction,
        *,
        idempotency_key: str,
        core_run_id: str,
    ) -> tuple[StateSnapshot, CareerReceipt]:
        state = self.state
        if idempotency_key in self._receipts_by_key:
            existing = self._receipts_by_key[idempotency_key]
            expected_action_hash = action.action_hash(episode_id=state.episode_id, month=existing.month)
            if expected_action_hash != existing.action_hash:
                raise CareerError(ErrorCode.DUPLICATE_CONFLICT, "idempotency key reused for a different action")
            return self.snapshot(), existing
        if state.terminated:
            raise CareerError(ErrorCode.EPISODE_TERMINATED, "episode is terminated")
        previous_hash = state.state_hash()
        if action.expected_state_hash != previous_hash:
            raise CareerError(ErrorCode.STATE_CONFLICT, "expected state hash does not match current state")
        if action.action_id not in self.ACTIONS:
            raise CareerError(ErrorCode.INVALID_ACTION, f"unknown action {action.action_id}")
        try:
            action.allocation.validate()
        except ValueError as exc:
            raise CareerError(ErrorCode.INVALID_ALLOCATION, str(exc)) from exc
        target_month = state.month + 1
        action_hash = action.action_hash(episode_id=state.episode_id, month=target_month)
        event = self._event_for_month(target_month)
        self._apply_event(event)
        self._apply_action(action)
        state.month = target_month
        state.quarter = (state.month + 2) // 3
        state.organization.tenure_months = state.month
        state.wealth.cash += state.wealth.income - state.wealth.expense
        state.health.energy -= 1
        state.health.stress += 1

        for owner in (state.relationships, state.skills, state.health):
            for key, value in vars(owner).items():
                setattr(owner, key, _bounded(value))
        state.performance = _bounded(state.performance)
        state.wealth.income = max(0, state.wealth.income)
        self._periodic_review()
        self._update_risks()
        state.chosen_actions.append(
            ChosenAction(
                month=state.month,
                action_id=action.action_id,
                action_hash=action_hash,
                reason=action.reason,
            )
        )
        if state.month >= 48:
            state.terminated = True
        current_score = self.score()
        state.outcomes.append(
            CareerOutcome(
                month=state.month,
                score=current_score,
                terminal=state.terminated,
                summary="Observed-state score; not an official competition score.",
            )
        )
        snapshot = self.snapshot()
        receipt = CareerReceipt(
            schema_version="career-receipt/v1",
            receipt_id=f"cr_{content_hash([idempotency_key, action_hash, snapshot.state_hash])[:24]}",
            episode_id=state.episode_id,
            workspace_id=state.workspace_id,
            month=state.month,
            idempotency_key=idempotency_key,
            action_hash=action_hash,
            previous_state_hash=previous_hash,
            state_hash=snapshot.state_hash,
            simulator_version=self.simulator_version,
            acceptance_kind=self.acceptance_kind,
            official_receipt_id=None,
            request_hash=content_hash({
                "episode_id": state.episode_id,
                "month": state.month,
                "idempotency_key": idempotency_key,
                "action_hash": action_hash,
                "core_run_id": core_run_id,
            }),
            score=current_score,
            event_ref=f"event:{event.event_id}",
            core_run_id=core_run_id,
            evidence_refs=(f"run:{core_run_id}",),
        )
        self._receipts_by_key[idempotency_key] = receipt
        return snapshot, receipt

    def score(self) -> float:
        state = self.state
        score = (
            state.performance * 0.3
            + state.skills.technical * 0.15
            + state.skills.leadership * 0.1
            + state.relationships.manager * 0.1
            + state.relationships.network * 0.1
            + state.health.energy * 0.15
            + max(-50, min(150, state.wealth.cash / 20)) * 0.1
        )
        return round(score, 4)

    def snapshot(self) -> StateSnapshot:
        return StateSnapshot.capture(self.state)

    def restore(self, snapshot: StateSnapshot) -> None:
        if snapshot.simulator_version != self.simulator_version:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "snapshot simulator version mismatch")
        try:
            restored = snapshot.restore()
        except ValueError as exc:
            raise CareerError(ErrorCode.HASH_MISMATCH, str(exc)) from exc
        self._state = restored
        self._receipts_by_key.clear()

    def terminate(self) -> StateSnapshot:
        self.state.terminated = True
        return self.snapshot()

    @classmethod
    def replay(
        cls,
        *,
        initial_snapshot: StateSnapshot,
        profile: CareerProfile,
        actions: Sequence[CareerAction],
        core_run_id: str,
    ) -> tuple[StateSnapshot, tuple[CareerReceipt, ...]]:
        engine = cls(profile)
        engine.restore(initial_snapshot)
        receipts = []
        for index, original in enumerate(actions, start=1):
            replay_action = CareerAction(
                action_id=original.action_id,
                allocation=original.allocation,
                reason=original.reason,
                expected_state_hash=engine.state.state_hash(),
                policy_version=original.policy_version,
            )
            snapshot, receipt = engine.step(
                replay_action,
                idempotency_key=f"replay:{engine.state.episode_id}:{index}",
                core_run_id=core_run_id,
            )
            receipts.append(receipt)
        return snapshot, tuple(receipts)


class OfficialCareerSimulatorAdapter:
    """Pinned, bounded adapter for a provided official simulator bridge.

    Loading is fail-closed. The adapter never substitutes the reference engine
    and never reports official acceptance when the configured distribution or
    exact version is absent.
    """

    contract_version = SIMULATOR_CONTRACT_VERSION
    acceptance_kind = "official_target"

    def __init__(
        self,
        *,
        module_name: str,
        expected_version: str,
        timeout_seconds: float = 10.0,
        retries: int = 1,
    ):
        if not module_name or not expected_version or expected_version in {"unknown", "latest"}:
            raise IntegrationUnavailable("official simulator module and exact version pin are required")
        try:
            module = importlib.import_module(module_name)
        except (ImportError, ModuleNotFoundError) as exc:
            raise IntegrationUnavailable(f"official simulator distribution {module_name!r} is unavailable") from exc
        actual_version = str(getattr(module, "__version__", ""))
        if actual_version != expected_version:
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                f"official simulator version mismatch: expected {expected_version}, got {actual_version or 'missing'}",
            )
        factory = getattr(module, "create_agentops_career_bridge", None)
        if not callable(factory):
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official simulator bridge factory is missing")
        self._bridge = factory()
        required = (
            "initialize", "observe", "legal_actions", "step", "read_step_receipt",
            "replay", "score", "snapshot", "restore", "terminate",
        )
        missing = [name for name in required if not callable(getattr(self._bridge, name, None))]
        if missing:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official bridge missing: " + ", ".join(missing))
        self.simulator_version = f"{module_name}/{actual_version}"
        bridge_metadata = getattr(self._bridge, "integration_metadata", None)
        if not isinstance(bridge_metadata, Mapping):
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                "official bridge requires signed integration metadata",
            )
        if (
            bridge_metadata.get("acceptance_kind") != "official_target"
            or bridge_metadata.get("distribution") != module_name
            or bridge_metadata.get("version") != actual_version
            or bridge_metadata.get("trust_status") != "trusted"
            or bridge_metadata.get("revocation_checked") is not True
            or bridge_metadata.get("revoked") is not False
            or bridge_metadata.get("signature_verified") is not True
        ):
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                "official bridge trust metadata failed",
            )
        self.timeout_seconds = max(0.1, float(timeout_seconds))
        self.retries = max(0, min(int(retries), 3))

    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        last_timeout: FutureTimeout | None = None
        read_only = name in {"observe", "legal_actions", "score", "snapshot", "read_step_receipt", "replay"}
        for _attempt in range((self.retries + 1) if read_only else 1):
            pool = ThreadPoolExecutor(max_workers=1)
            future = pool.submit(getattr(self._bridge, name), *args, **kwargs)
            try:
                result = future.result(timeout=self.timeout_seconds)
                pool.shutdown(wait=True)
                return result
            except FutureTimeout as exc:
                future.cancel()
                pool.shutdown(wait=False, cancel_futures=True)
                last_timeout = exc
        raise CareerError(ErrorCode.SIMULATOR_TIMEOUT, f"official simulator {name} timed out") from last_timeout

    def initialize(self, **kwargs: Any) -> StateSnapshot:
        snapshot = self._call("initialize", **kwargs)
        if not isinstance(snapshot, StateSnapshot) or snapshot.simulator_version != self.simulator_version:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official initialize returned invalid snapshot")
        return snapshot

    def observe(self) -> dict[str, Any]:
        observation = self._call("observe")
        if not isinstance(observation, Mapping):
            raise CareerError(ErrorCode.FUTURE_ACCESS_DENIED, "official observation is not a mapping")
        isolation = evaluate_future_isolation(observation)
        if not isolation["pass"]:
            raise CareerError(
                ErrorCode.FUTURE_ACCESS_DENIED,
                "official observation failed recursive future isolation: " + ", ".join(isolation["violation_paths"]),
            )
        return dict(observation)

    def legal_actions(self) -> tuple[dict[str, str], ...]:
        return tuple(self._call("legal_actions"))

    def reconcile_step(self, idempotency_key: str, *, request_hash: str):
        existing = self._call(
            "read_step_receipt", idempotency_key, request_hash=request_hash
        )
        if existing is not None:
            return self._validate_step_result(
                existing, idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
        return None

    def launch_step(
        self, action: CareerAction, *, idempotency_key: str,
        core_run_id: str, request_hash: str,
    ):
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(
            self._bridge.step,
            action,
            idempotency_key=idempotency_key,
            core_run_id=core_run_id,
            request_hash=request_hash,
        )
        try:
            result = future.result(timeout=self.timeout_seconds)
            pool.shutdown(wait=True)
        except FutureTimeout as exc:
            future.cancel()
            pool.shutdown(wait=False, cancel_futures=True)
            reconciled = self.reconcile_step(
                idempotency_key, request_hash=request_hash
            )
            if reconciled is None:
                raise CareerError(
                    ErrorCode.SIMULATOR_TIMEOUT,
                    "official step timed out and authoritative idempotency readback found no receipt",
                ) from exc
            return reconciled
        return self._validate_step_result(
            result, idempotency_key=idempotency_key, request_hash=request_hash
        )

    def step(
        self, action: CareerAction, *, idempotency_key: str,
        core_run_id: str, request_hash: str | None = None,
    ):
        if not request_hash:
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                "official step requires a durable request hash",
            )
        existing = self.reconcile_step(idempotency_key, request_hash=request_hash)
        if existing is not None:
            return existing
        return self.launch_step(
            action, idempotency_key=idempotency_key,
            core_run_id=core_run_id, request_hash=request_hash,
        )

    def _validate_step_result(
        self, result: Any, *, idempotency_key: str, request_hash: str,
    ):
        if (
            not isinstance(result, tuple)
            or len(result) != 2
            or not isinstance(result[0], StateSnapshot)
            or not isinstance(result[1], CareerReceipt)
        ):
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official step returned invalid snapshot/receipt")
        if result[1].idempotency_key != idempotency_key:
            raise CareerError(ErrorCode.DUPLICATE_CONFLICT, "official readback idempotency binding differs")
        if result[0].state_hash != result[1].state_hash:
            raise CareerError(ErrorCode.HASH_MISMATCH, "official step state/receipt hashes differ")
        if (
            result[1].acceptance_kind != "official_target"
            or not result[1].official_receipt_id
            or result[1].simulator_version != self.simulator_version
            or result[0].simulator_version != self.simulator_version
            or result[1].request_hash != request_hash
        ):
            raise CareerError(
                ErrorCode.SIMULATOR_INCOMPATIBLE,
                "official receipt lacks trusted target/request binding",
            )
        return result

    def replay(
        self, *, initial_snapshot: StateSnapshot, actions: Sequence[CareerAction], expected_state_hash: str
    ) -> Mapping[str, Any]:
        result = self._call(
            "replay",
            initial_snapshot=initial_snapshot,
            actions=actions,
            expected_state_hash=expected_state_hash,
        )
        if (
            not isinstance(result, Mapping)
            or result.get("read_only") is not True
            or result.get("hash_match") is not True
            or result.get("state_hash") != expected_state_hash
            or result.get("simulator_version") != self.simulator_version
        ):
            raise CareerError(ErrorCode.REPLAY_DIVERGED, "official replay receipt binding failed")
        return dict(result)

    def score(self) -> float:
        return float(self._call("score"))

    def snapshot(self) -> StateSnapshot:
        snapshot = self._call("snapshot")
        if not isinstance(snapshot, StateSnapshot) or snapshot.simulator_version != self.simulator_version:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official snapshot has invalid type")
        return snapshot

    def restore(self, snapshot: StateSnapshot) -> None:
        if snapshot.simulator_version != self.simulator_version:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official restore version mismatch")
        self._call("restore", snapshot)

    def terminate(self) -> StateSnapshot:
        snapshot = self._call("terminate")
        if not isinstance(snapshot, StateSnapshot) or snapshot.simulator_version != self.simulator_version:
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official terminate returned invalid snapshot")
        return snapshot


def create_reference_simulator(profile: CareerProfile | None = None) -> ReferenceCareerSimulator:
    return ReferenceCareerSimulator(profile)


def create_official_simulator(**configuration: Any) -> OfficialCareerSimulatorAdapter:
    return OfficialCareerSimulatorAdapter(**configuration)
