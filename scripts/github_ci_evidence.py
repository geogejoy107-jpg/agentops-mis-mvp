#!/usr/bin/env python3
"""Shared read-only GitHub CI evidence helpers for release gates.

Only a completed attempt of the canonical workflow, for the exact push branch
and commit, with every canonical job completed successfully is authoritative.
Public HTML and the current GitHub Actions environment are retained solely as
diagnostics; neither can produce a successful release-gate conclusion.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any


CANONICAL_REPOSITORY = "geogejoy107-jpg/agentops-mis-mvp"
CANONICAL_WORKFLOW_NAME = "AgentOps MIS CI"
CANONICAL_WORKFLOW_PATH = ".github/workflows/ci.yml"
CANONICAL_WORKFLOW_EVENT = "push"
CANONICAL_REQUIRED_JOB_CONTEXTS = frozenset(
    {
        "Template Platform / Python 3.11",
        "Template Platform / Python 3.14",
        "Template Platform exact C0 / Python 3.11",
        "Template Platform exact C0 / Python 3.14",
        "Runtime compatibility (Python 3.10)",
        "Runtime compatibility (Python 3.11)",
        "Relay recovery on real Linux systemd",
        "Relay production install and systemd recovery on real Linux",
        "Backend deterministic smokes",
        "UI build",
    }
)
MAX_PUBLIC_HTML_BYTES = 1_048_576

SAFE_DIAGNOSTIC_CODES = frozenset(
    {
        "attempt_changed",
        "attempt_invalid",
        "canonical_repository_mismatch",
        "empty_actions_page",
        "event_mismatch",
        "github_cli_decode_error",
        "github_cli_failed",
        "github_cli_timeout",
        "github_cli_unavailable",
        "head_branch_mismatch",
        "head_or_branch_empty",
        "head_sha_mismatch",
        "public_http_read_failed",
        "public_http_payload_too_large",
        "repo_unavailable",
        "run_id_changed",
        "run_id_invalid",
        "run_not_object",
        "workflow_descriptor_not_object",
        "workflow_id_invalid",
        "workflow_id_mismatch",
        "workflow_name_mismatch",
        "workflow_not_active",
        "workflow_path_mismatch",
    }
)


def redact(text: str) -> str:
    """Return only bounded, process-owned diagnostic codes.

    Pattern substitution is not a sufficient boundary for arbitrary GitHub CLI
    or HTTP text: an unknown token shape can still be reflected.  Composite
    internal validation failures are comma-separated, so preserve them only
    when every atom is from the fixed allowlist.
    """

    atoms = text.split(",")
    if (
        atoms
        and len(text) <= 512
        and all(atom in SAFE_DIAGNOSTIC_CODES for atom in atoms)
    ):
        return ",".join(atoms)
    return "external_diagnostic_omitted"


def run(root: Path, args: list[str], *, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, stdout="", stderr="github_cli_timeout")
    except UnicodeError:
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="github_cli_decode_error")
    except OSError:
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="github_cli_unavailable")
    except subprocess.SubprocessError:
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="github_cli_failed")


def _is_positive_int(value: object) -> bool:
    return type(value) is int and value > 0


def _error_result(source: str, status: str, error: str | None = None, **extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "source": source,
        "status": status,
        "conclusion": None,
        "head_matches": False,
        "canonical_evidence": False,
    }
    if error:
        result["error"] = redact(error)
    result.update(extra)
    return result


def ci_from_env(head_sha: str) -> dict[str, Any] | None:
    """Return a non-authoritative observation of the current Actions run."""

    if os.environ.get("GITHUB_ACTIONS", "").lower() != "true":
        return None
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    server_url = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    github_sha = os.environ.get("GITHUB_SHA", "")
    if not repo or not run_id:
        return None
    return {
        "source": "github_actions_env_diagnostic",
        "status": "in_progress",
        "conclusion": None,
        "url": f"{server_url.rstrip('/')}/{repo}/actions/runs/{run_id}",
        "head_sha": github_sha,
        "head_matches": github_sha == head_sha,
        "workflow": os.environ.get("GITHUB_WORKFLOW") or None,
        "workflow_ref": os.environ.get("GITHUB_WORKFLOW_REF") or None,
        "event": os.environ.get("GITHUB_EVENT_NAME") or None,
        "head_branch": os.environ.get("GITHUB_REF_NAME") or None,
        "attempt": os.environ.get("GITHUB_RUN_ATTEMPT") or None,
        "canonical_evidence": False,
        "diagnostic_only": True,
    }


def validate_workflow_descriptor(payload: object) -> tuple[int | None, list[str]]:
    """Validate the repository workflow descriptor returned by GitHub's API."""

    failures: list[str] = []
    if not isinstance(payload, dict):
        return None, ["workflow_descriptor_not_object"]
    workflow_id = payload.get("id")
    if not _is_positive_int(workflow_id):
        failures.append("workflow_id_invalid")
    if payload.get("name") != CANONICAL_WORKFLOW_NAME:
        failures.append("workflow_name_mismatch")
    if payload.get("path") != CANONICAL_WORKFLOW_PATH:
        failures.append("workflow_path_mismatch")
    if payload.get("state") != "active":
        failures.append("workflow_not_active")
    return workflow_id if _is_positive_int(workflow_id) else None, failures


