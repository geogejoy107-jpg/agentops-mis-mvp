#!/usr/bin/env python3
"""Verify the frozen openJiuwen wheel before governed installation."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "template_runtime/openjiuwen-lock-v1.json"
REQUIRED_MEMBERS = {
    "openjiuwen/__init__.py",
    "openjiuwen/core/runner/runner.py",
    "openjiuwen/core/runner/team_runner.py",
    "openjiuwen/core/application/workflow_agent/workflow_agent.py",
    "openjiuwen/core/multi_agent/team.py",
    "openjiuwen/core/workflow/workflow.py",
}


def verify(wheel: Path, lock_path: Path = LOCK) -> dict:
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if not wheel.is_file() or wheel.is_symlink():
        raise ValueError("wheel must be a regular non-symlink file")
    expected_name = lock["wheel"]["filename"]
    if wheel.name != expected_name:
        raise ValueError("wheel filename differs from frozen lock")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    if digest != lock["wheel"]["sha256"]:
        raise ValueError("wheel sha256 differs from frozen lock")
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        missing = sorted(REQUIRED_MEMBERS - names)
        if missing:
            raise ValueError("wheel is missing required runtime modules")
        metadata_name = f"openjiuwen-{lock['version']}.dist-info/METADATA"
        if metadata_name not in names:
            raise ValueError("wheel metadata path differs from frozen version")
        metadata = archive.read(metadata_name).decode("utf-8")
    fields: dict[str, list[str]] = {}
    for line in metadata.splitlines():
        match = re.match(r"^([A-Za-z][A-Za-z0-9-]*):\s*(.*)$", line)
        if match:
            fields.setdefault(match.group(1).lower(), []).append(match.group(2))
    if fields.get("name") != [lock["distribution"]]:
        raise ValueError("wheel distribution name differs from frozen lock")
    if fields.get("version") != [lock["version"]]:
        raise ValueError("wheel version differs from frozen lock")
    requires_python = {
        item.strip()
        for item in fields.get("requires-python", [""])[0].split(",")
        if item.strip()
    }
    locked_python = {
        item.strip() for item in lock["python"].split(",") if item.strip()
    }
    if requires_python != locked_python:
        raise ValueError("wheel Python requirement differs from frozen lock")
    dependencies = sorted(fields.get("requires-dist", []))
    if not dependencies:
        raise ValueError("wheel dependency metadata is unexpectedly empty")
    return {
        "ok": True,
        "distribution": lock["distribution"],
        "version": lock["version"],
        "wheel_sha256": digest,
        "required_runtime_modules": len(REQUIRED_MEMBERS),
        "declared_dependency_count": len(dependencies),
        "dependency_values_omitted": True,
        "credentials_used": False,
        "runtime_executed": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("wheel", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.wheel), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        raise
