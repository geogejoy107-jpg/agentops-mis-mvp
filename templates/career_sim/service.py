"""Career workflow service with Core-reference authorization and recovery."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean
from typing import Any, Callable, Mapping, Sequence

from .errors import CareerError, ErrorCode, IntegrationUnavailable
from .models import CareerAction, CareerProfile, CareerReceipt, StateSnapshot
from .policy import ExplainableCareerPolicy
from .simulator import (
    CareerSimulatorExecutor,
    OFFICIAL_GATE_STATUS,
    ReferenceCareerSimulator,
)
from .store import BackupReceipt, CareerStore, MigrationReceipt

_CORE_REF_RE = re.compile(r"^[a-z][a-z0-9_]*:[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


@dataclass(frozen=True)
class PermissionContext:
    workspace_id: str
    core_identity_id: str
    actions: frozenset[str]

    def require(self, action: str, workspace_id: str) -> None:
        if self.workspace_id != workspace_id:
            raise CareerError(ErrorCode.WORKSPACE_MISMATCH, "permission context workspace mismatch")
        if action not in self.actions:
            raise CareerError(ErrorCode.PERMISSION_DENIED, f"missing permission {action}")


READ_PERMISSION = "career_sim.permission.read"
RUN_PERMISSION = "career_sim.permission.run"
ADMIN_PERMISSION = "career_sim.permission.admin"


def create_permission_context(
    workspace_id: str, core_identity_id: str, actions: Sequence[str]
) -> PermissionContext:
    return PermissionContext(workspace_id, core_identity_id, frozenset(actions))


def _snapshot_from_mapping(value: Mapping[str, Any]) -> StateSnapshot:
    return StateSnapshot(
        schema_version=value["schema_version"],
        episode_id=value["episode_id"],
        month=int(value["month"]),
        state=dict(value["state"]),
        state_hash=value["state_hash"],
        simulator_version=value["simulator_version"],
    )


class CareerSimService:
    """Coordinates simulator and domain persistence without duplicating MIS Core."""

    def __init__(
        self,
        store: CareerStore,
        *,
        official_factory: Callable[[CareerProfile], CareerSimulatorExecutor] | None = None,
    ):
        self.store = store
        self.official_factory = official_factory
        self._executors: dict[str, CareerSimulatorExecutor] = {}

    def install(self) -> MigrationReceipt:
        return self.store.migrate()

    @staticmethod
    def _validate_core_ref(value: str, kind: str) -> None:
        if not isinstance(value, str) or not value.startswith(f"{kind}:") or not _CORE_REF_RE.fullmatch(value):
            raise ValueError(f"{kind} must be a bounded MIS Core reference")

    def _executor_for_profile(self, profile: CareerProfile) -> CareerSimulatorExecutor:
        if profile.simulator_mode == "reference":
            return ReferenceCareerSimulator(profile)
        if profile.simulator_mode == "official":
            if self.official_factory is None:
                raise IntegrationUnavailable(
                    "official Career simulator is not available; reference mode cannot satisfy official acceptance"
                )
            executor = self.official_factory(profile)
            if executor.acceptance_kind != "official_target":
                raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official factory returned non-official executor")
            if executor.simulator_version != profile.simulator_version:
                raise CareerError(
                    ErrorCode.SIMULATOR_INCOMPATIBLE,
                    "official factory returned a simulator outside the profile pin",
                )
            return executor
        raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "unknown simulator mode")

    def create_episode(
        self,
        *,
        permission: PermissionContext,
        profile: CareerProfile,
        seed: int,
        core_task_id: str,
        core_plan_id: str,
        core_run_id: str,
        episode_id: str | None = None,
    ) -> StateSnapshot:
        permission.require(RUN_PERMISSION, permission.workspace_id)
        self._validate_core_ref(permission.core_identity_id, "identity")
        self._validate_core_ref(core_task_id, "task")
        self._validate_core_ref(core_plan_id, "plan")
        self._validate_core_ref(core_run_id, "run")
        episode_id = episode_id or f"cep_{uuid.uuid4().hex[:24]}"
        if not re.fullmatch(r"cep_[a-f0-9]{24}|bench_[a-z0-9_]{1,80}", episode_id):
            raise ValueError("episode_id has invalid form")
        executor = self._executor_for_profile(profile)
        snapshot = executor.initialize(
            episode_id=episode_id,
            workspace_id=permission.workspace_id,
            profile=profile,
            seed=int(seed),
        )
        self.store.create_episode(
            profile=profile,
            snapshot=snapshot,
            acceptance_kind=executor.acceptance_kind,
            core_task_id=core_task_id,
            core_plan_id=core_plan_id,
            core_run_id=core_run_id,
        )
        self._executors[episode_id] = executor
        return snapshot

    def resume(self, episode_id: str, *, permission: PermissionContext) -> StateSnapshot:
        permission.require(RUN_PERMISSION, permission.workspace_id)
        return self._rehydrate(episode_id, permission)

    def _rehydrate(
        self, episode_id: str, permission: PermissionContext
    ) -> StateSnapshot:
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        profile = CareerProfile(**row["profile"])
        executor = self._executor_for_profile(profile)
        snapshot = _snapshot_from_mapping(row["latest_snapshot"])
        executor.restore(snapshot)
        self._executors[episode_id] = executor
        return snapshot

    def _executor(self, episode_id: str, permission: PermissionContext) -> CareerSimulatorExecutor:
        executor = self._executors.get(episode_id)
        if executor is None:
            self._rehydrate(episode_id, permission)
            executor = self._executors[episode_id]
        return executor

    def observe(self, episode_id: str, *, permission: PermissionContext) -> dict[str, Any]:
        permission.require(READ_PERMISSION, permission.workspace_id)
        self.store.episode(episode_id, workspace_id=permission.workspace_id)
        return self._executor(episode_id, permission).observe()

    def step(
        self,
        episode_id: str,
        action: CareerAction,
        *,
        permission: PermissionContext,
        idempotency_key: str,
        core_run_id: str,
        model_cost_usd: float = 0.0,
    ) -> tuple[StateSnapshot, CareerReceipt]:
        permission.require(RUN_PERMISSION, permission.workspace_id)
        self._validate_core_ref(core_run_id, "run")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", idempotency_key):
            raise ValueError("idempotency key has invalid form")
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        existing = self.store.step_by_idempotency(
            episode_id, workspace_id=permission.workspace_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            requested_hash = action.action_hash(episode_id=episode_id, month=int(existing["month"]))
            if requested_hash != existing["action_hash"]:
                raise CareerError(ErrorCode.DUPLICATE_CONFLICT, "idempotency key reused with another action")
            return _snapshot_from_mapping(existing["snapshot"]), CareerReceipt.from_dict(existing["receipt"])
        executor = self._executor(episode_id, permission)
        before = executor.snapshot()
        try:
            snapshot, receipt = executor.step(
                action,
                idempotency_key=idempotency_key,
                core_run_id=core_run_id.removeprefix("run:"),
            )
            stored = self.store.save_step(
                action=action,
                snapshot=snapshot,
                receipt=receipt,
                model_cost_usd=model_cost_usd,
                model_budget_usd=CareerProfile(**row["profile"]).model_budget_usd,
            )
            return snapshot, stored
        except Exception:
            executor.restore(before)
            raise

    def run_to_completion(
        self,
        episode_id: str,
        *,
        permission: PermissionContext,
        core_run_id: str,
        policy: ExplainableCareerPolicy | None = None,
        stop_after_month: int = 48,
    ) -> StateSnapshot:
        policy = policy or ExplainableCareerPolicy()
        snapshot = self._executor(episode_id, permission).snapshot()
        while snapshot.month < min(48, int(stop_after_month)) and not snapshot.state["terminated"]:
            observation = self.observe(episode_id, permission=permission)
            action = policy.decide(observation)
            snapshot, _receipt = self.step(
                episode_id,
                action,
                permission=permission,
                idempotency_key=f"{episode_id}:month:{snapshot.month + 1}",
                core_run_id=core_run_id,
            )
        return snapshot

    def replay(
        self,
        episode_id: str,
        *,
        permission: PermissionContext,
        core_run_id: str,
    ) -> dict[str, Any]:
        permission.require(READ_PERMISSION, permission.workspace_id)
        self._validate_core_ref(core_run_id, "run")
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        if row["simulator_acceptance_kind"] != "offline_reference_only":
            raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official replay must use its pinned official adapter")
        initial = _snapshot_from_mapping(row["initial_snapshot"])
        profile = CareerProfile(**row["profile"])
        actions = self.store.actions(episode_id, workspace_id=permission.workspace_id)
        replayed, receipts = ReferenceCareerSimulator.replay(
            initial_snapshot=initial,
            profile=profile,
            actions=actions,
            core_run_id=core_run_id.removeprefix("run:"),
        )
        if replayed.state_hash != row["latest_state_hash"]:
            raise CareerError(ErrorCode.REPLAY_DIVERGED, "replayed state hash differs from persisted state")
        return {
            "schema_version": "career-replay-receipt/v1",
            "episode_id": episode_id,
            "months_replayed": len(receipts),
            "state_hash": replayed.state_hash,
            "expected_state_hash": row["latest_state_hash"],
            "hash_match": True,
            "simulator_version": replayed.simulator_version,
            "acceptance_kind": "offline_reference_only",
            "official_acceptance": False,
        }

    @staticmethod
    def benchmark_reference(
        *, profile: CareerProfile, seeds: Sequence[int], policy: ExplainableCareerPolicy | None = None
    ) -> dict[str, Any]:
        if profile.simulator_mode != "reference":
            raise ValueError("reference benchmark requires a reference profile")
        normalized_seeds = tuple(dict.fromkeys(int(seed) for seed in seeds))
        if len(normalized_seeds) < 3:
            raise ValueError("multiseed benchmark requires at least three unique seeds")
        policy = policy or ExplainableCareerPolicy()
        results = []
        for seed in normalized_seeds:
            engine = ReferenceCareerSimulator(profile)
            engine.initialize(
                episode_id=f"bench_seed_{seed}", workspace_id="benchmark", profile=profile, seed=seed
            )
            while not engine.state.terminated:
                action = policy.decide(engine.observe())
                engine.step(
                    action,
                    idempotency_key=f"bench:{seed}:{engine.state.month + 1}",
                    core_run_id="benchmark",
                )
            results.append({"seed": seed, "score": engine.score(), "state_hash": engine.state.state_hash()})
        scores = [item["score"] for item in results]
        return {
            "schema_version": "career-benchmark-report/v1",
            "profile_id": profile.profile_id,
            "profile_version": profile.version,
            "simulator_version": "career-reference-simulator/1.0.0",
            "acceptance_kind": "offline_reference_only",
            "official_acceptance": False,
            "seed_count": len(results),
            "mean_score": round(fmean(scores), 4),
            "min_score": min(scores),
            "max_score": max(scores),
            "results": results,
        }

    def backup(self, destination: str | Path, *, permission: PermissionContext) -> BackupReceipt:
        permission.require(ADMIN_PERMISSION, permission.workspace_id)
        return self.store.backup(destination)

    def health(self) -> dict[str, Any]:
        database = self.store.verify()
        return {
            "schema_version": "career-health/v1",
            "status": "degraded" if OFFICIAL_GATE_STATUS != "AVAILABLE" else "ready",
            "database": database,
            "reference_simulator": "ready",
            "official_simulator": OFFICIAL_GATE_STATUS,
            "official_acceptance_ready": False,
            "reason": "official simulator distribution and exact version were not provided",
        }


def create_service(database_path: str) -> CareerSimService:
    return CareerSimService(CareerStore(database_path))


def create_workflow(database_path: str) -> CareerSimService:
    return create_service(database_path)
