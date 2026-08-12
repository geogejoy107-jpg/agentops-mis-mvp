from __future__ import annotations

import sys
import time
import types
import unittest

from templates.career_sim.errors import CareerError, ErrorCode, IntegrationUnavailable
from templates.career_sim.evaluators import (
    evaluate_future_isolation,
    evaluate_receipt_chain,
    evaluate_score,
)
from templates.career_sim.models import CareerAction, CareerProfile, EnergyAllocation
from templates.career_sim.policy import ExplainableCareerPolicy
from templates.career_sim.simulator import (
    OfficialCareerSimulatorAdapter,
    ReferenceCareerSimulator,
)


class SimulatorTests(unittest.TestCase):
    def setUp(self):
        self.profile = CareerProfile("bdci_2026_career", "1.0.0")
        self.engine = ReferenceCareerSimulator(self.profile)
        self.initial = self.engine.initialize(
            episode_id="cep_aaaaaaaaaaaaaaaaaaaaaaaa",
            workspace_id="workspace-a",
            profile=self.profile,
            seed=2026,
        )
        self.policy = ExplainableCareerPolicy()

    def _step(self, key="step:1"):
        action = self.policy.decide(self.engine.observe())
        return self.engine.step(action, idempotency_key=key, core_run_id="run-test")

    def test_observation_has_no_future_information(self):
        observation = self.engine.observe()
        result = evaluate_future_isolation(observation)
        self.assertTrue(result["pass"])
        self.assertEqual(observation["current_event"]["month"], 1)
        self.assertNotIn("rng_state", observation)

    def test_leakage_evaluator_rejects_nested_future_state(self):
        observation = self.engine.observe()
        observation["metadata"] = {"future_events": ["hidden"]}
        result = evaluate_future_isolation(observation)
        self.assertFalse(result["pass"])
        self.assertIn("$.metadata.future_events", result["violation_paths"])

    def test_invalid_action_fails_without_state_change(self):
        before = self.engine.state.state_hash()
        action = CareerAction(
            "illegal",
            EnergyAllocation(25, 25, 25, 25),
            "test",
            before,
        )
        with self.assertRaises(CareerError) as caught:
            self.engine.step(action, idempotency_key="illegal:1", core_run_id="run-test")
        self.assertEqual(caught.exception.code, ErrorCode.INVALID_ACTION)
        self.assertEqual(self.engine.state.state_hash(), before)

    def test_invalid_energy_allocation_fails(self):
        action = CareerAction(
            "recover_health",
            EnergyAllocation(20, 20, 20, 20),
            "invalid total",
            self.engine.state.state_hash(),
        )
        with self.assertRaises(CareerError) as caught:
            self.engine.step(action, idempotency_key="bad-allocation", core_run_id="run-test")
        self.assertEqual(caught.exception.code, ErrorCode.INVALID_ALLOCATION)

    def test_expected_state_hash_prevents_stale_action(self):
        action = self.policy.decide(self.engine.observe())
        self.engine.step(action, idempotency_key="first", core_run_id="run-test")
        with self.assertRaises(CareerError) as caught:
            self.engine.step(action, idempotency_key="stale", core_run_id="run-test")
        self.assertEqual(caught.exception.code, ErrorCode.STATE_CONFLICT)

    def test_step_is_idempotent(self):
        action = self.policy.decide(self.engine.observe())
        first_snapshot, first = self.engine.step(action, idempotency_key="same", core_run_id="run-test")
        second_snapshot, second = self.engine.step(action, idempotency_key="same", core_run_id="run-test")
        self.assertEqual(first, second)
        self.assertEqual(first_snapshot.state_hash, second_snapshot.state_hash)
        self.assertEqual(self.engine.state.month, 1)

    def test_idempotency_conflict_fails(self):
        action = self.policy.decide(self.engine.observe())
        self.engine.step(action, idempotency_key="same", core_run_id="run-test")
        other = CareerAction(
            "save_wealth",
            EnergyAllocation(25, 15, 20, 40),
            "different",
            action.expected_state_hash,
        )
        with self.assertRaises(CareerError) as caught:
            self.engine.step(other, idempotency_key="same", core_run_id="run-test")
        self.assertEqual(caught.exception.code, ErrorCode.DUPLICATE_CONFLICT)

    def test_snapshot_tamper_is_detected(self):
        snapshot = self.engine.snapshot()
        snapshot.state["performance"] = 99
        with self.assertRaises(CareerError) as caught:
            self.engine.restore(snapshot)
        self.assertEqual(caught.exception.code, ErrorCode.HASH_MISMATCH)

    def test_full_48_month_episode_and_score_evaluator(self):
        receipts = []
        while not self.engine.state.terminated:
            action = self.policy.decide(self.engine.observe())
            _, receipt = self.engine.step(
                action,
                idempotency_key=f"month:{self.engine.state.month + 1}",
                core_run_id="run-test",
            )
            receipts.append(receipt.as_dict())
        self.assertEqual(self.engine.state.month, 48)
        self.assertEqual(len(self.engine.state.reviews), 8)
        self.assertTrue(evaluate_score(self.engine.state, self.engine.score())["match"])
        self.assertTrue(evaluate_receipt_chain(receipts)["pass"])

    def test_replay_is_deterministic(self):
        actions = []
        for month in range(12):
            action = self.policy.decide(self.engine.observe())
            actions.append(action)
            self.engine.step(action, idempotency_key=f"month:{month + 1}", core_run_id="run-test")
        expected = self.engine.state.state_hash()
        replayed, receipts = ReferenceCareerSimulator.replay(
            initial_snapshot=self.initial,
            profile=self.profile,
            actions=actions,
            core_run_id="replay",
        )
        self.assertEqual(replayed.state_hash, expected)
        self.assertEqual(len(receipts), 12)

    def test_official_adapter_missing_module_is_truthful_unavailable(self):
        with self.assertRaises(IntegrationUnavailable):
            OfficialCareerSimulatorAdapter(
                module_name="missing_agentops_official_career_simulator",
                expected_version="1.0.0",
            )

    def test_reference_simulator_version_pin_is_enforced(self):
        incompatible = CareerProfile(
            "bdci_2026_career",
            "1.0.0",
            simulator_version="career-reference-simulator/2.0.0",
        )
        with self.assertRaises(CareerError) as caught:
            ReferenceCareerSimulator(incompatible).initialize(
                episode_id="cep_cccccccccccccccccccccccc",
                workspace_id="workspace-a",
                profile=incompatible,
                seed=1,
            )
        self.assertEqual(caught.exception.code, ErrorCode.SIMULATOR_INCOMPATIBLE)

    def test_official_adapter_version_mismatch_fails_closed(self):
        module_name = "fake_career_version_mismatch"
        module = types.ModuleType(module_name)
        module.__version__ = "2.0.0"
        sys.modules[module_name] = module
        try:
            with self.assertRaises(CareerError) as caught:
                OfficialCareerSimulatorAdapter(module_name=module_name, expected_version="1.0.0")
            self.assertEqual(caught.exception.code, ErrorCode.SIMULATOR_INCOMPATIBLE)
        finally:
            sys.modules.pop(module_name, None)

    def test_official_observation_requires_future_isolation_receipt(self):
        module_name = "fake_career_bad_observation"
        module = types.ModuleType(module_name)
        module.__version__ = "1.0.0"

        class Bridge:
            initialize = snapshot = terminate = lambda self, **kwargs: None
            observe = lambda self: {"state": "visible"}
            legal_actions = lambda self: ()
            step = lambda self, *args, **kwargs: None
            score = lambda self: 0.0
            restore = lambda self, snapshot: None

        module.create_agentops_career_bridge = Bridge
        sys.modules[module_name] = module
        try:
            adapter = OfficialCareerSimulatorAdapter(module_name=module_name, expected_version="1.0.0")
            with self.assertRaises(CareerError) as caught:
                adapter.observe()
            self.assertEqual(caught.exception.code, ErrorCode.FUTURE_ACCESS_DENIED)
        finally:
            sys.modules.pop(module_name, None)


if __name__ == "__main__":
    unittest.main()
