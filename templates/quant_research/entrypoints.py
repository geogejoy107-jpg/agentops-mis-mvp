"""Registration targets referenced by the frozen TemplateManifest."""

from __future__ import annotations

from typing import Mapping

from .cli import register_cli_commands
from .composition import (
    build_quant_production_migration_adapter,
    build_quant_production_service,
    register_quant_production_api_routes,
)
from .memory import QuantMemoryPolicy
from .ports import deny_broker_order_execution
from .providers import HttpsOfficialProvider
from .repository import QuantRepository
from .ui import surface_payloads


def _descriptor(kind: str) -> Mapping[str, object]:
    return {
        "template_id": "quant_research",
        "kind": kind,
        "schema_version": "quant-research-entrypoint/v1",
        "research_only": True,
        "live_trading": False,
    }


def domain_repository(): return QuantRepository
def workflow(): return build_quant_production_service
def agent_team() -> Mapping[str, object]: return _descriptor("agent_team")
def skill() -> Mapping[str, object]: return _descriptor("skill")
def data_import_tool(): return HttpsOfficialProvider
def broker_order_deny_tool(): return deny_broker_order_execution
def research_policy() -> Mapping[str, object]: return _descriptor("research_policy")
def risk_policy() -> Mapping[str, object]: return _descriptor("risk_policy")
def evidence_evaluator() -> Mapping[str, object]: return _descriptor("evidence_evaluator")
def leakage_evaluator() -> Mapping[str, object]: return _descriptor("leakage_evaluator")
def memory_policy(): return QuantMemoryPolicy
def ui_extension() -> tuple[Mapping[str, object], ...]: return surface_payloads()
def report() -> Mapping[str, object]: return _descriptor("report")
def fixture() -> Mapping[str, object]: return _descriptor("reference_fixture")
def migration(): return build_quant_production_migration_adapter
def permission() -> Mapping[str, object]: return _descriptor("permission")
def api_route(): return register_quant_production_api_routes
def cli_command(): return register_cli_commands
def testing_hook() -> Mapping[str, object]: return _descriptor("testing_hook")
def exporter() -> Mapping[str, object]: return _descriptor("exporter")
