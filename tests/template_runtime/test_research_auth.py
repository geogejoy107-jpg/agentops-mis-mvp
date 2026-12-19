from __future__ import annotations

import sqlite3
import unittest

from template_runtime.research_auth import resolve_authenticated_research_refs


class _Core:
    def __init__(self) -> None:
        self.calls = []

    def assert_core_references(self, *, workspace_id, references):
        self.calls.append((workspace_id, dict(references)))
        if references["task_id"] == "task_bad":
            raise ValueError("MIS Core reference graph is inconsistent")


class ResearchAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.core = _Core()
        self.route = {
            "project_id": "prj_1",
            "task_id": "task_1",
            "plan_id": "plan_1",
            "run_id": "run_1",
        }

    def tearDown(self) -> None:
        self.conn.close()

    def test_human_and_agent_identity_come_only_from_bound_auth(self) -> None:
        human = resolve_authenticated_research_refs(
            self.conn,
            self.core,
            auth_context={
                "mode": "human_session",
                "workspace_id": "ws_1",
                "account_id": "user_1",
            },
            route_references=self.route,
        )
        agent = resolve_authenticated_research_refs(
            self.conn,
            self.core,
            auth_context={
                "mode": "agent_token",
                "workspace_id": "ws_1",
                "agent_id": "agent_1",
            },
            route_references=self.route,
        )
        self.assertEqual((human.workspace_id, human.actor_id), ("ws_1", "user_1"))
        self.assertEqual((agent.workspace_id, agent.actor_id), ("ws_1", "agent_1"))

    def test_unbound_or_route_overridden_authority_is_rejected(self) -> None:
        for mode in ("global_api_key", "local_dev_no_token", ""):
            with self.subTest(mode=mode), self.assertRaises(PermissionError):
                resolve_authenticated_research_refs(
                    self.conn,
                    self.core,
                    auth_context={
                        "mode": mode,
                        "workspace_id": "ws_1",
                        "agent_id": "caller_header",
                    },
                    route_references=self.route,
                )
        for field in ("workspace_id", "actor_id"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "override"):
                resolve_authenticated_research_refs(
                    self.conn,
                    self.core,
                    auth_context={
                        "mode": "agent_session",
                        "workspace_id": "ws_1",
                        "agent_id": "agent_1",
                    },
                    route_references={**self.route, field: "caller_value"},
                )

    def test_core_graph_validation_is_mandatory(self) -> None:
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            resolve_authenticated_research_refs(
                self.conn,
                self.core,
                auth_context={
                    "mode": "human_session",
                    "workspace_id": "ws_1",
                    "account_id": "user_1",
                },
                route_references={**self.route, "task_id": "task_bad"},
            )


if __name__ == "__main__":
    unittest.main()
