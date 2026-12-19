"""Career workflow service with Core-reference authorization and recovery."""

from __future__ import annotations

import re
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from statistics import fmean
from typing import Any, Mapping, Sequence
from weakref import WeakKeyDictionary

from template_runtime.contracts import validate_event_envelope
from template_runtime.protocols import TransactionalOutboxPort

from .errors import CareerError, ErrorCode, IntegrationUnavailable
from .models import CareerAction, CareerProfile, CareerReceipt, StateSnapshot, content_hash
from .policy import ExplainableCareerPolicy
from .ports import CoreReceiptVerifierPort, MisCorePort, require_readback, validate_memory_review
from .simulator import (
    CareerReplayExecutor,
    CareerReferenceReplayExecutor,
    CareerSimulatorExecutor,
    OFFICIAL_GATE_STATUS,
    OfficialCareerSimulatorAdapter,
    ReferenceCareerSimulator,
    VerifiedOfficialSimulatorComposition,
    reverify_production_official_composition,
    refresh_production_official_composition,
)
from .store import BackupReceipt, CareerStore, MigrationReceipt
from .trust import (
    AUTHORITY_PURPOSE, AUTHORIZATION_PURPOSE, PREPARED_ACTION_PURPOSE,
    MEMORY_REVIEW_PURPOSE, RUNTIME_RECEIPT_PURPOSE, build_production_core_receipt_verifier,
    require_production_core_receipt_verifier, verify_core_envelope,
)

