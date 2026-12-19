"""Production gateway adapter for an exact-version openJiuwen deployment.

The transport deliberately does not use urllib, ambient proxies, redirects, or
DNS at request time.  Loopback HTTP connects to the literal address in the
origin.  HTTPS connects to one explicitly pinned public numeric address while
retaining the origin hostname for SNI, certificate verification, and Host.
"""

from __future__ import annotations

import copy
from collections import OrderedDict
import hashlib
import http.client
import ipaddress
import itertools
import json
import math
import os
import socket
import ssl
import threading
import time
from typing import Any, Mapping
from urllib.parse import quote, urlparse

from .openjiuwen_runtime import OPENJIUWEN_GATEWAY_MAX_TIMEOUT_SECONDS


OPENJIUWEN_CAPABILITY_PROBE_MAX_BYTES = 64 * 1024
OPENJIUWEN_CAPABILITY_PROBE_MAX_TIMEOUT_SECONDS = 5.0
OPENJIUWEN_CAPABILITY_PROBE_READY_TTL_SECONDS = 1.0
_MAX_GATEWAY_RESPONSE_BYTES = 1024 * 1024
_MAX_GATEWAY_REQUEST_BYTES = 1024 * 1024
_WATCHDOG_JOIN_SECONDS = 0.25
_WATCHDOG_THREAD_PREFIX = "openjiuwen-deadline-watchdog"
_MAX_CAPABILITY_STATES = 256
_CUSTOM_TRUST_IDENTITIES = itertools.count(1)
_DEFAULT_SSL_CONTEXT = ssl.create_default_context()


def _normalized_numeric_ip(value: str) -> str:
    if not isinstance(value, str) or value.strip() != value:
        raise ValueError("openJiuwen gateway pinned IP is invalid")
    try:
        return ipaddress.ip_address(value).compressed
    except ValueError as exc:
        raise ValueError("openJiuwen gateway pinned IP must be numeric") from exc


def _require_public_numeric_ip(value: str) -> str:
    """Validate a routable operator pin, including private deployment ranges."""

    normalized = _normalized_numeric_ip(value)
    address = ipaddress.ip_address(normalized)
    if (
        address.is_unspecified
        or address.is_multicast
        or address.is_loopback
        or address.is_link_local
        or "%" in value
    ):
        raise ValueError("openJiuwen HTTPS gateway pinned IP is not routable")
    return normalized


def _require_loopback_numeric_ip(value: str) -> str:
    normalized = _normalized_numeric_ip(value)
    if not ipaddress.ip_address(normalized).is_loopback:
        raise ValueError("openJiuwen HTTP gateway must use a literal loopback address")
    return normalized


def _same_numeric_peer(expected: str, observed: str) -> bool:
    try:
        return _normalized_numeric_ip(expected) == _normalized_numeric_ip(observed)
    except ValueError:
        return False


class _CapabilityProbeState:
    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.inflight = False
        self.generation = 0
        self.cache: Mapping[str, Any] | None = None
        self.cache_until = 0.0


_CAPABILITY_STATES_LOCK = threading.Lock()
_CAPABILITY_STATES: OrderedDict[
    tuple[str, str, str, str], _CapabilityProbeState
] = OrderedDict()


def _shared_capability_state(
    base_url: str, pinned_ip: str, token: str, trust_identity: str
) -> _CapabilityProbeState:
    credential_identity = hashlib.sha256(token.encode("utf-8")).hexdigest()
    key = (base_url, pinned_ip, credential_identity, trust_identity)
    with _CAPABILITY_STATES_LOCK:
        existing = _CAPABILITY_STATES.get(key)
        if existing is not None:
            _CAPABILITY_STATES.move_to_end(key)
            return existing
        now = time.monotonic()
        for stale_key, stale_state in tuple(_CAPABILITY_STATES.items()):
            if len(_CAPABILITY_STATES) < _MAX_CAPABILITY_STATES:
                break
            with stale_state.condition:
                evictable = (
                    not stale_state.inflight and stale_state.cache_until <= now
                )
            if evictable:
                del _CAPABILITY_STATES[stale_key]
        state = _CapabilityProbeState()
        if len(_CAPABILITY_STATES) >= _MAX_CAPABILITY_STATES:
            raise RuntimeError("openJiuwen gateway capability registry is at capacity")
        _CAPABILITY_STATES[key] = state
        return state


def _reset_capability_probe_states_for_tests() -> None:
    with _CAPABILITY_STATES_LOCK:
        _CAPABILITY_STATES.clear()


