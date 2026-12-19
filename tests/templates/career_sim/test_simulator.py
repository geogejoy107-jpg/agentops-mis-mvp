from __future__ import annotations

import multiprocessing
import signal
import sys
import tempfile
import time
import types
import unittest
import json
import hashlib
import inspect
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from templates.career_sim.errors import CareerError, ErrorCode, IntegrationUnavailable
from templates.career_sim.evaluators import (
    evaluate_future_isolation,
    evaluate_receipt_chain,
    evaluate_score,
)
from templates.career_sim.fixtures import FakeMisCorePort, REFERENCE_PROFILE_ID
from templates.career_sim.models import CareerAction, CareerProfile, EnergyAllocation, content_hash
from templates.career_sim.policy import ExplainableCareerPolicy
from templates.career_sim.service import (
    ADMIN_PERMISSION,
    READ_PERMISSION,
    RUN_PERMISSION,
    CareerSimService,
    PermissionContext,
    create_test_service,
)
from templates.career_sim.simulator import (
    OFFICIAL_BRIDGE_CONTRACT,
    OfficialCareerSimulatorAdapter,
    ReferenceCareerSimulator,
    VerifiedOfficialSimulatorComposition,
    _WORKER_GENERIC_ERROR_MESSAGE,
    _WORKER_OPERATION_ERROR_MESSAGE,
    create_test_official_composition,
)
from templates.career_sim.store import CareerStore


def _ignore_sigterm_worker():
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    while True:
        time.sleep(0.05)


