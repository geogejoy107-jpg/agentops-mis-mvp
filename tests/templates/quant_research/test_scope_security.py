from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import unittest

from tests.templates.quant_research.support import ROOT


ALLOWED = (
    "templates/quant_research/",
    "profiles/bdci_2026_quant/",
    "tests/templates/quant_research/",
    "docs/templates/quant_research/",
)


class ScopeAndSecurityTests(unittest.TestCase):
    def test_branch_diff_stays_inside_c3_paths(self) -> None:
        output = subprocess.check_output(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=ROOT, text=True,
        )
        paths = []
        for line in output.splitlines():
            path = line[3:]
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            paths.append(path)
        outside = [path for path in paths if path and not path.startswith(ALLOWED)]
        self.assertEqual(outside, [])

    def test_no_secret_like_values_or_raw_prompt_response_fields(self) -> None:
        findings: list[str] = []
        patterns = (
            re.compile(r"(?<![A-Za-z0-9_])(?:sk|ghp|agtok|agtsess)_[A-Za-z0-9_-]{12,}"),
            re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
            re.compile(r"(?i)[\"'](?:password|api_key|secret|token)[\"']\s*:\s*[\"'][^\"']{8,}"),
        )
        for prefix in ALLOWED:
            root = ROOT / prefix
            if not root.exists():
                continue
            for path in root.rglob("*"):
                if not path.is_file() or path.suffix in {".pyc", ".sqlite3"}:
                    continue
                text = path.read_text(errors="ignore")
                for pattern in patterns:
                    if pattern.search(text):
                        findings.append(str(path.relative_to(ROOT)))
                raw_prompt_field = '"raw_' + 'prompt"'
                raw_response_field = '"raw_' + 'response"'
                if raw_prompt_field in text or raw_response_field in text:
                    findings.append(str(path.relative_to(ROOT)))
        self.assertEqual(findings, [])

    def test_no_production_stubs(self) -> None:
        findings: list[str] = []
        for path in (ROOT / "templates/quant_research").rglob("*.py"):
            text = path.read_text()
            if "NotImplementedError" in text or re.search(r"(?m)^\s*pass\s*(?:#.*)?$", text):
                findings.append(str(path.relative_to(ROOT)))
            if re.search(r"(?i)\b(?:TODO|FIXME|HACK)\b", text):
                findings.append(str(path.relative_to(ROOT)))
        self.assertEqual(findings, [])


if __name__ == "__main__":
    unittest.main()
