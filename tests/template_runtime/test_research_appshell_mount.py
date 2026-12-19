from __future__ import annotations

import unittest
from pathlib import Path

from templates.research_lab.ui import app_shell_extension, extension_pages


ROOT = Path(__file__).resolve().parents[2]


class ResearchAppShellMountTests(unittest.TestCase):
    def test_real_app_shell_mounts_the_declared_research_extension(self) -> None:
        extension = app_shell_extension()
        app = (ROOT / "ui/start-building-app/src/app/App.tsx").read_text(encoding="utf-8")
        sidebar = (
            ROOT / "ui/start-building-app/src/app/components/layout/Sidebar.tsx"
        ).read_text(encoding="utf-8")

        self.assertEqual(extension["route_prefix"], "/solutions/research_lab")
        self.assertEqual(len(extension_pages()), 18)
        self.assertIn(
            'import ResearchLabExtension from "../../../../templates/research_lab/ui/ResearchLabExtension";',
            app,
        )
        self.assertIn(
            '<Route path="/solutions/research_lab/*" element={<ResearchLabExtension />} />',
            app,
        )
        self.assertIn('path: "/solutions/research_lab/home"', sidebar)
        self.assertIn('researchLab: "Research Lab"', sidebar)
        self.assertIn('researchLab: "科研实验室"', sidebar)

        component = (ROOT / extension["component"]).read_text(encoding="utf-8")
        self.assertIn(
            'const coreReferenceKeys = ["project_id", "task_id", "plan_id", "run_id"] as const;',
            component,
        )
        self.assertIn("Core context required", component)
        self.assertGreaterEqual(component.count("?${researchQuery.toString()}"), 3)
        self.assertEqual(component.count('query.set("id", deepLinkId)'), 1)


if __name__ == "__main__":
    unittest.main()
