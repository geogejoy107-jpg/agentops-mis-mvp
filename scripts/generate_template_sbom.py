#!/usr/bin/env python3
"""Generate the deterministic Template Platform CycloneDX candidate SBOM."""

from __future__ import annotations

import base64
import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
LOCKFILE = ROOT / "ui/start-building-app/package-lock.json"
OPENJIUWEN_LOCK = ROOT / "template_runtime/openjiuwen-lock-v1.json"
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
    package_lock = json.loads(LOCKFILE.read_text(encoding="utf-8"))
    upstream = json.loads(OPENJIUWEN_LOCK.read_text(encoding="utf-8"))
    components = [
        {
            "type": "application",
            "bom-ref": "pkg:pypi/agentops-mis-cli@0.1.0",
            "name": "agentops-mis-cli",
            "version": "0.1.0",
            "purl": "pkg:pypi/agentops-mis-cli@0.1.0",
            "properties": [{"name": "agentops.dependencies", "value": "stdlib-only"}],
        },
        {
            "type": "library",
            "bom-ref": f"pkg:pypi/openjiuwen@{upstream['version']}",
            "name": "openjiuwen",
            "version": upstream["version"],
            "purl": f"pkg:pypi/openjiuwen@{upstream['version']}",
            "hashes": [
                {"alg": "SHA-256", "content": upstream["wheel"]["sha256"]}
            ],
            "scope": "optional",
            "externalReferences": [
                {"type": "vcs", "url": upstream["source"]["repository"]},
                {
                    "type": "distribution",
                    "url": "https://pypi.org/project/openjiuwen/"
                    + upstream["version"]
                    + "/",
                },
            ],
            "properties": [
                {"name": "agentops.source_tag", "value": upstream["source"]["tag"]},
                {"name": "agentops.source_tag_object", "value": upstream["source"]["tag_object"]},
                {"name": "agentops.source_commit", "value": upstream["source"]["commit"]},
                {"name": "agentops.python", "value": upstream["python"]},
            ],
        },
    ]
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
                "value": "Regenerate commit and artifact checksums on the exact release candidate.",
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
