from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class TemplateSBOMTests(unittest.TestCase):
    @contextmanager
    def exact_generator_tree(self):
        with tempfile.TemporaryDirectory(prefix="template-sbom-exact-") as directory:
            tree = Path(directory) / "tree"
            subprocess.run(
                ["git", "worktree", "add", "--detach", str(tree), "HEAD"],
                cwd=ROOT, check=True, capture_output=True, text=True,
            )
            try:
                exact_inputs = (
                    Path("scripts/generate_template_sbom.py"),
                    Path("template_runtime/openjiuwen-resolution-lock-matrix-v1.json"),
                )
                for path in exact_inputs:
                    (tree / path).parent.mkdir(parents=True, exist_ok=True)
                    (tree / path).write_bytes((ROOT / path).read_bytes())
                dirty = subprocess.run(
                    ["git", "status", "--porcelain", "--", *map(str, exact_inputs)],
                    cwd=tree, check=True, capture_output=True, text=True,
                ).stdout
                if dirty:
                    subprocess.run(
                        ["git", "add", *map(str, exact_inputs)], cwd=tree, check=True,
                    )
                    subprocess.run(
                        [
                            "git", "-c", "user.name=Template SBOM Test",
                            "-c", "user.email=template-sbom@example.invalid",
                            "commit", "-m", "test: exact SBOM generator",
                        ],
                        cwd=tree, check=True, capture_output=True, text=True,
                    )
                commit = subprocess.run(
                    ["git", "rev-parse", "HEAD"], cwd=tree, check=True,
                    capture_output=True, text=True,
                ).stdout.strip()
                yield tree, commit
            finally:
                subprocess.run(
                    ["git", "worktree", "remove", "--force", str(tree)],
                    cwd=ROOT, check=True, capture_output=True, text=True,
                )

    def test_sbom_is_complete_deterministic_and_lock_bound(self) -> None:
        output = ROOT / "docs/templates/platform/SBOM_CANDIDATE_V1.json"
        before = output.read_bytes()
        with tempfile.TemporaryDirectory(prefix="template-sbom-candidate-") as directory:
            generated = Path(directory) / "candidate.json"
            subprocess.run(
                [
                    "python3", "scripts/generate_template_sbom.py",
                    "--output", str(generated),
                ],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(generated.read_bytes(), before)
        data = json.loads(before)
        lock = json.loads(
            (ROOT / "ui/start-building-app/package-lock.json").read_text()
        )
        resolution = json.loads(
            (ROOT / "template_runtime/openjiuwen-resolution-lock-matrix-v1.json").read_text()
        )
        expected = (
            len([path for path in lock["packages"] if path])
            + 1
            + sum(target["package_count"] for target in resolution["targets"])
        )
        self.assertEqual(len(data["components"]), expected)
        self.assertEqual(data["bomFormat"], "CycloneDX")
        refs = [item["bom-ref"] for item in data["components"]]
        self.assertEqual(len(refs), len(set(refs)))
        python_components = [
            item for item in data["components"]
            if item["bom-ref"].startswith("urn:agentops:pypi:")
        ]
        self.assertEqual(len(python_components), 6 * 148)
        upstream = next(item for item in python_components if item["name"] == "openjiuwen")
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
        with self.exact_generator_tree() as (tree, commit):
            output = tree.parent / "sbom.json"
            command = [
                "python3", "scripts/generate_template_sbom.py",
                "--source-commit", commit, "--output", str(output),
            ]
            first = subprocess.run(
                command, cwd=tree, check=True, capture_output=True, text=True,
            )
            before = output.read_bytes()
            second = subprocess.run(
                command, cwd=tree, check=True, capture_output=True, text=True,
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
            properties = {
                item["name"]: item["value"] for item in data["properties"]
            }
            self.assertIn("linux_targets_require_glibc_2_28_or_newer", properties[
                "agentops.python_resolution_limitations"
            ])

    def test_external_rc_sbom_rejects_non_exact_commit(self) -> None:
        with self.exact_generator_tree() as (tree, _commit):
            historical = subprocess.run(
                ["git", "rev-parse", "HEAD^"], cwd=tree, check=True,
                capture_output=True, text=True,
            ).stdout.strip()
            for invalid in ("not-a-commit", "0" * 40, historical):
                with self.subTest(invalid=invalid):
                    completed = subprocess.run(
                        [
                            "python3", "scripts/generate_template_sbom.py",
                            "--source-commit", invalid,
                            "--output", str(tree.parent / "invalid.json"),
                        ],
                        cwd=tree, capture_output=True, text=True,
                    )
                    self.assertNotEqual(completed.returncode, 0)

    def test_external_rc_sbom_rejects_tracked_dependency_drift(self) -> None:
        with self.exact_generator_tree() as (tree, commit):
            resolution = (
                tree
                / "template_runtime/openjiuwen-resolution-lock-matrix-v1.json"
            )
            resolution.write_bytes(resolution.read_bytes() + b"\n")
            completed = subprocess.run(
                [
                    "python3", "scripts/generate_template_sbom.py",
                    "--source-commit", commit,
                    "--output", str(tree.parent / "drifted-sbom.json"),
                ],
                cwd=tree, capture_output=True, text=True,
            )
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("tracked SBOM input drifted", completed.stderr)

    def test_external_rc_sbom_rejects_dirty_generator(self) -> None:
        with self.exact_generator_tree() as (tree, commit):
            generator = tree / "scripts/generate_template_sbom.py"
            generator.write_bytes(generator.read_bytes() + b"\n")
            completed = subprocess.run(
                [
                    "python3", "scripts/generate_template_sbom.py",
                    "--source-commit", commit,
                    "--output", str(tree.parent / "dirty-generator-sbom.json"),
                ],
                cwd=tree, capture_output=True, text=True,
            )
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("generator drifted", completed.stderr)


if __name__ == "__main__":
    unittest.main()
