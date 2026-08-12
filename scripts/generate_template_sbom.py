#!/usr/bin/env python3
"""Generate the deterministic Template Platform CycloneDX candidate SBOM."""

from __future__ import annotations

import base64
import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
LOCKFILE = ROOT / "ui/start-building-app/package-lock.json"
OPENJIUWEN_LOCK = ROOT / "template_runtime/openjiuwen-lock-v1.json"
OPENJIUWEN_RESOLUTION = ROOT / "template_runtime/openjiuwen-resolution-lock-matrix-v1.json"
DEFAULT_OUTPUT = ROOT / "docs/templates/platform/SBOM_CANDIDATE_V1.json"
SOURCE_COMMIT_SENTINEL = "generated-at-exact-candidate-commit"


def package_name(path: str, value: dict) -> str:
    if value.get("name"):
        return str(value["name"])
    marker = "node_modules/"
    if marker not in path:
        raise ValueError(f"package name unavailable for {path}")
    return path.rsplit(marker, 1)[1]


def integrity_hash(value: str | None) -> list[dict[str, str]]:
    if not value or "-" not in value:
        return []
    algorithm, encoded = value.split("-", 1)
    supported = {"sha256": "SHA-256", "sha384": "SHA-384", "sha512": "SHA-512"}
    if algorithm not in supported:
        return []
    try:
        content = base64.b64decode(encoded, validate=True).hex()
    except Exception as exc:
        raise ValueError("invalid package-lock integrity value") from exc
    return [{"alg": supported[algorithm], "content": content}]


def npm_component(path: str, value: dict) -> dict:
    name = package_name(path, value)
    version = str(value.get("version") or "")
    if not version:
        raise ValueError(f"package version unavailable for {path}")
    encoded = quote(name, safe="@/")
    path_ref = hashlib.sha256(path.encode("utf-8")).hexdigest()
    component = {
        "type": "library",
        "bom-ref": f"urn:agentops:npm:{path_ref}",
        "name": name,
        "version": version,
        "purl": f"pkg:npm/{encoded}@{version}",
        "scope": "optional" if value.get("optional") else "required",
        "properties": [
            {"name": "agentops.lockfile_path", "value": path},
            {"name": "agentops.dev_dependency", "value": str(bool(value.get("dev"))).lower()},
        ],
    }
    hashes = integrity_hash(value.get("integrity"))
    if hashes:
        component["hashes"] = hashes
    if value.get("license"):
        component["licenses"] = [{"license": {"name": str(value["license"])}}]
    if value.get("resolved"):
        component["externalReferences"] = [
            {"type": "distribution", "url": str(value["resolved"])}
        ]
    return component


def _git(*args: str) -> bytes:
    completed = subprocess.run(
        ["git", *args], cwd=ROOT, check=False, capture_output=True,
    )
    if completed.returncode != 0:
        raise ValueError("exact Git source object is unavailable")
    return completed.stdout


def exact_source_inputs(source_commit: str) -> tuple[dict, dict, dict]:
    """Read release inputs from the current exact Git object, never caller text."""

    head = _git("rev-parse", "HEAD^{commit}").decode().strip()
    resolved = _git("rev-parse", f"{source_commit}^{{commit}}").decode().strip()
    if source_commit != head or resolved != source_commit:
        raise ValueError("--source-commit must equal the current exact existing Git commit")
    script = Path(__file__).resolve()
    script_relative = script.relative_to(ROOT).as_posix()
    if script.read_bytes() != _git("show", f"{source_commit}:{script_relative}"):
        raise ValueError("tracked SBOM generator drifted from exact commit")
    paths = (LOCKFILE, OPENJIUWEN_LOCK, OPENJIUWEN_RESOLUTION)
    values = []
    for path in paths:
        relative = path.relative_to(ROOT).as_posix()
        content = _git("show", f"{source_commit}:{relative}")
        if path.read_bytes() != content:
            raise ValueError(f"tracked SBOM input drifted from exact commit: {relative}")
        values.append(json.loads(content))
    return tuple(values)  # type: ignore[return-value]


