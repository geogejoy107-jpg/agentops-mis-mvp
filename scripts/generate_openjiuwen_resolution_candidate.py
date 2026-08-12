#!/usr/bin/env python3
"""Build a deterministic, hash-complete openJiuwen target lock matrix."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "template_runtime/openjiuwen-resolution-lock-matrix-v1.json"
TARGETS = {
    "darwin-arm64-cp311": ("3.11", "macosx_11_0_arm64"),
    "darwin-arm64-cp312": ("3.12", "macosx_11_0_arm64"),
    "darwin-arm64-cp313": ("3.13", "macosx_11_0_arm64"),
    "linux-x86_64-glibc228-cp311": ("3.11", "manylinux_2_28_x86_64+manylinux2014_x86_64"),
    "linux-x86_64-glibc228-cp312": ("3.12", "manylinux_2_28_x86_64+manylinux2014_x86_64"),
    "linux-x86_64-glibc228-cp313": ("3.13", "manylinux_2_28_x86_64+manylinux2014_x86_64"),
}


def reduce_report(target_id: str, report_path: Path) -> dict:
    if target_id not in TARGETS:
        raise ValueError(f"unsupported target: {target_id}")
    report_bytes = report_path.read_bytes()
    report = json.loads(report_bytes)
    packages = []
    for item in report.get("install") or []:
        metadata = item.get("metadata") or {}
        download = item.get("download_info") or {}
        sha256 = ((download.get("archive_info") or {}).get("hashes") or {}).get("sha256")
        name, version, url = metadata.get("name"), metadata.get("version"), download.get("url")
        if not all(isinstance(value, str) and value for value in (name, version, url, sha256)):
            raise ValueError("every package requires name/version/url/sha256")
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in {"files.pythonhosted.org", "pypi.org"}:
            raise ValueError("resolved package uses an unapproved distribution host")
        if len(sha256) != 64 or any(ch not in "0123456789abcdef" for ch in sha256):
            raise ValueError("resolved package has an invalid sha256")
        packages.append({
            "name": name,
            "version": version,
            "url": url,
            "sha256": sha256,
            "requested": bool(item.get("requested")),
        })
    packages.sort(key=lambda value: (value["name"].lower(), value["version"], value["url"]))
    if len(packages) != 148:
        raise ValueError("resolved package count differs from reviewed closure")
    if len({(item["name"].lower(), item["version"]) for item in packages}) != len(packages):
        raise ValueError("resolved package identities are not unique")
    python, platform_tags = TARGETS[target_id]
    return {
        "target_id": target_id,
        "python": python,
        "platform_tags": platform_tags.split("+"),
        "package_count": len(packages),
        "packages": packages,
        "resolver": {
            "name": "pip",
            "version": str(report.get("pip_version") or ""),
            "report_sha256": hashlib.sha256(report_bytes).hexdigest(),
            "only_binary": True,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--target",
        action="append",
        required=True,
        metavar="TARGET_ID=REPORT.json",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    targets = []
    for value in args.target:
        target_id, separator, report = value.partition("=")
        if not separator:
            parser.error("--target requires TARGET_ID=REPORT.json")
        targets.append(reduce_report(target_id, Path(report)))
    targets.sort(key=lambda value: value["target_id"])
    if [target["target_id"] for target in targets] != sorted(TARGETS):
        raise ValueError("the lock matrix must contain every reviewed target exactly once")
    result = {
        "contract_version": "openjiuwen-resolution-lock-matrix/v1",
        "canonical": False,
        "installable_lock": True,
        "requirement": "openjiuwen==0.1.16",
        "supported_runtime_python": ["3.11", "3.12", "3.13"],
        "unsupported_runtime_python": {
            "3.14": "upstream wheel Requires-Python is >=3.11,<3.14",
        },
        "target_count": len(targets),
        "targets": targets,
        "limitations": [
            "linux_targets_require_glibc_2_28_or_newer",
            "real_provider_agent_and_swarm_receipts_remain_external",
        ],
    }
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"ok": True, "targets": len(targets), "output": str(args.output)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
