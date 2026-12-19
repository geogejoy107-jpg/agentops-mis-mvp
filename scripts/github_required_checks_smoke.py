#!/usr/bin/env python3
"""Verify GitHub branch protection requires every canonical CI check.

This smoke is read-only. It reads branch protection for the target branch and
verifies that the complete release-critical job set is required with strict
up-to-date enforcement enabled.  Repository, branch, and required contexts are
fixed here; ambient environment variables cannot redirect or weaken the gate.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any, Mapping

from github_ci_evidence import CANONICAL_REPOSITORY, CANONICAL_REQUIRED_JOB_CONTEXTS


DEFAULT_REPO = CANONICAL_REPOSITORY
DEFAULT_BRANCH = "main"
REQUIRED_CONTEXTS = CANONICAL_REQUIRED_JOB_CONTEXTS
_SAFE_DIAGNOSTIC_MESSAGES = frozenset(
    {
        "Branch not protected",
        "Not Found",
        "Resource not accessible by integration",
        "branch_protection_http_error",
        "branch_protection_payload_not_object",
        "branch_protection_payload_too_large",
        "branch_protection_read_unavailable",
        "github_token_required",
    }
)


def require(condition: bool, message: str, failures: list[str]) -> None:
    if not condition:
        failures.append(message)


def gh_token() -> str | None:
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    gh = shutil.which("gh")
    if not gh:
        return None
    try:
        proc = subprocess.run(
            [gh, "auth", "token", "--hostname", "github.com"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    if proc.returncode != 0:
        return None
    token = (proc.stdout or "").strip()
    return token or None


def bounded_failure_payload(message: str, exc: BaseException) -> dict[str, str]:
    """Describe an external read failure without echoing URLs or credentials."""

    error_types = [type(exc).__name__]
    reason = getattr(exc, "reason", None)
    if isinstance(reason, BaseException):
        error_types.append(type(reason).__name__)
    return {
        "message": message,
        "error_type": ":".join(error_types),
    }


def safe_diagnostic_message(payload: Mapping[str, Any]) -> str:
    """Return only a fixed diagnostic; external response text is untrusted."""

    message = payload.get("message")
    if type(message) is str and message in _SAFE_DIAGNOSTIC_MESSAGES:
        return message
    return "branch_protection_http_error"


def fetch_protection(repo: str, branch: str, token: str | None) -> tuple[int, dict[str, Any]]:
    url = f"https://api.github.com/repos/{repo}/branches/{branch}/protection"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "agentops-mis-required-checks-smoke",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=30) as res:
            raw = res.read(1_048_577)
            if len(raw) > 1_048_576:
                return 0, {
                    "message": "branch_protection_payload_too_large",
                    "error_type": "PayloadLimitExceeded",
                }
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                return 0, {
                    "message": "branch_protection_payload_not_object",
                    "error_type": type(payload).__name__,
                }
            return res.status, payload
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(65_536).decode("utf-8", errors="replace")
            decoded = json.loads(raw)
        except Exception:
            decoded = {}
        return exc.code, {
            "message": safe_diagnostic_message(
                decoded if isinstance(decoded, dict) else {}
            ),
            "error_type": type(exc).__name__,
        }
    except Exception as exc:
        return 0, bounded_failure_payload(
            "branch_protection_read_unavailable",
            exc,
        )


def protection_checks(payload: dict[str, Any]) -> set[str]:
    status = payload.get("required_status_checks")
    if not isinstance(status, dict):
        return set()
    raw_contexts = status.get("contexts")
    raw_checks = status.get("checks")
    if not isinstance(raw_contexts, list):
        raw_contexts = []
    if not isinstance(raw_checks, list):
        raw_checks = []
    contexts = {
        item for item in raw_contexts if type(item) is str
    }
    for item in raw_checks:
        if not isinstance(item, dict):
            continue
        context = item.get("context")
        if type(context) is str:
            contexts.add(context)
    return contexts


def protection_failures(status: int, payload: object) -> tuple[list[str], set[str]]:
    """Return fail-closed validation failures for a branch-protection read."""

    failures: list[str] = []
    if not isinstance(payload, dict):
        return ["branch protection payload must be an object"], set()
    require(
        status == 200,
        f"branch protection read failed for {DEFAULT_REPO}:{DEFAULT_BRANCH}: "
        f"status={status} message={safe_diagnostic_message(payload)}",
        failures,
    )
    required_status_checks = payload.get("required_status_checks")
    if not isinstance(required_status_checks, dict):
        required_status_checks = {}
        failures.append("required status checks configuration is missing")
    raw_contexts = required_status_checks.get("contexts")
    raw_checks = required_status_checks.get("checks")
    require(
        isinstance(raw_contexts, list),
        "required status check contexts must be an array",
        failures,
    )
    require(
        isinstance(raw_checks, list),
        "required status check app bindings must be an array",
        failures,
    )
    if isinstance(raw_contexts, list):
        require(
            all(type(item) is str for item in raw_contexts),
            "required status check context entries must be strings",
            failures,
        )
    if isinstance(raw_checks, list):
        require(
            all(
                isinstance(item, dict) and type(item.get("context")) is str
                for item in raw_checks
            ),
            "required status check app bindings must contain string contexts",
            failures,
        )
    contexts = protection_checks(payload)
    missing = sorted(REQUIRED_CONTEXTS - contexts)
    unexpected_count = len(contexts - REQUIRED_CONTEXTS)
    require(
        required_status_checks.get("strict") is True,
        "required status checks must require branches to be up to date before merge",
        failures,
    )
    require(not missing, f"missing required status checks: {missing}", failures)
    require(
        unexpected_count == 0,
        f"unexpected required status checks: count={unexpected_count}",
        failures,
    )
    require(
        isinstance(payload.get("allow_force_pushes"), dict)
        and payload["allow_force_pushes"].get("enabled") is False,
        "force pushes must be disabled for the protected branch",
        failures,
    )
    require(
        isinstance(payload.get("allow_deletions"), dict)
        and payload["allow_deletions"].get("enabled") is False,
        "branch deletions must be disabled for the protected branch",
        failures,
    )
    return failures, contexts


def safe_protection_output(
    contexts: set[str],
    required_status_checks: object,
) -> dict[str, Any]:
    """Project only fixed contexts and normalized scalars into public output."""

    settings = (
        required_status_checks
        if isinstance(required_status_checks, dict)
        else {}
    )
    return {
        "observed_contexts": sorted(contexts & REQUIRED_CONTEXTS),
        "unexpected_context_count": len(contexts - REQUIRED_CONTEXTS),
        "strict": settings.get("strict") is True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--allow-ci-permission-limited",
        action="store_true",
        help="Deprecated diagnostic flag. Permission-limited reads still fail closed.",
    )
    args = parser.parse_args()
    repo = DEFAULT_REPO
    branch = DEFAULT_BRANCH
    expected = REQUIRED_CONTEXTS
    token = gh_token()
    failures: list[str] = []

    require(bool(token), "GitHub token is required to read branch protection", failures)
    if token:
        status, payload = fetch_protection(repo, branch, token)
    else:
        status, payload = 0, {
            "message": "github_token_required",
            "error_type": "MissingCredential",
        }
    payload_dict = payload if isinstance(payload, dict) else {}
    validation_failures, contexts = protection_failures(status, payload)
    failures.extend(validation_failures)
    payload_message = payload_dict.get("message")
    ci_permission_limited = (
        status == 403
        and type(payload_message) is str
        and payload_message == "Resource not accessible by integration"
    )
    required_status_checks_raw = payload_dict.get("required_status_checks")
    required_status_checks = (
        required_status_checks_raw
        if isinstance(required_status_checks_raw, dict)
        else {}
    )
    safe_observation = safe_protection_output(
        contexts,
        required_status_checks,
    )

    output = {
        "ok": not failures,
        "operation": "github_required_checks_smoke",
        "repo": repo,
        "branch": branch,
        "required_contexts": sorted(expected),
        **safe_observation,
        "branch_protected": status == 200,
        "verification_mode": (
            "ci_permission_limited_fail_closed"
            if ci_permission_limited
            else (
                "external_read_unavailable_fail_closed"
                if status == 0
                else "live_branch_protection_read"
            )
        ),
        "permission_limited": ci_permission_limited,
        "permission_override_requested": args.allow_ci_permission_limited,
        "permission_note": (
            "GitHub Actions token cannot read branch protection; the gate "
            "remains failed until an authenticated live read succeeds."
            if ci_permission_limited
            else None
        ),
        "safety": {
            "read_only": True,
            "github_settings_mutated": False,
            "token_omitted": True,
        },
        "failures": failures,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
