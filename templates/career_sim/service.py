"""Career workflow service with Core-reference authorization and recovery."""

from __future__ import annotations

import re
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import fmean
from typing import Any, Callable, Mapping, Sequence

from .errors import CareerError, ErrorCode, IntegrationUnavailable
from .models import CareerAction, CareerProfile, CareerReceipt, StateSnapshot, content_hash
from .policy import ExplainableCareerPolicy
from .ports import MisCorePort, require_readback, validate_memory_review, validate_runtime_receipt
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
    core_permission_id: str = "permission:career_sim"

    def require(self, action: str, workspace_id: str) -> None:
        if self.workspace_id != workspace_id:
            raise CareerError(ErrorCode.WORKSPACE_MISMATCH, "permission context workspace mismatch")
        if action not in self.actions:
            raise CareerError(ErrorCode.PERMISSION_DENIED, f"missing permission {action}")


READ_PERMISSION = "career_sim.permission.read"
RUN_PERMISSION = "career_sim.permission.run"
ADMIN_PERMISSION = "career_sim.permission.admin"


def create_permission_context(
    workspace_id: str,
    core_identity_id: str,
    actions: Sequence[str],
    core_permission_id: str = "permission:career_sim",
) -> PermissionContext:
    return PermissionContext(workspace_id, core_identity_id, frozenset(actions), core_permission_id)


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
        core_port: MisCorePort | None = None,
        official_factory: Callable[[CareerProfile], CareerSimulatorExecutor] | None = None,
    ):
        self.store = store
        self.core_port = core_port
        self.official_factory = official_factory
        self._executors: dict[str, CareerSimulatorExecutor] = {}

    def install(self) -> MigrationReceipt:
        return self.store.migrate()

    def _core(self) -> MisCorePort:
        if self.core_port is None:
            raise IntegrationUnavailable("MIS Core port is required for governed Career operations")
        return self.core_port

    def _read_core(self, kind: str, reference: str, workspace_id: str) -> Mapping[str, Any]:
        self._validate_core_ref(reference, kind)
        return require_readback(
            self._core().read_authority(kind, reference, workspace_id=workspace_id),
            kind=kind,
            reference=reference,
            workspace_id=workspace_id,
        )

    def _authorize(self, permission: PermissionContext, action: str) -> None:
        permission.require(action, permission.workspace_id)
        self._read_core("identity", permission.core_identity_id, permission.workspace_id)
        self._read_core("permission", permission.core_permission_id, permission.workspace_id)
        decision = self._core().authorize(
            identity_id=permission.core_identity_id,
            permission_id=permission.core_permission_id,
            action=action,
            workspace_id=permission.workspace_id,
        )
        if decision.get("decision") != "allow" or decision.get("readback_ok") is not True:
            raise CareerError(ErrorCode.PERMISSION_DENIED, "MIS Core permission readback denied")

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
        core_project_id: str,
        episode_id: str | None = None,
    ) -> StateSnapshot:
        self._authorize(permission, RUN_PERMISSION)
        self._read_core("workspace", f"workspace:{permission.workspace_id}", permission.workspace_id)
        for kind, reference in (
            ("project", core_project_id),
            ("task", core_task_id),
            ("plan", core_plan_id),
            ("run", core_run_id),
        ):
            self._read_core(kind, reference, permission.workspace_id)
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
            core_project_id=core_project_id,
            core_task_id=core_task_id,
            core_plan_id=core_plan_id,
            core_run_id=core_run_id,
        )
        self._executors[episode_id] = executor
        return snapshot

    def resume(self, episode_id: str, *, permission: PermissionContext) -> StateSnapshot:
        self._authorize(permission, RUN_PERMISSION)
        return self._rehydrate(episode_id, permission)

    def _rehydrate(
        self, episode_id: str, permission: PermissionContext
    ) -> StateSnapshot:
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        self._validate_episode_core(row, permission.workspace_id)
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
        self._authorize(permission, READ_PERMISSION)
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        self._validate_episode_core(row, permission.workspace_id)
        return self._executor(episode_id, permission).observe()

    def read_snapshot(self, episode_id: str, *, permission: PermissionContext) -> StateSnapshot:
        self._authorize(permission, READ_PERMISSION)
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        self._validate_episode_core(row, permission.workspace_id)
        return _snapshot_from_mapping(row["latest_snapshot"])

    def _validate_episode_core(self, row: Mapping[str, Any], workspace_id: str) -> None:
        for kind, field in (
            ("project", "core_project_id"),
            ("task", "core_task_id"),
            ("plan", "core_plan_id"),
            ("run", "core_run_id"),
        ):
            self._read_core(kind, str(row[field]), workspace_id)

    def step(
        self,
        episode_id: str,
        action: CareerAction,
        *,
        permission: PermissionContext,
        idempotency_key: str,
        core_run_id: str,
        runtime_receipt_id: str | None = None,
        prepared_action_id: str | None = None,
        approval_id: str | None = None,
    ) -> tuple[StateSnapshot, CareerReceipt]:
        self._authorize(permission, RUN_PERMISSION)
        self._read_core("run", core_run_id, permission.workspace_id)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", idempotency_key):
            raise ValueError("idempotency key has invalid form")
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        self._validate_episode_core(row, permission.workspace_id)
        existing = self.store.step_by_idempotency(
            episode_id, workspace_id=permission.workspace_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            requested_hash = action.action_hash(episode_id=episode_id, month=int(existing["month"]))
            if requested_hash != existing["action_hash"]:
                raise CareerError(ErrorCode.DUPLICATE_CONFLICT, "idempotency key reused with another action")
            stored_receipt = CareerReceipt.from_dict(existing["receipt"])
            self._ensure_core_event(stored_receipt, permission.workspace_id)
            return _snapshot_from_mapping(existing["snapshot"]), stored_receipt
        executor = self._executor(episode_id, permission)
        next_month = int(row["latest_month"]) + 1
        runtime_receipt_id = runtime_receipt_id or f"runtime:none:{episode_id}:{next_month}"
        runtime_receipt = validate_runtime_receipt(
            self._core().read_runtime_receipt(
                runtime_receipt_id,
                run_id=core_run_id,
                workspace_id=permission.workspace_id,
                month=next_month,
            ),
            receipt_id=runtime_receipt_id,
            run_id=core_run_id,
            workspace_id=permission.workspace_id,
            month=next_month,
        )
        if executor.acceptance_kind == "official_target":
            if prepared_action_id is None or approval_id is None:
                raise CareerError(ErrorCode.PERMISSION_DENIED, "official step requires PreparedAction and Approval")
            prepared = self._read_core("prepared_action", prepared_action_id, permission.workspace_id)
            approval = self._read_core("approval", approval_id, permission.workspace_id)
            expected_hash = action.action_hash(episode_id=episode_id, month=next_month)
            if prepared.get("action_hash") != expected_hash or approval.get("action_hash") != expected_hash:
                raise CareerError(ErrorCode.HASH_MISMATCH, "PreparedAction/Approval action hash mismatch")
            if approval.get("status") != "approved" or approval.get("prepared_action_id") != prepared_action_id:
                raise CareerError(ErrorCode.PERMISSION_DENIED, "MIS Core approval binding is invalid")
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
                runtime_receipt=runtime_receipt,
                model_budget_usd=CareerProfile(**row["profile"]).model_budget_usd,
                max_model_calls_per_month=CareerProfile(**row["profile"]).max_model_calls_per_month,
            )
            self._ensure_core_event(stored, permission.workspace_id)
            return snapshot, stored
        except Exception:
            executor.restore(before)
            raise

    def _ensure_core_event(self, receipt: CareerReceipt, workspace_id: str) -> Mapping[str, Any]:
        key = f"career_sim:{receipt.episode_id}:{receipt.month}"
        event = {
            "schema_version": "career-domain-event/v1",
            "type": "career_sim.month.completed",
            "workspace_id": workspace_id,
            "episode_id": receipt.episode_id,
            "month": receipt.month,
            "receipt_id": receipt.receipt_id,
            "state_hash": receipt.state_hash,
            "run_id": f"run:{receipt.core_run_id}",
        }
        appended = self._core().append_domain_event(event, idempotency_key=key)
        event_id = str(appended.get("event_id", ""))
        readback = self._core().read_domain_event(event_id, idempotency_key=key)
        if (
            not event_id
            or readback.get("event_id") != event_id
            or readback.get("idempotency_key") != key
            or readback.get("payload", {}).get("state_hash") != receipt.state_hash
            or readback.get("status") not in {"pending", "delivered"}
            or readback.get("readback_ok") is not True
        ):
            raise CareerError(ErrorCode.STATE_CONFLICT, "MIS Core outbox readback failed")
        self.store.bind_core_event(
            episode_id=receipt.episode_id,
            workspace_id=workspace_id,
            month=receipt.month,
            event_id=event_id,
        )
        return readback

    def propose_memory(
        self,
        episode_id: str,
        *,
        permission: PermissionContext,
        month: int,
        summary: str,
        source_refs: Sequence[str],
    ) -> Mapping[str, Any]:
        self._authorize(permission, RUN_PERMISSION)
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        self._validate_episode_core(row, permission.workspace_id)
        if int(month) < 0 or int(month) > int(row["latest_month"]):
            raise ValueError("memory month must be within persisted observed history")
        if not summary.strip() or not source_refs:
            raise ValueError("memory summary and Core evidence refs are required")
        for reference in source_refs:
            kind = str(reference).split(":", 1)[0]
            if kind not in {"run", "artifact", "evaluation"}:
                raise ValueError("memory source must be a Core Run/Artifact/Evaluation")
            self._read_core(kind, str(reference), permission.workspace_id)
        key = f"career_sim:memory:{episode_id}:{int(month)}:{content_hash([summary, sorted(source_refs)])}"
        proposed = self._core().propose_memory(
            {
                "workspace_id": permission.workspace_id,
                "episode_id": episode_id,
                "month": int(month),
                "status": "candidate",
                "summary": summary.strip(),
                "source_refs": list(source_refs),
            },
            idempotency_key=key,
        )
        review_id = str(proposed.get("review_id", ""))
        return validate_memory_review(
            self._core().read_memory_review(review_id),
            review_id=review_id,
            episode_id=episode_id,
            month=int(month),
        )

    def prepare_action(
        self,
        episode_id: str,
        action: CareerAction,
        *,
        permission: PermissionContext,
        core_run_id: str,
        idempotency_key: str,
    ) -> Mapping[str, Any]:
        self._authorize(permission, RUN_PERMISSION)
        self._read_core("run", core_run_id, permission.workspace_id)
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        self._validate_episode_core(row, permission.workspace_id)
        month = int(row["latest_month"]) + 1
        if action.expected_state_hash != row["latest_state_hash"]:
            raise CareerError(ErrorCode.STATE_CONFLICT, "action preparation used stale state")
        action_hash = action.action_hash(episode_id=episode_id, month=month)
        prepared = self._core().prepare_action(
            {
                "workspace_id": permission.workspace_id,
                "episode_id": episode_id,
                "month": month,
                "run_id": core_run_id,
                "action_hash": action_hash,
                "action": {
                    "action_id": action.action_id,
                    "allocation": asdict(action.allocation),
                    "reason": action.reason,
                    "expected_state_hash": action.expected_state_hash,
                    "policy_version": action.policy_version,
                },
            },
            idempotency_key=idempotency_key,
        )
        if prepared.get("readback_ok") is not True or prepared.get("action_hash") != action_hash:
            raise CareerError(ErrorCode.HASH_MISMATCH, "PreparedAction readback binding failed")
        return dict(prepared)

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
                runtime_receipt_id=f"runtime:none:{episode_id}:{snapshot.month + 1}",
            )
        return snapshot

    def replay(
        self,
        episode_id: str,
        *,
        permission: PermissionContext,
        core_run_id: str,
    ) -> dict[str, Any]:
        self._authorize(permission, READ_PERMISSION)
        self._read_core("run", core_run_id, permission.workspace_id)
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        self._validate_episode_core(row, permission.workspace_id)
        initial = _snapshot_from_mapping(row["initial_snapshot"])
        profile = CareerProfile(**row["profile"])
        actions = self.store.actions(episode_id, workspace_id=permission.workspace_id)
        if row["simulator_acceptance_kind"] == "official_target":
            executor = self._executor(episode_id, permission)
            replay_method = getattr(executor, "replay", None)
            if not callable(replay_method):
                raise CareerError(ErrorCode.SIMULATOR_INCOMPATIBLE, "official executor lacks read-only replay")
            result = replay_method(
                initial_snapshot=initial,
                actions=actions,
                expected_state_hash=row["latest_state_hash"],
            )
            return {
                "schema_version": "career-replay-receipt/v1",
                "episode_id": episode_id,
                "months_replayed": int(row["latest_month"]),
                "acceptance_kind": "official_target",
                "official_acceptance": False,
                **dict(result),
            }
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
        self._authorize(permission, ADMIN_PERMISSION)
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


def create_service(database_path: str, *, core_port: MisCorePort | None = None) -> CareerSimService:
    return CareerSimService(CareerStore(database_path), core_port=core_port)


def create_workflow(database_path: str, *, core_port: MisCorePort | None = None) -> CareerSimService:
    return create_service(database_path, core_port=core_port)