def _run_identity_failures(
    item: object,
    *,
    head_sha: str,
    branch: str,
    workflow_id: int,
) -> list[str]:
    if not isinstance(item, dict):
        return ["run_not_object"]
    failures: list[str] = []
    if item.get("headSha") != head_sha:
        failures.append("head_sha_mismatch")
    if item.get("headBranch") != branch:
        failures.append("head_branch_mismatch")
    if item.get("event") != CANONICAL_WORKFLOW_EVENT:
        failures.append("event_mismatch")
    if item.get("workflowName") != CANONICAL_WORKFLOW_NAME:
        failures.append("workflow_name_mismatch")
    if item.get("workflowDatabaseId") != workflow_id:
        failures.append("workflow_id_mismatch")
    if not _is_positive_int(item.get("databaseId")):
        failures.append("run_id_invalid")
    if not _is_positive_int(item.get("attempt")):
        failures.append("attempt_invalid")
    return failures


def select_canonical_run(
    runs: object,
    *,
    head_sha: str,
    branch: str,
    workflow_id: int,
) -> tuple[dict[str, Any] | None, str, int]:
    """Select exactly one canonical run or fail closed on absence/ambiguity."""

    if not isinstance(runs, list):
        return None, "run_list_not_array", 0
    matches = [
        item
        for item in runs
        if not _run_identity_failures(
            item,
            head_sha=head_sha,
            branch=branch,
            workflow_id=workflow_id,
        )
    ]
    if not matches:
        return None, "not_found_for_canonical_identity", 0
    if len(matches) != 1:
        return None, "ambiguous_canonical_runs", len(matches)
    return matches[0], "selected", 1


def validate_required_jobs(jobs: object) -> dict[str, Any]:
    """Validate one and only one successful job for every canonical context."""

    if not isinstance(jobs, list):
        return {
            "ok": False,
            "required": sorted(CANONICAL_REQUIRED_JOB_CONTEXTS),
            "observed": [],
            "missing": sorted(CANONICAL_REQUIRED_JOB_CONTEXTS),
            "duplicates": [],
            "not_successful": [],
            "unexpected": [],
            "malformed_entries": 1,
        }

    names: list[str] = []
    malformed = 0
    states: dict[str, list[tuple[object, object]]] = {}
    for job in jobs:
        if not isinstance(job, dict) or not isinstance(job.get("name"), str):
            malformed += 1
            continue
        name = job["name"]
        names.append(name)
        states.setdefault(name, []).append((job.get("status"), job.get("conclusion")))

    counts = Counter(names)
    missing = sorted(CANONICAL_REQUIRED_JOB_CONTEXTS - set(names))
    duplicates = sorted(name for name in CANONICAL_REQUIRED_JOB_CONTEXTS if counts[name] != 1 and counts[name] > 1)
    unexpected = sorted(set(names) - CANONICAL_REQUIRED_JOB_CONTEXTS)
    not_successful = sorted(
        name
        for name in CANONICAL_REQUIRED_JOB_CONTEXTS
        if counts[name] == 1 and states[name][0] != ("completed", "success")
    )
    return {
        "ok": not missing and not duplicates and not not_successful and not unexpected and malformed == 0,
        "required": sorted(CANONICAL_REQUIRED_JOB_CONTEXTS),
        "observed": sorted(names),
        "missing": missing,
        "duplicates": duplicates,
        "not_successful": not_successful,
        "unexpected": unexpected,
        "malformed_entries": malformed,
    }


