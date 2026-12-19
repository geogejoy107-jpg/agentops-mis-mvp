from __future__ import annotations

import json
import math
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ssl
import threading
import unittest
from unittest.mock import patch

from template_runtime.research_execution_gateway import (
    GovernedResearchExecutionGateway,
    RESEARCH_EXECUTION_GATEWAY_MAX_RESPONSE_BYTES,
    ResearchExecutionGatewayClient,
)


CAPABILITIES = {
    "schema_version": "research-execution-gateway-capabilities/v1",
    "status": "ready",
    "durable_store": True,
    "restart_recovery": True,
    "idempotent_dispatch": True,
    "readback_by_request_hash": True,
    "independent_signer": True,
    "signer_key_id": "research-executor-key-1",
    "signer_key_fingerprint_sha256": "d" * 64,
    "receipt_purpose": "research.execution-dispatch.v1",
}


def _gateway_handler():
    class GatewayHandler(BaseHTTPRequestHandler):
        body = b'{"dispatch_id":"dsp_1","durably_observed":true}'
        status = 200
        content_type: str | None = "application/json"
        framing = "length"
        records: list[dict[str, object]] = []

        def _serve(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            request_body = self.rfile.read(length) if length else b""
            type(self).records.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "host": self.headers.get("Host"),
                    "authorization": self.headers.get("Authorization"),
                    "content_type": self.headers.get("Content-Type"),
                    "content_length": self.headers.get("Content-Length"),
                    "transfer_encoding": self.headers.get("Transfer-Encoding"),
                    "body": request_body,
                }
            )
            self.send_response(type(self).status)
            if type(self).content_type is not None:
                self.send_header("Content-Type", type(self).content_type)
            if type(self).framing == "length":
                self.send_header("Content-Length", str(len(type(self).body)))
            elif type(self).framing == "oversized":
                self.send_header(
                    "Content-Length",
                    str(RESEARCH_EXECUTION_GATEWAY_MAX_RESPONSE_BYTES + 1),
                )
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