_CORE_REF_RE = re.compile(r"^[a-z][a-z0-9_]*:[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_PRODUCTION_TRUST = object()
_SERVICE_TRUST: WeakKeyDictionary["CareerSimService", object] = WeakKeyDictionary()
_SERVICE_COMPOSITIONS: WeakKeyDictionary[
    "CareerSimService", VerifiedOfficialSimulatorComposition | None
] = WeakKeyDictionary()


def _service_trust(service: "CareerSimService") -> CoreReceiptVerifierPort:
    """Resolve trust from private module state, never instance attributes."""

    trust = _SERVICE_TRUST.get(service)
    if trust is None:
        raise IntegrationUnavailable("C0 receipt verifier is required for governed Career operations")
    if trust is _PRODUCTION_TRUST:
        return build_production_core_receipt_verifier()
    return trust  # type: ignore[return-value]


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
        outbox_port: TransactionalOutboxPort | None = None,
        official_composition: VerifiedOfficialSimulatorComposition | None = None,
    ):
        self.store = store
        self.core_port = core_port
        self.outbox_port = outbox_port
        _SERVICE_COMPOSITIONS[self] = official_composition
        self._executors: dict[str, CareerSimulatorExecutor] = {}

    @property
    def official_composition(self) -> VerifiedOfficialSimulatorComposition | None:
        return _SERVICE_COMPOSITIONS.get(self)

    def install(self) -> MigrationReceipt:
        return self.store.migrate()

    def _core(self) -> MisCorePort:
        if self.core_port is None:
            raise IntegrationUnavailable("MIS Core port is required for governed Career operations")
        return self.core_port

    def _outbox(self) -> TransactionalOutboxPort:
        if self.outbox_port is None:
            raise IntegrationUnavailable(
                "shared transactional outbox port is required for governed Career steps"
            )
        return self.outbox_port

    def require_production_trust(self) -> None:
        if _SERVICE_TRUST.get(self) is not _PRODUCTION_TRUST:
            raise IntegrationUnavailable("Career production service requires private fresh C0 trust")
        if self.official_composition is not None:
            _SERVICE_COMPOSITIONS[self] = refresh_production_official_composition(
                self.official_composition
            )
            return
        require_production_core_receipt_verifier(_service_trust(self))

    def _read_core(
        self, kind: str, reference: str, workspace_id: str,
        *, expected: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        self._validate_core_ref(reference, kind)
        expected_bindings = {
            **dict(expected or {}),
            "kind": kind,
            "id": reference,
            "workspace_id": workspace_id,
        }
        verified = verify_core_envelope(
            _service_trust(self), self._core().read_authority(kind, reference, workspace_id=workspace_id),
            purpose=AUTHORITY_PURPOSE, expected_bindings=expected_bindings,
        )
        return require_readback(
            verified,
            kind=kind,
            reference=reference,
            workspace_id=workspace_id,
            expected=expected,
        )

    def _authorize(self, permission: PermissionContext, action: str) -> None:
        permission.require(action, permission.workspace_id)
        self._read_core("identity", permission.core_identity_id, permission.workspace_id)
        self._read_core("permission", permission.core_permission_id, permission.workspace_id)
        bindings = {
            "identity_id": permission.core_identity_id,
            "permission_id": permission.core_permission_id,
            "action": action,
            "workspace_id": permission.workspace_id,
            "decision": "allow",
        }
        decision = verify_core_envelope(_service_trust(self), self._core().authorize(
            identity_id=permission.core_identity_id,
            permission_id=permission.core_permission_id,
            action=action,
            workspace_id=permission.workspace_id,
        ), purpose=AUTHORIZATION_PURPOSE, expected_bindings=bindings)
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
            if self.official_composition is None:
                raise IntegrationUnavailable(
                    "official Career simulator is not available; reference mode cannot satisfy official acceptance"
                )
            executor = OfficialCareerSimulatorAdapter(composition=self.official_composition)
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
        self._read_core("project", core_project_id, permission.workspace_id)
        self._read_core(
            "task", core_task_id, permission.workspace_id,
            expected={"project_id": core_project_id},
        )
        self._read_core(
            "plan", core_plan_id, permission.workspace_id,
            expected={"project_id": core_project_id, "task_id": core_task_id},
        )
        self._read_core(
            "run", core_run_id, permission.workspace_id,
            expected={
                "project_id": core_project_id, "task_id": core_task_id,
                "plan_id": core_plan_id, "identity_id": permission.core_identity_id,
            },
        )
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
        self._validate_episode_core(row, permission.workspace_id, permission.core_identity_id)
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
        self._validate_episode_core(row, permission.workspace_id, permission.core_identity_id)
        return self._executor(episode_id, permission).observe()

    def read_snapshot(self, episode_id: str, *, permission: PermissionContext) -> StateSnapshot:
        self._authorize(permission, READ_PERMISSION)
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        self._validate_episode_core(row, permission.workspace_id, permission.core_identity_id)
        return _snapshot_from_mapping(row["latest_snapshot"])

    def project_surface(
        self, surface: str, *, permission: PermissionContext,
        episode_id: str | None = None,
    ) -> tuple[Mapping[str, Any], ...]:
        self._authorize(permission, READ_PERMISSION)
        episodes = self.store.list_episodes(workspace_id=permission.workspace_id)
        if surface in {"home", "episodes"}:
            return episodes
        if surface == "runtime-health":
            return (self.health(),)
        if episode_id is None:
            return ()
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        self._validate_episode_core(row, permission.workspace_id, permission.core_identity_id)
        snapshot = row["latest_snapshot"]
        state = snapshot["state"]
        steps = self.store.steps(episode_id, workspace_id=permission.workspace_id)
        projections: dict[str, tuple[Mapping[str, Any], ...]] = {
            "profiles": (row["profile"],),
            "episode-create": (row["profile"],),
            "timeline": tuple({
                "month": item["month"], "state_hash": item["state_hash"],
                "action_hash": item["action_hash"], "receipt_id": item["receipt"]["receipt_id"],
                "core_event_id": item["core_event_id"],
            } for item in steps),
            "state": (snapshot,),
            "events": tuple({
                "month": item["month"], "event_ref": item["receipt"]["event_ref"],
                "core_event_id": item["core_event_id"],
            } for item in steps),
            "decisions": tuple(item["action"] for item in steps),
            "energy": tuple({"month": item["month"], **item["action"]["allocation"]} for item in steps),
            "relationships": ({"month": snapshot["month"], **state["relationships"]},),
            "skills-health-wealth": ({
                "month": snapshot["month"], "skills": state["skills"],
                "health": state["health"], "wealth": state["wealth"],
            },),
            "risks": tuple(state["risks"]),
            "reviews": tuple(state["reviews"]),
            "promotions": tuple(state["promotions"]),
            "replay": ({
                "episode_id": episode_id, "latest_month": row["latest_month"],
                "state_hash": row["latest_state_hash"], "simulator_version": row["simulator_version"],
            },),
            "reports": tuple(state["outcomes"]),
            "memory": (),
            "settings": (row["profile"],),
            "benchmark": (),
        }
        if surface not in projections:
            raise ValueError("unknown Career surface")
        return projections[surface]

    def _validate_episode_core(
        self, row: Mapping[str, Any], workspace_id: str, identity_id: str
    ) -> None:
        project_id = str(row["core_project_id"])
        task_id = str(row["core_task_id"])
        plan_id = str(row["core_plan_id"])
        run_id = str(row["core_run_id"])
        self._read_core("project", project_id, workspace_id)
        self._read_core("task", task_id, workspace_id, expected={"project_id": project_id})
        self._read_core(
            "plan", plan_id, workspace_id,
            expected={"project_id": project_id, "task_id": task_id},
        )
        self._read_core(
            "run", run_id, workspace_id,
            expected={
                "project_id": project_id, "task_id": task_id, "plan_id": plan_id,
                "identity_id": identity_id,
            },
        )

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
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        if core_run_id != row["core_run_id"]:
            raise CareerError(ErrorCode.STATE_CONFLICT, "step run differs from episode Core run")
        self._validate_episode_core(row, permission.workspace_id, permission.core_identity_id)
        # The simulator may perform an external side effect.  Resolve the
        # shared Core outbox before dispatch so a missing/faulted shared write
        # path cannot leave an official operation completed but unrecorded in
        # the domain ledger.
        outbox_port = self._outbox()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", idempotency_key):
            raise ValueError("idempotency key has invalid form")
        existing = self.store.step_by_idempotency(
            episode_id, workspace_id=permission.workspace_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            requested_hash = action.action_hash(episode_id=episode_id, month=int(existing["month"]))
            if requested_hash != existing["action_hash"]:
                raise CareerError(ErrorCode.DUPLICATE_CONFLICT, "idempotency key reused with another action")
            self.store.ensure_step_event(
                episode_id=episode_id, workspace_id=permission.workspace_id,
                idempotency_key=idempotency_key, outbox_port=outbox_port,
            )
            stored_receipt = CareerReceipt.from_dict(existing["receipt"])
            return _snapshot_from_mapping(existing["snapshot"]), stored_receipt
        executor = self._executor(episode_id, permission)
        next_month = int(row["latest_month"]) + 1
        runtime_receipt_id = runtime_receipt_id or f"runtime:none:{episode_id}:{next_month}"
        profile = CareerProfile(**row["profile"])
        runtime_request_hash = content_hash({
            "episode_id": episode_id,
            "month": next_month,
            "run_id": core_run_id,
            "action_hash": action.action_hash(episode_id=episode_id, month=next_month),
            "provider": profile.runtime_provider,
            "model": profile.runtime_model,
            "policy_hash": profile.runtime_policy_hash,
        })
        runtime_bindings = {
            "receipt_id": runtime_receipt_id, "run_id": core_run_id,
            "workspace_id": permission.workspace_id, "month": next_month,
            "status": "completed", "request_hash": runtime_request_hash,
            "provider": profile.runtime_provider, "model": profile.runtime_model,
            "policy_hash": profile.runtime_policy_hash,
        }
        runtime_receipt = verify_core_envelope(
            _service_trust(self),
            self._core().read_runtime_receipt(
                runtime_receipt_id,
                run_id=core_run_id,
                workspace_id=permission.workspace_id,
                month=next_month,
                request_hash=runtime_request_hash,
                provider=profile.runtime_provider,
                model=profile.runtime_model,
                policy_hash=profile.runtime_policy_hash,
            ),
            purpose=RUNTIME_RECEIPT_PURPOSE,
            expected_bindings=runtime_bindings,
        )
        calls, cost = int(runtime_receipt.get("model_calls", -1)), float(runtime_receipt.get("cost_usd", -1))
        if calls < 0 or cost < 0:
            raise ValueError("runtime receipt has invalid usage")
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
            if (
                prepared.get("run_id") != core_run_id
                or prepared.get("episode_id") != episode_id
                or int(prepared.get("month", -1)) != next_month
                or approval.get("run_id") != core_run_id
                or approval.get("workspace_id") != permission.workspace_id
                or approval.get("revoked") is not False
            ):
                raise CareerError(
                    ErrorCode.PERMISSION_DENIED,
                    "official approval is not bound to the exact run/episode/month",
                )
            official_request_hash = content_hash({
                "episode_id": episode_id,
                "month": next_month,
                "idempotency_key": idempotency_key,
                "action_hash": expected_hash,
                "core_run_id": core_run_id.removeprefix("run:"),
                "prepared_action_id": prepared_action_id,
                "approval_id": approval_id,
                "simulator_version": executor.simulator_version,
            })
            _operation, should_launch = self.store.reserve_official_operation(
                episode_id=episode_id,
                workspace_id=permission.workspace_id,
                month=next_month,
                idempotency_key=idempotency_key,
                action_hash=expected_hash,
                request_hash=official_request_hash,
            )
        else:
            official_request_hash = None
            should_launch = True
        before = executor.snapshot()
        official_completed = False
        local_committed = False
        try:
            if executor.acceptance_kind == "official_target":
                operation = (
                    getattr(executor, "launch_step")
                    if should_launch else getattr(executor, "reconcile_step")
                )
                if should_launch:
                    result = operation(
                        action, idempotency_key=idempotency_key,
                        core_run_id=core_run_id.removeprefix("run:"),
                        request_hash=official_request_hash,
                    )
                else:
                    result = operation(
                        idempotency_key, request_hash=official_request_hash
                    )
                    if result is None:
                        raise CareerError(
                            ErrorCode.SIMULATOR_TIMEOUT,
                            "official operation remains uncertain; durable fence prevents relaunch",
                        )
                snapshot, receipt = result
                self.store.update_official_operation(
                    episode_id=episode_id, idempotency_key=idempotency_key,
                    status="completed", receipt_id=receipt.official_receipt_id,
                )
                official_completed = True
            else:
                snapshot, receipt = executor.step(
                    action,
                    idempotency_key=idempotency_key,
                    core_run_id=core_run_id.removeprefix("run:"),
                )
            event = self._domain_event(receipt, row, permission)
            stored, _outbox_record = self.store.save_step(
                action=action,
                snapshot=snapshot,
                receipt=receipt,
                runtime_receipt=runtime_receipt,
                model_budget_usd=CareerProfile(**row["profile"]).model_budget_usd,
                max_model_calls_per_month=CareerProfile(**row["profile"]).max_model_calls_per_month,
                event=event,
                outbox_port=outbox_port,
            )
            local_committed = True
            return snapshot, stored
        except Exception as exc:
            if executor.acceptance_kind == "official_target" and not official_completed:
                self.store.update_official_operation(
                    episode_id=episode_id, idempotency_key=idempotency_key,
                    status="uncertain" if getattr(exc, "code", None) == ErrorCode.SIMULATOR_TIMEOUT else "failed",
                    error_code=str(getattr(exc, "code", type(exc).__name__)),
                )
            elif executor.acceptance_kind != "official_target" and not local_committed:
                persisted = self.store.step_by_idempotency(
                    episode_id, workspace_id=permission.workspace_id,
                    idempotency_key=idempotency_key,
                )
                if persisted is None:
                    executor.restore(before)
                else:
                    executor.restore(_snapshot_from_mapping(persisted["snapshot"]))
            raise

    @staticmethod
    def _domain_event(
        receipt: CareerReceipt,
        episode: Mapping[str, Any],
        permission: PermissionContext,
    ) -> Mapping[str, Any]:
        event_id = f"career_evt_{content_hash([receipt.episode_id, receipt.month])[:24]}"
        idempotency_key = f"career_sim:{receipt.episode_id}:{receipt.month}"
        event = {
            "event_id": event_id,
            "event_type": "career_sim.month.completed",
            "schema_version": "template-event/v1",
            "workspace_id": permission.workspace_id,
            "project_id": episode["core_project_id"],
            "template_id": "career_sim",
            "profile_id": episode["profile_id"],
            "task_id": episode["core_task_id"],
            "run_id": episode["core_run_id"],
            "actor": {"type": "user", "id": permission.core_identity_id},
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "idempotency_key": idempotency_key,
            "correlation_id": receipt.episode_id,
            "sequence": receipt.month,
            "payload": {
                "episode_id": receipt.episode_id,
                "month": receipt.month,
                "receipt_id": receipt.receipt_id,
                "state_hash": receipt.state_hash,
                "action_hash": receipt.action_hash,
            },
            "evidence_refs": [f"run:{receipt.core_run_id}"],
        }
        validate_event_envelope(event)
        return event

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
        self._validate_episode_core(row, permission.workspace_id, permission.core_identity_id)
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
        self._validate_core_ref(review_id, "memory_review")
        source_refs_list = list(source_refs)
        source_refs_hash = content_hash(source_refs_list)
        expected = {
            "kind": "memory_review", "id": review_id,
            "workspace_id": permission.workspace_id, "episode_id": episode_id,
            "month": int(month), "status": "candidate",
            "source_refs": source_refs_list, "source_refs_hash": source_refs_hash,
            "authority": "mis_core", "readback_ok": True,
        }
        raw_review = self._core().read_memory_review(review_id, expected=expected)
        payload = raw_review.get("payload") if isinstance(raw_review, Mapping) else None
        audit_id = str(payload.get("audit_id") or "") if isinstance(payload, Mapping) else ""
        self._validate_core_ref(audit_id, "audit")
        verified = verify_core_envelope(
            _service_trust(self), raw_review, purpose=MEMORY_REVIEW_PURPOSE,
            expected_bindings={**expected, "audit_id": audit_id},
            require_receipt_hash=True,
        )
        return validate_memory_review(
            verified,
            review_id=review_id,
            episode_id=episode_id,
            month=int(month),
            workspace_id=permission.workspace_id,
            source_refs=source_refs_list,
            source_refs_hash=source_refs_hash,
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
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        if core_run_id != row["core_run_id"]:
            raise CareerError(ErrorCode.STATE_CONFLICT, "prepared action run differs from episode Core run")
        self._validate_episode_core(row, permission.workspace_id, permission.core_identity_id)
        month = int(row["latest_month"]) + 1
        if action.expected_state_hash != row["latest_state_hash"]:
            raise CareerError(ErrorCode.STATE_CONFLICT, "action preparation used stale state")
        action_hash = action.action_hash(episode_id=episode_id, month=month)
        prepared_request = {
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
            }
        raw_prepared = self._core().prepare_action(
            prepared_request,
            idempotency_key=idempotency_key,
        )
        prepared_payload = raw_prepared.get("payload") if isinstance(raw_prepared, Mapping) else None
        if not isinstance(prepared_payload, Mapping):
            raise CareerError(ErrorCode.HASH_MISMATCH, "PreparedAction signed receipt is required")
        prepared_id = str(prepared_payload.get("prepared_action_id") or "")
        prepared = verify_core_envelope(
            _service_trust(self), raw_prepared, purpose=PREPARED_ACTION_PURPOSE,
            expected_bindings={
                "workspace_id": permission.workspace_id, "episode_id": episode_id,
                "month": month, "run_id": core_run_id, "action_hash": action_hash,
                "idempotency_key": idempotency_key, "prepared_action_id": prepared_id,
                "request_hash": content_hash(prepared_request),
            },
        )
        if prepared.get("readback_ok") is not True or prepared.get("action_hash") != action_hash:
            raise CareerError(ErrorCode.HASH_MISMATCH, "PreparedAction readback binding failed")
        result = dict(prepared)
        approval_required = row["simulator_acceptance_kind"] == "official_target"
        result["approval_required"] = approval_required
        if approval_required:
            approval_id = result.get("approval_id")
            if approval_id:
                approval = self._read_core(
                    "approval", str(approval_id), permission.workspace_id
                )
                if (
                    approval.get("action_hash") != action_hash
                    or approval.get("prepared_action_id") != result.get("prepared_action_id")
                ):
                    raise CareerError(
                        ErrorCode.HASH_MISMATCH, "Approval preparation readback binding failed"
                    )
                result["approval_status"] = approval.get("status")
            else:
                result["approval_status"] = "pending"
        else:
            result["approval_status"] = "not_required"
        return result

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
        self._validate_episode_core(row, permission.workspace_id, permission.core_identity_id)
        initial = _snapshot_from_mapping(row["initial_snapshot"])
        profile = CareerProfile(**row["profile"])
        actions = self.store.actions(episode_id, workspace_id=permission.workspace_id)
        if row["simulator_acceptance_kind"] == "official_target":
            executor = self._executor(episode_id, permission)
            if type(executor) is not OfficialCareerSimulatorAdapter:
                raise CareerError(
                    ErrorCode.SIMULATOR_INCOMPATIBLE,
                    "official executor lacks the normalized read-only replay contract",
                )
            replay_executor: CareerReplayExecutor = executor
            result = replay_executor.replay(
                initial_snapshot=initial,
                actions=actions,
                expected_state_hash=row["latest_state_hash"],
            )
            return {
                **dict(result),
                "schema_version": "career-replay-receipt/v1",
                "episode_id": episode_id,
                "months_replayed": int(row["latest_month"]),
                "simulator_version": row["simulator_version"],
                "acceptance_kind": "official_target",
                "official_acceptance": False,
            }
        reference_replay: CareerReferenceReplayExecutor = ReferenceCareerSimulator
        replayed, receipts = reference_replay.replay(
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
        composition = self.official_composition
        official_reason = "official simulator distribution and exact version were not provided"
        if composition is None:
            official_status = OFFICIAL_GATE_STATUS
        elif _SERVICE_TRUST.get(self) is not _PRODUCTION_TRUST:
            official_status = "UNVERIFIED"
            official_reason = "official simulator composition is not bound to production trust"
        else:
            try:
                reverify_production_official_composition(composition)
            except Exception:
                official_status = "UNVERIFIED"
                official_reason = "official simulator composition failed production verification"
            else:
                official_status = "AVAILABLE"
                official_reason = (
                    "official simulator composition is C0-verified; a governed 48-month terminal run is still required"
                )
        official_acceptance_ready = False
        return {
            "schema_version": "career-health/v1",
            "status": "ready" if database.get("ok") is True and official_acceptance_ready else "degraded",
            "database": database,
            "reference_simulator": "ready",
            "official_simulator": official_status,
            "official_acceptance_ready": official_acceptance_ready,
            "product_ready": False,
            "reason": official_reason,
        }

    def reconcile_outbox(
        self, *, permission: PermissionContext,
    ) -> tuple[Mapping[str, Any], ...]:
        self._authorize(permission, RUN_PERMISSION)
        records = self.store.reconcile_pending_events(
            workspace_id=permission.workspace_id, outbox_port=self._outbox(),
        )
        return tuple(asdict(record) for record in records)

    def build_episode_report(
        self, episode_id: str, *, permission: PermissionContext,
        terminal_acceptance_receipt_id: str | None = None,
    ) -> Mapping[str, Any]:
        """Build from persisted state/receipts using the service-owned Core port."""
        from .reports import _build_episode_report

        self._authorize(permission, READ_PERMISSION)
        row = self.store.episode(episode_id, workspace_id=permission.workspace_id)
        self._validate_episode_core(row, permission.workspace_id, permission.core_identity_id)
        snapshot = _snapshot_from_mapping(row["latest_snapshot"])
        state = snapshot.restore()
        step_rows = self.store.steps(
            episode_id, workspace_id=permission.workspace_id,
        )
        receipts = tuple(item["receipt"] for item in step_rows)
        runtime_id_coverage = tuple(
            {
                "receipt_id": item["runtime_receipt_id"],
                "month": int(item["month"]),
            }
            for item in step_rows
        )
        return _build_episode_report(
            state=state, receipts=receipts,
            runtime_id_coverage=runtime_id_coverage,
            acceptance_kind=str(row["simulator_acceptance_kind"]),
            core_port=self._core(),
            official_composition=self.official_composition,
            terminal_acceptance_receipt_id=terminal_acceptance_receipt_id,
        )

    def export_official_submission(
        self, episode_id: str, *, permission: PermissionContext,
        terminal_acceptance_receipt_id: str,
    ) -> Mapping[str, Any]:
        from .reports import OFFICIAL_ACCEPTANCE_ENABLED, _export_governed_submission

        if not OFFICIAL_ACCEPTANCE_ENABLED:
            raise ValueError("official submission export is disabled")
        try:
            reverify_production_official_composition(self.official_composition)
        except Exception as exc:
            raise ValueError("official production composition verification failed") from exc
        self._authorize(permission, ADMIN_PERMISSION)
        report = self.build_episode_report(
            episode_id, permission=permission,
            terminal_acceptance_receipt_id=terminal_acceptance_receipt_id,
        )
        return _export_governed_submission(
            report, core_port=self._core(),
            official_composition=self.official_composition,
            terminal_acceptance_receipt_id=terminal_acceptance_receipt_id,
        )


def create_service(
    database_path: str,
    *,
    core_port: MisCorePort | None = None,
    outbox_port: TransactionalOutboxPort | None = None,
    official_composition: VerifiedOfficialSimulatorComposition | None = None,
) -> CareerSimService:
    service = CareerSimService(
        CareerStore(database_path), core_port=core_port, outbox_port=outbox_port,
        official_composition=official_composition,
    )
    _SERVICE_TRUST[service] = _PRODUCTION_TRUST
    service.require_production_trust()
    return service


def create_test_service(
    store: CareerStore,
    *,
    core_receipt_verifier: CoreReceiptVerifierPort,
    core_port: MisCorePort | None = None,
    outbox_port: TransactionalOutboxPort | None = None,
    official_composition: VerifiedOfficialSimulatorComposition | None = None,
) -> CareerSimService:
    """Build an explicitly non-production service with injected test trust."""

    service = CareerSimService(
        store,
        core_port=core_port,
        outbox_port=outbox_port,
        official_composition=official_composition,
    )
    _SERVICE_TRUST[service] = core_receipt_verifier
    return service


def create_workflow(
    database_path: str,
    *,
    core_port: MisCorePort | None = None,
    outbox_port: TransactionalOutboxPort | None = None,
    official_composition: VerifiedOfficialSimulatorComposition | None = None,
) -> CareerSimService:
    return create_service(
        database_path, core_port=core_port, outbox_port=outbox_port,
        official_composition=official_composition,
    )