def python_component(
    value: dict, *, upstream: dict, resolution: dict, target: dict
) -> dict:
    name = str(value.get("name") or "")
    version = str(value.get("version") or "")
    digest = str(value.get("sha256") or "")
    url = str(value.get("url") or "")
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name)
        or not version
        or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        or not url.startswith("https://files.pythonhosted.org/")
    ):
        raise ValueError("openJiuwen resolution component is invalid")
    normalized = name.lower().replace("_", "-")
    component = {
        "type": "library",
        "bom-ref": "urn:agentops:pypi:"
        + hashlib.sha256(
            f"{target['target_id']}\0{normalized}\0{version}\0{url}".encode()
        ).hexdigest(),
        "name": name,
        "version": version,
        "purl": f"pkg:pypi/{quote(normalized, safe='-._~')}@{version}",
        "hashes": [{"alg": "SHA-256", "content": digest}],
        "scope": "optional",
        "externalReferences": [{"type": "distribution", "url": url}],
        "properties": [
            {"name": "agentops.python_resolution_lock", "value": resolution["contract_version"]},
            {"name": "agentops.requested", "value": str(bool(value.get("requested"))).lower()},
            {"name": "agentops.installable_lock", "value": "true"},
            {"name": "agentops.target_id", "value": target["target_id"]},
            {"name": "agentops.python", "value": target["python"]},
            {"name": "agentops.platform_tags", "value": ",".join(target["platform_tags"])},
        ],
    }
    if normalized == "openjiuwen":
        if version != upstream["version"] or digest != upstream["wheel"]["sha256"]:
            raise ValueError("openJiuwen resolution does not match the frozen direct wheel")
        component["externalReferences"].insert(
            0, {"type": "vcs", "url": upstream["source"]["repository"]}
        )
        component["properties"].extend([
            {"name": "agentops.source_tag", "value": upstream["source"]["tag"]},
            {"name": "agentops.source_tag_object", "value": upstream["source"]["tag_object"]},
            {"name": "agentops.source_commit", "value": upstream["source"]["commit"]},
            {"name": "agentops.upstream_python", "value": upstream["python"]},
        ])
    return component


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-commit")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if args.source_commit is not None and not re.fullmatch(
        r"[0-9a-f]{40}", args.source_commit
    ):
        parser.error("--source-commit must be an exact lowercase 40-hex commit")
    source_commit = args.source_commit or SOURCE_COMMIT_SENTINEL
    output = args.output.resolve()
    if args.source_commit:
        package_lock, upstream, resolution = exact_source_inputs(source_commit)
    else:
        package_lock = json.loads(LOCKFILE.read_text(encoding="utf-8"))
        upstream = json.loads(OPENJIUWEN_LOCK.read_text(encoding="utf-8"))
        resolution = json.loads(OPENJIUWEN_RESOLUTION.read_text(encoding="utf-8"))
    if (
        resolution.get("canonical") is not False
        or resolution.get("installable_lock") is not True
        or int(resolution.get("target_count", -1)) != len(resolution.get("targets", ()))
    ):
        raise ValueError("openJiuwen platform resolution candidate boundary is invalid")
    components = [
        {
            "type": "application",
            "bom-ref": "pkg:pypi/agentops-mis-cli@0.1.0",
            "name": "agentops-mis-cli",
            "version": "0.1.0",
            "purl": "pkg:pypi/agentops-mis-cli@0.1.0",
            "properties": [{"name": "agentops.dependencies", "value": "stdlib-only"}],
        },
    ]
    python = [
        python_component(
            item, upstream=upstream, resolution=resolution, target=target
        )
        for target in resolution["targets"]
        for item in target["packages"]
    ]
    python.sort(key=lambda item: item["bom-ref"])
    if len({item["bom-ref"] for item in python}) != len(python):
        raise ValueError("openJiuwen resolution contains duplicate Python components")
    components.extend(python)
    npm = [
        npm_component(path, value)
        for path, value in package_lock.get("packages", {}).items()
        if path
    ]
    npm.sort(key=lambda item: item["bom-ref"])
    components.extend(npm)
    source_digests = {
        "package_lock_sha256": hashlib.sha256(LOCKFILE.read_bytes()).hexdigest(),
        "openjiuwen_lock_sha256": hashlib.sha256(OPENJIUWEN_LOCK.read_bytes()).hexdigest(),
        "openjiuwen_resolution_sha256": hashlib.sha256(
            OPENJIUWEN_RESOLUTION.read_bytes()
        ).hexdigest(),
    }
    bom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": "urn:uuid:00000000-0000-4000-8000-000000000001",
        "version": 1,
        "metadata": {
            "timestamp": "2026-08-12T00:00:00Z",
            "tools": {
                "components": [
                    {
                        "type": "application",
                        "name": "agentops-template-sbom-generator",
                        "version": "1.0.0",
                    }
                ]
            },
            "component": {
                "type": "application",
                "bom-ref": "pkg:generic/agentops-mis-template-platform@1.0.0-candidate",
                "name": "agentops-mis-template-platform",
                "version": "1.0.0-candidate",
                "properties": [
                    {"name": "agentops.canonical", "value": "false"},
                    {
                        "name": "agentops.source_commit",
                        "value": source_commit,
                    },
                ],
            },
        },
        "components": components,
        "properties": [
            {"name": key, "value": value} for key, value in sorted(source_digests.items())
        ]
        + [
            {"name": "agentops.component_count", "value": str(len(components))},
            {
                "name": "agentops.candidate_note",
                "value": "Exact source object; Python closure is hash-locked per supported runtime target.",
            },
            {
                "name": "agentops.python_resolution_limitations",
                "value": json.dumps(resolution["limitations"], sort_keys=True, separators=(",", ":")),
            },
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(bom, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    artifact_hash = hashlib.sha256(output.read_bytes()).hexdigest()
    print(json.dumps({
        "ok": True,
        "components": len(components),
        "source_commit": source_commit,
        "output": str(output),
        "sha256": artifact_hash,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
