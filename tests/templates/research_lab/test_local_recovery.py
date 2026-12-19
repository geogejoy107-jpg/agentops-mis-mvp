from __future__ import annotations

import os
import unittest

from templates.research_lab.contracts import CoreRefs, ResearchError
from templates.research_lab.executors import local_process_identity
from templates.research_lab.local_recovery import LocalExecutionRecoveryCoordinator


REFS = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")


class FakeRecoveryAuthority:
    def __init__(self, candidates):
        self.candidates = tuple(candidates)
        self.calls = []

    def list_expired_local_executions(self, *, limit=100):
        self.calls.append(("list", limit))
        return self.candidates[:limit]

    def quarantine_expired_local_spawn(self, **kwargs):
        self.calls.append(("quarantine", kwargs))
        return {
            "state": "failed", "version": kwargs["expected_version"] + 1,
            "recovery_observation": {
                "observation_id": "local_recovery_quarantined",
            },
        }

    def reclaim_local_execution_owner(self, **kwargs):
        self.calls.append(("reclaim", kwargs))
        return {
            "state": "running", "version": kwargs["expected_version"] + 1,
            "recovery_observation": {"observation_id": "local_recovery_owner"},
        }

    def reclaim_expired_local_spawn_owner(self, **kwargs):
        self.calls.append(("reclaim_spawn", kwargs))
        return {"state": "spawn_pending", "version": kwargs["expected_version"] + 1}

    def reclaim_and_bind_expired_local_spawn_target(self, **kwargs):
        self.calls.append(("reclaim_bind_target", kwargs))
        return {
            "state": "running", "version": kwargs["expected_version"] + 2,
            "recovery_observation": {"observation_id": "local_recovery_target"},
        }

    def bind_local_process_identity(self, **kwargs):
        self.calls.append(("bind_target", kwargs))
        return {"state": "running", "version": kwargs["expected_version"] + 1}

    def record_local_recovery_observation(self, **kwargs):
        self.calls.append(("observe", kwargs))
        return {"observation_id": "local_recovery_test"}


class ConflictRecoveryAuthority(FakeRecoveryAuthority):
    def quarantine_expired_local_spawn(self, **kwargs):
        if kwargs["execution_id"] == "local_exec_conflict":
            raise ResearchError("research.local_execution_quarantine_conflict", "lost CAS")
        return super().quarantine_expired_local_spawn(**kwargs)


def execution(**changes):
    return {
        **{field: getattr(REFS, field) for field in REFS.__dataclass_fields__},
        "execution_id": "local_exec_1", "version": 4,
        "state": "spawn_pending", "launcher_release_requested_at": None,
        "launcher_identity": None, "identity": None,
        **changes,
    }


