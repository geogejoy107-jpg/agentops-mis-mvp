"""Typed Career API handlers for registration by the shared Template SDK."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Mapping

from .models import CareerAction, CareerProfile, EnergyAllocation
from .service import CareerSimService, PermissionContext

API_CONTRACT_VERSION = "career-api/v1"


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
        model_cost_usd=float(payload.get("model_cost_usd", 0.0)),
    )
    return {
        "api_version": API_CONTRACT_VERSION,
        "snapshot": asdict(snapshot),
        "receipt": receipt.as_dict(),
    }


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


def register_api_routes() -> tuple[dict[str, Any], ...]:
    return (
        {"method": "POST", "path": "/api/v1/templates/career_sim/episodes", "handler": "create_episode_handler"},
        {"method": "GET", "path": "/api/v1/templates/career_sim/episodes/{episode_id}/observation", "handler": "observe_handler"},
        {"method": "POST", "path": "/api/v1/templates/career_sim/episodes/{episode_id}/steps", "handler": "step_handler"},
        {"method": "POST", "path": "/api/v1/templates/career_sim/episodes/{episode_id}/replay", "handler": "replay_handler"},
        {"method": "GET", "path": "/api/v1/templates/career_sim/health", "handler": "health_handler"},
    )
