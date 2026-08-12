"""Single production mount hook consumed by the shared Template SDK/AppShell."""

from __future__ import annotations

from typing import Any, Mapping

from template_runtime.protocols import TemplateSDKPort

from .api import register_api_routes
from .cli import register_cli
from .fixtures import create_reference_fixture
from .policy import register_agent_team, register_skills
from .reports import create_report_exporter
from .service import CareerSimService, create_workflow
from .store import register_domain_repository, register_migration_adapter
from .ui import register_ui_extensions


def mount_career_template(
    sdk: TemplateSDKPort,
    *,
    service: CareerSimService,
) -> Mapping[str, Any]:
    """Register live handlers and UI routes through the frozen shared SDK.

    This is the only supported production mount entrypoint. The shared C0
    router and AppShell call it with authenticated Core/outbox-backed service
    dependencies; domain code does not patch shared files or create a second
    router.
    """

    sdk.register_domain_repository({
        "id": "career_sim.domain", "version": "1.0.0",
        "repository": register_domain_repository(),
    })
    sdk.register_workflow({
        "id": "career_sim.monthly_workflow", "version": "1.0.0",
        "factory": create_workflow,
    })
    sdk.register_agent_team({
        "id": "career_sim.agent_team", "version": "1.0.0",
        "roles": register_agent_team(),
    })
    sdk.register_skill({
        "id": "career_sim.skills", "version": "1.0.0",
        "skills": register_skills(),
    })
    sdk.register_ui_extension({
        "id": "career_sim.ui", "version": "1.0.0",
        "routes": register_ui_extensions(),
        "frontend_module": "templates/career_sim/ui/index.ts",
    })
    sdk.register_report({
        "id": "career_sim.episode_report", "version": "1.0.0",
        "exporter": create_report_exporter(),
    })
    for route in register_api_routes(service):
        sdk.register_api_route(route)
    for command in register_cli():
        sdk.register_cli_command(command)
    sdk.register_fixture({
        "id": "career_sim.reference_fixture", "version": "1.0.0",
        "factory": create_reference_fixture(), "official_acceptance": False,
    })
    sdk.register_testing_hook({
        "id": "career_sim.health", "version": "1.0.0",
        "handler": service.health,
    })
    sdk.register_exporter({
        "id": "career_sim.submission", "version": "1.0.0",
        "exporter": create_report_exporter(),
    })
    sdk.register_tool({
        "id": "career_sim.simulator_step", "version": "1.0.0",
        "risk": "medium", "approval": "policy",
    })
    sdk.register_tool({
        "id": "career_sim.official_simulator", "version": "1.0.0",
        "risk": "high", "approval": "always",
    })
    sdk.register_policy({
        "id": "career_sim.explainable_policy", "version": "1.0.0",
    })
    sdk.register_evaluator({
        "id": "career_sim.evaluators", "version": "1.0.0",
    })
    sdk.register_memory_policy({
        "id": "career_sim.memory", "version": "1.0.0",
        "candidate_only": True,
    })
    return {
        "template_id": "career_sim", "version": "1.0.0",
        "api_route_count": len(register_api_routes(service)),
        "cli_command_count": len(register_cli()),
        "ui_route_count": len(register_ui_extensions()),
        "live_handlers_bound": True,
        "shared_router_mount_required": True,
    }
