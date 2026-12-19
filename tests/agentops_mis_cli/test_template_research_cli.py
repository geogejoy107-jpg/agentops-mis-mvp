from __future__ import annotations

import argparse
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agentops_mis_cli.agentops import build_parser, cmd_template_research_lab


class _Client:
    def __init__(self) -> None:
        self.calls = []

    def get(self, path, query=None):
        self.calls.append(("GET", path, None, dict(query or {})))
        return {"ok": True}

    def request(self, method, path, payload=None, query=None):
        self.calls.append((method, path, dict(payload or {}), dict(query or {})))
        return {"ok": True}


def _args(**values):
    return argparse.Namespace(
        template_action=values.pop("template_action"),
        template_target=values.pop("template_target"),
        project_id="prj_1",
        task_id="task_1",
        plan_id="plan_1",
        run_id="run_1",
        input=values.pop("input", None),
        **values,
    )


class TemplateResearchCLITests(unittest.TestCase):
    def test_parser_exposes_exact_template_prefix_without_authority_flags(self) -> None:
        parser = build_parser()
        parsed = parser.parse_args(
            [
                "template",
                "research-lab",
                "read",
                "settings",
                "--project-id",
                "prj_1",
                "--task-id",
                "task_1",
                "--plan-id",
                "plan_1",
                "--run-id",
                "run_1",
            ]
        )
        self.assertEqual(parsed.handler, "template_research_lab")
        self.assertFalse(hasattr(parsed, "actor_id"))
        self.assertIsNone(parsed.workspace_id)
        lifecycle = parser.parse_args(["template", "health"])
        self.assertEqual(lifecycle.handler, "template_health")

    def test_read_and_execute_use_shared_template_api(self) -> None:
        client = _Client()
        cmd_template_research_lab(
            _args(template_action="read", template_target="settings"), client
        )
        with tempfile.TemporaryDirectory() as directory:
            body_path = Path(directory) / "request.json"
            body_path.write_text(
                json.dumps({"idempotency_key": "idem_1", "value": 1}),
                encoding="utf-8",
            )
            cmd_template_research_lab(
                _args(
                    template_action="execute",
                    template_target="budgets/evaluate",
                    input=str(body_path),
                ),
                client,
            )
        expected_refs = {
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
        }
        self.assertEqual(
            client.calls[0],
            (
                "GET",
                "/api/v1/templates/research_lab/settings",
                None,
                expected_refs,
            ),
        )
        self.assertEqual(client.calls[1][0:2], ("POST", "/api/v1/templates/research_lab/budgets/evaluate"))
        self.assertEqual(client.calls[1][2], {"idempotency_key": "idem_1", "value": 1})
        self.assertEqual(client.calls[1][3], expected_refs)

    def test_unregistered_target_and_body_authority_fail_before_transport(self) -> None:
        client = _Client()
        with self.assertRaisesRegex(RuntimeError, "not registered"):
            cmd_template_research_lab(
                _args(template_action="read", template_target="unknown"), client
            )
        with tempfile.TemporaryDirectory() as directory:
            body_path = Path(directory) / "request.json"
            body_path.write_text(
                json.dumps({"idempotency_key": "idem_1", "actor_id": "caller"}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "authority"):
                cmd_template_research_lab(
                    _args(
                        template_action="execute",
                        template_target="budgets/evaluate",
                        input=str(body_path),
                    ),
                    client,
                )
            target_path = Path(directory) / "target.json"
            target_path.write_text(json.dumps({"idempotency_key": "idem_2"}), encoding="utf-8")
            link_path = Path(directory) / "link.json"
            link_path.symlink_to(target_path)
            with self.assertRaisesRegex(RuntimeError, "valid UTF-8 JSON"):
                cmd_template_research_lab(
                    _args(
                        template_action="execute",
                        template_target="budgets/evaluate",
                        input=str(link_path),
                    ),
                    client,
                )
        self.assertEqual(client.calls, [])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "named pipes are unavailable")
    def test_named_pipe_without_writer_fails_without_blocking(self) -> None:
        client = _Client()
        with tempfile.TemporaryDirectory() as directory:
            fifo_path = Path(directory) / "request.fifo"
            os.mkfifo(fifo_path)
            with self.assertRaisesRegex(RuntimeError, "regular file"):
                cmd_template_research_lab(
                    _args(
                        template_action="execute",
                        template_target="budgets/evaluate",
                        input=str(fifo_path),
                    ),
                    client,
                )
        self.assertEqual(client.calls, [])

    def test_actual_read_is_capped_even_if_initial_size_is_stale(self) -> None:
        client = _Client()
        with tempfile.TemporaryDirectory() as directory:
            body_path = Path(directory) / "request.json"
            body_path.write_bytes(b" " * (1_048_576 + 1))
            stale_metadata = mock.Mock(st_mode=stat.S_IFREG | 0o600, st_size=0)
            total_read = 0
            real_read = os.read

            def counted_read(descriptor, count):
                nonlocal total_read
                chunk = real_read(descriptor, count)
                total_read += len(chunk)
                return chunk

            with (
                mock.patch("agentops_mis_cli.agentops.os.fstat", return_value=stale_metadata),
                mock.patch("agentops_mis_cli.agentops.os.read", side_effect=counted_read),
            ):
                with self.assertRaisesRegex(RuntimeError, "1 MiB"):
                    cmd_template_research_lab(
                        _args(
                            template_action="execute",
                            template_target="budgets/evaluate",
                            input=str(body_path),
                        ),
                        client,
                    )
            self.assertLessEqual(total_read, 1_048_576)
        self.assertEqual(client.calls, [])


if __name__ == "__main__":
    unittest.main()
