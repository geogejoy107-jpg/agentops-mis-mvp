"""Manifest-bound production mount consumed by the shared Template SDK."""

from __future__ import annotations

from typing import Any, Mapping

from template_runtime.protocols import TemplateSDKPort

from .api import register_api_routes
from .cli import execute_cli, register_cli
from .evaluators import create_leakage_evaluator, create_score_evaluator
from .fixtures import create_reference_fixture
from .policy import create_policy, register_agent_team, register_skills
from .reports import create_report_exporter, export_submission
from .service import CareerSimService, create_workflow
from .simulator import create_official_simulator, create_reference_simulator
from .store import register_domain_repository
from .ui import register_ui_extensions


_DOMAIN_IDS = (
    "career_sim.domain.career_profile", "career_sim.domain.career_goal",
    "career_sim.domain.career_state_snapshot", "career_sim.domain.organization_state",
    "career_sim.domain.simulation_episode", "career_sim.domain.simulation_month",
    "career_sim.domain.simulation_quarter", "career_sim.domain.career_event",
    "career_sim.domain.decision_option", "career_sim.domain.chosen_action",
    "career_sim.domain.energy_allocation", "career_sim.domain.relationship_state",
    "career_sim.domain.skill_state", "career_sim.domain.health_state",
    "career_sim.domain.wealth_state", "career_sim.domain.risk_register",
    "career_sim.domain.performance_review", "career_sim.domain.promotion_decision",
    "career_sim.domain.career_outcome", "career_sim.domain.career_receipt",
)


def _decl(
    declaration_id: str, contract_version: str, entrypoint: str, **implementation: Any,
) -> dict[str, Any]:
    return {
        "id": declaration_id, "version": "1.0.0",
        "contract_version": contract_version, "entrypoint": entrypoint,
        **implementation,
    }


def mount_career_template(
    sdk: TemplateSDKPort,
    *,
    service: CareerSimService,
) -> Mapping[str, Any]:
    """Register exact manifest declarations and live implementation bundles."""

    service.require_production_trust()

    for declaration_id in _DOMAIN_IDS:
        sdk.register_domain_repository({
            "id": declaration_id, "repository": register_domain_repository(),
        })
    sdk.register_workflow(_decl(
        "career_sim.monthly_workflow", "career-workflow/v1",
        "templates.career_sim.service:create_workflow", factory=create_workflow,
    ))
    sdk.register_agent_team(_decl(
        "career_sim.agent_team", "openjiuwen-runtime/v1",
        "templates.career_sim.policy:register_agent_team", roles=register_agent_team(),
    ))
    sdk.register_skill(_decl(
        "career_sim.skills", "career-skills/v1",
        "templates.career_sim.policy:register_skills", skills=register_skills(),
    ))
    sdk.register_ui_extension(_decl(
        "career_sim.ui", "career-ui/v1",
        "templates.career_sim.ui:register_ui_extensions",
        routes=register_ui_extensions(), frontend_module="templates/career_sim/ui/index.ts",
    ))
    sdk.register_report(_decl(
        "career_sim.episode_report", "career-report/v1",
        "templates.career_sim.reports:create_report_exporter",
        exporter=create_report_exporter(),
    ))
    sdk.register_api_route(_decl(
        "career_sim.api", "career-api/v1",
        "templates.career_sim.api:register_api_routes",
        routes=register_api_routes(service),
    ))
    sdk.register_cli_command(_decl(
        "career_sim.cli", "career-cli/v1",
        "templates.career_sim.cli:register_cli", commands=register_cli(),
        executor=execute_cli,
    ))
    sdk.register_fixture(_decl(
        "career_sim.reference_fixture", "career-fixture/v1",
        "templates.career_sim.fixtures:create_reference_fixture",
        factory=create_reference_fixture(), official_acceptance=False,
    ))
    sdk.register_testing_hook(_decl(
        "career_sim.testing", "career-testing/v1",
        "templates.career_sim.fixtures:create_reference_fixture",
        handler=create_reference_fixture,
    ))
    sdk.register_testing_hook(_decl(
        "career_sim.production_mount", "template-sdk/v1",
        "templates.career_sim.integration:mount_career_template",
        handler=service.health,
    ))
    sdk.register_exporter(_decl(
        "career_sim.export", "career-report/v1",
        "templates.career_sim.reports:export_submission", exporter=export_submission,
    ))
    sdk.register_tool(_decl(
        "career_sim.simulator_step", "career-simulator/v1",
        "templates.career_sim.simulator:create_reference_simulator",
        handler=create_reference_simulator, risk="medium", approval="policy",
    ))
    sdk.register_tool(_decl(
        "career_sim.official_simulator", "career-simulator/v1",
        "templates.career_sim.simulator:create_official_simulator",
        handler=create_official_simulator, risk="high", approval="always",
    ))
    sdk.register_policy(_decl(
        "career_sim.explainable_policy", "career-policy/v1",
        "templates.career_sim.policy:create_policy", factory=create_policy,
    ))
    sdk.register_evaluator(_decl(
        "career_sim.score_evaluator", "career-evaluator/v1",
        "templates.career_sim.evaluators:create_score_evaluator",
        evaluator=create_score_evaluator(),
    ))
    sdk.register_evaluator(_decl(
        "career_sim.leakage_evaluator", "career-evaluator/v1",
        "templates.career_sim.evaluators:create_leakage_evaluator",
        evaluator=create_leakage_evaluator(),
    ))
    sdk.register_memory_policy({
        "id": "career_sim.memory_policy.v1", "candidate_only": True,
        "shared_memory": "deny_by_default",
    })
    return {
        "template_id": "career_sim", "version": "1.0.0",
        "api_route_count": len(register_api_routes(service)),
        "cli_command_count": len(register_cli()),
        "ui_route_count": len(register_ui_extensions()),
        "live_handlers_bound": True, "manifest_bound": True,
        "shared_router_mount_required": True,
    }
