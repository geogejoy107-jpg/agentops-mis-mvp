from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
EXPORT_PATH = ROOT / "artifacts" / "sample_export_memories.json"
LEGACY_TEXT = (
    "MVP uses mock runtime first; real Claude Code/OpenHands adapters are phase 2."
)
SUPERSEDED_TEXT = "Superseded historical MVP decision: " + LEGACY_TEXT


class SeedTruthContractTests(unittest.TestCase):
    def _isolated_environment(self, temp: Path) -> tuple[dict[str, str], Path]:
        home = temp / "home"
        agentops_home = temp / "agentops-home"
        worker_runtime = temp / "worker-runtime"
        for path in (home, agentops_home, worker_runtime):
            path.mkdir(parents=True)
        database = temp / "agentops.sqlite3"
        env = os.environ.copy()
        env.update(
            {
                "AGENTOPS_DB_PATH": str(database),
                "AGENTOPS_CAREER_DB_PATH": str(temp / "career.sqlite3"),
                "AGENTOPS_HOME": str(agentops_home),
                "AGENTOPS_WORKER_RUNTIME_DIR": str(worker_runtime),
                # Every subprocess must leave tracked sample exports untouched.
                "AGENTOPS_SKIP_SEED_EXPORTS": "1",
                "HOME": str(home),
                "TMPDIR": str(temp),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        )
        return env, database

    def _run(self, env: dict[str, str], *, reset: bool) -> None:
        command = (
            [sys.executable, "-B", "server.py", "--reset"]
            if reset
            else [
                sys.executable,
                "-B",
                "-c",
                "import server; server.seed(reset=False)",
            ]
        )
        completed = subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            0,
            completed.stdout + completed.stderr,
        )

    def _seed_command(self, *, reset: bool) -> list[str]:
        return (
            [sys.executable, "-B", "server.py", "--reset"]
            if reset
            else [
                sys.executable,
                "-B",
                "-c",
                "import server; server.seed(reset=False)",
            ]
        )

    def _assert_complete_seed_population(self, database: Path) -> None:
        expected_minimums = {
            "users": 4,
            "agents": 5,
            "tasks": 10,
            "runs": 30,
            "memories": 10,
        }
        with closing(sqlite3.connect(database)) as conn:
            observed = {
                table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in expected_minimums
            }
        self.assertEqual(
            {table: count >= expected_minimums[table] for table, count in observed.items()},
            {table: True for table in expected_minimums},
            observed,
        )

    def _memory(self, database: Path) -> dict[str, object]:
        with closing(sqlite3.connect(database)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT memory_id, workspace_id, scope, memory_type,
                          canonical_text, source_type, source_ref, project_id,
                          task_id, agent_id, review_status, owner_user_id,
                          supersedes_memory_id, confidence, ttl_review_due_at,
                          access_tags, updated_at
                   FROM memories
                   WHERE memory_id='mem_seed_02'
                      OR (
                          source_type='meeting'
                          AND source_ref='mtg://planning/001'
                          AND task_id='tsk_prd'
                          AND memory_type='decision'
                      )
                      OR instr(canonical_text, ?) > 0""",
                (LEGACY_TEXT,),
            ).fetchall()
        self.assertEqual(len(rows), 1, [dict(row) for row in rows])
        return dict(rows[0])

    def _assert_canonical_superseded_row(self, row: dict[str, object]) -> None:
        self.assertEqual(row["memory_id"], "mem_seed_02")
        self.assertEqual(row["workspace_id"], "local-demo")
        self.assertEqual(row["scope"], "project")
        self.assertEqual(row["memory_type"], "decision")
        self.assertEqual(row["canonical_text"], SUPERSEDED_TEXT)
        self.assertEqual(row["source_type"], "meeting")
        self.assertEqual(row["source_ref"], "mtg://planning/001")
        self.assertEqual(row["project_id"], "proj_mvp")
        self.assertEqual(row["task_id"], "tsk_prd")
        self.assertEqual(row["agent_id"], "agt_cos")
        self.assertEqual(row["review_status"], "superseded")
        self.assertEqual(row["owner_user_id"], "usr_founder")
        self.assertIsNone(row["supersedes_memory_id"])

    def _upgrade_audit_count(self, database: Path) -> int:
        with closing(sqlite3.connect(database)) as conn:
            return int(
                conn.execute(
                    """SELECT COUNT(*) FROM audit_logs
                       WHERE actor_type='system'
                         AND actor_id='seed-truth-upgrade'
                         AND action='seed.memory_truth_superseded'
                         AND entity_type='memories'
                         AND entity_id='mem_seed_02'"""
                ).fetchone()[0]
            )

    def _assert_upgrade_audit_integrity(self, database: Path) -> None:
        with closing(sqlite3.connect(database)) as conn:
            conn.row_factory = sqlite3.Row
            audit_row = conn.execute(
                """SELECT before_hash, after_hash, metadata_json,
                          tamper_chain_hash
                   FROM audit_logs
                   WHERE actor_type='system'
                     AND actor_id='seed-truth-upgrade'
                     AND action='seed.memory_truth_superseded'
                     AND entity_type='memories'
                     AND entity_id='mem_seed_02'"""
            ).fetchone()
            chain_head = conn.execute(
                "SELECT head_hash FROM audit_chain_state WHERE singleton_id=1"
            ).fetchone()[0]
        self.assertIsNotNone(audit_row)
        for field in ("before_hash", "after_hash", "tamper_chain_hash"):
            self.assertRegex(str(audit_row[field]), r"^[0-9a-f]{64}$")
        self.assertNotEqual(audit_row["before_hash"], audit_row["after_hash"])
        self.assertEqual(chain_head, audit_row["tamper_chain_hash"])
        metadata = json.loads(audit_row["metadata_json"])
        self.assertEqual(metadata["migration_id"], "seed_mem_seed_02_truth_v1")
        self.assertIs(metadata["exact_legacy_seed_only"], True)
        self.assertIs(metadata["raw_memory_text_omitted"], True)
        self.assertNotIn(LEGACY_TEXT, json.dumps(dict(audit_row), ensure_ascii=False))

    def test_fresh_reset_seeds_superseded_history(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentops-seed-fresh-") as raw:
            env, database = self._isolated_environment(Path(raw))
            export_hash = hashlib.sha256(EXPORT_PATH.read_bytes()).hexdigest()
            for _ in range(2):
                self._run(env, reset=True)
                self._assert_canonical_superseded_row(self._memory(database))
                self.assertEqual(self._upgrade_audit_count(database), 0)
                self.assertEqual(
                    hashlib.sha256(EXPORT_PATH.read_bytes()).hexdigest(),
                    export_hash,
                )

    def test_tracked_sample_export_matches_seed_truth(self) -> None:
        exported = json.loads(EXPORT_PATH.read_text(encoding="utf-8"))
        rows = [
            row
            for row in exported
            if row.get("memory_id") == "mem_seed_02"
            or (
                row.get("source_type") == "meeting"
                and row.get("source_ref") == "mtg://planning/001"
                and row.get("task_id") == "tsk_prd"
                and row.get("memory_type") == "decision"
            )
            or LEGACY_TEXT in str(row.get("canonical_text") or "")
        ]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(
            sum(row.get("review_status") == "approved" for row in rows),
            0,
            rows,
        )
        row = rows[0]
        self.assertEqual(row["canonical_text"], SUPERSEDED_TEXT)
        self.assertEqual(row["review_status"], "superseded")
        self.assertEqual(row["scope"], "project")
        self.assertEqual(row["memory_type"], "decision")
        self.assertEqual(row["source_type"], "meeting")
        self.assertEqual(row["source_ref"], "mtg://planning/001")
        self.assertEqual(row["project_id"], "proj_mvp")
        self.assertEqual(row["task_id"], "tsk_prd")
        self.assertEqual(row["agent_id"], "agt_cos")

    def test_legacy_row_is_upgraded_once_before_existing_seed_early_return(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentops-seed-upgrade-") as raw:
            env, database = self._isolated_environment(Path(raw))
            self._run(env, reset=True)
            with closing(sqlite3.connect(database)) as conn:
                conn.execute(
                    """UPDATE memories
                       SET canonical_text=?, review_status='approved',
                           updated_at='legacy-update-marker'
                       WHERE memory_id='mem_seed_02'""",
                    (LEGACY_TEXT,),
                )
                conn.commit()

            self._run(env, reset=False)
            upgraded = self._memory(database)
            self._assert_canonical_superseded_row(upgraded)
            self.assertNotEqual(upgraded["updated_at"], "legacy-update-marker")
            self.assertEqual(self._upgrade_audit_count(database), 1)
            self._assert_upgrade_audit_integrity(database)

            self._run(env, reset=False)
            self.assertEqual(self._memory(database), upgraded)
            self.assertEqual(self._upgrade_audit_count(database), 1)

    def test_legacy_upgrade_rolls_back_when_audit_insert_fails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentops-seed-rollback-") as raw:
            env, database = self._isolated_environment(Path(raw))
            self._run(env, reset=True)
            with closing(sqlite3.connect(database)) as conn:
                conn.execute(
                    """UPDATE memories
                       SET canonical_text=?, review_status='approved',
                           updated_at='legacy-rollback-marker'
                       WHERE memory_id='mem_seed_02'""",
                    (LEGACY_TEXT,),
                )
                conn.execute(
                    """CREATE TRIGGER reject_seed_truth_upgrade_audit
                       BEFORE INSERT ON audit_logs
                       WHEN NEW.action='seed.memory_truth_superseded'
                       BEGIN
                         SELECT RAISE(ABORT, 'injected seed truth audit failure');
                       END"""
                )
                conn.commit()

            completed = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    "import server; server.seed(reset=False)",
                ],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=120,
                check=False,
            )
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn(
                "injected seed truth audit failure",
                completed.stdout + completed.stderr,
            )
            rolled_back = self._memory(database)
            self.assertEqual(rolled_back["canonical_text"], LEGACY_TEXT)
            self.assertEqual(rolled_back["review_status"], "approved")
            self.assertEqual(rolled_back["updated_at"], "legacy-rollback-marker")
            self.assertEqual(self._upgrade_audit_count(database), 0)

            with closing(sqlite3.connect(database)) as conn:
                conn.execute("DROP TRIGGER reject_seed_truth_upgrade_audit")
                conn.commit()

            self._run(env, reset=False)
            upgraded = self._memory(database)
            self._assert_canonical_superseded_row(upgraded)
            self.assertEqual(self._upgrade_audit_count(database), 1)
            self._run(env, reset=False)
            self.assertEqual(self._memory(database), upgraded)
            self.assertEqual(self._upgrade_audit_count(database), 1)

    def test_modified_or_custom_legacy_rows_are_not_clobbered(self) -> None:
        variants = (
            {
                "canonical_text": "Operator-authored runtime decision.",
                "source_ref": "mtg://planning/001",
            },
            {
                "canonical_text": LEGACY_TEXT,
                "source_ref": "mtg://planning/custom",
            },
        )
        for index, variant in enumerate(variants):
            with self.subTest(variant=variant):
                with tempfile.TemporaryDirectory(
                    prefix=f"agentops-seed-no-clobber-{index}-"
                ) as raw:
                    env, database = self._isolated_environment(Path(raw))
                    self._run(env, reset=True)
                    with closing(sqlite3.connect(database)) as conn:
                        conn.execute(
                            """UPDATE memories
                               SET canonical_text=?, source_ref=?,
                                   review_status='approved',
                                   updated_at='custom-update-marker'
                               WHERE memory_id='mem_seed_02'""",
                            (variant["canonical_text"], variant["source_ref"]),
                        )
                        conn.commit()

                    before = self._memory(database)
                    audit_count_before = self._upgrade_audit_count(database)
                    self._run(env, reset=False)
                    self.assertEqual(self._memory(database), before)
                    self.assertEqual(
                        self._upgrade_audit_count(database),
                        audit_count_before,
                    )

    def test_review_metadata_is_preserved_while_legacy_claim_is_superseded(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentops-seed-metadata-") as raw:
            env, database = self._isolated_environment(Path(raw))
            self._run(env, reset=True)
            with closing(sqlite3.connect(database)) as conn:
                conn.execute(
                    """UPDATE memories
                       SET canonical_text=?, review_status='approved',
                           confidence=0.123,
                           ttl_review_due_at='2099-12-31T00:00:00+00:00',
                           access_tags='["operator-authored"]',
                           updated_at='operator-metadata-marker'
                       WHERE memory_id='mem_seed_02'""",
                    (LEGACY_TEXT,),
                )
                conn.commit()

            self._run(env, reset=False)
            upgraded = self._memory(database)
            self._assert_canonical_superseded_row(upgraded)
            self.assertEqual(upgraded["confidence"], 0.123)
            self.assertEqual(
                upgraded["ttl_review_due_at"],
                "2099-12-31T00:00:00+00:00",
            )
            self.assertEqual(upgraded["access_tags"], '["operator-authored"]')
            self.assertEqual(self._upgrade_audit_count(database), 1)
            self._assert_upgrade_audit_integrity(database)

    def test_fresh_population_rolls_back_as_one_unit_and_retry_succeeds(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentops-seed-atomic-") as raw:
            env, database = self._isolated_environment(Path(raw))
            initialized = subprocess.run(
                [sys.executable, "-B", "-c", "import server; server.init_schema()"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=120,
                check=False,
            )
            self.assertEqual(
                initialized.returncode,
                0,
                initialized.stdout + initialized.stderr,
            )
            with closing(sqlite3.connect(database)) as conn:
                conn.execute(
                    """CREATE TRIGGER reject_seed_task_insert
                       BEFORE INSERT ON tasks
                       BEGIN
                         SELECT RAISE(ABORT, 'injected seed population failure');
                       END"""
                )
                conn.commit()

            failed = subprocess.run(
                self._seed_command(reset=False),
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=120,
                check=False,
            )
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn(
                "injected seed population failure",
                failed.stdout + failed.stderr,
            )
            with closing(sqlite3.connect(database)) as conn:
                for table in ("users", "agents", "tasks", "memories"):
                    self.assertEqual(
                        int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]),
                        0,
                        table,
                    )
                conn.execute("DROP TRIGGER reject_seed_task_insert")
                conn.commit()

            self._run(env, reset=False)
            self._assert_complete_seed_population(database)
            self._assert_canonical_superseded_row(self._memory(database))

    def test_duplicate_exact_legacy_truth_fails_closed_without_partial_upgrade(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentops-seed-duplicate-") as raw:
            env, database = self._isolated_environment(Path(raw))
            self._run(env, reset=True)
            with closing(sqlite3.connect(database)) as conn:
                conn.execute(
                    """UPDATE memories
                       SET canonical_text=?, review_status='approved'
                       WHERE memory_id='mem_seed_02'""",
                    (LEGACY_TEXT,),
                )
                conn.execute(
                    """INSERT INTO memories(
                           memory_id,workspace_id,scope,memory_type,canonical_text,
                           source_type,source_ref,project_id,task_id,agent_id,
                           confidence,review_status,owner_user_id,ttl_review_due_at,
                           supersedes_memory_id,access_tags,created_at,updated_at
                       )
                       SELECT 'mem_duplicate_legacy',workspace_id,scope,memory_type,
                              canonical_text,source_type,source_ref,project_id,task_id,
                              agent_id,confidence,review_status,owner_user_id,
                              ttl_review_due_at,supersedes_memory_id,access_tags,
                              created_at,updated_at
                       FROM memories WHERE memory_id='mem_seed_02'"""
                )
                conn.commit()

            failed = subprocess.run(
                self._seed_command(reset=False),
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=120,
                check=False,
            )
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn(
                "seed_memory_truth_duplicate_conflict",
                failed.stdout + failed.stderr,
            )
            with closing(sqlite3.connect(database)) as conn:
                rows = conn.execute(
                    """SELECT memory_id, canonical_text, review_status
                       FROM memories
                       WHERE memory_id IN ('mem_seed_02','mem_duplicate_legacy')
                       ORDER BY memory_id"""
                ).fetchall()
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(row[1] == LEGACY_TEXT for row in rows), rows)
            self.assertTrue(all(row[2] == "approved" for row in rows), rows)
            self.assertEqual(self._upgrade_audit_count(database), 0)

    def test_upgrade_readback_mismatch_rolls_back_without_audit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentops-seed-readback-") as raw:
            env, database = self._isolated_environment(Path(raw))
            self._run(env, reset=True)
            with closing(sqlite3.connect(database)) as conn:
                conn.execute(
                    """UPDATE memories
                       SET canonical_text=?, review_status='approved',
                           updated_at='legacy-readback-marker'
                       WHERE memory_id='mem_seed_02'""",
                    (LEGACY_TEXT,),
                )
                conn.execute(
                    f"""CREATE TRIGGER revert_seed_truth_upgrade
                        AFTER UPDATE ON memories
                        WHEN NEW.memory_id='mem_seed_02'
                         AND NEW.review_status='superseded'
                        BEGIN
                          UPDATE memories
                          SET canonical_text={json.dumps(LEGACY_TEXT)},
                              review_status='approved',
                              updated_at='legacy-readback-marker'
                          WHERE memory_id='mem_seed_02';
                        END"""
                )
                conn.commit()

            failed = subprocess.run(
                self._seed_command(reset=False),
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=120,
                check=False,
            )
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn(
                "seed_memory_truth_upgrade_readback_mismatch",
                failed.stdout + failed.stderr,
            )
            row = self._memory(database)
            self.assertEqual(row["canonical_text"], LEGACY_TEXT)
            self.assertEqual(row["review_status"], "approved")
            self.assertEqual(row["updated_at"], "legacy-readback-marker")
            self.assertEqual(self._upgrade_audit_count(database), 0)

    def test_concurrent_reset_is_serialized_and_leaves_complete_database(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentops-seed-reset-lock-") as raw:
            env, database = self._isolated_environment(Path(raw))
            processes = [
                subprocess.Popen(
                    self._seed_command(reset=True),
                    cwd=ROOT,
                    env=env,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                for _ in range(2)
            ]
            results = [process.communicate(timeout=120) for process in processes]
            for process, (stdout, stderr) in zip(processes, results):
                self.assertEqual(process.returncode, 0, stdout + stderr)
            self._assert_complete_seed_population(database)
            self._assert_canonical_superseded_row(self._memory(database))

    def test_concurrent_first_seed_is_serialized_and_idempotent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentops-seed-first-lock-") as raw:
            env, database = self._isolated_environment(Path(raw))
            processes = [
                subprocess.Popen(
                    self._seed_command(reset=False),
                    cwd=ROOT,
                    env=env,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                for _ in range(2)
            ]
            results = [process.communicate(timeout=120) for process in processes]
            for process, (stdout, stderr) in zip(processes, results):
                self.assertEqual(process.returncode, 0, stdout + stderr)
            self._assert_complete_seed_population(database)
            self._assert_canonical_superseded_row(self._memory(database))


if __name__ == "__main__":
    unittest.main()
