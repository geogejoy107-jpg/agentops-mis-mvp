"""CLI command registration for the shared, authenticated AgentOps CLI."""

from __future__ import annotations

from typing import Any


def register_cli() -> tuple[dict[str, Any], ...]:
    """Return command descriptors; shared CLI injects verified auth context."""

    return (
        {"command": "agentops template career profile validate", "permission": "career_sim.permission.read"},
        {"command": "agentops template career episode create", "permission": "career_sim.permission.run"},
        {"command": "agentops template career episode observe", "permission": "career_sim.permission.read"},
        {"command": "agentops template career episode step", "permission": "career_sim.permission.run"},
        {"command": "agentops template career episode resume", "permission": "career_sim.permission.run"},
        {"command": "agentops template career episode replay", "permission": "career_sim.permission.read"},
        {"command": "agentops template career benchmark", "permission": "career_sim.permission.run"},
        {"command": "agentops template career health", "permission": "career_sim.permission.read"},
        {"command": "agentops template career backup", "permission": "career_sim.permission.admin"},
    )
