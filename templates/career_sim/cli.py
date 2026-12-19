"""CLI command registration for the shared, authenticated AgentOps CLI."""

from __future__ import annotations

from typing import Any, Callable, Mapping


def execute_cli(
    command: str,
    arguments: Mapping[str, Any],
    *,
    invoke_api: Callable[[str, Mapping[str, Any]], Mapping[str, Any]],
) -> Mapping[str, Any]:
    descriptor = next((item for item in register_cli() if item["command"] == command), None)
    if descriptor is None:
        raise ValueError("unknown Career CLI command")
    response = invoke_api(str(descriptor["api_operation"]), dict(arguments))
    if response.get("api_version") != "career-api/v1":
        raise RuntimeError("Career CLI received incompatible API response")
    return response


def register_cli() -> tuple[dict[str, Any], ...]:
    """Return command descriptors; shared CLI injects verified auth context."""

    return (
        {"command": "agentops template career profile validate", "permission": "career_sim.permission.read", "api_operation": "profile.validate"},
        {"command": "agentops template career episode create", "permission": "career_sim.permission.run", "api_operation": "episode.create"},
        {"command": "agentops template career episode observe", "permission": "career_sim.permission.read", "api_operation": "episode.observe"},
        {"command": "agentops template career episode step", "permission": "career_sim.permission.run", "api_operation": "episode.step"},
        {"command": "agentops template career episode resume", "permission": "career_sim.permission.run", "api_operation": "episode.resume"},
        {"command": "agentops template career episode replay", "permission": "career_sim.permission.read", "api_operation": "episode.replay"},
        {"command": "agentops template career benchmark", "permission": "career_sim.permission.run", "api_operation": "benchmark.run"},
        {"command": "agentops template career health", "permission": "career_sim.permission.read", "api_operation": "health.read"},
        {"command": "agentops template career backup", "permission": "career_sim.permission.admin", "api_operation": "backup.create"},
        {"command": "agentops template career outbox reconcile", "permission": "career_sim.permission.run", "api_operation": "outbox.reconcile"},
        {"command": "agentops template career report read", "permission": "career_sim.permission.read", "api_operation": "report.read"},
        {"command": "agentops template career submission export", "permission": "career_sim.permission.admin", "api_operation": "submission.export"},
    )
