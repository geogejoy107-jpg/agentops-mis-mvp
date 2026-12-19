"""Fail-closed Crossref metadata candidate for governed literature search.

Production composition mounts this module only when the Core signing epoch is
authorized for literature Artifact receipts.  It separates the public,
read-only Crossref fetch from MIS Core Artifact authority: a network response
is never sufficient to produce a verified literature result.
"""

from __future__ import annotations

import email.utils
import html.parser
import http.client
import json
import re
import socket
import sqlite3
import ssl
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence
from urllib.parse import unquote, urlencode, urlsplit

from .contracts import CoreRefs, ResearchError, canonical_hash, require_id
from .literature import normalize_doi, normalize_source_url, validate_resolved_addresses
from .trust import CoreReceiptVerifier, reject_sensitive_text, require_core_receipt


CROSSREF_HOST = "api.crossref.org"
CROSSREF_PATH = "/works"
MAX_QUERY_CHARS = 256
MAX_RESULTS = 20
MAX_RESPONSE_BYTES = 1_048_576
CONNECT_TIMEOUT_SECONDS = 5.0
READ_TIMEOUT_SECONDS = 10.0
MAX_RETRY_AFTER_SECONDS = 3_600
_SAFE_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_LOWER_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_EMAIL = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+$")
_TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})


class CrossrefBackoffError(ResearchError):
    """A bounded, non-retrying response for Crossref throttling/outage."""

    def __init__(self, *, status: int, retry_after_seconds: int) -> None:
        self.status = status
        self.retry_after_seconds = retry_after_seconds
        super().__init__(
            "research.crossref_backoff",
            f"Crossref returned HTTP {status}; retry after {retry_after_seconds} seconds",
        )


class CrossrefTransportError(ResearchError):
    """Transport outcome is unknown, so callers must reconcile before retry."""

    def __init__(self, message: str = "Crossref transport outcome is uncertain") -> None:
        super().__init__("research.crossref_transport_uncertain", message)


@dataclass(frozen=True, slots=True)
class CrossrefHTTPResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


class CrossrefTransport(Protocol):
    def get(
        self,
        *,
        host: str,
        path: str,
        headers: Mapping[str, str],
        resolved_address: str,
        connect_timeout: float,
        read_timeout: float,
        max_body_bytes: int,
    ) -> CrossrefHTTPResponse: ...


class LiteratureArtifactAuthorityPort(Protocol):
    """MIS Core-owned port; implementations must atomically persist Artifacts."""

    def commit_literature_search_artifacts(
        self,
        *,
        refs: CoreRefs,
        request_hash: str,
        results_hash: str,
        items: Sequence[Mapping[str, Any]],
        idempotency_key: str,
    ) -> Mapping[str, Any]: ...


def _public_ip(value: str) -> str:
    return validate_resolved_addresses((value,))[0]


def validate_pinned_peer_address(*, expected: str, observed: str) -> str:
    """Reject DNS rebinding or an unexpected peer after TLS connects."""
    normalized_expected = _public_ip(expected)
    normalized_observed = _public_ip(observed)
    if normalized_expected != normalized_observed:
        raise CrossrefTransportError("Crossref TLS peer did not match the DNS-pinned address")
    return normalized_observed


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self,
        *,
        host: str,
        resolved_address: str,
        connect_timeout: float,
        read_timeout: float,
        context: ssl.SSLContext,
    ) -> None:
        super().__init__(host=host, port=443, timeout=connect_timeout, context=context)
        self._resolved_address = _public_ip(resolved_address)
        self._read_timeout = read_timeout

    def connect(self) -> None:
        raw = socket.create_connection(
            (self._resolved_address, 443), timeout=self.timeout,
        )
        try:
            wrapped = self._context.wrap_socket(raw, server_hostname=self.host)
            peer = str(wrapped.getpeername()[0])
            validate_pinned_peer_address(
                expected=self._resolved_address, observed=peer,
            )
            wrapped.settimeout(self._read_timeout)
            self.sock = wrapped
        except Exception:
            raw.close()
            raise