class LocalRecoveryTests(unittest.TestCase):
    def test_pre_release_expiry_quarantines_without_process_probe(self):
        authority = FakeRecoveryAuthority([execution()])
        coordinator = LocalExecutionRecoveryCoordinator(
            authority, identity_probe=lambda _pid: self.fail("must not probe"),
        )
        result = coordinator.reconcile_startup()
        self.assertEqual((result["quarantined"], result["processes_started"]), (1, 0))
        self.assertEqual([call[0] for call in authority.calls], ["list", "quarantine"])

    def test_exact_live_target_is_reclaimed_without_relaunch(self):
        identity = local_process_identity(os.getpid())
        authority = FakeRecoveryAuthority([execution(
            state="running", version=8,
            launcher_release_requested_at="2026-08-12T00:00:00Z",
            identity={**identity.public_snapshot(), "ppid": identity.ppid + 1},
        )])
        result = LocalExecutionRecoveryCoordinator(authority).reconcile_startup()
        self.assertEqual(
            (result["identity_reclaimed"], result["processes_started"]), (1, 0),
        )
        self.assertIn("reclaim", [call[0] for call in authority.calls])

    def test_post_release_missing_target_remains_open(self):
        launcher = local_process_identity(os.getpid()).public_snapshot()
        authority = FakeRecoveryAuthority([execution(
            launcher_release_requested_at="2026-08-12T00:00:00Z",
            launcher_identity=launcher,
        )])
        result = LocalExecutionRecoveryCoordinator(authority).reconcile_startup()
        self.assertEqual((result["deferred"], result["signals_sent"]), (1, 0))
        self.assertNotIn("quarantine", [call[0] for call in authority.calls])
        self.assertNotIn("reclaim", [call[0] for call in authority.calls])

    def test_post_release_exec_target_is_bound_without_relaunch(self):
        target = local_process_identity(os.getpid())
        launcher = {
            **target.public_snapshot(),
            "argv_hash": "a" * 64,
            "argv_tail_hash": "b" * 64,
            "executable_sha256": "c" * 64,
        }
        authority = FakeRecoveryAuthority([execution(
            launcher_release_requested_at="2026-08-12T00:00:00Z",
            launcher_identity=launcher,
            spec={
                "argv_hash": target.argv_hash,
                "runtime_argv_hash": target.argv_hash,
                "argv_tail_hash": target.argv_tail_hash,
                "executable_sha256": target.executable_sha256,
                "executable_path": target.executable_path,
                "executable_device": target.executable_device,
                "executable_inode": target.executable_inode,
            },
        )])
        result = LocalExecutionRecoveryCoordinator(authority).reconcile_startup()
        self.assertEqual(
            (result["identity_reclaimed"], result["processes_started"]), (1, 0),
        )
        self.assertEqual(
            [call[0] for call in authority.calls],
            ["list", "reclaim_bind_target"],
        )

    def test_identity_probe_failure_is_not_treated_as_absence(self):
        identity = local_process_identity(os.getpid()).public_snapshot()
        authority = FakeRecoveryAuthority([execution(
            state="running", launcher_release_requested_at="2026-08-12T00:00:00Z",
            identity=identity,
        )])

        def unavailable(_pid):
            raise ResearchError("research.process_identity_unavailable", "unavailable")

        result = LocalExecutionRecoveryCoordinator(
            authority, identity_probe=unavailable,
        ).reconcile_startup()
        self.assertEqual(result["results"][0]["probe_outcome"], "unavailable")
        self.assertEqual(result["deferred"], 1)

    def test_live_target_disappearing_before_claim_does_not_reclaim(self):
        identity = local_process_identity(os.getpid())
        authority = FakeRecoveryAuthority([execution(
            state="running", version=8,
            launcher_release_requested_at="2026-08-12T00:00:00Z",
            identity=identity.public_snapshot(),
        )])
        probes = iter((identity, ResearchError(
            "research.process_identity_unavailable", "identity changed",
        )))

        def changing_probe(_pid):
            result = next(probes)
            if isinstance(result, Exception):
                raise result
            return result

        result = LocalExecutionRecoveryCoordinator(
            authority, identity_probe=changing_probe,
        ).reconcile_startup()
        self.assertEqual(result["deferred"], 1)
        self.assertEqual(
            result["results"][0]["detail_code"],
            "pre_claim_identity_changed",
        )
        self.assertEqual(
            [call[0] for call in authority.calls], ["list", "observe"],
        )

    def test_released_target_changing_before_bind_does_not_reclaim(self):
        target = local_process_identity(os.getpid())
        launcher = {
            **target.public_snapshot(),
            "argv_hash": "a" * 64,
            "argv_tail_hash": "b" * 64,
            "executable_sha256": "c" * 64,
        }
        authority = FakeRecoveryAuthority([execution(
            launcher_release_requested_at="2026-08-12T00:00:00Z",
            launcher_identity=launcher,
            spec={
                "argv_hash": target.argv_hash,
                "runtime_argv_hash": target.argv_hash,
                "argv_tail_hash": target.argv_tail_hash,
                "executable_sha256": target.executable_sha256,
                "executable_path": target.executable_path,
                "executable_device": target.executable_device,
                "executable_inode": target.executable_inode,
            },
        )])
        probes = iter((target, ResearchError(
            "research.process_identity_unavailable", "identity changed",
        )))

        def changing_probe(_pid):
            result = next(probes)
            if isinstance(result, Exception):
                raise result
            return result

        result = LocalExecutionRecoveryCoordinator(
            authority, identity_probe=changing_probe,
        ).reconcile_startup()
        self.assertEqual(result["deferred"], 1)
        self.assertEqual(
            result["results"][0]["detail_code"],
            "pre_claim_identity_changed",
        )
        self.assertEqual(
            [call[0] for call in authority.calls], ["list", "observe"],
        )

    def test_one_candidate_conflict_does_not_stop_the_batch(self):
        first = execution(execution_id="local_exec_conflict")
        second = execution(execution_id="local_exec_2")
        authority = ConflictRecoveryAuthority([first, second])
        result = LocalExecutionRecoveryCoordinator(authority).reconcile_startup()
        self.assertEqual((result["scanned"], result["quarantined"]), (2, 1))
        self.assertEqual(result["deferred"], 1)


if __name__ == "__main__":
    unittest.main()
