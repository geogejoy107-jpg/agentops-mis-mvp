"""Strict C0 TemplateSDK mounting for Quant Research v1."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from template_runtime.protocols import TemplateSDKPort


MANIFEST_PATH = Path(__file__).with_name("manifest.json")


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


__all__ = ["mount_quant_template"]
