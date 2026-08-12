from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class TemplateSBOMTests(unittest.TestCase):
    def test_sbom_is_complete_deterministic_and_lock_bound(self) -> None:
        output = ROOT / "docs/templates/platform/SBOM_CANDIDATE_V1.json"
        before = output.read_bytes()
        subprocess.run(
            ["python3", "scripts/generate_template_sbom.py"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(output.read_bytes(), before)
        data = json.loads(before)
        lock = json.loads(
            (ROOT / "ui/start-building-app/package-lock.json").read_text()
        )
        expected = len([path for path in lock["packages"] if path]) + 2
        self.assertEqual(len(data["components"]), expected)
        self.assertEqual(data["bomFormat"], "CycloneDX")
        refs = [item["bom-ref"] for item in data["components"]]
        self.assertEqual(len(refs), len(set(refs)))
        self.assertIn("pkg:pypi/openjiuwen@0.1.16", refs)
        upstream = next(
            item for item in data["components"]
            if item["bom-ref"] == "pkg:pypi/openjiuwen@0.1.16"
        )
        properties = {item["name"]: item["value"] for item in upstream["properties"]}
        self.assertEqual(
            properties["agentops.source_tag_object"],
            "3a322735253ce43b576620eeba41e7689e883864",
        )
        self.assertEqual(
            properties["agentops.source_commit"],
            "1bd42cfebfc45205cfd81183f8fa7ba254a566d2",
        )

    def test_external_rc_sbom_binds_exact_commit_and_is_repeatable(self) -> None:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True,
            capture_output=True, text=True,
        ).stdout.strip()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "sbom.json"
            command = [
                "python3", "scripts/generate_template_sbom.py",
                "--source-commit", commit, "--output", str(output),
            ]
            first = subprocess.run(
                command, cwd=ROOT, check=True, capture_output=True, text=True,
            )
            before = output.read_bytes()
            second = subprocess.run(
                command, cwd=ROOT, check=True, capture_output=True, text=True,
            )
            self.assertEqual(output.read_bytes(), before)
            first_result = json.loads(first.stdout)
            second_result = json.loads(second.stdout)
            self.assertEqual(first_result["source_commit"], commit)
            self.assertEqual(first_result["sha256"], second_result["sha256"])
            data = json.loads(before)
            metadata_properties = {
                item["name"]: item["value"]
                for item in data["metadata"]["component"]["properties"]
            }
            self.assertEqual(metadata_properties["agentops.source_commit"], commit)

    def test_external_rc_sbom_rejects_non_exact_commit(self) -> None:
        completed = subprocess.run(
            [
                "python3", "scripts/generate_template_sbom.py",
                "--source-commit", "not-a-commit", "--output", "/tmp/invalid.json",
            ],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("exact lowercase 40-hex commit", completed.stderr)


if __name__ == "__main__":
    unittest.main()
