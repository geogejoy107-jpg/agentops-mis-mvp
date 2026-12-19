#!/usr/bin/env python3
"""Verify Template HTTP security headers and machine scope separation."""

from __future__ import annotations

import argparse
import hmac
import http.cookiejar
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

from agentops_mis_core import human_auth as core_human_auth


def request_json(
    method: str,
    base_url: str,
    path: str,
    body: dict[str, Any] | None = None,
    token: str | None = None,
    *,
    request_headers: dict[str, str] | None = None,
    opener: urllib.request.OpenerDirector | None = None,
) -> tuple[int, dict[str, Any], dict[str, str]]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    headers.update(request_headers or {})
    request = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=data,
        method=method,
        headers=headers,
    )
    try:
        response = (
            opener.open(request, timeout=20)
            if opener is not None
            else urllib.request.urlopen(request, timeout=20)
        )
    except urllib.error.HTTPError as exc:
        response = exc
    try:
        raw = response.read().decode("utf-8")
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"body_omitted": True}
        return response.status, payload, {
            key.lower(): value for key, value in response.headers.items()
        }
    finally:
        response.close()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def environment_opt_in(name: str) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return False
    require(raw in {"1", "true", "yes", "on"}, f"{name} must be an explicit true opt-in")
    return True


def admin_headers(admin_key: str | None) -> dict[str, str]:
    return {"X-AgentOps-Admin-Key": admin_key} if admin_key else {}


def enroll(
    base_url: str,
    agent_id: str,
    scopes: list[str],
    *,
    admin_key: str | None,
) -> tuple[str, str]:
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
        request_headers=admin_headers(admin_key),
    )
    require(status == 201, f"enrollment failed: {status} {payload}")
    token = str(payload.get("token") or "")
    token_id = str((payload.get("enrollment") or {}).get("token_id") or payload.get("token_id") or "")
    require(bool(token and token_id), "enrollment did not return bounded credentials")
    return token, token_id


def revoke(base_url: str, token_id: str, *, admin_key: str | None) -> None:
    status, _, _ = request_json(
        "POST",
        base_url,
        "/api/agent-gateway/enrollment/revoke",
        {"token_id": token_id},
        request_headers=admin_headers(admin_key),
    )
    require(status == 200, "temporary enrollment could not be revoked")


def human_auth_preflight(
    base_url: str,
    *,
    username: str,
    password: str,
    owner_setup_code: str | None,
    allow_owner_bootstrap: bool,
) -> dict[str, Any]:
    require(bool(username and password), "human smoke credentials are required")
    status, auth_status, _ = request_json(
        "GET",
        base_url,
        "/api/human-auth/status",
    )
    require(status == 200, f"human auth status failed: {status}")
    require(
        auth_status.get("required") is True,
        "human auth must be enabled for the template CSRF acceptance",
    )
    if auth_status.get("bootstrap_required") is True:
        require(
            allow_owner_bootstrap,
            "owner bootstrap is disabled by default; use only a temporary or explicitly authorized origin",
        )
        require(bool(owner_setup_code), "owner setup code is required for bootstrap")
    return auth_status


def human_session(
    base_url: str,
    *,
    username: str,
    password: str,
    owner_setup_code: str | None,
    auth_status: dict[str, Any],
) -> tuple[urllib.request.OpenerDirector, str]:
    require(bool(username and password), "human smoke credentials are required")
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    if auth_status.get("bootstrap_required") is True:
        path = "/api/human-auth/bootstrap"
        body = {
            "setup_code": owner_setup_code,
            "username": username,
            "display_name": "Template HTTP Smoke",
            "password": password,
        }
        expected_status = 201
    else:
        path = "/api/human-auth/login"
        body = {"username": username, "password": password}
        expected_status = 200
    status, payload, _ = request_json(
        "POST",
        base_url,
        path,
        body,
        request_headers={"Origin": base_url.rstrip("/")},
        opener=opener,
    )
    csrf = str(payload.get("csrf_token") or "")
    session_token = next(
        (
            cookie.value
            for cookie in jar
            if cookie.name == core_human_auth.SESSION_COOKIE and cookie.value
        ),
        "",
    )
    expected_csrf = core_human_auth.csrf_token(session_token) if session_token else ""
    try:
        require(
            status == expected_status
            and bool(csrf and expected_csrf)
            and hmac.compare_digest(csrf, expected_csrf),
            f"human session authentication failed: {status}",
        )
        require(bool(session_token), "human session cookie missing")
    except BaseException as acquisition_error:
        if session_token and expected_csrf:
            try:
                logout_human_session(base_url, opener, expected_csrf)
            except Exception as cleanup_error:
                if hasattr(acquisition_error, "add_note"):
                    acquisition_error.add_note(
                        "partial human session cleanup failed: "
                        f"{type(cleanup_error).__name__}: {cleanup_error}"
                    )
        raise
    return opener, csrf


def logout_human_session(
    base_url: str,
    opener: urllib.request.OpenerDirector,
    csrf: str,
) -> None:
    status, payload, _ = request_json(
        "POST",
        base_url,
        "/api/human-auth/logout",
        {},
        request_headers={
            "Origin": base_url.rstrip("/"),
            "X-AgentOps-CSRF": csrf,
        },
        opener=opener,
    )
    require(
        status == 200,
        "temporary human session could not be closed: "
        f"status={status} error={payload.get('error')}",
    )


Cleanup = tuple[str, Callable[[], None]]