class _SocketHolder:
    """The watchdog's entire shared state: at most one transport socket."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._socket: socket.socket | ssl.SSLSocket | None = None

    def replace(self, transport: socket.socket | ssl.SSLSocket) -> None:
        with self._lock:
            self._socket = transport

    def shutdown(self) -> None:
        with self._lock:
            transport = self._socket
        if transport is not None:
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def tighten(self, deadline: float) -> None:
        with self._lock:
            transport = self._socket
        _tighten_socket(transport, deadline)

    def close(self) -> None:
        with self._lock:
            transport = self._socket
            self._socket = None
        if transport is not None:
            try:
                transport.close()
            except OSError:
                pass


def _deadline_watchdog(
    holder: _SocketHolder, completed: threading.Event, deadline: float
) -> None:
    remaining = max(0.0, deadline - time.monotonic())
    if not completed.wait(remaining):
        holder.shutdown()


def _remaining(deadline: float) -> float:
    value = deadline - time.monotonic()
    if value <= 0:
        raise RuntimeError("openJiuwen gateway request exceeded the total deadline")
    return value


def _tighten_socket(
    transport: socket.socket | ssl.SSLSocket | None, deadline: float
) -> None:
    if transport is None:
        raise RuntimeError("openJiuwen gateway transport socket is unavailable")
    try:
        transport.settimeout(max(0.001, _remaining(deadline)))
    except (OSError, ValueError) as exc:
        raise RuntimeError("openJiuwen gateway transport deadline failed") from exc


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """http.client connection whose peer is one prevalidated numeric address."""

    def __init__(
        self,
        *,
        origin_hostname: str,
        port: int,
        pinned_ip: str,
        deadline: float,
        holder: _SocketHolder,
        tls_context: ssl.SSLContext | None,
    ) -> None:
        super().__init__(host=origin_hostname, port=port, timeout=_remaining(deadline))
        self._origin_hostname = origin_hostname
        self._pinned_ip = pinned_ip
        self._deadline = deadline
        self._holder = holder
        self._tls_context = tls_context

    def connect(self) -> None:
        address = ipaddress.ip_address(self._pinned_ip)
        family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
        raw = socket.socket(family, socket.SOCK_STREAM)
        self._holder.replace(raw)
        try:
            _tighten_socket(raw, self._deadline)
            target: tuple[Any, ...]
            if family == socket.AF_INET6:
                target = (self._pinned_ip, self.port, 0, 0)
            else:
                target = (self._pinned_ip, self.port)
            raw.connect(target)
            if not _same_numeric_peer(self._pinned_ip, str(raw.getpeername()[0])):
                raise RuntimeError("openJiuwen gateway peer did not match the pinned IP")

            if self._tls_context is None:
                self.sock = raw
                return

            _tighten_socket(raw, self._deadline)
            wrapped = self._tls_context.wrap_socket(
                raw,
                server_hostname=self._origin_hostname,
                do_handshake_on_connect=False,
            )
            self._holder.replace(wrapped)
            while True:
                _tighten_socket(wrapped, self._deadline)
                try:
                    wrapped.do_handshake()
                    break
                except (ssl.SSLWantReadError, ssl.SSLWantWriteError):
                    continue
            if not _same_numeric_peer(self._pinned_ip, str(wrapped.getpeername()[0])):
                raise RuntimeError("openJiuwen gateway TLS peer did not match the pinned IP")
            self.sock = wrapped
        except Exception:
            raw.close()
            raise


def _single_header_values(response: http.client.HTTPResponse, name: str) -> list[str]:
    return [str(value) for value in (response.headers.get_all(name) or ())]


def _read_exact_fixed_body(
    response: http.client.HTTPResponse,
    *,
    holder: _SocketHolder,
    max_bytes: int,
    deadline: float,
) -> bytes:
    if _single_header_values(response, "Transfer-Encoding"):
        raise RuntimeError("openJiuwen gateway response Transfer-Encoding is forbidden")
    lengths = _single_header_values(response, "Content-Length")
    if len(lengths) != 1 or not lengths[0].isdigit():
        raise RuntimeError(
            "openJiuwen gateway response requires one valid Content-Length"
        )
    expected = int(lengths[0])
    if expected <= 0 or expected > max_bytes:
        raise RuntimeError(
            "openJiuwen gateway response Content-Length is outside the bounded limit"
        )

    body = bytearray()
    while len(body) < expected:
        holder.tighten(deadline)
        try:
            chunk = response.read(min(8192, expected - len(body)))
        except (OSError, http.client.HTTPException) as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "openJiuwen gateway request exceeded the total deadline"
                ) from exc
            raise RuntimeError("openJiuwen gateway response read failed") from exc
        if time.monotonic() >= deadline:
            raise RuntimeError("openJiuwen gateway request exceeded the total deadline")
        if not chunk:
            raise RuntimeError(
                "openJiuwen gateway response ended before Content-Length"
            )
        body.extend(chunk)
    return bytes(body)


class OpenJiuwenGatewayProvider:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_seconds: float = 30,
        pinned_ip: str | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        if not isinstance(base_url, str) or not 1 <= len(base_url) <= 2048:
            raise ValueError("openJiuwen gateway origin is invalid")
        if any(
            character.isspace()
            or ord(character) < 0x20
            or ord(character) == 0x7F
            or ord(character) > 0x7E
            for character in base_url
        ):
            raise ValueError("openJiuwen gateway origin is invalid")
        parsed = urlparse(base_url)
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("openJiuwen gateway port is invalid") from exc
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
                "openJiuwen gateway must be an HTTPS origin or literal loopback HTTP origin"
            )

        if parsed.scheme == "http":
            direct_ip = _require_loopback_numeric_ip(hostname)
            if pinned_ip is not None and _normalized_numeric_ip(pinned_ip) != direct_ip:
                raise ValueError("openJiuwen HTTP gateway pin must equal its literal origin")
            if ssl_context is not None:
                raise ValueError("openJiuwen HTTP gateway cannot use a TLS context")
        else:
            try:
                numeric_origin = _normalized_numeric_ip(hostname)
            except ValueError:
                numeric_origin = None
            selected_pin = pinned_ip if pinned_ip is not None else numeric_origin
            if selected_pin is None:
                raise ValueError("openJiuwen HTTPS gateway requires a pinned IP")
            direct_ip = _require_public_numeric_ip(selected_pin)
            if numeric_origin is not None and direct_ip != _require_public_numeric_ip(
                numeric_origin
            ):
                raise ValueError("openJiuwen HTTPS numeric origin and pin must match")

        if (
            not isinstance(token, str)
            or not 1 <= len(token) <= 8192
            or token.strip() != token
            or any(not 0x21 <= ord(character) <= 0x7E for character in token)
        ):
            raise ValueError("openJiuwen gateway credential is invalid")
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
        self.pinned_ip = direct_ip
        self._scheme = parsed.scheme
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
                "openJiuwen HTTPS gateway requires hostname and certificate verification"
            )
        self._ssl_context = selected_context
        trust_identity = (
            "plain-http"
            if selected_context is None
            else (
                f"default-context:{id(_DEFAULT_SSL_CONTEXT)}"
                if ssl_context is None
                else f"custom-context:{next(_CUSTOM_TRUST_IDENTITIES)}"
            )
        )
        self._capability_state = _shared_capability_state(
            self.base_url, self.pinned_ip, token, trust_identity
        )

    @classmethod
    def from_environment(cls) -> "OpenJiuwenGatewayProvider | None":
        base_url = str(os.environ.get("AGENTOPS_OPENJIUWEN_GATEWAY_URL") or "").strip()
        token = str(os.environ.get("AGENTOPS_OPENJIUWEN_GATEWAY_TOKEN") or "").strip()
        pinned_ip = str(
            os.environ.get("AGENTOPS_OPENJIUWEN_GATEWAY_PINNED_IP") or ""
        ).strip()
        if not base_url or not token:
            return None
        try:
            return cls(base_url, token, pinned_ip=pinned_ip or None)
        except (ValueError, RuntimeError):
            return None

    def capabilities(self) -> Mapping[str, Any]:
        """Read a bounded capability document with short-lived single-flight reuse."""

        timeout_seconds = min(
            self.timeout_seconds,
            OPENJIUWEN_CAPABILITY_PROBE_MAX_TIMEOUT_SECONDS,
        )
        deadline = time.monotonic() + timeout_seconds
        state = self._capability_state
        with state.condition:
            generation = state.generation
            while True:
                now = time.monotonic()
                if state.cache is not None and now < state.cache_until:
                    cached = copy.deepcopy(state.cache)
                    _remaining(deadline)
                    return cached
                if not state.inflight:
                    state.inflight = True
                    state.cache = None
                    state.cache_until = 0.0
                    break
                remaining = deadline - now
                if remaining <= 0:
                    raise RuntimeError("openJiuwen gateway capability probe timed out")
                state.condition.wait(timeout=remaining)
                if state.generation != generation and state.cache is None:
                    raise RuntimeError("openJiuwen gateway capability probe failed")

        try:
            observed = self._request_json(
                "/v1/runtime/capabilities",
                method="GET",
                payload=None,
                timeout_seconds=timeout_seconds,
                max_response_bytes=OPENJIUWEN_CAPABILITY_PROBE_MAX_BYTES,
            )
            cached_observed = copy.deepcopy(observed)
            returned_observed = copy.deepcopy(observed)
            _remaining(deadline)
        except BaseException:
            with state.condition:
                state.generation += 1
                state.inflight = False
                state.cache = None
                state.cache_until = 0.0
                state.condition.notify_all()
            raise

        with state.condition:
            if time.monotonic() >= deadline:
                state.generation += 1
                state.inflight = False
                state.cache = None
                state.cache_until = 0.0
                state.condition.notify_all()
                raise RuntimeError(
                    "openJiuwen gateway request exceeded the total deadline"
                )
            state.generation += 1
            state.inflight = False
            state.cache = cached_observed
            state.cache_until = (
                time.monotonic() + OPENJIUWEN_CAPABILITY_PROBE_READY_TTL_SECONDS
            )
            state.condition.notify_all()
        return returned_observed

    def start(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        allowed = {key: request.get(key) for key in (
            "runtime_request_id", "workspace_id", "project_id", "template_id", "profile_id",
            "run_id", "agent_id", "team_id", "provider", "model", "policy_hash",
            "idempotency_key", "checkpoint_ref", "input_ref",
            "expected_output_schema", "expected_output_schema_version",
            "start_intent_token",
        )}
        return self._post("/v1/runtime/start", allowed)

    def interrupt(
        self, runtime_request_id: str, reason: str, interrupt_intent_token: str
    ) -> Mapping[str, Any]:
        return self._post(
            f"/v1/runtime/{quote(runtime_request_id, safe='')}/interrupt",
            {"reason": reason, "interrupt_intent_token": interrupt_intent_token},
        )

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
        start_intent_token: str | None = None,
        interrupt_intent_token: str | None = None,
    ) -> Mapping[str, Any]:
        payload = {}
        if start_intent_token:
            payload["start_intent_token"] = start_intent_token
        if resume_intent_token:
            payload["resume_intent_token"] = resume_intent_token
        if cancel_intent_token:
            payload["cancel_intent_token"] = cancel_intent_token
        if interrupt_intent_token:
            payload["interrupt_intent_token"] = interrupt_intent_token
        return self._post(
            f"/v1/runtime/{quote(runtime_request_id, safe='')}/reconcile", payload
        )

    def _post(self, path: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._request_json(
            path,
            method="POST",
            payload=payload,
            timeout_seconds=self.timeout_seconds,
            max_response_bytes=_MAX_GATEWAY_RESPONSE_BYTES,
        )

    def _request_json(
        self,
        path: str,
        *,
        method: str,
        payload: Mapping[str, Any] | None,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> Mapping[str, Any]:
        deadline = time.monotonic() + timeout_seconds
        data = (
            None
            if payload is None
            else json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        )
        if data is not None and len(data) > _MAX_GATEWAY_REQUEST_BYTES:
            raise RuntimeError(
                "openJiuwen gateway request exceeded the bounded limit"
            )
        _remaining(deadline)
        headers = {
            "Host": self._authority,
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
            "Connection": "close",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))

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
                raise RuntimeError("openJiuwen gateway request exceeded the total deadline")
            if response.status != 200:
                if 300 <= response.status < 400:
                    raise RuntimeError("openJiuwen gateway redirects are forbidden")
                raise RuntimeError("openJiuwen gateway returned an unexpected status")
            content_types = _single_header_values(response, "Content-Type")
            if len(content_types) != 1:
                raise RuntimeError(
                    "openJiuwen gateway response Content-Type is not application/json"
                )
            media_type = content_types[0].partition(";")[0].strip().lower()
            if media_type != "application/json":
                raise RuntimeError(
                    "openJiuwen gateway response Content-Type is not application/json"
                )
            body = _read_exact_fixed_body(
                response,
                holder=holder,
                max_bytes=max_response_bytes,
                deadline=deadline,
            )
            _remaining(deadline)
            try:
                value = json.loads(body)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RuntimeError(
                    "openJiuwen gateway response is not valid JSON"
                ) from exc
            _remaining(deadline)
            if not isinstance(value, Mapping):
                raise RuntimeError("openJiuwen gateway response must be an object")
        except (socket.timeout, TimeoutError) as exc:
            raise RuntimeError(
                "openJiuwen gateway request exceeded the total deadline"
            ) from exc
        except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "openJiuwen gateway request exceeded the total deadline"
                ) from exc
            raise RuntimeError("openJiuwen gateway transport failed") from exc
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

        return dict(value)


__all__ = [
    "OPENJIUWEN_CAPABILITY_PROBE_MAX_BYTES",
    "OPENJIUWEN_CAPABILITY_PROBE_MAX_TIMEOUT_SECONDS",
    "OPENJIUWEN_CAPABILITY_PROBE_READY_TTL_SECONDS",
    "OpenJiuwenGatewayProvider",
]
