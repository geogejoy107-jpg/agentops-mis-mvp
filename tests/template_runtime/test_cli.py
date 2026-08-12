from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agentops_mis_cli.agentops import (
    build_parser,
    cmd_template_bind_approval,
    cmd_template_catalog,
    cmd_template_audit,
    cmd_template_metrics,
    cmd_template_execute,
    cmd_template_migration_dry_run,
    cmd_template_prepare,
    cmd_template_register_manifest,
    cmd_template_runtime_action,
)


class Client:
    workspace_id = "ws_1"

    def __init__(self) -> None:
        self.calls = []

    def get(self, path, query=None):
        self.calls.append(("GET", path, query))
        return {"ok": True}

    def post(self, path, payload):
        self.calls.append(("POST", path, payload))
        return {"ok": True}


class TemplateCLITests(unittest.TestCase):
    def test_parser_exposes_all_lifecycle_and_diagnostic_commands(self) -> None:
        parser = build_parser()
        cases = (
            (["template", "catalog"], "template_catalog"),
            (["template", "health"], "template_health"),
            (["template", "metrics"], "template_metrics"),
            (["template", "audit"], "template_audit"),
            (["template", "runtime-health"], "template_runtime_health"),
            (["template", "installations"], "template_installations"),
            (["template", "profiles"], "template_profiles"),
            (["template", "operation", "--operation-id", "op_1"], "template_operation"),
            (["template", "register-manifest", "--file", "manifest.json"], "template_register_manifest"),
            (["template", "register-profile", "--file", "profile.json"], "template_register_profile"),
            (
                [
                    "template", "prepare", "--template-id", "research_lab",
                    "--operation", "install", "--target-version", "1.0.0",
                    "--idempotency-key", "key_1", "--run-id", "run_1",
                    "--audit-id", "audit_1",
                ],
                "template_prepare",
            ),
            (["template", "bind-approval", "--operation-id", "op_1", "--approval-id", "approval_1"], "template_bind_approval"),
            (["template", "execute", "--operation-id", "op_1", "--run-id", "run_1", "--audit-id", "audit_1"], "template_execute"),
            (["template", "migration-dry-run", "--template-id", "research_lab", "--target-version", "1.1.0"], "template_migration_dry_run"),
            (["template", "migration-plan", "--operation-id", "op_1"], "template_migration_plan"),
            (["template", "migration-backup", "--backup-id", "backup_1"], "template_migration_backup"),
            (["template", "restore", "--operation-id", "op_1", "--backup-id", "backup_1", "--action-hash", "a" * 64, "--run-id", "run_1", "--audit-id", "audit_1"], "template_restore"),
            (["template", "runtime-get", "--runtime-request-id", "runtime_1"], "template_runtime_get"),
            (["template", "runtime-start", "--runtime-request-id", "runtime_1", "--project-id", "project_1", "--template-id", "research_lab", "--run-id", "run_1", "--model", "test-model", "--policy-hash", "a" * 64, "--idempotency-key", "runtime_key_1", "--input-ref", "artifact:artifact_1"], "template_runtime_start"),
            (["template", "runtime-resume", "--runtime-request-id", "runtime_1", "--checkpoint-ref", "checkpoint_1", "--action-hash", "a" * 64, "--approval-id", "approval_1"], "template_runtime_action"),
        )
        for argv, handler in cases:
            with self.subTest(argv=argv):
                self.assertEqual(parser.parse_args(argv).handler, handler)

    def test_commands_use_stable_api_routes_and_workspace_scope(self) -> None:
        parser = build_parser()
        client = Client()
        args = parser.parse_args(["template", "catalog", "--template-id", "research_lab"])
        cmd_template_catalog(args, client)
        self.assertEqual(client.calls[-1], ("GET", "/api/v1/templates", {"template_id": "research_lab"}))

        args = parser.parse_args(["template", "metrics"])
        cmd_template_metrics(args, client)
        self.assertEqual(client.calls[-1], ("GET", "/api/v1/templates/metrics", None))

        args = parser.parse_args(["template", "audit", "--template-id", "research_lab", "--limit", "25"])
        cmd_template_audit(args, client)
        self.assertEqual(client.calls[-1][1], "/api/v1/templates/audit")
        self.assertEqual(client.calls[-1][2]["template_id"], "research_lab")
        self.assertEqual(client.calls[-1][2]["limit"], 25)

        args = parser.parse_args(["template", "catalog", "--template-id", "research_lab", "--version-constraint", "^1.0.0"])
        cmd_template_catalog(args, client)
        self.assertEqual(client.calls[-1][2]["version_constraint"], "^1.0.0")

        args = parser.parse_args([
            "template", "prepare", "--template-id", "research_lab",
            "--operation", "install", "--target-version", "1.0.0",
            "--idempotency-key", "key_1", "--run-id", "run_1",
            "--audit-id", "audit_1",
        ])
        cmd_template_prepare(args, client)
        self.assertEqual(client.calls[-1][1], "/api/v1/templates/lifecycle/prepare")
        self.assertEqual(client.calls[-1][2]["workspace_id"], "ws_1")

        args = parser.parse_args(["template", "bind-approval", "--operation-id", "op_1", "--approval-id", "approval_1"])
        cmd_template_bind_approval(args, client)
        self.assertEqual(client.calls[-1][1], "/api/v1/templates/operations/op_1/approval")

        args = parser.parse_args(["template", "execute", "--operation-id", "op_1", "--run-id", "run_1", "--audit-id", "audit_1", "--artifact-ids", "artifact_1,artifact_2"])
        cmd_template_execute(args, client)
        self.assertEqual(client.calls[-1][2]["artifact_ids"], ["artifact_1", "artifact_2"])

        args = parser.parse_args(["template", "migration-dry-run", "--template-id", "research_lab", "--target-version", "1.1.0"])
        cmd_template_migration_dry_run(args, client)
        self.assertEqual(client.calls[-1][1], "/api/v1/templates/migration/dry-run")
        self.assertEqual(client.calls[-1][2]["workspace_id"], "ws_1")

        args = parser.parse_args(["template", "runtime-resume", "--runtime-request-id", "runtime_1", "--checkpoint-ref", "checkpoint_1", "--action-hash", "a" * 64, "--approval-id", "approval_1"])
        cmd_template_runtime_action(args, client)
        self.assertEqual(client.calls[-1][1], "/api/v1/templates/runtime/runtime_1/resume")
        self.assertEqual(client.calls[-1][2]["approval_id"], "approval_1")

    def test_manifest_argument_reads_json_file_without_emitting_raw_secrets(self) -> None:
        parser = build_parser()
        client = Client()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            path.write_text(json.dumps({"id": "research_lab"}), encoding="utf-8")
            args = parser.parse_args(["template", "register-manifest", "--file", str(path)])
            cmd_template_register_manifest(args, client)
        self.assertEqual(client.calls[-1][1], "/api/v1/templates/manifests")
        self.assertEqual(client.calls[-1][2], {"manifest": {"id": "research_lab"}})

    def test_manifest_argument_rejects_symlink_and_oversized_file(self) -> None:
        parser = build_parser()
        client = Client()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "manifest.json"
            target.write_text("{}", encoding="utf-8")
            link = root / "link.json"
            link.symlink_to(target)
            args = parser.parse_args(["template", "register-manifest", "--file", str(link)])
            with self.assertRaises(SystemExit):
                cmd_template_register_manifest(args, client)
            oversized = root / "oversized.json"
            oversized.write_text("{" + " " * (2 * 1024 * 1024) + "}", encoding="utf-8")
            args = parser.parse_args(["template", "register-manifest", "--file", str(oversized)])
            with self.assertRaises(SystemExit):
                cmd_template_register_manifest(args, client)


if __name__ == "__main__":
    unittest.main()
