from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class TemplateUIContractTests(unittest.TestCase):
    def test_lifecycle_ui_uses_real_governed_routes(self) -> None:
        api = (ROOT / "ui/start-building-app/src/app/data/liveApi.ts").read_text(encoding="utf-8")
        console = (ROOT / "ui/start-building-app/src/app/components/pages/TemplateLifecycleConsole.tsx").read_text(encoding="utf-8")
        page = (ROOT / "ui/start-building-app/src/app/components/pages/TemplateSwitching.tsx").read_text(encoding="utf-8")
        for route in (
            '"/v1/templates/lifecycle/prepare"',
            "/v1/templates/operations/${encodeURIComponent(operationId)}/approval",
            "/v1/templates/operations/${encodeURIComponent(operationId)}/execute",
            "/v1/templates/operations/${encodeURIComponent(operationId)}/governance/prepare",
            "/v1/templates/operations/${encodeURIComponent(operationId)}/restore",
            '"/v1/templates/runtime/start"',
            "/v1/templates/runtime/${encodeURIComponent(runtimeRequestId)}/${action}",
        ):
            self.assertIn(route, api)
        for field in ("run_id", "audit_id", "idempotency_key", "approval_id"):
            self.assertIn(field, api)
        self.assertIn("prepared_action_requirement", api)
        self.assertIn("prepareTemplateLifecycle", console)
        self.assertIn("bindTemplateLifecycleApproval", console)
        self.assertIn("executeTemplateLifecycle", console)
        self.assertIn("prepareTemplateGovernance", console)
        self.assertIn("restoreTemplateLifecycle", console)
        self.assertIn("startTemplateRuntime", console)
        self.assertIn('action_hash: String(runtimeResult?.cancel_action_hash || "")', console)
        self.assertIn("cancel_action_hash: string", api)
        self.assertIn("artifact_ids", console)
        self.assertIn("TemplateLifecycleConsole", page)
        self.assertIn('key={`${item.publisher}:${item.template_id}:${item.version}:${installation?.revision ?? "uninstalled"}`}', page)


if __name__ == "__main__":
    unittest.main()