def _json_payload(proc: subprocess.CompletedProcess[str]) -> object | None:
    try:
        return json.loads(proc.stdout or "")
    except (json.JSONDecodeError, TypeError):
        return None


def ci_from_gh(root: Path, head_sha: str, branch: str) -> dict[str, Any]:
    """Read and verify canonical exact-head workflow evidence through ``gh``."""

    gh = shutil.which("gh")
    if not gh:
        return _error_result("gh_unavailable", "not_available")
    repo = repo_from_git_remote(root)
    if not repo:
        return _error_result("gh_repository", "not_available", "repo_unavailable")
    if repo != CANONICAL_REPOSITORY:
        return _error_result(
            "gh_repository",
            "identity_mismatch",
            "canonical_repository_mismatch",
            observed_repository=repo,
            canonical_repository=CANONICAL_REPOSITORY,
        )
    if not head_sha or not branch:
        return _error_result("gh_canonical_workflow", "invalid_query", "head_or_branch_empty")

    workflow_filename = urllib.parse.quote(
        Path(CANONICAL_WORKFLOW_PATH).name,
        safe="",
    )
    workflow_endpoint = f"repos/{repo}/actions/workflows/{workflow_filename}"
    descriptor_proc = run(
        root,
        [gh, "api", "--hostname", "github.com", workflow_endpoint],
        timeout=15,
    )
    if descriptor_proc.returncode != 0:
        return _error_result(
            "gh_workflow_error",
            "not_available",
            (descriptor_proc.stderr or descriptor_proc.stdout or "gh workflow lookup failed").strip(),
            repository=repo,
            workflow_path=CANONICAL_WORKFLOW_PATH,
        )
    descriptor = _json_payload(descriptor_proc)
    workflow_id, descriptor_failures = validate_workflow_descriptor(descriptor)
    if descriptor_failures or workflow_id is None:
        return _error_result(
            "gh_workflow_identity",
            "identity_mismatch",
            ",".join(descriptor_failures),
            repository=repo,
            workflow_path=CANONICAL_WORKFLOW_PATH,
        )

    list_proc = run(
        root,
        [
            gh,
            "run",
            "list",
            "--repo",
            f"github.com/{repo}",
            "--workflow",
            str(workflow_id),
            "--branch",
            branch,
            "--commit",
            head_sha,
            "--event",
            CANONICAL_WORKFLOW_EVENT,
            "--limit",
            "100",
            "--json",
            "attempt,conclusion,createdAt,databaseId,event,headBranch,headSha,"
            "status,updatedAt,url,workflowDatabaseId,workflowName",
        ],
        timeout=20,
    )
    if list_proc.returncode != 0:
        return _error_result(
            "gh_error",
            "not_available",
            (list_proc.stderr or list_proc.stdout or "gh run list failed").strip(),
            repository=repo,
            workflow_path=CANONICAL_WORKFLOW_PATH,
        )
    runs = _json_payload(list_proc)
    selected, selection_status, match_count = select_canonical_run(
        runs,
        head_sha=head_sha,
        branch=branch,
        workflow_id=workflow_id,
    )
    if selected is None:
        return _error_result(
            "gh_run_list",
            selection_status,
            repository=repo,
            workflow=CANONICAL_WORKFLOW_NAME,
            workflow_path=CANONICAL_WORKFLOW_PATH,
            event=CANONICAL_WORKFLOW_EVENT,
            head_sha=head_sha,
            head_branch=branch,
            canonical_match_count=match_count,
            recent_runs_checked=len(runs) if isinstance(runs, list) else 0,
        )

    run_id = selected["databaseId"]
    attempt = selected["attempt"]
    view_proc = run(
        root,
        [
            gh,
            "run",
            "view",
            str(run_id),
            "--repo",
            f"github.com/{repo}",
            "--attempt",
            str(attempt),
            "--json",
            "attempt,conclusion,databaseId,event,headBranch,headSha,jobs,status,url,workflowDatabaseId,workflowName",
        ],
        timeout=30,
    )
    if view_proc.returncode != 0:
        return _error_result(
            "gh_run_view_error",
            "not_available",
            (view_proc.stderr or view_proc.stdout or "gh run view failed").strip(),
            repository=repo,
            database_id=run_id,
            attempt=attempt,
        )
    viewed = _json_payload(view_proc)
    identity_failures = _run_identity_failures(
        viewed,
        head_sha=head_sha,
        branch=branch,
        workflow_id=workflow_id,
    )
    if isinstance(viewed, dict):
        if viewed.get("databaseId") != run_id:
            identity_failures.append("run_id_changed")
        if viewed.get("attempt") != attempt:
            identity_failures.append("attempt_changed")
    if identity_failures:
        return _error_result(
            "gh_run_view_identity",
            "identity_mismatch",
            ",".join(sorted(set(identity_failures))),
            repository=repo,
            database_id=run_id,
            attempt=attempt,
        )

    assert isinstance(viewed, dict)  # guaranteed by _run_identity_failures
    jobs = validate_required_jobs(viewed.get("jobs"))
    run_success = viewed.get("status") == "completed" and viewed.get("conclusion") == "success"
    canonical_evidence = run_success and jobs["ok"] is True
    return {
        "source": "gh_canonical_workflow",
        "status": viewed.get("status") or "unknown",
        # Never expose a successful top-level conclusion unless the fixed job
        # set for this exact attempt is also complete and successful.
        "conclusion": "success" if canonical_evidence else None,
        "observed_conclusion": viewed.get("conclusion") or None,
        "url": viewed.get("url") or selected.get("url"),
        "repository": repo,
        "head_sha": viewed.get("headSha"),
        "head_matches": viewed.get("headSha") == head_sha,
        "head_branch": viewed.get("headBranch"),
        "workflow": viewed.get("workflowName"),
        "workflow_path": CANONICAL_WORKFLOW_PATH,
        "workflow_database_id": workflow_id,
        "event": viewed.get("event"),
        "attempt": attempt,
        "database_id": run_id,
        "canonical_match_count": 1,
        "canonical_evidence": canonical_evidence,
        "required_jobs": jobs,
    }


