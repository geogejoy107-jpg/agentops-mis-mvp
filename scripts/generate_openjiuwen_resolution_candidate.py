#!/usr/bin/env python3
"""Reduce a pip dry-run report to a deterministic platform lock candidate."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "template_runtime/openjiuwen-resolution-candidate-py311-darwin-arm64-v1.json"


def reduce_report(report_path: Path) -> dict:
    report_bytes = report_path.read_bytes()
    report = json.loads(report_bytes)
    environment = report.get("environment") or {}
    expected = {
        "implementation_name": "cpython",
        "python_version": "3.11",
        "platform_system": "Darwin",
        "platform_machine": "arm64",
        "sys_platform": "darwin",
    }
    actual = {key: environment.get(key) for key in expected}
    if actual != expected:
        raise ValueError("pip report environment is not the reviewed candidate target")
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
        raise ValueError("resolved package count differs from reviewed candidate")
    if len({(item["name"].lower(), item["version"]) for item in packages}) != len(packages):
        raise ValueError("resolved package identities are not unique")
    return {
        "contract_version": "openjiuwen-resolution-candidate/v1",
        "canonical": False,
        "installable_lock": False,
        "requirement": "openjiuwen==0.1.16",
        "environment": actual,
        "source": {
            "generator": "pip install --dry-run --report",
            "report_sha256": hashlib.sha256(report_bytes).hexdigest(),
        },
        "packages": packages,
        "package_count": len(packages),
        "limitations": [
            "darwin_arm64_python_311_only",
            "not_a_linux_or_production_lock",
            "requires_clean_environment_install_and_import_acceptance",
            "requires_real_provider_agent_and_swarm_receipts",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    reduced = reduce_report(args.report)
    args.output.write_text(json.dumps(reduced, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, "packages": reduced["package_count"], "output": str(args.output)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