class SimulatorTests(unittest.TestCase):
    def setUp(self):
        self.profile = CareerProfile(REFERENCE_PROFILE_ID, "1.0.0")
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
            for path in root.rglob("*")
            if path.is_file() and not path.is_symlink()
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

        return create_test_official_composition(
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
        chain = evaluate_receipt_chain(receipts)
        self.assertTrue(chain["pass"])
        self.assertFalse(chain["complete_dof"])
        self.assertIn("verified runtime receipt readbacks", " ".join(chain["production_errors"]))
        runtime_receipts = [
            {
                "receipt_id": f"runtime:{item['episode_id']}:{item['month']}",
                "domain_receipt_id": item["receipt_id"],
                "episode_id": item["episode_id"],
                "workspace_id": item["workspace_id"],
                "month": item["month"],
                "run_id": item["core_run_id"],
                "status": "completed",
                "acceptance_kind": item["acceptance_kind"],
                "idempotency_key": item["idempotency_key"],
                "simulator_version": item["simulator_version"],
                "readback_ok": True,
                "verification": {
                    "verified": True,
                    "revocation_checked": True,
                    "verification_receipt_hash": "a" * 64,
                },
            }
            for item in receipts
        ]
        with_runtime = evaluate_receipt_chain(
            receipts,
            runtime_receipts=runtime_receipts,
            runtime_receipts_verified=True,
        )
        self.assertTrue(with_runtime["complete_dof"])
        self.assertFalse(
            evaluate_receipt_chain(
                receipts,
                runtime_receipts=runtime_receipts,
                runtime_receipts_verified=True,
                require_official=True,
            )["complete_dof"]
        )
        self.assertFalse(
            evaluate_receipt_chain(receipts, runtime_receipts=runtime_receipts)["complete_dof"]
        )

    def test_receipt_chain_rejects_cross_episode_and_idempotency_bindings(self):
        _, first = self._step()
        action = self.policy.decide(self.engine.observe())
        _, second = self.engine.step(action, idempotency_key="step:2", core_run_id="run-test")
        items = [first.as_dict(), second.as_dict()]
        items[1]["episode_id"] = "cep_foreign_foreign_foreign"
        self.assertFalse(evaluate_receipt_chain(items, expected_months=2)["pass"])
        items = [first.as_dict(), second.as_dict()]
        items[1]["idempotency_key"] = items[0]["idempotency_key"]
        self.assertFalse(evaluate_receipt_chain(items, expected_months=2)["pass"])
        items[1]["evidence_refs"] = []
        self.assertFalse(evaluate_receipt_chain(items, expected_months=2)["pass"])

    def test_worker_errors_never_echo_raw_exception_text(self):
        career_error = OfficialCareerSimulatorAdapter._worker_error(
            ("career_error", ErrorCode.SIMULATOR_TIMEOUT.value, "secret raw detail"),
        )
        generic_error = OfficialCareerSimulatorAdapter._worker_error(
            ("error", "secret raw detail"),
        )
        self.assertNotIn("secret raw detail", str(career_error))
        self.assertNotIn("secret raw detail", str(generic_error))
        self.assertIn(_WORKER_OPERATION_ERROR_MESSAGE, str(career_error))
        self.assertIn(_WORKER_GENERIC_ERROR_MESSAGE, str(generic_error))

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

    def test_file_backed_official_adapter_uses_digest_first_isolated_worker(self):
        fixture = Path(__file__).with_name("official_worker_fixture.py")
        module_name = fixture.stem
        root = fixture.parent
        files = {
            path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*")
            if path.is_file()
            and not path.is_symlink()
        }
        payload = {
            "distribution": module_name,
            "module_name": module_name,
            "version": "1.0.0",
            "module_sha256": files[fixture.name],
            "module_relative_path": fixture.name,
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
                    "verified": True,
                    "purpose": purpose,
                    "revocation_checked": True,
                    "verification_receipt_hash": "a" * 64,
                    "trust_store_hash": "b" * 64,
                }

        verifier = Verifier()
        composition = VerifiedOfficialSimulatorComposition._from_receipt(
            verifier=verifier, payload=payload, proof={"opaque": True},
        )
        sys.path.insert(0, str(root))
        sys.modules.pop(module_name, None)
        adapter = None
        try:
            sys.modules[module_name] = types.ModuleType(module_name)
            with patch("templates.career_sim.simulator._fresh_c0_verifier", lambda: verifier):
                with self.assertRaises(IntegrationUnavailable):
                    OfficialCareerSimulatorAdapter(composition=composition, timeout_seconds=2)
            sys.modules.pop(module_name, None)
            with patch("templates.career_sim.simulator._fresh_c0_verifier", lambda: verifier):
                adapter = OfficialCareerSimulatorAdapter(composition=composition, timeout_seconds=2)
            self.assertIn("expected_state_hash", inspect.signature(adapter.replay).parameters)
            self.assertIn("profile", inspect.signature(ReferenceCareerSimulator.replay).parameters)
            self.assertNotIn("expected_state_hash", inspect.signature(ReferenceCareerSimulator.replay).parameters)
            self.assertTrue(adapter._process_isolated)
            initial = adapter.initialize(
                episode_id="cep_eeeeeeeeeeeeeeeeeeeeeeee",
                workspace_id="workspace-a",
                profile=self.profile,
                seed=7,
            )
            self.assertEqual(initial.simulator_version, adapter.simulator_version)
            action = self.policy.decide(adapter.observe())
            snapshot, receipt = adapter.step(
                action,
                idempotency_key="worker:1",
                core_run_id="run-test",
                request_hash="e" * 64,
            )
            self.assertEqual(snapshot.state_hash, receipt.state_hash)
            self.assertEqual(receipt.acceptance_kind, "official_target")
            replay = adapter.replay(
                initial_snapshot=initial,
                actions=(action,),
                expected_state_hash=snapshot.state_hash,
            )
            self.assertTrue(replay["hash_match"])
            adapter.close()
            self.assertIsNone(adapter._worker)
            self.assertIsNone(adapter._connection)
            adapter = None

            with tempfile.NamedTemporaryFile(dir=root, suffix=".json"):
                with patch("templates.career_sim.simulator._fresh_c0_verifier", lambda: verifier):
                    with self.assertRaises(CareerError):
                        OfficialCareerSimulatorAdapter(composition=composition, timeout_seconds=2)
        finally:
            if adapter is not None:
                adapter.close()
            sys.modules.pop(module_name, None)
            if sys.path and sys.path[0] == str(root):
                sys.path.pop(0)

    def test_official_replay_rejects_reserved_or_unknown_bridge_fields(self):
        module_name = "fake_career_replay_schema"
        module = types.ModuleType(module_name)
        module.__version__ = "1.0.0"

        class Bridge:
            integration_metadata = {
                "acceptance_kind": "official_target", "distribution": module_name,
                "version": "1.0.0",
            }

            def initialize(self, **kwargs): return None
            def observe(self): return {}
            def legal_actions(self): return ()
            def step(self, *args, **kwargs): return None
            def read_step_receipt(self, *args, **kwargs): return None
            def replay(self, **kwargs):
                return {
                    "read_only": True,
                    "hash_match": True,
                    "state_hash": kwargs["expected_state_hash"],
                    "simulator_version": f"{module_name}/1.0.0",
                    "acceptance_kind": "forged",
                }
            def score(self): return 0.0
            def snapshot(self): return None
            def restore(self, snapshot): return None
            def terminate(self): return None

        self._bind_module(module, Bridge)
        sys.modules[module_name] = module
        adapter = None
        try:
            with patch("templates.career_sim.simulator._require_c0_verifier", lambda verifier: verifier):
                adapter = OfficialCareerSimulatorAdapter(composition=self._composition(module_name))
            with self.assertRaises(CareerError) as caught:
                adapter.replay(
                    initial_snapshot=self.initial,
                    actions=(),
                    expected_state_hash=self.initial.state_hash,
                )
            self.assertEqual(caught.exception.code, ErrorCode.SIMULATOR_INCOMPATIBLE)
        finally:
            if adapter is not None:
                adapter.close()
            sys.modules.pop(module_name, None)

    def test_service_official_replay_returns_service_owned_invariants(self):
        module_name = "fake_career_service_replay"
        module = types.ModuleType(module_name)
        module.__version__ = "1.0.0"
        official_version = f"{module_name}/1.0.0"

        class Bridge:
            integration_metadata = {
                "acceptance_kind": "official_target", "distribution": module_name,
                "version": "1.0.0",
            }

            def __init__(self):
                self.engine = None

            def initialize(self, *, episode_id, workspace_id, profile, seed):
                reference = CareerProfile(REFERENCE_PROFILE_ID, "1.0.0")
                self.engine = ReferenceCareerSimulator(reference)
                snapshot = self.engine.initialize(
                    episode_id=episode_id,
                    workspace_id=workspace_id,
                    profile=reference,
                    seed=seed,
                )
                return replace(snapshot, simulator_version=official_version)

            def observe(self): return self.engine.observe()
            def legal_actions(self): return self.engine.legal_actions()
            def step(self, *args, **kwargs): return None
            def read_step_receipt(self, *args, **kwargs): return None
            def replay(self, **kwargs):
                return {
                    "read_only": True,
                    "hash_match": True,
                    "state_hash": kwargs["expected_state_hash"],
                    "simulator_version": official_version,
                }
            def score(self): return self.engine.score()
            def snapshot(self): return replace(self.engine.snapshot(), simulator_version=official_version)
            def restore(self, snapshot): return None
            def terminate(self): return self.snapshot()

        self._bind_module(module, Bridge)
        sys.modules[module_name] = module
        class Verifier:
            def verify(self, value, proof, *, purpose, expected_bindings):
                return {
                    "verified": True,
                    "purpose": purpose,
                    "revocation_checked": True,
                    "verification_receipt_hash": "a" * 64,
                }

        core = FakeMisCorePort()
        composition = self._composition(module_name)
        profile = CareerProfile(
            "career_official_test",
            "1.0.0",
            simulator_mode="official",
            simulator_version=official_version,
        )
        permission = PermissionContext(
            "workspace-a",
            "identity:operator",
            frozenset({READ_PERMISSION, RUN_PERMISSION, ADMIN_PERMISSION}),
        )
        service = None
        try:
            with tempfile.TemporaryDirectory() as temporary:
                service = create_test_service(
                    CareerStore(Path(temporary) / "career.db"),
                    core_port=core,
                    outbox_port=core,
                    core_receipt_verifier=Verifier(),
                    official_composition=composition,
                )
                service.install()
                snapshot = service.create_episode(
                    permission=permission,
                    profile=profile,
                    seed=4,
                    episode_id="cep_abababababababababababab",
                    core_task_id="task:career",
                    core_plan_id="plan:career",
                    core_run_id="run:career",
                    core_project_id="project:career",
                )
                replay = service.replay(
                    snapshot.episode_id,
                    permission=permission,
                    core_run_id="run:career",
                )
                self.assertEqual(replay["schema_version"], "career-replay-receipt/v1")
                self.assertEqual(replay["episode_id"], snapshot.episode_id)
                self.assertEqual(replay["months_replayed"], 0)
                self.assertEqual(replay["acceptance_kind"], "official_target")
                self.assertFalse(replay["official_acceptance"])
                self.assertEqual(replay["simulator_version"], official_version)
        finally:
            if service is not None:
                for executor in service._executors.values():
                    executor.close()
            sys.modules.pop(module_name, None)

    def test_stop_worker_escalates_from_term_to_kill_and_reaps_child(self):
        context = multiprocessing.get_context("spawn")
        process = context.Process(target=_ignore_sigterm_worker, daemon=True)
        process.start()
        deadline = time.monotonic() + 2
        while not process.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        adapter = object.__new__(OfficialCareerSimulatorAdapter)
        adapter._worker = process
        adapter._connection = None
        try:
            cleanup_error = adapter._stop_worker()
            self.assertIsNone(cleanup_error)
            self.assertFalse(process.is_alive())
            self.assertIsNotNone(process.exitcode)
            self.assertIsNone(adapter._worker)
        finally:
            if process.is_alive():
                process.kill()
                process.join(timeout=2)

    def test_reference_simulator_version_pin_is_enforced(self):
        incompatible = CareerProfile(
            REFERENCE_PROFILE_ID,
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
