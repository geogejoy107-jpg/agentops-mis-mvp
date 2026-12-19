from __future__ import annotations

import json
import sqlite3
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from templates.research_lab.contracts import CoreRefs, ResearchError, canonical_hash
from templates.research_lab.literature_crossref import (
    CONNECT_TIMEOUT_SECONDS,
    CROSSREF_HOST,
    MAX_RESPONSE_BYTES,
    READ_TIMEOUT_SECONDS,
    CrossrefBackoffError,
    CrossrefConnector,
    CrossrefHTTPResponse,
    CrossrefTransportError,
    GovernedCrossrefSearch,
    PinnedCrossrefTransport,
    SQLiteLiteratureSearchJournal,
    normalize_literature_query,
    parse_crossref_items,
    validate_literature_search_body,
    validate_pinned_peer_address,
)

from .support import TEST_TRUST, signed


def crossref_body(*, doi: str = "10.1000/EXAMPLE", url: str | None = None) -> bytes:
    return json.dumps(
        {
            "status": "ok",
            "message-type": "work-list",
            "message": {
                "items": [
                    {
                        "DOI": doi,
                        "title": ["<i>Safe</i> Paper"],
                        "author": [
                            {"given": "Ada", "family": "Lovelace"},
                            {"family": "Turing"},
                        ],
                        "published": {"date-parts": [[2026, 8, 12]]},
                        "URL": url or f"https://doi.org/{doi}",
                        "abstract": "must never leave the connector",
                        "link": [{"URL": "https://untrusted.invalid/fulltext"}],
                    }
                ]
            },
        },
        separators=(",", ":"),
    ).encode()


