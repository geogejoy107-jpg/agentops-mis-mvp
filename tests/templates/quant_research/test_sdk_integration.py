from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from template_runtime.protocols import TemplateSDKPort
from templates.quant_research.integration import (
    C0_DEPENDENCY_COMMIT,
    mount_quant_template,
)
from tests.templates.quant_research.support import ROOT


_C0_CONTRACT_BASE_COMMIT = "1bce8f9e0312df9a29635a6988b62cd297b1ab14"
_ALLOWED_C0_UNSTAGED_PATHS = {
    "artifacts/sample_export_memories.json",
    "artifacts/sample_export_runs.json",
}


def _git(c0_repository: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ("git", "-C", str(c0_repository), *arguments),
        text=True,
        capture_output=True,
        check=False,
    )


def _archive_commit(c0_repository: Path, commit: str, destination: Path) -> None:
    destination.mkdir()
    archive_path = destination.parent / f"{commit}.tar"
    archived = _git(
        c0_repository,
        "archive",
        "--format=tar",
        f"--output={archive_path}",
        commit,
    )
    if archived.returncode != 0:
        raise AssertionError(archived.stderr)
    extracted = subprocess.run(
        ("tar", "-xf", str(archive_path), "-C", str(destination)),
        text=True,
        capture_output=True,
        check=False,
    )
    if extracted.returncode != 0:
        raise AssertionError(extracted.stderr)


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
        c0_repository_text = os.environ.get("AGENTOPS_C0_TEMPLATE_RUNTIME_REPOSITORY")
        if not c0_repository_text:
            self.skipTest("set AGENTOPS_C0_TEMPLATE_RUNTIME_REPOSITORY for the exact C0 SDK gate")
        c0_repository = Path(c0_repository_text).resolve()

        head = _git(c0_repository, "rev-parse", "HEAD")
        self.assertEqual(head.returncode, 0, head.stderr)
        self.assertEqual(head.stdout.strip(), C0_DEPENDENCY_COMMIT)
        index = _git(c0_repository, "diff", "--cached", "--quiet", "--exit-code")
        self.assertEqual(index.returncode, 0, "C0 index must be clean")
        status = _git(c0_repository, "status", "--porcelain=v1", "--untracked-files=all")
        self.assertEqual(status.returncode, 0, status.stderr)
        unexpected = []
        for line in status.stdout.splitlines():
            state, path = line[:2], line[3:]
            if state != " M" or path not in _ALLOWED_C0_UNSTAGED_PATHS:
                unexpected.append(line)
        self.assertEqual(unexpected, [], f"unexpected C0 worktree changes: {unexpected}")

        handoff = (ROOT / "docs/templates/quant_research/DOMAIN_LINE_HANDOFF.yaml").read_text()
        self.assertIn("branch: feature/template-quant-v1", handoff)
        self.assertIn(f"c0_dependency_commit: {C0_DEPENDENCY_COMMIT}", handoff)
        self.assertIn("base_commit_role: historical_contract_base_only_not_sdk_source", handoff)
        self.assertIn("fix_commit: null", handoff)
        self.assertIn("fix_commit_source: external_delivery_packet_only", handoff)

        script = r'''
import json
import os
from pathlib import Path

import template_runtime.trust as c0_trust
from template_runtime.sdk import TemplateEntrypointRegistry
from template_runtime.trust import TrustedCoreReceiptVerifier
from templates.quant_research.integration import MANIFEST_PATH, mount_quant_template_exact
from templates.quant_research.trust import require_c0_verifier

manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
result = mount_quant_template_exact(TemplateEntrypointRegistry(), manifest)
assert result["contract_version"] == "template-sdk/v1"
assert result["mis_core_authority_duplicated"] is False
assert result["quant_allowlist_size"] == 18
assert len(result["mount_hash"]) == 64
assert len(result["mounted"]) == 40
assert require_c0_verifier.__module__ == "templates.quant_research.trust"
assert TrustedCoreReceiptVerifier.__module__ == "template_runtime.trust"
assert Path(c0_trust.__file__).resolve().is_relative_to(
    Path(os.environ["AGENTOPS_EXACT_C0_ROOT"]).resolve()
)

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
        with tempfile.TemporaryDirectory() as raw:
            temporary = Path(raw)
            exact_root = temporary / "c0-exact"
            other_root = temporary / "c0-other"
            _archive_commit(c0_repository, C0_DEPENDENCY_COMMIT, exact_root)
            _archive_commit(c0_repository, _C0_CONTRACT_BASE_COMMIT, other_root)

            environment = dict(os.environ)
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            environment["AGENTOPS_EXACT_C0_ROOT"] = str(exact_root)
            environment["PYTHONPATH"] = os.pathsep.join((str(exact_root), str(ROOT)))
            completed = subprocess.run(
                [sys.executable, "-P", "-W", "error", "-c", script], cwd="/tmp",
                env=environment, text=True, capture_output=True, check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("REAL_C0_TEMPLATE_SDK_EXACT_MOUNT=PASS", completed.stdout)

            negative_environment = {**environment, "PYTHONPATH": os.pathsep.join((str(other_root), str(ROOT)))}
            rejected = subprocess.run(
                [sys.executable, "-P", "-W", "error", "-c", script], cwd="/tmp",
                env=negative_environment, text=True, capture_output=True, check=False,
            )
            self.assertNotEqual(rejected.returncode, 0, "historical contract base supplied the frozen C0 SDK")
            self.assertTrue(
                "template_runtime.sdk" in rejected.stderr
                or "template_runtime.trust" in rejected.stderr,
                rejected.stderr,
            )

        status_after = _git(c0_repository, "status", "--porcelain=v1", "--untracked-files=all")
        self.assertEqual(status_after.stdout, status.stdout, "exact archive gate changed the C0 worktree")


if __name__ == "__main__":
    unittest.main()
