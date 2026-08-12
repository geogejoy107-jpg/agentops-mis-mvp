from __future__ import annotations

import unittest

from template_runtime.contracts import canonical_json_sha256
from template_runtime.sdk import (
    TemplateEntrypointRegistry,
    TemplateSDK,
    TemplateSDKRegistrationError,
)

from test_contracts import manifest


class TemplateSDKTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = manifest()
        self.sdk = TemplateSDK(self.manifest)

    def test_registers_manifest_bound_extensions(self) -> None:
        for kind, field, method in (
            ("workflow", "workflows", self.sdk.register_workflow),
            ("agent_team", "agents", self.sdk.register_agent_team),
            ("skill", "skills", self.sdk.register_skill),
            ("tool", "tools", self.sdk.register_tool),
            ("policy", "policies", self.sdk.register_policy),
            ("evaluator", "evaluators", self.sdk.register_evaluator),
            ("ui_extension", "ui_extensions", self.sdk.register_ui_extension),
            ("report", "reports", self.sdk.register_report),
            ("api_route", "api_routes", self.sdk.register_api_route),
            ("cli_command", "cli_commands", self.sdk.register_cli_command),
            ("fixture", "fixtures", self.sdk.register_fixture),
            ("testing_hook", "testing_hooks", self.sdk.register_testing_hook),
            ("exporter", "exports", self.sdk.register_exporter),
        ):
            with self.subTest(kind=kind):
                method(self.manifest[field][0])
        self.sdk.register_domain_repository(self.manifest["domain_objects"][0])
        self.sdk.register_memory_policy(
            {
                "id": "research_lab.memory_policy.default",
                "candidate_only": True,
                "shared_memory": "deny_by_default",
            }
        )
        snapshot = self.sdk.snapshot()
        self.assertEqual(snapshot["contract_version"], "template-sdk/v1")
        self.assertFalse(snapshot["mis_core_authority_duplicated"])
        self.assertEqual(len(snapshot["registrations"]), 15)

    def test_rejects_cross_namespace_duplicate_and_entrypoint_drift(self) -> None:
        declaration = dict(self.manifest["workflows"][0])
        self.sdk.register_workflow(declaration)
        with self.assertRaisesRegex(TemplateSDKRegistrationError, "duplicate"):
            self.sdk.register_workflow(declaration)

        foreign = dict(declaration, id="career_sim.workflow.default")
        with self.assertRaisesRegex(TemplateSDKRegistrationError, "namespaced"):
            TemplateSDK(self.manifest).register_workflow(foreign)

        drift = dict(declaration, entrypoint="research_lab.other:run")
        with self.assertRaisesRegex(TemplateSDKRegistrationError, "entrypoint"):
            TemplateSDK(self.manifest).register_workflow(drift)

    def test_rejects_mis_core_reference_as_domain_repository(self) -> None:
        with self.assertRaises(TemplateSDKRegistrationError):
            self.sdk.register_domain_repository(self.manifest["domain_objects"][1])

    def test_memory_policy_is_candidate_only_and_isolated(self) -> None:
        with self.assertRaisesRegex(TemplateSDKRegistrationError, "candidate_only"):
            self.sdk.register_memory_policy(
                {
                    "id": "research_lab.memory_policy.bad",
                    "candidate_only": False,
                    "shared_memory": "deny_by_default",
                }
            )

    def test_startup_allowlist_mounts_without_dynamic_import_and_executes_bound_migration(self) -> None:
        registry = TemplateEntrypointRegistry()
        mounted: list[str] = []
        fields = {
            "workflows", "agents", "skills", "tools", "policies", "evaluators",
            "ui_extensions", "reports", "api_routes", "cli_commands", "fixtures",
            "testing_hooks", "exports", "permissions",
        }
        for field in fields:
            for declaration in self.manifest[field]:
                registry.register(
                    declaration["entrypoint"], field,
                    lambda action, item, mounted=mounted: mounted.append(item["id"]),
                )
        migration = self.manifest["migrations"][0]
        registry.register(
            migration["entrypoint"],
            "migrations",
            lambda direction, context: {
                "migration_id": context["declaration"]["id"],
                "checksum": context["declaration"]["checksum"],
                "direction": direction,
                "applied": True,
                "readback_hash": canonical_json_sha256({"direction": direction}),
            },
        )
        snapshot = registry.mount_manifest(self.manifest)
        self.assertEqual(len(snapshot["mount_hash"]), 64)
        self.assertNotIn(migration["id"], mounted)
        evidence = registry.execute_migration(
            migration, direction="forward", context={"operation_id": "op_1"}
        )
        self.assertEqual(evidence["migration_id"], migration["id"])
        self.assertEqual(len(evidence["execution_hash"]), 64)

    def test_startup_allowlist_fails_closed_for_missing_or_drifting_entrypoint(self) -> None:
        with self.assertRaisesRegex(TemplateSDKRegistrationError, "startup allowlist"):
            TemplateEntrypointRegistry().mount_manifest(self.manifest)
        with self.assertRaisesRegex(TemplateSDKRegistrationError, "deny_by_default"):
            self.sdk.register_memory_policy(
                {
                    "id": "research_lab.memory_policy.bad",
                    "candidate_only": True,
                    "shared_memory": "allow",
                }
            )


if __name__ == "__main__":
    unittest.main()