def run_cleanups(cleanups: list[Cleanup]) -> list[str]:
    failures: list[str] = []
    for resource, cleanup in reversed(cleanups):
        try:
            cleanup()
        except Exception as exc:
            failures.append(f"{resource}={type(exc).__name__}: {exc}")
    return failures


def smoke(
    base_url: str,
    *,
    human_username: str,
    human_password: str,
    owner_setup_code: str | None = None,
    admin_key: str | None = None,
    allow_owner_bootstrap: bool = False,
) -> dict[str, Any]:
    require(
        bool(human_username and human_password),
        "human smoke credentials are required",
    )
    anonymous_status, anonymous_payload, _ = request_json(
        "GET", base_url, "/api/v1/templates/health"
    )
    require(
        anonymous_status == 401
        and anonymous_payload.get("error") == "human_auth_required",
        "anonymous template health did not fail closed with human_auth_required",
    )
    auth_status = human_auth_preflight(
        base_url,
        username=human_username,
        password=human_password,
        owner_setup_code=owner_setup_code,
        allow_owner_bootstrap=allow_owner_bootstrap,
    )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    cleanups: list[Cleanup] = []
    body_error: BaseException | None = None
    try:
        reader, reader_id = enroll(
            base_url,
            f"agt_template_reader_{stamp}",
            ["agents:heartbeat", "templates:read", "audit:write"],
            admin_key=admin_key,
        )
        cleanups.append(
            (
                "reader_enrollment",
                lambda token_id=reader_id: revoke(
                    base_url, token_id, admin_key=admin_key
                ),
            )
        )
        writer, writer_id = enroll(
            base_url,
            f"agt_template_writer_{stamp}",
            ["agents:heartbeat", "templates:read", "templates:write", "audit:write"],
            admin_key=admin_key,
        )
        cleanups.append(
            (
                "writer_enrollment",
                lambda token_id=writer_id: revoke(
                    base_url, token_id, admin_key=admin_key
                ),
            )
        )
        browser, csrf = human_session(
            base_url,
            username=human_username,
            password=human_password,
            owner_setup_code=owner_setup_code,
            auth_status=auth_status,
        )
        cleanups.append(
            (
                "human_session",
                lambda opener=browser, token=csrf: logout_human_session(
                    base_url, opener, token
                ),
            )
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
        missing_csrf_status, missing_csrf_payload, _ = request_json(
            "POST",
            base_url,
            "/api/v1/templates/manifests",
            {"manifest": {}},
            request_headers={"Origin": base_url.rstrip("/")},
            opener=browser,
        )
        require(
            missing_csrf_status == 403
            and missing_csrf_payload.get("error") == "csrf_validation_failed",
            "human template write without CSRF was not rejected by Core auth",
        )
        human_write_status, human_write_payload, _ = request_json(
            "POST",
            base_url,
            "/api/v1/templates/manifests",
            {"manifest": {}},
            request_headers={
                "Origin": base_url.rstrip("/"),
                "X-AgentOps-CSRF": csrf,
            },
            opener=browser,
        )
        require(
            human_write_status == 400
            and str(human_write_payload.get("error") or "").startswith("template."),
            "valid human session plus CSRF did not reach typed manifest validation",
        )
        return {
            "anonymous_status": anonymous_status,
            "anonymous_error": anonymous_payload.get("error"),
            "reader_status": read_status,
            "reader_write_status": reader_write_status,
            "writer_validation_status": writer_write_status,
            "human_missing_csrf_status": missing_csrf_status,
            "human_csrf_validation_status": human_write_status,
            "security_headers": True,
            "template_scopes_separate": True,
            "anonymous_template_health_rejected": True,
            "human_session_csrf_required": True,
            "machine_bearer_csrf_not_required": True,
            "credential_values_omitted": True,
            "raw_prompt_response_omitted": True,
        }
    except BaseException as exc:
        body_error = exc
        raise
    finally:
        cleanup_failures = run_cleanups(cleanups)
        if cleanup_failures:
            message = "template HTTP smoke cleanup failed: " + "; ".join(
                cleanup_failures
            )
            if body_error is not None:
                if hasattr(body_error, "add_note"):
                    body_error.add_note(message)
            else:
                raise RuntimeError(message)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8787")
    args = parser.parse_args()
    human_username = os.environ.get("AGENTOPS_TEMPLATE_HTTP_SMOKE_USERNAME", "owner").strip()
    human_password = os.environ.get("AGENTOPS_TEMPLATE_HTTP_SMOKE_PASSWORD", "")
    owner_setup_code = (
        os.environ.get("AGENTOPS_TEMPLATE_HTTP_SMOKE_OWNER_SETUP_CODE", "").strip()
        or os.environ.get("AGENTOPS_OWNER_SETUP_CODE", "").strip()
        or None
    )
    admin_key = (
        os.environ.get("AGENTOPS_TEMPLATE_HTTP_SMOKE_ADMIN_KEY", "").strip()
        or os.environ.get("AGENTOPS_ADMIN_KEY", "").strip()
        or None
    )
    allow_owner_bootstrap = environment_opt_in(
        "AGENTOPS_TEMPLATE_HTTP_SMOKE_ALLOW_OWNER_BOOTSTRAP"
    )
    print(
        json.dumps(
            {
                "ok": True,
                "operation": "template_platform_http_smoke",
                "evidence": smoke(
                    args.base_url,
                    human_username=human_username,
                    human_password=human_password,
                    owner_setup_code=owner_setup_code,
                    admin_key=admin_key,
                    allow_owner_bootstrap=allow_owner_bootstrap,
                ),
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
