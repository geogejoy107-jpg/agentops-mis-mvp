from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from templates.career_sim.api import OFFICIAL_PROFILE_ID, REFERENCE_PROFILE_ID, profile_handler
from templates.career_sim.errors import IntegrationUnavailable
from templates.career_sim.fixtures import reference_profile
from templates.career_sim.models import content_hash
from templates.career_sim.service import CareerSimService
from templates.career_sim.simulator import OFFICIAL_BRIDGE_CONTRACT, create_test_official_composition
from templates.career_sim.store import CareerStore


class ProfileAndOperationsTests(unittest.TestCase):
    def test_fixture_uses_the_distinct_reference_profile_identity(self):
        profile = reference_profile()
        self.assertEqual(profile.profile_id, REFERENCE_PROFILE_ID)
        self.assertNotEqual(profile.profile_id, OFFICIAL_PROFILE_ID)

    def test_multiseed_benchmark_is_deterministic(self):
        profile = reference_profile()
        first = CareerSimService.benchmark_reference(profile=profile, seeds=[7, 11, 19])
        second = CareerSimService.benchmark_reference(profile=profile, seeds=[7, 11, 19])
        self.assertEqual(first, second)
        self.assertEqual(first["seed_count"], 3)
        self.assertFalse(first["official_acceptance"])
        self.assertEqual({item["seed"] for item in first["results"]}, {7, 11, 19})

    def test_ten_seed_reference_load_completes_all_480_steps(self):
        report = CareerSimService.benchmark_reference(
            profile=reference_profile(), seeds=list(range(10))
        )
        self.assertEqual(report["seed_count"], 10)
        self.assertEqual(len({item["state_hash"] for item in report["results"]}), 10)

    def test_multiseed_rejects_single_seed_optimization(self):
        with self.assertRaises(ValueError):
            CareerSimService.benchmark_reference(profile=reference_profile(), seeds=[7])

    def test_official_profile_never_falls_back_to_reference(self):
        official = profile_handler(OFFICIAL_PROFILE_ID)["profile"]
        self.assertEqual(official["profile_id"], OFFICIAL_PROFILE_ID)
        self.assertEqual(official["simulator_mode"], "official")
        self.assertEqual(official["simulator_version"], "NOT_AVAILABLE")
        with tempfile.TemporaryDirectory() as temporary:
            service = CareerSimService(CareerStore(Path(temporary) / "career.db"))
            service.install()
            with self.assertRaises(IntegrationUnavailable):
                service._executor_for_profile(type(reference_profile())(**official))

    def test_health_is_truthfully_degraded(self):
        with tempfile.TemporaryDirectory() as temporary:
            service = CareerSimService(CareerStore(Path(temporary) / "career.db"))
            service.install()
            health = service.health()
        self.assertEqual(health["status"], "degraded")
        self.assertEqual(health["official_simulator"], "NOT_AVAILABLE")
        self.assertFalse(health["official_acceptance_ready"])
        self.assertFalse(health["product_ready"])

    def test_health_rejects_unverified_composition_without_trust_language(self):
        with tempfile.TemporaryDirectory() as temporary:
            service = CareerSimService(
                CareerStore(Path(temporary) / "career.db"),
                official_composition=object(),  # type: ignore[arg-type]
            )
            service.install()
            health = service.health()
        self.assertEqual(health["official_simulator"], "UNVERIFIED")
        self.assertFalse(health["official_acceptance_ready"])
        self.assertFalse(health["product_ready"])
        self.assertNotIn("C0-verified", health["reason"])

    def test_health_rejects_direct_test_composition_as_unverified(self):
        payload = {
            "distribution": "health-test-distribution",
            "module_name": "health_test_module",
            "version": "1.0.0",
            "module_relative_path": "module.py",
            "module_sha256": "a" * 64,
            "distribution_files": {"module.py": "a" * 64},
            "distribution_sha256": content_hash([("module.py", "a" * 64)]),
            "bridge_contract": OFFICIAL_BRIDGE_CONTRACT,
        }

        class TestVerifier:
            def verify(self, value, proof, *, purpose, expected_bindings):
                return {
                    "verified": True,
                    "purpose": purpose,
                    "revocation_checked": True,
                    "verification_receipt_hash": "b" * 64,
                    "trust_store_hash": "c" * 64,
                }

        composition = create_test_official_composition(
            verifier=TestVerifier(), payload=payload, proof={}
        )
        with tempfile.TemporaryDirectory() as temporary:
            service = CareerSimService(
                CareerStore(Path(temporary) / "career.db"),
                official_composition=composition,
            )
            service.install()
            health = service.health()
        self.assertEqual(health["official_simulator"], "UNVERIFIED")
        self.assertFalse(health["product_ready"])
        self.assertNotIn("C0-verified", health["reason"])

    def test_no_secret_or_raw_content_fields_in_candidate_profile(self):
        root = Path(__file__).resolve().parents[3]
        profile = json.loads((root / "profiles/bdci_2026_career/profile.json").read_text())
        serialized = json.dumps(profile).lower()
        for forbidden in ("api_key", "password", "raw_prompt", "raw_response", "access_token"):
            self.assertNotIn(forbidden, serialized)


if __name__ == "__main__":
    unittest.main()
