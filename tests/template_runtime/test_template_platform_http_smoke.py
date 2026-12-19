from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from agentops_mis_core import human_auth as core_human_auth
from scripts import template_platform_http_smoke


ROOT = Path(__file__).resolve().parents[2]
SECURITY_HEADERS = {
    "content-security-policy": "default-src 'self'",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "permissions-policy": "camera=()",
}


def successful_request_json(
    method,
    _base_url,
    path,
    body=None,
    token=None,
    *,
    request_headers=None,
    opener=None,
):
    del body
    if method == "GET" and path == "/api/v1/templates/health":
        if token == "reader-token":
            return 200, {"status": "ready"}, SECURITY_HEADERS
        if token is None and opener is None:
            return 401, {"error": "human_auth_required"}, {}
    if method == "POST" and path == "/api/v1/templates/manifests":
        if token == "reader-token":
            return 403, {"error": "forbidden"}, {}
        if token == "writer-token":
            return 400, {"error": "template.invalid_manifest"}, {}
        if opener is not None:
            if (request_headers or {}).get("X-AgentOps-CSRF") == "csrf-token":
                return 400, {"error": "template.invalid_manifest"}, {}
            return 403, {"error": "csrf_validation_failed"}, {}
    raise AssertionError(
        f"unexpected HTTP call: method={method} path={path} token={token}"
    )


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class TemplatePlatformHTTPSmokeTests(unittest.TestCase):
    def test_human_inputs_fail_before_any_http_or_enrollment(self) -> None:
        with (
            mock.patch.object(template_platform_http_smoke, "request_json") as request_json,
            mock.patch.object(template_platform_http_smoke, "enroll") as enroll,
            mock.patch.object(
                template_platform_http_smoke, "human_auth_preflight"
            ) as preflight,
        ):
            with self.assertRaisesRegex(RuntimeError, "human smoke credentials"):
                template_platform_http_smoke.smoke(
                    "http://127.0.0.1:1",
                    human_username="owner",
                    human_password="",
                )
        request_json.assert_not_called()
        preflight.assert_not_called()
        enroll.assert_not_called()

    def test_anonymous_health_acceptance_fails_before_enrollment(self) -> None:
        with mock.patch.object(
            template_platform_http_smoke,
            "request_json",
            return_value=(200, {"status": "ready"}, {}),
        ) as request_json:
            with self.assertRaisesRegex(
                RuntimeError,
                "anonymous template health did not fail closed",
            ):
                template_platform_http_smoke.smoke(
                    "http://127.0.0.1:1",
                    human_username="owner",
                    human_password="unused-fixture-password",
                )
        request_json.assert_called_once_with(
            "GET",
            "http://127.0.0.1:1",
            "/api/v1/templates/health",
        )

    def test_real_private_host_separates_anonymous_machine_and_human_csrf(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agentops-template-http-test-") as raw:
            port = free_port()
            base_url = f"http://127.0.0.1:{port}"
            env = os.environ.copy()
            env.update(
                {
                    "AGENTOPS_DB_PATH": str(Path(raw) / "agentops.db"),
                    "AGENTOPS_SKIP_SEED_EXPORTS": "1",
                    "AGENTOPS_DEPLOYMENT_MODE": "private_host",
                    "AGENTOPS_HUMAN_AUTH_REQUIRED": "true",
                    "AGENTOPS_COOKIE_SECURE": "false",
                    "AGENTOPS_OWNER_SETUP_CODE": "fixture-owner-setup-code",
                    "AGENTOPS_ALLOWED_ORIGINS": base_url,
                    "AGENTOPS_API_KEY": "fixture-machine-key",
                    "AGENTOPS_ADMIN_KEY": "fixture-admin-key",
                    "HERMES_ALLOW_REAL_RUN": "false",
                }
            )
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    "server.py",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
                cwd=ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        break
                    try:
                        with urllib.request.urlopen(base_url + "/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except (OSError, urllib.error.URLError):
                        time.sleep(0.1)
                else:
                    self.fail("temporary Private Host did not become ready")
                if process.poll() is not None:
                    stdout, stderr = process.communicate(timeout=5)
                    self.fail(
                        "temporary Private Host exited before acceptance: "
                        f"stdout={stdout[-1000:]} stderr={stderr[-1000:]}"
                    )

                evidence = template_platform_http_smoke.smoke(
                    base_url,
                    human_username="owner",
                    human_password="fixture-password-value",
                    owner_setup_code="fixture-owner-setup-code",
                    admin_key="fixture-admin-key",
                    allow_owner_bootstrap=True,
                )
                self.assertEqual(evidence["anonymous_status"], 401)
                self.assertEqual(evidence["anonymous_error"], "human_auth_required")
                self.assertEqual(evidence["reader_status"], 200)
                self.assertEqual(evidence["reader_write_status"], 403)
                self.assertEqual(evidence["writer_validation_status"], 400)
                self.assertEqual(evidence["human_missing_csrf_status"], 403)
                self.assertEqual(evidence["human_csrf_validation_status"], 400)
                self.assertTrue(evidence["anonymous_template_health_rejected"])
                self.assertTrue(evidence["human_session_csrf_required"])
                self.assertTrue(evidence["machine_bearer_csrf_not_required"])
            finally:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate(timeout=10)

    def test_owner_bootstrap_is_default_denied_before_enrollment(self) -> None:
        responses = iter(
            [
                (401, {"error": "human_auth_required"}, {}),
                (
                    200,
                    {"required": True, "bootstrap_required": True},
                    {},
                ),
            ]
        )
        with (
            mock.patch.object(
                template_platform_http_smoke,
                "request_json",
                side_effect=lambda *args, **kwargs: next(responses),
            ),
            mock.patch.object(template_platform_http_smoke, "enroll") as enroll,
        ):
            with self.assertRaisesRegex(RuntimeError, "bootstrap is disabled"):
                template_platform_http_smoke.smoke(
                    "https://governed.example",
                    human_username="owner",
                    human_password="fixture-password-value",
                    owner_setup_code="fixture-owner-setup-code",
                )
        enroll.assert_not_called()

    def test_second_enrollment_failure_cleans_reader(self) -> None:
        revoke = mock.Mock()
        logout = mock.Mock()
        human_session = mock.Mock(return_value=(object(), "csrf-token"))
        with (
            mock.patch.object(
                template_platform_http_smoke,
                "request_json",
                side_effect=successful_request_json,
            ),
            mock.patch.object(
                template_platform_http_smoke,
                "human_auth_preflight",
                return_value={"required": True, "bootstrap_required": False},
            ),
            mock.patch.object(
                template_platform_http_smoke,
                "enroll",
                side_effect=[
                    ("reader-token", "reader-id"),
                    RuntimeError("second enrollment failed"),
                ],
            ),
            mock.patch.object(template_platform_http_smoke, "human_session", human_session),
            mock.patch.object(template_platform_http_smoke, "revoke", revoke),
            mock.patch.object(
                template_platform_http_smoke, "logout_human_session", logout
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "second enrollment failed"):
                template_platform_http_smoke.smoke(
                    "http://127.0.0.1:1",
                    human_username="owner",
                    human_password="fixture-password-value",
                )
        human_session.assert_not_called()
        logout.assert_not_called()
        revoke.assert_called_once_with(
            "http://127.0.0.1:1", "reader-id", admin_key=None
        )

    def test_human_session_failure_cleans_both_enrollments(self) -> None:
        revoke = mock.Mock()
        with (
            mock.patch.object(
                template_platform_http_smoke,
                "request_json",
                side_effect=successful_request_json,
            ),
            mock.patch.object(
                template_platform_http_smoke,
                "human_auth_preflight",
                return_value={"required": True, "bootstrap_required": False},
            ),
            mock.patch.object(
                template_platform_http_smoke,
                "enroll",
                side_effect=[
                    ("reader-token", "reader-id"),
                    ("writer-token", "writer-id"),
                ],
            ),
            mock.patch.object(
                template_platform_http_smoke,
                "human_session",
                side_effect=RuntimeError("human session failed"),
            ),
            mock.patch.object(template_platform_http_smoke, "revoke", revoke),
        ):
            with self.assertRaisesRegex(RuntimeError, "human session failed"):
                template_platform_http_smoke.smoke(
                    "http://127.0.0.1:1",
                    human_username="owner",
                    human_password="fixture-password-value",
                )
        self.assertEqual(
            revoke.call_args_list,
            [
                mock.call("http://127.0.0.1:1", "writer-id", admin_key=None),
                mock.call("http://127.0.0.1:1", "reader-id", admin_key=None),
            ],
        )

    def test_partial_session_uses_cookie_derived_csrf_for_cleanup(self) -> None:
        session_token = "fixture-partial-session-token"
        cookie = mock.Mock()
        cookie.name = core_human_auth.SESSION_COOKIE
        cookie.value = session_token
        jar = [cookie]
        opener = object()
        for csrf_payload in (None, "malformed-csrf"):
            with self.subTest(csrf_payload=csrf_payload):
                logout = mock.Mock()
                with (
                    mock.patch.object(
                        template_platform_http_smoke.http.cookiejar,
                        "CookieJar",
                        return_value=jar,
                    ),
                    mock.patch.object(
                        template_platform_http_smoke.urllib.request,
                        "build_opener",
                        return_value=opener,
                    ),
                    mock.patch.object(
                        template_platform_http_smoke,
                        "request_json",
                        return_value=(
                            200,
                            {"csrf_token": csrf_payload} if csrf_payload else {},
                            {},
                        ),
                    ),
                    mock.patch.object(
                        template_platform_http_smoke,
                        "logout_human_session",
                        logout,
                    ),
                ):
                    with self.assertRaisesRegex(
                        RuntimeError, "human session authentication failed"
                    ):
                        template_platform_http_smoke.human_session(
                            "http://127.0.0.1:1",
                            username="owner",
                            password="fixture-password-value",
                            owner_setup_code=None,
                            auth_status={"bootstrap_required": False},
                        )
                logout.assert_called_once_with(
                    "http://127.0.0.1:1",
                    opener,
                    core_human_auth.csrf_token(session_token),
                )

    def test_body_failure_keeps_original_error_and_attempts_every_cleanup(self) -> None:
        request_count = 0

        def fail_in_body(*args, **kwargs):
            nonlocal request_count
            request_count += 1
            if request_count == 1:
                return 401, {"error": "human_auth_required"}, {}
            raise RuntimeError("body failed")

        revoke = mock.Mock(
            side_effect=[
                RuntimeError("writer revoke failed"),
                RuntimeError("reader revoke failed"),
            ]
        )
        logout = mock.Mock(side_effect=RuntimeError("logout failed"))
        with (
            mock.patch.object(
                template_platform_http_smoke, "request_json", side_effect=fail_in_body
            ),
            mock.patch.object(
                template_platform_http_smoke,
                "human_auth_preflight",
                return_value={"required": True, "bootstrap_required": False},
            ),
            mock.patch.object(
                template_platform_http_smoke,
                "enroll",
                side_effect=[
                    ("reader-token", "reader-id"),
                    ("writer-token", "writer-id"),
                ],
            ),
            mock.patch.object(
                template_platform_http_smoke,
                "human_session",
                return_value=(object(), "csrf-token"),
            ),
            mock.patch.object(template_platform_http_smoke, "revoke", revoke),
            mock.patch.object(
                template_platform_http_smoke, "logout_human_session", logout
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "body failed") as raised:
                template_platform_http_smoke.smoke(
                    "http://127.0.0.1:1",
                    human_username="owner",
                    human_password="fixture-password-value",
                )
        logout.assert_called_once()
        self.assertEqual(revoke.call_count, 2)
        notes = "\n".join(getattr(raised.exception, "__notes__", []))
        self.assertIn("human_session=RuntimeError: logout failed", notes)
        self.assertIn("writer_enrollment=RuntimeError: writer revoke failed", notes)
        self.assertIn("reader_enrollment=RuntimeError: reader revoke failed", notes)

    def test_logout_failure_is_aggregated_after_all_revokes(self) -> None:
        revoke = mock.Mock()
        logout = mock.Mock(side_effect=RuntimeError("logout failed"))
        with self._successful_mocked_smoke(revoke=revoke, logout=logout):
            with self.assertRaisesRegex(
                RuntimeError, "cleanup failed: human_session=RuntimeError: logout failed"
            ):
                template_platform_http_smoke.smoke(
                    "http://127.0.0.1:1",
                    human_username="owner",
                    human_password="fixture-password-value",
                )
        logout.assert_called_once()
        self.assertEqual(revoke.call_count, 2)

    def test_each_revoke_failure_is_aggregated_without_skipping_cleanup(self) -> None:
        for failed_resource, side_effect in (
            (
                "writer_enrollment",
                [RuntimeError("writer revoke failed"), None],
            ),
            (
                "reader_enrollment",
                [None, RuntimeError("reader revoke failed")],
            ),
        ):
            with self.subTest(failed_resource=failed_resource):
                revoke = mock.Mock(side_effect=side_effect)
                logout = mock.Mock()
                with self._successful_mocked_smoke(revoke=revoke, logout=logout):
                    with self.assertRaisesRegex(RuntimeError, failed_resource):
                        template_platform_http_smoke.smoke(
                            "http://127.0.0.1:1",
                            human_username="owner",
                            human_password="fixture-password-value",
                        )
                logout.assert_called_once()
                self.assertEqual(revoke.call_count, 2)

    def _successful_mocked_smoke(self, *, revoke, logout):
        return mock.patch.multiple(
            template_platform_http_smoke,
            request_json=mock.Mock(side_effect=successful_request_json),
            human_auth_preflight=mock.Mock(
                return_value={"required": True, "bootstrap_required": False}
            ),
            enroll=mock.Mock(
                side_effect=[
                    ("reader-token", "reader-id"),
                    ("writer-token", "writer-id"),
                ]
            ),
            human_session=mock.Mock(return_value=(object(), "csrf-token")),
            revoke=revoke,
            logout_human_session=logout,
        )


if __name__ == "__main__":
    unittest.main()
