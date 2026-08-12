from __future__ import annotations

import json
import unittest

from template_runtime.protocols import TemplateSDKPort
from templates.quant_research.integration import mount_quant_template
from tests.templates.quant_research.support import ROOT


class StrictManifestSDK:
    """Small manifest-bound conformance double; C0 real-SDK is run cross-line."""

    FIELDS = {
        "register_workflow": "workflows", "register_agent_team": "agents",
        "register_skill": "skills", "register_tool": "tools",
        "register_policy": "policies", "register_evaluator": "evaluators",
        "register_ui_extension": "ui_extensions", "register_report": "reports",
        "register_api_route": "api_routes", "register_cli_command": "cli_commands",
        "register_fixture": "fixtures", "register_testing_hook": "testing_hooks",
        "register_exporter": "exports",
    }

    def __init__(self, manifest):
        self.manifest = manifest
        self.registered = {field: [] for field in self.FIELDS.values()}
        self.registered.update(domain_objects=[], memory=[])

    def _register(self, field, declaration):
        expected = next((item for item in self.manifest[field] if item["id"] == declaration.get("id")), None)
        if expected is None or any(declaration.get(key) != expected.get(key) for key in ("version", "contract_version", "entrypoint")):
            raise ValueError("declaration drift")
        self.registered[field].append(declaration["id"])

    def register_domain_repository(self, declaration):
        if declaration.get("authority") != "template_domain": raise ValueError("Core authority duplication")
        self.registered["domain_objects"].append(declaration["id"])

    def register_memory_policy(self, declaration):
        if declaration.get("candidate_only") is not True or declaration.get("shared_memory") != "deny_by_default": raise ValueError("memory drift")
        self.registered["memory"].append(declaration["id"])

    def snapshot(self): return {key: sorted(value) for key, value in self.registered.items()}


for method_name, field_name in StrictManifestSDK.FIELDS.items():
    setattr(StrictManifestSDK, method_name, lambda self, declaration, field=field_name: self._register(field, declaration))


class SDKIntegrationTests(unittest.TestCase):
    def test_mounts_every_manifest_declaration_without_core_duplication(self) -> None:
        manifest = json.loads((ROOT / "templates/quant_research/manifest.json").read_text())
        sdk = StrictManifestSDK(manifest)
        self.assertIsInstance(sdk, TemplateSDKPort)
        result = mount_quant_template(sdk, manifest)
        snapshot = result["sdk_snapshot"]
        self.assertEqual(len(snapshot["domain_objects"]), 17)
        for field in StrictManifestSDK.FIELDS.values():
            self.assertEqual(snapshot[field], sorted(item["id"] for item in manifest[field]))
        self.assertEqual(snapshot["memory"], ["quant_research.memory_policy.default"])
        self.assertFalse(result["canonical"])


if __name__ == "__main__":
    unittest.main()
