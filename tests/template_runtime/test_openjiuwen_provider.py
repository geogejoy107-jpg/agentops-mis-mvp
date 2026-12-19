from __future__ import annotations

import http.client
import ipaddress
import json
import math
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import socket
import socketserver
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from template_runtime.openjiuwen_provider import (
    OPENJIUWEN_CAPABILITY_PROBE_MAX_BYTES,
    OpenJiuwenGatewayProvider,
    _CAPABILITY_STATES,
    _MAX_CAPABILITY_STATES,
    _MAX_GATEWAY_REQUEST_BYTES,
    _WATCHDOG_THREAD_PREFIX,
    _require_public_numeric_ip,
    _reset_capability_probe_states_for_tests,
    _same_numeric_peer,
)


CAPABILITIES = {
    "schema_version": "openjiuwen-gateway-capabilities/v1",
    "status": "ready",
    "runtime_contract_version": "openjiuwen-runtime/v1",
    "openjiuwen_version": "0.1.16",
    "capabilities": {
        "start_intent_token": True,
        "start_reconcile": True,
        "resume_intent_token": True,
        "resume_reconcile": True,
        "cancel_intent_token": True,
        "cancel_reconcile": True,
        "interrupt_intent_token": True,
        "interrupt_reconcile": True,
    },
    "read_only_probe": True,
}
CAPABILITY_BODY = json.dumps(
    CAPABILITIES, sort_keys=True, separators=(",", ":")
).encode()


def _gateway_handler(*, response_body: bytes = CAPABILITY_BODY):
    class GatewayHandler(BaseHTTPRequestHandler):
        body = response_body
        status = 200
        content_type = "application/json"
        framing = "length"
        delay = 0.0
        records: list[tuple[str, str, str | None, str | None, bytes]] = []
        hits = 0

        def _serve(self) -> None:
            type(self).hits += 1
            length = int(self.headers.get("Content-Length") or "0")
            request_body = self.rfile.read(length) if length else b""
            type(self).records.append(
                (
                    self.command,
                    self.path,
                    self.headers.get("Host"),
                    self.headers.get("Authorization"),
                    request_body,
                )
            )
            if type(self).delay:
                time.sleep(type(self).delay)
            self.send_response(type(self).status)
            if type(self).content_type is not None:
                self.send_header("Content-Type", type(self).content_type)
            if type(self).framing == "length":
                self.send_header("Content-Length", str(len(type(self).body)))
            elif type(self).framing == "oversized":
                self.send_header(
                    "Content-Length",
                    str(OPENJIUWEN_CAPABILITY_PROBE_MAX_BYTES + 1),
                )
            elif type(self).framing == "duplicate":
                self.send_header("Content-Length", str(len(type(self).body)))
                self.send_header("Content-Length", str(len(type(self).body)))
            elif type(self).framing == "chunked":
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            if type(self).framing == "chunked":
                self.wfile.write(
                    f"{len(type(self).body):x}\r\n".encode()
                    + type(self).body
                    + b"\r\n0\r\n\r\n"
                )
            elif type(self).framing != "oversized":
                self.wfile.write(type(self).body)

        do_GET = _serve
        do_POST = _serve

        def log_message(self, format, *args):
            pass

    return GatewayHandler


class _IPv6ThreadingHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6


class OpenJiuwenGatewayProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        _reset_capability_probe_states_for_tests()

    def _serve_http(self, handler, *, ipv6: bool = False):
        server_class = _IPv6ThreadingHTTPServer if ipv6 else ThreadingHTTPServer
        host = "::1" if ipv6 else "127.0.0.1"
        try:
            server = server_class((host, 0), handler)
        except OSError as exc:
            if ipv6:
                self.skipTest(f"IPv6 loopback is unavailable: {exc}")
            raise
        server.daemon_threads = True
        server.block_on_close = False
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        literal = f"[{host}]" if ipv6 else host
        return server, f"http://{literal}:{server.server_port}"

    def test_timeout_is_finite_positive_and_production_bounded(self) -> None:
        for invalid in (
            True, False, 0, -1, 30.0001, 31, math.inf, -math.inf, math.nan,
            "30", None,
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                OpenJiuwenGatewayProvider(
                    "http://127.0.0.1:8080", "token", timeout_seconds=invalid
                )
        for valid in (0.001, 1, 29.999, 30):
            provider = OpenJiuwenGatewayProvider(
                "http://127.0.0.1:8080", "token", timeout_seconds=valid
            )
            self.assertEqual(provider.timeout_seconds, float(valid))

    def test_environment_requires_credentials_and_https_hostname_pin(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(OpenJiuwenGatewayProvider.from_environment())
        with patch.dict(
            os.environ,
            {
                "AGENTOPS_OPENJIUWEN_GATEWAY_URL": "https://gateway.example",
                "AGENTOPS_OPENJIUWEN_GATEWAY_TOKEN": "secret",
            },
            clear=True,
        ):
            self.assertIsNone(OpenJiuwenGatewayProvider.from_environment())
        with patch.dict(
            os.environ,
            {
                "AGENTOPS_OPENJIUWEN_GATEWAY_URL": "https://gateway.example",
                "AGENTOPS_OPENJIUWEN_GATEWAY_TOKEN": "secret",
                "AGENTOPS_OPENJIUWEN_GATEWAY_PINNED_IP": "127.0.0.1",
            },
            clear=True,
        ):
            self.assertIsNone(OpenJiuwenGatewayProvider.from_environment())
        with patch.dict(
            os.environ,
            {
                "AGENTOPS_OPENJIUWEN_GATEWAY_URL": "https://gateway.example",
                "AGENTOPS_OPENJIUWEN_GATEWAY_TOKEN": "secret",
                "AGENTOPS_OPENJIUWEN_GATEWAY_PINNED_IP": "8.8.8.8",
            },
            clear=True,
        ):
            provider = OpenJiuwenGatewayProvider.from_environment()
        self.assertIsNotNone(provider)
        self.assertEqual(provider.pinned_ip, "8.8.8.8")

    def test_origin_credential_and_pin_policy_is_fail_closed(self) -> None:
        valid = (
            ("https://gateway.example", "8.8.8.8"),
            ("https://gateway.example", "10.0.0.1"),
            ("https://8.8.8.8:8443/", None),
            ("http://127.0.0.1:8080", None),
            ("http://[::1]:8080", None),
        )
        for origin, pin in valid:
            with self.subTest(origin=origin):
                self.assertEqual(
                    OpenJiuwenGatewayProvider(origin, "token", pinned_ip=pin).base_url,
                    origin.rstrip("/"),
                )
        invalid = (
            ("http://localhost:8080", None),
            ("http://10.0.0.1", None),
            ("https://gateway.example", None),
            ("https://8.8.8.8", "1.1.1.1"),
            ("https://user:pass@gateway.example", "8.8.8.8"),
            ("https://gateway.example/base", "8.8.8.8"),
            ("https://gateway.example?target=other", "8.8.8.8"),
        )
        for origin, pin in invalid:
            with self.subTest(origin=origin, pin=pin), self.assertRaises(ValueError):
                OpenJiuwenGatewayProvider(origin, "token", pinned_ip=pin)
        for token in (
            "", " token", "token ", "two words", "line\nbreak", "密钥", "x" * 8193,
        ):
            with self.assertRaises(ValueError):
                OpenJiuwenGatewayProvider("http://127.0.0.1:8080", token)
        with self.assertRaises(ValueError):
            OpenJiuwenGatewayProvider(
                "https://网关.example", "token", pinned_ip="8.8.8.8"
            )

    def test_public_pin_validator_rejects_non_public_and_non_numeric(self) -> None:
        self.assertEqual(_require_public_numeric_ip("8.8.8.8"), "8.8.8.8")
        for valid in ("10.0.0.1", "100.64.0.1", "fd00::1"):
            with self.subTest(valid=valid):
                self.assertEqual(
                    _require_public_numeric_ip(valid),
                    ipaddress.ip_address(valid).compressed,
                )
        for invalid in (
            "gateway.example", "127.0.0.1", "::1", "0.0.0.0", "::",
            "169.254.1.1", "fe80::1", "fe80::1%en0", "224.0.0.1", "ff02::1",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                _require_public_numeric_ip(invalid)

    def test_https_context_cannot_disable_hostname_or_certificate_verification(self) -> None:
        insecure = ssl._create_unverified_context()
        with self.assertRaisesRegex(ValueError, "certificate verification"):
            OpenJiuwenGatewayProvider(
                "https://gateway.example",
                "token",
                pinned_ip="8.8.8.8",
                ssl_context=insecure,
            )

    def test_reference_only_post_and_exact_host_authorization(self) -> None:
        handler = _gateway_handler(response_body=b'{"state":"running"}')
        server, origin = self._serve_http(handler)
        provider = OpenJiuwenGatewayProvider(origin, "secret-token")
        result = provider.start(
            {
                "runtime_request_id": "rr_1",
                "input_ref": "artifact:input_1",
                "raw_prompt": "must-not-leave",
                "expected_output_schema": {"type": "object"},
                "expected_output_schema_version": "research-plan/v1",
                "start_intent_token": "start_token_1",
            }
        )
        self.assertEqual(result, {"state": "running"})
        method, path, host, authorization, body = handler.records[0]
        self.assertEqual((method, path), ("POST", "/v1/runtime/start"))
        self.assertEqual(host, f"127.0.0.1:{server.server_port}")
        self.assertEqual(authorization, "Bearer secret-token")
        self.assertNotIn(b"must-not-leave", body)
        self.assertEqual(json.loads(body)["start_intent_token"], "start_token_1")

    def test_oversized_post_is_rejected_before_transport(self) -> None:
        handler = _gateway_handler(response_body=b'{"state":"running"}')
        _, origin = self._serve_http(handler)
        provider = OpenJiuwenGatewayProvider(origin, "bounded-request-token")
        with self.assertRaisesRegex(RuntimeError, "request exceeded the bounded limit"):
            provider.start(
                {
                    "runtime_request_id": "rr_oversized",
                    "expected_output_schema": {
                        "description": "x" * (_MAX_GATEWAY_REQUEST_BYTES + 1)
                    },
                }
            )
        self.assertEqual(handler.hits, 0)

    def test_resume_cancel_and_reconcile_send_exact_intent_tokens(self) -> None:
        handler = _gateway_handler(response_body=b'{"state":"running"}')
        _, origin = self._serve_http(handler)
        provider = OpenJiuwenGatewayProvider(origin, "token")
        provider.resume("rr/1", "checkpoint_1", "resume_1")
        provider.cancel("rr/1", "cancel_1")
        provider.reconcile(
            "rr/1", "resume_1", "cancel_1", start_intent_token="start_1"
        )
        self.assertEqual(handler.records[0][1], "/v1/runtime/rr%2F1/resume")
        self.assertEqual(
            json.loads(handler.records[0][4]),
            {"checkpoint_ref": "checkpoint_1", "resume_intent_token": "resume_1"},
        )
        self.assertEqual(json.loads(handler.records[1][4]), {"cancel_intent_token": "cancel_1"})
        self.assertEqual(
            json.loads(handler.records[2][4]),
            {
                "cancel_intent_token": "cancel_1",
                "resume_intent_token": "resume_1",
                "start_intent_token": "start_1",
            },
        )

    def test_real_fixed_length_json_get_and_post_succeed(self) -> None:
        handler = _gateway_handler()
        _, origin = self._serve_http(handler)
        provider = OpenJiuwenGatewayProvider(origin, "loopback-token")
        self.assertEqual(provider.capabilities(), CAPABILITIES)
        handler.body = b'{"state":"running"}'
        self.assertEqual(
            provider.start({"runtime_request_id": "rr_1"}), {"state": "running"}
        )
        self.assertEqual(
            [(record[0], record[1]) for record in handler.records],
            [("GET", "/v1/runtime/capabilities"), ("POST", "/v1/runtime/start")],
        )

    def test_redirects_are_never_followed(self) -> None:
        handler = _gateway_handler()
        handler.status = 302
        _, origin = self._serve_http(handler)
        provider = OpenJiuwenGatewayProvider(origin, "redirect-token")
        with self.assertRaisesRegex(RuntimeError, "redirects are forbidden"):
            provider.capabilities()
        self.assertEqual(handler.hits, 1)

    def test_response_status_content_type_and_framing_are_exact(self) -> None:
        handler = _gateway_handler()
        _, origin = self._serve_http(handler)
        cases = (
            ({"status": 204}, "unexpected status"),
            ({"content_type": "text/html"}, "Content-Type"),
            ({"content_type": None}, "Content-Type"),
            ({"framing": "chunked"}, "Transfer-Encoding"),
            ({"framing": "missing"}, "Content-Length"),
            ({"framing": "duplicate"}, "Content-Length"),
            ({"framing": "oversized"}, "bounded limit"),
        )
        for index, (changes, message) in enumerate(cases):
            handler.status = 200
            handler.content_type = "application/json"
            handler.framing = "length"
            for key, value in changes.items():
                setattr(handler, key, value)
            provider = OpenJiuwenGatewayProvider(origin, f"framing-token-{index}")
            with self.subTest(changes=changes), self.assertRaisesRegex(
                RuntimeError, message
            ):
                provider.capabilities()

    def test_invalid_json_and_non_object_fail_closed(self) -> None:
        handler = _gateway_handler()
        _, origin = self._serve_http(handler)
        for index, body in enumerate((b"not-json", b"[]")):
            handler.body = body
            provider = OpenJiuwenGatewayProvider(origin, f"json-token-{index}")
            with self.assertRaises(RuntimeError):
                provider.capabilities()

    def test_ambient_proxy_never_receives_gateway_bearer(self) -> None:
        target_handler = _gateway_handler()
        _, origin = self._serve_http(target_handler)
        proxy_handler = _gateway_handler(response_body=b'{"error":"proxy"}')
        proxy, _ = self._serve_http(proxy_handler)
        proxy_url = f"http://127.0.0.1:{proxy.server_port}"
        provider = OpenJiuwenGatewayProvider(origin, "proxy-secret-token")
        with patch.dict(
            os.environ,
            {
                "HTTP_PROXY": proxy_url,
                "http_proxy": proxy_url,
                "HTTPS_PROXY": proxy_url,
                "https_proxy": proxy_url,
                "NO_PROXY": "",
                "no_proxy": "",
            },
            clear=False,
        ):
            self.assertEqual(provider.capabilities(), CAPABILITIES)
        self.assertEqual(proxy_handler.hits, 0)
        self.assertEqual(target_handler.records[0][3], "Bearer proxy-secret-token")

    def test_capability_probe_is_single_flight_across_instances(self) -> None:
        handler = _gateway_handler()
        handler.delay = 0.05
        _, origin = self._serve_http(handler)
        providers = [
            OpenJiuwenGatewayProvider(origin, "shared-token") for _ in range(8)
        ]
        barrier = threading.Barrier(len(providers))
        results: list[object] = []
        failures: list[Exception] = []

        def probe(provider):
            try:
                barrier.wait()
                results.append(provider.capabilities())
            except Exception as exc:
                failures.append(exc)

        threads = [threading.Thread(target=probe, args=(provider,)) for provider in providers]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=1)
        self.assertFalse(failures)
        self.assertEqual(len(results), 8)
        self.assertEqual(handler.hits, 1)

    def test_capability_cache_key_includes_pinned_ip(self) -> None:
        with patch(
            "template_runtime.openjiuwen_provider._require_public_numeric_ip",
            side_effect=lambda value: ipaddress.ip_address(value).compressed,
        ), patch.object(
            OpenJiuwenGatewayProvider, "_request_json", return_value=CAPABILITIES
        ) as request_json:
            first = OpenJiuwenGatewayProvider(
                "https://gateway.example", "shared-token", pinned_ip="127.0.0.1"
            )
            second = OpenJiuwenGatewayProvider(
                "https://gateway.example", "shared-token", pinned_ip="127.0.0.2"
            )
            first.capabilities()
            second.capabilities()
        self.assertEqual(request_json.call_count, 2)

    def test_capability_cache_isolated_by_custom_tls_trust_context(self) -> None:
        first_context = ssl.create_default_context()
        second_context = ssl.create_default_context()
        with patch(
            "template_runtime.openjiuwen_provider._require_public_numeric_ip",
            side_effect=lambda value: ipaddress.ip_address(value).compressed,
        ), patch.object(
            OpenJiuwenGatewayProvider, "_request_json", return_value=CAPABILITIES
        ) as request_json:
            first = OpenJiuwenGatewayProvider(
                "https://gateway.example", "same-token", pinned_ip="127.0.0.1",
                ssl_context=first_context,
            )
            second = OpenJiuwenGatewayProvider(
                "https://gateway.example", "same-token", pinned_ip="127.0.0.1",
                ssl_context=second_context,
            )
            first.capabilities()
            second.capabilities()
        self.assertIsNot(first._capability_state, second._capability_state)
        self.assertEqual(request_json.call_count, 2)

    def test_default_tls_context_is_one_shared_trust_identity(self) -> None:
        with patch(
            "template_runtime.openjiuwen_provider._require_public_numeric_ip",
            side_effect=lambda value: ipaddress.ip_address(value).compressed,
        ):
            first = OpenJiuwenGatewayProvider(
                "https://gateway.example", "first-token", pinned_ip="127.0.0.1"
            )
            second = OpenJiuwenGatewayProvider(
                "https://gateway.example", "second-token", pinned_ip="127.0.0.1"
            )
        self.assertIs(first._ssl_context, second._ssl_context)

    def test_capability_state_registry_is_bounded_under_credential_rotation(self) -> None:
        for index in range(_MAX_CAPABILITY_STATES + 32):
            OpenJiuwenGatewayProvider(
                "http://127.0.0.1:8443", f"rotation-token-{index}"
            )
        self.assertLessEqual(len(_CAPABILITY_STATES), _MAX_CAPABILITY_STATES)

    def test_expired_ready_is_not_served_after_refresh_failure(self) -> None:
        handler = _gateway_handler()
        _, origin = self._serve_http(handler)
        provider = OpenJiuwenGatewayProvider(origin, "ttl-token")
        with patch(
            "template_runtime.openjiuwen_provider."
            "OPENJIUWEN_CAPABILITY_PROBE_READY_TTL_SECONDS",
            0.01,
        ):
            self.assertEqual(provider.capabilities(), CAPABILITIES)
            self.assertEqual(provider.capabilities(), CAPABILITIES)
            self.assertEqual(handler.hits, 1)
            time.sleep(0.02)
            handler.status = 503
            with self.assertRaises(RuntimeError):
                provider.capabilities()
            with self.assertRaises(RuntimeError):
                provider.capabilities()
        self.assertEqual(handler.hits, 3)

    def test_capability_cancellation_releases_single_flight(self) -> None:
        provider = OpenJiuwenGatewayProvider(
            "http://127.0.0.1:8443", "cancelled-probe-token"
        )
        with patch.object(
            provider, "_request_json", side_effect=KeyboardInterrupt
        ):
            with self.assertRaises(KeyboardInterrupt):
                provider.capabilities()
        with patch.object(provider, "_request_json", return_value=CAPABILITIES):
            self.assertEqual(provider.capabilities(), CAPABILITIES)

    def test_json_encode_and_decode_are_inside_absolute_deadline(self) -> None:
        handler = _gateway_handler()
        _, origin = self._serve_http(handler)
        provider = OpenJiuwenGatewayProvider(
            origin, "json-deadline-encode", timeout_seconds=0.05
        )
        original_dumps = json.dumps

        def slow_dumps(*args, **kwargs):
            time.sleep(0.08)
            return original_dumps(*args, **kwargs)

        with patch("template_runtime.openjiuwen_provider.json.dumps", slow_dumps):
            with self.assertRaisesRegex(RuntimeError, "total deadline"):
                provider.start({"runtime_request_id": "rr_slow_encode"})
        self.assertEqual(handler.hits, 0)

        provider = OpenJiuwenGatewayProvider(
            origin, "json-deadline-decode", timeout_seconds=0.05
        )
        original_loads = json.loads

        def slow_loads(*args, **kwargs):
            time.sleep(0.08)
            return original_loads(*args, **kwargs)

        with patch("template_runtime.openjiuwen_provider.json.loads", slow_loads):
            with self.assertRaisesRegex(RuntimeError, "total deadline"):
                provider.capabilities()
        self.assertEqual(handler.hits, 1)

    def test_interrupt_sends_exact_durable_intent_token(self) -> None:
        handler = _gateway_handler()
        handler.body = (
            b'{"state":"interrupted","checkpoint_ref":"checkpoint_1",'
            b'"interrupt_intent_token":"interrupt_1"}'
        )
        _, origin = self._serve_http(handler)
        provider = OpenJiuwenGatewayProvider(origin, "interrupt-token")
        result = provider.interrupt("rr_1", "operator request", "interrupt_1")
        self.assertEqual(result["interrupt_intent_token"], "interrupt_1")
        self.assertEqual(
            json.loads(handler.records[0][4]),
            {"interrupt_intent_token": "interrupt_1", "reason": "operator request"},
        )

    def test_body_slow_drip_obeys_absolute_deadline(self) -> None:
        body = b'{"deliberately_incomplete":"' + b"x" * 64

        class SlowBodyHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                for byte in body:
                    try:
                        self.wfile.write(bytes((byte,)))
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        break
                    time.sleep(0.02)

            def log_message(self, format, *args):
                pass

        _, origin = self._serve_http(SlowBodyHandler)
        provider = OpenJiuwenGatewayProvider(origin, "body-deadline", timeout_seconds=0.08)
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "total deadline"):
            provider.capabilities()
        self.assertLess(time.monotonic() - started, 0.25)

    def test_header_slow_drip_obeys_absolute_deadline(self) -> None:
        class SlowHeaderHandler(socketserver.BaseRequestHandler):
            def handle(self):
                received = b""
                while b"\r\n\r\n" not in received:
                    chunk = self.request.recv(4096)
                    if not chunk:
                        return
                    received += chunk
                self.request.sendall(b"HTTP/1.1 200 OK\r\n")
                headers_and_body = (
                    b"Content-Type: application/json\r\n"
                    + f"Content-Length: {len(CAPABILITY_BODY)}\r\n\r\n".encode()
                    + CAPABILITY_BODY
                )
                for byte in headers_and_body:
                    try:
                        self.request.sendall(bytes((byte,)))
                    except OSError:
                        break
                    time.sleep(0.02)

        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), SlowHeaderHandler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        provider = OpenJiuwenGatewayProvider(
            f"http://127.0.0.1:{server.server_address[1]}",
            "header-deadline",
            timeout_seconds=0.08,
        )
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "total deadline"):
            provider.capabilities()
        self.assertLess(time.monotonic() - started, 0.25)

    def test_connect_obeys_absolute_deadline(self) -> None:
        released = threading.Event()

        class BlockingConnectSocket:
            def settimeout(self, _timeout):
                pass

            def connect(self, _target):
                released.wait(1)

            def getpeername(self):
                return ("127.0.0.1", 8443)

            def sendall(self, _data):
                raise OSError("closed by deadline")

            def shutdown(self, _how):
                released.set()

            def close(self):
                released.set()

        provider = OpenJiuwenGatewayProvider(
            "http://127.0.0.1:8443", "connect-deadline", timeout_seconds=0.05
        )
        started = time.monotonic()
        with patch(
            "template_runtime.openjiuwen_provider.socket.socket",
            return_value=BlockingConnectSocket(),
        ):
            with self.assertRaisesRegex(RuntimeError, "total deadline"):
                provider.capabilities()
        self.assertLess(time.monotonic() - started, 0.2)

    def test_tls_handshake_obeys_absolute_deadline(self) -> None:
        released = threading.Event()

        class ImmediateRawSocket:
            def settimeout(self, _timeout):
                pass

            def connect(self, _target):
                pass

            def getpeername(self):
                return ("127.0.0.1", 8443)

            def shutdown(self, _how):
                released.set()

            def close(self):
                pass

        class BlockingTLSSocket(ImmediateRawSocket):
            def do_handshake(self):
                released.wait(1)
                raise TimeoutError("closed by deadline")

        class BlockingTLSContext:
            check_hostname = True
            verify_mode = ssl.CERT_REQUIRED

            def wrap_socket(self, _raw, **kwargs):
                self.server_hostname = kwargs["server_hostname"]
                self.do_handshake_on_connect = kwargs["do_handshake_on_connect"]
                return BlockingTLSSocket()

        context = BlockingTLSContext()
        with patch(
            "template_runtime.openjiuwen_provider._require_public_numeric_ip",
            side_effect=lambda value: ipaddress.ip_address(value).compressed,
        ):
            provider = OpenJiuwenGatewayProvider(
                "https://gateway.test:8443", "tls-deadline",
                pinned_ip="127.0.0.1", timeout_seconds=0.05,
                ssl_context=context,
            )
        started = time.monotonic()
        with patch(
            "template_runtime.openjiuwen_provider.socket.socket",
            return_value=ImmediateRawSocket(),
        ):
            with self.assertRaisesRegex(RuntimeError, "total deadline"):
                provider.capabilities()
        self.assertEqual(context.server_hostname, "gateway.test")
        self.assertFalse(context.do_handshake_on_connect)
        self.assertLess(time.monotonic() - started, 0.2)

    def test_request_send_obeys_absolute_deadline(self) -> None:
        released = threading.Event()

        class BlockingSendSocket:
            def settimeout(self, _timeout):
                pass

            def connect(self, _target):
                pass

            def getpeername(self):
                return ("127.0.0.1", 8443)

            def sendall(self, _data):
                released.wait(1)
                raise OSError("closed by deadline")

            def shutdown(self, _how):
                released.set()

            def close(self):
                released.set()

        provider = OpenJiuwenGatewayProvider(
            "http://127.0.0.1:8443", "send-deadline", timeout_seconds=0.05
        )
        started = time.monotonic()
        with patch(
            "template_runtime.openjiuwen_provider.socket.socket",
            return_value=BlockingSendSocket(),
        ):
            with self.assertRaisesRegex(RuntimeError, "total deadline"):
                provider.start({"runtime_request_id": "rr_send_deadline"})
        self.assertLess(time.monotonic() - started, 0.2)

    def test_watchdog_threads_do_not_leak_after_success_or_deadline(self) -> None:
        handler = _gateway_handler()
        _, origin = self._serve_http(handler)
        OpenJiuwenGatewayProvider(origin, "success-watchdog").capabilities()
        handler.delay = 0.4
        with self.assertRaisesRegex(RuntimeError, "total deadline"):
            OpenJiuwenGatewayProvider(
                origin, "failure-watchdog", timeout_seconds=0.05
            ).capabilities()
        leaked = [
            thread
            for thread in threading.enumerate()
            if thread.name.startswith(_WATCHDOG_THREAD_PREFIX)
        ]
        self.assertEqual(leaked, [])

    def _https_fixture(self):
        openssl = shutil.which("openssl")
        if not openssl:
            self.skipTest("openssl is unavailable")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        key = root / "key.pem"
        certificate = root / "certificate.pem"
        subprocess.run(
            [
                openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(key), "-out", str(certificate), "-days", "1",
                "-subj", "/CN=gateway.test",
                "-addext", "subjectAltName=DNS:gateway.test",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        handler = _gateway_handler()
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        server.block_on_close = False
        observed_sni: list[str | None] = []
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(certificate, key)
        server_context.set_servername_callback(
            lambda _socket, name, _context: observed_sni.append(name)
        )
        server.socket = server_context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client_context = ssl.create_default_context(cafile=certificate)
        return server, handler, client_context, observed_sni

    def test_real_self_signed_https_uses_origin_sni_host_and_pinned_peer(self) -> None:
        server, handler, context, observed_sni = self._https_fixture()
        with patch(
            "template_runtime.openjiuwen_provider._require_public_numeric_ip",
            side_effect=lambda value: ipaddress.ip_address(value).compressed,
        ):
            provider = OpenJiuwenGatewayProvider(
                f"https://gateway.test:{server.server_port}",
                "tls-token",
                pinned_ip="127.0.0.1",
                ssl_context=context,
            )
            self.assertEqual(provider.capabilities(), CAPABILITIES)
        self.assertEqual(observed_sni, ["gateway.test"])
        self.assertEqual(handler.records[0][2], f"gateway.test:{server.server_port}")
        self.assertEqual(handler.records[0][3], "Bearer tls-token")

    def test_https_wrong_hostname_and_wrong_pin_fail_closed(self) -> None:
        server, _, context, _ = self._https_fixture()
        with patch(
            "template_runtime.openjiuwen_provider._require_public_numeric_ip",
            side_effect=lambda value: ipaddress.ip_address(value).compressed,
        ):
            wrong_hostname = OpenJiuwenGatewayProvider(
                f"https://wrong.test:{server.server_port}",
                "wrong-host",
                pinned_ip="127.0.0.1",
                ssl_context=context,
            )
            with self.assertRaises(RuntimeError):
                wrong_hostname.capabilities()
            wrong_pin = OpenJiuwenGatewayProvider(
                f"https://gateway.test:{server.server_port}",
                "wrong-pin",
                pinned_ip="127.0.0.2",
                ssl_context=context,
                timeout_seconds=0.1,
            )
            with self.assertRaises(RuntimeError):
                wrong_pin.capabilities()

    def test_numeric_peer_comparison_is_exact_for_ipv4_and_ipv6(self) -> None:
        self.assertTrue(_same_numeric_peer("127.0.0.1", "127.0.0.1"))
        self.assertFalse(_same_numeric_peer("127.0.0.1", "127.0.0.2"))
        self.assertTrue(_same_numeric_peer("0:0:0:0:0:0:0:1", "::1"))
        self.assertFalse(_same_numeric_peer("::1", "::2"))
        self.assertFalse(_same_numeric_peer("8.8.8.8", "not-an-ip"))

    def test_connected_peer_mismatch_is_rejected_before_any_http_bytes(self) -> None:
        class MismatchedSocket:
            sent = False
            closed = False

            def settimeout(self, _timeout):
                pass

            def connect(self, target):
                self.target = target

            def getpeername(self):
                return ("127.0.0.2", 8443)

            def sendall(self, _data):
                type(self).sent = True

            def shutdown(self, _how):
                pass

            def close(self):
                type(self).closed = True

        fake = MismatchedSocket()
        provider = OpenJiuwenGatewayProvider(
            "http://127.0.0.1:8443", "peer-mismatch-token"
        )
        with patch("template_runtime.openjiuwen_provider.socket.socket", return_value=fake):
            with self.assertRaisesRegex(RuntimeError, "pinned IP"):
                provider.capabilities()
        self.assertEqual(fake.target, ("127.0.0.1", 8443))
        self.assertFalse(MismatchedSocket.sent)
        self.assertTrue(MismatchedSocket.closed)

    def test_ipv6_literal_loopback_get_when_available(self) -> None:
        if not socket.has_ipv6:
            self.skipTest("IPv6 is unavailable")
        handler = _gateway_handler()
        _, origin = self._serve_http(handler, ipv6=True)
        provider = OpenJiuwenGatewayProvider(origin, "ipv6-token")
        self.assertEqual(provider.capabilities(), CAPABILITIES)
        self.assertEqual(handler.records[0][2].split("]", 1)[0], "[::1")

    def test_transport_never_calls_dns_or_urllib(self) -> None:
        handler = _gateway_handler()
        _, origin = self._serve_http(handler)
        with patch("socket.getaddrinfo", side_effect=AssertionError("DNS forbidden")):
            self.assertEqual(
                OpenJiuwenGatewayProvider(origin, "no-dns").capabilities(),
                CAPABILITIES,
            )


if __name__ == "__main__":
    unittest.main()
