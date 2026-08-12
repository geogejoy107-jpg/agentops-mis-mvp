from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.verify_openjiuwen_wheel import REQUIRED_MEMBERS, verify


class OpenJiuwenWheelTests(unittest.TestCase):
    def test_frozen_wheel_verifier_checks_hash_metadata_and_modules(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wheel = root / "openjiuwen-0.1.16-py3-none-any.whl"
            metadata = (
                "Metadata-Version: 2.1\n"
                "Name: openjiuwen\n"
                "Version: 0.1.16\n"
                "Requires-Python: >=3.11,<3.14\n"
                "Requires-Dist: anyio >=4\n"
            )
            with zipfile.ZipFile(wheel, "w") as archive:
                for member in REQUIRED_MEMBERS:
                    archive.writestr(member, "# fixture structure only\n")
                archive.writestr("openjiuwen-0.1.16.dist-info/METADATA", metadata)
            lock = root / "lock.json"
            lock.write_text(
                json.dumps(
                    {
                        "distribution": "openjiuwen",
                        "version": "0.1.16",
                        "python": ">=3.11,<3.14",
                        "wheel": {
                            "filename": wheel.name,
                            "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
                        },
                    }
                ),
                encoding="utf-8",
            )
            self.assertTrue(verify(wheel, lock)["ok"])
            wheel.write_bytes(wheel.read_bytes() + b"tamper")
            with self.assertRaisesRegex(ValueError, "sha256"):
                verify(wheel, lock)


if __name__ == "__main__":
    unittest.main()
