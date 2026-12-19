from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from templates.career_sim.errors import CareerError, ErrorCode
from templates.career_sim.fixtures import FakeMisCorePort, reference_profile
from templates.career_sim.policy import ExplainableCareerPolicy
from templates.career_sim.service import (
    ADMIN_PERMISSION,
    READ_PERMISSION,
    RUN_PERMISSION,
    PermissionContext,
    create_test_service,
)
from templates.career_sim.store import CareerStore
import templates.career_sim.store as store_module
try:
    from .receipt_support import TestReceiptAuthority
except ImportError:  # unittest discovery with this directory as its top level
    from receipt_support import TestReceiptAuthority


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = CareerStore(self.root / "career.db")
        self.authority = TestReceiptAuthority()
        self.core = FakeMisCorePort(receipt_signer=self.authority.sign)
        self.service = self.build_test_service(self.store)
        self.migration = self.service.install()
        self.permission = PermissionContext(
            "workspace-a",
            "identity:operator",
            frozenset({READ_PERMISSION, RUN_PERMISSION, ADMIN_PERMISSION}),
        )
        self.profile = reference_profile()
        self.snapshot = self.service.create_episode(
            permission=self.permission,
            profile=self.profile,
            seed=7,
            episode_id="cep_bbbbbbbbbbbbbbbbbbbbbbbb",
            core_task_id="task:career",
            core_plan_id="plan:career",
            core_run_id="run:career",
            core_project_id="project:career",
        )

    def build_test_service(self, store):
        return create_test_service(
            store, core_port=self.core, outbox_port=self.core,
            core_receipt_verifier=self.authority,
        )

    def tearDown(self):
        self.temp.cleanup()
        self.authority.close()

    def test_migration_preview_receipt_and_readback(self):
        self.assertTrue(self.migration.readback_ok)
        self.assertEqual(self.migration.to_version, 1)
        preview = self.store.migration_preview()
        self.assertEqual(preview["from_version"], 1)
        self.assertTrue(preview["dry_run"])
        self.assertTrue(self.store.verify()["ok"])

    def test_reviewed_v1_candidate_schema_is_repaired_after_restart_with_backup(self):
        legacy_path = self.root / "reviewed-v1.db"
        legacy = CareerStore(legacy_path)
        legacy.migrate()
        conn = sqlite3.connect(legacy_path)
        try:
            conn.execute("DROP TABLE career_official_operations")
            conn.execute("CREATE TABLE career_outbox(outbox_id TEXT PRIMARY KEY)")
            conn.commit()
        finally:
            conn.close()
        restarted = CareerStore(legacy_path)
        self.assertFalse(restarted.verify()["ok"])
        repaired = restarted.migrate()
        self.assertTrue(repaired.readback_ok)
        self.assertTrue(repaired.rollback_available)
        self.assertTrue(restarted.verify()["ok"])
        conn = sqlite3.connect(legacy_path)
        try:
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='career_outbox'"
            ).fetchone())
        finally:
            conn.close()

    def test_migration_sql_failure_restores_backup_without_partial_alter(self):
        legacy_path = self.root / "migration-failure.db"
        conn = sqlite3.connect(legacy_path)
        try:
            conn.execute("CREATE TABLE career_steps (episode_id TEXT, idempotency_key TEXT)")
            conn.execute("PRAGMA user_version=1")
            conn.commit()
        finally:
            conn.close()
        broken = self.root / "broken.sql"
        broken.write_text("BEGIN IMMEDIATE;\nTHIS IS INVALID;\n", encoding="utf-8")
        with patch.object(store_module, "MIGRATION_PATH", broken):
            with self.assertRaises(CareerError) as caught:
                CareerStore(legacy_path).migrate()
        self.assertEqual(caught.exception.code, ErrorCode.MIGRATION_FAILED)
        conn = sqlite3.connect(legacy_path)
        try:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(
                [row[1] for row in conn.execute("PRAGMA table_info(career_steps)")],
                ["episode_id", "idempotency_key"],
            )
        finally:
            conn.close()

    def test_restart_restores_and_continues(self):
        first = self.service.run_to_completion(
            self.snapshot.episode_id,
            permission=self.permission,
            core_run_id="run:career",
            stop_after_month=24,
        )
        self.assertEqual(first.month, 24)
        restarted = self.build_test_service(CareerStore(self.store.path))
        restored = restarted.resume(self.snapshot.episode_id, permission=self.permission)
        self.assertEqual(restored.state_hash, first.state_hash)
        final = restarted.run_to_completion(
            self.snapshot.episode_id,
            permission=self.permission,
            core_run_id="run:career",
        )
        self.assertEqual(final.month, 48)
        self.assertTrue(final.state["terminated"])

    def test_persisted_replay_matches_after_48_months(self):
        final = self.service.run_to_completion(
            self.snapshot.episode_id,
            permission=self.permission,
            core_run_id="run:career",
        )
        receipt = self.service.replay(
            self.snapshot.episode_id,
            permission=self.permission,
            core_run_id="run:replay",
        )
        self.assertTrue(receipt["hash_match"])
        self.assertEqual(receipt["state_hash"], final.state_hash)
        self.assertFalse(receipt["official_acceptance"])

    def test_service_report_does_not_promote_local_runtime_ids_to_complete_dof(self):
        self.service.run_to_completion(
            self.snapshot.episode_id,
            permission=self.permission,
            core_run_id="run:career",
        )
        report = self.service.build_episode_report(
            self.snapshot.episode_id,
            permission=self.permission,
        )
        chain = report["receipt_chain"]
        self.assertFalse(chain["complete_dof"])
        self.assertTrue(chain["runtime_id_coverage"]["complete"])
        self.assertEqual(chain["runtime_id_coverage"]["count"], 48)
        self.assertIn("verified runtime receipt readbacks", " ".join(chain["production_errors"]))

    def test_service_idempotency_survives_restart(self):
        observation = self.service.observe(self.snapshot.episode_id, permission=self.permission)
        action = ExplainableCareerPolicy().decide(observation)
        first_snapshot, first_receipt = self.service.step(
            self.snapshot.episode_id,
            action,
            permission=self.permission,
            idempotency_key="durable:one",
            core_run_id="run:career",
        )
        restarted = self.build_test_service(CareerStore(self.store.path))
        second_snapshot, second_receipt = restarted.step(
            self.snapshot.episode_id,
            action,
            permission=self.permission,
            idempotency_key="durable:one",
            core_run_id="run:career",
        )
        self.assertEqual(first_receipt, second_receipt)
        self.assertEqual(first_snapshot.state_hash, second_snapshot.state_hash)
        self.assertEqual(len(self.store.steps(self.snapshot.episode_id, workspace_id="workspace-a")), 1)

    def test_concurrent_stale_writers_allow_exactly_one(self):
        def receipt_round_trip(index):
            payload = {"workspace_id": "workspace-a", "round": index}
            envelope = self.authority.sign(payload, "career.core.authority")
            return self.authority.verify(
                envelope["payload"], envelope["proof"],
                purpose="career.core.authority", expected_bindings=payload,
            )["verified"]

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertTrue(all(pool.map(receipt_round_trip, range(64))))

        service_a = self.build_test_service(CareerStore(self.store.path))
        service_b = self.build_test_service(CareerStore(self.store.path))
        obs_a = service_a.observe(self.snapshot.episode_id, permission=self.permission)
        obs_b = service_b.observe(self.snapshot.episode_id, permission=self.permission)
        action_a = ExplainableCareerPolicy().decide(obs_a)
        action_b = ExplainableCareerPolicy().decide(obs_b)
        barrier = threading.Barrier(2)

        def execute(service, action, key):
            barrier.wait(timeout=5)
            try:
                service.step(
                    self.snapshot.episode_id,
                    action,
                    permission=self.permission,
                    idempotency_key=key,
                    core_run_id="run:career",
                )
                return "ok"
            except CareerError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda args: execute(*args), ((service_a, action_a, "race:a"), (service_b, action_b, "race:b"))))
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(results.count(ErrorCode.STATE_CONFLICT), 1)
        self.assertEqual(len(self.store.steps(self.snapshot.episode_id, workspace_id="workspace-a")), 1)

    def test_shared_core_outbox_is_idempotent_and_read_back(self):
        action = ExplainableCareerPolicy().decide(
            self.service.observe(self.snapshot.episode_id, permission=self.permission)
        )
        self.service.step(
            self.snapshot.episode_id,
            action,
            permission=self.permission,
            idempotency_key="outbox:1",
            core_run_id="run:career",
        )
        steps = self.store.steps(self.snapshot.episode_id, workspace_id="workspace-a")
        self.assertEqual(len(self.core.outbox), 1)
        self.assertEqual(steps[0]["core_event_id"], next(iter(self.core.outbox.values())).event_id)

    def test_official_launch_fence_survives_restart_and_prevents_relaunch(self):
        action = ExplainableCareerPolicy().decide(
            self.service.observe(self.snapshot.episode_id, permission=self.permission)
        )
        first, should_launch = self.store.reserve_official_operation(
            episode_id=self.snapshot.episode_id, workspace_id="workspace-a", month=1,
            idempotency_key="official:durable", action_hash=action.action_hash(
                episode_id=self.snapshot.episode_id, month=1
            ), request_hash="d" * 64,
        )
        self.assertTrue(should_launch)
        self.store.update_official_operation(
            episode_id=self.snapshot.episode_id, idempotency_key="official:durable",
            status="uncertain", error_code=ErrorCode.SIMULATOR_TIMEOUT.value,
        )
        restarted = CareerStore(self.store.path)
        second, should_launch = restarted.reserve_official_operation(
            episode_id=self.snapshot.episode_id, workspace_id="workspace-a", month=1,
            idempotency_key="official:durable", action_hash=first["action_hash"],
            request_hash="d" * 64,
        )
        self.assertFalse(should_launch)
        self.assertEqual(second["status"], "uncertain")
        with self.assertRaises(CareerError) as caught:
            restarted.reserve_official_operation(
                episode_id=self.snapshot.episode_id, workspace_id="workspace-a", month=1,
                idempotency_key="official:different", action_hash=first["action_hash"],
                request_hash="d" * 64,
            )
        self.assertEqual(caught.exception.code, ErrorCode.DUPLICATE_CONFLICT)

    def test_shared_outbox_failure_reconciles_durable_intent(self):
        action = ExplainableCareerPolicy().decide(
            self.service.observe(self.snapshot.episode_id, permission=self.permission)
        )
        original = self.core.append_in_transaction
        self.core.append_in_transaction = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("injected Core outage")
        )
        with self.assertRaises(RuntimeError):
            self.service.step(
                self.snapshot.episode_id, action, permission=self.permission,
                idempotency_key="outbox:fault", core_run_id="run:career",
            )
        pending = self.store.steps(self.snapshot.episode_id, workspace_id="workspace-a")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["delivery_status"], "pending")
        self.assertEqual(self.store.episode(self.snapshot.episode_id, workspace_id="workspace-a")["latest_month"], 1)
        self.core.append_in_transaction = original
        self.service.step(
            self.snapshot.episode_id, action, permission=self.permission,
            idempotency_key="outbox:fault", core_run_id="run:career",
        )
        self.assertEqual(len(self.core.outbox), 1)
        self.assertEqual(len(self.store.steps(self.snapshot.episode_id, workspace_id="workspace-a")), 1)
        next_action = ExplainableCareerPolicy().decide(
            self.service.observe(self.snapshot.episode_id, permission=self.permission)
        )
        second, _ = self.service.step(
            self.snapshot.episode_id, next_action, permission=self.permission,
            idempotency_key="outbox:after-recovery", core_run_id="run:career",
        )
        self.assertEqual(second.month, 2)

    def test_crash_after_core_append_reconciles_once_after_restart(self):
        action = ExplainableCareerPolicy().decide(
            self.service.observe(self.snapshot.episode_id, permission=self.permission)
        )
        original = self.store.ensure_step_event

        def append_then_crash(**kwargs):
            row = self.store.step_by_idempotency(
                kwargs["episode_id"], workspace_id=kwargs["workspace_id"],
                idempotency_key=kwargs["idempotency_key"],
            )
            self.core.append_in_transaction(json.loads(row["event_json"]))
            raise RuntimeError("injected crash after Core append before domain bind")

        self.store.ensure_step_event = append_then_crash
        with self.assertRaises(RuntimeError):
            self.service.step(
                self.snapshot.episode_id, action, permission=self.permission,
                idempotency_key="outbox:after-core", core_run_id="run:career",
            )
        self.store.ensure_step_event = original
        pending = self.store.steps(
            self.snapshot.episode_id, workspace_id="workspace-a"
        )[0]
        self.assertEqual(pending["delivery_status"], "pending")
        self.assertEqual(len(self.core.outbox), 1)

        restarted = self.build_test_service(CareerStore(self.store.path))
        reconciled = restarted.reconcile_outbox(permission=self.permission)
        self.assertEqual(len(reconciled), 1)
        rebound = restarted.store.steps(
            self.snapshot.episode_id, workspace_id="workspace-a"
        )[0]
        self.assertEqual(rebound["delivery_status"], "bound")
        self.assertEqual(len(self.core.outbox), 1)
        self.assertEqual(restarted.reconcile_outbox(permission=self.permission), ())

    def test_backup_restore_hash_and_state(self):
        self.service.run_to_completion(
            self.snapshot.episode_id,
            permission=self.permission,
            core_run_id="run:career",
            stop_after_month=3,
        )
        backup = self.service.backup(self.root / "backup.db", permission=self.permission)
        restored = CareerStore.restore_backup(
            backup_path=backup.backup_path,
            target_path=self.root / "restored.db",
            expected_sha256=backup.sha256,
        )
        row = restored.episode(self.snapshot.episode_id, workspace_id="workspace-a")
        self.assertEqual(row["latest_month"], 3)
        self.assertTrue(restored.verify()["ok"])

    def test_restore_rejects_tampered_hash(self):
        backup = self.service.backup(self.root / "backup.db", permission=self.permission)
        with self.assertRaises(CareerError) as caught:
            CareerStore.restore_backup(
                backup_path=backup.backup_path,
                target_path=self.root / "restored.db",
                expected_sha256="0" * 64,
            )
        self.assertEqual(caught.exception.code, ErrorCode.BACKUP_INVALID)

    def test_workspace_isolation_and_permission_denial(self):
        foreign = PermissionContext(
            "workspace-b",
            "identity:foreign",
            frozenset({READ_PERMISSION, RUN_PERMISSION}),
        )
        with self.assertRaises(CareerError) as caught:
            self.service.observe(self.snapshot.episode_id, permission=foreign)
        self.assertEqual(caught.exception.code, ErrorCode.WORKSPACE_MISMATCH)
        read_only = PermissionContext("workspace-a", "identity:reader", frozenset({READ_PERMISSION}))
        with self.assertRaises(CareerError) as caught:
            self.service.resume(self.snapshot.episode_id, permission=read_only)
        self.assertEqual(caught.exception.code, ErrorCode.PERMISSION_DENIED)

    def test_memory_is_proposed_to_core_and_month_status_read_back(self):
        candidate = self.service.propose_memory(
            episode_id=self.snapshot.episode_id,
            permission=self.permission,
            month=0,
            summary="Initial strategy selected",
            source_refs=["run:career", "evaluation:plan"],
        )
        self.assertEqual(candidate["status"], "candidate")
        self.assertEqual(candidate["month"], 0)
        conn = sqlite3.connect(self.store.path)
        try:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
        self.assertNotIn("career_memory_candidates", tables)
        self.assertNotIn("career_outbox", tables)
        with self.assertRaises(ValueError):
            self.service.propose_memory(
                episode_id=self.snapshot.episode_id,
                permission=self.permission,
                month=0,
                summary="Future event",
                source_refs=["future:month48"],
            )

    def test_cost_budget_fails_without_advancing_state(self):
        before = self.store.episode(self.snapshot.episode_id, workspace_id="workspace-a")
        action = ExplainableCareerPolicy().decide(
            self.service.observe(self.snapshot.episode_id, permission=self.permission)
        )
        self.core.read_runtime_receipt = lambda receipt_id, *, run_id, workspace_id, month, **binding: self.authority.sign({
            "receipt_id": receipt_id, "run_id": run_id, "workspace_id": workspace_id,
            "month": month, "status": "completed",
            "model_calls": 1, "cost_usd": 4.0, **binding,
        }, "career.runtime.receipt")
        with self.assertRaises(CareerError) as caught:
            self.service.step(
                self.snapshot.episode_id,
                action,
                permission=self.permission,
                idempotency_key="cost:too-high",
                core_run_id="run:career",
                runtime_receipt_id="runtime:too-high",
            )
        self.assertEqual(caught.exception.code, ErrorCode.COST_BUDGET_EXCEEDED)
        after = self.store.episode(self.snapshot.episode_id, workspace_id="workspace-a")
        self.assertEqual(before["latest_state_hash"], after["latest_state_hash"])
        self.assertEqual(after["latest_month"], 0)


if __name__ == "__main__":
    unittest.main()
