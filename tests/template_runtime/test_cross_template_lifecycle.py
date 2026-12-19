from __future__ import annotations

import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from template_runtime.contracts import manifest_content_sha256
from template_runtime.platform import TemplatePlatformService


ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_IDS = ("research_lab", "career_sim", "quant_research")


def load_manifest(template_id: str) -> dict:
    return json.loads(
        (ROOT / "templates" / template_id / "manifest.json").read_text(
            encoding="utf-8"
        )
    )


def research_upgrade_manifest() -> dict:
    candidate = copy.deepcopy(load_manifest("research_lab"))
    candidate["version"] = "1.1.0"
    candidate["migrations"] = [
        {
            **candidate["migrations"][0],
            "id": "research_lab.migration.production_1_1_0",
            "version": "1.1.0",
            "from_version": "1.0.0",
            "to_version": "1.1.0",
            "checksum": "e" * 64,
        }
    ]
    candidate["integrity"]["content_sha256"] = manifest_content_sha256(candidate)
    return candidate


class CrossTemplateLifecycleTests(unittest.TestCase):
    @staticmethod
    def execute(
        service: TemplatePlatformService,
        template_id: str,
        operation: str,
        suffix: str,
        target_version: str | None = None,
    ) -> dict:
        prepared = service.prepare_lifecycle(
            workspace_id="workspace-production-gate",
            template_id=template_id,
            operation=operation,
            actor_id="release-verifier",
            idempotency_key=f"{template_id}:{suffix}",
            target_version=target_version,
            run_id="run-production-gate",
            audit_id="audit-production-gate",
        )
        service.record_approval(
            prepared["operation_id"],
            approval_id=f"approval:{template_id}:{suffix}",
            approval_status="approved",
            approved_action_hash=prepared["action_hash"],
        )
        return service.execute_lifecycle(
            prepared["operation_id"],
            run_id="run-production-gate",
            audit_id="audit-production-gate",
        )

    def test_three_real_manifests_remain_isolated_across_lifecycle_and_restart(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "template-platform.sqlite3"
            connection = sqlite3.connect(database)
            service = TemplatePlatformService(connection, mis_version="1.6.0")
            service.initialize()

            for template_id in TEMPLATE_IDS:
                registered = service.register_manifest(load_manifest(template_id))
                self.assertEqual(registered["status"], "validated")
                installed = self.execute(
                    service, template_id, "install", "install", "1.0.0"
                )
                self.assertEqual(installed["final_state"], "installed")
                activated = self.execute(service, template_id, "activate", "activate")
                self.assertEqual(activated["final_state"], "active")

            installations = {
                item["template_id"]: item
                for item in service.list_installations("workspace-production-gate")
            }
            self.assertEqual(set(installations), set(TEMPLATE_IDS))
            self.assertEqual(
                {item["state"] for item in installations.values()}, {"active"}
            )

            service.register_manifest(research_upgrade_manifest())
            upgraded = self.execute(
                service, "research_lab", "upgrade", "upgrade", "1.1.0"
            )
            self.assertEqual(upgraded["final_version"], "1.1.0")
            self.assertIsNotNone(upgraded["backup_id"])
            self.assertEqual(
                service.get_installation(
                    "workspace-production-gate", "career_sim"
                )["state"],
                "active",
            )
            self.assertEqual(
                service.get_installation(
                    "workspace-production-gate", "quant_research"
                )["state"],
                "active",
            )

            rolled_back = self.execute(
                service, "research_lab", "rollback", "rollback"
            )
            self.assertEqual(rolled_back["final_version"], "1.0.0")
            disabled = self.execute(service, "career_sim", "disable", "disable")
            self.assertEqual(disabled["final_state"], "disabled")
            uninstalled = self.execute(
                service, "quant_research", "uninstall", "uninstall"
            )
            self.assertEqual(uninstalled["final_state"], "uninstalled")

            receipt_templates = {
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT template_id FROM template_lifecycle_receipts_v1"
                )
            }
            event_templates = {
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT template_id FROM template_outbox_v1"
                )
            }
            self.assertEqual(receipt_templates, set(TEMPLATE_IDS))
            self.assertEqual(event_templates, set(TEMPLATE_IDS))
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM template_lifecycle_receipts_v1"
                ).fetchone()[0],
                10,
            )
            connection.close()

            restarted_connection = sqlite3.connect(database)
            restarted = TemplatePlatformService(
                restarted_connection, mis_version="1.6.0"
            )
            restarted.initialize()
            restarted_states = {
                item["template_id"]: (item["state"], item["version"])
                for item in restarted.list_installations("workspace-production-gate")
            }
            self.assertEqual(restarted_states["research_lab"], ("active", "1.0.0"))
            self.assertEqual(restarted_states["career_sim"], ("disabled", "1.0.0"))
            self.assertEqual(
                restarted_states["quant_research"], ("uninstalled", "1.0.0")
            )
            claimed = restarted.claim_outbox(
                "cross-template-release-verifier", limit=100
            )
            self.assertGreaterEqual(len(claimed), 10)
            for item in claimed:
                self.assertEqual(item["event"]["template_id"], item["template_id"])
                self.assertTrue(
                    item["event_type"].startswith(f"{item['template_id']}.")
                )
            restarted_connection.close()


if __name__ == "__main__":
    unittest.main()
