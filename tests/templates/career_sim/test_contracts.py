from __future__ import annotations

import importlib
import hashlib
import json
import unittest
from pathlib import Path

from template_runtime.contracts import (
    ContractViolation,
    manifest_content_sha256,
    validate_product_profile,
    validate_template_manifest,
)
from templates.career_sim.api import OFFICIAL_PROFILE_ID, REFERENCE_PROFILE_ID, profile_handler
from templates.career_sim.policy import AGENT_TEAM
from templates.career_sim.ui import CAREER_ROUTES, project_page_state

ROOT = Path(__file__).resolve().parents[3]
MANIFEST_PATH = ROOT / "templates/career_sim/manifest.json"
PROFILE_PATH = ROOT / "profiles/bdci_2026_career/profile.json"


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        self.profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))

    def test_manifest_passes_frozen_semantic_contract(self):
        validated = validate_template_manifest(self.manifest)
        self.assertEqual(validated["id"], "career_sim")
        self.assertEqual(
            manifest_content_sha256(self.manifest),
            self.manifest["integrity"]["content_sha256"],
        )
        self.assertEqual(
            self.manifest["provenance"]["source_commit"],
            "0" * 40,
            "tracked unsigned candidate must not guess a reviewed source commit",
        )
        self.assertEqual(self.manifest["integrity"]["signature"]["status"], "unsigned_candidate")

    def test_profile_passes_frozen_contract(self):
        validated = validate_product_profile(self.profile)
        self.assertEqual(validated["id"], OFFICIAL_PROFILE_ID)
        self.assertEqual(validated["template_id"], "career_sim")
        self.assertEqual(validated["configuration"]["months"], 48)
        self.assertFalse(validated["submission"]["official_acceptance_ready"])
        self.assertEqual(validated["configuration"]["simulator_mode"], "official")
        self.assertEqual(validated["configuration"]["simulator_version"], "NOT_AVAILABLE")
        resolved = profile_handler(OFFICIAL_PROFILE_ID)["profile"]
        self.assertEqual(resolved["simulator_mode"], "official")
        self.assertEqual(resolved["simulator_version"], "NOT_AVAILABLE")
        self.assertEqual(
            resolved["runtime_policy_hash"],
            validated["configuration"]["runtime_policy_hash"],
        )

    def test_migration_checksum_is_exact(self):
        migration = self.manifest["migrations"][0]
        payload = (ROOT / "templates/career_sim/migrations/0001_initial.sql").read_bytes()
        self.assertEqual(hashlib.sha256(payload).hexdigest(), migration["checksum"])

    def test_all_manifest_entrypoints_import(self):
        declaration_fields = (
            "workflows", "agents", "skills", "tools", "policies", "evaluators",
            "ui_extensions", "reports", "fixtures", "migrations", "permissions",
            "api_routes", "cli_commands", "testing_hooks", "exports",
        )
        for field in declaration_fields:
            for item in self.manifest[field]:
                module_name, symbol = item["entrypoint"].split(":", 1)
                self.assertTrue(callable(getattr(importlib.import_module(module_name), symbol)))

    def test_manifest_declares_full_domain_model(self):
        names = {item["name"] for item in self.manifest["domain_objects"]}
        required = {
            "CareerProfile", "CareerGoal", "CareerStateSnapshot", "OrganizationState",
            "SimulationEpisode", "SimulationMonth", "SimulationQuarter", "CareerEvent",
            "DecisionOption", "ChosenAction", "EnergyAllocation", "RelationshipState",
            "SkillState", "HealthState", "WealthState", "RiskRegister",
            "PerformanceReview", "PromotionDecision", "CareerOutcome", "CareerReceipt",
        }
        self.assertTrue(required <= names)

    def test_no_duplicate_mis_authority(self):
        core_names = {"Workspace", "Project", "Identity", "Task", "Plan", "Run", "PreparedAction", "Approval", "Artifact", "Evaluation", "MemoryReview", "Audit", "Permission"}
        for item in self.manifest["domain_objects"]:
            if item["name"] in core_names:
                self.assertEqual(item["authority"], "mis_core_reference")

    def test_namespace_tampering_fails(self):
        self.manifest["tools"][0]["id"] = "quant_research.simulator_step"
        self.manifest["integrity"]["content_sha256"] = manifest_content_sha256(self.manifest)
        with self.assertRaises(ContractViolation):
            validate_template_manifest(self.manifest)

    def test_agent_team_has_all_seven_roles(self):
        expected = {
            "career_sim.career_strategist", "career_sim.event_inbox_analyst",
            "career_sim.risk_officer", "career_sim.resource_allocator",
            "career_sim.relationship_planner", "career_sim.performance_reviewer",
            "career_sim.memory_curator",
        }
        self.assertEqual({role.agent_id for role in AGENT_TEAM}, expected)

    def test_ui_contract_covers_all_required_pages_and_states(self):
        self.assertEqual(len(CAREER_ROUTES), 20)
        for route in CAREER_ROUTES:
            self.assertTrue(route.path.startswith("/solutions/career_sim/"))
            self.assertIn("permission_denied", route.states)
            self.assertIn("degraded", route.states)
        route_id = CAREER_ROUTES[0].route_id
        self.assertEqual(project_page_state(route_id=route_id, authorized=False)["state"], "permission_denied")
        self.assertEqual(project_page_state(route_id=route_id, authorized=True)["state"], "empty")
        self.assertEqual(project_page_state(route_id=route_id, authorized=True, degraded_reason="official unavailable")["state"], "degraded")
        frontend = (ROOT / "templates/career_sim/ui/CareerSimExtension.tsx").read_text()
        for surface in ("episode-create", "decisions", "energy", "replay", "benchmark", "runtime-health", "settings"):
            self.assertIn(f'"{surface}"', frontend)
        for action in ("createEpisode", "submitAction", "resumeEpisode", "replayEpisode", "runBenchmark", "readReport", "exportOfficialSubmission"):
            self.assertIn(action, frontend)
        for path in ("/episodes", "/steps", "/actions/prepare", "/replay", "/benchmarks", "/memory", "/surfaces/", "/report", "/submission"):
            self.assertIn(path, frontend)
        self.assertIn("createCareerHttpClient", frontend)
        self.assertIn("window.location.pathname", frontend)
        self.assertIn("window.history.pushState", frontend)
        self.assertIn('window.addEventListener("popstate"', frontend)
        self.assertIn('/profiles/${encodeURIComponent(profileId)}', frontend)
        self.assertIn("client?: CareerClient", frontend)
        self.assertNotIn('simulator_mode: "reference"', frontend)
        self.assertIn('const OFFICIAL_PROFILE_ID = "bdci_2026_career"', frontend)
        self.assertIn('const REFERENCE_PROFILE_ID = "career_reference_v1"', frontend)
        self.assertIn("defaultValue={REFERENCE_PROFILE_ID}", frontend)
        self.assertIn('/resume`, { method: "POST" }', frontend)
        self.assertIn('crypto.subtle.digest', frontend)
        self.assertNotIn('crypto.randomUUID', frontend)

    def test_builtin_reference_profile_has_a_distinct_versioned_identity(self):
        profile = profile_handler(REFERENCE_PROFILE_ID)["profile"]
        self.assertEqual(profile["profile_id"], REFERENCE_PROFILE_ID)
        self.assertNotEqual(profile["profile_id"], OFFICIAL_PROFILE_ID)
        self.assertEqual(profile["simulator_mode"], "reference")
        self.assertEqual(profile["simulator_version"], "career-reference-simulator/1.0.0")
        self.assertEqual(len(profile["runtime_policy_hash"]), 64)
        with self.assertRaises(ValueError):
            profile_handler("unknown")


if __name__ == "__main__":
    unittest.main()
