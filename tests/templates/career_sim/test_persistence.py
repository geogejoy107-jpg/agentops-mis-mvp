from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from templates.career_sim.errors import CareerError, ErrorCode
from templates.career_sim.fixtures import reference_profile
from templates.career_sim.policy import ExplainableCareerPolicy
from templates.career_sim.service import (
    ADMIN_PERMISSION,
    READ_PERMISSION,
    RUN_PERMISSION,
    CareerSimService,
    PermissionContext,
)
from templates.career_sim.store import CareerStore


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = CareerStore(self.root / "career.db")
        self.service = CareerSimService(self.store)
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
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_migration_preview_receipt_and_readback(self):
        self.assertTrue(self.migration.readback_ok)
        self.assertEqual(self.migration.to_version, 1)
        preview = self.store.migration_preview()
        self.assertEqual(preview["from_version"], 1)
        self.assertTrue(preview["dry_run"])
        self.assertTrue(self.store.verify()["ok"])

    def test_restart_restores_and_continues(self):
        first = self.service.run_to_completion(
            self.snapshot.episode_id,
            permission=self.permission,
            core_run_id="run:career",
            stop_after_month=24,
        )
        self.assertEqual(first.month, 24)
        restarted = CareerSimService(CareerStore(self.store.path))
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
        restarted = CareerSimService(CareerStore(self.store.path))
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
        service_a = CareerSimService(CareerStore(self.store.path))
        service_b = CareerSimService(CareerStore(self.store.path))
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

    def test_outbox_is_transactional_and_has_dlq_state(self):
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
        pending = self.store.pending_outbox()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["event_type"], "career_sim.month.completed")
        self.store.mark_outbox(pending[0]["outbox_id"], status="dead_letter")
        self.assertEqual(self.store.pending_outbox(), ())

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

    def test_memory_is_candidate_only_and_requires_core_refs(self):
        candidate = self.store.propose_memory(
            episode_id=self.snapshot.episode_id,
            workspace_id="workspace-a",
            month=0,
            summary="Initial strategy selected",
            source_refs=["run:career", "evidence:plan"],
        )
        self.assertTrue(candidate.startswith("cmc_"))
        conn = sqlite3.connect(self.store.path)
        try:
            status, review_id = conn.execute(
                "SELECT status,core_memory_review_id FROM career_memory_candidates WHERE candidate_id=?",
                (candidate,),
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(status, "candidate")
        self.assertIsNone(review_id)
        with self.assertRaises(ValueError):
            self.store.propose_memory(
                episode_id=self.snapshot.episode_id,
                workspace_id="workspace-a",
                month=0,
                summary="Future event",
                source_refs=["future:month48"],
            )

    def test_cost_budget_fails_without_advancing_state(self):
        before = self.store.episode(self.snapshot.episode_id, workspace_id="workspace-a")
        action = ExplainableCareerPolicy().decide(
            self.service.observe(self.snapshot.episode_id, permission=self.permission)
        )
        with self.assertRaises(CareerError) as caught:
            self.service.step(
                self.snapshot.episode_id,
                action,
                permission=self.permission,
                idempotency_key="cost:too-high",
                core_run_id="run:career",
                model_cost_usd=4.0,
            )
        self.assertEqual(caught.exception.code, ErrorCode.COST_BUDGET_EXCEEDED)
        after = self.store.episode(self.snapshot.episode_id, workspace_id="workspace-a")
        self.assertEqual(before["latest_state_hash"], after["latest_state_hash"])
        self.assertEqual(after["latest_month"], 0)


if __name__ == "__main__":
    unittest.main()
