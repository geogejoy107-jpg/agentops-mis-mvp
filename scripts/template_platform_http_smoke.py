#!/usr/bin/env python3
"""Verify Template HTTP security headers and machine scope separation."""

from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any


def request_json(
    method: str,
    base_url: str,
    path: str,
    body: dict[str, Any] | None = None,
    token: str | None = None,
) -> tuple[int, dict[str, Any], dict[str, str]]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=data,
        method=method,
        headers=headers,
    )
    try:
        response = urllib.request.urlopen(request, timeout=20)
    except urllib.error.HTTPError as exc:
        response = exc
    raw = response.read().decode("utf-8")
    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        payload = {"body_omitted": True}
    return response.status, payload, {key.lower(): value for key, value in response.headers.items()}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def enroll(base_url: str, agent_id: str, scopes: list[str]) -> tuple[str, str]:
    status, payload, _ = request_json(
        "POST",
        base_url,
        "/api/agent-gateway/enrollment/create",
        {
            "agent_id": agent_id,
            "display_name": "Template HTTP Smoke",
            "workspace_id": "local-demo",
            "scopes": scopes,
            "expires_in_seconds": 300,
            "heartbeat_timeout_sec": 60,
        },
    )
    require(status == 201, f"enrollment failed: {status} {payload}")
    token = str(payload.get("token") or "")
    token_id = str((payload.get("enrollment") or {}).get("token_id") or payload.get("token_id") or "")
    require(bool(token and token_id), "enrollment did not return bounded credentials")
    return token, token_id


def revoke(base_url: str, token_id: str) -> None:
    status, _, _ = request_json(
        "POST",
        base_url,
        "/api/agent-gateway/enrollment/revoke",
        {"token_id": token_id},
    )
    require(status == 200, "temporary enrollment could not be revoked")


def smoke(base_url: str) -> dict[str, Any]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    reader, reader_id = enroll(
        base_url,
        f"agt_template_reader_{stamp}",
        ["agents:heartbeat", "templates:read", "audit:write"],
    )
    writer, writer_id = enroll(
        base_url,
        f"agt_template_writer_{stamp}",
        ["agents:heartbeat", "templates:read", "templates:write", "audit:write"],
    )
    try:
        anonymous_status, _, _ = request_json(
            "GET", base_url, "/api/v1/templates/health"
        )
        read_status, read_payload, headers = request_json(
            "GET", base_url, "/api/v1/templates/health", token=reader
        )
        require(read_status == 200, f"template read scope rejected: {read_status}")
        require(read_payload.get("status") == "ready", "template health is not ready")
        for name in (
            "content-security-policy",
            "x-content-type-options",
            "x-frame-options",
            "referrer-policy",
            "permissions-policy",
        ):
            require(bool(headers.get(name)), f"security header missing: {name}")

        reader_write_status, _, _ = request_json(
            "POST",
            base_url,
            "/api/v1/templates/manifests",
            {"manifest": {}},
            reader,
        )
        writer_write_status, writer_payload, _ = request_json(
            "POST",
            base_url,
            "/api/v1/templates/manifests",
            {"manifest": {}},
            writer,
        )
        require(reader_write_status == 403, "read-only token performed template write")
        require(
            writer_write_status == 400
            and str(writer_payload.get("error") or "").startswith("template."),
            "write token did not reach typed manifest validation",
        )
        return {
            "anonymous_status": anonymous_status,
            "reader_status": read_status,
            "reader_write_status": reader_write_status,
            "writer_validation_status": writer_write_status,
            "security_headers": True,
            "template_scopes_separate": True,
            "credential_values_omitted": True,
            "raw_prompt_response_omitted": True,
        }
    finally:
        revoke(base_url, reader_id)
        revoke(base_url, writer_id)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8787")
    args = parser.parse_args()
    print(
        json.dumps(
            {
                "ok": True,
                "operation": "template_platform_http_smoke",
                "evidence": smoke(args.base_url),
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        raise
