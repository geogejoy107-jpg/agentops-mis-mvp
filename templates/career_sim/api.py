"""Typed Career API handlers for registration by the shared Template SDK."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Mapping

from .models import CareerAction, CareerProfile, EnergyAllocation, content_hash
from .service import CareerSimService, PermissionContext

API_CONTRACT_VERSION = "career-api/v1"
OFFICIAL_PROFILE_ID = "bdci_2026_career"
REFERENCE_PROFILE_ID = "career_reference_v1"


def profile_handler(profile_id: str) -> dict[str, Any]:
    """Resolve a versioned profile without changing its authority class."""

    if profile_id == OFFICIAL_PROFILE_ID:
        profile = CareerProfile(
            profile_id=profile_id,
            version="1.0.0",
            simulator_mode="official",
            simulator_version="NOT_AVAILABLE",
            runtime_provider="official_required",
            runtime_model="official_required",
            runtime_policy_hash=content_hash({"policy": "career-official-runtime/v1"}),
        )
    elif profile_id == REFERENCE_PROFILE_ID:
        profile = CareerProfile(
            profile_id=profile_id,
            version="1.0.0",
            simulator_mode="reference",
            simulator_version="career-reference-simulator/1.0.0",
            runtime_provider="none",
            runtime_model="none",
            runtime_policy_hash=content_hash({"policy": "career-reference-runtime/v1"}),
        )
    else:
        raise ValueError("Career profile is not registered")
    return {"api_version": API_CONTRACT_VERSION, "profile": asdict(profile)}


def _action(value: Mapping[str, Any]) -> CareerAction:
    return CareerAction(
        action_id=str(value["action_id"]),
        allocation=EnergyAllocation(**dict(value["allocation"])),
        reason=str(value["reason"]),
        expected_state_hash=str(value["expected_state_hash"]),
        policy_version=str(value.get("policy_version", "career-policy/v1")),
    )


def create_episode_handler(
    service: CareerSimService,
    permission: PermissionContext,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    snapshot = service.create_episode(
        permission=permission,
        profile=CareerProfile(**dict(payload["profile"])),
        seed=int(payload["seed"]),
        core_task_id=str(payload["core_task_id"]),
        core_plan_id=str(payload["core_plan_id"]),
        core_run_id=str(payload["core_run_id"]),
        core_project_id=str(payload["core_project_id"]),
        episode_id=payload.get("episode_id"),
    )
    return {"api_version": API_CONTRACT_VERSION, "snapshot": asdict(snapshot)}


def observe_handler(
    service: CareerSimService, permission: PermissionContext, episode_id: str
) -> dict[str, Any]:
    return {
        "api_version": API_CONTRACT_VERSION,
        "observation": service.observe(episode_id, permission=permission),
    }


def resume_handler(service: CareerSimService, permission: PermissionContext, episode_id: str) -> dict[str, Any]:
    return {"api_version": API_CONTRACT_VERSION, "snapshot": asdict(service.resume(episode_id, permission=permission))}


def surface_handler(
    service: CareerSimService, permission: PermissionContext, surface: str, episode_id: str | None = None
) -> dict[str, Any]:
    items = service.project_surface(
        surface, permission=permission, episode_id=episode_id
    )
    summary = None
    if episode_id:
        snapshot = service.read_snapshot(episode_id, permission=permission)
        summary = {"state_hash": snapshot.state_hash, "month": snapshot.month}
    degraded = (
        surface == "runtime-health"
        and any(item.get("status") == "degraded" for item in items)
    )
    view = {
        "surface": surface,
        "state": "degraded" if degraded else ("ready" if items else "empty"),
        "title": f"Career {surface}", "summary": summary,
        "items": [dict(item) for item in items], "actionsBoundToMisCore": True,
    }
    if degraded:
        view["degradedReason"] = str(items[0].get("reason") or "runtime unavailable")
    return {"api_version": API_CONTRACT_VERSION, "view": view}


def benchmark_handler(service: CareerSimService, permission: PermissionContext, payload: Mapping[str, Any]) -> dict[str, Any]:
    service._authorize(permission, "career_sim.permission.run")
    report = service.benchmark_reference(profile=CareerProfile(**dict(payload["profile"])), seeds=payload["seeds"])
    return {"api_version": API_CONTRACT_VERSION, "view": {"surface": "benchmark", "state": "ready", "title": "Career benchmark", "items": [report], "actionsBoundToMisCore": True}}


def memory_handler(service: CareerSimService, permission: PermissionContext, episode_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    row = service.store.episode(episode_id, workspace_id=permission.workspace_id)
    review = service.propose_memory(episode_id, permission=permission, month=int(payload.get("month", row["latest_month"])), summary=str(payload["summary"]), source_refs=tuple(payload["source_refs"]))
    return {"api_version": API_CONTRACT_VERSION, "view": {"surface": "memory", "state": "ready", "title": "Career memory", "items": [dict(review)], "actionsBoundToMisCore": True}}


def step_handler(
    service: CareerSimService,
    permission: PermissionContext,
    episode_id: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    snapshot, receipt = service.step(
        episode_id,
        _action(payload["action"]),
        permission=permission,
        idempotency_key=str(payload["idempotency_key"]),
        core_run_id=str(payload["core_run_id"]),
        runtime_receipt_id=str(payload["runtime_receipt_id"]),
        prepared_action_id=payload.get("prepared_action_id"),
        approval_id=payload.get("approval_id"),
    )
    return {
        "api_version": API_CONTRACT_VERSION,
        "snapshot": asdict(snapshot),
        "receipt": receipt.as_dict(),
    }


def prepare_action_handler(
    service: CareerSimService,
    permission: PermissionContext,
    episode_id: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    prepared = service.prepare_action(
        episode_id,
        _action(payload["action"]),
        permission=permission,
        core_run_id=str(payload["core_run_id"]),
        idempotency_key=str(payload["idempotency_key"]),
    )
    return {"api_version": API_CONTRACT_VERSION, "prepared": prepared}


def replay_handler(
    service: CareerSimService,
    permission: PermissionContext,
    episode_id: str,
    core_run_id: str,
) -> dict[str, Any]:
    return {
        "api_version": API_CONTRACT_VERSION,
        "replay": service.replay(
            episode_id, permission=permission, core_run_id=core_run_id
        ),
    }


def health_handler(service: CareerSimService) -> dict[str, Any]:
    return {"api_version": API_CONTRACT_VERSION, "health": service.health()}


def reconcile_outbox_handler(
    service: CareerSimService, permission: PermissionContext,
) -> dict[str, Any]:
    return {
        "api_version": API_CONTRACT_VERSION,
        "records": list(service.reconcile_outbox(permission=permission)),
    }


def report_handler(
    service: CareerSimService,
    permission: PermissionContext,
    episode_id: str,
    terminal_acceptance_receipt_id: str | None = None,
) -> dict[str, Any]:
    report = service.build_episode_report(
        episode_id,
        permission=permission,
        terminal_acceptance_receipt_id=terminal_acceptance_receipt_id,
    )
    return {"api_version": API_CONTRACT_VERSION, "report": dict(report)}


def submission_handler(
    service: CareerSimService,
    permission: PermissionContext,
    episode_id: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    receipt_id = str(payload.get("terminal_acceptance_receipt_id") or "")
    if not receipt_id:
        raise ValueError("terminal_acceptance_receipt_id is required")
    submission = service.export_official_submission(
        episode_id,
        permission=permission,
        terminal_acceptance_receipt_id=receipt_id,
    )
    return {"api_version": API_CONTRACT_VERSION, "submission": dict(submission)}


def register_api_routes(service: CareerSimService | None = None) -> tuple[dict[str, Any], ...]:
    def bound(handler):
        if service is None:
            return handler
        return lambda permission, *args, **kwargs: handler(service, permission, *args, **kwargs)
    return (
        {"method": "GET", "path": "/api/v1/templates/career_sim/profiles/{profile_id}", "handler": profile_handler},
        {"method": "POST", "path": "/api/v1/templates/career_sim/episodes", "handler": bound(create_episode_handler)},
        {"method": "GET", "path": "/api/v1/templates/career_sim/episodes/{episode_id}/observation", "handler": bound(observe_handler)},
        {"method": "POST", "path": "/api/v1/templates/career_sim/episodes/{episode_id}/resume", "handler": bound(resume_handler)},
        {"method": "POST", "path": "/api/v1/templates/career_sim/episodes/{episode_id}/steps", "handler": bound(step_handler)},
        {"method": "POST", "path": "/api/v1/templates/career_sim/episodes/{episode_id}/actions/prepare", "handler": bound(prepare_action_handler)},
        {"method": "POST", "path": "/api/v1/templates/career_sim/episodes/{episode_id}/replay", "handler": bound(replay_handler)},
        {"method": "POST", "path": "/api/v1/templates/career_sim/episodes/{episode_id}/memory", "handler": bound(memory_handler)},
        {"method": "POST", "path": "/api/v1/templates/career_sim/benchmarks", "handler": bound(benchmark_handler)},
        {"method": "GET", "path": "/api/v1/templates/career_sim/surfaces/{surface}", "handler": bound(surface_handler)},
        {"method": "GET", "path": "/api/v1/templates/career_sim/health", "handler": health_handler if service is None else lambda: health_handler(service)},
        {"method": "POST", "path": "/api/v1/templates/career_sim/outbox/reconcile", "handler": bound(reconcile_outbox_handler)},
        {"method": "GET", "path": "/api/v1/templates/career_sim/episodes/{episode_id}/report", "handler": bound(report_handler)},
        {"method": "POST", "path": "/api/v1/templates/career_sim/episodes/{episode_id}/submission", "handler": bound(submission_handler)},
    )
