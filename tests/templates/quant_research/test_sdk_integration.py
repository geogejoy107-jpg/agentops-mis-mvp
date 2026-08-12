from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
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
        self.assertEqual(len(snapshot["domain_objects"]), 18)
        for field in StrictManifestSDK.FIELDS.values():
            self.assertEqual(snapshot[field], sorted(item["id"] for item in manifest[field]))
        self.assertEqual(snapshot["memory"], ["quant_research.memory_policy.default"])
        self.assertFalse(result["canonical"])

    def test_real_c0_frozen_registry_mounts_exact_quant_objects(self) -> None:
        c0_root_text = os.environ.get("AGENTOPS_C0_TEMPLATE_RUNTIME_ROOT")
        if not c0_root_text:
            self.skipTest("set AGENTOPS_C0_TEMPLATE_RUNTIME_ROOT for the real C0 SDK gate")
        c0_root = Path(c0_root_text).resolve()
        self.assertTrue((c0_root / "template_runtime/sdk.py").is_file())
        script = r'''
import json
from pathlib import Path

from template_runtime.sdk import TemplateEntrypointRegistry
from templates.quant_research.integration import MANIFEST_PATH, mount_quant_template_exact

manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
result = mount_quant_template_exact(TemplateEntrypointRegistry(), manifest)
assert result["contract_version"] == "template-sdk/v1"
assert result["mis_core_authority_duplicated"] is False
assert result["quant_allowlist_size"] == 18
assert len(result["mount_hash"]) == 64
assert len(result["mounted"]) == 40

drift = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
drift["workflows"][0]["entrypoint"] = "templates.quant_research.untrusted:run"
try:
    mount_quant_template_exact(TemplateEntrypointRegistry(), drift)
except ValueError as exc:
    assert "startup allowlist" in str(exc)
else:
    raise AssertionError("manifest-controlled executable drift was accepted")
print("REAL_C0_TEMPLATE_SDK_EXACT_MOUNT=PASS")
'''
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.pathsep.join((str(c0_root), str(ROOT)))
        completed = subprocess.run(
            [sys.executable, "-W", "error", "-c", script], cwd="/tmp",
            env=environment, text=True, capture_output=True, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("REAL_C0_TEMPLATE_SDK_EXACT_MOUNT=PASS", completed.stdout)


if __name__ == "__main__":
    unittest.main()
