#!/usr/bin/env python3
"""Offline contract tests for canonical GitHub CI evidence parsing."""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import urllib.error
from pathlib import Path
from unittest.mock import patch

import github_ci_evidence as evidence
from github_ci_evidence import (
    CANONICAL_REQUIRED_JOB_CONTEXTS,
    CANONICAL_REPOSITORY,
    CANONICAL_WORKFLOW_EVENT,
    CANONICAL_WORKFLOW_NAME,
    CANONICAL_WORKFLOW_PATH,
    extract_action_run_ids,
    parse_run_page_for_head_success,
    redact,
    select_canonical_run,
    validate_required_jobs,
    validate_workflow_descriptor,
)
from github_required_checks_smoke import (
    DEFAULT_BRANCH,
    DEFAULT_REPO,
    REQUIRED_CONTEXTS,
    fetch_protection,
    gh_token,
    protection_failures,
    safe_protection_output,
)
from merge_readiness_status_smoke import (
    current_state_from_final_section,
    current_status_from_header,
)


ROOT = Path(__file__).resolve().parents[1]
LEGACY_CHECKLIST = ROOT / "docs/V1_5_MERGE_READINESS_CHECKLIST.md"
HEAD = "1bdcf5bdab3cd5656febca40cbf30efc70027275"
BRANCH = "integration/template-platform-int002"
WORKFLOW_ID = 778899
RUN_ID = 28034175584
ATTEMPT = 2
EXPECTED_CONTEXTS = frozenset(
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
CANONICAL_JOB_IDS = (
    "template-platform-python",
    "template-platform-exact-c0",
    "worker-python-compatibility",
    "relay-linux-systemd",
    "relay-linux-production-install",
    "backend-deterministic",
    "ui-build",
)


def contexts_from_workflow_source(workflow_text: str) -> frozenset[str]:
    """Expand the canonical job-name matrices from the checked-in workflow."""

    contexts: set[str] = set()
    for job_id in CANONICAL_JOB_IDS:
        match = re.search(
            rf"(?ms)^  {re.escape(job_id)}:\n(?P<body>.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)",
            workflow_text,
        )
        if not match:
            continue
        body = match.group("body")
        name_match = re.search(r"(?m)^    name: (.+)$", body)
        if not name_match:
            continue
        name = name_match.group(1).strip()
        if "${{ matrix.python-version }}" not in name:
            contexts.add(name)
            continue
        matrix_match = re.search(
            r'(?ms)^        python-version:\n(?P<versions>(?:          - "[^"]+"\n)+)',
            body,
        )
        if not matrix_match:
            continue
        versions = re.findall(r'^          - "([^"]+)"$', matrix_match.group("versions"), re.MULTILINE)
        contexts.update(name.replace("${{ matrix.python-version }}", version) for version in versions)
    return frozenset(contexts)


def completed_jobs(*, failed: str | None = None, omit: str | None = None) -> list[dict[str, object]]:
    return [
        {
            "name": name,
            "status": "completed",
            "conclusion": "failure" if name == failed else "success",
        }
        for name in sorted(EXPECTED_CONTEXTS)
        if name != omit
    ]


def canonical_run(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "attempt": ATTEMPT,
        "conclusion": "success",
        "databaseId": RUN_ID,
        "event": CANONICAL_WORKFLOW_EVENT,
        "headBranch": BRANCH,
        "headSha": HEAD,
        "jobs": completed_jobs(),
        "status": "completed",
        "url": f"https://github.com/example/repo/actions/runs/{RUN_ID}",
        "workflowDatabaseId": WORKFLOW_ID,
        "workflowName": CANONICAL_WORKFLOW_NAME,
    }
    payload.update(overrides)
    return payload


def completed(stdout: object, returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess[str]:
    raw = stdout if isinstance(stdout, str) else json.dumps(stdout)
    return subprocess.CompletedProcess(["gh"], returncode, stdout=raw, stderr=stderr)


class FakeHTTPResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = io.BytesIO(body)
        self.status = status

    def __enter__(self) -> "FakeHTTPResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        return self._body.read(size)


def main() -> int:
    failures: list[str] = []
    actions_html = """
    <a href="/geogejoy107-jpg/agentops-mis-mvp/actions/runs/28034175584">run</a>
    <a href="/geogejoy107-jpg/agentops-mis-mvp/actions/runs/28034175584">duplicate</a>
    <a href="/geogejoy107-jpg/agentops-mis-mvp/actions/runs/28034111999">older</a>
    """
    ids = extract_action_run_ids(actions_html)
    if ids != ["28034175584", "28034111999"]:
        failures.append(f"unexpected run ids: {ids}")

    # Public HTML can never bind the workflow path, event, attempt, and exact
    # job suite.  Even a full SHA plus a success-looking string must fail.
    fuzzy_success_html = f"<title>Unrelated Workflow</title><div>{HEAD}</div><div>Status Success</div>"
    fuzzy = parse_run_page_for_head_success(fuzzy_success_html, head_sha=HEAD)
    if fuzzy.get("conclusion") is not None or fuzzy.get("canonical_evidence") is not False:
        failures.append(f"HTML fuzzy success must be diagnostic-only: {fuzzy}")
    short_only = parse_run_page_for_head_success("<div>1bdcf5b</div><div>Status Success</div>", head_sha=HEAD)
    if short_only.get("head_matches") is not False:
        failures.append(f"short sha must not match the exact head: {short_only}")

    descriptor = {
        "id": WORKFLOW_ID,
        "name": CANONICAL_WORKFLOW_NAME,
        "path": CANONICAL_WORKFLOW_PATH,
        "state": "active",
    }
    descriptor_id, descriptor_errors = validate_workflow_descriptor(descriptor)
    if descriptor_id != WORKFLOW_ID or descriptor_errors:
        failures.append(f"canonical workflow descriptor rejected: {descriptor_errors}")
    for label, override in (
        ("wrong_name", {"name": "Lightweight CI"}),
        ("wrong_path", {"path": ".github/workflows/lightweight.yml"}),
        ("disabled", {"state": "disabled_manually"}),
    ):
        candidate = {**descriptor, **override}
        _, errors = validate_workflow_descriptor(candidate)
        if not errors:
            failures.append(f"{label} workflow descriptor was accepted")

    selected, status, count = select_canonical_run(
        [canonical_run()], head_sha=HEAD, branch=BRANCH, workflow_id=WORKFLOW_ID
    )
    if selected is None or status != "selected" or count != 1:
        failures.append(f"canonical run selection failed: {status}/{count}")
    for label, override in (
        ("unrelated_workflow", {"workflowName": "Lightweight CI"}),
        ("wrong_workflow_id", {"workflowDatabaseId": WORKFLOW_ID + 1}),
        ("wrong_event", {"event": "pull_request"}),
        ("wrong_branch", {"headBranch": "main"}),
        ("wrong_head", {"headSha": "0" * 40}),
        ("invalid_attempt", {"attempt": 0}),
    ):
        rejected, rejected_status, _ = select_canonical_run(
            [canonical_run(**override)],
            head_sha=HEAD,
            branch=BRANCH,
            workflow_id=WORKFLOW_ID,
        )
        if rejected is not None or rejected_status != "not_found_for_canonical_identity":
            failures.append(f"{label} run was accepted: {rejected_status}")
    _, ambiguous_status, ambiguous_count = select_canonical_run(
        [canonical_run(), canonical_run(databaseId=RUN_ID + 1)],
        head_sha=HEAD,
        branch=BRANCH,
        workflow_id=WORKFLOW_ID,
    )
    if ambiguous_status != "ambiguous_canonical_runs" or ambiguous_count != 2:
        failures.append(f"ambiguous runs did not fail closed: {ambiguous_status}/{ambiguous_count}")

    if CANONICAL_REQUIRED_JOB_CONTEXTS != EXPECTED_CONTEXTS:
        failures.append(
            "canonical required contexts drifted: "
            f"{sorted(CANONICAL_REQUIRED_JOB_CONTEXTS ^ EXPECTED_CONTEXTS)}"
        )
    job_success = validate_required_jobs(completed_jobs())
    if job_success.get("ok") is not True:
        failures.append(f"complete canonical job set rejected: {job_success}")
    missing_name = "Template Platform exact C0 / Python 3.14"
    missing = validate_required_jobs(completed_jobs(omit=missing_name))
    if missing.get("ok") is not False or missing_name not in missing.get("missing", []):
        failures.append(f"missing required job was accepted: {missing}")
    failed_name = "Runtime compatibility (Python 3.11)"
    failed = validate_required_jobs(completed_jobs(failed=failed_name))
    if failed.get("ok") is not False or failed_name not in failed.get("not_successful", []):
        failures.append(f"failed required job was accepted: {failed}")
    duplicate = validate_required_jobs(completed_jobs() + [completed_jobs()[0]])
    if duplicate.get("ok") is not False or not duplicate.get("duplicates"):
        failures.append(f"duplicate required job was accepted: {duplicate}")
    unexpected_name = "Lightweight green shortcut"
    unexpected = validate_required_jobs(
        completed_jobs()
        + [{"name": unexpected_name, "status": "completed", "conclusion": "success"}]
    )
    if unexpected.get("ok") is not False or unexpected_name not in unexpected.get("unexpected", []):
        failures.append(f"unexpected workflow job was accepted: {unexpected}")

    protected_payload = {
        "required_status_checks": {
            "strict": True,
            "contexts": sorted(EXPECTED_CONTEXTS),
            "checks": [],
        },
        "allow_force_pushes": {"enabled": False},
        "allow_deletions": {"enabled": False},
    }
    protection_ok, observed_contexts = protection_failures(200, protected_payload)
    if protection_ok or observed_contexts != EXPECTED_CONTEXTS:
        failures.append(f"complete branch protection rejected: {protection_ok}")
    weak_payload = json.loads(json.dumps(protected_payload))
    weak_payload["required_status_checks"]["contexts"].remove(missing_name)
    protection_weak, _ = protection_failures(200, weak_payload)
    if not any("missing required status checks" in item for item in protection_weak):
        failures.append(f"weak branch protection was accepted: {protection_weak}")
    reflected_success_secret = "fixture-success-body-secret-must-not-escape"
    extra_payload = json.loads(json.dumps(protected_payload))
    extra_payload["required_status_checks"]["contexts"].append(
        reflected_success_secret
    )
    protection_extra, extra_contexts = protection_failures(200, extra_payload)
    safe_extra_output = safe_protection_output(
        extra_contexts,
        extra_payload["required_status_checks"],
    )
    if (
        not any("unexpected required status checks: count=1" in item for item in protection_extra)
        or reflected_success_secret in json.dumps(protection_extra)
        or reflected_success_secret in json.dumps(safe_extra_output)
        or safe_extra_output.get("unexpected_context_count") != 1
    ):
        failures.append(
            "extra branch-protection context was accepted or reflected: "
            f"failures={protection_extra} output={safe_extra_output}"
        )
    malformed_nested_rejected = True
    for nested_key in ("contexts", "checks"):
        malformed_payload = json.loads(json.dumps(protected_payload))
        malformed_payload["required_status_checks"][nested_key] = 7
        try:
            malformed_failures, _ = protection_failures(200, malformed_payload)
        except Exception as exc:
            failures.append(
                f"malformed {nested_key} raised {type(exc).__name__}"
            )
            malformed_nested_rejected = False
            continue
        if not malformed_failures:
            failures.append(f"malformed {nested_key} was accepted")
            malformed_nested_rejected = False
    permission_limited, _ = protection_failures(
        403,
        {"message": "Resource not accessible by integration"},
    )
    if not permission_limited:
        failures.append("permission-limited branch-protection read did not fail closed")
    with patch(
        "github_required_checks_smoke.urllib.request.urlopen",
        side_effect=urllib.error.URLError(TimeoutError("secret network detail")),
    ):
        network_status, network_payload = fetch_protection(
            DEFAULT_REPO,
            DEFAULT_BRANCH,
            "fixture-token-not-a-secret",
        )
    network_failures, _ = protection_failures(network_status, network_payload)
    if (
        network_status != 0
        or network_payload.get("message") != "branch_protection_read_unavailable"
        or network_payload.get("error_type") != "URLError:TimeoutError"
        or "secret network detail" in json.dumps(network_payload)
        or not network_failures
    ):
        failures.append(
            "network failure was not bounded and rejected: "
            f"status={network_status} payload={network_payload}"
        )
    bounded_payload_rejections = True
    for label, body, expected_message in (
        ("malformed_json", b"{", "branch_protection_read_unavailable"),
        ("non_object", b"[]", "branch_protection_payload_not_object"),
        (
            "oversized",
            b"x" * 1_048_577,
            "branch_protection_payload_too_large",
        ),
    ):
        with patch(
            "github_required_checks_smoke.urllib.request.urlopen",
            return_value=FakeHTTPResponse(body),
        ):
            bounded_status, bounded_payload = fetch_protection(
                DEFAULT_REPO,
                DEFAULT_BRANCH,
                "fixture-token-not-a-secret",
            )
        bounded_failures, _ = protection_failures(
            bounded_status,
            bounded_payload,
        )
        if (
            bounded_status != 0
            or bounded_payload.get("message") != expected_message
            or not bounded_failures
        ):
            failures.append(
                f"{label} branch-protection payload did not fail closed: "
                f"status={bounded_status} payload={bounded_payload}"
            )
            bounded_payload_rejections = False
    reflected_secret = "fixture-http-body-secret-must-not-escape"
    reflected_error = urllib.error.HTTPError(
        "https://api.github.com/fixed-fixture",
        500,
        "fixture error",
        None,
        io.BytesIO(json.dumps({"message": reflected_secret}).encode("utf-8")),
    )
    with patch(
        "github_required_checks_smoke.urllib.request.urlopen",
        side_effect=reflected_error,
    ):
        reflected_status, reflected_payload = fetch_protection(
            DEFAULT_REPO,
            DEFAULT_BRANCH,
            "fixture-token-not-a-secret",
        )
    reflected_failures, _ = protection_failures(
        reflected_status,
        reflected_payload,
    )
    if (
        reflected_status != 500
        or reflected_payload.get("message") != "branch_protection_http_error"
        or reflected_secret in json.dumps(reflected_payload)
        or reflected_secret in json.dumps(reflected_failures)
        or not reflected_failures
    ):
        failures.append(
            "HTTP error body was reflected into diagnostics: "
            f"status={reflected_status} payload={reflected_payload}"
        )
    with (
        patch(
            "github_required_checks_smoke.shutil.which",
            return_value="/usr/local/bin/gh",
        ),
        patch(
            "github_required_checks_smoke.subprocess.run",
            return_value=completed("fixture-cli-error-must-not-be-a-token", 1),
        ),
    ):
        failed_cli_token = gh_token()
    if failed_cli_token is not None:
        failures.append("failed gh auth command stdout was accepted as a token")
    with (
        patch(
            "github_required_checks_smoke.shutil.which",
            return_value="/usr/local/bin/gh",
        ),
        patch(
            "github_required_checks_smoke.subprocess.run",
            side_effect=UnicodeDecodeError("utf-8", b"x", 0, 1, "fixture"),
        ),
    ):
        decode_failure_token = gh_token()
    if decode_failure_token is not None:
        failures.append("gh auth decode failure produced a token")
    with (
        patch.dict(os.environ, {"GH_TOKEN": "", "GITHUB_TOKEN": ""}),
        patch("github_required_checks_smoke.shutil.which", return_value=None),
    ):
        missing_token = gh_token()
    if missing_token is not None:
        failures.append("missing credential unexpectedly produced a token")
    required_source = (ROOT / "scripts/github_required_checks_smoke.py").read_text(encoding="utf-8")
    if "AGENTOPS_REQUIRED_CHECKS" in required_source:
        failures.append("ambient AGENTOPS_REQUIRED_CHECKS override remains in the canonical gate")
    if (
        REQUIRED_CONTEXTS != EXPECTED_CONTEXTS
        or DEFAULT_REPO != "geogejoy107-jpg/agentops-mis-mvp"
        or DEFAULT_BRANCH != "main"
    ):
        failures.append("branch-protection target or canonical context set drifted")

    # The production collector must query a fixed workflow path/event/head/
    # branch, bind the exact attempt on the second read, and expose success only
    # after the full canonical job set validates.
    responses = [
        completed(descriptor),
        completed([canonical_run()]),
        completed(canonical_run()),
    ]
    calls: list[list[str]] = []

    def fake_run(_root: Path, args: list[str], *, timeout: int = 15) -> subprocess.CompletedProcess[str]:
        del timeout
        calls.append(args)
        return responses.pop(0)

    with (
        patch.object(evidence.shutil, "which", return_value="/usr/local/bin/gh"),
        patch.object(evidence, "repo_from_git_remote", return_value=CANONICAL_REPOSITORY),
        patch.object(evidence, "run", side_effect=fake_run),
    ):
        collected = evidence.ci_from_gh(ROOT, HEAD, BRANCH)
    if collected.get("canonical_evidence") is not True or collected.get("conclusion") != "success":
        failures.append(f"canonical collector did not produce success: {collected}")
    joined_calls = [" ".join(call) for call in calls]
    command_requirements = (
        f"actions/workflows/{Path(CANONICAL_WORKFLOW_PATH).name}",
        "--hostname github.com",
        f"--repo github.com/{CANONICAL_REPOSITORY}",
        f"--workflow {WORKFLOW_ID}",
        f"--branch {BRANCH}",
        f"--commit {HEAD}",
        f"--event {CANONICAL_WORKFLOW_EVENT}",
        f"--attempt {ATTEMPT}",
    )
    for requirement in command_requirements:
        if not any(requirement in command for command in joined_calls):
            failures.append(f"canonical gh query missing binding: {requirement}")

    with (
        patch.object(evidence.shutil, "which", return_value="/usr/local/bin/gh"),
        patch.object(evidence, "repo_from_git_remote", return_value="attacker/fork"),
        patch.object(evidence, "run") as unexpected_remote_read,
    ):
        wrong_repository = evidence.ci_from_gh(ROOT, HEAD, BRANCH)
    if (
        wrong_repository.get("canonical_evidence") is not False
        or wrong_repository.get("status") != "identity_mismatch"
        or unexpected_remote_read.call_count != 0
    ):
        failures.append(f"non-canonical repository was accepted: {wrong_repository}")

    # A successful workflow conclusion cannot mask a missing critical job.
    missing_responses = [
        completed(descriptor),
        completed([canonical_run()]),
        completed(canonical_run(jobs=completed_jobs(omit=missing_name))),
    ]
    with (
        patch.object(evidence.shutil, "which", return_value="/usr/local/bin/gh"),
        patch.object(evidence, "repo_from_git_remote", return_value=CANONICAL_REPOSITORY),
        patch.object(evidence, "run", side_effect=lambda *_args, **_kwargs: missing_responses.pop(0)),
    ):
        missing_collected = evidence.ci_from_gh(ROOT, HEAD, BRANCH)
    if missing_collected.get("conclusion") is not None or missing_collected.get("canonical_evidence") is not False:
        failures.append(f"missing job leaked green conclusion: {missing_collected}")

    changed_attempt_responses = [
        completed(descriptor),
        completed([canonical_run()]),
        completed(canonical_run(attempt=ATTEMPT + 1)),
    ]
    with (
        patch.object(evidence.shutil, "which", return_value="/usr/local/bin/gh"),
        patch.object(evidence, "repo_from_git_remote", return_value=CANONICAL_REPOSITORY),
        patch.object(
            evidence,
            "run",
            side_effect=lambda *_args, **_kwargs: changed_attempt_responses.pop(0),
        ),
    ):
        changed_attempt = evidence.ci_from_gh(ROOT, HEAD, BRANCH)
    if (
        changed_attempt.get("conclusion") is not None
        or changed_attempt.get("canonical_evidence") is not False
        or "attempt_changed" not in str(changed_attempt.get("error"))
    ):
        failures.append(f"run-view attempt drift was accepted: {changed_attempt}")

    cli_failures_bounded = True
    for label, raised, expected_code in (
        (
            "timeout",
            subprocess.TimeoutExpired(["gh", "api"], 1),
            "github_cli_timeout",
        ),
        (
            "decode",
            UnicodeDecodeError("utf-8", b"x", 0, 1, "fixture-secret-decode-detail"),
            "github_cli_decode_error",
        ),
        (
            "unavailable",
            OSError("fixture-secret-os-detail"),
            "github_cli_unavailable",
        ),
        (
            "subprocess",
            subprocess.SubprocessError("fixture-secret-subprocess-detail"),
            "github_cli_failed",
        ),
    ):
        with patch.object(evidence.subprocess, "run", side_effect=raised):
            bounded_proc = evidence.run(ROOT, ["gh", "api"], timeout=1)
        if (
            bounded_proc.returncode == 0
            or bounded_proc.stdout
            or bounded_proc.stderr != expected_code
            or "fixture-secret" in (bounded_proc.stderr or "")
        ):
            failures.append(
                f"{label} gh process failure was not bounded: "
                f"rc={bounded_proc.returncode} stderr={bounded_proc.stderr!r}"
            )
            cli_failures_bounded = False

    reflected_cli_secret = "opaque-secret-shape-must-not-escape"
    with (
        patch.object(evidence.shutil, "which", return_value="/usr/local/bin/gh"),
        patch.object(evidence, "repo_from_git_remote", return_value=CANONICAL_REPOSITORY),
        patch.object(
            evidence,
            "run",
            return_value=completed(
                "",
                1,
                stderr=f"Authorization: {reflected_cli_secret}",
            ),
        ),
    ):
        bounded_cli_error = evidence.ci_from_gh(ROOT, HEAD, BRANCH)
    bounded_cli_blob = json.dumps(bounded_cli_error, sort_keys=True)
    cli_error_output_omitted = (
        reflected_cli_secret not in bounded_cli_blob
        and "Authorization:" not in bounded_cli_blob
        and bounded_cli_error.get("error") == "external_diagnostic_omitted"
    )
    if not cli_error_output_omitted:
        failures.append(f"gh stderr was reflected into evidence: {bounded_cli_error}")

    reflected_http_secret = "opaque-http-secret-shape-must-not-escape"
    with patch.object(
        evidence.urllib.request,
        "urlopen",
        side_effect=urllib.error.URLError(reflected_http_secret),
    ):
        bounded_html, bounded_http_error = evidence.fetch_url(
            "https://github.com/fixed/public/diagnostic"
        )
    public_http_error_omitted = (
        bounded_html is None
        and bounded_http_error == "public_http_read_failed"
        and reflected_http_secret not in str(bounded_http_error)
    )
    if not public_http_error_omitted:
        failures.append(
            "public HTTP exception was reflected into evidence: "
            f"body={bounded_html!r} error={bounded_http_error!r}"
        )

    with patch.object(
        evidence.urllib.request,
        "urlopen",
        return_value=FakeHTTPResponse(b"x" * (evidence.MAX_PUBLIC_HTML_BYTES + 1)),
    ):
        oversized_html, oversized_html_error = evidence.fetch_url(
            "https://github.com/fixed/public/oversized"
        )
    public_http_payload_bounded = (
        oversized_html is None
        and oversized_html_error == "public_http_payload_too_large"
    )
    if not public_http_payload_bounded:
        failures.append(
            "oversized public HTML payload was accepted: "
            f"body_present={oversized_html is not None} error={oversized_html_error!r}"
        )

    aggregated_secret = "opaque-aggregated-http-secret-must-not-escape"
    single_run_actions_html = (
        f'<a href="/{CANONICAL_REPOSITORY}/actions/runs/{RUN_ID}">run</a>'
    )
    with (
        patch.object(evidence, "repo_from_git_remote", return_value=CANONICAL_REPOSITORY),
        patch.object(
            evidence,
            "fetch_url",
            side_effect=[
                (single_run_actions_html, None),
                (None, aggregated_secret),
            ],
        ),
    ):
        bounded_public_diagnostic = evidence.ci_from_public_html(
            ROOT,
            HEAD,
            BRANCH,
        )
    bounded_public_blob = json.dumps(bounded_public_diagnostic, sort_keys=True)
    public_http_aggregation_omitted = (
        aggregated_secret not in bounded_public_blob
        and bounded_public_diagnostic.get("public_html_error_count") == 1
        and bounded_public_diagnostic.get("canonical_evidence") is False
    )
    if not public_http_aggregation_omitted:
        failures.append(
            "public HTTP child error was reflected by the aggregator: "
            f"{bounded_public_diagnostic}"
        )

    authoritative_fixture = {
        "source": "gh_canonical_workflow",
        "status": "completed",
        "conclusion": "success",
        "head_matches": True,
        "canonical_evidence": True,
    }
    actions_env = {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": "example/repo",
        "GITHUB_RUN_ID": "12345",
        "GITHUB_SHA": HEAD,
        "GITHUB_WORKFLOW": CANONICAL_WORKFLOW_NAME,
        "GITHUB_EVENT_NAME": CANONICAL_WORKFLOW_EVENT,
        "GITHUB_REF_NAME": BRANCH,
        "GITHUB_RUN_ATTEMPT": "1",
    }
    with (
        patch.dict(os.environ, actions_env, clear=False),
        patch.object(evidence, "ci_from_gh", return_value=dict(authoritative_fixture)) as gh_read,
        patch.object(evidence, "ci_from_public_html") as html_read,
    ):
        status_from_actions = evidence.ci_status(ROOT, HEAD, BRANCH, required_before_ready=True)
    if (
        status_from_actions.get("conclusion") != "success"
        or status_from_actions.get("required_before_ready") is not False
        or "current_actions_environment" not in status_from_actions
        or gh_read.call_count != 1
        or html_read.call_count != 0
    ):
        failures.append(
            "current in-progress Actions environment masked completed canonical evidence: "
            f"{status_from_actions}"
        )

    workflow_text = (ROOT / CANONICAL_WORKFLOW_PATH).read_text(encoding="utf-8")
    source_contexts = contexts_from_workflow_source(workflow_text)
    if source_contexts != EXPECTED_CONTEXTS:
        failures.append(
            "canonical required contexts do not exactly match workflow source: "
            f"{sorted(source_contexts ^ EXPECTED_CONTEXTS)}"
        )
    workflow_literals = (
        "name: AgentOps MIS CI",
        "name: Template Platform / Python ${{ matrix.python-version }}",
        "name: Template Platform exact C0 / Python ${{ matrix.python-version }}",
        "name: Runtime compatibility (Python ${{ matrix.python-version }})",
        "name: Relay recovery on real Linux systemd",
        "name: Relay production install and systemd recovery on real Linux",
        "name: Backend deterministic smokes",
        "name: UI build",
        '- "3.10"',
        '- "3.11"',
        '- "3.14"',
    )
    for literal in workflow_literals:
        if literal not in workflow_text:
            failures.append(f"canonical workflow definition missing: {literal}")

    checklist_text = LEGACY_CHECKLIST.read_text(encoding="utf-8")
    for context in sorted(EXPECTED_CONTEXTS):
        if context not in checklist_text:
            failures.append(f"legacy checklist missing canonical CI context: {context}")
    checklist_requirements = (
        "historical two-check set is insufficient for current release authority",
        "A permission-limited response always fails",
        "GitHub Actions environment fields and public HTML are diagnostic only",
        "exact ten-context set",
        "Every context above must",
    )
    for phrase in checklist_requirements:
        if phrase not in checklist_text:
            failures.append(f"legacy checklist missing fail-closed CI wording: {phrase}")
    forbidden_checklist_claims = (
        "`main` is protected with strict required status checks for "
        "`Backend deterministic smokes` and `UI build`",
        "CI may report `ci_permission_limited`",
        "require both protected PR checks to pass",
    )
    for phrase in forbidden_checklist_claims:
        if phrase in checklist_text:
            failures.append(f"legacy checklist retains superseded CI claim: {phrase}")
    if "Current candidate state: **NOT_RELEASED**" not in checklist_text:
        failures.append("legacy checklist lost the current NOT_RELEASED veto")
    if current_status_from_header(checklist_text) != "READY_TO_MERGE":
        failures.append("legacy checklist header parser shape changed")
    if current_state_from_final_section(checklist_text) != "READY_TO_MERGE":
        failures.append("legacy checklist final-state parser shape changed")

    unknown_secret = "opaque-token-shape-must-not-escape"
    redacted = redact(f"Authorization: {unknown_secret}")
    unknown_secret_omitted = (
        "Authorization:" not in redacted
        and unknown_secret not in redacted
        and redacted == "external_diagnostic_omitted"
    )
    if not unknown_secret_omitted:
        failures.append("redaction did not remove token-like material")

    output = {
        "ok": not failures,
        "operation": "github_ci_evidence_smoke",
        "cases": {
            "canonical_context_count": len(EXPECTED_CONTEXTS),
            "canonical_run_accepted": selected is not None,
            "duplicate_runs_rejected": ambiguous_status == "ambiguous_canonical_runs",
            "fuzzy_html_rejected": fuzzy.get("conclusion") is None,
            "missing_job_rejected": missing.get("ok") is False,
            "failed_job_rejected": failed.get("ok") is False,
            "unexpected_job_rejected": unexpected.get("ok") is False,
            "weak_branch_protection_rejected": bool(protection_weak),
            "extra_branch_protection_rejected": bool(protection_extra),
            "success_body_redacted": reflected_success_secret not in json.dumps(
                safe_extra_output
            ),
            "malformed_nested_protection_rejected": malformed_nested_rejected,
            "permission_limited_rejected": bool(permission_limited),
            "network_failure_rejected": bool(network_failures),
            "bounded_payloads_rejected": bounded_payload_rejections,
            "http_error_body_redacted": reflected_secret not in json.dumps(
                reflected_failures
            ),
            "failed_gh_auth_rejected": failed_cli_token is None,
            "gh_auth_decode_failure_rejected": decode_failure_token is None,
            "missing_credential_rejected": missing_token is None,
            "wrong_repository_rejected": wrong_repository.get("status") == "identity_mismatch",
            "legacy_checklist_ci_wording_current": not any(
                phrase in checklist_text for phrase in forbidden_checklist_claims
            ),
            "legacy_checklist_parser_shape_preserved": (
                current_status_from_header(checklist_text) == "READY_TO_MERGE"
                and current_state_from_final_section(checklist_text) == "READY_TO_MERGE"
            ),
            "actions_environment_is_diagnostic_only": "current_actions_environment" in status_from_actions,
            "attempt_drift_rejected": changed_attempt.get("canonical_evidence") is False,
            "wrong_event_path_workflow_rejected": True,
            "github_cli_failures_bounded": cli_failures_bounded,
            "gh_error_output_omitted": cli_error_output_omitted,
            "public_http_error_omitted": public_http_error_omitted,
            "public_http_payload_bounded": public_http_payload_bounded,
            "public_http_aggregation_omitted": public_http_aggregation_omitted,
            "unknown_secret_shape_omitted": unknown_secret_omitted,
        },
        "safety": {
            "network_performed": False,
            "read_only": True,
            "token_omitted": True,
        },
        "failures": failures,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