class ResearchExecutionGatewayClientTests(unittest.TestCase):
    def _serve_http(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        server.block_on_close = False
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_port}"

    def test_environment_is_optional_and_invalid_configuration_fails_closed(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(ResearchExecutionGatewayClient.from_environment())
        with patch.dict(
            os.environ,
            {
                "AGENTOPS_RESEARCH_EXECUTION_GATEWAY_URL": (
                    "https://research-gateway.example"
                ),
                "AGENTOPS_RESEARCH_EXECUTION_GATEWAY_TOKEN": "secret",
            },
            clear=True,
        ):
            self.assertIsNone(ResearchExecutionGatewayClient.from_environment())
        with patch.dict(
            os.environ,
            {
                "AGENTOPS_RESEARCH_EXECUTION_GATEWAY_URL": "http://localhost:8080",
                "AGENTOPS_RESEARCH_EXECUTION_GATEWAY_TOKEN": "secret",
            },
            clear=True,
        ):
            self.assertIsNone(ResearchExecutionGatewayClient.from_environment())
        with patch.dict(
            os.environ,
            {
                "AGENTOPS_RESEARCH_EXECUTION_GATEWAY_URL": "http://127.0.0.1:8080",
                "AGENTOPS_RESEARCH_EXECUTION_GATEWAY_TOKEN": " secret",
            },
            clear=True,
        ):
            self.assertIsNone(ResearchExecutionGatewayClient.from_environment())
        with patch.dict(
            os.environ,
            {
                "AGENTOPS_RESEARCH_EXECUTION_GATEWAY_URL": "http://127.0.0.1:8080",
                "AGENTOPS_RESEARCH_EXECUTION_GATEWAY_TOKEN": "secret",
            },
            clear=True,
        ):
            self.assertIsNone(ResearchExecutionGatewayClient.from_environment())

    def test_origin_token_and_deadline_are_bounded(self) -> None:
        secure = ResearchExecutionGatewayClient(
            "https://research-gateway.example", "token", pinned_ip="8.8.8.8"
        )
        self.assertEqual(secure.pinned_ip, "8.8.8.8")
        for invalid_origin, pin in (
            ("http://localhost:8080", None),
            ("http://10.0.0.1:8080", None),
            ("https://research-gateway.example", None),
            ("https://user:pass@research-gateway.example", "8.8.8.8"),
            ("https://research-gateway.example/base", "8.8.8.8"),
        ):
            with self.subTest(origin=invalid_origin), self.assertRaises(ValueError):
                ResearchExecutionGatewayClient(
                    invalid_origin, "token", pinned_ip=pin
                )
        for invalid_token in (
            "", " token", "token ", "two words", "line\nbreak", "密钥", "x" * 8193,
        ):
            with self.subTest(token=invalid_token[:16]), self.assertRaises(ValueError):
                ResearchExecutionGatewayClient(
                    "http://127.0.0.1:8080", invalid_token
                )
        for invalid_timeout in (
            True, False, 0, -1, 30.0001, math.inf, -math.inf, math.nan, "30", None,
        ):
            with self.subTest(timeout=invalid_timeout), self.assertRaises(ValueError):
                ResearchExecutionGatewayClient(
                    "http://127.0.0.1:8080",
                    "token",
                    timeout_seconds=invalid_timeout,
                )
        with self.assertRaisesRegex(ValueError, "certificate verification"):
            ResearchExecutionGatewayClient(
                "https://research-gateway.example",
                "token",
                pinned_ip="8.8.8.8",
                ssl_context=ssl._create_unverified_context(),
            )

    def test_loopback_dispatch_uses_exact_canonical_fixed_length_json(self) -> None:
        handler = _gateway_handler()
        server, origin = self._serve_http(handler)
        client = ResearchExecutionGatewayClient(origin, "secret-token")
        payload = {
            "workspace_id": "ws_1",
            "operation_request_hash": "a" * 64,
            "attempt_id": "att_1",
        }

        observed = client.dispatch_attempt_once(payload)

        self.assertEqual(observed["dispatch_id"], "dsp_1")
        self.assertEqual(len(handler.records), 1)
        record = handler.records[0]
        expected_body = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["path"], "/v1/research/attempt-dispatches")
        self.assertEqual(record["host"], f"127.0.0.1:{server.server_port}")
        self.assertEqual(record["authorization"], "Bearer secret-token")
        self.assertEqual(record["content_type"], "application/json")
        self.assertEqual(record["content_length"], str(len(expected_body)))
        self.assertIsNone(record["transfer_encoding"])
        self.assertEqual(record["body"], expected_body)

    def test_find_is_get_by_canonical_hash_and_404_is_absent(self) -> None:
        handler = _gateway_handler()
        handler.status = 404
        handler.body = b'{"error":"not_found"}'
        _server, origin = self._serve_http(handler)
        client = ResearchExecutionGatewayClient(origin, "token")
        request_hash = "b" * 64

        self.assertIsNone(
            client.find_attempt_dispatch_by_request_hash(request_hash)
        )
        record = handler.records[0]
        self.assertEqual(record["method"], "GET")
        self.assertEqual(
            record["path"],
            "/v1/research/attempt-dispatches/by-request-hash/" + request_hash,
        )
        self.assertEqual(record["content_type"], "application/json")
        self.assertEqual(record["content_length"], "0")
        self.assertEqual(record["body"], b"")
        for invalid in ("", "A" * 64, "a" * 63, "g" * 64, 123):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                client.find_attempt_dispatch_by_request_hash(invalid)  # type: ignore[arg-type]
        self.assertEqual(len(handler.records), 1)

    def test_capabilities_requires_exact_frozen_ready_contract(self) -> None:
        handler = _gateway_handler()
        handler.body = json.dumps(
            CAPABILITIES, sort_keys=True, separators=(",", ":")
        ).encode()
        _server, origin = self._serve_http(handler)
        client = ResearchExecutionGatewayClient(origin, "token")

        self.assertEqual(client.capabilities(), CAPABILITIES)
        record = handler.records[0]
        self.assertEqual(record["method"], "GET")
        self.assertEqual(
            record["path"],
            "/v1/research/attempt-dispatches/capabilities",
        )
        self.assertEqual(record["content_length"], "0")
        self.assertEqual(record["body"], b"")

    def test_capabilities_fail_closed_on_each_frozen_boundary(self) -> None:
        mutations = (
            {"status": "degraded"},
            {"durable_store": False},
            {"restart_recovery": False},
            {"idempotent_dispatch": False},
            {"readback_by_request_hash": False},
            {"independent_signer": False},
            {"signer_key_id": "unsafe key"},
            {"signer_key_fingerprint_sha256": "D" * 64},
            {"receipt_purpose": "other-purpose"},
            {"unexpected": True},
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                handler = _gateway_handler()
                capability = {**CAPABILITIES, **mutation}
                handler.body = json.dumps(
                    capability, sort_keys=True, separators=(",", ":")
                ).encode()
                _server, origin = self._serve_http(handler)
                client = ResearchExecutionGatewayClient(origin, "token")
                with self.assertRaisesRegex(RuntimeError, "frozen production"):
                    client.capabilities()

    def test_redirect_chunked_oversize_and_non_json_responses_are_rejected(self) -> None:
        cases = (
            {"status": 302},
            {"framing": "chunked"},
            {"framing": "oversized"},
            {"content_type": "text/plain"},
            {"body": b"not-json"},
        )
        for config in cases:
            with self.subTest(config=config):
                handler = _gateway_handler()
                for field, value in config.items():
                    setattr(handler, field, value)
                _server, origin = self._serve_http(handler)
                client = ResearchExecutionGatewayClient(origin, "token")
                with self.assertRaises(RuntimeError):
                    client.dispatch_attempt_once(
                        {"operation_request_hash": "c" * 64}
                    )

    def test_governed_composition_requires_independent_operator_bound_signer(self) -> None:
        class Issuer:
            key_id = "core-key"
            public_key_fingerprint = "a" * 64

        class Core:
            issuer = Issuer()

        client = ResearchExecutionGatewayClient(
            "http://127.0.0.1:8080", "token"
        )
        for key_id, fingerprint in (
            ("core-key", "b" * 64),
            ("gateway-key", "a" * 64),
            ("unsafe key", "b" * 64),
            ("gateway-key", "B" * 64),
        ):
            with self.subTest(key_id=key_id, fingerprint=fingerprint), \
                 self.assertRaises(ValueError):
                GovernedResearchExecutionGateway(
                    core=Core(), client=client,
                    expected_signer_key_id=key_id,
                    expected_signer_fingerprint=fingerprint,
                )

    def test_recovery_reads_before_exact_resubmit_and_never_creates_authority(self) -> None:
        class Issuer:
            key_id = "core-key"
            public_key_fingerprint = "a" * 64

        class Core:
            issuer = Issuer()

            def __init__(self):
                self.reads = 0

            def find_attempt_dispatch_authorization(self, **values):
                self.reads += 1
                return None

        class Client:
            base_url = "https://gateway.example"

            def __init__(self, observed=None):
                self.observed = observed
                self.posts = 0

            def find_attempt_dispatch_by_request_hash(self, request_hash):
                return self.observed

            def dispatch_attempt_once(self, payload):
                self.posts += 1
                return payload

        values = {
            "refs": object(), "operation_request_hash": "f" * 64,
            "idempotency_key": "idem", "requested_at": "2026-08-12T00:00:00Z",
            "attempt_id": "attempt_1", "prepared_action_id": "action_1",
            "approval_id": "approval_1",
        }
        accepted = {"dispatch_id": "dispatch_1"}
        core = Core()
        client = Client(accepted)
        gateway = GovernedResearchExecutionGateway(
            core=core, client=client,
            expected_signer_key_id="gateway-key",
            expected_signer_fingerprint="b" * 64,
        )
        self.assertEqual(gateway.recover_attempt_dispatch_once(**values), accepted)
        self.assertEqual((core.reads, client.posts), (0, 0))

        client.observed = None
        with self.assertRaisesRegex(RuntimeError, "no signed launch snapshot"):
            gateway.recover_attempt_dispatch_once(**values)
        self.assertEqual((core.reads, client.posts), (1, 0))

        authority = {
            "launch_spec": {
                **{key: values[key] for key in (
                    "idempotency_key", "requested_at", "attempt_id",
                    "prepared_action_id", "approval_id",
                )},
            },
            "launch_spec_hash": "c" * 64,
            "authorization_receipt": {"receipt_hash": "d" * 64},
            "dispatch_authorization_receipt": {"receipt_hash": "e" * 64},
        }
        core.find_attempt_dispatch_authorization = lambda **_values: authority
        recovered = gateway.recover_attempt_dispatch_once(**values)
        self.assertEqual(client.posts, 1)
        self.assertEqual(
            recovered,
            {
                "schema_version": "research-attempt-dispatch-request/v1",
                "operation_request_hash": "f" * 64,
                "launch_spec": authority["launch_spec"],
                "launch_spec_hash": "c" * 64,
                "execution_authorization_receipt": authority[
                    "authorization_receipt"
                ],
                "dispatch_authorization_receipt": authority[
                    "dispatch_authorization_receipt"
                ],
            },
        )


if __name__ == "__main__":
    unittest.main()
