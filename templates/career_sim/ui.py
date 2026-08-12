"""SDK-loadable Career UI route and state contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class CareerRoute:
    route_id: str
    path: str
    label: str
    permission: str
    states: tuple[str, ...] = ("loading", "empty", "ready", "degraded", "error", "recovery", "permission_denied")


_PAGES = (
    ("home", "Career Home"),
    ("profiles", "Profiles"),
    ("episodes", "Episodes"),
    ("episode_create", "Episode Create / Configure"),
    ("timeline", "Monthly Timeline"),
    ("state", "Current State"),
    ("events", "Events / Inbox"),
    ("decisions", "Decision Workspace"),
    ("energy", "Energy Allocation"),
    ("relationships", "Relationships"),
    ("skills_health_wealth", "Skills / Health / Wealth"),
    ("risks", "Risk Register"),
    ("reviews", "Performance Reviews"),
    ("promotions", "Promotion History"),
    ("replay", "Replay"),
    ("benchmark", "Benchmark"),
    ("reports", "Reports"),
    ("memory", "Memory"),
    ("runtime_health", "Runtime Health"),
    ("settings", "Settings"),
)

CAREER_ROUTES = tuple(
    CareerRoute(
        route_id=f"career_sim.ui.{page}",
        path=f"/solutions/career_sim/{page.replace('_', '-')}",
        label=label,
        permission="career_sim.permission.admin" if page == "settings" else "career_sim.permission.read",
    )
    for page, label in _PAGES
)


def route_registry() -> tuple[dict[str, Any], ...]:
    return tuple(
        {
            "id": route.route_id,
            "path": route.path,
            "label": route.label,
            "permission": route.permission,
            "states": list(route.states),
        }
        for route in CAREER_ROUTES
    )


def project_page_state(
    *,
    route_id: str,
    authorized: bool,
    loading: bool = False,
    error_code: str | None = None,
    items: tuple[Mapping[str, Any], ...] = (),
    degraded_reason: str | None = None,
) -> dict[str, Any]:
    known = {route.route_id for route in CAREER_ROUTES}
    if route_id not in known:
        raise ValueError("unknown Career route")
    if not authorized:
        state = "permission_denied"
    elif loading:
        state = "loading"
    elif error_code:
        state = "error"
    elif degraded_reason:
        state = "degraded"
    elif not items:
        state = "empty"
    else:
        state = "ready"
    return {
        "schema_version": "career-ui-state/v1",
        "route_id": route_id,
        "state": state,
        "items": [dict(item) for item in items],
        "error_code": error_code,
        "degraded_reason": degraded_reason,
        "actions_bound_to_mis_core": True,
    }


def register_ui_extensions() -> tuple[dict[str, Any], ...]:
    return route_registry()
