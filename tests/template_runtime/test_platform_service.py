from __future__ import annotations

import copy
import sqlite3
import unittest
from unittest import mock

from template_runtime.contracts import manifest_content_sha256
from template_runtime.platform import (
    PLATFORM_SCHEMA_VERSION,
    TemplatePlatformError,
    TemplatePlatformService,
)
from template_runtime.protocols import PermissionDecision, TemplateErrorCode

from test_contracts import manifest


def profile() -> dict:
    return {
        "schema_version": "product-profile/v1",
        "id": "bdci_2026_research",
        "template_id": "research_lab",
        "name": "BDCI Research",
        "version": "1.0.0",
        "description": "Bounded research competition profile.",
        "configuration": {"external_write": False},
        "budgets": {"model_usd": 3},
        "policies": [],
        "evaluators": [],
        "submission": {"format": "zip"},
    }


def versioned_manifest(version: str) -> dict:
    candidate = manifest()
    candidate["version"] = version
    if version != "1.0.0":
        predecessor = {"1.1.0": "1.0.0", "2.0.0": "1.1.0"}.get(
            version, "1.0.0"
        )
        candidate["migrations"] = [
            {
                **candidate["migrations"][0],
                "id": f"research_lab.migration.{version.replace('.', '_')}",
                "from_version": predecessor,
                "to_version": version,
                "checksum": (version.replace(".", "") * 64)[:64],
            }
        ]
    candidate["integrity"]["content_sha256"] = manifest_content_sha256(candidate)
    return candidate


class PlatformServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.service = TemplatePlatformService(self.conn, mis_version="1.6.0")
        self.service.initialize()
        self.service.register_manifest(versioned_manifest("1.0.0"))
        self.service.register_profile(profile())

    def tearDown(self) -> None:
        self.conn.close()

    def prepare_and_execute(
        self, operation: str, suffix: str, target_version: str | None = None
    ) -> dict:
        prepared = self.service.prepare_lifecycle(
            workspace_id="ws_1",
            template_id="research_lab",
            operation=operation,
            actor_id="agent_1",
            idempotency_key=f"key_{suffix}",
            target_version=target_version,
            profile_id="bdci_2026_research",
            run_id="run_1",
            audit_id="audit_1",
        )
        approved = self.service.record_approval(
            prepared["operation_id"],
            approval_id=f"approval_{suffix}",
            approval_status="approved",
            approved_action_hash=prepared["action_hash"],
        )
        self.assertEqual(approved["status"], "approved")
        return self.service.execute_lifecycle(
            prepared["operation_id"], run_id="run_1", audit_id="audit_1"
        )

    def test_schema_and_registry_are_idempotent_and_fail_closed(self) -> None:
        versions = self.conn.execute(
            "SELECT version FROM template_platform_schema_versions"
        ).fetchall()
        self.assertEqual([row[0] for row in versions], [PLATFORM_SCHEMA_VERSION])
        first = self.service.register_manifest(versioned_manifest("1.0.0"))
        self.assertEqual(first["status"], "validated")
        self.assertEqual(len(self.service.list_packages()), 1)

        conflicting = versioned_manifest("1.0.0")
        conflicting["description"] = "Different bytes under the same identity."
        conflicting["integrity"]["content_sha256"] = manifest_content_sha256(
            conflicting
        )
        with self.assertRaises(TemplatePlatformError) as raised:
            self.service.register_manifest(conflicting)
        self.assertEqual(raised.exception.code, TemplateErrorCode.IDEMPOTENCY_CONFLICT)

        incompatible = versioned_manifest("2.0.0")
        incompatible["min_mis_version"] = "9.0.0"
        incompatible["integrity"]["content_sha256"] = manifest_content_sha256(
            incompatible
        )
        result = self.service.register_manifest(incompatible)
        self.assertEqual(result["status"], "incompatible")

    def test_production_mode_rejects_unsigned_candidate_manifest(self) -> None:
        strict = TemplatePlatformService(
            self.conn, mis_version="1.6.0", allow_unsigned_candidates=False
        )
        with self.assertRaises(TemplatePlatformError) as raised:
            strict.register_manifest(versioned_manifest("1.0.0"))
        self.assertEqual(raised.exception.code, TemplateErrorCode.INVALID_MANIFEST)

    def test_version_resolution_and_registry_disable_archive_are_fail_closed(self) -> None:
        self.service.register_manifest(versioned_manifest("1.1.0"))
        self.service.register_manifest(versioned_manifest("2.0.0"))
        self.assertEqual(
            self.service.resolve_package("research_lab", "^1.0.0")["version"],
            "1.1.0",
        )
        self.service.set_package_status("research_lab", "1.1.0", "disabled")
        self.assertEqual(
            self.service.resolve_package("research_lab", "^1.0.0")["version"],
            "1.0.0",
        )
        archived = self.service.set_package_status(
            "research_lab", "1.1.0", "archived"
        )
        self.assertEqual(archived["status"], "archived")
        self.assertNotIn(
            "1.1.0", [item["version"] for item in self.service.list_packages()]
        )

        self.prepare_and_execute("install", "archive_guard", "1.0.0")
        with self.assertRaises(TemplatePlatformError) as raised:
            self.service.set_package_status("research_lab", "1.0.0", "archived")
        self.assertEqual(raised.exception.code, TemplateErrorCode.INVALID_STATE)

    def test_full_lifecycle_records_receipts_backups_and_readback(self) -> None:
        install = self.prepare_and_execute("install", "install", "1.0.0")
        self.assertEqual(install["final_state"], "installed")
        self.assertEqual(
            self.service.get_installation("ws_1", "research_lab")["state"],
            "installed",
        )
        self.assertEqual(
            self.service.execute_lifecycle(
                install["operation_id"], run_id="run_1", audit_id="audit_1"
            )["receipt_id"],
            install["receipt_id"],
        )

        self.assertEqual(
            self.prepare_and_execute("activate", "activate")["final_state"],
            "active",
        )
        self.assertEqual(
            self.prepare_and_execute("disable", "disable")["final_state"],
            "disabled",
        )

        self.service.register_manifest(versioned_manifest("1.1.0"))
        upgrade = self.prepare_and_execute("upgrade", "upgrade", "1.1.0")
        self.assertEqual(upgrade["final_version"], "1.1.0")
        self.assertIsNotNone(upgrade["backup_id"])
        self.assertEqual(
            upgrade["migration_ids"], ["research_lab.migration.1_1_0"]
        )
        plan = self.service.get_migration_plan(upgrade["operation_id"])
        self.assertEqual(plan["readback_hash"], upgrade["readback_hash"])
        self.assertEqual(plan["receipt_hash"], upgrade["receipt_hash"])
        rollback = self.prepare_and_execute("rollback", "rollback")
        self.assertEqual(rollback["final_version"], "1.0.0")
        self.assertIsNotNone(rollback["backup_id"])

        uninstall = self.prepare_and_execute("uninstall", "uninstall")
        self.assertEqual(uninstall["final_state"], "uninstalled")
        self.assertIsNotNone(uninstall["backup_id"])
        installation = self.service.get_installation("ws_1", "research_lab")
        self.assertEqual(installation["state"], "uninstalled")
        self.assertGreaterEqual(installation["revision"], 6)

        receipt_count = self.conn.execute(
            "SELECT COUNT(*) FROM template_lifecycle_receipts_v1"
        ).fetchone()[0]
        self.assertEqual(receipt_count, 6)
        self.assertGreater(
            self.conn.execute("SELECT COUNT(*) FROM template_outbox_v1").fetchone()[0],
            receipt_count,
        )

    def test_failed_migration_keeps_checksum_backup_and_can_restore_once(self) -> None:
        self.prepare_and_execute("install", "install_restore", "1.0.0")
        self.service.register_manifest(versioned_manifest("1.1.0"))
        preview = self.service.dry_run_migration("ws_1", "research_lab", "1.1.0")
        self.assertEqual(preview["migration_ids"], ["research_lab.migration.1_1_0"])
        prepared = self.service.prepare_lifecycle(
            workspace_id="ws_1",
            template_id="research_lab",
            operation="upgrade",
            actor_id="agent_1",
            idempotency_key="key_failed_upgrade",
            target_version="1.1.0",
            run_id="run_1",
            audit_id="audit_1",
        )
        self.service.record_approval(
            prepared["operation_id"],
            approval_id="approval_failed_upgrade",
            approval_status="approved",
            approved_action_hash=prepared["action_hash"],
        )
        with mock.patch.object(
            self.service, "_apply_operation", side_effect=RuntimeError("fixture failure")
        ):
            with self.assertRaises(TemplatePlatformError) as raised:
                self.service.execute_lifecycle(
                    prepared["operation_id"], run_id="run_1", audit_id="audit_1"
                )
        self.assertEqual(raised.exception.code, TemplateErrorCode.READBACK_FAILED)
        backup_id = self.conn.execute(
            "SELECT backup_id FROM template_migration_backups_v1 WHERE operation_id=?",
            (prepared["operation_id"],),
        ).fetchone()[0]
        backup = self.service.get_migration_backup(backup_id)
        self.assertEqual(backup["snapshot"]["version"], "1.0.0")
        restored = self.service.restore_migration_backup(
            prepared["operation_id"],
            backup_id,
            action_hash=prepared["action_hash"],
            run_id="run_1",
            audit_id="audit_1",
        )
        self.assertTrue(restored["restored"])
        self.assertEqual(restored["readback"]["version"], "1.0.0")
        replay = self.service.restore_migration_backup(
            prepared["operation_id"],
            backup_id,
            action_hash=prepared["action_hash"],
            run_id="run_1",
            audit_id="audit_1",
        )
        self.assertEqual(replay["restore_receipt_id"], restored["restore_receipt_id"])
        self.conn.execute(
            "UPDATE template_migration_restore_receipts_v1 SET readback_hash=? WHERE operation_id=?",
            ("0" * 64, prepared["operation_id"]),
        )
        with self.assertRaises(TemplatePlatformError) as tampered:
            self.service.restore_migration_backup(
                prepared["operation_id"],
                backup_id,
                action_hash=prepared["action_hash"],
                run_id="run_1",
                audit_id="audit_1",
            )
        self.assertEqual(tampered.exception.code, TemplateErrorCode.RECEIPT_INVALID)

    def test_approval_action_hash_and_revision_are_enforced(self) -> None:
        prepared = self.service.prepare_lifecycle(
            workspace_id="ws_1",
            template_id="research_lab",
            operation="install",
            actor_id="agent_1",
            idempotency_key="key_install",
            target_version="1.0.0",
            run_id="run_1",
            audit_id="audit_1",
        )
        with self.assertRaises(TemplatePlatformError) as raised:
            self.service.record_approval(
                prepared["operation_id"],
                approval_id="approval_1",
                approval_status="approved",
                approved_action_hash="0" * 64,
            )
        self.assertEqual(raised.exception.code, TemplateErrorCode.ACTION_HASH_MISMATCH)
        with self.assertRaises(TemplatePlatformError) as raised:
            self.service.execute_lifecycle(
                prepared["operation_id"], run_id="run_1", audit_id="audit_1"
            )
        self.assertEqual(raised.exception.code, TemplateErrorCode.APPROVAL_REQUIRED)

        self.service.record_approval(
            prepared["operation_id"],
            approval_id="approval_1",
            approval_status="approved",
            approved_action_hash=prepared["action_hash"],
        )
        self.conn.execute(
            """INSERT INTO template_installations_v1(
                workspace_id,template_id,publisher,version,state,revision,installed_at,updated_at
            ) VALUES('ws_1','research_lab','agentops-mis','1.0.0','installed',1,'now','now')"""
        )
        self.conn.commit()
        with self.assertRaises(TemplatePlatformError) as raised:
            self.service.execute_lifecycle(
                prepared["operation_id"], run_id="run_1", audit_id="audit_1"
            )
        self.assertEqual(raised.exception.code, TemplateErrorCode.IDEMPOTENCY_CONFLICT)

    def test_outbox_claim_ack_dead_letter_and_replay(self) -> None:
        self.prepare_and_execute("install", "install", "1.0.0")
        claimed = self.service.claim_outbox("consumer_1", limit=1)
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["status"], "claimed")
        self.service.acknowledge_outbox(
            claimed[0]["outbox_id"], "a" * 64, consumer_id="consumer_1"
        )
        self.assertEqual(
            self.service.get_outbox(claimed[0]["outbox_id"])["status"],
            "delivered",
        )

        next_claim = self.service.claim_outbox("consumer_1", limit=1)[0]
        self.service.fail_outbox(
            next_claim["outbox_id"],
            consumer_id="consumer_1",
            retryable=False,
            reason="schema incompatible",
        )
        self.assertEqual(
            self.service.get_outbox(next_claim["outbox_id"])["status"],
            "dead_letter",
        )
        replay = self.service.replay_dead_letter(
            next_claim["outbox_id"], "key_replay_1"
        )
        self.assertEqual(replay["status"], "pending")
        self.assertEqual(replay["event"]["idempotency_key"], "key_replay_1")

    def test_permission_engine_requires_declared_scope_and_approval(self) -> None:
        candidate = manifest()
        self.assertEqual(
            self.service.evaluate_tool_permission(
                candidate,
                tool_id="research_lab.tool.local",
                granted_actions=["research_lab.permission.read"],
            ),
            PermissionDecision.ALLOW,
        )
        self.assertEqual(
            self.service.evaluate_tool_permission(
                candidate,
                tool_id="research_lab.tool.local",
                granted_actions=[],
            ),
            PermissionDecision.DENY,
        )
        external = copy.deepcopy(candidate)
        external["tools"][0].update(
            risk="high", side_effect="external_write", approval="always"
        )
        external["integrity"]["content_sha256"] = manifest_content_sha256(external)
        self.assertEqual(
            self.service.evaluate_tool_permission(
                external,
                tool_id="research_lab.tool.local",
                granted_actions=["research_lab.permission.read"],
            ),
            PermissionDecision.ASK,
        )
        self.assertEqual(
            self.service.evaluate_tool_permission(
                external,
                tool_id="research_lab.tool.local",
                granted_actions=["research_lab.permission.read"],
                approval_id="approval_1",
            ),
            PermissionDecision.ALLOW,
        )

    def test_health_omits_raw_secret_and_prompt_state(self) -> None:
        health = self.service.health()
        self.assertFalse(health["alerts"]["dead_letters"]["triggered"])
        self.assertEqual(health["status"], "ready")
        self.assertFalse(health["canonical"])
        self.assertFalse(health["raw_secrets_or_prompts_stored"])


if __name__ == "__main__":
    unittest.main()