def repo_from_git_remote(root: Path) -> str | None:
    proc = run(root, ["git", "remote", "get-url", "origin"], timeout=10)
    if proc.returncode != 0:
        return None
    remote = (proc.stdout or "").strip()
    patterns = [
        r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?$",
        r"https://github\.com/([^/\s]+/[^/\s]+?)(?:\.git)?$",
    ]
    for pattern in patterns:
        match = re.search(pattern, remote)
        if match:
            return match.group(1)
    return None


def fetch_url(url: str, *, timeout: int = 20) -> tuple[str | None, str | None]:
    headers = {
        "Accept": "text/html,application/xhtml+xml",
        "User-Agent": "agentops-mis-ci-evidence-smoke",
    }
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            body = res.read(MAX_PUBLIC_HTML_BYTES + 1)
            if len(body) > MAX_PUBLIC_HTML_BYTES:
                return None, "public_http_payload_too_large"
            return body.decode("utf-8", errors="replace"), None
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, ValueError):
        return None, "public_http_read_failed"


def extract_action_run_ids(page_html: str) -> list[str]:
    ids: list[str] = []
    for match in re.finditer(r"/actions/runs/([0-9]+)", page_html):
        run_id = match.group(1)
        if run_id not in ids:
            ids.append(run_id)
    return ids


