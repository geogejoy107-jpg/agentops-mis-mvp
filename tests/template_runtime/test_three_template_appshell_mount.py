from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server
from template_runtime.career_http import dispatch_career_http
from template_runtime.launch_template_http import dispatch_unavailable_launch_template
from templates.career_sim.store import CareerStore


ROOT = Path(__file__).resolve().parents[2]


class ThreeTemplateAppShellMountTests(unittest.TestCase):
    def test_all_launch_templates_mount_in_one_appshell_and_sidebar(self) -> None:
        app = (ROOT / "ui/start-building-app/src/app/App.tsx").read_text(encoding="utf-8")
        sidebar = (
            ROOT / "ui/start-building-app/src/app/components/layout/Sidebar.tsx"
        ).read_text(encoding="utf-8")
        expected = {
            "research_lab": "ResearchLabExtension",
            "career_sim": "CareerSimExtension",
            "quant_research": "QuantResearchExtension",
        }
        for template_id, component in expected.items():
            with self.subTest(template_id=template_id):
                self.assertIn(
                    f'<Route path="/solutions/{template_id}/*" element={{<{component} />}} />',
                    app,
                )
                self.assertIn(f'path: "/solutions/{template_id}/home"', sidebar)
        self.assertIn('import("../../../../templates/career_sim/ui/CareerSimExtension")', app)
        self.assertIn("default: module.CareerSimExtension", app)
        self.assertIn('import("../../../../templates/quant_research/ui/QuantResearchExtension")', app)

    def test_ready_career_diagnostics_and_unmounted_core_ports_are_explicit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            career_database = Path(directory) / "career.sqlite3"
            CareerStore(career_database).migrate()
            profile = dispatch_unavailable_launch_template(
                method="GET",
                path="/api/v1/templates/career_sim/profiles/bdci_2026_career",
                auth_context={"mode": "human_session", "workspace_id": "ws_1"},
                career_database_path=career_database,
            )
            self.assertEqual(profile[0], 200)
            self.assertEqual(profile[1]["profile"]["profile_id"], "bdci_2026_career")
            health = dispatch_unavailable_launch_template(
                method="GET",
                path="/api/v1/templates/career_sim/health",
                auth_context={"mode": "human_session", "workspace_id": "ws_1"},
                career_database_path=career_database,
            )
            self.assertEqual(health[0], 503)
            self.assertEqual(health[1]["health"]["status"], "degraded")
            self.assertTrue(health[1]["false_success_omitted"])
        for template_id, api_version in (("quant_research", "quant-api/v1"),):
            with self.subTest(template_id=template_id):
                result = dispatch_unavailable_launch_template(
                    method="GET",
                    path=f"/api/v1/templates/{template_id}/health",
                    auth_context={
                        "mode": "human_session",
                        "workspace_id": "ws_1",
                        "account_id": "usr_1",
                    },
                )
                self.assertIsNotNone(result)
                status, payload = result
                self.assertEqual(status, 503)
                self.assertEqual(payload["api_version"], api_version)
                self.assertTrue(payload["false_success_omitted"])
        career_governed = dispatch_unavailable_launch_template(
            method="GET",
            path="/api/v1/templates/career_sim/surfaces/home",
            auth_context={"mode": "human_session", "workspace_id": "ws_1"},
        )
        self.assertEqual(career_governed[0], 503)
        self.assertTrue(career_governed[1]["false_success_omitted"])
        self.assertIsNone(
            dispatch_unavailable_launch_template(
                method="GET", path="/api/v1/templates/health", auth_context={}
            )
        )

    def test_human_appshell_episode_read_preserves_shared_typed_503(self) -> None:
        extension = (
            ROOT / "templates/career_sim/ui/CareerSimExtension.tsx"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "`/surfaces/${surface}${suffix}`",
            extension,
        )
        self.assertNotIn("agent-episode-surfaces", extension)
        auth = {
            "mode": "human_session", "workspace_id": "ws_1",
            "account_id": "usr_1", "role": "viewer",
        }
        query = {"episode_id": ["cep_aaaaaaaaaaaaaaaaaaaaaaaa"]}
        with tempfile.TemporaryDirectory() as directory:
            career_database = Path(directory) / "career.sqlite3"
            CareerStore(career_database).migrate()
            conn = sqlite3.connect(":memory:")
            try:
                primary = dispatch_career_http(
                    conn, method="GET",
                    path="/api/v1/templates/career_sim/surfaces/state",
                    query=query, auth_context=auth,
                    career_database_path=career_database,
                )
            finally:
                conn.close()
            self.assertIsNone(primary)
            fallback = dispatch_unavailable_launch_template(
                method="GET",
                path="/api/v1/templates/career_sim/surfaces/state",
                query=query, auth_context=auth,
                career_database_path=career_database,
            )
        self.assertEqual(fallback[0], 503)
        self.assertEqual(
            fallback[1]["error_code"],
            "template.production_core_ports_unavailable",
        )
        self.assertTrue(fallback[1]["false_success_omitted"])

    def test_shared_server_composes_human_episode_read_as_typed_503(self) -> None:
        auth = {
            "mode": "human_session", "workspace_id": "ws_1",
            "account_id": "usr_1", "role": "viewer",
        }
        query = {"episode_id": ["cep_aaaaaaaaaaaaaaaaaaaaaaaa"]}
        with tempfile.TemporaryDirectory() as directory:
            career_database = Path(directory) / "career.sqlite3"
            CareerStore(career_database).migrate()
            conn = sqlite3.connect(":memory:", isolation_level=None)
            handler = server.Handler.__new__(server.Handler)
            handler.headers = {}
            handler.route_auth_context = lambda _conn, _scope: (auth, None)
            observed = {}
            handler.send_json = lambda payload, status=200: observed.update(
                payload=payload, status=status,
            )
            try:
                with (
                    mock.patch("server.CAREER_DB_PATH", career_database),
                    mock.patch("server.human_auth.required", return_value=False),
                    mock.patch("server.materialize_template_read_grant"),
                    mock.patch("server.db_session") as db_session,
                ):
                    db_session.return_value.__enter__.return_value = conn
                    db_session.return_value.__exit__.return_value = False
                    handler.handle_get_api(
                        "/api/v1/templates/career_sim/surfaces/state", query,
                    )
            finally:
                conn.close()
        self.assertEqual(observed["status"], 503)
        self.assertEqual(
            observed["payload"]["error_code"],
            "template.production_core_ports_unavailable",
        )
        self.assertTrue(observed["payload"]["false_success_omitted"])


if __name__ == "__main__":
    unittest.main()
