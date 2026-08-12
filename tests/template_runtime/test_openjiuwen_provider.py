from __future__ import annotations

import json
import math
import os
import unittest
from unittest.mock import MagicMock, patch

from template_runtime.openjiuwen_provider import OpenJiuwenGatewayProvider


class OpenJiuwenGatewayProviderTests(unittest.TestCase):
    def test_timeout_is_finite_positive_and_production_bounded(self) -> None:
        for invalid in (
            True, False, 0, -1, 30.0001, 31, math.inf, -math.inf, math.nan,
            "30", None,
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                OpenJiuwenGatewayProvider(
                    "https://gateway.example", "token", timeout_seconds=invalid
                )
        for valid in (0.001, 1, 29.999, 30):
            with self.subTest(valid=valid):
                provider = OpenJiuwenGatewayProvider(
                    "https://gateway.example", "token", timeout_seconds=valid
                )
                self.assertEqual(provider.timeout_seconds, float(valid))

    def test_environment_is_fail_closed_without_https_and_credentials(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(OpenJiuwenGatewayProvider.from_environment())
        with patch.dict(os.environ, {
            "AGENTOPS_OPENJIUWEN_GATEWAY_URL": "http://gateway.invalid",
            "AGENTOPS_OPENJIUWEN_GATEWAY_TOKEN": "secret",
        }, clear=True):
            self.assertIsNone(OpenJiuwenGatewayProvider.from_environment())

    @patch("template_runtime.openjiuwen_provider.urlopen")
    def test_start_sends_reference_only_bounded_request(self, mocked_urlopen) -> None:
        response = MagicMock()
        response.status = 200
        response.read.return_value = json.dumps({"state": "running"}).encode()
        mocked_urlopen.return_value.__enter__.return_value = response
        provider = OpenJiuwenGatewayProvider("https://gateway.example", "secret-token")
        result = provider.start({
            "runtime_request_id": "rr_1", "workspace_id": "ws_1",
            "input_ref": "artifact:input_1", "raw_prompt": "must-not-leave",
        })
        self.assertEqual(result["state"], "running")
        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://gateway.example/v1/runtime/start")
        self.assertNotIn(b"must-not-leave", request.data)
        self.assertEqual(request.headers["Authorization"], "Bearer secret-token")

    @patch("template_runtime.openjiuwen_provider.urlopen")
    def test_oversized_or_non_object_response_fails(self, mocked_urlopen) -> None:
        provider = OpenJiuwenGatewayProvider("https://gateway.example", "token")
        response = MagicMock(status=200)
        mocked_urlopen.return_value.__enter__.return_value = response
        response.read.return_value = b"x" * (1024 * 1024 + 1)
        with self.assertRaises(RuntimeError):
            provider.cancel("rr_1", "cancel_token_1")
        response.read.return_value = b"[]"
        with self.assertRaises(RuntimeError):
            provider.cancel("rr_1", "cancel_token_1")

    @patch("template_runtime.openjiuwen_provider.urlopen")
    def test_resume_and_reconcile_send_exact_durable_intent_token(self, mocked_urlopen) -> None:
        response = MagicMock(status=200)
        response.read.return_value = b'{"state":"running","resume_intent_token":"token_1"}'
        mocked_urlopen.return_value.__enter__.return_value = response
        provider = OpenJiuwenGatewayProvider("https://gateway.example", "token")
        provider.resume("rr_1", "checkpoint_1", "token_1")
        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(
            json.loads(request.data),
            {"checkpoint_ref": "checkpoint_1", "resume_intent_token": "token_1"},
        )
        provider.reconcile("rr_1", "token_1")
        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(json.loads(request.data), {"resume_intent_token": "token_1"})
        provider.cancel("rr_1", "cancel_token_1")
        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(
            json.loads(request.data), {"cancel_intent_token": "cancel_token_1"}
        )
        provider.reconcile("rr_1", "token_1", "cancel_token_1")
        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(
            json.loads(request.data),
            {
                "resume_intent_token": "token_1",
                "cancel_intent_token": "cancel_token_1",
            },
        )


if __name__ == "__main__":
    unittest.main()