def parse_run_page_for_head_success(run_html: str, *, head_sha: str) -> dict[str, Any]:
    """Return HTML diagnostics without ever asserting authoritative success.

    Rendered HTML does not reliably bind workflow path, event, branch, attempt,
    and the complete job set.  A page containing a SHA and the word ``Success``
    is therefore intentionally insufficient for a release gate.
    """

    text = html.unescape(run_html)
    head_matches = bool(head_sha) and head_sha in text
    return {
        "status": "html_unverified" if head_matches else "not_found_for_head",
        "conclusion": None,
        "head_matches": head_matches,
        "head_sha": head_sha if head_matches else None,
        "canonical_evidence": False,
        "diagnostic_only": True,
        "reason": "public_html_cannot_bind_canonical_workflow_attempt_and_jobs",
    }


def ci_from_public_html(
    root: Path,
    head_sha: str,
    branch: str,
    *,
    repo: str | None = None,
) -> dict[str, Any]:
    """Collect a non-authoritative public HTML diagnostic observation."""

    repo = repo or repo_from_git_remote(root)
    if not repo:
        return _error_result(
            "github_public_html_diagnostic",
            "not_available",
            "repo_unavailable",
            diagnostic_only=True,
        )
    query = urllib.parse.quote(
        f"workflow:{CANONICAL_WORKFLOW_PATH} branch:{branch} "
        f"event:{CANONICAL_WORKFLOW_EVENT}",
        safe="",
    )
    actions_url = f"https://github.com/{repo}/actions?query={query}"
    actions_html, actions_error = fetch_url(actions_url)
    if actions_error or not actions_html:
        return _error_result(
            "github_public_html_diagnostic",
            "not_available",
            actions_error or "empty_actions_page",
            url=actions_url,
            diagnostic_only=True,
        )
    candidates = extract_action_run_ids(actions_html)[:10]
    error_count = 0
    for run_id in candidates:
        run_url = f"https://github.com/{repo}/actions/runs/{run_id}"
        run_html, run_error = fetch_url(run_url)
        if run_error or not run_html:
            error_count += 1
            continue
        parsed = parse_run_page_for_head_success(run_html, head_sha=head_sha)
        if parsed.get("head_matches") is True:
            return {
                "source": "github_public_html_diagnostic",
                **parsed,
                "url": run_url,
                "recent_runs_checked": len(candidates),
            }
    return _error_result(
        "github_public_html_diagnostic",
        "not_found_for_head",
        url=actions_url,
        recent_runs_checked=len(candidates),
        public_html_error_count=error_count,
        diagnostic_only=True,
    )


def _green(ci: dict[str, Any]) -> bool:
    return (
        ci.get("canonical_evidence") is True
        and ci.get("head_matches") is True
        and ci.get("status") == "completed"
        and ci.get("conclusion") == "success"
    )


def ci_status(root: Path, head_sha: str, branch: str, *, required_before_ready: bool = False) -> dict[str, Any]:
    """Return canonical GitHub CI evidence, fail-closed on every other source."""

    environment = ci_from_env(head_sha)
    ci = ci_from_gh(root, head_sha, branch)
    if environment is not None:
        ci["current_actions_environment"] = environment
    if not _green(ci) and ci.get("source") in {
        "gh_error",
        "gh_unavailable",
        "gh_workflow_error",
        "gh_repository",
    }:
        ci["public_html_diagnostic"] = ci_from_public_html(root, head_sha, branch)
    if required_before_ready:
        ci["required_before_ready"] = not _green(ci)
    return ci


__all__ = [
    "CANONICAL_REPOSITORY",
    "CANONICAL_REQUIRED_JOB_CONTEXTS",
    "CANONICAL_WORKFLOW_EVENT",
    "CANONICAL_WORKFLOW_NAME",
    "CANONICAL_WORKFLOW_PATH",
    "ci_from_env",
    "ci_from_gh",
    "ci_from_public_html",
    "ci_status",
    "extract_action_run_ids",
    "parse_run_page_for_head_success",
    "redact",
    "repo_from_git_remote",
    "select_canonical_run",
    "validate_required_jobs",
    "validate_workflow_descriptor",
]
