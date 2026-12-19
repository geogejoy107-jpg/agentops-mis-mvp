from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path
import unittest

from template_runtime import validate_product_profile, validate_template_manifest
from templates.quant_research.models import DOMAIN_OBJECT_TYPES
from templates.quant_research.ports import BrokerOrderExecutionDenied, deny_broker_order_execution
from templates.quant_research.repository import SCHEMA_CHECKSUM
from templates.quant_research.ui import QUANT_SURFACES, REQUIRED_STATES

from tests.templates.quant_research.support import ROOT


class ContractTests(unittest.TestCase):
    def test_manifest_and_profile_validate(self) -> None:
        manifest = json.loads((ROOT / "templates/quant_research/manifest.json").read_text())
        profile = json.loads((ROOT / "profiles/bdci_2026_quant/profile.json").read_text())
        self.assertEqual(validate_template_manifest(manifest)["id"], "quant_research")
        self.assertEqual(validate_product_profile(profile)["id"], "bdci_2026_quant")
        self.assertFalse(manifest["integrity"]["signature"]["status"] == "verified")
        self.assertTrue(profile["configuration"]["research_only"])
        self.assertFalse(profile["configuration"]["live_trading"])
        self.assertEqual(profile["configuration"]["broker_order_execution"], "deny")

    def test_all_required_domain_objects_are_declared(self) -> None:
        manifest = json.loads((ROOT / "templates/quant_research/manifest.json").read_text())
        declared = {
            item["name"] for item in manifest["domain_objects"]
            if item["authority"] == "template_domain"
        }
        self.assertEqual(declared, {item.__name__ for item in DOMAIN_OBJECT_TYPES})

    def test_manifest_entrypoints_are_importable(self) -> None:
        manifest = json.loads((ROOT / "templates/quant_research/manifest.json").read_text())
        for field in (
            "workflows", "agents", "skills", "tools", "policies", "evaluators",
            "ui_extensions", "reports", "fixtures", "migrations", "permissions",
            "api_routes", "cli_commands", "testing_hooks", "exports",
        ):
            for declaration in manifest[field]:
                module_name, attribute = declaration["entrypoint"].split(":")
                self.assertTrue(callable(getattr(importlib.import_module(module_name), attribute)))

    def test_migration_checksum_is_bound_to_file(self) -> None:
        manifest = json.loads((ROOT / "templates/quant_research/manifest.json").read_text())
        actual = hashlib.sha256(
            (ROOT / "templates/quant_research/migrations/001_quant_research_v1.sql").read_bytes()
        ).hexdigest()
        self.assertEqual(manifest["migrations"][0]["checksum"], actual)
        self.assertEqual(SCHEMA_CHECKSUM, actual)

    def test_ui_has_all_required_surfaces_and_states(self) -> None:
        expected = {
            "home", "universes", "data_sources", "snapshots", "research_theses",
            "signals", "candidates", "portfolio_builder", "risk_limits",
            "backtest_protocols", "backtest_runs", "trades", "metrics",
            "evidence_claims", "reports", "memory", "runtime_health", "settings",
        }
        actual = {surface.route.rsplit("/", 1)[-1] for surface in QUANT_SURFACES}
        self.assertEqual(actual, expected)
        for surface in QUANT_SURFACES:
            self.assertEqual(surface.states, REQUIRED_STATES)
            self.assertTrue(surface.deep_link)
            self.assertTrue(surface.evidence_panel)
        component = ROOT / "templates/quant_research/ui/QuantResearchExtension.tsx"
        stylesheet = ROOT / "templates/quant_research/ui/quant-research.css"
        self.assertTrue(component.is_file())
        self.assertTrue(stylesheet.is_file())
        source = component.read_text()
        for marker in ("permission_denied", "degraded", "Loading governed read model", "Evidence", "Prepare action"):
            self.assertIn(marker, source)
        self.assertIn('params.get("project_id")', source)
        self.assertIn('params.get("run_id")', source)
        self.assertIn("quant.core_project_reference_required", source)
        self.assertIn("quant.core_project_and_run_references_required", source)
        self.assertIn('${window.location.search}', source)
        self.assertNotIn("project_id: \"local-demo\"", source)

    def test_broker_order_execution_is_always_denied(self) -> None:
        with self.assertRaises(BrokerOrderExecutionDenied):
            deny_broker_order_execution("AAA", 100)


if __name__ == "__main__":
    unittest.main()
