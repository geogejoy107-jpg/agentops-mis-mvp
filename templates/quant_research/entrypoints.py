"""Registration targets referenced by the frozen TemplateManifest."""

from __future__ import annotations

from typing import Mapping

from .ui import surface_payloads


def _descriptor(kind: str) -> Mapping[str, object]:
    return {
        "template_id": "quant_research",
        "kind": kind,
        "schema_version": "quant-research-entrypoint/v1",
        "research_only": True,
        "live_trading": False,
    }


def domain_repository() -> Mapping[str, object]: return _descriptor("domain_repository")
def workflow() -> Mapping[str, object]: return _descriptor("workflow")
def agent_team() -> Mapping[str, object]: return _descriptor("agent_team")
def skill() -> Mapping[str, object]: return _descriptor("skill")
def data_import_tool() -> Mapping[str, object]: return _descriptor("data_import_tool")
def broker_order_deny_tool() -> Mapping[str, object]: return _descriptor("broker_order_deny_tool")
def research_policy() -> Mapping[str, object]: return _descriptor("research_policy")
def risk_policy() -> Mapping[str, object]: return _descriptor("risk_policy")
def evidence_evaluator() -> Mapping[str, object]: return _descriptor("evidence_evaluator")
def leakage_evaluator() -> Mapping[str, object]: return _descriptor("leakage_evaluator")
def memory_policy() -> Mapping[str, object]: return _descriptor("memory_policy")
def ui_extension() -> tuple[Mapping[str, object], ...]: return surface_payloads()
def report() -> Mapping[str, object]: return _descriptor("report")
def fixture() -> Mapping[str, object]: return _descriptor("reference_fixture")
def migration() -> Mapping[str, object]: return _descriptor("migration")
def permission() -> Mapping[str, object]: return _descriptor("permission")
def api_route() -> Mapping[str, object]: return _descriptor("api_route")
def cli_command() -> Mapping[str, object]: return _descriptor("cli_command")
def testing_hook() -> Mapping[str, object]: return _descriptor("testing_hook")
def exporter() -> Mapping[str, object]: return _descriptor("exporter")
