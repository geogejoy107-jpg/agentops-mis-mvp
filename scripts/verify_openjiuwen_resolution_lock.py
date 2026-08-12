#!/usr/bin/env python3
"""Validate or install one exact openJiuwen target lock in an isolated venv."""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "template_runtime/openjiuwen-resolution-lock-matrix-v1.json"


def load_target(target_id: str) -> dict:
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    if lock.get("installable_lock") is not True:
        raise ValueError("openJiuwen target matrix is not installable")
    matches = [target for target in lock.get("targets", ()) if target.get("target_id") == target_id]
    if len(matches) != 1:
        raise ValueError("target lock is missing or duplicated")
    target = matches[0]
    if target.get("package_count") != len(target.get("packages", ())):
        raise ValueError("target package count drifted")
    for package in target["packages"]:
        url = str(package.get("url") or "")
        digest = str(package.get("sha256") or "")
        if urlparse(url).scheme != "https" or len(digest) != 64:
            raise ValueError("target artifact is not URL/hash locked")
        int(digest, 16)
    return target


def require_current_host(target: dict) -> None:
    expected_python = target["python"]
    current_python = f"{sys.version_info.major}.{sys.version_info.minor}"
    target_id = target["target_id"]
    if current_python != expected_python:
        raise RuntimeError(f"target requires Python {expected_python}, got {current_python}")
    if target_id.startswith("darwin-arm64-"):
        expected = ("Darwin", "arm64")
    elif target_id.startswith("linux-x86_64-"):
        expected = ("Linux", "x86_64")
    else:
        raise RuntimeError("target platform is unsupported")
    if (platform.system(), platform.machine()) != expected:
        raise RuntimeError(f"target requires {expected}, got {(platform.system(), platform.machine())}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()
    target = load_target(args.target)
    require_current_host(target)
    if args.validate_only:
        print(json.dumps({"ok": True, "target": args.target, "packages": target["package_count"]}))
        return 0
    with tempfile.TemporaryDirectory(prefix=f"openjiuwen-lock-{args.target}-") as directory:
        root = Path(directory)
        environment = root / "venv"
        uv = shutil.which("uv")
        if uv:
            subprocess.run(
                [uv, "venv", "--python", sys.executable, "--clear", str(environment)],
                check=True,
            )
        else:
            venv.EnvBuilder(with_pip=True, clear=True).create(environment)
        requirements = root / "requirements.txt"
        requirements.write_text(
            "".join(
                f"{package['url']}#sha256={package['sha256']}\n"
                for package in target["packages"]
            ),
            encoding="utf-8",
        )
        python = environment / ("Scripts/python.exe" if platform.system() == "Windows" else "bin/python")
        if uv:
            install = [
                uv, "pip", "install", "--python", str(python),
                "--no-deps", "--require-hashes", "-r", str(requirements),
            ]
        else:
            install = [
                str(python), "-m", "pip", "install",
                "--disable-pip-version-check", "--no-deps", "--require-hashes",
                "-r", str(requirements),
            ]
        subprocess.run(install, check=True)
        completed = subprocess.run(
            [
                str(python), "-c",
                "import importlib.metadata; import openjiuwen; "
                "print(importlib.metadata.version('openjiuwen'))",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        if completed.stdout.strip() != "0.1.16":
            raise RuntimeError("isolated openJiuwen version readback drifted")
    print(json.dumps({"ok": True, "target": args.target, "packages": target["package_count"], "imported": "openjiuwen==0.1.16"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