class FakeTransport:
    def __init__(self, response: CrossrefHTTPResponse | None = None, error: Exception | None = None) -> None:
        self.response = response or CrossrefHTTPResponse(
            status=200,
            headers={"content-type": "application/json"},
            body=crossref_body(),
        )
        self.error = error
        self.calls: list[dict] = []

    def get(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.error is not None:
            raise self.error
        return self.response


class FakeArtifacts:
    def __init__(self, *, invalid: bool = False, fail: bool = False, extra_payload: bool = False) -> None:
        self.invalid = invalid
        self.fail = fail
        self.extra_payload = extra_payload
        self.calls: list[dict] = []

    def commit_literature_search_artifacts(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.fail:
            raise RuntimeError("artifact store unavailable")
        refs = kwargs["refs"]
        values = [
            {
                "artifact_id": f"art_literature_{index}",
                "metadata_hash": "0" * 64 if self.invalid else item["metadata_hash"],
            }
            for index, item in enumerate(kwargs["items"], 1)
        ]
        return signed(
            {
                "workspace_id": refs.workspace_id,
                "project_id": refs.project_id,
                "task_id": refs.task_id,
                "run_id": refs.run_id,
                "request_hash": kwargs["request_hash"],
                "results_hash": kwargs["results_hash"],
                "idempotency_key": kwargs["idempotency_key"],
                "committed": True,
                "committed_at": "2026-08-12T00:01:00Z",
                "artifact_refs": values,
                **({"abstract": "must not be journaled"} if self.extra_payload else {}),
            },
            "research.literature-search-artifacts/v1",
        )


class CrossrefConnectorTests(unittest.TestCase):
    def connector(self, transport: FakeTransport, *, resolver=lambda _: ("8.8.8.8",)) -> CrossrefConnector:
        return CrossrefConnector(
            transport=transport,
            resolver=resolver,
            rate_gate=type("NoWait", (), {"slot": lambda self: _noop_context()})(),
            mailto="research@example.org",
            now=lambda: datetime(2026, 8, 12, tzinfo=timezone.utc),
        )

    def test_fixed_endpoint_bounded_parameters_headers_and_safe_projection(self) -> None:
        transport = FakeTransport()
        records = self.connector(transport).search(query="  graph\nlearning  ", limit=3)
        self.assertEqual(len(transport.calls), 1)
        request = transport.calls[0]
        self.assertEqual(request["host"], CROSSREF_HOST)
        self.assertEqual(request["resolved_address"], "8.8.8.8")
        self.assertEqual(request["connect_timeout"], CONNECT_TIMEOUT_SECONDS)
        self.assertEqual(request["read_timeout"], READ_TIMEOUT_SECONDS)
        self.assertEqual(request["max_body_bytes"], MAX_RESPONSE_BYTES)
        query = parse_qs(urlsplit(request["path"]).query)
        self.assertEqual(query["query.bibliographic"], ["graph learning"])
        self.assertEqual(query["rows"], ["3"])
        self.assertEqual(query["mailto"], ["research@example.org"])
        self.assertEqual(
            set(query),
            {"query.bibliographic", "rows", "select", "mailto"},
        )
        self.assertEqual(request["headers"]["Host"], CROSSREF_HOST)
        self.assertEqual(request["headers"]["Accept-Encoding"], "identity")
        self.assertNotIn("abstract", records[0])
        self.assertNotIn("link", records[0])
        self.assertEqual(records[0]["doi"], "10.1000/example")
        self.assertEqual(records[0]["title"], "Safe Paper")
        self.assertEqual(records[0]["publication_url"], "https://doi.org/10.1000/example")

    def test_future_http_body_contract_is_exact_and_normalized_before_network(self) -> None:
        body = {
            "idempotency_key": "literature:one",
            "requested_at": "2026-08-12T00:00:00Z",
            "query": "  graph\nlearning ",
            "limit": 10,
        }
        self.assertEqual(
            validate_literature_search_body(body),
            {**body, "query": "graph learning"},
        )
        for extra in (
            {"cursor": "caller-cursor"},
            {"url": "https://example.invalid"},
            {"headers": {"Authorization": "caller"}},
            {"source": "caller"},
            {"records": [{"DOI": "10.1000/forged"}]},
        ):
            with self.subTest(extra=next(iter(extra))), self.assertRaises(ResearchError) as observed:
                validate_literature_search_body({**body, **extra})
            self.assertEqual(observed.exception.code, "research.invalid_literature_search_request")
        for changed in (
            {"requested_at": "2026-08-12T00:00:00"},
            {"requested_at": "not-a-time"},
            {"idempotency_key": "bad key"},
            {"limit": True},
        ):
            with self.subTest(changed=changed), self.assertRaises(ResearchError) as observed:
                validate_literature_search_body({**body, **changed})
            self.assertEqual(observed.exception.code, "research.invalid_literature_search_request")

    def test_query_limit_and_dns_are_fail_closed_before_transport(self) -> None:
        transport = FakeTransport()
        connector = self.connector(transport)
        secret_fixture = "token=" + "sk-" + "secret12345678"
        for query, limit in (("x", 1), ("okay", 0), ("okay", True), (secret_fixture, 1)):
            with self.subTest(query=query, limit=limit), self.assertRaises(ResearchError):
                connector.search(query=query, limit=limit)
        self.assertEqual(transport.calls, [])
        with self.assertRaisesRegex(ResearchError, "non-public"):
            self.connector(transport, resolver=lambda _: ("127.0.0.1",)).search(
                query="safe query", limit=1,
            )
        self.assertEqual(transport.calls, [])

    def test_redirect_backoff_status_and_content_type_semantics(self) -> None:
        for response, code in (
            (CrossrefHTTPResponse(302, {}, b""), "redirect_forbidden"),
            (CrossrefHTTPResponse(404, {}, b""), "request_rejected"),
            (CrossrefHTTPResponse(200, {"content-type": "text/html"}, b"{}"), "response_invalid"),
        ):
            with self.subTest(code=code), self.assertRaises(ResearchError) as observed:
                self.connector(FakeTransport(response)).search(query="safe query", limit=1)
            self.assertIn(code, observed.exception.code)
        with self.assertRaises(CrossrefBackoffError) as observed:
            self.connector(
                FakeTransport(CrossrefHTTPResponse(429, {"retry-after": "999999"}, b""))
            ).search(query="safe query", limit=1)
        self.assertEqual(observed.exception.retry_after_seconds, 3600)

    def test_json_doi_and_publication_url_validation(self) -> None:
        with self.assertRaisesRegex(ResearchError, "invalid JSON"):
            parse_crossref_items(b'{"status":"ok","status":"ok"}', limit=1)
        self.assertEqual(
            parse_crossref_items(crossref_body(url="https://doi.org/10.1000/other"), limit=1),
            (),
        )
        self.assertEqual(
            parse_crossref_items(crossref_body(url="https://publisher.invalid/paper"), limit=1),
            (),
        )
        self.assertEqual(
            parse_crossref_items(crossref_body(url="https://doi.org/10.1000/EXAMPLE?token=ignored"), limit=1),
            (),
        )

    def test_dns_peer_rebinding_is_rejected(self) -> None:
        self.assertEqual(
            validate_pinned_peer_address(expected="8.8.8.8", observed="8.8.8.8"),
            "8.8.8.8",
        )
        with self.assertRaises(CrossrefTransportError):
            validate_pinned_peer_address(expected="8.8.8.8", observed="1.1.1.1")
        with self.assertRaises(ResearchError):
            validate_pinned_peer_address(expected="8.8.8.8", observed="127.0.0.1")

    def test_pinned_transport_enforces_declared_and_streamed_body_limits(self) -> None:
        class Response:
            status = 200

            def __init__(self, *, declared: str | None, chunks: list[bytes]) -> None:
                self.declared = declared
                self.chunks = list(chunks)

            def getheader(self, name):
                if name == "Content-Length":
                    return self.declared
                if name == "Content-Type":
                    return "application/json"
                return None

            def read(self, maximum):
                if not self.chunks:
                    return b""
                return self.chunks.pop(0)

        class Connection:
            response: Response

            def __init__(self, **kwargs):
                pass

            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                return self.response

            def close(self):
                pass

        transport = PinnedCrossrefTransport()
        common = {
            "host": CROSSREF_HOST,
            "path": "/works?rows=1",
            "headers": {"Host": CROSSREF_HOST},
            "resolved_address": "8.8.8.8",
            "connect_timeout": CONNECT_TIMEOUT_SECONDS,
            "read_timeout": READ_TIMEOUT_SECONDS,
            "max_body_bytes": 4,
        }
        with patch("templates.research_lab.literature_crossref._PinnedHTTPSConnection", Connection):
            Connection.response = Response(declared="5", chunks=[])
            with self.assertRaisesRegex(ResearchError, "byte limit"):
                transport.get(**common)
            Connection.response = Response(declared=None, chunks=[b"12345"])
            with self.assertRaisesRegex(ResearchError, "byte limit"):
                transport.get(**common)
            Connection.response = Response(declared="-1", chunks=[])
            with self.assertRaisesRegex(ResearchError, "Content-Length"):
                transport.get(**common)


class _noop_context:
    def __enter__(self):
        return None

    def __exit__(self, exc_type, exc, traceback):
        return False


class GovernedCrossrefSearchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.refs = CoreRefs("ws_1", "prj_1", "task_1", "plan_1", "run_1", "agent_1")
        self.transport = FakeTransport()
        self.artifacts = FakeArtifacts()
        self.journal = SQLiteLiteratureSearchJournal(self.conn)
        self.use_case = GovernedCrossrefSearch(
            connector=CrossrefConnector(
                transport=self.transport,
                resolver=lambda _: ("8.8.8.8",),
                rate_gate=type("NoWait", (), {"slot": lambda self: _noop_context()})(),
            ),
            journal=self.journal,
            artifact_authority=self.artifacts,
            trust=TEST_TRUST,
        )

    def tearDown(self) -> None:
        self.conn.close()

    def operation_hash(self, *, query: str, limit: int, idempotency_key: str) -> str:
        return canonical_hash({
            "operation": "literature/search",
            "body": {
                "idempotency_key": idempotency_key,
                "requested_at": "2026-08-12T00:00:00Z",
                "query": query,
                "limit": limit,
            },
            "workspace_id": self.refs.workspace_id,
            "project_id": self.refs.project_id,
            "task_id": self.refs.task_id,
            "plan_id": self.refs.plan_id,
            "run_id": self.refs.run_id,
            "actor_id": self.refs.actor_id,
        })

    def test_signed_core_artifact_receipt_is_required_and_replay_does_not_refetch(self) -> None:
        outer_hash = self.operation_hash(query="safe query", limit=2, idempotency_key="idem_1")
        result = self.use_case.execute(
            refs=self.refs, query="safe query", limit=2, idempotency_key="idem_1",
            operation_request_hash=outer_hash,
        )
        self.assertTrue(result["committed"])
        self.assertEqual(result["authority"], "mis_core")
        self.assertFalse(result["raw_response_persisted"])
        self.assertFalse(result["abstract_persisted"])
        self.assertEqual(result["items"][0]["source_artifact_id"], "art_literature_1")
        self.assertEqual(result["request_hash"], outer_hash)
        committed_at = datetime.fromisoformat(result["committed_at"].replace("Z", "+00:00"))
        self.assertIsNotNone(committed_at.utcoffset())
        self.assertEqual(self.artifacts.calls[0]["request_hash"], outer_hash)
        stored_hash, stored_receipt = self.conn.execute(
            "SELECT request_hash,receipt_json FROM template_research_literature_search_v1"
        ).fetchone()
        self.assertEqual(stored_hash, outer_hash)
        self.assertEqual(json.loads(stored_receipt)["payload"]["request_hash"], outer_hash)
        self.assertEqual(len(self.transport.calls), 1)
        replay = self.use_case.execute(
            refs=self.refs, query="safe query", limit=2, idempotency_key="idem_1",
            operation_request_hash=self.operation_hash(query="safe query", limit=2, idempotency_key="idem_1"),
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(self.transport.calls), 1)
        self.assertEqual(len(self.artifacts.calls), 1)
        stored = self.conn.execute(
            "SELECT safe_items_json,result_json FROM template_research_literature_search_v1"
        ).fetchone()
        self.assertNotIn("abstract", stored[0])
        self.assertNotIn("must never", stored[0])
        self.assertNotIn("must never", stored[1])

    def test_outer_operation_hash_is_required_and_never_recomputed_from_query(self) -> None:
        for invalid in ("", "A" * 64, "0" * 63, "not-a-hash"):
            with self.subTest(invalid=invalid), self.assertRaises(ResearchError) as observed:
                self.use_case.execute(
                    refs=self.refs,
                    query="safe query",
                    limit=1,
                    idempotency_key="idem_hash",
                    operation_request_hash=invalid,
                )
            self.assertEqual(observed.exception.code, "research.operation_request_hash_invalid")
        self.assertEqual(self.transport.calls, [])

    def test_tampered_local_replay_cache_is_rejected_despite_committed_state(self) -> None:
        self.use_case.execute(
            refs=self.refs, query="safe query", limit=1, idempotency_key="idem_tamper",
            operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_tamper"),
        )
        value = json.loads(
            self.conn.execute(
                "SELECT result_json FROM template_research_literature_search_v1"
            ).fetchone()[0]
        )
        value["items"][0]["title"] = "Tampered"
        self.conn.execute(
            "UPDATE template_research_literature_search_v1 SET result_json=?",
            (json.dumps(value, separators=(",", ":")),),
        )
        self.conn.commit()
        with self.assertRaisesRegex(ResearchError, "does not match"):
            self.use_case.execute(
                refs=self.refs, query="safe query", limit=1, idempotency_key="idem_tamper",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_tamper"),
            )
        self.assertEqual(len(self.transport.calls), 1)

    def test_core_artifact_authority_unavailable_fails_closed_and_resumes_without_refetch(self) -> None:
        artifacts = FakeArtifacts(fail=True)
        use_case = GovernedCrossrefSearch(
            connector=self.use_case._connector,
            journal=self.journal,
            artifact_authority=artifacts,
            trust=TEST_TRUST,
        )
        with self.assertRaisesRegex(ResearchError, "Artifact authority"):
            use_case.execute(
                refs=self.refs, query="safe query", limit=1, idempotency_key="idem_fail",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_fail"),
            )
        self.assertEqual(len(self.transport.calls), 1)
        artifacts.fail = False
        result = use_case.reconcile(
            refs=self.refs, query="safe query", limit=1, idempotency_key="idem_fail",
            operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_fail"),
        )
        self.assertTrue(result["committed"])
        self.assertEqual(len(self.transport.calls), 1)
        replay = use_case.reconcile(
            refs=self.refs, query="safe query", limit=1, idempotency_key="idem_fail",
            operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_fail"),
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(self.transport.calls), 1)
        with self.assertRaises(ResearchError) as mismatch:
            use_case.reconcile(
                refs=self.refs,
                query="safe query",
                limit=1,
                idempotency_key="idem_fail",
                operation_request_hash="f" * 64,
            )
        self.assertEqual(mismatch.exception.code, "research.idempotency_conflict")
        self.assertEqual(len(self.transport.calls), 1)
        self.assertEqual(len(artifacts.calls), 2)

    def test_crash_after_http_before_safe_cache_never_blindly_refetches(self) -> None:
        class CrashBeforeCache(SQLiteLiteratureSearchJournal):
            def store_fetched(self, **kwargs):
                raise RuntimeError("simulated crash before safe cache commit")

        journal = CrashBeforeCache(self.conn)
        use_case = GovernedCrossrefSearch(
            connector=self.use_case._connector,
            journal=journal,
            artifact_authority=self.artifacts,
            trust=TEST_TRUST,
        )
        with self.assertRaisesRegex(RuntimeError, "before safe cache"):
            use_case.execute(
                refs=self.refs, query="safe query", limit=1,
                idempotency_key="idem_pre_cache_crash",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_pre_cache_crash"),
            )
        with self.assertRaises(ResearchError) as observed:
            use_case.reconcile(
                refs=self.refs, query="safe query", limit=1,
                idempotency_key="idem_pre_cache_crash",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_pre_cache_crash"),
            )
        self.assertEqual(observed.exception.code, "research.literature_reconcile_required")
        self.assertEqual(len(self.transport.calls), 1)
        self.assertEqual(len(self.artifacts.calls), 0)

    def test_tampered_fetched_cache_cannot_be_sent_to_core_on_resume(self) -> None:
        artifacts = FakeArtifacts(fail=True)
        use_case = GovernedCrossrefSearch(
            connector=self.use_case._connector,
            journal=self.journal,
            artifact_authority=artifacts,
            trust=TEST_TRUST,
        )
        with self.assertRaises(ResearchError):
            use_case.execute(
                refs=self.refs, query="safe query", limit=1, idempotency_key="idem_fetch_tamper",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_fetch_tamper"),
            )
        safe = json.loads(
            self.conn.execute(
                "SELECT safe_items_json FROM template_research_literature_search_v1"
            ).fetchone()[0]
        )
        safe[0]["title"] = "Tampered"
        self.conn.execute(
            "UPDATE template_research_literature_search_v1 SET safe_items_json=?",
            (json.dumps(safe, separators=(",", ":")),),
        )
        self.conn.commit()
        artifacts.fail = False
        with self.assertRaisesRegex(ResearchError, "identity hash"):
            use_case.execute(
                refs=self.refs, query="safe query", limit=1, idempotency_key="idem_fetch_tamper",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_fetch_tamper"),
            )
        self.assertEqual(len(self.transport.calls), 1)
        self.assertEqual(len(artifacts.calls), 1)

    def test_invalid_artifact_binding_and_idempotency_conflict_fail(self) -> None:
        invalid = GovernedCrossrefSearch(
            connector=self.use_case._connector,
            journal=self.journal,
            artifact_authority=FakeArtifacts(invalid=True),
            trust=TEST_TRUST,
        )
        with self.assertRaisesRegex(ResearchError, "metadata binding"):
            invalid.execute(
                refs=self.refs, query="safe query", limit=1, idempotency_key="idem_bad",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_bad"),
            )
        with self.assertRaisesRegex(ResearchError, "idempotency"):
            invalid.execute(
                refs=self.refs, query="different query", limit=1, idempotency_key="idem_bad",
                operation_request_hash=self.operation_hash(query="different query", limit=1, idempotency_key="idem_bad"),
            )
        self.assertEqual(len(self.transport.calls), 1)

    def test_signed_receipt_cannot_smuggle_extra_payload_into_journal(self) -> None:
        use_case = GovernedCrossrefSearch(
            connector=self.use_case._connector,
            journal=self.journal,
            artifact_authority=FakeArtifacts(extra_payload=True),
            trust=TEST_TRUST,
        )
        with self.assertRaisesRegex(ResearchError, "unexpected data"):
            use_case.execute(
                refs=self.refs, query="safe query", limit=1, idempotency_key="idem_extra",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_extra"),
            )
        self.assertIsNone(
            self.conn.execute(
                "SELECT receipt_json FROM template_research_literature_search_v1"
            ).fetchone()[0]
        )

    def test_uncertain_transport_requires_reconcile_and_never_blindly_retries(self) -> None:
        failing = FakeTransport(error=CrossrefTransportError())
        use_case = GovernedCrossrefSearch(
            connector=CrossrefConnector(
                transport=failing,
                resolver=lambda _: ("8.8.8.8",),
                rate_gate=type("NoWait", (), {"slot": lambda self: _noop_context()})(),
            ),
            journal=self.journal,
            artifact_authority=self.artifacts,
            trust=TEST_TRUST,
        )
        with self.assertRaises(CrossrefTransportError):
            use_case.execute(
                refs=self.refs, query="safe query", limit=1, idempotency_key="idem_uncertain",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_uncertain"),
            )
        with self.assertRaises(ResearchError) as observed:
            use_case.reconcile(
                refs=self.refs, query="safe query", limit=1, idempotency_key="idem_uncertain",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_uncertain"),
            )
        self.assertEqual(observed.exception.code, "research.literature_reconcile_required")
        self.assertEqual(len(failing.calls), 1)
        status = self.journal.reconcile(refs=self.refs, idempotency_key="idem_uncertain")
        self.assertEqual(status["state"], "uncertain")
        self.assertFalse(status["automatic_retry_performed"])

    def test_backoff_is_recorded_failed_and_not_automatically_resent(self) -> None:
        throttled = FakeTransport(
            CrossrefHTTPResponse(status=503, headers={"retry-after": "7"}, body=b"")
        )
        use_case = GovernedCrossrefSearch(
            connector=CrossrefConnector(
                transport=throttled,
                resolver=lambda _: ("8.8.8.8",),
                rate_gate=type("NoWait", (), {"slot": lambda self: _noop_context()})(),
            ),
            journal=self.journal,
            artifact_authority=self.artifacts,
            trust=TEST_TRUST,
        )
        with self.assertRaises(CrossrefBackoffError) as observed:
            use_case.execute(
                refs=self.refs, query="safe query", limit=1, idempotency_key="idem_backoff",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_backoff"),
            )
        self.assertEqual(observed.exception.retry_after_seconds, 7)
        with self.assertRaises(ResearchError) as failed:
            use_case.reconcile(
                refs=self.refs, query="safe query", limit=1, idempotency_key="idem_backoff",
                operation_request_hash=self.operation_hash(query="safe query", limit=1, idempotency_key="idem_backoff"),
            )
        self.assertEqual(failed.exception.code, "research.literature_reconcile_required")
        self.assertEqual(len(throttled.calls), 1)


if __name__ == "__main__":
    unittest.main()
