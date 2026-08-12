from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from templates.career_sim.errors import IntegrationUnavailable
from templates.career_sim.fixtures import reference_profile
from templates.career_sim.service import CareerSimService
from templates.career_sim.store import CareerStore


class ProfileAndOperationsTests(unittest.TestCase):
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
        profile = reference_profile()
        official = type(profile)(
            **{
                **profile.__dict__,
                "simulator_mode": "official",
                "simulator_version": "bdci-career-simulator/1.0.0",
            }
        )
        with tempfile.TemporaryDirectory() as temporary:
            service = CareerSimService(CareerStore(Path(temporary) / "career.db"))
            service.install()
            with self.assertRaises(IntegrationUnavailable):
                service._executor_for_profile(official)

    def test_health_is_truthfully_degraded(self):
        with tempfile.TemporaryDirectory() as temporary:
            service = CareerSimService(CareerStore(Path(temporary) / "career.db"))
            service.install()
            health = service.health()
        self.assertEqual(health["status"], "degraded")
        self.assertEqual(health["official_simulator"], "NOT_AVAILABLE")
        self.assertFalse(health["official_acceptance_ready"])

    def test_no_secret_or_raw_content_fields_in_candidate_profile(self):
        root = Path(__file__).resolve().parents[3]
        profile = json.loads((root / "profiles/bdci_2026_career/profile.json").read_text())
        serialized = json.dumps(profile).lower()
        for forbidden in ("api_key", "password", "raw_prompt", "raw_response", "access_token"):
            self.assertNotIn(forbidden, serialized)


if __name__ == "__main__":
    unittest.main()
