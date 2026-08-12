from __future__ import annotations

import sys
import time
import types
import unittest
import json
import hashlib
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from templates.career_sim.errors import CareerError, ErrorCode, IntegrationUnavailable
from templates.career_sim.evaluators import (
    evaluate_future_isolation,
    evaluate_receipt_chain,
    evaluate_score,
)
from templates.career_sim.models import CareerAction, CareerProfile, EnergyAllocation, content_hash
from templates.career_sim.policy import ExplainableCareerPolicy
from templates.career_sim.simulator import (
    OFFICIAL_BRIDGE_CONTRACT,
    OfficialCareerSimulatorAdapter,
    ReferenceCareerSimulator,
    VerifiedOfficialSimulatorComposition,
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

    @staticmethod
    def _composition(module_name, *, version="1.0.0"):
        root = Path(__file__).resolve().parent
        files = {
            path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*.py")
            if "__pycache__" not in path.parts
        }
        digest = files[Path(__file__).name]
        payload = {
            "distribution": module_name, "module_name": module_name,
            "version": version, "module_sha256": digest,
            "module_relative_path": Path(__file__).name,
            "distribution_files": files,
            "distribution_sha256": content_hash(sorted(files.items())),
            "bridge_contract": OFFICIAL_BRIDGE_CONTRACT,
        }

        class Verifier:
            def verify(self, value, proof, *, purpose, expected_bindings):
                if dict(value) != payload or any(
                    payload.get(key) != expected for key, expected in expected_bindings.items()
                ):
                    raise ValueError("composition binding mismatch")
                return {
                    "verified": True, "purpose": purpose,
                    "revocation_checked": True,
                    "verification_receipt_hash": "a" * 64,
                    "trust_store_hash": "b" * 64,
                }

        with patch("templates.career_sim.simulator._require_c0_verifier", lambda verifier: verifier):
            return VerifiedOfficialSimulatorComposition.from_core_receipt(
                verifier=Verifier(), payload=payload, proof={"opaque": True},
            )

    def test_official_composition_requires_opaque_verifier_and_rechecks_binding(self):
        class ForgedComposition(VerifiedOfficialSimulatorComposition):
            def reverify(self):
                return None

        with self.assertRaises(IntegrationUnavailable):
            VerifiedOfficialSimulatorComposition.from_core_receipt(
                verifier=object(), payload={}, proof={},
            )
        with self.assertRaises(IntegrationUnavailable):
            OfficialCareerSimulatorAdapter(composition=object.__new__(ForgedComposition))
        composition = self._composition("missing_verified_distribution")
        object.__setattr__(composition, "version", "tampered")
        with patch("templates.career_sim.simulator._require_c0_verifier", lambda verifier: verifier):
            with self.assertRaises(IntegrationUnavailable):
                OfficialCareerSimulatorAdapter(composition=composition)

    @classmethod
    def _bind_module(cls, module, bridge):
        module.__file__ = str(Path(__file__).resolve())
        module.create_agentops_career_bridge = bridge
        metadata = dict(bridge.integration_metadata)
        metadata.update({
            "module_name": module.__name__,
            "module_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "bridge_contract": OFFICIAL_BRIDGE_CONTRACT,
        })
        bridge.integration_metadata = metadata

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

    def test_leakage_evaluator_rejects_encoded_and_nested_future_month(self):
        observation = self.engine.observe()
        observation["metadata"] = {
            "encoded": '{"items":[{"event_month":48}]}',
            "nested": [{"available_month": 47}],
        }
        result = evaluate_future_isolation(observation)
        self.assertFalse(result["pass"])
        self.assertIn("$.metadata.encoded<decoded>.items[0].event_month", result["violation_paths"])
        self.assertIn("$.metadata.nested[0].available_month", result["violation_paths"])

    def test_leakage_evaluator_rejects_multilayer_json_and_unicode_key(self):
        observation = self.engine.observe()
        encoded = json.dumps({"ＦＵＴＵＲＥ_events": [{"month": 48}]})
        for _ in range(20):
            encoded = json.dumps(encoded)
        observation["metadata"] = {
            "payload": encoded
        }
        result = evaluate_future_isolation(observation)
        self.assertFalse(result["pass"])
        self.assertTrue(any("ＦＵＴＵＲＥ_events" in path for path in result["violation_paths"]))

    def test_leakage_evaluator_rejects_unknown_temporal_fields_and_bad_provenance(self):
        observation = self.engine.observe()
        observation["roadmap"] = [{"period": 48, "event": "promotion"}]
        observation["field_provenance"]["skills"] = 48
        result = evaluate_future_isolation(observation)
        self.assertFalse(result["pass"])
        self.assertIn("$.roadmap<unknown>", result["violation_paths"])
        self.assertIn("$.roadmap[0].period", result["violation_paths"])
        self.assertIn("$.field_provenance.skills", result["violation_paths"])

    def test_leakage_evaluator_rejects_unknown_nested_and_scalar_shape_smuggling(self):
        for field, key in (
            ("organization", "role"), ("relationships", "manager"),
            ("skills", "technical"), ("health", "energy"),
            ("wealth", "cash"),
        ):
            with self.subTest(field=field, key=key):
                observation = self.engine.observe()
                observation[field][key] = {
                    "unknown_nested": {"opaque": '{"event_month":48}'}
                }
                result = evaluate_future_isolation(observation)
                self.assertFalse(result["pass"])
                self.assertIn(f"$.{field}.{key}<type>", result["violation_paths"])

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
        with self.assertRaises(CareerError):
            self.engine.restore(replace(snapshot, month=1))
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
        with patch("templates.career_sim.simulator._require_c0_verifier", lambda verifier: verifier):
            with self.assertRaises(IntegrationUnavailable):
                OfficialCareerSimulatorAdapter(
                    composition=self._composition("missing_agentops_official_career_simulator"),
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
        module.__file__ = str(Path(__file__).resolve())
        sys.modules[module_name] = module
        try:
            with patch("templates.career_sim.simulator._require_c0_verifier", lambda verifier: verifier):
                with self.assertRaises(CareerError) as caught:
                    OfficialCareerSimulatorAdapter(composition=self._composition(module_name))
            self.assertEqual(caught.exception.code, ErrorCode.SIMULATOR_INCOMPATIBLE)
        finally:
            sys.modules.pop(module_name, None)

    def test_official_observation_requires_future_isolation_receipt(self):
        module_name = "fake_career_bad_observation"
        module = types.ModuleType(module_name)
        module.__version__ = "1.0.0"

        class Bridge:
            integration_metadata = {
                "acceptance_kind": "official_target", "distribution": module_name,
                "version": "1.0.0",
            }
            initialize = snapshot = terminate = lambda self, **kwargs: None
            observe = lambda self: {"state": "visible"}
            legal_actions = lambda self: ()
            step = lambda self, *args, **kwargs: None
            read_step_receipt = lambda self, key: None
            replay = lambda self, **kwargs: {}
            score = lambda self: 0.0
            restore = lambda self, snapshot: None

        self._bind_module(module, Bridge)
        sys.modules[module_name] = module
        try:
            with patch("templates.career_sim.simulator._require_c0_verifier", lambda verifier: verifier):
                adapter = OfficialCareerSimulatorAdapter(composition=self._composition(module_name))
            with self.assertRaises(CareerError) as caught:
                adapter.observe()
            self.assertEqual(caught.exception.code, ErrorCode.FUTURE_ACCESS_DENIED)
        finally:
            sys.modules.pop(module_name, None)

    def test_official_timeout_reconciles_receipt_without_second_side_effect(self):
        module_name = "fake_career_timeout_reconcile"
        module = types.ModuleType(module_name)
        module.__version__ = "1.0.0"
        profile = self.profile

        class Bridge:
            integration_metadata = {
                "acceptance_kind": "official_target", "distribution": module_name,
                "version": "1.0.0",
            }
            def __init__(self):
                self.engine = ReferenceCareerSimulator(profile)
                self.engine.initialize(episode_id="cep_dddddddddddddddddddddddd", workspace_id="workspace-a", profile=profile, seed=4)
                self.receipts = {}
                self.calls = 0
            def initialize(self, **kwargs): return self.engine.snapshot()
            def observe(self): return self.engine.observe()
            def legal_actions(self): return self.engine.legal_actions()
            def step(self, action, *, idempotency_key, core_run_id, request_hash):
                self.calls += 1
                snapshot, receipt = self.engine.step(action, idempotency_key=idempotency_key, core_run_id=core_run_id)
                simulator_version = f"{module_name}/1.0.0"
                value = (
                    replace(snapshot, simulator_version=simulator_version),
                    replace(
                        receipt, simulator_version=simulator_version,
                        acceptance_kind="official_target",
                        official_receipt_id="official-receipt:month-1",
                        request_hash=request_hash,
                    ),
                )
                self.receipts[idempotency_key] = value
                time.sleep(0.2)
                return value
            def read_step_receipt(self, key, *, request_hash):
                value = self.receipts.get(key)
                if value and value[1].request_hash != request_hash:
                    raise AssertionError("request hash drift")
                return value
            def replay(self, **kwargs): return {"read_only": True, "hash_match": True, "state_hash": kwargs["expected_state_hash"], "simulator_version": f"{module_name}/1.0.0"}
            def score(self): return self.engine.score()
            def snapshot(self): return self.engine.snapshot()
            def restore(self, snapshot): self.engine.restore(snapshot)
            def terminate(self): return self.engine.terminate()

        bridge = Bridge()
        self._bind_module(module, Bridge)
        module.create_agentops_career_bridge = lambda: bridge
        sys.modules[module_name] = module
        try:
            with patch("templates.career_sim.simulator._require_c0_verifier", lambda verifier: verifier):
                adapter = OfficialCareerSimulatorAdapter(composition=self._composition(module_name), timeout_seconds=0.1, retries=3)
            action = ExplainableCareerPolicy().decide(bridge.observe())
            snapshot, receipt = adapter.step(
                action, idempotency_key="official:once", core_run_id="run-test",
                request_hash="a" * 64,
            )
            self.assertEqual(snapshot.state_hash, receipt.state_hash)
            self.assertEqual(bridge.calls, 1)
        finally:
            sys.modules.pop(module_name, None)

    def test_delayed_official_completion_is_read_back_without_relaunch(self):
        module_name = "fake_career_delayed_exact_once"
        module = types.ModuleType(module_name)
        module.__version__ = "1.0.0"
        profile = self.profile

        class Bridge:
            integration_metadata = {
                "acceptance_kind": "official_target", "distribution": module_name,
                "version": "1.0.0",
            }
            def __init__(self):
                self.engine = ReferenceCareerSimulator(profile)
                self.engine.initialize(
                    episode_id="cep_999999999999999999999999", workspace_id="workspace-a",
                    profile=profile, seed=5,
                )
                self.receipts = {}
                self.calls = 0
            def initialize(self, **kwargs): return self.engine.snapshot()
            def observe(self): return self.engine.observe()
            def legal_actions(self): return self.engine.legal_actions()
            def step(self, action, *, idempotency_key, core_run_id, request_hash):
                self.calls += 1
                time.sleep(0.25)
                snapshot, receipt = self.engine.step(
                    action, idempotency_key=idempotency_key, core_run_id=core_run_id
                )
                version = f"{module_name}/1.0.0"
                result = (
                    replace(snapshot, simulator_version=version),
                    replace(
                        receipt, simulator_version=version,
                        acceptance_kind="official_target",
                        official_receipt_id="official-receipt:delayed",
                        request_hash=request_hash,
                    ),
                )
                self.receipts[idempotency_key] = result
                return result
            def read_step_receipt(self, key, *, request_hash):
                return self.receipts.get(key)
            def replay(self, **kwargs): return {}
            def score(self): return self.engine.score()
            def snapshot(self): return self.engine.snapshot()
            def restore(self, snapshot): self.engine.restore(snapshot)
            def terminate(self): return self.engine.terminate()

        bridge = Bridge()
        self._bind_module(module, Bridge)
        module.create_agentops_career_bridge = lambda: bridge
        sys.modules[module_name] = module
        try:
            with patch("templates.career_sim.simulator._require_c0_verifier", lambda verifier: verifier):
                adapter = OfficialCareerSimulatorAdapter(
                    composition=self._composition(module_name),
                    timeout_seconds=0.1,
                )
            action = ExplainableCareerPolicy().decide(bridge.observe())
            with self.assertRaises(CareerError) as caught:
                adapter.step(
                    action, idempotency_key="official:delayed", core_run_id="run-test",
                    request_hash="d" * 64,
                )
            self.assertEqual(caught.exception.code, ErrorCode.SIMULATOR_TIMEOUT)
            time.sleep(0.3)
            snapshot, receipt = adapter.step(
                action, idempotency_key="official:delayed", core_run_id="run-test",
                request_hash="d" * 64,
            )
            self.assertEqual(snapshot.state_hash, receipt.state_hash)
            self.assertEqual(bridge.calls, 1)
        finally:
            sys.modules.pop(module_name, None)


if __name__ == "__main__":
    unittest.main()
