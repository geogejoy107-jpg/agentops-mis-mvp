"""Pinned HTTP client for the production Research Execution Gateway.

The client is deliberately only a wire boundary.  It neither derives nor signs
execution authority and it never persists its bearer credential.  Callers must
construct the complete governed dispatch document before invoking it.

Transport follows the hardened openJiuwen gateway model: HTTP is restricted to
a literal loopback origin, while HTTPS connects directly to one pinned numeric
address and retains the origin hostname for SNI and certificate verification.
Ambient proxies, redirects, DNS lookup at request time, chunked framing, and
unbounded response bodies are not used or accepted.
"""

from __future__ import annotations

import http.client
import hashlib
import json
import math
import os
import re
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from .openjiuwen_provider import (
    _DEFAULT_SSL_CONTEXT,
    _PinnedHTTPConnection,
    _SocketHolder,
    _WATCHDOG_JOIN_SECONDS,
    _deadline_watchdog,
    _normalized_numeric_ip,
    _read_exact_fixed_body,
    _remaining,
    _require_loopback_numeric_ip,
    _require_public_numeric_ip,
    _single_header_values,
)


RESEARCH_EXECUTION_GATEWAY_MAX_TIMEOUT_SECONDS = 30.0
RESEARCH_EXECUTION_GATEWAY_DEFAULT_TIMEOUT_SECONDS = 15.0
RESEARCH_EXECUTION_GATEWAY_MAX_REQUEST_BYTES = 1024 * 1024
RESEARCH_EXECUTION_GATEWAY_MAX_RESPONSE_BYTES = 1024 * 1024
_LOWER_SHA256 = re.compile(r"[0-9a-f]{64}")
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_WATCHDOG_THREAD_PREFIX = "research-execution-gateway-deadline-watchdog"
_CAPABILITY_FIELDS = frozenset(
    {
        "schema_version",
        "status",
        "durable_store",
        "restart_recovery",
        "idempotent_dispatch",
        "readback_by_request_hash",
        "independent_signer",
        "signer_key_id",
        "signer_key_fingerprint_sha256",
        "receipt_purpose",
    }
)
_READY_BINDINGS: set[tuple[str, str, str, str]] = set()
_READY_BINDINGS_LOCK = threading.Lock()