class PinnedCrossrefTransport:
    """Dependency-free HTTPS transport with DNS pinning and response bounds."""

    def __init__(self, *, context: ssl.SSLContext | None = None) -> None:
        self._context = context or ssl.create_default_context()

    def get(
        self,
        *,
        host: str,
        path: str,
        headers: Mapping[str, str],
        resolved_address: str,
        connect_timeout: float,
        read_timeout: float,
        max_body_bytes: int,
    ) -> CrossrefHTTPResponse:
        if host != CROSSREF_HOST or not path.startswith(CROSSREF_PATH + "?"):
            raise ResearchError(
                "research.crossref_endpoint_invalid",
                "Crossref transport accepts only the fixed official works endpoint",
            )
        if not 0 < connect_timeout <= CONNECT_TIMEOUT_SECONDS:
            raise ValueError("Crossref connect timeout is out of bounds")
        if not 0 < read_timeout <= READ_TIMEOUT_SECONDS:
            raise ValueError("Crossref read timeout is out of bounds")
        if not 1 <= max_body_bytes <= MAX_RESPONSE_BYTES:
            raise ValueError("Crossref response limit is out of bounds")
        connection = _PinnedHTTPSConnection(
            host=host,
            resolved_address=resolved_address,
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            context=self._context,
        )
        try:
            connection.request("GET", path, headers=dict(headers))
            response = connection.getresponse()
            content_length = response.getheader("Content-Length")
            if content_length is not None:
                try:
                    parsed_length = int(content_length)
                    if parsed_length < 0:
                        raise ValueError("negative Content-Length")
                except ValueError as exc:
                    raise ResearchError(
                        "research.crossref_response_invalid",
                        "Crossref Content-Length is invalid",
                    ) from exc
                if parsed_length > max_body_bytes:
                    raise ResearchError(
                        "research.crossref_response_too_large",
                        "Crossref response exceeds the configured byte limit",
                    )
            body = bytearray()
            while True:
                chunk = response.read(min(65_536, max_body_bytes + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > max_body_bytes:
                    raise ResearchError(
                        "research.crossref_response_too_large",
                        "Crossref response exceeds the configured byte limit",
                    )
            safe_headers = {}
            for name in ("Content-Type", "Retry-After"):
                value = response.getheader(name)
                if value is not None:
                    safe_headers[name.lower()] = value[:256]
            return CrossrefHTTPResponse(
                status=int(response.status), headers=safe_headers, body=bytes(body),
            )
        except ResearchError:
            raise
        except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
            raise CrossrefTransportError() from exc
        finally:
            connection.close()


class CrossrefRateGate:
    """One in-flight request and at most five request starts per second."""

    def __init__(
        self,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = threading.Lock()
        self._last_started: float | None = None

    @contextmanager
    def slot(self) -> Iterator[None]:
        with self._lock:
            now = self._monotonic()
            if self._last_started is not None:
                wait = 0.2 - (now - self._last_started)
                if wait > 0:
                    self._sleep(wait)
                    now = self._monotonic()
            self._last_started = now
            yield


_PROCESS_CROSSREF_RATE_GATE = CrossrefRateGate()


class _TextExtractor(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _bounded_text(value: Any, *, field: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise ResearchError("research.crossref_record_invalid", f"Crossref {field} must be text")
    parser = _TextExtractor()
    try:
        parser.feed(value)
        parser.close()
    except Exception as exc:
        raise ResearchError("research.crossref_record_invalid", f"Crossref {field} markup is invalid") from exc
    normalized = unicodedata.normalize("NFC", " ".join("".join(parser.parts).split()))
    if not normalized or len(normalized) > maximum or any(
        unicodedata.category(character) in {"Cc", "Cs"} for character in normalized
    ):
        raise ResearchError("research.crossref_record_invalid", f"Crossref {field} is out of bounds")
    reject_sensitive_text(normalized, path=f"crossref.{field}")
    return normalized


def normalize_literature_query(query: str) -> str:
    if not isinstance(query, str):
        raise ResearchError("research.invalid_literature_query", "literature query must be text")
    normalized = unicodedata.normalize("NFC", " ".join(query.split()))
    if not 3 <= len(normalized) <= MAX_QUERY_CHARS or any(
        unicodedata.category(character) in {"Cc", "Cs"} for character in normalized
    ):
        raise ResearchError("research.invalid_literature_query", "literature query is out of bounds")
    reject_sensitive_text(normalized, path="literature.query")
    return normalized


def validate_literature_search_body(body: Mapping[str, Any]) -> Mapping[str, Any]:
    """Validate the exact future HTTP operation body before any network I/O."""
    expected = {"idempotency_key", "requested_at", "query", "limit"}
    if not isinstance(body, Mapping) or set(body) != expected:
        raise ResearchError(
            "research.invalid_literature_search_request",
            "literature search accepts only idempotency_key, requested_at, query, and limit",
        )
    idempotency_key = body.get("idempotency_key")
    requested_at = body.get("requested_at")
    if (
        not isinstance(idempotency_key, str)
        or _SAFE_IDEMPOTENCY_KEY.fullmatch(idempotency_key) is None
        or not isinstance(requested_at, str)
    ):
        raise ResearchError(
            "research.invalid_literature_search_request",
            "literature search operation metadata is invalid",
        )
    try:
        timestamp = datetime.fromisoformat(requested_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ResearchError(
            "research.invalid_literature_search_request",
            "literature search requested_at must be timezone-aware RFC3339",
        ) from exc
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ResearchError(
            "research.invalid_literature_search_request",
            "literature search requested_at must be timezone-aware RFC3339",
        )
    try:
        query = normalize_literature_query(body.get("query"))
        limit = _validate_limit(body.get("limit"))
    except ResearchError as exc:
        raise ResearchError(
            "research.invalid_literature_search_request",
            "literature search query or limit is invalid",
        ) from exc
    return {
        "idempotency_key": idempotency_key,
        "requested_at": requested_at,
        "query": query,
        "limit": limit,
    }


def _validate_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_RESULTS:
        raise ResearchError("research.invalid_literature_query", "literature limit must be an integer from 1 to 20")
    return limit


def _require_operation_request_hash(value: str) -> str:
    if not isinstance(value, str) or _LOWER_SHA256.fullmatch(value) is None:
        raise ResearchError(
            "research.operation_request_hash_invalid",
            "literature search requires the exact outer operation request hash",
        )
    return value


def _resolve_public_addresses(host: str) -> tuple[str, ...]:
    try:
        values = {
            str(item[4][0])
            for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        }
    except OSError as exc:
        raise CrossrefTransportError("Crossref DNS resolution failed") from exc
    return validate_resolved_addresses(tuple(values))


def _retry_after_seconds(value: str | None, *, now: datetime) -> int:
    if not value:
        return 1
    candidate = value.strip()
    if candidate.isdigit():
        return min(MAX_RETRY_AFTER_SECONDS, max(1, int(candidate)))
    try:
        parsed = email.utils.parsedate_to_datetime(candidate)
        if parsed is None:
            return 1
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        delta = int((parsed.astimezone(timezone.utc) - now.astimezone(timezone.utc)).total_seconds())
        return min(MAX_RETRY_AFTER_SECONDS, max(1, delta))
    except (TypeError, ValueError, OverflowError):
        return 1


def _strict_json(raw: bytes) -> Mapping[str, Any]:
    def unique_object(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    try:
        decoded = raw.decode("utf-8", errors="strict")
        value = json.loads(
            decoded,
            object_pairs_hook=unique_object,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON number")),
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ResearchError("research.crossref_response_invalid", "Crossref returned invalid JSON") from exc
    if not isinstance(value, Mapping):
        raise ResearchError("research.crossref_response_invalid", "Crossref response must be an object")
    return value


def _published_year(item: Mapping[str, Any]) -> int:
    for field in ("published", "published-print", "published-online", "issued"):
        value = item.get(field)
        if not isinstance(value, Mapping):
            continue
        parts = value.get("date-parts")
        if (
            isinstance(parts, list) and parts and isinstance(parts[0], list)
            and parts[0] and isinstance(parts[0][0], int)
            and not isinstance(parts[0][0], bool) and 1000 <= parts[0][0] <= 2200
        ):
            return parts[0][0]
    raise ResearchError("research.crossref_record_invalid", "Crossref publication year is missing")


def _publication_url(value: Any, *, doi: str) -> str:
    if not isinstance(value, str) or len(value) > 1_024:
        raise ResearchError("research.crossref_record_invalid", "Crossref publication URL is invalid")
    raw = urlsplit(value)
    if raw.query or raw.fragment:
        raise ResearchError("research.crossref_record_invalid", "Crossref publication URL cannot contain query or fragment data")
    normalized = normalize_source_url(value)
    parsed = urlsplit(normalized)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ResearchError("research.crossref_record_invalid", "Crossref publication URL port is invalid") from exc
    if parsed.hostname != "doi.org" or port not in {None, 443} or parsed.query:
        raise ResearchError("research.crossref_record_invalid", "Crossref publication URL must use DOI HTTPS")
    try:
        url_doi = normalize_doi(unquote(parsed.path.lstrip("/")))
    except ResearchError as exc:
        raise ResearchError("research.crossref_record_invalid", "Crossref publication URL has an invalid DOI") from exc
    if url_doi != doi:
        raise ResearchError("research.crossref_record_invalid", "Crossref publication URL DOI does not match the record")
    # DOI identifiers and doi.org routing are case-insensitive.  Persist one
    # canonical resolver URL so equivalent Crossref casing cannot change the
    # safe metadata hash or create duplicate Artifacts.
    return f"https://doi.org/{doi}"


def _safe_item(item: Mapping[str, Any]) -> Mapping[str, Any]:
    doi = normalize_doi(item.get("DOI") if isinstance(item.get("DOI"), str) else None)
    if doi is None:
        raise ResearchError("research.crossref_record_invalid", "Crossref DOI is required")
    title_values = item.get("title")
    if not isinstance(title_values, list) or len(title_values) != 1:
        raise ResearchError("research.crossref_record_invalid", "Crossref title must contain one value")
    title = _bounded_text(title_values[0], field="title", maximum=512)
    raw_authors = item.get("author")
    if not isinstance(raw_authors, list) or not 1 <= len(raw_authors) <= 32:
        raise ResearchError("research.crossref_record_invalid", "Crossref authors are out of bounds")
    authors: list[str] = []
    for raw_author in raw_authors:
        if not isinstance(raw_author, Mapping):
            raise ResearchError("research.crossref_record_invalid", "Crossref author must be an object")
        parts = []
        for field in ("given", "family"):
            value = raw_author.get(field)
            if value is not None:
                parts.append(_bounded_text(value, field=f"author.{field}", maximum=96))
        if not parts:
            raise ResearchError("research.crossref_record_invalid", "Crossref author name is missing")
        authors.append(" ".join(parts))
    year = _published_year(item)
    publication_url = _publication_url(item.get("URL"), doi=doi)
    metadata = {
        "doi": doi,
        "title": title,
        "authors": authors,
        "year": year,
        "publication_url": publication_url,
        "locator": "Crossref metadata record",
    }
    return {
        **metadata,
        "literature_id": f"lit_{canonical_hash({'identity': doi})[:20]}",
        "metadata_hash": canonical_hash(metadata),
    }


def parse_crossref_items(raw: bytes, *, limit: int) -> tuple[Mapping[str, Any], ...]:
    limit = _validate_limit(limit)
    root = _strict_json(raw)
    if root.get("status") != "ok" or root.get("message-type") != "work-list":
        raise ResearchError("research.crossref_response_invalid", "Crossref response envelope is invalid")
    message = root.get("message")
    if not isinstance(message, Mapping) or not isinstance(message.get("items"), list):
        raise ResearchError("research.crossref_response_invalid", "Crossref response items are missing")
    records: dict[str, Mapping[str, Any]] = {}
    for raw_item in message["items"][:limit]:
        if not isinstance(raw_item, Mapping):
            continue
        try:
            item = _safe_item(raw_item)
        except (ResearchError, TypeError, ValueError):
            continue
        existing = records.get(str(item["doi"]))
        if existing is not None and existing != item:
            raise ResearchError("research.crossref_identity_conflict", "Crossref returned conflicting metadata for one DOI")
        records[str(item["doi"])] = item
    return tuple(records[key] for key in sorted(records))


def validate_safe_crossref_items(
    items: Sequence[Mapping[str, Any]], *, limit: int,
) -> tuple[Mapping[str, Any], ...]:
    """Revalidate the safe projection before journal/Core use or replay."""
    bounded_limit = _validate_limit(limit)
    if not isinstance(items, (list, tuple)) or len(items) > bounded_limit:
        raise ResearchError("research.literature_journal_corrupt", "safe literature metadata cardinality is invalid")
    validated: list[Mapping[str, Any]] = []
    expected_keys = {
        "doi", "title", "authors", "year", "publication_url", "locator",
        "literature_id", "metadata_hash",
    }
    for raw in items:
        if not isinstance(raw, Mapping) or set(raw) != expected_keys:
            raise ResearchError("research.literature_journal_corrupt", "safe literature metadata schema is invalid")
        doi = normalize_doi(raw.get("doi") if isinstance(raw.get("doi"), str) else None)
        if doi is None or doi != raw.get("doi"):
            raise ResearchError("research.literature_journal_corrupt", "safe literature DOI is not canonical")
        title = _bounded_text(raw.get("title"), field="title", maximum=512)
        if title != raw.get("title"):
            raise ResearchError("research.literature_journal_corrupt", "safe literature title is not canonical")
        authors = raw.get("authors")
        if not isinstance(authors, list) or not 1 <= len(authors) <= 32:
            raise ResearchError("research.literature_journal_corrupt", "safe literature authors are invalid")
        canonical_authors = [
            _bounded_text(author, field="author", maximum=193) for author in authors
        ]
        if canonical_authors != authors:
            raise ResearchError("research.literature_journal_corrupt", "safe literature authors are not canonical")
        year = raw.get("year")
        if isinstance(year, bool) or not isinstance(year, int) or not 1000 <= year <= 2200:
            raise ResearchError("research.literature_journal_corrupt", "safe literature year is invalid")
        publication_url = _publication_url(raw.get("publication_url"), doi=doi)
        if publication_url != raw.get("publication_url") or raw.get("locator") != "Crossref metadata record":
            raise ResearchError("research.literature_journal_corrupt", "safe literature source binding is invalid")
        metadata = {
            "doi": doi,
            "title": title,
            "authors": canonical_authors,
            "year": year,
            "publication_url": publication_url,
            "locator": "Crossref metadata record",
        }
        expected_literature_id = f"lit_{canonical_hash({'identity': doi})[:20]}"
        if raw.get("literature_id") != expected_literature_id or raw.get("metadata_hash") != canonical_hash(metadata):
            raise ResearchError("research.literature_journal_corrupt", "safe literature identity hash is invalid")
        validated.append(dict(raw))
    dois = [str(item["doi"]) for item in validated]
    if dois != sorted(set(dois)):
        raise ResearchError("research.literature_journal_corrupt", "safe literature identities are not deterministic")
    return tuple(validated)


class CrossrefConnector:
    """Fixed-endpoint Crossref v1 reader returning safe metadata only."""

    def __init__(
        self,
        *,
        transport: CrossrefTransport | None = None,
        resolver: Callable[[str], Sequence[str]] = _resolve_public_addresses,
        rate_gate: CrossrefRateGate | None = None,
        mailto: str | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        if mailto is not None and (len(mailto) > 254 or not _SAFE_EMAIL.fullmatch(mailto)):
            raise ValueError("Crossref mailto is invalid")
        self._transport = transport or PinnedCrossrefTransport()
        self._resolver = resolver
        self._rate_gate = rate_gate or _PROCESS_CROSSREF_RATE_GATE
        self._mailto = mailto
        self._now = now

    def search(self, *, query: str, limit: int) -> tuple[Mapping[str, Any], ...]:
        normalized_query = normalize_literature_query(query)
        bounded_limit = _validate_limit(limit)
        parameters = {
            "query.bibliographic": normalized_query,
            "rows": str(bounded_limit),
            "select": "DOI,title,author,published,published-print,published-online,issued,URL",
        }
        if self._mailto is not None:
            parameters["mailto"] = self._mailto
        path = f"{CROSSREF_PATH}?{urlencode(parameters)}"
        user_agent = "AgentOpsMIS-ResearchLab/1.0"
        if self._mailto is not None:
            user_agent += f" (mailto:{self._mailto})"
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Host": CROSSREF_HOST,
            "User-Agent": user_agent,
            "Connection": "close",
        }
        try:
            resolved = validate_resolved_addresses(tuple(self._resolver(CROSSREF_HOST)))
        except ResearchError:
            raise
        except Exception as exc:
            raise CrossrefTransportError("Crossref DNS resolution failed") from exc
        with self._rate_gate.slot():
            response = self._transport.get(
                host=CROSSREF_HOST,
                path=path,
                headers=headers,
                resolved_address=resolved[0],
                connect_timeout=CONNECT_TIMEOUT_SECONDS,
                read_timeout=READ_TIMEOUT_SECONDS,
                max_body_bytes=MAX_RESPONSE_BYTES,
            )
        if 300 <= response.status < 400:
            raise ResearchError("research.crossref_redirect_forbidden", "Crossref redirects are forbidden")
        if response.status in _TRANSIENT_STATUS:
            raise CrossrefBackoffError(
                status=response.status,
                retry_after_seconds=_retry_after_seconds(
                    response.headers.get("retry-after"), now=self._now(),
                ),
            )
        if response.status != 200:
            code = "research.crossref_request_rejected" if 400 <= response.status < 500 else "research.crossref_unavailable"
            raise ResearchError(code, f"Crossref returned HTTP {response.status}")
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise ResearchError("research.crossref_response_invalid", "Crossref response must be JSON")
        return parse_crossref_items(response.body, limit=bounded_limit)


class SQLiteLiteratureSearchJournal:
    """Durable safe-metadata journal; it never stores raw Crossref bodies."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        if not isinstance(conn, sqlite3.Connection):
            raise TypeError("literature journal requires sqlite3.Connection")
        if conn.in_transaction:
            raise RuntimeError("literature journal initialization requires no caller transaction")
        self._conn = conn
        self._lock = threading.RLock()
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS template_research_literature_search_v1(
                   workspace_id TEXT NOT NULL,
                   project_id TEXT NOT NULL,
                   idempotency_key TEXT NOT NULL,
                   request_hash TEXT NOT NULL CHECK(length(request_hash)=64),
                   state TEXT NOT NULL CHECK(state IN ('fetching','fetched','uncertain','failed','committed')),
                   safe_items_json TEXT,
                   result_json TEXT,
                   receipt_json TEXT,
                   error_code TEXT,
                   PRIMARY KEY(workspace_id,project_id,idempotency_key)
               )"""
        )
        self._conn.commit()

    @staticmethod
    def _decode(value: str | None) -> Any:
        return None if value is None else json.loads(value)

    def begin(
        self, *, refs: CoreRefs, idempotency_key: str, request_hash: str,
    ) -> tuple[str, Any]:
        with self._lock:
            if self._conn.in_transaction:
                raise RuntimeError("literature journal transition requires no caller transaction")
            row = self._conn.execute(
                """SELECT request_hash,state,safe_items_json,result_json,error_code,receipt_json
                   FROM template_research_literature_search_v1
                   WHERE workspace_id=? AND project_id=? AND idempotency_key=?""",
                (refs.workspace_id, refs.project_id, idempotency_key),
            ).fetchone()
            if row is None:
                self._conn.execute(
                    """INSERT INTO template_research_literature_search_v1(
                           workspace_id,project_id,idempotency_key,request_hash,state
                       ) VALUES(?,?,?,?, 'fetching')""",
                    (refs.workspace_id, refs.project_id, idempotency_key, request_hash),
                )
                self._conn.commit()
                return "fetch", None
            if str(row[0]) != request_hash:
                raise ResearchError("research.idempotency_conflict", "idempotency key is bound to another literature query")
            state = str(row[1])
            if state == "committed":
                return "replay", {
                    "items": self._decode(row[2]),
                    "result": self._decode(row[3]),
                    "receipt": self._decode(row[5]),
                }
            if state == "fetched":
                return "resume", self._decode(row[2])
            if state in {"fetching", "uncertain"}:
                raise ResearchError(
                    "research.literature_reconcile_required",
                    "prior Crossref request outcome requires explicit reconciliation; it was not resent",
                )
            raise ResearchError(str(row[4] or "research.literature_request_failed"), "prior literature search failed and was not resent")

    def store_fetched(
        self, *, refs: CoreRefs, idempotency_key: str, request_hash: str,
        items: Sequence[Mapping[str, Any]],
    ) -> None:
        encoded = json.dumps(list(items), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._lock:
            cursor = self._conn.execute(
                """UPDATE template_research_literature_search_v1
                   SET state='fetched',safe_items_json=?,error_code=NULL
                   WHERE workspace_id=? AND project_id=? AND idempotency_key=?
                     AND request_hash=? AND state='fetching'""",
                (encoded, refs.workspace_id, refs.project_id, idempotency_key, request_hash),
            )
            if cursor.rowcount != 1:
                self._conn.rollback()
                raise ResearchError("research.literature_journal_conflict", "literature fetch journal transition conflicted")
            self._conn.commit()

    def mark_uncertain(
        self, *, refs: CoreRefs, idempotency_key: str, request_hash: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE template_research_literature_search_v1 SET state='uncertain',error_code=?
                   WHERE workspace_id=? AND project_id=? AND idempotency_key=?
                     AND request_hash=? AND state='fetching'""",
                ("research.crossref_transport_uncertain", refs.workspace_id, refs.project_id, idempotency_key, request_hash),
            )
            self._conn.commit()

    def mark_failed(
        self, *, refs: CoreRefs, idempotency_key: str, request_hash: str, error_code: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE template_research_literature_search_v1 SET state='failed',error_code=?
                   WHERE workspace_id=? AND project_id=? AND idempotency_key=?
                     AND request_hash=? AND state='fetching'""",
                (error_code, refs.workspace_id, refs.project_id, idempotency_key, request_hash),
            )
            self._conn.commit()

    def store_committed(
        self, *, refs: CoreRefs, idempotency_key: str, request_hash: str,
        result: Mapping[str, Any], receipt: Mapping[str, Any],
    ) -> None:
        encoded = json.dumps(dict(result), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        encoded_receipt = json.dumps(dict(receipt), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._lock:
            cursor = self._conn.execute(
                """UPDATE template_research_literature_search_v1
                   SET state='committed',result_json=?,receipt_json=?,error_code=NULL
                   WHERE workspace_id=? AND project_id=? AND idempotency_key=?
                     AND request_hash=? AND state='fetched'""",
                (encoded, encoded_receipt, refs.workspace_id, refs.project_id, idempotency_key, request_hash),
            )
            if cursor.rowcount != 1:
                self._conn.rollback()
                raise ResearchError("research.literature_journal_conflict", "literature commit journal transition conflicted")
            self._conn.commit()

    def reconcile(
        self, *, refs: CoreRefs, idempotency_key: str, request_hash: str | None = None,
    ) -> Mapping[str, Any]:
        row = self._conn.execute(
            """SELECT request_hash,state,error_code FROM template_research_literature_search_v1
               WHERE workspace_id=? AND project_id=? AND idempotency_key=?""",
            (refs.workspace_id, refs.project_id, idempotency_key),
        ).fetchone()
        if row is None:
            raise ResearchError("research.literature_request_missing", "literature request does not exist")
        if request_hash is not None and str(row[0]) != request_hash:
            raise ResearchError(
                "research.idempotency_conflict",
                "idempotency key is bound to another outer operation request",
            )
        return {
            "request_hash": str(row[0]),
            "state": str(row[1]),
            "error_code": None if row[2] is None else str(row[2]),
            "automatic_retry_performed": False,
        }


class GovernedCrossrefSearch:
    """Crossref read plus mandatory MIS Core Artifact materialization."""

    def __init__(
        self,
        *,
        connector: CrossrefConnector,
        journal: SQLiteLiteratureSearchJournal,
        artifact_authority: LiteratureArtifactAuthorityPort,
        trust: CoreReceiptVerifier,
    ) -> None:
        self._connector = connector
        self._journal = journal
        self._artifact_authority = artifact_authority
        self._trust = trust

    @classmethod
    def for_core_staging(
        cls,
        *,
        connector: CrossrefConnector,
        artifact_authority: LiteratureArtifactAuthorityPort,
        trust: CoreReceiptVerifier,
    ) -> "GovernedCrossrefSearch":
        """Compose the production split-phase path without a second owner journal."""

        instance = cls.__new__(cls)
        instance._connector = connector
        instance._journal = None
        instance._artifact_authority = artifact_authority
        instance._trust = trust
        return instance

    def stage(
        self,
        *,
        refs: CoreRefs,
        query: str,
        limit: int,
        idempotency_key: str,
        operation_request_hash: str,
    ) -> Mapping[str, Any]:
        """Fetch and return only a deterministic safe projection for Core staging."""

        normalized_query = normalize_literature_query(query)
        bounded_limit = _validate_limit(limit)
        if not isinstance(idempotency_key, str) or not _SAFE_IDEMPOTENCY_KEY.fullmatch(
            idempotency_key
        ):
            raise ResearchError(
                "research.idempotency_key_invalid",
                "literature idempotency key is invalid",
            )
        request_hash = _require_operation_request_hash(operation_request_hash)
        items = validate_safe_crossref_items(
            self._connector.search(query=normalized_query, limit=bounded_limit),
            limit=bounded_limit,
        )
        return {
            "schema_version": "research-literature-safe-stage/v1",
            "request_hash": request_hash,
            "results_hash": canonical_hash(list(items)),
            "idempotency_key": idempotency_key,
            "items": list(items),
            "raw_response_persisted": False,
            "abstract_persisted": False,
            "external_write_performed": False,
        }

    def validate_stage(
        self,
        *,
        refs: CoreRefs,
        query: str,
        limit: int,
        idempotency_key: str,
        operation_request_hash: str,
        staged_result: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Revalidate a durable safe stage without network or Core mutation."""

        normalize_literature_query(query)
        bounded_limit = _validate_limit(limit)
        if not isinstance(idempotency_key, str) or not _SAFE_IDEMPOTENCY_KEY.fullmatch(
            idempotency_key
        ):
            raise ResearchError(
                "research.idempotency_key_invalid",
                "literature idempotency key is invalid",
            )
        request_hash = _require_operation_request_hash(operation_request_hash)
        expected_keys = {
            "schema_version", "request_hash", "results_hash", "idempotency_key",
            "items", "raw_response_persisted", "abstract_persisted",
            "external_write_performed",
        }
        if not isinstance(staged_result, Mapping) or set(staged_result) != expected_keys:
            raise ResearchError(
                "research.literature_stage_invalid",
                "literature safe stage schema is invalid",
            )
        items = validate_safe_crossref_items(
            staged_result.get("items"), limit=bounded_limit,
        )
        expected = {
            "schema_version": "research-literature-safe-stage/v1",
            "request_hash": request_hash,
            "results_hash": canonical_hash(list(items)),
            "idempotency_key": idempotency_key,
            "items": list(items),
            "raw_response_persisted": False,
            "abstract_persisted": False,
            "external_write_performed": False,
        }
        if dict(staged_result) != expected:
            raise ResearchError(
                "research.literature_stage_invalid",
                "literature safe stage failed exact canonical readback",
            )
        return expected

    def finalize_stage(
        self,
        *,
        refs: CoreRefs,
        query: str,
        limit: int,
        idempotency_key: str,
        operation_request_hash: str,
        staged_result: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Materialize one validated stage through the injected Core authority."""

        stage = self.validate_stage(
            refs=refs,
            query=query,
            limit=limit,
            idempotency_key=idempotency_key,
            operation_request_hash=operation_request_hash,
            staged_result=staged_result,
        )
        raw_receipt = self._artifact_authority.commit_literature_search_artifacts(
            refs=refs,
            request_hash=str(stage["request_hash"]),
            results_hash=str(stage["results_hash"]),
            items=stage["items"],
            idempotency_key=idempotency_key,
        )
        return self._verified_result(
            refs=refs,
            request_hash=str(stage["request_hash"]),
            idempotency_key=idempotency_key,
            items=stage["items"],
            limit=limit,
            raw_receipt=raw_receipt,
        )

    def _verified_result(
        self,
        *,
        refs: CoreRefs,
        request_hash: str,
        idempotency_key: str,
        items: Sequence[Mapping[str, Any]],
        limit: int,
        raw_receipt: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        items = validate_safe_crossref_items(items, limit=limit)
        if not isinstance(raw_receipt, Mapping):
            raise ResearchError("research.literature_artifact_receipt_invalid", "MIS Core Artifact receipt is not an object")
        payload = raw_receipt.get("payload")
        proof = raw_receipt.get("proof")
        required_payload_keys = {
            "authority", "audit_id", "workspace_id", "project_id", "task_id",
            "run_id", "request_hash", "results_hash", "idempotency_key",
            "committed", "committed_at", "artifact_refs",
        }
        allowed_payload_keys = required_payload_keys | {
            "core_audit_id", "issuer_key_id", "issuer_key_fingerprint",
        }
        required_proof_keys = {
            "algorithm", "key_id", "purpose", "payload_sha256", "value",
        }
        allowed_proof_keys = required_proof_keys | {"key_fingerprint_sha256"}
        if (
            not isinstance(payload, Mapping)
            or not required_payload_keys <= set(payload) <= allowed_payload_keys
            or not isinstance(proof, Mapping)
            or not required_proof_keys <= set(proof) <= allowed_proof_keys
        ):
            raise ResearchError(
                "research.literature_artifact_receipt_invalid",
                "MIS Core Artifact receipt contains unexpected data",
            )
        try:
            encoded_receipt = json.dumps(
                raw_receipt, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as exc:
            raise ResearchError(
                "research.literature_artifact_receipt_invalid",
                "MIS Core Artifact receipt is not canonical JSON",
            ) from exc
        if len(encoded_receipt) > 131_072:
            raise ResearchError(
                "research.literature_artifact_receipt_invalid",
                "MIS Core Artifact receipt exceeds the safe storage bound",
            )
        results_hash = canonical_hash(list(items))
        receipt = require_core_receipt(
            raw_receipt,
            trust=self._trust,
            purpose="research.literature-search-artifacts/v1",
            bindings={
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "run_id": refs.run_id,
                "request_hash": request_hash,
                "results_hash": results_hash,
                "idempotency_key": idempotency_key,
                "committed": True,
            },
        )
        committed_at = receipt.get("committed_at")
        if not isinstance(committed_at, str):
            raise ResearchError(
                "research.literature_artifact_receipt_invalid",
                "MIS Core Artifact receipt has no committed_at timestamp",
            )
        try:
            committed_timestamp = datetime.fromisoformat(
                committed_at.replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise ResearchError(
                "research.literature_artifact_receipt_invalid",
                "MIS Core Artifact receipt committed_at is invalid",
            ) from exc
        if committed_timestamp.tzinfo is None or committed_timestamp.utcoffset() is None:
            raise ResearchError(
                "research.literature_artifact_receipt_invalid",
                "MIS Core Artifact receipt committed_at must be timezone-aware",
            )
        artifact_refs = receipt.get("artifact_refs")
        expected_hashes = [str(item["metadata_hash"]) for item in items]
        if len(expected_hashes) != len(set(expected_hashes)):
            raise ResearchError("research.literature_artifact_receipt_invalid", "literature metadata hashes must be unique")
        if not isinstance(artifact_refs, list) or len(artifact_refs) != len(items):
            raise ResearchError("research.literature_artifact_receipt_invalid", "MIS Core Artifact receipt has invalid cardinality")
        by_hash: dict[str, str] = {}
        for value in artifact_refs:
            if not isinstance(value, Mapping) or set(value) != {"metadata_hash", "artifact_id"}:
                raise ResearchError("research.literature_artifact_receipt_invalid", "MIS Core Artifact reference is invalid")
            metadata_hash = str(value.get("metadata_hash") or "")
            artifact_id = str(value.get("artifact_id") or "")
            if metadata_hash in by_hash or metadata_hash not in expected_hashes:
                raise ResearchError("research.literature_artifact_receipt_invalid", "MIS Core Artifact metadata binding is invalid")
            require_id(artifact_id, "artifact_id")
            by_hash[metadata_hash] = artifact_id
        if sorted(by_hash) != sorted(expected_hashes):
            raise ResearchError("research.literature_artifact_receipt_invalid", "MIS Core Artifact receipt is incomplete")
        output_items = [
            {
                **dict(item),
                "source_artifact_id": by_hash[str(item["metadata_hash"])],
                "identifier_status": "crossref_recorded",
                "artifact_authority": "mis_core",
            }
            for item in items
        ]
        return {
            "state": "committed",
            "request_hash": request_hash,
            "results_hash": results_hash,
            "receipt_hash": str(receipt["receipt_hash"]),
            "audit_id": str(receipt["audit_id"]),
            "authority": "mis_core",
            "committed": True,
            "replayed": False,
            "items": output_items,
            "raw_response_persisted": False,
            "abstract_persisted": False,
            "external_write_performed": False,
            "committed_at": committed_at,
        }

    def execute(
        self,
        *,
        refs: CoreRefs,
        query: str,
        limit: int,
        idempotency_key: str,
        operation_request_hash: str,
    ) -> Mapping[str, Any]:
        if self._journal is None:
            raise ResearchError(
                "research.literature_composition_invalid",
                "staged literature composition must use the governed operation ledger",
            )
        normalized_query = normalize_literature_query(query)
        bounded_limit = _validate_limit(limit)
        if not isinstance(idempotency_key, str) or not _SAFE_IDEMPOTENCY_KEY.fullmatch(idempotency_key):
            raise ResearchError("research.idempotency_key_invalid", "literature idempotency key is invalid")
        request_hash = _require_operation_request_hash(operation_request_hash)
        action, stored = self._journal.begin(
            refs=refs, idempotency_key=idempotency_key, request_hash=request_hash,
        )
        if action == "replay":
            if (
                not isinstance(stored, Mapping)
                or not isinstance(stored.get("items"), list)
                or not all(isinstance(item, Mapping) for item in stored["items"])
                or not isinstance(stored.get("result"), Mapping)
                or not isinstance(stored.get("receipt"), Mapping)
            ):
                raise ResearchError("research.literature_journal_corrupt", "stored literature result is invalid")
            verified = self._verified_result(
                refs=refs,
                request_hash=request_hash,
                idempotency_key=idempotency_key,
                items=stored["items"],
                limit=bounded_limit,
                raw_receipt=stored["receipt"],
            )
            if dict(stored["result"]) != verified:
                raise ResearchError("research.literature_journal_corrupt", "stored literature result does not match its Core receipt")
            return {**verified, "replayed": True}
        if action == "fetch":
            try:
                items = self._connector.search(query=normalized_query, limit=bounded_limit)
                items = validate_safe_crossref_items(items, limit=bounded_limit)
            except CrossrefTransportError:
                self._journal.mark_uncertain(
                    refs=refs, idempotency_key=idempotency_key, request_hash=request_hash,
                )
                raise
            except ResearchError as exc:
                self._journal.mark_failed(
                    refs=refs,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    error_code=exc.code,
                )
                raise
            self._journal.store_fetched(
                refs=refs,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                items=items,
            )
        else:
            if not isinstance(stored, list) or not all(isinstance(item, Mapping) for item in stored):
                raise ResearchError("research.literature_journal_corrupt", "stored safe literature metadata is invalid")
            items = validate_safe_crossref_items(stored, limit=bounded_limit)
        results_hash = canonical_hash(list(items))
        try:
            raw_receipt = self._artifact_authority.commit_literature_search_artifacts(
                refs=refs,
                request_hash=request_hash,
                results_hash=results_hash,
                items=items,
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            raise ResearchError(
                "research.literature_artifact_authority_unavailable",
                "MIS Core Artifact authority did not commit literature metadata",
            ) from exc
        result = self._verified_result(
            refs=refs,
            request_hash=request_hash,
            idempotency_key=idempotency_key,
            items=items,
            limit=bounded_limit,
            raw_receipt=raw_receipt,
        )
        self._journal.store_committed(
            refs=refs,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            result=result,
            receipt=raw_receipt,
        )
        return result

    def reconcile(
        self,
        *,
        refs: CoreRefs,
        query: str,
        limit: int,
        idempotency_key: str,
        operation_request_hash: str,
    ) -> Mapping[str, Any]:
        """Resume local materialization only; never issue another Crossref GET."""
        if self._journal is None:
            raise ResearchError(
                "research.literature_composition_invalid",
                "staged literature composition must use the governed operation ledger",
            )
        normalize_literature_query(query)
        bounded_limit = _validate_limit(limit)
        if not isinstance(idempotency_key, str) or not _SAFE_IDEMPOTENCY_KEY.fullmatch(idempotency_key):
            raise ResearchError("research.idempotency_key_invalid", "literature idempotency key is invalid")
        request_hash = _require_operation_request_hash(operation_request_hash)
        status = self._journal.reconcile(
            refs=refs,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        state = str(status["state"])
        if state in {"fetching", "uncertain", "failed"}:
            raise ResearchError(
                "research.literature_reconcile_required",
                f"literature search state {state} has no recoverable safe result; automatic_retry_performed=false and Crossref was not resent",
            )
        # ``begin`` performs exact request-hash/idempotency checks and returns
        # only the already durable fetched or committed safe projection.
        action, stored = self._journal.begin(
            refs=refs, idempotency_key=idempotency_key, request_hash=request_hash,
        )
        if action == "replay":
            if (
                not isinstance(stored, Mapping)
                or not isinstance(stored.get("items"), list)
                or not isinstance(stored.get("result"), Mapping)
                or not isinstance(stored.get("receipt"), Mapping)
            ):
                raise ResearchError("research.literature_journal_corrupt", "stored literature result is invalid")
            verified = self._verified_result(
                refs=refs,
                request_hash=request_hash,
                idempotency_key=idempotency_key,
                items=stored["items"],
                limit=bounded_limit,
                raw_receipt=stored["receipt"],
            )
            if dict(stored["result"]) != verified:
                raise ResearchError("research.literature_journal_corrupt", "stored literature result does not match its Core receipt")
            return {**verified, "replayed": True}
        if action != "resume" or not isinstance(stored, list):
            raise ResearchError(
                "research.literature_reconcile_required",
                "literature search has no recoverable safe result; Crossref was not resent",
            )
        items = validate_safe_crossref_items(stored, limit=bounded_limit)
        results_hash = canonical_hash(list(items))
        try:
            raw_receipt = self._artifact_authority.commit_literature_search_artifacts(
                refs=refs,
                request_hash=request_hash,
                results_hash=results_hash,
                items=items,
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            raise ResearchError(
                "research.literature_artifact_authority_unavailable",
                "MIS Core Artifact authority did not commit literature metadata",
            ) from exc
        result = self._verified_result(
            refs=refs,
            request_hash=request_hash,
            idempotency_key=idempotency_key,
            items=items,
            limit=bounded_limit,
            raw_receipt=raw_receipt,
        )
        self._journal.store_committed(
            refs=refs,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            result=result,
            receipt=raw_receipt,
        )
        return result
