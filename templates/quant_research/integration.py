"""Strict C0 TemplateSDK mounting for Quant Research v1."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from template_runtime.protocols import TemplateSDKPort

from . import entrypoints


MANIFEST_PATH = Path(__file__).with_name("manifest.json")
C0_DEPENDENCY_COMMIT = "fc7882adad2fae96309df70b7db66c7384abaa53"

_C0_ENTRYPOINT_ALLOWLIST = {
    "templates.quant_research.entrypoints:workflow": entrypoints.workflow,
    "templates.quant_research.entrypoints:agent_team": entrypoints.agent_team,
    "templates.quant_research.entrypoints:skill": entrypoints.skill,
    "templates.quant_research.entrypoints:data_import_tool": entrypoints.data_import_tool,
    "templates.quant_research.entrypoints:broker_order_deny_tool": entrypoints.broker_order_deny_tool,
    "templates.quant_research.entrypoints:research_policy": entrypoints.research_policy,
    "templates.quant_research.entrypoints:risk_policy": entrypoints.risk_policy,
    "templates.quant_research.entrypoints:evidence_evaluator": entrypoints.evidence_evaluator,
    "templates.quant_research.entrypoints:leakage_evaluator": entrypoints.leakage_evaluator,
    "templates.quant_research.entrypoints:ui_extension": entrypoints.ui_extension,
    "templates.quant_research.entrypoints:report": entrypoints.report,
    "templates.quant_research.entrypoints:fixture": entrypoints.fixture,
    "templates.quant_research.entrypoints:migration": entrypoints.migration,
    "templates.quant_research.entrypoints:permission": entrypoints.permission,
    "templates.quant_research.entrypoints:api_route": entrypoints.api_route,
    "templates.quant_research.entrypoints:cli_command": entrypoints.cli_command,
    "templates.quant_research.entrypoints:testing_hook": entrypoints.testing_hook,
    "templates.quant_research.entrypoints:exporter": entrypoints.exporter,
}


def mount_quant_template(
    sdk: TemplateSDKPort,
    manifest: Mapping[str, Any] | None = None,
) -> Mapping[str, Any]:
    """Register every manifest-bound Quant extension with the real C0 SDK port.

    Declarations are passed through unchanged so the C0 implementation can
    enforce namespace, version, contract-version and entrypoint immutability.
    MIS Core references are deliberately excluded from domain repositories.
    """
    data = dict(manifest or json.loads(MANIFEST_PATH.read_text(encoding="utf-8")))
    for declaration in data.get("domain_objects", ()):
        if declaration.get("authority") == "template_domain":
            sdk.register_domain_repository(declaration)
    registrations = (
        ("workflows", sdk.register_workflow),
        ("agents", sdk.register_agent_team),
        ("skills", sdk.register_skill),
        ("tools", sdk.register_tool),
        ("policies", sdk.register_policy),
        ("evaluators", sdk.register_evaluator),
        ("ui_extensions", sdk.register_ui_extension),
        ("reports", sdk.register_report),
        ("api_routes", sdk.register_api_route),
        ("cli_commands", sdk.register_cli_command),
        ("fixtures", sdk.register_fixture),
        ("testing_hooks", sdk.register_testing_hook),
        ("exports", sdk.register_exporter),
    )
    for field, register in registrations:
        for declaration in data.get(field, ()):
            register(declaration)
    sdk.register_memory_policy(
        {
            "id": "quant_research.memory_policy.default",
            "candidate_only": True,
            "shared_memory": "deny_by_default",
        }
    )
    snapshot = sdk.snapshot() if hasattr(sdk, "snapshot") else {}
    return {
        "template_id": "quant_research",
        "template_version": data.get("version"),
        "mounted": True,
        "sdk_snapshot": snapshot,
        "migration_port": "templates.quant_research.repository:QuantTemplateMigrationAdapter",
        "permissions_remain_core_authority": True,
        "canonical": False,
    }


def mount_quant_template_exact(
    registry: Any, manifest: Mapping[str, Any] | None = None
) -> Mapping[str, Any]:
    """Mount through C0's frozen startup allowlist and real ``TemplateSDK``.

    The registry is supplied by C0.  This package contributes only an explicit
    object allowlist; it never imports a manifest-controlled executable path.
    """

    data = dict(manifest or json.loads(MANIFEST_PATH.read_text(encoding="utf-8")))
    declared: dict[str, str] = {}
    for field in (
        "workflows", "agents", "skills", "tools", "policies", "evaluators",
        "ui_extensions", "reports", "api_routes", "cli_commands", "fixtures",
        "testing_hooks", "exports", "permissions", "migrations",
    ):
        for declaration in data.get(field, ()):
            path = str(declaration["entrypoint"])
            prior = declared.setdefault(path, field)
            if prior != field:
                raise ValueError(f"entrypoint {path} is declared under multiple kinds")
            target = _C0_ENTRYPOINT_ALLOWLIST.get(path)
            if target is None:
                raise ValueError(f"entrypoint {path} is not in the Quant startup allowlist")

    handlers = {}
    for path, field in declared.items():
        target = _C0_ENTRYPOINT_ALLOWLIST[path]

        def mount_handler(action, declaration, *, expected=path, factory=target):
            if action != "mount":
                raise ValueError(f"unexpected mount action for {expected}")
            mounted = factory()
            if mounted is None:
                raise ValueError(f"entrypoint {expected} returned no frozen object")
            return {"entrypoint": expected, "declaration_id": declaration["id"]}

        handlers[path] = mount_handler
        registry.register(path, field, mount_handler)
    snapshot = registry.mount_manifest(data)
    return {
        **snapshot,
        "quant_allowlist_size": len(handlers),
        "canonical": False,
    }


__all__ = [
    "C0_DEPENDENCY_COMMIT",
    "mount_quant_template",
    "mount_quant_template_exact",
]
