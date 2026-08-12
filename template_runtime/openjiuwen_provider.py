"""Production HTTPS gateway adapter for an exact-version openJiuwen deployment."""

from __future__ import annotations

import json
import math
import os
from typing import Any, Mapping
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from .openjiuwen_runtime import OPENJIUWEN_GATEWAY_MAX_TIMEOUT_SECONDS


class OpenJiuwenGatewayProvider:
    def __init__(self, base_url: str, token: str, *, timeout_seconds: float = 30) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("openJiuwen gateway must be an HTTPS origin without embedded credentials")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(float(timeout_seconds))
            or float(timeout_seconds) <= 0
            or float(timeout_seconds) > OPENJIUWEN_GATEWAY_MAX_TIMEOUT_SECONDS
        ):
            raise ValueError("openJiuwen gateway timeout must be finite and in (0, 30]")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout_seconds = float(timeout_seconds)

    @classmethod
    def from_environment(cls) -> "OpenJiuwenGatewayProvider | None":
        base_url = str(os.environ.get("AGENTOPS_OPENJIUWEN_GATEWAY_URL") or "").strip()
        token = str(os.environ.get("AGENTOPS_OPENJIUWEN_GATEWAY_TOKEN") or "").strip()
        if not base_url or not token:
            return None
        try:
            return cls(base_url, token)
        except ValueError:
            return None

    def start(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        allowed = {key: request.get(key) for key in (
            "runtime_request_id", "workspace_id", "project_id", "template_id", "profile_id",
            "run_id", "agent_id", "team_id", "provider", "model", "policy_hash",
            "idempotency_key", "checkpoint_ref", "input_ref",
        )}
        return self._post("/v1/runtime/start", allowed)

    def interrupt(self, runtime_request_id: str, reason: str) -> Mapping[str, Any]:
        return self._post(f"/v1/runtime/{quote(runtime_request_id, safe='')}/interrupt", {"reason": reason})

    def resume(
        self, runtime_request_id: str, checkpoint_ref: str, resume_intent_token: str
    ) -> Mapping[str, Any]:
        return self._post(
            f"/v1/runtime/{quote(runtime_request_id, safe='')}/resume",
            {
                "checkpoint_ref": checkpoint_ref,
                "resume_intent_token": resume_intent_token,
            },
        )

    def cancel(
        self, runtime_request_id: str, cancel_intent_token: str
    ) -> Mapping[str, Any]:
        return self._post(
            f"/v1/runtime/{quote(runtime_request_id, safe='')}/cancel",
            {"cancel_intent_token": cancel_intent_token},
        )

    def reconcile(
        self,
        runtime_request_id: str,
        resume_intent_token: str | None = None,
        cancel_intent_token: str | None = None,
    ) -> Mapping[str, Any]:
        payload = {}
        if resume_intent_token:
            payload["resume_intent_token"] = resume_intent_token
        if cancel_intent_token:
            payload["cancel_intent_token"] = cancel_intent_token
        return self._post(
            f"/v1/runtime/{quote(runtime_request_id, safe='')}/reconcile",
            payload,
        )

    def _post(self, path: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        request = Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"),
            method="POST",
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json", "Accept": "application/json"},
        )
        with urlopen(request, timeout=self.timeout_seconds) as response:
            if response.status < 200 or response.status >= 300:
                raise RuntimeError("openJiuwen gateway returned a non-success status")
            body = response.read(1024 * 1024 + 1)
        if len(body) > 1024 * 1024:
            raise RuntimeError("openJiuwen gateway response exceeded the bounded limit")
        value = json.loads(body)
        if not isinstance(value, Mapping):
            raise RuntimeError("openJiuwen gateway response must be an object")
        return dict(value)


__all__ = ["OpenJiuwenGatewayProvider"]
