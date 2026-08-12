from __future__ import annotations

import json
import re
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
BASE = "43fc666576c33523eac7316ec1f93a35ec8fc80b"
ALLOWED = (
    "templates/career_sim/",
    "profiles/bdci_2026_career/",
    "tests/templates/career_sim/",
    "docs/templates/career_sim/",
)


class ScopeAndSecurityTests(unittest.TestCase):
    def test_changed_paths_stay_in_career_ownership(self):
        tracked = subprocess.run(
            ["git", "diff", "--name-only", "--relative", BASE],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        paths = sorted(
            set(tracked.stdout.splitlines()) | set(untracked.stdout.splitlines())
        )
        self.assertTrue(paths)
        self.assertTrue(all(path.startswith(ALLOWED) for path in paths), paths)

    def test_no_secret_like_values_or_private_key_material(self):
        findings = []
        patterns = (
            re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
            re.compile(r"(?i)(?:api[_-]?key|access[_-]?token|password)\s*[:=]\s*['\"][^'\"]{8,}"),
            re.compile(r"(?:sk|ghp|github_pat)_[A-Za-z0-9_]{16,}"),
        )
        for prefix in ALLOWED:
            folder = ROOT / prefix
            if not folder.exists():
                continue
            for path in folder.rglob("*"):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                for pattern in patterns:
                    if pattern.search(text):
                        findings.append(f"{path.relative_to(ROOT)}:{pattern.pattern}")
        self.assertEqual(findings, [])

    def test_no_production_placeholder_constructs(self):
        findings = []
        for path in (ROOT / "templates/career_sim").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "NotImplementedError" in text or re.search(r"(?m)^\s*pass\s*(?:#.*)?$", text):
                findings.append(str(path.relative_to(ROOT)))
        self.assertEqual(findings, [])

    def test_manifest_is_candidate_and_does_not_claim_official_success(self):
        manifest = json.loads((ROOT / "templates/career_sim/manifest.json").read_text())
        fixture = manifest["fixtures"][0]
        self.assertFalse(fixture["metadata"]["official_acceptance"])
        profile = json.loads((ROOT / "profiles/bdci_2026_career/profile.json").read_text())
        self.assertEqual(profile["submission"]["official_environment_version"], "NOT_AVAILABLE")
        self.assertFalse(profile["submission"]["official_acceptance_ready"])


if __name__ == "__main__":
    unittest.main()
