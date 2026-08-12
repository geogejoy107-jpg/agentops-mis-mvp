from __future__ import annotations

import json
import unittest
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[2]
CANDIDATE = ROOT / "template_runtime/openjiuwen-resolution-lock-matrix-v1.json"


class OpenJiuwenResolutionCandidateTests(unittest.TestCase):
    def test_target_lock_matrix_is_complete_installable_and_noncanonical(self) -> None:
        candidate = json.loads(CANDIDATE.read_text(encoding="utf-8"))
        self.assertFalse(candidate["canonical"])
        self.assertTrue(candidate["installable_lock"])
        self.assertEqual(candidate["target_count"], 6)
        self.assertEqual(candidate["supported_runtime_python"], ["3.11", "3.12", "3.13"])
        self.assertIn("3.14", candidate["unsupported_runtime_python"])
        for target in candidate["targets"]:
            self.assertEqual(target["package_count"], 148)
            identities = set()
            for package in target["packages"]:
                identity = (package["name"].lower(), package["version"])
                self.assertNotIn(identity, identities)
                identities.add(identity)
                self.assertEqual(len(package["sha256"]), 64)
                int(package["sha256"], 16)
                self.assertEqual(urlparse(package["url"]).scheme, "https")
        openjiuwen = next(
            package
            for package in candidate["targets"][0]["packages"]
            if package["name"].lower() == "openjiuwen"
        )
        lock = json.loads((ROOT / "template_runtime/openjiuwen-lock-v1.json").read_text(encoding="utf-8"))
        self.assertEqual(openjiuwen["version"], lock["version"])
        self.assertEqual(openjiuwen["sha256"], lock["wheel"]["sha256"])
        self.assertEqual(lock["source"]["tag"], "v0.1.16")
        self.assertEqual(
            lock["source"]["tag_object"],
            "3a322735253ce43b576620eeba41e7689e883864",
        )
        self.assertEqual(
            lock["source"]["commit"],
            "1bd42cfebfc45205cfd81183f8fa7ba254a566d2",
        )
        self.assertNotEqual(lock["source"]["tag_object"], lock["source"]["commit"])


if __name__ == "__main__":
    unittest.main()
