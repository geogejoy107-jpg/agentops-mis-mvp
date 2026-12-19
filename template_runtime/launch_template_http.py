"""Fail-closed shared-router boundary for launch templates awaiting Core ports."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import re
from typing import Any

from templates.career_sim.api import health_handler, profile_handler
from templates.career_sim.service import CareerSimService
from templates.career_sim.store import CareerStore


_CONTRACTS = {
    "career_sim": "career-api/v1",
    "quant_research": "quant-api/v1",
}


def dispatch_unavailable_launch_template(
    *,
    method: str,
    path: str,
    auth_context: Mapping[str, Any],
    query: Mapping[str, Any] | None = None,
    career_database_path: Path | None = None,
) -> tuple[int, Mapping[str, Any]] | None:
    """Dispatch ready diagnostics and own unavailable governed launch routes."""

    matched = next(
        (
            template_id
            for template_id in _CONTRACTS
            if path.startswith(f"/api/v1/templates/{template_id}/")
        ),
        None,
    )
    if matched is None:
        return None
    if str(auth_context.get("mode") or "") not in {
        "human_session",
        "agent_token",
        "agent_session",
    }:
        return 401, {
            "api_version": _CONTRACTS[matched],
            "error_code": "template.authentication_required",
            "message": "Template route requires bound human or Agent authentication",
        }
    supplied_query = dict(query or {})
    if matched == "career_sim" and method == "GET":
        profile_match = re.fullmatch(
            r"/api/v1/templates/career_sim/profiles/([A-Za-z0-9_.-]{1,80})",
            path,
        )
        if profile_match:
            if supplied_query:
                return 400, {
                    "api_version": _CONTRACTS[matched],
                    "error_code": "career.query_invalid",
                    "message": "Career profile route does not accept query fields",
                }
            try:
                return 200, profile_handler(profile_match.group(1))
            except ValueError:
                return 404, {
                    "api_version": _CONTRACTS[matched],
                    "error_code": "career.profile_not_found",
                    "message": "Career profile is not registered",
                }
        if path == "/api/v1/templates/career_sim/health":
            if supplied_query:
                return 400, {
                    "api_version": _CONTRACTS[matched],
                    "error_code": "career.query_invalid",
                    "message": "Career health route does not accept query fields",
                }
            if career_database_path is None:
                return 503, {
                    "api_version": _CONTRACTS[matched],
                    "error_code": "career.database_unavailable",
                    "message": "Career database is not mounted",
                    "canonical": False,
                    "false_success_omitted": True,
                }
            health = health_handler(CareerSimService(CareerStore(career_database_path)))
            is_ready = health["health"].get("status") == "ready"
            status = 200 if is_ready else 503
            if not is_ready:
                health = {**health, "canonical": False, "false_success_omitted": True}
            return status, health
    return 503, {
        "api_version": _CONTRACTS[matched],
        "template_id": matched,
        "status": "unavailable",
        "error_code": "template.production_core_ports_unavailable",
        "message": "Production Core authority ports are not mounted for this template",
        "method": method,
        "canonical": False,
        "false_success_omitted": True,
    }


__all__ = ["dispatch_unavailable_launch_template"]