class GovernedResearchExecutionGateway:
    """Production composition of Core launch authority and the gateway wire."""

    def __init__(
        self,
        *,
        core: Any,
        client: "ResearchExecutionGatewayClient",
        expected_signer_key_id: str,
        expected_signer_fingerprint: str,
    ) -> None:
        if _SAFE_ID.fullmatch(expected_signer_key_id) is None:
            raise ValueError("Research Execution Gateway signer key id is invalid")
        if _LOWER_SHA256.fullmatch(expected_signer_fingerprint) is None:
            raise ValueError("Research Execution Gateway signer fingerprint is invalid")
        if (
            expected_signer_key_id == getattr(core.issuer, "key_id", None)
            or expected_signer_fingerprint
            == getattr(core.issuer, "public_key_fingerprint", None)
        ):
            raise ValueError(
                "Research Execution Gateway signer must be independent from Core"
            )
        self._core = core
        self._client = client
        self._expected_signer_key_id = expected_signer_key_id
        self._expected_signer_fingerprint = expected_signer_fingerprint
        self._gateway_audience = "research_execution_gateway"
        self._gateway_origin_hash = hashlib.sha256(
            client.base_url.encode("ascii")
        ).hexdigest()

    @classmethod
    def from_environment(
        cls, *, core: Any,
    ) -> "GovernedResearchExecutionGateway | None":
        client = ResearchExecutionGatewayClient.from_environment()
        key_id = str(
            os.environ.get("AGENTOPS_RESEARCH_EXECUTION_GATEWAY_SIGNER_KEY_ID") or ""
        )
        fingerprint = str(
            os.environ.get(
                "AGENTOPS_RESEARCH_EXECUTION_GATEWAY_SIGNER_FINGERPRINT_SHA256"
            )
            or ""
        )
        if client is None or not key_id or not fingerprint:
            return None
        try:
            trust_path = getattr(core.issuer, "trust_store_path", None)
            if trust_path is None:
                return None
            store = json.loads(Path(trust_path).read_text(encoding="utf-8"))
            keys = store.get("keys") if isinstance(store, Mapping) else None
            trusted = keys.get(key_id) if isinstance(keys, Mapping) else None
            if (
                not isinstance(trusted, Mapping)
                or trusted.get("algorithm") != "ed25519"
                or trusted.get("revoked") is not False
                or "research.execution-dispatch.v1"
                not in trusted.get("purposes", ())
            ):
                return None
            public_key_pem = str(trusted.get("public_key_pem") or "")
            completed = subprocess.run(
                [core.issuer.openssl, "pkey", "-pubin", "-outform", "DER"],
                input=public_key_pem.encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            if (
                completed.returncode != 0
                or not completed.stdout
                or hashlib.sha256(completed.stdout).hexdigest()
                != fingerprint
            ):
                return None
            binding = (client.base_url, client.pinned_ip, key_id, fingerprint)
            with _READY_BINDINGS_LOCK:
                ready = binding in _READY_BINDINGS
            if not ready:
                capabilities = client.capabilities()
                if (
                    capabilities.get("signer_key_id") != key_id
                    or capabilities.get("signer_key_fingerprint_sha256")
                    != fingerprint
                ):
                    return None
                with _READY_BINDINGS_LOCK:
                    _READY_BINDINGS.add(binding)
            return cls(
                core=core,
                client=client,
                expected_signer_key_id=key_id,
                expected_signer_fingerprint=fingerprint,
            )
        except (
            AttributeError, OSError, RuntimeError, ValueError,
            json.JSONDecodeError, subprocess.SubprocessError,
        ):
            return None

    def preflight_attempt_dispatch(self) -> None:
        """Fail before Core intent/approval mutation unless the producer is ready."""

        capabilities = self._client.capabilities()
        if (
            capabilities.get("signer_key_id") != self._expected_signer_key_id
            or capabilities.get("signer_key_fingerprint_sha256")
            != self._expected_signer_fingerprint
        ):
            raise RuntimeError(
                "Research Execution Gateway signer differs from operator binding"
            )

    def dispatch_attempt_once(
        self,
        *,
        refs: Any,
        operation_request_hash: str,
        idempotency_key: str,
        requested_at: str,
        attempt_id: str,
        prepared_action_id: str,
        approval_id: str,
    ) -> Mapping[str, Any]:
        authority = self._core.prepare_attempt_dispatch_once(
            refs=refs,
            operation_request_hash=operation_request_hash,
            attempt_id=attempt_id,
            gateway_audience=self._gateway_audience,
            gateway_origin_hash=self._gateway_origin_hash,
            gateway_signer_key_id=self._expected_signer_key_id,
            gateway_signer_fingerprint=self._expected_signer_fingerprint,
        )
        launch_spec = dict(authority["launch_spec"])
        exact = {
            "idempotency_key": idempotency_key,
            "requested_at": requested_at,
            "attempt_id": attempt_id,
            "prepared_action_id": prepared_action_id,
            "approval_id": approval_id,
        }
        if any(launch_spec.get(key) != value for key, value in exact.items()):
            raise RuntimeError(
                "Research execution launch snapshot differs from the request"
            )
        return self._client.dispatch_attempt_once(self._dispatch_document(
            operation_request_hash=operation_request_hash,
            authority=authority,
        ))

    @staticmethod
    def _dispatch_document(
        *, operation_request_hash: str, authority: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        return {
            "schema_version": "research-attempt-dispatch-request/v1",
            "operation_request_hash": operation_request_hash,
            "launch_spec": authority["launch_spec"],
            "launch_spec_hash": authority["launch_spec_hash"],
            "execution_authorization_receipt": authority[
                "authorization_receipt"
            ],
            "dispatch_authorization_receipt": authority[
                "dispatch_authorization_receipt"
            ],
        }

    def recover_attempt_dispatch_once(
        self,
        *,
        refs: Any,
        operation_request_hash: str,
        idempotency_key: str,
        requested_at: str,
        attempt_id: str,
        prepared_action_id: str,
        approval_id: str,
    ) -> Mapping[str, Any]:
        """Read first, then safely resubmit the same signed snapshot if absent."""

        observed = self._client.find_attempt_dispatch_by_request_hash(
            operation_request_hash,
        )
        if observed is not None:
            return observed
        authority = self._core.find_attempt_dispatch_authorization(
            refs=refs,
            operation_request_hash=operation_request_hash,
            attempt_id=attempt_id,
            gateway_audience=self._gateway_audience,
            gateway_origin_hash=self._gateway_origin_hash,
            gateway_signer_key_id=self._expected_signer_key_id,
            gateway_signer_fingerprint=self._expected_signer_fingerprint,
        )
        if authority is None:
            raise RuntimeError(
                "Research execution has no signed launch snapshot to recover"
            )
        launch_spec = authority["launch_spec"]
        exact = {
            "idempotency_key": idempotency_key,
            "requested_at": requested_at,
            "attempt_id": attempt_id,
            "prepared_action_id": prepared_action_id,
            "approval_id": approval_id,
        }
        if any(launch_spec.get(key) != value for key, value in exact.items()):
            raise RuntimeError(
                "Research execution recovery differs from the signed launch snapshot"
            )
        return self._client.dispatch_attempt_once(self._dispatch_document(
            operation_request_hash=operation_request_hash,
            authority=authority,
        ))

    def find_attempt_dispatch_by_request_hash(
        self, *, refs: Any, operation_request_hash: str,
    ) -> Mapping[str, Any] | None:
        del refs
        return self._client.find_attempt_dispatch_by_request_hash(
            operation_request_hash,
        )

    def finalize_attempt_dispatch_once(self, **values: Any) -> Mapping[str, Any]:
        return self._core.finalize_attempt_dispatch_once(**values)

    def find_committed_attempt_execution_by_request_hash(
        self, **values: Any,
    ) -> Mapping[str, Any] | None:
        return self._core.find_committed_attempt_execution_by_request_hash(**values)


class ResearchExecutionGatewayClient:
    """Bounded client for one durable Research Attempt dispatch."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_seconds: float = RESEARCH_EXECUTION_GATEWAY_DEFAULT_TIMEOUT_SECONDS,
        pinned_ip: str | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        if not isinstance(base_url, str) or not 1 <= len(base_url) <= 2048:
            raise ValueError("Research Execution Gateway origin is invalid")
        if any(
            character.isspace()
            or ord(character) < 0x20
            or ord(character) == 0x7F
            or ord(character) > 0x7E
            for character in base_url
        ):
            raise ValueError("Research Execution Gateway origin is invalid")

        parsed = urlparse(base_url)
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Research Execution Gateway port is invalid") from exc
        hostname = str(parsed.hostname or "")
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or not hostname
            or parsed.path not in {"", "/"}
            or parsed.params
            or parsed.query
            or parsed.fragment
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise ValueError(
                "Research Execution Gateway must be an HTTPS origin or literal "
                "loopback HTTP origin"
            )

        if parsed.scheme == "http":
            direct_ip = _require_loopback_numeric_ip(hostname)
            if pinned_ip is not None and _normalized_numeric_ip(pinned_ip) != direct_ip:
                raise ValueError(
                    "Research Execution Gateway HTTP pin must equal its literal origin"
                )
            if ssl_context is not None:
                raise ValueError(
                    "Research Execution Gateway HTTP cannot use a TLS context"
                )
        else:
            try:
                numeric_origin = _normalized_numeric_ip(hostname)
            except ValueError:
                numeric_origin = None
            selected_pin = pinned_ip if pinned_ip is not None else numeric_origin
            if selected_pin is None:
                raise ValueError(
                    "Research Execution Gateway HTTPS origin requires a pinned IP"
                )
            direct_ip = _require_public_numeric_ip(selected_pin)
            if numeric_origin is not None and direct_ip != _require_public_numeric_ip(
                numeric_origin
            ):
                raise ValueError(
                    "Research Execution Gateway HTTPS numeric origin and pin must match"
                )

        if (
            not isinstance(token, str)
            or not 1 <= len(token) <= 8192
            or token.strip() != token
            or any(not 0x21 <= ord(character) <= 0x7E for character in token)
        ):
            raise ValueError("Research Execution Gateway bearer credential is invalid")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(float(timeout_seconds))
            or float(timeout_seconds) <= 0
            or float(timeout_seconds) > RESEARCH_EXECUTION_GATEWAY_MAX_TIMEOUT_SECONDS
        ):
            raise ValueError(
                "Research Execution Gateway timeout must be finite and in (0, 30]"
            )

        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = float(timeout_seconds)
        self.pinned_ip = direct_ip
        self._token = token
        self._hostname = hostname
        self._port = port or (443 if parsed.scheme == "https" else 80)
        self._authority = parsed.netloc
        selected_context = (
            (ssl_context or _DEFAULT_SSL_CONTEXT)
            if parsed.scheme == "https"
            else None
        )
        if selected_context is not None and (
            not selected_context.check_hostname
            or selected_context.verify_mode != ssl.CERT_REQUIRED
        ):
            raise ValueError(
                "Research Execution Gateway HTTPS requires hostname and certificate "
                "verification"
            )
        self._ssl_context = selected_context

    @classmethod
    def from_environment(cls) -> "ResearchExecutionGatewayClient | None":
        # Never repair or normalize credentials from the environment.  A value
        # with surrounding whitespace is invalid rather than a different token.
        base_url = str(
            os.environ.get("AGENTOPS_RESEARCH_EXECUTION_GATEWAY_URL") or ""
        )
        token = str(
            os.environ.get("AGENTOPS_RESEARCH_EXECUTION_GATEWAY_TOKEN") or ""
        )
        pinned_ip = str(
            os.environ.get("AGENTOPS_RESEARCH_EXECUTION_GATEWAY_PINNED_IP") or ""
        )
        if not base_url or not token:
            return None
        try:
            if urlparse(base_url).scheme != "https":
                return None
            return cls(base_url, token, pinned_ip=pinned_ip or None)
        except (ValueError, RuntimeError):
            return None

    def dispatch_attempt_once(
        self, payload: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """Submit a complete governed dispatch document exactly once.

        Idempotency is owned by the canonical operation request hash inside the
        document and by the gateway.  This client does not generate authority,
        retry the POST, or sign any part of the request.
        """

        if not isinstance(payload, Mapping):
            raise TypeError("Research execution dispatch payload must be a mapping")
        observed = self._request_json(
            "/v1/research/attempt-dispatches",
            method="POST",
            payload=payload,
            allow_not_found=False,
        )
        if observed is None:  # pragma: no cover - impossible by contract
            raise RuntimeError("Research Execution Gateway dispatch was not found")
        return observed

    def capabilities(self) -> Mapping[str, Any]:
        """Read and verify the frozen production capability document."""

        observed = self._request_json(
            "/v1/research/attempt-dispatches/capabilities",
            method="GET",
            payload=None,
            allow_not_found=False,
        )
        if observed is None:  # pragma: no cover - impossible by contract
            raise RuntimeError("Research Execution Gateway capabilities are absent")
        capability = dict(observed)
        if (
            set(capability) != _CAPABILITY_FIELDS
            or capability.get("schema_version")
            != "research-execution-gateway-capabilities/v1"
            or capability.get("status") != "ready"
            or any(
                capability.get(field) is not True
                for field in (
                    "durable_store",
                    "restart_recovery",
                    "idempotent_dispatch",
                    "readback_by_request_hash",
                    "independent_signer",
                )
            )
            or _SAFE_ID.fullmatch(str(capability.get("signer_key_id") or ""))
            is None
            or _LOWER_SHA256.fullmatch(
                str(capability.get("signer_key_fingerprint_sha256") or "")
            )
            is None
            or capability.get("receipt_purpose")
            != "research.execution-dispatch.v1"
        ):
            raise RuntimeError(
                "Research Execution Gateway capabilities do not match the frozen "
                "production contract"
            )
        return capability

    def find_attempt_dispatch_by_request_hash(
        self, operation_request_hash: str
    ) -> Mapping[str, Any] | None:
        """Read a durable dispatch by its canonical operation request hash."""

        if (
            not isinstance(operation_request_hash, str)
            or _LOWER_SHA256.fullmatch(operation_request_hash) is None
        ):
            raise ValueError("Research execution operation request hash is invalid")
        return self._request_json(
            "/v1/research/attempt-dispatches/by-request-hash/"
            + operation_request_hash,
            method="GET",
            payload=None,
            allow_not_found=True,
        )

    def _request_json(
        self,
        path: str,
        *,
        method: str,
        payload: Mapping[str, Any] | None,
        allow_not_found: bool,
    ) -> Mapping[str, Any] | None:
        deadline = time.monotonic() + self.timeout_seconds
        try:
            data = (
                b""
                if payload is None
                else json.dumps(
                    payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode("utf-8")
            )
        except (TypeError, ValueError, UnicodeEncodeError) as exc:
            raise RuntimeError(
                "Research Execution Gateway request is not canonical JSON"
            ) from exc
        if len(data) > RESEARCH_EXECUTION_GATEWAY_MAX_REQUEST_BYTES:
            raise RuntimeError(
                "Research Execution Gateway request exceeded the bounded limit"
            )

        _remaining(deadline)
        headers = {
            "Host": self._authority,
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Content-Length": str(len(data)),
            "Connection": "close",
        }
        holder = _SocketHolder()
        completed = threading.Event()
        watchdog = threading.Thread(
            target=_deadline_watchdog,
            args=(holder, completed, deadline),
            name=_WATCHDOG_THREAD_PREFIX,
            daemon=True,
        )
        connection = _PinnedHTTPConnection(
            origin_hostname=self._hostname,
            port=self._port,
            pinned_ip=self.pinned_ip,
            deadline=deadline,
            holder=holder,
            tls_context=self._ssl_context,
        )
        response: http.client.HTTPResponse | None = None
        watchdog.start()
        try:
            connection.putrequest(
                method, path, skip_host=True, skip_accept_encoding=True
            )
            for name, value in headers.items():
                connection.putheader(name, value)
            connection.endheaders(data)
            holder.tighten(deadline)
            response = connection.getresponse()
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "Research Execution Gateway request exceeded the total deadline"
                )
            if 300 <= response.status < 400:
                raise RuntimeError("Research Execution Gateway redirects are forbidden")
            not_found = allow_not_found and response.status == 404
            if response.status != 200 and not not_found:
                raise RuntimeError(
                    "Research Execution Gateway returned an unexpected status"
                )

            content_types = _single_header_values(response, "Content-Type")
            if len(content_types) != 1:
                raise RuntimeError(
                    "Research Execution Gateway response Content-Type is not "
                    "application/json"
                )
            media_type = content_types[0].partition(";")[0].strip().lower()
            if media_type != "application/json":
                raise RuntimeError(
                    "Research Execution Gateway response Content-Type is not "
                    "application/json"
                )
            body = _read_exact_fixed_body(
                response,
                holder=holder,
                max_bytes=RESEARCH_EXECUTION_GATEWAY_MAX_RESPONSE_BYTES,
                deadline=deadline,
            )
            _remaining(deadline)
            try:
                value = json.loads(body)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RuntimeError(
                    "Research Execution Gateway response is not valid JSON"
                ) from exc
            _remaining(deadline)
            if not isinstance(value, Mapping):
                raise RuntimeError(
                    "Research Execution Gateway response must be an object"
                )
            if not_found:
                return None
            return dict(value)
        except (socket.timeout, TimeoutError) as exc:
            raise RuntimeError(
                "Research Execution Gateway request exceeded the total deadline"
            ) from exc
        except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "Research Execution Gateway request exceeded the total deadline"
                ) from exc
            raise RuntimeError("Research Execution Gateway transport failed") from exc
        finally:
            completed.set()
            if response is not None:
                response.close()
            connection.close()
            holder.close()
            watchdog.join(timeout=_WATCHDOG_JOIN_SECONDS)
            if watchdog.is_alive():
                holder.shutdown()
                watchdog.join(timeout=_WATCHDOG_JOIN_SECONDS)


__all__ = [
    "GovernedResearchExecutionGateway",
    "RESEARCH_EXECUTION_GATEWAY_MAX_REQUEST_BYTES",
    "RESEARCH_EXECUTION_GATEWAY_MAX_RESPONSE_BYTES",
    "RESEARCH_EXECUTION_GATEWAY_MAX_TIMEOUT_SECONDS",
    "RESEARCH_EXECUTION_GATEWAY_DEFAULT_TIMEOUT_SECONDS",
    "ResearchExecutionGatewayClient",
]
